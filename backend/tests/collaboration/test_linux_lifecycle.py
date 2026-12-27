from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.collaboration.config import CollaborationSettings
from app.collaboration.lifecycle import (
    ServiceStartError,
    build_collaboration_service,
)
from app.collaboration.schema import SchemaState


class _FakeEngine:
    def __init__(self) -> None:
        self.disposed = 0

    def dispose(self) -> None:
        self.disposed += 1


def _settings() -> CollaborationSettings:
    return CollaborationSettings(
        database_url="mysql+pymysql://user:password@127.0.0.1:3306/collab_test",
        token_pepper="a" * 32,
        preview_secret="b" * 32,
    )


def _patch(monkeypatch, state_name: str = "current_0015") -> _FakeEngine:
    import app.collaboration.db as db_module
    import app.collaboration.lifecycle as lifecycle_module

    engine = _FakeEngine()
    monkeypatch.setattr(db_module, "create_collaboration_engine", lambda settings: engine)
    version = 15 if "0015" in state_name else 14
    monkeypatch.setattr(
        lifecycle_module, "inspect_collaboration_schema",
        lambda e: SchemaState(state_name, version),
    )
    return engine


def test_service_uses_single_engine_and_disposes_on_shutdown(monkeypatch):
    engine = _patch(monkeypatch)
    service = build_collaboration_service(settings=_settings())
    assert service.engine is engine
    assert service.app.state.engine is engine
    assert service.state.name == "current_0015"
    assert engine.disposed == 0
    service.shutdown()
    assert engine.disposed == 1


def test_service_disposes_engine_on_schema_refusal(monkeypatch):
    engine = _patch(monkeypatch, "headless_0015")
    with pytest.raises(ServiceStartError):
        build_collaboration_service(settings=_settings())
    assert engine.disposed == 1
def test_lifespan_disposes_engine_on_exit(monkeypatch):
    engine = _patch(monkeypatch)
    service = build_collaboration_service(settings=_settings())
    assert service.app.router.lifespan_context is not None

    async def run():
        async with service.app.router.lifespan_context(service.app):
            assert engine.disposed == 0
    asyncio.run(run())
    assert engine.disposed == 1


def test_lifespan_disposes_engine_on_startup_error(monkeypatch):
    engine = _patch(monkeypatch)
    service = build_collaboration_service(settings=_settings())

    class _Boom(Exception):
        pass

    async def run():
        cm = service.app.router.lifespan_context(service.app)
        await cm.__aenter__()
        raise _Boom()
    try:
        asyncio.run(run())
    except _Boom:
        pass
    assert engine.disposed == 1


def test_no_windows_or_local_imports():
    for name in ("lifecycle", "linux_service", "schema"):
        source = (
            Path(__file__).parents[2] / "app" / "collaboration" / f"{name}.py"
        ).read_text(encoding="utf-8")
        assert "app.local" not in source
        assert "dotenv" not in source
        assert "ctypes" not in source


def test_linux_service_validates_private_root():
    source = (
        Path(__file__).parents[2] / "app" / "collaboration" / "linux_service.py"
    ).read_text(encoding="utf-8")
    assert "validate_private_root" in source
    assert "build_collaboration_service" in source
    assert "create_collaboration_app" not in source
    assert "dotenv" not in source


def test_lifecycle_uses_single_engine_and_lifespan():
    source = (
        Path(__file__).parents[2] / "app" / "collaboration" / "lifecycle.py"
    ).read_text(encoding="utf-8")
    assert "create_collaboration_app" in source
    assert "app.state.engine" in source
    assert "engine_factory" not in source
    assert "lifespan_context" in source
    assert "engine.dispose()" in source

def test_lifespan_aenter_failure_disposes_engine(monkeypatch):
    import app.collaboration.app as app_module
    import app.collaboration.db as db_module
    import app.collaboration.lifecycle as lifecycle_module
    engine = _FakeEngine()
    monkeypatch.setattr(db_module, "create_collaboration_engine", lambda settings: engine)
    monkeypatch.setattr(
        lifecycle_module, "inspect_collaboration_schema",
        lambda e: SchemaState("current_0015", 15),
    )
    original_app_factory = app_module.create_collaboration_app
    class _ThrowingCM:
        async def __aenter__(self):
            raise RuntimeError("original enter failed")
        async def __aexit__(self, *args):
            return False
    def patched_factory(settings):
        app = original_app_factory(settings)
        app.router.lifespan_context = _ThrowingCM()
        return app
    monkeypatch.setattr(lifecycle_module, "create_collaboration_app", patched_factory)
    service = build_collaboration_service(settings=_settings())
    assert service.engine is engine
    async def run():
        ctx = service.app.router.lifespan_context(service.app)
        with pytest.raises(RuntimeError):
            await ctx.__aenter__()
    asyncio.run(run())
    assert engine.disposed >= 1
