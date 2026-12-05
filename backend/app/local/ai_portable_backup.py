"""Opt-in, password-encrypted portable AI configuration (including the key).

Why a separate container: the normal backup already carries the AI *configuration*
rows (they live in the local database), but the provider key is sealed with a
per-machine Windows DPAPI master key, so it is intentionally not portable.  This
module lets a teacher explicitly choose to carry the AI config **and** its
provider key to another machine through the ordinary encrypted backup flow.

Guarantees:

* inclusion is completely optional and defaults off; the caller passes an
  explicit ``include`` flag and an explicit backup password;
* the key is only ever exported inside an **encrypted** container — there is no
  plaintext path — and the container is sealed with a key derived from the
  backup password (PBKDF2-HMAC-SHA256) plus AES-256-GCM, never with DPAPI;
* the provider key never touches the local database, a log, a diagnostic event
  or any DTO: it is decrypted in memory with the local DPAPI master key, sealed
  into the container, and on restore re-encrypted with a fresh machine key and
  written back under the target credential root (which may be a different root
  than the source);
* on restore the new master key is written with the same restricted-directory
  primitives the credential store uses, and verified by decrypting the secret
  back before the target row is updated.

The module is deliberately independent of the snapshot writer/restorer so an
existing backup without this section still verifies and restores exactly as
before (the section is additive and optional).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import secrets
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.local import credentials

FORMAT_VERSION = 1
SECTION_KIND = "ai-config-v1"
PBKDF2_ITERATIONS = 600_000
SALT_LEN = 16
NONCE_LEN = 12
MAX_CONTAINER_BYTES = 512 * 1024
MAX_SECRET_CHARS = 4096
DPAPI_DESCRIPTION = "KindergartenManager portable AI config"


class PortableAiConfigError(RuntimeError):
    """Controlled refusal with a stable public code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _derive_key(password: str, salt: bytes, iterations: int) -> bytes:
    if not isinstance(password, str) or not password:
        raise PortableAiConfigError(
            "AI_PORTABLE_PASSWORD_REQUIRED", "包含密钥的备份必须设置备份密码"
        )
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, int(iterations)
    )


def _canonical(payload: Any) -> bytes:
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: object) -> bytes:
    if not isinstance(text, str):
        raise PortableAiConfigError(
            "AI_PORTABLE_INVALID", "可移植 AI 配置内容不完整"
        )
    try:
        return base64.b64decode(text.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError) as exc:
        raise PortableAiConfigError(
            "AI_PORTABLE_INVALID", "可移植 AI 配置内容损坏"
        ) from exc


@dataclass(frozen=True)
class _CredentialRow:
    id: str
    key_id: str
    nonce: bytes
    ciphertext: bytes


def _read_state(db_path: Path) -> tuple[str, str] | None:
    """The one AI state owner of this archive (profile id + database uuid).

    A profile without an AI state row has nothing portable to include, and an
    empty/malformed state is the same "no portable key" outcome.  Both ids are
    required so the caller can prove the credential root belongs to this exact
    archive instead of a same-named file or another profile.
    """
    connection = sqlite3.connect(f"{Path(db_path).as_uri()}?mode=ro", uri=True)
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
    if not profile_id or not database_uuid:
        return None
    return profile_id, database_uuid


def _read_credential(db_path: Path, profile_id: str) -> _CredentialRow | None:
    connection = sqlite3.connect(f"{Path(db_path).as_uri()}?mode=ro", uri=True)
    try:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT c.id AS id, c.key_id AS key_id, c.nonce AS nonce, "
            "c.ciphertext AS ciphertext "
            "FROM local_ai_state s "
            "JOIN local_ai_config_versions v "
            "  ON v.profile_id = s.profile_id "
            " AND v.version = s.current_config_version "
            "JOIN local_ai_credentials c "
            "  ON c.profile_id = v.profile_id AND c.id = v.credential_id "
            "WHERE s.profile_id = ? AND c.state = 'active' "
            "AND c.key_id IS NOT NULL AND c.nonce IS NOT NULL "
            "AND c.ciphertext IS NOT NULL",
            (profile_id,),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        return None
    return _CredentialRow(
        id=str(row["id"]),
        key_id=str(row["key_id"]),
        nonce=bytes(row["nonce"]),
        ciphertext=bytes(row["ciphertext"]),
    )


def build_section(
    *,
    db_path: Path,
    profile_id: str,
    database_uuid: str,
    credential_root: Path,
    password: str,
) -> dict[str, Any] | None:
    """Return the sealed portable section, or ``None`` when there is no key.

    The provider key is decrypted in memory with the local DPAPI master key and
    immediately re-sealed with the backup-password-derived key.  It is never
    written to disk in plaintext and never returned to any caller beyond this
    sealed section.

    The caller-supplied profile/database identity is checked against the
    archive's own ``local_ai_state`` before the key is read, so a package can
    never be sealed with a credential from a different profile or database.
    """
    state = _read_state(db_path)
    if state is None:
        return None
    state_profile, state_uuid = state
    if profile_id != state_profile or database_uuid != state_uuid:
        raise PortableAiConfigError(
            "AI_PORTABLE_SOURCE_MISMATCH",
            "AI 配置与当前档案不一致，未包含密钥",
        )
    row = _read_credential(db_path, state_profile)
    if row is None:
        return None
    store = credentials.CredentialStore(credential_root, state_uuid)
    try:
        master = store.load_master_key(row.key_id)
        saved = credentials.SavedSecret(
            key_id=row.key_id, nonce=row.nonce, ciphertext=row.ciphertext
        )
        secret = store.decrypt_secret(master, saved, profile_id, row.id)
    except Exception as exc:  # noqa: BLE001 - unreadable key is a refusal
        raise PortableAiConfigError(
            "AI_PORTABLE_KEY_UNREADABLE",
            "本机 AI 密钥不可读，未包含在备份中；请先在设置中重新填写密钥",
        ) from exc
    if not isinstance(secret, str) or not secret or len(secret) > MAX_SECRET_CHARS:
        raise PortableAiConfigError(
            "AI_PORTABLE_INVALID", "本机 AI 密钥内容不合法"
        )
    salt = secrets.token_bytes(SALT_LEN)
    nonce = secrets.token_bytes(NONCE_LEN)
    key = _derive_key(password, salt, PBKDF2_ITERATIONS)
    plaintext = _canonical({"api_key": secret})
    sealed = AESGCM(key).encrypt(nonce, plaintext, _section_aad())
    return {
        "kind": SECTION_KIND,
        "format_version": FORMAT_VERSION,
        "kdf": "pbkdf2-hmac-sha256",
        "iterations": PBKDF2_ITERATIONS,
        "salt": _b64(salt),
        "nonce": _b64(nonce),
        "ciphertext": _b64(sealed),
    }


def _section_aad() -> bytes:
    return b"kgm-ai-config-v1"


def validate_section_shape(section: object) -> None:
    """Validate the sealed section's structural shape without decrypting it.

    Used by manifest validation: it never needs the backup password, so a
    package can be verified structurally before the teacher supplies it.  A
    wrong-shaped section is a hard refusal; decryption (and therefore password
    checking) happens later during restore.
    """
    if not isinstance(section, dict):
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 配置缺失")
    expected = {
        "kind",
        "format_version",
        "kdf",
        "iterations",
        "salt",
        "nonce",
        "ciphertext",
    }
    if set(section) != expected:
        raise PortableAiConfigError(
            "AI_PORTABLE_INVALID", "可移植 AI 配置字段不合法"
        )
    if section.get("kind") != SECTION_KIND:
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 配置类型不支持")
    if section.get("format_version") != FORMAT_VERSION:
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 配置版本不支持")
    if section.get("kdf") != "pbkdf2-hmac-sha256":
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 配置 KDF 不支持")
    iterations = section.get("iterations")
    if not isinstance(iterations, int) or not (
        100_000 <= iterations <= 2_000_000
    ):
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 配置迭代次数不合法")
    salt = _unb64(section.get("salt"))
    nonce = _unb64(section.get("nonce"))
    sealed = _unb64(section.get("ciphertext"))
    if len(salt) < 8 or len(nonce) != NONCE_LEN or len(sealed) > MAX_CONTAINER_BYTES:
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 配置内容不合法")


def open_section(section: object, *, password: str) -> str:
    """Decrypt the sealed section back to the provider key (restore side)."""
    if not isinstance(section, dict):
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 配置缺失")
    if section.get("kind") != SECTION_KIND:
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 配置类型不支持")
    if section.get("format_version") != FORMAT_VERSION:
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 配置版本不支持")
    if section.get("kdf") != "pbkdf2-hmac-sha256":
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 配置 KDF 不支持")
    iterations = section.get("iterations")
    if not isinstance(iterations, int) or not (
        100_000 <= iterations <= 2_000_000
    ):
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 配置迭代次数不合法")
    salt = _unb64(section.get("salt"))
    nonce = _unb64(section.get("nonce"))
    sealed = _unb64(section.get("ciphertext"))
    if len(salt) < 8 or len(nonce) != NONCE_LEN or len(sealed) > MAX_CONTAINER_BYTES:
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 配置内容不合法")
    key = _derive_key(password, salt, iterations)
    try:
        plaintext = AESGCM(key).decrypt(nonce, sealed, _section_aad())
    except InvalidTag as exc:
        raise PortableAiConfigError(
            "AI_PORTABLE_PASSWORD_INVALID", "备份密码不正确，无法恢复 AI 密钥"
        ) from exc
    try:
        payload = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 配置内容损坏") from exc
    secret = payload.get("api_key") if isinstance(payload, dict) else None
    if not isinstance(secret, str) or not secret or len(secret) > MAX_SECRET_CHARS:
        raise PortableAiConfigError("AI_PORTABLE_INVALID", "可移植 AI 密钥内容不合法")
    return secret


def restore_section(
    *,
    db_path: Path,
    profile_id: str,
    database_uuid: str,
    credential_root: Path,
    section: object,
    password: str,
) -> bool:
    """Re-seal the portable key under the *target* machine's DPAPI and store it.

    The target credential root may differ from the source.  A fresh master key
    is created under this machine, the secret is re-encrypted with a fresh
    nonce, and the active credential row is updated in one transaction.  The
    row is only updated after the new ciphertext decrypts back to the same
    secret, so a failed write never leaves the profile pointing at a key this
    machine cannot open.

    Two additional safety rules:

    * the target archive's own ``local_ai_state`` must match the profile and
      database uuid the caller read, so a key can never be written into a
      different profile/store;
    * if the row already points at a key this machine can decrypt to the same
      secret, it is left untouched (same-machine restore).  Only the newly
      generated master key is ever removed on a failed attempt; every other
      key and credential row stays as it was.
    """
    secret = open_section(section, password=password)
    state = _read_state(db_path)
    if state is None or state[0] != profile_id or state[1] != database_uuid:
        raise PortableAiConfigError(
            "AI_PORTABLE_TARGET_MISMATCH",
            "恢复后的 AI 配置与密钥来源不一致，未写入密钥",
        )
    row = _read_credential(db_path, profile_id)
    if row is None:
        raise PortableAiConfigError(
            "AI_PORTABLE_NO_TARGET", "该档案没有可写入的 AI 配置，未恢复密钥"
        )
    store = credentials.CredentialStore(credential_root, database_uuid)
    try:
        # Same-machine restore: the existing key already decrypts to the same
        # secret, so keeping it preserves the current credential chain and
        # avoids an unnecessary master-key rotation.
        master = store.load_master_key(row.key_id)
        current = credentials.SavedSecret(
            key_id=row.key_id, nonce=row.nonce, ciphertext=row.ciphertext
        )
        if store.decrypt_secret(master, current, profile_id, row.id) == secret:
            return True
    except Exception:  # noqa: BLE001 - an unreadable old key is replaced below
        pass
    key_id = f"portable-{secrets.token_hex(12)}"
    created_key = False
    try:
        # A fresh DPAPI master key is generated for *this* machine; its
        # plaintext exists only in this local variable and is never persisted.
        master = store.save_master_key(key_id)
        created_key = True
        saved = store.encrypt_secret(master, secret, profile_id, row.id, key_id)
        if store.decrypt_secret(master, saved, profile_id, row.id) != secret:
            raise PortableAiConfigError(
                "AI_PORTABLE_WRITE_FAILED", "AI 密钥写入校验失败"
            )
    except PortableAiConfigError:
        if created_key:
            _discard_master_key(store, key_id)
        raise
    except Exception as exc:  # noqa: BLE001 - credential boundary
        if created_key:
            _discard_master_key(store, key_id)
        raise PortableAiConfigError(
            "AI_PORTABLE_WRITE_FAILED", "无法在本机保存恢复的 AI 密钥"
        ) from exc
    try:
        connection = sqlite3.connect(str(db_path))
        try:
            cursor = connection.execute(
                "UPDATE local_ai_credentials SET key_id = ?, nonce = ?, "
                "ciphertext = ?, state = 'active', updated_at = CURRENT_TIMESTAMP "
                "WHERE profile_id = ? AND id = ?",
                (
                    key_id,
                    saved.nonce,
                    saved.ciphertext,
                    profile_id,
                    row.id,
                ),
            )
            if cursor.rowcount != 1:
                connection.rollback()
                raise PortableAiConfigError(
                    "AI_PORTABLE_WRITE_FAILED", "AI 密钥写入目标档案失败"
                )
            connection.commit()
        finally:
            connection.close()
    except PortableAiConfigError:
        _discard_master_key(store, key_id)
        raise
    except Exception as exc:  # noqa: BLE001 - database boundary
        _discard_master_key(store, key_id)
        raise PortableAiConfigError(
            "AI_PORTABLE_WRITE_FAILED", "无法写入恢复后的 AI 密钥"
        ) from exc
    return True


def _discard_master_key(store, key_id: str) -> None:
    """Best-effort removal of only the master key this attempt just created."""
    try:
        store.clear_master_key(key_id)
    except Exception:  # noqa: BLE001 - cleanup never masks the real result
        pass
