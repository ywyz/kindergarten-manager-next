from __future__ import annotations

import asyncio
import atexit
import json
import socket
import sys
import unittest
from pathlib import Path
from typing import Any, Mapping
from unittest import mock
from uuid import uuid4

SERVER_DIR = Path(__file__).resolve().parents[2] / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from web_poc.api import create_app
from web_poc.state import ALLOWED_ORIGIN, SESSION_TTL_SECONDS

EVENT_LOOP = asyncio.new_event_loop()
EVENT_LOOP.run_until_complete(asyncio.sleep(0))

SESSION_PATH = "/api/web/session"
WEEK_PATH = "/api/web/classes/sun-1/weekly/autumn-26/2026-12-21"
WEEK_DAYS = (
    "2026-12-21",
    "2026-12-22",
    "2026-12-23",
    "2026-12-24",
    "2026-12-25",
)
GAME_KEYS = ("collective_1", "collective_2", "free_choice_1", "focus_area")


class FakeClock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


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

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    def text(self) -> str:
        return self.body.decode("utf-8")


class ASGIClient:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.loop = EVENT_LOOP

    def _build(
        self,
        method: str,
        path: str,
        body: Any,
        token: str | None,
        origin: str | None,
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
        names = {key.lower() for key, _ in items}
        raw_headers: list[tuple[bytes, bytes]] = []
        if default_ct is not None and "content-type" not in names:
            raw_headers.append((b"content-type", default_ct.encode("ascii")))
        if token is not None and "authorization" not in names:
            raw_headers.append(
                (b"authorization", f"Bearer {token}".encode("ascii"))
            )
        if origin is not None and "origin" not in names:
            raw_headers.append((b"origin", origin.encode("latin-1")))
        for key, value in items:
            raw_headers.append(
                (key.lower().encode("latin-1"), str(value).encode("latin-1"))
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
            "scheme": "http",
            "path": path_part,
            "raw_path": path_part.encode("ascii"),
            "query_string": query_part.encode("ascii"),
            "headers": raw_headers,
            "client": ("127.0.0.1", 54321),
            "server": ("127.0.0.1", 8018),
            "root_path": "",
        }
        return scope, raw

    async def request_async(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        token: str | None = None,
        origin: str | None = None,
        headers: Mapping[str, str] | list[tuple[str, str]] | None = None,
    ) -> ASGIResponse:
        scope, raw = self._build(method, path, body, token, origin, headers)
        messages: list[dict[str, Any]] = []
        delivered = False

        async def receive() -> dict[str, Any]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {
                    "type": "http.request",
                    "body": raw,
                    "more_body": False,
                }
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            messages.append(message)

        await self.app(scope, receive, send)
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

    def get(self, path: str, **kwargs: Any) -> ASGIResponse:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, body: Any = None, **kwargs: Any) -> ASGIResponse:
        return self.request("POST", path, body=body, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> ASGIResponse:
        return self.request("DELETE", path, **kwargs)

    def gather(self, *awaitables: Any) -> list[Any]:
        return self.loop.run_until_complete(asyncio.gather(*awaitables))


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


def blank_content() -> dict[str, Any]:
    return {
        "days": [
            {
                "date": day,
                "morning_talk_topic": "",
                "group_activity_theme": "",
            }
            for day in WEEK_DAYS
        ],
        "games": {key: None for key in GAME_KEYS},
    }


def new_id() -> str:
    return str(uuid4())


class ServerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.app = create_app(
            clock=self.clock,
            session_ttl_seconds=SESSION_TTL_SECONDS,
        )
        self.client = ASGIClient(self.app)
        self.guard = NetworkGuard()
        self.guard.start()
        self.addCleanup(self.guard.stop)

    def login(
        self,
        teacher: str = "a",
        *,
        origin: str | None = None,
        expect: int = 200,
    ) -> ASGIResponse:
        response = self.client.post(
            SESSION_PATH, {"teacher": teacher}, origin=origin
        )
        self.assertEqual(response.status_code, expect, response.text())
        return response

    def login_token(self, teacher: str = "a") -> str:
        return self.login(teacher).json()["token"]

    def get_week(
        self,
        token: str | None,
        *,
        origin: str | None = None,
        expect: int = 200,
    ) -> ASGIResponse:
        response = self.client.get(WEEK_PATH, token=token, origin=origin)
        self.assertEqual(response.status_code, expect, response.text())
        return response

    def save(
        self,
        token: str,
        content: Any,
        expected_version: int,
        *,
        request_id: str | None = None,
        origin: str | None = None,
        expect: int = 200,
    ) -> tuple[ASGIResponse, str]:
        request_id = request_id or new_id()
        response = self.client.post(
            WEEK_PATH + "/save",
            {
                "request_id": request_id,
                "expected_version": expected_version,
                "content": content,
            },
            token=token,
            origin=origin,
        )
        self.assertEqual(response.status_code, expect, response.text())
        return response, request_id

    def confirm(
        self,
        token: str,
        expected_version: int,
        *,
        request_id: str | None = None,
        origin: str | None = None,
        expect: int = 200,
    ) -> tuple[ASGIResponse, str]:
        request_id = request_id or new_id()
        response = self.client.post(
            WEEK_PATH + "/confirm",
            {
                "request_id": request_id,
                "expected_version": expected_version,
            },
            token=token,
            origin=origin,
        )
        self.assertEqual(response.status_code, expect, response.text())
        return response, request_id

    def assert_detail_error(
        self, response: ASGIResponse, status: int
    ) -> str:
        self.assertEqual(response.status_code, status, response.text())
        payload = response.json()
        self.assertEqual(set(payload), {"detail"})
        self.assertIsInstance(payload["detail"], str)
        self.assert_no_store_json(response)
        return payload["detail"]

    def assert_validation_error(self, response: ASGIResponse) -> list[Any]:
        self.assertEqual(response.status_code, 422, response.text())
        payload = response.json()
        self.assertEqual(set(payload), {"detail"})
        self.assertIsInstance(payload["detail"], list)
        self.assertTrue(payload["detail"])
        self.assert_no_store_json(response)
        return payload["detail"]

    def assert_no_store_json(self, response: ASGIResponse) -> None:
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        content_type = response.headers.get("content-type", "")
        self.assertEqual(
            content_type, "application/json; charset=utf-8"
        )

atexit.register(EVENT_LOOP.close)
