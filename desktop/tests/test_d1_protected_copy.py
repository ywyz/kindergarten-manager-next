"""Explicit device injection; no Windows secret store or garden network."""
import secrets
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from d1_host_api import D1HostApi
from d1_protected_copy import attach, build_copy


def test_bootstrap_has_only_display_site(tmp_path):
    host = D1HostApi(launch_token=secrets.token_urlsafe(), verify_save_dir=tmp_path)
    assert "copy_site" not in host.get_bootstrap()
    host._copy_site = ""
    assert host.get_bootstrap()["copy_site"] == ""
    host._copy_site = "http://127.0.0.1:39126"
    result = host.get_bootstrap()
    assert result["copy_site"] == host._copy_site
    assert not {"device_proof", "seal", "open_sealed", "database"} & result.keys()


def test_isolated_factory_boundaries_and_shutdown(tmp_path):
    root = tmp_path / "manual"
    runtime = SimpleNamespace(data_dir=root, db_path=root/"manual.sqlite")
    app = FastAPI()
    attach(app, lambda: None, runtime)
    assert app.state.copy_site == ""
    settings = dict(database=tmp_path/"W1.sqlite", origin="http://127.0.0.1:39126",
                    device_proof=secrets.token_urlsafe(), seal=secrets.token_bytes,
                    open_sealed=lambda _: None, isolated=True)
    with pytest.raises(ValueError):
        attach(app, lambda: dict(settings, database=runtime.db_path), runtime)
    with pytest.raises(ValueError):
        build_copy(**dict(settings, isolated=False))
    with pytest.raises(ValueError):
        build_copy(**dict(settings, origin="http://example.invalid:39126"))
    assert not settings["database"].exists()
    attach(app, lambda: settings, runtime)
    copy = app.state.protected_delivery
    with TestClient(app):
        assert app.state.copy_site == settings["origin"] and not copy.closed
        assert copy.ticket is None and not root.exists()
    assert copy.closed and copy.connection.token == ""
