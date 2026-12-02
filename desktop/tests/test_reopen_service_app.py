"""Restore/reopen must expose the same service shape as the normal launch.

The reopen path builds a fresh app and ServiceRun, then the new window binds
the maintenance host's reset callback onto ``app.state``.  A ServiceRun that
never receives its app used to fail exactly at that step: the restore data was
installed, but the immediate reopen reported failure and only an app restart
showed the restored archive.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import d1_main
import maintenance_lifecycle as ml


class _FakeWindow:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.destroyed = False
        self.shown = 0

    def destroy(self):
        self.destroyed = True

    def show(self):
        self.shown += 1


class _FakeService:
    instances: list["_FakeService"] = []

    def __init__(self, app, port):
        # The production bug: ServiceRun is constructed without ``.app`` and
        # the reopen window later dereferences it.  Keep the argument only for
        # identity checks; the attribute itself must be assigned explicitly.
        self.app_argument = app
        self.port = port
        self.started = False
        self.weekly_export_manager = None
        self.listening_export_manager = None
        _FakeService.instances.append(self)

    def start_and_wait(self):
        self.started = True
        return True

    def stop(self, timeout=10.0):
        return True


class _FakeHost:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self._update_manager = kwargs.get("update_manager")
        self.window = None
        self.maintenance = None

    def _bind_window(self, window):
        self.window = window

    def _bind_maintenance(self, maintenance):
        self.maintenance = maintenance

    def _wait_business_ready(self, timeout):
        return True


def test_reopen_builds_service_run_with_app_for_new_window(monkeypatch, tmp_path):
    import app.local.app as local_app
    import d1_host_api
    import d1_server

    app = types.SimpleNamespace(
        state=types.SimpleNamespace(
            weekly_export_manager=None,
            listening_export_manager=None,
        )
    )
    maintenance = types.SimpleNamespace(forget_credentials=lambda: None)

    monkeypatch.setattr(d1_main, "ServiceRun", _FakeService)
    monkeypatch.setattr(d1_main, "_start_ai_executor", lambda *_a, **_k: (None, None, False))
    monkeypatch.setattr(d1_main, "_prompt_package_client_version", lambda *_args, **_kwargs: "test")
    monkeypatch.setattr(d1_main, "_release_profile", lambda *_args, **_kwargs: "full")
    monkeypatch.setattr(d1_main, "_build_maintenance_host", lambda *_a, **_k: maintenance)
    monkeypatch.setattr(d1_main, "_install_close_handlers", lambda *_a, **_k: None)
    monkeypatch.setattr(d1_main, "_install_renderer_recovery", lambda *_a, **_k: None)
    monkeypatch.setattr(local_app, "initialize_prompt_package", lambda *_a, **_k: None)
    monkeypatch.setattr(d1_server, "build_d1_app", lambda **_kwargs: app)
    monkeypatch.setattr(d1_host_api, "D1HostApi", _FakeHost)
    monkeypatch.setitem(
        sys.modules,
        "webview",
        types.SimpleNamespace(create_window=lambda *a, **k: _FakeWindow(*a, **k)),
    )

    class OldHost:
        _update_manager = None

    manager = ml.LifecycleManager()
    old_window = _FakeWindow()
    old = ml.LifecycleBundle(
        generation=manager.next_generation(),
        host_api=OldHost(),
        runtime=types.SimpleNamespace(ai_executor=None),
        window=old_window,
        executor=None,
    )
    manager.install(old)
    runtime = types.SimpleNamespace(
        ai_executor=None,
        data_dir=Path(tmp_path),
        app_version="test",
        release_profile="full",
    )

    result = d1_main._run_reopen_sequence(
        types.SimpleNamespace(frontend="unused"),
        manager,
        old,
        runtime,
        notice_override="restore completed",
    )

    assert result["state"] == "reopened", result
    service = _FakeService.instances[-1]
    assert service.started is True
    assert service.app is app
    assert old_window.destroyed is True
