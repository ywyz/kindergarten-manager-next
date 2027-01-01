"""Weekly backup progress, safe failure detail and WebDAV upload ordering.

Only temporary folders and in-memory fakes are used: no real archive,
credential, network, WebDAV server, AI or packaged executable is touched.
"""

from __future__ import annotations

import dataclasses
import json
import time
from pathlib import Path

import pytest

import maintenance_host as mh
from app.local import diagnostics as diagnostics_module
from app.local.backup_validate import BackupValidationError


@pytest.fixture(autouse=True)
def bound_diagnostics(tmp_path: Path, monkeypatch):
    store = diagnostics_module.DiagnosticsStore(tmp_path / "diag-data")
    monkeypatch.setattr(diagnostics_module, "_store", store)
    started_threads = []
    original_start_worker = mh.MaintenanceHost._start_worker

    def track_start_worker(self, op, thread, weekly_owner):
        result = original_start_worker(self, op, thread, weekly_owner)
        started_threads.append(thread)
        return result

    monkeypatch.setattr(
        mh.MaintenanceHost, "_start_worker", track_start_worker
    )
    yield diagnostics_module
    for thread in started_threads:
        thread.join(timeout=5.0)
        assert not thread.is_alive(), "maintenance worker did not finish"


def _wait_phase(host, request_id, phases, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = host.query({"request_id": request_id})
        if result.get("state") == "found":
            status = result["status"]
            if status["phase"] in phases:
                return status
        time.sleep(0.01)
    raise AssertionError(
        f"phase {phases} not reached: {host.query({'request_id': request_id})}"
    )


def _wait_events(count, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = diagnostics_module.recent_events()
        if len(events) >= count:
            return events
        time.sleep(0.01)
    raise AssertionError(f"{count} diagnostics events not recorded")


def _label(progress):
    if not progress:
        return ""
    stage = progress.get("stage") or ""
    message = progress.get("message")
    return f"{stage}：{message}" if message else stage


def _diag_payload(tmp_path: Path):
    path = tmp_path / "diag-data" / "diagnostics-events.json"
    text = path.read_text(encoding="utf-8")
    return json.loads(text), text


_OMIT = object()
_EVENT_KEYS = {"event_type", "time", "result", "error_code"}
_BASE_WEEKLY_DIAGNOSTIC = {
    "task_type": "weekly_environment_setup",
    "draft_version": 19,
    "field_path": "dependencies.selected",
}


def _validation_error(message, diagnostic=_OMIT):
    error = BackupValidationError("BACKUP_DB_LOGICAL_INVALID", message)
    if diagnostic is not _OMIT:
        error.weekly_diagnostic = diagnostic
    return error


def _assert_weekly_failure_diagnostics(
    tmp_path: Path,
    *,
    event_type: str,
    error_code: str,
    task_type: str,
    draft_version: int,
) -> None:
    events = _wait_events(1)
    assert len(events) == 1
    event = events[0]
    assert set(event) == _EVENT_KEYS
    assert event["event_type"] == event_type
    assert event["result"] == "failed"
    assert event["error_code"] == error_code
    payload, raw_text = _diag_payload(tmp_path)
    assert set(payload) == {"version", "events", "weekly_backup_details"}
    assert payload["events"] == [event]
    assert payload["weekly_backup_details"] == [
        {
            "event_index": 0,
            "event_type": event_type,
            "time": event["time"],
            "subcode": "BACKUP_WEEKLY_INPUT_INVALID",
            "task_type": task_type,
            "draft_version": draft_version,
            "field_path": "dependencies.selected",
        }
    ]
    assert set(diagnostics_module.recent_events()[0]) == _EVENT_KEYS
    for forbidden in ("RAW_CANARY", "shared_objectives", "secret"):
        assert forbidden not in raw_text


def _progress_events():
    return [
        {"stage": "barrier", "done": 0, "total": 1, "message": "准备备份"},
        {"stage": "db", "done": 1, "total": 2, "message": "复制数据库"},
        {
            "stage": "db_validate",
            "done": 0,
            "total": 1,
            "message": "校验数据库快照（包含周计划历史）",
        },
        {"stage": "db", "done": 1, "total": 1, "message": "数据库快照完成"},
        {"stage": "resources", "done": 1, "total": 0, "message": "复制受管资源"},
        {"stage": "package", "done": 0, "total": 1, "message": "生成备份文件"},
        {"stage": "encrypt", "done": 1, "total": 2, "message": "加密备份"},
        {"stage": "package", "done": 1, "total": 1, "message": "备份文件生成完成"},
        {"stage": "verify", "done": 0, "total": 1, "message": "校验备份"},
        {"stage": "decrypt", "done": 1, "total": 2, "message": "解密备份"},
        {"stage": "verify", "done": 1, "total": 1, "message": "校验完成"},
        {"stage": "commit", "done": 1, "total": 1, "message": "备份完成"},
    ]


@dataclasses.dataclass(frozen=True)
class _Snapshot:
    path: Path
    snapshot_id: str
    manifest: dict


class _Backup:
    def __init__(self, *, events=None, error=None):
        self.events = list(events or [])
        self.error = error
        self.host = None
        self.request_id = None
        self.observed = []

    def _observe(self) -> None:
        status = self.host.query({"request_id": self.request_id})["status"]
        self.observed.append(
            {
                "phase": status["phase"],
                "progress": (
                    dict(status["progress"]) if status["progress"] else None
                ),
            }
        )

    def create(self, target, *, password, cancel, progress):
        for event in self.events:
            progress(event)
            self._observe()
        if self.error is not None:
            raise self.error
        path = Path(target)
        path.write_bytes(b"synthetic-weekly-package")
        return _Snapshot(
            path=path,
            snapshot_id="a" * 32,
            manifest={"created_at": "2026-12-19T12:00:00+00:00"},
        )


@dataclasses.dataclass(frozen=True)
class _Upload:
    name: str
    size: int
    verified: bool = True


class _Endpoint:
    def __init__(self):
        self.url = "https://dav.example/backup/"
        self.username = "teacher"
        self.password = "secret"


class _Store:
    def __init__(self):
        self.loaded = _Endpoint()

    def load(self):
        return self.loaded

    def status(self):
        return {
            "configured": True,
            "url": self.loaded.url,
            "username": self.loaded.username,
            "password_available": True,
        }


class _Client:
    def __init__(self):
        self.host = None
        self.request_id = None
        self.uploads = []
        self.pre_upload_phase = None
        self.pre_upload_progress = None
        self.upload_progress_seen = []

    def list_versions(self):
        return []

    def upload(self, path, snapshot_id, *, created_at=None, cancel=None, progress=None):
        if self.host is not None and self.request_id is not None:
            status = self.host.query({"request_id": self.request_id})["status"]
            self.pre_upload_phase = status["phase"]
            self.pre_upload_progress = (
                dict(status["progress"]) if status["progress"] else None
            )
        self.uploads.append({"path": Path(path), "snapshot_id": snapshot_id})
        if progress is not None:
            progress({"stage": "upload", "done": 1, "total": 2, "message": "上传备份"})
            if self.host is not None and self.request_id is not None:
                status = self.host.query({"request_id": self.request_id})["status"]
                self.upload_progress_seen.append(
                    dict(status["progress"]) if status["progress"] else None
                )
        name = f"kgm-backup-20261219T000000Z-{snapshot_id}.kgmbackup"
        return _Upload(name=name, size=Path(path).stat().st_size)


def _local_host(target_path, backup, request_id):
    host = mh.MaintenanceHost(backup_service=backup)
    backup.host = host
    backup.request_id = request_id
    target = host.register_target(Path(target_path), Path(target_path).name)
    return host, target


def _webdav_host(tmp_path, backup, client, request_id, *, nextcloud=False):
    store_key = "nextcloud_store" if nextcloud else "webdav_store"
    host = mh.MaintenanceHost(
        backup_service=backup,
        **{store_key: _Store()},
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
        webdav_relation_decider=lambda _context: {
            "verdict": "safe_same_source",
            "reason": "weekly-diagnostics-fixture-explicit",
        },
    )
    if not nextcloud:
        host.webdav_list_versions()
    backup.host = host
    backup.request_id = request_id
    client.host = host
    client.request_id = request_id
    return host


def test_local_backup_maps_original_and_explanatory_progress_sequence(tmp_path):
    backup = _Backup(events=_progress_events())
    host, target = _local_host(tmp_path / "out.kgmbackup", backup, "local-progress")
    host.start_backup(
        request_id="local-progress",
        target_id=target["target_id"],
        password=None,
        explicit_plaintext=True,
    )
    status = _wait_phase(host, "local-progress", {"completed", "error"})
    assert status["phase"] == "completed", status
    assert status["progress"] is None
    labels = [_label(item["progress"]) for item in backup.observed]
    assert labels == [
        "准备备份",
        "备份数据库：复制数据库",
        "校验数据库快照（包含周计划历史）",
        "备份数据库：数据库快照完成",
        "复制资源：复制受管资源",
        "生成备份文件",
        "加密备份",
        "生成备份文件：备份文件生成完成",
        "校验数据：校验备份",
        "解密备份",
        "校验数据：校验完成",
        "完成备份：备份完成",
    ]
    blob = json.dumps(backup.observed, ensure_ascii=False)
    for raw in ("db_validate", "package", "encrypt", "decrypt", "resources", "verify"):
        assert raw not in blob


def test_webdav_progress_translates_commit_and_never_completes_before_upload(tmp_path):
    backup = _Backup(events=_progress_events())
    client = _Client()
    host = _webdav_host(tmp_path, backup, client, "webdav-ok")
    host.start_webdav_backup(request_id="webdav-ok", password="pw")
    status = _wait_phase(host, "webdav-ok", {"completed", "error"})
    assert status["phase"] == "completed", status
    assert status["progress"] is None
    labels = [_label(item["progress"]) for item in backup.observed]
    assert labels[-1] == "生成备份文件：本地备份包准备就绪"
    assert "校验数据：校验备份" in labels
    assert all("完成备份" not in label for label in labels)
    assert all("备份完成" not in label for label in labels)
    assert backup.observed[-1]["phase"] == "creating"
    assert backup.observed[-1]["progress"]["stage"] == "生成备份文件"
    assert backup.observed[-1]["progress"]["message"] == "本地备份包准备就绪"
    assert len(client.uploads) == 1
    assert client.pre_upload_phase == "creating"
    assert client.pre_upload_progress is not None
    assert client.pre_upload_progress["stage"] == "上传备份"
    assert client.pre_upload_progress["message"] is None
    assert "完成" not in json.dumps(client.pre_upload_progress, ensure_ascii=False)
    assert client.upload_progress_seen
    assert client.upload_progress_seen[0]["stage"] == "上传备份"
    assert client.upload_progress_seen[0]["message"] is None
    assert client.upload_progress_seen[0]["done"] == 1
    assert client.upload_progress_seen[0]["total"] == 2


def test_local_validation_failure_preserves_code_safe_message_and_diagnostics(
    tmp_path
):
    raw = "RAW_CANARY outdoor slot free_choice_1 config=secret C:\\secret\\db.sqlite"
    backup = _Backup(
        events=_progress_events()[:3],
        error=_validation_error(raw, _BASE_WEEKLY_DIAGNOSTIC),
    )
    host, target = _local_host(tmp_path / "failed.kgmbackup", backup, "local-invalid")
    series_calls = []
    host._record_local_series = lambda *args, **kwargs: series_calls.append(
        (args, kwargs)
    )
    host.start_backup(
        request_id="local-invalid",
        target_id=target["target_id"],
        password=None,
        explicit_plaintext=True,
    )
    status = _wait_phase(host, "local-invalid", {"error", "completed"})
    assert status["phase"] == "error"
    assert status["error"]["code"] == "BACKUP_DB_LOGICAL_INVALID"
    assert set(status["error"]) == {"code", "message", "committed", "next_action"}
    assert status["error"]["committed"] is False
    assert status["error"]["next_action"] == "retry"
    assert status["error"]["message"] == (
        "数据库快照校验失败，周计划第 19 版草稿的环境创设任务"
        "与所选游戏记录不一致。当前档案未更改。"
    )
    assert status["progress"]["stage"] == "校验数据库快照（包含周计划历史）"
    assert status["progress"]["message"] is None
    assert series_calls == []
    for item in backup.observed:
        label = _label(item["progress"])
        assert "完成备份" not in label
        assert "备份完成" not in label
        assert "上传备份" not in label
    assert "RAW_CANARY" not in json.dumps(status, ensure_ascii=False)
    _assert_weekly_failure_diagnostics(
        tmp_path,
        event_type="local_backup",
        error_code="BACKUP_FAILED",
        task_type="weekly_environment_setup",
        draft_version=19,
    )
    assert host.query({"request_id": "local-invalid"})["status"] == status


def test_webdav_validation_failure_maps_message_without_upload_and_no_advance(
    tmp_path
):
    diagnostic = {
        "task_type": "weekly_materials_generate",
        "draft_version": 19,
        "field_path": "dependencies.selected",
    }
    raw = "RAW_CANARY outdoor slot free_choice_1 config=secret C:\\secret\\db.sqlite"
    backup = _Backup(
        events=_progress_events()[:3],
        error=_validation_error(raw, diagnostic),
    )
    client = _Client()
    host = _webdav_host(tmp_path, backup, client, "webdav-invalid")
    series_calls = []
    host._record_webdav_series = lambda *args, **kwargs: series_calls.append(
        (args, kwargs)
    )
    host.start_webdav_backup(request_id="webdav-invalid", password="pw")
    status = _wait_phase(host, "webdav-invalid", {"error", "completed"})
    assert status["phase"] == "error"
    assert status["error"]["code"] == "BACKUP_DB_LOGICAL_INVALID"
    assert set(status["error"]) == {"code", "message", "committed", "next_action"}
    assert status["error"]["committed"] is False
    assert status["error"]["next_action"] == "retry"
    assert status["error"]["message"] == (
        "数据库快照校验失败，周计划第 19 版草稿的材料生成任务"
        "与所选游戏记录不一致。当前档案未更改，本次未上传到 WebDAV。"
    )
    assert client.uploads == []
    assert series_calls == []
    assert status["progress"]["stage"] == "校验数据库快照（包含周计划历史）"
    assert status["progress"]["message"] is None
    for item in backup.observed:
        label = _label(item["progress"])
        assert "完成备份" not in label
        assert "备份完成" not in label
        assert "上传备份" not in label
    assert "RAW_CANARY" not in json.dumps(status, ensure_ascii=False)
    _assert_weekly_failure_diagnostics(
        tmp_path,
        event_type="webdav_backup",
        error_code="WEBDAV_BACKUP_FAILED",
        task_type="weekly_materials_generate",
        draft_version=19,
    )
    assert host.query({"request_id": "webdav-invalid"})["status"] == status


def test_wrapped_validation_error_reads_cause_diagnostic_without_leaking(
    tmp_path
):
    cause = _validation_error(
        "RAW_CANARY_CAUSE",
        {
            "task_type": "weekly_environment_setup",
            "draft_version": 3,
            "field_path": "dependencies.selected",
        },
    )
    wrapped = mh.MaintenanceHostError(
        "BACKUP_DB_LOGICAL_INVALID", "RAW_CANARY_WRAPPER"
    )
    wrapped.__cause__ = cause
    backup = _Backup(error=wrapped)
    host, target = _local_host(tmp_path / "wrapped.kgmbackup", backup, "local-wrapped")
    host.start_backup(
        request_id="local-wrapped",
        target_id=target["target_id"],
        password=None,
        explicit_plaintext=True,
    )
    status = _wait_phase(host, "local-wrapped", {"error", "completed"})
    assert status["phase"] == "error"
    assert status["error"]["code"] == "BACKUP_DB_LOGICAL_INVALID"
    assert status["error"]["message"] == (
        "数据库快照校验失败，周计划第 3 版草稿的环境创设任务"
        "与所选游戏记录不一致。当前档案未更改。"
    )
    assert "RAW_CANARY" not in json.dumps(status, ensure_ascii=False)
    assert len(_wait_events(1)) == 1


def test_wrapped_illegal_task_uses_safe_base_message(tmp_path):
    cause = _validation_error(
        "RAW_CANARY_CAUSE",
        {
            "task_type": "weekly_habit_culture",
            "draft_version": 3,
            "field_path": "dependencies.selected",
        },
    )
    wrapped = mh.MaintenanceHostError(
        "BACKUP_DB_LOGICAL_INVALID", "RAW_CANARY_WRAPPER"
    )
    wrapped.__cause__ = cause
    backup = _Backup(error=wrapped)
    host, target = _local_host(
        tmp_path / "wrapped-illegal.kgmbackup", backup, "local-wrapped-illegal"
    )
    host.start_backup(
        request_id="local-wrapped-illegal",
        target_id=target["target_id"],
        password=None,
        explicit_plaintext=True,
    )
    status = _wait_phase(host, "local-wrapped-illegal", {"error", "completed"})
    assert status["phase"] == "error"
    assert status["error"]["code"] == "BACKUP_DB_LOGICAL_INVALID"
    assert status["error"]["message"] == "数据库快照校验失败。当前档案未更改。"
    assert "生活习惯培养" not in status["error"]["message"]
    assert "RAW_CANARY" not in json.dumps(status, ensure_ascii=False)
    assert len(_wait_events(1)) == 1
    payload, raw_text = _diag_payload(tmp_path)
    assert "weekly_backup_details" not in payload
    assert "RAW_CANARY" not in raw_text


_INVALID_DIAGNOSTICS = [
    pytest.param(_OMIT, id="missing-attribute"),
    pytest.param(None, id="none"),
    pytest.param([], id="list"),
    pytest.param("CANARY_STRING", id="string"),
    pytest.param(
        {k: v for k, v in _BASE_WEEKLY_DIAGNOSTIC.items() if k != "field_path"},
        id="missing-key",
    ),
    pytest.param(
        {**_BASE_WEEKLY_DIAGNOSTIC, "extra": "CANARY_EXTRA"},
        id="extra-key",
    ),
    pytest.param(
        {**_BASE_WEEKLY_DIAGNOSTIC, "task_type": "weekly_SECRET_CANARY"},
        id="unknown-task",
    ),
    pytest.param(
        {**_BASE_WEEKLY_DIAGNOSTIC, "task_type": "weekly_habit_culture"},
        id="illegal-habit-task",
    ),
    pytest.param(
        {**_BASE_WEEKLY_DIAGNOSTIC, "task_type": "weekly_games_select"},
        id="illegal-games-task",
    ),
    pytest.param(
        {**_BASE_WEEKLY_DIAGNOSTIC, "draft_version": 0},
        id="zero-version",
    ),
    pytest.param(
        {**_BASE_WEEKLY_DIAGNOSTIC, "draft_version": -3},
        id="negative-version",
    ),
    pytest.param(
        {**_BASE_WEEKLY_DIAGNOSTIC, "draft_version": True},
        id="bool-version",
    ),
    pytest.param(
        {**_BASE_WEEKLY_DIAGNOSTIC, "draft_version": 19.0},
        id="float-version",
    ),
    pytest.param(
        {**_BASE_WEEKLY_DIAGNOSTIC, "draft_version": "19"},
        id="string-version",
    ),
    pytest.param(
        {**_BASE_WEEKLY_DIAGNOSTIC, "draft_version": 2_147_483_648},
        id="over-max-version",
    ),
    pytest.param(
        {**_BASE_WEEKLY_DIAGNOSTIC, "draft_version": 10**18},
        id="huge-version",
    ),
    pytest.param(
        {**_BASE_WEEKLY_DIAGNOSTIC, "field_path": "dependencies.SECRET_CANARY"},
        id="unknown-field",
    ),
    pytest.param(
        {**_BASE_WEEKLY_DIAGNOSTIC, "field_path": "C:\\SECRET_CANARY"},
        id="path-field",
    ),
]


@pytest.mark.parametrize("diagnostic", _INVALID_DIAGNOSTICS)
def test_invalid_weekly_diagnostic_falls_back_without_persisting(
    tmp_path, diagnostic
):
    raw = "RAW_CANARY_INVALID dependencies.selected config=secret"
    backup = _Backup(error=_validation_error(raw, diagnostic))
    host, target = _local_host(
        tmp_path / "invalid-diag.kgmbackup", backup, "local-invalid-diag"
    )
    host.start_backup(
        request_id="local-invalid-diag",
        target_id=target["target_id"],
        password=None,
        explicit_plaintext=True,
    )
    status = _wait_phase(host, "local-invalid-diag", {"error", "completed"})
    assert status["phase"] == "error"
    assert status["error"]["code"] == "BACKUP_DB_LOGICAL_INVALID"
    assert status["error"]["message"] == "数据库快照校验失败。当前档案未更改。"
    events = _wait_events(1)
    assert len(events) == 1
    event = events[0]
    assert set(event) == _EVENT_KEYS
    assert event["error_code"] == "BACKUP_FAILED"
    payload, raw_text = _diag_payload(tmp_path)
    assert set(payload) == {"version", "events"}
    assert payload["events"] == [event]
    assert set(diagnostics_module.recent_events()[0]) == _EVENT_KEYS
    for forbidden in (
        "RAW_CANARY",
        "CANARY",
        "secret",
        "SECRET",
        "dependencies.selected",
    ):
        assert forbidden not in json.dumps(status, ensure_ascii=False)
        assert forbidden not in raw_text


def test_invalid_diagnostic_on_webdav_uses_safe_base_without_upload(
    tmp_path
):
    raw = "RAW_CANARY_INVALID dependencies.selected config=secret"
    backup = _Backup(
        error=_validation_error(
            raw,
            {**_BASE_WEEKLY_DIAGNOSTIC, "task_type": "weekly_games_select"},
        )
    )
    client = _Client()
    host = _webdav_host(tmp_path, backup, client, "webdav-invalid-diag")
    host.start_webdav_backup(request_id="webdav-invalid-diag", password="pw")
    status = _wait_phase(host, "webdav-invalid-diag", {"error", "completed"})
    assert status["phase"] == "error"
    assert status["error"]["code"] == "BACKUP_DB_LOGICAL_INVALID"
    assert status["error"]["message"] == (
        "数据库快照校验失败。当前档案未更改，本次未上传到 WebDAV。"
    )
    assert client.uploads == []
    events = _wait_events(1)
    assert len(events) == 1
    assert set(events[0]) == _EVENT_KEYS
    assert events[0]["error_code"] == "WEBDAV_BACKUP_FAILED"
    payload, raw_text = _diag_payload(tmp_path)
    assert set(payload) == {"version", "events"}
    assert "weekly_backup_details" not in payload
    assert "CANARY" not in json.dumps(status, ensure_ascii=False)
    assert "CANARY" not in raw_text


def test_weekly_diagnostic_accepts_legal_upper_bound(tmp_path):
    backup = _Backup(
        error=_validation_error(
            "RAW_CANARY_BOUND",
            {
                "task_type": "weekly_materials_generate",
                "draft_version": 2_147_483_647,
                "field_path": "dependencies.selected",
            },
        )
    )
    host, target = _local_host(tmp_path / "bound.kgmbackup", backup, "local-bound")
    host.start_backup(
        request_id="local-bound",
        target_id=target["target_id"],
        password=None,
        explicit_plaintext=True,
    )
    status = _wait_phase(host, "local-bound", {"error", "completed"})
    assert status["phase"] == "error"
    assert status["error"]["message"] == (
        "数据库快照校验失败，周计划第 2147483647 版草稿的材料生成任务"
        "与所选游戏记录不一致。当前档案未更改。"
    )
    assert "RAW_CANARY_BOUND" not in status["error"]["message"]
    assert len(_wait_events(1)) == 1


@pytest.mark.parametrize("mode", ["missing", "raises"])
def test_unavailable_weekly_validator_keeps_original_failure(
    tmp_path, monkeypatch, mode
):
    if mode == "missing":
        monkeypatch.delattr(diagnostics_module, "normalize_weekly_diagnostic")
    else:

        def broken(_value):
            raise RuntimeError("RAW_D2_CANARY")

        monkeypatch.setattr(
            diagnostics_module, "normalize_weekly_diagnostic", broken
        )
    record_calls = []
    original_record = diagnostics_module.record

    def spy_record(*args, **kwargs):
        result = original_record(*args, **kwargs)
        record_calls.append((args, kwargs))
        return result

    monkeypatch.setattr(diagnostics_module, "record", spy_record)
    backup = _Backup(
        error=_validation_error("RAW_CANARY", _BASE_WEEKLY_DIAGNOSTIC)
    )
    host, target = _local_host(
        tmp_path / "unavailable.kgmbackup", backup, "local-unavailable"
    )
    host.start_backup(
        request_id="local-unavailable",
        target_id=target["target_id"],
        password=None,
        explicit_plaintext=True,
    )
    status = _wait_phase(host, "local-unavailable", {"error", "completed"})
    assert status["phase"] == "error"
    assert status["error"]["code"] == "BACKUP_DB_LOGICAL_INVALID"
    assert status["error"]["message"] == "数据库快照校验失败。当前档案未更改。"
    blob = json.dumps(status, ensure_ascii=False)
    assert "RAW_CANARY" not in blob
    assert "RAW_D2_CANARY" not in blob
    deadline = time.monotonic() + 3.0
    while not record_calls and time.monotonic() < deadline:
        time.sleep(0.01)
    assert record_calls
    assert record_calls[0][1] == {}
    events = _wait_events(1)
    assert len(events) == 1
    event = events[0]
    assert set(event) == _EVENT_KEYS
    assert event["error_code"] == "BACKUP_FAILED"
    payload, raw_text = _diag_payload(tmp_path)
    assert set(payload) == {"version", "events"}
    assert payload["events"] == [event]
    assert "weekly_backup_details" not in payload
    assert "RAW_CANARY" not in raw_text


def test_other_failure_code_never_forwards_weekly_detail(
    tmp_path
):
    error = mh.MaintenanceHostError("BACKUP_DB_INTEGRITY", "RAW_CANARY")
    error.weekly_diagnostic = dict(_BASE_WEEKLY_DIAGNOSTIC)
    backup = _Backup(error=error)
    host, target = _local_host(
        tmp_path / "other-error.kgmbackup", backup, "local-other-error"
    )
    host.start_backup(
        request_id="local-other-error",
        target_id=target["target_id"],
        password=None,
        explicit_plaintext=True,
    )
    status = _wait_phase(host, "local-other-error", {"error", "completed"})
    assert status["phase"] == "error"
    assert status["error"]["code"] == "BACKUP_DB_INTEGRITY"
    assert status["error"]["message"] == "备份失败，当前档案未更改"
    events = _wait_events(1)
    assert len(events) == 1
    assert events[0]["error_code"] == "BACKUP_FAILED"
    payload, raw_text = _diag_payload(tmp_path)
    assert set(payload) == {"version", "events"}
    assert "weekly_backup_details" not in payload
    assert "RAW_CANARY" not in raw_text


def test_nextcloud_validation_failure_uses_fixed_nextcloud_name(tmp_path):
    raw = "RAW_CANARY outdoor slot free_choice_1 config=secret"
    backup = _Backup(
        error=_validation_error(raw, _BASE_WEEKLY_DIAGNOSTIC)
    )
    client = _Client()
    host = _webdav_host(
        tmp_path, backup, client, "nextcloud-invalid", nextcloud=True
    )
    host.start_nextcloud_backup(request_id="nextcloud-invalid", password="pw")
    status = _wait_phase(host, "nextcloud-invalid", {"error", "completed"})
    assert status["phase"] == "error"
    assert status["error"]["code"] == "BACKUP_DB_LOGICAL_INVALID"
    assert status["error"]["message"] == (
        "数据库快照校验失败，周计划第 19 版草稿的环境创设任务"
        "与所选游戏记录不一致。当前档案未更改，本次未上传到 Nextcloud。"
    )
    assert "WebDAV" not in status["error"]["message"]
    assert client.uploads == []
    _assert_weekly_failure_diagnostics(
        tmp_path,
        event_type="webdav_backup",
        error_code="WEBDAV_BACKUP_FAILED",
        task_type="weekly_environment_setup",
        draft_version=19,
    )


def test_nextcloud_fallback_message_avoids_webdav_wording(tmp_path):
    backup = _Backup(error=RuntimeError("raw"))
    client = _Client()
    host = _webdav_host(
        tmp_path, backup, client, "nextcloud-fallback", nextcloud=True
    )
    host.start_nextcloud_backup(request_id="nextcloud-fallback", password="pw")
    status = _wait_phase(host, "nextcloud-fallback", {"error", "completed"})
    assert status["phase"] == "error"
    assert status["error"]["message"] == "Nextcloud 备份失败，当前档案未更改"
    assert "WebDAV" not in status["error"]["message"]
    assert client.uploads == []
    assert len(_wait_events(1)) == 1
