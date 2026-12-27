"""Explicit lifecycle for the optional online collaboration service.

``build_collaboration_service`` creates the app via
``create_collaboration_app(settings)`` and uses the engine it already placed
on ``app.state.engine`` — a single engine, never a second one.  Schema is
inspected on that engine; only ``current_0015`` allows start; failure
disposes the engine.  The ASGI lifespan is wrapped so shutdown disposes the
same engine.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.engine import Engine

from .app import create_collaboration_app
from .config import CollaborationSettings
from .schema import (
    PRIVATE_ROOT_ENV,
    SchemaState,
    inspect_collaboration_schema,
    validate_private_root,
)


class ServiceStartError(RuntimeError):
    """Raised when the collaboration service may not start."""


@dataclass
class CollaborationService:
    app: Any
    engine: Engine
    state: SchemaState
    private_root: Path | None = None

    def shutdown(self) -> None:
        self.engine.dispose()


def build_collaboration_service(
    settings: CollaborationSettings | None = None,
    *,
    private_root: Path | None = None,
    protection=None,
) -> CollaborationService:
    """Build the collaboration service from explicit settings.

    Reads settings from ``KGM_COLLAB_*`` env when not supplied.
    ``create_collaboration_app`` creates the engine; we inspect and reuse it.
    On any failure the engine is disposed before re-raising.  With an
    explicit joint ``protection`` the approved extension is verified and the
    strict 0015 remainder is classified; without one the frozen independent
    0015 contract applies unchanged.
    """

    resolved = settings or CollaborationSettings.from_env()
    resolved.validate()
    app = create_collaboration_app(resolved)
    engine = app.state.engine
    try:
        if protection is None:
            state = inspect_collaboration_schema(engine)
            if state.name != "current_0015":
                raise ServiceStartError(
                    f"collaboration schema state {state.name} is not allowed to start"
                )
        else:
            state = protection.attach(engine)
    except BaseException:
        engine.dispose()
        raise
    _wrap_lifespan(app, engine)
    if protection is not None:
        app.state.garden_protection = protection
    return CollaborationService(app=app, engine=engine, state=state, private_root=private_root)
def _wrap_lifespan(app: Any, engine: Engine) -> None:
    """Wrap ``app.router.lifespan_context`` so shutdown disposes the engine.

    The original context is invoked with whatever arguments Starlette passes
    (typically the ASGI app).  The engine is disposed in ``finally`` so both
    clean shutdown and startup errors release it.
    """

    original = app.router.lifespan_context
    is_cm = hasattr(original, "__aenter__") and hasattr(original, "__aexit__")

    if is_cm:
        @contextlib.asynccontextmanager
        async def _lifespan(*args: Any, **kwargs: Any) -> Any:
            try:
                async with original as state:
                    yield state
            finally:
                engine.dispose()
    else:
        @contextlib.asynccontextmanager
        async def _lifespan(*args: Any, **kwargs: Any) -> Any:
            try:
                async with original(*args, **kwargs) as state:
                    yield state
            finally:
                engine.dispose()

    app.router.lifespan_context = _lifespan