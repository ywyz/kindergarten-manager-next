"""Independent original-teacher authorization source (plan B).

Preserved grants live in their own dedicated database, never inside the
collaboration schema, so resetting or deleting an account in the
collaboration database cannot remove an original authorization.  The
custodian issues and revokes grants through this same service process;
verification reads only stored server-side facts and never trusts a
self-declared field or a drill flag.  This module owns exactly one new
table (``identity_grants``); no historical SQL and no existing
collaboration model is touched.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.exc import IntegrityError

from .errors import CollaborationError
from .security import digest_bearer_token


_TEACHER_REF = re.compile(r"[0-9a-f]{32}")
_IDENTITY_GRANTS_DDL = (
    "CREATE TABLE IF NOT EXISTS identity_grants ("
    "grant_id CHAR(36) NOT NULL, "
    "teacher_ref CHAR(32) NOT NULL, "
    "token_hash CHAR(64) NOT NULL, "
    "key_version VARCHAR(64) NOT NULL, "
    "granted_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6), "
    "expires_at DATETIME(6) NULL, "
    "revoked_at DATETIME(6) NULL, "
    "PRIMARY KEY (grant_id), "
    "UNIQUE KEY uq_identity_grants_token (token_hash)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci"
)


def _naive_utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def ensure_identity_schema(engine: Any) -> None:
    """Create the single identity_grants table when it is missing."""

    with engine.connect() as conn:
        conn.exec_driver_sql(_IDENTITY_GRANTS_DDL)
def _validated_grant_input(
    teacher_ref: Any, token: Any, key_version: Any
) -> tuple[str, str, str]:
    if not isinstance(teacher_ref, str) or not _TEACHER_REF.fullmatch(teacher_ref):
        raise CollaborationError(422, "IDENTITY_GRANT_INVALID", "原始教师标识无效")
    if not isinstance(token, str) or not token:
        raise CollaborationError(422, "IDENTITY_GRANT_INVALID", "身份凭证缺失")
    if not isinstance(key_version, str) or not key_version:
        raise CollaborationError(422, "IDENTITY_GRANT_INVALID", "密钥版本缺失")
    return teacher_ref, token, key_version


def issue_grant(
    engine: Any,
    *,
    teacher_ref: str,
    token: str,
    key_version: str,
    pepper: str,
    expires_at: datetime | None = None,
) -> str:
    """Custodian-side issuance of one preserved original authorization."""

    teacher_ref, token, key_version = _validated_grant_input(
        teacher_ref, token, key_version
    )
    if not isinstance(pepper, str) or len(pepper) < 32:
        raise CollaborationError(500, "IDENTITY_SOURCE_MISCONFIGURED", "身份数据源未配置")
    grant_id = str(uuid.uuid4())
    digest = digest_bearer_token(token, pepper)
    with engine.connect() as conn:
        try:
            conn.exec_driver_sql(
                "INSERT INTO `identity_grants` "
                "(grant_id, teacher_ref, token_hash, key_version, expires_at) "
                "VALUES (%s, %s, %s, %s, %s)",
                (grant_id, teacher_ref, digest, key_version, expires_at),
            )
            conn.commit()
        except IntegrityError:
            raise CollaborationError(
                409, "IDENTITY_GRANT_EXISTS", "该身份凭证已登记",
            ) from None
    return grant_id

def revoke_grant(engine: Any, *, grant_id: str) -> bool:
    """Custodian-side revocation of one preserved authorization."""

    if not isinstance(grant_id, str) or not grant_id:
        raise CollaborationError(422, "IDENTITY_GRANT_INVALID", "授权标识缺失")
    with engine.connect() as conn:
        row = conn.exec_driver_sql(
            "UPDATE `identity_grants` SET revoked_at = %s "
            "WHERE grant_id = %s AND revoked_at IS NULL",
            (_naive_utc_now(), grant_id),
        )
        conn.commit()
        return bool(row and row.rowcount)

def verify_original_teacher(engine: Any, *, credential: str, pepper: str) -> dict | None:
    """Server-side verification of one original-identity credential.

    Reads the preserved grant facts only.  Unknown, revoked and expired
    credentials all answer None; nothing is taken from the request body
    and no collaboration account state is consulted.
    """

    if not isinstance(credential, str) or not credential:
        return None
    if not isinstance(pepper, str) or len(pepper) < 32:
        raise CollaborationError(500, "IDENTITY_SOURCE_MISCONFIGURED", "身份数据源未配置")
    digest = digest_bearer_token(credential, pepper)
    with engine.connect() as conn:
        row = conn.exec_driver_sql(
            "SELECT grant_id, teacher_ref, key_version, expires_at, revoked_at "
            "FROM `identity_grants` WHERE token_hash = %s LIMIT 1",
            (digest,),
        ).first()
    if row is None:
        return None
    grant_id, teacher_ref, key_version, expires_at, revoked_at = row
    if revoked_at is not None:
        return None
    if expires_at is not None and expires_at <= _naive_utc_now():
        return None
    return {
        "grant_id": grant_id,
        "teacher_ref": teacher_ref,
        "key_version": key_version,
    }