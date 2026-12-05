"""Optional Nextcloud component HTTP mounting (synthetic, selected/deselected).

The selected provider descriptor enables the Nextcloud routes; a fresh
deselected install exposes none. Public URLs stay exactly
``/api/local/todos/nextcloud/...`` (no unprefixed ``/nextcloud`` route), and the
ordinary local todo API keeps working in both states. There is no network,
DPAPI or real teacher directory here.
"""

from __future__ import annotations

import json
import unittest
from http.client import HTTPConnection

from tests.local.support import LocalServer, LocalTestCase, initialize_body

from app.local import optional_components as oc

class OptionalComponentRouteTests(LocalTestCase):
    def _runtime(self, selected):
        runtime = self.make_runtime()
        root = self.tmp_root / "install"
        runtime.optional_component_root = root
        if selected:
            registration = root / oc.MARKER_DIR_NAME / oc.REGISTRATION_FILE_NAME
            registration.parent.mkdir(parents=True)
            registration.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "component": "nextcloud",
                        "kind": "optional-provider",
                        "integrations": list(oc.INTEGRATIONS),
                    }
                ),
                encoding="utf-8",
            )
        oc.reset_cache(runtime)
        return runtime

    def _call(self, server, method, path):
        connection = HTTPConnection("127.0.0.1", server.port, timeout=10)
        headers = {
            "X-App-Session": server.token,
            "Origin": server.origin,
            "Host": "127.0.0.1:%d" % server.port,
        }
        connection.request(method, path, body=None, headers=headers)
        response = connection.getresponse()
        response.read()
        connection.close()
        return response.status

    def _server(self, selected):
        runtime = self._runtime(selected)
        server = LocalServer(runtime, self.token).start()
        self.addCleanup(server.stop)
        client = server.client()
        status, _ = client.post("/api/local/initialize", initialize_body())
        self.assertEqual(status, 201)
        return server

    def test_selected_install_keeps_todos_nextcloud_urls(self):
        server = self._server(True)
        self.assertEqual(
            self._call(server, "GET", "/api/local/todos/nextcloud/status"), 200
        )
        self.assertEqual(self._call(server, "GET", "/what"), 404)

    def test_selected_install_has_no_unprefixed_nextcloud_route(self):
        server = self._server(True)
        self.assertEqual(self._call(server, "GET", "/nextcloud/status"), 404)

    def test_selected_install_keeps_local_todo_api(self):
        server = self._server(True)
        self.assertEqual(self._call(server, "GET", "/api/local/todos"), 200)
        self.assertEqual(self._call(server, "GET", "/api/local/components"), 200)

    def test_deselected_install_hides_nextcloud_routes(self):
        server = self._server(False)
        self.assertEqual(
            self._call(server, "GET", "/api/local/todos/nextcloud/status"), 404
        )
        self.assertEqual(self._call(server, "GET", "/nextcloud/status"), 404)

    def test_deselected_install_keeps_local_todo_api(self):
        server = self._server(False)
        self.assertEqual(self._call(server, "GET", "/api/local/todos"), 200)
        self.assertEqual(self._call(server, "GET", "/api/local/components"), 200)




class OptionalComponentReadEndpointTests(LocalTestCase):
    def _runtime(self, selected, slot="main"):
        runtime = self.make_runtime(self.tmp_root / ("data-" + slot))
        root = self.tmp_root / ("install-" + slot)
        runtime.optional_component_root = root
        marker_dir = root / oc.MARKER_DIR_NAME
        if selected is True:
            marker_dir.mkdir(parents=True)
            (marker_dir / oc.REGISTRATION_FILE_NAME).write_text(
                json.dumps(
                    {
                        "version": 1,
                        "component": "nextcloud",
                        "kind": "optional-provider",
                        "integrations": list(oc.INTEGRATIONS),
                    }
                ),
                encoding="utf-8",
            )
        elif selected is False:
            marker_dir.mkdir(parents=True)
            (marker_dir / oc.CHOICE_FILE_NAME).write_text(
                json.dumps(
                    {"version": 1, "component": "nextcloud", "enabled": False}
                ),
                encoding="utf-8",
            )
        oc.reset_cache(runtime)
        return runtime

    def test_components_readable_before_profile_creation(self):
        for selected in (True, False, None):
            runtime = self._runtime(selected, slot=str(selected))
            server = LocalServer(runtime, self.token).start()
            self.addCleanup(server.stop)
            client = server.client()
            status, payload = client.get("/api/local/components")
            self.assertEqual(status, 200, selected)
            self.assertEqual(payload["nextcloud_installed"], bool(selected))
            self.assertEqual(payload["nextcloud_file_backup"], bool(selected))
            self.assertEqual(payload["nextcloud_todo_sync"], bool(selected))
            self.assertNotIn("url", json.dumps(payload))

    def test_components_stable_after_profile_creation(self):
        runtime = self._runtime(True)
        server = LocalServer(runtime, self.token).start()
        self.addCleanup(server.stop)
        client = server.client()
        status, _ = client.post("/api/local/initialize", initialize_body())
        self.assertEqual(status, 201)
        status, payload = client.get("/api/local/components")
        self.assertEqual(status, 200)
        self.assertTrue(payload["nextcloud_installed"])


if __name__ == "__main__":
    unittest.main()
