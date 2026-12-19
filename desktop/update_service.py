"""D3-U U1 update discovery, download and complete-package verification.

No install or process handoff is implemented here. The service is a host-side
state machine; the page only sees bounded state through the restricted bridge.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import queue
import re
import secrets
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import update_cleanup
import update_github
from update_identity import APP_VERSION, AppIdentity, preview_version_grammar
from update_fs import (
    PathSafetyError,
    ensure_safe_path,
    has_multiple_hard_links,
    is_reparse_point,
)
from update_manifest import (
    MAX_METADATA_BYTES,
    MAX_PACKAGE_BYTES,
    ManifestError,
    UpdateManifest,
    parse_signed_manifest,
    verify_package_zip,
)
from update_trust import ReleaseConfigError, ReleaseSource

CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 30.0
TOTAL_DOWNLOAD_SECONDS = 30 * 60.0
CHUNK = 64 * 1024
MAX_REDIRECTS = 0
MAX_GITHUB_REDIRECTS = update_github.MAX_GITHUB_REDIRECTS
UPDATE_CHANNELS = ("stable", "preview")

# Bounded parallel Range download for the large package ZIP (2026-11-26).
# The existing accelerator (the fixed mirror prefix, then the official
# origin) stays the only trust boundary: every segment request walks the
# same validated hop chain with the same strict TLS checks.  A server that
# does not answer 206 with an exact Content-Range, or a segment that stays
# unreliable after bounded retries, falls back to the consistent
# single-stream whole-package download; a mis-spliced package is never
# silently accepted (every segment is length-checked and the assembled
# whole is digest-checked against the signed manifest).
PARALLEL_MAX_WORKERS = 4
PARALLEL_MIN_SEGMENT_BYTES = 4 * 1024 * 1024
PARALLEL_MAX_SEGMENTS = 48
SEGMENT_ATTEMPTS = 3

_CONTENT_RANGE_RE = re.compile(r"^bytes ([0-9]+)-([0-9]+)/([0-9]+)$")


def _plan_ranges(total: int) -> list[tuple[int, int]]:
    """Cover ``[0, total)`` with bounded, reasonably sized byte ranges."""
    if total <= 0:
        return []
    segments = max(
        1,
        min(
            PARALLEL_MAX_SEGMENTS,
            (total + PARALLEL_MIN_SEGMENT_BYTES - 1) // PARALLEL_MIN_SEGMENT_BYTES,
        ),
    )
    base = total // segments
    remainder = total % segments
    ranges: list[tuple[int, int]] = []
    start = 0
    for index in range(segments):
        size = base + (1 if index < remainder else 0)
        end = start + size - 1
        ranges.append((start, end))
        start = end + 1
    return ranges


def _content_range_matches(
    header: str | None, start: int, end: int, total: int
) -> bool:
    """Strictly validate one ``Content-Range`` answer."""
    if not header:
        return False
    match = _CONTENT_RANGE_RE.fullmatch(header.strip())
    if match is None:
        return False
    got_start, got_end, got_total = (
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
    )
    return got_start == start and got_end == end and got_total == total


def _classify_update_code(error_code: object, fallback: str) -> str:
    """Map one update code onto the shared finite diagnostics vocabulary.

    Codes already part of the fixed vocabulary pass through; other update
    failures merge into the check/download family fallback.  Module-level
    so the recording path never depends on a manager instance.
    """
    try:
        from app.diagnostics_contract import normalize_error_code

        return normalize_error_code(str(error_code or ""), fallback)
    except Exception:  # noqa: BLE001 - recording never blocks updates
        return fallback
PREVIEW_PAGE_SIZE = update_github.PREVIEW_RELEASES_PER_PAGE
PREVIEW_MAX_PAGES = update_github.PREVIEW_RELEASES_MAX_PAGES
CHANNEL_PREFERENCE_NAME = "channel-preference.json"


class UpdateError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class UpdateCancelled(UpdateError):
    def __init__(self):
        super().__init__("UPDATE_CANCELLED", "更新下载已取消")


def _read_channel_preference(path: Path) -> str | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    channel = data.get("channel")
    return channel if channel in UPDATE_CHANNELS else None


def _write_channel_preference(path: Path, channel: str) -> None:
    """Atomically persist the local check preference outside the data root."""
    parent = path.parent
    ensure_safe_path(parent)
    parent.mkdir(parents=True, exist_ok=True)
    ensure_safe_path(path)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    data = json.dumps(
        {"schema_version": 1, "channel": channel},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    try:
        with tmp.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection with a fixed TLS hostname and optional test address.

    Product calls pass the same host for both. Controlled tests may resolve the
    fixed test hostname to a loopback listener while keeping strict certificate
    and hostname validation for the fixed hostname.
    """

    def __init__(
        self,
        connect_host: str,
        port: int,
        *,
        server_hostname: str,
        context: ssl.SSLContext,
        timeout: float,
    ):
        super().__init__(server_hostname, port, timeout=timeout, context=context)
        self._connect_host = connect_host
        self._server_hostname = server_hostname

    def connect(self) -> None:
        sock = socket.create_connection(
            (self._connect_host, self.port), self.timeout
        )
        self.sock = self._context.wrap_socket(
            sock, server_hostname=self._server_hostname
        )


def _source_connection(
    source: ReleaseSource,
    read_timeout: float = READ_TIMEOUT,
    *,
    deadline: float | None = None,
):
    parts = urlsplit(source.origin)
    host = parts.hostname or ""
    port = parts.port or 443
    context = ssl.create_default_context()
    if source.test_only and source.ca_pem:
        context.load_verify_locations(cadata=source.ca_pem)
    connect_host = source.connect_host or host
    server_hostname = source.server_hostname or host
    timeout = CONNECT_TIMEOUT
    if deadline is not None:
        timeout = max(0.05, min(timeout, deadline - time.monotonic()))
    conn = _PinnedHTTPSConnection(
        connect_host,
        port,
        server_hostname=server_hostname,
        context=context,
        timeout=timeout,
    )
    conn._update_read_timeout = read_timeout  # type: ignore[attr-defined]
    return conn


def _remaining(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return 0.0
    return remaining


def _set_socket_timeout(sock, read_timeout: float, deadline: float | None) -> None:
    remaining = _remaining(deadline)
    if remaining is not None and remaining <= 0:
        raise UpdateError("UPDATE_DOWNLOAD_TIMEOUT", "超过总期限")
    if sock is not None:
        sock.settimeout(
            min(read_timeout, remaining) if remaining is not None else read_timeout
        )


def _response_socket(response, conn):
    """The actual socket owned by the response (close/None conn.sock case)."""
    fp = getattr(response, "fp", None)
    raw = getattr(fp, "raw", None)
    sock = getattr(raw, "_sock", None)
    if sock is None:
        sock = getattr(conn, "sock", None)
    return sock


def _request(
    source: ReleaseSource,
    path: str,
    read_timeout: float = READ_TIMEOUT,
    *,
    deadline: float | None = None,
):
    conn = _source_connection(source, read_timeout, deadline=deadline)
    host = urlsplit(source.origin).netloc
    conn.putrequest(
        "GET",
        path,
        skip_host=True,
        skip_accept_encoding=True,
    )
    conn.putheader("Host", host)
    conn.putheader("Accept", "application/json, application/octet-stream")
    conn.putheader("Accept-Encoding", "identity")
    conn.putheader("Connection", "close")
    conn.putheader("User-Agent", f"KindergartenManager/{APP_VERSION}")
    conn.endheaders()
    _set_socket_timeout(conn.sock, read_timeout, deadline)
    return conn


def _github_connection(source: ReleaseSource, url: str, read_timeout: float, deadline: float | None):
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or 443
    context = ssl.create_default_context()
    if source.test_only and source.ca_pem:
        context.load_verify_locations(cadata=source.ca_pem)
    if source.test_only and source.connect_host:
        connect_host = source.connect_host
        if source.connect_port is not None:
            port = source.connect_port
        server_hostname = host
    else:
        connect_host = update_github.public_ipv4_or_ipv6(host)
        server_hostname = host
    timeout = CONNECT_TIMEOUT
    if deadline is not None:
        timeout = max(0.05, min(timeout, deadline - time.monotonic()))
    conn = _PinnedHTTPSConnection(
        connect_host,
        port,
        server_hostname=server_hostname,
        context=context,
        timeout=timeout,
    )
    conn._update_read_timeout = read_timeout  # type: ignore[attr-defined]
    return conn


def _open_url(
    source: ReleaseSource,
    url: str,
    read_timeout: float = READ_TIMEOUT,
    *,
    deadline: float | None = None,
    extra_headers: dict[str, str] | None = None,
):
    """Open one fixed GitHub URL, following only bounded allowed redirects.

    ``extra_headers`` is used by the bounded parallel segment transport to
    carry one strict ``Range`` request; it never widens the hop validation.
    """
    current = url
    for redirect_no in range(MAX_GITHUB_REDIRECTS + 1):
        try:
            current = update_github.validate_github_url(source, current)
        except ReleaseConfigError as exc:
            raise UpdateError("UPDATE_DOWNLOAD_INVALID", str(exc)) from exc
        parts = urlsplit(current)
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        conn = _github_connection(source, current, read_timeout, deadline)
        conn.putrequest("GET", path, skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", parts.netloc)
        conn.putheader("Accept", "application/json, application/octet-stream")
        conn.putheader("Accept-Encoding", "identity")
        if extra_headers:
            for name, value in extra_headers.items():
                conn.putheader(name, value)
        conn.putheader("Connection", "close")
        conn.putheader("User-Agent", f"KindergartenManager/{APP_VERSION}")
        conn.endheaders()
        _set_socket_timeout(conn.sock, read_timeout, deadline)
        response = conn.getresponse()
        sock = _response_socket(response, conn)
        if response.status in (301, 302, 303, 307, 308):
            location = response.getheader("Location")
            if not location:
                _close_io(response=response, sock=sock, conn=conn)
                raise UpdateError("UPDATE_DOWNLOAD_INVALID", "GitHub 跳转缺少 Location")
            if redirect_no >= MAX_GITHUB_REDIRECTS:
                _close_io(response=response, sock=sock, conn=conn)
                raise UpdateError("UPDATE_DOWNLOAD_INVALID", "GitHub 跳转次数超限")
            next_url = urljoin(current, location)
            _close_io(response=response, sock=sock, conn=conn)
            current = next_url
            continue
        return conn, response, sock
    raise UpdateError("UPDATE_DOWNLOAD_INVALID", "GitHub 跳转次数超限")


def _open_release_file_url(
    source: ReleaseSource,
    url: str,
    read_timeout: float = READ_TIMEOUT,
    *,
    deadline: float | None = None,
):
    """Open one release file: fixed mirror prefix first, official fallback.

    Release files (the signed manifest and the package zip) are requested
    from the fixed mirror prefix of the original public GitHub URL.  A mirror
    transport failure or a non-200 answer falls back to the official
    ``github.com`` URL, so every hop is validated exactly as before and the
    official origin's final status or error always decides the outcome.
    """
    candidates = update_github.release_download_urls(source, url)
    for index, candidate in enumerate(candidates):
        last = index == len(candidates) - 1
        try:
            conn, response, sock = _open_url(
                source, candidate, read_timeout, deadline=deadline
            )
        except UpdateCancelled:
            raise
        except Exception:  # noqa: BLE001 - try the official URL next
            if last:
                raise
            continue
        if response.status == 200 or last:
            # The official origin's answer always decides when the mirror
            # does not return the file itself.
            return conn, response, sock
        _close_io(response=response, sock=sock, conn=conn)
    raise UpdateError("UPDATE_DOWNLOAD_INVALID", "没有可用的更新下载地址")


def _open_range_url(
    source: ReleaseSource,
    url: str,
    start: int,
    end: int,
    read_timeout: float = READ_TIMEOUT,
    *,
    deadline: float | None = None,
):
    """Open one fixed release URL with a strict byte-range request.

    Same candidate order and hop validation as the whole-file download; the
    official origin's answer decides when the mirror does not answer 206.
    """
    candidates = update_github.release_download_urls(source, url)
    for index, candidate in enumerate(candidates):
        last = index == len(candidates) - 1
        try:
            conn, response, sock = _open_url(
                source,
                candidate,
                read_timeout,
                deadline=deadline,
                extra_headers={"Range": f"bytes={start}-{end}"},
            )
        except UpdateCancelled:
            raise
        except Exception:  # noqa: BLE001 - try the official URL next
            if last:
                raise
            continue
        if response.status == 206 or last:
            return conn, response, sock
        _close_io(response=response, sock=sock, conn=conn)
    raise UpdateError("UPDATE_DOWNLOAD_INVALID", "没有可用的更新下载地址")


def _probe_range_total(
    source: ReleaseSource,
    url: str,
    expected_total: int,
    read_timeout: float = READ_TIMEOUT,
    *,
    deadline: float | None = None,
) -> int | None:
    """Probe Range support with a ``bytes=0-0`` request.

    Returns the declared total only for a strict 206 answer whose
    ``Content-Range`` is exactly ``bytes 0-0/<expected_total>``.  A 200
    answer, a missing/foreign Content-Range or a different total means the
    whole-package path stays authoritative (it re-validates the declared
    size itself), so ``None`` requests that consistent fallback.
    """
    try:
        conn, response, sock = _open_range_url(
            source, url, 0, 0, read_timeout, deadline=deadline
        )
    except UpdateCancelled:
        raise
    except Exception:  # noqa: BLE001 - unusable Range → whole-file fallback
        return None
    try:
        if response.status != 206:
            return None
        if not _content_range_matches(
            response.getheader("Content-Range"), 0, 0, expected_total
        ):
            return None
        # Drain the single-byte body so the connection closes cleanly.
        _read_exact(response, 1, sock=sock, deadline=deadline, read_timeout=read_timeout)
        return expected_total
    except UpdateCancelled:
        raise
    except Exception:  # noqa: BLE001 - unusable Range → whole-file fallback
        return None
    finally:
        _close_io(response=response, sock=sock, conn=conn)


def _read_exact(
    response,
    limit: int,
    *,
    sock=None,
    deadline: float | None = None,
    read_timeout: float | None = None,
) -> bytes:
    length = response.getheader("Content-Length")
    if length is None:
        # GitHub's REST/CDN responses may use chunked transfer encoding. Read
        # through the same bounded path instead of trusting an absent length.
        chunks: list[bytes] = []
        total = 0
        while True:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise UpdateError("UPDATE_DOWNLOAD_TIMEOUT", "响应超过总期限")
                if sock is not None:
                    sock.settimeout(min(read_timeout or remaining, remaining))
            chunk = response.read1(min(CHUNK, limit + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > limit:
                raise UpdateError("UPDATE_DOWNLOAD_INVALID", "响应超过大小上限")
            if deadline is not None and time.monotonic() > deadline:
                raise UpdateError("UPDATE_DOWNLOAD_TIMEOUT", "响应超过总期限")
        return b"".join(chunks)
    try:
        size = int(length)
    except ValueError:
        raise UpdateError("UPDATE_DOWNLOAD_INVALID", "响应 Content-Length 不合法") from None
    if size < 0 or size > limit:
        raise UpdateError("UPDATE_DOWNLOAD_INVALID", "响应超过大小上限")
    chunks: list[bytes] = []
    total = 0
    while total < size:
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise UpdateError("UPDATE_DOWNLOAD_TIMEOUT", "响应超过总期限")
            if sock is not None:
                sock.settimeout(min(read_timeout or remaining, remaining))
        chunk = response.read1(min(CHUNK, size - total))
        if not chunk:
            raise UpdateError("UPDATE_DOWNLOAD_INVALID", "响应提前结束")
        chunks.append(chunk)
        total += len(chunk)
        if deadline is not None and time.monotonic() > deadline:
            raise UpdateError("UPDATE_DOWNLOAD_TIMEOUT", "响应超过总期限")
    if deadline is not None and time.monotonic() > deadline:
        raise UpdateError("UPDATE_DOWNLOAD_TIMEOUT", "响应超过总期限")
    return b"".join(chunks)


def _interrupt_socket(sock) -> None:
    """Interrupt a blocking recv through the socket's own close path.

    ``SSLSocket.shutdown`` checks the Python closed flag while a ``SocketIO``
    still owns a live descriptor. Pointing the base shutdown at the instance
    is not enough here: on Windows the worker can remain inside SSL_read and
    ``response.close()`` then waits for that reader. Use the socket's own
    ``_real_close`` (the standard library's descriptor-closing path), which
    closes the handle and leaves fd=-1; later response/socket closes are
    no-ops. This avoids duplicating or double-closing the raw handle.
    """
    if sock is None:
        return
    try:
        fd = sock.fileno()
    except Exception:  # noqa: BLE001
        return
    if fd < 0:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except Exception:  # noqa: BLE001
        pass
    try:
        sock._real_close()
    except Exception:  # noqa: BLE001 - already closed or non-standard wrapper
        pass


def _close_io(response=None, sock=None, conn=None) -> None:
    """Interrupt the underlying socket before closing buffered response objects.

    ``response.close()`` can wait for a response file read lock; the actual
    socket close interrupt makes an in-progress recv return, then the wrappers
    are closed in a safe order. All failures are best-effort.
    """
    _interrupt_socket(sock)
    _interrupt_socket(getattr(conn, "sock", None))
    for candidate in (sock, response, conn):
        if candidate is None:
            continue
        try:
            candidate.close()
        except Exception:  # noqa: BLE001
            pass


_STORAGE_METRIC_KEYS = (
    "total_bytes",
    "cleanable_bytes",
    "cleaned_bytes",
    "total_count",
    "cleanable_count",
    "cleaned_count",
    "retained_count",
)


def _sanitize_storage_metrics(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    result: dict[str, Any] = {}
    for key in _STORAGE_METRIC_KEYS:
        value = raw.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            return None
        result[key] = value
    return result


def _sanitize_storage_summary(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    top = _sanitize_storage_metrics(raw)
    if top is None:
        return None
    if type(raw.get("busy")) is not bool or type(raw.get("failed")) is not bool:
        return None
    cache = _sanitize_storage_metrics(raw.get("cache"))
    backups = _sanitize_storage_metrics(raw.get("backups"))
    if cache is None or backups is None:
        return None
    top["cache"] = cache
    top["backups"] = backups
    top["busy"] = raw["busy"]
    top["failed"] = raw["failed"]
    return top


class UpdateManager:
    def __init__(
        self,
        identity: AppIdentity,
        *,
        source: ReleaseSource | None = None,
        staging_root: str | Path | None = None,
        enabled: bool = True,
        read_timeout: float = READ_TIMEOUT,
        total_timeout: float = TOTAL_DOWNLOAD_SECONDS,
        disabled_reason: str = "UPDATE_DISABLED_SOURCE_RUN",
        data_dir: str | Path | None = None,
        credential_root: str | Path | None = None,
        allow_install: bool = True,
        install_block_reason: str | None = None,
        channel_preference_path: str | Path | None = None,
        install_root: str | Path | None = None,
    ):
        self.identity = identity
        self.source = source
        self.enabled = enabled
        self.read_timeout = read_timeout
        self.total_timeout = total_timeout
        self.disabled_reason = disabled_reason
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.credential_root = (
            Path(credential_root) if credential_root is not None else None
        )
        self.staging_root = (
            Path(staging_root) if staging_root is not None else _default_staging_root()
        )
        self._explicit_install_root = (
            Path(install_root) if install_root is not None else None
        )
        self._cache_cleanup_threads: list[threading.Thread] = []
        self._cleanup_attempted = False
        self._storage_op_lock = threading.Lock()
        self._owned_staging_dirs: set[Path] = set()
        self.allow_install = bool(allow_install)
        self.install_block_reason = (
            None if self.allow_install else install_block_reason
        )
        self._channel_preference_path = (
            Path(channel_preference_path)
            if channel_preference_path is not None
            else self.staging_root.parent / CHANNEL_PREFERENCE_NAME
        )
        self._channel_error: str | None = None
        self._release: update_github.GitHubRelease | None = None
        self._manifest_source: ReleaseSource | None = None
        self._lock = threading.RLock()
        self._state = "idle"
        self._reason: str | None = None
        self._error_code: str | None = None
        self._error_message: str | None = None
        self._manifest: UpdateManifest | None = None
        self._metadata_raw: bytes | None = None
        self._progress_downloaded = 0
        self._progress_total = 0
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._download_id: str | None = None
        self._staging_dir: Path | None = None
        self._active_connection = None
        self._active_response = None
        self._active_socket = None
        # Live parallel-segment transports; cancel/shutdown interrupt each.
        self._segment_ios: list[tuple[Any, Any, Any]] = []
        self._closed = False
        self._generation = 0
        self._validate_initial_state()
        self._channel = self._initial_channel()

    def _validate_initial_state(self) -> None:
        if not self.enabled:
            self._state = "disabled"
            self._reason = self.disabled_reason
            return
        if self.source is None:
            self._state = "unconfigured"
            self._reason = "UPDATE_CHANNEL_UNCONFIGURED"
            return
        try:
            self.source.validate()
        except ReleaseConfigError as exc:
            self._state = "unconfigured"
            self._reason = "UPDATE_CONFIG_INVALID"
            self._error_code = "UPDATE_CONFIG_INVALID"
            self._error_message = str(exc)
            return
        if not self.source.configured:
            self._state = "unconfigured"
            self._reason = "UPDATE_CHANNEL_UNCONFIGURED"

    def _cleanup_install_root(self) -> Path | None:
        if self._explicit_install_root is not None:
            return self._explicit_install_root
        try:
            import update_paths

            if (
                self.staging_root.name == update_paths.STAGING_DIR_NAME
                and self.staging_root.parent.name == update_paths.UPDATES_DIR_NAME
            ):
                candidate = self.staging_root.parent.parent
                if (candidate / "updater").is_dir() or (candidate / "app").is_dir():
                    return candidate
        except Exception:  # noqa: BLE001 - cleanup discovery is optional
            return None
        return None

    def _start_old_cache_cleanup(self) -> None:
        """Best-effort automatic sweep using the same safe storage rules."""
        try:
            with self._lock:
                if self._cleanup_attempted or self._closed:
                    return
                self._cleanup_attempted = True

            def worker() -> None:
                try:
                    self.cleanup_storage()
                except Exception:  # noqa: BLE001 - cleanup is best effort only
                    return

            thread = threading.Thread(
                target=worker,
                name="update-storage-cleanup",
                daemon=True,
            )
            thread.start()
            with self._lock:
                self._cache_cleanup_threads = [
                    item for item in self._cache_cleanup_threads if item.is_alive()
                ]
                self._cache_cleanup_threads.append(thread)
        except Exception:  # noqa: BLE001 - cleanup never affects updates
            return

    def _available_channels(self) -> tuple[str, ...]:
        if self.source is not None and self.source.provider == "github":
            return UPDATE_CHANNELS
        if self.source is not None and self.source.channel in UPDATE_CHANNELS:
            return (self.source.channel,)
        return ("stable",)

    def _initial_channel(self) -> str:
        preferred = _read_channel_preference(self._channel_preference_path)
        available = self._available_channels()
        if preferred in available:
            return preferred
        if self.identity.channel in available:
            return self.identity.channel
        return available[0]

    def _channel_switch_available(self) -> bool:
        return not self._closed and self._state not in (
            "checking",
            "downloading",
            "verifying",
        )

    @staticmethod
    def _paths_overlap(left: Path, right: Path) -> bool:
        try:
            a = left.resolve(strict=False)
            b = right.resolve(strict=False)
        except OSError:
            return True
        return a == b or a in b.parents or b in a.parents

    def _isolation_error(self) -> str | None:
        if self.data_dir is not None and self._paths_overlap(
            self.staging_root, self.data_dir
        ):
            return "UPDATE_STAGING_OVERLAP"
        if self.credential_root is not None and self._paths_overlap(
            self.staging_root, self.credential_root
        ):
            return "UPDATE_STAGING_OVERLAP"
        return None

    def _snapshot(self) -> dict[str, Any]:
        with self._lock:
            target = self._manifest.as_public_dict() if self._manifest else None
            if target is None and self._release is not None:
                release = self._release
                target = {
                    "app_id": "kindergarten-manager-next",
                    "channel": release.channel,
                    "version": release.version,
                    "build_id": "",
                    "platform": "windows",
                    "arch": "x64",
                    "package_format": "",
                    "package_size": 0,
                    "database_revision": "",
                    "release_notes": release.release_notes,
                    "published_at": release.published_at,
                }
            total = self._progress_total
            downloaded = self._progress_downloaded
            percent = int(downloaded * 100 / total) if total > 0 else 0
            return {
                "state": self._state,
                "reason": self._reason,
                "current": self.identity.as_dict(),
                "target": target,
                "target_helper_grammar": (
                    preview_version_grammar(target["version"]) if target else None
                ),
                "progress": {
                    "downloaded": downloaded,
                    "total": total,
                    "percent": max(0, min(100, percent)),
                },
                "release_notes": target["release_notes"] if target else "",
                "error_code": self._error_code,
                "error_message": self._error_message,
                "install_available": False,
                "download_available": bool(self._manifest and self.allow_install),
                "allow_install": self.allow_install,
                "install_block_reason": (
                    None if self.allow_install else self.install_block_reason
                ),
                "download_id": self._download_id,
                "installed_channel": self.identity.channel,
                "check_channel": self._channel,
                "available_channels": list(self._available_channels()),
                "channel_switch_available": self._channel_switch_available(),
                "channel_switch_error": self._channel_error,
            }

    def storage_stats(self) -> dict[str, Any]:
        return self._storage_call("scan")

    def cleanup_storage(self) -> dict[str, Any]:
        return self._storage_call("cleanup")

    @staticmethod
    def _storage_error(
        reason: str,
        *,
        available: bool = False,
        busy: bool = False,
        failed: bool = False,
        summary: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "available": available,
            "busy": busy,
            "failed": failed,
            "reason": reason,
            "summary": summary,
        }

    def _storage_call(self, mode: str) -> dict[str, Any]:
        try:
            with self._lock:
                if self._closed or self._state == "closed":
                    return self._storage_error("UPDATE_CLOSED")
                if (
                    not self.enabled
                    or self.source is None
                    or self._state in ("disabled", "unconfigured")
                ):
                    return self._storage_error("UPDATE_STORAGE_UNAVAILABLE")
                if self._state in ("checking", "downloading", "verifying"):
                    return self._storage_error(
                        "UPDATE_STORAGE_BUSY",
                        available=True,
                        busy=True,
                    )
                source = self._manifest_source or self.source
                if source is None or not getattr(source, "public_keys", None):
                    return self._storage_error("UPDATE_STORAGE_UNAVAILABLE")
                staging_root = self.staging_root
                data_dir = self.data_dir
                credential_root = self.credential_root
                current_download_id = self._download_id
                metadata_raw = self._metadata_raw
                protected = (
                    [self._staging_dir]
                    if self._staging_dir is not None
                    else []
                )
                identity = self.identity
            root = self._cleanup_install_root()
            if root is None:
                return self._storage_error("UPDATE_STORAGE_UNAVAILABLE")
            try:
                ensure_safe_path(root)
                if (
                    is_reparse_point(root)
                    or root.is_symlink()
                    or not root.is_dir()
                ):
                    return self._storage_error("UPDATE_STORAGE_UNAVAILABLE")
            except (OSError, PathSafetyError):
                return self._storage_error("UPDATE_STORAGE_UNAVAILABLE")
            if not self._storage_op_lock.acquire(blocking=False):
                return self._storage_error(
                    "UPDATE_STORAGE_BUSY",
                    available=True,
                    busy=True,
                )
            try:
                with self._lock:
                    if self._closed or self._state == "closed":
                        return self._storage_error("UPDATE_CLOSED")
                    if self._state in ("checking", "downloading", "verifying"):
                        return self._storage_error(
                            "UPDATE_STORAGE_BUSY",
                            available=True,
                            busy=True,
                        )
                kwargs = {
                    "install_root": root,
                    "source": source,
                    "staging_root": staging_root,
                    "data_dir": data_dir,
                    "credential_root": credential_root,
                    "protected_paths": protected,
                    "current_identity": identity,
                    "current_download_id": current_download_id,
                    "current_download_metadata_raw": metadata_raw,
                }
                if mode == "scan":
                    raw_summary = update_cleanup.scan_update_storage(**kwargs)
                else:
                    raw_summary = update_cleanup.cleanup_update_storage(**kwargs)
                summary = _sanitize_storage_summary(raw_summary)
                if summary is None:
                    return self._storage_error(
                        "UPDATE_STORAGE_FAILED",
                        available=True,
                        failed=True,
                    )
                if summary["busy"]:
                    return self._storage_error(
                        "UPDATE_STORAGE_BUSY",
                        available=True,
                        busy=True,
                        summary=summary,
                    )
                if summary["failed"]:
                    return self._storage_error(
                        "UPDATE_STORAGE_FAILED",
                        available=True,
                        failed=True,
                        summary=summary,
                    )
                return {
                    "ok": True,
                    "available": True,
                    "busy": False,
                    "failed": False,
                    "reason": None,
                    "summary": summary,
                }
            finally:
                self._storage_op_lock.release()
        except Exception:  # noqa: BLE001 - storage APIs never raise to the host
            return self._storage_error(
                "UPDATE_STORAGE_FAILED",
                available=False,
                failed=True,
            )

    def state(self) -> dict[str, Any]:
        return self._snapshot()

    def set_channel(self, channel: object) -> dict[str, Any]:
        if not isinstance(channel, str) or channel not in UPDATE_CHANNELS:
            with self._lock:
                self._channel_error = "UPDATE_CHANNEL_INVALID"
            return self._snapshot()
        with self._lock:
            if self._closed:
                return self._snapshot()
            if channel not in self._available_channels():
                self._channel_error = "UPDATE_CHANNEL_UNAVAILABLE"
                return self._snapshot()
            if not self._channel_switch_available():
                self._channel_error = "UPDATE_CHANNEL_SWITCH_BUSY"
                return self._snapshot()
            if channel == self._channel:
                self._channel_error = None
                return self._snapshot()
            try:
                _write_channel_preference(self._channel_preference_path, channel)
            except (OSError, PathSafetyError):
                self._channel_error = "UPDATE_CHANNEL_PREFERENCE_WRITE"
                return self._snapshot()
            self._channel = channel
            self._generation += 1
            self._release = None
            self._manifest = None
            self._manifest_source = None
            self._metadata_raw = None
            self._progress_downloaded = 0
            self._progress_total = 0
            self._staging_dir = None
            self._download_id = None
            if self._state not in ("disabled", "unconfigured", "closed"):
                self._state = "idle"
            self._reason = "UPDATE_CHANNEL_SWITCHED"
            self._error_code = None
            self._error_message = None
            self._channel_error = None
        return self._snapshot()

    def install_payload(self) -> dict[str, Any]:
        """Return the already verified inputs for one host-generated U2 plan.

        This is an internal host API: the page receives only the bounded
        snapshot below and never any path, digest or command.
        """
        with self._lock:
            if self._state != "ready" or self._manifest is None:
                raise UpdateError("UPDATE_NOT_READY", "更新包尚未准备好")
            if self._staging_dir is None or self._metadata_raw is None:
                raise UpdateError("UPDATE_NOT_READY", "更新包暂存信息缺失")
            package_zip = self._staging_dir / "package.zip"
            if not package_zip.is_file():
                raise UpdateError("UPDATE_PACKAGE_INVALID", "完整包 ZIP 缺失")
            return {
                "manifest": self._manifest,
                "metadata_raw": self._metadata_raw,
                "staging_dir": self._staging_dir,
                "package_zip": package_zip,
            }

    def _set(
        self,
        state: str,
        *,
        reason: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        with self._lock:
            previous = self._state
            self._state = state
            self._reason = reason
            self._error_code = error_code
            self._error_message = error_message
            self._channel_error = None
        self._record_update_event(previous, state, error_code)

    def _record_update_event(
        self, previous: str, state: str, error_code: str | None
    ) -> None:
        """One fixed diagnostics event per terminal discovery/download result.

        Recorded at the time the outcome is reached, never on reads.  Only
        terminal transitions out of the check/download phases produce an
        event; intermediate phases and foreign transitions are ignored.  The
        event carries nothing but the fixed event type, time, result and the
        operation's code classified onto the shared finite vocabulary.
        """
        try:
            from app.local import diagnostics
        except Exception:  # noqa: BLE001 - diagnostics never block updates
            return
        try:
            if previous == "checking":
                if state in ("up_to_date", "available", "no_release"):
                    diagnostics.record("update_check", "ok")
                elif state == "failed":
                    diagnostics.record(
                        "update_check",
                        "failed",
                        _classify_update_code(
                            error_code, "UPDATE_CHECK_FAILED"
                        ),
                    )
            elif previous in ("downloading", "verifying"):
                if state == "ready":
                    diagnostics.record("update_download", "ok")
                elif state == "failed":
                    diagnostics.record(
                        "update_download",
                        "failed",
                        _classify_update_code(
                            error_code, "UPDATE_DOWNLOAD_FAILED"
                        ),
                    )
                elif state == "cancelled":
                    diagnostics.record("update_download", "canceled")
            elif previous == "available":
                # A synchronous download-initiation refusal (staging safety
                # or an unavailable staging root) is a real download failure.
                if state == "failed":
                    diagnostics.record(
                        "update_download",
                        "failed",
                        _classify_update_code(
                            error_code, "UPDATE_DOWNLOAD_FAILED"
                        ),
                    )
        except Exception:  # noqa: BLE001 - never hinder the state machine
            return

    def _is_current(self, generation: int) -> bool:
        with self._lock:
            return not self._closed and generation == self._generation

    def _publish(
        self,
        generation: int,
        state: str,
        *,
        reason: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        manifest: UpdateManifest | None = None,
        downloaded: int | None = None,
        total: int | None = None,
        staging_dir: Path | None = None,
    ) -> bool:
        with self._lock:
            if self._closed or generation != self._generation:
                return False
            previous = self._state
            self._state = state
            self._reason = reason
            self._error_code = error_code
            self._error_message = error_message
            self._channel_error = None
            if manifest is not None:
                self._manifest = manifest
            if downloaded is not None:
                self._progress_downloaded = downloaded
            if total is not None:
                self._progress_total = total
            if staging_dir is not None:
                self._staging_dir = staging_dir
        self._record_update_event(previous, state, error_code)
        return True

    def check(self) -> dict[str, Any]:
        if not self.enabled:
            return self._snapshot()
        if self.source is None:
            return self._snapshot()
        with self._lock:
            if self._closed or self._state in ("unconfigured", "disabled", "closed"):
                return self._snapshot()
            if self._state in ("checking", "downloading", "verifying"):
                return self._snapshot()
            self._state = "checking"
            self._reason = None
            self._error_code = None
            self._error_message = None
            self._channel_error = None
            self._generation += 1
            generation = self._generation
            channel = self._channel
            self._thread = threading.Thread(
                target=self._check_worker,
                args=(generation, channel),
                daemon=True,
            )
            self._thread.start()
        return self._snapshot()

    def _check_worker(self, generation: int, channel: str) -> None:
        if self.source is not None and self.source.provider == "github":
            try:
                if channel == "preview":
                    self._check_github_preview(
                        generation, time.monotonic() + self.total_timeout
                    )
                else:
                    self._check_github(
                        generation, time.monotonic() + self.total_timeout
                    )
            finally:
                self._start_old_cache_cleanup()
            return
        conn = None
        response = None
        sock = None
        deadline = time.monotonic() + self.total_timeout
        try:
            assert self.source is not None
            conn = _request(
                self.source,
                self.source.metadata_path,
                self.read_timeout,
                deadline=deadline,
            )
            with self._lock:
                if self._closed or generation != self._generation:
                    conn.close()
                    return
                self._active_connection = conn
            _set_socket_timeout(conn.sock, self.read_timeout, deadline)
            response = conn.getresponse()
            sock = _response_socket(response, conn)
            with self._lock:
                if self._closed or generation != self._generation:
                    return
                self._active_response = response
                self._active_socket = sock
            _set_socket_timeout(sock, self.read_timeout, deadline)
            if response.status != 200:
                raise UpdateError("UPDATE_METADATA_UNAVAILABLE", f"更新元数据 HTTP {response.status}")
            raw = _read_exact(
                response,
                64 * 1024,
                sock=sock,
                deadline=deadline,
                read_timeout=self.read_timeout,
            )
            if not self._is_current(generation):
                return
            manifest = parse_signed_manifest(
                raw,
                self.source,
                self.identity.version,
                self.identity.database_revision,
            )
            with self._lock:
                if self._closed or generation != self._generation:
                    return
                self._manifest = manifest
                self._metadata_raw = raw
                self._state = "available"
                self._reason = None
                self._error_code = None
                self._error_message = None
                self._progress_downloaded = 0
                self._progress_total = 0
            self._record_update_event("checking", "available", None)
        except ManifestError as exc:
            if not self._is_current(generation):
                return
            if exc.code == "UPDATE_NO_NEW_VERSION":
                with self._lock:
                    if self._closed or generation != self._generation:
                        return
                    self._manifest = None
                    self._state = "up_to_date"
                    self._reason = None
                    self._error_code = None
                    self._error_message = None
                self._record_update_event("checking", "up_to_date", None)
            else:
                self._set("failed", error_code=exc.code, error_message=exc.message)
        except (TimeoutError, socket.timeout):
            if self._is_current(generation):
                self._set(
                    "failed",
                    error_code="UPDATE_DOWNLOAD_TIMEOUT",
                    error_message="检查响应超过总期限",
                )
        except UpdateError as exc:
            if self._is_current(generation):
                self._set("failed", error_code=exc.code, error_message=exc.message)
        except Exception:  # noqa: BLE001 - bounded user-facing failure
            if self._is_current(generation):
                if time.monotonic() > deadline:
                    self._set(
                        "failed",
                        error_code="UPDATE_DOWNLOAD_TIMEOUT",
                        error_message="检查响应超过总期限",
                    )
                else:
                    self._set("failed", error_code="UPDATE_CHECK_FAILED", error_message="检查更新失败")
        finally:
            _close_io(response=response, sock=sock, conn=conn)
            with self._lock:
                if self._active_connection is conn:
                    self._active_connection = None
                if self._active_response is response:
                    self._active_response = None
                if self._active_socket is sock:
                    self._active_socket = None
            self._start_old_cache_cleanup()

    def _check_github(self, generation: int, deadline: float) -> None:
        conn = response = sock = None
        conn2 = response2 = sock2 = None
        release = None
        try:
            assert self.source is not None
            with self._lock:
                if self._closed or generation != self._generation:
                    return
                # Discovery is not complete until the signed manifest is
                # verified; never expose a half-checked "available" target.
                self._release = None
                self._manifest = None
                self._manifest_source = None
                self._metadata_raw = None
                self._progress_downloaded = 0
                self._progress_total = 0
            conn, response, sock = _open_url(
                self.source,
                self.source.metadata_url(),
                self.read_timeout,
                deadline=deadline,
            )
            if response.status == 404:
                self._publish(
                    generation,
                    "no_release",
                    reason="UPDATE_NO_RELEASE",
                )
                return
            if response.status in (403, 429):
                self._publish(
                    generation,
                    "failed",
                    error_code="UPDATE_RATE_LIMITED",
                    error_message="GitHub API 限流或暂时拒绝请求，请稍后重试",
                )
                return
            if response.status != 200:
                raise UpdateError(
                    "UPDATE_METADATA_UNAVAILABLE",
                    f"GitHub Release HTTP {response.status}",
                )
            raw = _read_exact(
                response,
                update_github.MAX_API_BYTES,
                sock=sock,
                deadline=deadline,
                read_timeout=self.read_timeout,
            )
            release = update_github.parse_latest_release(raw, self.identity.version)
            if not release.assets_complete:
                with self._lock:
                    if self._closed or generation != self._generation:
                        return
                    self._release = release
                    self._manifest = None
                    self._state = "available"
                    self._reason = "UPDATE_ASSETS_MISSING"
                    self._error_code = "UPDATE_ASSETS_MISSING"
                    self._error_message = "该 Release 缺少固定清单或完整包资产"
                self._record_update_event("checking", "available", None)
                return
            if not self.source.public_keys:
                with self._lock:
                    if self._closed or generation != self._generation:
                        return
                    self._release = release
                    self._manifest = None
                    self._state = "available"
                    self._reason = "UPDATE_TRUST_UNCONFIGURED"
                    self._error_code = "UPDATE_TRUST_UNCONFIGURED"
                    self._error_message = "尚未配置发行公钥；发现新版但暂不可安全下载"
                self._record_update_event("checking", "available", None)
                return
            manifest_source = update_github.manifest_source(
                release,
                self.source.public_keys,
                test_only=self.source.test_only,
                ca_pem=self.source.ca_pem,
                connect_host=self.source.connect_host,
                connect_port=self.source.connect_port,
                server_hostname=self.source.server_hostname,
            )
            conn2, response2, sock2 = _open_release_file_url(
                manifest_source,
                manifest_source.metadata_url(),
                self.read_timeout,
                deadline=deadline,
            )
            if response2.status == 404:
                with self._lock:
                    if self._closed or generation != self._generation:
                        return
                    self._release = release
                    self._manifest = None
                    self._state = "available"
                    self._reason = "UPDATE_ASSETS_MISSING"
                    self._error_code = "UPDATE_ASSETS_MISSING"
                    self._error_message = "该 Release 的签名清单资产不可用；暂不可下载"
                self._record_update_event("checking", "available", None)
                return
            if response2.status != 200:
                raise UpdateError(
                    "UPDATE_METADATA_UNAVAILABLE",
                    f"GitHub 签名清单 HTTP {response2.status}",
                )
            manifest_raw = _read_exact(
                response2,
                MAX_METADATA_BYTES,
                sock=sock2,
                deadline=deadline,
                read_timeout=self.read_timeout,
            )
            manifest = parse_signed_manifest(
                manifest_raw,
                manifest_source,
                self.identity.version,
                self.identity.database_revision,
            )
            update_github.validate_manifest_binding(manifest, release)
            with self._lock:
                if self._closed or generation != self._generation:
                    return
                self._release = release
                self._manifest = manifest
                self._manifest_source = manifest_source
                self._metadata_raw = manifest_raw
                self._state = "available"
                self._reason = None
                self._error_code = None
                self._error_message = None
            self._record_update_event("checking", "available", None)
        except ManifestError as exc:
            if exc.code == "UPDATE_NO_NEW_VERSION":
                if release is not None:
                    # The selected Release was strictly newer, but its signed
                    # manifest claims an equal/older version: this is a
                    # mismatch, not a genuine up-to-date result.
                    self._publish(
                        generation,
                        "failed",
                        error_code="UPDATE_METADATA_INVALID",
                        error_message="签名清单版本未高于当前版本或与 Release 不一致",
                    )
                else:
                    self._publish(
                        generation, "up_to_date", reason="UPDATE_NO_NEW_VERSION"
                    )
            elif exc.code == "UPDATE_STABLE_BELOW_INSTALLED":
                self._publish(
                    generation,
                    "up_to_date",
                    reason="UPDATE_STABLE_BELOW_INSTALLED",
                )
            elif exc.code == "UPDATE_NO_RELEASE":
                self._publish(
                    generation,
                    "no_release",
                    reason="UPDATE_NO_RELEASE",
                )
            else:
                self._publish(
                    generation,
                    "failed",
                    error_code=exc.code,
                    error_message=exc.message,
                )
        except (TimeoutError, socket.timeout):
            self._publish(
                generation,
                "failed",
                error_code="UPDATE_DOWNLOAD_TIMEOUT",
                error_message="GitHub 检查响应超过总期限",
            )
        except UpdateError as exc:
            self._publish(
                generation,
                "failed",
                error_code=exc.code,
                error_message=exc.message,
            )
        except Exception:  # noqa: BLE001 - bounded user-facing failure
            if self._is_current(generation) and time.monotonic() > deadline:
                self._publish(
                    generation,
                    "failed",
                    error_code="UPDATE_DOWNLOAD_TIMEOUT",
                    error_message="GitHub 检查响应超过总期限",
                )
            else:
                self._publish(
                    generation,
                    "failed",
                    error_code="UPDATE_CHECK_FAILED",
                    error_message="检查 GitHub 更新失败",
                )
        finally:
            _close_io(response=response2, sock=sock2, conn=conn2)
            _close_io(response=response, sock=sock, conn=conn)

    def _check_github_preview(self, generation: int, deadline: float) -> None:
        releases: list[update_github.GitHubRelease] = []
        preview_count = 0
        complete = False
        conn2 = response2 = sock2 = None
        try:
            assert self.source is not None and self.source.provider == "github"
            with self._lock:
                if self._closed or generation != self._generation:
                    return
                self._release = None
                self._manifest = None
                self._manifest_source = None
                self._metadata_raw = None
                self._progress_downloaded = 0
                self._progress_total = 0
            for page in range(1, PREVIEW_MAX_PAGES + 1):
                conn = response = sock = None
                try:
                    url = (
                        f"{update_github.GITHUB_API_ORIGIN}"
                        f"{update_github.GITHUB_RELEASES_PATH}"
                        f"?per_page={PREVIEW_PAGE_SIZE}&page={page}"
                    )
                    conn, response, sock = _open_url(
                        self.source,
                        url,
                        self.read_timeout,
                        deadline=deadline,
                    )
                    if response.status == 404:
                        if page == 1:
                            self._publish(
                                generation,
                                "no_release",
                                reason="UPDATE_NO_RELEASE",
                            )
                            return
                        complete = True
                        break
                    if response.status in (403, 429):
                        self._publish(
                            generation,
                            "failed",
                            error_code="UPDATE_RATE_LIMITED",
                            error_message="GitHub API 限流或暂时拒绝请求，请稍后重试",
                        )
                        return
                    if response.status != 200:
                        raise UpdateError(
                            "UPDATE_METADATA_UNAVAILABLE",
                            f"GitHub Release 列表 HTTP {response.status}",
                        )
                    raw = _read_exact(
                        response,
                        update_github.MAX_RELEASES_PAGE_BYTES,
                        sock=sock,
                        deadline=deadline,
                        read_timeout=self.read_timeout,
                    )
                finally:
                    _close_io(response=response, sock=sock, conn=conn)
                if not self._is_current(generation):
                    return
                page_releases, item_count, page_preview_count = (
                    update_github.parse_preview_release_page(raw)
                )
                releases.extend(page_releases)
                preview_count += page_preview_count
                if item_count < PREVIEW_PAGE_SIZE:
                    complete = True
                    break
            if not complete:
                self._publish(
                    generation,
                    "incomplete",
                    reason="UPDATE_CHECK_INCOMPLETE",
                    error_code="UPDATE_CHECK_INCOMPLETE",
                    error_message="预览渠道发布列表未取全，本次检查不完整",
                )
                return
            if preview_count == 0:
                self._publish(
                    generation,
                    "no_release",
                    reason="UPDATE_NO_RELEASE",
                )
                return
            selected = update_github.select_preview_release(
                releases, self.identity.version
            )
            if selected is None:
                self._publish(
                    generation,
                    "up_to_date",
                    reason="UPDATE_NO_NEW_VERSION",
                )
                return
            with self._lock:
                if self._closed or generation != self._generation:
                    return
                self._release = selected
                self._manifest = None
                self._manifest_source = None
                self._metadata_raw = None
                self._progress_downloaded = 0
                self._progress_total = 0
                self._reason = None
                self._error_code = None
                self._error_message = None
            if not selected.assets_complete:
                self._publish(
                    generation,
                    "available",
                    reason="UPDATE_ASSETS_MISSING",
                    error_code="UPDATE_ASSETS_MISSING",
                    error_message="该预览 Release 缺少固定清单或完整包资产",
                )
                return
            if not self.source.public_keys:
                self._publish(
                    generation,
                    "available",
                    reason="UPDATE_TRUST_UNCONFIGURED",
                    error_code="UPDATE_TRUST_UNCONFIGURED",
                    error_message="尚未配置发行公钥；无法验证预览签名清单",
                )
                return
            manifest_source = update_github.manifest_source(
                selected,
                self.source.public_keys,
                test_only=self.source.test_only,
                ca_pem=self.source.ca_pem,
                connect_host=self.source.connect_host,
                connect_port=self.source.connect_port,
                server_hostname=self.source.server_hostname,
            )
            conn2, response2, sock2 = _open_release_file_url(
                manifest_source,
                manifest_source.metadata_url(),
                self.read_timeout,
                deadline=deadline,
            )
            if response2.status == 404:
                self._publish(
                    generation,
                    "available",
                    reason="UPDATE_ASSETS_MISSING",
                    error_code="UPDATE_ASSETS_MISSING",
                    error_message="该预览 Release 的签名清单资产不可用；暂不可下载",
                )
                return
            if response2.status != 200:
                raise UpdateError(
                    "UPDATE_METADATA_UNAVAILABLE",
                    f"GitHub 预览签名清单 HTTP {response2.status}",
                )
            manifest_raw = _read_exact(
                response2,
                MAX_METADATA_BYTES,
                sock=sock2,
                deadline=deadline,
                read_timeout=self.read_timeout,
            )
            manifest = parse_signed_manifest(
                manifest_raw,
                manifest_source,
                self.identity.version,
                self.identity.database_revision,
            )
            update_github.validate_manifest_binding(manifest, selected)
            with self._lock:
                if self._closed or generation != self._generation:
                    return
                self._release = selected
                self._manifest = manifest
                self._manifest_source = manifest_source
                self._metadata_raw = manifest_raw
                self._state = "available"
                self._reason = None
                self._error_code = None
                self._error_message = None
            self._record_update_event("checking", "available", None)
        except ManifestError as exc:
            if exc.code == "UPDATE_NO_NEW_VERSION":
                self._publish(
                    generation,
                    "failed",
                    error_code="UPDATE_METADATA_INVALID",
                    error_message="签名清单版本未高于当前版本或与预览 Release 不一致",
                )
            else:
                self._publish(
                    generation,
                    "failed",
                    error_code=exc.code,
                    error_message=exc.message,
                )
        except (TimeoutError, socket.timeout):
            self._publish(
                generation,
                "failed",
                error_code="UPDATE_DOWNLOAD_TIMEOUT",
                error_message="GitHub 预览检查响应超过总期限",
            )
        except UpdateError as exc:
            self._publish(
                generation,
                "failed",
                error_code=exc.code,
                error_message=exc.message,
            )
        except Exception:  # noqa: BLE001 - bounded user-facing failure
            if self._is_current(generation) and time.monotonic() > deadline:
                self._publish(
                    generation,
                    "failed",
                    error_code="UPDATE_DOWNLOAD_TIMEOUT",
                    error_message="GitHub 预览检查响应超过总期限",
                )
            else:
                self._publish(
                    generation,
                    "failed",
                    error_code="UPDATE_CHECK_FAILED",
                    error_message="检查 GitHub 预览版更新失败",
                )
        finally:
            _close_io(response=response2, sock=sock2, conn=conn2)

    def download(self) -> dict[str, Any]:
        with self._lock:
            if (
                self._closed
                or not self.allow_install
                or self._state != "available"
                or self._manifest is None
            ):
                return self._snapshot()
            self._download_id = secrets.token_hex(12)
            self._staging_dir = self.staging_root / self._download_id
            isolation_error = self._isolation_error()
            if isolation_error is not None:
                self._staging_dir = None
                self._state = "failed"
                self._error_code = isolation_error
                self._error_message = "更新暂存目录与数据或凭据根重叠，已拒绝下载"
                self._reason = None
                self._record_update_event(
                    "available", "failed", self._error_code
                )
                return self._snapshot()
            try:
                ensure_safe_path(self.staging_root)
                self.staging_root.mkdir(parents=True, exist_ok=True)
                ensure_safe_path(self._staging_dir)
                self._staging_dir.mkdir(parents=False, exist_ok=False)
                self._owned_staging_dirs.add(self._staging_dir)
            except PathSafetyError as exc:
                self._staging_dir = None
                self._state = "failed"
                self._error_code = "UPDATE_STAGING_UNSAFE"
                self._error_message = "更新暂存路径包含链接或重解析点，已拒绝写入"
                self._reason = None
                self._record_update_event(
                    "available", "failed", self._error_code
                )
                return self._snapshot()
            except OSError:
                self._staging_dir = None
                self._state = "failed"
                self._error_code = "UPDATE_STAGING_UNAVAILABLE"
                self._error_message = "更新暂存目录不可用，已拒绝下载"
                self._reason = None
                self._record_update_event(
                    "available", "failed", self._error_code
                )
                return self._snapshot()
            self._cancel.clear()
            self._progress_downloaded = 0
            self._progress_total = self._manifest.package_size
            self._state = "downloading"
            self._reason = None
            self._error_code = None
            self._error_message = None
            self._generation += 1
            generation = self._generation
            self._thread = threading.Thread(
                target=self._download_worker,
                args=(generation, self._manifest, self._staging_dir),
                daemon=True,
            )
            self._thread.start()
        return self._snapshot()

    def _download_worker(
        self, generation: int, manifest: UpdateManifest, staging_dir: Path
    ) -> None:
        part = staging_dir / "package.zip.part"
        package = staging_dir / "package.zip"
        conn = None
        response = None
        sock = None
        try:
            assert self.source is not None
            deadline = time.monotonic() + self.total_timeout
            if self.source.provider == "github":
                assert self._manifest_source is not None
                package_url = self._manifest_source.package_url(
                    manifest.package_url
                )
                # Bounded parallel Range transport through the same fixed
                # mirror/official candidates; a consistent whole-package
                # download follows whenever the segments prove unusable.
                digest_hex = self._parallel_package_download(
                    generation,
                    self._manifest_source,
                    package_url,
                    manifest,
                    staging_dir,
                    deadline,
                )
                if digest_hex is None:
                    digest_hex = self._whole_file_download(
                        generation,
                        self._manifest_source,
                        package_url,
                        manifest,
                        part,
                        deadline,
                    )
            else:
                digest_hex = self._whole_file_download(
                    generation,
                    self.source,
                    manifest.package_url,
                    manifest,
                    part,
                    deadline,
                )
            if self._cancel.is_set() or not self._is_current(generation):
                raise UpdateCancelled()
            part.replace(package)
            if self._cancel.is_set() or not self._is_current(generation):
                raise UpdateCancelled()
            if not self._publish(generation, "verifying"):
                raise UpdateCancelled()
            verified = verify_package_zip(package, manifest, staging_dir)
            # Verification remains complete; the helper only needs the ZIP.
            # Remove only this run's freshly verified extraction copy and
            # keep package.zip plus any failure scene untouched.
            try:
                update_cleanup.cleanup_verified_extraction(
                    verified.root, staging_dir, verified.files
                )
            except Exception:  # noqa: BLE001 - cleanup never affects ready
                pass
            if self._cancel.is_set() or not self._is_current(generation):
                raise UpdateCancelled()
            self._save_verified_download_proof(generation, staging_dir)
            if not self._publish(
                generation,
                "ready",
                downloaded=manifest.package_size,
                total=manifest.package_size,
                staging_dir=verified.root.parent,
            ):
                raise UpdateCancelled()
            self._start_old_cache_cleanup()
        except UpdateCancelled:
            if not self._closed and generation == self._generation:
                self._clean_cancel(staging_dir)
                self._publish(generation, "cancelled", reason="UPDATE_CANCELLED")
        except (TimeoutError, socket.timeout):
            if not self._is_current(generation):
                return
            if self._cancel.is_set():
                self._clean_cancel(staging_dir)
                self._publish(generation, "cancelled", reason="UPDATE_CANCELLED")
                return
            self._preserve_failure(staging_dir, "UPDATE_DOWNLOAD_TIMEOUT", "下载读取超时")
            self._publish(
                generation,
                "failed",
                error_code="UPDATE_DOWNLOAD_TIMEOUT",
                error_message="下载读取超时",
            )
        except ManifestError as exc:
            if not self._is_current(generation):
                return
            self._preserve_failure(staging_dir, exc.code, exc.message)
            self._publish(generation, "failed", error_code=exc.code, error_message=exc.message)
        except UpdateError as exc:
            if not self._is_current(generation):
                return
            if self._cancel.is_set():
                self._clean_cancel(staging_dir)
                self._publish(generation, "cancelled", reason="UPDATE_CANCELLED")
                return
            self._preserve_failure(staging_dir, exc.code, exc.message)
            self._publish(generation, "failed", error_code=exc.code, error_message=exc.message)
        except Exception:  # noqa: BLE001 - bounded user-facing failure
            if not self._is_current(generation):
                return
            if self._cancel.is_set():
                self._clean_cancel(staging_dir)
                self._publish(generation, "cancelled", reason="UPDATE_CANCELLED")
                return
            if time.monotonic() > deadline:
                self._preserve_failure(staging_dir, "UPDATE_DOWNLOAD_TIMEOUT", "下载超过总期限")
                self._publish(
                    generation,
                    "failed",
                    error_code="UPDATE_DOWNLOAD_TIMEOUT",
                    error_message="下载超过总期限",
                )
                return
            self._preserve_failure(staging_dir, "UPDATE_DOWNLOAD_FAILED", "下载或校验失败")
            self._publish(
                generation,
                "failed",
                error_code="UPDATE_DOWNLOAD_FAILED",
                error_message="下载或校验失败",
            )
        finally:
            _close_io(response=response, sock=sock, conn=conn)
            with self._lock:
                if self._active_connection is conn:
                    self._active_connection = None
                if self._active_response is response:
                    self._active_response = None
                if self._active_socket is sock:
                    self._active_socket = None

    # -- bounded parallel Range transport ---------------------------------

    def _register_segment_io(self, conn, response, sock) -> tuple:
        entry = (conn, response, sock)
        with self._lock:
            self._segment_ios.append(entry)
        return entry

    def _unregister_segment_io(self, entry: tuple) -> None:
        with self._lock:
            try:
                self._segment_ios.remove(entry)
            except ValueError:
                pass

    def _download_one_segment(
        self,
        generation: int,
        source: ReleaseSource,
        url: str,
        start: int,
        end: int,
        total: int,
        part_path: Path,
        deadline: float,
    ) -> None:
        """Download exactly ``[start, end]`` into ``part_path``.

        Each attempt is a fresh strict 206 request with an exact
        ``Content-Range``; a short/long body or a foreign range is a failed
        attempt, never a silently accepted splice.  ``SEGMENT_ATTEMPTS``
        bounded retries use a new connection each time.
        """
        expected = end - start + 1
        last_error: Exception | None = None
        for _attempt in range(SEGMENT_ATTEMPTS):
            if self._cancel.is_set() or not self._is_current(generation):
                raise UpdateCancelled()
            conn = response = sock = None
            entry = None
            try:
                conn, response, sock = _open_range_url(
                    source,
                    url,
                    start,
                    end,
                    self.read_timeout,
                    deadline=deadline,
                )
                entry = self._register_segment_io(conn, response, sock)
                with self._lock:
                    if self._closed or generation != self._generation:
                        raise UpdateCancelled()
                if response.status != 206:
                    raise UpdateError(
                        "UPDATE_DOWNLOAD_INVALID", "分段响应不是 206"
                    )
                if not _content_range_matches(
                    response.getheader("Content-Range"), start, end, total
                ):
                    raise UpdateError(
                        "UPDATE_DOWNLOAD_INVALID", "分段 Content-Range 不合法"
                    )
                downloaded = 0
                with part_path.open("wb") as handle:
                    while downloaded < expected:
                        if self._cancel.is_set() or not self._is_current(generation):
                            raise UpdateCancelled()
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise UpdateError(
                                "UPDATE_DOWNLOAD_TIMEOUT", "下载超过总期限"
                            )
                        if sock is not None:
                            sock.settimeout(min(self.read_timeout, remaining))
                        chunk = response.read1(min(CHUNK, expected - downloaded))
                        if not chunk:
                            raise UpdateError(
                                "UPDATE_DOWNLOAD_INVALID", "分段提前结束"
                            )
                        if time.monotonic() > deadline:
                            raise UpdateError(
                                "UPDATE_DOWNLOAD_TIMEOUT", "下载超过总期限"
                            )
                        handle.write(chunk)
                        downloaded += len(chunk)
                        with self._lock:
                            if self._closed or generation != self._generation:
                                raise UpdateCancelled()
                            self._progress_downloaded += len(chunk)
                    handle.flush()
                    os.fsync(handle.fileno())
                if downloaded != expected:
                    raise UpdateError(
                        "UPDATE_DOWNLOAD_INVALID", "分段长度不正确"
                    )
                return
            except UpdateCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - retry this segment
                last_error = exc
            finally:
                if entry is not None:
                    self._unregister_segment_io(entry)
                _close_io(response=response, sock=sock, conn=conn)
            # A failed attempt leaves no partial splice behind.
            try:
                part_path.unlink()
            except OSError:
                pass
        raise UpdateError(
            "UPDATE_DOWNLOAD_INVALID",
            f"分段下载多次失败（{last_error.__class__.__name__}）",
        )

    def _parallel_package_download(
        self,
        generation: int,
        source: ReleaseSource,
        url: str,
        manifest: UpdateManifest,
        staging_dir: Path,
        deadline: float,
    ) -> str | None:
        """Try the bounded parallel Range download of the package.

        Returns the assembled, digest-verified hex digest on success, or
        ``None`` when this attempt proved unusable (no strict Range answer
        or unreliable segments) and the consistent whole-package download
        must run instead.  A teacher cancel raises ``UpdateCancelled``; a
        mis-spliced or invalid package raises instead of being accepted.
        """
        total = _probe_range_total(
            source,
            url,
            manifest.package_size,
            self.read_timeout,
            deadline=deadline,
        )
        if total is None:
            return None
        if self._cancel.is_set() or not self._is_current(generation):
            raise UpdateCancelled()
        ranges = _plan_ranges(total)
        if not ranges:
            return None
        segment_paths = [
            staging_dir / f"package.zip.seg-{index:03d}"
            for index in range(len(ranges))
        ]
        pending: queue.Queue[int] = queue.Queue()
        for index in range(len(ranges)):
            pending.put(index)
        failures: list[BaseException] = []
        failure_lock = threading.Lock()

        def stop_requested() -> bool:
            if self._cancel.is_set() or not self._is_current(generation):
                return True
            with failure_lock:
                return bool(failures)

        def worker() -> None:
            while not stop_requested():
                try:
                    index = pending.get_nowait()
                except queue.Empty:
                    return
                start, end = ranges[index]
                try:
                    self._download_one_segment(
                        generation,
                        source,
                        url,
                        start,
                        end,
                        total,
                        segment_paths[index],
                        deadline,
                    )
                except UpdateCancelled as exc:
                    with failure_lock:
                        failures.append(exc)
                    return
                except Exception as exc:  # noqa: BLE001 - bounded per segment
                    with failure_lock:
                        failures.append(exc)
                    return

        workers = [
            threading.Thread(
                target=worker,
                name=f"update-parallel-{generation}-{index}",
                daemon=True,
            )
            for index in range(min(PARALLEL_MAX_WORKERS, len(ranges)))
        ]
        for thread in workers:
            thread.start()
        for thread in workers:
            thread.join()
        try:
            if failures:
                for failure in failures:
                    if isinstance(failure, UpdateCancelled):
                        raise UpdateCancelled()
                # The segments stayed unreliable: request the consistent
                # whole-package download instead of accepting a splice.
                return None
            if self._cancel.is_set() or not self._is_current(generation):
                raise UpdateCancelled()
            # Assemble in order; every segment must be exactly its range
            # length before one byte enters the package part file.
            part = staging_dir / "package.zip.part"
            digest = hashlib.sha256()
            assembled = 0
            with part.open("xb") as handle:
                for (start, end), seg_path in zip(ranges, segment_paths):
                    expected = end - start + 1
                    try:
                        size = seg_path.stat().st_size
                    except OSError:
                        raise UpdateError(
                            "UPDATE_DOWNLOAD_INVALID", "分段文件缺失"
                        ) from None
                    if size != expected:
                        raise UpdateError(
                            "UPDATE_PACKAGE_MISMATCH", "分段长度与请求范围不符"
                        )
                    with seg_path.open("rb") as seg:
                        while True:
                            chunk = seg.read(CHUNK)
                            if not chunk:
                                break
                            handle.write(chunk)
                            digest.update(chunk)
                            assembled += len(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            if assembled != manifest.package_size:
                raise UpdateError(
                    "UPDATE_PACKAGE_MISMATCH", "下载大小与发行元数据不符"
                )
            if digest.hexdigest() != manifest.package_sha256:
                raise UpdateError(
                    "UPDATE_PACKAGE_MISMATCH", "下载 SHA-256 与发行元数据不符"
                )
            return digest.hexdigest()
        finally:
            for seg_path in segment_paths:
                try:
                    seg_path.unlink()
                except OSError:
                    pass

    # -- consistent whole-package download --------------------------------

    def _whole_file_download(
        self,
        generation: int,
        source: ReleaseSource,
        url: str,
        manifest: UpdateManifest,
        part: Path,
        deadline: float,
    ) -> str:
        """Single-stream whole-package download (the historical path).

        Used directly for non-GitHub sources and as the consistent fallback
        whenever the parallel segments prove unusable.  Returns the verified
        digest hex; the part file is complete and fsynced on return.
        """
        conn = None
        response = None
        sock = None
        try:
            if source.provider == "github":
                conn, response, sock = _open_release_file_url(
                    source,
                    url,
                    self.read_timeout,
                    deadline=deadline,
                )
                with self._lock:
                    if self._closed or generation != self._generation:
                        conn.close()
                        raise UpdateCancelled()
                    self._active_connection = conn
                    self._active_response = response
                    self._active_socket = sock
            else:
                conn = _request(
                    source,
                    url,
                    self.read_timeout,
                    deadline=deadline,
                )
                with self._lock:
                    if self._closed or generation != self._generation:
                        conn.close()
                        raise UpdateCancelled()
                    self._active_connection = conn
                _set_socket_timeout(conn.sock, self.read_timeout, deadline)
                response = conn.getresponse()
                sock = _response_socket(response, conn)
                with self._lock:
                    if self._closed or generation != self._generation:
                        raise UpdateCancelled()
                    self._active_response = response
                    self._active_socket = sock
            _set_socket_timeout(sock, self.read_timeout, deadline)
            if response.status != 200:
                raise UpdateError(
                    "UPDATE_DOWNLOAD_FAILED", f"下载 HTTP {response.status}"
                )
            length = response.getheader("Content-Length")
            if length is None:
                raise UpdateError(
                    "UPDATE_DOWNLOAD_INVALID", "下载响应缺少 Content-Length"
                )
            try:
                size = int(length)
            except ValueError:
                raise UpdateError("UPDATE_DOWNLOAD_INVALID", "下载大小不合法") from None
            if size != manifest.package_size or size > MAX_PACKAGE_BYTES:
                raise UpdateError("UPDATE_PACKAGE_MISMATCH", "下载大小与发行元数据不符")
            digest = hashlib.sha256()
            downloaded = 0
            with part.open("xb") as handle:
                while downloaded < size:
                    if self._cancel.is_set() or not self._is_current(generation):
                        raise UpdateCancelled()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise UpdateError(
                            "UPDATE_DOWNLOAD_TIMEOUT", "下载超过总期限"
                        )
                    if sock is not None:
                        sock.settimeout(min(self.read_timeout, remaining))
                    chunk = response.read1(min(CHUNK, size - downloaded))
                    if not chunk:
                        if time.monotonic() > deadline:
                            raise UpdateError(
                                "UPDATE_DOWNLOAD_TIMEOUT", "下载超过总期限"
                            )
                        raise UpdateError(
                            "UPDATE_DOWNLOAD_INVALID", "下载提前结束"
                        )
                    if time.monotonic() > deadline:
                        raise UpdateError(
                            "UPDATE_DOWNLOAD_TIMEOUT", "下载超过总期限"
                        )
                    handle.write(chunk)
                    digest.update(chunk)
                    downloaded += len(chunk)
                    with self._lock:
                        if self._closed or generation != self._generation:
                            raise UpdateCancelled()
                        self._progress_downloaded = downloaded
                handle.flush()
                os.fsync(handle.fileno())
            if self._cancel.is_set() or not self._is_current(generation):
                raise UpdateCancelled()
            if digest.hexdigest() != manifest.package_sha256:
                raise UpdateError(
                    "UPDATE_PACKAGE_MISMATCH", "下载 SHA-256 与发行元数据不符"
                )
            return digest.hexdigest()
        finally:
            _close_io(response=response, sock=sock, conn=conn)
            with self._lock:
                if self._active_connection is conn:
                    self._active_connection = None
                if self._active_response is response:
                    self._active_response = None
                if self._active_socket is sock:
                    self._active_socket = None

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            if self._state != "downloading":
                return self._snapshot()
            self._cancel.set()
            conn = self._active_connection
            response = self._active_response
            sock = self._active_socket
            segment_ios = list(self._segment_ios)
        _close_io(response=response, sock=sock, conn=conn)
        # Interrupt every live parallel-segment transport the same way.
        for seg_conn, seg_response, seg_sock in segment_ios:
            _close_io(response=seg_response, sock=seg_sock, conn=seg_conn)
        return self._snapshot()

    def _save_verified_download_proof(
        self, generation: int, staging_dir: Path
    ) -> None:
        try:
            with self._lock:
                if (
                    self._closed
                    or generation != self._generation
                    or self._staging_dir != staging_dir
                ):
                    return
                metadata_raw = self._metadata_raw
                download_id = self._download_id
                source = self._manifest_source or self.source
            if (
                not isinstance(metadata_raw, (bytes, bytearray))
                or not metadata_raw
                or not isinstance(download_id, str)
                or staging_dir.name != download_id
                or source is None
                or not getattr(source, "public_keys", None)
            ):
                return
            root = self._cleanup_install_root()
            if root is None:
                return
            update_cleanup.save_verified_download_proof(
                root,
                download_id,
                bytes(metadata_raw),
                source,
            )
        except Exception:  # noqa: BLE001 - proof cache is best effort only
            return

    def _clean_cancel(self, staging_dir: Path) -> None:
        try:
            directory = Path(staging_dir)
            with self._lock:
                owned = (
                    directory in self._owned_staging_dirs
                    and self._download_id == directory.name
                    and self._staging_dir == directory
                )
            if not owned:
                return
            if directory.parent != self.staging_root:
                return
            name = directory.name
            if len(name) != 24 or any(
                char not in "0123456789abcdef" for char in name
            ):
                return
            try:
                ensure_safe_path(directory)
            except (OSError, PathSafetyError):
                return
            if (
                directory.is_symlink()
                or is_reparse_point(directory)
                or not directory.is_dir()
            ):
                return
            try:
                entries = sorted(directory.iterdir(), key=lambda item: item.name)
            except OSError:
                return
            for entry in entries:
                entry_name = entry.name
                allowed = entry_name in ("package.zip", "package.zip.part")
                if (
                    not allowed
                    and entry_name.startswith("package.zip.seg-")
                    and len(entry_name) == len("package.zip.seg-") + 3
                    and entry_name[-3:].isdigit()
                ):
                    allowed = True
                if not allowed:
                    continue
                try:
                    ensure_safe_path(entry)
                    if (
                        entry.is_symlink()
                        or is_reparse_point(entry)
                        or not entry.is_file()
                        or has_multiple_hard_links(entry)
                    ):
                        continue
                    entry.unlink()
                except (OSError, PathSafetyError):
                    continue
            try:
                remaining = list(directory.iterdir())
            except OSError:
                return
            if remaining:
                return
            try:
                ensure_safe_path(directory)
                if (
                    directory.is_symlink()
                    or is_reparse_point(directory)
                    or not directory.is_dir()
                ):
                    return
                directory.rmdir()
            except (OSError, PathSafetyError):
                return
            with self._lock:
                self._owned_staging_dirs.discard(directory)
        except Exception:  # noqa: BLE001 - cancellation cleanup is best effort
            return

    def _preserve_failure(self, staging_dir: Path, code: str, message: str) -> None:
        # Keep the first failed download evidence; never delete it as a
        # generic startup cleanup. The page only receives the sanitized code.
        try:
            ensure_safe_path(staging_dir)
            staging_dir.mkdir(parents=True, exist_ok=True)
            (staging_dir / "failure.json").write_text(
                json.dumps(
                    {"code": code, "message": message, "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass

    def shutdown(self) -> bool:
        with self._lock:
            self._closed = True
            self._generation += 1
            self._cancel.set()
            self._state = "closed"
            self._reason = "UPDATE_SHUTDOWN"
            self._error_code = None
            self._error_message = None
            thread = self._thread
            conn = self._active_connection
            response = self._active_response
            sock = self._active_socket
            segment_ios = list(self._segment_ios)
        _close_io(response=response, sock=sock, conn=conn)
        for seg_conn, seg_response, seg_sock in segment_ios:
            _close_io(response=seg_response, sock=seg_sock, conn=seg_conn)
        if thread is not None:
            thread.join(timeout=5.0)
            return not thread.is_alive()
        return True


def _default_staging_root() -> Path:
    import update_paths

    # A manager without an explicit process-confirmed install root must not
    # borrow another preview registration's staging area.
    return update_paths.neutral_staging_root()
