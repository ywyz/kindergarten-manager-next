"""Independent configuration for the optional online collaboration service.

The collaboration service is deliberately separate from the local SQLite
runtime.  It refuses to start without an explicit MySQL 8.4 URL and two
high-entropy secrets; there is no empty/default fallback and no implicit
SQLite mode.  Only ``mysql+pymysql`` is accepted at runtime.  The historical
PostgreSQL SQL is retained unchanged as a record, not as a runtime fallback.
Secrets are excluded from ``repr`` and are never logged.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit

# Retained only as a historical PostgreSQL migration fact.  The ORM is
# schema-less: the selected database in the URL is the collaboration database.
COLLABORATION_SCHEMA = "collaboration"
DATABASE_SCHEMES = ("mysql+pymysql",)
MIN_SECRET_CHARS = 32
DEFAULT_PREVIEW_TTL_SECONDS = 600
MIN_PREVIEW_TTL_SECONDS = 60
MAX_PREVIEW_TTL_SECONDS = 3600


@dataclass(frozen=True)
class CollaborationSettings:
    database_url: str = field(repr=False)
    token_pepper: str = field(repr=False)
    preview_secret: str = field(repr=False)
    preview_ttl_seconds: int = DEFAULT_PREVIEW_TTL_SECONDS
    # Legacy in-app feedback code variable (KGM_COLLAB_FEEDBACK_CODE).  Since
    # 2026-11-24 submissions never verify any code: the value is retained
    # only for deployment compatibility, is ignored by the feedback endpoint
    # and stays out of repr.
    feedback_code: str = field(repr=False, default="")
    # Plan-B compatibility sources (optional; absent values keep the legacy
    # paths disabled and old startup unchanged).
    legacy_database_url: str = field(repr=False, default="")
    legacy_token_pepper: str = field(repr=False, default="")
    legacy_key_version: str = field(default="")
    identity_database_url: str = field(repr=False, default="")
    identity_pepper: str = field(repr=False, default="")
    identity_admin_token: str = field(repr=False, default="")

    @classmethod
    def from_env(
        cls, *, require_preview_secret: bool = True
    ) -> "CollaborationSettings":
        ttl_text = os.environ.get(
            "KGM_COLLAB_PREVIEW_TTL_SECONDS",
            str(DEFAULT_PREVIEW_TTL_SECONDS),
        )
        try:
            ttl = int(ttl_text)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                "KGM_COLLAB_PREVIEW_TTL_SECONDS must be an integer"
            ) from exc
        settings = cls(
            database_url=os.environ.get("KGM_COLLAB_DATABASE_URL", "").strip(),
            token_pepper=os.environ.get("KGM_COLLAB_TOKEN_PEPPER", ""),
            preview_secret=os.environ.get("KGM_COLLAB_PREVIEW_SECRET", ""),
            preview_ttl_seconds=ttl,
            feedback_code=os.environ.get("KGM_COLLAB_FEEDBACK_CODE", "").strip(),
            legacy_database_url=os.environ.get("KGM_COLLAB_LEGACY_DATABASE_URL", "").strip(),
            legacy_token_pepper=os.environ.get("KGM_COLLAB_LEGACY_TOKEN_PEPPER", "").strip(),
            legacy_key_version=os.environ.get("KGM_COLLAB_LEGACY_KEY_VERSION", "").strip(),
            identity_database_url=os.environ.get("KGM_COLLAB_IDENTITY_DATABASE_URL", "").strip(),
            identity_pepper=os.environ.get("KGM_COLLAB_IDENTITY_PEPPER", "").strip(),
            identity_admin_token=os.environ.get("KGM_COLLAB_IDENTITY_ADMIN_TOKEN", "").strip(),
        )
        settings.validate(require_preview_secret=require_preview_secret)
        return settings

    def validate(self, *, require_preview_secret: bool = True) -> None:
        if not self.database_url:
            raise RuntimeError("KGM_COLLAB_DATABASE_URL is required")
        parsed = urlsplit(self.database_url)
        if parsed.scheme not in DATABASE_SCHEMES:
            raise RuntimeError(
                "KGM_COLLAB_DATABASE_URL must use mysql+pymysql://"
            )
        if not parsed.hostname:
            raise RuntimeError("KGM_COLLAB_DATABASE_URL must include a host")
        if not parsed.path or parsed.path == "/":
            raise RuntimeError("KGM_COLLAB_DATABASE_URL must include a database")
        if len(self.token_pepper) < MIN_SECRET_CHARS:
            raise RuntimeError(
                f"KGM_COLLAB_TOKEN_PEPPER must be at least {MIN_SECRET_CHARS} characters"
            )
        if require_preview_secret and len(self.preview_secret) < MIN_SECRET_CHARS:
            raise RuntimeError(
                f"KGM_COLLAB_PREVIEW_SECRET must be at least {MIN_SECRET_CHARS} characters"
            )
        if not (
            MIN_PREVIEW_TTL_SECONDS
            <= self.preview_ttl_seconds
            <= MAX_PREVIEW_TTL_SECONDS
        ):
            raise RuntimeError(
                "KGM_COLLAB_PREVIEW_TTL_SECONDS must be between "
                f"{MIN_PREVIEW_TTL_SECONDS} and {MAX_PREVIEW_TTL_SECONDS}"
            )
        # Plan-B compatibility sources: when a source is configured its
        # pepper must be a real secret and its key version must be named,
        # so a mis-wired deployment fails at startup instead of at lookup.
        if self.legacy_database_url:
            if len(self.legacy_token_pepper) < MIN_SECRET_CHARS:
                raise RuntimeError(
                    "KGM_COLLAB_LEGACY_TOKEN_PEPPER must be at least "
                    f"{MIN_SECRET_CHARS} characters when a legacy source is set"
                )
            if not self.legacy_key_version:
                raise RuntimeError(
                    "KGM_COLLAB_LEGACY_KEY_VERSION is required with a legacy source"
                )
        if self.identity_database_url:
            if len(self.identity_pepper) < MIN_SECRET_CHARS:
                raise RuntimeError(
                    "KGM_COLLAB_IDENTITY_PEPPER must be at least "
                    f"{MIN_SECRET_CHARS} characters when an identity source is set"
                )
            if not self.identity_admin_token:
                raise RuntimeError(
                    "KGM_COLLAB_IDENTITY_ADMIN_TOKEN is required with an identity source"
                )
