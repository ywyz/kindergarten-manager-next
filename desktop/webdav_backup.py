"""HTTPS WebDAV transport for the complete backup package.

Only the standard library is used (``http.client`` + ``ssl``); no new
dependency is introduced.  The client is deliberately narrow:

- HTTPS only (the URL is validated by ``webdav_credentials``); TLS
  certificate and hostname verification is always on by default.  Tests may
  inject an isolated ``ssl.SSLContext`` built from a synthetic CA; the
  production default is ``ssl.create_default_context()`` with the bundled
  certifi public roots loaded on top of the system trust store.
- Redirects are never followed.  Any 3xx answer is a controlled error, so
  credentials cannot be forwarded to a different origin.
- Every remote path is built strictly below the configured collection; upload
  names are generated from a random snapshot id, and only final
  ``kgm-backup-<utc>-<snapshot>.kgmbackup`` names are listable.  Partial
  uploads (``*.partial``) and foreign files never enter the version list.
- Upload is immutable: a unique partial name is PUT, then MOVE with
  ``Overwrite: F`` publishes it.  An existing final name is never replaced;
  a repeat of the same snapshot is verified (HEAD size) and reported as
  already published, a different file is a collision.
- Per the 2026-11-26 teacher decision the WebDAV remote copy may be either
  password-encrypted (Format 1 MODE_PASSWORD, the historical default) or an
  explicitly acknowledged plaintext package (MODE_PLAINTEXT).  The host
  enforces the explicit acknowledgement before any plaintext upload; this
  client accepts both modes and reports the mode it saw on download so the
  panel can show the no-password hint.  TLS, redirect, path and size
  protections apply identically in both modes.
- Size, whole-operation time and transfer-rate limits are enforced; cancel is
  checked between chunks.  All failures map to stable ``WEBDAV_*`` codes with
  teacher-facing text; no URL with credentials, password or absolute local
  path is included in a message.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import math
import os
import re
import socket
import ssl
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import continuity_relations as relations
from app.local import backup_format
from app.local import backup_incremental
from webdav_credentials import WebdavEndpoint

DAV_NS = "DAV:"
USER_AGENT = "KindergartenManager-WebDAV/1"
NAME_PREFIX = "kgm-backup-"
PARTIAL_PREFIX = "kgm-partial-"
FINAL_PATTERN = re.compile(
    r"^kgm-backup-(\d{8}T\d{6}Z)-([0-9a-f]{32})\.kgmbackup$"
)
PARTIAL_PATTERN = re.compile(r"^kgm-partial-([0-9a-f]{32})\.kgmbackup\.partial$")
SNAPSHOT_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")

MAX_LIST_VERSIONS = 200
MAX_MULTISTATUS_BYTES = 2 * 1024 * 1024
MAX_SMALL_RESPONSE_BYTES = 64 * 1024
DESCRIPTOR_SUFFIX = relations.DESCRIPTOR_SUFFIX
MAX_DESCRIPTOR_BYTES = relations.MAX_DESCRIPTOR_BYTES
MAX_DESCRIPTOR_TOTAL_BYTES = relations.MAX_DESCRIPTOR_TOTAL_BYTES
MAX_DESCRIPTORS = relations.MAX_DESCRIPTORS
DEFAULT_CHECK_TIMEOUT = 30.0

DEFAULT_CONNECT_TIMEOUT = 10.0
DEFAULT_IO_TIMEOUT = 30.0
DEFAULT_OPERATION_TIMEOUT = 1800.0
DEFAULT_RATE_BYTES_PER_SECOND = 8 * 1024 * 1024
DEFAULT_MAX_PACKAGE_BYTES = 8 * 1024 * 1024 * 1024
DEFAULT_CHUNK_BYTES = 256 * 1024


class WebdavError(RuntimeError):
    """Controlled WebDAV refusal with a stable public code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class WebdavCancelled(WebdavError):
    def __init__(self, message: str = "WebDAV 操作已取消"):
        super().__init__("WEBDAV_CANCELLED", message)


class ContinuityDescriptorError(WebdavError):
    def __init__(
        self,
        code: str = "WEBDAV_DESCRIPTOR_INVALID",
        message: str = "快照接续说明不合法",
    ):
        super().__init__(code, message)


@dataclass(frozen=True)
class WebdavVersion:
    name: str
    size: int
    modified_at: str | None


@dataclass(frozen=True)
class CollectionListing:
    """One read-only Depth 1 listing with completeness evidence.

    ``versions`` is the legacy visible window (at most 200 final packages).
    Completeness/counts are captured before that slice so a 201st valid item or
    a truncated/oversized response cannot be mistaken for a complete listing.
    """

    versions: tuple[WebdavVersion, ...]
    complete: bool
    raw_valid_count: int
    truncated: bool = False
    partial_count: int = 0
    unknown_count: int = 0
    descriptors: tuple[WebdavVersion, ...] = ()
    descriptor_count: int = 0

    @property
    def descriptor_names(self) -> tuple[str, ...]:
        return tuple(item.name for item in self.descriptors)

    @property
    def visible_count(self) -> int:
        return len(self.versions)

    @property
    def empty(self) -> bool:
        return (
            self.complete
            and self.raw_valid_count == 0
            and self.partial_count == 0
            and self.unknown_count == 0
        )


def normalize_listing(value: object) -> CollectionListing:
    """Normalize a real inspection or a legacy test-double list result.

    A bare list is accepted only for existing test doubles; because it carries
    no raw-count/completeness metadata, exactly 200 returned items are not
    treated as proof of completeness.
    """
    if isinstance(value, CollectionListing):
        return value
    if isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raw_items = getattr(value, "versions", ())
        items = list(raw_items) if isinstance(raw_items, (list, tuple)) else []
    truncated = bool(getattr(value, "truncated", False))
    raw_count = getattr(value, "raw_count", None)
    if type(raw_count) is not int or raw_count < len(items):
        raw_count = len(items)
    if raw_count > MAX_LIST_VERSIONS:
        truncated = True
    explicit_complete = getattr(value, "complete", None)
    if isinstance(explicit_complete, bool):
        complete = explicit_complete and not truncated
    else:
        complete = (not truncated) and raw_count < MAX_LIST_VERSIONS
    partial_count = getattr(value, "partial_count", 0)
    unknown_count = getattr(value, "unknown_count", 0)
    raw_descriptors = getattr(value, "descriptors", ())
    descriptors = tuple(raw_descriptors) if isinstance(raw_descriptors, (list, tuple)) else ()
    descriptor_count = getattr(value, "descriptor_count", len(descriptors))
    if type(descriptor_count) is not int or descriptor_count < len(descriptors):
        descriptor_count = len(descriptors)
    return CollectionListing(
        versions=tuple(items[:MAX_LIST_VERSIONS]),
        complete=bool(complete),
        raw_valid_count=int(raw_count),
        truncated=bool(truncated),
        partial_count=int(partial_count or 0),
        unknown_count=int(unknown_count or 0),
        descriptors=descriptors,
        descriptor_count=int(descriptor_count),
    )


class _TruncatedVersions(list[WebdavVersion]):
    """The visible window cannot prove an absent parent is missing."""

    truncated = True
    raw_count = 0


@dataclass(frozen=True)
class UploadResult:
    name: str
    size: int
    already_published: bool
    verified: bool = True
    proof_kind: str = "none"
    remote_sha256: str | None = None
    remote_size: int | None = None
    proof_name: str | None = None


@dataclass(frozen=True)
class DownloadResult:
    name: str
    size: int
    sha256: str
    # False for an explicitly-acknowledged plaintext package: the panel shows
    # the no-password hint instead of asking for a restore password.
    encrypted: bool = True


@dataclass(frozen=True)
class ContinuityDiscovery:
    listing: CollectionListing
    report: relations.DiscoveryReport
    descriptors_allowed: bool
    complete: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class DescriptorPublishResult:
    name: str
    size: int
    sha256: str
    already_published: bool
    verified: bool = True


@dataclass(frozen=True)
class SnapshotPublishResult:
    package: UploadResult
    descriptor: DescriptorPublishResult | None
    descriptor_error: WebdavError | None
    listing: CollectionListing | None
    package_names: tuple[str, ...]
    third_point_detected: bool
    complete: bool


def descriptor_name_for(package_name: str) -> str:
    if (
        not isinstance(package_name, str)
        or FINAL_PATTERN.fullmatch(package_name) is None
    ):
        raise ContinuityDescriptorError(
            "WEBDAV_DESCRIPTOR_NAME_INVALID", "快照包名不合法"
        )
    return package_name + DESCRIPTOR_SUFFIX


def _descriptor_package_name(name: str) -> str | None:
    if not isinstance(name, str) or not name.endswith(DESCRIPTOR_SUFFIX):
        return None
    package_name = name[: -len(DESCRIPTOR_SUFFIX)]
    if FINAL_PATTERN.fullmatch(package_name) is None:
        return None
    return package_name


def remote_name_for(snapshot_id: str, *, now: datetime | None = None) -> str:
    """Final immutable remote name for one snapshot id."""
    if not SNAPSHOT_ID_PATTERN.fullmatch(snapshot_id or ""):
        raise WebdavError("WEBDAV_NAME_INVALID", "备份标识不合法")
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stamp = moment.strftime("%Y%m%dT%H%M%SZ")
    return f"{NAME_PREFIX}{stamp}-{snapshot_id}.kgmbackup"


class _DeadlineGuard:
    """Close the socket at a monotonic whole-operation deadline.

    A per-read socket timeout alone lets a trickling server exceed the total
    budget forever; the timer shuts the socket down so the blocked read fails.
    """

    def __init__(self, connection: http.client.HTTPSConnection, seconds: float):
        self.connection = connection
        self.deadline = time.monotonic() + max(0.001, seconds)
        self.expired = threading.Event()
        self._response = None
        self._response_sock = None
        self._timer = threading.Timer(max(0.001, seconds), self._expire)
        self._timer.daemon = True
        self._timer.start()

    def attach_response(self, response) -> None:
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
            except Exception:  # noqa: BLE001 - deadline cleanup
                pass
        try:
            self.connection.close()
        except Exception:  # noqa: BLE001
            pass

    def cancel(self) -> None:
        self._timer.cancel()

    def remaining(self) -> float:
        return self.deadline - time.monotonic()


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise WebdavCancelled()


def _basic_auth(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def _load_bundled_public_roots(context: ssl.SSLContext) -> None:
    """Add the bundled certifi public roots on top of the system trust.

    A public WebDAV host can chain to a root the Windows system store lacks
    (observed for the CFCA chain of data.cstcloud.cn).  certifi ships with
    the locked package and is loaded in addition to, never instead of, the
    system roots; certificate and hostname verification stays strict.
    """
    import certifi

    context.load_verify_locations(cafile=certifi.where())


def _read_body_bounded(
    response, limit: int, *, cancel: threading.Event | None = None
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        _check_cancel(cancel)
        chunk = response.read(min(65536, limit - total + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise WebdavError("WEBDAV_RESPONSE_INVALID", "WebDAV 服务器响应超出上限")
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_collection_entries(
    body: bytes, collection_path: str
) -> tuple[list[WebdavVersion], dict[str, int]]:
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise WebdavError("WEBDAV_RESPONSE_INVALID", "WebDAV 版本列表格式不正确") from exc
    entries: list[WebdavVersion] = []
    seen: set[str] = set()
    partial_count = 0
    unknown_count = 0
    for response in root.iter(f"{{{DAV_NS}}}response"):
        href = response.findtext(f"{{{DAV_NS}}}href")
        if not href:
            continue
        path = urllib.parse.urlsplit(href).path
        if not path.startswith(collection_path):
            # A server answer outside the configured collection is ignored,
            # never used as a download path.
            continue
        name = urllib.parse.unquote(path[len(collection_path):])
        if name in ("", ".", ".."):
            # The collection's own response is expected in a Depth 1 reply.
            continue
        if "/" in name or "\\" in name:
            unknown_count += 1
            continue
        if not FINAL_PATTERN.fullmatch(name):
            if _descriptor_package_name(name) is not None:
                continue
            if PARTIAL_PATTERN.fullmatch(name):
                partial_count += 1
            else:
                unknown_count += 1
            continue
        prop = response.find(f"{{{DAV_NS}}}propstat/{{{DAV_NS}}}prop")
        if prop is None:
            unknown_count += 1
            continue
        resource_type = prop.find(f"{{{DAV_NS}}}resourcetype")
        if resource_type is not None and resource_type.find(f"{{{DAV_NS}}}collection") is not None:
            unknown_count += 1
            continue
        size_text = prop.findtext(f"{{{DAV_NS}}}getcontentlength")
        try:
            size = int(size_text) if size_text is not None else -1
        except ValueError:
            size = -1
        modified = prop.findtext(f"{{{DAV_NS}}}getlastmodified")
        if name in seen:
            raise WebdavError("WEBDAV_RESPONSE_INVALID", "远端备份列表存在同名版本，请保留整组文件并重新检查")
        seen.add(name)
        entries.append(
            WebdavVersion(
                name=name,
                size=max(size, 0) if size >= 0 else 0,
                modified_at=modified.strip() if modified else None,
            )
        )
    entries.sort(key=lambda item: item.name, reverse=True)
    return entries, {
        "partial_count": partial_count,
        "unknown_count": unknown_count,
    }


def _dav_status_code(text: object) -> int | None:
    if not isinstance(text, str):
        return None
    match = re.search(r"HTTP/\d+(?:\.\d+)?\s+(\d{3})", text.strip())
    if match is None:
        return None
    return int(match.group(1))


def _strict_prop_from_propstats(
    response: ET.Element, *, context: str, collection: bool = False
) -> ET.Element:
    """Return the successful prop element or raise a DAV error.

    A 207 multistatus response with a 403 propstat (or no propstat/status/prop)
    is not a complete readable result.  Missing fields never become a fake
    empty listing or a complete entry.
    """
    status_elem = response.find(f"{{{DAV_NS}}}status")
    direct_code = _dav_status_code(
        status_elem.text if status_elem is not None else None
    )
    if direct_code is not None and not 200 <= direct_code < 300:
        if direct_code in (401, 403):
            raise WebdavError(
                "WEBDAV_AUTH_FAILED", "WebDAV 用户名或密码不正确，或没有访问权限"
            )
        raise WebdavError(
            "WEBDAV_RESPONSE_INVALID",
            f"WebDAV {context}条目状态不可读取（{direct_code}）",
        )
    propstats = list(response.findall(f"{{{DAV_NS}}}propstat"))
    if not propstats:
        # A collection response with direct 2xx status but no propstat is
        # missing the required DAV property fields.
        raise WebdavError(
            "WEBDAV_RESPONSE_INVALID",
            f"WebDAV {context}响应缺少必要属性",
        )
    combined = ET.Element(f"{{{DAV_NS}}}prop")
    selected_count = 0
    failed_codes: list[int] = []
    for propstat in propstats:
        status = propstat.find(f"{{{DAV_NS}}}status")
        prop = propstat.find(f"{{{DAV_NS}}}prop")
        code = _dav_status_code(status.text if status is not None else None)
        if code is None or prop is None:
            raise WebdavError(
                "WEBDAV_RESPONSE_INVALID",
                f"WebDAV {context}响应缺少必要字段",
            )
        if 200 <= code < 300:
            selected_count += 1
            for child in list(prop):
                combined.append(child)
            continue
        failed_codes.append(code)
    if selected_count == 0:
        if collection and any(code in (401, 403) for code in failed_codes):
            raise WebdavError(
                "WEBDAV_AUTH_FAILED", "WebDAV 用户名或密码不正确，或没有访问权限"
            )
        code = failed_codes[0] if failed_codes else 0
        raise WebdavError(
            "WEBDAV_RESPONSE_INVALID",
            f"WebDAV {context}属性不可读取（{code}）",
        )
    # A failed propstat is only harmless if the successful propstate(s)
    # actually supplied the required fields checked by the caller.
    return combined


def _parse_collection_entries_strict(
    body: bytes, collection_path: str
) -> tuple[list[WebdavVersion], dict[str, int]]:
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise WebdavError(
            "WEBDAV_RESPONSE_INVALID", "WebDAV 版本列表格式不正确"
        ) from exc
    if root.tag != f"{{{DAV_NS}}}multistatus":
        raise WebdavError(
            "WEBDAV_RESPONSE_INVALID",
            "WebDAV 服务器返回的不是 DAV multistatus 响应",
        )
    base_path = urllib.parse.unquote(collection_path)
    if not base_path.endswith("/"):
        base_path += "/"
    entries: list[WebdavVersion] = []
    descriptor_entries: list[WebdavVersion] = []
    seen: set[str] = set()
    seen_descriptors: set[str] = set()
    partial_count = 0
    unknown_count = 0
    collection_seen = False
    responses = list(root.iter(f"{{{DAV_NS}}}response"))
    if not responses:
        raise WebdavError(
            "WEBDAV_RESPONSE_INVALID",
            "WebDAV 版本列表响应为空且不完整",
        )
    for response in responses:
        href_elem = response.find(f"{{{DAV_NS}}}href")
        href = href_elem.text if href_elem is not None else None
        if not isinstance(href, str) or not href.strip():
            raise WebdavError(
                "WEBDAV_RESPONSE_INVALID",
                "WebDAV 版本列表响应缺少 href",
            )
        decoded_path = urllib.parse.unquote(
            urllib.parse.urlsplit(href.strip()).path
        )
        if decoded_path.rstrip("/") == base_path.rstrip("/"):
            collection_seen = True
            prop = _strict_prop_from_propstats(
                response, context="目录", collection=True
            )
            resource_type = prop.find(f"{{{DAV_NS}}}resourcetype")
            if (
                resource_type is None
                or resource_type.find(f"{{{DAV_NS}}}collection") is None
            ):
                raise WebdavError(
                    "WEBDAV_RESPONSE_INVALID",
                    "WebDAV 目录响应缺少 collection 资源类型",
                )
            continue
        if not decoded_path.startswith(base_path):
            # Answers outside the configured collection are ignored, never
            # used as a download path (legacy/defensive boundary).
            continue
        name = decoded_path[len(base_path):]
        if "\\" in name or name.endswith("/") or "/" in name:
            unknown_count += 1
            continue
        if not name or name in (".", ".."):
            raise WebdavError(
                "WEBDAV_RESPONSE_INVALID",
                "WebDAV 版本列表包含不合法路径",
            )
        descriptor_package = _descriptor_package_name(name)
        if descriptor_package is None and not FINAL_PATTERN.fullmatch(name):
            if PARTIAL_PATTERN.fullmatch(name):
                partial_count += 1
            else:
                unknown_count += 1
            continue
        if descriptor_package is not None:
            prop = _strict_prop_from_propstats(
                response, context="接续说明条目", collection=False
            )
            resource_type = prop.find(f"{{{DAV_NS}}}resourcetype")
            if (
                resource_type is None
                or resource_type.find(f"{{{DAV_NS}}}collection") is not None
            ):
                unknown_count += 1
                continue
            size_text = prop.findtext(f"{{{DAV_NS}}}getcontentlength")
            size_value = 0
            if size_text is not None:
                try:
                    parsed_size = int(size_text.strip())
                    if parsed_size < 0:
                        raise ValueError
                    size_value = parsed_size
                except (TypeError, ValueError) as exc:
                    raise WebdavError(
                        "WEBDAV_RESPONSE_INVALID",
                        "WebDAV 接续说明条目大小字段不合法",
                    ) from exc
            modified = prop.findtext(f"{{{DAV_NS}}}getlastmodified")
            if name in seen_descriptors:
                raise WebdavError(
                    "WEBDAV_RESPONSE_INVALID",
                    "远端接续说明列表存在同名条目，请保留整组文件并重新检查",
                )
            seen_descriptors.add(name)
            descriptor_entries.append(
                WebdavVersion(
                    name=name,
                    size=size_value,
                    modified_at=modified.strip() if modified else None,
                )
            )
            continue
        prop = _strict_prop_from_propstats(
            response, context="备份条目", collection=False
        )
        resource_type = prop.find(f"{{{DAV_NS}}}resourcetype")
        if resource_type is None:
            raise WebdavError(
                "WEBDAV_RESPONSE_INVALID",
                "WebDAV 备份条目缺少 resourcetype 字段",
            )
        if resource_type.find(f"{{{DAV_NS}}}collection") is not None:
            raise WebdavError(
                "WEBDAV_RESPONSE_INVALID",
                "WebDAV 备份条目不能是目录",
            )
        size_text = prop.findtext(f"{{{DAV_NS}}}getcontentlength")
        if size_text is None:
            raise WebdavError(
                "WEBDAV_RESPONSE_INVALID",
                "WebDAV 备份条目缺少大小字段",
            )
        try:
            size_value = int(size_text.strip())
            if size_value < 0:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise WebdavError(
                "WEBDAV_RESPONSE_INVALID",
                "WebDAV 备份条目大小字段不合法",
            ) from exc
        modified = prop.findtext(f"{{{DAV_NS}}}getlastmodified")
        if name in seen:
            raise WebdavError(
                "WEBDAV_RESPONSE_INVALID",
                "远端备份列表存在同名版本，请保留整组文件并重新检查",
            )
        seen.add(name)
        entries.append(
            WebdavVersion(
                name=name,
                size=size_value,
                modified_at=modified.strip() if modified else None,
            )
        )
    if not collection_seen:
        raise WebdavError(
            "WEBDAV_RESPONSE_INVALID",
            "WebDAV 版本列表缺少目录响应",
        )
    entries.sort(key=lambda item: item.name, reverse=True)
    descriptor_entries.sort(key=lambda item: item.name, reverse=True)
    return entries, {
        "partial_count": partial_count,
        "unknown_count": unknown_count,
        "descriptors": tuple(descriptor_entries),
        "descriptor_count": len(descriptor_entries),
    }


def _parse_version_entries(body: bytes, collection_path: str) -> list[WebdavVersion]:
    entries, _markers = _parse_collection_entries(body, collection_path)
    return entries


def _coerce_utc(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise WebdavError("WEBDAV_NAME_INVALID", "备份创建时间不合法") from exc
        value = parsed
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class WebdavClient:
    """One configured WebDAV collection, one bounded operation at a time."""

    def __init__(
        self,
        endpoint: WebdavEndpoint,
        *,
        ssl_context: ssl.SSLContext | None = None,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        io_timeout: float = DEFAULT_IO_TIMEOUT,
        operation_timeout: float = DEFAULT_OPERATION_TIMEOUT,
        rate_bytes_per_second: float = DEFAULT_RATE_BYTES_PER_SECOND,
        max_package_bytes: int = DEFAULT_MAX_PACKAGE_BYTES,
        chunk_bytes: int = DEFAULT_CHUNK_BYTES,
    ):
        self.endpoint = endpoint
        self._ssl_context = ssl_context
        self.connect_timeout = max(0.1, float(connect_timeout))
        self.io_timeout = max(0.1, float(io_timeout))
        self.operation_timeout = max(0.1, float(operation_timeout))
        self.rate_bytes_per_second = max(0.0, float(rate_bytes_per_second))
        self.max_package_bytes = min(
            max(1, int(max_package_bytes)), backup_format.MAX_TOTAL_BYTES
        )
        self.chunk_bytes = max(4096, int(chunk_bytes))
        parts = urllib.parse.urlsplit(endpoint.url)
        self._collection_path = parts.path or "/"
        if not self._collection_path.endswith("/"):
            self._collection_path += "/"
        self._collection_path_quoted = urllib.parse.quote(self._collection_path, safe="/")
        self._host = parts.hostname or ""
        if not self._host:
            raise WebdavError("WEBDAV_URL_INVALID", "WebDAV 地址缺少主机名")
        self._port = parts.port
        self._auth_header = _basic_auth(endpoint.username, endpoint.password)
        if ":" in self._host:
            # IPv6 literal: http.client accepts it as-is; Host uses brackets.
            self._connect_host = self._host
            self._host_header_name = f"[{self._host}]"
        else:
            try:
                self._connect_host = self._host.encode("idna").decode("ascii")
            except UnicodeError as exc:
                raise WebdavError("WEBDAV_URL_INVALID", "WebDAV 主机名不正确") from exc
            self._host_header_name = self._connect_host.lower()

    # -- TLS / connection ------------------------------------------------
    def _context(self) -> ssl.SSLContext:
        # Production default: full certificate + hostname verification over
        # the system trust store plus the bundled certifi public roots.
        # Tests pass their own isolated context, which is returned untouched.
        if self._ssl_context is not None:
            return self._ssl_context
        context = ssl.create_default_context()
        try:
            _load_bundled_public_roots(context)
        except (ImportError, OSError, ssl.SSLError):
            # The strict system trust store still applies without the bundle.
            pass
        return context

    def _connect(self) -> http.client.HTTPSConnection:
        context = self._context()
        try:
            return http.client.HTTPSConnection(
                self._connect_host,
                self._port,
                timeout=self.connect_timeout,
                context=context,
            )
        except (ssl.SSLError, OSError) as exc:
            raise WebdavError("WEBDAV_CONNECT_FAILED", "无法连接 WebDAV 服务器") from exc

    @staticmethod
    def _map_transport_error(exc: BaseException, guard: _DeadlineGuard | None) -> WebdavError:
        if guard is not None and guard.expired.is_set():
            return WebdavError("WEBDAV_TIMEOUT", "WebDAV 操作超时，请稍后重试")
        if isinstance(exc, http.client.IncompleteRead):
            return WebdavError("WEBDAV_TRANSFER_INCOMPLETE", "WebDAV 传输不完整，已停止")
        if isinstance(exc, ssl.SSLCertVerificationError):
            return WebdavError(
                "WEBDAV_CERTIFICATE_INVALID", "无法验证 WebDAV 服务器证书，已停止连接"
            )
        if isinstance(exc, ssl.SSLError):
            return WebdavError("WEBDAV_TLS_FAILED", "WebDAV 安全连接失败，已停止连接")
        if isinstance(exc, (socket.timeout, TimeoutError)):
            return WebdavError("WEBDAV_TIMEOUT", "WebDAV 操作超时，请稍后重试")
        return WebdavError("WEBDAV_CONNECT_FAILED", "无法连接 WebDAV 服务器")

    def _remote_path(self, name: str) -> str:
        """Build and re-check one request path strictly below the collection."""
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            raise WebdavError("WEBDAV_PATH_ESCAPE", "拒绝越出配置集合的 WebDAV 路径")
        path = self._collection_path_quoted + urllib.parse.quote(name, safe="")
        if not path.startswith(self._collection_path_quoted):
            raise WebdavError("WEBDAV_PATH_ESCAPE", "拒绝越出配置集合的 WebDAV 路径")
        return path

    def _absolute_url(self, path: str) -> str:
        return f"https://{self._host_header_name}{self._format_port()}{path}"

    def _format_port(self) -> str:
        if self._port is None or self._port == 443:
            return ""
        return f":{self._port}"

    def _open(
        self, method: str, name: str | None, *, deadline: float | None = None
    ) -> tuple[http.client.HTTPSConnection, http.client.HTTPResponse, _DeadlineGuard]:
        budget = self.operation_timeout if deadline is None else min(
            self.operation_timeout, max(0.1, deadline)
        )
        connection = self._connect()
        guard = _DeadlineGuard(connection, budget)
        path = self._collection_path_quoted if name is None else self._remote_path(name)
        try:
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            connection.putheader("Host", self._host_header())
            connection.putheader("User-Agent", USER_AGENT)
            connection.putheader("Authorization", self._auth_header)
        except Exception as exc:  # noqa: BLE001 - transport boundary
            guard.cancel()
            connection.close()
            raise self._map_transport_error(exc, guard) from exc
        return connection, path, guard

    def _host_header(self) -> str:
        if self._port is None:
            return self._host_header_name
        return f"{self._host_header_name}:{self._port}"

    def _finish(
        self,
        connection: http.client.HTTPSConnection,
        response: http.client.HTTPResponse | None,
        guard: _DeadlineGuard,
    ) -> None:
        guard.cancel()
        if response is not None:
            try:
                response.close()
            except Exception:  # noqa: BLE001 - cleanup only
                pass
        try:
            connection.close()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _reject_redirect(status: int) -> None:
        if status in (301, 302, 303, 307, 308):
            raise WebdavError(
                "WEBDAV_REDIRECT_REJECTED",
                "WebDAV 服务器要求重定向，已拒绝以免把凭据发往其他地址",
            )

    @staticmethod
    def _auth_error(status: int) -> bool:
        return status in (401, 403)

    # -- collection / versions ------------------------------------------
    def ensure_collection(self, *, timeout: float | None = None) -> dict:
        """Verify the collection; create it once with MKCOL when missing."""
        deadline = self.operation_timeout if timeout is None else timeout
        body = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>'
        )
        status = self._propfind_status(body, depth="0", deadline=deadline)
        if status in (200, 207):
            return {"ok": True, "created": False}
        if self._auth_error(status):
            raise WebdavError(
                "WEBDAV_AUTH_FAILED", "WebDAV 用户名或密码不正确，或没有访问权限"
            )
        if status != 404:
            raise WebdavError(
                "WEBDAV_COLLECTION_FAILED", "无法访问 WebDAV 备份目录，请检查地址"
            )
        mkcol_status = self._simple_status("MKCOL", None, deadline=deadline)
        if self._auth_error(mkcol_status):
            raise WebdavError(
                "WEBDAV_AUTH_FAILED", "WebDAV 用户名或密码不正确，或没有访问权限"
            )
        if mkcol_status not in (200, 201, 204, 405):
            raise WebdavError(
                "WEBDAV_COLLECTION_FAILED", "无法创建 WebDAV 备份目录，请检查路径"
            )
        return {"ok": True, "created": True}

    def _fetch_collection_xml(
        self,
        *,
        cancel: threading.Event | None = None,
        timeout: float | None = None,
    ) -> bytes:
        body = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/>'
            b"<d:getcontentlength/><d:getlastmodified/></d:prop></d:propfind>"
        )
        _check_cancel(cancel)
        deadline = None if timeout is None else max(0.1, float(timeout))
        connection, path, guard = self._open(
            "PROPFIND", None, deadline=deadline
        )
        response = None
        try:
            connection.putheader("Depth", "1")
            connection.putheader("Content-Type", "application/xml; charset=utf-8")
            connection.putheader("Content-Length", str(len(body)))
            connection.endheaders(body)
            response = connection.getresponse()
            guard.attach_response(response)
            status = response.status
            self._reject_redirect(status)
            if self._auth_error(status):
                raise WebdavError(
                    "WEBDAV_AUTH_FAILED", "WebDAV 用户名或密码不正确，或没有访问权限"
                )
            if status == 404:
                raise WebdavError("WEBDAV_COLLECTION_FAILED", "远端备份目录不存在")
            if status not in (200, 207):
                raise WebdavError(
                    "WEBDAV_HTTP_ERROR", f"WebDAV 服务器返回错误（{status}）"
                )
            raw = _read_body_bounded(
                response, MAX_MULTISTATUS_BYTES, cancel=cancel
            )
        except WebdavError:
            raise
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise self._map_transport_error(exc, guard) from exc
        finally:
            self._finish(connection, response, guard)
        _check_cancel(cancel)
        return raw

    def inspect_collection(
        self,
        *,
        cancel: threading.Event | None = None,
        timeout: float | None = None,
    ) -> CollectionListing:
        """Read-only Depth 1 listing with strict completeness evidence.

        Never creates the collection, uploads, or downloads package bodies.
        ``timeout`` caps the whole-probe deadline for startup/reconnect checks.
        Non-DAV/200 HTML, failed/missing responses, missing href/status/props
        and invalid entry sizes are errors -- never a complete empty listing.
        """
        raw = self._fetch_collection_xml(
            cancel=cancel, timeout=timeout
        )
        entries, markers = _parse_collection_entries_strict(
            raw, self._collection_path_quoted
        )
        raw_count = len(entries)
        truncated = raw_count > MAX_LIST_VERSIONS
        descriptors = tuple(markers.get("descriptors", ()))
        descriptor_count = int(
            markers.get("descriptor_count", len(descriptors))
        )
        visible = tuple(entries[:MAX_LIST_VERSIONS])
        return CollectionListing(
            versions=visible,
            complete=not truncated and descriptor_count <= MAX_DESCRIPTORS,
            raw_valid_count=raw_count,
            truncated=truncated,
            partial_count=int(markers.get("partial_count", 0)),
            unknown_count=int(markers.get("unknown_count", 0)),
            descriptors=descriptors,
            descriptor_count=descriptor_count,
        )

    def _fetch_descriptor(
        self,
        name: str,
        *,
        cancel: threading.Event | None = None,
        timeout: float | None = None,
        max_bytes: int = MAX_DESCRIPTOR_BYTES,
    ) -> bytes:
        if _descriptor_package_name(name) is None:
            raise WebdavError(
                "WEBDAV_NAME_INVALID", "接续说明名称不合法"
            )
        if (
            type(max_bytes) is not int
            or max_bytes <= 0
            or max_bytes > MAX_DESCRIPTOR_BYTES
        ):
            raise WebdavError(
                "WEBDAV_DESCRIPTOR_TOO_LARGE", "接续说明读取上限不合法"
            )
        limit = max_bytes
        budget = (
            self.io_timeout
            if timeout is None
            else max(0.001, float(timeout))
        )
        connection, _path, guard = self._open("GET", name, deadline=budget)
        response = None
        chunks: list[bytes] = []
        total = 0
        try:
            connection.endheaders()
            response = connection.getresponse()
            guard.attach_response(response)
            self._reject_redirect(response.status)
            if self._auth_error(response.status):
                raise WebdavError(
                    "WEBDAV_AUTH_FAILED",
                    "WebDAV 用户名或密码不正确，或没有访问权限",
                )
            if response.status == 404:
                raise WebdavError(
                    "WEBDAV_DESCRIPTOR_MISSING", "远端接续说明不存在"
                )
            if response.status != 200:
                raise WebdavError(
                    "WEBDAV_DESCRIPTOR_READ_FAILED",
                    f"WebDAV 接续说明读取失败（服务器返回 {response.status}）",
                )
            declared = response.getheader("Content-Length")
            declared_size: int | None = None
            if declared is not None:
                try:
                    declared_size = int(declared)
                except ValueError:
                    declared_size = None
                if declared_size is not None and declared_size > limit:
                    if declared_size > MAX_DESCRIPTOR_BYTES:
                        raise WebdavError(
                            "WEBDAV_DESCRIPTOR_TOO_LARGE",
                            "接续说明超过单份大小上限",
                        )
                    raise WebdavError(
                        "WEBDAV_DESCRIPTOR_TOTAL_BYTES_LIMIT",
                        "接续说明读取超过剩余总量预算",
                    )
            while True:
                _check_cancel(cancel)
                if guard.remaining() <= 0:
                    raise WebdavError(
                        "WEBDAV_TIMEOUT", "WebDAV 接续说明读取超时"
                    )
                chunk = response.read(min(65536, limit - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    if limit == MAX_DESCRIPTOR_BYTES:
                        raise WebdavError(
                            "WEBDAV_DESCRIPTOR_TOO_LARGE",
                            "接续说明超过单份大小上限",
                        )
                    raise WebdavError(
                        "WEBDAV_DESCRIPTOR_TOTAL_BYTES_LIMIT",
                        "接续说明读取超过剩余总量预算",
                    )
                chunks.append(chunk)
            if declared_size is not None and total != declared_size:
                raise WebdavError(
                    "WEBDAV_TRANSFER_INCOMPLETE",
                    "接续说明实际字节数与声明长度不一致",
                )
        except WebdavError:
            raise
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise self._map_transport_error(exc, guard) from exc
        finally:
            self._finish(connection, response, guard)
        return b"".join(chunks)

    def inspect_continuity_collection(
        self,
        *,
        cancel: threading.Event | None = None,
        allow_descriptors: bool = False,
        timeout: float | None = None,
        max_seconds: float | None = None,
    ) -> ContinuityDiscovery:
        """Read-only strict listing plus optional bounded descriptor reads.

        Permission default is false: only the existing Depth 1 listing is
        fetched, with zero descriptor GETs and zero package GETs.  Even when
        allowed, only external descriptors are bounded-read; complete package
        bodies are never downloaded here.
        """
        budget = (
            DEFAULT_CHECK_TIMEOUT if max_seconds is None else max_seconds
        )
        if (
            isinstance(budget, bool)
            or not isinstance(budget, (int, float))
            or not math.isfinite(float(budget))
            or float(budget) <= 0
        ):
            raise WebdavError(
                "WEBDAV_TIMEOUT_INVALID", "WebDAV 检查预算不合法"
            )
        budget = float(budget)
        if timeout is not None:
            budget = min(budget, max(0.001, float(timeout)))
        deadline = time.monotonic() + budget

        def remaining() -> float:
            return deadline - time.monotonic()

        if remaining() <= 0:
            report = relations.DiscoveryReport(
                complete=False, reasons=("DISCOVERY_TIME_LIMIT",)
            )
            listing = CollectionListing(
                versions=(),
                complete=False,
                raw_valid_count=0,
                truncated=True,
            )
            return ContinuityDiscovery(
                listing=listing,
                report=report,
                descriptors_allowed=bool(allow_descriptors),
                complete=False,
                reasons=("DISCOVERY_TIME_LIMIT",),
            )
        try:
            raw = self._fetch_collection_xml(
                cancel=cancel, timeout=max(0.001, remaining())
            )
        except WebdavError as exc:
            if exc.code == "WEBDAV_TIMEOUT":
                report = relations.DiscoveryReport(
                    complete=False, reasons=("DISCOVERY_TIME_LIMIT",)
                )
                listing = CollectionListing(
                    versions=(),
                    complete=False,
                    raw_valid_count=0,
                    truncated=True,
                )
                return ContinuityDiscovery(
                    listing=listing,
                    report=report,
                    descriptors_allowed=bool(allow_descriptors),
                    complete=False,
                    reasons=("DISCOVERY_TIME_LIMIT",),
                )
            raise
        entries, markers = _parse_collection_entries_strict(
            raw, self._collection_path_quoted
        )
        raw_count = len(entries)
        truncated = raw_count > MAX_LIST_VERSIONS
        descriptors = tuple(markers.get("descriptors", ()))
        descriptor_count = int(
            markers.get("descriptor_count", len(descriptors))
        )
        listing = CollectionListing(
            versions=tuple(entries[:MAX_LIST_VERSIONS]),
            complete=not truncated and descriptor_count <= MAX_DESCRIPTORS,
            raw_valid_count=raw_count,
            truncated=truncated,
            partial_count=int(markers.get("partial_count", 0)),
            unknown_count=int(markers.get("unknown_count", 0)),
            descriptors=descriptors,
            descriptor_count=descriptor_count,
        )
        reasons: list[str] = []
        if truncated or raw_count > MAX_LIST_VERSIONS:
            reasons.append("PACKAGE_COUNT_LIMIT")
        if descriptor_count > MAX_DESCRIPTORS:
            reasons.append("DESCRIPTOR_COUNT_LIMIT")
        if listing.partial_count or listing.unknown_count:
            reasons.append("UNKNOWN_OBJECTS")
        if reasons:
            report = relations.DiscoveryReport(
                complete=False,
                reasons=tuple(reasons),
                total_bytes=0,
            )
            return ContinuityDiscovery(
                listing=listing,
                report=report,
                descriptors_allowed=bool(allow_descriptors),
                complete=False,
                reasons=tuple(reasons),
            )
        if not allow_descriptors:
            reason = "DESCRIPTOR_ACCESS_NOT_APPROVED"
            report = relations.DiscoveryReport(
                complete=False,
                reasons=(reason,),
                total_bytes=0,
            )
            return ContinuityDiscovery(
                listing=listing,
                report=report,
                descriptors_allowed=False,
                complete=False,
                reasons=(reason,),
            )
        declared_total = sum(max(0, int(item.size)) for item in descriptors)
        if declared_total > MAX_DESCRIPTOR_TOTAL_BYTES:
            reason = "DESCRIPTOR_TOTAL_BYTES_LIMIT"
            report = relations.DiscoveryReport(
                complete=False,
                reasons=(reason,),
                total_bytes=declared_total,
            )
            return ContinuityDiscovery(
                listing=listing,
                report=report,
                descriptors_allowed=True,
                complete=False,
                reasons=(reason,),
            )
        raws: dict[str, bytes] = {}
        total_bytes = 0
        failures: list[dict[str, str]] = []
        failure_reasons: list[str] = []
        for item in descriptors:
            left = remaining()
            if left <= 0:
                failure_reasons.append("DISCOVERY_TIME_LIMIT")
                failures.append(
                    {"filename": item.name, "reason": "DISCOVERY_TIME_LIMIT"}
                )
                break
            remaining_total = MAX_DESCRIPTOR_TOTAL_BYTES - total_bytes
            if remaining_total <= 0:
                failure_reasons.append("DESCRIPTOR_TOTAL_BYTES_LIMIT")
                failures.append(
                    {
                        "filename": item.name,
                        "reason": "DESCRIPTOR_TOTAL_BYTES_LIMIT",
                    }
                )
                break
            max_fetch = min(MAX_DESCRIPTOR_BYTES, remaining_total)
            try:
                data = self._fetch_descriptor(
                    item.name,
                    cancel=cancel,
                    timeout=max(0.001, left),
                    max_bytes=max_fetch,
                )
            except WebdavError as exc:
                if exc.code == "WEBDAV_TIMEOUT":
                    reason = "DISCOVERY_TIME_LIMIT"
                elif exc.code == "WEBDAV_DESCRIPTOR_TOO_LARGE":
                    reason = "DESCRIPTOR_TOO_LARGE"
                elif exc.code == "WEBDAV_DESCRIPTOR_TOTAL_BYTES_LIMIT":
                    reason = "DESCRIPTOR_TOTAL_BYTES_LIMIT"
                else:
                    reason = str(exc.code or "DESCRIPTOR_READ_FAILED")
                failure_reasons.append(reason)
                failures.append({"filename": item.name, "reason": reason})
                # One ambiguous/failed read stops the scan; never consume the
                # remaining catalogue/budget after a failure.
                break
            if len(data) > MAX_DESCRIPTOR_BYTES:
                failure_reasons.append("DESCRIPTOR_TOO_LARGE")
                failures.append(
                    {"filename": item.name, "reason": "DESCRIPTOR_TOO_LARGE"}
                )
                break
            if total_bytes + len(data) > MAX_DESCRIPTOR_TOTAL_BYTES:
                failure_reasons.append("DESCRIPTOR_TOTAL_BYTES_LIMIT")
                failures.append(
                    {
                        "filename": item.name,
                        "reason": "DESCRIPTOR_TOTAL_BYTES_LIMIT",
                    }
                )
                break
            total_bytes += len(data)
            if item.size > 0 and item.size != len(data):
                failure_reasons.append("DESCRIPTOR_DECLARED_SIZE_MISMATCH")
                failures.append(
                    {
                        "filename": item.name,
                        "reason": "DESCRIPTOR_DECLARED_SIZE_MISMATCH",
                    }
                )
                break
            raws[item.name] = data
        if failures:
            unique_reasons = tuple(dict.fromkeys(failure_reasons))
            report = relations.DiscoveryReport(
                candidates=(),
                rejected=tuple(failures),
                complete=False,
                reasons=unique_reasons,
                total_bytes=total_bytes,
            )
            return ContinuityDiscovery(
                listing=listing,
                report=report,
                descriptors_allowed=True,
                complete=False,
                reasons=unique_reasons,
            )
        elapsed = min(
            budget, max(0.0, budget - max(0.0, remaining()))
        )
        visible_names = [item.name for item in listing.versions]
        report = relations.discover_descriptors(
            raws,
            visible_package_names=visible_names,
            elapsed_seconds=elapsed,
            max_seconds=budget,
        )
        missing_descriptors = [
            name
            for name in visible_names
            if (name + DESCRIPTOR_SUFFIX) not in raws
        ]
        if (
            not report.complete
            or report.rejected
            or missing_descriptors
        ):
            reasons = list(report.reasons)
            if missing_descriptors:
                reasons.append("PACKAGE_DESCRIPTOR_MISSING")
            if not reasons:
                reasons.append("DESCRIPTOR_REJECTED")
            unique_reasons = tuple(dict.fromkeys(reasons))
            if missing_descriptors:
                report = relations.DiscoveryReport(
                    candidates=report.candidates,
                    rejected=report.rejected,
                    complete=False,
                    reasons=unique_reasons,
                    total_bytes=report.total_bytes,
                )
            return ContinuityDiscovery(
                listing=listing,
                report=report,
                descriptors_allowed=True,
                complete=False,
                reasons=unique_reasons,
            )
        return ContinuityDiscovery(
            listing=listing,
            report=report,
            descriptors_allowed=True,
            complete=True,
            reasons=(),
        )

    def list_versions(self, *, cancel: threading.Event | None = None) -> list[WebdavVersion]:
        """Historical lenient display listing (download/LC compatibility)."""
        raw = self._fetch_collection_xml(cancel=cancel)
        entries, _markers = _parse_collection_entries(
            raw, self._collection_path_quoted
        )
        if len(entries) > MAX_LIST_VERSIONS:
            marker = _TruncatedVersions(entries[:MAX_LIST_VERSIONS])
            marker.raw_count = len(entries)
            return marker
        return list(entries)

    def _propfind_status(
        self, body: bytes, *, depth: str, deadline: float
    ) -> int:
        connection, _path, guard = self._open("PROPFIND", None, deadline=deadline)
        response = None
        try:
            connection.putheader("Depth", depth)
            connection.putheader("Content-Type", "application/xml; charset=utf-8")
            connection.putheader("Content-Length", str(len(body)))
            connection.endheaders(body)
            response = connection.getresponse()
            guard.attach_response(response)
            self._reject_redirect(response.status)
            try:
                _read_body_bounded(response, MAX_SMALL_RESPONSE_BYTES)
            except WebdavError:
                pass
            return response.status
        except WebdavError:
            raise
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise self._map_transport_error(exc, guard) from exc
        finally:
            self._finish(connection, response, guard)

    def _simple_status(
        self, method: str, name: str | None, *, deadline: float
    ) -> int:
        connection, _path, guard = self._open(method, name, deadline=deadline)
        response = None
        try:
            connection.putheader("Content-Length", "0")
            connection.endheaders()
            response = connection.getresponse()
            guard.attach_response(response)
            self._reject_redirect(response.status)
            try:
                _read_body_bounded(response, MAX_SMALL_RESPONSE_BYTES)
            except WebdavError:
                pass
            return response.status
        except WebdavError:
            raise
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise self._map_transport_error(exc, guard) from exc
        finally:
            self._finish(connection, response, guard)

    def head_size(self, name: str, *, deadline: float) -> int | None:
        connection, _path, guard = self._open("HEAD", name, deadline=deadline)
        response = None
        try:
            connection.endheaders()
            response = connection.getresponse()
            guard.attach_response(response)
            self._reject_redirect(response.status)
            if self._auth_error(response.status):
                raise WebdavError(
                    "WEBDAV_AUTH_FAILED", "WebDAV 用户名或密码不正确，或没有访问权限"
                )
            if response.status != 200:
                return None
            length = response.getheader("Content-Length")
            try:
                return int(length) if length is not None else None
            except ValueError:
                return None
        except WebdavError:
            raise
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise self._map_transport_error(exc, guard) from exc
        finally:
            self._finish(connection, response, guard)

    # -- upload ----------------------------------------------------------
    @staticmethod
    def _peek_local_header(package: Path) -> backup_format.BackupHeader:
        """Parse one full Format 1 header without trusting an extension."""
        try:
            size = package.stat().st_size
            with package.open("rb") as handle:
                raw = handle.read(backup_format.HEADER_LEN)
        except OSError as exc:
            raise WebdavError("WEBDAV_LOCAL_PACKAGE_MISSING", "本地备份文件不可读取") from exc
        try:
            return backup_format.parse_header(raw, file_size=size)
        except backup_format.BackupFormatError as exc:
            raise WebdavError(
                "WEBDAV_LOCAL_PACKAGE_INVALID", "本地备份文件格式不正确"
            ) from exc

    @classmethod
    def _package_mode(cls, package: Path) -> int:
        """Return the fixed mode for either legal container type.

        A backup series contains full Format 1 packages *and* incremental
        containers, so the format pre-check must accept both.  Each is parsed
        by its own strict reader (magic, version, length, header digest); an
        unknown or malformed file is still refused with the same code.  The
        return value is the format mode (plaintext or password) so the caller
        can apply the same upload rules to both kinds.
        """
        try:
            with package.open("rb") as handle:
                head = handle.read(8)
        except OSError as exc:
            raise WebdavError(
                "WEBDAV_LOCAL_PACKAGE_MISSING", "本地备份文件不可读取"
            ) from exc
        if head == backup_incremental._MAGIC:  # noqa: SLF001 - fixed container magic
            try:
                info = backup_incremental.inspect_incremental(package)
            except Exception as exc:  # noqa: BLE001 - container boundary
                raise WebdavError(
                    "WEBDAV_LOCAL_PACKAGE_INVALID", "本地备份文件格式不正确"
                ) from exc
            if not isinstance(info, dict) or not isinstance(
                info.get("mode"), int
            ):
                raise WebdavError(
                    "WEBDAV_LOCAL_PACKAGE_INVALID", "本地备份文件格式不正确"
                )
            return int(info["mode"])
        header = cls._peek_local_header(package)
        return int(header.mode)

    def upload(
        self,
        package_path: str | Path,
        snapshot_id: str,
        *,
        created_at: datetime | str | None = None,
        progress=None,
        cancel: threading.Event | None = None,
    ) -> UploadResult:
        package = Path(package_path)
        if not package.is_file():
            raise WebdavError("WEBDAV_LOCAL_PACKAGE_MISSING", "本地备份文件不存在")
        size = package.stat().st_size
        if size <= 0 or size > self.max_package_bytes:
            raise WebdavError("WEBDAV_SIZE_LIMIT", "备份文件大小超出 WebDAV 上传上限")
        mode = self._package_mode(package)
        if mode not in (
            backup_format.MODE_PASSWORD,
            backup_format.MODE_PLAINTEXT,
        ):
            # Only the two fixed Format 1 modes are uploadable; the host has
            # already required either a password or an explicit plaintext
            # acknowledgement before this transport is reached.
            raise WebdavError(
                "WEBDAV_LOCAL_PACKAGE_INVALID", "本地备份文件格式不正确"
            )

        # The remote name is bound to the snapshot's own creation time, so a
        # repeated/unknown earlier request targets the same immutable version.
        final_name = remote_name_for(snapshot_id, now=_coerce_utc(created_at))
        partial_name = f"{PARTIAL_PREFIX}{snapshot_id}.kgmbackup.partial"
        self.ensure_collection()
        _check_cancel(cancel)
        local_sha = backup_format.sha256_file(package)
        # Preflight the final name read-only before creating any temporary
        # object: an identical existing package is verified byte-for-byte with
        # no redundant PUT/MOVE; a differing one stops before any write.
        probe_state, probe_proof = self._probe_final(
            final_name, cancel=cancel
        )
        if probe_state == "present":
            remote_size, remote_sha = probe_proof
            if remote_size == size and remote_sha == local_sha:
                return UploadResult(
                    name=final_name,
                    size=size,
                    already_published=True,
                    verified=True,
                    proof_kind="sha256",
                    remote_sha256=remote_sha,
                    remote_size=remote_size,
                    proof_name=final_name,
                )
            raise WebdavError(
                "WEBDAV_VERSION_COLLISION",
                "远端已存在同名备份且内容不一致，已保留原版本，未覆盖",
            )
        _check_cancel(cancel)
        try:
            self._put_file(
                partial_name,
                package,
                size,
                progress=progress,
                cancel=cancel,
            )
        except WebdavError:
            # A lost/failed PUT may have left an object of unknown ownership:
            # never delete it here; only a positively confirmed non-write is
            # handled by the server conflict response above.
            raise
        _check_cancel(cancel)
        moved = False
        move_error: WebdavError | None = None
        try:
            moved = self._move_immutable(partial_name, final_name)
        except WebdavCancelled:
            # Cancellation never deletes a temporary object whose current
            # ownership can no longer be proven.
            raise
        except WebdavError as exc:
            move_error = exc
        if move_error is not None:
            # MOVE answer is unknown (reply lost after possible commit).  Never
            # retry/overwrite/delete; stream-read the final name and accept only
            # an exact byte/SHA match, otherwise preserve the original failure.
            try:
                state_now, proof_now = self._probe_final(
                    final_name, cancel=cancel
                )
            except WebdavError:
                raise move_error
            if state_now == "present":
                remote_size, remote_sha = proof_now
                if remote_size == size and remote_sha == local_sha:
                    return UploadResult(
                        name=final_name,
                        size=size,
                        already_published=False,
                        verified=True,
                        proof_kind="sha256",
                        remote_sha256=remote_sha,
                        remote_size=remote_size,
                        proof_name=final_name,
                    )
                raise WebdavError(
                    "WEBDAV_VERSION_COLLISION",
                    "远端最终对象与本次冻结包不一致，已保留原对象，未覆盖",
                )
            raise move_error
        if not moved:
            # The final name already exists (a repeated/unknown earlier request
            # or another device with the same snapshot id).  Never replace it
            # and never delete the temporary name (another writer may have
            # replaced it after our PUT response).  Confirm only the final
            # bytes by streaming GET.
            try:
                state_now, remote_proof = self._probe_final(
                    final_name, cancel=cancel
                )
            except WebdavError as exc:
                raise WebdavError(
                    "WEBDAV_VERSION_UNVERIFIED",
                    "远端已存在同名备份，未能核对内容；请刷新版本列表确认，未覆盖原文件",
                ) from exc
            if state_now == "present":
                remote_size, remote_sha = remote_proof
                if remote_sha == local_sha and remote_size == size:
                    return UploadResult(
                        name=final_name,
                        size=size,
                        already_published=True,
                        verified=True,
                        proof_kind="sha256",
                        remote_sha256=remote_sha,
                        remote_size=remote_size,
                        proof_name=final_name,
                    )
                raise WebdavError(
                    "WEBDAV_VERSION_COLLISION",
                    "远端已存在同名备份且内容不一致，已保留原版本，未覆盖",
                )
            raise WebdavError(
                "WEBDAV_VERSION_UNVERIFIED",
                "远端已存在同名备份，未能核对内容；请刷新版本列表确认，未覆盖原文件",
            )
        # MOVE succeeded: always stream-read the final object and compare its
        # actual SHA-256.  HEAD/size-only is never success proof, and a server
        # without HEAD length still verifies through bounded GET.
        remote_proof = self._remote_content_proof(final_name, cancel=cancel)
        if remote_proof is None:
            return UploadResult(
                name=final_name,
                size=size,
                already_published=False,
                verified=False,
                proof_kind="none",
                remote_sha256=None,
                remote_size=None,
                proof_name=final_name,
            )
        remote_size, remote_sha = remote_proof
        if remote_size != size or remote_sha != local_sha:
            # Never delete or overwrite the published final name here; report
            # the verification mismatch honestly for reconciliation.
            raise WebdavError(
                "WEBDAV_VERIFY_FAILED",
                "上传已提交，但回读最终备份摘要不一致；请刷新版本列表，未覆盖原文件",
            )
        return UploadResult(
            name=final_name,
            size=size,
            already_published=False,
            verified=True,
            proof_kind="sha256",
            remote_sha256=remote_sha,
            remote_size=remote_size,
            proof_name=final_name,
        )

    def _put_descriptor(
        self,
        name: str,
        raw: bytes,
        *,
        cancel: threading.Event | None = None,
    ) -> bool:
        _check_cancel(cancel)
        connection, _path, guard = self._open("PUT", name)
        response = None
        try:
            connection.putheader("If-None-Match", "*")
            connection.putheader(
                "Content-Type", "application/json; charset=utf-8"
            )
            connection.putheader("Content-Length", str(len(raw)))
            connection.endheaders()
            connection.send(raw)
            response = connection.getresponse()
            guard.attach_response(response)
            self._reject_redirect(response.status)
            if self._auth_error(response.status):
                raise WebdavError(
                    "WEBDAV_AUTH_FAILED",
                    "WebDAV 用户名或密码不正确，或没有访问权限",
                )
            try:
                _read_body_bounded(
                    response, MAX_SMALL_RESPONSE_BYTES, cancel=cancel
                )
            except WebdavError:
                pass
            if response.status == 412:
                return False
            if response.status not in (200, 201, 204):
                raise WebdavError(
                    "WEBDAV_DESCRIPTOR_UPLOAD_FAILED",
                    f"WebDAV 接续说明创建失败（服务器返回 {response.status}）",
                )
            return True
        except WebdavError:
            raise
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise self._map_transport_error(exc, guard) from exc
        finally:
            self._finish(connection, response, guard)

    def publish_descriptor(
        self,
        package_name: str,
        descriptor: bytes | str,
        *,
        cancel: threading.Event | None = None,
    ) -> DescriptorPublishResult:
        name = descriptor_name_for(package_name)
        if isinstance(descriptor, str):
            raw = descriptor.encode("utf-8")
        elif isinstance(descriptor, (bytes, bytearray)):
            raw = bytes(descriptor)
        else:
            raise ContinuityDescriptorError(
                "WEBDAV_DESCRIPTOR_INVALID", "接续说明类型不合法"
            )
        if len(raw) > MAX_DESCRIPTOR_BYTES:
            raise ContinuityDescriptorError(
                "WEBDAV_DESCRIPTOR_INVALID", "接续说明超过大小上限"
            )
        try:
            relations.parse_descriptor(raw, expected_package_name=package_name)
        except relations.ContinuityRelationError as exc:
            raise ContinuityDescriptorError(
                "WEBDAV_DESCRIPTOR_INVALID", "接续说明格式不合法"
            ) from exc
        digest = hashlib.sha256(raw).hexdigest()
        _check_cancel(cancel)
        created = False
        put_error: WebdavError | None = None
        try:
            created = self._put_descriptor(name, raw, cancel=cancel)
        except WebdavError as exc:
            if exc.code in (
                "WEBDAV_AUTH_FAILED",
                "WEBDAV_REDIRECT_REJECTED",
                "WEBDAV_CANCELLED",
                "WEBDAV_DESCRIPTOR_UPLOAD_FAILED",
            ):
                raise
            put_error = exc
        if put_error is not None:
            # Lost/ambiguous PUT answer: verify the exact final bytes per ADR;
            # never blindly retry PUT or overwrite another object.
            try:
                actual = self._fetch_descriptor(
                    name, cancel=None, timeout=self.io_timeout
                )
            except WebdavError:
                raise put_error
            if actual == raw:
                return DescriptorPublishResult(
                    name=name,
                    size=len(raw),
                    sha256=digest,
                    already_published=False,
                    verified=True,
                )
            raise WebdavError(
                "WEBDAV_DESCRIPTOR_COLLISION",
                "接续说明已存在且内容不一致，已保留原对象，未覆盖",
            )
        if not created:
            actual = self._fetch_descriptor(
                name, cancel=cancel, timeout=self.io_timeout
            )
            if actual == raw:
                return DescriptorPublishResult(
                    name=name,
                    size=len(raw),
                    sha256=digest,
                    already_published=True,
                    verified=True,
                )
            raise WebdavError(
                "WEBDAV_DESCRIPTOR_COLLISION",
                "接续说明已存在且内容不一致，已保留原对象，未覆盖",
            )
        actual = self._fetch_descriptor(
            name, cancel=cancel, timeout=self.io_timeout
        )
        if actual != raw:
            raise WebdavError(
                "WEBDAV_DESCRIPTOR_VERIFY_FAILED",
                "接续说明创建后逐字节回读不一致，已保留原对象",
            )
        return DescriptorPublishResult(
            name=name,
            size=len(raw),
            sha256=digest,
            already_published=False,
            verified=True,
        )

    def publish_with_descriptor(
        self,
        package_path: str | Path,
        snapshot_id: str,
        *,
        created_at: datetime | str | None = None,
        descriptor: bytes | str | None = None,
        known_package_names: list[str] | tuple[str, ...] | None = None,
        progress=None,
        cancel: threading.Event | None = None,
    ) -> SnapshotPublishResult:
        package = self.upload(
            package_path,
            snapshot_id,
            created_at=created_at,
            progress=progress,
            cancel=cancel,
        )
        descriptor_result: DescriptorPublishResult | None = None
        descriptor_error: WebdavError | None = None
        if descriptor is not None:
            try:
                descriptor_result = self.publish_descriptor(
                    package.name, descriptor, cancel=cancel
                )
            except WebdavError as exc:
                descriptor_error = exc
        listing: CollectionListing | None = None
        package_names: tuple[str, ...] = ()
        third_point = False
        complete = False
        try:
            listing = self.inspect_collection(cancel=cancel)
            package_names = tuple(
                item.name for item in listing.versions
            )
            known = set(known_package_names or ())
            extra = [
                name
                for name in package_names
                if name != package.name and name not in known
            ]
            third_point = bool(extra)
            complete = bool(listing.complete)
        except WebdavError:
            listing = None
        return SnapshotPublishResult(
            package=package,
            descriptor=descriptor_result,
            descriptor_error=descriptor_error,
            listing=listing,
            package_names=package_names,
            third_point_detected=third_point,
            complete=complete,
        )

    def _probe_final(
        self, name: str, *, cancel: threading.Event | None = None
    ) -> tuple[str, tuple[int, str] | None]:
        """Stream one final package: absent on 404, exact size/SHA on 200."""
        _check_cancel(cancel)
        connection, _path, guard = self._open("GET", name)
        response = None
        hasher = hashlib.sha256()
        total = 0
        try:
            connection.endheaders()
            response = connection.getresponse()
            guard.attach_response(response)
            self._reject_redirect(response.status)
            if self._auth_error(response.status):
                raise WebdavError(
                    "WEBDAV_AUTH_FAILED",
                    "WebDAV 用户名或密码不正确，或没有访问权限",
                )
            if response.status == 404:
                return ("absent", None)
            if response.status != 200:
                raise WebdavError(
                    "WEBDAV_VERSION_UNVERIFIED",
                    f"无法读取远端最终备份（服务器返回 {response.status}）",
                )
            declared = response.getheader("Content-Length")
            declared_size: int | None
            try:
                declared_size = int(declared) if declared is not None else None
            except ValueError:
                declared_size = None
            if declared_size is not None and declared_size > self.max_package_bytes:
                raise WebdavError(
                    "WEBDAV_SIZE_LIMIT", "远端备份超过大小上限"
                )
            while True:
                _check_cancel(cancel)
                if guard.remaining() <= 0:
                    raise WebdavError(
                        "WEBDAV_TIMEOUT", "WebDAV 回读备份超时"
                    )
                chunk = response.read(self.chunk_bytes)
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_package_bytes:
                    raise WebdavError(
                        "WEBDAV_SIZE_LIMIT", "远端备份超过大小上限"
                    )
                hasher.update(chunk)
            if declared_size is not None and total != declared_size:
                raise WebdavError(
                    "WEBDAV_TRANSFER_INCOMPLETE", "远端备份回读不完整"
                )
        except WebdavError:
            raise
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise self._map_transport_error(exc, guard) from exc
        finally:
            self._finish(connection, response, guard)
        return ("present", (total, hasher.hexdigest()))

    def _remote_size(
        self, name: str, *, cancel: threading.Event | None = None
    ) -> int | None:
        _check_cancel(cancel)
        try:
            size = self.head_size(name, deadline=self.io_timeout)
        except WebdavCancelled:
            raise
        except WebdavError:
            size = None
        if size is not None:
            return size
        _check_cancel(cancel)
        # Some WebDAV servers do not answer HEAD; ask for the single entry.
        body = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<d:propfind xmlns:d="DAV:"><d:prop><d:getcontentlength/>'
            b"</d:prop></d:propfind>"
        )
        connection, _path, guard = self._open("PROPFIND", name)
        response = None
        try:
            connection.putheader("Depth", "0")
            connection.putheader("Content-Type", "application/xml; charset=utf-8")
            connection.putheader("Content-Length", str(len(body)))
            connection.endheaders(body)
            response = connection.getresponse()
            guard.attach_response(response)
            self._reject_redirect(response.status)
            if response.status not in (200, 207):
                return None
            raw = _read_body_bounded(response, MAX_SMALL_RESPONSE_BYTES)
        except WebdavCancelled:
            raise
        except Exception:  # noqa: BLE001 - size confirmation is best effort
            return None
        finally:
            self._finish(connection, response, guard)
        entries = _parse_version_entries(raw, self._collection_path_quoted)
        for entry in entries:
            if entry.name == name:
                return entry.size
        return None

    def _remote_content_proof(
        self, name: str, *, cancel: threading.Event | None = None
    ) -> tuple[int, str] | None:
        """Return actual remote size and SHA-256, or ``None`` if unverified.

        This is intentionally only called by the same-name repeat branch that
        already used GET.  Ordinary MOVE success never triggers an extra GET.
        """
        _check_cancel(cancel)
        try:
            connection, _path, guard = self._open("GET", name)
        except WebdavCancelled:
            raise
        except WebdavError:
            return None
        response = None
        hasher = hashlib.sha256()
        total = 0
        try:
            connection.endheaders()
            response = connection.getresponse()
            guard.attach_response(response)
            self._reject_redirect(response.status)
            if response.status != 200:
                return None
            while True:
                _check_cancel(cancel)
                if guard.remaining() <= 0:
                    return None
                chunk = response.read(self.chunk_bytes)
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_package_bytes:
                    return None
                hasher.update(chunk)
        except WebdavCancelled:
            raise
        except Exception:  # noqa: BLE001 - verification is best effort
            return None
        finally:
            self._finish(connection, response, guard)
        return total, hasher.hexdigest()

    def _remote_sha256(
        self, name: str, *, cancel: threading.Event | None = None
    ) -> str | None:
        """Hash one remote final file; ``None`` means "could not verify"."""
        proof = self._remote_content_proof(name, cancel=cancel)
        return None if proof is None else proof[1]

    def _put_file(
        self,
        name: str,
        package: Path,
        size: int,
        *,
        progress,
        cancel: threading.Event | None,
    ) -> None:
        connection, _path, guard = self._open("PUT", name)
        response = None
        sent = 0
        started = time.monotonic()
        try:
            connection.putheader("If-None-Match", "*")
            connection.putheader("Content-Type", "application/octet-stream")
            connection.putheader("Content-Length", str(size))
            connection.endheaders()
            with package.open("rb") as source:
                while sent < size:
                    _check_cancel(cancel)
                    if guard.remaining() <= 0:
                        raise WebdavError("WEBDAV_TIMEOUT", "WebDAV 上传超时，请稍后重试")
                    chunk = source.read(min(self.chunk_bytes, size - sent))
                    if not chunk:
                        raise WebdavError(
                            "WEBDAV_LOCAL_PACKAGE_CHANGED", "本地备份文件在上传期间被改动"
                        )
                    connection.send(chunk)
                    sent += len(chunk)
                    if progress is not None:
                        progress(
                            {
                                "stage": "upload",
                                "done": sent,
                                "total": size,
                                "message": "上传备份",
                            }
                        )
                    self._pace(started, sent)
                trailing = source.read(1)
            if trailing:
                raise WebdavError(
                    "WEBDAV_LOCAL_PACKAGE_CHANGED", "本地备份文件在上传期间被改动"
                )
            response = connection.getresponse()
            guard.attach_response(response)
            self._reject_redirect(response.status)
            if self._auth_error(response.status):
                raise WebdavError(
                    "WEBDAV_AUTH_FAILED", "WebDAV 用户名或密码不正确，或没有访问权限"
                )
            if response.status == 412:
                raise WebdavError(
                    "WEBDAV_PARTIAL_EXISTS",
                    "远端临时对象已存在且归属未明，拒绝覆盖或删除",
                )
            if response.status not in (200, 201, 204):
                raise WebdavError(
                    "WEBDAV_UPLOAD_FAILED",
                    f"WebDAV 上传失败（服务器返回 {response.status}）",
                )
        except WebdavError:
            raise
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise self._map_transport_error(exc, guard) from exc
        finally:
            self._finish(connection, response, guard)

    def _move_immutable(self, partial_name: str, final_name: str) -> bool:
        connection, _path, guard = self._open("MOVE", partial_name)
        response = None
        try:
            connection.putheader("Destination", self._absolute_url(self._remote_path(final_name)))
            connection.putheader("Overwrite", "F")
            connection.putheader("Content-Length", "0")
            connection.endheaders()
            response = connection.getresponse()
            guard.attach_response(response)
            self._reject_redirect(response.status)
            if self._auth_error(response.status):
                raise WebdavError(
                    "WEBDAV_AUTH_FAILED", "WebDAV 用户名或密码不正确，或没有访问权限"
                )
            try:
                _read_body_bounded(response, MAX_SMALL_RESPONSE_BYTES)
            except WebdavError:
                pass
            if response.status in (201, 204):
                return True
            if response.status in (412, 409):
                return False
            raise WebdavError(
                "WEBDAV_UPLOAD_FAILED", f"WebDAV 发布备份失败（服务器返回 {response.status}）"
            )
        except WebdavError:
            raise
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise self._map_transport_error(exc, guard) from exc
        finally:
            self._finish(connection, response, guard)

    def _delete_quietly(self, name: str) -> None:
        try:
            self._simple_status("DELETE", name, deadline=min(self.io_timeout, 15.0))
        except Exception:  # noqa: BLE001 - cleanup never masks the real result
            pass

    # -- download --------------------------------------------------------
    def download(
        self,
        name: str,
        destination: str | Path,
        *,
        fd: int | None = None,
        progress=None,
        cancel: threading.Event | None = None,
    ) -> DownloadResult:
        """Stream one remote final file into a private staging file.

        ``fd`` may be an already-created exclusive restricted file descriptor
        owned by the caller (preferred: the host creates it with the private
        DACL).  Without ``fd`` this call creates the target exclusively and
        never truncates an existing file; a failure only removes a file this
        call itself created.
        """
        if not FINAL_PATTERN.fullmatch(name or ""):
            raise WebdavError("WEBDAV_NAME_INVALID", "所选远端备份名称不合法")
        target = Path(destination)
        created = False
        if fd is None:
            try:
                fd = os.open(
                    target,
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_EXCL
                    | getattr(os, "O_BINARY", 0),
                )
            except FileExistsError as exc:
                raise WebdavError(
                    "WEBDAV_LOCAL_TARGET_EXISTS", "下载暂存目标已存在，拒绝覆盖"
                ) from exc
            except OSError as exc:
                raise WebdavError(
                    "WEBDAV_STAGING_FAILED", "无法创建下载暂存文件"
                ) from exc
            created = True
        connection = None
        guard = None
        response = None
        total = 0
        hasher = hashlib.sha256()
        started = time.monotonic()
        sink = os.fdopen(fd, "wb")
        try:
            connection, _path, guard = self._open("GET", name)
            connection.endheaders()
            response = connection.getresponse()
            guard.attach_response(response)
            self._reject_redirect(response.status)
            if self._auth_error(response.status):
                raise WebdavError(
                    "WEBDAV_AUTH_FAILED", "WebDAV 用户名或密码不正确，或没有访问权限"
                )
            if response.status == 404:
                raise WebdavError("WEBDAV_VERSION_MISSING", "远端备份已不存在，请刷新版本列表")
            if response.status != 200:
                raise WebdavError(
                    "WEBDAV_DOWNLOAD_FAILED", f"WebDAV 下载失败（服务器返回 {response.status}）"
                )
            declared = response.getheader("Content-Length")
            declared_size: int | None
            try:
                declared_size = int(declared) if declared is not None else None
            except ValueError:
                declared_size = None
            if declared_size is not None and declared_size > self.max_package_bytes:
                raise WebdavError("WEBDAV_SIZE_LIMIT", "远端备份超过下载大小上限")
            if declared_size is not None and declared_size < backup_format.HEADER_LEN:
                raise WebdavError("WEBDAV_TRANSFER_INCOMPLETE", "远端备份不完整，已停止下载")
            while True:
                _check_cancel(cancel)
                if guard.remaining() <= 0:
                    raise WebdavError("WEBDAV_TIMEOUT", "WebDAV 下载超时，请稍后重试")
                chunk = response.read(self.chunk_bytes)
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_package_bytes:
                    raise WebdavError("WEBDAV_SIZE_LIMIT", "远端备份超过下载大小上限")
                hasher.update(chunk)
                sink.write(chunk)
                if progress is not None:
                    progress(
                        {
                            "stage": "download",
                            "done": total,
                            "total": declared_size if declared_size else total,
                            "message": "下载备份",
                        }
                    )
                self._pace(started, total)
            sink.flush()
            os.fsync(sink.fileno())
            sink.close()
            sink = None
            if declared_size is not None and total != declared_size:
                raise WebdavError("WEBDAV_TRANSFER_INCOMPLETE", "远端备份下载不完整")
            if total < min(backup_format.HEADER_LEN, 8):
                raise WebdavError("WEBDAV_TRANSFER_INCOMPLETE", "远端备份不完整")
            # A remote version may be a full package or an incremental layer:
            # both are legitimate restore sources, and each is parsed by its
            # own strict reader.  Anything else stays refused.
            mode = self._package_mode(target)
            if mode not in (
                backup_format.MODE_PASSWORD,
                backup_format.MODE_PLAINTEXT,
            ):
                raise WebdavError(
                    "WEBDAV_FORMAT_MISMATCH",
                    "远端备份格式不受支持，已拒绝作为恢复来源",
                )
            return DownloadResult(
                name=name,
                size=total,
                sha256=hasher.hexdigest(),
                encrypted=mode == backup_format.MODE_PASSWORD,
            )
        except WebdavError:
            if sink is not None:
                try:
                    sink.close()
                except Exception:  # noqa: BLE001 - cleanup only
                    pass
            if created:
                self._discard_partial_download(target)
            raise
        except Exception as exc:  # noqa: BLE001 - transport boundary
            if sink is not None:
                try:
                    sink.close()
                except Exception:  # noqa: BLE001 - cleanup only
                    pass
            if created:
                self._discard_partial_download(target)
            raise self._map_transport_error(exc, guard) from exc
        finally:
            if connection is not None and guard is not None:
                self._finish(connection, response, guard)

    @staticmethod
    def _discard_partial_download(target: Path) -> None:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass

    # -- pacing ----------------------------------------------------------
    def _pace(self, started: float, transferred: int) -> None:
        if self.rate_bytes_per_second <= 0 or transferred <= 0:
            return
        expected = transferred / self.rate_bytes_per_second
        elapsed = time.monotonic() - started
        if expected > elapsed:
            time.sleep(min(expected - elapsed, 1.0))
