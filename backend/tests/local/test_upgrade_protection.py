"""UP G2-01: positive regression tests for pre-upgrade protection.

Scope of this batch (tests only; no production changes yet):

* UP01: upgrading an old 0029 archive must produce both the existing pre-D2
  SQLite copy/manifest and a new, independently verifiable format-1 complete
  protection package *before* the migration transaction starts, while keeping
  the 72 -> 73 schema upgrade and all old data/resources intact.
* UP04: restoring only that complete protection package into an isolated empty
  root must restore the old business data and all registered resources without
  borrowing the original data root or WAL files.
* UP09: a failure at the post-COMMIT verification entry must keep the committed
  new head, and a subsequently reconstructed ``LocalRuntime`` instance (same
  process) must re-run verification before any startup writes.  It must not
  skip verification just because the head is 0030.
* Startup order: restore recovery runs first; both protection points exist
  before the explicit migration transaction; post-commit verification completes
  before startup calendar repair, weekly invalidation or prompt seeding.
* Positive control: a fixed failure injected at
  ``D1UpgradeGuard.after_migrations`` (before COMMIT) must roll back the
  migration transaction, preserving the old 0029 head, tables and resources,
  and must never reach post-commit verification or startup writes.

The tests use a fixed clock and deterministic fault injection only.  The old
0029 archive fixture is built from the repository's real Alembic migration
history and real business services, never by editing version rows or direct
table writes.  All synthetic files live under pytest's temporary directory; no
external evidence path is referenced.  The four protection tests are expected
to fail on the unmodified C baseline because production does not yet have the
independent complete protection point or the post-commit pending-verification
reconstruction path; the pre-COMMIT rollback control is expected to pass as a
positive baseline check.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from alembic import command as alembic_command
from PIL import Image
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.local import (
    backup_validate,
    credentials,
    d1_digest,
    restore_recovery,
)
from app.local import backup_snapshot as backup_snapshot_module
from app.local import base as base_module
from app.local import migrate as migrate_module
from app.local import runtime as runtime_module
from app.local.backup_snapshot import SnapshotService
from app.local.errors import LocalDatabaseStateError, LocalStorageError
from app.local.migrate import D1UpgradeGuard, alembic_config
from app.local.normalize import normalize_initialization
from app.local import profile_service
from app.local import todo_repository, todo_service
from app.local.restore_service import RestoreCore
from app.local.restore_types import MaintenanceHooks
from app.local.runtime import LocalRuntime
from app.local.sqlite import create_local_engine
from tests.local import backup_fixture_support as fixture
from tests.local.support import initialize_body


OLD_HEAD = "20261129_0029_local_collaboration_hint"
CURRENT_HEAD = "20261201_0030_local_weekly_domain"
PROMPT_SEED_TABLES = frozenset(
    {
        "local_personal_prompt_heads",
        "local_personal_prompt_versions",
        "local_prompt_bundles",
    }
)
CORE_BUSINESS_TABLES = (
    "local_profile",
    "local_classes",
    "local_terms",
    "local_calendar_revisions",
    "local_calendar_days",
    "local_settings",
    "local_todos",
    "local_observation_records",
    "local_observation_drafts",
    "local_observation_versions",
    "local_observation_draft_photos",
    "local_observation_version_photos",
    "local_observation_assets",
    "local_observation_asset_derivatives",
)
FIXED_UTC = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)
FIXED_STAMP = "20261229T120000Z"
EXPECTED_OLD_TABLES = 72
EXPECTED_NEW_TABLES = 73


class _FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):  # noqa: ANN001, ANN206
        if tz is None:
            return FIXED_UTC.replace(tzinfo=None)
        return FIXED_UTC.astimezone(tz)

    @classmethod
    def utcnow(cls):  # noqa: ANN206
        return FIXED_UTC.replace(tzinfo=None)


def _patch_fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fix clocks used by runtime, snapshot writer and future protection module."""
    monkeypatch.setattr(runtime_module, "datetime", _FixedDateTime)
    if isinstance(getattr(backup_snapshot_module, "datetime", None), type):
        monkeypatch.setattr(backup_snapshot_module, "datetime", _FixedDateTime)
    monkeypatch.setattr(base_module, "utc_now", lambda: FIXED_UTC.replace(tzinfo=None))
    if isinstance(getattr(migrate_module, "datetime", None), type):
        monkeypatch.setattr(migrate_module, "datetime", _FixedDateTime)
    try:
        from app.local import upgrade_protection as protection_module
    except ImportError:
        protection_module = None
    if protection_module is not None:
        attr = getattr(protection_module, "datetime", None)
        if isinstance(attr, type) and issubclass(attr, datetime):
            monkeypatch.setattr(protection_module, "datetime", _FixedDateTime)
        if hasattr(protection_module, "utc_now"):
            monkeypatch.setattr(
                protection_module, "utc_now", lambda: FIXED_UTC.replace(tzinfo=None)
            )


def _patch_memory_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    vault: dict[bytes, bytes] = {}

    def seal(plaintext: bytes, *_args, **_kwargs) -> bytes:
        token = b"up-g2-01-memory-" + os.urandom(32)
        vault[token] = bytes(plaintext)
        return token

    def unseal(token: bytes, *_args, **_kwargs) -> bytes:
        return vault[bytes(token)]

    monkeypatch.setattr(credentials, "_dpapi_protect", seal)
    monkeypatch.setattr(credentials, "_dpapi_unprotect", unseal)


class _RuntimeFacade:
    """Minimal runtime shape required by the observation asset service on 0029."""

    def __init__(self, data_dir: Path, db_path: Path, credential_root: Path):
        self.data_dir = data_dir
        self.db_path = db_path
        self.credential_root = credential_root


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _make_old_archive(root: Path) -> tuple[Path, Path]:
    """Build a valid, closed old 0029 archive using real Alembic and services."""
    data_dir = root / "data"
    data_dir.mkdir(parents=True)
    credential_root = root / "cred"
    db_path = data_dir / "kindergarten.db"
    alembic_command.upgrade(alembic_config(db_path), OLD_HEAD)

    engine = create_local_engine(db_path)
    session_factory = sessionmaker(
        bind=engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    facade = _RuntimeFacade(data_dir, db_path, credential_root)
    session = session_factory()
    try:
        profile_service.initialize(
            session,
            normalize_initialization(
                **initialize_body(start_date="2026-09-01", end_date="2026-12-31")
            ),
        )
        session.commit()
        profile_id = profile_service.require_context(
            session, date(2026, 9, 15)
        ).profile.id
        todo_service.create_todo(
            todo_repository.SqlTodoRepository(session, profile_id),
            request_id=uuid.uuid4().hex,
            title="UP G2-01 old archive todo",
            due_date="2026-09-16",
        )
        observation = fixture._create_observation(
            session,
            profile_id=profile_id,
            record_type="public",
            observation_date="2026-09-15",
            goal="UP G2-01 old archive observation",
            process="Old archive observation with four photos",
            environment="art-area",
        )
        observation_id = observation["observation_id"]
        asset_ids: list[str] = []
        for index in range(4):
            asset_ids.append(
                fixture._import_photo(
                    session,
                    facade,
                    profile_id=profile_id,
                    observation_id=observation_id,
                    payload=fixture._jpeg_bytes((160, 120), 4200 + index),
                    display_name=f"up-g2-01-photo-{index}.jpg",
                    caption=f"photo {index}",
                )
            )
        fixture._save_observation(
            session,
            profile_id=profile_id,
            observation_id=observation_id,
            payload={
                "observation_goal": "UP G2-01 old archive observation",
                "observation_process": "Old archive observation with four photos",
                "support_strategy": "historical version keeps all four photos",
            },
            photos=[
                {"asset_id": asset_id, "caption": f"photo {index}"}
                for index, asset_id in enumerate(asset_ids)
            ],
        )
        # Keep one asset only in history (removed from current draft) so the
        # fixture covers retained historical references as well.
        fixture._save_observation(
            session,
            profile_id=profile_id,
            observation_id=observation_id,
            payload={"support_strategy": "current draft retains three photos"},
            photos=[
                {"asset_id": asset_id, "caption": f"photo {index}"}
                for index, asset_id in enumerate(asset_ids[:3])
            ],
        )
        session.commit()
    finally:
        session.close()
        engine.dispose()
    return data_dir, db_path


def _proof(data_dir: Path) -> dict:
    """Read-only full-table and resource proof without exposing content."""
    db_path = data_dir / "kindergarten.db"
    tables: dict[str, dict[str, object]] = {}
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        foreign_keys = conn.execute("PRAGMA foreign_key_check").fetchall()
        head = d1_digest.single_revision(conn)
        schema = d1_digest.capture_schema(conn)
        business_digest = d1_digest.digest(conn, schema)
        names = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
        ]
        for name in names:
            quoted = '"' + name.replace('"', '""') + '"'
            rows = conn.execute(f"SELECT * FROM {quoted}").fetchall()
            tables[name] = {
                "rows": len(rows),
                "rows_sha256": hashlib.sha256(
                    repr(sorted(map(repr, rows))).encode("utf-8")
                ).hexdigest(),
            }
    resources = []
    for item in backup_validate.iter_registered_resources(db_path):
        relative = item["path"]
        path = data_dir.joinpath(*relative.split("/"))
        assert path.is_file(), f"registered resource missing: {relative}"
        actual = _sha256_file(path)
        assert actual == item["sha256"], f"registered resource hash mismatch: {relative}"
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            image.load()
        resources.append(
            {
                "path": relative,
                "kind": item["kind"],
                "bytes": path.stat().st_size,
                "sha256": actual,
            }
        )
    resources.sort(key=lambda item: item["path"])
    return {
        "head": head,
        "table_count": len(names),
        "tables": tables,
        "schema": schema,
        "business_digest": business_digest,
        "integrity": integrity,
        "foreign_key_violations": len(foreign_keys),
        "resources": resources,
    }


def _full_packages(data_dir: Path) -> list[Path]:
    return sorted(data_dir.rglob("*.kgmbackup"))


def _pre_d2_backups(data_dir: Path) -> list[Path]:
    backup_dir = data_dir / "migration-backups"
    if not backup_dir.is_dir():
        return []
    return sorted(backup_dir.glob("pre-D2-*.sqlite"))


def _upgrade_config_from_call(args: tuple, kwargs: dict):
    if args:
        return args[0]
    return kwargs.get("config")


def _upgrade_targets_active_db(config, active_db: Path) -> bool:
    """Match only the runtime's active DB, excluding canonical/temp copies."""
    if config is None:
        return False
    attributes = getattr(config, "attributes", None)
    url_text = attributes.get("sqlalchemy_url") if attributes is not None else None
    if not isinstance(url_text, str) or not url_text:
        return False
    try:
        url = make_url(url_text)
    except Exception:
        return False
    if not url.drivername.startswith("sqlite") or not url.database:
        return False
    if url.database == ":memory:":
        return False
    target = Path(url.database).resolve()
    active = active_db.resolve()
    return os.path.normcase(str(target)) == os.path.normcase(str(active))


def _assert_core_business_preserved(before: dict, after: dict) -> None:
    for table in CORE_BUSINESS_TABLES:
        assert table in before["tables"], f"fixture missing table {table}"
        assert table in after["tables"], f"upgrade/restore lost table {table}"
        assert after["tables"][table] == before["tables"][table], (
            f"old business table changed during upgrade/restore: {table}"
        )


def _verify_protection_package(package: Path, work_root: Path, original: dict) -> dict:
    """Verify a format-1 old-head point independently (never installs it)."""
    work_root.mkdir(parents=True)
    runtime = LocalRuntime(work_root / "data", credential_root=work_root / "cred")
    runtime.prepare()
    service = SnapshotService(
        runtime,
        app_version="UP-G2-01-verify",
        source_identity={"fixture": "up-g2-01"},
    )
    event = threading.Event()
    verified = service.verify(package, password=None, cancel=event)
    try:
        assert verified.source_revision == OLD_HEAD
        assert verified.manifest["database_revision"] == OLD_HEAD
        assert verified.manifest["counts"]["resources"] == len(original["resources"])
        package_db_path = verified.source_database_path
        package_db_sha256 = _sha256_file(package_db_path)
        package_db_bytes = package_db_path.stat().st_size
        assert package_db_sha256 == verified.source_sha256
        assert package_db_sha256 == verified.manifest["database"]["sha256"]
        assert package_db_bytes == verified.manifest["database"]["bytes"]
        with closing(
            sqlite3.connect(
                package_db_path.as_uri() + "?mode=ro", uri=True
            )
        ) as conn:
            old_schema = {k: tuple(v) for k, v in original["schema"].items()}
            assert d1_digest.single_revision(conn) == OLD_HEAD
            assert d1_digest.digest(conn, old_schema) == original["business_digest"]
        manifest_resources = []
        for item in verified.manifest["resources"]:
            path = verified.resources_root.joinpath(*item["path"].split("/"))
            assert path.is_file()
            digest = _sha256_file(path)
            assert digest == item["sha256"]
            with Image.open(path) as image:
                image.verify()
            with Image.open(path) as image:
                image.load()
            manifest_resources.append(
                {
                    "path": item["path"],
                    "kind": item["kind"],
                    "bytes": item["bytes"],
                    "sha256": digest,
                }
            )
        manifest_resources.sort(key=lambda item: item["path"])
        assert manifest_resources == original["resources"]
        return {
            "source_revision": verified.source_revision,
            "target_revision": verified.target_revision,
            "resources": verified.manifest["counts"]["resources"],
            "source_sha256": verified.source_sha256,
            "source_database_sha256": package_db_sha256,
            "source_database_bytes": package_db_bytes,
            "manifest_database_sha256": verified.manifest["database"]["sha256"],
            "database_bytes": verified.manifest["database"]["bytes"],
            "verified": True,
        }
    finally:
        service.discard_verified(verified)
        runtime.dispose()


class _TestHooks(MaintenanceHooks):
    def wait_host_idle(self, cancel) -> bool:
        return not cancel.is_set()

    def stop_transport(self) -> bool:
        return True


def _prepare_runtime(data_dir: Path, credential_root: Path) -> LocalRuntime:
    runtime = LocalRuntime(data_dir, credential_root=credential_root)
    runtime.prepare()
    return runtime


@pytest.mark.parametrize("case", ["up01"])
def test_up01_old_archive_requires_independent_full_point_before_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
):
    assert case == "up01"
    _patch_memory_credentials(monkeypatch)
    _patch_fixed_clock(monkeypatch)
    data_dir, db_path = _make_old_archive(tmp_path / "old")
    original = _proof(data_dir)
    assert original["head"] == OLD_HEAD
    assert original["table_count"] == EXPECTED_OLD_TABLES
    assert len(original["resources"]) == 12
    assert not _full_packages(data_dir)

    packages_at_migration: list[list[str]] = []
    original_upgrade = alembic_command.upgrade

    def wrapped_upgrade(*args, **kwargs):
        config = _upgrade_config_from_call(args, kwargs)
        if _upgrade_targets_active_db(config, db_path):
            packages_at_migration.append(
                [p.relative_to(data_dir).as_posix() for p in _full_packages(data_dir)]
            )
        return original_upgrade(*args, **kwargs)

    monkeypatch.setattr(alembic_command, "upgrade", wrapped_upgrade)
    runtime = _prepare_runtime(data_dir, tmp_path / "cred")
    try:
        assert runtime.current_revision == CURRENT_HEAD
    finally:
        runtime.dispose()

    # Product gap on the C baseline: no independent full point exists before
    # the migration transaction begins.
    assert packages_at_migration, "migration upgrade was not invoked"
    assert packages_at_migration[0], (
        "UP01: old-head upgrade entered the migration transaction without an "
        "independent format-1 complete protection package"
    )

    packages = _full_packages(data_dir)
    assert packages, "UP01: no independent complete protection package was created"
    backups = _pre_d2_backups(data_dir)
    assert len(backups) == 1, "existing pre-D2 SQLite backup must remain one"
    assert backups[0].name.startswith(f"pre-D2-{FIXED_STAMP}-"), (
        "fixed clock was not used for the pre-D2 backup name: " + backups[0].name
    )
    pre_d2_sha256 = _sha256_file(backups[0])
    pre_d2_bytes = backups[0].stat().st_size
    manifest_path = backups[0].with_suffix(".manifest.json")
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["version"] == OLD_HEAD
    assert manifest["sha256"] == pre_d2_sha256

    verified = _verify_protection_package(packages[0], tmp_path / "verify", original)
    assert verified["verified"] is True
    assert verified["source_database_sha256"] == pre_d2_sha256, (
        "UP01: protection package original database SHA-256 must equal the "
        "pre-D2 SQLite backup bytes (not merely a logical digest)"
    )
    assert verified["source_database_bytes"] == pre_d2_bytes, (
        "UP01: protection package original database length must equal the "
        "pre-D2 SQLite backup length"
    )
    assert verified["manifest_database_sha256"] == pre_d2_sha256
    assert verified["database_bytes"] == pre_d2_bytes
    assert len(packages_at_migration) == 1, (
        "only the active database upgrade may be recorded; canonical/temp "
        "verification upgrades must be excluded"
    )

    upgraded = _proof(data_dir)
    assert upgraded["head"] == CURRENT_HEAD
    assert upgraded["table_count"] == EXPECTED_NEW_TABLES
    assert upgraded["integrity"] == "ok"
    assert upgraded["foreign_key_violations"] == 0
    assert "local_activity_domain_judgement" in upgraded["tables"]
    assert upgraded["resources"] == original["resources"]
    _assert_core_business_preserved(original, upgraded)
    for table in original["tables"]:
        if table in {
            "local_alembic_version",
            *PROMPT_SEED_TABLES,
        }:
            continue
        assert upgraded["tables"][table] == original["tables"][table], (
            f"old table changed after normal startup: {table}"
        )


def test_startup_order_protects_before_migration_and_verifies_before_startup_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _patch_memory_credentials(monkeypatch)
    _patch_fixed_clock(monkeypatch)
    data_dir, db_path = _make_old_archive(tmp_path / "old")
    events: list[str] = []
    packages_at_migration: list[list[str]] = []
    backups_at_migration: list[list[str]] = []

    def wrap_method(owner, name: str, label: str):
        original = getattr(owner, name)

        def wrapper(self, *args, **kwargs):
            events.append(f"{label}:enter")
            try:
                result = original(self, *args, **kwargs)
            except BaseException:
                events.append(f"{label}:raise")
                raise
            events.append(f"{label}:return")
            return result

        monkeypatch.setattr(owner, name, wrapper)

    original_restore = restore_recovery.resolve_startup_restore

    def wrapped_restore(runtime):
        events.append("resolve_startup_restore:enter")
        result = original_restore(runtime)
        events.append("resolve_startup_restore:return")
        return result

    monkeypatch.setattr(restore_recovery, "resolve_startup_restore", wrapped_restore)
    original_upgrade = alembic_command.upgrade

    def wrapped_upgrade(*args, **kwargs):
        config = _upgrade_config_from_call(args, kwargs)
        if _upgrade_targets_active_db(config, db_path):
            packages_at_migration.append(
                [p.relative_to(data_dir).as_posix() for p in _full_packages(data_dir)]
            )
            backups_at_migration.append(
                [p.name for p in _pre_d2_backups(data_dir)]
            )
            events.append("migration_upgrade:enter")
            result = original_upgrade(*args, **kwargs)
            events.append("migration_upgrade:return")
            return result
        return original_upgrade(*args, **kwargs)

    monkeypatch.setattr(alembic_command, "upgrade", wrapped_upgrade)
    wrap_method(LocalRuntime, "check_database_not_occupied", "check_database_not_occupied")
    wrap_method(LocalRuntime, "backup_before_migration", "backup_before_migration")
    wrap_method(LocalRuntime, "_build_upgrade_guard", "build_upgrade_guard")
    wrap_method(LocalRuntime, "_verify_committed_upgrade", "verify_committed_upgrade")
    wrap_method(
        LocalRuntime,
        "_repair_calendar_2027_best_effort",
        "startup_calendar_repair",
    )
    wrap_method(
        LocalRuntime, "_invalidate_weekly_attempts", "startup_invalidate_weekly"
    )
    wrap_method(
        LocalRuntime, "_sync_prompt_bundles_best_effort", "startup_sync_prompt"
    )

    runtime = _prepare_runtime(data_dir, tmp_path / "cred")
    try:
        assert runtime.current_revision == CURRENT_HEAD
    finally:
        runtime.dispose()

    assert events, "no runtime ordering events recorded"
    assert events.index("resolve_startup_restore:return") < events.index(
        "backup_before_migration:enter"
    )
    assert packages_at_migration and packages_at_migration[0], (
        "startup order: independent complete protection package must exist "
        "before the migration transaction starts"
    )
    assert backups_at_migration and backups_at_migration[0], (
        "startup order: pre-D2 SQLite backup must exist before migration"
    )
    assert backups_at_migration[0][0].startswith(f"pre-D2-{FIXED_STAMP}-")
    assert len(packages_at_migration) == 1
    assert len(backups_at_migration) == 1
    assert events.count("migration_upgrade:enter") == 1, (
        "only the active database migration may be recorded; canonical/temp "
        "verification upgrades must be excluded"
    )
    assert "verify_committed_upgrade:return" in events
    verify_return = events.index("verify_committed_upgrade:return")
    startup_events = [
        i
        for i, event in enumerate(events)
        if event.startswith("startup_")
    ]
    assert startup_events, "startup write functions were not observed"
    assert all(i > verify_return for i in startup_events), (
        "startup order: calendar repair/weekly invalidation/prompt sync must "
        "not run before post-commit verification completes"
    )
    assert events.index("migration_upgrade:return") < verify_return


def test_up04_plain_protection_package_restores_complete_business_and_resources_in_empty_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _patch_memory_credentials(monkeypatch)
    _patch_fixed_clock(monkeypatch)
    source_root = tmp_path / "source"
    data_dir, _db = _make_old_archive(source_root)
    original = _proof(data_dir)
    assert len(original["resources"]) == 12

    runtime = _prepare_runtime(data_dir, source_root / "cred")
    try:
        assert runtime.current_revision == CURRENT_HEAD
    finally:
        runtime.dispose()

    packages = _full_packages(data_dir)
    assert packages, (
        "UP04: old-head upgrade did not leave a standalone complete protection "
        "package for empty-root restore"
    )
    package_dir = tmp_path / "package-only"
    package_dir.mkdir()
    protected_package = package_dir / packages[0].name
    shutil.copy2(packages[0], protected_package)
    protected_sha = _sha256_file(protected_package)

    # Remove the source archive/upgraded root entirely: restore may use only
    # the complete protection package in the empty root.
    shutil.rmtree(source_root)

    restore_root = tmp_path / "restore"
    restore_runtime = LocalRuntime(
        restore_root / "data", credential_root=restore_root / "cred"
    )
    restore_runtime.prepare()
    core = RestoreCore(
        restore_runtime,
        app_version="UP-G2-01-U04",
        source_identity={"fixture": "up-g2-01"},
    )
    event = threading.Event()
    operation_id = uuid.uuid4().hex
    try:
        preview = core.preview(
            protected_package,
            None,
            operation_id=operation_id,
            cancel=event,
        )
        assert preview.profile_present is True
        assert preview.source_revision == OLD_HEAD
        assert preview.target_revision == CURRENT_HEAD
        prepared = core.prepare(preview, cancel=event)
        assert prepared.resource_count == len(original["resources"])
        install = core.install(prepared, hooks=_TestHooks(), cancel=event)
        assert install.state == "installed_retired"
        assert install.old_group_preserved is True
        assert core.reopen().state == "reopened"
    finally:
        restore_runtime.dispose()

    assert _sha256_file(protected_package) == protected_sha
    restored = _proof(restore_root / "data")
    assert restored["head"] == CURRENT_HEAD
    assert restored["table_count"] == EXPECTED_NEW_TABLES
    assert restored["integrity"] == "ok"
    assert restored["foreign_key_violations"] == 0
    assert restored["resources"] == original["resources"]
    _assert_core_business_preserved(original, restored)


def test_up09_post_commit_verify_failure_restart_rechecks_before_startup_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """UP09 same-process reconstruction: fresh LocalRuntime instances only."""
    _patch_memory_credentials(monkeypatch)
    _patch_fixed_clock(monkeypatch)
    data_dir, db_path = _make_old_archive(tmp_path / "old")
    original = _proof(data_dir)
    assert original["head"] == OLD_HEAD

    events: list[str] = []
    counters = {
        "upgrade_calls": 0,
        "verify_calls": 0,
        "startup_calendar": 0,
        "startup_weekly": 0,
        "startup_prompt": 0,
    }
    fail_verify = {"enabled": True}
    original_upgrade = alembic_command.upgrade
    original_verify = LocalRuntime._verify_committed_upgrade
    original_repair = LocalRuntime._repair_calendar_2027_best_effort
    original_invalidate = LocalRuntime._invalidate_weekly_attempts
    original_sync = LocalRuntime._sync_prompt_bundles_best_effort

    def wrapped_upgrade(*args, **kwargs):
        config = _upgrade_config_from_call(args, kwargs)
        if _upgrade_targets_active_db(config, db_path):
            counters["upgrade_calls"] += 1
            events.append("migration_upgrade")
        return original_upgrade(*args, **kwargs)

    def wrapped_verify(self, guard, config):
        counters["verify_calls"] += 1
        events.append("verify_enter")
        if fail_verify["enabled"]:
            events.append("verify_injected_failure")
            raise LocalStorageError("UP-G2-01 fixed post-commit verify failure")
        try:
            result = original_verify(self, guard, config)
        except BaseException:
            events.append("verify_raise")
            raise
        events.append("verify_return")
        return result

    def make_startup_wrapper(name: str, count_key: str, label: str):
        original = getattr(LocalRuntime, name)

        def wrapped(self, *args, **kwargs):
            counters[count_key] += 1
            events.append(label)
            return original(self, *args, **kwargs)

        return wrapped

    monkeypatch.setattr(alembic_command, "upgrade", wrapped_upgrade)
    monkeypatch.setattr(LocalRuntime, "_verify_committed_upgrade", wrapped_verify)
    monkeypatch.setattr(
        LocalRuntime,
        "_repair_calendar_2027_best_effort",
        make_startup_wrapper(
            "_repair_calendar_2027_best_effort",
            "startup_calendar",
            "startup_calendar",
        ),
    )
    monkeypatch.setattr(
        LocalRuntime,
        "_invalidate_weekly_attempts",
        make_startup_wrapper(
            "_invalidate_weekly_attempts",
            "startup_weekly",
            "startup_weekly",
        ),
    )
    monkeypatch.setattr(
        LocalRuntime,
        "_sync_prompt_bundles_best_effort",
        make_startup_wrapper(
            "_sync_prompt_bundles_best_effort",
            "startup_prompt",
            "startup_prompt",
        ),
    )

    # All three LocalRuntime instances below are reconstructed in the same
    # test process; this test does not claim an OS-level process restart.
    # First LocalRuntime instance: post-commit verification fails after COMMIT.
    # The new 0030 head is retained but startup write functions must not run.
    first = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    with pytest.raises(Exception):
        first.prepare()
    first.dispose()
    assert counters["upgrade_calls"] == 1
    assert counters["verify_calls"] == 1
    assert counters["startup_calendar"] == 0
    assert counters["startup_weekly"] == 0
    assert counters["startup_prompt"] == 0
    after_failure = _proof(data_dir)
    assert after_failure["head"] == CURRENT_HEAD
    assert after_failure["table_count"] == EXPECTED_NEW_TABLES

    # Second same-process LocalRuntime reconstruction: verification fails again.
    # A correct pending-verification reconstruction must re-enter verification
    # and refuse startup; the C baseline skips verification and runs startup
    # writes.
    fail_verify["enabled"] = True
    verify_before = counters["verify_calls"]
    startup_before = (
        counters["startup_calendar"],
        counters["startup_weekly"],
        counters["startup_prompt"],
    )
    second = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    second_error: Exception | None = None
    try:
        try:
            second.prepare()
        except Exception as exc:  # expected on the protected pending state
            second_error = exc
    finally:
        second.dispose()
    assert second_error is not None, (
        "UP09: same-process LocalRuntime reconstruction with pending post-commit "
        "verification skipped verification and opened normal startup "
        "(verify_calls_delta="
        f"{counters['verify_calls'] - verify_before}, "
        f"startup_writes={startup_before} -> "
        f"{(counters['startup_calendar'], counters['startup_weekly'], counters['startup_prompt'])})"
    )
    assert counters["verify_calls"] > verify_before
    assert counters["startup_calendar"] == 0
    assert counters["startup_weekly"] == 0
    assert counters["startup_prompt"] == 0
    assert counters["upgrade_calls"] == 1
    assert _full_packages(data_dir), (
        "UP09: an independent full protection package must be persisted "
        "before the migration transaction"
    )

    # Third same-process LocalRuntime reconstruction: verification succeeds. It
    # must still run before startup writes, must not rerun migration, and then
    # allow normal startup seeding.
    fail_verify["enabled"] = False
    verify_before = counters["verify_calls"]
    third = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    try:
        inspection = third.prepare()
        assert inspection.state == "current"
        assert inspection.current_revision == CURRENT_HEAD
    finally:
        third.dispose()
    assert counters["upgrade_calls"] == 1, (
        "same-process reconstruction must not replay migration"
    )
    assert counters["verify_calls"] > verify_before, (
        "UP09: successful same-process reconstruction must actually re-run verification"
    )
    verify_positions = [
        i for i, event in enumerate(events) if event == "verify_enter"
    ]
    startup_positions = [
        i
        for i, event in enumerate(events)
        if event
        in ("startup_calendar", "startup_weekly", "startup_prompt")
    ]
    assert startup_positions, (
        "successful same-process reconstruction did not run startup seeding"
    )
    assert max(verify_positions) < min(startup_positions), (
        "UP09: startup writes ran before the reconstruction verification"
    )
    final = _proof(data_dir)
    assert final["head"] == CURRENT_HEAD
    assert final["table_count"] == EXPECTED_NEW_TABLES
    assert final["resources"] == original["resources"]
    _assert_core_business_preserved(original, final)


def test_pre_commit_after_migrations_failure_rolls_back_old_head_and_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Positive control: pre-COMMIT guard fault rolls back without verify/writes.

    Unlike the UP09 post-COMMIT fault (which keeps the new 0030 head), this
    failure is injected inside the migration transaction at
    ``D1UpgradeGuard.after_migrations`` before COMMIT.  On the unchanged C
    baseline the whole transaction must roll back: old 0029 head, all tables
    and resources stay identical, and post-commit verification plus startup
    write functions never run.
    """
    _patch_memory_credentials(monkeypatch)
    _patch_fixed_clock(monkeypatch)
    data_dir, db_path = _make_old_archive(tmp_path / "old")
    original = _proof(data_dir)
    assert original["head"] == OLD_HEAD
    assert original["table_count"] == EXPECTED_OLD_TABLES
    assert len(original["resources"]) == 12

    events: list[str] = []
    counters = {
        "active_migrations": 0,
        "after_migrations_injected": 0,
        "verify_calls": 0,
        "startup_calendar": 0,
        "startup_weekly": 0,
        "startup_prompt": 0,
    }
    original_upgrade = alembic_command.upgrade
    original_verify = LocalRuntime._verify_committed_upgrade

    def wrapped_upgrade(*args, **kwargs):
        config = _upgrade_config_from_call(args, kwargs)
        if _upgrade_targets_active_db(config, db_path):
            counters["active_migrations"] += 1
            events.append("active_migration:enter")
        return original_upgrade(*args, **kwargs)

    def injected_after_migrations(self, connection):  # noqa: ANN001
        counters["after_migrations_injected"] += 1
        events.append("after_migrations:injected")
        raise RuntimeError(
            "UP-G2-01 fixed pre-COMMIT D1UpgradeGuard.after_migrations failure"
        )

    def wrapped_verify(self, guard, config):
        counters["verify_calls"] += 1
        events.append("verify_enter")
        return original_verify(self, guard, config)

    def make_startup_wrapper(name: str, count_key: str, label: str):
        original = getattr(LocalRuntime, name)

        def wrapped(self, *args, **kwargs):
            counters[count_key] += 1
            events.append(label)
            return original(self, *args, **kwargs)

        return wrapped

    monkeypatch.setattr(alembic_command, "upgrade", wrapped_upgrade)
    monkeypatch.setattr(D1UpgradeGuard, "after_migrations", injected_after_migrations)
    monkeypatch.setattr(LocalRuntime, "_verify_committed_upgrade", wrapped_verify)
    monkeypatch.setattr(
        LocalRuntime,
        "_repair_calendar_2027_best_effort",
        make_startup_wrapper(
            "_repair_calendar_2027_best_effort",
            "startup_calendar",
            "startup_calendar",
        ),
    )
    monkeypatch.setattr(
        LocalRuntime,
        "_invalidate_weekly_attempts",
        make_startup_wrapper(
            "_invalidate_weekly_attempts",
            "startup_weekly",
            "startup_weekly",
        ),
    )
    monkeypatch.setattr(
        LocalRuntime,
        "_sync_prompt_bundles_best_effort",
        make_startup_wrapper(
            "_sync_prompt_bundles_best_effort",
            "startup_prompt",
            "startup_prompt",
        ),
    )

    runtime = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    try:
        with pytest.raises(LocalDatabaseStateError) as caught:
            runtime.prepare()
    finally:
        runtime.dispose()

    assert caught.value.code == "LOCAL_DB_MIGRATION_FAILED"
    assert counters["active_migrations"] == 1, (
        "the old-head upgrade must enter exactly one active-database migration"
    )
    assert counters["after_migrations_injected"] == 1, (
        "the injected pre-COMMIT after_migrations failure did not run"
    )
    assert "active_migration:enter" in events
    assert "after_migrations:injected" in events
    assert events.index("active_migration:enter") < events.index(
        "after_migrations:injected"
    )
    assert counters["verify_calls"] == 0, (
        "pre-COMMIT failure must not reach post-COMMIT verification"
    )
    assert counters["startup_calendar"] == 0
    assert counters["startup_weekly"] == 0
    assert counters["startup_prompt"] == 0

    after = _proof(data_dir)
    assert after["head"] == OLD_HEAD, "pre-COMMIT failure must keep the old 0029 head"
    assert after["table_count"] == EXPECTED_OLD_TABLES
    assert "local_activity_domain_judgement" not in after["tables"]
    assert after["integrity"] == "ok"
    assert after["foreign_key_violations"] == 0
    assert after["schema"] == original["schema"]
    assert after["business_digest"] == original["business_digest"]
    assert after["tables"] == original["tables"]
    assert after["resources"] == original["resources"]
    _assert_core_business_preserved(original, after)


def test_g204_pending_rejects_same_path_db_replacement_before_restore_log_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """G2-04: DB identity + restore-log priority refuse before clearing log."""
    from types import SimpleNamespace

    from app.local import restore_fs, restore_journal

    _patch_memory_credentials(monkeypatch)
    _patch_fixed_clock(monkeypatch)
    data_dir, db_path = _make_old_archive(tmp_path / "old")
    original_verify = LocalRuntime._verify_committed_upgrade

    def fail_verify(self, guard, config):  # noqa: ANN001
        raise LocalStorageError("G2-04 injected pending verification failure")

    monkeypatch.setattr(LocalRuntime, "_verify_committed_upgrade", fail_verify)
    runtime = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    try:
        with pytest.raises(LocalStorageError):
            runtime.prepare()
    finally:
        runtime.dispose()
    monkeypatch.setattr(LocalRuntime, "_verify_committed_upgrade", original_verify)

    backup_root = data_dir / "migration-backups"
    pending_ops = [p for p in backup_root.iterdir() if p.is_dir()]
    assert len(pending_ops) == 1
    pending_op = pending_ops[0]
    pending_files = {
        p.name: _sha256_file(p) for p in pending_op.iterdir() if p.is_file()
    }
    pending_states = sorted(pending_op.glob("state-*.json"))
    assert json.loads(pending_states[-1].read_text(encoding="utf-8"))["phase"] == (
        "committed_pending_verify"
    )

    # Replace the live database at the same path with identical bytes but a
    # new file identity; volume+filename alone must not accept it.
    replacement = tmp_path / "replacement.db"
    shutil.copyfile(db_path, replacement)
    os.replace(replacement, db_path)
    for suffix in ("-wal", "-shm", "-journal"):
        side = db_path.with_name(db_path.name + suffix)
        if side.exists():
            side.unlink()

    proxy = SimpleNamespace(data_dir=data_dir, credential_root=tmp_path / "cred")
    operation_id = uuid.uuid4().hex
    paths = restore_fs.operation_paths(proxy, operation_id, create=True)
    journal = restore_journal.new_journal(
        operation_id=operation_id, package={}, protection={}
    )
    restore_journal.write_journal(paths, journal)
    journal_before = paths.journal_path.read_bytes()
    assert not restore_journal.receipt_path(paths, operation_id).exists()

    engine_calls = {"n": 0}

    def fail_engine(*args, **kwargs):  # noqa: ANN002, ANN003
        engine_calls["n"] += 1
        raise AssertionError("engine must not open on pending/restore conflict")

    monkeypatch.setattr(runtime_module, "create_local_engine", fail_engine)
    blocked = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    with pytest.raises(LocalDatabaseStateError) as caught:
        blocked.prepare()
    blocked.dispose()
    assert caught.value.code in (
        "LOCAL_UPGRADE_RECOVERY_REQUIRED",
        "LOCAL_RESTORE_RECOVERY_REQUIRED",
    )
    assert engine_calls["n"] == 0
    assert paths.journal_path.read_bytes() == journal_before
    assert not restore_journal.receipt_path(paths, operation_id).exists()
    assert sorted(p.name for p in pending_op.iterdir() if p.is_file()) == sorted(
        pending_files
    )
    for name, digest in pending_files.items():
        assert _sha256_file(pending_op / name) == digest


def test_g204_unexpected_new_style_backup_entry_is_not_bypassed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """G2-04: abnormal entries in migration-backups block old and empty roots."""
    _patch_memory_credentials(monkeypatch)
    _patch_fixed_clock(monkeypatch)
    engine_calls = {"n": 0}

    def fail_engine(*args, **kwargs):  # noqa: ANN002, ANN003
        engine_calls["n"] += 1
        raise AssertionError("engine must not open for an abnormal backup entry")

    monkeypatch.setattr(runtime_module, "create_local_engine", fail_engine)

    old_dir, old_db = _make_old_archive(tmp_path / "old")
    (old_dir / "migration-backups").mkdir()
    (old_dir / "migration-backups" / "unexpected-entry").mkdir()
    runtime = LocalRuntime(old_dir, credential_root=tmp_path / "cred")
    with pytest.raises(LocalDatabaseStateError) as old_error:
        runtime.prepare()
    runtime.dispose()
    assert old_error.value.code == "LOCAL_UPGRADE_RECOVERY_REQUIRED"
    assert _proof(old_dir)["head"] == OLD_HEAD
    assert _pre_d2_backups(old_dir) == []
    assert _full_packages(old_dir) == []

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    (empty_dir / "migration-backups").mkdir()
    (empty_dir / "migration-backups" / "not-an-operation.txt").write_text(
        "unexpected", encoding="utf-8"
    )
    empty_runtime = LocalRuntime(empty_dir, credential_root=tmp_path / "cred")
    with pytest.raises(LocalDatabaseStateError) as empty_error:
        empty_runtime.prepare()
    empty_runtime.dispose()
    assert empty_error.value.code == "LOCAL_UPGRADE_RECOVERY_REQUIRED"
    assert not (empty_dir / "kindergarten.db").exists()
    assert engine_calls["n"] == 0


def test_g204_verified_terminal_survives_group_change_and_next_old_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """G2-04: terminal verified evidence never constrains current/later groups."""
    _patch_memory_credentials(monkeypatch)
    _patch_fixed_clock(monkeypatch)
    old_root = tmp_path / "old"
    data_dir, db_path = _make_old_archive(old_root)
    runtime = LocalRuntime(data_dir, credential_root=old_root / "cred")
    runtime.prepare()
    runtime.dispose()
    assert _proof(data_dir)["head"] == CURRENT_HEAD
    backup_root = data_dir / "migration-backups"
    first_ops = sorted(p for p in backup_root.iterdir() if p.is_dir())
    assert len(first_ops) == 1
    first_op = first_ops[0]
    first_package = first_op / "pre-upgrade.kgmbackup"
    first_package_sha = _sha256_file(first_package)
    first_state = sorted(first_op.glob("state-*.json"))
    assert json.loads(first_state[-1].read_text(encoding="utf-8"))["phase"] == "verified"
    pre_d2_count = len(_pre_d2_backups(data_dir))
    assert pre_d2_count == 1 and len(_full_packages(data_dir)) == 1

    # Simulate the first later assets-directory change (new inode) after a
    # completed upgrade: restart must not re-verify or create a new point.
    assets = data_dir / "observations" / "assets"
    replacement_assets = tmp_path / "replacement-assets"
    shutil.copytree(assets, replacement_assets)
    shutil.rmtree(assets)
    shutil.move(str(replacement_assets), str(assets))
    restarted = LocalRuntime(data_dir, credential_root=old_root / "cred")
    restarted.prepare()
    restarted.dispose()
    assert len([p for p in backup_root.iterdir() if p.is_dir()]) == 1
    assert len(_pre_d2_backups(data_dir)) == pre_d2_count
    assert len(_full_packages(data_dir)) == 1
    assert _sha256_file(first_package) == first_package_sha

    # Restore/switch to a different old-head group while the completed record
    # remains in migration-backups: a fresh legal old-head upgrade must open a
    # new operation and keep the old terminal evidence traceable.
    second_root = tmp_path / "old2"
    second_data, second_db = _make_old_archive(second_root)
    second_proof = _proof(second_data)
    for suffix in ("-wal", "-shm", "-journal"):
        side = db_path.with_name(db_path.name + suffix)
        if side.exists():
            side.unlink()
    db_path.unlink()
    shutil.copy2(second_db, db_path)
    shutil.rmtree(data_dir / "observations")
    shutil.copytree(second_data / "observations", data_dir / "observations")

    upgraded = LocalRuntime(data_dir, credential_root=old_root / "cred")
    inspection = upgraded.prepare()
    upgraded.dispose()
    assert inspection.state == "current"
    ops = sorted(p for p in backup_root.iterdir() if p.is_dir())
    assert len(ops) == 2
    assert first_op in ops
    first_phases = [
        json.loads(p.read_text(encoding="utf-8"))["phase"]
        for p in sorted(first_op.glob("state-*.json"))
    ]
    assert first_phases[-1] == "verified"
    assert _sha256_file(first_package) == first_package_sha
    new_ops = [p for p in ops if p != first_op]
    new_phases = [
        json.loads(p.read_text(encoding="utf-8"))["phase"]
        for p in sorted(new_ops[0].glob("state-*.json"))
    ]
    assert new_phases == [
        "intent",
        "protected",
        "migrating",
        "committed_pending_verify",
        "verified",
    ]
    assert len(_pre_d2_backups(data_dir)) == pre_d2_count + 1
    assert len(_full_packages(data_dir)) == 2
    after = _proof(data_dir)
    assert after["head"] == CURRENT_HEAD
    assert after["integrity"] == "ok"
    assert after["foreign_key_violations"] == 0
    assert after["resources"] == second_proof["resources"]
    _assert_core_business_preserved(second_proof, after)

    # A further restart does not duplicate the protection point.
    again = LocalRuntime(data_dir, credential_root=old_root / "cred")
    again.prepare()
    again.dispose()
    assert len([p for p in backup_root.iterdir() if p.is_dir()]) == 2
    assert len(_pre_d2_backups(data_dir)) == pre_d2_count + 1
    assert len(_full_packages(data_dir)) == 2


def test_g204_restore_upgrade_ambiguous_group_refuses_before_restore_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """G2-04: both pending, restore old/new live proof ambiguous -> no mutation."""
    import copy
    from types import SimpleNamespace

    from app.local import restore_fs, restore_group, restore_journal

    _patch_memory_credentials(monkeypatch)
    _patch_fixed_clock(monkeypatch)
    data_dir, db_path = _make_old_archive(tmp_path / "old")
    original_verify = LocalRuntime._verify_committed_upgrade

    def fail_verify(self, guard, config):  # noqa: ANN001
        raise LocalStorageError("G2-04 injected pending verification failure")

    monkeypatch.setattr(LocalRuntime, "_verify_committed_upgrade", fail_verify)
    runtime = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    try:
        with pytest.raises(LocalStorageError):
            runtime.prepare()
    finally:
        runtime.dispose()
    monkeypatch.setattr(LocalRuntime, "_verify_committed_upgrade", original_verify)
    pending_op = [
        p for p in (data_dir / "migration-backups").iterdir() if p.is_dir()
    ][0]
    pending_files = {
        p.name: _sha256_file(p) for p in pending_op.iterdir() if p.is_file()
    }

    proxy = SimpleNamespace(data_dir=data_dir, credential_root=tmp_path / "cred")
    operation_id = uuid.uuid4().hex
    paths = restore_fs.operation_paths(proxy, operation_id, create=True)
    old_group = restore_group.capture_old_group(paths)
    new_group = {
        "db": copy.deepcopy(old_group["db"]["kindergarten.db"]),
        "assets": copy.deepcopy(old_group["assets"]),
    }  # live matches both old and new
    journal = restore_journal.new_journal(
        operation_id=operation_id, package={}, protection={}
    )
    journal = restore_journal.set_phase(
        paths,
        journal,
        "switching",
        old=old_group,
        new=new_group,
        first_live_change_at="2026-12-29T12:00:00Z",
    )
    journal_before = paths.journal_path.read_bytes()
    db_stat_before = os.stat(db_path)
    assets_stat_before = os.stat(data_dir / "observations" / "assets")

    engine_calls = {"n": 0}

    def fail_engine(*args, **kwargs):  # noqa: ANN002, ANN003
        engine_calls["n"] += 1
        raise AssertionError("engine must not open on ambiguous restore group")

    monkeypatch.setattr(runtime_module, "create_local_engine", fail_engine)
    blocked = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    with pytest.raises(LocalDatabaseStateError) as caught:
        blocked.prepare()
    blocked.dispose()
    assert caught.value.code == "LOCAL_RESTORE_RECOVERY_REQUIRED", (
        caught.value.code,
        caught.value.message,
    )
    assert engine_calls["n"] == 0
    assert paths.journal_path.read_bytes() == journal_before
    assert not restore_journal.receipt_path(paths, operation_id).exists()
    assert sorted(paths.receipts_dir.iterdir()) == []
    db_stat_after = os.stat(db_path)
    assets_stat_after = os.stat(data_dir / "observations" / "assets")
    assert (db_stat_after.st_dev, db_stat_after.st_ino) == (
        db_stat_before.st_dev,
        db_stat_before.st_ino,
    )
    assert (assets_stat_after.st_dev, assets_stat_after.st_ino) == (
        assets_stat_before.st_dev,
        assets_stat_before.st_ino,
    )
    for name, digest in pending_files.items():
        assert _sha256_file(pending_op / name) == digest


def _g204_make_pending_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, Path, dict[str, str]]:
    _patch_memory_credentials(monkeypatch)
    _patch_fixed_clock(monkeypatch)
    data_dir, db_path = _make_old_archive(tmp_path / "old")
    original_verify = LocalRuntime._verify_committed_upgrade

    def fail_verify(self, guard, config):  # noqa: ANN001
        raise LocalStorageError("G2-04 injected pending verification failure")

    monkeypatch.setattr(LocalRuntime, "_verify_committed_upgrade", fail_verify)
    runtime = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    try:
        with pytest.raises(LocalStorageError):
            runtime.prepare()
    finally:
        runtime.dispose()
    monkeypatch.setattr(LocalRuntime, "_verify_committed_upgrade", original_verify)
    pending_op = [
        p for p in (data_dir / "migration-backups").iterdir() if p.is_dir()
    ][0]
    pending_files = {
        p.name: _sha256_file(p) for p in pending_op.iterdir() if p.is_file()
    }
    return data_dir, db_path, pending_op, pending_files


def _g204_assert_restore_blocked_unchanged(
    *,
    data_dir: Path,
    db_path: Path,
    pending_op: Path,
    pending_files: dict[str, str],
    paths,
    operation_id: str,
    journal_before: bytes,
    db_stat_before,
    assets_stat_before,
) -> None:
    from app.local import restore_journal

    assert paths.journal_path.read_bytes() == journal_before
    assert not restore_journal.receipt_path(paths, operation_id).exists()
    assert list(paths.receipts_dir.iterdir()) == []
    assert not (paths.prepared_dir / "assets").exists()
    db_stat_after = os.stat(db_path)
    assets_stat_after = os.stat(data_dir / "observations" / "assets")
    assert (db_stat_after.st_dev, db_stat_after.st_ino) == (
        db_stat_before.st_dev,
        db_stat_before.st_ino,
    )
    assert (assets_stat_after.st_dev, assets_stat_after.st_ino) == (
        assets_stat_before.st_dev,
        assets_stat_before.st_ino,
    )
    for name, digest in pending_files.items():
        assert _sha256_file(pending_op / name) == digest


def test_g204_restore_journal_without_group_manifest_refuses_pending_coexistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """G2-04: empty pre-live-change journal is no same-group proof."""
    from types import SimpleNamespace

    from app.local import restore_fs, restore_journal

    data_dir, db_path, pending_op, pending_files = _g204_make_pending_upgrade(
        tmp_path, monkeypatch
    )
    proxy = SimpleNamespace(data_dir=data_dir, credential_root=tmp_path / "cred")
    operation_id = uuid.uuid4().hex
    paths = restore_fs.operation_paths(proxy, operation_id, create=True)
    journal = restore_journal.new_journal(
        operation_id=operation_id, package={}, protection={}
    )
    restore_journal.write_journal(paths, journal)
    journal_before = paths.journal_path.read_bytes()
    db_stat_before = os.stat(db_path)
    assets_stat_before = os.stat(data_dir / "observations" / "assets")
    engine_calls = {"n": 0}

    def fail_engine(*args, **kwargs):  # noqa: ANN002, ANN003
        engine_calls["n"] += 1
        raise AssertionError("engine must not open")

    monkeypatch.setattr(runtime_module, "create_local_engine", fail_engine)
    blocked = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    with pytest.raises(LocalDatabaseStateError) as caught:
        blocked.prepare()
    blocked.dispose()
    assert caught.value.code == "LOCAL_RESTORE_RECOVERY_REQUIRED", (
        caught.value.code,
        caught.value.message,
    )
    assert engine_calls["n"] == 0
    _g204_assert_restore_blocked_unchanged(
        data_dir=data_dir,
        db_path=db_path,
        pending_op=pending_op,
        pending_files=pending_files,
        paths=paths,
        operation_id=operation_id,
        journal_before=journal_before,
        db_stat_before=db_stat_before,
        assets_stat_before=assets_stat_before,
    )


@pytest.mark.parametrize("group_case", ["invalid_new_shape", "duplicate_live_group"])
def test_g204_restore_invalid_or_duplicate_group_manifest_refuses_before_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, group_case: str
):
    """G2-04: reject malformed new.db shapes and old/new both claiming live."""
    import copy
    from types import SimpleNamespace

    from app.local import restore_fs, restore_group, restore_journal

    data_dir, db_path, pending_op, pending_files = _g204_make_pending_upgrade(
        tmp_path, monkeypatch
    )
    proxy = SimpleNamespace(data_dir=data_dir, credential_root=tmp_path / "cred")
    operation_id = uuid.uuid4().hex
    paths = restore_fs.operation_paths(proxy, operation_id, create=True)
    old_group = restore_group.capture_old_group(paths)
    if group_case == "invalid_new_shape":
        new_group = copy.deepcopy(old_group)  # invalid new.db multi-map shape
    else:
        new_group = {
            "db": copy.deepcopy(old_group["db"]["kindergarten.db"]),
            "assets": copy.deepcopy(old_group["assets"]),
        }
    journal = restore_journal.new_journal(
        operation_id=operation_id, package={}, protection={}
    )
    journal = restore_journal.set_phase(
        paths,
        journal,
        "switching",
        old=old_group,
        new=new_group,
        first_live_change_at="2026-12-29T12:00:00Z",
    )
    journal_before = paths.journal_path.read_bytes()
    db_stat_before = os.stat(db_path)
    assets_stat_before = os.stat(data_dir / "observations" / "assets")
    engine_calls = {"n": 0}

    def fail_engine(*args, **kwargs):  # noqa: ANN002, ANN003
        engine_calls["n"] += 1
        raise AssertionError("engine must not open")

    monkeypatch.setattr(runtime_module, "create_local_engine", fail_engine)
    blocked = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    with pytest.raises(LocalDatabaseStateError) as caught:
        blocked.prepare()
    blocked.dispose()
    assert caught.value.code == "LOCAL_RESTORE_RECOVERY_REQUIRED", (
        group_case,
        caught.value.code,
        caught.value.message,
    )
    assert engine_calls["n"] == 0
    _g204_assert_restore_blocked_unchanged(
        data_dir=data_dir,
        db_path=db_path,
        pending_op=pending_op,
        pending_files=pending_files,
        paths=paths,
        operation_id=operation_id,
        journal_before=journal_before,
        db_stat_before=db_stat_before,
        assets_stat_before=assets_stat_before,
    )


def test_g204_prepare_preserves_original_failure_and_attaches_pending_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """G2-04: original exception type/cause retained; host context is truthful."""
    _patch_memory_credentials(monkeypatch)
    _patch_fixed_clock(monkeypatch)
    from app.local import upgrade_protection as protection_module

    data_dir, _db_path = _make_old_archive(tmp_path / "commit_gap")
    sentinel_message = "G2-04 raw OSError path C:\\secret\\body"

    def fail_pending(_operation_dir):  # noqa: ANN001
        raise OSError(sentinel_message)

    original_record_pending = protection_module.record_committed_pending
    protection_module.record_committed_pending = fail_pending
    first = LocalRuntime(data_dir, credential_root=tmp_path / "cred")
    first_error = None
    try:
        first.prepare()
    except Exception as exc:  # noqa: BLE001
        first_error = exc
    finally:
        first.dispose()
        protection_module.record_committed_pending = original_record_pending
    assert isinstance(first_error, OSError)
    assert str(first_error) == sentinel_message
    context = getattr(first_error, "kgm_upgrade_host", None)
    assert isinstance(context, dict)
    assert context["kind"] == "pending_verify"
    assert context["old_version_usable"] is False
    assert context["package_relative_path"].startswith("migration-backups/")
    assert context["package_relative_path"].endswith("/pre-upgrade.kgmbackup")
    assert "C:\\" not in context["package_relative_path"]
    assert _proof(data_dir)["head"] == CURRENT_HEAD
    pending_op = [
        p for p in (data_dir / "migration-backups").iterdir() if p.is_dir()
    ][0]
    last_state = sorted(pending_op.glob("state-*.json"))[-1]
    assert json.loads(last_state.read_text(encoding="utf-8"))["phase"] == "migrating"

    second_dir, _ = _make_old_archive(tmp_path / "verify_fail")
    cause = ValueError("G2-04 original cause")
    typed_message = "G2-04 raw LocalStorageError C:\\secret\\body"

    def fail_verify(self, guard, config):  # noqa: ANN001
        raise LocalStorageError(typed_message) from cause

    monkeypatch.setattr(LocalRuntime, "_verify_committed_upgrade", fail_verify)
    second = LocalRuntime(second_dir, credential_root=tmp_path / "cred")
    second_error = None
    try:
        second.prepare()
    except Exception as exc:  # noqa: BLE001
        second_error = exc
    finally:
        second.dispose()
    assert type(second_error) is LocalStorageError
    assert str(second_error) == typed_message
    assert second_error.__cause__ is cause
    context2 = getattr(second_error, "kgm_upgrade_host", None)
    assert isinstance(context2, dict)
    assert context2["kind"] == "pending_verify"
    assert context2["old_version_usable"] is False
    assert context2["operation_relative_path"].startswith("migration-backups/")
    assert _proof(second_dir)["head"] == CURRENT_HEAD
    second_op = [
        p for p in (second_dir / "migration-backups").iterdir() if p.is_dir()
    ][0]
    assert [
        json.loads(p.read_text(encoding="utf-8"))["phase"]
        for p in sorted(second_op.glob("state-*.json"))
    ][-1] == "committed_pending_verify"
