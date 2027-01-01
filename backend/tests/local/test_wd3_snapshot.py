"""WD3 G2-01: forward migration 0032 and snapshot-source binding tests.

Synthetic archives only.  No network, real credentials, DPAPI, AI or WebDAV
is touched.  The tests use the real Alembic migration chain and isolated
pytest temporary roots.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from alembic import command as alembic_command
from alembic.script import ScriptDirectory
from sqlalchemy import select, text

from app.local import (
    backup_validate,
    business_continuity,
    continuity,
    profile_service,
    reset_service,
)
from app.local import backup_snapshot as backup_snapshot_module
from app.local.backup_snapshot import SnapshotService
from app.local.errors import LocalDatabaseStateError
from app.local.migrate import alembic_config, head_revision
from app.local.models import LocalProfile
from app.local.normalize import normalize_initialization
from app.local.restore_service import RestoreCore
from app.local.restore_types import MaintenanceHooks
from app.local.runtime import LocalRuntime
from app.local.tx import begin_immediate

NEW_HEAD = "20270101_0032_snapshot_lineage"
PREV_HEAD = "20261231_0031_local_continuity"
TABLE = "local_snapshot_source"
APP_VERSION = "WD3-G2-01-fixed"
INIT_REQUEST = "99999999-9999-4999-8999-999999999999"
SOURCE_IDENTITY = {"fixture": "wd3-g2-01"}
EXPECTED_MANIFEST_ROOT = {
    "format_version",
    "snapshot_id",
    "created_at",
    "app_version",
    "database_revision",
    "ai_contracts",
    "database",
    "resources",
    "counts",
    "source_identity",
}


class _Hooks(MaintenanceHooks):
    def wait_host_idle(self, cancel) -> bool:
        return not cancel.is_set()

    def stop_transport(self) -> bool:
        return True


def _runtime(root: Path) -> LocalRuntime:
    runtime = LocalRuntime(root / "data", credential_root=root / "cred")
    runtime.prepare()
    return runtime


def _initialize(runtime: LocalRuntime) -> str:
    session = runtime.session()
    try:
        profile_service.initialize(
            session,
            normalize_initialization(
                request_id=INIT_REQUEST,
                display_name="WD3 合成教师",
                class_name="中一班",
                grade="middle",
                term_name="秋季学期",
                start_date="2026-09-07",
                end_date="2026-10-30",
                school_name="WD3 合成幼儿园",
            ),
            as_of_date=date(2026, 9, 8),
        )
        session.commit()
        return session.query(LocalProfile.id).scalar()
    finally:
        session.close()


def _state(db_path: Path) -> dict:
    connection = sqlite3.connect(str(db_path))
    try:
        row = connection.execute(
            "SELECT profile_id, lineage_id, change_seq "
            "FROM local_continuity_state"
        ).fetchone()
        assert row is not None
        return {"profile_id": row[0], "lineage_id": row[1], "change_seq": row[2]}
    finally:
        connection.close()


def _source_rows(db_path: Path) -> list[tuple]:
    connection = sqlite3.connect(str(db_path))
    try:
        return connection.execute(
            "SELECT profile_id, snapshot_id, family_id, change_seq, "
            "source_state, parent_snapshot_id, parent_package_sha256, "
            "created_at FROM local_snapshot_source ORDER BY profile_id"
        ).fetchall()
    finally:
        connection.close()


def _snapshot(runtime: LocalRuntime, path: Path, **kwargs):
    return SnapshotService(
        runtime,
        app_version=APP_VERSION,
        source_identity=dict(SOURCE_IDENTITY),
    ).create(path, password=None, cancel=threading.Event(), **kwargs)


def _snapshot_service(runtime: LocalRuntime) -> SnapshotService:
    return SnapshotService(
        runtime,
        app_version=APP_VERSION,
        source_identity=dict(SOURCE_IDENTITY),
    )


def _set_display(runtime: LocalRuntime, value: str) -> None:
    session = runtime.session()
    try:
        begin_immediate(session)
        profile = session.scalars(select(LocalProfile)).one()
        profile.display_name = value
        session.commit()
    finally:
        session.close()


def test_0032_is_single_head_additive_child_of_0031_and_table_empty_on_upgrade(tmp_path):
    script = ScriptDirectory.from_config(alembic_config(tmp_path / "db.sqlite"))
    revisions = {item.revision: item for item in script.walk_revisions()}
    assert script.get_heads() == [NEW_HEAD]
    assert len(revisions) == 32
    assert NEW_HEAD in revisions
    assert len(NEW_HEAD) <= 32
    assert revisions[NEW_HEAD].down_revision == PREV_HEAD
    assert PREV_HEAD in revisions
    assert revisions[PREV_HEAD].down_revision == "20261201_0030_local_weekly_domain"
    config = alembic_config(tmp_path / "head.db")
    assert head_revision(config) == NEW_HEAD

    runtime = _runtime(tmp_path / "fresh")
    try:
        assert runtime.current_revision == NEW_HEAD
        assert _source_rows(runtime.db_path) == []
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            columns = [
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(local_snapshot_source)"
                ).fetchall()
            ]
            assert columns == [
                "profile_id",
                "snapshot_id",
                "family_id",
                "change_seq",
                "source_state",
                "parent_snapshot_id",
                "parent_package_sha256",
                "created_at",
            ]
        finally:
            connection.close()
        profile_id = _initialize(runtime)
        assert len(profile_id) >= 1
        # Initialization creates no snapshot-specific declaration in the live DB.
        assert _source_rows(runtime.db_path) == []
        assert _state(runtime.db_path)["change_seq"] == 0
        assert business_continuity.TABLE_SPECS[TABLE].module is None
        assert business_continuity.TABLE_SPECS[TABLE].business_columns == ()
        assert set(business_continuity.TABLE_SPECS[TABLE].technical_columns) == {
            "profile_id",
            "snapshot_id",
            "family_id",
            "change_seq",
            "source_state",
            "parent_snapshot_id",
            "parent_package_sha256",
            "created_at",
        }
    finally:
        runtime.dispose()


def test_active_database_with_bound_declaration_is_rejected_and_reset_clears_it(tmp_path):
    runtime = _runtime(tmp_path / "active")
    try:
        profile_id = _initialize(runtime)
        state = _state(runtime.db_path)
        session = runtime.session()
        try:
            begin_immediate(session)
            session.execute(
                text(
                    "INSERT INTO local_snapshot_source "
                    "(profile_id, snapshot_id, family_id, change_seq, "
                    " source_state, parent_snapshot_id, "
                    " parent_package_sha256, created_at) "
                    "VALUES (:profile_id, :snapshot_id, :family_id, :seq, "
                    " 'unknown', NULL, NULL, "
                    " '2027-01-01 10:00:00.000000')"
                ),
                {
                    "profile_id": profile_id,
                    "snapshot_id": "a" * 32,
                    "family_id": state["lineage_id"],
                    "seq": state["change_seq"],
                },
            )
            session.commit()
        finally:
            session.close()
        # A technical snapshot-declaration row must not advance N.
        assert _state(runtime.db_path)["change_seq"] == state["change_seq"]
        assert len(_source_rows(runtime.db_path)) == 1
        with pytest.raises(continuity.ContinuityStateError):
            continuity.validate_database_state(runtime.db_path)
        fresh = LocalRuntime(runtime.data_dir, credential_root=runtime.credential_root)
        with pytest.raises(LocalDatabaseStateError):
            fresh.prepare()
        fresh.dispose()

        session = runtime.session()
        try:
            summary = reset_service.reset_teacher_data(
                session,
                profile_id=profile_id,
                data_dir=runtime.data_dir,
            )
            assert "local_snapshot_source" in summary["cleared"]
        finally:
            session.close()
        assert _source_rows(runtime.db_path) == []
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            assert connection.execute(
                "SELECT COUNT(*) FROM local_continuity_state"
            ).fetchone()[0] == 0
        finally:
            connection.close()
    finally:
        runtime.dispose()


def test_snapshot_default_unbound_explicit_unknown_and_no_inheritance(tmp_path):
    runtime = _runtime(tmp_path / "source")
    try:
        profile_id = _initialize(runtime)
        _set_display(runtime, "快照来源一")
        state = _state(runtime.db_path)
        assert state["change_seq"] == 1
        assert _source_rows(runtime.db_path) == []

        # Default local backup/protection path: no binding, table stays empty.
        package = tmp_path / "default.kgmbackup"
        result = _snapshot(runtime, package)
        assert result.verified is True
        assert set(result.manifest) == EXPECTED_MANIFEST_ROOT
        assert result.manifest["database_revision"] == NEW_HEAD
        assert result.snapshot_source.bound is False
        assert result.snapshot_source.state == "unknown"
        assert result.snapshot_source.snapshot_id is None
        assert _source_rows(runtime.db_path) == []
        assert _state(runtime.db_path) == state
        verified_default = _snapshot_service(runtime).verify(
            package, password=None, cancel=threading.Event()
        )
        try:
            assert verified_default.snapshot_source.bound is False
            assert verified_default.target_snapshot_source.bound is False
            assert _source_rows(verified_default.database_path) == []
        finally:
            _snapshot_service(runtime).discard_verified(verified_default)

        # Explicit unknown is bound in the isolated copy, never in the live DB.
        unknown_pkg = tmp_path / "unknown.kgmbackup"
        unknown_result = _snapshot(
            runtime,
            unknown_pkg,
            snapshot_source=continuity.SnapshotSourceSpec(state="unknown"),
        )
        declaration = unknown_result.snapshot_source
        assert declaration.bound is True
        assert declaration.state == "unknown"
        assert declaration.snapshot_id == unknown_result.snapshot_id
        assert declaration.family_id == state["lineage_id"]
        assert declaration.change_seq == 1
        assert declaration.parent_snapshot_id is None
        assert declaration.parent_package_sha256 is None
        assert set(unknown_result.manifest) == EXPECTED_MANIFEST_ROOT
        assert _source_rows(runtime.db_path) == []
        assert _state(runtime.db_path) == state

        verified = _snapshot_service(runtime).verify(
            unknown_pkg, password=None, cancel=threading.Event()
        )
        try:
            assert verified.manifest == unknown_result.manifest
            assert verified.snapshot_source == declaration
            assert verified.target_snapshot_source == declaration
            rows = _source_rows(verified.database_path)
            assert len(rows) == 1
            assert rows[0][:7] == (
                profile_id,
                unknown_result.snapshot_id,
                state["lineage_id"],
                1,
                "unknown",
                None,
                None,
            )
        finally:
            _snapshot_service(runtime).discard_verified(verified)
    finally:
        runtime.dispose()


def test_confirmed_root_and_parent_declarations_validate_and_reject_bad_shapes(tmp_path):
    runtime = _runtime(tmp_path / "decl")
    try:
        _initialize(runtime)
        _set_display(runtime, "根点")
        root_pkg = tmp_path / "root.kgmbackup"
        root = _snapshot(
            runtime,
            root_pkg,
            snapshot_source=continuity.SnapshotSourceSpec(state="root"),
        )
        assert root.snapshot_source.state == "root"
        assert root.snapshot_source.bound is True
        assert root.snapshot_source.parent_snapshot_id is None
        root_state = _state(runtime.db_path)
        assert root_state["change_seq"] == 1

        _set_display(runtime, "后继点")
        child_pkg = tmp_path / "child.kgmbackup"
        child = _snapshot(
            runtime,
            child_pkg,
            snapshot_source=continuity.SnapshotSourceSpec(
                state="parent",
                parent_snapshot_id=root.snapshot_id,
                parent_package_sha256=root.sha256,
            ),
        )
        assert child.snapshot_source.state == "parent"
        assert child.snapshot_source.parent_snapshot_id == root.snapshot_id
        assert child.snapshot_source.parent_package_sha256 == root.sha256
        assert child.snapshot_source.family_id == root.snapshot_source.family_id
        assert child.snapshot_source.change_seq == 2

        def bad_specs():
            yield lambda: continuity.SnapshotSourceSpec(state="parent")
            yield lambda: continuity.SnapshotSourceSpec(
                state="parent", parent_snapshot_id=root.snapshot_id
            )
            yield lambda: continuity.SnapshotSourceSpec(
                state="root", parent_snapshot_id=root.snapshot_id,
                parent_package_sha256=root.sha256,
            )
            yield lambda: continuity.SnapshotSourceSpec(
                state="unknown", parent_snapshot_id="x"
            )
            yield lambda: continuity.SnapshotSourceSpec(state="merged")
            yield lambda: continuity.SnapshotSourceSpec(
                state="parent",
                parent_snapshot_id="BAD",
                parent_package_sha256=root.sha256,
            )
            yield lambda: continuity.SnapshotSourceSpec(
                state="parent",
                parent_snapshot_id=root.snapshot_id,
                parent_package_sha256="A" * 64,
            )

        for index, factory in enumerate(bad_specs()):
            bad_pkg = tmp_path / f"bad-{index}.kgmbackup"
            with pytest.raises(Exception):
                spec = factory()
                _snapshot(runtime, bad_pkg, snapshot_source=spec)
            assert not bad_pkg.exists()
        assert _source_rows(runtime.db_path) == []
    finally:
        runtime.dispose()


def test_old_0031_database_migrates_with_unknown_source_not_confirmed_root(tmp_path):
    # Build an uninitialized old-head database and verify only the additive
    # migration/head contract: after upgrade the new table is empty, so the
    # old archive remains source-unknown rather than a confirmed root.
    db_path = tmp_path / "old" / "kindergarten.db"
    db_path.parent.mkdir(parents=True)
    alembic_command.upgrade(alembic_config(db_path), PREV_HEAD)
    connection = sqlite3.connect(str(db_path))
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "local_continuity_state" in tables
        assert TABLE not in tables
    finally:
        connection.close()
    alembic_command.upgrade(alembic_config(db_path), NEW_HEAD)
    connection = sqlite3.connect(str(db_path))
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert TABLE in tables
        assert connection.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0] == 0
    finally:
        connection.close()
    facts = backup_validate.validate_database(
        db_path,
        migrate_old=False,
        require_current=True,
        scratch_dir=tmp_path / "schema",
    )
    assert facts["revision"] == NEW_HEAD
    assert facts["source_snapshot_source"] == {
        "state": "unknown",
        "snapshot_id": None,
        "family_id": None,
        "change_seq": None,
        "parent_snapshot_id": None,
        "parent_package_sha256": None,
    }


def test_restore_clears_package_declaration_and_next_package_does_not_copy_old_parent(tmp_path):
    source = _runtime(tmp_path / "source")
    try:
        _initialize(source)
        _set_display(source, "父点")
        root_pkg = tmp_path / "root.kgmbackup"
        root = _snapshot(
            source,
            root_pkg,
            snapshot_source=continuity.SnapshotSourceSpec(state="root"),
        )
        _set_display(source, "子点")
        child_pkg = tmp_path / "child.kgmbackup"
        child = _snapshot(
            source,
            child_pkg,
            snapshot_source=continuity.SnapshotSourceSpec(
                state="parent",
                parent_snapshot_id=root.snapshot_id,
                parent_package_sha256=root.sha256,
            ),
        )
        before_child_sha = child_pkg.read_bytes()
        target = _runtime(tmp_path / "target")
        try:
            core = RestoreCore(
                target,
                app_version=APP_VERSION,
                source_identity=dict(SOURCE_IDENTITY),
            )
            op = uuid.uuid4().hex
            preview = core.preview(
                child_pkg,
                None,
                operation_id=op,
                cancel=threading.Event(),
            )
            prepared = core.prepare(preview, cancel=threading.Event())
            from app.local.restore_fs import operation_paths

            paths = operation_paths(target, op, create=False)
            prepared_db = paths.prepared_dir / "db" / "kindergarten.db"
            # prepared copy has the snapshot-specific declaration isolated/cleared
            assert _source_rows(prepared_db) == []
            installed = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
            assert installed.state == "installed_retired"
            assert core.reopen().state == "reopened"
            assert _source_rows(target.db_path) == []
            assert _state(target.db_path)["lineage_id"] == child.snapshot_source.family_id
            assert _state(target.db_path)["change_seq"] == 2
            assert child_pkg.read_bytes() == before_child_sha

            next_pkg = tmp_path / "next.kgmbackup"
            next_result = _snapshot(target, next_pkg)
            assert next_result.snapshot_source.bound is False
            assert next_result.snapshot_source.state == "unknown"
            assert next_result.snapshot_source.parent_snapshot_id is None
            assert next_result.snapshot_source.parent_package_sha256 is None
            assert next_result.snapshot_source.snapshot_id is None
            assert _source_rows(target.db_path) == []
            next_verified = _snapshot_service(target).verify(
                next_pkg, password=None, cancel=threading.Event()
            )
            try:
                assert next_verified.snapshot_source.bound is False
                assert _source_rows(next_verified.database_path) == []
            finally:
                _snapshot_service(target).discard_verified(next_verified)

            explicit_pkg = tmp_path / "next-explicit.kgmbackup"
            explicit_result = _snapshot(
                target,
                explicit_pkg,
                snapshot_source=continuity.SnapshotSourceSpec(state="unknown"),
            )
            assert explicit_result.snapshot_source.bound is True
            assert explicit_result.snapshot_source.state == "unknown"
            assert explicit_result.snapshot_source.parent_snapshot_id is None
            assert explicit_result.snapshot_source.parent_package_sha256 is None
            assert explicit_result.snapshot_source.snapshot_id != child.snapshot_id
            assert explicit_result.snapshot_source.change_seq == 2
            assert _source_rows(target.db_path) == []
        finally:
            target.dispose()
    finally:
        source.dispose()


def test_binding_created_at_is_not_used_for_manifest_utc_package_clock(
    tmp_path, monkeypatch
):
    bind_time = datetime(2027, 2, 3, 4, 5, 4, 123456, tzinfo=timezone.utc)
    manifest_time = datetime(2027, 2, 3, 4, 5, 7, 654321, tzinfo=timezone.utc)

    class _BindClock(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: ANN001, ANN206
            return bind_time if tz is not None else bind_time.replace(tzinfo=None)

    class _ManifestClock(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: ANN001, ANN206
            return manifest_time if tz is not None else manifest_time.replace(tzinfo=None)

    monkeypatch.setattr(continuity, "datetime", _BindClock)
    monkeypatch.setattr(backup_snapshot_module, "datetime", _ManifestClock)
    runtime = _runtime(tmp_path / "clock")
    try:
        _initialize(runtime)
        package = tmp_path / "clock.kgmbackup"
        result = _snapshot(
            runtime,
            package,
            snapshot_source=continuity.SnapshotSourceSpec(state="root"),
        )
        assert result.snapshot_source.bound is True
        assert result.manifest["created_at"].startswith("2027-02-03T04:05:07.654321")
        verified = _snapshot_service(runtime).verify(
            package, password=None, cancel=threading.Event()
        )
        try:
            rows = _source_rows(verified.database_path)
            assert len(rows) == 1
            assert rows[0][7] == "2027-02-03 04:05:04.123456"
            # The manifest UTC time (not DB binding time) governs package naming.
            assert result.manifest["created_at"][:19] != rows[0][7][:19]
        finally:
            _snapshot_service(runtime).discard_verified(verified)
    finally:
        runtime.dispose()


def test_validate_database_rejects_mismatched_or_duplicate_snapshot_declaration(tmp_path):
    runtime = _runtime(tmp_path / "tamper")
    try:
        profile_id = _initialize(runtime)
        _set_display(runtime, "篡改基线")
        state = _state(runtime.db_path)
        package = tmp_path / "base.kgmbackup"
        result = _snapshot(
            runtime,
            package,
            snapshot_source=continuity.SnapshotSourceSpec(state="root"),
        )
        verified = _snapshot_service(runtime).verify(
            package, password=None, cancel=threading.Event()
        )
        db_copy = tmp_path / "copy.db"
        import shutil

        shutil.copy2(verified.database_path, db_copy)
        _snapshot_service(runtime).discard_verified(verified)
        scratch = tmp_path / "schema"
        scratch.mkdir()
        assert backup_validate.validate_database(
            db_copy,
            migrate_old=False,
            require_current=True,
            scratch_dir=scratch,
        )["target_snapshot_source"]["snapshot_id"] == result.snapshot_id

        # Family mismatch against frozen F invalidates validation.
        bad_family = tmp_path / "bad-family.db"
        shutil.copy2(db_copy, bad_family)
        connection = sqlite3.connect(str(bad_family))
        try:
            connection.execute(
                "UPDATE local_snapshot_source SET family_id = ?",
                ("f" * 32,),
            )
            connection.commit()
        finally:
            connection.close()
        with pytest.raises(backup_validate.BackupValidationError):
            backup_validate.validate_database(
                bad_family,
                migrate_old=False,
                require_current=True,
                scratch_dir=scratch,
            )

        # N mismatch against frozen local_continuity_state invalidates validation.
        bad_seq = tmp_path / "bad-seq.db"
        shutil.copy2(db_copy, bad_seq)
        connection = sqlite3.connect(str(bad_seq))
        try:
            connection.execute(
                "UPDATE local_snapshot_source SET change_seq = 99"
            )
            connection.commit()
        finally:
            connection.close()
        with pytest.raises(backup_validate.BackupValidationError):
            backup_validate.validate_database(
                bad_seq,
                migrate_old=False,
                require_current=True,
                scratch_dir=scratch,
            )

        # Parent shape mismatch is rejected by table constraint / validation.
        bad_parent = tmp_path / "bad-parent.db"
        shutil.copy2(db_copy, bad_parent)
        connection = sqlite3.connect(str(bad_parent))
        try:
            connection.execute(
                "UPDATE local_snapshot_source SET source_state = 'parent'"
            )
            connection.commit()
        except sqlite3.IntegrityError:
            pass
        else:
            with pytest.raises(backup_validate.BackupValidationError):
                backup_validate.validate_database(
                    bad_parent,
                    migrate_old=False,
                    require_current=True,
                    scratch_dir=scratch,
                )
        finally:
            connection.close()
        assert profile_id
        assert state["change_seq"] == 1
    finally:
        runtime.dispose()
