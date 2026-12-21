"""Local-only weekly backup diagnostic details: synthetic regression tests.

Covers strict three-key filtering, keyword-only weekly_diagnostic input,
index-bound local detail persistence, restart/legacy compatibility, tamper
rejection, retention eviction, clear/rebind isolation, corrupt JSON recovery,
and that details never enter recent_events or the four-field feedback shape.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from app.diagnostics_contract import ERROR_CODES
from app.local import diagnostics as diagnostics_module
from app.local.diagnostics import (
    DiagnosticsStore,
    MAX_AGE_DAYS,
    MAX_STORED_EVENTS,
    MAX_STORE_FILE_BYTES,
    normalize_weekly_diagnostic,
)
from app.local.feedback import FeedbackDiagnosticsEvent

VALID_LOCAL = {
    "task_type": "weekly_environment_setup",
    "draft_version": 3,
    "field_path": "dependencies.selected",
}
VALID_WEBDAV = {
    "task_type": "weekly_materials_generate",
    "draft_version": 7,
    "field_path": "dependencies.selected",
}
STORE_FILE = "diagnostics-events.json"
EVENT_KEYS = {"event_type", "time", "result", "error_code"}
DETAIL_KEYS = {
    "event_index",
    "event_type",
    "time",
    "subcode",
    "task_type",
    "draft_version",
    "field_path",
}


class _DictSubclass(dict):
    pass


class _StrSubclass(str):
    pass


class _IntSubclass(int):
    pass


class _ExplodingKey:
    def __hash__(self) -> int:
        return 0

    def __eq__(self, other: object) -> bool:
        raise RuntimeError("boom")


def _stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _event(
    event_type: str,
    result: str = "ok",
    error_code: str | None = None,
    time: str | None = None,
) -> dict:
    return {
        "event_type": event_type,
        "time": time or _stamp(_now() - timedelta(minutes=1)),
        "result": result,
        "error_code": error_code,
    }


def _windows_permission_error(message: str, code: int) -> PermissionError:
    error = PermissionError(13, message)
    error.winerror = code
    return error


def _detail_row(event_index: int, event: dict, body: dict) -> dict:
    return {
        "event_index": event_index,
        "event_type": event["event_type"],
        "time": event["time"],
        "subcode": "BACKUP_WEEKLY_INPUT_INVALID",
        **body,
    }


def _write_payload(
    data_dir: Path,
    events: list[dict],
    details: object = None,
) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    payload: dict = {"version": 1, "events": events}
    if details is not None:
        payload["weekly_backup_details"] = details
    (data_dir / STORE_FILE).write_text(json.dumps(payload), encoding="utf-8")


def _write_bytes(data_dir: Path, raw: bytes) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / STORE_FILE).write_bytes(raw)


def _read_payload(data_dir: Path) -> dict:
    return json.loads((data_dir / STORE_FILE).read_text("utf-8"))


class WeeklyDiagnosticNormalizationTests(unittest.TestCase):
    def test_valid_native_inputs_return_new_three_key_copy(self):
        for task_type in (
            "weekly_environment_setup",
            "weekly_materials_generate",
        ):
            for version in (1, 42, 2_147_483_647):
                with self.subTest(task_type=task_type, version=version):
                    source = {
                        "task_type": task_type,
                        "draft_version": version,
                        "field_path": "dependencies.selected",
                    }
                    result = normalize_weekly_diagnostic(source)
                    self.assertEqual(result, source)
                    self.assertIsNot(result, source)
                    self.assertEqual(
                        set(result),
                        {"task_type", "draft_version", "field_path"},
                    )
                    result["task_type"] = "changed"
                    self.assertEqual(source["task_type"], task_type)

    def test_rejects_extra_missing_and_non_native_inputs(self):
        valid = dict(VALID_LOCAL)
        invalid = [
            None,
            [],
            ("weekly_environment_setup", 1, "dependencies.selected"),
            "weekly_environment_setup",
            {**valid, "extra": "x"},
            {**valid, "content": "malicious"},
            {
                "task_type": "weekly_environment_setup",
                "draft_version": 1,
            },
            {**valid, "task_type": "weekly_games_select"},
            {**valid, "task_type": "weekly_environment_setup\x00"},
            {
                **valid,
                "task_type": "weekly_environment_setup" + "x" * 100,
            },
            {**valid, "field_path": "dependencies.other"},
            {**valid, "field_path": "dependencies.selected\n"},
            {**valid, "draft_version": True},
            {**valid, "draft_version": False},
            {**valid, "draft_version": 0},
            {**valid, "draft_version": -1},
            {**valid, "draft_version": 2_147_483_648},
            {**valid, "draft_version": 1.0},
            {**valid, "draft_version": "1"},
            _DictSubclass(valid),
            {
                "task_type": _StrSubclass("weekly_environment_setup"),
                "draft_version": 1,
                "field_path": "dependencies.selected",
            },
            {
                "task_type": "weekly_environment_setup",
                "draft_version": _IntSubclass(1),
                "field_path": "dependencies.selected",
            },
            {
                _ExplodingKey(): 1,
                "task_type": "weekly_environment_setup",
                "draft_version": 1,
            },
        ]
        for value in invalid:
            with self.subTest(value=repr(value)[:60]):
                self.assertIsNone(normalize_weekly_diagnostic(value))


class WeeklyDiagnosticStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory(
            prefix="kgm-weekly-diagnostic-test-"
        )
        self.addCleanup(self._tempdir.cleanup)
        self.root = Path(self._tempdir.name)
        self.data_dir = self.root / "data"

    def test_eligible_failures_keep_details_outside_events_and_feedback(self):
        store = DiagnosticsStore(self.data_dir)
        self.assertTrue(
            store.record(
                "local_backup",
                "failed",
                "BACKUP_FAILED",
                weekly_diagnostic=dict(VALID_LOCAL),
            )
        )
        self.assertTrue(
            store.record(
                "webdav_backup",
                "failed",
                "WEBDAV_BACKUP_FAILED",
                weekly_diagnostic=dict(VALID_WEBDAV),
            )
        )
        payload = _read_payload(self.data_dir)
        self.assertEqual(payload["version"], 1)
        self.assertEqual(
            set(payload), {"version", "events", "weekly_backup_details"}
        )
        self.assertEqual(len(payload["events"]), 2)
        for event in payload["events"]:
            self.assertEqual(set(event), EVENT_KEYS)
        details = payload["weekly_backup_details"]
        self.assertEqual(len(details), 2)
        self.assertEqual([d["event_index"] for d in details], [0, 1])
        for detail, event, body in zip(
            details, payload["events"], (VALID_LOCAL, VALID_WEBDAV)
        ):
            self.assertEqual(set(detail), DETAIL_KEYS)
            self.assertEqual(detail["event_type"], event["event_type"])
            self.assertEqual(detail["time"], event["time"])
            self.assertEqual(
                detail["subcode"], "BACKUP_WEEKLY_INPUT_INVALID"
            )
            for key, value in body.items():
                self.assertEqual(detail[key], value)
        events = store.recent_events()
        self.assertEqual(len(events), 2)
        for event in events:
            self.assertEqual(set(event), EVENT_KEYS)
            self.assertNotIn("BACKUP_WEEKLY_INPUT_INVALID", json.dumps(event))
            self.assertNotIn("weekly_backup_details", json.dumps(event))
            validated = FeedbackDiagnosticsEvent.model_validate(event)
            self.assertEqual(validated.model_dump(), event)
        self.assertNotIn("BACKUP_WEEKLY_INPUT_INVALID", ERROR_CODES)
        self.assertEqual(
            [event["error_code"] for event in events],
            ["WEBDAV_BACKUP_FAILED", "BACKUP_FAILED"],
        )

    def test_non_whitelisted_events_never_carry_details(self):
        store = DiagnosticsStore(self.data_dir)
        cases = [
            ("local_backup", "ok", None, VALID_LOCAL),
            ("webdav_backup", "ok", None, VALID_WEBDAV),
            ("local_backup", "canceled", None, VALID_LOCAL),
            ("local_backup", "unknown", "BACKUP_FAILED", VALID_LOCAL),
            (
                "local_backup",
                "failed",
                "WEBDAV_BACKUP_FAILED",
                VALID_LOCAL,
            ),
            ("webdav_backup", "failed", "BACKUP_FAILED", VALID_WEBDAV),
            ("export_word", "failed", "EXPORT_FAILED", VALID_LOCAL),
            ("local_backup", "failed", "MADE_UP_CODE", VALID_LOCAL),
        ]
        for event_type, result, code, body in cases:
            with self.subTest(
                event_type=event_type, result=result, code=code
            ):
                self.assertTrue(
                    store.record(
                        event_type,
                        result,
                        code,
                        weekly_diagnostic=dict(body),
                    )
                )
        payload = _read_payload(self.data_dir)
        self.assertEqual(set(payload), {"version", "events"})
        self.assertEqual(len(payload["events"]), len(cases))
        events = store.recent_events(limit=10**6)
        self.assertEqual(events[0]["error_code"], "UNKNOWN_ERROR")
        for event in events:
            self.assertEqual(set(event), EVENT_KEYS)

    def test_invalid_weekly_diagnostic_drops_detail_but_keeps_event(self):
        data_dir = self.root / "invalid-details"
        store = DiagnosticsStore(data_dir)
        bad_values = [
            {},
            {
                "task_type": "weekly_environment_setup",
                "draft_version": 1,
            },
            {**VALID_LOCAL, "extra": "CANARY_SECRET"},
            {**VALID_LOCAL, "task_type": "weekly_games_select"},
            {**VALID_LOCAL, "task_type": "weekly_environment_setup\x00"},
            {**VALID_LOCAL, "draft_version": True},
            {**VALID_LOCAL, "draft_version": 0},
            {**VALID_LOCAL, "draft_version": 2_147_483_648},
            {**VALID_LOCAL, "draft_version": "3"},
            {**VALID_LOCAL, "field_path": "dependencies.other"},
            _DictSubclass(VALID_LOCAL),
            {
                "task_type": _StrSubclass("weekly_environment_setup"),
                "draft_version": 1,
                "field_path": "dependencies.selected",
            },
            [VALID_LOCAL],
            "not-a-dict",
        ]
        for value in bad_values:
            with self.subTest(value=repr(value)[:60]):
                self.assertTrue(
                    store.record(
                        "local_backup",
                        "failed",
                        "BACKUP_FAILED",
                        weekly_diagnostic=value,
                    )
                )
                self.assertTrue(
                    store.record(
                        "webdav_backup",
                        "failed",
                        "WEBDAV_BACKUP_FAILED",
                        weekly_diagnostic=value,
                    )
                )
        payload = _read_payload(data_dir)
        self.assertEqual(set(payload), {"version", "events"})
        self.assertEqual(len(payload["events"]), 2 * len(bad_values))
        for event in payload["events"]:
            self.assertEqual(set(event), EVENT_KEYS)
            self.assertIn(
                event["error_code"],
                {"BACKUP_FAILED", "WEBDAV_BACKUP_FAILED"},
            )
        raw = (data_dir / STORE_FILE).read_text("utf-8")
        self.assertNotIn("CANARY_SECRET", raw)
        for event in store.recent_events(limit=10**6):
            self.assertEqual(set(event), EVENT_KEYS)
            validated = FeedbackDiagnosticsEvent.model_validate(event)
            self.assertEqual(validated.model_dump(), event)

    def test_legacy_file_and_restart_keep_details_bound(self):
        legacy = _event(
            "export_word", time=_stamp(_now() - timedelta(minutes=10))
        )
        _write_payload(self.data_dir, [legacy])
        store = DiagnosticsStore(self.data_dir)
        self.assertEqual(len(store.recent_events()), 1)
        self.assertTrue(
            store.record(
                "local_backup",
                "failed",
                "BACKUP_FAILED",
                weekly_diagnostic=dict(VALID_LOCAL),
            )
        )
        payload = _read_payload(self.data_dir)
        self.assertEqual(
            set(payload), {"version", "events", "weekly_backup_details"}
        )
        self.assertEqual(len(payload["events"]), 2)
        self.assertEqual(payload["events"][0]["event_type"], "export_word")
        details = payload["weekly_backup_details"]
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["event_index"], 1)
        self.assertEqual(details[0]["time"], payload["events"][1]["time"])
        reopened = DiagnosticsStore(self.data_dir)
        self.assertEqual(len(reopened.recent_events()), 2)
        self.assertTrue(reopened.record("update_check", "ok"))
        payload = _read_payload(self.data_dir)
        self.assertEqual(len(payload["events"]), 3)
        details = payload["weekly_backup_details"]
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["event_index"], 1)
        self.assertEqual(details[0]["event_type"], "local_backup")
        self.assertEqual(details[0]["time"], payload["events"][1]["time"])
        legacy_dir = self.root / "legacy-only"
        _write_payload(legacy_dir, [legacy])
        legacy_store = DiagnosticsStore(legacy_dir)
        self.assertTrue(legacy_store.record("export_word", "ok"))
        legacy_payload = _read_payload(legacy_dir)
        self.assertEqual(set(legacy_payload), {"version", "events"})
        self.assertEqual(len(legacy_payload["events"]), 2)

    def test_tampered_details_are_dropped_and_not_rewritten(self):
        data_dir = self.root / "tampered"
        now = _now()
        events = [
            _event(
                "local_backup",
                "failed",
                "BACKUP_FAILED",
                _stamp(now - timedelta(minutes=5)),
            ),
            _event(
                "webdav_backup",
                "failed",
                "WEBDAV_BACKUP_FAILED",
                _stamp(now - timedelta(minutes=4)),
            ),
            _event("export_word", time=_stamp(now - timedelta(minutes=3))),
        ]
        valid_second = _detail_row(1, events[1], VALID_WEBDAV)
        extra = _detail_row(0, events[0], VALID_LOCAL)
        extra["secret"] = "PRIVATE_CANARY_TEXT"
        extra["content"] = "PRIVATE_CANARY_TEXT"
        wrong_target = _detail_row(2, events[2], VALID_LOCAL)
        wrong_index = _detail_row(1, events[1], VALID_WEBDAV)
        wrong_index["event_index"] = True
        wrong_subcode = _detail_row(1, events[1], VALID_WEBDAV)
        wrong_subcode["subcode"] = "BACKUP_FAILED"
        out_of_range = _detail_row(99, events[1], VALID_WEBDAV)
        bad_field = _detail_row(1, events[1], VALID_WEBDAV)
        bad_field["draft_version"] = True
        details = [
            extra,
            valid_second,
            wrong_target,
            wrong_index,
            wrong_subcode,
            out_of_range,
            bad_field,
            "CANARY_ITEM",
        ]
        _write_payload(data_dir, events, details)
        store = DiagnosticsStore(data_dir)
        self.assertEqual(len(store.recent_events(limit=10**6)), 3)
        self.assertTrue(store.record("update_check", "ok"))
        payload = _read_payload(data_dir)
        self.assertEqual(len(payload["events"]), 4)
        for event in payload["events"]:
            self.assertEqual(set(event), EVENT_KEYS)
        details = payload["weekly_backup_details"]
        self.assertEqual(len(details), 1)
        self.assertEqual(set(details[0]), DETAIL_KEYS)
        self.assertEqual(details[0]["event_index"], 1)
        self.assertEqual(details[0]["event_type"], "webdav_backup")
        self.assertEqual(details[0]["time"], events[1]["time"])
        self.assertEqual(
            details[0]["task_type"], "weekly_materials_generate"
        )
        self.assertEqual(details[0]["draft_version"], 7)
        raw = (data_dir / STORE_FILE).read_text("utf-8")
        self.assertNotIn("PRIVATE_CANARY_TEXT", raw)
        self.assertNotIn("CANARY_ITEM", raw)
        self.assertNotIn('"secret"', raw)
        self.assertNotIn('"content"', raw)

    def test_mismatched_index_time_is_dropped_not_reassociated(self):
        data_dir = self.root / "mismatch"
        now = _now()
        events = [
            _event(
                "local_backup",
                "failed",
                "BACKUP_FAILED",
                _stamp(now - timedelta(minutes=5)),
            ),
            _event(
                "local_backup",
                "failed",
                "BACKUP_FAILED",
                _stamp(now - timedelta(minutes=4)),
            ),
        ]
        detail = _detail_row(1, events[1], VALID_LOCAL)
        detail["time"] = events[0]["time"]
        _write_payload(data_dir, events, [detail])
        store = DiagnosticsStore(data_dir)
        self.assertEqual(len(store.recent_events()), 2)
        self.assertTrue(store.record("export_word", "ok"))
        payload = _read_payload(data_dir)
        self.assertEqual(set(payload), {"version", "events"})
        self.assertEqual(len(payload["events"]), 3)

    def test_non_list_details_container_is_ignored(self):
        data_dir = self.root / "bad-container"
        event = _event(
            "local_backup",
            "failed",
            "BACKUP_FAILED",
            _stamp(_now() - timedelta(minutes=1)),
        )
        _write_payload(data_dir, [event], {"index": "not-a-list"})
        store = DiagnosticsStore(data_dir)
        self.assertEqual(len(store.recent_events()), 1)
        self.assertTrue(store.record("export_word", "ok"))
        payload = _read_payload(data_dir)
        self.assertEqual(set(payload), {"version", "events"})
        self.assertEqual(len(payload["events"]), 2)

    def test_detail_follows_event_across_count_and_age_pruning(self):
        now = _now()
        base = _stamp(now - timedelta(minutes=2))
        shift_dir = self.root / "shift"
        events = [_event("export_word", time=base) for _ in range(MAX_STORED_EVENTS)]
        events[1] = _event("local_backup", "failed", "BACKUP_FAILED", base)
        detail = _detail_row(1, events[1], VALID_LOCAL)
        _write_payload(shift_dir, events, [detail])
        store = DiagnosticsStore(shift_dir)
        self.assertEqual(
            len(store.recent_events(limit=10**6)), MAX_STORED_EVENTS
        )
        self.assertTrue(store.record("update_check", "ok"))
        payload = _read_payload(shift_dir)
        self.assertEqual(len(payload["events"]), MAX_STORED_EVENTS)
        self.assertEqual(payload["events"][0]["event_type"], "local_backup")
        details = payload["weekly_backup_details"]
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["event_index"], 0)
        self.assertEqual(
            details[0]["event_type"], payload["events"][0]["event_type"]
        )
        self.assertEqual(details[0]["time"], payload["events"][0]["time"])
        self.assertLess(
            (shift_dir / STORE_FILE).stat().st_size,
            MAX_STORE_FILE_BYTES,
        )
        evict_dir = self.root / "evict"
        events = [
            _event("local_backup", "failed", "BACKUP_FAILED", base)
        ] + [
            _event("export_word", time=base)
            for _ in range(MAX_STORED_EVENTS - 1)
        ]
        detail = _detail_row(0, events[0], VALID_LOCAL)
        _write_payload(evict_dir, events, [detail])
        evict_store = DiagnosticsStore(evict_dir)
        self.assertTrue(evict_store.record("update_check", "ok"))
        evict_payload = _read_payload(evict_dir)
        self.assertEqual(len(evict_payload["events"]), MAX_STORED_EVENTS)
        self.assertEqual(set(evict_payload), {"version", "events"})
        stale_dir = self.root / "stale"
        stale_time = _stamp(now - timedelta(days=MAX_AGE_DAYS + 2))
        fresh_time = _stamp(now - timedelta(minutes=1))
        stale_event = _event(
            "webdav_backup", "failed", "WEBDAV_BACKUP_FAILED", stale_time
        )
        fresh_event = _event("export_word", time=fresh_time)
        stale_detail = _detail_row(0, stale_event, VALID_WEBDAV)
        _write_payload(
            stale_dir, [stale_event, fresh_event], [stale_detail]
        )
        stale_store = DiagnosticsStore(stale_dir)
        self.assertEqual(len(stale_store.recent_events()), 1)
        self.assertTrue(stale_store.record("update_check", "ok"))
        stale_payload = _read_payload(stale_dir)
        self.assertEqual(set(stale_payload), {"version", "events"})
        self.assertEqual(len(stale_payload["events"]), 2)
        self.assertTrue(
            all(
                event["event_type"] != "webdav_backup"
                for event in stale_payload["events"]
            )
        )

    def test_invalid_or_expired_leading_event_remaps_detail_index(self):
        now = _now()
        fresh_time = _stamp(now - timedelta(minutes=1))
        stale_time = _stamp(now - timedelta(days=MAX_AGE_DAYS + 2))
        leading_invalid = _event(
            "local_backup", "failed", "BACKUP_FAILED", fresh_time
        )
        leading_invalid["extra"] = "bad"
        leading_expired = _event(
            "local_backup", "failed", "BACKUP_FAILED", stale_time
        )
        valid_event = _event(
            "local_backup", "failed", "BACKUP_FAILED", fresh_time
        )
        detail = _detail_row(1, valid_event, VALID_LOCAL)
        cases = (
            ("invalid", [leading_invalid, valid_event]),
            ("expired", [leading_expired, valid_event]),
        )
        for label, events in cases:
            with self.subTest(label=label):
                data_dir = self.root / f"leading-{label}"
                _write_payload(data_dir, events, [detail])
                store = DiagnosticsStore(data_dir)
                recent = store.recent_events()
                self.assertEqual(len(recent), 1)
                self.assertEqual(recent[0], valid_event)
                self.assertTrue(store.record("export_word", "ok"))
                payload = _read_payload(data_dir)
                self.assertEqual(len(payload["events"]), 2)
                self.assertEqual(payload["events"][0], valid_event)
                details = payload["weekly_backup_details"]
                self.assertEqual(len(details), 1)
                self.assertEqual(details[0]["event_index"], 0)
                self.assertEqual(
                    details[0]["event_type"], valid_event["event_type"]
                )
                self.assertEqual(details[0]["time"], valid_event["time"])
                self.assertEqual(set(details[0]), DETAIL_KEYS)

    def test_corrupt_json_big_integer_and_deep_nesting_are_discarded(self):
        stamp = _stamp(_now() - timedelta(minutes=1))
        huge_integer = (
            b'{"version":1,"events":[{"event_type":"local_backup",'
            b'"time":"' + stamp.encode("ascii") + b'","result":"failed",'
            b'"error_code":' + b"9" * 5000 + b"}]}"
        )
        deep_nesting = (
            b'{"version":1,"events":' + b"[" * 5000 + b"]" * 5000 + b"}"
        )
        cases = (
            ("big-int", huge_integer),
            ("deep-nesting", deep_nesting),
        )
        for label, raw in cases:
            with self.subTest(label=label):
                self.assertLess(len(raw), MAX_STORE_FILE_BYTES)
                data_dir = self.root / f"corrupt-{label}"
                _write_bytes(data_dir, raw)
                store = DiagnosticsStore(data_dir)
                self.assertEqual(store.recent_events(), [])
                self.assertTrue(store.record("export_word", "ok"))
                reopened = DiagnosticsStore(data_dir)
                events = reopened.recent_events()
                self.assertEqual(len(events), 1)
                self.assertEqual(set(events[0]), EVENT_KEYS)

    def test_clear_and_rebind_reset_details(self):
        root_a = self.root / "a"
        root_b = self.root / "b"
        store = DiagnosticsStore(root_a)
        self.assertTrue(
            store.record(
                "local_backup",
                "failed",
                "BACKUP_FAILED",
                weekly_diagnostic=dict(VALID_LOCAL),
            )
        )
        store.bind(root_a)
        self.assertTrue(store.record("update_check", "ok"))
        payload_a = _read_payload(root_a)
        self.assertEqual(len(payload_a["weekly_backup_details"]), 1)
        self.assertEqual(
            payload_a["weekly_backup_details"][0]["event_index"], 0
        )
        store.bind(root_b)
        self.assertEqual(store.recent_events(), [])
        self.assertTrue(store.record("export_word", "ok"))
        payload_b = _read_payload(root_b)
        self.assertEqual(set(payload_b), {"version", "events"})
        self.assertEqual(len(payload_b["events"]), 1)
        store.bind(root_a)
        self.assertEqual(len(store.recent_events()), 2)
        self.assertTrue(store.record("export_word", "ok"))
        payload_a = _read_payload(root_a)
        self.assertEqual(len(payload_a["events"]), 3)
        self.assertEqual(len(payload_a["weekly_backup_details"]), 1)
        self.assertEqual(
            payload_a["weekly_backup_details"][0]["event_index"], 0
        )
        self.assertEqual(
            payload_a["weekly_backup_details"][0]["event_type"],
            "local_backup",
        )
        store.clear()
        self.assertEqual(store.recent_events(), [])
        self.assertEqual(_read_payload(root_a), {"version": 1, "events": []})
        reopened = DiagnosticsStore(root_a)
        self.assertEqual(reopened.recent_events(), [])

    def test_persist_hook_signature_and_unbound_memory_only(self):
        store = DiagnosticsStore(self.data_dir)
        calls = []

        def fake_persist(events: list[dict]) -> None:
            calls.append([dict(event) for event in events])

        store._persist = fake_persist  # noqa: SLF001
        self.assertTrue(store.record("export_word", "ok"))
        self.assertTrue(
            store.record(
                "local_backup",
                "failed",
                "BACKUP_FAILED",
                weekly_diagnostic=dict(VALID_LOCAL),
            )
        )
        self.assertEqual(len(calls), 2)
        for event in calls[-1]:
            self.assertEqual(set(event), EVENT_KEYS)
        unbound = DiagnosticsStore(None)
        self.assertTrue(
            unbound.record(
                "webdav_backup",
                "failed",
                "WEBDAV_BACKUP_FAILED",
                weekly_diagnostic=dict(VALID_WEBDAV),
            )
        )
        events = unbound.recent_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(set(events[0]), EVENT_KEYS)
        self.assertEqual(list(self.root.rglob("*.json")), [])

    def test_module_record_keyword_and_feedback_four_field_shape(self):
        with mock.patch.object(
            diagnostics_module, "_store", DiagnosticsStore(self.data_dir)
        ):
            self.assertTrue(
                diagnostics_module.record(
                    "local_backup",
                    "failed",
                    "BACKUP_FAILED",
                    weekly_diagnostic=dict(VALID_LOCAL),
                )
            )
            self.assertTrue(
                diagnostics_module.record(
                    "webdav_backup",
                    "failed",
                    "WEBDAV_BACKUP_FAILED",
                    weekly_diagnostic=dict(VALID_WEBDAV),
                )
            )
            self.assertTrue(
                diagnostics_module.record(
                    "local_backup",
                    "failed",
                    "BACKUP_FAILED",
                    weekly_diagnostic={"content": "CANARY_UNSENT"},
                )
            )
            self.assertTrue(diagnostics_module.record("export_word", "ok"))
            events = diagnostics_module.recent_events()
            self.assertEqual(len(events), 4)
            for event in events:
                self.assertEqual(set(event), EVENT_KEYS)
                self.assertNotIn("CANARY_UNSENT", json.dumps(event))
                self.assertNotIn(
                    "BACKUP_WEEKLY_INPUT_INVALID", json.dumps(event)
                )
                validated = FeedbackDiagnosticsEvent.model_validate(event)
                self.assertEqual(validated.model_dump(), event)
            payload = _read_payload(self.data_dir)
            details = payload["weekly_backup_details"]
            self.assertEqual(len(details), 2)
            self.assertEqual(
                [detail["event_index"] for detail in details], [0, 1]
            )
            raw = (self.data_dir / STORE_FILE).read_text("utf-8")
            self.assertNotIn("CANARY_UNSENT", raw)
            self.assertEqual(
                [event["error_code"] for event in events],
                [
                    None,
                    "BACKUP_FAILED",
                    "WEBDAV_BACKUP_FAILED",
                    "BACKUP_FAILED",
                ],
            )
            self.assertNotIn("BACKUP_WEEKLY_INPUT_INVALID", ERROR_CODES)

    def test_persist_retries_transient_replace_error_and_writes_all(self):
        data_dir = self.root / "replace-retry"
        store = DiagnosticsStore(data_dir)
        self.assertTrue(store.record("export_word", "ok"))
        real_replace = diagnostics_module.os.replace
        attempts = 0

        def flaky_replace(src, dst):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise _windows_permission_error(
                    "synthetic access conflict", 5
                )
            return real_replace(src, dst)

        with mock.patch.object(
            diagnostics_module.os, "replace", side_effect=flaky_replace
        ) as replace_mock:
            self.assertTrue(
                store.record(
                    "local_backup",
                    "failed",
                    "BACKUP_FAILED",
                    weekly_diagnostic=dict(VALID_LOCAL),
                )
            )
        self.assertEqual(attempts, 2)
        self.assertEqual(replace_mock.call_count, 2)
        payload = _read_payload(data_dir)
        self.assertEqual(len(payload["events"]), 2)
        self.assertEqual(payload["events"][0]["event_type"], "export_word")
        self.assertEqual(payload["events"][1]["event_type"], "local_backup")
        details = payload["weekly_backup_details"]
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["event_index"], 1)
        self.assertEqual(set(details[0]), DETAIL_KEYS)
        self.assertEqual(
            sorted(path.name for path in data_dir.iterdir()), [STORE_FILE]
        )

    def test_persist_bounded_retry_keeps_old_file_on_sharing_violation(self):
        data_dir = self.root / "replace-persistent"
        store = DiagnosticsStore(data_dir)
        self.assertTrue(store.record("export_word", "ok"))
        original = (data_dir / STORE_FILE).read_bytes()
        with mock.patch.object(
            diagnostics_module.os,
            "replace",
            side_effect=_windows_permission_error(
                "synthetic sharing violation", 32
            ),
        ) as replace_mock:
            self.assertTrue(
                store.record(
                    "local_backup",
                    "failed",
                    "BACKUP_FAILED",
                    weekly_diagnostic=dict(VALID_LOCAL),
                )
            )
        self.assertEqual(replace_mock.call_count, 5)
        self.assertEqual((data_dir / STORE_FILE).read_bytes(), original)
        self.assertEqual(
            sorted(path.name for path in data_dir.iterdir()), [STORE_FILE]
        )
        events = store.recent_events()
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["event_type"], "local_backup")
        self.assertEqual(events[0]["error_code"], "BACKUP_FAILED")
        self.assertEqual(events[1]["event_type"], "export_word")

    def test_persist_does_not_retry_other_replace_errors(self):
        cases = (
            (
                "other-winerror",
                _windows_permission_error("synthetic other error", 13),
            ),
            ("plain-oserror", OSError(28, "synthetic no space")),
        )
        for label, error in cases:
            with self.subTest(label=label):
                data_dir = self.root / f"no-retry-{label}"
                store = DiagnosticsStore(data_dir)
                self.assertTrue(store.record("export_word", "ok"))
                original = (data_dir / STORE_FILE).read_bytes()
                with mock.patch.object(
                    diagnostics_module.os, "replace", side_effect=error
                ) as replace_mock:
                    self.assertTrue(
                        store.record(
                            "local_backup",
                            "failed",
                            "BACKUP_FAILED",
                            weekly_diagnostic=dict(VALID_LOCAL),
                        )
                    )
                self.assertEqual(replace_mock.call_count, 1)
                self.assertEqual(
                    (data_dir / STORE_FILE).read_bytes(), original
                )
                self.assertEqual(
                    sorted(path.name for path in data_dir.iterdir()),
                    [STORE_FILE],
                )
                events = store.recent_events()
                self.assertEqual(len(events), 2)
                self.assertEqual(events[0]["event_type"], "local_backup")

    def test_none_weekly_diagnostic_skips_and_tolerates_normalizer_errors(self):
        store = DiagnosticsStore(self.data_dir)
        with mock.patch.object(diagnostics_module, "_store", store):
            with mock.patch.object(
                diagnostics_module,
                "normalize_weekly_diagnostic",
                side_effect=AssertionError("must not be called"),
            ) as normalizer:
                self.assertTrue(
                    diagnostics_module.record(
                        "local_backup", "failed", "BACKUP_FAILED"
                    )
                )
                normalizer.assert_not_called()
        self.assertEqual(len(store.recent_events()), 1)
        self.assertEqual(
            set(_read_payload(self.data_dir)), {"version", "events"}
        )
        failing_dir = self.root / "normalizer-failure"
        failing_store = DiagnosticsStore(failing_dir)
        with mock.patch.object(diagnostics_module, "_store", failing_store):
            with mock.patch.object(
                diagnostics_module,
                "normalize_weekly_diagnostic",
                side_effect=RuntimeError("synthetic normalizer failure"),
            ):
                self.assertTrue(
                    diagnostics_module.record(
                        "local_backup",
                        "failed",
                        "BACKUP_FAILED",
                        weekly_diagnostic=dict(VALID_LOCAL),
                    )
                )
        events = failing_store.recent_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["error_code"], "BACKUP_FAILED")
        self.assertEqual(
            set(_read_payload(failing_dir)), {"version", "events"}
        )
        missing_dir = self.root / "normalizer-missing"
        missing_store = DiagnosticsStore(missing_dir)
        with mock.patch.object(diagnostics_module, "_store", missing_store):
            with mock.patch.dict(diagnostics_module.__dict__, clear=False):
                diagnostics_module.__dict__.pop(
                    "normalize_weekly_diagnostic", None
                )
                self.assertTrue(
                    diagnostics_module.record(
                        "local_backup", "failed", "BACKUP_FAILED"
                    )
                )
                self.assertTrue(
                    diagnostics_module.record(
                        "local_backup",
                        "failed",
                        "BACKUP_FAILED",
                        weekly_diagnostic=dict(VALID_LOCAL),
                    )
                )
        events = missing_store.recent_events()
        self.assertEqual(len(events), 2)
        self.assertEqual(
            set(_read_payload(missing_dir)), {"version", "events"}
        )


if __name__ == "__main__":
    unittest.main()
