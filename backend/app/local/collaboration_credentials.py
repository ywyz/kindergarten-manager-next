"""Machine-local DPAPI storage for the remembered collaboration account.

The online teacher bearer is never written to SQLite, a backup package, a log
or the page.  To survive an ordinary close/reopen of the *same* archive on the
*same* Windows user, the bearer is protected with Windows DPAPI (current user,
UI forbidden) and stored in its own store under the injected
``credential_root``::

    <credential_root>/collaboration-credential/<archive-key>.json

The file name is derived from the canonical collaboration origin plus the local
archive's ``database_uuid`` and ``profile_id``, so a stable build and a preview
build (separate deployments) and two different archives never share a file.

The *entire* credential document -- version, origin, profile, archive, teacher,
school, display names and the bearer itself -- is sealed as one DPAPI blob.  The
outer JSON holds only a non-sensitive format marker and that ciphertext; outer
metadata is never trusted or even read as identity.  On load the decrypted
document is strictly checked against this store's origin and the archive
identity *before* the bearer can be returned, so a ciphertext copied from one
service's file into another's (or another archive's) can never be sent to the
wrong service.

- Reading never creates anything.  A missing file is simply "nothing
  remembered"; a corrupt, foreign or mismatched one is removed rather than used.
- Writing creates the store with the same restricted current-user DACL as the
  AI credential store, writes a restricted temp file, flushes it and replaces
  the target atomically.
- ``clear`` removes only this archive/origin file after verifying it is a
  genuine single-link regular file with the restricted DACL.
- A reset deletes the archive identity, so its old file can never match a new
  archive; an explicit disconnect, a rejected bearer and a completed
  start-over clear the file directly.
"""

from __future__ import annotations

import base64
import binascii
import ctypes
import dataclasses
import hashlib
import json
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from app.local import credentials

STORE_DIR_NAME = "collaboration-credential"
# Outer container marker only: everything else (including the source origin and
# the archive/teacher/school ids) lives inside the sealed blob.
OUTER_FORMAT = "kgm-collaboration-credential-v2"
CONFIG_VERSION = 2
DPAPI_DESCRIPTION = "KindergartenManager online collaboration credential"
MAX_CONFIG_BYTES = 64 * 1024
MAX_TOKEN_LENGTH = 4096
MAX_NAME_LENGTH = 200

MOVE_REPLACE_EXISTING = 0x0000000001

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{12}$"
)
# ``local_profile.id`` is a 22-character url-safe opaque id (``token_urlsafe``)
# and ``database_uuid`` is a canonical UUID.
_PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class CollaborationCredentialError(RuntimeError):
    """Controlled credential-store refusal with a stable public code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclasses.dataclass(frozen=True)
class ArchivedIdentity:
    profile_id: str
    database_uuid: str


@dataclasses.dataclass(frozen=True)
class RememberedCredential:
    # Never render the bearer in repr/log/debug output.
    token: str = dataclasses.field(repr=False)
    teacher_id: str
    school_id: str
    teacher_name: str
    school_name: str
    profile_id: str
    database_uuid: str


def _valid_archive_identity(profile_id: object, database_uuid: object) -> bool:
    return (
        isinstance(profile_id, str)
        and _PROFILE_ID_RE.fullmatch(profile_id) is not None
        and isinstance(database_uuid, str)
        and _UUID_RE.fullmatch(database_uuid) is not None
    )


def read_archive_identity(
    db_path: str | Path,
) -> ArchivedIdentity | None:
    """The one archive identity of this database, or ``None`` before setup.

    A purely read-only probe: an absent table/row means "not initialized" and a
    malformed row means "no identity" rather than a launch failure.
    """
    try:
        connection = sqlite3.connect(
            f"{Path(db_path).as_uri()}?mode=ro", uri=True, timeout=5.0
        )
    except (sqlite3.Error, ValueError, OSError):
        return None
    try:
        row = connection.execute(
            "SELECT profile_id, database_uuid FROM local_ai_state LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        connection.close()
    if row is None:
        return None
    profile_id = str(row[0] or "")
    database_uuid = str(row[1] or "")
    if not _valid_archive_identity(profile_id, database_uuid):
        return None
    return ArchivedIdentity(profile_id=profile_id, database_uuid=database_uuid)


def _validate_uuid_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not _UUID_RE.fullmatch(value):
        raise CollaborationCredentialError(
            "COLLABORATION_CREDENTIAL_INVALID", f"{label}格式不正确"
        )
    return value.lower()


def _validate_name(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_NAME_LENGTH:
        raise CollaborationCredentialError(
            "COLLABORATION_CREDENTIAL_INVALID", f"{label}不完整"
        )
    if any(ord(char) < 32 for char in value):
        raise CollaborationCredentialError(
            "COLLABORATION_CREDENTIAL_INVALID", f"{label}包含控制字符"
        )
    return value


def _validate_origin(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise CollaborationCredentialError(
            "COLLABORATION_CREDENTIAL_INVALID", "协作服务来源不合法"
        )
    if value != value.strip() or any(
        char.isspace() or ord(char) < 33 for char in value
    ):
        raise CollaborationCredentialError(
            "COLLABORATION_CREDENTIAL_INVALID", "协作服务来源不合法"
        )
    return value


class CollaborationCredentialStore:
    """One DPAPI-protected credential under the injected credential root."""

    def __init__(
        self,
        credential_root: str | Path,
        origin: str,
        identity_provider: Callable[[], ArchivedIdentity | None] | None = None,
    ):
        root = Path(credential_root)
        if not root.is_absolute():
            raise CollaborationCredentialError(
                "COLLABORATION_CREDENTIAL_INVALID", "协作凭据根必须是绝对路径"
            )
        self.credential_root = root
        self.origin = _validate_origin(origin)
        self.store_dir = root / STORE_DIR_NAME
        self._identity_provider = identity_provider

    # -- identity / paths -------------------------------------------------
    def identity(self) -> ArchivedIdentity | None:
        if self._identity_provider is None:
            return None
        try:
            return self._identity_provider()
        except Exception:  # noqa: BLE001 - identity probe never raises
            return None

    def _path(self, identity: ArchivedIdentity) -> Path:
        key = "|".join(
            (self.origin, identity.database_uuid, identity.profile_id)
        )
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.store_dir / f"{digest[:40]}.json"

    # -- reading ----------------------------------------------------------
    def load(self) -> RememberedCredential | None:
        """The remembered credential for this exact archive/origin, or None.

        Never raises for a missing/corrupt/foreign file; a file whose content
        does not match this archive and origin is removed so a stale bearer
        cannot linger and be retried later.
        """
        identity = self.identity()
        if identity is None:
            return None
        try:
            return self._load_for(identity)
        except CollaborationCredentialError as exc:
            if exc.code != "COLLABORATION_CREDENTIAL_ABSENT":
                self._clear_quietly(identity)
            return None
        except Exception:  # noqa: BLE001 - status must stay a value
            self._clear_quietly(identity)
            return None

    def _load_for(self, identity: ArchivedIdentity) -> RememberedCredential:
        path = self._path(identity)
        if credentials._raw_attributes(path) is None:  # noqa: SLF001
            raise CollaborationCredentialError(
                "COLLABORATION_CREDENTIAL_ABSENT", "本机没有记住的在线协作账号"
            )
        owner_sid = credentials._validate_raw_aliases(path)  # noqa: SLF001
        try:
            root_handle = credentials._open_managed_dir(  # noqa: SLF001
                self.credential_root, owner_sid
            )
            try:
                dir_handle = credentials._open_managed_dir(  # noqa: SLF001
                    self.store_dir, owner_sid
                )
            finally:
                credentials._kernel32.CloseHandle(root_handle)  # noqa: SLF001
        except Exception as exc:  # noqa: BLE001 - unsafe dir is a refusal
            raise CollaborationCredentialError(
                "COLLABORATION_CREDENTIAL_UNAVAILABLE", "本机协作凭据目录不可用"
            ) from exc
        try:
            handle = credentials._open_verified_file(  # noqa: SLF001
                path, owner_sid, "协作凭据"
            )
            try:
                raw = credentials._read_file_bounded(  # noqa: SLF001
                    handle, "协作凭据"
                )
            finally:
                credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
        finally:
            credentials._kernel32.CloseHandle(dir_handle)  # noqa: SLF001
        if len(raw) > MAX_CONFIG_BYTES:
            raise CollaborationCredentialError(
                "COLLABORATION_CREDENTIAL_UNAVAILABLE", "本机协作凭据超出上限"
            )
        try:
            outer = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CollaborationCredentialError(
                "COLLABORATION_CREDENTIAL_UNAVAILABLE", "本机协作凭据格式不正确"
            ) from exc
        # The outer object is a container, not a source of truth: everything
        # security-relevant is inside the sealed document below.
        if (
            not isinstance(outer, dict)
            or set(outer) != {"format", "sealed"}
            or outer.get("format") != OUTER_FORMAT
            or not isinstance(outer.get("sealed"), str)
        ):
            raise CollaborationCredentialError(
                "COLLABORATION_CREDENTIAL_UNAVAILABLE", "本机协作凭据格式不正确"
            )
        data = self._unseal_document(outer["sealed"])
        # Identity is decided only by the decrypted document, never by the
        # container, the file name or the request that produced the file.
        if data.get("version") != CONFIG_VERSION:
            raise CollaborationCredentialError(
                "COLLABORATION_CREDENTIAL_UNAVAILABLE", "本机协作凭据版本不支持"
            )
        if (
            data.get("origin") != self.origin
            or data.get("profile_id") != identity.profile_id
            or data.get("database_uuid") != identity.database_uuid
        ):
            raise CollaborationCredentialError(
                "COLLABORATION_CREDENTIAL_FOREIGN", "本机协作凭据不属于当前来源或档案"
            )
        token = data.get("token")
        if (
            not isinstance(token, str)
            or not token
            or len(token) > MAX_TOKEN_LENGTH
        ):
            raise CollaborationCredentialError(
                "COLLABORATION_CREDENTIAL_UNAVAILABLE", "本机协作凭据不完整"
            )
        return RememberedCredential(
            token=token,
            teacher_id=_validate_uuid_text(data.get("teacher_id"), "在线教师"),
            school_id=_validate_uuid_text(data.get("school_id"), "在线园所"),
            teacher_name=_validate_name(data.get("teacher_name"), "在线教师名称"),
            school_name=_validate_name(data.get("school_name"), "在线园所名称"),
            profile_id=identity.profile_id,
            database_uuid=identity.database_uuid,
        )

    def _unseal_document(self, encoded: str) -> dict:
        try:
            blob = base64.b64decode(encoded.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError) as exc:
            raise CollaborationCredentialError(
                "COLLABORATION_CREDENTIAL_UNAVAILABLE", "本机协作凭据不完整"
            ) from exc
        try:
            plain = credentials._dpapi_unprotect(blob)  # noqa: SLF001
        except Exception as exc:  # noqa: BLE001 - DPAPI refusal crosses machines
            raise CollaborationCredentialError(
                "COLLABORATION_CREDENTIAL_UNAVAILABLE",
                "本机保存的协作凭据不可解密，请重新连接",
            ) from exc
        try:
            document = json.loads(plain.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CollaborationCredentialError(
                "COLLABORATION_CREDENTIAL_UNAVAILABLE", "本机协作凭据格式不正确"
            ) from exc
        if not isinstance(document, dict):
            raise CollaborationCredentialError(
                "COLLABORATION_CREDENTIAL_UNAVAILABLE", "本机协作凭据格式不正确"
            )
        return document

    # -- writing ----------------------------------------------------------
    def save(
        self,
        *,
        token: str,
        teacher_id: str,
        school_id: str,
        teacher_name: str,
        school_name: str,
    ) -> bool:
        """Protect and store the bearer for this exact archive/origin.

        Returns ``False`` when this process has no archive identity yet or the
        write cannot be verified.  Every failure is a value, never an exception,
        because remembering is an aid and must never break a connection that
        already succeeded.
        """
        identity = self.identity()
        if identity is None:
            return False
        try:
            if not isinstance(token, str) or not token:
                return False
            if len(token) > MAX_TOKEN_LENGTH:
                return False
            teacher = _validate_uuid_text(teacher_id, "在线教师")
            school = _validate_uuid_text(school_id, "在线园所")
            teacher_label = _validate_name(teacher_name, "在线教师名称")
            school_label = _validate_name(school_name, "在线园所名称")
            # One DPAPI blob covers the whole document, so swapping the sealed
            # value between two files cannot make one service's bearer pass as
            # another's: the decrypted origin/archive/identity travel with it.
            document = json.dumps(
                {
                    "version": CONFIG_VERSION,
                    "origin": self.origin,
                    "profile_id": identity.profile_id,
                    "database_uuid": identity.database_uuid,
                    "teacher_id": teacher,
                    "school_id": school,
                    "teacher_name": teacher_label,
                    "school_name": school_label,
                    "token": token,
                    "saved_at": datetime.now(timezone.utc)
                    .replace(tzinfo=None)
                    .isoformat(sep=" "),
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            protected = credentials._dpapi_protect(  # noqa: SLF001
                document, DPAPI_DESCRIPTION
            )
            payload = json.dumps(
                {
                    "format": OUTER_FORMAT,
                    "sealed": base64.b64encode(protected).decode("ascii"),
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            self._write_atomic(self._path(identity), payload)
            loaded = self._load_for(identity)
            return loaded.token == token
        except CollaborationCredentialError:
            return False
        except Exception:  # noqa: BLE001 - remember is best effort
            return False

    def clear(self) -> bool:
        """Remove this archive/origin file, if present.  Idempotent."""
        identity = self.identity()
        if identity is None:
            return False
        try:
            self._clear_for(identity)
            return True
        except Exception:  # noqa: BLE001 - best effort
            return False

    def _clear_quietly(self, identity: ArchivedIdentity) -> None:
        try:
            self._clear_for(identity)
        except Exception:  # noqa: BLE001 - a stale file is only an aid
            pass

    def _clear_for(self, identity: ArchivedIdentity) -> None:
        path = self._path(identity)
        if credentials._raw_attributes(path) is None:  # noqa: SLF001
            return
        owner_sid = credentials._validate_raw_aliases(path)  # noqa: SLF001
        root_handle = credentials._open_managed_dir(  # noqa: SLF001
            self.credential_root, owner_sid
        )
        try:
            dir_handle = credentials._open_managed_dir(  # noqa: SLF001
                self.store_dir, owner_sid
            )
            try:
                handle = credentials._open_verified_file(  # noqa: SLF001
                    path, owner_sid, "协作凭据"
                )
                credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
                if not credentials._kernel32.DeleteFileW(str(path)):  # noqa: SLF001
                    raise CollaborationCredentialError(
                        "COLLABORATION_CREDENTIAL_WRITE_FAILED",
                        "无法清除本机协作凭据",
                    )
            finally:
                credentials._kernel32.CloseHandle(dir_handle)  # noqa: SLF001
        finally:
            credentials._kernel32.CloseHandle(root_handle)  # noqa: SLF001

    def _write_atomic(self, path: Path, data: bytes) -> None:
        owner_sid = credentials._validate_raw_aliases(path)  # noqa: SLF001
        credentials._ensure_unmanaged_parents(self.credential_root)  # noqa: SLF001
        root_handle = credentials._ensure_managed_dir(  # noqa: SLF001
            self.credential_root, owner_sid
        )
        try:
            dir_handle = credentials._ensure_managed_dir(  # noqa: SLF001
                self.store_dir, owner_sid
            )
        finally:
            credentials._kernel32.CloseHandle(root_handle)  # noqa: SLF001
        tmp_path = self.store_dir / f".tmp-{secrets.token_hex(8)}.json"
        handle = credentials.INVALID_HANDLE_VALUE
        created = False
        moved = False
        try:
            sa = credentials._make_security_attributes(owner_sid)  # noqa: SLF001
            try:
                handle = credentials._kernel32.CreateFileW(  # noqa: SLF001
                    str(tmp_path),
                    credentials.GENERIC_WRITE,
                    0,
                    ctypes.byref(sa),
                    credentials.CREATE_NEW,
                    credentials.FILE_ATTRIBUTE_NORMAL,
                    None,
                )
                if handle == credentials.INVALID_HANDLE_VALUE:
                    raise CollaborationCredentialError(
                        "COLLABORATION_CREDENTIAL_WRITE_FAILED",
                        "无法创建本机协作临时凭据",
                    )
                created = True
                view = memoryview(data)
                written_total = 0
                while written_total < len(view):
                    chunk = bytes(view[written_total:])
                    written = ctypes.c_ulong(0)
                    if not credentials._kernel32.WriteFile(  # noqa: SLF001
                        handle, chunk, len(chunk), ctypes.byref(written), None
                    ):
                        raise CollaborationCredentialError(
                            "COLLABORATION_CREDENTIAL_WRITE_FAILED",
                            "本机协作凭据写入失败",
                        )
                    if written.value == 0:
                        raise CollaborationCredentialError(
                            "COLLABORATION_CREDENTIAL_WRITE_FAILED",
                            "本机协作凭据写入未完成",
                        )
                    written_total += written.value
                if not credentials._kernel32.FlushFileBuffers(handle):  # noqa: SLF001
                    raise CollaborationCredentialError(
                        "COLLABORATION_CREDENTIAL_WRITE_FAILED",
                        "本机协作凭据刷盘失败",
                    )
                credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
                handle = credentials.INVALID_HANDLE_VALUE
                check = credentials._open_verified_file(  # noqa: SLF001
                    tmp_path, owner_sid, "协作临时凭据"
                )
                credentials._kernel32.CloseHandle(check)  # noqa: SLF001
                if not credentials._kernel32.MoveFileExW(  # noqa: SLF001
                    str(tmp_path),
                    str(path),
                    credentials.MOVEFILE_WRITE_THROUGH | MOVE_REPLACE_EXISTING,
                ):
                    raise CollaborationCredentialError(
                        "COLLABORATION_CREDENTIAL_WRITE_FAILED",
                        "本机协作凭据原子替换失败",
                    )
                moved = True
            finally:
                credentials._free_sa(sa)  # noqa: SLF001
        finally:
            if handle != credentials.INVALID_HANDLE_VALUE:
                credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
            credentials._kernel32.CloseHandle(dir_handle)  # noqa: SLF001
            if created and not moved:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass


__all__ = [
    "ArchivedIdentity",
    "CollaborationCredentialError",
    "CollaborationCredentialStore",
    "RememberedCredential",
    "read_archive_identity",
]
