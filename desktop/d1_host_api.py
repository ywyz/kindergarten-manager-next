"""D1 restricted pywebview host API and the close-handshake coordinator.

Close protocol (D1 spec §11.3), host side:

- the pywebview ``closing`` event immediately returns ``False`` and, outside
  the synchronous UI callback, asks the page to complete the close with a
  ``close_request_id``;
- ``complete_close(allow=true)`` only sets a one-shot allow flag and calls
  ``destroy``; the re-entered ``closing`` event consumes the flag exactly
  once and lets the window close; if the re-entry revokes the allow (a save
  started in between), ``complete_close`` reports the real canceled state
  instead of a preset success;
- the 30s timeout only cancels a request whose final closing was never
  allowed; after the final closing is allowed the state stays ``closing``
  and waiting timeouts never unlock the page;
- a failed ``destroy`` revokes the flag and notifies the page.

Save protocol (§12.3): ``save_docx`` binds one operation id to the
filename + payload SHA256 fingerprint, uses the native Save As dialog (or
the verification-only pre-authorized directory), writes via a sibling
temporary file + atomic replace, and distinguishes
saved/canceled/failed/unknown; ``get_save_result`` answers by operation id
without ever writing again.
"""

from __future__ import annotations

import base64
import binascii
import copy
import errno
import hashlib
import hmac
import http.client
import io
import json
import ntpath
import os
import re
import secrets
import socket
import tempfile
import threading
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from datetime import datetime, timezone

import webview

import d1_paths
from app.local import release_profile as release_profiles

BRIDGE_PROTOCOL = 1
CLOSE_TIMEOUT_SECONDS = 30.0
MAX_DOCX_BYTES = 30 * 1024 * 1024
# Observation export uses a separate restricted channel: the page never
# sends Base64 bytes, and the host streams from the fixed loopback endpoint.
MAX_OBSERVATION_EXPORT_BYTES = 128 * 1024 * 1024
MAX_LISTENING_EXPORT_BYTES = 256 * 1024 * 1024
WEEKLY_EXPORT_MAX_BYTES = 128 * 1024 * 1024
WEEKLY_EXPORT_MIME = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
WEEKLY_EXPORT_TIMEOUT_SECONDS = 120.0
OBSERVATION_EXPORT_CHUNK = 256 * 1024
# Per-socket wait and the whole-transfer deadline are distinct: a trickle of
# small chunks can satisfy the former forever, so both channels also enforce
# a monotonic deadline covering connect/headers/body.
OBSERVATION_EXPORT_TIMEOUT_SECONDS = 120.0
OBSERVATION_EXPORT_JSON_TIMEOUT_SECONDS = 30.0
OBSERVATION_EXPORT_JSON_DEADLINE_SECONDS = 30.0
OBSERVATION_EXPORT_JSON_LIMIT = 256 * 1024
LISTENING_EXPORT_MIME = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
LISTENING_EXPORT_TIMEOUT_SECONDS = 120.0

# The complete set of bridge endpoints exposed to the page. Every other
# attribute (coordinators, notification helpers) stays private (``_``) so
# pywebview's recursive js_api exposure cannot reach it.
BRIDGE_ALLOWED_ENDPOINTS = frozenset(
    {
        "get_bootstrap",
        "get_ui_state",
        "set_ui_state",
        "get_app_identity",
        "check_for_update",
        "set_update_channel",
        "start_update_download",
        "cancel_update_download",
        "install_update",
        "get_update_state",
        "get_update_storage_stats",
        "cleanup_update_storage",
        "page_ready",
        "page_business_ready",
        "set_page_busy",
        "get_startup_maintenance_state",
        "choose_backup_target",
        "choose_restore_source",
        "start_backup",
        "start_restore_verify",
        "confirm_restore",
        "query_maintenance",
        "cancel_maintenance",
        "get_backup_schedule",
        "set_backup_schedule",
        "choose_backup_schedule_folder",
        "get_backup_continuity_status",
        "get_continuity_status",
        "get_backup_workbench_status",
        "set_backup_workbench_unsaved_input",
        "start_backup_workbench_check",
        "confirm_backup_workbench_target_consent",
        "confirm_backup_workbench_empty_target_root",
        "verify_backup_workbench_remote",
        "start_backup_workbench_continuation",
        "webdav_get_config",
        "save_webdav_config",
        "webdav_list_versions",
        "start_webdav_backup",
        "start_webdav_download",
        "release_webdav_selection",
        "nextcloud_get_config",
        "save_nextcloud_config",
        "nextcloud_list_versions",
        "start_nextcloud_backup",
        "start_nextcloud_download",
        "complete_close",
        "get_close_state",
        "save_docx",
        "get_save_result",
        "save_observation_export",
        "get_observation_export_result",
        "reconcile_observation_export_result",
        "save_listening_export",
        "get_listening_export_result",
        "save_weekly_export",
        "get_weekly_export_result",
    }
)

WORKBENCH_BINDING_TTL_SECONDS = 300.0
WORKBENCH_VIEW_KEYS = (
    "available",
    "configured",
    "consented",
    "empty_root_confirmed",
    "has_trusted_base",
    "scope_code",
    "main_status",
    "main_text",
    "main_detail",
    "parallel",
    "local_change_seq",
    "covered_change_seq",
    "has_unuploaded_changes",
    "has_unsaved_input",
    "upload_unknown",
    "uploading",
    "package_verified_waiting_descriptor",
    "descriptor_pending",
    "relation_pending",
    "restore_pending",
    "config_pending",
    "offline",
    "recovery_required",
    "last_confirmed_upload_at",
    "last_confirmed_upload_trigger",
    "adopted_at",
    "last_local_backup_at",
    "last_plan_success_at",
    "last_local_save_at",
    "last_check_at",
    "last_check_completed_at",
    "last_check_state",
    "last_check_result",
    "last_check_reason",
    "last_failure",
    "relation",
    "check_id",
    "first_backup_required",
    "view_revision",
)
WORKBENCH_ERROR_MESSAGES = {
    "BRIDGE_NOT_READY": "页面尚未完成桥接握手",
    "HOST_RETIRED": "宿主已退休，请重新打开应用",
    "HOST_SWITCHING": "正在切换档案，已拒绝新的操作",
    "HOST_CLOSING": "窗口正在关闭，已拒绝新的操作",
    "HOST_CORE_UNAVAILABLE": "维护服务尚未就绪",
    "MAINTENANCE_ACTIVE": "维护或恢复尚未完成，请稍后再试",
    "MAINTENANCE_UNAVAILABLE": "暂时无法确认维护状态，请稍后再试",
    "INVALID_PAYLOAD": "请求参数不合法",
    "INVALID_PAGE_BINDING": "页面绑定已失效，请重新载入",
    "STALE_UNSAVED_SEQUENCE": "未保存状态已被更新的请求覆盖",
    "WORKBENCH_CONFIRMATION_INVALID": "确认已失效，请刷新状态后重试",
    "WORKBENCH_ACTION_FAILED": "操作未完成，请刷新状态后重试",
    "WORKBENCH_STATUS_UNAVAILABLE": "暂时无法读取备份状态，请稍后重试",
    "WEBDAV_SCOPE_CHANGED": "当前目标或配置已变化，请刷新状态后重试",
    "WEBDAV_ROOT_UNVERIFIED": "远端空目录尚未核实，请重新检查",
    "WEBDAV_CONSENT_REQUIRED": "需先完成当前目标确认",
    "WEBDAV_CHECK_UNAVAILABLE": "当前档案或目标尚未核实，请刷新状态后再试",
    "WEBDAV_UNAVAILABLE": "本机未启用 WebDAV 备份",
    "WEBDAV_NOT_CONFIGURED": "尚未配置 WebDAV",
    "CONTINUITY_LEDGER_UNAVAILABLE": "本机接续记录不可用，请核对后再试",
    "CONTINUITY_RESTORE_PENDING": "恢复尚未确认完成，请先完成恢复核对",
    "CONTINUITY_CONFIG_PENDING": "目标配置保存尚未确认，请重新保存配置",
    "RECOVERY_REQUIRED": "上次恢复需要处理，请重启应用",
    "WEBDAV_ENDPOINT_CHANGED": "当前目标或配置已变化，请刷新状态后重试",
    "CONTINUITY_UNSAVED_INPUT": "存在未保存输入，请先处理后再试",
    "CONTINUITY_CHOICE_STALE": "核对已失效，请刷新状态后重新核对",
    "RESTORE_BUSY": "已有维护操作正在进行，请稍后重试",
    "WEBDAV_CHECK_BLOCKED": "远端版本集合或内容待核对，请重新检查",
}

# Required Word parts for a file to be accepted as a DOCX payload (spec
# §12.3: non-empty DOCX, invalid ZIP / missing parts refused before the
# atomic replace commit point). Each required part must also be non-empty,
# parse as XML and carry the correct root element (R13): a ZIP member that
# merely exists is not a valid DOCX.
_DOCX_REQUIRED_PARTS = (
    "[Content_Types].xml",
    "word/document.xml",
)
_XML_ROOTS = {
    "[Content_Types].xml": (
        "{http://schemas.openxmlformats.org/package/2006/content-types}Types"
    ),
    "word/document.xml": (
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document"
    ),
}
_SAVE_DIALOG = getattr(
    getattr(webview, "FileDialog", None), "SAVE", getattr(webview, "SAVE_DIALOG", 2)
)
_OPEN_DIALOG = getattr(
    getattr(webview, "FileDialog", None), "OPEN", getattr(webview, "OPEN_DIALOG", 1)
)
_FOLDER_DIALOG = getattr(
    getattr(webview, "FileDialog", None),
    "FOLDER",
    getattr(webview, "FOLDER_DIALOG", 3),
)
_WORD_TYPES = ("Word 文档 (*.docx)",)
_ALLOWED_SUFFIX = ".docx"

# Optional startup diagnostics (verification only; same file as d1_main).
_STARTUP_LOG_ENV = "KGM_D1_STARTUP_LOG"


def _host_log(message: str) -> None:
    target = os.environ.get(_STARTUP_LOG_ENV)
    if not target:
        return
    try:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%H:%M:%S')} [host] {message}\n")
            handle.flush()
    except OSError:
        pass


def _diagnostics_record(
    event_type: str, result: str, error_code: str | None = None
) -> None:
    """Best-effort fixed-shape diagnostic event; never blocks the host.

    The bounded ring lives in ``app.local.diagnostics`` (same process as the
    local API server thread).  Every failure of the recording itself is
    swallowed: diagnostics must never hinder the business operation.
    """
    try:
        from app.local import diagnostics

        diagnostics.record(event_type, result, error_code)
    except Exception:  # noqa: BLE001 - diagnostics never hinder business
        pass


# The real fixed host errors kept verbatim for export_word events; every
# other save/export failure classifies as EXPORT_FAILED (the detailed code
# stays in the operation result the teacher already sees).
_EXPORT_WORD_CODE_FALLBACK = "EXPORT_FAILED"


def _selection_is_encrypted(path: Path) -> bool:
    """True when the chosen backup needs a password, for either container type.

    A full Format 1 package and an incremental container both carry a fixed
    mode byte; each is read by its own parser here, so a plaintext
    incremental never shows a password prompt.

    A file that is too short to parse often is a copy still being produced or
    a hand-made header; for the *hint only* the legacy header prefix decides
    the mode (the real strict validation happens at verify).  Anything else
    unreadable stays "encrypted", the safe default.
    """
    try:
        from app.local import backup_format, backup_incremental
    except Exception:  # noqa: BLE001 - backend unavailable in a bare host
        return True
    try:
        with path.open("rb") as handle:
            raw = handle.read(backup_format.HEADER_LEN)
        size = path.stat().st_size
    except OSError:
        return True
    if raw[:8] == backup_incremental._MAGIC:  # noqa: SLF001 - fixed container magic
        try:
            info = backup_incremental.inspect_incremental(path)
        except Exception:  # noqa: BLE001 - malformed stays "encrypted"
            return True
        if not isinstance(info, dict):
            return True
        return int(info.get("mode", backup_format.MODE_PASSWORD)) == (
            backup_format.MODE_PASSWORD
        )
    if len(raw) >= 11 and raw[:8] == backup_format.MAGIC:
        # The legacy prefix check still answers the mode when the file is too
        # short to parse fully; the verify step remains the strict gate.
        if len(raw) >= backup_format.HEADER_LEN:
            try:
                header = backup_format.parse_header(raw, file_size=size)
            except Exception:  # noqa: BLE001 - malformed stays "encrypted"
                return True
            return header.mode == backup_format.MODE_PASSWORD
        return raw[10] != backup_format.MODE_PLAINTEXT
    return True


def _export_word_code(code: object) -> str:
    try:
        from app.diagnostics_contract import normalize_error_code

        return normalize_error_code(
            str(code or "") or _EXPORT_WORD_CODE_FALLBACK,
            _EXPORT_WORD_CODE_FALLBACK,
        )
    except Exception:  # noqa: BLE001 - recording never hinders business
        return _EXPORT_WORD_CODE_FALLBACK


def _record_export_word_result(result: dict | None) -> None:
    """One export_word event per terminal host Word-save outcome.

    The event reuses the operation's existing fixed, desensitized status and
    code — nothing else is recorded (no filename, path or payload detail).
    Pending and unrecognized shapes are not terminal outcomes and record
    nothing.
    """
    status = str(((result or {}).get("status")) or "")
    if status == "saved":
        _diagnostics_record("export_word", "ok")
    elif status == "canceled":
        _diagnostics_record("export_word", "canceled")
    elif status == "unknown":
        _diagnostics_record(
            "export_word", "unknown", _export_word_code(result.get("code"))
        )
    elif status == "failed":
        _diagnostics_record(
            "export_word", "failed", _export_word_code(result.get("code"))
        )


class _SaveDialogError(RuntimeError):
    """The native save dialog could not be opened (R16).

    A dedicated marker so the save path can return a fixed, desensitized
    ``SAVE_DIALOG_FAILED`` reason instead of the original dialog exception
    (which may carry absolute paths).
    """


class _LocalApiError(RuntimeError):
    """A fixed local-API failure; never carries a path or response body."""

    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


class _ExportDownloadError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

class _DeadlineGuard:
    """Interrupt a blocking http.client read at a monotonic total deadline.

    A per-recv socket timeout is not enough for a slow status/header trickle:
    getresponse() performs several reads, each refreshing the socket timeout.
    The timer closes the socket at the whole-request deadline so the blocked
    read cannot outlive the budget. It never covers the native Save As dialog.
    """

    def __init__(self, connection: http.client.HTTPConnection, seconds: float):
        self.connection = connection
        self.deadline = time.monotonic() + max(0.0, seconds)
        self.expired = threading.Event()
        self._response = None
        self._response_sock = None
        self._timer = threading.Timer(max(0.001, seconds), self._expire)
        self._timer.daemon = True
        self._timer.start()

    def attach_response(self, response) -> None:
        """Keep the socket of a will_close HTTPResponse interruptible.

        For HTTP/1.0 or Connection: close, http.client detaches
        ``connection.sock`` after getresponse while the response file object
        still owns the socket. Capture that socket before reading the body.
        """
        self._response = response
        sock = getattr(self.connection, "sock", None)
        if sock is None:
            fp = getattr(response, "fp", None)
            raw = getattr(fp, "raw", None)
            sock = getattr(raw, "_sock", None) or getattr(fp, "_sock", None)
        self._response_sock = sock

    def _expire(self) -> None:
        self.expired.set()
        sock = self._response_sock or getattr(self.connection, "sock", None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if self._response is not None:
            try:
                self._response.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.connection.close()
        except Exception:  # noqa: BLE001
            pass

    def cancel(self) -> None:
        self._timer.cancel()

    def remaining(self) -> float:
        return self.deadline - time.monotonic()



class CloseCoordinator:
    """Host-side close state machine (unit-tested without a real window)."""

    PENDING = "pending"
    CLOSING = "closing"
    CANCELED = "canceled"
    IDLE = "idle"

    def __init__(
        self,
        *,
        notify_page,
        destroy_window,
        notify_aborted,
        timeout: float = CLOSE_TIMEOUT_SECONDS,
        timer_factory=None,
        busy_probe=None,
        task_snapshot=None,
        on_close_intent=None,
        on_close_canceled=None,
        on_install_intent=None,
        on_install_canceled=None,
        on_install_final=None,
        drain_tasks=None,
    ):
        self._notify_page = notify_page
        self._destroy = destroy_window
        self._notify_aborted = notify_aborted
        self._timeout_seconds = timeout
        self._timer_factory = timer_factory or (
            lambda seconds, fn: threading.Timer(seconds, fn)
        )
        # Optional probe returning True while a native file operation (Word
        # save dialog/write) is in flight: the close must never overtake it.
        self._busy_probe = busy_probe or (lambda: False)
        # AI task barrier (D2 §4.3): a close intent freezes new claims/SEND,
        # and the final allow must resolve active tasks explicitly.
        self._task_snapshot = task_snapshot or (lambda: {"live": 0, "in_flight": False})
        self._on_close_intent = on_close_intent or (lambda: None)
        self._on_close_canceled = on_close_canceled or (lambda: None)
        self._on_install_intent = on_install_intent or (
            lambda request_id, generation: None
        )
        self._on_install_canceled = on_install_canceled or (
            lambda request_id, reason: None
        )
        self._on_install_final = on_install_final or (
            lambda request_id, generation: None
        )
        self._drain_tasks = drain_tasks or (lambda: True)
        self._lock = threading.RLock()
        self._state = self.IDLE
        self._current_id: str | None = None
        # Monotonic request generation, assigned under the lock when a
        # request begins (R1 §15.3). Bind it to the notification and to every
        # state answer so the page can tell an answer produced for an older
        # request apart from the current one, no matter when it is delivered.
        self._generation = 0
        self._current_generation = 0
        self._allow_once = False
        self._timer = None
        # One daemon pump per coordinator.  The external bridge call can
        # block indefinitely (a dead WebView2 renderer), so at most one
        # callback is active at a time and only the latest relevant queued
        # notification is retained.
        self._notify_pending: dict[str, object] | None = None
        self._notify_thread: threading.Thread | None = None
        # Native fault takeover: in-memory revocation is immediate; install
        # cancellation and the page abort notification are deferred to the
        # exact recovery worker before any prompt/reopen attempt.
        self._recovery_cancel_pending: tuple[str | None, int, str] | None = None
        self._recovery_revoked_request: str | None = None
        self._recovery_owner_release_failed = False
        self._recovery_owner_release_pending = False
        # Native closing callbacks must not write install authorization files
        # or call JS.  These actions are drained by the existing single
        # notification pump after the native callback returns.
        self._install_cancel_pending: list[
            tuple[str | None, int, str, bool]
        ] = []
        self._install_cancel_lock = threading.RLock()
        self._install_cancel_inflight = False
        self._install_cancel_blocked = False

    def _save_busy(self) -> bool:
        try:
            return bool(self._busy_probe())
        except Exception:
            # If the probe cannot answer, fail safe: never allow a destroy
            # while a file operation may still be running.
            return True

    def _task_state(self) -> dict:
        try:
            snapshot = self._task_snapshot() or {}
        except Exception:
            # A probe that cannot answer must not let the close proceed.
            return {"live": 1, "in_flight": True, "unknown": True}
        return snapshot

    def _safe_task_state(self) -> dict:
        return self._task_state()

    def _safe_on_intent(self) -> None:
        try:
            self._on_close_intent()
        except Exception:
            pass

    def _safe_on_canceled(
        self, request_id: str | None, generation: int | None = None
    ) -> bool:
        """Release the close owner only if this exact request still owns it.

        The identity check and the (short, in-memory) unfreeze run under the
        same lock hold so a new close request cannot slip into the gap and be
        unfrozen by a stale cancel. No DB, JS or network work happens here.
        """
        with self._lock:
            if request_id is not None and self._current_id != request_id:
                return False
            if (
                generation is not None
                and self._current_generation != generation
            ):
                return False
            try:
                self._on_close_canceled()
            except Exception:
                return False
            return True

    def _safe_on_install_intent(self, request_id: str, generation: int) -> None:
        try:
            self._on_install_intent(request_id, generation)
        except Exception:
            pass

    def _safe_on_install_canceled(
        self, request_id: str | None, reason: str
    ) -> bool:
        try:
            self._on_install_canceled(request_id, reason)
        except Exception:
            return False
        return True

    def _safe_on_install_final(self, request_id: str, generation: int) -> None:
        try:
            self._on_install_final(request_id, generation)
        except Exception:
            pass

    # -- events -----------------------------------------------------------
    def handle_closing(self) -> bool:
        """Return True only to consume the one-shot allow for this request."""
        revoke: tuple[str, int, str] | None = None
        begun = False
        with self._lock:
            if self._state == self.CLOSING and self._allow_once:
                if self._save_busy():
                    # Never destroy the window while a native save is in
                    # flight; revoke the allow and notify the page.
                    self._allow_once = False
                    self._state = self.CANCELED
                    self._cancel_timer()
                    if self._current_id:
                        revoke = (
                            self._current_id,
                            self._current_generation,
                            "save_in_flight",
                        )
                    _host_log("closing revoked (save in flight)")
                else:
                    self._allow_once = False
                    _host_log("closing allowed (flag consumed)")
                    return True
            elif self._state in (self.PENDING, self.CLOSING):
                # A close is already in flight; re-entrant closing never
                # starts a second request or allows implicitly.
                _host_log(f"closing canceled (state={self._state})")
                return False
            else:
                self._begin_request()
                begun = True
        if begun:
            # The freeze already happened inside _begin_request (before the
            # page notification could run).
            return False
        if revoke is not None:
            # Native closing callback: release only the ordinary close owner
            # in memory.  Install authorization writes and the page abort
            # notification run on the existing single pump, never here.
            self._safe_on_canceled(revoke[0], revoke[1])
            self._defer_install_cancel(
                revoke[0], revoke[1], revoke[2], notify_abort=True
            )
        return False

    def _begin_request(self) -> None:
        self._current_id = uuid.uuid4().hex
        self._state = self.PENDING
        self._allow_once = False
        self._generation += 1
        self._current_generation = self._generation
        request_id = self._current_id
        generation = self._current_generation
        _host_log(f"close request begun {request_id[:8]} gen {generation}")
        # The timeout callback is bound to this request id: a stale callback
        # that already started before cancel() can never cancel a newer
        # request or a finally allowed closing.
        self._timer = self._timer_factory(
            self._timeout_seconds, lambda: self._on_timeout(request_id)
        )
        self._timer.daemon = True
        self._timer.start()
        # Freeze new AI claims/SEND synchronously, BEFORE the page notification
        # can run: a fast deny must never be followed by this intent freezing
        # again. The freeze is a short in-memory operation (no DB, no network).
        self._safe_on_intent()
        self._safe_on_install_intent(request_id, generation)
        # Notify the page outside the synchronous UI callback through the
        # coordinator's single pump; the generation assigned under this lock
        # is bound to the announcement (R1 §15.3).
        self._safe_notify_page(request_id, generation)

    def _on_timeout(self, bound_request_id: str) -> None:
        with self._lock:
            if self._state != self.PENDING or self._current_id != bound_request_id:
                # Belongs to a superseded request (or a final closing that
                # must never be unlocked by waiting timeouts).
                return
            self._state = self.CANCELED
            request_id = self._current_id
        _host_log(f"close timeout for {request_id[:8] if request_id else '?'}")
        # The close was abandoned: release the AI freeze (only if this request
        # still owns the close).
        self._safe_on_canceled(request_id)
        self._safe_on_install_canceled(request_id, "timeout")
        if request_id:
            self._safe_notify_aborted(request_id, "timeout")

    # -- renderer-fault takeover -----------------------------------------
    def revoke_for_recovery(
        self,
        reason: str = "renderer_recovery",
        *,
        expected_request_id: str | None = None,
        expected_generation: int | None = None,
    ) -> dict:
        """Native-safe takeover of an active close request.

        Only the ordinary close owner is released here (in-memory).  Install
        authorization cancellation and the page abort notification are left
        pending for ``finish_recovery_revocation`` on the recovery worker.
        """
        request_id: str | None = None
        generation: int = 0
        with self._lock:
            if (
                expected_request_id is not None
                and self._current_id != expected_request_id
            ):
                return {"revoked": False, "reason": "stale_request"}
            if (
                expected_generation is not None
                and self._current_generation != expected_generation
            ):
                return {"revoked": False, "reason": "stale_generation"}
            if self._state == self.CLOSING and not self._allow_once:
                # The one-shot allow was already consumed: the native close
                # is final and must not be canceled here.
                return {"revoked": False, "reason": "final_closing"}
            if self._state not in (self.PENDING, self.CLOSING):
                return {"revoked": False, "reason": "no_active_close"}
            request_id = self._current_id
            generation = self._current_generation
            self._state = self.CANCELED
            self._allow_once = False
            self._cancel_timer()
            self._recovery_cancel_pending = (request_id, generation, reason)
            self._recovery_revoked_request = request_id
            self._recovery_owner_release_pending = True
        owner_released = self._safe_on_canceled(request_id, generation)
        with self._lock:
            self._recovery_owner_release_pending = False
            if not owner_released:
                # Unknown owner release is sticky: no prompt/reopen may
                # proceed, and a later finish cannot clear it.
                self._recovery_owner_release_failed = True
        return {
            "revoked": True,
            "reason": reason,
            "request_id": request_id,
            "generation": generation,
            "owner_released": bool(owner_released),
        }

    def drain_install_cancel_pending(self) -> bool:
        """Retry deferred native-callback revokes; retain every failure."""
        with self._lock:
            self._install_cancel_blocked = False
        while True:
            with self._install_cancel_lock:
                with self._lock:
                    if self._install_cancel_inflight:
                        return False
                    if not self._install_cancel_pending:
                        return True
                    entry = self._install_cancel_pending[0]
                    self._install_cancel_inflight = True
                install_ok = self._safe_on_install_canceled(
                    entry[0], entry[2]
                )
                with self._lock:
                    self._install_cancel_inflight = False
                    if (
                        install_ok
                        and self._install_cancel_pending
                        and self._install_cancel_pending[0] == entry
                    ):
                        self._install_cancel_pending.pop(0)
                if not install_ok:
                    return False
            if entry[3]:
                self._safe_notify_aborted(
                    str(entry[0]), str(entry[2])
                )

    def finish_recovery_revocation(self) -> bool:
        """Worker-side install revoke/abort notification before prompt/recover."""
        with self._lock:
            if (
                self._recovery_owner_release_pending
                or self._recovery_owner_release_failed
            ):
                return False
        if not self.drain_install_cancel_pending():
            return False
        with self._lock:
            pending = self._recovery_cancel_pending
        if pending is None:
            return True
        request_id, _generation, reason = pending
        install_ok = self._safe_on_install_canceled(request_id, reason)
        if install_ok:
            with self._lock:
                if self._recovery_cancel_pending == pending:
                    self._recovery_cancel_pending = None
        self._safe_notify_aborted(request_id, reason)
        return bool(install_ok)

    # -- page calls --------------------------------------------------------
    def complete(self, close_request_id: str, allow: bool, task_choice: str | None = None) -> dict:
        _host_log(
            f"complete_close({close_request_id[:8] if close_request_id else '?'}, "
            f"allow={allow}, tasks={task_choice})"
        )
        refuse_busy = False
        refuse_reason: str | None = None
        drain_required = False
        denied = False
        superseded = False
        aborted_reason: str | None = None
        with self._lock:
            if close_request_id != self._current_id or self._state == self.IDLE:
                return {"accepted": False, "state": self._public_state()}
            if self._state != self.PENDING:
                # A late or duplicate ack (already canceled by timeout/deny,
                # or closing) is refused; only a fresh pending request may be
                # completed once.
                return {"accepted": False, "state": self._public_state()}
            if not allow:
                self._state = self.CANCELED
                self._cancel_timer()
                denied = True
            elif self._save_busy():
                self._state = self.CANCELED
                self._cancel_timer()
                refuse_busy = True
            else:
                snapshot = self._safe_task_state()
                live = bool(snapshot.get("live") or snapshot.get("in_flight"))
                if live and task_choice not in ("keep_waiting", "stop_and_exit"):
                    # The page cannot silently drop in-flight tasks: refuse the
                    # close (an old page with no task confirmation included).
                    self._state = self.CANCELED
                    self._cancel_timer()
                    refuse_reason = "ai_tasks_active"
                elif live and task_choice == "keep_waiting":
                    self._state = self.CANCELED
                    self._cancel_timer()
                    refuse_reason = "ai_keep_waiting"
                elif live and task_choice == "stop_and_exit":
                    drain_required = True
                else:
                    # No active task: the reviewed D1 close path is unchanged.
                    self._allow_once = True
                    self._state = self.CLOSING
                    self._cancel_timer()
        if denied:
            self._safe_on_canceled(close_request_id)
            self._safe_on_install_canceled(close_request_id, "close_denied")
            return {"accepted": True, "state": self.CANCELED}
        if refuse_busy:
            _host_log("final allow refused (save in flight)")
            self._safe_notify_aborted(close_request_id, "save_in_flight")
            self._safe_on_canceled(close_request_id)
            self._safe_on_install_canceled(close_request_id, "save_in_flight")
            return {"accepted": False, "state": self.CANCELED}
        if refuse_reason is not None:
            _host_log(f"final allow refused ({refuse_reason})")
            self._safe_notify_aborted(close_request_id, refuse_reason)
            # A refused close releases the freeze so normal work continues.
            self._safe_on_canceled(close_request_id)
            self._safe_on_install_canceled(close_request_id, refuse_reason)
            return {"accepted": False, "state": self.CANCELED}
        if drain_required:
            confirmed = False
            try:
                confirmed = bool(self._drain_tasks())
            except Exception:
                confirmed = False
            with self._lock:
                if self._current_id != close_request_id or self._state != self.PENDING:
                    # Superseded/canceled while draining: do not destroy.
                    superseded = True
                elif not confirmed:
                    self._state = self.CANCELED
                    self._cancel_timer()
                    aborted_reason = "ai_drain_failed"
                else:
                    # Re-check after the drain: nothing may be live any more.
                    snapshot = self._safe_task_state()
                    if snapshot.get("live") or snapshot.get("in_flight"):
                        self._state = self.CANCELED
                        self._cancel_timer()
                        aborted_reason = "ai_tasks_active"
                    else:
                        self._allow_once = True
                        self._state = self.CLOSING
                        self._cancel_timer()
                        superseded = False
                        aborted_reason = None
            if superseded:
                with self._lock:
                    recovery_revoked = (
                        self._recovery_revoked_request == close_request_id
                    )
                if not recovery_revoked:
                    self._safe_on_canceled(close_request_id)
                    self._safe_on_install_canceled(
                        close_request_id, "superseded"
                    )
                return {"accepted": False, "state": self._public_state()}
            if aborted_reason is not None:
                self._safe_notify_aborted(close_request_id, aborted_reason)
                self._safe_on_canceled(close_request_id)
                self._safe_on_install_canceled(close_request_id, aborted_reason)
                return {"accepted": False, "state": self.CANCELED}
        try:
            self._destroy()
        except Exception:
            with self._lock:
                self._state = self.CANCELED
                self._allow_once = False
                recovery_revoked = (
                    self._recovery_revoked_request == close_request_id
                )
            self._safe_notify_aborted(close_request_id, "destroy_failed")
            self._safe_on_canceled(close_request_id)
            if not recovery_revoked:
                self._safe_on_install_canceled(
                    close_request_id, "destroy_failed"
                )
            return {"accepted": False, "state": self.CANCELED}
        # ``destroy`` may synchronously re-enter the closing event: the
        # re-entry either consumes the one-shot allow (state stays closing)
        # or revokes it because a native save started in between (state
        # canceled). Never report a preset success: read the real state for
        # this request id and answer with it (R11).
        with self._lock:
            final = (
                self._current_id == close_request_id
                and self._state == self.CLOSING
            )
            generation = self._current_generation
            state = self._public_state()
            recovery_revoked = (
                self._recovery_revoked_request == close_request_id
            )
        if final:
            self._safe_on_install_final(close_request_id, generation)
            return {"accepted": True, "state": self.CLOSING}
        if not recovery_revoked:
            self._safe_on_install_canceled(
                close_request_id, "destroy_revoked"
            )
        return {"accepted": False, "state": state}

    def is_final_closing(self) -> bool:
        """True after the one-shot allow was consumed for the final close."""
        with self._lock:
            return self._state == self.CLOSING and not self._allow_once

    def state(self, close_request_id: str) -> str:
        with self._lock:
            if close_request_id != self._current_id:
                return "unknown"
            if self._state == self.IDLE:
                return "unknown"
            return self._public_state()

    def state_answer(self, close_request_id: str) -> dict:
        """The bridge answer for ``get_close_state`` (R1 §15.3).

        A matching current request carries its generation so the page can
        bind its confirmation to the exact host request instance: an answer
        produced while an older request was still current can never pass as
        a confirmation for the newer one. Any other id stays a plain
        ``unknown`` without a generation.
        """
        with self._lock:
            if close_request_id != self._current_id or self._state == self.IDLE:
                return {"state": "unknown"}
            return {
                "state": self._public_state(),
                "generation": self._current_generation,
            }

    def _public_state(self) -> str:
        return self._state

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    # -- notification pump ------------------------------------------------
    def _notification_valid_locked(self, message: dict[str, object]) -> bool:
        """Check a queued message against the current id/generation/state."""
        request_id = message.get("request_id")
        generation = message.get("generation")
        if (
            self._current_id != request_id
            or self._current_generation != generation
        ):
            return False
        if message.get("kind") == "request":
            return self._state == self.PENDING
        if message.get("kind") == "aborted":
            return self._state == self.CANCELED
        return False

    def _enqueue_notification(self, message: dict[str, object]) -> None:
        """Queue at most one latest notification; never call the bridge here.

        The lock also protects the worker transition: a worker that finds no
        pending message clears ``_notify_thread`` and exits under this same
        lock, so an enqueue either observes a live worker (and leaves the
        message for it) or starts a fresh one. There is no separate wait
        state and therefore no lost wakeup.
        """
        start_failed = False
        with self._lock:
            if not self._notification_valid_locked(message):
                # A superseded request/abort must not replace a newer pending
                # message (R1 §14.3).
                return
            self._install_cancel_blocked = False
            self._notify_pending = message
            thread = self._notify_thread
            if thread is not None and thread.is_alive():
                return
            thread = threading.Thread(
                target=self._notification_loop,
                name="d1-close-notify",
                daemon=True,
            )
            self._notify_thread = thread
            try:
                thread.start()
            except Exception:
                # Keep the coordinator usable: a later enqueue may start a
                # worker. The pending slot must not outlive its worker.
                if self._notify_thread is thread:
                    self._notify_thread = None
                if self._notify_pending is message:
                    self._notify_pending = None
                start_failed = True
        if start_failed:
            _host_log("notification worker start failed")

    def _defer_install_cancel(
        self,
        request_id: str | None,
        generation: int,
        reason: str,
        *,
        notify_abort: bool,
    ) -> None:
        """Queue native-callback install revoke/abort on the existing pump."""
        start_failed = False
        with self._lock:
            self._install_cancel_blocked = False
            self._install_cancel_pending.append(
                (request_id, generation, reason, notify_abort)
            )
            thread = self._notify_thread
            if thread is not None and thread.is_alive():
                return
            thread = threading.Thread(
                target=self._notification_loop,
                name="d1-close-notify",
                daemon=True,
            )
            self._notify_thread = thread
            try:
                thread.start()
            except Exception:
                if self._notify_thread is thread:
                    self._notify_thread = None
                start_failed = True
        if start_failed:
            _host_log("notification worker start failed")

    def _notification_loop(self) -> None:
        """Single daemon pump; a stuck vendor callback never spawns another.

        The worker exits when the single pending slot is empty. A stuck bridge
        callback keeps this one daemon alive for the coordinator's lifetime;
        later notifications replace the one pending slot and are not sent by
        any additional thread.
        """
        try:
            while True:
                with self._lock:
                    install_cancel = None
                    if (
                        not self._install_cancel_inflight
                        and not self._install_cancel_blocked
                        and self._install_cancel_pending
                    ):
                        install_cancel = self._install_cancel_pending.pop(0)
                        self._install_cancel_inflight = True
                    message = None
                    if install_cancel is None:
                        message = self._notify_pending
                        if message is not None:
                            self._notify_pending = None
                            if not self._notification_valid_locked(message):
                                # The request/abort was superseded while it
                                # waited.
                                message = None
                    if install_cancel is None and message is None:
                        if self._notify_thread is threading.current_thread():
                            self._notify_thread = None
                        return
                if install_cancel is not None:
                    request_id, _generation, reason, notify_abort = (
                        install_cancel
                    )
                    with self._install_cancel_lock:
                        install_ok = self._safe_on_install_canceled(
                            request_id, reason
                        )
                    with self._lock:
                        self._install_cancel_inflight = False
                        if install_ok:
                            self._install_cancel_blocked = False
                        else:
                            self._install_cancel_pending.insert(
                                0, install_cancel
                            )
                            self._install_cancel_blocked = True
                    if install_ok:
                        if notify_abort:
                            self._safe_notify_aborted(
                                str(request_id), str(reason)
                            )
                        continue
                    # Keep the failed revoke pending.  The worker exits; the
                    # next notification or explicit recovery attempt wakes it.
                    if notify_abort:
                        try:
                            self._notify_aborted(
                                str(request_id), str(reason)
                            )
                        except Exception:
                            pass
                    return
                try:
                    if message.get("kind") == "request":
                        self._notify_page(
                            str(message["request_id"]), int(message["generation"])
                        )
                    else:
                        self._notify_aborted(
                            str(message["request_id"]), str(message["reason"])
                        )
                except Exception:
                    # The pump survives a callback exception; no untracked
                    # second worker is created. The next message can still run.
                    pass
        finally:
            needs_wake = False
            with self._lock:
                if self._notify_thread is threading.current_thread():
                    self._notify_thread = None
                    needs_wake = self._notify_pending is not None
            if needs_wake:
                # A notification arrived while the old callback was blocked.
                # Start its worker only after the old callback returned.
                self._wake_notification_worker()

    def _wake_notification_worker(self) -> None:
        start_failed = False
        with self._lock:
            thread = self._notify_thread
            if thread is not None and thread.is_alive():
                return
            thread = threading.Thread(
                target=self._notification_loop,
                name="d1-close-notify",
                daemon=True,
            )
            self._notify_thread = thread
            try:
                thread.start()
            except Exception:
                if self._notify_thread is thread:
                    self._notify_thread = None
                start_failed = True
        if start_failed:
            _host_log("notification worker start failed")

    def _safe_notify_page(self, request_id: str, generation: int) -> None:
        self._enqueue_notification(
            {
                "kind": "request",
                "request_id": request_id,
                "generation": generation,
            }
        )

    def _safe_notify_aborted(self, request_id: str, reason: str) -> None:
        with self._lock:
            generation = self._current_generation
        self._enqueue_notification(
            {
                "kind": "aborted",
                "request_id": request_id,
                "generation": generation,
                "reason": reason,
            }
        )


def _base_name(name: str) -> str:
    return os.path.basename(name.replace("\\", "/"))


_LISTENING_ID = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_LISTENING_INVALID = set('<>:"/\\|?*')
_LISTENING_MAX_FILENAME = 160
_LISTENING_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
    "CONIN$",
    "CONOUT$",
}


def _listening_reserved(name: str) -> bool:
    stem = name[:-5] if name.lower().endswith(".docx") else name
    return stem.split(".", 1)[0].strip().upper() in _LISTENING_RESERVED


def _listening_export_id(value: object) -> str:
    if not isinstance(value, str) or _LISTENING_ID.fullmatch(value) is None:
        raise ValueError("export_id")
    return value


def _listening_filename(value: object) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError("filename")
    name = value.strip()
    if not name:
        name = "一对一倾听记录.docx"
    if (
        name != _base_name(name)
        or name in (".", "..")
        or len(name) > _LISTENING_MAX_FILENAME
        or name.startswith(".")
        or name.endswith(" ")
        or name.endswith(".")
        or any(
            char in _LISTENING_INVALID or ord(char) < 32
            for char in name
        )
    ):
        raise ValueError("filename")
    if not name.lower().endswith(_ALLOWED_SUFFIX):
        name += _ALLOWED_SUFFIX
    if len(name) > _LISTENING_MAX_FILENAME or _listening_reserved(name):
        raise ValueError("filename")
    return name


def validate_docx_target(path: str) -> tuple[bool, str]:
    """The unified .docx suffix rule (case-insensitive on Windows)."""
    if not isinstance(path, str) or not path.strip():
        return False, "保存目标为空"
    suffix = Path(path).suffix.lower()
    if suffix != _ALLOWED_SUFFIX:
        shown = suffix or "（无后缀）"
        return False, f"保存目标必须是 .docx 文件（当前后缀：{shown}）"
    return True, ""


def _validate_docx_part(part: str, data: bytes) -> str | None:
    """Non-empty, parseable XML with the required root element."""
    if not data or not data.strip():
        return f"DOCX 必要部件为空：{part}"
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        # No original parser detail: it adds no user value and must not leak
        # internal exception text (R16).
        return f"DOCX 必要部件不是有效 XML：{part}"
    if root.tag != _XML_ROOTS[part]:
        return f"DOCX 必要部件根元素不正确：{part}"
    return None


def validate_docx_bytes(data: bytes) -> str | None:
    """Validate a non-empty DOCX payload before any file write.

    Returns ``None`` when the bytes are a readable ZIP archive carrying the
    required Word parts as non-empty, parseable XML with the expected roots;
    otherwise a human-readable refusal reason. A file that only starts with
    ``PK`` — or a ZIP whose members are empty/corrupt XML — is not accepted
    (spec §12.3 / R13). This is a bounded structural check, not a full OOXML
    schema validation.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            for part in _DOCX_REQUIRED_PARTS:
                if part not in names:
                    return f"DOCX 缺少必要部件：{part}"
            # Force a real decode (and CRC check) of each required part so a
            # corrupted entry cannot pass as a valid DOCX.
            for part in _DOCX_REQUIRED_PARTS:
                problem = _validate_docx_part(part, archive.read(part))
                if problem is not None:
                    return problem
    except zipfile.BadZipFile:
        return "DOCX 数据不是有效的 ZIP 容器"
    except (OSError, RuntimeError, ValueError, NotImplementedError):
        # Fixed reason: the original exception text is never returned (R16).
        return "DOCX 数据无法读取"
    return None


def _probe_target_in_use(target: Path) -> bool:
    """Best-effort occupancy probe after an access-denied ``os.replace`` (R16).

    Windows reports both "target is held open by another handle" and
    "read-only attribute / ACL denied" as ERROR_ACCESS_DENIED for
    ``os.replace``. Opening the target read-write distinguishes them: when
    that succeeds (or fails with a sharing violation) the rename is blocked
    by an open handle. When the read-write open is refused, the Windows
    read-only attribute (``os.access`` W_OK) tells a permission denial apart
    from a handle that only shares read access on a writable file. Never
    raises and never includes the path in a message.
    """
    try:
        with open(target, "r+b"):
            return True
    except OSError as exc:
        if getattr(exc, "winerror", None) == 32:
            return True
        return os.access(target, os.W_OK)


def _classify_write_failure(exc: OSError, target: Path) -> tuple[str, str]:
    """Stable, desensitized reason for a failed atomic write (R16).

    The original exception text carries absolute paths and random temporary
    names; it is never returned. Sharing/access/disk/path problems map to
    fixed, user-understandable reasons instead.
    """
    winerror = getattr(exc, "winerror", None)
    errno_value = getattr(exc, "errno", None)
    if winerror == 32 or errno_value == errno.EBUSY:
        return (
            "SAVE_TARGET_IN_USE",
            "目标文件正被其他程序占用，无法保存；请关闭占用该文件的程序后重试",
        )
    if winerror == 5 or errno_value in (errno.EACCES, errno.EPERM):
        if _probe_target_in_use(target):
            return (
                "SAVE_TARGET_IN_USE",
                "目标文件正被其他程序占用，无法保存；请关闭占用该文件的程序后重试",
            )
        return (
            "SAVE_PERMISSION_DENIED",
            "没有保存到该位置的权限；请检查文件权限或选择其他保存位置",
        )
    if winerror == 112 or errno_value == errno.ENOSPC:
        return (
            "SAVE_IO_ERROR",
            "磁盘空间不足，文件未能写入；请清理磁盘空间或选择其他保存位置",
        )
    if isinstance(exc, FileNotFoundError) or winerror in (2, 3) or errno_value == errno.ENOENT:
        return (
            "SAVE_IO_ERROR",
            "保存位置不存在或已被移动；请重新选择保存位置",
        )
    return (
        "SAVE_IO_ERROR",
        "文件写入失败（I/O 错误）；请重试或选择其他保存位置",
    )


def write_docx_atomic(target: str, data: bytes) -> dict:
    """Atomic verified write with an explicit commit point (os.replace).

    Before the commit point any failure cleans this call's temporary file and
    leaves an existing target untouched (``failed``). After the commit point
    a verification failure returns ``unknown`` (the target may have been
    replaced) instead of claiming either outcome. Every failure reason is
    stable and desensitized: no absolute path, temporary name or original
    exception detail is ever returned (R16).
    """
    suffix_ok, reason = validate_docx_target(target)
    if not suffix_ok:
        return {"status": "failed", "code": "INVALID_TARGET", "message": reason}
    if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
        return {"status": "failed", "code": "EMPTY_PAYLOAD", "message": "落盘文件为空"}

    file_path = Path(target)
    directory = file_path.parent
    tmp_path: Path | None = None
    try:
        if not directory.is_dir():
            raise FileNotFoundError("目标目录不存在")
        expected = len(data)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{file_path.name}.", suffix=".tmp", dir=str(directory)
        )
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(bytes(data))
            handle.flush()
            os.fsync(handle.fileno())
        written = tmp_path.stat().st_size
        if written != expected:
            raise OSError("临时文件字节数不符")
        os.replace(str(tmp_path), str(file_path))
        tmp_path = None  # commit point passed
        try:
            final_size = file_path.stat().st_size
            if final_size != expected:
                raise OSError("替换后字节数不符")
        except OSError:
            return {
                "status": "unknown",
                "code": "SAVE_RESULT_UNKNOWN",
                "message": "替换已执行但结果无法确认：文件可能已写入，请核对保存位置后再决定下一步",
            }
        return {"status": "saved", "bytes": expected}
    except OSError as exc:
        code, message = _classify_write_failure(exc, file_path)
        return {"status": "failed", "code": code, "message": message}
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


def validate_docx_file(path: str | Path) -> str | None:
    """Structural DOCX check on a file without loading it all into memory."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            for part in _DOCX_REQUIRED_PARTS:
                if part not in names:
                    return f"DOCX 缺少必要部件：{part}"
            for part in _DOCX_REQUIRED_PARTS:
                problem = _validate_docx_part(part, archive.read(part))
                if problem is not None:
                    return problem
    except zipfile.BadZipFile:
        return "DOCX 数据不是有效的 ZIP 容器"
    except (OSError, RuntimeError, ValueError, NotImplementedError):
        return "DOCX 数据无法读取"
    return None


def write_stream_atomic(
    target: str,
    source: str,
    *,
    expected_hash: str,
    expected_size: int,
    max_bytes: int = MAX_OBSERVATION_EXPORT_BYTES,
) -> dict:
    """Stream a verified source file into a sibling temp + atomic replace.

    The source is the host-downloaded observation export.  Both the copied
    temp and the final target are size/hash checked; only a real successful
    replace + verification reports ``saved``.  Failures stay desensitized and
    never include paths or temporary names.
    """
    suffix_ok, reason = validate_docx_target(target)
    if not suffix_ok:
        return {"status": "failed", "code": "INVALID_TARGET", "message": reason}
    if (
        not isinstance(expected_size, int)
        or expected_size <= 0
        or expected_size > max_bytes
        or not isinstance(expected_hash, str)
        or len(expected_hash) != 64
    ):
        return {
            "status": "failed",
            "code": "EXPORT_DOWNLOAD_INVALID",
            "message": "导出文件大小或摘要不合法",
        }
    file_path = Path(target)
    directory = file_path.parent
    tmp_path: Path | None = None
    try:
        if not directory.is_dir():
            raise FileNotFoundError("目标目录不存在")
        if not Path(source).is_file():
            raise FileNotFoundError("导出临时文件不存在")
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{file_path.name}.", suffix=".tmp", dir=str(directory)
        )
        tmp_path = Path(tmp_name)
        hasher = hashlib.sha256()
        total = 0
        with open(source, "rb") as src, os.fdopen(fd, "wb") as handle:
            while True:
                chunk = src.read(OBSERVATION_EXPORT_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > expected_size:
                    raise OSError("导出流超过声明大小")
                hasher.update(chunk)
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        if total != expected_size or hasher.hexdigest() != expected_hash:
            raise OSError("导出流大小或摘要不一致")
        written = tmp_path.stat().st_size
        if written != expected_size:
            raise OSError("临时文件字节数不符")
        os.replace(str(tmp_path), str(file_path))
        tmp_path = None  # commit point passed
        try:
            final_hash = hashlib.sha256()
            final_size = 0
            with open(file_path, "rb") as handle:
                while True:
                    chunk = handle.read(OBSERVATION_EXPORT_CHUNK)
                    if not chunk:
                        break
                    final_size += len(chunk)
                    final_hash.update(chunk)
            if final_size != expected_size or final_hash.hexdigest() != expected_hash:
                raise OSError("替换后大小或摘要不一致")
        except OSError:
            return {
                "status": "unknown",
                "code": "SAVE_RESULT_UNKNOWN",
                "message": "替换已执行但结果无法确认：文件可能已写入，请核对保存位置后再决定下一步",
            }
        return {"status": "saved", "bytes": expected_size}
    except OSError as exc:
        code, message = _classify_write_failure(exc, file_path)
        return {"status": "failed", "code": code, "message": message}
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


_WEEKLY_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL", *[f"COM{i}" for i in range(1, 10)],
     *[f"LPT{i}" for i in range(1, 10)]}
)
_WEEKLY_CONTROL = {chr(i) for i in range(32)} | {"\x7f"}
_WEEKLY_INVALID = set('<>:"/\\|?*')
_WEEKLY_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_WEEKLY_EXPIRY = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{6})?Z$")


def _weekly_filename(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("filename")
    name = value
    if (
        not name or name != name.strip() or len(name) > 200 or name in (".", "..")
        or any(char in _WEEKLY_CONTROL or char in _WEEKLY_INVALID for char in name)
        or name.endswith(" ") or name.endswith(".")
        or ntpath.isreserved(name)
        or not name.lower().endswith(".docx")
    ):
        raise ValueError("filename")
    return name


def _weekly_export_id(value: object) -> str:
    if not isinstance(value, str) or not _WEEKLY_ID.fullmatch(value):
        raise ValueError("export_id")
    return value


def _weekly_expiry(value: object) -> datetime:
    if not isinstance(value, str) or _WEEKLY_EXPIRY.fullmatch(value) is None:
        raise ValueError("expiry")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise ValueError("expiry") from None
    if parsed.tzinfo is None:
        raise ValueError("expiry")
    utc = parsed.astimezone(timezone.utc)
    expected = utc.strftime("%Y-%m-%dT%H:%M:%S")
    if utc.microsecond:
        expected += f".{utc.microsecond:06d}"
    expected += "Z"
    if value != expected:
        raise ValueError("expiry")
    return utc


def _validate_weekly_docx_reader(reader) -> str | None:
    try:
        reader.seek(0)
        with zipfile.ZipFile(reader) as archive:
            names = set(archive.namelist())
            for part in _DOCX_REQUIRED_PARTS:
                if part not in names:
                    return "下载的 Word 文件缺少必要部件"
            for part in _DOCX_REQUIRED_PARTS:
                problem = _validate_docx_part(part, archive.read(part))
                if problem is not None:
                    return problem
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError, NotImplementedError):
        return "下载的 Word 文件结构无效"
    return None
def _write_weekly_atomic(
    target: str, reader, *, expected_hash: str, expected_size: int
) -> dict:
    if (
        not isinstance(expected_size, int)
        or expected_size <= 0
        or expected_size > WEEKLY_EXPORT_MAX_BYTES
        or not isinstance(expected_hash, str)
        or len(expected_hash) != 64
    ):
        return {"status": "failed", "code": "EXPORT_DOWNLOAD_INVALID",
                "message": "导出文件大小或摘要不合法"}
    suffix_ok, reason = validate_docx_target(target)
    if not suffix_ok:
        return {"status": "failed", "code": "INVALID_TARGET", "message": reason}
    file_path = Path(target)
    tmp_path = None
    try:
        directory = file_path.parent
        if not directory.is_dir():
            raise FileNotFoundError("目标目录不存在")
        reader.seek(0)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{file_path.name}.", suffix=".tmp", dir=str(directory)
        )
        tmp_path = Path(tmp_name)
        digest = hashlib.sha256()
        total = 0
        with os.fdopen(fd, "wb") as handle:
            while True:
                chunk = reader.read(OBSERVATION_EXPORT_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > expected_size:
                    raise OSError("周导出流超过声明大小")
                digest.update(chunk)
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        if total != expected_size or digest.hexdigest() != expected_hash:
            raise OSError("周导出流大小或摘要不一致")
        if tmp_path.stat().st_size != expected_size:
            raise OSError("临时文件字节数不符")
        os.replace(str(tmp_path), str(file_path))
        tmp_path = None
        try:
            final_hash = hashlib.sha256()
            final_size = 0
            with open(file_path, "rb") as handle:
                while True:
                    chunk = handle.read(OBSERVATION_EXPORT_CHUNK)
                    if not chunk:
                        break
                    final_size += len(chunk)
                    final_hash.update(chunk)
            if final_size != expected_size or final_hash.hexdigest() != expected_hash:
                raise OSError("替换后大小或摘要不一致")
        except OSError:
            return {"status": "unknown", "code": "SAVE_RESULT_UNKNOWN",
                    "message": "替换已执行但结果无法确认：文件可能已写入，请核对保存位置后再决定下一步"}
        return {"status": "saved", "bytes": expected_size}
    except OSError as exc:
        code, message = _classify_write_failure(exc, file_path)
        return {"status": "failed", "code": code, "message": message}
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass

class D1HostApi:
    """Object exposed to the window as ``window.pywebview.api``."""

    def __init__(
        self,
        *,
        launch_token: str,
        window_getter=None,
        verify_save_dir: Path | None = None,
        update_manager=None,
        install_coordinator=None,
        ready_receipt=None,
        service_port: int | None = None,
        maintenance_host=None,
        document_generation: int = 1,
        maintenance_notice: str | None = None,
        weekly_export_manager=None,
        listening_export_manager=None,
        release_profile: str = release_profiles.FULL,
        ui_state_path: str | Path | None = None,
    ):
        self._launch_token = launch_token
        self._ui_state_path = Path(ui_state_path) if ui_state_path else None
        self._release_profile = release_profiles.normalize_profile(release_profile)
        self._window_getter = window_getter or self._default_window
        self._verify_save_dir = verify_save_dir or d1_paths.verify_save_dir()
        self._update_manager = update_manager
        self._install_coordinator = install_coordinator
        self._ready_receipt = ready_receipt
        self._service_port = service_port
        self._save_lock = threading.Lock()
        # One native save (dialog + write) at a time across *all* operation
        # ids; the in-flight count lets the close path refuse to destroy the
        # window while any save is still running.
        self._save_mutex = threading.Lock()
        self._save_inflight = 0
        self._save_records: dict[str, dict] = {}
        self._observation_save_records: dict[str, dict] = {}
        self._listening_save_records: dict[str, dict] = {}
        self._page_ready = False
        self._page_busy = False
        self._page_busy_seq = 0
        self._page_ticket: str | None = None
        self._page_ticket_bound = False
        self._page_ticket_mode = False
        self._page_lock = threading.RLock()
        self._ui_state_lock = threading.RLock()
        self._wd4_lock = threading.RLock()
        self._wd4_page_epoch = 0
        self._wd4_unsaved_seq = 0
        self._wd4_unsaved_value = False
        self._wd4_bindings: dict[str, dict] = {}
        self._close_coordinator: CloseCoordinator | None = None
        self._maintenance_host = maintenance_host
        self._weekly_export_manager = weekly_export_manager
        self._listening_export_manager = listening_export_manager
        self._weekly_export_launch_id = (
            str(getattr(weekly_export_manager, "launch_id", "") or "")
            if weekly_export_manager is not None
            else ""
        )
        self._weekly_export_session_scope = (
            str(getattr(weekly_export_manager, "session_scope", "") or "")
            if weekly_export_manager is not None
            else ""
        )
        self._weekly_save_records: dict[str, dict] = {}
        self._retired = False
        # This instance belongs to exactly one document generation.  The page
        # receives the number in bootstrap and a new window always gets a new
        # host instance, so an old page/native callback cannot write the new
        # database even when both windows briefly coexist.
        self._document_generation = int(document_generation)
        # Display-only restore completion/protection text for the new page.
        # Never a path capability, command, URL or credential.
        self._maintenance_notice = str(maintenance_notice or "").strip() or None
        self._business_ready = threading.Event()
        self._retire_destroy = False
        # Set when the restore core has confirmed the old transport dead and
        # is about to switch live files.  New native writes must not start or
        # commit after this point.
        self._native_io_blocked = False

    # -- window / document identity ---------------------------------------
    def _bind_window(self, window) -> None:
        """Bind this host instance to exactly one pywebview window.

        Never fall back to ``webview.windows[0]``: after a restore the old
        host and the new host may coexist while the old window is closing.
        """
        self._window_getter = lambda: window

    def _bind_maintenance(self, maintenance_host) -> None:
        self._maintenance_host = maintenance_host

    def _set_install_business_ready(self, ready: bool) -> None:
        coordinator = self._install_coordinator
        setter = getattr(coordinator, "set_page_business_ready", None)
        if not callable(setter):
            return
        try:
            setter(ready is True)
        except Exception:  # noqa: BLE001 - readiness notification is best effort
            return

    def _retire(self) -> None:
        """Retire this host instance before a new engine/page is exposed."""
        with self._page_lock:
            self._retired = True
            self._page_ready = False
            self._set_install_business_ready(False)
            with self._wd4_lock:
                self._wd4_bindings.clear()
        host = self._maintenance_host
        if host is not None:
            try:
                host.retire()
            except Exception:
                pass

    def _sync_host_page_binding(self, ticket, generation) -> None:
        host = self._maintenance_host
        setter = getattr(host, "set_workbench_page_binding", None)
        if callable(setter) and isinstance(ticket, str) and ticket:
            try:
                setter(ticket, generation)
            except Exception:  # noqa: BLE001 - optional host seam
                pass

    # -- document generation / retire path --------------------------------
    def _block_native_io(self) -> None:
        self._native_io_blocked = True

    def _native_io_refusal(self) -> dict | None:
        if self._retired or self._native_io_blocked:
            return {
                "status": "failed",
                "code": "HOST_SWITCHING",
                "message": "正在切换档案，已拒绝新的文件保存",
            }
        return None

    def _request_retire_destroy(self) -> None:
        """Allow exactly one destroy from the host's own restore retire path.

        The normal close handshake stays untouched: the synchronous closing
        callback consumes this flag before the coordinator can start a
        close-and-exit request (which would freeze AI or close the new
        window).
        """
        self._retire_destroy = True

    def _consume_retire_destroy(self) -> bool:
        if self._retire_destroy:
            self._retire_destroy = False
            return True
        return False

    def page_business_ready(self, payload: object = None) -> dict:
        """Resolve the reopen waiter only after the page loaded real business.

        ``page_ready`` runs before ``reloadContext``; treating it as business
        readiness would let the host destroy the old window before the new
        page can read the restored profile.  This method is bound to the same
        page ticket as ``page_ready``.
        """
        if self._retired:
            return {"accepted": False, "document_generation": self._document_generation}
        ticket = None
        if isinstance(payload, dict):
            raw_ticket = payload.get("page_ticket")
            if isinstance(raw_ticket, str) and raw_ticket:
                ticket = raw_ticket
        with self._page_lock:
            if not self._page_ready or not self._page_ticket_bound:
                return {
                    "accepted": False,
                    "document_generation": self._document_generation,
                }
            if ticket is None or ticket != self._page_ticket:
                return {
                    "accepted": False,
                    "document_generation": self._document_generation,
                }
            self._business_ready.set()
            # Ticket verification and readiness publication are one atomic
            # step under _page_lock; the coordinator never takes this lock.
            self._set_install_business_ready(True)
            return {
                "accepted": True,
                "document_generation": self._document_generation,
            }

    def _wait_business_ready(self, timeout: float) -> bool:
        return bool(self._business_ready.wait(max(0.0, float(timeout))))

    def _maintenance_guard(self) -> dict | None:
        if self._retired:
            return {"error": {"code": "HOST_RETIRED", "message": "宿主已退休，请重新打开应用"}}
        if self._native_io_blocked:
            return {"error": {"code": "HOST_SWITCHING", "message": "正在切换档案，已拒绝新的维护操作"}}
        if not self._page_ready:
            return {"error": {"code": "BRIDGE_NOT_READY", "message": "页面尚未完成桥接握手"}}
        return None

    def _maintenance_error(self, exc: BaseException) -> dict:
        code = str(getattr(exc, "code", "MAINTENANCE_FAILED"))
        message = str(getattr(exc, "message", "") or "维护操作失败")
        return {"error": {"code": code, "message": message}}

    # -- window plumbing ---------------------------------------------------
    @staticmethod
    def _default_window():
        # Never guess ``webview.windows[0]``: after a restore the old host and
        # the new host coexist while the old window is closing, and a guessed
        # window would deliver old callbacks to the new page.  Production
        # windows call ``_bind_window`` immediately after creation.
        return None

    def _window(self):
        window = self._window_getter()
        if window is None:
            raise RuntimeError("no active window")
        return window

    # -- maintenance (backup / restore) ----------------------------------
    def get_startup_maintenance_state(self) -> dict:
        if self._retired:
            return {"state": "ready"}
        host = self._maintenance_host
        if host is None:
            return {"state": "ready"}
        try:
            return dict(host.startup_state())
        except Exception:
            return {
                "state": "recovery_required",
                "detail": "无法确认上次恢复状态，请重启应用",
            }

    def choose_backup_target(self) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {"error": {"code": "HOST_CORE_UNAVAILABLE", "message": "维护服务尚未就绪"}}
        try:
            chosen = self._window().create_file_dialog(
                _SAVE_DIALOG,
                save_filename="kindergarten-backup.kgmbackup",
                file_types=("备份文件 (*.kgmbackup)",),
            )
        except Exception:
            return {"error": {"code": "DIALOG_FAILED", "message": "无法打开保存位置，请重试"}}
        if self._retired or not self._page_ready:
            return {"error": {"code": "HOST_RETIRED", "message": "宿主已退休，请重新打开应用"}}
        if not chosen:
            return {"ok": False, "canceled": True}
        path = Path(chosen[0] if isinstance(chosen, (list, tuple)) else chosen)
        target = host.register_target(path, path.name)
        return {"ok": True, "target": target}

    def choose_restore_source(self) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {"error": {"code": "HOST_CORE_UNAVAILABLE", "message": "维护服务尚未就绪"}}
        try:
            chosen = self._window().create_file_dialog(
                _OPEN_DIALOG,
                allow_multiple=False,
                file_types=("备份文件 (*.kgmbackup)", "所有文件 (*.*)"),
            )
        except Exception:
            return {"error": {"code": "DIALOG_FAILED", "message": "无法打开备份文件，请重试"}}
        if self._retired or not self._page_ready:
            return {"error": {"code": "HOST_RETIRED", "message": "宿主已退休，请重新打开应用"}}
        if not chosen:
            return {"ok": False, "canceled": True}
        path = Path(chosen[0] if isinstance(chosen, (list, tuple)) else chosen)
        encrypted = True
        try:
            encrypted = _selection_is_encrypted(path)
        except Exception:  # noqa: BLE001 - an unreadable file stays "encrypted"
            encrypted = True
        selection = host.register_selection(path, path.name, encrypted)
        return {"ok": True, "selection": selection}

    def start_backup(self, payload: object = None) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {"error": {"code": "HOST_CORE_UNAVAILABLE", "message": "维护服务尚未就绪"}}
        body = payload if isinstance(payload, dict) else {}
        try:
            return host.start_backup(
                request_id=str(body.get("request_id") or ""),
                target_id=str(body.get("target_id") or ""),
                password=body.get("password"),
                explicit_plaintext=body.get("explicit_plaintext") is True,
                backup_mode=str(body.get("backup_mode") or "full"),
                include_ai_config=body.get("include_ai_config") is True,
            )
        except Exception as exc:
            return self._maintenance_error(exc)

    def start_restore_verify(self, payload: object = None) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {"error": {"code": "HOST_CORE_UNAVAILABLE", "message": "维护服务尚未就绪"}}
        body = payload if isinstance(payload, dict) else {}
        try:
            return host.start_restore_verify(
                request_id=str(body.get("request_id") or ""),
                selection_id=str(body.get("selection_id") or ""),
                password=body.get("password"),
            )
        except Exception as exc:
            return self._maintenance_error(exc)

    def confirm_restore(self, payload: object = None) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {"error": {"code": "HOST_CORE_UNAVAILABLE", "message": "维护服务尚未就绪"}}
        body = payload if isinstance(payload, dict) else {}
        try:
            return host.confirm_restore(
                request_id=str(body.get("request_id") or ""),
                operation_id=str(body.get("operation_id") or ""),
                generation=int(body.get("generation") or 0),
                confirmation_token=str(body.get("confirmation_token") or ""),
            )
        except Exception as exc:
            return self._maintenance_error(exc)

    def query_maintenance(self, payload: object = None) -> dict:
        host = self._maintenance_host
        if host is None:
            return {"state": "unavailable"}
        try:
            return host.query(payload if isinstance(payload, dict) else {})
        except Exception:
            return {"state": "unavailable"}

    def get_backup_continuity_status(self) -> dict:
        """Minimal display-safe continuity state for the future WD4/WD5 UI."""
        if self._retired:
            return {
                "available": False,
                "state": "unavailable",
                "local_change_seq": None,
                "covered_change_seq": None,
                "has_unuploaded_changes": None,
                "confirmed_upload_at": None,
                "adopted_at": None,
                "upload_unknown": False,
                "uploading": False,
                "restore_pending": False,
                "config_pending": False,
                "last_local_backup_at": None,
                "last_plan_success_at": None,
                "last_failure": None,
                "reasons": ["HOST_RETIRED"],
            }
        host = self._maintenance_host
        if host is None:
            return {
                "available": False,
                "state": "unavailable",
                "local_change_seq": None,
                "covered_change_seq": None,
                "has_unuploaded_changes": None,
                "confirmed_upload_at": None,
                "adopted_at": None,
                "upload_unknown": False,
                "uploading": False,
                "restore_pending": False,
                "config_pending": False,
                "last_local_backup_at": None,
                "last_plan_success_at": None,
                "last_failure": None,
                "reasons": ["HOST_CORE_UNAVAILABLE"],
            }
        try:
            return dict(host.continuity_status())
        except Exception:  # noqa: BLE001 - status stays a safe value
            return {
                "available": False,
                "state": "unknown",
                "local_change_seq": None,
                "covered_change_seq": None,
                "has_unuploaded_changes": None,
                "confirmed_upload_at": None,
                "adopted_at": None,
                "upload_unknown": True,
                "uploading": False,
                "restore_pending": False,
                "config_pending": False,
                "last_local_backup_at": None,
                "last_plan_success_at": None,
                "last_failure": None,
                "reasons": ["CONTINUITY_STATUS_UNAVAILABLE"],
            }

    def get_continuity_status(self) -> dict:
        return self.get_backup_continuity_status()

    # -- WD4 workbench bridge (sanitized view + closed-value actions) -----
    @staticmethod
    def _workbench_error(code: object, *, include_ok: bool = True) -> dict:
        text_code = str(code or "")
        if text_code not in WORKBENCH_ERROR_MESSAGES:
            text_code = "WORKBENCH_ACTION_FAILED"
        error = {
            "code": text_code,
            "message": WORKBENCH_ERROR_MESSAGES[text_code],
        }
        return {"ok": False, "error": error} if include_ok else {"error": error}

    def _workbench_host_error(
        self, exc: BaseException, *, include_ok: bool = True
    ) -> dict:
        code = str(getattr(exc, "code", "") or "")
        if code not in WORKBENCH_ERROR_MESSAGES:
            code = "WORKBENCH_ACTION_FAILED"
        return self._workbench_error(code, include_ok=include_ok)

    def _workbench_page_snapshot(self) -> dict:
        with self._page_lock:
            return {
                "ready": bool(self._page_ready),
                "bound": bool(self._page_ticket_bound),
                "ticket": self._page_ticket,
                "generation": self._document_generation,
            }

    def _workbench_closing(self) -> bool:
        coordinator = getattr(self, "_close_coordinator", None)
        if coordinator is None:
            return False
        if getattr(coordinator, "_state", None) in ("pending", "closing"):
            return True
        try:
            final = getattr(coordinator, "is_final_closing", None)
            if callable(final) and final() is True:
                return True
        except Exception:
            return True
        return False

    def _workbench_status_guard(self):
        if self._retired:
            return "HOST_RETIRED", None, None
        if self._native_io_blocked:
            return "HOST_SWITCHING", None, None
        if self._workbench_closing():
            return "HOST_CLOSING", None, None
        page = self._workbench_page_snapshot()
        if not page["ready"]:
            return "BRIDGE_NOT_READY", None, None
        host = self._maintenance_host
        if host is None:
            return "HOST_CORE_UNAVAILABLE", None, None
        if getattr(host, "_retired", False):
            return "HOST_RETIRED", None, None
        return None, host, page

    def _workbench_action_guard(self):
        code, host, page = self._workbench_status_guard()
        if code is not None:
            return code, None, None
        if not page["bound"] or not isinstance(page["ticket"], str) or not page["ticket"]:
            return "BRIDGE_NOT_READY", None, None
        if getattr(host, "_recovery_required", False):
            return "MAINTENANCE_ACTIVE", None, None
        startup = getattr(host, "startup_state", None)
        if callable(startup):
            try:
                state = startup()
            except Exception:
                return "MAINTENANCE_UNAVAILABLE", None, None
            if not isinstance(state, dict) or state.get("state") != "ready":
                return "MAINTENANCE_ACTIVE", None, None
        return None, host, page

    def _workbench_unavailable_view(
        self, code: object, *, clear_bindings: bool = True
    ) -> dict:
        text_code = str(code or "")
        if text_code not in WORKBENCH_ERROR_MESSAGES:
            text_code = "WORKBENCH_STATUS_UNAVAILABLE"
        if clear_bindings:
            with self._wd4_lock:
                self._wd4_bindings.clear()
        view: dict = {}
        try:
            import continuity_view

            host = self._maintenance_host
            raw = {
                "available": False,
                "configured": False,
                "recovery_required": bool(
                    getattr(host, "_recovery_required", False)
                ),
                "scope_identity": None,
                "target": None,
                "config_generation": None,
                "archive_profile_id": None,
                "ledger_status": {
                    "available": False,
                    "state": "unavailable",
                    "reasons": [text_code],
                },
                "snapshot": {},
                "check": None,
                "active_operation_ids": [],
                "unsaved_input": False,
            }
            projected = continuity_view.build_backup_workbench_status(raw)
            view = {
                key: copy.deepcopy(projected.get(key))
                for key in WORKBENCH_VIEW_KEYS
                if key in projected
            }
        except Exception:
            view = {
                "available": False,
                "configured": False,
                "main_status": "unavailable",
                "main_text": "暂时无法读取备份状态",
                "main_detail": "",
                "parallel": [],
            }
        view["error"] = {
            "code": text_code,
            "message": WORKBENCH_ERROR_MESSAGES.get(
                text_code,
                WORKBENCH_ERROR_MESSAGES["WORKBENCH_STATUS_UNAVAILABLE"],
            ),
        }
        view["actions"] = {
            "manual_check": {"available": False},
            "target_consent": {"available": False, "binding": None},
            "empty_target_root": {"available": False, "binding": None},
            "verify_remote": {"available": False, "binding": None},
            "continue_work": {"available": False, "binding": None},
        }
        return view

    def _workbench_fetch_status(self, host):
        method = getattr(host, "backup_workbench_status_with_context", None)
        if callable(method):
            result = method()
            if not isinstance(result, dict):
                return None, None
            view = result.get("view")
            context = result.get("binding")
            if not isinstance(view, dict) or not isinstance(context, dict):
                return None, None
            picked = {
                key: copy.deepcopy(view.get(key))
                for key in WORKBENCH_VIEW_KEYS
                if key in view
            }
            return picked, context
        legacy = getattr(host, "backup_workbench_status", None)
        if callable(legacy):
            view = legacy()
            if isinstance(view, dict):
                picked = {
                    key: copy.deepcopy(view.get(key))
                    for key in WORKBENCH_VIEW_KEYS
                    if key in view
                }
                return picked, {}
        return None, None

    def _workbench_issue_actions(
        self, view: dict, context: dict, page: dict
    ) -> dict | None:
        actions = {
            "manual_check": {"available": False},
            "target_consent": {"available": False, "binding": None},
            "empty_target_root": {"available": False, "binding": None},
            "verify_remote": {"available": False, "binding": None},
            "continue_work": {"available": False, "binding": None},
        }
        base_ok = bool(
            view.get("available") is True
            and view.get("configured") is True
            and view.get("main_status")
            not in {
                "maintenance_blocked",
                "config_pending",
                "ledger_corrupt",
                "ledger_unavailable",
                "unavailable",
            }
            and view.get("recovery_required") is not True
            and view.get("restore_pending") is not True
            and view.get("config_pending") is not True
            and isinstance(context.get("target"), str)
            and bool(context.get("target"))
            and isinstance(context.get("config_generation"), str)
            and bool(context.get("config_generation"))
            and isinstance(context.get("host_instance_id"), str)
            and bool(context.get("host_instance_id"))
            and isinstance(context.get("scope_identity"), str)
            and bool(context.get("scope_identity"))
            and type(context.get("archive_change_seq")) is int
        )
        with self._page_lock:
            current_page = {
                "ready": bool(self._page_ready),
                "bound": bool(self._page_ticket_bound),
                "ticket": self._page_ticket,
                "generation": self._document_generation,
            }
            if current_page != page:
                return None
            with self._wd4_lock:
                self._wd4_bindings.clear()
                if not base_ok:
                    return actions
                actions["manual_check"] = {"available": True}
                if not (
                    page.get("ready") is True
                    and page.get("bound") is True
                    and isinstance(page.get("ticket"), str)
                    and page.get("ticket")
                ):
                    return actions
                now = time.monotonic()

                def issue(kind: str) -> str:
                    token = secrets.token_urlsafe(24)
                    self._wd4_bindings[token] = {
                        "action": kind,
                        "issued_at": now,
                        "page_ticket": page.get("ticket"),
                        "document_generation": page.get("generation"),
                        "host_instance_id": context.get("host_instance_id"),
                        "config_epoch": context.get("config_epoch"),
                        "target": context.get("target"),
                        "config_generation": context.get(
                            "config_generation"
                        ),
                        "scope_identity": context.get("scope_identity"),
                        "archive_profile_id": context.get(
                            "archive_profile_id"
                        ),
                        "archive_change_seq": context.get(
                            "archive_change_seq"
                        ),
                        "check_id": context.get("check_id"),
                        "device_id": context.get("device_id"),
                        "ledger_generation": context.get(
                            "ledger_generation"
                        ),
                        "check_set_digest": context.get(
                            "check_set_digest"
                        ),
                        "candidate_snapshot_id": context.get(
                            "candidate_snapshot_id"
                        ),
                        "candidate_version_name": context.get(
                            "candidate_version_name"
                        ),
                        "candidate_package_sha256": context.get(
                            "candidate_package_sha256"
                        ),
                        "candidate_package_size": context.get(
                            "candidate_package_size"
                        ),
                        "view_revision": view.get("view_revision"),
                        "scope_code": view.get("scope_code"),
                    }
                    return token

                if view.get("consented") is not True:
                    actions["target_consent"] = {
                        "available": True,
                        "binding": issue("target_consent"),
                    }
                if (
                    view.get("consented") is True
                    and view.get("empty_root_confirmed") is not True
                    and context.get("empty_root_check_ready") is True
                    and isinstance(view.get("check_id"), str)
                    and bool(view.get("check_id"))
                    and context.get("check_id") == view.get("check_id")
                ):
                    actions["empty_target_root"] = {
                        "available": True,
                        "binding": issue("empty_target_root"),
                    }
                digest = context.get("check_set_digest")
                if (
                    view.get("main_status") == "external_clue"
                    and isinstance(view.get("check_id"), str)
                    and bool(view.get("check_id"))
                    and context.get("check_id") == view.get("check_id")
                    and isinstance(digest, str)
                    and bool(digest)
                    and isinstance(context.get("device_id"), str)
                    and bool(context.get("device_id"))
                    and isinstance(
                        context.get("ledger_generation"), str
                    )
                    and bool(context.get("ledger_generation"))
                ):
                    actions["verify_remote"] = {
                        "available": True,
                        "binding": issue("verify_remote"),
                    }
                candidate_size = context.get("candidate_package_size")
                if (
                    view.get("main_status") == "remote_successor"
                    and view.get("has_unsaved_input") is not True
                    and view.get("upload_unknown") is not True
                    and view.get("uploading") is not True
                    and isinstance(view.get("check_id"), str)
                    and bool(view.get("check_id"))
                    and context.get("check_id") == view.get("check_id")
                    and isinstance(digest, str)
                    and bool(digest)
                    and isinstance(context.get("device_id"), str)
                    and bool(context.get("device_id"))
                    and isinstance(
                        context.get("ledger_generation"), str
                    )
                    and bool(context.get("ledger_generation"))
                    and isinstance(
                        context.get("candidate_snapshot_id"), str
                    )
                    and bool(context.get("candidate_snapshot_id"))
                    and isinstance(
                        context.get("candidate_version_name"), str
                    )
                    and bool(context.get("candidate_version_name"))
                    and isinstance(
                        context.get("candidate_package_sha256"), str
                    )
                    and len(context.get("candidate_package_sha256"))
                    == 64
                    and type(candidate_size) is int
                    and candidate_size > 0
                ):
                    actions["continue_work"] = {
                        "available": True,
                        "binding": issue("continue_work"),
                    }
                return actions

    def get_backup_workbench_status(self) -> dict:
        """Read-only same-generation sanitized view plus bounded action offers."""
        code, host, page = self._workbench_status_guard()
        if code is not None:
            return self._workbench_unavailable_view(code)
        try:
            view, context = self._workbench_fetch_status(host)
        except Exception:
            view, context = None, None
        if view is None or context is None:
            return self._workbench_unavailable_view(
                "WORKBENCH_STATUS_UNAVAILABLE"
            )
        try:
            actions = self._workbench_issue_actions(view, context, page)
        except Exception:
            return self._workbench_unavailable_view(
                "WORKBENCH_STATUS_UNAVAILABLE"
            )
        if actions is None or self._workbench_page_snapshot() != page:
            return self._workbench_unavailable_view(
                "INVALID_PAGE_BINDING", clear_bindings=False
            )
        view["actions"] = actions
        return view

    def _consume_workbench_binding(
        self, token: object, expected_action: str
    ) -> dict | None:
        if not isinstance(token, str) or not token:
            return None
        with self._wd4_lock:
            record = self._wd4_bindings.pop(token, None)
        if not isinstance(record, dict):
            return None
        if record.get("action") != expected_action:
            return None
        try:
            issued_at = float(record.get("issued_at"))
        except (TypeError, ValueError):
            return None
        if time.monotonic() - issued_at > WORKBENCH_BINDING_TTL_SECONDS:
            return None
        return record

    def _workbench_binding_matches(
        self,
        record: dict,
        action: str,
        page: dict,
        view: dict,
        context: dict,
    ) -> bool:
        if (
            page.get("ready") is not True
            or page.get("bound") is not True
            or not isinstance(page.get("ticket"), str)
            or page.get("ticket") != record.get("page_ticket")
            or page.get("generation") != record.get("document_generation")
        ):
            return False
        for key in (
            "host_instance_id",
            "config_epoch",
            "target",
            "config_generation",
            "scope_identity",
            "archive_profile_id",
            "archive_change_seq",
            "check_id",
            "device_id",
            "ledger_generation",
        ):
            if record.get(key) != context.get(key):
                return False
        if (
            not isinstance(record.get("target"), str)
            or not record.get("target")
            or not isinstance(record.get("config_generation"), str)
            or not record.get("config_generation")
            or type(record.get("archive_change_seq")) is not int
            or record.get("view_revision") != view.get("view_revision")
            or record.get("scope_code") != view.get("scope_code")
        ):
            return False
        if (
            view.get("available") is not True
            or view.get("configured") is not True
            or view.get("recovery_required") is True
            or view.get("restore_pending") is True
            or view.get("config_pending") is True
            or view.get("main_status")
            in {
                "maintenance_blocked",
                "config_pending",
                "ledger_corrupt",
                "ledger_unavailable",
                "unavailable",
            }
        ):
            return False
        if action == "target_consent":
            return view.get("consented") is not True
        if action == "empty_target_root":
            return bool(
                view.get("consented") is True
                and view.get("empty_root_confirmed") is not True
                and context.get("empty_root_check_ready") is True
                and isinstance(context.get("check_id"), str)
                and bool(context.get("check_id"))
                and context.get("check_id") == view.get("check_id")
                and record.get("check_id") == context.get("check_id")
            )
        digest = context.get("check_set_digest")
        if action == "verify_remote":
            return bool(
                view.get("main_status") == "external_clue"
                and isinstance(context.get("check_id"), str)
                and bool(context.get("check_id"))
                and context.get("check_id") == view.get("check_id")
                and isinstance(digest, str)
                and bool(digest)
                and record.get("check_set_digest") == digest
                and isinstance(record.get("device_id"), str)
                and bool(record.get("device_id"))
                and isinstance(record.get("ledger_generation"), str)
                and bool(record.get("ledger_generation"))
            )
        if action == "continue_work":
            candidate_size = context.get("candidate_package_size")
            return bool(
                view.get("main_status") == "remote_successor"
                and view.get("has_unsaved_input") is False
                and view.get("upload_unknown") is not True
                and view.get("uploading") is not True
                and isinstance(context.get("check_id"), str)
                and bool(context.get("check_id"))
                and context.get("check_id") == view.get("check_id")
                and isinstance(digest, str)
                and bool(digest)
                and record.get("check_set_digest") == digest
                and isinstance(record.get("device_id"), str)
                and bool(record.get("device_id"))
                and isinstance(record.get("ledger_generation"), str)
                and bool(record.get("ledger_generation"))
                and isinstance(context.get("candidate_snapshot_id"), str)
                and bool(context.get("candidate_snapshot_id"))
                and record.get("candidate_snapshot_id")
                == context.get("candidate_snapshot_id")
                and isinstance(context.get("candidate_version_name"), str)
                and bool(context.get("candidate_version_name"))
                and record.get("candidate_version_name")
                == context.get("candidate_version_name")
                and isinstance(
                    context.get("candidate_package_sha256"), str
                )
                and len(context.get("candidate_package_sha256")) == 64
                and record.get("candidate_package_sha256")
                == context.get("candidate_package_sha256")
                and type(candidate_size) is int
                and candidate_size > 0
                and record.get("candidate_package_size") == candidate_size
            )
        return False

    def set_backup_workbench_unsaved_input(self, payload: object = None) -> dict:
        """Strict-boolean, per-page sequenced unsaved indicator sync."""
        code, host, page = self._workbench_action_guard()
        if code is not None:
            return self._workbench_error(code)
        if not isinstance(payload, dict):
            return self._workbench_error("INVALID_PAYLOAD")
        allowed = {"seq", "unsaved_input", "page_ticket"}
        if set(payload.keys()) - allowed or "seq" not in payload or "unsaved_input" not in payload:
            return self._workbench_error("INVALID_PAYLOAD")
        seq = payload.get("seq")
        unsaved = payload.get("unsaved_input")
        if (
            type(seq) is not int
            or seq <= 0
            or type(unsaved) is not bool
        ):
            return self._workbench_error("INVALID_PAYLOAD")
        ticket = payload.get("page_ticket")
        if (
            "page_ticket" not in payload
            or not isinstance(ticket, str)
            or not ticket
            or page.get("ready") is not True
            or page.get("bound") is not True
            or ticket != page.get("ticket")
        ):
            return self._workbench_error("INVALID_PAGE_BINDING")
        # Validate the current ticket/sequence and apply the host update under
        # page->wd4 lock order so a concurrent bootstrap cannot cross it.
        with self._page_lock:
            if (
                not self._page_ready
                or not self._page_ticket_bound
                or self._page_ticket != ticket
                or self._document_generation != page.get("generation")
            ):
                return self._workbench_error("INVALID_PAGE_BINDING")
            with self._wd4_lock:
                if seq <= self._wd4_unsaved_seq:
                    return {
                        "ok": False,
                        "accepted": False,
                        "error": {
                            "code": "STALE_UNSAVED_SEQUENCE",
                            "message": WORKBENCH_ERROR_MESSAGES[
                                "STALE_UNSAVED_SEQUENCE"
                            ],
                        },
                        "unsaved_input": bool(self._wd4_unsaved_value),
                        "seq": self._wd4_unsaved_seq,
                    }
                try:
                    result = host.set_continuity_unsaved_input(unsaved)
                except Exception as exc:
                    return self._workbench_host_error(exc)
                actual = unsaved
                if (
                    isinstance(result, dict)
                    and type(result.get("unsaved_input")) is bool
                ):
                    actual = result["unsaved_input"]
                self._wd4_unsaved_seq = seq
                self._wd4_unsaved_value = bool(actual)
                return {
                    "ok": True,
                    "accepted": True,
                    "unsaved_input": bool(actual),
                    "seq": seq,
                }

    def start_backup_workbench_check(self, payload: object = None) -> dict:
        """Read-only non-blocking manual check; no package GET or publish."""
        del payload
        code, host, _page = self._workbench_action_guard()
        if code is not None:
            return self._workbench_error(code)
        try:
            result = host.start_backup_workbench_check()
        except Exception as exc:
            return self._workbench_host_error(exc)
        if not isinstance(result, dict) or result.get("accepted") is not True:
            return self._workbench_error("WORKBENCH_ACTION_FAILED")
        raw_id = result.get("check_id")
        check_id = None
        if (
            isinstance(raw_id, str)
            and 1 <= len(raw_id) <= 64
            and all(
                ch
                in "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-_"
                for ch in raw_id
            )
        ):
            check_id = raw_id
        state = result.get("state")
        if state not in {
            "checking",
            "pending",
            "retry_wait",
            "complete",
            "blocked",
            "error",
            "cancelled",
            "invalidated",
            "not_started",
        }:
            state = "checking"
        return {
            "ok": True,
            "accepted": True,
            "check_id": check_id,
            "state": state,
        }

    def confirm_backup_workbench_target_consent(
        self, payload: object = None
    ) -> dict:
        """One explicit target-consent confirmation bound to the current view."""
        code, host, page = self._workbench_action_guard()
        if code is not None:
            return self._workbench_error(code)
        if (
            not isinstance(payload, dict)
            or set(payload.keys()) != {"confirmed", "binding"}
            or payload.get("confirmed") is not True
            or not isinstance(payload.get("binding"), str)
            or not payload.get("binding")
        ):
            return self._workbench_error("INVALID_PAYLOAD")
        record = self._consume_workbench_binding(
            payload.get("binding"), "target_consent"
        )
        if record is None:
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        try:
            fresh, context = self._workbench_fetch_status(host)
        except Exception:
            return self._workbench_error("WORKBENCH_ACTION_FAILED")
        if fresh is None or context is None:
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        page_after = self._workbench_page_snapshot()
        if not self._workbench_binding_matches(
            record, "target_consent", page_after, fresh, context
        ):
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        code2, host2, _page2 = self._workbench_action_guard()
        if code2 is not None:
            return self._workbench_error(code2)
        if host2 is not host:
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        try:
            result = host2.grant_webdav_continuity_consent(
                consent_version=1,
                expected_target=record.get("target"),
                expected_config_generation=record.get(
                    "config_generation"
                ),
                expected_archive_lineage_id=record.get(
                    "archive_profile_id"
                ),
                expected_archive_change_seq=record.get(
                    "archive_change_seq"
                ),
                expected_host_instance_id=record.get(
                    "host_instance_id"
                ),
                expected_config_epoch=record.get("config_epoch"),
            )
        except Exception as exc:
            return self._workbench_host_error(exc)
        if not isinstance(result, dict) or result.get("consented") is not True:
            return self._workbench_error("WORKBENCH_ACTION_FAILED")
        return {"ok": True, "consented": True}

    def confirm_backup_workbench_empty_target_root(
        self, payload: object = None
    ) -> dict:
        """One explicit independent empty-root confirmation bound to view/check."""
        code, host, page = self._workbench_action_guard()
        if code is not None:
            return self._workbench_error(code)
        if (
            not isinstance(payload, dict)
            or set(payload.keys()) != {"confirmed", "binding"}
            or payload.get("confirmed") is not True
            or not isinstance(payload.get("binding"), str)
            or not payload.get("binding")
        ):
            return self._workbench_error("INVALID_PAYLOAD")
        record = self._consume_workbench_binding(
            payload.get("binding"), "empty_target_root"
        )
        if record is None:
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        try:
            fresh, context = self._workbench_fetch_status(host)
        except Exception:
            return self._workbench_error("WORKBENCH_ACTION_FAILED")
        if fresh is None or context is None:
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        page_after = self._workbench_page_snapshot()
        if not self._workbench_binding_matches(
            record, "empty_target_root", page_after, fresh, context
        ):
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        code2, host2, _page2 = self._workbench_action_guard()
        if code2 is not None:
            return self._workbench_error(code2)
        if host2 is not host:
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        try:
            result = host2.confirm_webdav_empty_target_root(
                expected_target=record.get("target"),
                expected_config_generation=record.get(
                    "config_generation"
                ),
                expected_check_id=record.get("check_id"),
                expected_archive_lineage_id=record.get(
                    "archive_profile_id"
                ),
                expected_archive_change_seq=record.get(
                    "archive_change_seq"
                ),
                expected_host_instance_id=record.get(
                    "host_instance_id"
                ),
                expected_config_epoch=record.get("config_epoch"),
            )
        except Exception as exc:
            return self._workbench_host_error(exc)
        if (
            not isinstance(result, dict)
            or result.get("empty_root_confirmed") is not True
        ):
            return self._workbench_error("WORKBENCH_ACTION_FAILED")
        return {"ok": True, "empty_root_confirmed": True}

    def verify_backup_workbench_remote(
        self, payload: object = None
    ) -> dict:
        """Restricted candidate package verification from external clue."""
        code, host, page_before = self._workbench_action_guard()
        if code is not None:
            return self._workbench_error(code)
        if (
            not isinstance(payload, dict)
            or "binding" not in payload
            or set(payload.keys()) - {"binding", "password"}
            or not isinstance(payload.get("binding"), str)
            or not payload.get("binding")
        ):
            return self._workbench_error("INVALID_PAYLOAD")
        password = payload.get("password")
        if password is not None and (
            not isinstance(password, str)
            or not password
            or len(password) > 1024
        ):
            return self._workbench_error("INVALID_PAYLOAD")
        record = self._consume_workbench_binding(
            payload.get("binding"), "verify_remote"
        )
        if record is None:
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        try:
            fresh, context = self._workbench_fetch_status(host)
        except Exception:
            return self._workbench_error("WORKBENCH_ACTION_FAILED")
        if fresh is None or context is None:
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        page_after = self._workbench_page_snapshot()
        if not self._workbench_binding_matches(
            record, "verify_remote", page_after, fresh, context
        ):
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        code2, host2, _page2 = self._workbench_action_guard()
        if code2 is not None:
            return self._workbench_error(code2)
        if host2 is not host:
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        try:
            result = host2.verify_workbench_remote_candidates(
                expected_host_instance_id=record.get(
                    "host_instance_id"
                ),
                expected_config_epoch=record.get("config_epoch"),
                expected_target=record.get("target"),
                expected_config_generation=record.get(
                    "config_generation"
                ),
                expected_device_id=record.get("device_id"),
                expected_ledger_generation=record.get(
                    "ledger_generation"
                ),
                expected_archive_lineage_id=record.get(
                    "archive_profile_id"
                ),
                expected_archive_change_seq=record.get(
                    "archive_change_seq"
                ),
                expected_check_id=record.get("check_id"),
                expected_check_set_digest=record.get(
                    "check_set_digest"
                ),
                password=password,
            )
        except Exception as exc:
            return self._workbench_host_error(exc)
        if self._workbench_page_snapshot() != page_before:
            return self._workbench_error("INVALID_PAGE_BINDING")
        if not isinstance(result, dict):
            return self._workbench_error("WORKBENCH_ACTION_FAILED")
        state = result.get("state")
        if state not in {
            "successor",
            "reviewed",
            "password_required",
            "pending",
        }:
            state = "pending"
        return {
            "ok": True,
            "verified": result.get("verified") is True,
            "state": state,
            "password_required": result.get("password_required") is True,
        }

    def start_backup_workbench_continuation(
        self, payload: object = None
    ) -> dict:
        """One-click continuation bound to the unique trusted successor."""
        code, host, page_before = self._workbench_action_guard()
        if code is not None:
            return self._workbench_error(code)
        if (
            not isinstance(payload, dict)
            or set(payload.keys()) != {"binding"}
            or not isinstance(payload.get("binding"), str)
            or not payload.get("binding")
        ):
            return self._workbench_error("INVALID_PAYLOAD")
        binding = payload["binding"]
        record = self._consume_workbench_binding(
            binding, "continue_work"
        )
        if record is None:
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        try:
            fresh, context = self._workbench_fetch_status(host)
        except Exception:
            return self._workbench_error("WORKBENCH_ACTION_FAILED")
        if fresh is None or context is None:
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        page_after = self._workbench_page_snapshot()
        if not self._workbench_binding_matches(
            record, "continue_work", page_after, fresh, context
        ):
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        code2, host2, _page2 = self._workbench_action_guard()
        if code2 is not None:
            return self._workbench_error(code2)
        if host2 is not host:
            return self._workbench_error(
                "WORKBENCH_CONFIRMATION_INVALID"
            )
        request_id = (
            "wd5-continue-"
            + hashlib.sha256(binding.encode("utf-8")).hexdigest()[:24]
        )
        try:
            result = host2.start_workbench_continuation(
                expected_host_instance_id=record.get(
                    "host_instance_id"
                ),
                expected_config_epoch=record.get("config_epoch"),
                expected_target=record.get("target"),
                expected_config_generation=record.get(
                    "config_generation"
                ),
                expected_device_id=record.get("device_id"),
                expected_ledger_generation=record.get(
                    "ledger_generation"
                ),
                expected_archive_lineage_id=record.get(
                    "archive_profile_id"
                ),
                expected_archive_change_seq=record.get(
                    "archive_change_seq"
                ),
                expected_check_id=record.get("check_id"),
                expected_check_set_digest=record.get(
                    "check_set_digest"
                ),
                expected_candidate_snapshot_id=record.get(
                    "candidate_snapshot_id"
                ),
                expected_candidate_version_name=record.get(
                    "candidate_version_name"
                ),
                expected_candidate_package_sha256=record.get(
                    "candidate_package_sha256"
                ),
                expected_candidate_package_size=record.get(
                    "candidate_package_size"
                ),
                request_id=request_id,
            )
        except Exception as exc:
            return self._workbench_host_error(exc)
        if self._workbench_page_snapshot() != page_before:
            return self._workbench_error("INVALID_PAGE_BINDING")
        if not isinstance(result, dict):
            return self._workbench_error("WORKBENCH_ACTION_FAILED")
        operation_id = result.get("operation_id")
        generation = result.get("generation")
        returned_request = result.get("request_id")
        if (
            not isinstance(operation_id, str)
            or not operation_id
            or type(generation) is not int
            or generation <= 0
            or not isinstance(returned_request, str)
            or not returned_request
        ):
            return self._workbench_error("WORKBENCH_ACTION_FAILED")
        return {
            "ok": True,
            "request_id": returned_request,
            "operation_id": operation_id,
            "generation": generation,
        }

    def cancel_maintenance(self, payload: object = None) -> dict:
        if self._retired:
            # Only the old operation's read-only status query survives
            # retirement; a new cancel is not a new side effect on the new
            # document.
            return {"accepted": False, "state": "unknown"}
        host = self._maintenance_host
        if host is None:
            return {"accepted": False, "state": "unknown"}
        try:
            return host.cancel(payload if isinstance(payload, dict) else {})
        except Exception:
            return {"accepted": False, "state": "unknown"}

    # -- WebDAV (remote backup / cross-machine restore) -------------------
    def webdav_get_config(self) -> dict:
        """Display-safe local endpoint state; never the password."""
        if self._retired:
            return {"available": False, "config": {"configured": False}}
        host = self._maintenance_host
        if host is None:
            return {"available": False, "config": {"configured": False}}
        try:
            return dict(host.webdav_config())
        except Exception:  # noqa: BLE001 - status must stay a value
            return {"available": False, "config": {"configured": False}}

    def save_webdav_config(self, payload: object = None) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {
                "error": {
                    "code": "HOST_CORE_UNAVAILABLE",
                    "message": "维护服务尚未就绪",
                }
            }
        body = payload if isinstance(payload, dict) else {}
        try:
            return host.save_webdav_config(
                url=body.get("url"),
                username=body.get("username"),
                password=body.get("password"),
            )
        except Exception as exc:  # noqa: BLE001 - bounded host error
            return self._maintenance_error(exc)

    def webdav_list_versions(self) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {
                "error": {
                    "code": "HOST_CORE_UNAVAILABLE",
                    "message": "维护服务尚未就绪",
                }
            }
        try:
            return host.webdav_list_versions()
        except Exception as exc:  # noqa: BLE001 - bounded host error
            return self._maintenance_error(exc)

    # -- independent Nextcloud backup target --------------------------------
    def nextcloud_get_config(self) -> dict:
        host = self._maintenance_host
        if host is None:
            return {"available": False, "config": {"configured": False}}
        try:
            return host.nextcloud_config()
        except Exception:  # noqa: BLE001 - status stays a value
            return {"available": False, "config": {"configured": False}}

    def save_nextcloud_config(self, payload: object = None) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {
                "error": {
                    "code": "HOST_CORE_UNAVAILABLE",
                    "message": "维护服务尚未就绪",
                }
            }
        body = payload if isinstance(payload, dict) else {}
        try:
            return host.save_nextcloud_config(
                url=body.get("url"),
                username=body.get("username"),
                password=body.get("password"),
            )
        except Exception as exc:  # noqa: BLE001 - bounded host error
            return self._maintenance_error(exc)

    def nextcloud_list_versions(self) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {
                "error": {
                    "code": "HOST_CORE_UNAVAILABLE",
                    "message": "维护服务尚未就绪",
                }
            }
        try:
            return host.nextcloud_list_versions()
        except Exception as exc:  # noqa: BLE001 - bounded host error
            return self._maintenance_error(exc)

    def start_nextcloud_backup(self, payload: object = None) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {
                "error": {
                    "code": "HOST_CORE_UNAVAILABLE",
                    "message": "维护服务尚未就绪",
                }
            }
        body = payload if isinstance(payload, dict) else {}
        try:
            return host.start_nextcloud_backup(
                request_id=str(body.get("request_id") or ""),
                password=body.get("password"),
                explicit_plaintext=body.get("explicit_plaintext") is True,
                backup_mode=str(body.get("backup_mode") or "full"),
                include_ai_config=body.get("include_ai_config") is True,
            )
        except Exception as exc:  # noqa: BLE001 - bounded host error
            return self._maintenance_error(exc)

    def start_nextcloud_download(self, payload: object = None) -> dict:
        """Stage one Nextcloud version for restore (synchronous start)."""
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {
                "error": {
                    "code": "HOST_CORE_UNAVAILABLE",
                    "message": "维护服务尚未就绪",
                }
            }
        body = payload if isinstance(payload, dict) else {}
        try:
            return host.start_nextcloud_download(
                request_id=str(body.get("request_id") or ""),
                version_name=str(body.get("version_name") or ""),
                endpoint_fingerprint=str(body.get("endpoint_fingerprint") or ""),
            )
        except Exception as exc:  # noqa: BLE001 - bounded host error
            return self._maintenance_error(exc)

    def start_webdav_backup(self, payload: object = None) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {
                "error": {
                    "code": "HOST_CORE_UNAVAILABLE",
                    "message": "维护服务尚未就绪",
                }
            }
        body = payload if isinstance(payload, dict) else {}
        try:
            return host.start_webdav_backup(
                request_id=str(body.get("request_id") or ""),
                password=body.get("password"),
                explicit_plaintext=body.get("explicit_plaintext") is True,
                backup_mode=str(body.get("backup_mode") or "full"),
                include_ai_config=body.get("include_ai_config") is True,
            )
        except Exception as exc:  # noqa: BLE001 - bounded host error
            return self._maintenance_error(exc)

    # -- automatic backup schedule -----------------------------------------
    def get_backup_schedule(self) -> dict:
        if self._retired:
            return {
                "ok": False,
                "error": {
                    "code": "HOST_RETIRED",
                    "message": "宿主已退休，请重新打开应用",
                },
            }
        host = self._maintenance_host
        if host is None:
            return {
                "ok": False,
                "error": {
                    "code": "HOST_CORE_UNAVAILABLE",
                    "message": "维护服务尚未就绪",
                },
            }
        try:
            return dict(host.get_backup_schedule())
        except Exception as exc:  # noqa: BLE001 - bounded host error
            return self._maintenance_error(exc)

    def set_backup_schedule(self, payload: object = None) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {
                "error": {
                    "code": "HOST_CORE_UNAVAILABLE",
                    "message": "维护服务尚未就绪",
                }
            }
        try:
            return host.set_backup_schedule(payload)
        except Exception as exc:  # noqa: BLE001 - bounded host error
            return self._maintenance_error(exc)

    def choose_backup_schedule_folder(self) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {
                "error": {
                    "code": "HOST_CORE_UNAVAILABLE",
                    "message": "维护服务尚未就绪",
                }
            }
        try:
            chosen = self._window().create_file_dialog(
                _FOLDER_DIALOG,
                allow_multiple=False,
            )
        except Exception:
            return {
                "error": {
                    "code": "DIALOG_FAILED",
                    "message": "无法打开文件夹选择，请重试",
                }
            }
        if self._retired or not self._page_ready:
            return {
                "error": {
                    "code": "HOST_RETIRED",
                    "message": "宿主已退休，请重新打开应用",
                }
            }
        if not chosen:
            return {"ok": False, "canceled": True}
        path = Path(chosen[0] if isinstance(chosen, (list, tuple)) else chosen)
        try:
            registered = host.register_schedule_folder(path, path.name)
        except Exception as exc:  # noqa: BLE001 - bounded host error
            return self._maintenance_error(exc)
        return {"ok": True, **registered}

    def start_webdav_download(self, payload: object = None) -> dict:
        guard = self._maintenance_guard()
        if guard is not None:
            return guard
        host = self._maintenance_host
        if host is None:
            return {
                "error": {
                    "code": "HOST_CORE_UNAVAILABLE",
                    "message": "维护服务尚未就绪",
                }
            }
        body = payload if isinstance(payload, dict) else {}
        try:
            return host.start_webdav_download(
                request_id=str(body.get("request_id") or ""),
                version_name=str(body.get("version_name") or ""),
                endpoint_fingerprint=str(body.get("endpoint_fingerprint") or ""),
            )
        except Exception as exc:  # noqa: BLE001 - bounded host error
            return self._maintenance_error(exc)

    def release_webdav_selection(self, payload: object = None) -> dict:
        """Release one handed-to-UI download staging selection."""
        if self._retired:
            return {"released": False}
        host = self._maintenance_host
        if host is None:
            return {"released": False}
        body = payload if isinstance(payload, dict) else {}
        try:
            return host.release_webdav_selection(body.get("selection_id"))
        except Exception:  # noqa: BLE001 - release is best effort
            return {"released": False}

    # -- session / bridge --------------------------------------------------
    def _read_ui_state(self) -> dict:
        """Small app-level UI state that must exist before a profile row does."""
        if self._ui_state_path is None:
            return {}
        try:
            raw = json.loads(self._ui_state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def get_ui_state(self) -> dict:
        with self._ui_state_lock:
            state = self._read_ui_state()
        return {
            "setup_guide_seen": state.get("setup_guide_seen") is True,
            "setup_services_seen": state.get("setup_services_seen") is True,
        }

    def set_ui_state(self, payload: object = None) -> dict:
        with self._ui_state_lock:
            return self._set_ui_state_locked(payload)

    def _set_ui_state_locked(self, payload: object = None) -> dict:
        if self._retired:
            return {
                "ok": False,
                "error": {
                    "code": "HOST_RETIRED",
                    "message": "宿主已退休，不再写入旧档案状态",
                },
            }
        if not isinstance(payload, dict):
            return {"ok": False, "error": {"code": "INVALID_PAYLOAD", "message": "状态字段不合法"}}
        state = self._read_ui_state()
        changed = False
        for key in ("setup_guide_seen", "setup_services_seen"):
            value = payload.get(key)
            if isinstance(value, bool) and state.get(key) is not value:
                state[key] = value
                changed = True
        # Never rewrite the same state; repeated page loads must not create
        # write churn after the first actual display was recorded.
        if changed and self._ui_state_path is not None:
            try:
                self._ui_state_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._ui_state_path.with_name(
                    f".{self._ui_state_path.name}.{secrets.token_hex(6)}.tmp"
                )
                tmp.write_text(
                    json.dumps(state, ensure_ascii=False, sort_keys=True),
                    encoding="utf-8",
                )
                os.replace(tmp, self._ui_state_path)
            except OSError:
                try:
                    tmp.unlink()
                except (OSError, UnboundLocalError):
                    pass
                return {"ok": False, "error": {"code": "UI_STATE_WRITE_FAILED", "message": "引导状态保存失败"}}
        return {"ok": True, **self.get_ui_state()}

    def get_bootstrap(self) -> dict:
        if self._retired:
            return {"bridge_protocol": BRIDGE_PROTOCOL, "retired": True}
        with self._page_lock:
            # A fresh bootstrap ticket identifies this page instance. The
            # previous ticket is retired; a late ready/busy from it is refused.
            self._page_ticket = secrets.token_urlsafe(24)
            self._page_ticket_bound = False
            # A fresh page starts with a clean workbench page binding.  Old
            # confirmations and old unsaved sequences cannot cross pages.
            with self._wd4_lock:
                self._wd4_page_epoch += 1
                self._wd4_bindings.clear()
                self._wd4_unsaved_seq = 0
                self._wd4_unsaved_value = False
            # A fresh page must load business again: an old page's ack can
            # never satisfy the new page's reopen waiter.
            self._business_ready.clear()
            result = {
                "bridge_protocol": BRIDGE_PROTOCOL,
                "launch_token": self._launch_token,
                "page_ticket": self._page_ticket,
                "document_generation": self._document_generation,
                "retired": False,
                "release_profile": self._release_profile,
                "allowed_modules": list(
                    release_profiles.allowed_modules(self._release_profile)
                ),
            }
            if self._maintenance_notice:
                result["maintenance_notice"] = self._maintenance_notice
            # A fresh bootstrap retires the old page ticket; its earlier
            # business-ready confirmation must not carry over to the new
            # page. Keep this in the same page lock as the ticket swap.
            self._set_install_business_ready(False)
        self._sync_host_page_binding(
            result.get("page_ticket"), result.get("document_generation")
        )
        if self._ready_receipt is not None:
            result["update_install"] = self._ready_receipt.public_bootstrap()
        return result

    def page_ready(self, payload: object = None) -> dict:
        if self._retired:
            return {"accepted": False, "host_protocol": BRIDGE_PROTOCOL}
        protocol = None
        if isinstance(payload, dict):
            protocol = payload.get("bridge_protocol")
        if protocol != BRIDGE_PROTOCOL:
            return {"accepted": False, "host_protocol": BRIDGE_PROTOCOL}
        ticket = None
        install_payload = None
        if isinstance(payload, dict):
            raw_ticket = payload.get("page_ticket")
            if isinstance(raw_ticket, str) and raw_ticket:
                ticket = raw_ticket
            install_payload = payload.get("update_install")
        with self._page_lock:
            # Validate page identity/legacy eligibility BEFORE any update
            # readiness side effect. An invalid/old ticket must never call
            # ready_receipt.confirm, even once.
            if ticket is None:
                if self._page_ticket_mode:
                    return {"accepted": False, "host_protocol": BRIDGE_PROTOCOL}
                if self._page_ready:
                    # Legacy duplicate ready is idempotent.
                    return {"accepted": True, "host_protocol": BRIDGE_PROTOCOL}
            else:
                if ticket != self._page_ticket:
                    return {"accepted": False, "host_protocol": BRIDGE_PROTOCOL}
                if self._page_ready and self._page_ticket_bound:
                    # Duplicate ready for the current accepted page.
                    return {"accepted": True, "host_protocol": BRIDGE_PROTOCOL}
            if self._ready_receipt is not None:
                confirmed = self._ready_receipt.confirm(
                    install_payload, page_ready=True
                )
                if not confirmed.get("accepted"):
                    return {
                        "accepted": False,
                        "host_protocol": BRIDGE_PROTOCOL,
                        "update_install_error": confirmed.get("code")
                        or "READY_CONFIRM_FAILED",
                    }
            if ticket is None:
                self._page_ready = True
                return {"accepted": True, "host_protocol": BRIDGE_PROTOCOL}
            # Re-check under the same lock (confirm is held inside it); a new
            # bootstrap cannot swap the ticket between validation and commit.
            if ticket != self._page_ticket:
                return {"accepted": False, "host_protocol": BRIDGE_PROTOCOL}
            if not self._page_ready or not self._page_ticket_bound:
                # First ready for this exact ticket: a new page starts clean.
                self._page_busy = False
                self._page_busy_seq = 0
            self._page_ticket_bound = True
            self._page_ticket_mode = True
            self._page_ready = True
            return {"accepted": True, "host_protocol": BRIDGE_PROTOCOL}

    def set_page_busy(self, payload: object = None) -> dict:
        """Versioned, page-bound write barrier (create/import/adopt/…).

        The close/update barrier treats an in-flight/unknown write like a
        native save; a persisted AI execution is not page-busy (the close
        choice remains reachable). The ticket issued by ``get_bootstrap`` and
        the positive sequence are checked and updated under one lock, so an
        old page can never clear a newer page's barrier.
        """
        with self._page_lock:
            if not self._page_ready or not self._page_ticket_bound:
                return {
                    "accepted": False,
                    "busy": self._page_busy,
                    "seq": self._page_busy_seq,
                }
            ticket = None
            seq = 0
            busy = False
            if isinstance(payload, dict):
                raw_ticket = payload.get("page_ticket")
                if isinstance(raw_ticket, str) and raw_ticket:
                    ticket = raw_ticket
                raw_seq = payload.get("seq")
                if isinstance(raw_seq, int) and not isinstance(raw_seq, bool):
                    seq = raw_seq
                busy = payload.get("busy") is True
            if ticket is None or ticket != self._page_ticket:
                return {
                    "accepted": False,
                    "busy": self._page_busy,
                    "seq": self._page_busy_seq,
                }
            if seq <= 0:
                return {
                    "accepted": False,
                    "busy": self._page_busy,
                    "seq": self._page_busy_seq,
                }
            if seq <= self._page_busy_seq:
                return {
                    "accepted": True,
                    "busy": self._page_busy,
                    "seq": self._page_busy_seq,
                }
            self._page_busy_seq = seq
            self._page_busy = busy
            return {
                "accepted": True,
                "busy": self._page_busy,
                "seq": self._page_busy_seq,
            }

    def _page_busy_probe(self) -> bool:
        with self._page_lock:
            return bool(self._page_busy)

    def _recovery_required_probe(self) -> bool:
        """Core reports an unresolved journal/closed engine needing restart.

        This is a terminal maintenance state, not an AI-in-flight bypass.  The
        native close may proceed only when no maintenance operation is active.
        """
        host = self._maintenance_host
        if host is None:
            return False
        probe = getattr(host, "recovery_required", None)
        if callable(probe):
            try:
                if bool(probe()):
                    return True
            except Exception:  # noqa: BLE001 - unknown is not a safe bypass
                return False
        return bool(getattr(host, "_recovery_required", False))

    def _maintenance_busy_probe(self) -> bool:
        """Close-path probe: never destroy a window during backup/restore."""
        host = self._maintenance_host
        if host is None:
            return False
        probe = getattr(host, "has_active_operation", None)
        if not callable(probe):
            return False
        try:
            return bool(probe())
        except Exception:  # noqa: BLE001 - unknown work is not idle
            return True

    def _listening_busy_probe(self) -> bool:
        """Captured app-generation listening activity, never runtime lookup."""
        manager = self._listening_export_manager
        if manager is None:
            return False
        try:
            return bool(manager.has_active_work)
        except Exception:  # noqa: BLE001 - unknown work is not idle
            return True

    def _update_busy_probe(self) -> bool:
        """True while a source update check/download is still running.

        A probe that cannot answer fails safe (busy): the restore must not
        switch files while an update task may still touch the data directory.
        """
        manager = self._update_manager
        if manager is None:
            return False
        try:
            state = manager.state()
        except Exception:  # noqa: BLE001
            return True
        return str(state.get("state") or "") in {
            "checking",
            "downloading",
            "verifying",
        }

    # -- update discovery/download/install --------------------------------
    @staticmethod
    def _install_snapshot_blocks_download(state: object) -> bool:
        """One coordinator snapshot decides unknown/review/in-handoff blocking."""
        if not isinstance(state, dict):
            return True
        if state.get("install_available") is not True:
            return True
        if state.get("install_state") in ("unknown", "needs_review"):
            return True
        if state.get("install_reason") == "INSTALL_RESULT_UNKNOWN":
            return True
        result = state.get("install_result")
        if isinstance(result, dict) and (
            result.get("status") == "unknown"
            or result.get("code") == "INSTALL_RESULT_UNKNOWN"
        ):
            return True
        return False

    def _merge_install_state(
        self, value: dict, *, coordinator_state: object = None
    ) -> dict:
        result = dict(value)
        coordinator = self._install_coordinator
        if coordinator is not None:
            snapshot = coordinator_state
            if snapshot is None:
                try:
                    snapshot = coordinator.state()
                except Exception:  # noqa: BLE001 - unknown handoff fails closed
                    snapshot = None
            if isinstance(snapshot, dict):
                result.update(snapshot)
                # Coordinator availability is authoritative only for ready.
                if result.get("state") == "ready":
                    result["install_available"] = (
                        snapshot.get("install_available") is True
                    )
                else:
                    result["install_available"] = False
            else:
                result["install_available"] = False
            if self._install_snapshot_blocks_download(snapshot):
                result["download_available"] = False
        else:
            result["install_available"] = False
        return result

    def _update_state_or_error(self) -> dict:
        if not self._page_ready:
            return {
                "state": "failed",
                "reason": "BRIDGE_NOT_READY",
                "error_code": "BRIDGE_NOT_READY",
                "error_message": "页面尚未完成桥接握手",
                "install_available": False,
            }
        if self._update_manager is None:
            return {
                "state": "disabled",
                "reason": "UPDATE_NOT_AVAILABLE",
                "error_code": None,
                "error_message": None,
                "install_available": False,
            }
        return self._merge_install_state(self._update_manager.state())

    def get_app_identity(self) -> dict:
        if not self._page_ready or self._update_manager is None:
            return {}
        return self._update_manager.identity.as_dict()

    def check_for_update(self) -> dict:
        if not self._page_ready or self._update_manager is None:
            return self._update_state_or_error()
        try:
            return self._merge_install_state(self._update_manager.check())
        except Exception:  # noqa: BLE001 - bridge never raises
            return {
                "state": "failed",
                "reason": "UPDATE_CHECK_FAILED",
                "error_code": "UPDATE_CHECK_FAILED",
                "error_message": "检查更新失败",
                "install_available": False,
            }

    def set_update_channel(self, channel: object = None) -> dict:
        if not self._page_ready or self._update_manager is None:
            return self._update_state_or_error()
        coordinator = self._install_coordinator
        if coordinator is not None:
            try:
                install_free = bool(coordinator.install_available())
            except Exception:  # noqa: BLE001 - unknown handoff is not free
                install_free = False
            if not install_free:
                result = self._update_state_or_error()
                result["channel_switch_error"] = "UPDATE_CHANNEL_SWITCH_BUSY"
                return result
        try:
            return self._merge_install_state(
                self._update_manager.set_channel(channel)
            )
        except Exception:  # noqa: BLE001 - bridge never raises
            result = self._update_state_or_error()
            result["channel_switch_error"] = "UPDATE_CHANNEL_SWITCH_FAILED"
            return result

    def start_update_download(self) -> dict:
        if not self._page_ready or self._update_manager is None:
            return self._update_state_or_error()
        coordinator = self._install_coordinator
        if coordinator is not None:
            try:
                snapshot = coordinator.state()
            except Exception:  # noqa: BLE001 - unknown handoff fails closed
                snapshot = None
            if self._install_snapshot_blocks_download(snapshot):
                # Refuse before touching the manager/download worker.  The
                # stale snapshot flag can never reopen downloading while unknown.
                return self._merge_install_state(
                    self._update_manager.state(),
                    coordinator_state=snapshot,
                )
        try:
            return self._merge_install_state(self._update_manager.download())
        except Exception:  # noqa: BLE001 - bridge never raises
            return {
                "state": "failed",
                "reason": "UPDATE_DOWNLOAD_FAILED",
                "error_code": "UPDATE_DOWNLOAD_FAILED",
                "error_message": "下载更新失败",
                "install_available": False,
            }

    def cancel_update_download(self) -> dict:
        if not self._page_ready or self._update_manager is None:
            return self._update_state_or_error()
        try:
            return self._merge_install_state(self._update_manager.cancel())
        except Exception:  # noqa: BLE001 - bridge never raises
            return self._update_state_or_error()

    def install_update(self) -> dict:
        """Confirm installation; the page supplies no path, URL, PID or command.

        The host creates the plan from its own verified U1 state and asks the
        window to start the existing close handshake.  If that close is
        canceled, the plan authorization is revoked before any switch.
        """
        if not self._page_ready or self._update_manager is None:
            return self._update_state_or_error()
        coordinator = self._install_coordinator
        if coordinator is None:
            return {
                "accepted": False,
                "state": "failed",
                "reason": "UPDATE_INSTALL_UNAVAILABLE",
                "install_available": False,
            }
        try:
            coordinator.set_destroyer(self._window().destroy)
            result = coordinator.prepare_from_manager(self._update_manager)
        except Exception:  # noqa: BLE001 - bridge never raises
            return {
                "accepted": False,
                "state": "failed",
                "reason": "UPDATE_INSTALL_FAILED",
                "install_available": False,
            }
        if result.get("accepted"):
            # Return the accepted result first; the close request must go
            # through the existing page/host handshake rather than bypassing it.
            timer = threading.Timer(0.05, coordinator.request_close)
            timer.daemon = True
            timer.start()
        result["update_state"] = self._update_state_or_error()
        return result

    def get_update_state(self) -> dict:
        return self._update_state_or_error()

    @staticmethod
    def _update_storage_unavailable(
        reason: str, *, available: bool = False, busy: bool = False, failed: bool = False
    ) -> dict:
        return {
            "ok": False,
            "available": available,
            "busy": busy,
            "failed": failed,
            "reason": reason,
            "summary": None,
        }

    def _update_storage_call(self, mode: str) -> dict:
        try:
            if self._retired or self._native_io_blocked:
                return self._update_storage_unavailable("UPDATE_STORAGE_UNAVAILABLE")
            if not self._page_ready:
                return self._update_storage_unavailable("BRIDGE_NOT_READY")
            manager = self._update_manager
            if manager is None:
                return self._update_storage_unavailable("UPDATE_STORAGE_UNAVAILABLE")
            method_name = (
                "storage_stats" if mode == "stats" else "cleanup_storage"
            )
            method = getattr(manager, method_name, None)
            if not callable(method):
                return self._update_storage_unavailable("UPDATE_STORAGE_UNAVAILABLE")
            if self._maintenance_busy_probe():
                return self._update_storage_unavailable(
                    "UPDATE_STORAGE_BUSY", available=True, busy=True
                )
            coordinator = self._install_coordinator
            if coordinator is not None:
                try:
                    snapshot = coordinator.state()
                except Exception:  # noqa: BLE001 - fail closed
                    return self._update_storage_unavailable("UPDATE_STORAGE_UNAVAILABLE")
                if not isinstance(snapshot, dict):
                    return self._update_storage_unavailable("UPDATE_STORAGE_UNAVAILABLE")
                install_state = snapshot.get("install_state")
                if install_state in ("pending", "bound", "authorized"):
                    return self._update_storage_unavailable(
                        "UPDATE_STORAGE_BUSY", available=True, busy=True
                    )
                result = snapshot.get("install_result")
                install_unresolved = (
                    install_state in ("unknown", "needs_review")
                    or snapshot.get("install_reason") == "INSTALL_RESULT_UNKNOWN"
                    or (
                        isinstance(result, dict)
                        and (
                            result.get("status") == "unknown"
                            or result.get("code") == "INSTALL_RESULT_UNKNOWN"
                        )
                    )
                )
                if install_unresolved and mode != "stats":
                    return self._update_storage_unavailable(
                        "UPDATE_STORAGE_INSTALL_UNRESOLVED", available=True
                    )
            if self._update_busy_probe():
                return self._update_storage_unavailable(
                    "UPDATE_STORAGE_BUSY", available=True, busy=True
                )
            result = method()
            if not isinstance(result, dict):
                return self._update_storage_unavailable(
                    "UPDATE_STORAGE_FAILED", available=True, failed=True
                )
            allowed = ("ok", "available", "busy", "failed", "reason", "summary")
            clean = {key: result.get(key) for key in allowed}
            return clean
        except Exception:  # noqa: BLE001 - bridge never raises
            return self._update_storage_unavailable(
                "UPDATE_STORAGE_FAILED", available=False, failed=True
            )

    def get_update_storage_stats(self) -> dict:
        """Read-only local update storage usage; the page supplies no options."""
        return self._update_storage_call("stats")

    def cleanup_update_storage(self) -> dict:
        """Re-evaluate and clean managed update storage with the same safety rules."""
        return self._update_storage_call("cleanup")

    # -- close protocol ----------------------------------------------------
    def complete_close(self, payload: object = None) -> dict:
        coordinator = self._close_coordinator
        if coordinator is None or not self._page_ready:
            return {"accepted": False, "state": "unknown"}
        request_id = ""
        allow = False
        task_choice = None
        if isinstance(payload, dict):
            request_id = str(payload.get("close_request_id") or "")
            allow = payload.get("allow") is True
            raw_choice = payload.get("task_choice")
            if raw_choice in ("keep_waiting", "stop_and_exit"):
                task_choice = raw_choice
        if not request_id:
            return {"accepted": False, "state": coordinator.state("")}
        return coordinator.complete(request_id, allow, task_choice)

    def get_close_state(self, payload: object = None) -> dict:
        coordinator = self._close_coordinator
        if coordinator is None:
            return {"state": "unknown"}
        request_id = ""
        if isinstance(payload, dict):
            request_id = str(payload.get("close_request_id") or "")
        return coordinator.state_answer(request_id)

    # -- restricted Word save ----------------------------------------------
    def save_docx(self, payload: object = None) -> dict:
        refusal = self._native_io_refusal()
        if refusal is not None:
            return refusal
        if not self._page_ready:
            # Business bridge entries only accept calls from the trusted page
            # that completed the protocol handshake (spec §12.3).
            return {
                "status": "failed",
                "code": "BRIDGE_NOT_READY",
                "message": "页面尚未完成桥接握手，已拒绝保存",
            }
        try:
            return self._save_docx_inner(payload)
        except Exception as exc:  # never raise across the JS bridge
            # Fixed reason: the original exception text may carry absolute
            # paths or temporary names and is never returned (R16).
            _host_log(f"save_docx outer failure: {type(exc).__name__}")
            return {
                "status": "failed",
                "code": "SAVE_FAILED",
                "message": "保存失败：发生未预期的错误，请重试",
            }

    def _save_in_progress(self) -> bool:
        """True while any save (including a blocked one) is not terminal."""
        with self._save_lock:
            return self._save_inflight > 0

    def _decode_docx(self, payload: dict) -> tuple[bytes | None, dict | None]:
        raw = payload.get("payload_base64")
        if not isinstance(raw, str) or not raw:
            return None, {
                "status": "failed",
                "code": "INVALID_PAYLOAD",
                "message": "缺少 DOCX 数据",
            }
        # Reject obviously oversized base64 before decoding (30 MiB cap ->
        # ~40 MiB of base64 text).
        if len(raw) > MAX_DOCX_BYTES * 4 // 3 + 1024:
            return None, {
                "status": "failed",
                "code": "PAYLOAD_TOO_LARGE",
                "message": "DOCX 数据过大，已拒绝保存",
            }
        try:
            data = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            return None, {
                "status": "failed",
                "code": "INVALID_PAYLOAD",
                "message": "DOCX 数据解码失败",
            }
        if not data:
            return None, {
                "status": "failed",
                "code": "INVALID_PAYLOAD",
                "message": "DOCX 数据为空",
            }
        if len(data) > MAX_DOCX_BYTES:
            return None, {
                "status": "failed",
                "code": "PAYLOAD_TOO_LARGE",
                "message": "DOCX 数据过大，已拒绝保存",
            }
        problem = validate_docx_bytes(data)
        if problem is not None:
            return None, {
                "status": "failed",
                "code": "INVALID_PAYLOAD",
                "message": problem,
            }
        return data, None

    def _save_docx_inner(self, payload: object) -> dict:
        if not isinstance(payload, dict):
            return {
                "status": "failed",
                "code": "INVALID_PAYLOAD",
                "message": "保存数据格式不正确",
            }
        request_id = payload.get("request_id")
        if not isinstance(request_id, str) or not request_id:
            return {
                "status": "failed",
                "code": "INVALID_PAYLOAD",
                "message": "缺少操作 ID",
            }
        filename = _base_name(str(payload.get("filename") or ""))
        data, error = self._decode_docx(payload)
        if error is not None:
            # Record the failed result for the operation id as well; a retry
            # with the same id and same payload returns the same conclusion.
            self._record(request_id, fingerprint=None, result=error)
            return error
        assert data is not None
        if not filename:
            filename = "日计划.docx"
        if not filename.lower().endswith(_ALLOWED_SUFFIX):
            filename = filename + _ALLOWED_SUFFIX
        fingerprint = hashlib.sha256(
            filename.encode("utf-8") + b"\x00" + data
        ).hexdigest()

        with self._save_lock:
            existing = self._save_records.get(request_id)
            if existing is not None:
                if existing.get("fingerprint") == fingerprint:
                    result = dict(existing.get("result") or {})
                    if existing.get("in_flight"):
                        result = {"status": "pending"}
                    return result
                return {
                    "status": "failed",
                    "code": "SAVE_REQUEST_CONFLICT",
                    "message": "同一操作 ID 使用了不同文件内容，拒绝覆盖",
                }
            self._save_records[request_id] = {
                "fingerprint": fingerprint,
                "result": None,
                "in_flight": True,
            }
            self._save_inflight += 1
        try:
            # Cross-id global exclusion: only one native dialog/write may run
            # at a time; a different operation id waits here instead of
            # opening a second dialog (R11).
            with self._save_mutex:
                result = self._perform_save(filename, data)
        except Exception as exc:
            # Fixed reason: never surface the original exception (R16).
            _host_log(f"save failed: {type(exc).__name__}")
            result = {
                "status": "failed",
                "code": "SAVE_FAILED",
                "message": "保存失败：发生未预期的错误，请重试",
            }
        _record_export_word_result(result)
        with self._save_lock:
            self._save_inflight -= 1
            record = self._save_records.get(request_id) or {}
            record["in_flight"] = False
            record["result"] = result
            record["fingerprint"] = fingerprint
            self._save_records[request_id] = record
        return result

    def _perform_save(self, filename: str, data: bytes) -> dict:
        try:
            target = self._choose_target(filename)
        except _SaveDialogError:
            # Fixed reason: the dialog failure detail (which may contain
            # paths) is never returned (R16).
            return {
                "status": "failed",
                "code": "SAVE_DIALOG_FAILED",
                "message": "无法打开保存对话框，请重试",
            }
        if target is None:
            return {"status": "canceled"}
        refusal = self._native_io_refusal()
        if refusal is not None:
            # The blocking dialog may have returned after the switch guard or
            # retirement.  Never commit a new native write.
            return refusal
        result = write_docx_atomic(target, data)
        if result.get("status") == "saved":
            result["filename"] = Path(target).name
        return result

    def _choose_target(self, filename: str) -> str | None:
        if self._verify_save_dir is not None:
            # Verification-only: pre-authorized directory, no dialog.
            base = Path(self._verify_save_dir)
            base.mkdir(parents=True, exist_ok=True)
            return str(base / _base_name(filename))
        window = self._window()
        try:
            chosen = window.create_file_dialog(
                _SAVE_DIALOG,
                save_filename=filename,
                file_types=_WORD_TYPES,
            )
        except Exception as exc:
            _host_log(f"save dialog call failed: {type(exc).__name__}")
            raise _SaveDialogError from exc
        if not chosen:
            return None
        if isinstance(chosen, (list, tuple)):
            return str(chosen[0]) if chosen else None
        return str(chosen)

    def get_save_result(self, payload: object = None) -> dict:
        if not self._page_ready:
            return {"status": "unknown", "code": "BRIDGE_NOT_READY"}
        request_id = ""
        if isinstance(payload, dict):
            request_id = str(payload.get("request_id") or "")
        if not request_id:
            return {"status": "unknown", "code": "UNKNOWN_REQUEST"}
        with self._save_lock:
            record = self._save_records.get(request_id)
            if record is None:
                return {"status": "unknown", "code": "UNKNOWN_REQUEST"}
            if record.get("in_flight"):
                return {"status": "pending"}
            return dict(record.get("result") or {"status": "unknown"})

    def _record(self, request_id: str, *, fingerprint: str | None, result: dict) -> None:
        with self._save_lock:
            existing = self._save_records.get(request_id)
            if existing is not None and existing.get("fingerprint") not in (
                None,
                fingerprint,
            ):
                return
            self._save_records[request_id] = {
                "fingerprint": fingerprint,
                "result": result,
                "in_flight": False,
            }

    # -- restricted observation export host channel -----------------------
    def _module_refusal(self, module: str) -> dict | None:
        if release_profiles.module_enabled(self._release_profile, module):
            return None
        return {
            "status": "failed",
            "code": "MODULE_UNAVAILABLE",
            "message": "该模块未在当前版本开放",
        }

    def save_observation_export(self, payload: object = None) -> dict:
        refusal = self._module_refusal("observations")
        if refusal is not None:
            return refusal
        refusal = self._native_io_refusal()
        if refusal is not None:
            return refusal
        if not self._page_ready:
            return {
                "status": "failed",
                "code": "BRIDGE_NOT_READY",
                "message": "页面尚未完成桥接握手，已拒绝保存",
            }
        try:
            return self._save_observation_export_inner(payload)
        except Exception as exc:  # never raise across the JS bridge
            _host_log(
                f"observation export outer failure: {type(exc).__name__}"
            )
            return {
                "status": "failed",
                "code": "EXPORT_SAVE_FAILED",
                "message": "导出保存失败：发生未预期的错误，请重试",
            }

    def _save_observation_export_inner(self, payload: object) -> dict:
        if not isinstance(payload, dict):
            return {
                "status": "failed",
                "code": "INVALID_PAYLOAD",
                "message": "导出保存数据格式不正确",
            }
        export_id = payload.get("export_id")
        if not isinstance(export_id, str) or not export_id or len(export_id) > 128:
            return {
                "status": "failed",
                "code": "INVALID_PAYLOAD",
                "message": "缺少导出凭证",
            }
        filename = _base_name(str(payload.get("filename") or "")).strip()
        if not filename:
            filename = "游戏观察记录.docx"
        if not filename.lower().endswith(_ALLOWED_SUFFIX):
            filename += _ALLOWED_SUFFIX
        with self._save_lock:
            existing = self._observation_save_records.get(export_id)
            if existing is not None:
                if existing.get("filename") != filename:
                    return {
                        "status": "failed",
                        "code": "EXPORT_ATTEMPT_CONFLICT",
                        "message": "同一导出凭证已用于不同文件名",
                    }
                if existing.get("in_flight"):
                    return {
                        "status": "pending",
                        "code": "SAVE_IN_PROGRESS",
                        "message": "导出保存仍在进行中",
                    }
                return dict(existing.get("result") or {"status": "unknown"})
            self._observation_save_records[export_id] = {
                "filename": filename,
                "result": None,
                "in_flight": True,
            }
            self._save_inflight += 1
        try:
            result = self._perform_observation_export(export_id, filename)
        except _LocalApiError as exc:
            _host_log(f"observation export local api: {exc.code}")
            result = {
                "status": "failed",
                "code": exc.code,
                "message": exc.message,
            }
            if exc.retryable:
                result["_forget"] = True
        except Exception as exc:  # noqa: BLE001
            _host_log(
                f"observation export inner failure: {type(exc).__name__}"
            )
            result = {
                "status": "failed",
                "code": "EXPORT_SAVE_FAILED",
                "message": "导出保存失败：发生未预期的错误，请重试",
            }
        _record_export_word_result(result)
        forget = bool(result.pop("_forget", False))
        with self._save_lock:
            self._save_inflight -= 1
            if forget:
                self._observation_save_records.pop(export_id, None)
            else:
                record = self._observation_save_records.get(export_id) or {}
                record["in_flight"] = False
                record["result"] = dict(result)
                self._observation_save_records[export_id] = record
        return result

    def get_observation_export_result(self, payload: object = None) -> dict:
        refusal = self._module_refusal("observations")
        if refusal is not None:
            return refusal
        if not self._page_ready:
            return {"status": "unknown", "code": "BRIDGE_NOT_READY"}
        export_id = ""
        filename = ""
        if isinstance(payload, dict):
            export_id = str(payload.get("export_id") or "")
            filename = _base_name(str(payload.get("filename") or "")).strip()
        if not export_id:
            return {"status": "unknown", "code": "UNKNOWN_EXPORT"}
        with self._save_lock:
            record = self._observation_save_records.get(export_id)
            if record is not None:
                if filename and filename != record.get("filename"):
                    return {
                        "status": "failed",
                        "code": "EXPORT_ATTEMPT_CONFLICT",
                        "message": "同一导出凭证已用于不同文件名",
                    }
                if record.get("in_flight"):
                    return {
                        "status": "pending",
                        "code": "SAVE_IN_PROGRESS",
                        "message": "导出保存仍在进行中",
                    }
                return dict(record.get("result") or {"status": "unknown"})
        try:
            attempt = self._local_json(
                "GET",
                f"/api/observation-exports/"
                f"{urllib.parse.quote(export_id, safe='')}/attempts/latest",
            )
        except _LocalApiError as exc:
            if exc.code == "EXPORT_NOT_FOUND":
                return {"status": "unknown", "code": "EXPORT_NOT_FOUND"}
            return {"status": "unknown", "code": exc.code}
        return self._map_attempt(attempt, filename or "游戏观察记录.docx")

    def reconcile_observation_export_result(self, payload: object = None) -> dict:
        """Re-report a known terminal host result; never download or prompt.

        This is only meaningful after the teacher explicitly asks to recover
        the same fixed preview. It does not create a new token/attempt and it
        does not guess a result: only the terminal status already observed by
        this host process is re-sent idempotently. Read-only result queries
        remain in ``get_observation_export_result`` and never POST.
        """
        refusal = self._module_refusal("observations")
        if refusal is not None:
            return refusal
        if not self._page_ready:
            return {"status": "unknown", "code": "BRIDGE_NOT_READY"}
        export_id = ""
        filename = ""
        if isinstance(payload, dict):
            export_id = str(payload.get("export_id") or "")
            filename = _base_name(str(payload.get("filename") or "")).strip()
        if not export_id:
            return {"status": "unknown", "code": "UNKNOWN_EXPORT"}
        with self._save_lock:
            record = self._observation_save_records.get(export_id)
            if record is None:
                return {"status": "unknown", "code": "EXPORT_NOT_FOUND"}
            if filename and filename != record.get("filename"):
                return {
                    "status": "failed",
                    "code": "EXPORT_ATTEMPT_CONFLICT",
                    "message": "同一导出凭证已用于不同文件名",
                }
            if record.get("in_flight"):
                return {
                    "status": "pending",
                    "code": "SAVE_IN_PROGRESS",
                    "message": "导出保存仍在进行中",
                }
            result = dict(record.get("result") or {"status": "unknown"})
            if not result.get("receipt_pending"):
                return result
            attempt_id = result.get("attempt_id")
            backend_status = {
                "saved": "saved",
                "canceled": "cancelled",
                "failed": "failed",
                "unknown": "indeterminate",
            }.get(str(result.get("status")))
            if not isinstance(attempt_id, str) or not backend_status:
                return result
            record["in_flight"] = True
            self._save_inflight += 1
        confirmed = False
        try:
            confirmed = self._report_observation_attempt(
                export_id,
                attempt_id,
                backend_status,
                byte_size=(
                    result.get("bytes")
                    if backend_status == "saved"
                    else None
                ),
                result_hash=(
                    result.get("result_hash")
                    if backend_status == "saved"
                    else None
                ),
            )
        finally:
            with self._save_lock:
                self._save_inflight -= 1
                record = self._observation_save_records.get(export_id) or record
                record["in_flight"] = False
                if confirmed:
                    result.pop("receipt_pending", None)
                    record["result"] = dict(result)
                self._observation_save_records[export_id] = record
        return result

    def _perform_observation_export(self, export_id: str, filename: str) -> dict:
        quoted = urllib.parse.quote(export_id, safe="")
        try:
            attempt = self._local_json(
                "POST",
                f"/api/observation-exports/{quoted}/attempts",
                {"filename": filename},
            )
        except _LocalApiError as exc:
            exc.retryable = True
            raise
        if attempt.get("should_prompt") is False:
            return self._map_attempt(attempt, filename)
        attempt_id = attempt.get("attempt_id")
        if not isinstance(attempt_id, str) or not attempt_id:
            return {
                "status": "failed",
                "code": "EXPORT_ATTEMPT_INVALID",
                "message": "导出保存尝试无效",
            }
        temp_path: str | None = None
        stage = "download"
        try:
            try:
                temp_path, digest, size = self._download_observation_export(
                    export_id
                )
            except _ExportDownloadError as exc:
                confirmed = self._report_observation_attempt(
                    export_id, attempt_id, "failed"
                )
                return {
                    "status": "failed",
                    "code": exc.code,
                    "message": exc.message,
                    "export_id": export_id,
                    "attempt_id": attempt_id,
                    "receipt_pending": not confirmed,
                }
            stage = "dialog"
            with self._save_mutex:
                try:
                    target = self._choose_target(filename)
                except _SaveDialogError:
                    confirmed = self._report_observation_attempt(
                        export_id, attempt_id, "failed"
                    )
                    return {
                        "status": "failed",
                        "code": "SAVE_DIALOG_FAILED",
                        "message": "无法打开保存对话框，请重试",
                        "export_id": export_id,
                        "attempt_id": attempt_id,
                        "receipt_pending": not confirmed,
                    }
                if target is None:
                    confirmed = self._report_observation_attempt(
                        export_id, attempt_id, "cancelled"
                    )
                    return {
                        "status": "canceled",
                        "export_id": export_id,
                        "attempt_id": attempt_id,
                        "receipt_pending": not confirmed,
                    }
                refusal = self._native_io_refusal()
                if refusal is not None:
                    return {
                        **refusal,
                        "export_id": export_id,
                        "attempt_id": attempt_id,
                        "receipt_pending": True,
                    }
                stage = "write"
                write_result = write_stream_atomic(
                    target,
                    temp_path,
                    expected_hash=digest,
                    expected_size=size,
                )
            if write_result.get("status") == "saved":
                result = {
                    "status": "saved",
                    "bytes": write_result.get("bytes"),
                    "filename": Path(target).name,
                    "export_id": export_id,
                    "attempt_id": attempt_id,
                    "result_hash": digest,
                }
                if not self._report_observation_attempt(
                    export_id,
                    attempt_id,
                    "saved",
                    byte_size=size,
                    result_hash=digest,
                ):
                    result["receipt_pending"] = True
                return result
            if write_result.get("status") == "unknown":
                confirmed = self._report_observation_attempt(
                    export_id, attempt_id, "indeterminate"
                )
                return {
                    "status": "unknown",
                    "code": write_result.get("code") or "SAVE_RESULT_UNKNOWN",
                    "message": write_result.get("message")
                    or "保存结果无法确认，请核对目标文件",
                    "export_id": export_id,
                    "attempt_id": attempt_id,
                    "receipt_pending": not confirmed,
                }
            confirmed = self._report_observation_attempt(
                export_id, attempt_id, "failed"
            )
            return {
                "status": "failed",
                "code": write_result.get("code") or "SAVE_FAILED",
                "message": write_result.get("message") or "文件写入失败",
                "export_id": export_id,
                "attempt_id": attempt_id,
                "receipt_pending": not confirmed,
            }
        except Exception as exc:  # noqa: BLE001 - unexpected stage failure
            _host_log(
                f"observation export stage failure: {type(exc).__name__}"
            )
            if stage in ("download", "dialog"):
                attempt_status = "failed"
                result = {
                    "status": "failed",
                    "code": "EXPORT_SAVE_FAILED",
                    "message": "导出保存失败：发生未预期的错误，请重试",
                    "export_id": export_id,
                    "attempt_id": attempt_id,
                }
            else:
                attempt_status = "indeterminate"
                result = {
                    "status": "unknown",
                    "code": "EXPORT_SAVE_UNKNOWN",
                    "message": "保存结果无法确认，请核对目标文件",
                    "export_id": export_id,
                    "attempt_id": attempt_id,
                }
            confirmed = self._report_observation_attempt(
                export_id, attempt_id, attempt_status
            )
            result["receipt_pending"] = not confirmed
            return result
        finally:
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass

    def _map_attempt(self, attempt: dict, filename: str) -> dict:
        status = attempt.get("status")
        if status == "saved":
            return {
                "status": "saved",
                "bytes": attempt.get("byte_size"),
                "filename": filename,
                "attempt_id": attempt.get("attempt_id"),
            }
        if status == "cancelled":
            return {"status": "canceled", "attempt_id": attempt.get("attempt_id")}
        if status == "failed":
            return {
                "status": "failed",
                "code": "EXPORT_ATTEMPT_FAILED",
                "message": "上一次导出保存失败",
                "attempt_id": attempt.get("attempt_id"),
            }
        if status == "indeterminate":
            return {
                "status": "unknown",
                "code": "SAVE_RESULT_UNKNOWN",
                "message": "保存结果无法确认，请核对目标文件",
                "attempt_id": attempt.get("attempt_id"),
            }
        return {
            "status": "pending",
            "code": "SAVE_IN_PROGRESS",
            "message": "导出保存仍在进行中",
            "attempt_id": attempt.get("attempt_id"),
        }

    def _report_observation_attempt(
        self,
        export_id: str,
        attempt_id: str,
        status: str,
        *,
        byte_size: int | None = None,
        result_hash: str | None = None,
    ) -> bool:
        body: dict[str, object] = {"status": status}
        if byte_size is not None:
            body["byte_size"] = byte_size
        if result_hash is not None:
            body["result_hash"] = result_hash
        try:
            self._local_json(
                "POST",
                f"/api/observation-exports/"
                f"{urllib.parse.quote(export_id, safe='')}/attempts/"
                f"{urllib.parse.quote(attempt_id, safe='')}/result",
                body,
            )
        except _LocalApiError as exc:
            _host_log(f"observation export receipt failed: {exc.code}")
            return False
        except Exception as exc:  # noqa: BLE001
            _host_log(
                f"observation export receipt failed: {type(exc).__name__}"
            )
            return False
        return True

    # -- restricted listening export host channel ------------------------
    def save_listening_export(self, payload: object = None) -> dict:
        refusal = self._module_refusal("listening")
        if refusal is not None:
            return refusal
        refusal = self._native_io_refusal()
        if refusal is not None:
            return refusal
        if not self._page_ready:
            return {
                "status": "failed",
                "code": "BRIDGE_NOT_READY",
                "message": "页面尚未完成桥接握手，已拒绝保存",
            }
        try:
            return self._save_listening_export_inner(payload)
        except Exception as exc:  # never raise across the JS bridge
            _host_log(
                f"listening export outer failure: {type(exc).__name__}"
            )
            return {
                "status": "failed",
                "code": "LISTENING_EXPORT_SAVE_FAILED",
                "message": "倾听记录保存失败：发生未预期的错误，请重试",
            }

    def _save_listening_export_inner(self, payload: object) -> dict:
        if not isinstance(payload, dict) or not set(payload) <= {
            "export_id",
            "filename",
        }:
            return {
                "status": "failed",
                "code": "INVALID_PAYLOAD",
                "message": "倾听导出保存数据格式不正确",
            }
        try:
            export_id = _listening_export_id(payload.get("export_id"))
            filename = _listening_filename(payload.get("filename"))
        except ValueError:
            return {
                "status": "failed",
                "code": "INVALID_PAYLOAD",
                "message": "倾听导出凭证或文件名不合法",
            }
        with self._save_lock:
            existing = self._listening_save_records.get(export_id)
            if existing is not None:
                if existing.get("filename") != filename:
                    return {
                        "status": "failed",
                        "code": "LISTENING_EXPORT_ATTEMPT_CONFLICT",
                        "message": "同一倾听导出凭证已用于不同文件名",
                    }
                if existing.get("in_flight"):
                    return {
                        "status": "pending",
                        "code": "SAVE_IN_PROGRESS",
                        "message": "倾听记录保存仍在进行中",
                    }
                return dict(existing.get("result") or {"status": "unknown"})
            self._listening_save_records[export_id] = {
                "filename": filename,
                "result": None,
                "in_flight": True,
            }
            self._save_inflight += 1
        try:
            result = self._perform_listening_export(export_id, filename)
        except _LocalApiError as exc:
            _host_log(f"listening export local api: {exc.code}")
            result = {
                "status": "failed",
                "code": exc.code,
                "message": exc.message,
            }
            if exc.retryable:
                result["_forget"] = True
        except Exception as exc:  # noqa: BLE001
            _host_log(
                f"listening export inner failure: {type(exc).__name__}"
            )
            result = {
                "status": "failed",
                "code": "LISTENING_EXPORT_SAVE_FAILED",
                "message": "倾听记录保存失败：发生未预期的错误，请重试",
            }
        _record_export_word_result(result)
        forget = bool(result.pop("_forget", False))
        with self._save_lock:
            self._save_inflight -= 1
            if forget:
                self._listening_save_records.pop(export_id, None)
            else:
                record = self._listening_save_records.get(export_id) or {}
                record["in_flight"] = False
                record["result"] = dict(result)
                self._listening_save_records[export_id] = record
        return result

    def get_listening_export_result(self, payload: object = None) -> dict:
        refusal = self._module_refusal("listening")
        if refusal is not None:
            return refusal
        if not self._page_ready:
            return {"status": "unknown", "code": "BRIDGE_NOT_READY"}
        export_id = ""
        filename = ""
        if not isinstance(payload, dict) or not set(payload) <= {
            "export_id",
            "filename",
        }:
            return {"status": "failed", "code": "INVALID_PAYLOAD"}
        if isinstance(payload, dict):
            export_id = str(payload.get("export_id") or "")
            if payload.get("filename") is not None:
                try:
                    filename = _listening_filename(payload.get("filename"))
                except ValueError:
                    return {"status": "failed", "code": "INVALID_PAYLOAD"}
        if not export_id:
            return {"status": "unknown", "code": "UNKNOWN_EXPORT"}
        with self._save_lock:
            record = self._listening_save_records.get(export_id)
            if record is None:
                return {"status": "unknown", "code": "EXPORT_NOT_FOUND"}
            if filename and filename != record.get("filename"):
                return {
                    "status": "failed",
                    "code": "LISTENING_EXPORT_ATTEMPT_CONFLICT",
                    "message": "同一倾听导出凭证已用于不同文件名",
                }
            if record.get("in_flight"):
                return {
                    "status": "pending",
                    "code": "SAVE_IN_PROGRESS",
                    "message": "倾听记录保存仍在进行中",
                }
            return dict(record.get("result") or {"status": "unknown"})

    def _perform_listening_export(self, export_id: str, filename: str) -> dict:
        quoted = urllib.parse.quote(export_id, safe="")
        owner = secrets.token_urlsafe(18)
        try:
            pin = self._local_json(
                "POST",
                f"/api/listening-exports/{quoted}/pin",
                {"owner": owner},
            )
        except _LocalApiError as exc:
            exc.retryable = True
            raise
        expected_size = pin.get("bytes")
        expected_hash = pin.get("sha256")
        if (
            not isinstance(expected_size, int)
            or expected_size <= 0
            or expected_size > MAX_LISTENING_EXPORT_BYTES
            or not isinstance(expected_hash, str)
            or len(expected_hash) != 64
        ):
            self._unpin_listening_export(export_id, owner)
            return {
                "status": "failed",
                "code": "LISTENING_EXPORT_INVALID",
                "message": "倾听导出凭证内容不合法",
                "export_id": export_id,
            }
        temp_path: str | None = None
        stage = "download"
        try:
            try:
                temp_path, digest, size = self._download_listening_export(
                    export_id
                )
            except _ExportDownloadError as exc:
                self._unpin_listening_export(export_id, owner)
                return {
                    "status": "failed",
                    "code": exc.code,
                    "message": exc.message,
                    "export_id": export_id,
                }
            if digest != expected_hash or size != expected_size:
                self._unpin_listening_export(export_id, owner)
                return {
                    "status": "failed",
                    "code": "LISTENING_EXPORT_INVALID",
                    "message": "倾听导出凭证与下载内容不一致",
                    "export_id": export_id,
                }
            stage = "dialog"
            with self._save_mutex:
                try:
                    target = self._choose_target(filename)
                except _SaveDialogError:
                    self._unpin_listening_export(export_id, owner)
                    return {
                        "status": "failed",
                        "code": "SAVE_DIALOG_FAILED",
                        "message": "无法打开保存对话框，请重试",
                        "export_id": export_id,
                    }
                if target is None:
                    self._unpin_listening_export(export_id, owner)
                    return {
                        "status": "canceled",
                        "export_id": export_id,
                    }
                refusal = self._native_io_refusal()
                if refusal is not None:
                    self._unpin_listening_export(export_id, owner)
                    return {**refusal, "export_id": export_id}
                stage = "write"
                write_result = write_stream_atomic(
                    target,
                    temp_path,
                    expected_hash=digest,
                    expected_size=size,
                    max_bytes=MAX_LISTENING_EXPORT_BYTES,
                )
            status = write_result.get("status")
            if status == "saved":
                self._unpin_listening_export(export_id, owner)
                return {
                    "status": "saved",
                    "bytes": write_result.get("bytes"),
                    "filename": Path(target).name,
                    "export_id": export_id,
                    "result_hash": digest,
                }
            if status == "unknown":
                # Keep the export pinned: an unknown terminal result must not
                # be reported as saved and must not be evicted underneath the
                # teacher's file check.
                return {
                    "status": "unknown",
                    "code": write_result.get("code") or "SAVE_RESULT_UNKNOWN",
                    "message": write_result.get("message")
                    or "保存结果无法确认，请核对目标文件",
                    "export_id": export_id,
                }
            self._unpin_listening_export(export_id, owner)
            return {
                "status": "failed",
                "code": write_result.get("code") or "SAVE_FAILED",
                "message": write_result.get("message") or "文件写入失败",
                "export_id": export_id,
            }
        except Exception as exc:  # noqa: BLE001 - unexpected stage failure
            _host_log(
                f"listening export stage failure: {type(exc).__name__}"
            )
            if stage in ("download", "dialog"):
                self._unpin_listening_export(export_id, owner)
                return {
                    "status": "failed",
                    "code": "LISTENING_EXPORT_SAVE_FAILED",
                    "message": "倾听记录保存失败：发生未预期的错误，请重试",
                    "export_id": export_id,
                }
            return {
                "status": "unknown",
                "code": "LISTENING_EXPORT_SAVE_UNKNOWN",
                "message": "保存结果无法确认，请核对目标文件",
                "export_id": export_id,
            }
        finally:
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass

    def _unpin_listening_export(self, export_id: str, owner: str) -> None:
        try:
            self._local_json(
                "POST",
                f"/api/listening-exports/"
                f"{urllib.parse.quote(export_id, safe='')}/unpin",
                {"owner": owner},
            )
        except Exception as exc:  # noqa: BLE001 - pin is advisory
            _host_log(
                f"listening export unpin failed: {type(exc).__name__}"
            )

    def _download_listening_export(
        self, export_id: str
    ) -> tuple[str, str, int]:
        path = (
            f"/api/listening-exports/"
            f"{urllib.parse.quote(export_id, safe='')}/content"
        )
        headers = self._local_headers()
        headers["Accept"] = LISTENING_EXPORT_MIME
        connection = self._local_connection(
            timeout=LISTENING_EXPORT_TIMEOUT_SECONDS
        )
        guard = _DeadlineGuard(
            connection, LISTENING_EXPORT_TIMEOUT_SECONDS
        )
        deadline = time.monotonic() + LISTENING_EXPORT_TIMEOUT_SECONDS
        per_socket = LISTENING_EXPORT_TIMEOUT_SECONDS
        fd, temp_name = tempfile.mkstemp(
            prefix="kgm-listening-export-", suffix=".docx"
        )
        total = 0
        digest = ""
        expected_digest = ""
        expected_size: int | None = None
        try:
            try:
                self._set_remaining_timeout(connection, deadline, per_socket)
                connection.request("GET", path, headers=headers)
                self._set_remaining_timeout(connection, deadline, per_socket)
                response = connection.getresponse()
                guard.attach_response(response)
                status = response.status
                if 300 <= status < 400:
                    raise _ExportDownloadError(
                        "EXPORT_LOCAL_API_REDIRECT",
                        "本地导出服务返回了不允许的重定向",
                    )
                if status >= 400:
                    raw = self._read_response_bounded(
                        response,
                        connection,
                        deadline=deadline,
                        per_socket=per_socket,
                        limit=OBSERVATION_EXPORT_JSON_LIMIT,
                    )
                    code = "EXPORT_DOWNLOAD_FAILED"
                    message = "下载倾听导出文件失败"
                    try:
                        parsed = json.loads(raw.decode("utf-8"))
                        error = (
                            parsed.get("error")
                            if isinstance(parsed, dict)
                            else None
                        )
                        if isinstance(error, dict):
                            code = str(error.get("code") or code)
                            message = str(error.get("message") or message)
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        pass
                    raise _ExportDownloadError(code, message)
                if status != 200:
                    raise _ExportDownloadError(
                        "EXPORT_DOWNLOAD_INVALID",
                        "本地导出服务响应无效",
                    )
                mime = (
                    str(response.getheader("Content-Type") or "")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                if mime != LISTENING_EXPORT_MIME:
                    raise _ExportDownloadError(
                        "EXPORT_DOWNLOAD_INVALID",
                        "倾听导出文件类型无效",
                    )
                length_header = response.getheader("Content-Length")
                if length_header is not None:
                    try:
                        expected_size = int(length_header)
                    except ValueError:
                        raise _ExportDownloadError(
                            "EXPORT_DOWNLOAD_INVALID",
                            "倾听导出文件长度无效",
                        ) from None
                    if (
                        expected_size <= 0
                        or expected_size > MAX_LISTENING_EXPORT_BYTES
                    ):
                        raise _ExportDownloadError(
                            "EXPORT_TOO_LARGE",
                            "倾听导出文件超过技术上限",
                        )
                expected_digest = str(
                    response.getheader("X-Content-SHA256") or ""
                )
                if len(expected_digest) != 64:
                    raise _ExportDownloadError(
                        "EXPORT_DOWNLOAD_INVALID",
                        "倾听导出文件缺少有效摘要",
                    )
                hasher = hashlib.sha256()
                read1 = getattr(response, "read1", None)
                with os.fdopen(fd, "wb") as handle:
                    fd = -1
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("listening export deadline")
                        if connection.sock is not None:
                            connection.sock.settimeout(
                                min(per_socket, remaining)
                            )
                        want = min(
                            OBSERVATION_EXPORT_CHUNK,
                            MAX_LISTENING_EXPORT_BYTES + 1 - total,
                        )
                        if want <= 0:
                            raise _ExportDownloadError(
                                "EXPORT_TOO_LARGE",
                                "倾听导出文件超过技术上限",
                            )
                        chunk = (
                            read1(want)
                            if read1 is not None
                            else response.read(want)
                        )
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_LISTENING_EXPORT_BYTES:
                            raise _ExportDownloadError(
                                "EXPORT_TOO_LARGE",
                                "倾听导出文件超过技术上限",
                            )
                        hasher.update(chunk)
                        handle.write(chunk)
                    handle.flush()
                    os.fsync(handle.fileno())
                if time.monotonic() > deadline or guard.expired.is_set():
                    raise TimeoutError("listening export deadline")
                digest = hasher.hexdigest()
            except _ExportDownloadError:
                raise
            except ValueError as exc:
                raise _ExportDownloadError(
                    "EXPORT_DOWNLOAD_INVALID",
                    "倾听导出文件响应过大或无效",
                ) from exc
            except TimeoutError as exc:
                raise _ExportDownloadError(
                    "EXPORT_DOWNLOAD_TIMEOUT",
                    "下载倾听导出文件超时",
                ) from exc
            except (OSError, http.client.HTTPException) as exc:
                if guard.expired.is_set():
                    raise _ExportDownloadError(
                        "EXPORT_DOWNLOAD_TIMEOUT",
                        "下载倾听导出文件超时",
                    ) from exc
                raise _ExportDownloadError(
                    "EXPORT_TEMP_WRITE_FAILED",
                    "写入倾听导出临时文件失败",
                ) from exc
            if total <= 0:
                raise _ExportDownloadError(
                    "EXPORT_DOWNLOAD_INVALID",
                    "倾听导出文件为空",
                )
            if expected_size is not None and total != expected_size:
                raise _ExportDownloadError(
                    "EXPORT_DOWNLOAD_TRUNCATED",
                    "倾听导出文件下载不完整",
                )
            if digest != expected_digest:
                raise _ExportDownloadError(
                    "EXPORT_DOWNLOAD_INVALID",
                    "倾听导出文件摘要不一致",
                )
            problem = validate_docx_file(temp_name)
            if problem is not None:
                raise _ExportDownloadError(
                    "EXPORT_DOWNLOAD_INVALID",
                    "下载的倾听 Word 文件结构无效",
                )
            return temp_name, digest, total
        except Exception:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        finally:
            guard.cancel()
            connection.close()

    def _weekly_manager_ready(self):
        manager = self._weekly_export_manager
        if manager is None or bool(getattr(manager, "is_closed", False)):
            return None
        return manager

    def _weekly_cached_result(self, payload: object) -> dict | None:
        if not isinstance(payload, dict) or set(payload) != {"export_id", "filename"}:
            return None
        try:
            export_id = _weekly_export_id(payload.get("export_id"))
            filename = _weekly_filename(payload.get("filename"))
        except ValueError:
            return None
        with self._save_lock:
            existing = self._weekly_save_records.get(export_id)
            if existing is None:
                return None
            if existing.get("filename") != filename:
                return {"status": "failed", "code": "WEEKLY_EXPORT_ATTEMPT_CONFLICT",
                        "message": "同一导出凭证已用于不同文件名"}
            if existing.get("in_flight"):
                return {"status": "pending", "code": "SAVE_IN_PROGRESS",
                        "message": "周计划导出保存仍在进行中",
                        "export_id": export_id, "filename": filename}
            return dict(existing.get("result") or {
                "status": "unknown", "export_id": export_id, "filename": filename})

    def save_weekly_export(self, payload: object = None) -> dict:
        cached = self._weekly_cached_result(payload)
        if cached is not None:
            return cached
        if not self._page_ready:
            return {"status": "failed", "code": "BRIDGE_NOT_READY",
                    "message": "页面尚未完成桥接握手，已拒绝保存"}
        refusal = self._native_io_refusal()
        if refusal is not None:
            return refusal
        try:
            return self._save_weekly_export_inner(payload)
        except Exception as exc:
            _host_log(f"weekly export outer failure: {type(exc).__name__}")
            return {"status": "failed", "code": "WEEKLY_EXPORT_SAVE_FAILED",
                    "message": "周计划导出保存失败，请重试"}
    def _save_weekly_export_inner(self, payload: object) -> dict:
        if not isinstance(payload, dict) or set(payload) != {"export_id", "filename"}:
            return {"status": "failed", "code": "INVALID_PAYLOAD",
                    "message": "周计划导出参数不正确"}
        try:
            export_id = _weekly_export_id(payload.get("export_id"))
            filename = _weekly_filename(payload.get("filename"))
        except ValueError:
            return {"status": "failed", "code": "INVALID_PAYLOAD",
                    "message": "周计划导出凭证或文件名校验失败"}
        manager = self._weekly_manager_ready()
        if manager is None:
            return {"status": "failed", "code": "WEEKLY_EXPORT_UNAVAILABLE",
                    "message": "周计划导出暂时不可用",
                    "export_id": export_id, "filename": filename}
        with self._save_lock:
            existing = self._weekly_save_records.get(export_id)
            if existing is not None:
                if existing.get("filename") != filename:
                    return {"status": "failed", "code": "WEEKLY_EXPORT_ATTEMPT_CONFLICT",
                            "message": "同一导出凭证已用于不同文件名"}
                if existing.get("in_flight"):
                    return {"status": "pending", "code": "SAVE_IN_PROGRESS",
                            "message": "周计划导出保存仍在进行中",
                            "export_id": export_id, "filename": filename}
                return dict(existing.get("result") or {
                    "status": "unknown", "export_id": export_id, "filename": filename})
            self._weekly_save_records[export_id] = {
                "filename": filename, "result": None, "in_flight": True,
            }
            self._save_inflight += 1
        try:
            with manager.activity(
                kind="native",
                launch_id=self._weekly_export_launch_id,
                session_scope=self._weekly_export_session_scope,
            ) as epoch:
                result = self._perform_weekly_export(
                    manager, epoch, export_id, filename
                )
        except Exception as exc:
            _host_log(f"weekly export failure: {type(exc).__name__}")
            result = {"status": "failed", "code": "WEEKLY_EXPORT_SAVE_FAILED",
                      "message": "周计划导出保存失败，请重试",
                      "export_id": export_id, "filename": filename}
        _record_export_word_result(result)
        receipt_hash = result.pop("_receipt_hash", None)
        terminal_payload = result.pop("_terminal_payload", None)
        with self._save_lock:
            self._save_inflight -= 1
            record = self._weekly_save_records.get(export_id) or {}
            record["in_flight"] = False
            record["result"] = dict(result)
            record["filename"] = filename
            record["receipt_hash"] = receipt_hash
            record["terminal_payload"] = terminal_payload
            self._weekly_save_records[export_id] = record
        return result
    def _perform_weekly_export(
        self, manager, epoch: int, export_id: str, filename: str
    ) -> dict:
        quoted = urllib.parse.quote(export_id, safe="")
        try:
            attempt = self._local_json(
                "POST",
                f"/api/weekly-exports/{quoted}/attempts",
                {"filename": filename},
            )
        except _LocalApiError as exc:
            return {"status": "unknown", "code": "WEEKLY_EXPORT_ATTEMPT_UNKNOWN",
                    "message": exc.message, "export_id": export_id,
                    "filename": filename}
        if not isinstance(attempt, dict):
            return {"status": "unknown", "code": "WEEKLY_EXPORT_ATTEMPT_UNKNOWN",
                    "message": "周计划导出尝试结果无法确认",
                    "export_id": export_id, "filename": filename}
        if attempt.get("should_prompt") is False:
            return self._map_weekly_attempt(attempt, export_id, filename)
        if attempt.get("should_prompt") is not True:
            return {"status": "failed", "code": "WEEKLY_EXPORT_ATTEMPT_INVALID",
                    "message": "周计划导出尝试无效",
                    "export_id": export_id, "filename": filename}
        attempt_id = attempt.get("attempt_id")
        if not isinstance(attempt_id, str) or not attempt_id:
            return {"status": "failed", "code": "WEEKLY_EXPORT_ATTEMPT_INVALID",
                    "message": "周计划导出尝试无效",
                    "export_id": export_id, "filename": filename}
        try:
            download = self._download_weekly_export(manager, export_id)
        except _ExportDownloadError as exc:
            confirmed = self._report_weekly_attempt(
                export_id, attempt_id, "failed", filename=filename
            )
            return {"status": "failed", "code": exc.code, "message": exc.message,
                    "export_id": export_id, "attempt_id": attempt_id,
                    "filename": filename, "receipt_pending": not confirmed}
        except Exception as exc:
            _host_log(f"weekly download manager failure: {type(exc).__name__}")
            confirmed = self._report_weekly_attempt(
                export_id, attempt_id, "failed", filename=filename
            )
            return {"status": "failed", "code": "WEEKLY_EXPORT_DOWNLOAD_FAILED",
                    "message": "周计划导出下载或临时文件不可用",
                    "export_id": export_id, "attempt_id": attempt_id,
                    "filename": filename, "receipt_pending": not confirmed}
        reader = download["reader"]
        temp = download["temp"]
        digest = download["digest"]
        size = download["size"]
        expires_at = download["expires_at"]
        try:
            with self._save_mutex:
                refusal = self._native_io_refusal()
                if refusal is not None:
                    return {**refusal, "export_id": export_id,
                            "attempt_id": attempt_id, "filename": filename,
                            "receipt_pending": True}
                if manager.is_closed:
                    return {"status": "failed", "code": "WEEKLY_EXPORT_UNAVAILABLE",
                            "message": "周计划导出暂时不可用",
                            "export_id": export_id, "attempt_id": attempt_id,
                            "filename": filename, "receipt_pending": True}
                if datetime.now(timezone.utc) >= expires_at:
                    confirmed = self._report_weekly_attempt(
                        export_id, attempt_id, "failed", filename=filename
                    )
                    return {"status": "failed", "code": "WEEKLY_EXPORT_EXPIRED",
                            "message": "周计划导出已过有效期，未打开保存对话框",
                            "export_id": export_id, "attempt_id": attempt_id,
                            "filename": filename, "receipt_pending": not confirmed}
                try:
                    with manager.publish(
                        epoch=epoch,
                        launch_id=self._weekly_export_launch_id,
                        session_scope=self._weekly_export_session_scope,
                    ):
                        pass
                except Exception as exc:
                    _host_log(f"weekly pre-dialog publish failed: {type(exc).__name__}")
                    confirmed = self._report_weekly_attempt(
                        export_id, attempt_id, "failed", filename=filename
                    )
                    return {"status": "failed", "code": "WEEKLY_EXPORT_UNAVAILABLE",
                            "message": "周计划导出生命周期已变化",
                            "export_id": export_id, "attempt_id": attempt_id,
                            "filename": filename, "receipt_pending": not confirmed}
                try:
                    target = self._choose_target(filename)
                except _SaveDialogError:
                    confirmed = self._report_weekly_attempt(
                        export_id, attempt_id, "failed", filename=filename
                    )
                    return {"status": "failed", "code": "SAVE_DIALOG_FAILED",
                            "message": "无法打开保存对话框，请重试",
                            "export_id": export_id, "attempt_id": attempt_id,
                            "filename": filename, "receipt_pending": not confirmed}
                if target is None:
                    confirmed = self._report_weekly_attempt(
                        export_id, attempt_id, "cancelled", filename=filename
                    )
                    return {"status": "canceled", "export_id": export_id,
                            "attempt_id": attempt_id, "filename": filename,
                            "receipt_pending": not confirmed}
                refusal = self._native_io_refusal()
                if refusal is not None:
                    return {**refusal, "export_id": export_id,
                            "attempt_id": attempt_id, "filename": filename,
                            "receipt_pending": True}
                try:
                    with manager.publish(
                        epoch=epoch,
                        launch_id=self._weekly_export_launch_id,
                        session_scope=self._weekly_export_session_scope,
                    ):
                        writer = _write_weekly_atomic(
                            target, reader, expected_hash=digest, expected_size=size
                        )
                except Exception as exc:
                    _host_log(f"weekly export publish failed: {type(exc).__name__}")
                    return {"status": "failed", "code": "WEEKLY_EXPORT_UNAVAILABLE",
                            "message": "周计划导出写入被生命周期限制",
                            "export_id": export_id, "attempt_id": attempt_id,
                            "filename": filename, "receipt_pending": True}
            if writer.get("status") == "saved":
                confirmed = self._report_weekly_attempt(
                    export_id, attempt_id, "saved", filename=filename,
                    byte_size=size, result_hash=digest,
                )
                result = {"status": "saved", "bytes": size,
                          "export_id": export_id, "attempt_id": attempt_id,
                          "filename": filename, "_receipt_hash": digest}
                if not confirmed:
                    result["receipt_pending"] = True
                return result
            if writer.get("status") == "unknown":
                confirmed = self._report_weekly_attempt(
                    export_id, attempt_id, "indeterminate", filename=filename
                )
                return {"status": "unknown", "code": "SAVE_RESULT_UNKNOWN",
                        "message": "替换已执行但结果无法确认，请核对目标文件",
                        "export_id": export_id, "attempt_id": attempt_id,
                        "filename": filename, "receipt_pending": not confirmed,
                        "_terminal_payload": {"attempt_id": attempt_id,
                                              "filename": filename,
                                              "status": "indeterminate",
                                              "byte_size": 0, "result_hash": None}}
            confirmed = self._report_weekly_attempt(
                export_id, attempt_id, "failed", filename=filename
            )
            return {"status": "failed", "code": writer.get("code") or "SAVE_FAILED",
                    "message": writer.get("message") or "文件写入失败",
                    "export_id": export_id, "attempt_id": attempt_id,
                    "filename": filename, "receipt_pending": not confirmed}
        finally:
            self._release_weekly_resources(reader, temp)

    def _release_weekly_resources(self, reader, temp) -> None:
        for label, action in (("reader", reader.close), ("temp", temp.abort)):
            for attempt in range(2):
                try:
                    action()
                    break
                except Exception as exc:
                    _host_log(f"weekly cleanup {label} failed: {type(exc).__name__}")
                    if attempt == 1:
                        break
    def _download_weekly_export(self, manager, export_id: str) -> dict:
        path = f"/api/weekly-exports/{urllib.parse.quote(export_id, safe='')}/content"
        headers = self._local_headers()
        headers["Accept"] = WEEKLY_EXPORT_MIME
        temp = manager.create_owned_temp(owner="host:weekly", suffix=".docx")
        reader = None
        connection = None
        guard = None
        try:
            connection = self._local_connection(timeout=WEEKLY_EXPORT_TIMEOUT_SECONDS)
            guard = _DeadlineGuard(connection, WEEKLY_EXPORT_TIMEOUT_SECONDS)
            deadline = time.monotonic() + WEEKLY_EXPORT_TIMEOUT_SECONDS
            per_socket = WEEKLY_EXPORT_TIMEOUT_SECONDS
            self._set_remaining_timeout(connection, deadline, per_socket)
            connection.request("GET", path, headers=headers)
            self._set_remaining_timeout(connection, deadline, per_socket)
            response = connection.getresponse()
            guard.attach_response(response)
            status = response.status
            if 300 <= status < 400:
                raise _ExportDownloadError("EXPORT_LOCAL_API_REDIRECT",
                                           "本地导出服务返回了不允许的重定向")
            if status != 200:
                raise _ExportDownloadError("EXPORT_DOWNLOAD_FAILED",
                                           "下载周计划导出文件失败")
            if response.getheader("Content-Type") != WEEKLY_EXPORT_MIME:
                raise _ExportDownloadError("EXPORT_DOWNLOAD_INVALID",
                                           "周计划导出文件类型无效")
            if response.getheader("Cache-Control") != "no-store":
                raise _ExportDownloadError("EXPORT_DOWNLOAD_INVALID",
                                           "周计划导出缓存策略无效")
            disposition = str(response.getheader("Content-Disposition") or "")
            if disposition.split(";", 1)[0].strip().lower() != "attachment":
                raise _ExportDownloadError("EXPORT_DOWNLOAD_INVALID",
                                           "周计划导出响应不是附件")
            length_header = response.getheader("Content-Length")
            if not isinstance(length_header, str) or not length_header.isdigit():
                raise _ExportDownloadError("EXPORT_DOWNLOAD_INVALID",
                                           "周计划导出缺少有效长度")
            expected_size = int(length_header)
            if expected_size <= 0 or expected_size > WEEKLY_EXPORT_MAX_BYTES:
                raise _ExportDownloadError("EXPORT_TOO_LARGE",
                                           "周计划导出文件超过技术上限")
            expected_digest = str(response.getheader("X-Content-SHA256") or "")
            if re.fullmatch(r"[0-9a-f]{64}", expected_digest) is None:
                raise _ExportDownloadError("EXPORT_DOWNLOAD_INVALID",
                                           "周计划导出缺少有效摘要")
            expires_at = _weekly_expiry(response.getheader("X-Export-Expires-At"))
            hasher = hashlib.sha256()
            total = 0
            read1 = getattr(response, "read1", None)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("weekly export download deadline")
                if connection.sock is not None:
                    connection.sock.settimeout(min(per_socket, remaining))
                want = min(OBSERVATION_EXPORT_CHUNK, expected_size + 1 - total)
                chunk = read1(want) if read1 is not None else response.read(want)
                if not chunk:
                    break
                total += len(chunk)
                if total > expected_size:
                    raise _ExportDownloadError("EXPORT_DOWNLOAD_INVALID",
                                               "周计划导出长度不一致")
                hasher.update(chunk)
                temp.handle.write(chunk)
            temp.handle.flush()
            if total != expected_size or hasher.hexdigest() != expected_digest:
                raise _ExportDownloadError("EXPORT_DOWNLOAD_INVALID",
                                           "周计划导出长度或摘要不一致")
            if guard.expired.is_set():
                raise _ExportDownloadError("EXPORT_DOWNLOAD_TIMEOUT",
                                           "下载周计划导出文件超时")
            reader = manager.finish_owned_temp(temp.token)
            if reader.size != expected_size:
                raise _ExportDownloadError("EXPORT_DOWNLOAD_INVALID",
                                           "周计划导出文件大小不一致")
            problem = _validate_weekly_docx_reader(reader)
            if problem is not None:
                raise _ExportDownloadError("EXPORT_DOWNLOAD_INVALID",
                                           "下载的 Word 文件结构无效")
            reader.seek(0)
            completed = True
            return {"reader": reader, "temp": temp, "digest": expected_digest,
                    "size": expected_size, "expires_at": expires_at}
        except _ExportDownloadError:
            raise
        except ValueError as exc:
            raise _ExportDownloadError("EXPORT_DOWNLOAD_INVALID",
                                       "周计划导出响应无效") from exc
        except TimeoutError as exc:
            raise _ExportDownloadError("EXPORT_DOWNLOAD_TIMEOUT",
                                       "下载周计划导出文件超时") from exc
        except (OSError, http.client.HTTPException) as exc:
            if guard is not None and guard.expired.is_set():
                raise _ExportDownloadError("EXPORT_DOWNLOAD_TIMEOUT",
                                           "下载周计划导出文件超时") from exc
            raise _ExportDownloadError("EXPORT_TEMP_WRITE_FAILED",
                                       "写入周计划导出临时文件失败") from exc
        finally:
            if guard is not None:
                guard.cancel()
            if connection is not None:
                connection.close()
            if not locals().get("completed", False):
                if reader is not None:
                    try:
                        reader.close()
                    except Exception:
                        pass
                try:
                    temp.abort()
                except Exception:
                    pass
    def _report_weekly_attempt(
        self, export_id: str, attempt_id: str, status: str, *,
        filename: str, byte_size: int | None = None,
        result_hash: str | None = None,
    ) -> bool:
        body = {
            "attempt_id": attempt_id,
            "filename": filename,
            "status": status,
            "byte_size": byte_size if byte_size is not None else 0,
            "result_hash": result_hash,
        }
        try:
            self._local_json(
                "POST",
                f"/api/weekly-exports/{urllib.parse.quote(export_id, safe='')}"
                f"/attempts/result",
                body,
            )
        except Exception as exc:
            _host_log(f"weekly export receipt failed: {type(exc).__name__}")
            return False
        return True

    def _map_weekly_attempt(self, attempt: dict, export_id: str, filename: str) -> dict:
        status = attempt.get("status")
        attempt_id = attempt.get("attempt_id")
        base = {"export_id": export_id, "filename": filename}
        if isinstance(attempt_id, str):
            base["attempt_id"] = attempt_id
        if status == "saved":
            return {**base, "status": "saved", "bytes": attempt.get("byte_size")}
        if status == "cancelled":
            return {**base, "status": "canceled"}
        if status == "failed":
            return {**base, "status": "failed", "code": "WEEKLY_EXPORT_ATTEMPT_FAILED",
                    "message": "上一次周计划导出保存失败"}
        if status == "indeterminate":
            return {**base, "status": "unknown", "code": "SAVE_RESULT_UNKNOWN",
                    "message": "周计划导出保存结果无法确认"}
        return {**base, "status": "pending", "code": "SAVE_IN_PROGRESS",
                "message": "周计划导出保存仍在进行中"}
    def get_weekly_export_result(self, payload: object = None) -> dict:
        if not isinstance(payload, dict) or set(payload) != {"export_id", "filename"}:
            return {"status": "unknown", "code": "INVALID_PAYLOAD"}
        try:
            export_id = _weekly_export_id(payload.get("export_id"))
            filename = _weekly_filename(payload.get("filename"))
        except ValueError:
            return {"status": "unknown", "code": "INVALID_PAYLOAD"}
        record = None
        local = None
        with self._save_lock:
            record = self._weekly_save_records.get(export_id)
            if record is not None:
                if record.get("filename") != filename:
                    return {"status": "failed", "code": "WEEKLY_EXPORT_ATTEMPT_CONFLICT",
                            "message": "同一导出凭证已用于不同文件名"}
                if record.get("in_flight"):
                    return {"status": "pending", "code": "SAVE_IN_PROGRESS",
                            "export_id": export_id, "filename": filename}
                local = dict(record.get("result") or {})
                status = local.get("status")
                terminal = record.get("terminal_payload")
                if status in ("saved", "failed", "canceled") or (
                    status == "unknown" and isinstance(terminal, dict)
                ):
                    if local.get("receipt_pending") and self._page_ready and not self._retired and not self._native_io_blocked:
                        manager = self._weekly_manager_ready()
                        attempt_id = local.get("attempt_id")
                        backend_status = {"saved": "saved", "failed": "failed",
                                          "canceled": "cancelled",
                                          "unknown": "indeterminate"}.get(status)
                        if manager is not None and isinstance(attempt_id, str) and backend_status:
                            local["_receipt_retry"] = backend_status
                    if not local.get("_receipt_retry"):
                        return local
        if record is not None and local is not None and local.get("_receipt_retry"):
            retry_status = local.pop("_receipt_retry")
            confirmed = self._report_weekly_attempt(
                export_id, str(local.get("attempt_id")), retry_status,
                filename=filename,
                byte_size=local.get("bytes") if local.get("status") == "saved" else 0,
                result_hash=record.get("receipt_hash") if local.get("status") == "saved" else None,
            )
            with self._save_lock:
                current = self._weekly_save_records.get(export_id) or {}
                if confirmed:
                    local.pop("receipt_pending", None)
                    current["result"] = dict(local)
                    current["receipt_hash"] = record.get("receipt_hash")
                self._weekly_save_records[export_id] = current
            return local
        if record is not None and local is not None and local.get("status") in ("unknown", "pending"):
            if not self._page_ready or self._retired or self._native_io_blocked:
                return local
        if not self._page_ready or self._retired or self._native_io_blocked:
            return {"status": "unknown", "code": "BRIDGE_NOT_READY",
                    "export_id": export_id, "filename": filename}
        try:
            latest = self._local_json(
                "GET",
                f"/api/weekly-exports/{urllib.parse.quote(export_id, safe='')}"
                f"/attempts/latest?filename={urllib.parse.quote(filename, safe='')}",
            )
        except _LocalApiError as exc:
            if exc.code == "EXPORT_NOT_FOUND":
                return {"status": "unknown", "code": "WEEKLY_EXPORT_NOT_FOUND",
                        "export_id": export_id, "filename": filename}
            return {"status": "unknown", "code": exc.code,
                    "export_id": export_id, "filename": filename}
        return self._map_weekly_attempt(latest, export_id, filename)

    def _local_connection(
        self, *, timeout: float = 30.0
    ) -> http.client.HTTPConnection:
        """Fixed loopback connection: no proxy, no redirect, no DNS."""
        if not self._service_port:
            raise _LocalApiError(
                "EXPORT_LOCAL_API_UNAVAILABLE",
                "本地导出服务不可用",
                retryable=True,
            )
        return http.client.HTTPConnection(
            "127.0.0.1", int(self._service_port), timeout=timeout
        )

    def _local_headers(self) -> dict[str, str]:
        port = int(self._service_port or 0)
        return {
            "Host": f"127.0.0.1:{port}",
            "Origin": f"http://127.0.0.1:{port}",
            "X-App-Session": self._launch_token,
            "Accept": "application/json",
        }

    def _set_remaining_timeout(
        self,
        connection: http.client.HTTPConnection,
        deadline: float,
        per_socket: float,
    ) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("local api deadline")
        timeout = min(per_socket, remaining)
        connection.timeout = timeout
        if connection.sock is not None:
            connection.sock.settimeout(timeout)

    def _read_response_bounded(
        self,
        response: http.client.HTTPResponse,
        connection: http.client.HTTPConnection,
        *,
        deadline: float,
        per_socket: float,
        limit: int,
    ) -> bytes:
        chunks: list[bytes] = []
        total = 0
        read1 = getattr(response, "read1", None)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("local api deadline")
            if connection.sock is not None:
                connection.sock.settimeout(min(per_socket, remaining))
            want = min(4096, limit + 1 - total)
            if want <= 0:
                raise ValueError("local api response too large")
            chunk = read1(want) if read1 is not None else response.read(want)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise ValueError("local api response too large")
            chunks.append(chunk)
        if time.monotonic() > deadline:
            raise TimeoutError("local api deadline")
        return b"".join(chunks)

    def _local_json(
        self, method: str, path: str, body: dict | None = None
    ) -> dict:
        data = None
        headers = self._local_headers()
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        deadline = time.monotonic() + OBSERVATION_EXPORT_JSON_DEADLINE_SECONDS
        per_socket = OBSERVATION_EXPORT_JSON_TIMEOUT_SECONDS
        connection = self._local_connection(
            timeout=min(per_socket, OBSERVATION_EXPORT_JSON_DEADLINE_SECONDS)
        )
        guard = _DeadlineGuard(connection, OBSERVATION_EXPORT_JSON_DEADLINE_SECONDS)
        try:
            self._set_remaining_timeout(connection, deadline, per_socket)
            connection.request(method, path, body=data, headers=headers)
            self._set_remaining_timeout(connection, deadline, per_socket)
            response = connection.getresponse()
            guard.attach_response(response)
            status = response.status
            raw = self._read_response_bounded(
                response,
                connection,
                deadline=deadline,
                per_socket=per_socket,
                limit=OBSERVATION_EXPORT_JSON_LIMIT,
            )
            if guard.expired.is_set():
                raise TimeoutError("local api deadline")
        except TimeoutError as exc:
            raise _LocalApiError(
                "EXPORT_LOCAL_API_TIMEOUT",
                "本地导出服务响应超时",
                retryable=True,
            ) from exc
        except ValueError as exc:
            raise _LocalApiError(
                "EXPORT_LOCAL_API_INVALID",
                "本地导出服务响应过大",
            ) from exc
        except (OSError, http.client.HTTPException) as exc:
            if guard.expired.is_set():
                raise _LocalApiError(
                    "EXPORT_LOCAL_API_TIMEOUT",
                    "本地导出服务响应超时",
                    retryable=True,
                ) from exc
            raise _LocalApiError(
                "EXPORT_LOCAL_API_UNAVAILABLE",
                "无法连接本地导出服务，请稍后重试",
                retryable=True,
            ) from exc
        finally:
            guard.cancel()
            connection.close()
        if 300 <= status < 400:
            raise _LocalApiError(
                "EXPORT_LOCAL_API_REDIRECT",
                "本地导出服务返回了不允许的重定向",
            )
        if status >= 400:
            code = "EXPORT_LOCAL_API_ERROR"
            message = "本地导出服务返回错误"
            try:
                parsed = json.loads(raw.decode("utf-8"))
                error = parsed.get("error") if isinstance(parsed, dict) else None
                if isinstance(error, dict):
                    code = str(error.get("code") or code)
                    message = str(error.get("message") or message)
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
            if status == 404:
                code = "EXPORT_NOT_FOUND"
            raise _LocalApiError(code, message)
        if status < 200 or status >= 300:
            raise _LocalApiError(
                "EXPORT_LOCAL_API_INVALID",
                "本地导出服务响应无效",
            )
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise _LocalApiError(
                "EXPORT_LOCAL_API_INVALID",
                "本地导出服务响应无效",
            ) from None
        if not isinstance(parsed, dict):
            raise _LocalApiError(
                "EXPORT_LOCAL_API_INVALID",
                "本地导出服务响应无效",
            )
        return parsed

    def _download_observation_export(
        self, export_id: str
    ) -> tuple[str, str, int]:
        path = (
            f"/api/observation-exports/"
            f"{urllib.parse.quote(export_id, safe='')}/content"
        )
        headers = self._local_headers()
        headers["Accept"] = (
            "application/vnd.openxmlformats-officedocument."
            "wordprocessingml.document"
        )
        connection = self._local_connection(
            timeout=OBSERVATION_EXPORT_TIMEOUT_SECONDS
        )
        guard = _DeadlineGuard(connection, OBSERVATION_EXPORT_TIMEOUT_SECONDS)
        deadline = time.monotonic() + OBSERVATION_EXPORT_TIMEOUT_SECONDS
        per_socket = OBSERVATION_EXPORT_TIMEOUT_SECONDS
        fd, temp_name = tempfile.mkstemp(
            prefix="kgm-observation-export-", suffix=".docx"
        )
        total = 0
        digest = ""
        expected_digest = ""
        expected_size: int | None = None
        try:
            try:
                self._set_remaining_timeout(connection, deadline, per_socket)
                connection.request("GET", path, headers=headers)
                self._set_remaining_timeout(connection, deadline, per_socket)
                response = connection.getresponse()
                guard.attach_response(response)
                status = response.status
                if 300 <= status < 400:
                    raise _ExportDownloadError(
                        "EXPORT_LOCAL_API_REDIRECT",
                        "本地导出服务返回了不允许的重定向",
                    )
                if status >= 400:
                    raw = self._read_response_bounded(
                        response,
                        connection,
                        deadline=deadline,
                        per_socket=per_socket,
                        limit=OBSERVATION_EXPORT_JSON_LIMIT,
                    )
                    code = "EXPORT_DOWNLOAD_FAILED"
                    message = "下载导出文件失败"
                    try:
                        parsed = json.loads(raw.decode("utf-8"))
                        error = (
                            parsed.get("error")
                            if isinstance(parsed, dict)
                            else None
                        )
                        if isinstance(error, dict):
                            code = str(error.get("code") or code)
                            message = str(error.get("message") or message)
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        pass
                    raise _ExportDownloadError(code, message)
                if status != 200:
                    raise _ExportDownloadError(
                        "EXPORT_DOWNLOAD_INVALID",
                        "本地导出服务响应无效",
                    )
                length_header = response.getheader("Content-Length")
                if length_header is not None:
                    try:
                        expected_size = int(length_header)
                    except ValueError:
                        raise _ExportDownloadError(
                            "EXPORT_DOWNLOAD_INVALID",
                            "导出文件长度无效",
                        ) from None
                    if (
                        expected_size <= 0
                        or expected_size > MAX_OBSERVATION_EXPORT_BYTES
                    ):
                        raise _ExportDownloadError(
                            "EXPORT_TOO_LARGE",
                            "导出文件超过技术上限",
                        )
                expected_digest = str(
                    response.getheader("X-Content-SHA256") or ""
                )
                if len(expected_digest) != 64:
                    raise _ExportDownloadError(
                        "EXPORT_DOWNLOAD_INVALID",
                        "导出文件缺少有效摘要",
                    )
                hasher = hashlib.sha256()
                read1 = getattr(response, "read1", None)
                with os.fdopen(fd, "wb") as handle:
                    fd = -1
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("export download deadline")
                        if connection.sock is not None:
                            connection.sock.settimeout(
                                min(per_socket, remaining)
                            )
                        want = min(
                            OBSERVATION_EXPORT_CHUNK,
                            MAX_OBSERVATION_EXPORT_BYTES + 1 - total,
                        )
                        if want <= 0:
                            raise _ExportDownloadError(
                                "EXPORT_TOO_LARGE",
                                "导出文件超过技术上限",
                            )
                        chunk = (
                            read1(want)
                            if read1 is not None
                            else response.read(want)
                        )
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_OBSERVATION_EXPORT_BYTES:
                            raise _ExportDownloadError(
                                "EXPORT_TOO_LARGE",
                                "导出文件超过技术上限",
                            )
                        hasher.update(chunk)
                        handle.write(chunk)
                    handle.flush()
                    os.fsync(handle.fileno())
                if time.monotonic() > deadline or guard.expired.is_set():
                    raise TimeoutError("export download deadline")
                digest = hasher.hexdigest()
            except _ExportDownloadError:
                raise
            except ValueError as exc:
                raise _ExportDownloadError(
                    "EXPORT_DOWNLOAD_INVALID",
                    "导出文件响应过大或无效",
                ) from exc
            except TimeoutError as exc:
                raise _ExportDownloadError(
                    "EXPORT_DOWNLOAD_TIMEOUT",
                    "下载导出文件超时",
                ) from exc
            except (OSError, http.client.HTTPException) as exc:
                if guard.expired.is_set():
                    raise _ExportDownloadError(
                        "EXPORT_DOWNLOAD_TIMEOUT",
                        "下载导出文件超时",
                    ) from exc
                raise _ExportDownloadError(
                    "EXPORT_TEMP_WRITE_FAILED",
                    "写入导出临时文件失败",
                ) from exc
            if total <= 0:
                raise _ExportDownloadError(
                    "EXPORT_DOWNLOAD_INVALID",
                    "导出文件为空",
                )
            if expected_size is not None and total != expected_size:
                raise _ExportDownloadError(
                    "EXPORT_DOWNLOAD_TRUNCATED",
                    "导出文件下载不完整",
                )
            if digest != expected_digest:
                raise _ExportDownloadError(
                    "EXPORT_DOWNLOAD_INVALID",
                    "导出文件摘要不一致",
                )
            problem = validate_docx_file(temp_name)
            if problem is not None:
                raise _ExportDownloadError(
                    "EXPORT_DOWNLOAD_INVALID",
                    "下载的 Word 文件结构无效",
                )
            return temp_name, digest, total
        except Exception:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        finally:
            guard.cancel()
            connection.close()

    # -- host -> page notifications (private: never exposed as bridge) -----
    def _notify_request_close(
        self, close_request_id: str, generation: int | None = None
    ) -> None:
        # The generation assigned to this request travels with the
        # announcement (R1 §15.3); the page still confirms it against
        # ``get_close_state`` before acting.
        script = (
            "window.__kgmHandlers && window.__kgmHandlers.onRequestClose"
            f"({json.dumps(close_request_id)}, {json.dumps(generation)})"
        )
        _host_log("notify page onRequestClose ...")
        try:
            self._window().evaluate_js(script)
            _host_log("notify page onRequestClose returned")
        except Exception as exc:  # noqa: BLE001
            _host_log(f"notify page onRequestClose failed: {exc}")
            raise

    def _notify_close_aborted(self, close_request_id: str, reason: str) -> None:
        script = (
            "window.__kgmHandlers && window.__kgmHandlers.onCloseAborted"
            f"({json.dumps(close_request_id)}, {json.dumps(reason)})"
        )
        try:
            self._window().evaluate_js(script)
            _host_log(f"notified close_aborted {reason}")
        except Exception as exc:  # noqa: BLE001
            _host_log(f"notify close_aborted failed: {exc}")
            raise
