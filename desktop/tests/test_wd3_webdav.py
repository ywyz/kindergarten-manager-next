"""WD3 G2-02 isolated loopback HTTPS WebDAV discovery/publish tests."""

from __future__ import annotations

import base64
import hashlib
import http.server
import ipaddress
import os
import socket
import ssl
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

import continuity_relations as cr
import webdav_backup as wb
from app.local import backup_format
from webdav_credentials import WebdavEndpoint

DAV = "{DAV:}"
FAMILY = "family_" + "a" * 12
DEVICE = "device_" + "d" * 12
CREATED = "2027-01-01T10:00:00.123456+00:00"
STAMP = datetime(2027, 1, 1, 10, 0, 0, tzinfo=timezone.utc)


def sid(n: int) -> str:
    return f"{n:032x}"


def pkg_sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def package_name(snapshot_id: str, created_at: str = CREATED) -> str:
    stamp = datetime.fromisoformat(created_at.replace("Z", "+00:00")).strftime(
        "%Y%m%dT%H%M%SZ"
    )
    return f"kgm-backup-{stamp}-{snapshot_id}.kgmbackup"


def build_plaintext_package(path: Path, payload: bytes = b"readable-business") -> None:
    header = backup_format.encode_header(
        mode=backup_format.MODE_PLAINTEXT, payload_len=len(payload)
    )
    path.write_bytes(header + payload)


def make_descriptor(
    snapshot_id: str,
    data: bytes,
    *,
    parents: tuple[dict[str, str], ...] = (),
    family_id: str = FAMILY,
    device_id: str = DEVICE,
) -> bytes:
    desc = cr.build_descriptor(
        snapshot_id=snapshot_id,
        family_id=family_id,
        device_id=device_id,
        created_at=CREATED,
        package_name=package_name(snapshot_id),
        package_bytes=len(data),
        package_sha256=pkg_sha(data),
        parents=parents,
    )
    return cr.serialize_descriptor(desc)


def _create_self_signed(directory: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "kgm-wd3-synthetic")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / "cert.pem"
    key_path = directory / "key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


class WebdavState:
    def __init__(self, root: Path, *, username="teacher", password="dav-pass"):
        self.root = root
        self.username = username
        self.password = password
        self.lock = threading.Lock()
        self.requests: list[dict] = []
        self.abort_after_put = False
        self.abort_after_move = False
        self.corrupt_get_name: str | None = None
        self.descriptor_delay = 0.0
        self.omit_head = True
        self.reject_descriptor_put = False
        self.propfind_body_override: bytes | None = None
        self.propfind_report_size: int | None = None
        self.after_put_hook = None
        self.fail_get_name: str | None = None

    def record(self, method: str, path: str, headers) -> dict:
        item = {
            "method": method,
            "path": path,
            "headers": {k.lower(): v for k, v in headers.items()},
        }
        with self.lock:
            self.requests.append(item)
        return item

    def local_path(self, request_path: str) -> Path | None:
        decoded = urllib.parse.unquote(request_path.split("?", 1)[0])
        relative = decoded.lstrip("/")
        parts = [part for part in relative.split("/") if part]
        if any(part in (".", "..") for part in parts):
            return None
        return self.root.joinpath(*parts)


class WebdavHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "SyntheticWd3Webdav/1"

    def log_message(self, *args):
        pass

    @property
    def state(self) -> WebdavState:
        return self.server.state  # type: ignore[attr-defined]

    def _authorized(self) -> bool:
        expected = "Basic " + base64.b64encode(
            f"{self.state.username}:{self.state.password}".encode()
        ).decode("ascii")
        return self.headers.get("Authorization") == expected

    def _send(self, status, body=b"", headers=None) -> None:
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except OSError:
                pass
        self.close_connection = True

    def _redirect_or_auth(self) -> bool:
        if not self._authorized():
            self._send(401, b"", {"WWW-Authenticate": 'Basic realm="kgm"'})
            return True
        return False

    def _abort(self) -> None:
        self.close_connection = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def do_PROPFIND(self):  # noqa: N802
        self.state.record("PROPFIND", self.path, self.headers)
        if self._redirect_or_auth():
            return
        if self.state.propfind_body_override is not None:
            self._send(
                207,
                self.state.propfind_body_override,
                {"Content-Type": "application/xml; charset=utf-8"},
            )
            return
        target = self.state.local_path(self.path)
        if target is None or not target.exists():
            self._send(404)
            return
        depth = (self.headers.get("Depth") or "1").strip()
        entries = [target]
        if depth != "0" and target.is_dir():
            entries.extend(sorted(target.iterdir()))
        multistatus = ET.Element(f"{DAV}multistatus")
        for entry in entries:
            response = ET.SubElement(multistatus, f"{DAV}response")
            relative = entry.relative_to(self.state.root).as_posix()
            href = "/" + urllib.parse.quote(relative, safe="/")
            if entry.is_dir() and not href.endswith("/"):
                href += "/"
            ET.SubElement(response, f"{DAV}href").text = href
            propstat = ET.SubElement(response, f"{DAV}propstat")
            prop = ET.SubElement(propstat, f"{DAV}prop")
            resource_type = ET.SubElement(prop, f"{DAV}resourcetype")
            if entry.is_dir():
                ET.SubElement(resource_type, f"{DAV}collection")
            else:
                reported_size = (
                    self.state.propfind_report_size
                    if self.state.propfind_report_size is not None
                    else entry.stat().st_size
                )
                ET.SubElement(prop, f"{DAV}getcontentlength").text = str(
                    reported_size
                )
                ET.SubElement(prop, f"{DAV}getlastmodified").text = (
                    "Wed, 19 Nov 2026 12:00:00 GMT"
                )
            ET.SubElement(propstat, f"{DAV}status").text = "HTTP/1.1 200 OK"
        body = ET.tostring(multistatus, encoding="utf-8", xml_declaration=True)
        self._send(207, body, {"Content-Type": "application/xml; charset=utf-8"})

    def do_MKCOL(self):  # noqa: N802
        self.state.record("MKCOL", self.path, self.headers)
        if self._redirect_or_auth():
            return
        target = self.state.local_path(self.path)
        if target is None:
            self._send(403)
            return
        if target.exists():
            self._send(405)
            return
        target.mkdir(parents=False)
        self._send(201)

    def do_PUT(self):  # noqa: N802
        request = self.state.record("PUT", self.path, self.headers)
        if self._redirect_or_auth():
            return
        length = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(length)
        if len(data) != length:
            self._abort()
            return
        target = self.state.local_path(self.path)
        if target is None:
            self._send(403)
            return
        if_none = (self.headers.get("If-None-Match") or "").strip()
        if if_none == "*" and target.exists():
            self._send(412)
            return
        if (
            self.state.reject_descriptor_put
            and target.name.endswith(".continuity.json")
        ):
            self._send(403)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        if self.state.after_put_hook is not None:
            self.state.after_put_hook(target, self.state)
        if self.state.abort_after_put:
            self._abort()
            return
        self._send(201)

    def do_MOVE(self):  # noqa: N802
        self.state.record("MOVE", self.path, self.headers)
        if self._redirect_or_auth():
            return
        source = self.state.local_path(self.path)
        destination_path = urllib.parse.urlsplit(
            self.headers.get("Destination") or ""
        ).path
        destination = self.state.local_path(destination_path)
        if source is None or destination is None or not source.is_file():
            self._send(404)
            return
        overwrite = (self.headers.get("Overwrite") or "T").strip().upper()
        if destination.exists() and overwrite == "F":
            self._send(412)
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source, destination)
        if self.state.abort_after_move:
            self._abort()
            return
        self._send(201)

    def do_GET(self):  # noqa: N802
        self.state.record("GET", self.path, self.headers)
        if self._redirect_or_auth():
            return
        target = self.state.local_path(self.path)
        if (
            self.state.fail_get_name is not None
            and target is not None
            and target.name == self.state.fail_get_name
        ):
            self._send(500)
            return
        if target is None or not target.is_file():
            self._send(404)
            return
        if target.name.endswith(".continuity.json") and self.state.descriptor_delay:
            time.sleep(self.state.descriptor_delay)
        data = target.read_bytes()
        if self.state.corrupt_get_name == target.name:
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        self._send(200, data, {"Content-Type": "application/octet-stream"})

    def do_HEAD(self):  # noqa: N802
        self.state.record("HEAD", self.path, self.headers)
        if self.state.omit_head:
            self._send(405)
            return
        target = self.state.local_path(self.path)
        if target is None or not target.is_file():
            self._send(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(target.stat().st_size))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def do_DELETE(self):  # noqa: N802
        self.state.record("DELETE", self.path, self.headers)
        if self._redirect_or_auth():
            return
        target = self.state.local_path(self.path)
        if target is None or not target.is_file():
            self._send(404)
            return
        target.unlink()
        self._send(204)


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


@contextmanager
def running_server(tmp_path: Path, *, path="dav/"):
    cert, key = _create_self_signed(tmp_path)
    state = WebdavState(tmp_path / "server-root")
    state.root.mkdir(parents=True, exist_ok=True)
    state.root.joinpath(*[p for p in path.split("/") if p]).mkdir(
        parents=True, exist_ok=True
    )
    server = _Server(("127.0.0.1", 0), WebdavHandler)
    server.state = state  # type: ignore[attr-defined]
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert), str(key))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, cert, server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def make_client(state, cert, port, **kwargs):
    endpoint = WebdavEndpoint(
        url=f"https://127.0.0.1:{port}/dav/",
        username=state.username,
        password=state.password,
    )
    options = {
        "ssl_context": ssl.create_default_context(cafile=str(cert)),
        "connect_timeout": 5.0,
        "io_timeout": 5.0,
        "operation_timeout": 30.0,
        "rate_bytes_per_second": 0,
    }
    options.update(kwargs)
    return wb.WebdavClient(endpoint, **options)


def collection(state) -> Path:
    return state.root / "dav"


def put_package(state, n: int, payload: bytes | None = None) -> tuple[str, bytes, Path]:
    data = payload or (b"package-" + str(n).encode())
    build_plaintext_package(tmp_path := state.root.parent / "pkg.tmp", data)
    package = tmp_path.read_bytes()
    name = package_name(sid(n))
    path = collection(state) / name
    path.write_bytes(package)
    return name, package, path


def put_descriptor(state, snap: int, package: bytes, name: str, **kwargs) -> bytes:
    raw = make_descriptor(sid(snap), package, **kwargs)
    (collection(state) / (name + ".continuity.json")).write_bytes(raw)
    return raw


def _methods(state):
    return [req["method"] for req in state.requests]


def test_unpermitted_discovery_only_lists_and_never_gets_or_writes(tmp_path):
    with running_server(tmp_path) as (state, cert, port):
        name, package, _path = put_package(state, 1)
        put_descriptor(state, 1, package, name)
        client = make_client(state, cert, port)
        result = client.inspect_continuity_collection(allow_descriptors=False)
        assert set(_methods(state)) == {"PROPFIND"}
        assert result.descriptors_allowed is False
        assert result.listing.raw_valid_count == 1
        assert result.listing.descriptor_count == 1
        assert [v.name for v in result.listing.versions] == [name]
        assert result.report.candidates == ()
        assert result.complete is False
        assert "DESCRIPTOR_ACCESS_NOT_APPROVED" in result.reasons


def test_allowed_discovery_reads_only_bounded_descriptors_and_rejects_orphans(tmp_path):
    with running_server(tmp_path) as (state, cert, port):
        name1, package1, _ = put_package(state, 1)
        desc1 = put_descriptor(state, 1, package1, name1)
        name2, package2, _ = put_package(state, 2)
        desc2 = put_descriptor(
            state,
            2,
            package2,
            name2,
            parents=(
                {"snapshot_id": sid(1), "package_sha256": pkg_sha(package1)},
            ),
        )
        client = make_client(state, cert, port)
        result = client.inspect_continuity_collection(allow_descriptors=True)
        assert result.descriptors_allowed is True
        assert result.complete is True
        assert len(result.report.candidates) == 2
        assert all(c.verified is False for c in result.report.candidates)
        descriptor_paths = {
            "/dav/" + name + ".continuity.json" for name in (name1, name2)
        }
        gets = [r["path"] for r in state.requests if r["method"] == "GET"]
        assert set(gets) == descriptor_paths
        assert all(not path.endswith(".kgmbackup") for path in gets)
        assert [c.package_name for c in result.report.candidates] == sorted(
            [name1, name2]
        )
        assert _methods(state).count("PUT") == 0

        # Orphan descriptor is not trusted; discovery is incomplete for auto use.
        state.requests.clear()
        orphan = collection(state) / (package_name(sid(9)) + ".continuity.json")
        orphan.write_bytes(make_descriptor(sid(9), b"orphan-package-bytes"))
        second = client.inspect_continuity_collection(allow_descriptors=True)
        assert second.complete is False
        assert any(r["reason"] == "ORPHAN_DESCRIPTOR" for r in second.report.rejected)
        assert all(
            not r["path"].endswith(".kgmbackup")
            for r in state.requests
            if r["method"] == "GET"
        )


def test_discovery_strict_limits_count_bytes_size_and_shared_time(tmp_path):
    with running_server(tmp_path) as (state, cert, port):
        client = make_client(state, cert, port)
        # 201 descriptors.
        for index in range(1, 202):
            name = package_name(sid(index))
            (collection(state) / (name + ".continuity.json")).write_bytes(
                b"{}"
            )
        over_count = client.inspect_continuity_collection(allow_descriptors=True)
        assert over_count.complete is False
        assert "DESCRIPTOR_COUNT_LIMIT" in over_count.reasons
        assert all(r["method"] == "PROPFIND" for r in state.requests)

        # Total descriptor bytes over 2 MiB (130 * 16 KiB = 2,129,920).
        for path in list(collection(state).iterdir()):
            path.unlink()
        payload = b"x" * 16384
        for index in range(1, 131):
            name = package_name(sid(index))
            (collection(state) / (name + ".continuity.json")).write_bytes(payload)
        state.requests.clear()
        over_total = client.inspect_continuity_collection(allow_descriptors=True)
        assert over_total.complete is False
        assert "DESCRIPTOR_TOTAL_BYTES_LIMIT" in over_total.reasons
        assert all(r["method"] == "PROPFIND" for r in state.requests)

        # Single descriptor over 16 KiB is rejected and not trusted.
        for path in list(collection(state).iterdir()):
            path.unlink()
        name = package_name(sid(3))
        (collection(state) / name).write_bytes(b"pkg")
        (collection(state) / (name + ".continuity.json")).write_bytes(
            b"{" + b" " * 16384 + b"}"
        )
        too_big = client.inspect_continuity_collection(allow_descriptors=True)
        assert too_big.complete is False
        assert any(
            r["reason"] == "DESCRIPTOR_TOO_LARGE" for r in too_big.report.rejected
        )

        # Shared 30s (here small) budget stops slow descriptor reads.
        for path in list(collection(state).iterdir()):
            path.unlink()
        name, package, _ = put_package(state, 4)
        put_descriptor(state, 4, package, name)
        state.requests.clear()
        state.descriptor_delay = 0.4
        began = time.monotonic()
        timed = client.inspect_continuity_collection(
            allow_descriptors=True, max_seconds=0.1
        )
        elapsed = time.monotonic() - began
        assert timed.complete is False
        assert elapsed < 2.0
        assert any("TIME" in reason for reason in timed.reasons) or timed.report.complete is False

        # XML response is strictly bounded at 2 MiB for the new inspection too.
        assert wb.DEFAULT_CHECK_TIMEOUT == 30.0

        def padded_body(size: int) -> bytes:
            head = (
                b'<?xml version="1.0" encoding="utf-8"?>'
                b'<d:multistatus xmlns:d="DAV:"><d:response>'
                b"<d:href>/dav/</d:href><d:propstat><d:prop>"
                b"<d:resourcetype><d:collection/></d:resourcetype>"
                b"</d:prop><d:status>HTTP/1.1 200 OK</d:status>"
                b"</d:propstat></d:response>"
            )
            tail = b"</d:multistatus>"
            return head + b" " * (size - len(head) - len(tail)) + tail

        state.descriptor_delay = 0.0
        state.propfind_body_override = padded_body(wb.MAX_MULTISTATUS_BYTES)
        at_limit = client.inspect_continuity_collection(allow_descriptors=True)
        assert at_limit.complete is True
        assert at_limit.listing.raw_valid_count == 0
        state.propfind_body_override = padded_body(wb.MAX_MULTISTATUS_BYTES + 1)
        with pytest.raises(wb.WebdavError) as caught:
            client.inspect_continuity_collection(allow_descriptors=True)
        assert caught.value.code == "WEBDAV_RESPONSE_INVALID"


def test_upload_uses_if_none_match_overwrite_f_and_sha_readback_without_head(tmp_path):
    with running_server(tmp_path) as (state, cert, port):
        client = make_client(state, cert, port)
        package_path = tmp_path / "source.kgmbackup"
        build_plaintext_package(package_path, b"wd3-package-bytes")
        local = package_path.read_bytes()
        result = client.upload(
            package_path, sid(21), created_at="2027-01-01T10:00:00+00:00"
        )
        assert result.verified is True
        assert result.proof_kind == "sha256"
        assert result.remote_sha256 == pkg_sha(local)
        assert result.remote_size == len(local)
        assert result.proof_name == result.name
        assert result.name == package_name(sid(21))
        final = collection(state) / result.name
        assert final.read_bytes() == local
        methods = _methods(state)
        assert "HEAD" not in methods
        put = next(r for r in state.requests if r["method"] == "PUT")
        assert put["headers"].get("if-none-match") == "*"
        move = next(r for r in state.requests if r["method"] == "MOVE")
        assert move["headers"].get("overwrite") == "F"
        gets = [
            r["path"]
            for r in state.requests
            if r["method"] == "GET" and r["path"].endswith(result.name)
        ]
        assert gets


def test_upload_collision_partial_unknown_and_corrupt_readback_never_overwrite(tmp_path):
    with running_server(tmp_path) as (state, cert, port):
        client = make_client(state, cert, port)
        package_path = tmp_path / "source.kgmbackup"
        build_plaintext_package(package_path, b"first-bytes")
        name = package_name(sid(22))
        final = collection(state) / name
        final.write_bytes(b"other-existing-file")
        before = final.read_bytes()
        with pytest.raises(wb.WebdavError) as caught:
            client.upload(
                package_path, sid(22), created_at="2027-01-01T10:00:00+00:00"
            )
        assert caught.value.code == "WEBDAV_VERSION_COLLISION"
        assert final.read_bytes() == before
        partial = collection(state) / f"kgm-partial-{sid(22)}.kgmbackup.partial"
        assert not partial.exists()
        assert all(req["method"] != "PUT" for req in state.requests)

        # Unknown pre-existing partial is not deleted or overwritten.
        final.unlink()
        partial.write_bytes(b"unknown-partial")
        with pytest.raises(wb.WebdavError) as caught:
            client.upload(
                package_path, sid(22), created_at="2027-01-01T10:00:00+00:00"
            )
        assert caught.value.code == "WEBDAV_PARTIAL_EXISTS"
        assert partial.read_bytes() == b"unknown-partial"
        assert all(req["method"] != "DELETE" for req in state.requests)

        # MOVE reply lost after commit: verify actual final bytes by streaming.
        partial.unlink()
        state.abort_after_move = True
        state.requests.clear()
        recovered = client.upload(
            package_path, sid(22), created_at="2027-01-01T10:00:00+00:00"
        )
        state.abort_after_move = False
        assert recovered.verified is True
        assert recovered.proof_kind == "sha256"
        assert final.read_bytes() == package_path.read_bytes()

        # Returned bytes differ from local package: never claim success.
        corrupt_name = package_name(sid(23))
        state.corrupt_get_name = corrupt_name
        with pytest.raises(wb.WebdavError) as caught:
            client.upload(
                package_path, sid(23), created_at="2027-01-01T10:00:00+00:00"
            )
        assert caught.value.code == "WEBDAV_VERIFY_FAILED"
        assert (collection(state) / corrupt_name).exists()


def _clear_collection(state):
    for path in list(collection(state).iterdir()):
        if path.is_file():
            path.unlink()


def _write_pair(state, number: int, *, descriptor_bytes: int | None = None):
    snapshot = sid(1000 + number)
    data = b"package-data-" + str(number).encode()
    name = package_name(snapshot)
    (collection(state) / name).write_bytes(data)
    raw = make_descriptor(snapshot, data)
    if descriptor_bytes is not None:
        assert len(raw) <= descriptor_bytes
        raw = raw + b" " * (descriptor_bytes - len(raw))
    (collection(state) / (name + ".continuity.json")).write_bytes(raw)
    return name, raw


def test_upload_preflight_same_content_byte_recheck_no_redundant_temp(tmp_path):
    with running_server(tmp_path) as (state, cert, port):
        client = make_client(state, cert, port)
        package_path = tmp_path / "source.kgmbackup"
        build_plaintext_package(package_path, b"same-content-package")
        local = package_path.read_bytes()
        final = collection(state) / package_name(sid(40))
        final.write_bytes(local)
        state.requests.clear()
        result = client.upload(
            package_path, sid(40), created_at="2027-01-01T10:00:00+00:00"
        )
        assert result.already_published is True
        assert result.verified is True
        assert result.proof_kind == "sha256"
        assert result.remote_sha256 == pkg_sha(local)
        assert final.read_bytes() == local
        methods = _methods(state)
        assert "PUT" not in methods and "MOVE" not in methods and "DELETE" not in methods
        assert all(method in {"PROPFIND", "GET"} for method in methods)
        partial = collection(state) / f"kgm-partial-{sid(40)}.kgmbackup.partial"
        assert not partial.exists()

        # Different existing final stops before any temporary PUT too.
        other = collection(state) / package_name(sid(41))
        other.write_bytes(b"different-existing-final")
        before = other.read_bytes()
        state.requests.clear()
        with pytest.raises(wb.WebdavError) as caught:
            client.upload(
                package_path, sid(41), created_at="2027-01-01T10:00:00+00:00"
            )
        assert caught.value.code == "WEBDAV_VERSION_COLLISION"
        assert other.read_bytes() == before
        assert all(
            req["method"] not in {"PUT", "MOVE", "DELETE"}
            for req in state.requests
        )


def test_upload_move_412_replaced_partial_and_cancel_never_delete_unknown(tmp_path):
    with running_server(tmp_path) as (state, cert, port):
        client = make_client(state, cert, port)
        package_path = tmp_path / "source.kgmbackup"
        build_plaintext_package(package_path, b"race-package")
        final_snapshot = sid(42)
        final_path = collection(state) / package_name(final_snapshot)
        partial_path = (
            collection(state)
            / f"kgm-partial-{final_snapshot}.kgmbackup.partial"
        )

        def race_hook(target, st):
            if target == partial_path:
                target.write_bytes(b"other-writer-temp-object")
                final_path.write_bytes(b"other-writer-final-object")

        state.after_put_hook = race_hook
        with pytest.raises(wb.WebdavError) as caught:
            client.upload(
                package_path, final_snapshot,
                created_at="2027-01-01T10:00:00+00:00",
            )
        assert caught.value.code == "WEBDAV_VERSION_COLLISION"
        assert partial_path.read_bytes() == b"other-writer-temp-object"
        assert final_path.read_bytes() == b"other-writer-final-object"
        assert all(req["method"] != "DELETE" for req in state.requests)

        # Cancel after PUT success must not issue a bare DELETE either.
        _clear_collection(state)
        state.after_put_hook = None
        final_snapshot = sid(43)
        partial_path = (
            collection(state)
            / f"kgm-partial-{final_snapshot}.kgmbackup.partial"
        )
        entered = threading.Event()
        release = threading.Event()

        def gate_hook(target, st):
            if target == partial_path:
                entered.set()
                assert release.wait(5.0)

        state.after_put_hook = gate_hook
        cancel = threading.Event()
        errors = []

        def run_upload():
            try:
                client.upload(
                    package_path,
                    final_snapshot,
                    created_at="2027-01-01T10:00:00+00:00",
                    cancel=cancel,
                )
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        state.requests.clear()
        thread = threading.Thread(target=run_upload)
        thread.start()
        assert entered.wait(5.0)
        cancel.set()
        release.set()
        thread.join(timeout=10.0)
        state.after_put_hook = None
        assert errors and isinstance(errors[0], wb.WebdavCancelled)
        assert partial_path.exists()
        assert partial_path.read_bytes() == package_path.read_bytes()
        assert all(req["method"] != "DELETE" for req in state.requests)


def test_discovery_missing_descriptor_is_incomplete_but_lists_old_packages(tmp_path):
    with running_server(tmp_path) as (state, cert, port):
        client = make_client(state, cert, port)
        name1, pkg1, _ = put_package(state, 51)
        put_descriptor(state, 51, pkg1, name1)
        name2, _pkg2, _ = put_package(state, 52)
        result = client.inspect_continuity_collection(allow_descriptors=True)
        assert result.complete is False
        assert "PACKAGE_DESCRIPTOR_MISSING" in result.reasons
        assert [v.name for v in result.listing.versions] == sorted(
            [name1, name2], reverse=True
        )
        assert len(result.report.candidates) == 1
        assert result.report.complete is False

        # A fully empty authorized directory is the explicit exception.
        _clear_collection(state)
        empty = client.inspect_continuity_collection(allow_descriptors=True)
        assert empty.complete is True
        assert empty.reasons == ()
        assert empty.listing.versions == ()
        assert empty.report.candidates == ()


def test_discovery_budget_limits_reads_and_200_pair_128_boundary_work(tmp_path):
    with running_server(tmp_path) as (state, cert, port):
        client = make_client(state, cert, port)

        # Normal 200 package+descriptor pairs are usable.
        for index in range(200):
            _write_pair(state, index)
        state.requests.clear()
        normal = client.inspect_continuity_collection(allow_descriptors=True)
        assert normal.complete is True, normal.reasons
        assert len(normal.report.candidates) == 200
        assert len(normal.listing.versions) == 200
        assert _methods(state).count("GET") == 200

        # Exactly 128 x 16 KiB descriptors (2 MiB total) is usable.
        _clear_collection(state)
        for index in range(128):
            _write_pair(state, index, descriptor_bytes=16384)
        state.requests.clear()
        boundary = client.inspect_continuity_collection(allow_descriptors=True)
        assert boundary.complete is True, boundary.reasons
        assert len(boundary.report.candidates) == 128
        assert boundary.report.total_bytes == 2 * 1024 * 1024
        assert _methods(state).count("GET") == 128

        # 129 actual-16KiB descriptors with a lying PROPFIND size: stop at the
        # total budget without reading the 129th object.
        _clear_collection(state)
        for index in range(129):
            _write_pair(state, index, descriptor_bytes=16384)
        state.propfind_report_size = 0
        state.requests.clear()
        over = client.inspect_continuity_collection(allow_descriptors=True)
        assert over.complete is False
        assert "DESCRIPTOR_TOTAL_BYTES_LIMIT" in over.reasons
        descriptor_gets = [
            req for req in state.requests
            if req["method"] == "GET" and req["path"].endswith(".continuity.json")
        ]
        assert len(descriptor_gets) == 128
        assert over.report.total_bytes == 2 * 1024 * 1024
        state.propfind_report_size = None

        # One failed read stops the scan; it does not consume the rest.
        _clear_collection(state)
        names = [_write_pair(state, number)[0] for number in (900, 901, 902, 903)]
        state.fail_get_name = max(names) + ".continuity.json"
        state.requests.clear()
        failed = client.inspect_continuity_collection(allow_descriptors=True)
        assert failed.complete is False
        assert failed.report.rejected
        descriptor_gets = [
            req for req in state.requests
            if req["method"] == "GET" and req["path"].endswith(".continuity.json")
        ]
        assert len(descriptor_gets) == 1
        state.fail_get_name = None


def test_descriptor_publish_exclusive_lost_reply_conflict_and_combined_relist(tmp_path):
    with running_server(tmp_path) as (state, cert, port):
        client = make_client(state, cert, port)
        package_path = tmp_path / "source.kgmbackup"
        build_plaintext_package(package_path, b"descriptor-package")
        upload = client.upload(
            package_path, sid(31), created_at="2027-01-01T10:00:00+00:00"
        )
        desc = make_descriptor(
            sid(31),
            package_path.read_bytes(),
            family_id=FAMILY,
            device_id=DEVICE,
        )
        published = client.publish_descriptor(upload.name, desc)
        assert published.name == upload.name + ".continuity.json"
        assert published.verified is True
        assert published.sha256 == pkg_sha(desc)
        assert (collection(state) / published.name).read_bytes() == desc
        put = next(r for r in state.requests if r["method"] == "PUT" and r["path"].endswith(".continuity.json"))
        assert put["headers"].get("if-none-match") == "*"

        # Exact existing descriptor: idempotent, never overwritten.
        original_mtime = (collection(state) / published.name).stat().st_mtime_ns
        repeated = client.publish_descriptor(upload.name, desc)
        assert repeated.already_published is True
        assert repeated.verified is True
        assert (collection(state) / published.name).read_bytes() == desc
        assert (collection(state) / published.name).stat().st_mtime_ns == original_mtime

        # Different existing descriptor: collision, original preserved.
        other_desc = make_descriptor(
            sid(31),
            package_path.read_bytes(),
            family_id=FAMILY,
            device_id="device_" + "x" * 12,
        )
        with pytest.raises(wb.WebdavError) as caught:
            client.publish_descriptor(upload.name, other_desc)
        assert caught.value.code == "WEBDAV_DESCRIPTOR_COLLISION"
        assert (collection(state) / published.name).read_bytes() == desc

        # Lost PUT reply after server stored exact bytes: verify by GET, no retry.
        second_path = tmp_path / "second.kgmbackup"
        build_plaintext_package(second_path, b"second-package")
        upload2 = client.upload(
            second_path, sid(32), created_at="2027-01-01T10:00:00+00:00"
        )
        desc2 = make_descriptor(sid(32), second_path.read_bytes())
        state.requests.clear()
        state.abort_after_put = True
        recovered = client.publish_descriptor(upload2.name, desc2)
        state.abort_after_put = False
        assert recovered.verified is True
        assert (collection(state) / recovered.name).read_bytes() == desc2
        descriptor_puts = [
            r for r in state.requests
            if r["method"] == "PUT" and r["path"].endswith(".continuity.json")
        ]
        assert len(descriptor_puts) == 1
        assert any(r["method"] == "GET" for r in state.requests)

        # Invalid descriptor bytes are refused before any network write.
        state.requests.clear()
        with pytest.raises(wb.ContinuityDescriptorError):
            client.publish_descriptor(upload2.name, b"{}")
        assert not any(r["method"] in ("PUT", "GET") for r in state.requests)

        # Combined publish + relist detects a third point and never loses package
        # success when descriptor publication fails.
        extra_name = package_name(sid(99))
        build_plaintext_package(tmp_path / "extra.tmp", b"third-other")
        (collection(state) / extra_name).write_bytes(
            (tmp_path / "extra.tmp").read_bytes()
        )
        third_path = tmp_path / "third.kgmbackup"
        build_plaintext_package(third_path, b"third-package-own")
        state.requests.clear()
        combined = client.publish_with_descriptor(
            third_path,
            sid(33),
            created_at="2027-01-01T10:00:00+00:00",
            descriptor=make_descriptor(sid(33), third_path.read_bytes()),
            known_package_names=(upload.name, upload2.name),
        )
        assert combined.package.verified is True
        assert combined.package.proof_kind == "sha256"
        assert combined.descriptor is not None and combined.descriptor.verified is True
        assert combined.listing is not None
        assert combined.package_names is not None
        assert combined.third_point_detected is True
        assert combined.complete is True

        # Descriptor failure keeps package verified result and still relists.
        fourth_path = tmp_path / "fourth.kgmbackup"
        build_plaintext_package(fourth_path, b"fourth-package")
        bad_name = package_name(sid(34))
        (collection(state) / (bad_name + ".continuity.json")).write_bytes(b"old")
        partial = client.publish_with_descriptor(
            fourth_path,
            sid(34),
            created_at="2027-01-01T10:00:00+00:00",
            descriptor=make_descriptor(sid(34), fourth_path.read_bytes()),
            known_package_names=(upload.name, upload2.name, combined.package.name),
        )
        assert partial.package.verified is True
        assert partial.descriptor is None
        assert partial.descriptor_error is not None
        assert partial.descriptor_error.code == "WEBDAV_DESCRIPTOR_COLLISION"
        assert partial.listing is not None and partial.complete is True
        assert (collection(state) / (bad_name + ".continuity.json")).read_bytes() == b"old"
