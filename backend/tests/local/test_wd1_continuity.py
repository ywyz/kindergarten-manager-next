"""WD1 G2 batch 02: archive identity, migration and transaction counting base.

All tests use synthetic archives in pytest temporary roots.  They exercise the
real Alembic migrations, LocalRuntime, SQLite transactions/barriers,
SnapshotService strict validation and reset service; no external network,
real credentials, AI or DPAPI is used.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import threading
import uuid
from datetime import date, datetime
from pathlib import Path

import pytest
from alembic import command as alembic_command
from alembic.script import ScriptDirectory
from sqlalchemy import text

from app.local import (
    backup_validate,
    continuity,
    desktop_preferences_api as desktop_prefs,
    profile_service,
    reset_service,
)
from app.local.backup_snapshot import SnapshotService
from app.local.errors import LocalDatabaseStateError, LocalError
from app.local.migrate import alembic_config, head_revision
from app.local.models import LocalProfile
from app.local.normalize import normalize_initialization
from app.local.runtime import LocalRuntime
from app.local.tx import begin_immediate, rollback, savepoint

NEW_HEAD = "20270101_0032_snapshot_lineage"
HEAD_0031 = "20261231_0031_local_continuity"
OLD_HEAD = "20261201_0030_local_weekly_domain"
EARLIER_HEAD = "20261129_0029_local_collaboration_hint"
INIT_REQUEST = "55555555-5555-4555-8555-555555555555"
REINIT_REQUEST = "66666666-6666-4666-8666-666666666666"
APP_VERSION = "WD1-G2-02-fixed"
SOURCE_IDENTITY = {"fixture": "wd1-g2-batch02"}
EXPECTED_COLUMNS = (
    "profile_id",
    "lineage_id",
    "change_seq",
    "last_change_at",
    "changed_modules_json",
    "created_at",
)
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


def _runtime(root: Path) -> LocalRuntime:
    runtime = LocalRuntime(root / "data", credential_root=root / "cred")
    runtime.prepare()
    return runtime


def _initialize(runtime: LocalRuntime, *, request_id: str = INIT_REQUEST,
                display_name: str = "WD1 批02 教师") -> str:
    session = runtime.session()
    try:
        profile_service.initialize(
            session,
            normalize_initialization(
                request_id=request_id,
                display_name=display_name,
                class_name="中一班",
                grade="middle",
                term_name="秋季学期",
                start_date="2026-09-07",
                end_date="2026-10-30",
                school_name="WD1 合成幼儿园",
            ),
            as_of_date=date(2026, 9, 8),
        )
        session.commit()
        return session.query(LocalProfile.id).scalar()
    finally:
        session.close()


def _connect(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    return connection


def _raw_state(db_path: Path) -> dict:
    connection = _connect(db_path)
    try:
        rows = connection.execute(
            "SELECT profile_id, lineage_id, change_seq, last_change_at, "
            "changed_modules_json FROM local_continuity_state"
        ).fetchall()
        assert len(rows) == 1
        row = dict(rows[0])
        row["modules"] = (
            json.loads(row["changed_modules_json"])
            if row["changed_modules_json"] is not None
            else None
        )
        return row
    finally:
        connection.close()


def _copy_database(source: Path, target: Path) -> None:
    src = sqlite3.connect(str(source))
    dst = sqlite3.connect(str(target))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _count(db_path: Path, table: str) -> int:
    connection = sqlite3.connect(str(db_path))
    try:
        return int(
            connection.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
        )
    finally:
        connection.close()


def _mark_change(runtime: LocalRuntime, *modules: str) -> None:
    session = runtime.session()
    try:
        begin_immediate(session)
        try:
            for module in modules:
                continuity.mark_effective_change(session, module)
            session.commit()
        except BaseException:
            rollback(session)
            raise
    finally:
        session.close()


UNTRUSTED_SCHEMA_CASES = (
    "nosafety",
    "trigger_continuity",
    "trigger_other",
    "hidden_column",
    "extra_index",
)


def _tamper_continuity_schema(db_path: Path, case: str) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        if case == "nosafety":
            connection.execute(
                "ALTER TABLE local_continuity_state RENAME TO oldstate"
            )
            connection.execute(
                "CREATE TABLE local_continuity_state ("
                "profile_id VARCHAR(32) NOT NULL PRIMARY KEY "
                "REFERENCES local_profile(id),"
                "lineage_id VARCHAR(64) NOT NULL,"
                "change_seq INTEGER NOT NULL,"
                "last_change_at DATETIME,"
                "changed_modules_json JSON,"
                "created_at DATETIME NOT NULL)"
            )
            connection.execute(
                "INSERT INTO local_continuity_state SELECT * FROM oldstate"
            )
            connection.execute("DROP TABLE oldstate")
        elif case == "trigger_continuity":
            connection.execute(
                "CREATE TRIGGER edited AFTER UPDATE OF change_seq "
                "ON local_continuity_state BEGIN "
                "UPDATE local_continuity_state "
                "SET change_seq=OLD.change_seq; END"
            )
        elif case == "trigger_other":
            connection.execute(
                "CREATE TRIGGER profile_touch AFTER UPDATE ON local_profile "
                "BEGIN UPDATE local_continuity_state "
                "SET change_seq=0 WHERE profile_id=NEW.id; END"
            )
        elif case == "hidden_column":
            connection.execute(
                "ALTER TABLE local_continuity_state "
                "ADD COLUMN extra INTEGER GENERATED ALWAYS AS (1) VIRTUAL"
            )
        elif case == "extra_index":
            connection.execute(
                "CREATE UNIQUE INDEX extra_index "
                "ON local_continuity_state(change_seq)"
            )
        else:
            raise AssertionError(f"unknown schema case: {case}")
        connection.commit()
    finally:
        connection.close()


def test_0032_is_single_head_additive_child_of_0031():
    config = alembic_config()
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == [NEW_HEAD]
    revisions = {rev.revision: rev for rev in script.walk_revisions()}
    assert len(revisions) == 32
    assert NEW_HEAD in revisions
    assert HEAD_0031 in revisions
    assert revisions[NEW_HEAD].down_revision == HEAD_0031
    assert revisions[HEAD_0031].down_revision == OLD_HEAD
    assert revisions[OLD_HEAD].down_revision == (
        "20261129_0029_local_collaboration_hint"
    )
    assert head_revision(config) == NEW_HEAD


def test_empty_archive_and_profile_initialization_state(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        empty = _connect(runtime.db_path)
        try:
            columns = [
                row[1]
                for row in empty.execute(
                    "PRAGMA table_info(local_continuity_state)"
                ).fetchall()
            ]
            assert tuple(columns) == EXPECTED_COLUMNS
            assert _count(runtime.db_path, "local_continuity_state") == 0
        finally:
            empty.close()
        profile_id = _initialize(runtime)
        state = _raw_state(runtime.db_path)
        assert state["profile_id"] == profile_id
        assert len(state["lineage_id"]) in range(16, 65)
        assert state["change_seq"] == 0
        assert state["last_change_at"] is None
        assert state["modules"] is None
        continuity.validate_database_state(runtime.db_path)
        lineage = state["lineage_id"]
    finally:
        runtime.dispose()
    reopened = LocalRuntime(tmp_path / "data", credential_root=tmp_path / "cred")
    try:
        reopened.prepare()
        again = _raw_state(reopened.db_path)
        assert again["lineage_id"] == lineage
        assert again["change_seq"] == 0
        _mark_change(reopened, "weekly_plan")
    finally:
        reopened.dispose()
    cold = LocalRuntime(tmp_path / "data", credential_root=tmp_path / "cred")
    try:
        cold.prepare()
        cold_state = _raw_state(cold.db_path)
        assert cold_state["lineage_id"] == lineage
        assert cold_state["change_seq"] == 1
        assert cold_state["modules"] == ["weekly_plan"]
    finally:
        cold.dispose()


def test_effective_comparison_outer_once_and_external_visibility(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)
        lineage = _raw_state(runtime.db_path)["lineage_id"]
        assert continuity.effective_values_equal(
            {"b": 1, "a": [True, None]},
            {"a": [True, None], "b": 1},
        )
        assert not continuity.effective_values_equal({"v": 1}, {"v": True})
        assert not continuity.effective_values_equal({"v": "1"}, {"v": 1})
        assert continuity.effective_values_equal(
            {"when": date(2026, 12, 31)},
            {"when": "2026-12-31"},
        ) is False

        session = runtime.session()
        try:
            begin_immediate(session)
            existing = session.execute(
                text(
                    "SELECT auto_save_minutes, todo_sync_minutes, "
                    "first_run_guide_seen, daily_share_choice, "
                    "show_completed_todos FROM local_desktop_preferences"
                )
            ).mappings().first()
            before = (
                dict(existing)
                if existing is not None
                else desktop_prefs.DesktopPreferencesOut().model_dump()
            )
            desktop_prefs.write_preferences(
                session,
                profile_id,
                desktop_prefs.DesktopPreferencesOut(autoSaveMinutes=15),
            )
            after = desktop_prefs.read_preferences(
                session, profile_id
            ).model_dump()
            assert continuity.mark_effective_change_if(
                session, "desktop_preferences", before, after
            ) is True
            # A same-value comparison does not add another module marker.
            continuity.mark_effective_change_if(
                session, "desktop_preferences", after, dict(after)
            )
            continuity.mark_effective_change(session, "weekly_plan")
            continuity.mark_effective_change(session, "observation")
            continuity.mark_effective_change(session, "observation")
            assert _count(runtime.db_path, "local_continuity_state") == 1
            # Independent connection sees only committed state (N still 0).
            assert _raw_state(runtime.db_path)["change_seq"] == 0
            session.commit()
        except BaseException:
            rollback(session)
            raise
        finally:
            session.close()

        state = _raw_state(runtime.db_path)
        assert state["lineage_id"] == lineage
        assert state["change_seq"] == 1
        assert state["last_change_at"] is not None
        assert state["modules"] == [
            "desktop_preferences",
            "observation",
            "weekly_plan",
        ]

        # Same-value update in a new transaction adds zero and keeps modules.
        session = runtime.session()
        try:
            begin_immediate(session)
            current = desktop_prefs.read_preferences(
                session, profile_id
            ).model_dump()
            desktop_prefs.write_preferences(
                session,
                profile_id,
                desktop_prefs.DesktopPreferencesOut(autoSaveMinutes=15),
            )
            same = desktop_prefs.read_preferences(
                session, profile_id
            ).model_dump()
            assert same == current
            assert continuity.mark_effective_change_if(
                session, "desktop_preferences", current, same
            ) is False
            session.commit()
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 1
        assert _raw_state(runtime.db_path)["modules"] == [
            "desktop_preferences",
            "observation",
            "weekly_plan",
        ]
    finally:
        runtime.dispose()


def test_change_marker_requires_real_explicit_write_transaction(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        session = runtime.session()
        try:
            with pytest.raises(continuity.ContinuityTransactionRequired):
                continuity.mark_effective_change(session, "theme")
            session.rollback()
            with pytest.raises(continuity.ContinuityTransactionRequired):
                continuity.mark_effective_change_if(
                    session, "theme", {"same": 1}, {"same": 1}
                )
            session.rollback()
            with session.begin():
                with pytest.raises(
                    continuity.ContinuityTransactionRequired
                ):
                    continuity.mark_effective_change(session, "theme")
                with pytest.raises(
                    continuity.ContinuityTransactionRequired
                ):
                    continuity.mark_effective_change_if(
                        session, "theme", {"same": 1}, {"same": 1}
                    )
            session.rollback()
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 0
    finally:
        runtime.dispose()


def test_savepoint_commit_rollback_and_full_rollback(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        baseline = _raw_state(runtime.db_path)

        def seq_and_modules():
            state = _raw_state(runtime.db_path)
            return state["change_seq"], state["modules"]

        # 1) outer no change, nested edit rolled back -> zero
        session = runtime.session()
        try:
            begin_immediate(session)
            nested = session.begin_nested()
            continuity.mark_effective_change(session, "inner_rollback")
            nested.rollback()
            session.commit()
        finally:
            session.close()
        assert seq_and_modules() == (0, None)

        # 2) nested committed -> one change, markers merged at outer commit
        session = runtime.session()
        try:
            begin_immediate(session)
            nested = session.begin_nested()
            continuity.mark_effective_change(session, "inner_commit")
            nested.commit()
            session.commit()
        finally:
            session.close()
        assert seq_and_modules() == (1, ["inner_commit"])

        # 3) outer edit + nested rollback -> outer change only, once
        session = runtime.session()
        try:
            begin_immediate(session)
            continuity.mark_effective_change(session, "outer_kept")
            nested = session.begin_nested()
            continuity.mark_effective_change(session, "child_dropped")
            nested.rollback()
            session.commit()
        finally:
            session.close()
        assert seq_and_modules() == (2, ["outer_kept"])

        # 4) outer edit + nested commit -> union of modules, once
        session = runtime.session()
        try:
            begin_immediate(session)
            continuity.mark_effective_change(session, "outer")
            nested = session.begin_nested()
            continuity.mark_effective_change(session, "child")
            nested.commit()
            session.commit()
        finally:
            session.close()
        assert seq_and_modules() == (3, ["child", "outer"])

        # 5) full outer rollback discards all markers and sequence update
        before_rollback = _raw_state(runtime.db_path)
        session = runtime.session()
        try:
            begin_immediate(session)
            continuity.mark_effective_change(session, "outer_undo")
            with savepoint(session):
                continuity.mark_effective_change(session, "inner_undo")
            session.rollback()
        finally:
            session.close()
        after_rollback = _raw_state(runtime.db_path)
        assert after_rollback["change_seq"] == before_rollback["change_seq"]
        assert after_rollback["modules"] == before_rollback["modules"]
        assert after_rollback["last_change_at"] == before_rollback[
            "last_change_at"
        ]
        assert _raw_state(runtime.db_path)["lineage_id"] == baseline[
            "lineage_id"
        ]

        # 6) nested rollback then outer mark in same transaction -> once
        session = runtime.session()
        try:
            begin_immediate(session)
            nested = session.begin_nested()
            continuity.mark_effective_change(session, "discard")
            nested.rollback()
            continuity.mark_effective_change(session, "after_rollback")
            session.commit()
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == before_rollback["change_seq"] + 1
        assert state["modules"] == ["after_rollback"]
    finally:
        runtime.dispose()


def test_actual_sql_savepoint_identity_and_net_zero(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime, display_name="A")

        def observed():
            raw = _raw_state(runtime.db_path)
            connection = _connect(runtime.db_path)
            try:
                display = connection.execute(
                    "SELECT display_name FROM local_profile WHERE id=?",
                    (profile_id,),
                ).fetchone()[0]
                school = connection.execute(
                    "SELECT school_name FROM local_settings"
                ).fetchone()[0]
            finally:
                connection.close()
            return (
                display,
                school,
                raw["change_seq"],
                raw["modules"],
            )

        assert observed() == ("A", "WD1 合成幼儿园", 0, None)

        # Exact reported counterexample: outer -> a -> b, rollback b, mutate
        # and mark inside a, rollback a, commit outer.  Identity (not dict
        # equality) must remove b/a frames and restore the original slot.
        session = runtime.session()
        try:
            begin_immediate(session)
            nested_a = session.begin_nested()
            nested_b = session.begin_nested()
            nested_b.rollback()
            session.execute(
                text(
                    "UPDATE local_profile SET display_name='B' WHERE id=:pid"
                ),
                {"pid": profile_id},
            )
            continuity.mark_effective_change_if(
                session, "profile", "A", "B"
            )
            nested_a.rollback()
            session.commit()
        except BaseException:
            rollback(session)
            raise
        finally:
            session.close()
        assert observed() == ("A", "WD1 合成幼儿园", 0, None)

        # Same transaction A→B then B→A is net zero, even with flushes.
        session = runtime.session()
        try:
            begin_immediate(session)
            for before, after in (("A", "B"), ("B", "A")):
                session.execute(
                    text(
                        "UPDATE local_profile SET display_name=:name "
                        "WHERE id=:pid"
                    ),
                    {"name": after, "pid": profile_id},
                )
                session.flush()
                continuity.mark_effective_change_if(
                    session, "profile", before, after
                )
            session.commit()
        except BaseException:
            rollback(session)
            raise
        finally:
            session.close()
        assert observed() == ("A", "WD1 合成幼儿园", 0, None)

        # Same module, two keys/records: key1 returns to original (zero),
        # key2 really changes (one outer increment, module once).
        session = runtime.session()
        try:
            begin_immediate(session)
            session.execute(
                text(
                    "UPDATE local_profile SET display_name='B' WHERE id=:pid"
                ),
                {"pid": profile_id},
            )
            continuity.mark_effective_change_if(
                session, "profile", "A", "B", key=("profile", "display_name")
            )
            session.execute(
                text(
                    "UPDATE local_profile SET display_name='A' WHERE id=:pid"
                ),
                {"pid": profile_id},
            )
            continuity.mark_effective_change_if(
                session, "profile", "B", "A", key=("profile", "display_name")
            )
            session.execute(
                text("UPDATE local_settings SET school_name='新园名'")
            )
            continuity.mark_effective_change_if(
                session,
                "profile",
                "WD1 合成幼儿园",
                "新园名",
                key=("settings", "school_name"),
            )
            session.commit()
        except BaseException:
            rollback(session)
            raise
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 1
        assert state["modules"] == ["profile"]
        assert observed() == ("A", "新园名", 1, ["profile"])

        # Another transaction where both keyed slots are net zero adds zero.
        session = runtime.session()
        try:
            begin_immediate(session)
            session.execute(
                text(
                    "UPDATE local_settings SET school_name='临时名'"
                )
            )
            continuity.mark_effective_change_if(
                session,
                "profile",
                "新园名",
                "临时名",
                key=("settings", "school_name"),
            )
            session.execute(
                text("UPDATE local_settings SET school_name='新园名'")
            )
            continuity.mark_effective_change_if(
                session,
                "profile",
                "临时名",
                "新园名",
                key=("settings", "school_name"),
            )
            continuity.mark_effective_change_if(
                session,
                "profile",
                "A",
                "A",
                key=("profile", "display_name"),
            )
            session.commit()
        except BaseException:
            rollback(session)
            raise
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 1
        assert state["modules"] == ["profile"]

        # Two truly changed keys in separate transactions each add one.
        for first, second in (("A", "A1"), ("A1", "A2")):
            session = runtime.session()
            try:
                begin_immediate(session)
                session.execute(
                    text(
                        "UPDATE local_profile SET display_name=:name "
                        "WHERE id=:pid"
                    ),
                    {"name": second, "pid": profile_id},
                )
                continuity.mark_effective_change_if(
                    session,
                    "profile",
                    first,
                    second,
                    key=("profile", "display_name"),
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
            finally:
                session.close()
        assert observed()[0] == "A2"
        assert _raw_state(runtime.db_path)["change_seq"] == 3
    finally:
        runtime.dispose()


def test_same_head_package_restore_preserves_lineage_and_sequence(tmp_path):
    from app.local.restore_service import RestoreCore
    from app.local.restore_types import MaintenanceHooks

    source = tmp_path / "source"
    runtime = _runtime(source)
    package = tmp_path / "same-head.kgmbackup"
    try:
        _initialize(runtime, display_name="同头恢复教师")
        _mark_change(runtime, "weekly_plan")
        _mark_change(runtime, "profile")
        before = _raw_state(runtime.db_path)
        assert before["change_seq"] == 2
        assert before["modules"] == ["profile"]
        service = SnapshotService(
            runtime,
            app_version=APP_VERSION,
            source_identity=dict(SOURCE_IDENTITY),
        )
        created = service.create(
            package, password=None, cancel=threading.Event()
        )
        assert created.manifest["database_revision"] == NEW_HEAD
        verified = service.verify(
            package, password=None, cancel=threading.Event()
        )
        service.discard_verified(verified)
    finally:
        runtime.dispose()

    class Hooks(MaintenanceHooks):
        def wait_host_idle(self, cancel: threading.Event) -> bool:
            return not cancel.is_set()

        def stop_transport(self) -> bool:
            return True

    restore_root = tmp_path / "restored"
    target_runtime = _runtime(restore_root)
    try:
        core = RestoreCore(
            target_runtime,
            app_version=APP_VERSION,
            source_identity=dict(SOURCE_IDENTITY),
        )
        preview = core.preview(
            package,
            None,
            operation_id=uuid.uuid4().hex,
            cancel=threading.Event(),
        )
        assert preview.profile_present is True
        assert preview.source_revision == NEW_HEAD
        prepared = core.prepare(preview, cancel=threading.Event())
        installed = core.install(
            prepared, hooks=Hooks(), cancel=threading.Event()
        )
        assert installed.state == "installed_retired"
        assert core.reopen().state == "reopened"
    finally:
        target_runtime.dispose()
    cold = _runtime(restore_root)
    try:
        after = _raw_state(cold.db_path)
        assert after["profile_id"] == before["profile_id"]
        assert after["lineage_id"] == before["lineage_id"]
        assert after["change_seq"] == 2
        assert after["last_change_at"] == before["last_change_at"]
        assert after["modules"] == ["profile"]
    finally:
        cold.dispose()


def test_reset_clears_state_and_rebuild_gets_new_lineage(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)
        _mark_change(runtime, "weekly_plan")
        old = _raw_state(runtime.db_path)
        assert old["change_seq"] == 1
        session = runtime.session()
        try:
            summary = reset_service.reset_teacher_data(
                session,
                profile_id=profile_id,
                data_dir=runtime.data_dir,
            )
            assert summary["cleared"].get("local_continuity_state") == 1
        finally:
            session.close()
        assert _count(runtime.db_path, "local_continuity_state") == 0
        assert _count(runtime.db_path, "local_profile") == 0

        new_profile_id = _initialize(
            runtime,
            request_id=REINIT_REQUEST,
            display_name="WD1 批02 新档案",
        )
        new = _raw_state(runtime.db_path)
        assert new["profile_id"] == new_profile_id
        assert new["lineage_id"] != old["lineage_id"]
        assert new["change_seq"] == 0
        assert new["last_change_at"] is None
        assert new["modules"] is None
    finally:
        runtime.dispose()


def test_old_0030_head_upgrade_preserves_old_ddl_and_creates_initial_state(
    tmp_path,
):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = data_dir / "kindergarten.db"
    alembic_command.upgrade(alembic_config(db_path), OLD_HEAD)
    with pytest.raises(sqlite3.OperationalError):
        connection = sqlite3.connect(str(db_path))
        try:
            connection.execute(
                "SELECT * FROM local_continuity_state"
            ).fetchall()
        finally:
            connection.close()
    # Build a real profile at the old head with the existing service code.
    from app.local.sqlite import create_local_engine
    from sqlalchemy.orm import sessionmaker

    old_engine = create_local_engine(db_path)
    try:
        factory = sessionmaker(
            bind=old_engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )
        session = factory()
        try:
            profile_service.initialize(
                session,
                normalize_initialization(
                    request_id=INIT_REQUEST,
                    display_name="WD1 旧头 0030",
                    class_name="中一班",
                    grade="middle",
                    term_name="秋季学期",
                    start_date="2026-09-07",
                    end_date="2026-10-30",
                    school_name="WD1 合成幼儿园",
                ),
                as_of_date=date(2026, 9, 8),
            )
            session.commit()
            old_profile_id = session.query(LocalProfile.id).scalar()
        finally:
            session.close()
    finally:
        old_engine.dispose()
    connection = sqlite3.connect(str(db_path))
    try:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        original_sql = {
            name: connection.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                (name,),
            ).fetchone()[0]
            for name in tables
        }
        core_tables = [
            name
            for name in (
                "local_profile",
                "local_settings",
                "local_classes",
                "local_terms",
                "local_calendar_revisions",
                "local_calendar_days",
            )
            if name in tables
        ]
        old_rows = {}
        for name in core_tables:
            quoted = '"' + name.replace('"', '""') + '"'
            rows = connection.execute(
                f"SELECT * FROM {quoted} ORDER BY 1"
            ).fetchall()
            old_rows[name] = hashlib.sha256(
                repr(rows).encode("utf-8")
            ).hexdigest()
        assert "local_continuity_state" not in tables
        assert "local_snapshot_source" not in tables
    finally:
        connection.close()

    runtime = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    try:
        runtime.prepare()
        assert runtime.current_revision == NEW_HEAD
        connection = sqlite3.connect(str(db_path))
        try:
            new_tables = [
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
            ]
            assert "local_continuity_state" in new_tables
            assert "local_snapshot_source" in new_tables
            assert set(original_sql) <= set(new_tables)
            for name, sql in original_sql.items():
                actual = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                    (name,),
                ).fetchone()[0]
                assert actual == sql, name
            for name, expected_hash in old_rows.items():
                quoted = '"' + name.replace('"', '""') + '"'
                rows = connection.execute(
                    f"SELECT * FROM {quoted} ORDER BY 1"
                ).fetchall()
                actual_hash = hashlib.sha256(
                    repr(rows).encode("utf-8")
                ).hexdigest()
                assert actual_hash == expected_hash, name
        finally:
            connection.close()
        state = _raw_state(db_path)
        assert state["profile_id"] == old_profile_id
        assert state["change_seq"] == 0
        assert state["last_change_at"] is None
        assert state["modules"] is None
        continuity.validate_database_state(db_path)
    finally:
        runtime.dispose()


def test_earlier_0029_head_upgrade_creates_initial_continuity_state(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = data_dir / "kindergarten.db"
    alembic_command.upgrade(alembic_config(db_path), EARLIER_HEAD)
    from app.local.sqlite import create_local_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_local_engine(db_path)
    try:
        factory = sessionmaker(
            bind=engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )
        session = factory()
        try:
            profile_service.initialize(
                session,
                normalize_initialization(
                    request_id=INIT_REQUEST,
                    display_name="WD1 更早头 0029",
                    class_name="中一班",
                    grade="middle",
                    term_name="秋季学期",
                    start_date="2026-09-07",
                    end_date="2026-10-30",
                    school_name="WD1 合成幼儿园",
                ),
                as_of_date=date(2026, 9, 8),
            )
            session.commit()
            old_profile_id = session.query(LocalProfile.id).scalar()
            old_display_name = session.query(
                LocalProfile.display_name
            ).scalar()
        finally:
            session.close()
    finally:
        engine.dispose()
    runtime = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    try:
        runtime.prepare()
        assert runtime.current_revision == NEW_HEAD
        state = _raw_state(db_path)
        assert state["profile_id"] == old_profile_id
        assert state["change_seq"] == 0
        assert state["last_change_at"] is None
        assert state["modules"] is None
        assert 16 <= len(state["lineage_id"]) <= 64
        connection = sqlite3.connect(str(db_path))
        try:
            assert (
                connection.execute(
                    "SELECT display_name FROM local_profile"
                ).fetchone()[0]
                == old_display_name
            )
        finally:
            connection.close()
        continuity.validate_database_state(db_path)
    finally:
        runtime.dispose()


def test_backup_strict_validation_and_manifest_unchanged(tmp_path):
    runtime = _runtime(tmp_path / "source")
    try:
        _initialize(runtime)
        _mark_change(runtime, "weekly_plan")
        service = SnapshotService(
            runtime,
            app_version=APP_VERSION,
            source_identity=dict(SOURCE_IDENTITY),
        )
        package = tmp_path / "new-head.kgmbackup"
        created = service.create(
            package, password=None, cancel=threading.Event()
        )
        assert created.manifest["database_revision"] == NEW_HEAD
        assert created.manifest["format_version"] == 1
        assert set(created.manifest) == EXPECTED_MANIFEST_ROOT
        verified = service.verify(
            package, password=None, cancel=threading.Event()
        )
        try:
            assert verified.manifest["database_revision"] == NEW_HEAD
            copy_dir = tmp_path / "copies"
            copy_dir.mkdir()
            valid_db = copy_dir / "valid.db"
            _copy_database(runtime.db_path, valid_db)
            backup_validate.validate_database(
                valid_db,
                migrate_old=False,
                require_current=True,
                scratch_dir=copy_dir,
            )

            def tamper(name: str, mutate) -> Path:
                target = copy_dir / f"{name}.db"
                _copy_database(runtime.db_path, target)
                connection = sqlite3.connect(str(target))
                try:
                    mutate(connection)
                    connection.commit()
                finally:
                    connection.close()
                return target

            extra_table = tamper(
                "extra_table",
                lambda c: c.execute(
                    "CREATE TABLE local_wd1_rogue (id TEXT)"
                ),
            )
            with pytest.raises(
                backup_validate.BackupValidationError
            ) as caught:
                backup_validate.validate_database(
                    extra_table,
                    migrate_old=False,
                    require_current=True,
                    scratch_dir=copy_dir,
                )
            assert caught.value.code == "BACKUP_DB_SCHEMA_UNTRUSTED"

            missing_state = tamper(
                "missing_state",
                lambda c: c.execute(
                    "DELETE FROM local_continuity_state"
                ),
            )
            with pytest.raises(
                backup_validate.BackupValidationError
            ) as caught:
                backup_validate.validate_database(
                    missing_state,
                    migrate_old=False,
                    require_current=True,
                    scratch_dir=copy_dir,
                )
            assert caught.value.code == "BACKUP_DB_LOGICAL_INVALID"

            bad_state = tamper(
                "bad_state",
                lambda c: (
                    c.execute("PRAGMA ignore_check_constraints=ON"),
                    c.execute(
                        "UPDATE local_continuity_state SET "
                        "change_seq=2, last_change_at='2026-12-31 00:00:00', "
                        "changed_modules_json='[\"x\",\"x\"]'"
                    ),
                ),
            )
            with pytest.raises(
                backup_validate.BackupValidationError
            ) as caught:
                backup_validate.validate_database(
                    bad_state,
                    migrate_old=False,
                    require_current=True,
                    scratch_dir=copy_dir,
                )
            assert caught.value.code == "BACKUP_DB_LOGICAL_INVALID"
        finally:
            service.discard_verified(verified)
    finally:
        runtime.dispose()


@pytest.mark.parametrize(
    "case",
    [
        "delete_row",
        "negative_seq",
        "short_lineage",
        "bad_modules",
        "missing_change_time",
        "mismatch_profile",
        "bad_timestamp",
        "extra_column",
        "drop_table",
    ],
)
def test_runtime_rejects_corrupt_continuity_state(tmp_path, case):
    base = tmp_path / "base"
    runtime = _runtime(base)
    try:
        _initialize(runtime)
        _mark_change(runtime, "weekly_plan")
    finally:
        runtime.dispose()
    target = tmp_path / "case"
    shutil.copytree(base, target)
    db_path = target / "data" / "kindergarten.db"
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("PRAGMA ignore_check_constraints=ON")
        if case == "delete_row":
            connection.execute("DELETE FROM local_continuity_state")
        elif case == "negative_seq":
            connection.execute(
                "UPDATE local_continuity_state SET change_seq=-1"
            )
        elif case == "short_lineage":
            connection.execute(
                "UPDATE local_continuity_state SET lineage_id='short'"
            )
        elif case == "bad_modules":
            connection.execute(
                "UPDATE local_continuity_state SET "
                "changed_modules_json='[\"x\",\"x\"]'"
            )
        elif case == "missing_change_time":
            connection.execute(
                "UPDATE local_continuity_state SET last_change_at=NULL"
            )
        elif case == "mismatch_profile":
            connection.execute("PRAGMA foreign_keys=OFF")
            connection.execute(
                "UPDATE local_continuity_state SET profile_id='mismatch'"
            )
        elif case == "bad_timestamp":
            connection.execute(
                "UPDATE local_continuity_state SET change_seq=1, "
                "last_change_at='invalid', changed_modules_json='[\"profile\"]'"
            )
        elif case == "extra_column":
            connection.execute(
                "ALTER TABLE local_continuity_state "
                "ADD COLUMN unapproved INTEGER"
            )
        elif case == "drop_table":
            connection.execute("DROP TABLE local_continuity_state")
        connection.commit()
    finally:
        connection.close()
    broken = LocalRuntime(target / "data", credential_root=target / "cred")
    try:
        with pytest.raises(LocalDatabaseStateError) as caught:
            broken.prepare()
        assert caught.value.code == "LOCAL_CONTINUITY_STATE_INVALID"
    finally:
        broken.dispose()


def test_prepare_and_reopen_reject_untrusted_continuity_schema(tmp_path):
    base = tmp_path / "base"
    runtime = _runtime(base)
    try:
        _initialize(runtime, display_name="DDL Control Teacher")
        _mark_change(runtime, "profile")
        baseline = _raw_state(runtime.db_path)
        assert baseline["change_seq"] == 1
    finally:
        runtime.dispose()

    for case in UNTRUSTED_SCHEMA_CASES:
        prepare_root = tmp_path / f"prepare_{case}"
        shutil.copytree(base, prepare_root)
        prepare_db = prepare_root / "data" / "kindergarten.db"
        _tamper_continuity_schema(prepare_db, case)
        schema_scratch = tmp_path / f"scratch_{case}"
        schema_scratch.mkdir()
        with pytest.raises(
            backup_validate.BackupValidationError
        ) as backup_caught:
            backup_validate.validate_database(
                prepare_db,
                migrate_old=False,
                require_current=True,
                scratch_dir=schema_scratch,
            )
        assert backup_caught.value.code == "BACKUP_DB_SCHEMA_UNTRUSTED"
        broken = LocalRuntime(
            prepare_root / "data",
            credential_root=prepare_root / "cred",
        )
        try:
            with pytest.raises(LocalDatabaseStateError) as caught:
                broken.prepare()
            assert caught.value.code == "LOCAL_CONTINUITY_STATE_INVALID"
            assert broken._engine is None
        finally:
            broken.dispose()

        reopen_root = tmp_path / f"reopen_{case}"
        shutil.copytree(base, reopen_root)
        reopen_runtime = LocalRuntime(
            reopen_root / "data",
            credential_root=reopen_root / "cred",
        )
        reopen_runtime.prepare()
        try:
            reopen_runtime.close_engine_keep_lock()
            _tamper_continuity_schema(
                reopen_root / "data" / "kindergarten.db", case
            )
            with pytest.raises(LocalDatabaseStateError) as caught:
                reopen_runtime.reopen_after_restore()
            assert caught.value.code == "LOCAL_CONTINUITY_STATE_INVALID"
            assert reopen_runtime._engine is None
        finally:
            reopen_runtime.dispose()

    # Normal control: trusted 0031 schema still opens and advances once.
    control = LocalRuntime(base / "data", credential_root=base / "cred")
    try:
        control.prepare()
        before = _raw_state(control.db_path)
        assert before["lineage_id"] == baseline["lineage_id"]
        assert before["change_seq"] == 1
        _mark_change(control, "weekly_plan")
        after = _raw_state(control.db_path)
        assert after["lineage_id"] == before["lineage_id"]
        assert after["change_seq"] == 2
        assert after["modules"] == ["weekly_plan"]
    finally:
        control.dispose()


def test_commit_trigger_that_blocks_expected_increment_rolls_back(tmp_path):
    runtime = _runtime(tmp_path / "trigger_case")
    try:
        profile_id = _initialize(runtime, display_name="A")
        before = _raw_state(runtime.db_path)
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            connection.execute(
                "CREATE TRIGGER edited AFTER UPDATE OF change_seq "
                "ON local_continuity_state BEGIN "
                "UPDATE local_continuity_state "
                "SET change_seq=OLD.change_seq; END"
            )
            connection.commit()
        finally:
            connection.close()

        session = runtime.session()
        try:
            with pytest.raises(LocalError) as caught:
                begin_immediate(session)
                session.execute(
                    text(
                        "UPDATE local_profile SET display_name='B' "
                        "WHERE id=:pid"
                    ),
                    {"pid": profile_id},
                )
                assert continuity.mark_effective_change_if(
                    session, "profile", "A", "B"
                ) is True
                session.commit()
        except BaseException:
            rollback(session)
            raise
        finally:
            session.close()
        assert getattr(caught.value, "code", None) == (
            "LOCAL_CONTINUITY_STATE_INVALID"
        )

        after = _raw_state(runtime.db_path)
        assert after["profile_id"] == before["profile_id"]
        assert after["lineage_id"] == before["lineage_id"]
        assert after["change_seq"] == 0
        assert after["last_change_at"] is None
        assert after["modules"] is None
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            assert connection.execute(
                "SELECT display_name FROM local_profile WHERE id=?",
                (profile_id,),
            ).fetchone()[0] == "A"
        finally:
            connection.close()
    finally:
        runtime.dispose()


def test_context_savepoints_and_nested_merges(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)

        def state():
            raw = _raw_state(runtime.db_path)
            return raw["change_seq"], raw["modules"]

        # Context-manager savepoint commits -> marker merges into outer once.
        session = runtime.session()
        try:
            begin_immediate(session)
            with savepoint(session):
                continuity.mark_effective_change(session, "context_keep")
            session.commit()
        finally:
            session.close()
        assert state() == (1, ["context_keep"])

        # Context-manager savepoint exception -> only its marker is discarded.
        session = runtime.session()
        try:
            begin_immediate(session)
            with pytest.raises(RuntimeError):
                with savepoint(session):
                    continuity.mark_effective_change(session, "context_lost")
                    raise RuntimeError("rollback nested")
            continuity.mark_effective_change(session, "outer_after")
            session.commit()
        finally:
            session.close()
        assert state() == (2, ["outer_after"])

        # Outer + committed nested + rolled-back nested merge once.
        session = runtime.session()
        try:
            begin_immediate(session)
            continuity.mark_effective_change(session, "outer_a")
            with savepoint(session):
                continuity.mark_effective_change(session, "nested_a")
            with pytest.raises(RuntimeError):
                with savepoint(session):
                    continuity.mark_effective_change(session, "nested_b")
                    raise RuntimeError("discard b")
            continuity.mark_effective_change(session, "outer_b")
            session.commit()
        finally:
            session.close()
        assert state() == (3, ["nested_a", "outer_a", "outer_b"])

        # Nested commit followed by outer rollback discards every marker.
        session = runtime.session()
        try:
            begin_immediate(session)
            continuity.mark_effective_change(session, "outer_undo")
            with savepoint(session):
                continuity.mark_effective_change(session, "nested_undo")
            session.rollback()
        finally:
            session.close()
        assert state() == (3, ["nested_a", "outer_a", "outer_b"])

        # Two-level nested: inner rollback is dropped, level-1 commit merges.
        session = runtime.session()
        try:
            begin_immediate(session)
            continuity.mark_effective_change(session, "level0")
            with savepoint(session):
                continuity.mark_effective_change(session, "level1")
                with pytest.raises(RuntimeError):
                    with savepoint(session):
                        continuity.mark_effective_change(session, "level2")
                        raise RuntimeError("drop level2")
            session.commit()
        finally:
            session.close()
        assert state() == (4, ["level0", "level1"])
    finally:
        runtime.dispose()


def test_raw_sql_value_comparison_and_independent_commits(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)
        session = runtime.session()
        try:
            begin_immediate(session)
            before = session.execute(
                text(
                    "SELECT display_name FROM local_profile WHERE id=:pid"
                ),
                {"pid": profile_id},
            ).scalar_one()
            session.execute(
                text(
                    "UPDATE local_profile SET display_name=:name WHERE id=:pid"
                ),
                {"name": "SECRET-WD1-RAW-MARKER", "pid": profile_id},
            )
            after = session.execute(
                text(
                    "SELECT display_name FROM local_profile WHERE id=:pid"
                ),
                {"pid": profile_id},
            ).scalar_one()
            assert after == "SECRET-WD1-RAW-MARKER"
            assert continuity.mark_effective_change_if(
                session, "profile", {"name": before}, {"name": after}
            ) is True
            session.commit()
        except BaseException:
            rollback(session)
            raise
        finally:
            session.close()
        state = _raw_state(runtime.db_path)
        assert state["change_seq"] == 1
        assert state["modules"] == ["profile"]
        datetime.strptime(
            state["last_change_at"], "%Y-%m-%d %H:%M:%S.%f"
        )
        raw_connection = sqlite3.connect(str(runtime.db_path))
        try:
            row = raw_connection.execute(
                "SELECT profile_id, lineage_id, change_seq, last_change_at, "
                "changed_modules_json, created_at "
                "FROM local_continuity_state"
            ).fetchone()
        finally:
            raw_connection.close()
        assert "SECRET-WD1-RAW-MARKER" not in repr(row)

        # Second independent commit increments once; same-value commit zero.
        session = runtime.session()
        try:
            begin_immediate(session)
            session.execute(
                text(
                    "UPDATE local_profile SET display_name=:name WHERE id=:pid"
                ),
                {"name": "SECOND-WD1-VALUE", "pid": profile_id},
            )
            assert continuity.mark_effective_change_if(
                session,
                "profile",
                {"name": "SECRET-WD1-RAW-MARKER"},
                {"name": "SECOND-WD1-VALUE"},
            ) is True
            session.commit()
        finally:
            session.close()
        assert _raw_state(runtime.db_path)["change_seq"] == 2

        session = runtime.session()
        try:
            begin_immediate(session)
            same = session.execute(
                text(
                    "SELECT display_name FROM local_profile WHERE id=:pid"
                ),
                {"pid": profile_id},
            ).scalar_one()
            session.execute(
                text(
                    "UPDATE local_profile SET display_name=:name WHERE id=:pid"
                ),
                {"name": same, "pid": profile_id},
            )
            assert continuity.mark_effective_change_if(
                session, "profile", {"name": same}, {"name": same}
            ) is False
            session.commit()
        finally:
            session.close()
        final = _raw_state(runtime.db_path)
        assert final["change_seq"] == 2
        assert final["modules"] == ["profile"]
    finally:
        runtime.dispose()


def test_initialization_failure_rolls_back_profile_and_state(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path)
    try:
        original = continuity.create_continuity_state

        def fail_after_add(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("injected continuity failure")

        with monkeypatch.context() as patch:
            patch.setattr(
                continuity, "create_continuity_state", fail_after_add
            )
            with pytest.raises(RuntimeError):
                _initialize(runtime)
        assert _count(runtime.db_path, "local_profile") == 0
        assert _count(runtime.db_path, "local_continuity_state") == 0
        assert _count(runtime.db_path, "local_classes") == 0
        profile_id = _initialize(runtime)
        state = _raw_state(runtime.db_path)
        assert state["profile_id"] == profile_id
        assert state["change_seq"] == 0
        assert state["modules"] is None
    finally:
        runtime.dispose()


def test_reopen_after_restore_preserves_or_refuses_continuity(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        profile_id = _initialize(runtime)
        _mark_change(runtime, "weekly_plan")
        before = _raw_state(runtime.db_path)
        runtime.close_engine_keep_lock()
        runtime.reopen_after_restore()
        after = _raw_state(runtime.db_path)
        assert after["profile_id"] == profile_id
        assert after["lineage_id"] == before["lineage_id"]
        assert after["change_seq"] == 1
        assert after["modules"] == ["weekly_plan"]
        runtime.close_engine_keep_lock()
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            connection.execute(
                "UPDATE local_continuity_state SET "
                "changed_modules_json=NULL"
            )
            connection.commit()
        finally:
            connection.close()
        with pytest.raises(LocalDatabaseStateError) as caught:
            runtime.reopen_after_restore()
        assert caught.value.code == "LOCAL_CONTINUITY_STATE_INVALID"
        assert runtime._engine is None
    finally:
        runtime.dispose()


@pytest.mark.parametrize(
    ("case", "expected_code"),
    [
        ("bad_lineage", "BACKUP_DB_LOGICAL_INVALID"),
        ("bad_timestamp", "BACKUP_DB_LOGICAL_INVALID"),
        ("bad_created_at", "BACKUP_DB_LOGICAL_INVALID"),
        ("bad_seq_type", "BACKUP_DB_LOGICAL_INVALID"),
        ("zero_with_modules", "BACKUP_DB_LOGICAL_INVALID"),
        ("unsorted_modules", "BACKUP_DB_LOGICAL_INVALID"),
        ("extra_column", "BACKUP_DB_SCHEMA_UNTRUSTED"),
        ("missing_table", "BACKUP_DB_SCHEMA_UNTRUSTED"),
    ],
)
def test_backup_validation_strict_continuity_tamper_matrix(
    tmp_path, case, expected_code
):
    base = tmp_path / "source"
    runtime = _runtime(base)
    try:
        _initialize(runtime)
        _mark_change(runtime, "weekly_plan")
        copy_dir = tmp_path / "copies"
        copy_dir.mkdir()
        target = copy_dir / f"{case}.db"
        _copy_database(runtime.db_path, target)
        connection = sqlite3.connect(str(target))
        try:
            connection.execute("PRAGMA ignore_check_constraints=ON")
            if case == "bad_lineage":
                connection.execute(
                    "UPDATE local_continuity_state SET lineage_id='bad!'"
                )
            elif case == "bad_timestamp":
                connection.execute(
                    "UPDATE local_continuity_state SET "
                    "last_change_at='not-a-timestamp'"
                )
            elif case == "bad_created_at":
                connection.execute(
                    "UPDATE local_continuity_state SET created_at='bad'"
                )
            elif case == "bad_seq_type":
                connection.execute(
                    "UPDATE local_continuity_state SET change_seq='x'"
                )
            elif case == "zero_with_modules":
                connection.execute(
                    "UPDATE local_continuity_state SET change_seq=0, "
                    "last_change_at=NULL, changed_modules_json='[]'"
                )
            elif case == "unsorted_modules":
                connection.execute(
                    "UPDATE local_continuity_state SET "
                    "changed_modules_json='[\"z\",\"a\"]'"
                )
            elif case == "extra_column":
                connection.execute(
                    "ALTER TABLE local_continuity_state "
                    "ADD COLUMN rogue TEXT"
                )
            elif case == "missing_table":
                connection.execute("DROP TABLE local_continuity_state")
            connection.commit()
        finally:
            connection.close()
        with pytest.raises(backup_validate.BackupValidationError) as caught:
            backup_validate.validate_database(
                target,
                migrate_old=False,
                require_current=True,
                scratch_dir=copy_dir,
            )
        assert caught.value.code == expected_code
    finally:
        runtime.dispose()


def test_old_0030_backup_source_migrates_strictly_to_new_head(tmp_path):
    fixture_root = tmp_path / "old_fixture"
    fixture_root.mkdir()
    data_dir = fixture_root / "data"
    data_dir.mkdir()
    db_path = data_dir / "kindergarten.db"
    alembic_command.upgrade(alembic_config(db_path), OLD_HEAD)
    from app.local.sqlite import create_local_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_local_engine(db_path)
    try:
        factory = sessionmaker(
            bind=engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )
        session = factory()
        try:
            profile_service.initialize(
                session,
                normalize_initialization(
                    request_id=INIT_REQUEST,
                    display_name="WD1 旧包 0030",
                    class_name="中一班",
                    grade="middle",
                    term_name="秋季学期",
                    start_date="2026-09-07",
                    end_date="2026-10-30",
                    school_name="WD1 合成幼儿园",
                ),
                as_of_date=date(2026, 9, 8),
            )
            session.commit()
        finally:
            session.close()
    finally:
        engine.dispose()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    facts = backup_validate.inspect_source_database(
        db_path, scratch_dir=scratch
    )
    assert facts["source_revision"] == OLD_HEAD
    copy_path = scratch / "old-copy.db"
    _copy_database(db_path, copy_path)
    validated = backup_validate.validate_database(
        copy_path, migrate_old=True, scratch_dir=scratch
    )
    assert validated["source_revision"] == OLD_HEAD
    assert validated["revision"] == NEW_HEAD
    assert _raw_state(copy_path)["change_seq"] == 0
    continuity.validate_database_state(copy_path)

    # Explicit historical target stops at 0030 after strict validation.
    exact_copy = scratch / "old-copy-exact-0030.db"
    _copy_database(db_path, exact_copy)
    exact = backup_validate.validate_database(
        exact_copy,
        migrate_old=True,
        require_current=False,
        scratch_dir=scratch,
        target_revision=OLD_HEAD,
    )
    assert exact["source_revision"] == OLD_HEAD
    assert exact["revision"] == OLD_HEAD
    assert exact["head_revision"] == NEW_HEAD
    connection = sqlite3.connect(str(exact_copy))
    try:
        assert connection.execute(
            "SELECT version_num FROM local_alembic_version"
        ).fetchone()[0] == OLD_HEAD
        assert connection.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' "
            "AND name='local_continuity_state'"
        ).fetchone()[0] == 0
    finally:
        connection.close()

    for kwargs in (
        {
            "target_revision": OLD_HEAD,
            "require_current": True,
        },
        {"target_revision": "99999999_9999_unknown"},
        {"target_revision": EARLIER_HEAD},
        {"target_revision": OLD_HEAD, "migrate_old": False},
    ):
        candidate = scratch / f"reject-{uuid.uuid4().hex}.db"
        _copy_database(db_path, candidate)
        call = {
            "migrate_old": True,
            "require_current": False,
            "scratch_dir": scratch,
        }
        call.update(kwargs)
        with pytest.raises(
            backup_validate.BackupValidationError
        ) as caught:
            backup_validate.validate_database(candidate, **call)
        assert caught.value.code == "BACKUP_DB_REVISION_UNSUPPORTED"
