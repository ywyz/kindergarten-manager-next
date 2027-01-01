"""Synthetic backup checks for v2 saved weekly inputs and edited adoptions."""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest

from app.local import (
    backup_snapshot,
    backup_validate,
    weekly_ai_adoption,
    weekly_ai_contracts,
    weekly_ai_inputs,
    weekly_ai_service,
    weekly_plan_content,
    weekly_plan_service,
)
from app.local.models import (
    LocalAICandidate,
    LocalAIExecution,
    LocalAIInput,
    LocalAITask,
    LocalWeeklyPlan,
)
from app.local.restore_service import RestoreCore
from app.local.restore_types import MaintenanceHooks
from app.local.runtime import LocalRuntime
from app.local.tx import begin_immediate
from tests.local.backup_fixture_support import database_fingerprint
from tests.local.test_weekly_ai_service import WeeklyAIServiceFixture


class _Hooks(MaintenanceHooks):
    def wait_host_idle(self, cancel) -> bool:
        return not cancel.is_set()

    def stop_transport(self) -> bool:
        return True


def _selector(candidate: dict) -> dict:
    return {
        key: candidate[key]
        for key in (
            "source_kind",
            "daily_plan_id",
            "content_id",
            "content_version",
            "content_hash",
            "section",
            "group_id",
            "game_id",
        )
    }


def _select_and_edit_daily(case: WeeklyAIServiceFixture) -> None:
    session = case.session
    plan = session.get(LocalWeeklyPlan, case.plan_id, populate_existing=True)
    snapshot = weekly_plan_service._live_snapshot(session, plan)
    candidates = weekly_plan_content.build_source_candidates(snapshot)
    morning = next(item for item in candidates if item["category"] == "collective")
    focus = next(item for item in candidates if item["category"] == "focus")
    saved = weekly_plan_service.save_draft(
        session,
        profile_id=case.profile.id,
        request_id=uuid.uuid4().hex,
        plan_id=case.plan_id,
        expected_draft_version=plan.current_draft_version,
        patch={
            "outdoor_game_slots": {"collective_1": _selector(morning)},
            "focus_area": _selector(focus),
        },
    )
    edited = weekly_plan_service.save_draft(
        session,
        profile_id=case.profile.id,
        request_id=uuid.uuid4().hex,
        plan_id=case.plan_id,
        expected_draft_version=saved["draft"]["version"],
        patch={
            "outdoor_game_slots": {
                "collective_1": {
                    "source_kind": "teacher_override",
                    "name": "教师改游戏",
                    "shared_objectives": "教师改目标",
                }
            },
            "focus_area": {
                "source_kind": "teacher_override",
                "name": "教师改重点",
                "objectives": "教师改区域目标",
            },
        },
    )
    case.version = edited["draft"]["version"]


def _create_task(
    case: WeeklyAIServiceFixture,
    task_type: str,
    target: str,
    operation_kind: str,
    *,
    legacy_v1: bool = False,
):
    plan = case.session.get(LocalWeeklyPlan, case.plan_id, populate_existing=True)

    def create():
        return weekly_ai_service.create_weekly_tasks(
            case.session,
            runtime=None,
            profile_id=case.profile.id,
            plan_id=case.plan_id,
            request_id=uuid.uuid4().hex,
            expected_draft_version=plan.current_draft_version,
            operation_kind=operation_kind,
            task_specs=[weekly_ai_service.WeeklyTaskSpec(task_type, target)],
        )

    if legacy_v1:
        original = weekly_ai_inputs.project_weekly_input

        def forced_v1(*args, **kwargs):
            kwargs["input_schema_version"] = 1
            return original(*args, **kwargs)

        with mock.patch.object(
            weekly_ai_inputs,
            "project_weekly_input",
            side_effect=forced_v1,
        ):
            result, created = create()
    else:
        result, created = create()
    assert created
    task = case.session.get(LocalAITask, result["tasks"][0]["task_id"])
    inp = case.session.get(LocalAIInput, task.input_id)
    return task, inp


def _seed_candidate(
    case: WeeklyAIServiceFixture, task: LocalAITask, raw: dict
) -> LocalAICandidate:
    session = case.session
    begin_immediate(session)
    inp = session.get(LocalAIInput, task.input_id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    contract_version = weekly_ai_contracts.prompt_contract_version(task.task_type)
    execution = LocalAIExecution(
        id=uuid.uuid4().hex,
        task_id=task.id,
        source_kind="weekly_plan",
        source_id=case.plan_id,
        observation_id=None,
        daily_plan_id=None,
        weekly_plan_id=case.plan_id,
        input_id=inp.id,
        task_type=task.task_type,
        generation=1,
        launch_id=str(uuid.uuid4()),
        permit_id=str(uuid.uuid4()),
        config_version=1,
        profile_id=case.profile.id,
        personal_revision=1,
        contract_version=contract_version,
        default_revision=1,
        state="succeeded",
        runtime_meta_json={},
        started_at=now,
        created_at=now,
        ended_at=now,
    )
    session.add(execution)
    session.flush()
    candidate = LocalAICandidate(
        id=uuid.uuid4().hex,
        profile_id=case.profile.id,
        execution_id=execution.id,
        task_id=task.id,
        source_kind="weekly_plan",
        source_id=case.plan_id,
        observation_id=None,
        daily_plan_id=None,
        weekly_plan_id=case.plan_id,
        input_id=inp.id,
        task_type=task.task_type,
        contract_version=contract_version,
        schema_version=inp.input_schema_version,
        raw_candidate_json=raw,
        candidate_hash=weekly_ai_contracts.candidate_hash(raw),
        created_at=now,
    )
    session.add(candidate)
    task.current_execution_id = execution.id
    task.generation = 1
    task.status = "succeeded"
    session.commit()
    return candidate


def _adopt(
    case: WeeklyAIServiceFixture,
    candidate: LocalAICandidate,
    target: str,
    edit: dict | None = None,
) -> dict:
    plan = case.session.get(LocalWeeklyPlan, case.plan_id, populate_existing=True)
    version = plan.current_draft_version
    selection: dict = {"candidate_id": candidate.id, "target": target}
    if edit is not None:
        selection["edit"] = edit
    preview = weekly_ai_adoption.preview_adoption(
        case.session,
        runtime=case.runtime,
        profile_id=case.profile.id,
        plan_id=case.plan_id,
        expected_draft_version=version,
        selections=[selection],
        launch_id="saved-launch",
        session_scope_hash="s" * 64,
    )
    adopted = weekly_ai_adoption.adopt(
        case.session,
        runtime=case.runtime,
        profile_id=case.profile.id,
        plan_id=case.plan_id,
        request_id=uuid.uuid4().hex,
        expected_draft_version=version,
        preview_token=preview["preview_token"],
        launch_id="saved-launch",
        session_scope_hash="s" * 64,
    )
    case.session.get(LocalWeeklyPlan, case.plan_id, populate_existing=True)
    case.version = adopted["draft"]["version"]
    return adopted


def _build_saved_fixture(case: WeeklyAIServiceFixture) -> dict:
    _select_and_edit_daily(case)
    session = case.session

    mat_task, mat_input = _create_task(
        case,
        "weekly_materials_generate",
        "materials",
        weekly_ai_service.MATERIALS,
    )
    mat_input_id = mat_input.id
    assert mat_input.input_schema_version == 2
    manifest = mat_input.dependencies_json["_server_manifest"]
    assert manifest["schema_version"] == 2
    typed = [
        (handle, entry)
        for handle, entry in manifest["handles"].items()
        if entry["kind"]
        in ("weekly_morning_game", "weekly_post_group_game")
    ]
    assert typed
    handle, entry = sorted(typed)[0]
    source_text = entry["name"]
    assert isinstance(source_text, str) and source_text
    candidate_raw = {
        "items": [
            {
                "text": "彩纸",
                "origin": "extracted",
                "evidence_refs": [
                    {
                        "source_handle": handle,
                        "field_path": "name",
                        "start": 0,
                        "end": 1,
                        "quote": source_text[0],
                    }
                ],
            },
            {
                "text": "胶水",
                "origin": "suggested",
                "evidence_refs": [],
            },
        ]
    }
    mat_raw = weekly_ai_contracts.parse_materials_candidate(
        json.dumps(
            candidate_raw, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8"),
        server_manifest=manifest,
    )
    mat_candidate = _seed_candidate(case, mat_task, mat_raw)
    mat_candidate_id = mat_candidate.id
    mat_adopted = _adopt(
        case,
        mat_candidate,
        "materials",
        {"items": [{"text": "彩纸改\n第二行"}, {"text": "胶水改"}]},
    )
    mat_draft_id = mat_adopted["draft"]["id"]

    env_task, env_input = _create_task(
        case,
        "weekly_environment_setup",
        "environment_setup",
        weekly_ai_service.COLUMNS,
    )
    env_input_id = env_input.id
    env_task_id = env_task.id
    assert env_input.input_schema_version == 2
    env_raw = weekly_ai_contracts.parse_column_candidate(
        json.dumps({"text": "环境目标"}, ensure_ascii=False).encode("utf-8"),
        task_type="weekly_environment_setup",
    )
    env_candidate = _seed_candidate(case, env_task, env_raw)
    env_candidate_id = env_candidate.id

    col_task, col_input = _create_task(
        case,
        "weekly_key_week_focus",
        "key_week_focus",
        weekly_ai_service.COLUMNS,
    )
    col_input_id = col_input.id
    assert col_input.input_schema_version == 1
    col_raw = weekly_ai_contracts.parse_column_candidate(
        json.dumps(
            {"text": "合成重点：观察自然"}, ensure_ascii=False
        ).encode("utf-8"),
        task_type="weekly_key_week_focus",
    )
    col_candidate = _seed_candidate(case, col_task, col_raw)
    col_candidate_id = col_candidate.id
    col_adopted = _adopt(
        case,
        col_candidate,
        "key_week_focus",
        {"text": "老师改后的栏目"},
    )
    col_draft_id = col_adopted["draft"]["id"]

    legacy_env_task, legacy_env_input = _create_task(
        case,
        "weekly_environment_setup",
        "environment_setup",
        weekly_ai_service.COLUMNS,
        legacy_v1=True,
    )
    legacy_mat_task, legacy_mat_input = _create_task(
        case,
        "weekly_materials_generate",
        "materials",
        weekly_ai_service.MATERIALS,
        legacy_v1=True,
    )
    # Historical pending rows are terminal for this synthetic backup snapshot:
    # a real snapshot waits for active AI work to finish first.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    begin_immediate(session)
    for legacy_task in (legacy_env_task, legacy_mat_task):
        legacy_task.status = "cancelled"
        legacy_task.updated_at = now
    session.commit()
    return {
        "materials_input_id": mat_input_id,
        "materials_candidate_id": mat_candidate_id,
        "materials_draft_id": mat_draft_id,
        "environment_input_id": env_input_id,
        "environment_task_id": env_task_id,
        "environment_candidate_id": env_candidate_id,
        "column_input_id": col_input_id,
        "column_candidate_id": col_candidate_id,
        "column_draft_id": col_draft_id,
        "legacy_environment_input_id": legacy_env_input.id,
        "legacy_materials_input_id": legacy_mat_input.id,
    }


def _restore_package(package: Path, tmp_path: Path) -> Path:
    target_data = tmp_path / "target-data"
    target = LocalRuntime(
        target_data, credential_root=tmp_path / "target-cred"
    )
    target.prepare()
    try:
        core = RestoreCore(target, app_version="saved-test")
        preview = core.preview(
            package,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        installed = core.install(
            prepared, hooks=_Hooks(), cancel=threading.Event()
        )
        assert installed.state == "installed_retired"
        assert core.reopen().state == "reopened"
        return target_data / "kindergarten.db"
    finally:
        target.dispose()


def _backup_copy(source: Path, target: Path) -> None:
    source_connection = sqlite3.connect(str(source))
    target_connection = sqlite3.connect(str(target))
    try:
        source_connection.backup(target_connection)
    finally:
        target_connection.close()
        source_connection.close()


def _update_input_dependencies(
    db_path: Path, input_id: str, mutate
) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        row = connection.execute(
            "SELECT dependencies_json FROM local_ai_inputs WHERE id=?",
            (input_id,),
        ).fetchone()
        dependencies = json.loads(row[0])
        mutate(dependencies)
        new_hash = weekly_ai_inputs.dependency_hash(dependencies)
        connection.execute(
            "UPDATE local_ai_inputs SET dependencies_json=?, dependency_hash=? "
            "WHERE id=?",
            (
                json.dumps(
                    dependencies,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ),
                new_hash,
                input_id,
            ),
        )
        connection.commit()
    finally:
        connection.close()


def test_v2_saved_edit_and_edited_adoptions_backup_roundtrip(tmp_path):
    case = WeeklyAIServiceFixture()
    case.setUp()
    try:
        seeded = _build_saved_fixture(case)
        case.session.close()
        source_db = case.runtime.db_path
        package = tmp_path / "saved-edits.kgmbackup"
        backup_snapshot.SnapshotService(
            case.runtime,
            app_version="saved-test",
            source_identity={"fixture": "weekly-saved-edits"},
        ).create(package, password=None, cancel=threading.Event())
        expected = database_fingerprint(
            source_db, include_runtime_fields=True
        )
        case.runtime.dispose()
        source_scratch = tmp_path / "source-scratch"
        source_scratch.mkdir()
        backup_validate.validate_database(
            source_db,
            migrate_old=False,
            require_current=True,
            scratch_dir=source_scratch,
        )
        restored_db = _restore_package(package, tmp_path)
        assert (
            database_fingerprint(restored_db, include_runtime_fields=True)
            == expected
        )
        restored_scratch = tmp_path / "restored-scratch"
        restored_scratch.mkdir()
        backup_validate.validate_database(
            restored_db,
            migrate_old=False,
            require_current=True,
            scratch_dir=restored_scratch,
        )
        connection = sqlite3.connect(str(restored_db))
        try:
            mat_content = json.loads(
                connection.execute(
                    "SELECT content_json FROM local_weekly_plan_contents "
                    "WHERE id=?",
                    (seeded["materials_draft_id"],),
                ).fetchone()[0]
            )
            assert mat_content["materials"] == "彩纸改\n第二行\n胶水改"
            assert mat_content["materials_provenance"]["original_text"] == (
                "彩纸\n胶水"
            )
            assert mat_content["materials_provenance"]["edited"] is True
            col_content = json.loads(
                connection.execute(
                    "SELECT content_json FROM local_weekly_plan_contents "
                    "WHERE id=?",
                    (seeded["column_draft_id"],),
                ).fetchone()[0]
            )
            column_provenance = col_content["ai_provenance"]["key_week_focus"]
            assert col_content["weekly_columns"]["key_week_focus"] == (
                "老师改后的栏目"
            )
            assert column_provenance["adopted_value"]["text"] == (
                "合成重点：观察自然"
            )
            assert column_provenance["manual_edited"] is True
            input_versions = dict(
                connection.execute(
                    "SELECT id, input_schema_version FROM local_ai_inputs"
                ).fetchall()
            )
            assert input_versions[seeded["materials_input_id"]] == 2
            assert input_versions[seeded["environment_input_id"]] == 2
            assert input_versions[seeded["column_input_id"]] == 1
            assert input_versions[seeded["legacy_environment_input_id"]] == 1
            assert input_versions[seeded["legacy_materials_input_id"]] == 1
            candidate_versions = dict(
                connection.execute(
                    "SELECT id, schema_version FROM local_ai_candidates"
                ).fetchall()
            )
            assert candidate_versions[seeded["materials_candidate_id"]] == 2
            assert candidate_versions[seeded["environment_candidate_id"]] == 2
            assert candidate_versions[seeded["column_candidate_id"]] == 1
            mat_payload, mat_deps = connection.execute(
                "SELECT payload_json, dependencies_json FROM local_ai_inputs "
                "WHERE id=?",
                (seeded["materials_input_id"],),
            ).fetchone()
            payload = json.loads(mat_payload)
            dependencies = json.loads(mat_deps)
            assert dependencies["_server_manifest"]["schema_version"] == 2
            selection = payload["selection"]
            origins = [
                item["origin"]
                for item in (
                    list(selection["outdoor_game_slots"].values())
                    + [selection["focus_area"]]
                )
                if item is not None
            ]
            assert "weekly_saved" in origins
        finally:
            connection.close()
    finally:
        case.doCleanups()


def _fresh_column_adoption(case: WeeklyAIServiceFixture) -> dict:
    col_task, col_input = _create_task(
        case,
        "weekly_key_week_focus",
        "key_week_focus",
        weekly_ai_service.COLUMNS,
    )
    raw = weekly_ai_contracts.parse_column_candidate(
        json.dumps({"text": "合成重点：观察自然"}, ensure_ascii=False).encode(
            "utf-8"
        ),
        task_type="weekly_key_week_focus",
    )
    candidate = _seed_candidate(case, col_task, raw)
    adopted = _adopt(
        case,
        candidate,
        "key_week_focus",
        {"text": "老师改后的栏目"},
    )
    return {
        "draft_id": adopted["draft"]["id"],
        "candidate_id": candidate.id,
        "input_id": col_input.id,
    }


def _fresh_materials_adoption(case: WeeklyAIServiceFixture) -> dict:
    _select_and_edit_daily(case)
    mat_task, mat_input = _create_task(
        case,
        "weekly_materials_generate",
        "materials",
        weekly_ai_service.MATERIALS,
    )
    manifest = mat_input.dependencies_json["_server_manifest"]
    raw = weekly_ai_contracts.parse_materials_candidate(
        json.dumps(
            {
                "items": [
                    {"text": "彩纸", "origin": "suggested", "evidence_refs": []},
                    {"text": "胶水", "origin": "suggested", "evidence_refs": []},
                ]
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8"),
        server_manifest=manifest,
    )
    candidate = _seed_candidate(case, mat_task, raw)
    adopted = _adopt(
        case,
        candidate,
        "materials",
        {"items": [{"text": "彩纸改\n第二行"}, {"text": "胶水改"}]},
    )
    return {
        "draft_id": adopted["draft"]["id"],
        "candidate_id": candidate.id,
        "input_id": mat_input.id,
    }


def _rewrite_adoption_content(
    connection: sqlite3.Connection,
    draft_id: str,
    target_key: str,
    mutate,
) -> None:
    row = connection.execute(
        "SELECT content_json FROM local_weekly_plan_contents WHERE id=?",
        (draft_id,),
    ).fetchone()
    assert row is not None
    content = json.loads(row[0])
    mutate(content)
    content = weekly_plan_content.validate_content(content)
    new_hash = weekly_plan_content.content_hash(content)
    connection.execute(
        "UPDATE local_weekly_plan_contents SET content_json=?, content_hash=? "
        "WHERE id=?",
        (
            json.dumps(
                content,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
            new_hash,
            draft_id,
        ),
    )
    adoption = connection.execute(
        "SELECT id, operation_id FROM local_weekly_plan_ai_adoption "
        "WHERE draft_id=? AND target_key=?",
        (draft_id, target_key),
    ).fetchone()
    assert adoption is not None
    connection.execute(
        "UPDATE local_weekly_plan_ai_adoption SET after_hash=? WHERE id=?",
        (weekly_ai_inputs.target_hash(content, target_key), adoption[0]),
    )
    operation_row = connection.execute(
        "SELECT result_json FROM local_ai_operations WHERE id=?",
        (adoption[1],),
    ).fetchone()
    assert operation_row is not None
    operation = json.loads(operation_row[0])
    operation["draft"]["content_hash"] = new_hash
    connection.execute(
        "UPDATE local_ai_operations SET result_json=? WHERE id=?",
        (
            json.dumps(
                operation,
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            adoption[1],
        ),
    )


def _assert_backup_valid(db_path: Path, scratch: Path) -> None:
    scratch.mkdir(parents=True, exist_ok=True)
    backup_validate.validate_database(
        db_path,
        migrate_old=False,
        require_current=True,
        scratch_dir=scratch,
    )


def _assert_backup_rejected(
    db_path: Path, scratch: Path, expected_reason: str
) -> None:
    scratch.mkdir(parents=True, exist_ok=True)
    with pytest.raises(backup_validate.BackupValidationError) as exc_info:
        backup_validate.validate_database(
            db_path,
            migrate_old=False,
            require_current=True,
            scratch_dir=scratch,
        )
    assert expected_reason in exc_info.value.message


def test_edited_column_original_forgery_rejected_at_adoption_rebuild(
    tmp_path,
):
    case = WeeklyAIServiceFixture()
    case.setUp()
    try:
        seeded = _fresh_column_adoption(case)
        case.session.close()
        base = tmp_path / "base.db"
        _backup_copy(case.runtime.db_path, base)
        _assert_backup_valid(base, tmp_path / "source-scratch")
        bad = tmp_path / "forged-column-original.db"
        shutil.copy2(base, bad)
        connection = sqlite3.connect(str(bad))
        try:
            def mutate(content):
                provenance = content["ai_provenance"]["key_week_focus"]
                forged_text = content["weekly_columns"]["key_week_focus"]
                provenance["adopted_value"]["text"] = forged_text
                provenance["adopted_value_hash"] = (
                    weekly_plan_content.content_hash(
                        provenance["adopted_value"]
                    )
                )
                provenance["manual_edited"] = False

            _rewrite_adoption_content(
                connection,
                seeded["draft_id"],
                "key_week_focus",
                mutate,
            )
            connection.commit()
        finally:
            connection.close()
        _assert_backup_rejected(
            bad,
            tmp_path / "bad-scratch",
            "weekly column original candidate",
        )
    finally:
        case.doCleanups()


def test_edited_materials_text_forgery_rejected_at_adoption_rebuild(
    tmp_path,
):
    case = WeeklyAIServiceFixture()
    case.setUp()
    try:
        seeded = _fresh_materials_adoption(case)
        case.session.close()
        base = tmp_path / "base.db"
        _backup_copy(case.runtime.db_path, base)
        _assert_backup_valid(base, tmp_path / "source-scratch")
        bad = tmp_path / "forged-materials-text.db"
        shutil.copy2(base, bad)
        connection = sqlite3.connect(str(bad))
        try:
            def mutate(content):
                content["materials"] = "无换行伪造"

            _rewrite_adoption_content(
                connection,
                seeded["draft_id"],
                "materials",
                mutate,
            )
            connection.commit()
        finally:
            connection.close()
        _assert_backup_rejected(
            bad,
            tmp_path / "bad-scratch",
            "weekly materials edited text",
        )
    finally:
        case.doCleanups()


def test_cleared_adoption_provenance_is_rejected(tmp_path):
    case = WeeklyAIServiceFixture()
    case.setUp()
    try:
        seeded = _fresh_column_adoption(case)
        case.session.close()
        base = tmp_path / "column-base.db"
        _backup_copy(case.runtime.db_path, base)
        _assert_backup_valid(base, tmp_path / "column-source-scratch")
        bad = tmp_path / "cleared-column.db"
        shutil.copy2(base, bad)
        connection = sqlite3.connect(str(bad))
        try:
            def mutate(content):
                content["ai_provenance"]["key_week_focus"] = None

            _rewrite_adoption_content(
                connection,
                seeded["draft_id"],
                "key_week_focus",
                mutate,
            )
            connection.commit()
        finally:
            connection.close()
        _assert_backup_rejected(
            bad,
            tmp_path / "column-bad-scratch",
            "weekly adoption provenance column",
        )
    finally:
        case.doCleanups()

    case = WeeklyAIServiceFixture()
    case.setUp()
    try:
        seeded = _fresh_materials_adoption(case)
        case.session.close()
        base = tmp_path / "materials-base.db"
        _backup_copy(case.runtime.db_path, base)
        _assert_backup_valid(base, tmp_path / "materials-source-scratch")
        bad = tmp_path / "cleared-materials.db"
        shutil.copy2(base, bad)
        connection = sqlite3.connect(str(bad))
        try:
            def mutate(content):
                content["materials"] = None
                content["materials_provenance"] = None

            _rewrite_adoption_content(
                connection,
                seeded["draft_id"],
                "materials",
                mutate,
            )
            connection.commit()
        finally:
            connection.close()
        _assert_backup_rejected(
            bad,
            tmp_path / "materials-bad-scratch",
            "weekly adoption provenance materials",
        )
    finally:
        case.doCleanups()


def test_foreign_create_operation_is_rejected(tmp_path):
    case = WeeklyAIServiceFixture()
    case.setUp()
    try:
        _env_task, env_input = _create_task(
            case,
            "weekly_environment_setup",
            "environment_setup",
            weekly_ai_service.COLUMNS,
        )
        _col_task, col_input = _create_task(
            case,
            "weekly_key_week_focus",
            "key_week_focus",
            weekly_ai_service.COLUMNS,
        )
        col_input_id = col_input.id
        foreign_operation_id = env_input.create_operation_id
        assert foreign_operation_id != col_input.create_operation_id
        case.session.close()
        base = tmp_path / "base.db"
        _backup_copy(case.runtime.db_path, base)
        _assert_backup_valid(base, tmp_path / "source-scratch")
        bad = tmp_path / "foreign-operation.db"
        shutil.copy2(base, bad)
        connection = sqlite3.connect(str(bad))
        try:
            connection.execute(
                "UPDATE local_ai_inputs SET create_operation_id=? WHERE id=?",
                (foreign_operation_id, col_input_id),
            )
            connection.commit()
        finally:
            connection.close()
        _assert_backup_rejected(
            bad,
            tmp_path / "bad-scratch",
            "weekly input operation task",
        )
    finally:
        case.doCleanups()


def test_unused_candidate_contract_mismatch_is_rejected(tmp_path):
    case = WeeklyAIServiceFixture()
    case.setUp()
    try:
        mat_task, mat_input = _create_task(
            case,
            "weekly_materials_generate",
            "materials",
            weekly_ai_service.MATERIALS,
        )
        manifest = mat_input.dependencies_json["_server_manifest"]
        raw = weekly_ai_contracts.parse_materials_candidate(
            b'{"items":[]}',
            server_manifest=manifest,
        )
        candidate = _seed_candidate(case, mat_task, raw)
        candidate_id = candidate.id
        assert candidate.contract_version == 2
        case.session.close()
        base = tmp_path / "base.db"
        _backup_copy(case.runtime.db_path, base)
        _assert_backup_valid(base, tmp_path / "source-scratch")
        bad = tmp_path / "contract-mismatch.db"
        shutil.copy2(base, bad)
        connection = sqlite3.connect(str(bad))
        try:
            connection.execute(
                "UPDATE local_ai_candidates SET contract_version=1 WHERE id=?",
                (candidate_id,),
            )
            connection.commit()
        finally:
            connection.close()
        _assert_backup_rejected(
            bad,
            tmp_path / "bad-scratch",
            "weekly candidate identity",
        )
    finally:
        case.doCleanups()


def test_v2_saved_backup_rejects_version_and_recomputed_tamper(tmp_path):
    case = WeeklyAIServiceFixture()
    case.setUp()
    try:
        seeded = _build_saved_fixture(case)
        case.session.close()
        base = tmp_path / "base.db"
        _backup_copy(case.runtime.db_path, base)
        source_scratch = tmp_path / "source-scratch"
        source_scratch.mkdir()
        backup_validate.validate_database(
            base,
            migrate_old=False,
            require_current=True,
            scratch_dir=source_scratch,
        )

        def reject_tampered(label: str, mutate) -> None:
            bad = tmp_path / f"{label}.db"
            shutil.copy2(base, bad)
            mutate(bad)
            scratch = tmp_path / f"scratch-{label}"
            scratch.mkdir()
            with pytest.raises(backup_validate.BackupValidationError):
                backup_validate.validate_database(
                    bad,
                    migrate_old=False,
                    require_current=True,
                    scratch_dir=scratch,
                )

        def sql(path: Path, statement: str, params: tuple) -> None:
            connection = sqlite3.connect(str(path))
            try:
                connection.execute(statement, params)
                connection.commit()
            finally:
                connection.close()

        reject_tampered(
            "input-schema-3",
            lambda path: sql(
                path,
                "UPDATE local_ai_inputs SET input_schema_version=? WHERE id=?",
                (3, seeded["environment_input_id"]),
            ),
        )
        reject_tampered(
            "input-schema-v2-on-column",
            lambda path: sql(
                path,
                "UPDATE local_ai_inputs SET input_schema_version=? WHERE id=?",
                (2, seeded["column_input_id"]),
            ),
        )
        reject_tampered(
            "candidate-schema-mismatch",
            lambda path: sql(
                path,
                "UPDATE local_ai_candidates SET schema_version=? WHERE id=?",
                (1, seeded["materials_candidate_id"]),
            ),
        )
        reject_tampered(
            "manifest-schema-mismatch",
            lambda path: _update_input_dependencies(
                path,
                seeded["environment_input_id"],
                lambda deps: deps["_server_manifest"].__setitem__(
                    "schema_version", 1
                ),
            ),
        )
        reject_tampered(
            "manifest-schema-bool",
            lambda path: _update_input_dependencies(
                path,
                seeded["materials_input_id"],
                lambda deps: deps["_server_manifest"].__setitem__(
                    "schema_version", True
                ),
            ),
        )

        def mutate_typed_handle(path: Path, mutate) -> None:
            def apply(dependencies):
                handles = dependencies["_server_manifest"]["handles"]
                handle = next(
                    entry
                    for entry in handles.values()
                    if entry["kind"] == "weekly_morning_game"
                )
                mutate(handle)

            _update_input_dependencies(
                path, seeded["environment_input_id"], apply
            )

        reject_tampered(
            "typed-handle-date",
            lambda path: mutate_typed_handle(
                path,
                lambda entry: entry.__setitem__("date", "2026-09-07"),
            ),
        )
        reject_tampered(
            "typed-handle-text",
            lambda path: mutate_typed_handle(
                path,
                lambda entry: entry.__setitem__("name", "篡改周稿原文"),
            ),
        )
        reject_tampered(
            "typed-handle-group-kind",
            lambda path: mutate_typed_handle(
                path,
                lambda entry: entry.__setitem__("group_kind", "free_choice"),
            ),
        )
        reject_tampered(
            "selected-value-recomputed-hash",
            lambda path: _update_input_dependencies(
                path,
                seeded["environment_input_id"],
                lambda deps: deps["selected"]["outdoor_game_slots"][
                    "collective_1"
                ]["value"].__setitem__("name", "篡改选中名称"),
            ),
        )

        def mutate_payload_origin(path: Path) -> None:
            connection = sqlite3.connect(str(path))
            try:
                row = connection.execute(
                    "SELECT payload_json FROM local_ai_inputs WHERE id=?",
                    (seeded["environment_input_id"],),
                ).fetchone()
                payload = json.loads(row[0])
                selection = payload["selection"]
                for item in list(selection["outdoor_game_slots"].values()) + [
                    selection["focus_area"]
                ]:
                    if item is not None and item.get("origin") == "weekly_saved":
                        item["origin"] = "daily_plan"
                        break
                connection.execute(
                    "UPDATE local_ai_inputs SET payload_json=? WHERE id=?",
                    (
                        json.dumps(
                            payload,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                        seeded["environment_input_id"],
                    ),
                )
                connection.commit()
            finally:
                connection.close()

        reject_tampered("payload-origin", mutate_payload_origin)

        def mutate_material_evidence(path: Path) -> None:
            connection = sqlite3.connect(str(path))
            try:
                row = connection.execute(
                    "SELECT raw_candidate_json FROM local_ai_candidates "
                    "WHERE id=?",
                    (seeded["materials_candidate_id"],),
                ).fetchone()
                raw = json.loads(row[0])
                evidence = raw["items"][0]["evidence_refs"][0]
                evidence["quote"] = "篡"
                new_hash = weekly_ai_contracts.candidate_hash(raw)
                connection.execute(
                    "UPDATE local_ai_candidates SET raw_candidate_json=?, "
                    "candidate_hash=? WHERE id=?",
                    (
                        json.dumps(
                            raw,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                        new_hash,
                        seeded["materials_candidate_id"],
                    ),
                )
                connection.commit()
            finally:
                connection.close()

        reject_tampered("candidate-evidence", mutate_material_evidence)

        def mutate_history(path: Path) -> None:
            connection = sqlite3.connect(str(path))
            try:
                row = connection.execute(
                    "SELECT id, adopted_content FROM local_daily_plan_contents "
                    "LIMIT 1"
                ).fetchone()
                adopted = json.loads(row[1])
                adopted["morning_games"][0]["shared_objectives"] = "篡改历史原文"
                connection.execute(
                    "UPDATE local_daily_plan_contents SET adopted_content=? "
                    "WHERE id=?",
                    (
                        json.dumps(
                            adopted,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                        row[0],
                    ),
                )
                connection.commit()
            finally:
                connection.close()

        reject_tampered("historical-daily", mutate_history)
    finally:
        case.doCleanups()
