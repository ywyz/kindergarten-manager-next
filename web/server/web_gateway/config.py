from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlsplit

DEFAULT_TRIAL_ORIGIN = "https://127.0.0.1:8443"
REQUIRED_TRIAL_UPSTREAM = "http://127.0.0.1:18029"
UPSTREAM_PREFIX = "/api/collaboration"
SESSION_COOKIE_NAME = "kgm_web_session"
CSRF_HEADER_NAME = "x-csrf-token"
SESSION_TTL_SECONDS = 1800.0
MAX_REQUEST_BYTES = 128 * 1024
MAX_UPSTREAM_BYTES = 2 * 1024 * 1024
UPSTREAM_TIMEOUT_SECONDS = 10.0


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class RuntimeConfig:
    allowed_origin: str
    upstream_origin: str
    origin_host: str
    origin_port: int


def _format_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host

def _validate_origin(value: str) -> tuple[str, str, int]:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ConfigError("WEB_TRIAL_ORIGIN 必须是单一 HTTPS Origin")
    if any(ch in value for ch in "\r\n\t ,"):
        raise ConfigError("WEB_TRIAL_ORIGIN 必须是单一 HTTPS Origin")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as exc:
        raise ConfigError("WEB_TRIAL_ORIGIN 必须是单一 HTTPS Origin") from exc
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or "@" in parts.netloc
        or parts.path not in ("",)
        or parts.query
        or parts.fragment
    ):
        raise ConfigError("WEB_TRIAL_ORIGIN 必须是单一 HTTPS Origin")
    host = parts.hostname.lower()
    if not all(ch.isalnum() or ch in ".-:" for ch in host):
        raise ConfigError("WEB_TRIAL_ORIGIN 必须是单一 HTTPS Origin")
    if port is None:
        port = 443
    if port < 1 or port > 65535:
        raise ConfigError("WEB_TRIAL_ORIGIN 端口无效")
    canonical = f"https://{_format_host(host)}"
    if port != 443:
        canonical = f"{canonical}:{port}"
    return canonical, host, port

def resolve_config(
    *,
    allowed_origin: str | None = None,
    require_upstream_env: bool = True,
) -> RuntimeConfig:
    if require_upstream_env:
        upstream = os.environ.get("WEB_TRIAL_UPSTREAM")
        if upstream != REQUIRED_TRIAL_UPSTREAM:
            raise ConfigError(
                "WEB_TRIAL_UPSTREAM 必须显式设置为 http://127.0.0.1:18029"
            )
    else:
        upstream = REQUIRED_TRIAL_UPSTREAM
    if allowed_origin is None:
        configured = os.environ.get("WEB_TRIAL_ORIGIN")
        raw_origin = (
            DEFAULT_TRIAL_ORIGIN if configured is None else configured
        )
    else:
        raw_origin = allowed_origin
    canonical, host, port = _validate_origin(raw_origin)
    return RuntimeConfig(
        allowed_origin=canonical,
        upstream_origin=upstream,
        origin_host=host,
        origin_port=port,
    )


def host_header_matches(host_header: str, config: RuntimeConfig) -> bool:
    if (
        not host_header
        or host_header != host_header.strip()
        or any(ch in host_header for ch in "/\\@?#\r\n\t ,")
    ):
        return False
    try:
        parsed = urlsplit(f"//{host_header}")
        port = parsed.port
    except ValueError:
        return False
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        return False
    if parsed.hostname.lower() != config.origin_host:
        return False
    if config.origin_port == 443:
        return port in (None, 443)
    return port == config.origin_port
