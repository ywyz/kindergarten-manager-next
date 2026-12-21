from __future__ import annotations

import copy
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import UUID, uuid4

from .schemas import WEEK_DAYS

ALLOWED_ORIGIN = "http://127.0.0.1:5178"
CLASS_ID = "sun-1"
TERM_ID = "autumn-26"
WEEK_START = "2026-12-21"
SCHOOL_NAME = "向日葵幼儿园"
CLASS_NAME = "中一班"
TERM_NAME = "2026 学年第一学期"
SESSION_TTL_SECONDS = 1800.0


@dataclass(frozen=True)
class Identity:
    key: str
    name: str
    school: str
    class_id: str
    class_name: str


IDENTITIES: dict[str, Identity] = {
    "a": Identity("a", "林老师", "向日葵幼儿园", "sun-1", "中一班"),
    "b": Identity("b", "陈老师", "向日葵幼儿园", "sun-1", "中一班"),
    "c": Identity("c", "周老师", "向日葵幼儿园", "sun-2", "中二班"),
    "d": Identity("d", "李老师", "星星幼儿园", "moon-1", "大一班"),
}


class ServiceError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class SessionRecord:
    identity: Identity
    expires_at: float


@dataclass(frozen=True)
class OperationRecord:
    actor: str
    kind: str
    expected_version: int
    content: dict[str, Any] | None
    result: dict[str, Any]


def initial_content() -> dict[str, Any]:
    return {
        "days": [
            {
                "date": WEEK_DAYS[0],
                "morning_talk_topic": "",
                "group_activity_theme": "冬天来了（示例）",
            },
            {
                "date": WEEK_DAYS[1],
                "morning_talk_topic": "冬天的保暖小妙招（示例）",
                "group_activity_theme": "小手套配对（示例）",
            },
            {
                "date": WEEK_DAYS[2],
                "morning_talk_topic": "",
                "group_activity_theme": "小雪花飘呀飘（示例）",
            },
            {
                "date": WEEK_DAYS[3],
                "morning_talk_topic": "冬天的动物朋友（示例）",
                "group_activity_theme": "",
            },
            {
                "date": WEEK_DAYS[4],
                "morning_talk_topic": "周末的冬日计划（示例）",
                "group_activity_theme": "冬日运动会（示例）",
            },
        ],
        "games": {
            "collective_1": {"name": "滚雪球接力（示例）", "date": WEEK_DAYS[1]},
            "collective_2": None,
            "free_choice_1": {"name": "冬日小超市（示例）", "date": WEEK_DAYS[2]},
            "focus_area": {"name": "美工区：小雪人（示例）", "date": None},
        },
    }


def default_clock() -> float:
    return time.time()


def normalize_path_uuid(value: str) -> str:
    try:
        return str(UUID(value))
    except (ValueError, AttributeError, TypeError):
        return value


class ServiceState:
    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        session_ttl_seconds: float | None = None,
    ) -> None:
        self._clock = clock if clock is not None else default_clock
        self._session_ttl_seconds = (
            SESSION_TTL_SECONDS
            if session_ttl_seconds is None
            else session_ttl_seconds
        )
        self._lock = threading.RLock()
        self._sessions: dict[str, SessionRecord] = {}
        self._version = 1
        self._content = initial_content()
        self._summaries: list[dict[str, Any]] = []
        self._snapshots: dict[str, dict[str, Any]] = {}
        self._confirmation_by_draft_version: dict[int, str] = {}
        self._next_confirmation_version = 1
        self._operations: dict[str, OperationRecord] = {}

    def _require_session_locked(self, token: str) -> Identity:
        record = self._sessions.get(token)
        if record is None:
            raise ServiceError(401, "会话无效或已过期")
        if self._clock() >= record.expires_at:
            self._sessions.pop(token, None)
            raise ServiceError(401, "会话无效或已过期")
        return record.identity

    def _now_iso(self) -> str:
        return datetime.fromtimestamp(
            self._clock(), tz=timezone.utc
        ).isoformat()

    def _week_payload(self) -> dict[str, Any]:
        return {
            "class_id": CLASS_ID,
            "term_id": TERM_ID,
            "week_start": WEEK_START,
            "class_name": CLASS_NAME,
            "term_name": TERM_NAME,
            "version": self._version,
            "content": copy.deepcopy(self._content),
            "confirmations": copy.deepcopy(self._summaries),
        }

    def _new_token(self) -> str:
        while True:
            token = secrets.token_urlsafe(32)
            if token not in self._sessions:
                return token

    def create_session(self, teacher: str) -> dict[str, Any]:
        identity = IDENTITIES[teacher]
        with self._lock:
            token = self._new_token()
            self._sessions[token] = SessionRecord(
                identity=identity,
                expires_at=self._clock() + self._session_ttl_seconds,
            )
            return {
                "token": token,
                "teacher": identity.key,
                "name": identity.name,
                "school": identity.school,
                "class_name": identity.class_name,
            }

    def authenticate(self, token: str) -> Identity:
        with self._lock:
            return self._require_session_locked(token)

    def end_session(self, token: str) -> None:
        with self._lock:
            self._require_session_locked(token)
            self._sessions.pop(token, None)

    def read_week(self, token: str) -> dict[str, Any]:
        with self._lock:
            self._require_session_locked(token)
            return self._week_payload()

    def save(
        self,
        token: str,
        request_id: str,
        expected_version: int,
        content: dict[str, Any],
    ) -> dict[str, Any]:
        with self._lock:
            identity = self._require_session_locked(token)
            normalized = copy.deepcopy(content)
            existing = self._operations.get(request_id)
            if existing is not None:
                if (
                    existing.actor != identity.key
                    or existing.kind != "save"
                    or existing.expected_version != expected_version
                    or existing.content != normalized
                ):
                    raise ServiceError(
                        409, "同一请求编号已用于其他操作或内容"
                    )
                return copy.deepcopy(existing.result)
            if expected_version != self._version:
                raise ServiceError(
                    409, "共享周计划版本已变化，请刷新后重试"
                )
            self._version += 1
            self._content = copy.deepcopy(normalized)
            week = self._week_payload()
            self._operations[request_id] = OperationRecord(
                actor=identity.key,
                kind="save",
                expected_version=expected_version,
                content=copy.deepcopy(normalized),
                result=copy.deepcopy(week),
            )
            return copy.deepcopy(week)

    def confirm(
        self,
        token: str,
        request_id: str,
        expected_version: int,
    ) -> dict[str, Any]:
        with self._lock:
            identity = self._require_session_locked(token)
            existing = self._operations.get(request_id)
            if existing is not None:
                if (
                    existing.actor != identity.key
                    or existing.kind != "confirm"
                    or existing.expected_version != expected_version
                    or existing.content is not None
                ):
                    raise ServiceError(
                        409, "同一请求编号已用于其他操作或内容"
                    )
                return copy.deepcopy(existing.result)
            if expected_version != self._version:
                raise ServiceError(
                    409, "共享周计划版本已变化，请刷新后重试"
                )
            confirmation_id = self._confirmation_by_draft_version.get(
                self._version
            )
            if confirmation_id is None:
                confirmation_id = str(uuid4())
                while confirmation_id in self._snapshots:
                    confirmation_id = str(uuid4())
                snapshot = {
                    "confirmation_id": confirmation_id,
                    "confirmation_version": self._next_confirmation_version,
                    "version": self._version,
                    "confirmed_by": identity.name,
                    "confirmed_at": self._now_iso(),
                    "content": copy.deepcopy(self._content),
                }
                self._next_confirmation_version += 1
                self._confirmation_by_draft_version[self._version] = (
                    confirmation_id
                )
                self._snapshots[confirmation_id] = copy.deepcopy(snapshot)
                summary = {
                    key: snapshot[key]
                    for key in (
                        "confirmation_id",
                        "confirmation_version",
                        "version",
                        "confirmed_by",
                        "confirmed_at",
                    )
                }
                self._summaries.insert(0, summary)
            else:
                snapshot = self._snapshots[confirmation_id]
            result = copy.deepcopy(snapshot)
            self._operations[request_id] = OperationRecord(
                actor=identity.key,
                kind="confirm",
                expected_version=expected_version,
                content=None,
                result=copy.deepcopy(result),
            )
            return copy.deepcopy(result)

    def read_confirmation(
        self,
        token: str,
        confirmation_id: str,
    ) -> dict[str, Any]:
        with self._lock:
            self._require_session_locked(token)
            key = normalize_path_uuid(confirmation_id)
            snapshot = self._snapshots.get(key)
            if snapshot is None:
                raise ServiceError(404, "没有找到该确认版本")
            return copy.deepcopy(snapshot)

    def read_operation(
        self,
        token: str,
        request_id: str,
    ) -> dict[str, Any]:
        with self._lock:
            identity = self._require_session_locked(token)
            key = normalize_path_uuid(request_id)
            record = self._operations.get(key)
            if record is None or record.actor != identity.key:
                raise ServiceError(404, "没有找到该请求的回执")
            return {
                "kind": record.kind,
                "result": copy.deepcopy(record.result),
            }
