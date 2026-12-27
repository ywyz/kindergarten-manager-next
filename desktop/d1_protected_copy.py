"""Trusted fixture wiring only. No CLI, environment or renderer credentials."""
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

from app.local.migrate import ensure_local_schema
from app.local.pending_delivery import GardenConnection
from app.local.protected_sync import DeviceSync


def build_copy(*, database, origin, device_proof, seal, open_sealed, isolated=False, clock=None):
    path = Path(database)
    if isolated is not True or not path.is_absolute() or path.resolve() != path:
        raise ValueError("absolute isolated copy path required")
    gateway = GardenConnection(origin, device_proof)
    ensure_local_schema(path)
    engine = create_engine(URL.create("sqlite", database=str(path)), hide_parameters=True,
                           poolclass=NullPool)
    return DeviceSync(engine=engine, connection=gateway, isolated=True,
                      seal=seal, open_sealed=open_sealed, clock=clock)


def attach(app, factory, runtime):
    if factory is None:
        return
    # An explicitly unconfigured site still presents the offline/local choice.
    app.state.copy_site = ""
    settings = factory()
    if settings is None:
        return
    path = Path(settings["database"]).resolve()
    if path.is_relative_to(Path(runtime.data_dir).resolve()) or path == Path(runtime.db_path).resolve():
        raise ValueError("copy must be outside the manual data root")
    copy = build_copy(**settings)
    app.state.copy_site = copy.connection.origin
    app.state.protected_delivery = copy
    app.include_router(copy.router())
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        try:
            async with previous(application) as state:
                yield state
        finally:
            copy.shutdown()

    app.router.lifespan_context = lifespan
