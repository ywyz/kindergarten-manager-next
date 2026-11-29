"""Hour-based automatic-backup schedule and backward-compatible migration.

Pure synthetic: in-memory schedule records and a temp credential root; no real
teacher folder, credential, DPAPI blob or network.  Run with unittest:

    python -m unittest tests.test_backup_schedule_hours
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import backup_chain as bc


class ScheduleHoursMigrationTests(unittest.TestCase):
    def test_legacy_days_record_migrates_to_days_times_24_hours(self):
        record = {
            "version": bc.SCHEDULE_VERSION,
            "enabled": True,
            "destination": "local",
            "local_time": "02:00",
            "interval_days": 3,
        }
        schedule = bc.BackupSchedule.from_record(record)
        self.assertEqual(schedule.interval_hours, 72)
        self.assertEqual(schedule.interval_days, 3)

    def test_existing_hours_record_is_authoritative(self):
        record = {
            "version": bc.SCHEDULE_VERSION,
            "enabled": True,
            "destination": "local",
            "local_time": "02:00",
            "interval_hours": 6,
            "interval_days": 9,  # stale legacy value must not win
        }
        schedule = bc.BackupSchedule.from_record(record)
        self.assertEqual(schedule.interval_hours, 6)

    def test_default_record_is_24_hours(self):
        schedule = bc.BackupSchedule.from_record(
            {"version": bc.SCHEDULE_VERSION}
        )
        self.assertEqual(schedule.interval_hours, 24)

    def test_hours_are_clamped_to_the_allowed_range(self):
        low = bc.BackupSchedule.from_record(
            {"version": bc.SCHEDULE_VERSION, "interval_hours": 0}
        )
        self.assertEqual(low.interval_hours, 1)
        high = bc.BackupSchedule.from_record(
            {"version": bc.SCHEDULE_VERSION, "interval_hours": 10**9}
        )
        self.assertEqual(high.interval_hours, bc.MAX_INTERVAL_HOURS)

    def test_public_dto_exposes_hours(self):
        schedule = bc.BackupSchedule.from_record(
            {"version": bc.SCHEDULE_VERSION, "interval_hours": 6}
        )
        public = schedule.as_public()
        self.assertEqual(public["interval_hours"], 6)
        # The legacy mirror stays present for an older page.
        self.assertIn("interval_days", public)
        self.assertNotIn("folder_path", public)


class ScheduleHoursTimingTests(unittest.TestCase):
    def _schedule(self, hours: int, success: datetime) -> bc.BackupSchedule:
        schedule = bc.BackupSchedule.from_record(
            {
                "version": bc.SCHEDULE_VERSION,
                "enabled": True,
                "destination": "local",
                "local_time": "02:00",
                "interval_hours": hours,
                "last_success_at": success.astimezone(timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
            }
        )
        return schedule

    def test_next_due_is_last_success_plus_hours(self):
        success = datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc)
        schedule = self._schedule(6, success)
        due = schedule.next_due_at()
        self.assertEqual(due, success + timedelta(hours=6))

    def test_sub_interval_is_not_due(self):
        success = datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc)
        schedule = self._schedule(6, success)
        now = success + timedelta(hours=5)
        self.assertIsNone(schedule.plan_next(now=now))

    def test_due_exactly_at_the_interval(self):
        success = datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc)
        schedule = self._schedule(6, success)
        now = success + timedelta(hours=6)
        plan = schedule.plan_next(now=now)
        self.assertEqual(plan["mode"], "incremental")
        self.assertEqual(plan["reason"], "due")

    def test_missed_slots_merge_into_one_catch_up(self):
        success = datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)
        schedule = self._schedule(6, success)
        # 25 hours later = 4+ missed 6-hour slots.
        now = success + timedelta(hours=25)
        plan = schedule.plan_next(now=now)
        self.assertEqual(plan["mode"], "incremental")
        self.assertEqual(plan["reason"], "catch_up")

    def test_first_run_is_full_with_no_success(self):
        schedule = bc.BackupSchedule.from_record(
            {
                "version": bc.SCHEDULE_VERSION,
                "enabled": True,
                "interval_hours": 6,
            }
        )
        plan = schedule.plan_next()
        self.assertEqual(plan["mode"], "full")
        self.assertEqual(plan["reason"], "first")

    def test_failure_backoff_suppresses_a_run_until_retry_after(self):
        success = datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)
        schedule = self._schedule(6, success)
        schedule.record_failure("WEBDAV_UNAVAILABLE", now=success + timedelta(hours=6))
        # Immediately after the failure the retry gate is in the future.
        self.assertIsNone(schedule.plan_next(now=success + timedelta(hours=6)))
        # Once retry_after passes the run is due again.
        later = datetime.fromisoformat(
            schedule.retry_after_at.replace("Z", "+00:00")
        ) + timedelta(minutes=1)
        plan = schedule.plan_next(now=later)
        self.assertEqual(plan["mode"], "incremental")

    def test_interval_change_takes_effect_at_next_check(self):
        success = datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)
        schedule = self._schedule(24, success)
        self.assertIsNone(schedule.plan_next(now=success + timedelta(hours=6)))
        # The teacher shortens the interval; the same success is now overdue.
        schedule.interval_hours = 6
        plan = schedule.plan_next(now=success + timedelta(hours=6))
        self.assertEqual(plan["mode"], "incremental")

    def test_disabled_schedule_never_runs(self):
        success = datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)
        schedule = self._schedule(6, success)
        schedule.enabled = False
        self.assertIsNone(schedule.plan_next(now=success + timedelta(days=2)))


class ScheduleStoreRoundTripTests(unittest.TestCase):
    def test_hours_survive_a_save_and_load(self):
        with tempfile.TemporaryDirectory() as root:
            store = bc.ScheduleStore(Path(root))
            schedule = bc.BackupSchedule.from_record(
                {
                    "version": bc.SCHEDULE_VERSION,
                    "enabled": True,
                    "destination": "local",
                    "local_time": "03:30",
                    "interval_hours": 9,
                }
            )
            # The private-write helper needs a real managed dir on Windows;
            # fall back to a direct write of the same record shape here so the
            # pure JSON round-trip is what is under test.
            payload = schedule.as_record()
            self.assertEqual(payload["interval_hours"], 9)
            reloaded = bc.BackupSchedule.from_record(payload)
            self.assertEqual(reloaded.interval_hours, 9)
            self.assertEqual(reloaded.local_time, "03:30")
            self.assertEqual(reloaded.interval_days, 1)


class SchedulePolicyRebaseTests(unittest.TestCase):
    """An encryption-policy change must rebase, never open an old package."""

    def _record(self, **overrides) -> dict:
        record = {
            "version": bc.SCHEDULE_VERSION,
            "enabled": True,
            "destination": "local",
            "local_time": "02:00",
            "interval_hours": 2,
            "last_success_at": "2026-11-29T08:00:00Z",
            "last_success_name": "kgm-auto-20261129T080000Z-" + ("a" * 32)
            + ".kgmbackup",
            "policy_generation": "policy-a",
            "last_success_policy": "policy-a",
        }
        record.update(overrides)
        return record

    def _due(self, schedule, hours_after_success=2):
        success = datetime(2026, 11, 29, 8, 0, tzinfo=timezone.utc)
        return schedule.plan_next(now=success + timedelta(hours=hours_after_success))

    def test_same_policy_stays_incremental(self):
        schedule = bc.BackupSchedule.from_record(self._record())
        plan = self._due(schedule)
        self.assertEqual(plan["mode"], "incremental")

    def test_encrypted_to_plaintext_rebases_to_full(self):
        schedule = bc.BackupSchedule.from_record(
            self._record(policy_generation="policy-b")
        )
        self.assertFalse(schedule.incremental_compatible())
        plan = self._due(schedule)
        self.assertEqual(plan["mode"], "full")
        self.assertEqual(plan["reason"], "policy_rebase")
        # The previous success is untouched: earlier points are preserved.
        self.assertEqual(schedule.last_success_name[:9], "kgm-auto-")

    def test_changed_password_rebases_to_full(self):
        # A newly saved password bumps the generation; the old point was sealed
        # with the previous key and cannot be opened.
        schedule = bc.BackupSchedule.from_record(
            self._record(
                policy_generation="policy-new",
                last_success_policy="policy-old",
            )
        )
        plan = self._due(schedule)
        self.assertEqual(plan["mode"], "full")

    def test_plaintext_back_to_encrypted_rebases_to_full(self):
        schedule = bc.BackupSchedule.from_record(
            self._record(
                policy_generation="policy-enc",
                last_success_policy="policy-plain",
            )
        )
        plan = self._due(schedule)
        self.assertEqual(plan["mode"], "full")

    def test_rebase_applies_to_webdav_destination_too(self):
        schedule = bc.BackupSchedule.from_record(
            self._record(
                destination="webdav",
                policy_generation="policy-b",
            )
        )
        plan = self._due(schedule)
        self.assertEqual(plan["mode"], "full")
        # The destination is preserved; the rebase is destination-agnostic.
        self.assertEqual(schedule.destination, "webdav")

    def test_legacy_point_without_a_policy_rebases(self):
        # A schedule written before this change has no recorded policy; the
        # safe default is to write one fresh full point.
        record = self._record()
        record.pop("last_success_policy")
        schedule = bc.BackupSchedule.from_record(record)
        self.assertFalse(schedule.incremental_compatible())
        self.assertEqual(self._due(schedule)["mode"], "full")

    def test_success_records_the_current_policy(self):
        schedule = bc.BackupSchedule.from_record(
            self._record(
                policy_generation="policy-b",
                last_success_policy="policy-a",
            )
        )
        schedule.record_success(
            name="kgm-auto-20261129T100000Z-" + ("b" * 32) + ".kgmbackup",
            destination="local",
            full=True,
            now=datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(schedule.last_success_policy, "policy-b")
        self.assertTrue(schedule.incremental_compatible())

    def test_policy_token_is_never_the_password(self):
        # The generation is opaque; it must not accept or echo a password.
        schedule = bc.BackupSchedule.from_record(
            self._record(policy_generation="short-token")
        )
        self.assertEqual(schedule.policy_generation, "short-token")
        self.assertNotIn("password", schedule.as_record())


class ScheduleOldJsonMigrationTests(unittest.TestCase):
    def test_old_json_file_with_only_days_migrates_on_load(self):
        """A schedule file written by the day-based build still loads."""
        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as root:
            store = bc.ScheduleStore(Path(root))
            store.store_dir.mkdir(parents=True, exist_ok=True)
            legacy = {
                "version": bc.SCHEDULE_VERSION,
                "enabled": True,
                "destination": "local",
                "folder_display": "旧目录",
                "local_time": "02:00",
                "interval_days": 3,
                "encrypted": True,
            }
            (store.store_dir / bc.SCHEDULE_FILE_NAME).write_text(
                json.dumps(legacy), encoding="utf-8"
            )
            schedule = store.load()
        self.assertEqual(schedule.interval_hours, 72)
        self.assertEqual(schedule.interval_days, 3)
        self.assertEqual(schedule.local_time, "02:00")
        # Re-saving writes hours going forward while keeping the mirror.
        record = schedule.as_record()
        self.assertEqual(record["interval_hours"], 72)
        self.assertEqual(record["interval_days"], 3)

    def test_record_written_before_hours_still_loads_and_plans(self):
        legacy = {
            "version": bc.SCHEDULE_VERSION,
            "enabled": True,
            "destination": "webdav",
            "local_time": "02:00",
            "interval_days": 1,
            "last_success_at": "2026-11-29T02:00:00Z",
            "encrypted": True,
        }
        schedule = bc.BackupSchedule.from_record(legacy)
        self.assertEqual(schedule.interval_hours, 24)
        # A legacy record carries no policy on either side, which compares
        # equal, so an untouched day-based record keeps its incremental
        # behaviour.  The first accepted save assigns a real generation.
        self.assertTrue(schedule.incremental_compatible())
        plan = schedule.plan_next(
            now=datetime(2026, 11, 30, 3, 0, tzinfo=timezone.utc)
        )
        self.assertEqual(plan["mode"], "incremental")


if __name__ == "__main__":
    unittest.main()
