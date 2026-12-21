from __future__ import annotations

from web_gateway.api import create_app
from web_gateway.config import (
    DEFAULT_TRIAL_ORIGIN,
    REQUIRED_TRIAL_UPSTREAM,
    SESSION_TTL_SECONDS,
)

app = create_app()
ALLOWED_ORIGIN = app.state.allowed_origin
UPSTREAM_ORIGIN = app.state.upstream_origin

__all__ = [
    "app",
    "create_app",
    "ALLOWED_ORIGIN",
    "UPSTREAM_ORIGIN",
    "SESSION_TTL_SECONDS",
    "DEFAULT_TRIAL_ORIGIN",
    "REQUIRED_TRIAL_UPSTREAM",
]
