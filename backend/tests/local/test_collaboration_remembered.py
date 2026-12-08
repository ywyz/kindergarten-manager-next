"""Remembered collaboration account: synthetic no-network DPAPI round trips.

Every test uses a temporary credential root and a fake ``/me`` transport, so no
real account, SQLite archive, backup, network or teacher directory is touched.
The remembered bearer must never appear in status output, the page model or an
error message; it is only ever decrypted into process memory after the service
confirms the identity.
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from app.local.collaboration_credentials import (
    ArchivedIdentity,
    CollaborationCredentialStore,
    read_archive_identity,
)
from app.local.collaboration_proxy import CollaborationProxy
from app.local.errors import LocalError


SCHOOL_ID = UUID("11111111-1111-1111-1111-111111111111")
TEACHER_ID = UUID("22222222-2222-2222-2222-222222222222")
OTHER_TEACHER_ID = UUID("33333333-3333-3333-3333-333333333333")
PROFILE_ID = "synthetic-profile-id-01"
DATABASE_UUID = "44444444-4444-4444-4444-444444444444"
TOKEN = "synthetic-bearer-token-not-real"


def teacher_payload(teacher_id: UUID = TEACHER_ID) -> dict:
    return {
        "teacher_id": str(teacher_id),
        "display_name": "合成教师",
        "school_id": str(SCHOOL_ID),
        "school_name": "合成园",
    }


class FakeStore:
    """In-memory stand-in with the same save/load/clear contract."""

    def __init__(self):
        self.value: dict | None = None
        self.cleared = 0
        self.saved = 0

    def save(self, *, token, teacher_id, school_id, teacher_name, school_name):
        self.saved += 1
        self.value = {
            "token": token,
            "teacher_id": teacher_id,
            "school_id": school_id,
            "teacher_name": teacher_name,
            "school_name": school_name,
            "profile_id": PROFILE_ID,
            "database_uuid": DATABASE_UUID,
        }
        return True

    def load(self):
        if self.value is None:
            return None
        import types

        return types.SimpleNamespace(**self.value)

    def clear(self):
        self.cleared += 1
        self.value = None
        return True


class RememberedProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = FakeStore()
        self.proxy = CollaborationProxy(
            "https://collab.example",
            remembered_store_factory=lambda origin: self.store,
        )
        self.me_calls: list[str] = []

    def _install_me(self, responder):
        def send(generation, token, method, path, payload, **kwargs):
            self.assertEqual((method, path), ("GET", "/me"))
            self.me_calls.append(token)
            return responder(token)
        self.proxy._send = send  # type: ignore[method-assign]

    def test_successful_connect_is_remembered_and_reopened_lazily(self):
        self._install_me(lambda token: teacher_payload())
        status = self.proxy.connect(TOKEN)
        self.assertTrue(status.connected)
        self.assertEqual(self.store.saved, 1)
        self.assertEqual(self.store.value["token"], TOKEN)

        reopened = CollaborationProxy(
            "https://collab.example",
            remembered_store_factory=lambda origin: self.store,
        )
        reopened._send = self.proxy._send  # type: ignore[method-assign]
        first = reopened.status()
        self.assertTrue(first.connected)
        self.assertEqual(first.teacher.display_name, "合成教师")
        self.assertEqual(len(self.me_calls), 2)  # connect + one reopen probe
        # A second poll must not hit the service again.
        second = reopened.status()
        self.assertTrue(second.connected)
        self.assertEqual(len(self.me_calls), 2)
        self.assertNotIn(
            TOKEN, json.dumps(first.model_dump(mode="json"), ensure_ascii=False)
        )

    def test_reopen_does_not_trust_the_file_without_the_service(self):
        self.store.value = {
            "token": TOKEN,
            "teacher_id": str(TEACHER_ID),
            "school_id": str(SCHOOL_ID),
            "teacher_name": "合成教师",
            "school_name": "合成园",
            "profile_id": PROFILE_ID,
            "database_uuid": DATABASE_UUID,
        }

        def offline(generation, token, method, path, payload, **kwargs):
            self.me_calls.append(token)
            error = LocalError("无法连接在线协作服务，请检查网络后重试")
            error.code = "COLLABORATION_NETWORK_UNAVAILABLE"
            raise error

        self.proxy._send = offline  # type: ignore[method-assign]
        status = self.proxy.status()
        self.assertFalse(status.connected)
        self.assertIsNone(status.teacher)
        self.assertEqual(self.store.cleared, 0, "transient outage keeps the file")
        self.assertEqual(len(self.me_calls), 1)
        self.assertIn("无需重新兑换", status.message or "")
        # Within the cooldown the status poll does not re-hit the service.
        self.proxy.status()
        self.assertEqual(len(self.me_calls), 1)

    def test_rejected_bearer_on_reopen_is_forgotten(self):
        self.store.value = {
            "token": TOKEN,
            "teacher_id": str(TEACHER_ID),
            "school_id": str(SCHOOL_ID),
            "teacher_name": "合成教师",
            "school_name": "合成园",
            "profile_id": PROFILE_ID,
            "database_uuid": DATABASE_UUID,
        }

        def expired(generation, token, method, path, payload, **kwargs):
            error = LocalError("在线协作凭据无效或已过期，请重新连接")
            error.code = "COLLABORATION_AUTH_FAILED"
            raise error

        self.proxy._send = expired  # type: ignore[method-assign]
        self.assertFalse(self.proxy.status().connected)
        self.assertEqual(self.store.cleared, 1)
        self.assertIsNone(self.store.value)

    def test_identity_mismatch_on_reopen_is_forgotten(self):
        self.store.value = {
            "token": TOKEN,
            "teacher_id": str(TEACHER_ID),
            "school_id": str(SCHOOL_ID),
            "teacher_name": "合成教师",
            "school_name": "合成园",
            "profile_id": PROFILE_ID,
            "database_uuid": DATABASE_UUID,
        }
        self._install_me(lambda token: teacher_payload(OTHER_TEACHER_ID))
        self.assertFalse(self.proxy.status().connected)
        self.assertEqual(self.store.cleared, 1)

    def test_explicit_disconnect_removes_the_remembered_copy(self):
        self._install_me(lambda token: teacher_payload())
        self.proxy.connect(TOKEN)
        self.store.value = {"token": TOKEN}
        self.proxy.disconnect()
        self.assertGreaterEqual(self.store.cleared, 1)
        self.assertIsNone(self.store.load())

    def test_auth_failure_during_use_removes_the_remembered_copy(self):
        self.store.value = {
            "token": TOKEN,
            "teacher_id": str(TEACHER_ID),
            "school_id": str(SCHOOL_ID),
            "teacher_name": "合成教师",
            "school_name": "合成园",
            "profile_id": PROFILE_ID,
            "database_uuid": DATABASE_UUID,
        }
        self._install_me(lambda token: teacher_payload())
        self.assertTrue(self.proxy.status().connected)
        generation, _token = self.proxy._require_session()
        # The real 401 path: ``_raise_http_error`` calls ``_invalidate`` before
        # raising the sanitized auth error.
        self.proxy._invalidate(generation)
        self.assertFalse(self.proxy.status().connected)
        self.assertGreaterEqual(self.store.cleared, 1)
        self.assertIsNone(self.store.load())

    def test_start_over_removes_the_remembered_copy(self):
        self._install_me(lambda token: teacher_payload())
        self.proxy.connect(TOKEN)
        self.store.value = {"token": TOKEN}
        self.proxy._send = (  # type: ignore[method-assign]
            lambda *args, **kwargs: {"request_id": "synthetic"}
        )
        self.proxy.start_over(
            "55555555-5555-5555-5555-555555555555", "synthetic-verify"
        )
        self.assertGreaterEqual(self.store.cleared, 1)
        self.assertIsNone(self.store.load())

    def test_failed_connect_switch_does_not_restore_the_previous_account(self):
        self._install_me(lambda token: teacher_payload())
        self.proxy.connect(TOKEN)
        self.assertEqual(self.store.saved, 1)

        def broken(generation, token, method, path, payload, **kwargs):
            raise LocalError("在线协作请求无效")

        self.proxy._send = broken  # type: ignore[method-assign]
        with self.assertRaises(LocalError):
            self.proxy.connect("another-token")
        self.assertGreaterEqual(self.store.cleared, 1)
        self.assertIsNone(self.store.value)
        # Even a later status read cannot bring the old account back.
        self.assertFalse(self.proxy.status().connected)

    def test_stale_restore_cannot_overwrite_a_newer_explicit_session(self):
        self.store.value = {
            "token": TOKEN,
            "teacher_id": str(TEACHER_ID),
            "school_id": str(SCHOOL_ID),
            "teacher_name": "合成教师",
            "school_name": "合成园",
            "profile_id": PROFILE_ID,
            "database_uuid": DATABASE_UUID,
        }

        proxy = self.proxy

        def racing_me(generation, token, method, path, payload, **kwargs):
            # An explicit connect wins while the restore is in flight.
            proxy._generation += 1
            proxy._token = "newer-token"
            return teacher_payload()

        proxy._send = racing_me  # type: ignore[method-assign]
        proxy._restore_remembered()
        self.assertEqual(proxy._token, "newer-token")

    def test_a_conflict_during_restore_keeps_the_file(self):
        self.store.value = {
            "token": TOKEN,
            "teacher_id": str(TEACHER_ID),
            "school_id": str(SCHOOL_ID),
            "teacher_name": "合成教师",
            "school_name": "合成园",
            "profile_id": PROFILE_ID,
            "database_uuid": DATABASE_UUID,
        }

        def upstream_conflict(generation, token, method, path, payload, **kwargs):
            error = LocalError("在线协作状态已变化，请重新读取")
            error.code = "COLLABORATION_CONFLICT"
            raise error

        self.proxy._send = upstream_conflict  # type: ignore[method-assign]
        self.assertFalse(self.proxy.status().connected)
        self.assertEqual(
            self.store.cleared, 0, "only a definite rejection may discard it"
        )
        self.assertIn("无需重新兑换", self.proxy.status().message or "")

    def test_generation_change_mid_restore_is_not_treated_as_a_rejection(self):
        self.store.value = {
            "token": TOKEN,
            "teacher_id": str(TEACHER_ID),
            "school_id": str(SCHOOL_ID),
            "teacher_name": "合成教师",
            "school_name": "合成园",
            "profile_id": PROFILE_ID,
            "database_uuid": DATABASE_UUID,
        }

        def user_disconnected(generation, token, method, path, payload, **kwargs):
            error = LocalError("在线协作连接已变化，请重新连接")
            error.code = "COLLABORATION_SESSION_CHANGED"
            raise error

        self.proxy._send = user_disconnected  # type: ignore[method-assign]
        self.assertFalse(self.proxy.status().connected)
        self.assertEqual(self.store.cleared, 0)

    def test_unconfigured_build_never_touches_the_store(self):
        proxy = CollaborationProxy(
            None, remembered_store_factory=lambda origin: self.store
        )
        status = proxy.status()
        self.assertFalse(status.configured)
        self.assertFalse(status.connected)
        self.assertEqual(self.store.saved, 0)
        self.assertEqual(self.store.cleared, 0)

    def test_connect_without_a_store_still_works(self):
        proxy = CollaborationProxy("https://collab.example")
        proxy._send = lambda *args, **kwargs: teacher_payload()  # type: ignore[method-assign]
        self.assertTrue(proxy.connect(TOKEN).connected)


class BlockingStore(FakeStore):
    """Fake store whose ``save`` blocks on an event until released."""

    def __init__(self, entered: "threading.Event", release: "threading.Event"):
        super().__init__()
        self.entered = entered
        self.release = release

    def save(self, **kwargs):
        self.entered.set()
        self.release.wait(10)
        return super().save(**kwargs)

    def clear(self):
        # Mirrors the real store: clearing removes any just-written value.
        return super().clear()


class ConcurrencyTests(unittest.TestCase):
    def _proxy(self, store):
        return CollaborationProxy(
            "https://collab.example",
            remembered_store_factory=lambda origin: store,
        )

    def _install_me(self, proxy, calls):
        def send(generation, token, method, path, payload, **kwargs):
            calls.append((method, path, token))
            return teacher_payload()

        proxy._send = send  # type: ignore[method-assign]

    def test_disconnect_during_blocked_save_removes_the_written_file(self):
        import time

        entered = threading.Event()
        release = threading.Event()
        store = BlockingStore(entered, release)
        proxy = self._proxy(store)
        self._install_me(proxy, [])
        connect_failure: list[BaseException] = []
        disconnect_status: list[object] = []

        def connect_work():
            try:
                proxy.connect("first-token")
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                connect_failure.append(exc)

        def disconnect_work():
            disconnect_status.append(proxy.disconnect())

        connect_thread = threading.Thread(target=connect_work, daemon=True)
        connect_thread.start()
        self.assertTrue(entered.wait(10), "save entered")
        # While the save is blocked the explicit disconnect must not return a
        # "connected" state; it serializes behind the save, then clears.
        disconnect_thread = threading.Thread(target=disconnect_work, daemon=True)
        disconnect_thread.start()
        time.sleep(0.05)
        self.assertTrue(disconnect_thread.is_alive(), "disconnect waits for the save")
        release.set()
        connect_thread.join(10)
        disconnect_thread.join(10)
        self.assertFalse(connect_thread.is_alive())
        self.assertFalse(disconnect_thread.is_alive())
        self.assertEqual(connect_failure, [])
        self.assertFalse(disconnect_status[0].connected)
        # The stale save must not leave a reopenable file behind.
        self.assertIsNone(store.value)
        self.assertFalse(proxy.status().connected)
        reopened = self._proxy(store)
        reopened._send = proxy._send  # type: ignore[method-assign]
        self.assertFalse(reopened.status().connected)

    def test_disconnect_survives_a_failing_clear_for_this_process(self):
        import time

        entered = threading.Event()
        release = threading.Event()
        store = BlockingStore(entered, release)
        proxy = self._proxy(store)
        self._install_me(proxy, [])
        connect_failure: list[BaseException] = []
        disconnect_status: list[object] = []

        def connect_work():
            try:
                proxy.connect("first-token")
            except BaseException as exc:  # noqa: BLE001
                connect_failure.append(exc)

        def disconnect_work():
            disconnect_status.append(proxy.disconnect())

        connect_thread = threading.Thread(target=connect_work, daemon=True)
        connect_thread.start()
        self.assertTrue(entered.wait(10))
        # Every clear fails; the disconnect must still forbid an in-process
        # restore even though the file may remain on disk.
        original_clear = store.clear

        def failing_clear():
            raise OSError("synthetic clear")

        store.clear = failing_clear
        disconnect_thread = threading.Thread(target=disconnect_work, daemon=True)
        disconnect_thread.start()
        time.sleep(0.05)
        release.set()
        connect_thread.join(10)
        disconnect_thread.join(10)
        store.clear = original_clear
        self.assertEqual(connect_failure, [])
        self.assertFalse(disconnect_status[0].connected)
        calls: list[tuple[str, str, str]] = []
        self._install_me(proxy, calls)
        # Same process: even with a stale file present (clear failed) the
        # explicit disconnect must not be undone by the lazy restore.
        store.value = {
            "token": "first-token",
            "teacher_id": str(TEACHER_ID),
            "school_id": str(SCHOOL_ID),
            "teacher_name": "合成教师",
            "school_name": "合成园",
            "profile_id": PROFILE_ID,
            "database_uuid": DATABASE_UUID,
        }
        self.assertFalse(proxy.status().connected)
        self.assertEqual(calls, [])

    def test_a_late_restore_failure_does_not_clear_a_newer_session(self):
        store = FakeStore()
        store.value = {
            "token": "remembered-token",
            "teacher_id": str(TEACHER_ID),
            "school_id": str(SCHOOL_ID),
            "teacher_name": "合成教师",
            "school_name": "合成园",
            "profile_id": PROFILE_ID,
            "database_uuid": DATABASE_UUID,
        }
        proxy = self._proxy(store)

        def stale_send(generation, token, method, path, payload, **kwargs):
            # A newer explicit connect completes while this restore is out.
            proxy._generation += 1
            proxy._token = "newer-token"
            proxy._teacher = None
            proxy._restore_allowed = True
            store.value = {
                "token": "newer-token",
                "teacher_id": str(TEACHER_ID),
                "school_id": str(SCHOOL_ID),
                "teacher_name": "合成教师",
                "school_name": "合成园",
                "profile_id": PROFILE_ID,
                "database_uuid": DATABASE_UUID,
            }
            error = LocalError("在线协作凭据无效或已过期，请重新连接")
            error.code = "COLLABORATION_AUTH_FAILED"
            raise error

        proxy._send = stale_send  # type: ignore[method-assign]
        # A lazy restore never raises into status; it just leaves the session
        # exactly as the newer explicit connect left it.
        proxy._restore_remembered()
        # The stale rejection must not delete the newer connect's credential.
        self.assertIsNotNone(store.value)
        self.assertEqual(store.value["token"], "newer-token")
        self.assertEqual(store.cleared, 0)

    def test_a_late_restore_identity_mismatch_does_not_clear_a_newer_session(self):
        store = FakeStore()
        store.value = {
            "token": "remembered-token",
            "teacher_id": str(TEACHER_ID),
            "school_id": str(SCHOOL_ID),
            "teacher_name": "合成教师",
            "school_name": "合成园",
            "profile_id": PROFILE_ID,
            "database_uuid": DATABASE_UUID,
        }
        proxy = self._proxy(store)

        def stale_send(generation, token, method, path, payload, **kwargs):
            proxy._generation += 1
            proxy._token = "newer-token"
            proxy._teacher = None
            store.value = {"token": "newer-token", "teacher_id": str(TEACHER_ID)}
            return teacher_payload(OTHER_TEACHER_ID)

        proxy._send = stale_send  # type: ignore[method-assign]
        proxy._restore_remembered()
        self.assertEqual(store.cleared, 0)
        self.assertIsNotNone(store.value)
        self.assertEqual(proxy._token, "newer-token")

    def test_disconnect_during_blocked_begin_connect_clear_wins(self):
        """The reported race: connect waits on a blocked clear, disconnect runs.

        The old connect must not return the newer generation, must not install
        a session, and must not resurrect ``_restore_allowed`` for a session it
        no longer owns.
        """
        entered = threading.Event()
        release = threading.Event()
        store = GatedClearStore(entered, release)
        proxy = self._proxy(store)
        self._install_me(proxy, [])
        connect_results: list[object] = []
        connect_failure: list[BaseException] = []

        def connect_work():
            try:
                connect_results.append(proxy.connect("first-token"))
            except BaseException as exc:  # noqa: BLE001
                connect_failure.append(exc)

        worker = threading.Thread(target=connect_work, daemon=True)
        worker.start()
        self.assertTrue(entered.wait(10), "begin-connect clear entered")
        # Wait until the connect has bumped to generation 1, then disconnect.
        deadline = time.time() + 5
        while proxy._generation < 1 and time.time() < deadline:
            time.sleep(0.005)
        self.assertEqual(proxy._generation, 1)
        # The disconnect must serialize behind the blocked clear in the same
        # store, so run it concurrently and release the clear immediately.
        disconnect_results: list[object] = []

        def disconnect_work():
            disconnect_results.append(proxy.disconnect())

        disconnect_thread = threading.Thread(target=disconnect_work, daemon=True)
        disconnect_thread.start()
        deadline = time.time() + 5
        while proxy._generation < 2 and time.time() < deadline:
            time.sleep(0.005)
        self.assertEqual(proxy._generation, 2)
        release.set()
        worker.join(10)
        disconnect_thread.join(10)
        self.assertFalse(worker.is_alive())
        self.assertFalse(disconnect_thread.is_alive())
        self.assertFalse(disconnect_results[0].connected)

        self.assertTrue(connect_failure or connect_results)
        # The stale connect must fail closed with the controlled session-change
        # refusal rather than reporting the newer generation as its own.
        if connect_failure:
            self.assertEqual(
                connect_failure[0].code, "COLLABORATION_SESSION_CHANGED"
            )
        else:
            self.assertFalse(connect_results[0].connected)
        self.assertFalse(proxy.status().connected)
        self.assertIsNone(proxy._token)
        self.assertFalse(proxy._restore_allowed)
        self.assertTrue(proxy._remember_revoked)
        self.assertIsNone(store.value)
        # A reopened process must not auto-connect either.
        reopened = self._proxy(store)
        reopened._send = proxy._send  # type: ignore[method-assign]
        self.assertFalse(reopened.status().connected)

    def test_an_absent_file_is_not_probed_again(self):
        store = FakeStore()
        proxy = self._proxy(store)
        calls: list[tuple[str, str, str]] = []
        self._install_me(proxy, calls)
        self.assertFalse(proxy.status().connected)
        self.assertFalse(proxy.status().connected)
        self.assertFalse(proxy.status().connected)
        self.assertEqual(calls, [], "nothing stored means no /me request at all")

    def test_a_transient_failure_schedules_exactly_one_cooldown(self):
        store = FakeStore()
        store.value = {
            "token": "remembered-token",
            "teacher_id": str(TEACHER_ID),
            "school_id": str(SCHOOL_ID),
            "teacher_name": "合成教师",
            "school_name": "合成园",
            "profile_id": PROFILE_ID,
            "database_uuid": DATABASE_UUID,
        }
        proxy = self._proxy(store)
        attempts: list[str] = []

        def offline(generation, token, method, path, payload, **kwargs):
            attempts.append(token)
            error = LocalError("无法连接在线协作服务，请检查网络后重试")
            error.code = "COLLABORATION_NETWORK_UNAVAILABLE"
            raise error

        proxy._send = offline  # type: ignore[method-assign]
        self.assertFalse(proxy.status().connected)
        self.assertFalse(proxy.status().connected)
        self.assertEqual(len(attempts), 1, "cooldown suppresses an immediate retry")
        self.assertIsNotNone(store.value, "a transient failure keeps the file")


class GatedClearStore(FakeStore):
    """Fake store whose first ``clear`` blocks until released."""

    def __init__(self, entered: "threading.Event", release: "threading.Event"):
        super().__init__()
        self.entered = entered
        self.release = release
        self.clear_calls = 0

    def clear(self):
        self.clear_calls += 1
        if self.clear_calls == 1:
            self.entered.set()
            self.release.wait(10)
        return super().clear()


class _SyntheticArchiveCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="kgm-collab-cred-")
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.credential_root = self.root / "credentials"
        self.db_path = self.root / "data" / "kgm.sqlite3"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        import sqlite3

        connection = sqlite3.connect(str(self.db_path))
        try:
            connection.execute(
                "CREATE TABLE local_ai_state (profile_id TEXT, database_uuid TEXT)"
            )
            connection.execute(
                "INSERT INTO local_ai_state VALUES (?, ?)",
                (PROFILE_ID, DATABASE_UUID),
            )
            connection.commit()
        finally:
            connection.close()

    def store(self, origin: str = "https://collab.example"):
        return CollaborationCredentialStore(
            self.credential_root,
            origin,
            identity_provider=lambda: read_archive_identity(self.db_path),
        )


class CredentialStoreTests(_SyntheticArchiveCase):
    def test_save_load_clear_round_trip_is_dpapi_sealed(self):
        store = self.store()
        self.assertTrue(
            store.save(
                token=TOKEN,
                teacher_id=str(TEACHER_ID),
                school_id=str(SCHOOL_ID),
                teacher_name="合成教师",
                school_name="合成园",
            )
        )
        loaded = store.load()
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.token, TOKEN)
        self.assertNotIn(TOKEN, repr(loaded))
        on_disk = "".join(
            path.read_text(encoding="utf-8")
            for path in self.credential_root.rglob("*.json")
        )
        self.assertNotIn(TOKEN, on_disk, "the bearer is never stored in plaintext")
        self.assertTrue(store.clear())
        self.assertIsNone(store.load())

    def test_plaintext_token_never_reaches_a_database_or_backup_path(self):
        store = self.store()
        store.save(
            token=TOKEN,
            teacher_id=str(TEACHER_ID),
            school_id=str(SCHOOL_ID),
            teacher_name="合成教师",
            school_name="合成园",
        )
        for path in self.root.rglob("*"):
            if not path.is_file() or path.suffix == ".json":
                continue
            self.assertNotIn(TOKEN, path.read_bytes().decode("utf-8", "ignore"))

    def test_a_different_origin_or_archive_never_matches(self):
        store = self.store()
        store.save(
            token=TOKEN,
            teacher_id=str(TEACHER_ID),
            school_id=str(SCHOOL_ID),
            teacher_name="合成教师",
            school_name="合成园",
        )
        self.assertIsNone(self.store("https://preview.example").load())
        self.assertIsNotNone(store.load())

        # A restored/normalized archive has a different database_uuid: its file
        # is a different name, so nothing is presented as this archive's login.
        other = CollaborationCredentialStore(
            self.credential_root,
            "https://collab.example",
            identity_provider=lambda: ArchivedIdentity(
                profile_id=PROFILE_ID,
                database_uuid="66666666-6666-6666-6666-666666666666",
            ),
        )
        self.assertIsNone(other.load())

    def test_swapped_ciphertext_between_two_services_is_refused(self):
        """The reviewed attack: copy A's sealed blob into B's file.

        B keeps its own name and any outer metadata; the decrypted document
        still names A's origin, so B must refuse it before any request.
        """
        first = self.store("https://first.example")
        second = self.store("https://second.example")
        self.assertTrue(
            first.save(
                token="first-service-token",
                teacher_id=str(TEACHER_ID),
                school_id=str(SCHOOL_ID),
                teacher_name="合成教师",
                school_name="合成园",
            )
        )
        self.assertTrue(
            second.save(
                token="second-service-token",
                teacher_id=str(TEACHER_ID),
                school_id=str(SCHOOL_ID),
                teacher_name="合成教师",
                school_name="合成园",
            )
        )
        store_dir = self.credential_root / "collaboration-credential"
        first_path = first._path(read_archive_identity(self.db_path))
        second_path = second._path(read_archive_identity(self.db_path))
        self.assertNotEqual(first_path, second_path)

        first_outer = json.loads(first_path.read_text(encoding="utf-8"))
        second_outer = json.loads(second_path.read_text(encoding="utf-8"))
        # Swap only the sealed value; keep B's own outer container bytes.
        second_outer["sealed"] = first_outer["sealed"]
        second_path.write_text(json.dumps(second_outer), encoding="utf-8")

        self.assertIsNone(second.load(), "a foreign ciphertext is never returned")
        self.assertFalse(second_path.exists(), "the mismatched file is removed")
        # The first service's own file is untouched and still valid.
        self.assertEqual(first.load().token, "first-service-token")
        self.assertTrue(any(store_dir.iterdir()))

    def test_outer_metadata_is_never_trusted(self):
        store = self.store()
        store.save(
            token=TOKEN,
            teacher_id=str(TEACHER_ID),
            school_id=str(SCHOOL_ID),
            teacher_name="合成教师",
            school_name="合成园",
        )
        path = store._path(read_archive_identity(self.db_path))
        outer = json.loads(path.read_text(encoding="utf-8"))
        # Only the format marker and the sealed bytes belong here.
        self.assertEqual(set(outer), {"format", "sealed"})
        self.assertNotIn("origin", outer)
        self.assertNotIn("profile_id", outer)
        self.assertNotIn("database_uuid", outer)
        self.assertNotIn("teacher_id", outer)
        self.assertNotIn("school_id", outer)

        # Adding or changing a plaintext field cannot change the outcome; the
        # decrypted document remains the only identity source.
        tampered = dict(outer)
        tampered["origin"] = "https://second.example"
        tampered["database_uuid"] = "77777777-7777-7777-7777-777777777777"
        path.write_text(json.dumps(tampered), encoding="utf-8")
        self.assertIsNone(store.load(), "extra outer fields are rejected outright")

    def test_tampered_sealed_bytes_are_refused_and_removed(self):
        store = self.store()
        store.save(
            token=TOKEN,
            teacher_id=str(TEACHER_ID),
            school_id=str(SCHOOL_ID),
            teacher_name="合成教师",
            school_name="合成园",
        )
        path = store._path(read_archive_identity(self.db_path))
        outer = json.loads(path.read_text(encoding="utf-8"))
        blob = bytearray(__import__("base64").b64decode(outer["sealed"]))
        blob[len(blob) // 2] ^= 0xFF
        outer["sealed"] = __import__("base64").b64encode(bytes(blob)).decode("ascii")
        path.write_text(json.dumps(outer), encoding="utf-8")
        self.assertIsNone(store.load())
        self.assertFalse(path.exists())

    def test_a_document_for_another_archive_is_refused_even_if_renamed(self):
        store = self.store()
        store.save(
            token=TOKEN,
            teacher_id=str(TEACHER_ID),
            school_id=str(SCHOOL_ID),
            teacher_name="合成教师",
            school_name="合成园",
        )
        path = store._path(read_archive_identity(self.db_path))
        # A second synthetic archive (new database_uuid, same profile id) with
        # the same origin.  Its key name differs, so copy the first file onto
        # its path to simulate a renamed/carry-over file; the decrypted
        # database_uuid still refuses it.
        other_db = self.root / "data2" / "kgm.sqlite3"
        other_db.parent.mkdir(parents=True, exist_ok=True)
        import sqlite3

        connection = sqlite3.connect(str(other_db))
        try:
            connection.execute(
                "CREATE TABLE local_ai_state (profile_id TEXT, database_uuid TEXT)"
            )
            connection.execute(
                "INSERT INTO local_ai_state VALUES (?, ?)",
                (PROFILE_ID, "88888888-8888-8888-8888-888888888888"),
            )
            connection.commit()
        finally:
            connection.close()
        other = CollaborationCredentialStore(
            self.credential_root,
            "https://collab.example",
            identity_provider=lambda: read_archive_identity(other_db),
        )
        other_path = other._path(read_archive_identity(other_db))
        self.assertNotEqual(path, other_path)
        # Place the first archive's sealed bytes at the second archive's path
        # through the store's own restricted writer, so the only wrong thing is
        # the decrypted archive id inside the sealed document.
        other._write_atomic(other_path, path.read_bytes())
        self.assertIsNone(other.load())
        self.assertFalse(other_path.exists())

    def test_no_archive_identity_means_nothing_remembered(self):
        self.db_path.unlink()
        store = self.store()
        self.assertIsNone(store.load())
        self.assertFalse(
            store.save(
                token=TOKEN,
                teacher_id=str(TEACHER_ID),
                school_id=str(SCHOOL_ID),
                teacher_name="合成教师",
                school_name="合成园",
            )
        )
        self.assertFalse((self.credential_root / "collaboration-credential").exists())

    def test_corrupt_file_is_ignored_and_cleared(self):
        store = self.store()
        store.save(
            token=TOKEN,
            teacher_id=str(TEACHER_ID),
            school_id=str(SCHOOL_ID),
            teacher_name="合成教师",
            school_name="合成园",
        )
        path = next((self.credential_root / "collaboration-credential").glob("*.json"))
        path.write_text("{not json", encoding="utf-8")
        self.assertIsNone(store.load())
        self.assertFalse(path.exists())

    def test_proxy_never_sends_a_swapped_ciphertext(self):
        """The proxy must not even attempt ``/me`` with a foreign bearer."""
        first = self.store("https://first.example")
        second = self.store("https://second.example")
        first.save(
            token="first-service-token",
            teacher_id=str(TEACHER_ID),
            school_id=str(SCHOOL_ID),
            teacher_name="合成教师",
            school_name="合成园",
        )
        second.save(
            token="second-service-token",
            teacher_id=str(TEACHER_ID),
            school_id=str(SCHOOL_ID),
            teacher_name="合成教师",
            school_name="合成园",
        )
        identity = read_archive_identity(self.db_path)
        first_path = first._path(identity)
        second_path = second._path(identity)
        outer = json.loads(second_path.read_text(encoding="utf-8"))
        outer["sealed"] = json.loads(first_path.read_text(encoding="utf-8"))["sealed"]
        second_path.write_text(json.dumps(outer), encoding="utf-8")

        sent: list[str] = []

        def send(generation, token, method, path, payload, **kwargs):
            sent.append(token)
            return teacher_payload()

        proxy = CollaborationProxy(
            "https://second.example",
            remembered_store_factory=lambda origin: second,
        )
        proxy._send = send  # type: ignore[method-assign]
        status = proxy.status()
        self.assertFalse(status.connected)
        self.assertEqual(sent, [], "no bearer is sent before source validation")

    def test_store_without_dpapi_is_a_value_not_an_exception(self):
        store = self.store()
        with patch(
            "app.local.collaboration_credentials.credentials._dpapi_protect",
            side_effect=OSError("synthetic dpapi refusal"),
        ):
            self.assertFalse(
                store.save(
                    token=TOKEN,
                    teacher_id=str(TEACHER_ID),
                    school_id=str(SCHOOL_ID),
                    teacher_name="合成教师",
                    school_name="合成园",
                )
            )
        self.assertIsNone(store.load())


if __name__ == "__main__":
    unittest.main()
