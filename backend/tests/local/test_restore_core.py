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


class ProtectionCleanupGateCase(LocalTestCase):
    """P1-PROTECT-01 gates: protection verify staging must be released.

    Appended 2026-12-23 for P1-CLOSE-01.  Own small _source/_package copies so
    RestoreCoreCase tests are not edited or re-collected.
    """

    def _source(self):
        source_dir = self.tmp_root / "source-data"
        source = self.make_runtime(data_dir=source_dir)
        evidence = seed_existing_runtime(source)
        validate_fixture(source, evidence)
        return source, evidence

    def _package(self, runtime, name: str) -> Path:
        target = self.tmp_root / f"{name}.kgmbackup"
        service = SnapshotService(
            runtime,
            app_version="restore-test",
            source_identity={"app_version": "restore-test"},
        )
        service.create(target, password=None, cancel=threading.Event())
        return target

    def _new_target(self, name: str, *, seed: bool = False):
        runtime = self.make_runtime(data_dir=self.tmp_root / f"{name}-data")
        evidence = seed_existing_runtime(runtime) if seed else None
        return runtime, evidence

    def _work_root(self, runtime) -> Path:
        return Path(runtime.credential_root).parent / "backup-work"

    def _verify_dirs_in(self, root: Path) -> dict:
        root = Path(root)
        if not root.is_dir():
            return {}
        result = {}
        for entry in sorted(root.iterdir(), key=lambda item: item.name):
            if entry.is_dir() and entry.name.startswith("verify-"):
                files = []
                for item in sorted(entry.rglob("*")):
                    if item.is_file():
                        files.append(
                            {
                                "path": item.relative_to(entry).as_posix(),
                                "size": int(item.stat().st_size),
                                "sha256": hashlib.sha256(item.read_bytes()).hexdigest(),
                            }
                        )
                result[entry.name] = files
        return result

    def _verify_dirs(self, runtime) -> dict:
        return self._verify_dirs_in(self._work_root(runtime))
    def _asset_files(self, assets_root: Path):
        from app.local.restore_fs import tree_manifest

        manifest = tree_manifest(Path(assets_root), strict_regular=False)
        return sorted(
            [
                {
                    "path": str(item["path"]),
                    "size": int(item["size"]),
                    "sha256": str(item["sha256"]),
                }
                for item in (manifest.get("entries") or [])
                if item.get("kind") == "file"
            ],
            key=lambda item: item["path"],
        )

    def _sqlite_health(self, db_path: Path) -> dict:
        connection = sqlite3.connect(str(db_path))
        try:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
            violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            revision = connection.execute(
                "SELECT version_num FROM local_alembic_version"
            ).fetchone()[0]
        finally:
            connection.close()
        return {
            "integrity": integrity,
            "foreign_key_violations": violations,
            "revision": revision,
        }

    def _verify_proxy(self, name: str):
        from types import SimpleNamespace

        root = self.tmp_root / f"{name}-verify-env"
        root.mkdir(parents=True, exist_ok=True)
        return SimpleNamespace(
            data_dir=root / "data",
            credential_root=root / "credentials",
        )

    def _verify_package_facts(self, name: str, package: Path) -> dict:
        proxy = self._verify_proxy(name)
        service = SnapshotService(proxy, app_version="restore-test", source_identity={})
        verified = service.verify(package, password=None, cancel=threading.Event())
        try:
            return {
                "database_fingerprint": database_fingerprint(verified.database_path),
                "asset_files": self._asset_files(
                    Path(verified.resources_root) / "observations" / "assets"
                ),
                "source_revision": verified.source_revision,
                "target_revision": verified.target_revision,
            }
        finally:
            service.discard_verified(verified)
    def test_protection_verify_staging_empty_target_normal_control_and_success(self):
        source, evidence = self._source()
        package = self._package(source, "protect-empty")
        target, _ = self._new_target("empty-target")
        self.assertFalse(self._verify_dirs(target))
        before_fp = database_fingerprint(target.db_path)
        sentinel_dir = self.tmp_root / "outside-sentinel"
        sentinel_dir.mkdir()
        sentinel_file = sentinel_dir / "keep.bin"
        sentinel_file.write_bytes(b"outside-sentinel-keep")
        sentinel_sha = hashlib.sha256(sentinel_file.read_bytes()).hexdigest()
        from app.local.restore_fs import ensure_private_dir

        prior_dir = self.tmp_root / "empty-target-data.restore-guard"
        ensure_private_dir(prior_dir)
        ensure_private_dir(prior_dir / ("f" * 32))
        prior_guard = prior_dir / ("f" * 32) / "pre-restore.kgmbackup"
        prior_guard.write_bytes(b"prior-protection-package-bytes")
        prior_sha = hashlib.sha256(prior_guard.read_bytes()).hexdigest()
        foreign_service = SnapshotService(
            target, app_version="restore-test", source_identity={}
        )
        foreign = foreign_service.verify(
            package, password=None, cancel=threading.Event()
        )
        try:
            baseline = self._verify_dirs(target)
            self.assertEqual(set(baseline), {foreign.staging_root.name})
            core = RestoreCore(target, app_version="restore-test")
            operation_id = uuid.uuid4().hex
            preview = core.preview(
                package, None, operation_id=operation_id, cancel=threading.Event()
            )
            after_preview = self._verify_dirs(target)
            preview_verified = core._previews[operation_id].verified
            preview_name = preview_verified.staging_root.name
            self.assertEqual(set(after_preview) - set(baseline), {preview_name})
            preview_files = {item["path"] for item in after_preview[preview_name]}
            self.assertIn("payload.zip", preview_files)
            self.assertIn("extracted/db/kindergarten.db", preview_files)
            self.assertEqual(
                tuple(preview_verified.staging_identity),
                (
                    os.stat(preview_verified.staging_root).st_dev,
                    os.stat(preview_verified.staging_root).st_ino,
                ),
            )
            prepared = core.prepare(preview, cancel=threading.Event())
            self.assertEqual(
                self._verify_dirs(target),
                baseline,
                "prepare did not release its preview verify staging",
            )
            result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
            self.assertEqual(result.state, "installed_retired", result)
            protection_path = Path(result.protection_display_path)
            self.assertTrue(protection_path.is_file())
            facts = self._verify_package_facts("protect-empty-facts", protection_path)
            self.assertEqual(facts["database_fingerprint"], before_fp)
            self.assertEqual(facts["asset_files"], [])
            self.assertEqual(core.reopen().state, "reopened")
            validate_fixture(target, evidence)
            health = self._sqlite_health(target.db_path)
            self.assertEqual(health["integrity"], "ok")
            self.assertEqual(health["foreign_key_violations"], [])
            target.dispose()
            cold = LocalRuntime(target.data_dir, credential_root=target.credential_root)
            cold.prepare()
            try:
                validate_fixture(cold, evidence)
                cold_health = self._sqlite_health(cold.db_path)
                self.assertEqual(cold_health["integrity"], "ok")
                self.assertEqual(cold_health["foreign_key_violations"], [])
            finally:
                cold.dispose()
            self.assertEqual(
                database_fingerprint(target.db_path)["fingerprint_sha256"],
                database_fingerprint(source.db_path)["fingerprint_sha256"],
            )
            self.assertEqual(
                hashlib.sha256(sentinel_file.read_bytes()).hexdigest(), sentinel_sha
            )
            self.assertEqual(
                hashlib.sha256(prior_guard.read_bytes()).hexdigest(), prior_sha
            )
            after_install = self._verify_dirs(target)
            leftover = sorted(set(after_install) - set(baseline))
            self.assertEqual(
                leftover,
                [],
                "install left protection verify staging: "
                f"{leftover}; entries={after_install.get(leftover[0]) if leftover else None}",
            )
            self.assertEqual(
                after_install.get(foreign.staging_root.name),
                baseline[foreign.staging_root.name],
            )
        finally:
            try:
                foreign_service.discard_verified(foreign)
            except Exception:
                pass
    def test_protection_verify_staging_nonempty_target_and_reverse_restore(self):
        source, source_evidence = self._source()
        package = self._package(source, "protect-nonempty")
        target, target_evidence = self._new_target("nonempty-target", seed=True)
        old_fp = database_fingerprint(target.db_path)
        old_assets = self._asset_files(
            Path(target.data_dir) / "observations" / "assets"
        )
        old_revision = target.current_revision
        sentinel_dir = self.tmp_root / "outside-sentinel"
        sentinel_dir.mkdir()
        sentinel_file = sentinel_dir / "keep.bin"
        sentinel_file.write_bytes(b"nonempty-outside-sentinel")
        sentinel_sha = hashlib.sha256(sentinel_file.read_bytes()).hexdigest()
        from app.local.restore_fs import ensure_private_dir

        prior_dir = self.tmp_root / "nonempty-target-data.restore-guard"
        ensure_private_dir(prior_dir)
        ensure_private_dir(prior_dir / ("e" * 32))
        prior_guard = prior_dir / ("e" * 32) / "pre-restore.kgmbackup"
        prior_guard.write_bytes(b"prior-nonempty-protection-package")
        prior_sha = hashlib.sha256(prior_guard.read_bytes()).hexdigest()
        foreign_service = SnapshotService(
            target, app_version="restore-test", source_identity={}
        )
        foreign = foreign_service.verify(
            package, password=None, cancel=threading.Event()
        )
        try:
            baseline = self._verify_dirs(target)
            self.assertEqual(set(baseline), {foreign.staging_root.name})
            core = RestoreCore(target, app_version="restore-test")
            operation_id = uuid.uuid4().hex
            preview = core.preview(
                package, None, operation_id=operation_id, cancel=threading.Event()
            )
            prepared = core.prepare(preview, cancel=threading.Event())
            result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
            self.assertEqual(result.state, "installed_retired", result)
            protection_path = Path(result.protection_display_path)
            self.assertTrue(protection_path.is_file())
            facts = self._verify_package_facts(
                "protect-nonempty-facts", protection_path
            )
            self.assertEqual(facts["database_fingerprint"], old_fp)
            self.assertEqual(facts["asset_files"], old_assets)
            self.assertEqual(core.reopen().state, "reopened")
            validate_fixture(target, source_evidence)
            self.assertEqual(
                database_fingerprint(target.db_path)["fingerprint_sha256"],
                database_fingerprint(source.db_path)["fingerprint_sha256"],
            )
            self.assertNotEqual(
                database_fingerprint(target.db_path)["fingerprint_sha256"],
                old_fp["fingerprint_sha256"],
            )
            reverse, _ = self._new_target("reverse-target")
            reverse_core = RestoreCore(reverse, app_version="restore-test")
            reverse_preview = reverse_core.preview(
                protection_path,
                None,
                operation_id=uuid.uuid4().hex,
                cancel=threading.Event(),
            )
            self.assertTrue(reverse_preview.profile_present)
            reverse_prepared = reverse_core.prepare(
                reverse_preview, cancel=threading.Event()
            )
            reverse_result = reverse_core.install(
                reverse_prepared, hooks=_Hooks(), cancel=threading.Event()
            )
            self.assertEqual(reverse_result.state, "installed_retired", reverse_result)
            self.assertEqual(reverse_core.reopen().state, "reopened")
            validate_fixture(reverse, target_evidence)
            self.assertEqual(database_fingerprint(reverse.db_path), old_fp)
            reverse_health = self._sqlite_health(reverse.db_path)
            self.assertEqual(reverse_health["revision"], old_revision)
            self.assertEqual(reverse_health["integrity"], "ok")
            self.assertEqual(reverse_health["foreign_key_violations"], [])
            reverse.dispose()
            cold = LocalRuntime(
                reverse.data_dir, credential_root=reverse.credential_root
            )
            cold.prepare()
            try:
                validate_fixture(cold, target_evidence)
                self.assertEqual(database_fingerprint(cold.db_path), old_fp)
                cold_health = self._sqlite_health(cold.db_path)
                self.assertEqual(cold_health["integrity"], "ok")
                self.assertEqual(cold_health["foreign_key_violations"], [])
            finally:
                cold.dispose()
            self.assertEqual(
                hashlib.sha256(sentinel_file.read_bytes()).hexdigest(), sentinel_sha
            )
            self.assertEqual(
                hashlib.sha256(prior_guard.read_bytes()).hexdigest(), prior_sha
            )
            after_target = self._verify_dirs(target)
            after_reverse = self._verify_dirs(reverse)
            new_target = sorted(set(after_target) - set(baseline))
            new_reverse = sorted(set(after_reverse) - set(baseline))
            self.assertEqual(
                (new_target, new_reverse),
                ([], []),
                "protection verify staging left behind: "
                f"target={new_target} reverse={new_reverse}",
            )
            self.assertEqual(
                after_target.get(foreign.staging_root.name),
                baseline[foreign.staging_root.name],
            )
        finally:
            try:
                foreign_service.discard_verified(foreign)
            except Exception:
                pass
    def test_protection_verify_staging_cleanup_on_cancel(self):
        source, _ = self._source()
        package = self._package(source, "protect-cancel")
        target, _ = self._new_target("cancel-target")
        baseline = self._verify_dirs(target)
        before_fp = database_fingerprint(target.db_path)
        core = RestoreCore(target, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        preview = core.preview(
            package, None, operation_id=operation_id, cancel=threading.Event()
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        cancel = threading.Event()
        verify_events = []

        def progress(value):
            if value.stage == "verify" and value.done == value.total == 1:
                verify_events.append(value.message_key)
                if len(verify_events) == 2:
                    cancel.set()

        result = core.install(
            prepared, hooks=_Hooks(), cancel=cancel, progress=progress
        )
        self.assertGreaterEqual(len(verify_events), 2, verify_events)
        self.assertEqual(result.state, "canceled", result)
        self.assertEqual(
            database_fingerprint(target.db_path)["fingerprint_sha256"],
            before_fp["fingerprint_sha256"],
        )
        self.assertEqual(
            target.session().execute(
                text("SELECT COUNT(*) FROM local_profile")
            ).scalar_one(),
            0,
        )
        protection_path = operation_paths(
            target, operation_id, create=False
        ).protection_path
        self.assertTrue(protection_path.is_file())
        facts = self._verify_package_facts("cancel-protection", protection_path)
        self.assertEqual(facts["database_fingerprint"], before_fp)
        after = self._verify_dirs(target)
        leftover = sorted(set(after) - set(baseline))
        self.assertEqual(leftover, [], f"cancel left protection verify staging: {leftover}")
    def test_protection_verify_staging_cleanup_on_host_refusal(self):
        source, _ = self._source()
        package = self._package(source, "protect-host-refuse")
        target, _ = self._new_target("host-refuse-target")
        baseline = self._verify_dirs(target)
        before_fp = database_fingerprint(target.db_path)
        core = RestoreCore(target, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        preview = core.preview(
            package, None, operation_id=operation_id, cancel=threading.Event()
        )
        prepared = core.prepare(preview, cancel=threading.Event())

        class _RefusingHooks(_Hooks):
            def wait_host_idle(self, cancel) -> bool:
                return False

        result = core.install(
            prepared, hooks=_RefusingHooks(), cancel=threading.Event()
        )
        self.assertEqual(result.state, "failed_keep_old", result)
        self.assertIn("RESTORE_QUIESCE_FAILED", result.warnings)
        self.assertEqual(
            database_fingerprint(target.db_path)["fingerprint_sha256"],
            before_fp["fingerprint_sha256"],
        )
        protection_path = operation_paths(
            target, operation_id, create=False
        ).protection_path
        self.assertTrue(protection_path.is_file())
        facts = self._verify_package_facts("host-refuse-protection", protection_path)
        self.assertEqual(facts["database_fingerprint"], before_fp)
        after = self._verify_dirs(target)
        leftover = sorted(set(after) - set(baseline))
        self.assertEqual(
            leftover, [], f"host refusal left protection verify staging: {leftover}"
        )
    def test_protection_verification_failure_keeps_old_and_protection(self):
        source, _ = self._source()
        package = self._package(source, "protect-verify-fail")
        target, _ = self._new_target("verify-fail-target")
        baseline = self._verify_dirs(target)
        before_fp = database_fingerprint(target.db_path)
        core = RestoreCore(target, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        preview = core.preview(
            package, None, operation_id=operation_id, cancel=threading.Event()
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        paths = operation_paths(target, operation_id, create=False)
        real_verify = SnapshotService.verify

        def failing_verify(self_service, path, **kwargs):
            if Path(path) == paths.protection_path:
                raise RuntimeError("injected protection verification failure")
            return real_verify(self_service, path, **kwargs)

        with mock.patch.object(SnapshotService, "verify", failing_verify):
            result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        self.assertEqual(result.state, "failed_keep_old", result)
        self.assertIn("RESTORE_PROTECTION_FAILED", result.warnings, result.warnings)
        self.assertEqual(
            database_fingerprint(target.db_path)["fingerprint_sha256"],
            before_fp["fingerprint_sha256"],
        )
        self.assertTrue(paths.protection_path.is_file())
        facts = self._verify_package_facts(
            "verify-fail-protection", paths.protection_path
        )
        self.assertEqual(facts["database_fingerprint"], before_fp)
        after = self._verify_dirs(target)
        self.assertEqual(after, baseline, f"verify failure left staging: {sorted(set(after)-set(baseline))}")
    def test_protection_release_when_protection_journal_write_fails(self):
        source, _ = self._source()
        package = self._package(source, "protect-journal-fail")
        target, _ = self._new_target("journal-fail-target")
        baseline = self._verify_dirs(target)
        before_fp = database_fingerprint(target.db_path)
        core = RestoreCore(target, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        preview = core.preview(
            package, None, operation_id=operation_id, cancel=threading.Event()
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        real_set_phase = restore_journal.set_phase
        injected = []

        def failing_set_phase(paths, journal, phase, **kwargs):
            if phase == "protection_ready" and not injected:
                injected.append(phase)
                raise OSError("injected protection journal failure")
            return real_set_phase(paths, journal, phase, **kwargs)

        with mock.patch.object(restore_journal, "set_phase", failing_set_phase):
            result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        self.assertEqual(injected, ["protection_ready"])
        self.assertEqual(result.state, "failed_keep_old", result)
        self.assertEqual(
            database_fingerprint(target.db_path)["fingerprint_sha256"],
            before_fp["fingerprint_sha256"],
        )
        paths = operation_paths(target, operation_id, create=False)
        self.assertTrue(paths.protection_path.is_file())
        facts = self._verify_package_facts(
            "journal-fail-protection", paths.protection_path
        )
        self.assertEqual(facts["database_fingerprint"], before_fp)
        after = self._verify_dirs(target)
        leftover = sorted(set(after) - set(baseline))
        self.assertEqual(
            leftover, [], f"journal failure left protection verify staging: {leftover}"
        )
    def test_protection_release_failure_refuses_switch_and_keeps_protection(self):
        source, _ = self._source()
        package = self._package(source, "protect-release-fail")
        target, _ = self._new_target("release-fail-target")
        baseline = self._verify_dirs(target)
        before_fp = database_fingerprint(target.db_path)
        core = RestoreCore(target, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        preview = core.preview(
            package, None, operation_id=operation_id, cancel=threading.Event()
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        paths = operation_paths(target, operation_id, create=False)
        real_discard = SnapshotService.discard_verified
        release_calls = []

        def failing_discard(self_service, snapshot):
            if Path(snapshot.path) == paths.protection_path:
                release_calls.append(Path(snapshot.staging_root).name)
                raise RuntimeError("injected protection verify release failure")
            return real_discard(self_service, snapshot)

        with mock.patch.object(SnapshotService, "discard_verified", failing_discard):
            result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        self.assertTrue(
            release_calls,
            "install did not attempt to release the protection verify result",
        )
        self.assertEqual(result.state, "failed_keep_old", result)
        self.assertTrue(
            result.warnings
            and any(str(item).startswith("RESTORE_") for item in result.warnings),
            result.warnings,
        )
        self.assertEqual(
            database_fingerprint(target.db_path)["fingerprint_sha256"],
            before_fp["fingerprint_sha256"],
        )
        self.assertEqual(
            target.session().execute(
                text("SELECT COUNT(*) FROM local_profile")
            ).scalar_one(),
            0,
        )
        self.assertTrue(paths.protection_path.is_file())
        facts = self._verify_package_facts(
            "release-fail-protection", paths.protection_path
        )
        self.assertEqual(facts["database_fingerprint"], before_fp)
        scene = self._verify_dirs(target)
        self.assertIn(
            release_calls[0],
            scene,
            "failed release must preserve the unremoved verify staging as scene",
        )
        scene_before = scene[release_calls[0]]
        reentered = RestoreCore(target, app_version="restore-test")
        second_preview = reentered.preview(
            package,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        second_prepared = reentered.prepare(
            second_preview, cancel=threading.Event()
        )
        second_result = reentered.install(
            second_prepared, hooks=_Hooks(), cancel=threading.Event()
        )
        self.assertEqual(second_result.state, "installed_retired", second_result)
        after_reentry = self._verify_dirs(target)
        self.assertEqual(
            after_reentry.get(release_calls[0]),
            scene_before,
            "re-entry must not auto-reclaim the preserved failed-operation scene",
        )
    def test_protection_verify_staging_cleanup_busy_refusal(self):
        source, _ = self._source()
        package = self._package(source, "protect-busy")
        target, _ = self._new_target("busy-target")
        baseline = self._verify_dirs(target)
        core = RestoreCore(target, app_version="restore-test")
        operation_id = uuid.uuid4().hex
        preview = core.preview(
            package, None, operation_id=operation_id, cancel=threading.Event()
        )
        prepared = core.prepare(preview, cancel=threading.Event())
        entered = threading.Event()
        release = threading.Event()

        class _BlockingHooks(_Hooks):
            def wait_host_idle(self, cancel) -> bool:
                entered.set()
                release.wait(30)
                return not cancel.is_set()

        results = []

        def run_first():
            results.append(
                core.install(prepared, hooks=_BlockingHooks(), cancel=threading.Event())
            )

        thread = threading.Thread(target=run_first, daemon=True)
        thread.start()
        try:
            self.assertTrue(entered.wait(30), "first install did not reach quiesce")
            with pytest.raises(RestoreFailure) as busy:
                core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
            self.assertEqual(busy.value.code, "RESTORE_BUSY")
        finally:
            release.set()
            thread.join(60)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].state, "installed_retired", results[0])
        after = self._verify_dirs(target)
        leftover = sorted(set(after) - set(baseline))
        self.assertEqual(leftover, [], f"busy install left verify staging: {leftover}")
    def test_protection_verify_staging_cleanup_crash_after_quiesced(self):
        source, _ = self._source()
        package = self._package(source, "protect-crash")
        root = self.tmp_root / "crash-protect"
        data_dir = root / "data"
        credential_root = root / "credentials"
        root.mkdir(parents=True, exist_ok=True)
        pre = LocalRuntime(data_dir, credential_root=credential_root)
        pre.prepare()
        try:
            before_fp = database_fingerprint(pre.db_path)
            before_revision = pre.current_revision
        finally:
            pre.dispose()
        work_root = credential_root.parent / "backup-work"
        guard_root = root / "data.restore-guard"
        operation_id = uuid.uuid4().hex
        spec = {
            "data_dir": str(data_dir),
            "credential_root": str(credential_root),
            "package": str(package),
            "operation_id": operation_id,
            "fault_stage": "after_quiesced",
            "result_file": str(root / "result.json"),
        }
        spec_path = root / "spec.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        completed = subprocess.run(
            [sys.executable, "-m", "tests.local.restore_worker", str(spec_path)],
            capture_output=True,
            text=True,
            timeout=600,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2])},
        )
        self.assertEqual(
            completed.returncode,
            70,
            (completed.returncode, completed.stdout, completed.stderr),
        )
        protection_path = guard_root / operation_id / "pre-restore.kgmbackup"
        self.assertTrue(protection_path.is_file())
        protection_sha = hashlib.sha256(protection_path.read_bytes()).hexdigest()
        crash_dirs = self._verify_dirs_in(work_root)
        work_root.mkdir(parents=True, exist_ok=True)
        unknown = work_root / ("verify-" + "c" * 24)
        unknown.mkdir()
        (unknown / "keep.bin").write_bytes(b"unknown-verify-dir")
        prior = (
            guard_root / ("d" * 32) / "pre-restore.kgmbackup"
        )
        prior.parent.mkdir(parents=True, exist_ok=True)
        prior.write_bytes(b"prior-crash-protection-package")
        prior_sha = hashlib.sha256(prior.read_bytes()).hexdigest()
        runtime = LocalRuntime(data_dir, credential_root=credential_root)
        runtime.prepare()
        try:
            self.assertEqual(
                (runtime.restore_notice or {}).get("state"),
                "failed_keep_old",
                runtime.restore_notice,
            )
            self.assertEqual(
                database_fingerprint(runtime.db_path)["fingerprint_sha256"],
                before_fp["fingerprint_sha256"],
            )
            self.assertEqual(runtime.current_revision, before_revision)
            self.assertEqual(
                runtime.session().execute(
                    text("SELECT COUNT(*) FROM local_profile")
                ).scalar_one(),
                0,
            )
            health = self._sqlite_health(runtime.db_path)
            self.assertEqual(health["integrity"], "ok")
            self.assertEqual(health["foreign_key_violations"], [])
        finally:
            runtime.dispose()
        self.assertEqual(
            hashlib.sha256(protection_path.read_bytes()).hexdigest(), protection_sha
        )
        self.assertEqual(
            hashlib.sha256(prior.read_bytes()).hexdigest(), prior_sha
        )
        self.assertEqual((unknown / "keep.bin").read_bytes(), b"unknown-verify-dir")
        facts = self._verify_package_facts("crash-protection", protection_path)
        self.assertEqual(facts["database_fingerprint"], before_fp)
        cold = LocalRuntime(data_dir, credential_root=credential_root)
        cold.prepare()
        try:
            self.assertEqual(
                database_fingerprint(cold.db_path)["fingerprint_sha256"],
                before_fp["fingerprint_sha256"],
            )
            self.assertEqual(cold.current_revision, before_revision)
            self.assertEqual(
                cold.session().execute(
                    text("SELECT COUNT(*) FROM local_profile")
                ).scalar_one(),
                0,
            )
            cold_health = self._sqlite_health(cold.db_path)
            self.assertEqual(cold_health["integrity"], "ok")
            self.assertEqual(cold_health["foreign_key_violations"], [])
        finally:
            cold.dispose()
        after_dirs = self._verify_dirs_in(work_root)
        self.assertEqual(
            set(after_dirs),
            {unknown.name},
            "crash before switch left protection verify staging: "
            f"crash_dirs={sorted(crash_dirs)} after={sorted(after_dirs)} "
            f"entries={after_dirs.get(sorted(set(after_dirs) - {unknown.name})[0]) if sorted(set(after_dirs) - {unknown.name}) else None}",
        )