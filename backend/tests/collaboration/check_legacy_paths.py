"""Standalone plan-B drill across the dedicated b-pool (Linux only).

Not collected by pytest.  The Linux guard imports this module and calls
``run(url, workdir)`` where ``url`` is this module's own ``url(n, read,
other)`` callable and ``workdir`` is a dedicated absolute Path.  The
bindings live in ``KGM_LEGACY_BINDINGS_FILE`` (JSON with master,
master_ro, other and other_ro socket paths plus accounts); they are read
at runtime, never printed and never logged.  Nothing spawns commands,
crosses roots or clears a used database.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.collaboration.config import CollaborationSettings
import uuid
from app.collaboration.models import School, Teacher, TeacherToken
from app.collaboration.drill import (
    _REGISTER_LOCK,
    _rows_backup_digest,
    _REGISTER_LOCK_TIMEOUT,
    census_0014,
)
from app.collaboration.identity_preservation import (
    ensure_identity_schema,
    issue_grant,
    revoke_grant,
    verify_original_teacher,
)
from app.collaboration.legacy import (
    allocate_fresh_request_id,
    install_collaboration,
    legacy_id_taken,
    lookup_legacy_receipt,
    restore_backup,
    upgrade_to_0015,
)
from app.collaboration.lifecycle import build_collaboration_service
from app.collaboration.app import create_collaboration_app
from app.collaboration.errors import CollaborationError
from app.collaboration.schema import classify_collaboration_schema
from app.collaboration.start_over import start_over
try:
    from starlette.testclient import TestClient
except (ImportError, RuntimeError):
    TestClient = None

PEPPER = "check-pepper-0123456789abcdef0123456789abcdef"
VAULT_PEPPER = "check-vault-pepper-0123456789abcdef0123456789ab"
ADMIN = "check-admin-token-0123456789abcdef0123456789abcdef"
KEY_VERSION = "0014-legacy-v1"
_BINDINGS: dict | None = None
_RESERVATIONS = (
    "b17..b26 business upgrade, interruption, concurrent drift re-checked externally",
    "b29 and b41..b47 retained lookup and identity reset re-checked externally",
)


def _load_bindings() -> dict:
    global _BINDINGS
    if _BINDINGS is None:
        path = os.environ.get("KGM_LEGACY_BINDINGS_FILE", "").strip()
        if not path:
            raise RuntimeError("KGM_LEGACY_BINDINGS_FILE is required")
        _BINDINGS = json.loads(Path(path).read_text(encoding="utf-8"))
    return _BINDINGS


def url(n: int, read: bool = False, other: bool = False):
    """SQLAlchemy URL for one dedicated database over the private socket.

    n ranges over 1..48 on the master pool; other=True addresses the same
    name on the second instance (names 1..4 exist there).  read=True
    selects the SELECT-only account.  The URL object is returned without
    ever being printed.
    """

    bindings = _load_bindings()
    if other:
        if not 1 <= n <= 4:
            raise ValueError("the second instance only carries names 1..4")
        entry = bindings["other"] if not read else bindings["other_ro"]
    else:
        entry = bindings["master"] if not read else bindings["master_ro"]
    from sqlalchemy.engine import URL
    return URL.create(
        "mysql+pymysql",
        username=entry["user"],
        password=entry["password"],
        host="localhost",
        database=f"b{n}",
        query={"unix_socket": entry["socket"]},
    )


def _engine(n: int, read: bool = False, other: bool = False):
    return create_engine(url(n, read=read, other=other), pool_pre_ping=True)


def _settings_for(n: int, **extra) -> CollaborationSettings:
    values = {
        "database_url": url(n).render_as_string(hide_password=False),
        "token_pepper": PEPPER,
        "preview_secret": "check-preview-0123456789abcdef0123456789abcdef",
    }
    values.update(extra)
    return CollaborationSettings(**values)
# Dedicated role map (never cleared, never rebuilt):
#   b1  empty install of 0001..0015 + cold start      b2  zero-receipt 0014
#   b3  independent backup of b2                      b4  upgrade target
#   b5  single legacy receipt + identity grant        b6  restore of b5
#   b7  two teachers one request id                   b8  restore of b7
#   b9  mixed legacy sample                           b10 restore of b9
#   b11 0001..0013 only (missing receipts table)      b13 header only
#   b14 drifted source (backup b35, refused target b36)
#   b15 structurally drifted source (backup b37, refused target b38)
#   b16 concurrent registration window                b27 acquire-lock lost answer
#   b28 commit lost answer over a size-1 pool         b30..b33 service id paths
#   b34..b40 route refusal matrix                     b48 preserved identity source

def _install(engine, *, to_version: int, with_header: bool = True):
    install_collaboration(engine, to_version=to_version, with_header=with_header)


def _insert_receipts(engine, rows) -> None:
    with engine.begin() as conn:
        q = conn.exec_driver_sql
        q("SET FOREIGN_KEY_CHECKS=0")
        q(
            "INSERT INTO schools (id, name) VALUES (%s, %s)",
            ("1" * 32, "check-school"),
        )
        seen = set()
        for teacher, request, fingerprint, proof, counts in rows:
            if teacher not in seen:
                q(
                    "INSERT INTO teachers (id, school_id, display_name) "
                    "VALUES (%s, %s, %s)",
                    (teacher, "1" * 32, "T-" + teacher[:4]),
                )
                seen.add(teacher)
            q(
                "INSERT INTO teacher_start_over_receipts "
                "(teacher_id, request_id, request_fingerprint, verify_hash, "
                "result_json) VALUES (%s, %s, %s, %s, %s)",
                (
                    teacher, request, fingerprint,
                    _digest(proof, PEPPER), json.dumps(counts),
                ),
            )
        q("SET FOREIGN_KEY_CHECKS=1")

def _digest(token: str, pepper: str) -> str:
    from app.collaboration.security import digest_bearer_token
    return digest_bearer_token(token, pepper)


def _install_early_only(engine) -> None:
    """Build frozen 0001..0013 only, no 0014 or 0015 shapes."""

    from app.collaboration.legacy import _apply_early
    from app.collaboration.drill import _verify_frozen_sql
    _verify_frozen_sql()
    with engine.connect() as conn:
        _apply_early(conn)
        conn.commit()


def _classify(engine):
    from app.collaboration.schema import _read_snapshot
    with engine.connect() as conn:
        return classify_collaboration_schema(_read_snapshot(conn))


class _Recorder:
    def __init__(self, workdir: Path):
        self._path = workdir / "legacy_paths.jsonl"
        self.items: list[dict] = []
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, item: str, verdict: str, **detail) -> None:
        entry = {"item": item, "verdict": verdict, **detail}
        self.items.append(entry)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def expect_refusal(self, item: str, action, **detail) -> None:
        try:
            action()
        except CollaborationError as exc:
            self.record(item, "refused-as-expected", code=exc.code, **detail)
            return
        raise AssertionError(f"{item} was not refused")

    def expect_ok(self, item: str, action, **detail) -> dict:
        outcome = action()
        self.record(item, "ok", **detail)
        return outcome

def _item_install_and_cold_start(rec: _Recorder) -> None:
    engine = _engine(1)
    _install(engine, to_version=15)
    from app.collaboration.schema import _read_snapshot
    with engine.connect() as conn:
        snapshot = _read_snapshot(conn)
        tables = sorted(snapshot["tables"])
        assert len(tables) == 26
        assert "start_over_receipts" in tables
        assert "collaboration_schema_migrations" in tables
        rows = conn.exec_driver_sql(
            "SELECT COUNT(*) FROM `start_over_receipts`"
        ).scalar()
        header = conn.exec_driver_sql(
            "SELECT COUNT(*) FROM `collaboration_schema_migrations`"
        ).scalar()
    assert rows == 0
    assert header == 1
    rec.record("b1-install", "ok", tables=26, receipts=0, header=1)
    state = _classify(engine)
    assert state.name == "current_0015"
    header_rows = _header_rows(engine)
    assert len(header_rows) == 1
    assert header_rows[0][3] == url(1).database
    settings = _settings_for(1)
    service = build_collaboration_service(settings)
    try:
        assert service.state.name == "current_0015"
    finally:
        service.shutdown()
    rec.record("b1-cold-start", "ok")


def _item_zero_receipt_restore_upgrade(rec: _Recorder) -> None:
    source = _engine(2)
    _install(source, to_version=14, with_header=True)
    assert census_0014(source)["legacy_rows"] == 0
    before = _rows_backup_digest_conn(source, 14)
    backup = _engine(3)
    restored = restore_backup(source, backup, version=14)
    assert restored["route"] == "normal"
    rec.record("b2-restore-b3", "ok", digest=restored["digest"][:16], route="normal")
    header_rows = _header_rows(backup)
    assert len(header_rows) == 1
    assert header_rows[0][3] == url(2).database
    target = _engine(4)
    outcome = upgrade_to_0015(source, backup, target, stop_confirmed=True)
    assert outcome["ok"] is True
    assert outcome["route"] == "normal"
    assert outcome["source_rows"] == 0
    assert _classify(target).name == "current_0015"
    assert _classify(source).name == "legacy_0014"
    assert _rows_backup_digest_conn(source, 14) == before
    header_rows = _header_rows(target)
    assert len(header_rows) == 1
    assert header_rows[0][3] == url(4).database
    settings = _settings_for(4)
    service = build_collaboration_service(settings)
    try:
        assert service.state.name == "current_0015"
    finally:
        service.shutdown()
    rec.record("b4-upgrade-cold-start", "ok", source_untouched=True)


def _header_rows(engine):
    from app.collaboration.schema import HEADER_TABLE
    with engine.connect() as conn:
        return conn.exec_driver_sql(f"SELECT * FROM `{HEADER_TABLE}`").all()

def _rows_backup_digest_conn(engine, version):
    with engine.connect() as conn:
        return _rows_backup_digest(conn, version)

def _item_retained_lookup(rec: _Recorder) -> None:
    source = _engine(5)
    _install(source, to_version=14, with_header=True)
    teacher = "a" * 32
    request = "0b100000-0000-0000-0000-00000000000a"
    _insert_receipts(source, [
        (teacher, request, "f" * 64, "check-proof-A", {"revoked_tokens": 1}),
    ])
    assert census_0014(source)["legacy_rows"] == 1
    identity = _engine(48)
    ensure_identity_schema(identity)
    issue_grant(
        identity, teacher_ref=teacher, token="vault-cred-A",
        key_version=KEY_VERSION, pepper=VAULT_PEPPER,
    )
    facts = verify_original_teacher(
        identity, credential="vault-cred-A", pepper=VAULT_PEPPER
    )
    assert facts["teacher_ref"] == teacher
    # Also issue a second, independent credential for revocation testing
    issue_grant(
        identity, teacher_ref=teacher, token="vault-cred-A-revoke",
        key_version=KEY_VERSION, pepper=VAULT_PEPPER,
    )
    target = _engine(6)
    outcome = restore_backup(source, target, version=14)
    assert outcome["route"] == "readonly"
    assert outcome["header_copied"] is True
    state6 = _classify(target)
    assert state6.name == "invalid_header"
    if state6.version != 14:
        raise AssertionError("b6 header version drifted")
    header_rows = _header_rows(target)
    assert len(header_rows) == 1
    # The copied header row keeps the original database name verbatim.
    assert header_rows[0][3] == url(5).database
    # The lookup is served from the b5 source through its SELECT-only
    # account, never against the drifted header of the restored copy.
    counts = lookup_legacy_receipt(
        _engine(5, read=True),
        teacher_ref=teacher,
        request_id=request,
        request_fingerprint="f" * 64,
        verify_token="check-proof-A",
        key_version=KEY_VERSION,
        token_pepper=PEPPER,
    )
    assert counts == {"revoked_tokens": 1}
    # The write account of b6 carries the invalid header itself: a cold
    # service build against it is refused, only the SELECT account lookup
    # remains trustworthy.  The lifecycle wraps the refusal.
    from app.collaboration.lifecycle import ServiceStartError
    try:
        build_collaboration_service(_settings_for(6))
        raise AssertionError("b6 write account cold start was not refused")
    except ServiceStartError as exc:
        rec.record(
            "b6-write-account-cold-start-refused",
            "refused-as-expected",
            code=getattr(exc, "code", type(exc).__name__),
        )
    before = _rows_backup_digest_conn(source, 14)
    refused_target = _engine(33)
    rec.expect_refusal(
        "b5-upgrade-refused-source-untouched",
        lambda: upgrade_to_0015(source, target, refused_target, stop_confirmed=True),
    )
    assert _classify(refused_target).name == "empty"
    assert _rows_backup_digest_conn(source, 14) == before
    rec.record("b5-restore-b6-readonly-lookup", "ok", legacy_rows=1)

def _item_two_teachers_same_request(rec: _Recorder) -> None:
    source = _engine(7)
    _install(source, to_version=14, with_header=True)
    request = "0b200000-0000-0000-0000-00000000000b"
    _insert_receipts(source, [
        ("b" * 32, request, "f" * 64, "check-proof-B", {"removed_memberships": 1}),
        ("c" * 32, request, "e" * 64, "check-proof-C", {"removed_memberships": 2}),
    ])
    assert census_0014(source)["legacy_rows"] == 2
    for teacher, proof, fingerprint, expected in (
        ("b" * 32, "check-proof-B", "f" * 64, {"removed_memberships": 1}),
        ("c" * 32, "check-proof-C", "e" * 64, {"removed_memberships": 2}),
    ):
        counts = lookup_legacy_receipt(
            source, teacher_ref=teacher, request_id=request,
            request_fingerprint=fingerprint, verify_token=proof,
            key_version=KEY_VERSION, token_pepper=PEPPER,
        )
        assert counts == expected
    cross = lookup_legacy_receipt(
        source, teacher_ref="b" * 32, request_id=request,
        request_fingerprint="e" * 64, verify_token="check-proof-B",
        key_version=KEY_VERSION, token_pepper=PEPPER,
    )
    assert cross is None
    target = _engine(8)
    outcome = restore_backup(source, target, version=14)
    assert outcome["route"] == "readonly"
    rec.record("b7-b8-two-teachers-same-id", "ok")


def _item_mixed_sample(rec: _Recorder) -> None:
    source = _engine(9)
    _install(source, to_version=14, with_header=True)
    _insert_receipts(source, [
        ("d" * 32, "0b300000-0000-0000-0000-00000000000c",
         "f" * 64, "check-proof-D", {"revoked_tokens": 2}),
        ("e" * 32, "0b400000-0000-0000-0000-00000000000d",
         "e" * 64, "check-proof-E", {"detached_library_activities": 1}),
        ("f" * 32, "0b400000-0000-0000-0000-00000000000d",
         "e" * 64, "check-proof-F", {"detached_library_activities": 1}),
    ])
    assert census_0014(source)["legacy_rows"] == 3
    target = _engine(10)
    outcome = restore_backup(source, target, version=14)
    assert outcome["route"] == "readonly"
    rec.record("b9-b10-mixed-restore", "ok", legacy_rows=3)

def _item_missing_table_and_identities(rec: _Recorder) -> None:
    missing = _engine(11)
    _install_early_only(missing)
    from app.collaboration.drill import DrillError
    try:
        census_0014(missing)
        raise AssertionError("b11 census missing table was not refused")
    except (CollaborationError, DrillError) as exc:
        rec.record(
            "b11-census-missing-table", "refused-as-expected",
            code=getattr(exc, "code", type(exc).__name__),
        )
    same_db_a = _engine(5)
    same_db_b = _engine(5, read=True)
    rec.expect_refusal(
        "b12-same-db-two-connections",
        lambda: restore_backup(same_db_a, same_db_b, version=14),
    )

def _item_cross_instance_same_name_reconciles(rec: _Recorder) -> None:
    other = _engine(1, other=True)
    source = _engine(1)
    with source.connect() as conn:
        name = conn.exec_driver_sql("SELECT DATABASE()").scalar()
    assert name == url(1).database
    outcome = restore_backup(source, other, version=15)
    assert outcome["ok"] is True
    rec.record(
        "cross-instance-same-name", "ok",
        reconciled=True, name=str(name),
    )

def _item_header_only_and_drifts(rec: _Recorder) -> None:
    header_only = _engine(13)
    with header_only.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS collaboration_schema_migrations ("
            "version INT NOT NULL, name VARCHAR(255) NOT NULL, "
            "checksum CHAR(64) NOT NULL, db_name VARCHAR(255) NOT NULL, "
            "applied_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6), "
            "PRIMARY KEY (version)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 "
            "COLLATE=utf8mb4_0900_ai_ci"
        )
    assert _classify(header_only).name == "partial_ddl"
    settings = _settings_for(13)
    refused = False
    try:
        build_collaboration_service(settings)
    except Exception:
        refused = True
    assert refused
    rec.expect_refusal(
        "b13-header-only-install-refused",
        lambda: install_collaboration(
            header_only, to_version=15, with_header=True
        ),
    )
    rec.expect_refusal(
        "b13-header-only-upgrade-refused",
        lambda: upgrade_to_0015(
            header_only, header_only, _engine(12), stop_confirmed=True
        ),
    )
    drifted = _engine(14)
    _install(drifted, to_version=14, with_header=False)
    backup = _engine(35)
    restore_backup(drifted, backup, version=14)
    # Drift is created in the source only, after the backup exists: one
    # synthetic schools row appears on the drifted source.
    with drifted.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO `schools` (id, name) VALUES (%s, %s)",
            ("d" * 32, "b14-drift-school"),
        )
    refused_target = _engine(36)
    rec.expect_refusal(
        "b14-data-drift-upgrade-refused",
        lambda: upgrade_to_0015(drifted, backup, refused_target, stop_confirmed=True),
    )
    assert _classify(refused_target).name == "empty"


def _item_structure_drift_and_concurrency(rec: _Recorder) -> None:
    drifted = _engine(15)
    _install(drifted, to_version=14, with_header=False)
    backup = _engine(37)
    restore_backup(drifted, backup, version=14)
    with drifted.begin() as conn:
        conn.exec_driver_sql(
            "CREATE INDEX ix_drift_schools ON schools (name(191))"
        )
    refused_target = _engine(38)
    rec.expect_refusal(
        "b15-structure-drift-upgrade-refused",
        lambda: upgrade_to_0015(drifted, backup, refused_target, stop_confirmed=True),
    )
    assert _classify(refused_target).name == "empty"
    locked = _engine(16)
    _install(locked, to_version=14, with_header=False)
    backup16 = _engine(12)
    restore_backup(locked, backup16, version=14)
    holder = create_engine(url(16, read=False), pool_pre_ping=True)
    with holder.connect() as conn:
        assert conn.exec_driver_sql(
            f"SELECT GET_LOCK({_REGISTER_LOCK!r}, 10)"
        ).scalar() == 1
        outcomes: list = []
        barrier = threading.Barrier(2)

        def attempt():
            barrier.wait()
            try:
                source = create_engine(url(16), pool_pre_ping=True)
                own_backup = create_engine(url(12), pool_pre_ping=True)
                target = create_engine(url(39), pool_pre_ping=True)
                upgrade_to_0015(source, own_backup, target, stop_confirmed=True)
                outcomes.append("upgraded")
            except CollaborationError as exc:
                outcomes.append(exc.code)
            except Exception as exc:
                outcomes.append(type(exc).__name__)

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        conn.exec_driver_sql(f"SELECT RELEASE_LOCK({_REGISTER_LOCK!r})")
    assert "upgraded" not in outcomes
    assert outcomes.count("LEGACY_REGISTER_LOCKED") == 2
    from app.collaboration.schema import _read_snapshot
    with create_engine(url(39), pool_pre_ping=True).connect() as probe:
        tables = _read_snapshot(probe)["tables"]
    assert tables == {}
    rec.record("b16-concurrent-upgrade", "ok", outcomes=str(outcomes))

def _item_lost_answers(rec: _Recorder) -> None:
    # b27: a cursor hook raises a unique RuntimeError right after the
    # GET_LOCK cursor executed successfully.  The installer must leave the
    # database empty and never swallow the original error.
    b27 = _engine(27)
    marker = "b27-lost-GET_LOCK-answer"

    def b27_hook(conn, cursor, statement, parameters, context, executemany):
        if "GET_LOCK" in statement:
            raise RuntimeError(marker)
        return None

    from sqlalchemy import event
    event.listen(b27, "after_cursor_execute", b27_hook)
    try:
        try:
            install_collaboration(b27, to_version=15)
            raise AssertionError("b27 install unexpectedly succeeded")
        except RuntimeError as exc:
            assert marker in str(exc), str(exc)
        state27 = _classify(b27)
        assert state27.name == "empty"
        assert b27.pool.checkedout() == 0
        probe = create_engine(url(27), pool_pre_ping=True)
        with probe.connect() as conn:
            free = conn.exec_driver_sql(
                f"SELECT IS_FREE_LOCK({_REGISTER_LOCK!r})"
            ).scalar()
        assert free == 1
        rec.record(
            "b27-lost-lock-answer", "ok",
            state=state27.name, lock_free=int(free),
        )
    finally:
        event.remove(b27, "after_cursor_execute", b27_hook)
    # b28: a size-1 pool whose do_commit raises a unique RuntimeError once
    # after the header INSERT commit actually succeeded.
    b28 = create_engine(url(28), pool_pre_ping=False, pool_size=1, max_overflow=0)
    armed = {"inserted": False, "fired": False}

    def b28_hook(conn, cursor, statement, parameters, context, executemany):
        if "INSERT INTO `collaboration_schema_migrations`" in statement:
            armed["inserted"] = True
        return None

    from sqlalchemy import event as _event
    _event.listen(b28, "after_cursor_execute", b28_hook)

    def b28_commit(connection):
        original_commit(connection)
        if armed["inserted"] and not armed["fired"]:
            armed["fired"] = True
            raise RuntimeError("b28-lost-commit-answer")

    original_commit = b28.dialect.do_commit
    b28.dialect.do_commit = b28_commit
    try:
        try:
            install_collaboration(b28, to_version=15)
            raise AssertionError("b28 install unexpectedly succeeded")
        except RuntimeError as exc:
            assert "b28-lost-commit-answer" in str(exc), str(exc)
        assert armed["fired"] is True
        assert b28.pool.checkedout() == 0
        fresh = create_engine(url(28), pool_pre_ping=True)
        with fresh.connect() as conn:
            free = conn.exec_driver_sql(
                f"SELECT IS_FREE_LOCK({_REGISTER_LOCK!r})"
            ).scalar()
            assert free == 1
            rows = conn.exec_driver_sql(
                "SELECT COUNT(*) FROM `collaboration_schema_migrations`"
            ).scalar()
            assert rows == 1
        service = build_collaboration_service(_settings_for(28))
        try:
            assert service.state.name == "current_0015"
        finally:
            service.shutdown()
        rec.record(
            "b28-commit-lost-answer", "ok",
            header_rows=int(rows), lock_free=int(free),
        )
    finally:
        _event.remove(b28, "after_cursor_execute", b28_hook)
        b28.dialect.do_commit = original_commit
    for reserved in _RESERVATIONS:
        rec.record("reserved-external", "note", detail=reserved)


def _item_service_id_paths(rec: _Recorder) -> None:
    settings = _settings_for(
        4,
        legacy_database_url=url(5, read=True).render_as_string(hide_password=False),
        legacy_token_pepper=PEPPER,
        legacy_key_version=KEY_VERSION,
        identity_database_url=url(48).render_as_string(hide_password=False),
        identity_pepper=VAULT_PEPPER,
        identity_admin_token=ADMIN,
    )
    client = TestClient(create_collaboration_app(settings))
    engine = create_engine(url(4), pool_pre_ping=True)
    session = sessionmaker(engine, autoflush=False, expire_on_commit=False)()
    try:
        school = School(name="check-school")
        session.add(school)
        session.flush()
        teacher = Teacher(school_id=school.id, display_name="check-teacher")
        session.add(teacher)
        session.flush()
        token = TeacherToken(
            teacher_id=teacher.id,
            token_hash=_digest("check-bearer", PEPPER),
        )
        session.add(token)
        session.commit()
    finally:
        session.close()
    headers = {"Authorization": "bearer check-bearer"}
    allocated = client.post(
        "/api/collaboration/me/start-over/request-id", headers=headers
    )
    assert allocated.status_code == 200
    fresh = allocated.json()["request_id"]
    assert legacy_id_taken(
        create_engine(url(5, read=True), pool_pre_ping=True), fresh
    ) is False
    reset = client.post(
        "/api/collaboration/me/start-over",
        json={},
        headers={
            **headers,
            "X-KGM-Start-Over-Request": fresh,
            "X-KGM-Start-Over-Verify": "check-startover-proof",
        },
    )
    assert reset.status_code == 200
    rec.record("b30-allocated-id-reset", "ok", request_id=fresh)


def _item_route_refusal_matrix(rec: _Recorder) -> None:
    settings = _settings_for(
        4,
        legacy_database_url=url(5, read=True).render_as_string(hide_password=False),
        legacy_token_pepper=PEPPER,
        legacy_key_version=KEY_VERSION,
        identity_database_url=url(48).render_as_string(hide_password=False),
        identity_pepper=VAULT_PEPPER,
        identity_admin_token=ADMIN,
    )
    client = TestClient(create_collaboration_app(settings))
    base = {
        "X-KGM-Identity-Vault-Credential": "vault-cred-A",
        "X-KGM-Start-Over-Fingerprint": "f" * 64,
        "X-KGM-Start-Over-Verify": "check-proof-A",
        "X-KGM-Start-Over-Key-Version": KEY_VERSION,
    }
    request_id = "0b100000-0000-0000-0000-00000000000a"
    ok = client.get(
        f"/api/collaboration/legacy/start-over/{request_id}", headers=base
    )
    assert ok.status_code == 200
    assert ok.json()["revoked_tokens"] == 1
    cases = {
        "b34-wrong-identity": {"X-KGM-Identity-Vault-Credential": "nope"},
        "b35-wrong-key-version": {"X-KGM-Start-Over-Key-Version": "0014-legacy-v2"},
        "b36-wrong-fingerprint": {"X-KGM-Start-Over-Fingerprint": "e" * 64},
        "b37-wrong-proof": {"X-KGM-Start-Over-Verify": "check-proof-B"},
        "b38-unknown-request": {"X-KGM-Start-Over-Key-Version": KEY_VERSION},
    }
    for name, extra in cases.items():
        rid = "0b999999-0000-0000-0000-00000000000z".replace(
            "z", "0"
        ) if name == "b38-unknown-request" else request_id
        response = client.get(
            f"/api/collaboration/legacy/start-over/{rid}",
            headers={**base, **extra},
        )
        assert response.status_code == 404
        rec.record(name, "refused-as-expected", status=404)
    missing_headers = {
        k: v for k, v in base.items()
        if k != "X-KGM-Start-Over-Verify"
    }
    assert client.get(
        f"/api/collaboration/legacy/start-over/{request_id}",
        headers=missing_headers,
    ).status_code == 404
    rec.record("b39-missing-proof", "refused-as-expected", status=404)
    assert client.get(
        f"/api/collaboration/legacy/start-over/{request_id}",
        headers={k: v for k, v in base.items()
                 if k != "X-KGM-Identity-Vault-Credential"},
    ).status_code == 404
    rec.record("b40-missing-identity", "refused-as-expected", status=404)

def _item_identity_vault_lifecycle(rec: _Recorder) -> None:
    identity = _engine(48)
    ensure_identity_schema(identity)
    grant_id = issue_grant(
        identity,
        teacher_ref="a" * 32,
        token="vault-cred-A-revoked",
        key_version=KEY_VERSION,
        pepper=VAULT_PEPPER,
    )
    facts = verify_original_teacher(
        identity, credential="vault-cred-A", pepper=VAULT_PEPPER
    )
    assert facts["teacher_ref"] == "a" * 32
    assert facts["key_version"] == KEY_VERSION
    assert revoke_grant(identity, grant_id=grant_id) is True
    assert verify_original_teacher(
        identity, credential="vault-cred-A-revoked", pepper=VAULT_PEPPER
    ) is None
    legacy = _engine(5, read=True)
    counts = lookup_legacy_receipt(
        legacy,
        teacher_ref="a" * 32,
        request_id="0b100000-0000-0000-0000-00000000000a",
        request_fingerprint="f" * 64,
        verify_token="check-proof-A",
        key_version=KEY_VERSION,
        token_pepper=PEPPER,
    )
    assert counts == {"revoked_tokens": 1}
    revoked_lookup = _engine(5, read=True)
    import uuid as _uuid
    assert legacy_id_taken(revoked_lookup, str(_uuid.uuid4())) is False
    rec.record("b48-identity-vault-lifecycle", "ok")


def run(url_fn: Callable[..., Any], workdir: Path) -> dict:
    """Guard entry point: execute every plan-B item against the b-pool."""

    global url
    if url_fn is not url:
        url = url_fn
    workdir.mkdir(parents=True, exist_ok=True)
    rec = _Recorder(workdir)
    rec.record("run-begin", "note")
    _item_install_and_cold_start(rec)
    _item_zero_receipt_restore_upgrade(rec)
    _item_retained_lookup(rec)
    _item_two_teachers_same_request(rec)
    _item_mixed_sample(rec)
    _item_missing_table_and_identities(rec)
    _item_cross_instance_same_name_reconciles(rec)
    _item_header_only_and_drifts(rec)
    _item_structure_drift_and_concurrency(rec)
    _item_lost_answers(rec)
    _item_service_id_paths(rec)
    _item_route_refusal_matrix(rec)
    _item_identity_vault_lifecycle(rec)
    _item_race_and_idempotent_claim(rec)
    summary = {"items": len(rec.items), "workdir": str(workdir)}
    rec.record("run-end", "ok", items=len(rec.items))
    return summary

def _item_race_and_idempotent_claim(rec: _Recorder) -> None:
    engine = create_engine(url(4), pool_pre_ping=True)
    session = sessionmaker(engine, autoflush=False, expire_on_commit=False)()
    try:
        school = School(name="race-school")
        session.add(school)
        session.flush()
        teacher_a = Teacher(school_id=school.id, display_name="race-a")
        session.add(teacher_a)
        session.flush()
        teacher_b = Teacher(school_id=school.id, display_name="race-b")
        session.add(teacher_b)
        session.flush()
        session.add(TeacherToken(
            teacher_id=teacher_a.id,
            token_hash=_digest("race-a-bearer", PEPPER),
        ))
        session.add(TeacherToken(
            teacher_id=teacher_b.id,
            token_hash=_digest("race-b-bearer", PEPPER),
        ))
        session.commit()
    finally:
        session.close()
    alloc = sessionmaker(engine, autoflush=False, expire_on_commit=False)()
    try:
        fresh = allocate_fresh_request_id(
            alloc,
            create_engine(url(5, read=True), pool_pre_ping=True),
        )
    finally:
        alloc.close()
    outcomes: list = []
    teacher_ids = {"a": teacher_a.id, "b": teacher_b.id}
    barrier = threading.Barrier(2)

    def claim(bearer: str, proof: str, key: str):
        barrier.wait()
        own = create_engine(url(4), pool_pre_ping=True).execution_options(
            isolation_level="READ COMMITTED"
        )
        own_session = sessionmaker(
            own, autoflush=False, expire_on_commit=False
        )()
        try:
            from app.collaboration.security import authenticate
            principal = authenticate(own_session, bearer, PEPPER)
            start_over(
                own_session,
                principal,
                request_id=uuid.UUID(fresh),
                verify_hash=_digest(proof, PEPPER),
            )
            own_session.commit()
            outcomes.append((key, "ok"))
        except IntegrityError:
            outcomes.append((key, "integrity"))
        except CollaborationError as exc:
            outcomes.append((key, exc.code))
        finally:
            own_session.close()
            own.dispose()

    threads = [
        threading.Thread(target=claim, args=("race-a-bearer", "race-proof-a", "a")),
        threading.Thread(target=claim, args=("race-b-bearer", "race-proof-b", "b")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert [outcome for _, outcome in outcomes].count("ok") == 1
    assert len(outcomes) == 2
    with engine.connect() as conn:
        rows = conn.exec_driver_sql(
            "SELECT COUNT(*) FROM `start_over_receipts` WHERE request_id = %s",
            (fresh,),
        ).scalar()
    assert rows == 1
    # The losing teacher must still be alive: never reset.  The winner is
    # identified by the actual key, not by thread arrival order.
    winner_key = next(k for k, o in outcomes if o == "ok")
    loser_key = "b" if winner_key == "a" else "a"
    with engine.connect() as conn:
        loser_alive = conn.exec_driver_sql(
            "SELECT COUNT(*) FROM `teachers` WHERE id = %s "
            "AND deleted_at IS NULL",
            (teacher_ids[loser_key].hex,),
        ).scalar()
        winner_gone = conn.exec_driver_sql(
            "SELECT COUNT(*) FROM `teachers` WHERE id = %s "
            "AND deleted_at IS NULL",
            (teacher_ids[winner_key].hex,),
        ).scalar()
    assert loser_alive == 1
    assert winner_gone == 0
    rec.record(
        "b31-concurrent-one-wins", "ok",
        outcomes=str(outcomes), winner=winner_key,
    )