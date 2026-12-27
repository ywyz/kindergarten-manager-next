from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from app.collaboration.config import CollaborationSettings
from app.collaboration.lifecycle import ServiceStartError, build_collaboration_service
from app.collaboration.schema import (
    HEADER_DDL,
    fetch_schema_snapshot,
    inspect_collaboration_schema,
    migration_checksum,
    migration_name,
)

_SCHEMA_URLS_ENV = "KGM_COLLAB_TEST_SCHEMA_URLS"
_urls_cache: list[str] | None = None
_used: set[int] = set()
_verified = False


def _urls() -> list[str]:
    global _urls_cache
    if _urls_cache is None:
        raw = os.environ.get(_SCHEMA_URLS_ENV, "")
        _urls_cache = json.loads(raw) if raw else []
    return _urls_cache


def _has_urls() -> bool:
    return os.environ.get(_SCHEMA_URLS_ENV) is not None

def _pre_verify() -> None:
    global _verified
    if _verified:
        return
    raw = os.environ.get(_SCHEMA_URLS_ENV)
    if raw is None:
        return
    urls = json.loads(raw) if raw.strip() else []
    if len(urls) < 9:
        raise RuntimeError(f"explicitly bound but insufficient: got {len(urls)}, need 9")
    if len(urls) != len(set(urls)):
        raise RuntimeError("duplicate schema URLs")
    from sqlalchemy.engine import make_url
    other_dbs = set()
    for key in ("KGM_COLLAB_TEST_DATABASE_URL", "KGM_COLLAB_TEST_EMPTY_DATABASE_URL"):
        other_raw = os.environ.get(key)
        if other_raw is not None:
            other_dbs.add(make_url(other_raw).database)
    seen_names = set()
    for i, url in enumerate(urls):
        eng = create_engine(url)
        try:
            with eng.connect() as conn:
                db = conn.exec_driver_sql("SELECT DATABASE()").scalar()
                full_user = conn.exec_driver_sql("SELECT CURRENT_USER()").scalar()
                url_user = make_url(url).username
                assert db, f"URL[{i}] no database selected"
                assert full_user, f"URL[{i}] no current user"
                actual_user = full_user.split("@")[0]
                assert actual_user == url_user, f"URL[{i}] user {actual_user} != URL username {url_user}"
                assert db not in seen_names, f"URL[{i}] duplicate database {db}"
                seen_names.add(db)
                assert db not in other_dbs, f"URL[{i}] database {db} overlaps T4 target"
                url_db = make_url(url).database
                assert db == url_db, f"URL[{i}] database {db} != URL path {url_db}"
                raw_grants = [row[0] for row in conn.exec_driver_sql("SHOW GRANTS").all()]
                grant_bodies = set()
                for g in raw_grants:
                    clean = g.replace("`", "")
                    body = clean.split(" TO ")[0].strip()
                    grant_bodies.add(body)
                expected_bodies = {"GRANT USAGE ON *.*", "GRANT ALL PRIVILEGES ON " + db + ".*"}
                assert grant_bodies == expected_bodies, f"URL[{i}] grants {grant_bodies} != {expected_bodies}"
                count = conn.exec_driver_sql("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE()").scalar()
                assert count == 0, f"URL[{i}] non-zero-table: {count} tables"
        finally:
            eng.dispose()
    _verified = True

def _take() -> str:
    _pre_verify()
    for i, url in enumerate(_urls()):
        if i not in _used:
            _used.add(i)
            return url
    pytest.skip("no free schema URL")


def _engine(url: str):
    return create_engine(url)
def _split_sql(text: str) -> list[str]:
    cleaned = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("--"))
    return [part.strip() for part in cleaned.split(";") if part.strip()]


def _apply_migrations(engine, up_to: int) -> None:
    migrations = Path(__file__).parents[2] / "migrations_collaboration" / "mysql"
    for path in sorted(migrations.glob("*.sql"))[:up_to]:
        with engine.begin() as conn:
            for statement in _split_sql(path.read_text(encoding="utf-8")):
                conn.exec_driver_sql(statement)


def _add_header(engine, version: int) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql(HEADER_DDL)
        conn.exec_driver_sql(
            "INSERT INTO collaboration_schema_migrations (version, name, checksum, db_name) "
            "VALUES (%s, %s, %s, %s)",
            (version, migration_name(version), migration_checksum(version),
             conn.exec_driver_sql("SELECT DATABASE()").scalar()),
        )


def _settings_for(url: str) -> CollaborationSettings:
    return CollaborationSettings(
        database_url=url, token_pepper="a" * 32, preview_secret="b" * 32
    )


def test_manifest_contains_both_versions():
    manifest = json.loads(
        (Path(__file__).parents[2] / "app" / "collaboration" / "schema_manifest.json")
        .read_text(encoding="utf-8")
    )
    assert set(manifest["versions"]) == {"14", "15"}
    for version in ("14", "15"):
        tables = manifest["versions"][version]["tables"]
        assert len(tables) == 25
        receipt = "teacher_start_over_receipts" if version == "14" else "start_over_receipts"
        assert receipt in tables
def test_0015_migration_drops_legacy_table():
    path = Path(__file__).parents[2] / "migrations_collaboration" / "mysql" / "0015_identity_free_start_over.sql"
    assert "DROP TABLE teacher_start_over_receipts" in path.read_text(encoding="utf-8")


def test_no_legacy_receipt_deletion_in_new_code():
    for name in ("schema", "lifecycle", "linux_service"):
        source = (Path(__file__).parents[2] / "app" / "collaboration" / f"{name}.py").read_text(encoding="utf-8")
        assert "DROP TABLE teacher_start_over_receipts" not in source
        assert "DELETE FROM teacher_start_over_receipts" not in source


@pytest.mark.skipif(not _has_urls(), reason=_SCHEMA_URLS_ENV + " not bound")
def test_empty_then_headless_0015():
    url = _take()
    engine = _engine(url)
    assert inspect_collaboration_schema(engine).name == "empty"
    _apply_migrations(engine, 15)
    assert inspect_collaboration_schema(engine).name == "headless_0015"


@pytest.mark.skipif(not _has_urls(), reason=_SCHEMA_URLS_ENV + " not bound")
def test_headless_0014_is_rejected():
    url = _take()
    engine = _engine(url)
    _apply_migrations(engine, 14)
    assert inspect_collaboration_schema(engine).name == "headless_0014"


@pytest.mark.skipif(not _has_urls(), reason=_SCHEMA_URLS_ENV + " not bound")
def test_headered_0015_can_start_legacy_entry():
    url = _take()
    engine = _engine(url)
    _apply_migrations(engine, 15)
    _add_header(engine, 15)
    assert inspect_collaboration_schema(engine).name == "current_0015"
    service = build_collaboration_service(settings=_settings_for(url))
    assert service.state.name == "current_0015"
    assert service.app.state.engine is service.engine
    service.shutdown()
@pytest.mark.skipif(not _has_urls(), reason=_SCHEMA_URLS_ENV + " not bound")
def test_legacy_0014_is_preserved_and_refused():
    url = _take()
    engine = _engine(url)
    _apply_migrations(engine, 14)
    _add_header(engine, 14)
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO teacher_start_over_receipts "
            "(teacher_id, request_id, request_fingerprint, verify_hash, result_json) "
            "VALUES (%s, %s, %s, %s, %s)",
            ("a" * 32, "b" * 36, "c" * 64, "d" * 64, '{"x":1}'),
        )
    before = fetch_schema_snapshot(engine)["tables"]["teacher_start_over_receipts"]
    assert inspect_collaboration_schema(engine).name == "legacy_0014"
    with pytest.raises(ServiceStartError):
        build_collaboration_service(settings=_settings_for(url))
    after = fetch_schema_snapshot(engine)["tables"]["teacher_start_over_receipts"]
    assert after == before


@pytest.mark.skipif(not _has_urls(), reason=_SCHEMA_URLS_ENV + " not bound")
def test_partial_ddl_is_rejected():
    url = _take()
    engine = _engine(url)
    _apply_migrations(engine, 10)
    assert inspect_collaboration_schema(engine).name == "partial_ddl"


@pytest.mark.skipif(not _has_urls(), reason=_SCHEMA_URLS_ENV + " not bound")
def test_orphan_rows_are_rejected():
    url = _take()
    engine = _engine(url)
    _apply_migrations(engine, 15)
    _add_header(engine, 15)
    with engine.begin() as conn:
        conn.exec_driver_sql("SET FOREIGN_KEY_CHECKS=0")
        conn.exec_driver_sql(
            "INSERT INTO teachers (id, school_id, display_name, active) VALUES (%s, %s, %s, %s)",
            ("x" * 32, "y" * 32, "orphan", 1),
        )
        conn.exec_driver_sql("SET FOREIGN_KEY_CHECKS=1")
    assert inspect_collaboration_schema(engine).name == "orphan_rows"
@pytest.mark.skipif(not _has_urls(), reason=_SCHEMA_URLS_ENV + " not bound")
def test_invalid_header_variants_and_fake_header():
    url = _take()
    engine = _engine(url)
    _apply_migrations(engine, 15)
    _add_header(engine, 15)
    assert inspect_collaboration_schema(engine).name == "current_0015"
    with engine.begin() as conn:
        conn.exec_driver_sql("UPDATE collaboration_schema_migrations SET checksum = %s", ("0" * 64,))
    assert inspect_collaboration_schema(engine).name == "checksum_mismatch"
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM collaboration_schema_migrations")
        conn.exec_driver_sql(
            "INSERT INTO collaboration_schema_migrations (version, name, checksum, db_name) "
            "VALUES (%s, %s, %s, %s)", (16, "future", "f" * 64, "db"),
        )
    assert inspect_collaboration_schema(engine).name == "future_version"
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM collaboration_schema_migrations")
        conn.exec_driver_sql(
            "INSERT INTO collaboration_schema_migrations (version, name, checksum, db_name) "
            "VALUES (%s, %s, %s, %s)", (13, "old", "o" * 64, "db"),
        )
    assert inspect_collaboration_schema(engine).name == "unknown_version"
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM collaboration_schema_migrations")
        conn.exec_driver_sql(
            "INSERT INTO collaboration_schema_migrations (version, name, checksum, db_name) "
            "VALUES (%s, %s, %s, %s)", (15, migration_name(15), migration_checksum(15), "wrong"),
        )
    assert inspect_collaboration_schema(engine).name == "invalid_header"
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE collaboration_schema_migrations DROP PRIMARY KEY")
        conn.exec_driver_sql("ALTER TABLE collaboration_schema_migrations MODIFY version INT NULL")
        conn.exec_driver_sql("ALTER TABLE collaboration_schema_migrations MODIFY checksum VARCHAR(64) NULL")
    assert inspect_collaboration_schema(engine).name == "invalid_header"


@pytest.mark.skipif(not _has_urls(), reason=_SCHEMA_URLS_ENV + " not bound")
def test_header_only_is_not_empty():
    url = _take()
    engine = _engine(url)
    with engine.begin() as conn:
        conn.exec_driver_sql(HEADER_DDL)
    state = inspect_collaboration_schema(engine)
    assert state.name != "empty"
    assert state.name == "partial_ddl"


@pytest.mark.skipif(not _has_urls(), reason=_SCHEMA_URLS_ENV + " not bound")
def test_wrong_engine_is_rejected():
    url = _take()
    engine = _engine(url)
    _apply_migrations(engine, 15)
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE start_over_receipts ENGINE=MyISAM")
    assert inspect_collaboration_schema(engine).name == "partial_ddl"