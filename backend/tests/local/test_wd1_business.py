"""WD1 G2 batch 03: unified business-projection capture and transaction rules."""

from __future__ import annotations

import io
import json
import os
import secrets
import sqlite3
import threading
import uuid
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from app.local import (
    ai_config_service,
    ai_task_service,
    appearance_service,
    backup_barrier,
    business_continuity,
    collaboration_hint,
    continuity,
    credentials,
    daily_plan_service,
    desktop_preferences_api as desktop_prefs,
    listening_service,
    observation_assets,
    observation_service,
    profile_service,
    prompt_bundles,
    todo_repository,
    todo_service,
)
from app.local.base import utc_now
from app.local.models import LocalAIConfigVersion, LocalProfile, LocalTerm
from app.local.normalize import normalize_initialization
from app.local.runtime import LocalRuntime
from app.local.tx import begin_immediate, begin_read, rollback, savepoint


def _runtime(root: Path) -> LocalRuntime:
    runtime = LocalRuntime(root / "data", credential_root=root / "cred")
    runtime.prepare()
    return runtime


def _initialize(
    runtime: LocalRuntime,
    *,
    request_id: str = "77777777-7777-4777-8777-777777777777",
    display_name: str = "A",
) -> str:
    session = runtime.session()
    try:
        profile_service.initialize(
            session,
            normalize_initialization(
                request_id=request_id,
                display_name=display_name,
                class_name="中一班",
                grade="middle",
                term_name="秋季学期",
                start_date="2026-09-07",
                end_date="2026-10-30",
                school_name="WD1 合成幼儿园",
            ),
            as_of_date=date(2026, 9, 8),
        )
        session.commit()
        return session.query(LocalProfile.id).scalar()
    finally:
        session.close()


def _raw_state(db_path: Path) -> dict:
    import json

    connection = sqlite3.connect(str(db_path))
    try:
        row = connection.execute(
            "SELECT profile_id, lineage_id, change_seq, last_change_at, "
            "changed_modules_json FROM local_continuity_state"
        ).fetchone()
        assert row is not None
        return {
            "profile_id": row[0],
            "lineage_id": row[1],
            "change_seq": row[2],
            "last_change_at": row[3],
            "modules": (
                json.loads(row[4]) if row[4] is not None else None
            ),
        }
    finally:
        connection.close()


def _run_sql(runtime: LocalRuntime, statement: str, params: dict | None = None):
    session = runtime.session()
    try:
        begin_immediate(session)
        try:
            result = session.execute(text(statement), params or {})
            session.commit()
            return result
        except BaseException:
            rollback(session)
            raise
    finally:
        session.close()


def test_catalog_covers_all_tables_columns_and_resources(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            tables = [
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )
            ]
            assert set(tables) == set(business_continuity.KNOWN_TABLES)
            assert len(tables) == 74
            total_columns = 0
            for table in tables:
                actual = [
                    row[1]
                    for row in connection.execute(
                        "PRAGMA table_info(" + '"' + table + '"' + ")"
                    )
                ]
                spec = business_continuity.TABLE_SPECS[table]
                declared = spec.business_columns + spec.technical_columns
                assert sorted(declared) == sorted(actual), table
                assert len(set(declared)) == len(declared)
                total_columns += len(actual)
            assert total_columns == 725
            assert len(business_continuity.BUSINESS_TABLES) == 50
            assert set(business_continuity.RESOURCE_DOMAINS) == {
                "observation_original",
                "observation_derivative",
                "listening_original",
            }
        finally:
            connection.close()
        _initialize(runtime)
        assert _raw_state(runtime.db_path)["change_seq"] == 0
        # Capture is strictly TEMP-only: no persistent objects were added.
        main = sqlite3.connect(str(runtime.db_path))
        try:
            assert not main.execute(
                "SELECT name FROM sqlite_master "
                "WHERE name LIKE '%wd1_bc%'"
            ).fetchall()
        finally:
            main.close()
    finally:
        runtime.dispose()


def test_initialization_and_prompt_sync_do_not_increment(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 0
        assert state["modules"] is None
        session = runtime.session()
        try:
            prompt_bundles.sync_prompt_bundles(session)
        finally:
            session.close()
        after_sync = _raw_state(runtime.db_path)
        assert after_sync["change_seq"] == 0
        assert after_sync["modules"] is None
        assert after_sync["profile_id"] == profile_id
    finally:
        runtime.dispose()


def test_auto_capture_actual_service_and_raw_final_projection(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)
        # Real public preference service path (same transaction opened by route
        # helper below) -> one visible change.
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                desktop_prefs.write_preferences(
                    session,
                    profile_id,
                    desktop_prefs.DesktopPreferencesOut(),
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 0

        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                desktop_prefs.write_preferences(
                    session,
                    profile_id,
                    desktop_prefs.DesktopPreferencesOut(autoSaveMinutes=15),
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 1
        assert state["modules"] == ["desktop_preferences"]

        # Same-value UPSERT via SQL (updates technical updated_at only for
        # projection) adds zero.
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                desktop_prefs.write_preferences(
                    session,
                    profile_id,
                    desktop_prefs.DesktopPreferencesOut(autoSaveMinutes=15),
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 1

        # ORM assignment without explicit flush must be included at commit.
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                profile = session.get(LocalProfile, profile_id)
                profile.display_name = "B"
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 2
        assert state["modules"] == ["profile"]

        # Net zero A->B->A (multiple SQL statements) adds zero.
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                session.execute(
                    text(
                        "UPDATE local_profile SET display_name='C' WHERE id=:p"
                    ),
                    {"p": profile_id},
                )
                session.execute(
                    text(
                        "UPDATE local_profile SET display_name='B' WHERE id=:p"
                    ),
                    {"p": profile_id},
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 2

        # Nested rollback rolls back automatic capture; nested commit merges.
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                with pytest.raises(RuntimeError):
                    with savepoint(session):
                        session.execute(
                            text(
                                "UPDATE local_profile SET display_name='NOPE' "
                                "WHERE id=:p"
                            ),
                            {"p": profile_id},
                        )
                        raise RuntimeError("rollback nested")
                with savepoint(session):
                    session.execute(
                        text(
                            "UPDATE local_profile SET display_name='D' "
                            "WHERE id=:p"
                        ),
                        {"p": profile_id},
                    )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 3
        assert state["modules"] == ["profile"]

        # Multi-table/multi-module in one transaction still adds exactly one.
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                session.execute(
                    text(
                        "UPDATE local_profile SET display_name='E' WHERE id=:p"
                    ),
                    {"p": profile_id},
                )
                session.execute(
                    text(
                        "INSERT INTO local_todos "
                        "(id, profile_id, title, due_date, completed, version, "
                        "archived_at, created_at, updated_at) "
                        "VALUES ('todo-bulk-1', :p, 'T', NULL, 0, 1, NULL, "
                        "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                    ),
                    {"p": profile_id},
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 4
        assert state["modules"] == ["profile", "todo"]
        # Reopen preserves the same lineage and sequence.
        runtime.dispose()
        reopened = LocalRuntime(
            tmp_path / "data", credential_root=tmp_path / "cred"
        )
        try:
            reopened.prepare()
            after = _raw_state(reopened.db_path)
            assert after["lineage_id"] == state["lineage_id"]
            assert after["change_seq"] == 4
        finally:
            reopened.dispose()
        runtime = None
    finally:
        if runtime is not None:
            runtime.dispose()


def test_bulk_replace_delete_and_technical_only_do_not_count_fields(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)
        assert _raw_state(runtime.db_path)["change_seq"] == 0
        # Create fixture business row via explicit SQL transaction (this is a
        # capture-engine test, not a business service proof).
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                for index in range(3):
                    session.execute(
                        text(
                            "INSERT INTO local_todos "
                            "(id, profile_id, title, due_date, completed, "
                            "version, archived_at, created_at, updated_at) "
                            "VALUES (:id, :p, :title, NULL, 0, 1, NULL, "
                            "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                        ),
                        {
                            "id": f"bulk-{index}",
                            "p": profile_id,
                            "title": f"任务{index}",
                        },
                    )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 1
        assert state["modules"] == ["todo"]

        # Bulk SQL update of three rows counts once for the transaction.
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                session.execute(
                    text("UPDATE local_todos SET completed=1 WHERE id LIKE 'bulk-%'")
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 2
        assert state["modules"] == ["todo"]

        # Technical-only column update does not fire business projection.
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                session.execute(
                    text(
                        "UPDATE local_todos SET updated_at=CURRENT_TIMESTAMP "
                        "WHERE id='bulk-0'"
                    )
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 2

        # REPLACE implicit delete+insert is visible even with same PK.
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                session.execute(
                    text(
                        "INSERT OR REPLACE INTO local_todos "
                        "(id, profile_id, title, due_date, completed, version, "
                        "archived_at, created_at, updated_at) "
                        "VALUES ('bulk-0', :p, '替换后', NULL, 1, 2, NULL, "
                        "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                    ),
                    {"p": profile_id},
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 3
        assert state["modules"] == ["todo"]

        # Bulk delete counts once.
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                session.execute(
                    text("DELETE FROM local_todos WHERE id LIKE 'bulk-%'")
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 4
        assert state["modules"] == ["todo"]

        # Technical-only table write is allowed without changing N.
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                session.execute(
                    text(
                        "INSERT INTO local_operation_records "
                        "(id, created_at, actor_id, action, target_type, "
                        "target_id, target_version_after) "
                        "VALUES ('op-tech-1', CURRENT_TIMESTAMP, :p, 'probe', "
                        "'test', 'x', NULL)"
                    ),
                    {"p": profile_id},
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 4

        # Multi-row calendar bulk update counts once with its domain module.
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                session.execute(
                    text(
                        "UPDATE local_calendar_days SET override_reason='批量' "
                        "WHERE date IN (SELECT date FROM local_calendar_days "
                        "ORDER BY date LIMIT 5)"
                    )
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 5
        assert state["modules"] == ["calendar"]
        # State row never stores business text.
        assert "批量" not in str(state)
    finally:
        runtime.dispose()


def test_desktop_preferences_defaults_theme_and_todo_same_value(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)
        # Default upsert on absent row equals implicit defaults -> zero.
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                desktop_prefs.write_preferences(
                    session,
                    profile_id,
                    desktop_prefs.DesktopPreferencesOut(),
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 0

        # Theme same-value update is a no-op; changed theme counts once.
        session = runtime.session()
        try:
            current = appearance_service.read_appearance(session)
            before = current["version"]
            result = appearance_service.update_appearance(
                session, mode=current["mode"], expected_version=before
            )
            assert result == current
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 0
        session = runtime.session()
        try:
            after = appearance_service.update_appearance(
                session,
                mode="dark" if current["mode"] == "light" else "light",
                expected_version=before,
            )
            assert after["version"] == before + 1
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 1
        assert state["modules"] == ["profile"]

        # Todo create -> one; same-value update increments version only -> zero.
        session = runtime.session()
        try:
            created = todo_service.create_todo(
                todo_repository.SqlTodoRepository(session, profile_id),
                request_id="88888888-8888-4888-8888-888888888888",
                title="同一待办",
                due_date="2026-09-16",
            )
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 2
        assert state["modules"] == ["todo"]
        session = runtime.session()
        try:
            updated = todo_service.update_todo(
                todo_repository.SqlTodoRepository(session, profile_id),
                todo_id=created["todo_id"],
                request_id="99999999-9999-4999-8999-999999999999",
                expected_version=created["version"],
                fields={
                    "title": "同一待办",
                    "due_date": "2026-09-16",
                    "completed": False,
                },
            )
            assert updated["version"] == created["version"] + 1
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 2
        session = runtime.session()
        try:
            changed = todo_service.update_todo(
                todo_repository.SqlTodoRepository(session, profile_id),
                todo_id=created["todo_id"],
                request_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                expected_version=updated["version"],
                fields={"title": "真实改动"},
            )
            assert changed["title"] == "真实改动"
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 3
    finally:
        runtime.dispose()


def test_non_explicit_and_unknown_table_writes_are_blocked(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)
        # Non-explicit raw SQL in logical session.begin is rejected before write.
        session = runtime.session()
        try:
            with pytest.raises(continuity.ContinuityTransactionRequired):
                with session.begin():
                    session.execute(
                        text(
                            "UPDATE local_profile SET display_name='BAD' "
                            "WHERE id=:p"
                        ),
                        {"p": profile_id},
                    )
        finally:
            session.close()
        # Non-explicit ORM flush/commit is rejected before any SQL write.
        session = runtime.session()
        try:
            profile = session.get(LocalProfile, profile_id)
            profile.display_name = "BAD"
            with pytest.raises(continuity.ContinuityTransactionRequired):
                session.commit()
            session.rollback()
        finally:
            session.close()
        check = sqlite3.connect(str(runtime.db_path))
        try:
            assert check.execute(
                "SELECT display_name FROM local_profile WHERE id=?",
                (profile_id,),
            ).fetchone()[0] == "A"
            assert check.execute(
                "SELECT change_seq FROM local_continuity_state"
            ).fetchone()[0] == 0
            # Create an uncovered table outside the engine and prove writes
            # through the runtime are refused, not silently missed.
            check.execute(
                "CREATE TABLE local_wd1_unseen (id INTEGER PRIMARY KEY, v TEXT)"
            )
            check.commit()
        finally:
            check.close()
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                with pytest.raises(continuity.ContinuityStateError):
                    session.execute(
                        text("INSERT INTO local_wd1_unseen (id, v) VALUES (1, 'x')")
                    )
            finally:
                rollback(session)
        finally:
            session.close()
        check = sqlite3.connect(str(runtime.db_path))
        try:
            assert check.execute(
                "SELECT count(*) FROM local_wd1_unseen"
            ).fetchone()[0] == 0
        finally:
            check.close()
    finally:
        runtime.dispose()


def test_service_level_daily_observation_listening_and_resource_counts(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)
        assert _raw_state(runtime.db_path)["change_seq"] == 0

        # Daily plan create/save through the real public service.
        session = runtime.session()
        try:
            plan, created = daily_plan_service.create_or_open(
                session,
                plan_date=date(2026, 9, 9),
                raw_lesson_plan="第一版教案",
            )
            assert created is True
            plan_id = plan["id"]
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 1
        assert _raw_state(runtime.db_path)["modules"] == ["daily_plan"]
        session = runtime.session()
        try:
            _reopened, created_again = daily_plan_service.create_or_open(
                session,
                plan_date=date(2026, 9, 9),
                raw_lesson_plan="第一版教案",
            )
            assert created_again is False
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 1
        session = runtime.session()
        try:
            saved = daily_plan_service.save(
                session,
                plan_id=plan_id,
                expected_content_version=1,
                raw_lesson_plan="第二版教案",
            )
            assert saved["current_content_version"] == 2
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 2
        assert state["modules"] == ["daily_plan"]

        # Observation create/replay/save and a real managed photo import.
        request_id = str(uuid.uuid4())
        payload = {
            "observation_date": "2026-09-15",
            "record_type": "public",
            "subjects": [{"name": "小明"}],
            "environment": "积木区",
        }
        session = runtime.session()
        try:
            observation = observation_service.create_observation(
                session,
                profile_id=profile_id,
                request_id=request_id,
                record_type="public",
                payload=payload,
            )
            observation_id = observation["observation_id"]
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 3
        assert state["modules"] == ["observation"]
        session = runtime.session()
        try:
            replay = observation_service.create_observation(
                session,
                profile_id=profile_id,
                request_id=request_id,
                record_type="public",
                payload=payload,
            )
            assert replay["observation_id"] == observation_id
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 3

        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (24, 16), (10, 20, 30)).save(
            buffer, format="JPEG", quality=85
        )
        photo_bytes = buffer.getvalue()
        session = runtime.session()
        try:
            current = observation_service.read_current(
                session,
                profile_id=profile_id,
                observation_id=observation_id,
            )
            imported = observation_assets.import_asset(
                session,
                runtime,
                profile_id=profile_id,
                observation_id=observation_id,
                request_id=str(uuid.uuid4()),
                expected_revision=current["revision"],
                stream=io.BytesIO(photo_bytes),
                display_name="合成照片.jpg",
                caption="照片说明",
            )
            assert imported["asset_id"]
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 4
        assert state["modules"] == ["observation"]

        # Listening create/replay/save through the real public service.
        session = runtime.session()
        try:
            term_id = session.query(LocalTerm.id).scalar()
        finally:
            session.close()
        listen_request = str(uuid.uuid4())
        session = runtime.session()
        try:
            listening = listening_service.create_record(
                session,
                profile_id=profile_id,
                request_id=listen_request,
                term_id=term_id,
                child_name="小红",
            )
            record_id = listening["record_id"]
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 5
        assert state["modules"] == ["listening"]
        session = runtime.session()
        try:
            replay = listening_service.create_record(
                session,
                profile_id=profile_id,
                request_id=listen_request,
                term_id=term_id,
                child_name="小红",
            )
            assert replay["record_id"] == record_id
            current = listening_service.read_record(
                session, profile_id=profile_id, record_id=record_id
            )
            saved = listening_service.save_domain(
                session,
                profile_id=profile_id,
                record_id=record_id,
                domain="health",
                request_id=str(uuid.uuid4()),
                expected_revision=current["revision"],
                patch={"goal": "观察目标"},
            )
            assert saved["revision"] == 2
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 6
        assert state["modules"] == ["listening"]
    finally:
        runtime.dispose()


def test_collaboration_hint_barrier_and_technical_no_count(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)
        # Exclusive maintenance barrier refuses the raw native hint write.
        barrier = backup_barrier.get_barrier(runtime.data_dir)
        lease = barrier.begin_intent("hint-test")
        barrier.acquire_exclusive(lease)
        try:
            collaboration_hint.record_hint(
                runtime.db_path,
                profile_id=profile_id,
                school_id="school-1",
                teacher_id="teacher-1",
            )
        finally:
            lease.release()
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            assert connection.execute(
                "SELECT count(*) FROM local_collaboration_hint"
            ).fetchone()[0] == 0
        finally:
            connection.close()
        collaboration_hint.record_hint(
            runtime.db_path,
            profile_id=profile_id,
            school_id="school-1",
            teacher_id="teacher-1",
        )
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            assert connection.execute(
                "SELECT count(*) FROM local_collaboration_hint"
            ).fetchone()[0] == 1
        finally:
            connection.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 0
        assert state["modules"] is None
    finally:
        runtime.dispose()


@pytest.mark.parametrize("ending", ["rollback", "commit", "close"])
def test_pool_reuse_keeps_new_borrowers_capture_journal(tmp_path, ending):
    runtime = _runtime(tmp_path / ending)
    try:
        profile_id = _initialize(runtime)
        session = runtime.session()
        try:
            begin_immediate(session)
            session.connection().exec_driver_sql(
                "UPDATE local_profile SET display_name='B' WHERE id=?",
                (profile_id,),
            )
            session.commit()
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 1

        first = runtime.session()
        second = runtime.session()
        observed: dict[str, object] = {}
        try:
            begin_read(first)
            raw_first = first.connection().connection.driver_connection

            def released(session_arg, transaction):
                if (
                    session_arg is not first
                    or transaction.parent is not None
                ):
                    return
                # The old transaction has already returned its connection.
                begin_immediate(second)
                raw_second = (
                    second.connection().connection.driver_connection
                )
                observed["same_connection"] = raw_second is raw_first
                second.connection().exec_driver_sql(
                    "UPDATE local_profile SET display_name='C' WHERE id=?",
                    (profile_id,),
                )
                observed["before_end"] = business_continuity.captured_modules(
                    second
                )

            event.listen(
                Session, "after_transaction_end", released, insert=True
            )
            try:
                if ending == "rollback":
                    first.rollback()
                elif ending == "commit":
                    first.commit()
                else:
                    first.close()
            finally:
                event.remove(Session, "after_transaction_end", released)

            assert observed["same_connection"] is True
            assert observed["before_end"] == (
                1,
                {"profile"},
                {"local_profile"},
            )
            # The old session's transaction-end handling must not wipe the
            # reused connection's new transaction journal.
            assert business_continuity.captured_modules(second) == (
                1,
                {"profile"},
                {"local_profile"},
            )
            second.commit()
        finally:
            first.close()
            second.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 2

        # The next pooled write is still isolated and counts normally.
        third = runtime.session()
        try:
            begin_immediate(third)
            third.connection().exec_driver_sql(
                "UPDATE local_profile SET display_name='D' WHERE id=?",
                (profile_id,),
            )
            third.commit()
        finally:
            third.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 3
    finally:
        runtime.dispose()


def test_engine_connect_autocommit_context_read_and_cached_writes_rejected(
    tmp_path,
):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)
        engine = runtime._engine
        # Normal read access through a raw engine connection is allowed.
        with engine.connect() as connection:
            assert connection.exec_driver_sql(
                "SELECT display_name FROM local_profile WHERE id=?",
                (profile_id,),
            ).scalar_one() == "A"
        assert _raw_state(runtime.db_path)["change_seq"] == 0

        # Raw engine.connect + explicit BEGIN IMMEDIATE is not a registered
        # outer write transaction: SQL is refused before execution.
        with engine.connect() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                with pytest.raises(continuity.ContinuityTransactionRequired):
                    connection.exec_driver_sql(
                        "UPDATE local_profile SET display_name='RAW1' "
                        "WHERE id=?",
                        (profile_id,),
                    )
            finally:
                connection.rollback()

        # Autocommit/non-transaction DML is refused.
        with engine.connect() as connection:
            try:
                with pytest.raises(continuity.ContinuityTransactionRequired):
                    connection.exec_driver_sql(
                        "UPDATE local_profile SET display_name='RAW2' "
                        "WHERE id=?",
                        (profile_id,),
                    )
            finally:
                connection.rollback()

        # SQLAlchemy context-managed transaction is also not registered.
        with pytest.raises(continuity.ContinuityTransactionRequired):
            with engine.begin() as connection:
                connection.exec_driver_sql(
                    "UPDATE local_profile SET display_name='RAW3' WHERE id=?",
                    (profile_id,),
                )

        # A real read transaction has no write owner either.
        session = runtime.session()
        try:
            begin_read(session)
            with pytest.raises(continuity.ContinuityTransactionRequired):
                session.execute(
                    text(
                        "UPDATE local_profile SET display_name='READTX' "
                        "WHERE id=:p"
                    ),
                    {"p": profile_id},
                )
        finally:
            session.rollback()
            session.close()

        # Prime SQLite's statement cache inside a legitimately registered
        # transaction using direct DBAPI SQL, then reuse the same pooled
        # connection and same cached SQL outside the registered transaction.
        cached_sql = "UPDATE local_profile SET display_name=? WHERE id=?"
        session = runtime.session()
        try:
            begin_immediate(session)
            raw_primed = (
                session.connection().connection.driver_connection
            )
            cursor = raw_primed.cursor()
            try:
                cursor.execute(cached_sql, ("CACHED_ALLOWED", profile_id))
            finally:
                cursor.close()
            session.commit()
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 1

        with engine.connect() as connection:
            raw = connection.connection.driver_connection
            assert raw is raw_primed
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                cursor = raw.cursor()
                try:
                    with pytest.raises(sqlite3.DatabaseError):
                        cursor.execute(cached_sql, ("CACHED_DENIED", profile_id))
                finally:
                    cursor.close()
            finally:
                connection.rollback()

        connection = sqlite3.connect(str(runtime.db_path))
        try:
            assert connection.execute(
                "SELECT display_name FROM local_profile WHERE id=?",
                (profile_id,),
            ).fetchone()[0] == "CACHED_ALLOWED"
            assert connection.execute(
                "SELECT change_seq FROM local_continuity_state"
            ).fetchone()[0] == 1
        finally:
            connection.close()
    finally:
        runtime.dispose()


def test_capture_unavailable_missing_and_begin_failure_rollback(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)

        # (a) TEMP journal read is refused during commit: must fail and roll
        # back, never commit new business data with N=0.
        session = runtime.session()
        try:
            begin_immediate(session)
            session.connection().exec_driver_sql(
                "UPDATE local_profile SET display_name='BAD1' WHERE id=?",
                (profile_id,),
            )
            raw = session.connection().connection.driver_connection

            def no_journal(action, arg1, _arg2, _db, _source):
                if (
                    action == sqlite3.SQLITE_READ
                    and str(arg1 or "").lower().endswith("bc_journal")
                ):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            raw.set_authorizer(no_journal)
            with pytest.raises(continuity.ContinuityStateError):
                session.commit()
        finally:
            session.rollback()
            session.close()
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            assert connection.execute(
                "SELECT display_name FROM local_profile WHERE id=?",
                (profile_id,),
            ).fetchone()[0] == "A"
            assert connection.execute(
                "SELECT change_seq FROM local_continuity_state"
            ).fetchone()[0] == 0
        finally:
            connection.close()

        # The poisoned authorizer is gone with the pooled connection cleanup;
        # the next normal write succeeds.
        session = runtime.session()
        try:
            begin_immediate(session)
            session.connection().exec_driver_sql(
                "UPDATE local_profile SET display_name='B' WHERE id=?",
                (profile_id,),
            )
            session.commit()
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 1

        # (b) Managed TEMP capture objects cannot be dropped by ordinary SQL;
        # even if the authorizer is bypassed externally, missing objects make
        # the commit fail and roll back instead of treating capture as zero.
        session = runtime.session()
        try:
            begin_immediate(session)
            session.connection().exec_driver_sql(
                "UPDATE local_profile SET display_name='BAD2' WHERE id=?",
                (profile_id,),
            )
            raw = session.connection().connection.driver_connection
            cursor = raw.cursor()
            try:
                with pytest.raises(sqlite3.DatabaseError):
                    cursor.execute("DROP TABLE temp._wd1_bc_journal")
                # Fault injection outside the normal guard: disable the
                # authorizer, lose the journal object, restore a fresh
                # authorizer, then let real commit integrity verification fail.
                raw.set_authorizer(None)
                cursor.execute("DROP TABLE temp._wd1_bc_journal")
                raw.set_authorizer(business_continuity._make_authorizer(raw))
            finally:
                cursor.close()
            with pytest.raises(continuity.ContinuityStateError):
                session.commit()
        finally:
            session.rollback()
            session.close()
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            assert connection.execute(
                "SELECT display_name FROM local_profile WHERE id=?",
                (profile_id,),
            ).fetchone()[0] == "B"
            assert connection.execute(
                "SELECT change_seq FROM local_continuity_state"
            ).fetchone()[0] == 1
        finally:
            connection.close()

        # Capture registration removed mid-transaction also fails closed.
        session = runtime.session()
        try:
            begin_immediate(session)
            session.connection().exec_driver_sql(
                "UPDATE local_profile SET display_name='BAD3' WHERE id=?",
                (profile_id,),
            )
            raw = session.connection().connection.driver_connection
            business_continuity.forget_connection_capture(raw)
            with pytest.raises(continuity.ContinuityStateError):
                session.commit()
        finally:
            session.rollback()
            session.close()
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            assert connection.execute(
                "SELECT display_name FROM local_profile WHERE id=?",
                (profile_id,),
            ).fetchone()[0] == "B"
            assert connection.execute(
                "SELECT change_seq FROM local_continuity_state"
            ).fetchone()[0] == 1
        finally:
            connection.close()

        # (c) Failure after BEGIN IMMEDIATE in begin_explicit_transaction must
        # roll back the real transaction before releasing the barrier seat.
        session = runtime.session()
        original_begin_explicit = (
            business_continuity.begin_explicit_transaction
        )

        def fail_after_begin(_session):
            raise continuity.ContinuityStateError("injected setup failure")

        with monkeypatch.context() as patch_ctx:
            patch_ctx.setattr(
                business_continuity,
                "begin_explicit_transaction",
                fail_after_begin,
            )
            with pytest.raises(continuity.ContinuityStateError):
                begin_immediate(session)
        session.close()
        barrier = backup_barrier.get_barrier(runtime.data_dir)
        lease = barrier.begin_intent("after-failed-begin")
        try:
            barrier.acquire_exclusive(lease)
        finally:
            lease.release()
        assert business_continuity.begin_explicit_transaction is original_begin_explicit
        assert _raw_state(runtime.db_path)["change_seq"] == 1

        # Real lock was rolled back; next write works and counts once.
        session = runtime.session()
        try:
            begin_immediate(session)
            session.connection().exec_driver_sql(
                "UPDATE local_profile SET display_name='C' WHERE id=?",
                (profile_id,),
            )
            session.commit()
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 2
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            assert connection.execute(
                "SELECT display_name FROM local_profile WHERE id=?",
                (profile_id,),
            ).fetchone()[0] == "C"
        finally:
            connection.close()
    finally:
        runtime.dispose()


def _install_memory_dpapi(monkeypatch):
    vault: dict[bytes, bytes] = {}

    def protect(plaintext: bytes, *_args, **_kwargs) -> bytes:
        token = b"wd1-test-" + os.urandom(32)
        vault[token] = bytes(plaintext)
        return token

    def unprotect(token: bytes, *_args, **_kwargs) -> bytes:
        return vault[bytes(token)]

    monkeypatch.setattr(credentials, "_dpapi_protect", protect)
    monkeypatch.setattr(credentials, "_dpapi_unprotect", unprotect)


def test_ai_config_effective_selection_semantics_and_receipts(
    tmp_path, monkeypatch
):
    _install_memory_dpapi(monkeypatch)
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        seq: list[int] = []

        def record() -> None:
            seq.append(_raw_state(runtime.db_path)["change_seq"])

        record()
        for payload in (
            {},
            {"autoSaveMinutes": 5},
            {"autoSaveMinutes": 10},
            {"autoSaveMinutes": 10},
        ):
            session = runtime.session()
            try:
                desktop_prefs.put_desktop_preferences(
                    desktop_prefs.DesktopPreferencesIn(**payload), session
                )
            finally:
                session.close()
            record()

        for mode in ("light", "dark", "dark"):
            session = runtime.session()
            try:
                current = appearance_service.read_appearance(session)
                appearance_service.update_appearance(
                    session, mode=mode, expected_version=current["version"]
                )
            finally:
                session.close()
            record()

        first_secret = secrets.token_urlsafe(18)
        second_secret = secrets.token_urlsafe(18)
        version = 0
        request_ids = []
        for secret, model, mode in (
            (first_secret, "model-1", "patch"),
            (first_secret, "model-1", "patch"),
            (second_secret, "model-1", "patch"),
            (second_secret, "model-2", "patch"),
            (None, None, "clear"),
        ):
            session = runtime.session()
            try:
                request_id = str(uuid.uuid4())
                request_ids.append(request_id)
                options = dict(
                    expected_ai_config_version=version,
                    credential_root=runtime.credential_root,
                    request_id=request_id,
                )
                if mode == "patch":
                    out = ai_config_service.patch_config(
                        session,
                        base_url="https://config.invalid/v1",
                        secret=secret,
                        secret_provided=True,
                        model=model,
                        **options,
                    )
                else:
                    out = ai_config_service.clear_secret(
                        session, **options
                    )
                version = out.ai_config_version
            finally:
                session.close()
            record()

        # ORM save after all config operations is a separate visible edit.
        session = runtime.session()
        try:
            begin_immediate(session)
            session.query(LocalProfile).one().display_name = "OMEGA"
            session.commit()
        finally:
            session.close()
        record()

        # Initial state plus the reviewer's 13 operation sequence:
        # 0,0,1,1,1,2,2,3,3,3,4,4,5.
        assert seq == [0, 0, 0, 1, 1, 1, 2, 2, 3, 3, 3, 4, 4, 5], seq

        # Historical receipts and versions were retained, not erased or
        # rewritten by semantic projection.
        session = runtime.session()
        try:
            first = ai_config_service.get_operation(
                session, request_id=request_ids[0]
            )
            assert first["result"]["ai_config_version"] == 1
            versions = session.execute(
                text(
                    "SELECT version FROM local_ai_config_versions "
                    "ORDER BY version"
                )
            ).scalars().all()
            assert versions == [1, 2, 3, 4]
            operations = session.execute(
                text("SELECT count(*) FROM local_ai_operations")
            ).scalar_one()
            assert operations == 5
        finally:
            session.close()
    finally:
        runtime.dispose()


SPLIT_CANDIDATE = {
    "group_activity": {
        "theme": "主题",
        "objectives": "目标",
        "preparation": "准备",
        "key_points": "重点",
        "difficult_points": "难点",
        "process": "1. 导入\n2. 观察",
    }
}
SPLIT_RAW = (
    "活动主题：主题\n活动目标：目标\n活动准备：准备\n"
    "活动重点：重点\n活动难点：难点\n活动过程：1. 导入\n2. 观察"
)


def test_ai_task_claim_dispatch_recovery_candidate_and_replay(
    tmp_path, monkeypatch
):
    _install_memory_dpapi(monkeypatch)
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        runtime.launch_id = str(uuid.uuid4())

        session = runtime.session()
        try:
            configured = ai_config_service.patch_config(
                session,
                expected_ai_config_version=0,
                base_url="https://api.example.com/v1",
                model="test-model",
                secret="s3cret",
                secret_provided=True,
                request_id=str(uuid.uuid4()),
                credential_root=runtime.credential_root,
            )
            assert configured.ai_config_version == 1
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 1

        def make_plan(plan_date: date):
            session = runtime.session()
            try:
                plan, created = daily_plan_service.create_or_open(
                    session,
                    plan_date=plan_date,
                    raw_lesson_plan=SPLIT_RAW,
                    adopted_content={
                        "group_activity": {"process": "1. 导入\n2. 观察"},
                        "reflection": "反思",
                    },
                )
                assert created is True
                return plan["id"]
            finally:
                session.close()

        plan_id = make_plan(date(2026, 9, 9))
        assert _raw_state(runtime.db_path)["change_seq"] == 2

        create_request = str(uuid.uuid4())
        session = runtime.session()
        try:
            created_task, created = ai_task_service.create_task(
                session,
                plan_id=plan_id,
                task_type="daily_lesson_split",
                expected_content_version=1,
                target_grade="middle",
                request_id=create_request,
            )
            assert created is True
            task_id = created_task["id"]
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 3

        # Same request replays without a second visible task.
        session = runtime.session()
        try:
            replayed_task, replayed = ai_task_service.create_task(
                session,
                plan_id=plan_id,
                task_type="daily_lesson_split",
                expected_content_version=1,
                target_grade="middle",
                request_id=create_request,
            )
            assert replayed is False
            assert replayed_task["id"] == task_id
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 3

        # Claim is a lease: no business count change.
        claim = ai_task_service.claim_next(
            runtime, now=utc_now(), started_ticks=1
        )
        assert claim is not None and claim.task_id == task_id
        assert _raw_state(runtime.db_path)["change_seq"] == 3

        # First possibly-sent persistent fact must count once; repeat is zero.
        session = runtime.session()
        try:
            marked = ai_task_service.commit_dispatch_mark(
                session, claim, utc_now()
            )
            assert marked is True
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 4
        session = runtime.session()
        try:
            marked_again = ai_task_service.commit_dispatch_mark(
                session, claim, utc_now()
            )
            assert marked_again is False
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 4

        # Restart recovery of a dispatching execution becomes unknown (+1)
        # and a repeat no-op adds zero.
        session = runtime.session()
        try:
            recovered = ai_task_service.recover_on_start(
                session, now=utc_now()
            )
            assert recovered["unknown"] == 1
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 5
        session = runtime.session()
        try:
            again = ai_task_service.recover_on_start(
                session, now=utc_now()
            )
            assert again["unknown"] == 0
            assert again["paused"] == 0
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 5

        # A successful candidate result counts once even with task/execution/
        # attempt state changes in the same commit.
        second_plan = make_plan(date(2026, 9, 10))
        assert _raw_state(runtime.db_path)["change_seq"] == 6
        session = runtime.session()
        try:
            second_task, second_created = ai_task_service.create_task(
                session,
                plan_id=second_plan,
                task_type="daily_lesson_split",
                expected_content_version=1,
                target_grade="middle",
                request_id=str(uuid.uuid4()),
            )
            assert second_created is True
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 7
        claim2 = ai_task_service.claim_next(
            runtime, now=utc_now(), started_ticks=1
        )
        assert claim2 is not None and claim2.task_id == second_task["id"]
        assert _raw_state(runtime.db_path)["change_seq"] == 7
        session = runtime.session()
        try:
            assert ai_task_service.commit_dispatch_mark(
                session, claim2, utc_now()
            )
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 8
        session = runtime.session()
        try:
            finalized = ai_task_service.finalize_success(
                session,
                claim2,
                {
                    "kind": "success",
                    "candidate_text": json.dumps(SPLIT_CANDIDATE),
                },
                utc_now(),
            )
            assert finalized is True
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 9
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            assert connection.execute(
                "SELECT count(*) FROM local_ai_candidates"
            ).fetchone()[0] == 1
            assert connection.execute(
                "SELECT status FROM local_ai_tasks WHERE id=?",
                (second_task["id"],),
            ).fetchone()[0] == "succeeded"
        finally:
            connection.close()
    finally:
        runtime.dispose()


def test_ai_config_selected_version_direct_sql_orm_and_trigger_integrity(
    tmp_path, monkeypatch
):
    _install_memory_dpapi(monkeypatch)
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)

        def patch_model(model: str) -> int:
            session = runtime.session()
            try:
                current = session.execute(
                    text(
                        "SELECT current_config_version "
                        "FROM local_ai_state WHERE profile_id=:p"
                    ),
                    {"p": profile_id},
                ).scalar_one()
                out = ai_config_service.patch_config(
                    session,
                    expected_ai_config_version=int(current or 0),
                    base_url="https://config.invalid/v1",
                    model=model,
                    secret="synthetic-secret",
                    secret_provided=True,
                    request_id=str(uuid.uuid4()),
                    credential_root=runtime.credential_root,
                )
                return int(out.ai_config_version)
            finally:
                session.close()

        assert patch_model("model-2") == 1
        assert patch_model("model-3") == 2
        assert _raw_state(runtime.db_path)["change_seq"] == 2

        def selected_model() -> tuple[int, str]:
            connection = sqlite3.connect(str(runtime.db_path))
            try:
                row = connection.execute(
                    "SELECT c.current_config_version, v.model "
                    "FROM local_ai_state c "
                    "JOIN local_ai_config_versions v "
                    "  ON v.profile_id=c.profile_id "
                    " AND v.version=c.current_config_version "
                    "WHERE c.profile_id=?",
                    (profile_id,),
                ).fetchone()
                assert row is not None
                return int(row[0]), str(row[1])
            finally:
                connection.close()

        # Unselected historical version edit is technical for effective choice.
        session = runtime.session()
        try:
            begin_immediate(session)
            session.connection().exec_driver_sql(
                "UPDATE local_ai_config_versions SET model='legacy' "
                "WHERE profile_id=? AND version=1",
                (profile_id,),
            )
            session.commit()
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 2
        assert selected_model() == (2, "model-3")

        # Direct native SQL edit of the selected version changes effective state.
        session = runtime.session()
        try:
            begin_immediate(session)
            session.connection().exec_driver_sql(
                "UPDATE local_ai_config_versions SET model='model-4' "
                "WHERE profile_id=? AND version=2",
                (profile_id,),
            )
            session.commit()
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 3
        assert selected_model() == (2, "model-4")

        # Direct ORM edit of the selected version also counts once.
        session = runtime.session()
        try:
            begin_immediate(session)
            row = session.get(LocalAIConfigVersion, (profile_id, 2))
            assert row is not None
            row.model = "model-5"
            session.commit()
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 4
        assert selected_model() == (2, "model-5")

        # Cross-table pointer + version edits compare real outer initial and
        # final effective values: final selected config equals initial -> zero.
        session = runtime.session()
        try:
            begin_immediate(session)
            session.connection().exec_driver_sql(
                "UPDATE local_ai_config_versions SET model='model-5' "
                "WHERE profile_id=? AND version=1",
                (profile_id,),
            )
            session.connection().exec_driver_sql(
                "UPDATE local_ai_state SET current_config_version=1 "
                "WHERE profile_id=?",
                (profile_id,),
            )
            session.commit()
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 4
        assert selected_model() == (1, "model-5")

        # Dropping a managed TEMP trigger through the local connection is
        # refused by the authorizer.
        session = runtime.session()
        try:
            begin_immediate(session)
            raw = session.connection().connection.driver_connection
            with pytest.raises(sqlite3.DatabaseError):
                raw.execute("DROP TRIGGER temp._wd1_bc_u_local_profile")
        finally:
            rollback(session)
            session.close()

        # Even a fault bypassing the authorizer (missing TEMP trigger) fails
        # integrity verification at commit and rolls the business change back.
        session = runtime.session()
        try:
            begin_immediate(session)
            raw = session.connection().connection.driver_connection
            raw.set_authorizer(None)
            try:
                raw.execute("DROP TRIGGER temp._wd1_bc_u_local_profile")
            finally:
                raw.set_authorizer(business_continuity._make_authorizer(raw))
            session.connection().exec_driver_sql(
                "UPDATE local_profile SET display_name='POST_FAULT' "
                "WHERE id=?",
                (profile_id,),
            )
            with pytest.raises(continuity.ContinuityStateError):
                session.commit()
        finally:
            rollback(session)
            session.close()
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            assert connection.execute(
                "SELECT display_name FROM local_profile WHERE id=?",
                (profile_id,),
            ).fetchone()[0] == "A"
            assert connection.execute(
                "SELECT change_seq FROM local_continuity_state"
            ).fetchone()[0] == 4
        finally:
            connection.close()

        # The next pooled write rebuilds capture and counts normally.
        session = runtime.session()
        try:
            begin_immediate(session)
            session.connection().exec_driver_sql(
                "UPDATE local_profile SET display_name='RECOVERED' "
                "WHERE id=?",
                (profile_id,),
            )
            session.commit()
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 5
    finally:
        runtime.dispose()
