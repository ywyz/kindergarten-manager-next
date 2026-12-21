from __future__ import annotations

import importlib.util
import json
import os
import sys
import unittest
from unittest import mock

from support import (
    FIXTURE_DIST,
    FIXTURE_OUTSIDE,
    HOST,
    ORIGIN,
    SERVER_DIR,
    ASGIClient,
    ServerTestCase,
    create_app,
    week_path,
)

from web_gateway.config import (
    DEFAULT_TRIAL_ORIGIN,
    MAX_UPSTREAM_BYTES,
    REQUIRED_TRIAL_UPSTREAM,
    ConfigError,
    host_header_matches,
    resolve_config,
)
from web_gateway.upstream import (
    HttpUpstreamTransport,
    UpstreamInvalid,
    UpstreamResponse,
    UpstreamTimeout,
    UpstreamUnavailable,
)


class ConfigAndTransportTests(unittest.TestCase):
    def test_runtime_config_requires_upstream_and_https_origin(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ConfigError):
                resolve_config()
            for wrong in [
                "http://127.0.0.1:18030",
                "http://127.0.0.1:18029/",
                "https://127.0.0.1:18029",
                "http://localhost:18029",
                "",
            ]:
                with self.subTest(wrong=wrong):
                    with mock.patch.dict(
                        os.environ, {"WEB_TRIAL_UPSTREAM": wrong}, clear=True
                    ):
                        with self.assertRaises(ConfigError):
                            resolve_config()
        with mock.patch.dict(
            os.environ,
            {"WEB_TRIAL_UPSTREAM": REQUIRED_TRIAL_UPSTREAM},
            clear=True,
        ):
            config = resolve_config()
            self.assertEqual(config.allowed_origin, DEFAULT_TRIAL_ORIGIN)
            self.assertEqual(config.upstream_origin, REQUIRED_TRIAL_UPSTREAM)
            self.assertTrue(host_header_matches(HOST, config))
            self.assertFalse(host_header_matches("evil.example", config))
            self.assertFalse(host_header_matches("127.0.0.1", config))
        with mock.patch.dict(
            os.environ,
            {
                "WEB_TRIAL_UPSTREAM": REQUIRED_TRIAL_UPSTREAM,
                "WEB_TRIAL_ORIGIN": "https://Trial.Example.test:9443",
            },
            clear=True,
        ):
            config = resolve_config()
            self.assertEqual(
                config.allowed_origin, "https://trial.example.test:9443"
            )
            self.assertTrue(host_header_matches("trial.example.test:9443", config))
            self.assertFalse(host_header_matches("trial.example.test", config))
        for bad_origin in [
            "http://127.0.0.1:8443",
            "https://127.0.0.1:8443/",
            "https://user@trial.example.test",
            "https://trial.example.test/path",
            "https://trial.example.test?q=1",
            "https://*.trial.example.test",
            "https://a.test https://b.test",
            "",
        ]:
            with self.subTest(bad_origin=bad_origin):
                with mock.patch.dict(
                    os.environ,
                    {
                        "WEB_TRIAL_UPSTREAM": REQUIRED_TRIAL_UPSTREAM,
                        "WEB_TRIAL_ORIGIN": bad_origin,
                    },
                    clear=True,
                ):
                    with self.assertRaises(ConfigError):
                        resolve_config()

    def _load_entry(self, name: str):
        path = SERVER_DIR / "app.py"
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        finally:
            sys.modules.pop(name, None)
        return module

    def test_entry_refuses_missing_env_and_builds_app(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ConfigError):
                self._load_entry("web_entry_missing")
        with mock.patch.dict(
            os.environ,
            {"WEB_TRIAL_UPSTREAM": REQUIRED_TRIAL_UPSTREAM},
            clear=True,
        ):
            module = self._load_entry("web_entry_ok")
            self.assertEqual(module.ALLOWED_ORIGIN, DEFAULT_TRIAL_ORIGIN)
            self.assertEqual(module.UPSTREAM_ORIGIN, REQUIRED_TRIAL_UPSTREAM)
            self.assertEqual(module.SESSION_TTL_SECONDS, 1800.0)
            self.assertIsNotNone(module.app)

    def test_http_transport_direct_headers_and_failures(self):
        created = []
        mode = {"value": None, "status": 200, "body": b"{}"}

        class FakeResponse:
            def __init__(self, status, body):
                self.status = status
                self._body = body
                self.closed = False

            def read(self, limit):
                self.limit = limit
                return self._body

            def close(self):
                self.closed = True

        class FakeConnection:
            def __init__(self, host, port, timeout=None):
                self.host = host
                self.port = port
                self.timeout = timeout
                self.args = None
                self.closed = False
                created.append(self)

            def request(self, method, path, body=None, headers=None):
                self.args = (method, path, body, headers)
                if mode["value"] == "timeout":
                    raise TimeoutError()
                if mode["value"] == "unavailable":
                    raise ConnectionRefusedError()

            def getresponse(self):
                return FakeResponse(mode["status"], mode["body"])

            def close(self):
                self.closed = True

        transport = HttpUpstreamTransport(
            REQUIRED_TRIAL_UPSTREAM,
            timeout=4.5,
            connection_factory=FakeConnection,
        )
        proxy_env = {
            "HTTP_PROXY": "http://127.0.0.1:9",
            "HTTPS_PROXY": "http://127.0.0.1:9",
        }
        with mock.patch.dict(os.environ, proxy_env, clear=False):
            response = transport.request(
                "POST",
                "/api/collaboration/classes/x/weekly/save",
                bearer="secret-token",
                payload={"code": "合成"},
            )
        self.assertEqual(response, UpstreamResponse(200, b"{}"))
        connection = created[0]
        self.assertEqual(
            (connection.host, connection.port, connection.timeout),
            ("127.0.0.1", 18029, 4.5),
        )
        self.assertTrue(connection.closed)
        method, path, body, headers = connection.args
        self.assertEqual(method, "POST")
        self.assertNotIn("secret-token", path)
        self.assertNotIn("合成", path)
        self.assertEqual(headers["Authorization"], "Bearer secret-token")
        self.assertEqual(headers["Accept"], "application/json")
        self.assertEqual(
            headers["Content-Type"], "application/json; charset=utf-8"
        )
        self.assertEqual(
            set(headers), {"Accept", "Authorization", "Content-Type"}
        )
        self.assertEqual(json.loads(body.decode("utf-8")), {"code": "合成"})
        self.assertIn("合成".encode("utf-8"), body)
        before = len(created)
        for bad_path in [
            "/other",
            "/api/collaboration/../x",
            "/api/collaboration/x\n",
        ]:
            with self.subTest(bad_path=bad_path):
                with self.assertRaises(UpstreamInvalid):
                    transport.request("GET", bad_path)
        self.assertEqual(len(created), before)
        with self.assertRaises(ValueError):
            HttpUpstreamTransport("https://127.0.0.1:18029")
        mode.update(status=302, body=b"")
        redirect = transport.request("GET", "/api/collaboration/me")
        self.assertEqual(redirect.status, 302)
        self.assertEqual(len(created), before + 1)
        self.assertTrue(created[-1].closed)
        mode.update(value="timeout")
        with self.assertRaises(UpstreamTimeout):
            transport.request("GET", "/api/collaboration/me")
        mode.update(value="unavailable")
        with self.assertRaises(UpstreamUnavailable):
            transport.request("GET", "/api/collaboration/me")
        mode.update(
            value=None,
            status=200,
            body=b"x" * (MAX_UPSTREAM_BYTES + 1),
        )
        with self.assertRaises(UpstreamInvalid):
            transport.request("GET", "/api/collaboration/me")
        self.assertTrue(created[-1].closed)


class StaticAndFallbackTests(ServerTestCase):
    def test_static_serving_traversal_and_api_fallbacks(self):
        client = ASGIClient(self.app)
        root = client.request("GET", "/")
        self.assertEqual(root.status_code, 200, root.text())
        self.assertIn("trial", root.text())
        self.assertIn("text/html", root.headers.get("content-type", ""))
        self.assertEqual(root.headers.get("cache-control"), "no-store")
        self.assertEqual(root.headers.get("x-content-type-options"), "nosniff")
        self.assertNotIn("access-control-allow-origin", root.headers)
        asset = client.request("GET", "/assets/app.js")
        self.assertEqual(asset.status_code, 200, asset.text())
        self.assertIn("window.__trial = true;", asset.text())
        self.assertIn("javascript", asset.headers.get("content-type", ""))
        index = client.request("GET", "/index.html")
        self.assertEqual(index.status_code, 200, index.text())
        for path in [
            "/../outside.txt",
            "/%2e%2e/outside.txt",
            "/assets/..%5Coutside.txt",
            "/C:/outside.txt",
            "/.hidden.txt",
            "/assets/",
            "/assets/missing.js",
        ]:
            with self.subTest(path=path):
                response = client.request("GET", path)
                self.assert_detail_error(response, 404)
                self.assertNotIn("OUTSIDE-FIXTURE", response.text())
                self.assertNotIn("hidden-fixture", response.text())
        for path in ["/api/other", "/api/web/unknown", "/docs", "/openapi.json"]:
            with self.subTest(path=path):
                self.assert_detail_error(client.request("GET", path), 404)
        self.assert_detail_error(
            client.request(
                "PUT",
                "/api/web/session",
                body={"x": 1},
                headers=[("Origin", ORIGIN)],
            ),
            405,
        )
        self.assert_detail_error(
            client.request("GET", week_path(suffix="/save")), 405
        )
        self.assert_detail_error(
            client.request(
                "POST",
                "/api/web/unknown",
                body={},
                headers=[("Origin", ORIGIN)],
            ),
            404,
        )
        no_host = ASGIClient(self.app, default_host=None)
        self.assert_detail_error(no_host.request("GET", "/"), 400)
        self.assert_detail_error(
            no_host.request("GET", "/", headers=[("Host", "evil.example")]),
            400,
        )
        self.assert_detail_error(
            no_host.request(
                "GET",
                "/",
                headers=[("Host", HOST), ("Host", "evil.example")],
            ),
            400,
        )
        self.assert_detail_error(
            client.request(
                "GET", "/", headers=[("Origin", "https://evil.example")]
            ),
            403,
        )
        blocked_login = client.request(
            "POST",
            "/api/web/session",
            body={"code": "join-b"},
            headers=[("Origin", "https://evil.example")],
        )
        self.assert_detail_error(blocked_login, 403)
        self.assertEqual(blocked_login.get_all("set-cookie"), [])
        old_mock = client.request(
            "POST",
            "/api/web/session",
            body={"teacher": "a"},
            headers=[("Origin", ORIGIN)],
        )
        self.assert_detail_error(old_mock, 422)
        missing_app = create_app(
            clock=self.clock,
            session_ttl_seconds=1800.0,
            transport=self.upstream,
            frontend_dir=FIXTURE_DIST / "missing",
            allowed_origin=ORIGIN,
        )
        missing = ASGIClient(missing_app).request("GET", "/")
        detail = self.assert_detail_error(missing, 404)
        self.assertEqual(detail, "页面尚未构建")
