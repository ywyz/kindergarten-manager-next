"""Backend snapshot progress and weekly validation failure regressions.

Synthetic SQLite/profile fixtures under LocalTestCase only; no real archive,
credential, network, AI or backup file is used.
"""

from __future__ import annotations

import threading
from unittest import mock

from app.local import backup_barrier, backup_validate, profile_service
from app.local.backup_snapshot import SnapshotService
from app.local.normalize import normalize_initialization
from tests.local.support import LocalTestCase, initialize_body


WEEKLY_VALIDATION_MESSAGE = "校验数据库快照（包含周计划历史）"


def _event_index(log, kind: str) -> int:
    for index, (entry_kind, _item) in enumerate(log):
        if entry_kind == kind:
            return index
    raise AssertionError(f"event not found: {kind}")


def _progress_index(log, **fields) -> int:
    for index, (kind, item) in enumerate(log):
        if kind != "progress":
            continue
        if all(getattr(item, field) == value for field, value in fields.items()):
            return index
    raise AssertionError(f"progress not found: {fields}")


class BackupWeeklyProgressTests(LocalTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.runtime = self.make_runtime()
        self.session = self.runtime.session()
        self.addCleanup(self.session.close)
        profile_service.initialize(
            self.session,
            normalize_initialization(**initialize_body()),
        )
        self.session.commit()

    def service(self) -> SnapshotService:
        return SnapshotService(
            self.runtime,
            app_version="0.1.0-test",
            source_identity={"commit": "test", "tree": "test-tree"},
        )

    def test_create_progress_keeps_original_stages_with_explanatory_steps(self) -> None:
        log: list[tuple[str, object]] = []
        original_validate = backup_validate.validate_database
        service = self.service()
        original_resources = service._copy_resources
        original_payload = service._write_payload_zip

        def tracked_validate(*args, **kwargs):
            log.append(("validate_start", None))
            try:
                return original_validate(*args, **kwargs)
            finally:
                log.append(("validate_end", None))

        def tracked_resources(*args, **kwargs):
            log.append(("resources_start", None))
            try:
                return original_resources(*args, **kwargs)
            finally:
                log.append(("resources_end", None))

        def tracked_payload(*args, **kwargs):
            log.append(("payload_start", None))
            return original_payload(*args, **kwargs)

        def progress(item):
            log.append(("progress", item))

        target = self.tmp_root / "progress.kgmbackup"
        with (
            mock.patch.object(
                backup_validate,
                "validate_database",
                side_effect=tracked_validate,
            ),
            mock.patch.object(
                service, "_copy_resources", side_effect=tracked_resources
            ),
            mock.patch.object(
                service, "_write_payload_zip", side_effect=tracked_payload
            ),
        ):
            result = service.create(
                target,
                password=None,
                cancel=threading.Event(),
                progress=progress,
            )
        assert result.verified is True
        assert target.is_file()

        db_copy = _progress_index(log, stage="db", message="复制数据库")
        db_validate = _progress_index(
            log,
            stage="db_validate",
            done=0,
            total=1,
            message=WEEKLY_VALIDATION_MESSAGE,
        )
        validate_start = _event_index(log, "validate_start")
        validate_end = _event_index(log, "validate_end")
        db_complete = _progress_index(
            log,
            stage="db",
            done=1,
            total=1,
            message="数据库快照完成",
        )
        resources_start = _event_index(log, "resources_start")
        resources_end = _event_index(log, "resources_end")
        package_start = _progress_index(
            log,
            stage="package",
            done=0,
            total=1,
            message="生成备份文件",
        )
        payload_start = _event_index(log, "payload_start")
        package_end = _progress_index(
            log,
            stage="package",
            done=1,
            total=1,
            message="备份文件生成完成",
        )
        verify_start = _progress_index(
            log,
            stage="verify",
            done=0,
            total=1,
            message="校验备份",
        )
        verify_done = _progress_index(
            log,
            stage="verify",
            done=1,
            total=1,
            message="校验完成",
        )
        commit = _progress_index(log, stage="commit", message="备份完成")
        assert db_copy < db_validate < validate_start < validate_end < db_complete
        assert db_complete < resources_start < resources_end < package_start
        assert package_start < payload_start < package_end < verify_start
        assert verify_start < verify_done < commit
        assert all(
            entry[0] != "progress" or entry[1].stage != "backup_verify"
            for entry in log
        )

    def test_encrypted_snapshot_keeps_decrypt_and_original_verify_progress(self) -> None:
        progress = []
        target = self.tmp_root / "encrypted-progress.kgmbackup"
        result = self.service().create(
            target,
            password="progress-password",
            cancel=threading.Event(),
            progress=progress.append,
        )
        assert result.verified is True
        assert any(
            item.stage == "decrypt" and item.message == "解密备份"
            for item in progress
        )
        assert any(
            item.stage == "verify"
            and item.done == 0
            and item.total == 1
            and item.message == "校验备份"
            for item in progress
        )
        assert any(
            item.stage == "verify"
            and item.done == 1
            and item.total == 1
            and item.message == "校验完成"
            for item in progress
        )
        assert all(item.stage != "backup_verify" for item in progress)

    def test_validation_failure_preserves_exception_progress_and_stops(self) -> None:
        failure = backup_validate.BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID",
            "raw secret canary dependencies.selected C:\\private\\path",
        )
        failure.weekly_diagnostic = {
            "task_type": "weekly_environment_setup",
            "draft_version": 19,
            "field_path": "dependencies.selected",
        }
        progress = []
        target = self.tmp_root / "failed.kgmbackup"
        with mock.patch.object(
            backup_validate, "validate_database", side_effect=failure
        ):
            with self.assertRaises(backup_validate.BackupValidationError) as raised:
                self.service().create(
                    target,
                    password=None,
                    cancel=threading.Event(),
                    progress=progress.append,
                )
        self.assertIs(raised.exception, failure)
        self.assertEqual(raised.exception.code, "BACKUP_DB_LOGICAL_INVALID")
        self.assertEqual(
            raised.exception.weekly_diagnostic,
            {
                "task_type": "weekly_environment_setup",
                "draft_version": 19,
                "field_path": "dependencies.selected",
            },
        )
        self.assertFalse(target.exists())
        stages = [item.stage for item in progress]
        self.assertIn("db", stages)
        self.assertIn("db_validate", stages)
        self.assertNotIn("package", stages)
        self.assertNotIn("verify", stages)
        self.assertNotIn("commit", stages)
        self.assertTrue(
            any(
                item.stage == "db_validate"
                and item.done == 0
                and item.message == WEEKLY_VALIDATION_MESSAGE
                for item in progress
            )
        )
        self.assertEqual(progress[-1].stage, "db_validate")

    def test_cancel_after_copy_stops_before_database_validation(self) -> None:
        cancel = threading.Event()
        called = []

        def fail_if_called(*args, **kwargs):
            called.append(True)
            raise AssertionError("validation must not run after cancel")

        def progress(item):
            if item.stage == "db_validate":
                cancel.set()

        target = self.tmp_root / "cancelled-validation.kgmbackup"
        with mock.patch.object(
            backup_validate, "validate_database", side_effect=fail_if_called
        ):
            with self.assertRaises(backup_barrier.SnapshotCancelled):
                self.service().create(
                    target,
                    password=None,
                    cancel=cancel,
                    progress=progress,
                )
        self.assertEqual(called, [])
        self.assertFalse(target.exists())

    def test_cancel_during_verify_stops_before_commit(self) -> None:
        cancel = threading.Event()
        progress = []

        def report(item):
            progress.append(item)
            if item.stage == "verify" and item.done == 0:
                cancel.set()

        target = self.tmp_root / "cancelled-verify.kgmbackup"
        with self.assertRaises(backup_barrier.SnapshotCancelled):
            self.service().create(
                target,
                password=None,
                cancel=cancel,
                progress=report,
            )
        self.assertFalse(target.exists())
        self.assertTrue(
            any(
                item.stage == "verify" and item.message == "校验备份"
                for item in progress
            )
        )
        self.assertFalse(any(item.stage == "commit" for item in progress))
