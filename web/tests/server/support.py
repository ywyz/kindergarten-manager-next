from __future__ import annotations

import asyncio
import atexit
import copy
import json
import socket
import sys
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from unittest import mock
from urllib.parse import unquote, urlsplit
from uuid import UUID, uuid4

SERVER_DIR = Path(__file__).resolve().parents[2] / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from web_gateway.api import create_app
from web_gateway.config import SESSION_COOKIE_NAME, SESSION_TTL_SECONDS
from web_gateway.upstream import (
    UpstreamInvalid,
    UpstreamResponse,
    UpstreamTimeout,
    UpstreamUnavailable,
)

ORIGIN = "https://127.0.0.1:8443"
HOST = "127.0.0.1:8443"
CSRF_HEADER = "X-CSRF-Token"
FIXTURE_DIST = Path(__file__).resolve().parent / "fixtures" / "dist"
FIXTURE_OUTSIDE = Path(__file__).resolve().parent / "fixtures" / "outside.txt"

SCHOOL_A = "11111111-1111-4111-8111-111111111111"
SCHOOL_B = "22222222-2222-4222-8222-222222222222"
TEACHER_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
TEACHER_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
TEACHER_C = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
TEACHER_D = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
TEACHER_U = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
CLASS_A1 = "10000000-0000-4000-8000-000000000001"
CLASS_A2 = "10000000-0000-4000-8000-000000000002"
CLASS_B1 = "20000000-0000-4000-8000-000000000001"
TERM_1 = "30000000-0000-4000-8000-000000000001"
TERM_2 = "30000000-0000-4000-8000-000000000002"
WEEK_1 = "2026-12-21"
WEEK_2 = "2026-12-28"
WEEK_DAYS_1 = (
    "2026-12-21",
    "2026-12-22",
    "2026-12-23",
    "2026-12-24",
    "2026-12-25",
)
WEEK_DAYS_2 = (
    "2026-12-28",
    "2026-12-29",
    "2026-12-30",
    "2026-12-31",
    "2027-01-01",
)
GAME_KEYS = ("collective_1", "collective_2", "free_choice_1", "focus_area")

EVENT_LOOP = asyncio.new_event_loop()
EVENT_LOOP.run_until_complete(asyncio.sleep(0))


class FakeClock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class NetworkGuard:
    def __init__(self) -> None:
        self._patches: list[mock._patch] = []

    def start(self) -> None:
        def blocked(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("outbound network is blocked in tests")

        targets = [
            (socket, "create_connection"),
            (socket, "getaddrinfo"),
            (socket, "gethostbyname"),
            (socket.socket, "connect"),
            (socket.socket, "connect_ex"),
            (socket.socket, "sendto"),
            ("urllib.request.urlopen", None),
            ("http.client.HTTPConnection.connect", None),
            ("http.client.HTTPSConnection.connect", None),
        ]
        for target, attribute in targets:
            if attribute is None:
                patcher = mock.patch(target, side_effect=blocked)
            else:
                patcher = mock.patch.object(
                    target, attribute, side_effect=blocked
                )
            patcher.start()
            self._patches.append(patcher)

    def stop(self) -> None:
        while self._patches:
            self._patches.pop().stop()

    def __enter__(self) -> "NetworkGuard":
        self.start()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.stop()


class ASGIResponse:
    def __init__(
        self,
        status_code: int,
        raw_headers: list[tuple[bytes, bytes]],
        body: bytes,
    ) -> None:
        self.status_code = status_code
        self.raw_headers = raw_headers
        self.body = body
        self.headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in raw_headers
        }
        self.header_values: dict[str, list[str]] = {}
        for key, value in raw_headers:
            self.header_values.setdefault(
                key.decode("latin-1").lower(), []
            ).append(value.decode("latin-1"))

    def get_all(self, name: str) -> list[str]:
        return self.header_values.get(name.lower(), [])

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    def text(self) -> str:
        return self.body.decode("utf-8")

class ASGIClient:
    def __init__(
        self,
        app: Any,
        *,
        default_host: str | None = HOST,
        scheme: str = "https",
        server: tuple[str, int] = ("127.0.0.1", 8443),
    ) -> None:
        self.app = app
        self.default_host = default_host
        self.scheme = scheme
        self.server = server
        self.loop = EVENT_LOOP

    def _build(
        self,
        method: str,
        path: str,
        body: Any,
        headers: Mapping[str, str] | list[tuple[str, str]] | None,
    ) -> tuple[dict[str, Any], bytes]:
        if isinstance(body, bytes):
            raw = body
            default_ct = "application/json"
        elif isinstance(body, str):
            raw = body.encode("utf-8")
            default_ct = "application/json"
        elif body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            default_ct = "application/json"
        else:
            raw = b""
            default_ct = None
        if headers is None:
            items: list[tuple[str, str]] = []
        elif isinstance(headers, Mapping):
            items = list(headers.items())
        else:
            items = list(headers)
        names = {str(key).lower() for key, _ in items}
        if self.default_host is not None and "host" not in names:
            items.append(("Host", self.default_host))
        raw_headers: list[tuple[bytes, bytes]] = []
        if default_ct is not None and "content-type" not in names:
            raw_headers.append(
                (b"content-type", default_ct.encode("ascii"))
            )
        for key, value in items:
            raw_headers.append(
                (
                    str(key).lower().encode("latin-1"),
                    str(value).encode("latin-1"),
                )
            )
        if "?" in path:
            path_part, query_part = path.split("?", 1)
        else:
            path_part, query_part = path, ""
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": self.scheme,
            "path": unquote(path_part),
            "raw_path": path_part.encode("ascii", "ignore"),
            "query_string": query_part.encode("ascii"),
            "headers": raw_headers,
            "client": ("127.0.0.1", 54321),
            "server": self.server,
            "root_path": "",
        }
        return scope, raw

    async def request_async(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        headers: Mapping[str, str] | list[tuple[str, str]] | None = None,
        chunks: list[bytes] | None = None,
    ) -> ASGIResponse:
        scope, raw = self._build(method, path, body, headers)
        messages: list[dict[str, Any]] = []
        body_chunks = (
            list(chunks) if chunks is not None else ([raw] if raw else [])
        )
        index = 0
        delivered_end = False
        self.body_messages_delivered = 0
        done_event = asyncio.Event()

        async def receive() -> dict[str, Any]:
            nonlocal index, delivered_end
            if index < len(body_chunks):
                chunk = body_chunks[index]
                index += 1
                self.body_messages_delivered += 1
                more = index < len(body_chunks)
                if not more:
                    delivered_end = True
                return {
                    "type": "http.request",
                    "body": chunk,
                    "more_body": more,
                }
            if not delivered_end:
                delivered_end = True
                return {
                    "type": "http.request",
                    "body": b"",
                    "more_body": False,
                }
            await done_event.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            messages.append(message)

        try:
            await self.app(scope, receive, send)
        finally:
            done_event.set()
        start = next(
            message
            for message in messages
            if message["type"] == "http.response.start"
        )
        body_bytes = b"".join(
            message.get("body", b"")
            for message in messages
            if message["type"] == "http.response.body"
        )
        return ASGIResponse(
            start["status"],
            list(start.get("headers", [])),
            body_bytes,
        )

    def request(self, method: str, path: str, **kwargs: Any) -> ASGIResponse:
        return self.loop.run_until_complete(
            self.request_async(method, path, **kwargs)
        )

UNSET = object()
WRITE_METHODS = {"POST", "PUT", "DELETE", "PATCH"}


class Tab:
    def __init__(
        self, app: Any, *, host: str | None = HOST, origin: str = ORIGIN
    ) -> None:
        self.client = ASGIClient(app, default_host=None)
        self.host = host
        self.origin = origin
        self.cookie: str | None = None
        self.csrf: str | None = None

    def request(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        headers: Mapping[str, str] | list[tuple[str, str]] | None = None,
        origin: Any = UNSET,
        host: Any = UNSET,
        cookie: Any = UNSET,
        csrf: Any = UNSET,
        update_state: bool = True,
    ) -> ASGIResponse:
        items: list[tuple[str, str]] = []
        if headers is not None:
            items = (
                list(headers.items())
                if isinstance(headers, Mapping)
                else list(headers)
            )
        lower_names = {str(key).lower() for key, _ in items}
        effective_host = self.host if host is UNSET else host
        if effective_host is not None and "host" not in lower_names:
            items.append(("Host", effective_host))
        effective_origin = (
            self.origin
            if origin is UNSET and method.upper() in WRITE_METHODS
            else (None if origin is UNSET else origin)
        )
        if effective_origin is not None and "origin" not in lower_names:
            items.append(("Origin", effective_origin))
        effective_cookie = self.cookie if cookie is UNSET else cookie
        if effective_cookie is not None and "cookie" not in lower_names:
            items.append(
                ("Cookie", f"{SESSION_COOKIE_NAME}={effective_cookie}")
            )
        effective_csrf = self.csrf if csrf is UNSET else csrf
        if (
            effective_csrf is not None
            and CSRF_HEADER.lower() not in lower_names
        ):
            items.append((CSRF_HEADER, effective_csrf))
        response = self.client.request(method, path, body=body, headers=items)
        if update_state:
            self._update(response)
        return response

    def _update(self, response: ASGIResponse) -> None:
        for raw in response.get_all("set-cookie"):
            first = raw.split(";", 1)[0]
            if "=" not in first:
                continue
            name, value = first.split("=", 1)
            if name.strip() != SESSION_COOKIE_NAME:
                continue
            value = value.strip()
            compact = raw.lower().replace(" ", "")
            if not value or "max-age=0" in compact:
                self.cookie = None
                if response.status_code == 204:
                    self.csrf = None
            else:
                self.cookie = value
        if response.status_code == 200:
            try:
                payload = response.json()
            except Exception:
                payload = None
            if isinstance(payload, dict) and isinstance(
                payload.get("csrf"), str
            ):
                self.csrf = payload["csrf"]

    def get(self, path: str, **kwargs: Any) -> ASGIResponse:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, body: Any = None, **kwargs: Any) -> ASGIResponse:
        return self.request("POST", path, body=body, **kwargs)

    def put(self, path: str, body: Any = None, **kwargs: Any) -> ASGIResponse:
        return self.request("PUT", path, body=body, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> ASGIResponse:
        return self.request("DELETE", path, **kwargs)

TEACHERS: dict[str, dict[str, Any]] = {
    TEACHER_A: {
        "name": "林老师",
        "school_id": SCHOOL_A,
        "school_name": "向日葵幼儿园",
        "class_id": CLASS_A1,
    },
    TEACHER_B: {
        "name": "陈老师",
        "school_id": SCHOOL_A,
        "school_name": "向日葵幼儿园",
        "class_id": CLASS_A1,
    },
    TEACHER_C: {
        "name": "周老师",
        "school_id": SCHOOL_A,
        "school_name": "向日葵幼儿园",
        "class_id": CLASS_A2,
    },
    TEACHER_D: {
        "name": "李老师",
        "school_id": SCHOOL_B,
        "school_name": "星星幼儿园",
        "class_id": CLASS_B1,
    },
    TEACHER_U: {
        "name": "赵老师",
        "school_id": SCHOOL_A,
        "school_name": "向日葵幼儿园",
        "class_id": None,
    },
}
CLASSES: dict[str, dict[str, str]] = {
    CLASS_A1: {
        "display_name": "中一班",
        "school_id": SCHOOL_A,
        "grade": "middle",
    },
    CLASS_A2: {
        "display_name": "中二班",
        "school_id": SCHOOL_A,
        "grade": "middle",
    },
    CLASS_B1: {
        "display_name": "大一班",
        "school_id": SCHOOL_B,
        "grade": "large",
    },
}
TERMS: dict[str, dict[str, str]] = {
    TERM_1: {
        "name": "2026 学年第一学期",
        "start_date": "2026-08-31",
        "end_date": "2027-01-29",
    },
    TERM_2: {
        "name": "2026 学年第二学期",
        "start_date": "2027-02-22",
        "end_date": "2027-06-25",
    },
}
CODES = {
    "join-a": TEACHER_A,
    "join-b": TEACHER_B,
    "join-c": TEACHER_C,
    "join-d": TEACHER_D,
    "join-u": TEACHER_U,
    "recovery-a": TEACHER_A,
    "recovery-b": TEACHER_B,
}

class FakeUpstream:
    def __init__(self, clock: FakeClock | None = None) -> None:
        self._clock = clock if clock is not None else FakeClock()
        self._lock = threading.RLock()
        self.calls: list[tuple[str, str, str | None, Any]] = []
        self.scripted: list[Any] = []
        self.mutator: Any = None
        self.lose_next_save_response = False
        self.lose_next_confirm_response = False
        self._raise_after = False
        self._tokens: dict[str, str] = {}
        self._expired_tokens: set[str] = set()
        self._token_counter = 0
        self._confirmation_counter = 0
        self._codes = dict(CODES)
        self._memberships = {
            teacher_id: info["class_id"]
            for teacher_id, info in TEACHERS.items()
        }
        self._class_names = {cid: meta["display_name"] for cid, meta in CLASSES.items()}
        self._weeks: dict[tuple[str, str, str], dict[str, Any]] = {}

    def _error(self, status: int) -> UpstreamResponse:
        return UpstreamResponse(
            status, b'{"detail":"UPSTREAM-INTERNAL-MARKER"}'
        )

    def _classes_for_school(self, school_id: str) -> list[dict[str, str]]:
        return [
            {
                "class_id": class_id,
                "display_name": self._class_names[class_id],
            }
            for class_id, meta in CLASSES.items()
            if meta["school_id"] == school_id
        ]

    def _membership_raw(self, teacher_id: str) -> dict[str, Any] | None:
        class_id = self._memberships[teacher_id]
        if class_id is None:
            return None
        info = TEACHERS[teacher_id]
        return {
            "teacher_id": teacher_id,
            "school_id": info["school_id"],
            "class_id": class_id,
            "class_name": self._class_names[class_id],
            "selected_at": "2026-12-01T00:00:00+00:00",
        }

    def _week_state(
        self, class_id: str, term_id: str, week_start: str
    ) -> dict[str, Any]:
        key = (class_id, term_id, week_start)
        if key not in self._weeks:
            self._weeks[key] = {
                "version": 0,
                "content": {
                    "days": [],
                    "games": {name: None for name in GAME_KEYS},
                },
                "confirmations": {},
                "confirmation_by_version": {},
                "latest_confirmation_id": None,
                "next_confirmation_version": 1,
                "operations": {},
            }
        return self._weeks[key]

    def set_week(
        self,
        *,
        class_id: str = CLASS_A1,
        term_id: str = TERM_1,
        week_start: str = WEEK_1,
        version: int = 0,
        content: Any = None,
    ) -> None:
        with self._lock:
            state = self._week_state(class_id, term_id, week_start)
            state["version"] = version
            if content is not None:
                state["content"] = copy.deepcopy(content)

    def rename_class(self, class_id: str, display_name: str) -> None:
        with self._lock:
            self._class_names[class_id] = display_name

    def expire_token(self, token: str) -> None:
        with self._lock:
            self._expired_tokens.add(token)

    def script(self, item: Any) -> None:
        with self._lock:
            self.scripted.append(item)

    def calls_matching(
        self, method: str, path_suffix: str
    ) -> list[tuple[str, str, str | None, Any]]:
        with self._lock:
            return [
                call
                for call in self.calls
                if call[0] == method and call[1].endswith(path_suffix)
            ]

    def _auth(self, bearer: str | None) -> str | None:
        if (
            bearer is None
            or bearer not in self._tokens
            or bearer in self._expired_tokens
        ):
            return None
        return self._tokens[bearer]

    def _new_token(self, teacher_id: str) -> str:
        self._token_counter += 1
        token = f"synthetic-upstream-token-{self._token_counter:04d}"
        self._tokens[token] = teacher_id
        return token

    def request(
        self,
        method: str,
        path: str,
        *,
        bearer: str | None = None,
        payload: Any = None,
    ) -> UpstreamResponse:
        with self._lock:
            self.calls.append((method, path, bearer, copy.deepcopy(payload)))
            if self.scripted:
                item = self.scripted.pop(0)
                if isinstance(item, BaseException):
                    raise item
                if isinstance(item, UpstreamResponse):
                    return item
                if isinstance(item, int):
                    return self._error(item)
                raise AssertionError(f"bad scripted item: {item!r}")
            status, data = self._dispatch(method, path, bearer, payload)
            if status != 200:
                return self._error(status)
            if self.mutator is not None:
                data = self.mutator(method, path, copy.deepcopy(data))
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            if self._raise_after:
                self._raise_after = False
                raise UpstreamTimeout()
            return UpstreamResponse(200, body)

    def _dispatch(
        self,
        method: str,
        path: str,
        bearer: str | None,
        payload: Any,
    ) -> tuple[int, Any]:
        prefix = "/api/collaboration/"
        if not path.startswith(prefix):
            return 404, None
        rest = path[len(prefix):]
        if rest == "redeem":
            return self._redeem(payload) if method == "POST" else (405, None)
        if rest == "me":
            return self._me(bearer) if method == "GET" else (405, None)
        if rest == "classes":
            return self._classes(bearer) if method == "GET" else (405, None)
        if rest == "me/class":
            if method == "GET":
                return self._my_class(bearer)
            if method == "PUT":
                return self._set_my_class(bearer, payload)
            return 405, None
        if rest == "me/class/promotion":
            return self._promotion(bearer) if method == "GET" else (405, None)
        parts = rest.split("/")
        if (
            len(parts) in (5, 6, 7)
            and parts[0] == "classes"
            and parts[2] == "weekly"
        ):
            return self._weekly(
                method,
                parts[1],
                parts[3],
                parts[4],
                parts[5:],
                bearer,
                payload,
            )
        return 404, None

    def _redeem(self, payload: Any) -> tuple[int, Any]:
        if type(payload) is not dict or set(payload) != {"code"}:
            return 422, None
        code = payload["code"]
        if type(code) is not str:
            return 422, None
        teacher_id = self._codes.pop(code, None)
        if teacher_id is None:
            return 404, None
        token = self._new_token(teacher_id)
        info = TEACHERS[teacher_id]
        return 200, {
            "token": token,
            "token_id": f"90000000-0000-4000-8000-{self._token_counter:012d}",
            "teacher_id": teacher_id,
            "teacher_name": info["name"],
            "school_id": info["school_id"],
            "school_name": info["school_name"],
            "purpose": "recovery" if code.startswith("recovery") else "join",
            "membership": self._membership_raw(teacher_id),
        }

    def _me(self, bearer: str | None) -> tuple[int, Any]:
        teacher_id = self._auth(bearer)
        if teacher_id is None:
            return 401, None
        info = TEACHERS[teacher_id]
        return 200, {
            "teacher_id": teacher_id,
            "display_name": info["name"],
            "school_id": info["school_id"],
            "school_name": info["school_name"],
        }

    def _classes(self, bearer: str | None) -> tuple[int, Any]:
        teacher_id = self._auth(bearer)
        if teacher_id is None:
            return 401, None
        info = TEACHERS[teacher_id]
        return 200, self._classes_for_school(info["school_id"])

    def _my_class(self, bearer: str | None) -> tuple[int, Any]:
        teacher_id = self._auth(bearer)
        if teacher_id is None:
            return 401, None
        return 200, self._membership_raw(teacher_id)

    def _set_my_class(
        self, bearer: str | None, payload: Any
    ) -> tuple[int, Any]:
        teacher_id = self._auth(bearer)
        if teacher_id is None:
            return 401, None
        if type(payload) is not dict or set(payload) != {"class_id"}:
            return 422, None
        raw_class_id = payload["class_id"]
        if type(raw_class_id) is not str:
            return 422, None
        try:
            class_id = str(UUID(raw_class_id))
        except (ValueError, AttributeError, TypeError):
            return 422, None
        if self._memberships[teacher_id] is not None:
            return 409, None
        meta = CLASSES.get(class_id)
        if (
            meta is None
            or meta["school_id"] != TEACHERS[teacher_id]["school_id"]
        ):
            return 404, None
        self._memberships[teacher_id] = class_id
        return 200, self._membership_raw(teacher_id)

    def _promotion(self, bearer: str | None) -> tuple[int, Any]:
        teacher_id = self._auth(bearer)
        if teacher_id is None:
            return 401, None
        class_id = self._memberships[teacher_id]
        if class_id is None:
            return 404, None
        meta = CLASSES[class_id]
        terms = [
            {
                "term_id": term_id,
                "name": term["name"],
                "start_date": term["start_date"],
                "end_date": term["end_date"],
            }
            for term_id, term in TERMS.items()
        ]
        return 200, {
            "class_id": class_id,
            "class_name": self._class_names[class_id],
            "grade": meta["grade"],
            "version": 1,
            "terms": terms,
        }

    def _week_scope(
        self,
        bearer: str | None,
        class_id: str,
        term_id: str,
        week_start: str,
    ) -> tuple[int | None, str | None, dict[str, str] | None]:
        teacher_id = self._auth(bearer)
        if teacher_id is None:
            return 401, None, None
        if self._memberships[teacher_id] != class_id:
            return 403, None, None
        if class_id not in CLASSES:
            return 404, None, None
        term = TERMS.get(term_id)
        if term is None:
            return 422, None, None
        try:
            week_date = date.fromisoformat(week_start)
        except (ValueError, TypeError):
            return 422, None, None
        if week_date.weekday() != 0:
            return 422, None, None
        start_date = date.fromisoformat(term["start_date"])
        end_date = date.fromisoformat(term["end_date"])
        if (
            week_date < start_date
            or week_date + timedelta(days=4) > end_date
        ):
            return 422, None, None
        return None, teacher_id, term

    def _week_payload(
        self,
        state: dict[str, Any],
        class_id: str,
        term_id: str,
        week_start: str,
    ) -> dict[str, Any]:
        latest_id = state["latest_confirmation_id"]
        confirmation = (
            copy.deepcopy(state["confirmations"][latest_id])
            if latest_id is not None
            else None
        )
        return {
            "class_id": class_id,
            "term_id": term_id,
            "week_start": week_start,
            "class_name": self._class_names[class_id],
            "term_name": TERMS[term_id]["name"],
            "version": state["version"],
            "content": copy.deepcopy(state["content"]),
            "confirmation": confirmation,
        }

    def _weekly(
        self,
        method: str,
        class_id: str,
        term_id: str,
        week_start: str,
        tail: list[str],
        bearer: str | None,
        payload: Any,
    ) -> tuple[int, Any]:
        error, teacher_id, _term = self._week_scope(
            bearer, class_id, term_id, week_start
        )
        if error is not None:
            return error, None
        state = self._week_state(class_id, term_id, week_start)
        if not tail:
            if method != "GET":
                return 405, None
            return 200, self._week_payload(
                state, class_id, term_id, week_start
            )
        if tail == ["save"]:
            if method != "POST":
                return 405, None
            return self._save(
                state, teacher_id, class_id, term_id, week_start, payload
            )
        if tail == ["confirm"]:
            if method != "POST":
                return 405, None
            return self._confirm(
                state, teacher_id, class_id, term_id, week_start, payload
            )
        if len(tail) == 2 and tail[0] == "confirmations":
            if method != "GET":
                return 405, None
            snapshot = state["confirmations"].get(tail[1])
            if snapshot is None:
                return 404, None
            return 200, copy.deepcopy(snapshot)
        if len(tail) == 2 and tail[0] == "operations":
            if method != "GET":
                return 405, None
            record = state["operations"].get(tail[1])
            if record is None or record["actor"] != teacher_id:
                return 404, None
            return 200, {
                "request_id": tail[1],
                "kind": record["kind"],
                "result": copy.deepcopy(record["result"]),
            }
        return 404, None

    def _save(
        self,
        state: dict[str, Any],
        teacher_id: str | None,
        class_id: str,
        term_id: str,
        week_start: str,
        payload: Any,
    ) -> tuple[int, Any]:
        if type(payload) is not dict or set(payload) != {
            "request_id",
            "expected_version",
            "content",
        }:
            return 422, None
        request_id = payload["request_id"]
        expected = payload["expected_version"]
        content = payload["content"]
        if type(request_id) is not str:
            return 422, None
        if type(expected) is not int or expected < 0:
            return 422, None
        if type(content) is not dict or set(content) != {"days", "games"}:
            return 422, None
        existing = state["operations"].get(request_id)
        if existing is not None:
            if (
                existing["actor"] != teacher_id
                or existing["kind"] != "save"
                or existing["expected_version"] != expected
                or existing["content"] != content
            ):
                return 409, None
            replay = copy.deepcopy(existing["result"])
            replay["replayed"] = True
            return 200, replay
        if expected != state["version"]:
            return 409, None
        state["version"] += 1
        state["content"] = copy.deepcopy(content)
        data = self._week_payload(state, class_id, term_id, week_start)
        data["request_id"] = request_id
        data["replayed"] = False
        state["operations"][request_id] = {
            "actor": teacher_id,
            "kind": "save",
            "expected_version": expected,
            "content": copy.deepcopy(content),
            "result": copy.deepcopy(data),
        }
        if self.lose_next_save_response:
            self.lose_next_save_response = False
            self._raise_after = True
        return 200, data

    def _confirm(
        self,
        state: dict[str, Any],
        teacher_id: str | None,
        class_id: str,
        term_id: str,
        week_start: str,
        payload: Any,
    ) -> tuple[int, Any]:
        if type(payload) is not dict or set(payload) != {
            "request_id",
            "expected_version",
        }:
            return 422, None
        request_id = payload["request_id"]
        expected = payload["expected_version"]
        if type(request_id) is not str:
            return 422, None
        if type(expected) is not int or expected < 0:
            return 422, None
        existing = state["operations"].get(request_id)
        if existing is not None:
            if (
                existing["actor"] != teacher_id
                or existing["kind"] != "confirm"
                or existing["expected_version"] != expected
            ):
                return 409, None
            replay = copy.deepcopy(existing["result"])
            replay["replayed"] = True
            return 200, replay
        if expected != state["version"] or state["version"] == 0:
            return 409, None
        confirmation_id = state["confirmation_by_version"].get(expected)
        if confirmation_id is None:
            self._confirmation_counter += 1
            confirmation_id = (
                "70000000-0000-4000-8000-"
                f"{self._confirmation_counter:012d}"
            )
            meta = CLASSES[class_id]
            snapshot = {
                "confirmation_id": confirmation_id,
                "confirmation_version": state["next_confirmation_version"],
                "version": expected,
                "class_id": class_id,
                "term_id": term_id,
                "week_start": week_start,
                "class_name": self._class_names[class_id],
                "grade": meta["grade"],
                "term_name": TERMS[term_id]["name"],
                "content": copy.deepcopy(state["content"]),
                "confirmed_by": teacher_id,
                "confirmed_at": datetime.fromtimestamp(
                    self._clock(), tz=timezone.utc
                ).isoformat(),
            }
            state["next_confirmation_version"] += 1
            state["confirmations"][confirmation_id] = snapshot
            state["confirmation_by_version"][expected] = confirmation_id
            state["latest_confirmation_id"] = confirmation_id
        data = copy.deepcopy(state["confirmations"][confirmation_id])
        data["request_id"] = request_id
        data["replayed"] = False
        state["operations"][request_id] = {
            "actor": teacher_id,
            "kind": "confirm",
            "expected_version": expected,
            "content": None,
            "result": copy.deepcopy(data),
        }
        if self.lose_next_confirm_response:
            self.lose_next_confirm_response = False
            self._raise_after = True
        return 200, data

def week_dates_for(week_start: str) -> list[str]:
    start = date.fromisoformat(week_start)
    return [(start + timedelta(days=offset)).isoformat() for offset in range(5)]


def blank_content(week_start: str = WEEK_1) -> dict[str, Any]:
    return {
        "days": [
            {
                "date": day,
                "morning_talk_topic": "",
                "group_activity_theme": "",
            }
            for day in week_dates_for(week_start)
        ],
        "games": {key: None for key in GAME_KEYS},
    }


def new_id() -> str:
    return str(uuid4())


def week_path(
    class_id: str = CLASS_A1,
    term_id: str = TERM_1,
    week_start: str = WEEK_1,
    suffix: str = "",
) -> str:
    return (
        f"/api/web/classes/{class_id}/weekly/{term_id}/{week_start}{suffix}"
    )


class ServerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.upstream = FakeUpstream(clock=self.clock)
        self.app = create_app(
            clock=self.clock,
            session_ttl_seconds=SESSION_TTL_SECONDS,
            transport=self.upstream,
            frontend_dir=FIXTURE_DIST,
            allowed_origin=ORIGIN,
        )
        self.guard = NetworkGuard()
        self.guard.start()
        self.addCleanup(self.guard.stop)

    def new_tab(self, **kwargs: Any) -> Tab:
        return Tab(self.app, origin=kwargs.pop("origin", ORIGIN), host=kwargs.pop("host", HOST), **kwargs)

    def login(
        self, tab: Tab, code: str = "join-a", *, expect: int = 200, **kwargs: Any
    ) -> ASGIResponse:
        response = tab.post("/api/web/session", {"code": code}, **kwargs)
        self.assertEqual(response.status_code, expect, response.text())
        if expect == 200:
            payload = response.json()
            self.assert_context(payload)
            self.assertTrue(tab.cookie)
            self.assertEqual(tab.csrf, payload["csrf"])
        return response

    def login_tab(self, code: str = "join-a") -> Tab:
        tab = self.new_tab()
        self.login(tab, code)
        return tab

    def assert_no_store_json(self, response: ASGIResponse) -> None:
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")
        self.assertEqual(
            response.headers.get("x-content-type-options"), "nosniff"
        )
        self.assertEqual(
            response.headers.get("content-type"),
            "application/json; charset=utf-8",
        )
        self.assertNotIn("access-control-allow-origin", response.headers)

    def assert_detail_error(
        self, response: ASGIResponse, status: int
    ) -> str:
        self.assertEqual(response.status_code, status, response.text())
        payload = response.json()
        self.assertEqual(set(payload), {"detail"})
        detail = payload["detail"]
        self.assertIsInstance(detail, str)
        self.assertTrue(detail.strip())
        self.assertNotIn("UPSTREAM-INTERNAL-MARKER", detail)
        self.assert_no_store_json(response)
        return detail

    def assert_context(self, payload: Any) -> None:
        self.assertEqual(
            set(payload),
            {
                "teacher_id",
                "name",
                "school",
                "class_id",
                "class_name",
                "classes",
                "terms",
                "csrf",
            },
        )
        UUID(payload["teacher_id"])
        self.assertIsInstance(payload["name"], str)
        self.assertIsInstance(payload["school"], str)
        self.assertIsInstance(payload["csrf"], str)
        self.assertGreaterEqual(len(payload["csrf"]), 32)
        if payload["class_id"] is None:
            self.assertIsNone(payload["class_name"])
            self.assertEqual(payload["terms"], [])
        else:
            UUID(payload["class_id"])
            self.assertIsInstance(payload["class_name"], str)
        for item in payload["classes"]:
            self.assertEqual(set(item), {"class_id", "display_name"})
            UUID(item["class_id"])
            self.assertIsInstance(item["display_name"], str)
        for term in payload["terms"]:
            self.assertEqual(
                set(term),
                {"term_id", "name", "start_date", "end_date"},
            )
            UUID(term["term_id"])
            date.fromisoformat(term["start_date"])
            date.fromisoformat(term["end_date"])

    def save(
        self,
        tab: Tab,
        content: Any,
        expected_version: int,
        *,
        request_id: str | None = None,
        path: str | None = None,
        class_id: str = CLASS_A1,
        term_id: str = TERM_1,
        week_start: str = WEEK_1,
        expect: int = 200,
        **kwargs: Any,
    ) -> tuple[ASGIResponse, str]:
        rid = request_id or new_id()
        target = path or week_path(
            class_id, term_id, week_start, "/save"
        )
        response = tab.post(
            target,
            {
                "request_id": rid,
                "expected_version": expected_version,
                "content": content,
            },
            **kwargs,
        )
        self.assertEqual(response.status_code, expect, response.text())
        return response, rid

    def confirm(
        self,
        tab: Tab,
        expected_version: int,
        *,
        request_id: str | None = None,
        path: str | None = None,
        class_id: str = CLASS_A1,
        term_id: str = TERM_1,
        week_start: str = WEEK_1,
        expect: int = 200,
        **kwargs: Any,
    ) -> tuple[ASGIResponse, str]:
        rid = request_id or new_id()
        target = path or week_path(
            class_id, term_id, week_start, "/confirm"
        )
        response = tab.post(
            target,
            {"request_id": rid, "expected_version": expected_version},
            **kwargs,
        )
        self.assertEqual(response.status_code, expect, response.text())
        return response, rid

    def get_week(
        self,
        tab: Tab,
        *,
        path: str | None = None,
        expect: int = 200,
        **kwargs: Any,
    ) -> ASGIResponse:
        response = tab.get(path or week_path(), **kwargs)
        self.assertEqual(response.status_code, expect, response.text())
        return response

    def put_class(
        self,
        tab: Tab,
        class_id: str,
        *,
        expect: int = 200,
        **kwargs: Any,
    ) -> ASGIResponse:
        response = tab.put(
            "/api/web/me/class", {"class_id": class_id}, **kwargs
        )
        self.assertEqual(response.status_code, expect, response.text())
        return response

    def assert_week_shape(
        self,
        payload: dict[str, Any],
        *,
        class_id: str = CLASS_A1,
        term_id: str = TERM_1,
        week_start: str = WEEK_1,
    ) -> None:
        self.assertEqual(
            set(payload),
            {
                "class_id",
                "term_id",
                "week_start",
                "class_name",
                "term_name",
                "version",
                "content",
                "confirmations",
            },
        )
        self.assertEqual(payload["class_id"], class_id)
        self.assertEqual(payload["term_id"], term_id)
        self.assertEqual(payload["week_start"], week_start)
        self.assertIsInstance(payload["class_name"], str)
        self.assertIsInstance(payload["term_name"], str)
        self.assertIs(type(payload["version"]), int)
        self.assertGreaterEqual(payload["version"], 0)
        self.assert_content_shape(payload["content"], week_start)
        for summary in payload["confirmations"]:
            self.assert_summary_shape(summary)
            UUID(summary["confirmation_id"])


    def assert_content_shape(
        self, content: dict[str, Any], week_start: str = WEEK_1
    ) -> None:
        self.assertEqual(set(content), {"days", "games"})
        days = content["days"]
        self.assertEqual(len(days), 5)
        self.assertEqual(
            tuple(day["date"] for day in days),
            tuple(week_dates_for(week_start)),
        )
        for day in days:
            self.assertEqual(
                set(day),
                {"date", "morning_talk_topic", "group_activity_theme"},
            )
            for key in ("morning_talk_topic", "group_activity_theme"):
                self.assertIs(type(day[key]), str)
                self.assertLessEqual(len(day[key]), 2000)
        games = content["games"]
        self.assertEqual(set(games), set(GAME_KEYS))
        for key in GAME_KEYS:
            slot = games[key]
            if slot is None:
                continue
            self.assertEqual(set(slot), {"name", "date"})
            self.assertIs(type(slot["name"]), str)
            self.assertTrue(slot["name"].strip())
            self.assertLessEqual(len(slot["name"]), 200)
            self.assertTrue(
                slot["date"] is None
                or slot["date"] in week_dates_for(week_start)
            )

    def assert_summary_shape(self, summary: dict[str, Any]) -> None:
        self.assertEqual(
            set(summary),
            {
                "confirmation_id",
                "confirmation_version",
                "version",
                "confirmed_by",
                "confirmed_at",
            },
        )
        UUID(summary["confirmation_id"])
        self.assertIs(type(summary["confirmation_version"]), int)
        self.assertGreaterEqual(summary["confirmation_version"], 1)
        self.assertIs(type(summary["version"]), int)
        self.assertIs(type(summary["confirmed_by"]), str)
        self.assertIn(
            summary["confirmed_by"],
            {"林老师", "陈老师", "周老师", "李老师", "赵老师", "搭班老师"},
        )
        datetime.fromisoformat(summary["confirmed_at"])

    def assert_snapshot_shape(self, snapshot: dict[str, Any]) -> None:
        self.assertEqual(
            set(snapshot),
            {
                "confirmation_id",
                "confirmation_version",
                "version",
                "confirmed_by",
                "confirmed_at",
                "content",
            },
        )
        self.assert_summary_shape(
            {key: snapshot[key] for key in snapshot if key != "content"}
        )
        self.assert_content_shape(snapshot["content"])

atexit.register(EVENT_LOOP.close)
