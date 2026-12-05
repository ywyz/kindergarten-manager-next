"""B2 restore core tests over real SQLite, WAL and managed images.

The heavy business fixture is reused read-only from the independent fixture
session; these tests add only restore-specific source roots and assertions.
"""

from __future__ import annotations

import json
import hashlib
import os
import sqlite3
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from unittest import mock

import pytest
from sqlalchemy import select, text

from app.local import (
    ai_config_service,
    ai_portable_backup,
    backup_fs,
    config_service,
    config_tokens,
    credentials,
    observation_service,
    restore_group,
    weekly_plan_service,
    restore_journal,
)
from app.local.backup_snapshot import SnapshotService
from app.local.errors import LocalDatabaseStateError, LocalValidationError
from app.local.models import (
    LocalProfile,
    LocalSettings,
    LocalWeeklyPlan,
    LocalWeeklyPlanConfirmation,
)
from app.local.restore_fs import atomic_write_json, operation_paths
from app.local.restore_recovery import resolve_startup_restore
from app.local.restore_service import RestoreCore
from app.local.restore_types import MaintenanceHooks, RestoreFailure
from app.local.runtime import LocalRuntime
from tests.local.backup_fixture_support import (
    database_fingerprint,
    resource_fingerprint,
    seed_existing_runtime,
    validate_fixture,
)
from app.local.weekly_plan_tokens import scope_hash
from tests.local.support import LocalTestCase


class _Hooks(MaintenanceHooks):
    def wait_host_idle(self, cancel) -> bool:
        return not cancel.is_set()

    def stop_transport(self) -> bool:
        return True


class RestoreCoreCase(LocalTestCase):
    def _source(self):
        source_dir = self.tmp_root / "source-data"
        source = self.make_runtime(data_dir=source_dir)
        evidence = seed_existing_runtime(source)
        validate_fixture(source, evidence)
        return source, evidence

    def _package(
        self,
        runtime,
        name: str,
        *,
        password: str | None = None,
        ai_portable: dict | None = None,
    ) -> Path:
        target = self.tmp_root / f"{name}.kgmbackup"
        service = SnapshotService(
            runtime,
            app_version="restore-test",
            source_identity={"app_version": "restore-test"},
        )
        kwargs = {}
        if ai_portable is not None:
            kwargs["ai_portable"] = ai_portable
        service.create(
            target,
            password=password,
            cancel=threading.Event(),
            **kwargs,
        )
        return target

    def _portable_section(self, runtime, password: str) -> dict:
        connection = sqlite3.connect(
            f"{runtime.db_path.as_uri()}?mode=ro", uri=True
        )
        try:
            state = connection.execute(
                "SELECT profile_id, database_uuid FROM local_ai_state LIMIT 1"
            ).fetchone()
        finally:
            connection.close()
        assert state is not None
        section = ai_portable_backup.build_section(
            db_path=runtime.db_path,
            profile_id=str(state[0]),
            database_uuid=str(state[1]),
            credential_root=runtime.credential_root,
            password=password,
        )
        assert section is not None
        return section

    def test_refreshed_weekly_basis_survives_full_restore(self):
        source, _evidence = self._source()
        session = source.session()
        try:
            settings = session.get(LocalSettings, "singleton")
            plan = session.scalars(select(LocalWeeklyPlan)).one()
            term_id = plan.term_id
            change = {
                "kind": "term_update",
                "term_id": term_id,
                "name": "冬季学期",
                "start_date": "2026-11-01",
                "end_date": "2026-11-30",
            }
            preview = config_service.preview(
                session,
                expected_config_version=settings.config_version,
                change=change,
            )
            config_service.apply(
                session,
                request_id=str(uuid.uuid4()),
                expected_config_version=settings.config_version,
                change=change,
                preview_token=preview["preview_token"],
            )
            session.expire_all()
            saved = weekly_plan_service.save_draft(
                session,
                profile_id=plan.profile_id,
                request_id=str(uuid.uuid4()),
                plan_id=plan.id,
                expected_draft_version=plan.current_draft_version,
                patch={"theme": "恢复后保留"},
            )
            refresh = weekly_plan_service.refresh_preview(
                session,
                runtime=source,
                profile_id=plan.profile_id,
                launch_id="restore-r03",
                session_scope_hash=scope_hash("restore-r03"),
                plan_id=plan.id,
                expected_draft_version=saved["draft"]["version"],
            )
            refreshed = weekly_plan_service.refresh_sources(
                session,
                runtime=source,
                profile_id=plan.profile_id,
                launch_id="restore-r03",
                session_scope_hash=scope_hash("restore-r03"),
                request_id=str(uuid.uuid4()),
                plan_id=plan.id,
                expected_draft_version=saved["draft"]["version"],
                preview_token=refresh["preview_token"],
            )
            target = weekly_plan_service.confirmation_preview(
                session,
                runtime=source,
                profile_id=plan.profile_id,
                launch_id="restore-r03",
                session_scope_hash=scope_hash("restore-r03"),
                plan_id=plan.id,
                expected_draft_version=refreshed["draft"]["version"],
            )
            weekly_plan_service.confirm(
                session,
                runtime=source,
                profile_id=plan.profile_id,
                launch_id="restore-r03",
                session_scope_hash=scope_hash("restore-r03"),
                request_id=str(uuid.uuid4()),
                plan_id=plan.id,
                expected_draft_version=refreshed["draft"]["version"],
                context_token=target["preview_token"],
                ack_missing=True,
                ack_stale=True,
                note=None,
            )
        finally:
            session.close()
        package = self._package(source, "refreshed-weekly")
        target_runtime = self.make_runtime(data_dir=self.tmp_root / "refreshed-target")
        core = RestoreCore(target_runtime, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        restored_preview = core.preview(
            package,
            None,
            operation_id=operation_id,
            cancel=threading.Event(),
        )
        prepared = core.prepare(restored_preview, cancel=threading.Event())
        result = core.install(
            prepared, hooks=_Hooks(), cancel=threading.Event()
        )
        assert result.state == "installed_retired", result
        assert core.reopen().state == "reopened"
        session = target_runtime.session()
        try:
            confirmation = session.scalars(
                select(LocalWeeklyPlanConfirmation).order_by(
                    LocalWeeklyPlanConfirmation.version.desc()
                )
            ).first()
            snapshot = confirmation.snapshot_json
            assert snapshot["content"]["theme"] == "恢复后保留"
            assert snapshot["date_range"] == {
                "start": "2026-09-01",
                "end": "2026-09-06",
            }
        finally:
            session.close()

    def test_preview_prepare_install_reopen_preserves_business(self):
        source, evidence = self._source()
        package = self._package(source, "full")
        target = self.make_runtime(data_dir=self.tmp_root / "target-data")
        old_session = target.session()
        assert old_session.execute(text("SELECT 1")).scalar_one() == 1
        core = RestoreCore(target, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        preview = core.preview(
            package,
            None,
            operation_id=operation_id,
            cancel=threading.Event(),
        )
        assert preview.profile_present is True
        assert preview.profile_name
        prepared = core.prepare(preview, cancel=threading.Event())
        assert prepared.resource_count == len(evidence.resources["files"])
        result = core.install(
            prepared,
            hooks=_Hooks(),
            cancel=threading.Event(),
        )
        assert result.state == "installed_retired", result
        assert result.old_group_preserved is True
        assert Path(result.protection_display_path).is_file()
        with pytest.raises(Exception):
            old_session.execute(text("SELECT 1"))
        reopened = core.reopen()
        assert reopened.state == "reopened", reopened
        assert target.current_revision is not None
        session = target.session()
        try:
            config = ai_config_service.get_config(
                session, credential_root=target.credential_root
            )
            assert config.configured is True
            assert config.ready is True
        finally:
            session.close()
        validate_fixture(target, evidence)
        assert database_fingerprint(target.db_path) == database_fingerprint(
            source.db_path
        )
        assert resource_fingerprint(target.data_dir) == resource_fingerprint(
            source.data_dir
        )

    def test_empty_target_and_empty_protection_package(self):
        empty = self.make_runtime(data_dir=self.tmp_root / "empty-source")
        empty_package = self._package(empty, "empty-protection")
        source, _ = self._source()
        package = self._package(source, "nonempty")

        empty_preview = RestoreCore(empty, app_version="restore-test").preview(
            empty_package,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        assert empty_preview.profile_present is False

        target = self.make_runtime(data_dir=self.tmp_root / "empty-target")
        core = RestoreCore(target, app_version="restore-test")
        preview = core.preview(
            package,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        assert preview.profile_present is True
        prepared = core.prepare(preview, cancel=threading.Event())
        result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert result.state == "installed_retired", result
        assert Path(result.protection_display_path).is_file()
        # The automatic protection of the empty target is itself a valid
        # ordinary package and can be restored through the same entry.
        protection_path = Path(result.protection_display_path)
        SnapshotService(target, app_version="restore-test", source_identity={}).verify(
            protection_path,
            password=None,
            cancel=threading.Event(),
        )
        assert core.reopen().state == "reopened"
        assert target.session().execute(
            text("SELECT COUNT(*) FROM local_profile")
        ).scalar_one() == 1

        again = self.make_runtime(data_dir=self.tmp_root / "protection-target")
        core_again = RestoreCore(again, app_version="restore-test")
        protection_preview = core_again.preview(
            protection_path,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        assert protection_preview.profile_present is False
        protection_prepared = core_again.prepare(
            protection_preview, cancel=threading.Event()
        )
        protection_result = core_again.install(
            protection_prepared, hooks=_Hooks(), cancel=threading.Event()
        )
        assert protection_result.state == "installed_retired"
        assert core_again.reopen().state == "reopened"
        assert again.session().execute(
            text("SELECT COUNT(*) FROM local_profile")
        ).scalar_one() == 0

    def test_legacy_0_1_0_snapshot_restores_under_1_0_0(self):
        source, _ = self._source()
        package = self.tmp_root / "legacy-0.1.0.kgmbackup"
        SnapshotService(
            source,
            app_version="0.1.0",
            source_identity={"app_version": "0.1.0"},
        ).create(
            package,
            password=None,
            cancel=threading.Event(),
        )
        target = self.make_runtime(data_dir=self.tmp_root / "legacy-target")
        core = RestoreCore(target, app_version="1.0.0")
        preview = core.preview(
            package,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        assert preview.app_version == "0.1.0"
        assert preview.profile_present is True
        prepared = core.prepare(preview, cancel=threading.Event())
        result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert result.state == "installed_retired", result
        assert core.reopen().state == "reopened"
        assert target.session().execute(
            text("SELECT COUNT(*) FROM local_profile")
        ).scalar_one() == 1

    def test_retired_engine_cannot_reconnect_after_close(self):
        runtime = self.make_runtime(data_dir=self.tmp_root / "retire-data")
        old_session = runtime.session()
        assert old_session.execute(text("SELECT 1")).scalar_one() == 1
        runtime.close_engine_keep_lock()
        with pytest.raises(Exception):
            old_session.execute(text("SELECT 1"))
        runtime.reopen_after_restore()
        assert runtime.session().execute(text("SELECT 1")).scalar_one() == 1

    def test_retired_engine_guard_runs_before_sqlite_creates_file(self):
        runtime = self.make_runtime(data_dir=self.tmp_root / "retire-gap")
        old_session = runtime.session()
        runtime.close_engine_keep_lock()
        runtime.db_path.unlink()
        with pytest.raises(Exception):
            old_session.execute(text("SELECT 1"))
        assert runtime.db_path.exists() is False

    def test_partial_old_move_rolls_back_on_startup_without_mixing(self):
        source, _ = self._source()
        package = self._package(source, "partial")
        data_dir = self.tmp_root / "partial-target"
        target = self.make_runtime(data_dir=data_dir)
        core = RestoreCore(target, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        preview = core.preview(
            package,
            None,
            operation_id=operation_id,
            cancel=threading.Event(),
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        record = core._prepared[operation_id]  # test-only introspection
        paths = record.paths
        target.close_engine_keep_lock()
        old_group = restore_group.capture_old_group(paths)
        journal = restore_journal.new_journal(
            operation_id=operation_id,
            package={"sha256": prepared.package_sha256},
        )
        journal = restore_journal.set_phase(
            paths, journal, "switching", old=old_group, new=record.new_group
        )
        for name in restore_group.DB_COMPONENTS:
            restore_group.move_live_component_to_old(paths, name)
        journal = restore_journal.write_journal(paths, journal)

        notice = resolve_startup_restore(target)
        assert notice is not None
        assert notice["state"] == "rolled_back"
        target.reopen_after_restore()
        assert target.session().execute(
            text("SELECT COUNT(*) FROM local_profile")
        ).scalar_one() == 0
        assert not restore_group.live_assets_path(paths).exists()

    def test_wrong_password_retries_and_same_operation_is_idempotent(self):
        source, _ = self._source()
        package = self.tmp_root / "secret.kgmbackup"
        SnapshotService(
            source,
            app_version="restore-test",
            source_identity={"app_version": "restore-test"},
        ).create(
            package,
            password="correct horse",
            cancel=threading.Event(),
        )
        target = self.make_runtime(data_dir=self.tmp_root / "secret-target")
        core = RestoreCore(target, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        with pytest.raises(RestoreFailure) as wrong:
            core.preview(
                package,
                "wrong",
                operation_id=operation_id,
                cancel=threading.Event(),
            )
        assert wrong.value.code == "WRONG_PASSWORD"
        assert wrong.value.retryable is True
        first = core.preview(
            package,
            "correct horse",
            operation_id=operation_id,
            cancel=threading.Event(),
        )
        second = core.preview(
            package,
            "correct horse",
            operation_id=operation_id,
            cancel=threading.Event(),
        )
        assert second.preview_id == first.preview_id
        assert second.package_sha256 == first.package_sha256

    def test_cancel_before_first_live_change_keeps_old_profile(self):
        source, _ = self._source()
        package = self._package(source, "cancel")
        target = self.make_runtime(data_dir=self.tmp_root / "cancel-target")
        core = RestoreCore(target, app_version="restore-test")
        preview = core.preview(
            package,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        cancel = threading.Event()
        cancel.set()
        result = core.install(prepared, hooks=_Hooks(), cancel=cancel)
        assert result.state == "canceled", result
        assert target.session().execute(
            text("SELECT COUNT(*) FROM local_profile")
        ).scalar_one() == 0

    def test_protection_failure_does_not_switch(self):
        source, _ = self._source()
        package = self._package(source, "protection-fail")
        target = self.make_runtime(data_dir=self.tmp_root / "protection-fail-target")
        core = RestoreCore(target, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        preview = core.preview(
            package,
            None,
            operation_id=operation_id,
            cancel=threading.Event(),
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        paths = operation_paths(target, operation_id, create=False)
        paths.protection_path.write_bytes(b"occupied")
        result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert result.state == "failed_keep_old", result
        # The protection refusal is its own fixed, actionable code (the host
        # shows it verbatim and an ordinary retry is the next action); it must
        # never collapse into a generic install failure.
        assert "RESTORE_PROTECTION_FAILED" in result.warnings, result.warnings
        assert target.session().execute(
            text("SELECT COUNT(*) FROM local_profile")
        ).scalar_one() == 0

    def test_reopen_refuses_missing_installed_database(self):
        runtime = self.make_runtime(data_dir=self.tmp_root / "missing-data")
        runtime.close_engine_keep_lock()
        runtime.db_path.unlink()
        with pytest.raises(LocalDatabaseStateError) as refused:
            runtime.reopen_after_restore()
        assert refused.value.code == "LOCAL_RESTORE_REOPEN_FAILED"

    def test_missing_credential_material_degrades_ai_only(self):
        source, _ = self._source()
        package = self._package(source, "missing-credential")
        target = self.make_runtime(
            data_dir=self.tmp_root / "missing-credential-target",
            credential_root=self.tmp_root / "other-credentials",
        )
        core = RestoreCore(target, app_version="restore-test")
        preview = core.preview(
            package,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        assert preview.credential_configured is True
        assert preview.credential_ready is False
        assert "credential_unavailable" in preview.warnings
        prepared = core.prepare(preview, cancel=threading.Event())
        result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert result.state == "installed_retired"
        # The legacy package carried no portable key, so completion must say
        # the key still needs re-entry instead of reporting a full recovery.
        assert "credential_unavailable" in result.warnings
        assert core.reopen().state == "reopened"
        session = target.session()
        try:
            config = ai_config_service.get_config(
                session, credential_root=target.credential_root
            )
            assert config.configured is True
            assert config.ready is False
            assert session.execute(
                text("SELECT COUNT(*) FROM local_profile")
            ).scalar_one() == 1
        finally:
            session.close()

    def test_same_machine_portable_restore_keeps_the_existing_dpapi_key(self):
        source, _ = self._source()
        password = "synthetic-same-machine-password"
        section = self._portable_section(source, password)
        package = self._package(
            source,
            "portable-same-machine",
            password=password,
            ai_portable=section,
        )
        before = {
            str(path.relative_to(source.credential_root))
            for path in source.credential_root.rglob("*.dpapi")
        }
        assert before
        target = self.make_runtime(
            data_dir=self.tmp_root / "portable-same-machine-target",
            credential_root=source.credential_root,
        )
        core = RestoreCore(target, app_version="restore-test")
        preview = core.preview(
            package,
            password,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        assert preview.credential_portable is True
        assert preview.credential_ready is True
        prepared = core.prepare(preview, cancel=threading.Event())
        result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert result.state == "installed_retired", result
        # The same-machine key already opens the same secret: it is kept, not
        # rotated, and no other credential/master key is touched.
        after = {
            str(path.relative_to(source.credential_root))
            for path in source.credential_root.rglob("*.dpapi")
        }
        assert after == before
        assert "ai_key_reseal_failed" not in result.warnings
        assert core.reopen().state == "reopened"

    def test_opted_in_portable_ai_key_is_resealed_for_the_target_machine(self):
        source, _ = self._source()
        password = "synthetic-portable-password"
        section = self._portable_section(source, password)
        expected_secret = ai_portable_backup.open_section(
            section, password=password
        )
        package = self._package(
            source,
            "portable-ai",
            password=password,
            ai_portable=section,
        )
        target = self.make_runtime(
            data_dir=self.tmp_root / "portable-ai-target",
            credential_root=self.tmp_root / "portable-ai-credentials",
        )
        core = RestoreCore(target, app_version="restore-test")
        preview = core.preview(
            package,
            password,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        assert preview.credential_portable is True
        # A portable package must not be presented as a legacy package that
        # requires re-entry before the restore has even run.
        assert "credential_unavailable" not in preview.warnings
        prepared = core.prepare(preview, cancel=threading.Event())
        result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert result.state == "installed_retired", result
        assert "credential_unavailable" not in result.warnings, result.warnings
        assert "ai_key_reseal_failed" not in result.warnings, result.warnings
        assert core.reopen().state == "reopened"
        session = target.session()
        try:
            state = session.execute(
                text(
                    "SELECT profile_id, database_uuid, current_config_version "
                    "FROM local_ai_state LIMIT 1"
                )
            ).mappings().one()
            credential = session.execute(
                text(
                    "SELECT c.id, c.key_id, c.nonce, c.ciphertext "
                    "FROM local_ai_credentials c "
                    "JOIN local_ai_config_versions v "
                    "  ON v.profile_id = c.profile_id AND v.credential_id = c.id "
                    "WHERE v.profile_id = :profile AND v.version = :version"
                ),
                {
                    "profile": state["profile_id"],
                    "version": state["current_config_version"],
                },
            ).mappings().one()
            store = credentials.CredentialStore(
                target.credential_root, state["database_uuid"]
            )
            master = store.load_master_key(credential["key_id"])
            restored = store.decrypt_secret(
                master,
                credentials.SavedSecret(
                    key_id=credential["key_id"],
                    nonce=bytes(credential["nonce"]),
                    ciphertext=bytes(credential["ciphertext"]),
                ),
                state["profile_id"],
                credential["id"],
            )
            assert restored == expected_secret
        finally:
            session.close()

    def _crash_restore(self, stage: str, *, expect_profile: int) -> None:
        source, _ = self._source()
        package = self._package(source, f"crash-{stage}")
        root = self.tmp_root / f"crash-{stage}"
        data_dir = root / "data"
        credential_root = root / "credentials"
        spec = {
            "data_dir": str(data_dir),
            "credential_root": str(credential_root),
            "package": str(package),
            "operation_id": uuid.uuid4().hex,
            "fault_stage": stage,
            "result_file": str(root / "result.json"),
        }
        root.mkdir(parents=True, exist_ok=True)
        spec_path = root / "spec.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        # A whole-suite run is slower than an isolated one; the worker itself
        # is bounded, so a generous timeout keeps a slow machine from looking
        # like a worker that "returned 0" instead of killing itself.
        completed = subprocess.run(
            [sys.executable, "-m", "tests.local.restore_worker", str(spec_path)],
            capture_output=True,
            text=True,
            timeout=600,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2])},
        )
        assert completed.returncode == 70, (
            completed.returncode,
            completed.stdout,
            completed.stderr,
        )
        recovered = LocalRuntime(data_dir, credential_root=credential_root)
        recovered.prepare()
        try:
            count = recovered.session().execute(
                text("SELECT COUNT(*) FROM local_profile")
            ).scalar_one()
            assert count == expect_profile
        finally:
            recovered.dispose()

    def test_real_process_kill_after_quiesced_keeps_old(self):
        self._crash_restore("after_quiesced", expect_profile=0)

    def test_real_process_kill_after_old_db_main_keeps_old(self):
        self._crash_restore("after_old_db_main", expect_profile=0)

    def test_real_process_kill_after_installed_journal_keeps_new(self):
        self._crash_restore("after_installed_journal", expect_profile=1)

    def test_real_process_kill_after_terminal_journal_keeps_new(self):
        self._crash_restore("after_terminal_journal", expect_profile=1)

    def test_real_process_kill_after_new_assets_rolls_back_old(self):
        self._crash_restore("after_new_assets", expect_profile=0)

    def test_real_process_kill_after_new_db_rolls_back_old(self):
        self._crash_restore("after_new_db", expect_profile=0)

    def test_cancel_after_first_change_does_not_fake_cancel(self):
        source, _ = self._source()
        package = self._package(source, "late-cancel")
        target = self.make_runtime(data_dir=self.tmp_root / "late-cancel-target")
        cancel = threading.Event()

        def fault(stage: str) -> None:
            if stage == "after_old_db_main":
                cancel.set()

        core = RestoreCore(
            target, app_version="restore-test", fault_injector=fault
        )
        preview = core.preview(
            package,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        result = core.install(prepared, hooks=_Hooks(), cancel=cancel)
        assert result.state == "installed_retired", result
        assert core.reopen().state == "reopened"
        assert target.session().execute(
            text("SELECT COUNT(*) FROM local_profile")
        ).scalar_one() == 1

    def test_in_process_failure_after_old_move_rolls_back_and_archives(self):
        source, _ = self._source()
        package = self._package(source, "rollback-archive")
        target = self.make_runtime(data_dir=self.tmp_root / "rollback-archive-target")

        def fault(stage: str) -> None:
            if stage == "after_old_db_main":
                raise RuntimeError("injected after old move")

        core = RestoreCore(
            target, app_version="restore-test", fault_injector=fault
        )
        preview = core.preview(
            package,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert result.state == "failed_keep_old", result
        assert result.reopen_required is False
        assert target.prepared is True
        assert target.session().execute(
            text("SELECT COUNT(*) FROM local_profile")
        ).scalar_one() == 0
        paths = operation_paths(target, result.operation_id, create=False)
        assert restore_journal.read_journal(paths) is None
        assert restore_journal.read_receipt(paths, result.operation_id) is not None

    def test_repeat_install_returns_original_result_without_second_switch(self):
        source, _ = self._source()
        package = self._package(source, "idempotent")
        target = self.make_runtime(data_dir=self.tmp_root / "idempotent-target")
        core = RestoreCore(target, app_version="restore-test")
        preview = core.preview(
            package,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        first = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert first.state == "installed_retired", first
        second = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert second == first
        assert core.reopen().state == "reopened"
        session = target.session()
        try:
            profile = session.scalars(select(LocalProfile)).one()
            observation_service.create_observation(
                session,
                profile_id=profile.id,
                request_id=uuid.uuid4().hex,
                record_type="public",
                payload={
                    "observation_date": "2026-09-18",
                    "subjects": [{"name": "重放后新写"}],
                    "environment": "积木区",
                },
            )
            session.commit()
            after = session.execute(
                text("SELECT COUNT(*) FROM local_observation_records")
            ).scalar_one()
        finally:
            session.close()
        third = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert third == first
        assert target.session().execute(
            text("SELECT COUNT(*) FROM local_observation_records")
        ).scalar_one() == after

    def test_postrename_exception_uses_actual_group_to_rollback_old(self):
        source, _ = self._source()
        package = self._package(source, "postrename")
        current = database_fingerprint(source.db_path)
        session = source.session()
        try:
            profile = session.scalars(select(LocalProfile)).one()
            observation_service.create_observation(
                session,
                profile_id=profile.id,
                request_id=uuid.uuid4().hex,
                record_type="public",
                payload={
                    "observation_date": "2026-09-19",
                    "subjects": [{"name": "改名失败前写入"}],
                    "environment": "积木区",
                },
            )
            session.commit()
        finally:
            session.close()
        expected_old = database_fingerprint(source.db_path)
        core = RestoreCore(source, app_version="restore-test")
        preview = core.preview(
            package,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        actual_move = restore_group.move_live_component_to_old
        injected = {"done": False}

        def move_then_fail(paths, name):
            actual_move(paths, name)
            if not injected["done"]:
                injected["done"] = True
                raise OSError("injected after actual rename")

        with mock.patch.object(
            restore_group,
            "move_live_component_to_old",
            side_effect=move_then_fail,
        ):
            result = core.install(
                prepared, hooks=_Hooks(), cancel=threading.Event()
            )
        assert injected["done"] is True
        assert result.state == "failed_keep_old", result
        assert source.session().execute(
            text("SELECT COUNT(*) FROM local_profile")
        ).scalar_one() == 1
        assert database_fingerprint(source.db_path) == expected_old
        assert expected_old != current

    def test_credential_root_inside_assets_is_refused_before_switch(self):
        first = self.make_runtime(data_dir=self.tmp_root / "credential-overlap")
        seed_existing_runtime(first)
        package = self._package(first, "credential-overlap-package")
        area = backup_fs.PrivateWorkArea(
            first.data_dir / "observations" / "assets" / "nested-credentials",
            "keys",
        )
        area.__enter__()
        try:
            nested = area.path
            for source_file in first.credential_root.rglob("*.dpapi"):
                target = nested / source_file.relative_to(first.credential_root)
                fd = area.create_file(target)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(source_file.read_bytes())
                    handle.flush()
                    os.fsync(handle.fileno())
            area.detach()
        finally:
            if not area._closed:
                area.detach()
        first.dispose()
        runtime = LocalRuntime(
            self.tmp_root / "credential-overlap",
            credential_root=nested,
        )
        runtime.prepare()
        self.addCleanup(runtime.dispose)
        before = database_fingerprint(runtime.db_path)
        credentials_before = {
            str(path.relative_to(nested)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in nested.rglob("*.dpapi")
        }
        assert credentials_before
        core = RestoreCore(runtime, app_version="restore-test")
        preview = core.preview(
            package,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        assert preview.credential_ready is True
        prepared = core.prepare(preview, cancel=threading.Event())
        result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert result.state == "failed_keep_old", result
        assert any("CREDENTIAL" in item or "OVERLAP" in item for item in result.warnings)
        assert database_fingerprint(runtime.db_path) == before
        credentials_after = {
            str(path.relative_to(nested)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in nested.rglob("*.dpapi")
        }
        assert credentials_after == credentials_before

    def test_cancel_completed_preview_retires_staging_and_rejects_late_prepare(self):
        source, _ = self._source()
        package = self._package(source, "cancel-preview")
        target = self.make_runtime(data_dir=self.tmp_root / "cancel-preview-target")
        core = RestoreCore(target, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        preview = core.preview(
            package,
            None,
            operation_id=operation_id,
            cancel=threading.Event(),
        )
        staging = core._previews[operation_id].verified.staging_root
        result = core.cancel(operation_id)
        assert result.accepted is True and result.state == "canceled"
        assert not staging.exists()
        with pytest.raises(RestoreFailure) as refused:
            core.prepare(preview, cancel=threading.Event())
        assert refused.value.code == "RESTORE_OPERATION_CANCELED"

    def test_cancel_prepared_retires_own_work_and_rejects_late_install(self):
        source, _ = self._source()
        package = self._package(source, "cancel-prepared")
        target = self.make_runtime(data_dir=self.tmp_root / "cancel-prepared-target")
        core = RestoreCore(target, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        preview = core.preview(
            package,
            None,
            operation_id=operation_id,
            cancel=threading.Event(),
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        paths = operation_paths(target, operation_id, create=False)
        result = core.cancel(operation_id)
        assert result.accepted is True and result.state == "canceled"
        assert not paths.operation_dir.exists()
        with pytest.raises(RestoreFailure) as refused:
            core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert refused.value.code == "RESTORE_OPERATION_CANCELED"

    def test_receipt_archive_preserves_true_result_state(self):
        runtime = self.make_runtime(data_dir=self.tmp_root / "receipt-state")
        for phase in ("installed", "rolled_back", "failed_keep_old", "canceled"):
            operation_id = uuid.uuid4().hex
            paths = operation_paths(runtime, operation_id, create=True)
            journal = restore_journal.new_journal(
                operation_id=operation_id,
                package={"sha256": "0" * 64},
            )
            journal = restore_journal.set_phase(paths, journal, phase)
            terminal = restore_journal.terminal_journal(paths, journal)
            receipt = restore_journal.write_receipt(paths, terminal)
            assert receipt["result_state"] == phase
            restore_journal.archive_terminal(paths, terminal)
            archived = restore_journal.read_receipt(paths, operation_id)
            assert archived is not None
            assert archived["result_state"] == phase
            assert restore_journal.read_journal(paths) is None

    def test_config_preview_key_rotates(self):
        payload = {"v": 1, "exp": 2**31 - 1}
        token = config_tokens.sign_preview_token(payload)
        assert config_tokens.verify_preview_token(token) == payload
        config_tokens.rotate_key()
        with pytest.raises(LocalValidationError):
            config_tokens.verify_preview_token(token)

    def test_terminal_journal_new_write_survives_two_restarts_and_replay(self):
        source, _ = self._source()
        package = self._package(source, "normal-write")
        data_dir = self.tmp_root / "write-target"
        target = self.make_runtime(data_dir=data_dir)
        core = RestoreCore(target, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        preview = core.preview(
            package,
            None,
            operation_id=operation_id,
            cancel=threading.Event(),
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert result.state == "installed_retired", result
        assert core.reopen().state == "reopened"
        paths = operation_paths(target, operation_id, create=False)
        assert restore_journal.read_journal(paths) is None
        receipt = restore_journal.read_receipt(paths, operation_id)
        assert receipt is not None and receipt["terminal"] is True

        session = target.session()
        try:
            profile = session.scalars(select(LocalProfile)).one()
            before = session.execute(
                text("SELECT COUNT(*) FROM local_observation_records")
            ).scalar_one()
            observation_service.create_observation(
                session,
                profile_id=profile.id,
                request_id=uuid.uuid4().hex,
                record_type="public",
                payload={
                    "observation_date": "2026-09-17",
                    "subjects": [{"name": "恢复后新写"}],
                    "environment": "积木区",
                },
            )
            session.commit()
            after = session.execute(
                text("SELECT COUNT(*) FROM local_observation_records")
            ).scalar_one()
        finally:
            session.close()
        assert after == before + 1
        target.dispose()

        # First fresh process.
        first = LocalRuntime(data_dir, credential_root=target.credential_root)
        first.prepare()
        try:
            assert first.session().execute(
                text("SELECT COUNT(*) FROM local_observation_records")
            ).scalar_one() == after
        finally:
            first.dispose()

        # Replay a stale active journal for the same completed operation after
        # normal writes already exist; the terminal receipt must win.
        atomic_write_json(
            paths.journal_path,
            receipt,
            replace=True,
            private_parent=False,
        )
        second = LocalRuntime(data_dir, credential_root=target.credential_root)
        second.prepare()
        try:
            assert second.session().execute(
                text("SELECT COUNT(*) FROM local_observation_records")
            ).scalar_one() == after
        finally:
            second.dispose()

        # Second fresh process; replay must not have installed a rollback.
        third = LocalRuntime(data_dir, credential_root=target.credential_root)
        third.prepare()
        try:
            assert third.session().execute(
                text("SELECT COUNT(*) FROM local_observation_records")
            ).scalar_one() == after
        finally:
            third.dispose()
