"""Host schedule policy: save-path generation bump and stale-error clearing.

Synthetic in-memory stores stand in for the DPAPI secret store and the schedule
file.  No real credential, folder, package or network is involved.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import backup_chain as bc
import maintenance_host as mh


class _MemoryScheduleStore:
    def __init__(self):
        self.schedule = bc.BackupSchedule()
        self.saves = 0

    def load(self):
        return self.schedule

    def save(self, schedule):
        self.schedule = schedule
        self.saves += 1


class _MemorySecretStore:
    def __init__(self, password: str | None = None):
        self.password = password
        self.error_code: str | None = None

    def status(self):
        if self.password is None:
            return {"available": False, "reason": "missing"}
        return {"available": True}

    def save(self, password):
        if not isinstance(password, str) or not password:
            raise RuntimeError("empty")
        self.password = password
        return self.status()

    def clear(self):
        self.password = None

    def load(self):
        if self.error_code is not None:
            err = RuntimeError(self.error_code)
            err.code = self.error_code
            err.message = self.error_code
            raise err
        if self.password is None:
            err = RuntimeError("missing")
            err.code = "BACKUP_SCHEDULE_PASSWORD_MISSING"
            err.message = "missing"
            raise err
        return self.password


def _host(schedule, secret):
    with TemporaryDirectory() as root:
        return mh.MaintenanceHost(
            schedule_store=schedule,
            schedule_secret_store=secret,
            webdav_store=object(),
            webdav_work_root=Path(root) / "work",
        )


class HostSchedulePolicyTests(unittest.TestCase):
    def test_first_save_assigns_a_policy_generation(self):
        schedule = _MemoryScheduleStore()
        secret = _MemorySecretStore()
        host = _host(schedule, secret)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        host.register_schedule_folder(folder.name, "合成目录")
        folder_id = next(iter(host._schedule_folders))
        result = host.set_backup_schedule(
            {
                "enabled": True,
                "destination": "local",
                "folder_id": folder_id,
                "local_time": "02:00",
                "interval_hours": 6,
                "password": "synthetic-password",
            }
        )
        self.assertTrue(result["ok"], result)
        self.assertTrue(schedule.schedule.policy_generation)
        self.assertEqual(schedule.schedule.interval_hours, 6)

    def test_saving_a_new_password_bumps_the_generation(self):
        schedule = _MemoryScheduleStore()
        secret = _MemorySecretStore("old-password")
        schedule.schedule = bc.BackupSchedule.from_record(
            {
                "version": bc.SCHEDULE_VERSION,
                "enabled": True,
                "destination": "local",
                "policy_generation": "gen-1",
                "last_success_policy": "gen-1",
            }
        )
        host = _host(schedule, secret)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        host.register_schedule_folder(folder.name, "合成目录")
        folder_id = next(iter(host._schedule_folders))
        host.set_backup_schedule(
            {
                "enabled": True,
                "destination": "local",
                "folder_id": folder_id,
                "local_time": "02:00",
                "interval_hours": 2,
                "password": "new-synthetic-password",
            }
        )
        self.assertNotEqual(schedule.schedule.policy_generation, "gen-1")
        self.assertFalse(schedule.schedule.incremental_compatible())

    def test_switching_to_plaintext_bumps_the_generation_and_clears_secret(self):
        schedule = _MemoryScheduleStore()
        secret = _MemorySecretStore("old-password")
        schedule.schedule = bc.BackupSchedule.from_record(
            {
                "version": bc.SCHEDULE_VERSION,
                "enabled": True,
                "destination": "local",
                "policy_generation": "gen-1",
                "last_success_policy": "gen-1",
                "encrypted": True,
            }
        )
        host = _host(schedule, secret)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        host.register_schedule_folder(folder.name, "合成目录")
        folder_id = next(iter(host._schedule_folders))
        host.set_backup_schedule(
            {
                "enabled": True,
                "destination": "local",
                "folder_id": folder_id,
                "local_time": "02:00",
                "interval_hours": 2,
                "encrypted": False,
                "explicit_plaintext": True,
            }
        )
        self.assertFalse(schedule.schedule.encrypted)
        self.assertNotEqual(schedule.schedule.policy_generation, "gen-1")
        self.assertIsNone(secret.password, "plaintext switch drops the password")

    def test_a_successful_save_clears_a_stale_error_notice(self):
        schedule = _MemoryScheduleStore()
        secret = _MemorySecretStore("synthetic-password")
        schedule.schedule = bc.BackupSchedule.from_record(
            {
                "version": bc.SCHEDULE_VERSION,
                "enabled": True,
                "destination": "local",
                "policy_generation": "gen-1",
                "last_error": "BACKUP_PASSWORD_REQUIRED",
                "failure_count": 3,
                "retry_after_at": "2026-11-29T10:00:00Z",
            }
        )
        host = _host(schedule, secret)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        host.register_schedule_folder(folder.name, "合成目录")
        folder_id = next(iter(host._schedule_folders))
        result = host.set_backup_schedule(
            {
                "enabled": True,
                "destination": "local",
                "folder_id": folder_id,
                "local_time": "02:00",
                "interval_hours": 2,
                "encrypted": True,
            }
        )
        self.assertTrue(result["ok"], result)
        self.assertIsNone(schedule.schedule.last_error)
        self.assertEqual(schedule.schedule.failure_count, 0)
        self.assertIsNone(schedule.schedule.retry_after_at)

    def test_interval_days_is_still_accepted_from_an_older_page(self):
        schedule = _MemoryScheduleStore()
        secret = _MemorySecretStore("synthetic-password")
        host = _host(schedule, secret)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        host.register_schedule_folder(folder.name, "合成目录")
        folder_id = next(iter(host._schedule_folders))
        host.set_backup_schedule(
            {
                "enabled": True,
                "destination": "local",
                "folder_id": folder_id,
                "local_time": "02:00",
                "interval_days": 3,
                "password": "synthetic-password",
            }
        )
        self.assertEqual(schedule.schedule.interval_hours, 72)

    def test_legacy_nextcloud_destination_can_be_paused_or_adjusted(self):
        for store_available in (True, False):
            schedule = _MemoryScheduleStore()
            secret = _MemorySecretStore("synthetic-password")
            schedule.schedule = bc.BackupSchedule.from_record(
                {
                    "version": bc.SCHEDULE_VERSION,
                    "enabled": True,
                    "destination": "nextcloud",
                    "local_time": "02:00",
                    "interval_hours": 2,
                    "encrypted": True,
                }
            )
            host = _host(schedule, secret)
            host.nextcloud_store = object() if store_available else None
            result = host.set_backup_schedule(
                {
                    "enabled": False,
                    "destination": "nextcloud",
                    "local_time": "03:30",
                    "interval_hours": 4,
                }
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(schedule.schedule.destination, "nextcloud")
            self.assertFalse(schedule.schedule.enabled)
            self.assertEqual(schedule.schedule.local_time, "03:30")
            self.assertEqual(schedule.schedule.interval_hours, 4)
            self.assertEqual(secret.password, "synthetic-password")

    def test_new_nextcloud_destination_is_retired(self):
        schedule = _MemoryScheduleStore()
        secret = _MemorySecretStore("synthetic-password")
        host = _host(schedule, secret)
        host.nextcloud_store = object()
        with self.assertRaises(mh.MaintenanceHostError) as caught:
            host.set_backup_schedule(
                {
                    "enabled": True,
                    "destination": "nextcloud",
                    "local_time": "02:00",
                    "interval_hours": 2,
                    "password": "synthetic-password",
                }
            )
        self.assertEqual(caught.exception.code, "BACKUP_SCHEDULE_TARGET_RETIRED")
        self.assertEqual(schedule.schedule.destination, "local")

    def test_nextcloud_is_rejected_as_a_destination_name_when_invalid(self):

        schedule = _MemoryScheduleStore()
        secret = _MemorySecretStore("synthetic-password")
        host = _host(schedule, secret)
        host.nextcloud_store = object()
        with self.assertRaises(mh.MaintenanceHostError) as caught:
            host.set_backup_schedule(
                {
                    "enabled": True,
                    "destination": "dropbox",
                    "local_time": "02:00",
                    "interval_hours": 2,
                }
            )
        self.assertEqual(caught.exception.code, "BACKUP_SCHEDULE_INVALID")


if __name__ == "__main__":
    unittest.main()
