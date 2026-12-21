from __future__ import annotations

from web_poc.api import create_app
from web_poc.state import ALLOWED_ORIGIN, SESSION_TTL_SECONDS

app = create_app()

__all__ = ["app", "create_app", "ALLOWED_ORIGIN", "SESSION_TTL_SECONDS"]
