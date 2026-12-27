"""Plan-B legacy compatibility tests (T4 collected).

No-database cases exercise the pure paths through replay fakes.  The real
database cases need four dedicated zero-table databases bound by the
runner, never the nine structure targets and never the dedicated b-pool:

* ``KGM_COLLAB_TEST_ZERO_SOURCE_DATABASE_URL``  (Z: zero-receipt 0014 source)
* ``KGM_COLLAB_TEST_BACKUP_DATABASE_URL``  (B: independent backup copy)
* ``KGM_COLLAB_TEST_UPGRADE_TARGET_DATABASE_URL``  (T: approved clean target)
* ``KGM_COLLAB_TEST_IDENTITY_DATABASE_URL``  (I: preserved identity source)

Real stages run once in module order and never clear or rebuild a used
database.  After the three-way upgrade the source Z keeps the frozen
0014 shape: mixed samples are inserted into it afterwards for the
read-only retained-lookup tests, and the upgrade refuses on it.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import IntegrityError
from starlette.testclient import TestClient  # noqa: F401 (Windows T4)
from app.collaboration.app import create_collaboration_app
from app.collaboration.config import CollaborationSettings
from app.collaboration.db import create_collaboration_engine
from app.collaboration.drill import _rows_backup_digest, census_0014
from app.collaboration.errors import CollaborationError
from app.collaboration.identity_preservation import (
    ensure_identity_schema,
    issue_grant,
    revoke_grant,
    verify_original_teacher,
)
from app.collaboration.start_over import StartOverReceipt
from app.collaboration.legacy import (
    allocate_fresh_request_id,
    install_collaboration,
    legacy_id_taken,
    lookup_legacy_receipt,
    restore_backup,
    upgrade_to_0015,
)
from app.collaboration.lifecycle import (
    ServiceStartError,
    build_collaboration_service,
)
from app.collaboration.models import School, Teacher, TeacherToken
from app.collaboration.schema import (
    HEADER_TABLE,
    _read_snapshot,
    classify_collaboration_schema,
)
from app.collaboration.security import digest_bearer_token
from app.collaboration.start_over import start_over

PEPPER = "legacy-pepper-0123456789abcdef0123456789abcdef"
IDENTITY_PEPPER = "identity-pepper-0123456789abcdef0123456789abcdef"
ADMIN = "identity-admin-token-0123456789abcdef0123456789"
KEY_VERSION = "0014-legacy-v1"
TEACHER_A = "a" * 32
TEACHER_B = "b" * 32
TEACHER_C = "c" * 32
REQUEST_1 = "0a100000-0000-0000-0000-000000000001"
REQUEST_2 = "0a200000-0000-0000-0000-000000000002"
REQUEST_3 = "0a300000-0000-0000-0000-000000000003"
FINGERPRINT = "f" * 64
OTHER_FP = "e" * 64
PROOF_1 = "proof-one-token-0001"
PROOF_2 = "proof-two-token-0002"
PROOF_3 = "proof-three-token-0003"
CREDENTIAL = "vault-credential-A-0001"


def _zero_url() -> str:
    return os.environ.get("KGM_COLLAB_TEST_ZERO_SOURCE_DATABASE_URL", "").strip()


def _backup_url() -> str:
    return os.environ.get("KGM_COLLAB_TEST_BACKUP_DATABASE_URL", "").strip()


def _target_url() -> str:
    return os.environ.get("KGM_COLLAB_TEST_UPGRADE_TARGET_DATABASE_URL", "").strip()


def _identity_url() -> str:
    return os.environ.get("KGM_COLLAB_TEST_IDENTITY_DATABASE_URL", "").strip()


def _raw_engine(url: str):
    return create_engine(url, pool_pre_ping=True)
def _settings_for(url: str, **extra) -> CollaborationSettings:
    values = {
        "database_url": url,
        "token_pepper": PEPPER,
        "preview_secret": "preview-secret-0123456789abcdef0123456789abcdef",
    }
    values.update(extra)
    return CollaborationSettings(**values)


def _insert_sample_rows(engine) -> None:
    """Mixed legacy sample: single, two-teachers same id, extra request."""

    with engine.begin() as conn:
        q = conn.exec_driver_sql
        q("SET FOREIGN_KEY_CHECKS=0")
        q(
            "INSERT INTO schools (id, name) VALUES (%s, %s)",
            ("1" * 32, "synthetic-school"),
        )
        for teacher, name in (
            (TEACHER_B, "B"), (TEACHER_C, "C")
        ):
            q(
                "INSERT INTO teachers (id, school_id, display_name) "
                "VALUES (%s, %s, %s)",
                (teacher, "1" * 32, name),
            )
        rows = (
            (TEACHER_A, REQUEST_1, FINGERPRINT, PROOF_1,
             {"revoked_tokens": 1, "removed_memberships": 1}),
            (TEACHER_B, REQUEST_2, FINGERPRINT, PROOF_2,
             {"removed_memberships": 2}),
            (TEACHER_C, REQUEST_2, OTHER_FP, PROOF_2,
             {"removed_memberships": 2}),
            (TEACHER_A, REQUEST_3, OTHER_FP, PROOF_3,
             {"detached_weekly_confirmations": 1}),
        )
        for teacher, request, fingerprint, proof, counts in rows:
            q(
                "INSERT INTO teacher_start_over_receipts "
                "(teacher_id, request_id, request_fingerprint, verify_hash, "
                "result_json) VALUES (%s, %s, %s, %s, %s)",
                (
                    teacher, request, fingerprint,
                    digest_bearer_token(proof, PEPPER),
                    json.dumps(counts),
                ),
            )
        q("SET FOREIGN_KEY_CHECKS=1")

_PIPELINE: dict = {}


def _stage(name: str):
    marker = _PIPELINE.get(name + "__done")
    if marker:
        return _PIPELINE[name]
    builder = _PIPELINE["_builders"][name]
    _PIPELINE[name] = builder()
    _PIPELINE[name + "__done"] = True
    return _PIPELINE[name]


def _register_builder(name, builder):
    _PIPELINE.setdefault("_builders", {})[name] = builder


def _engine_for(env_reader):
    url = env_reader()
    if not url:
        pytest.skip("dedicated plan-B database not bound")
    return _raw_engine(url)


_register_builder("zero", lambda: _build_zero())
_register_builder("backup", lambda: _build_backup())
_register_builder("upgrade", lambda: _build_upgrade())
_register_builder("samples", lambda: _build_samples())
_register_builder("identity", lambda: _build_identity())


def _build_zero():
    engine = _engine_for(_zero_url)
    install_collaboration(engine, to_version=14, with_header=False)
    _PIPELINE["zero_engine"] = engine
    _PIPELINE["zero_digest"] = _digest_of(engine, 14)
    return engine


def _digest_of(engine, version):
    with engine.connect() as conn:
        return _rows_backup_digest(conn, version)


def _build_backup():
    engine = _engine_for(_backup_url)
    source = _stage("zero")
    outcome = restore_backup(source, engine, version=14)
    assert outcome["route"] == "normal"
    assert outcome["header_copied"] is False
    _PIPELINE["backup_engine"] = engine
    _PIPELINE["backup_outcome"] = outcome
    return engine


def _build_upgrade():
    source = _stage("zero")
    backup = _stage("backup")
    engine = _engine_for(_target_url)
    outcome = upgrade_to_0015(
        source, backup, engine, stop_confirmed=True
    )
    _PIPELINE["upgrade_engine"] = engine
    _PIPELINE["upgrade_outcome"] = outcome
    return engine
def _build_samples():
    engine = _stage("zero")
    _insert_sample_rows(engine)
    _PIPELINE["sample_engine"] = engine
    return engine


def _build_identity():
    engine = _engine_for(_identity_url)
    ensure_identity_schema(engine)
    _PIPELINE["identity_engine"] = engine
    return engine

class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def all(self):
        return list(self._rows)

    def scalar(self):
        return self._rows[0][0] if self._rows else None

    def one(self):
        return self._rows[0]

    def first(self):
        return self._rows[0] if self._rows else None

    @property
    def rowcount(self):
        return self._count if hasattr(self, "_count") else 0


class _FakeConn:
    """Replay connection: (predicate, rows[, count]) pairs in order."""

    def __init__(self, script):
        self._script = script
        self.executed = []
        self.invalidated = False

    def exec_driver_sql(self, sql, params=None):
        self.executed.append((sql, params))
        for entry in self._script:
            if entry[0](sql, params):
                result = _Result(entry[1])
                if len(entry) > 2:
                    result._count = entry[2]
                return result
        raise AssertionError(f"unreplayed sql {sql!r}")

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass

    def invalidate(self):
        self.invalidated = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeEngine:
    def __init__(self, conn):
        self._conn = conn

    def connect(self):
        return self._conn


def _eq(fragment):
    return lambda sql, params: fragment in sql

def test_config_accepts_plan_b_sources():
    settings = _settings_for(
        "mysql+pymysql://u:p@localhost:3306/collab",
        legacy_database_url="mysql+pymysql://u:p@localhost:3306/b5",
        legacy_token_pepper=PEPPER,
        legacy_key_version=KEY_VERSION,
        identity_database_url="mysql+pymysql://u:p@localhost:3306/b48",
        identity_pepper=IDENTITY_PEPPER,
        identity_admin_token=ADMIN,
    )
    settings.validate()
    assert settings.legacy_key_version == KEY_VERSION
    assert PEPPER not in repr(settings)
    assert ADMIN not in repr(settings)


def test_config_requires_peppers_when_sources_are_set():
    with pytest.raises(RuntimeError):
        _settings_for(
            "mysql+pymysql://u:p@localhost:3306/collab",
            legacy_database_url="mysql+pymysql://u:p@localhost:3306/b5",
        ).validate()
    with pytest.raises(RuntimeError):
        _settings_for(
            "mysql+pymysql://u:p@localhost:3306/collab",
            identity_database_url="mysql+pymysql://u:p@localhost:3306/b48",
        ).validate()


def test_config_old_startup_unchanged():
    settings = _settings_for("mysql+pymysql://u:p@localhost:3306/collab")
    settings.validate()
    assert settings.legacy_database_url == ""
    assert settings.identity_database_url == ""
_REGISTERED = "SELECT grant_id, teacher_ref, key_version, expires_at, revoked_at "
_LOOKUP = "FROM `teacher_start_over_receipts`"


def test_identity_verify_unknown_and_valid(monkeypatch):
    monkeypatch.setattr(
        "app.collaboration.identity_preservation.digest_bearer_token",
        lambda token, pepper: "H" + token,
    )
    _patch_legacy_readonly(monkeypatch)
    conn = _FakeConn([(_eq(_REGISTERED), [])])
    assert verify_original_teacher(
        _FakeEngine(conn), credential="x", pepper=PEPPER
    ) is None


def test_identity_verify_valid_row(monkeypatch):
    monkeypatch.setattr(
        "app.collaboration.identity_preservation.digest_bearer_token",
        lambda token, pepper: "H" + token,
    )
    conn = _FakeConn([
        (_eq(_REGISTERED), [("g1", TEACHER_A, KEY_VERSION, None, None)]),
    ])
    facts = verify_original_teacher(
        _FakeEngine(conn), credential=CREDENTIAL, pepper=PEPPER
    )
    assert facts == {
        "grant_id": "g1",
        "teacher_ref": TEACHER_A,
        "key_version": KEY_VERSION,
    }


def test_identity_verify_revoked_and_expired(monkeypatch):
    monkeypatch.setattr(
        "app.collaboration.identity_preservation.digest_bearer_token",
        lambda token, pepper: "H" + token,
    )
    now = datetime(2026, 1, 1, 0, 0, 0)
    revoked_conn = _FakeConn([
        (_eq(_REGISTERED), [("g1", TEACHER_A, KEY_VERSION, None, now)]),
    ])
    assert verify_original_teacher(
        _FakeEngine(revoked_conn), credential=CREDENTIAL, pepper=PEPPER
    ) is None
    expired_conn = _FakeConn([
        (
            _eq(_REGISTERED),
            [("g1", TEACHER_A, KEY_VERSION, now - timedelta(days=1), None)],
        ),
    ])
    assert verify_original_teacher(
        _FakeEngine(expired_conn), credential=CREDENTIAL, pepper=PEPPER
    ) is None

def _patch_legacy_readonly(monkeypatch, state_name="headless_0014"):
    """Patch the three readonly probes used by lookup and verify paths."""

    monkeypatch.setattr(
        "app.collaboration.legacy._read_snapshot",
        lambda conn: {"tables": {}, "header": {"present": False, "rows": []},
                       "violations": [], "db_name": "k24ccprobe"},
    )
    monkeypatch.setattr(
        "app.collaboration.legacy.classify_collaboration_schema",
        lambda snapshot: type("S", (), {"name": state_name, "version": 14, "detail": None})(),
    )
    monkeypatch.setattr(
        "app.collaboration.legacy._find_orphans",
        lambda conn, version: [],
    )

def test_legacy_lookup_matches_only_exact_rows(monkeypatch):
    monkeypatch.setattr(
        "app.collaboration.legacy.digest_bearer_token",
        lambda token, pepper: "H" + token,
    )
    _patch_legacy_readonly(monkeypatch)
    stored = [("H" + PROOF_1, FINGERPRINT, {"revoked_tokens": 1})]
    conn = _FakeConn([(_eq(_LOOKUP), stored)])
    counts = lookup_legacy_receipt(
        _FakeEngine(conn),
        teacher_ref=TEACHER_A,
        request_id=REQUEST_1,
        request_fingerprint=FINGERPRINT,
        verify_token=PROOF_1,
        key_version=KEY_VERSION,
        token_pepper=PEPPER,
    )
    assert counts == {"revoked_tokens": 1}


def test_legacy_lookup_rejects_mismatched_inputs(monkeypatch):
    _patch_legacy_readonly(monkeypatch)
    monkeypatch.setattr(
        "app.collaboration.legacy.digest_bearer_token",
        lambda token, pepper: "H" + token,
    )
    base = dict(
        teacher_ref=TEACHER_A,
        request_id=REQUEST_1,
        request_fingerprint=FINGERPRINT,
        verify_token=PROOF_1,
        key_version=KEY_VERSION,
        token_pepper=PEPPER,
    )
    conn = _FakeEngine(_FakeConn([(_eq(_LOOKUP), [])]))
    assert lookup_legacy_receipt(conn, **base) is None
    assert lookup_legacy_receipt(
        conn, **{**base, "request_id": "not-a-uuid"}
    ) is None
    assert lookup_legacy_receipt(
        conn, **{**base, "key_version": ""}
    ) is None
    assert lookup_legacy_receipt(
        conn, **{**base, "verify_token": ""}
    ) is None


def test_allocate_rolls_canonical_ids_and_exhausts():
    class _BusySession:
        def get(self, model, ident):
            return object()

    with pytest.raises(CollaborationError):
        allocate_fresh_request_id(_BusySession(), None)

    class _FreeSession:
        def get(self, model, ident):
            return None

    allocated = allocate_fresh_request_id(_FreeSession(), None)
    assert allocated == str(uuid.UUID(allocated))

def test_upgrade_gates_refuse_before_any_write():
    engine = _FakeEngine(_FakeConn([]))
    with pytest.raises(CollaborationError) as stop:
        upgrade_to_0015(engine, engine, engine, stop_confirmed=False)
    assert stop.value.code == "LEGACY_UPGRADE_STOP_WRITE_REQUIRED"


def test_restore_refuses_same_identity():
    conn = _FakeConn([
        (_eq("SELECT @@server_uuid"), [("uuid-1",)]),
        (_eq("SELECT DATABASE()"), [("b5",)]),
        (_eq("SELECT @@server_uuid"), [("uuid-1",)]),
        (_eq("SELECT DATABASE()"), [("b5",)]),
    ])
    with pytest.raises(CollaborationError) as exc:
        restore_backup(_FakeEngine(conn), _FakeEngine(conn), version=14)
    assert exc.value.code == "LEGACY_RESTORE_SAME_DB"
    assert conn.executed[0][0] == "SELECT @@server_uuid"


def test_restore_invalidates_target_on_failure(monkeypatch):
    monkeypatch.setattr(
        "app.collaboration.legacy._identity",
        lambda conn: ("uuid-a", "b5"),
    )
    broken_source = _FakeConn([
        (_eq("SELECT DATABASE()"), [("b5",)]),
    ])
    broken_target = _FakeConn([
        (_eq("SELECT DATABASE()"), [("b6",)]),
    ])
    with pytest.raises(CollaborationError) as exc:
        restore_backup(
            _FakeEngine(broken_source), _FakeEngine(broken_target), version=14
        )
    assert exc.value.code == "LEGACY_RESTORE_SAME_DB"
    assert broken_target.invalidated is True
    assert broken_source.invalidated is False

def test_app_routes_disabled_without_sources():
    settings = _settings_for("mysql+pymysql://u:p@localhost:3306/collab")
    app = create_collaboration_app(settings)
    client = TestClient(app)
    response = client.get(
        f"/api/collaboration/legacy/start-over/{REQUEST_1}",
        headers={"X-KGM-Start-Over-Key-Version": KEY_VERSION},
    )
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "START_OVER_NOT_FOUND"
    admin = client.post(
        "/api/collaboration/identity-grants",
        json={"teacher_ref": TEACHER_A, "token": "t", "key_version": KEY_VERSION},
    )
    assert admin.status_code == 403
def test_real_install_backup_and_three_way_upgrade():
    source = _stage("zero")
    assert _classify(source).name == "headless_0014"
    backup = _stage("backup")
    outcome = _PIPELINE["backup_outcome"]
    assert outcome["ok"] is True
    assert outcome["route"] == "normal"
    assert outcome["legacy_rows"] == 0
    assert outcome["header_copied"] is False
    assert _classify(backup).name == "headless_0014"
    target = _stage("upgrade")
    upgrade_outcome = _PIPELINE["upgrade_outcome"]
    assert upgrade_outcome["ok"] is True
    assert upgrade_outcome["route"] == "normal"
    assert upgrade_outcome["source_rows"] == 0
    assert _classify(target).name == "current_0015"
    assert _classify(source).name == "headless_0014"
    with source.connect() as conn:
        after = _rows_backup_digest(conn, 14)
    assert after == _PIPELINE["zero_digest"]


def _classify(engine):
    with engine.connect() as conn:
        return classify_collaboration_schema(_read_snapshot(conn))


def test_real_cold_start_on_target():
    target = _stage("upgrade")
    settings = _settings_for(_target_url())
    service = build_collaboration_service(settings)
    try:
        assert service.state.name == "current_0015"
    finally:
        service.shutdown()

def test_real_source_samples_and_readonly_lookups():
    engine = _stage("samples")
    counts = census_0014(engine)
    assert counts == {"ok": True, "legacy_rows": 4}
    own = lookup_legacy_receipt(
        engine,
        teacher_ref=TEACHER_B,
        request_id=REQUEST_2,
        request_fingerprint=FINGERPRINT,
        verify_token=PROOF_2,
        key_version=KEY_VERSION,
        token_pepper=PEPPER,
    )
    assert own == {"removed_memberships": 2}
    foreign = lookup_legacy_receipt(
        engine,
        teacher_ref=TEACHER_A,
        request_id=REQUEST_2,
        request_fingerprint=FINGERPRINT,
        verify_token=PROOF_2,
        key_version=KEY_VERSION,
        token_pepper=PEPPER,
    )
    assert foreign is None
    wrong = lookup_legacy_receipt(
        engine,
        teacher_ref=TEACHER_B,
        request_id=REQUEST_2,
        request_fingerprint=FINGERPRINT,
        verify_token=PROOF_1,
        key_version=KEY_VERSION,
        token_pepper=PEPPER,
    )
    assert wrong is None
    wrong_fp = lookup_legacy_receipt(
        engine,
        teacher_ref=TEACHER_C,
        request_id=REQUEST_2,
        request_fingerprint=FINGERPRINT,
        verify_token=PROOF_2,
        key_version=KEY_VERSION,
        token_pepper=PEPPER,
    )
    assert wrong_fp is None

def test_real_upgrade_refused_after_samples_source_unchanged():
    source = _stage("samples")
    digest = _digest_of(source, 14)
    backup = _stage("backup")
    backup_digest = _digest_of(backup, 14)
    target = _stage("upgrade")
    with pytest.raises(CollaborationError) as exc:
        upgrade_to_0015(source, backup, target, stop_confirmed=True)
    assert exc.value.code == "LEGACY_TARGET_NOT_EMPTY"
    with source.connect() as conn:
        assert _rows_backup_digest(conn, 14) == digest
    with backup.connect() as conn:
        assert _rows_backup_digest(conn, 14) == backup_digest

def test_real_identity_source_independent_of_account():
    identity = _stage("identity")
    legacy = _stage("samples")
    grant_id = issue_grant(
        identity,
        teacher_ref=TEACHER_A,
        token=CREDENTIAL,
        key_version=KEY_VERSION,
        pepper=IDENTITY_PEPPER,
    )
    assert grant_id == str(uuid.UUID(grant_id))
    facts = verify_original_teacher(
        identity, credential=CREDENTIAL, pepper=IDENTITY_PEPPER
    )
    assert facts["teacher_ref"] == TEACHER_A
    # Teacher A was built absent from teachers table in the sample:
    # the receipt exists but the account was already reset away.
    facts = verify_original_teacher(
        identity, credential=CREDENTIAL, pepper=IDENTITY_PEPPER
    )
    assert facts["teacher_ref"] == TEACHER_A
    counts = lookup_legacy_receipt(
        legacy,
        teacher_ref=TEACHER_A,
        request_id=REQUEST_1,
        request_fingerprint=FINGERPRINT,
        verify_token=PROOF_1,
        key_version=KEY_VERSION,
        token_pepper=PEPPER,
    )
    assert counts["revoked_tokens"] == 1
    second = issue_grant(
        identity,
        teacher_ref=TEACHER_A,
        token=CREDENTIAL + "-second",
        key_version=KEY_VERSION,
        pepper=IDENTITY_PEPPER,
    )
    assert revoke_grant(identity, grant_id=second) is True
    assert verify_original_teacher(
        identity, credential=CREDENTIAL + "-second", pepper=IDENTITY_PEPPER
    ) is None
    assert verify_original_teacher(
        identity, credential=CREDENTIAL, pepper=IDENTITY_PEPPER
    ) is not None

def test_real_route_roundtrip_and_refusals():
    _stage("identity")
    legacy = _stage("samples")
    target = _stage("upgrade")
    settings = _settings_for(
        _target_url(),
        legacy_database_url=_zero_url(),
        legacy_token_pepper=PEPPER,
        legacy_key_version=KEY_VERSION,
        identity_database_url=_identity_url(),
        identity_pepper=IDENTITY_PEPPER,
        identity_admin_token=ADMIN,
    )
    client = TestClient(create_collaboration_app(settings))
    headers = {
        "X-KGM-Identity-Vault-Credential": CREDENTIAL,
        "X-KGM-Start-Over-Fingerprint": FINGERPRINT,
        "X-KGM-Start-Over-Verify": PROOF_1,
        "X-KGM-Start-Over-Key-Version": KEY_VERSION,
    }
    ok = client.get(
        f"/api/collaboration/legacy/start-over/{REQUEST_1}", headers=headers
    )
    assert ok.status_code == 200
    assert ok.json()["request_id"] == REQUEST_1
    assert ok.json()["revoked_tokens"] == 1
    body = ok.json()
    assert body["request_id"] == REQUEST_1
    assert body["revoked_tokens"] == 1
    for mutate in (
        {"X-KGM-Identity-Vault-Credential": "wrong-credential"},
        {"X-KGM-Start-Over-Fingerprint": OTHER_FP},
        {"X-KGM-Start-Over-Verify": PROOF_2},
        {"X-KGM-Start-Over-Key-Version": "0014-legacy-v2"},
    ):
        response = client.get(
            f"/api/collaboration/legacy/start-over/{REQUEST_1}",
            headers={**headers, **mutate},
        )
        assert response.status_code == 404
    foreign = client.get(
        f"/api/collaboration/legacy/start-over/{REQUEST_2}",
        headers={
            "X-KGM-Identity-Vault-Credential": CREDENTIAL,
            "X-KGM-Start-Over-Fingerprint": FINGERPRINT,
            "X-KGM-Start-Over-Verify": PROOF_2,
            "X-KGM-Start-Over-Key-Version": KEY_VERSION,
        },
    )
    assert foreign.status_code == 404

def test_real_route_admin_issue_duplicate_revoke():
    _stage("identity")
    _stage("samples")
    _stage("upgrade")
    settings = _settings_for(
        _target_url(),
        legacy_database_url=_zero_url(),
        legacy_token_pepper=PEPPER,
        legacy_key_version=KEY_VERSION,
        identity_database_url=_identity_url(),
        identity_pepper=IDENTITY_PEPPER,
        identity_admin_token=ADMIN,
    )
    client = TestClient(create_collaboration_app(settings))
    denied = client.post(
        "/api/collaboration/identity-grants",
        json={"teacher_ref": TEACHER_B, "token": "vault-token-B",
              "key_version": KEY_VERSION},
    )
    assert denied.status_code == 403
    issued = client.post(
        "/api/collaboration/identity-grants",
        json={"teacher_ref": TEACHER_B, "token": "vault-token-B-unique",
              "key_version": KEY_VERSION},
        headers={"X-KGM-Identity-Admin": ADMIN},
    )
    assert issued.status_code == 201
    grant_id = issued.json()["grant_id"]
    duplicate = client.post(
        "/api/collaboration/identity-grants",
        json={"teacher_ref": TEACHER_B, "token": "vault-token-B-unique",
              "key_version": KEY_VERSION},
        headers={"X-KGM-Identity-Admin": ADMIN},
    )
    assert duplicate.status_code == 409
    revoked = client.post(
        f"/api/collaboration/identity-grants/{grant_id}/revoke",
        headers={"X-KGM-Identity-Admin": ADMIN},
    )
    assert revoked.status_code == 200
    assert revoked.json() == {"revoked": True}

def test_real_allocate_and_legacy_collision():
    target = _stage("upgrade")
    legacy = _stage("samples")
    settings = _settings_for(
        _target_url(),
        legacy_database_url=_zero_url(),
        legacy_token_pepper=PEPPER,
        legacy_key_version=KEY_VERSION,
    )
    client = TestClient(create_collaboration_app(settings))
    engine = create_collaboration_engine(settings)
    session = sessionmaker(engine)()
    try:
        school = School(name="check-school")
        session.add(school)
        session.flush()
        teacher = Teacher(school_id=school.id, display_name="allocate-check")
        session.add(teacher)
        session.flush()
        token = TeacherToken(teacher_id=teacher.id, token_hash=digest_bearer_token("allocate-bearer", PEPPER))
        session.add(token)
        session.commit()
    finally:
        session.close()
    headers = {"Authorization": "bearer allocate-bearer"}
    allocated = client.post(
        "/api/collaboration/me/start-over/request-id", headers=headers
    )
    assert allocated.status_code == 200
    request_id = allocated.json()["request_id"]
    assert request_id == str(uuid.UUID(request_id))
    assert legacy_id_taken(legacy, request_id) is False
    collision = client.post(
        "/api/collaboration/me/start-over",
        json={},
        headers={
            **headers,
            "X-KGM-Start-Over-Request": REQUEST_1,
            "X-KGM-Start-Over-Verify": PROOF_1,
        },
    )
    assert collision.status_code == 409
    assert (
        collision.json()["error"]["code"] == "START_OVER_REQUEST_COLLISION"
    )

def test_real_start_over_mismatch_and_idempotent_claim():
    target = _stage("upgrade")
    settings = _settings_for(_target_url())
    engine = create_collaboration_engine(settings)
    session = sessionmaker(engine, autoflush=False, expire_on_commit=False)()
    try:
        school = School(name="claim-school")
        session.add(school)
        session.flush()
        teacher = Teacher(school_id=school.id, display_name="claim-check")
        session.add(teacher)
        session.flush()
        request_id = str(uuid.uuid4())
        token_id = uuid.uuid4()
        stored_counts = {"removed_memberships": 3}
        session.add(
            StartOverReceipt(
                request_id=request_id,
                verify_hash=digest_bearer_token("claim-proof", PEPPER),
                result_json=stored_counts,
            )
        )
        session.commit()
        from app.collaboration.security import TeacherPrincipal
        principal = TeacherPrincipal(
            teacher_id=teacher.id,
            school_id=school.id,
            display_name=teacher.display_name,
            school_name=school.name,
            token_id=uuid.uuid4(),
        )
        counts = start_over(
            session,
            principal,
            request_id=uuid.UUID(request_id),
            verify_hash=digest_bearer_token("claim-proof", PEPPER),
        )
        session.commit()
        assert counts == stored_counts
        alive = session.get(Teacher, teacher.id)
        assert alive is not None and alive.deleted_at is None
        session.rollback()
        with pytest.raises(CollaborationError) as exc:
            start_over(
                session,
                principal,
                request_id=uuid.UUID(request_id),
                verify_hash=digest_bearer_token("other-proof", PEPPER),
            )
        assert exc.value.code == "START_OVER_REQUEST_MISMATCH"
        session.rollback()
        alive = session.get(Teacher, teacher.id)
        assert alive is not None and alive.deleted_at is None
    finally:
        session.close()
        engine.dispose()