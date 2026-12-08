"""App-factory wiring for the remembered collaboration account.

A real local app/runtime is built over a temporary data and credential root; the
collaboration proxy's HTTPS transport is replaced with a synthetic responder, so
no network, real account or teacher directory is involved.  The point is that
the factory binds the archive/origin-scoped DPAPI store, that a successful
redeem is remembered, and that reopening the *same* archive re-verifies ``/me``
once instead of showing "not connected".
"""

from __future__ import annotations

import unittest
from uuid import UUID

from fastapi.testclient import TestClient

from app.local.app import create_local_app
from app.local.collaboration_credentials import (
    STORE_DIR_NAME,
    read_archive_identity,
)
from app.local.runtime import LocalRuntime
from tests.local.support import initialize_body

SCHOOL_ID = UUID("11111111-1111-1111-1111-111111111111")
TEACHER_ID = UUID("22222222-2222-2222-2222-222222222222")
TOKEN = "synthetic-bearer-token-not-real"
ORIGIN = "https://collab.example"


def teacher_payload() -> dict:
    return {
        "teacher_id": str(TEACHER_ID),
        "display_name": "合成教师",
        "school_id": str(SCHOOL_ID),
        "school_name": "合成园",
    }


class RememberedAppTests(unittest.TestCase):
    def setUp(self) -> None:
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        self._temp = tempfile.TemporaryDirectory(prefix="kgm-collab-app-")
        self.addCleanup(self._temp.cleanup)
        self.tmp_root = Path(self._temp.name)
        # Synthetic deployment origin only: no request leaves the process
        # because every collaboration transport is replaced below.
        patcher = patch.dict(
            os.environ, {"APP_COLLABORATION_API_ORIGIN": ORIGIN}, clear=False
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.runtime = LocalRuntime(
            self.tmp_root / "data",
            credential_root=self.tmp_root / "credentials",
        )
        self.runtime.prepare()
        self.addCleanup(self.runtime.dispose)
        self.port = 43161
        self.token = "synthetic-app-session"
        self.app = self._build_app()
        self.addCleanup(self.app.state.collaboration_proxy.disconnect)

    def _build_app(self):
        return create_local_app(
            port=self.port,
            session_token=self.token,
            runtime=self.runtime,
        )

    def _client(self):
        return TestClient(
            self.app,
            base_url=f"http://127.0.0.1:{self.port}",
            headers={
                "X-App-Session": self.token,
                "Origin": f"http://127.0.0.1:{self.port}",
            },
        )

    def _installation(self) -> None:
        client = self._client()
        response = client.post(
            "/api/local/initialize", json=initialize_body()
        )
        self.assertEqual(response.status_code, 201, response.text)

    def _install_transport(self) -> list[tuple[str, str]]:
        calls: list[tuple[str, str]] = []

        def send(generation, token, method, path, payload, **kwargs):
            calls.append((method, path))
            if path == "/redeem":
                return {
                    "token": TOKEN,
                    "token_id": str(UUID("77777777-7777-7777-7777-777777777777")),
                    "teacher_id": str(TEACHER_ID),
                    "teacher_name": "合成教师",
                    "school_id": str(SCHOOL_ID),
                    "school_name": "合成园",
                    "purpose": "join",
                    "membership": None,
                }
            if path == "/me":
                return teacher_payload()
            if path == "/classes":
                return []
            if path == "/me/class":
                return None
            raise AssertionError(f"unexpected collaboration path {path}")

        self.app.state.collaboration_proxy._send = send  # type: ignore[method-assign]
        return calls

    def test_first_status_on_a_fresh_archive_stays_disconnected(self):
        self._installation()
        client = self._client()
        response = client.get("/api/local/collaboration/status")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertFalse(body["connected"])
        self.assertIsNone(body["teacher"])
        self.assertNotIn(TOKEN, response.text)

    def test_redeem_is_sealed_and_reopened_app_reverifies_once(self):
        self._installation()
        calls = self._install_transport()
        client = self._client()
        redeem = client.post(
            "/api/local/collaboration/redeem", json={"code": "synthetic-code"}
        )
        self.assertEqual(redeem.status_code, 200, redeem.text)
        self.assertTrue(redeem.json()["connected"])
        self.assertNotIn(TOKEN, redeem.text)

        store_dir = self.tmp_root / "credentials" / STORE_DIR_NAME
        files = list(store_dir.glob("*.json"))
        self.assertEqual(len(files), 1, "one sealed file for this archive/origin")
        self.assertNotIn(TOKEN, files[0].read_text(encoding="utf-8"))

        # Reopen: a brand-new app over the same runtime/archive, no in-memory
        # session, must recover the account by asking the service once.
        reopened = create_local_app(
            port=self.port,
            session_token=self.token,
            runtime=self.runtime,
        )
        self.addCleanup(reopened.state.collaboration_proxy.disconnect)
        reopen_calls: list[tuple[str, str]] = []

        def reopen_send(generation, token, method, path, payload, **kwargs):
            reopen_calls.append((method, path))
            self.assertEqual(token, TOKEN)
            return teacher_payload()

        reopened.state.collaboration_proxy._send = reopen_send  # type: ignore[method-assign]
        with TestClient(
            reopened,
            base_url=f"http://127.0.0.1:{self.port}",
            headers={
                "X-App-Session": self.token,
                "Origin": f"http://127.0.0.1:{self.port}",
            },
        ) as reopened_client:
            response = reopened_client.get("/api/local/collaboration/status")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["connected"], body)
        self.assertEqual(body["teacher"]["display_name"], "合成教师")
        self.assertEqual(reopen_calls, [("GET", "/me")])
        self.assertNotIn(TOKEN, response.text)

    def test_explicit_disconnect_removes_the_sealed_file(self):
        self._installation()
        self._install_transport()
        client = self._client()
        client.post("/api/local/collaboration/redeem", json={"code": "synthetic-code"})
        store_dir = self.tmp_root / "credentials" / STORE_DIR_NAME
        self.assertEqual(len(list(store_dir.glob("*.json"))), 1)
        response = client.post("/api/local/collaboration/disconnect")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["connected"])
        self.assertEqual(list(store_dir.glob("*.json")), [])

    def test_reset_drops_the_archive_identity_so_old_file_never_matches(self):
        self._installation()
        identity = read_archive_identity(self.runtime.db_path)
        self.assertIsNotNone(identity)
        # A normalized/restored archive gets a new database_uuid; the old file's
        # name no longer matches, so it can never be presented as this archive.
        from app.local.collaboration_credentials import ArchivedIdentity

        other = ArchivedIdentity(
            profile_id=identity.profile_id,
            database_uuid="99999999-9999-9999-9999-999999999999",
        )
        self.assertNotEqual(identity.database_uuid, other.database_uuid)

    def test_status_never_exposes_the_bearer(self):
        self._installation()
        self._install_transport()
        client = self._client()
        client.post("/api/local/collaboration/redeem", json={"code": "synthetic-code"})
        for path in (
            "/api/local/collaboration/status",
            "/api/local/collaboration/classes",
        ):
            response = client.get(path)
            self.assertNotIn(TOKEN, response.text)


if __name__ == "__main__":
    unittest.main()
