"""LC01-03 and LC07 cross-revision backup/restore regression tests (regression first).

The historical packages are never committed or read from a private evidence
root.  They are generated dynamically from the fixed historical trees by the
same real writers used in production:

* O = ``e4e3cda98b0d69048f89131956403251a1499143`` (0029 before 0030)
* V = ``505051094fd878ccd34d48835631b3f65908cb6b`` (v1.0.2, 0030)

Clean-checkout replay
---------------------
1. Export the two fixed trees into a fresh temporary directory, for example::

       git archive --format=zip --output <tmp>/O.zip e4e3cda98b0d69048f89131956403251a1499143
       git archive --format=zip --output <tmp>/V.zip 505051094fd878ccd34d48835631b3f65908cb6b

   Extract each archive to ``<tmp>/O`` and ``<tmp>/V``.
2. In a separate, isolated process per tree (never mix O/V/S modules in one
   process), run this file's fixture generator with ``APP_DISABLE_DOTENV=1``
   and Python ``-I -B -X utf8``.  The outer harness must install the project
   guard around each generator process; this pytest process never spawns the
   historical writers itself::

       python -I -B -X utf8 backend/tests/local/test_backup_cross_revision.py \
         --generate-fixture O --source-root <tmp>/O --output-root <tmp>/fixtures/O \
         --commit e4e3cda98b0d69048f89131956403251a1499143
       python -I -B -X utf8 backend/tests/local/test_backup_cross_revision.py \
         --generate-fixture V --source-root <tmp>/V --output-root <tmp>/fixtures/V \
         --commit 505051094fd878ccd34d48835631b3f65908cb6b
3. Set ``LC_LEGACY_FIXTURE_ROOT`` to ``<tmp>/fixtures`` and run this file and
   ``desktop/tests/test_webdav_legacy_restore.py`` under the guarded pytest
   process.  Each generator writes B0 (first todo), B1 (independent full point
   after a second todo) and D1 (``sqlite-pages`` incremental layer from B0 to
   B1) plus a manifest with SHA-256/size and source metadata. Generate O
   first. V also restores O/B0 in isolation and writes a real cross-head
   delta and its independent full target in V/cross.

The tests below are positive assertions.  On S before the LC fix the O
cross-head case fails with the real product ``BACKUP_DELTA_INVALID``; the
independent B1 direct/full-point and V same-head controls pass.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import sqlite3
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import pytest

FIXED_COMMITS = {
    "O": ("e4e3cda98b0d69048f89131956403251a1499143", "20261129_0029_local_collaboration_hint"),
    "V": ("505051094fd878ccd34d48835631b3f65908cb6b", "20261201_0030_local_weekly_domain"),
}
HISTORICAL_KEY_BLOBS = {
    "O": {
        "backend/app/local/backup_incremental.py": "f7827ea350464ae53828bf701e5ed6cb323b2ff4",
        "backend/app/local/backup_snapshot.py": "3f8c7204d933fe94c6a7f25bfd0d380df8235c3f",
        "backend/app/local/backup_validate.py": "cc13e00519923e4a8437b97e9668c948ec541fd0",
        "backend/app/local/credentials.py": "ad54517637fc8bc527d76b6433d985875736e163",
        "backend/app/local/runtime.py": "87cd6ab2a97b7e38039d56d1ded66fc45a7a3d4c",
        "backend/app/local/migrate.py": "db3aae9e8b5c566c8c647e9c5b865bfb2d25f83e",
        "backend/app/local/ai_portable_backup.py": "9ff60f98b695561aec6ac1fa8ff214edccb543a1",
        "backend/tests/local/backup_fixture_support.py": "58ad0debbaa7bebe74fa9a1de48c613d2a9f2c0a",
        "backend/migrations_local/versions/20261129_0029_local_collaboration_hint.py": "e8dd4a42b4f7858b832ca7e4d6be9967be20c26e",
    },
    "V": {
        "backend/app/local/backup_incremental.py": "f7827ea350464ae53828bf701e5ed6cb323b2ff4",
        "backend/app/local/backup_snapshot.py": "b3378b3a979e0c92e2ad76178b21c8fa30a4fa4a",
        "backend/app/local/backup_validate.py": "5edb6753e1db1625a3ee527f1a012ae25e451e95",
        "backend/app/local/credentials.py": "ad54517637fc8bc527d76b6433d985875736e163",
        "backend/app/local/runtime.py": "87cd6ab2a97b7e38039d56d1ded66fc45a7a3d4c",
        "backend/app/local/migrate.py": "db3aae9e8b5c566c8c647e9c5b865bfb2d25f83e",
        "backend/app/local/ai_portable_backup.py": "7b21d47c99dcdf002cd3fca71b91d69623a5c403",
        "backend/tests/local/backup_fixture_support.py": "58ad0debbaa7bebe74fa9a1de48c613d2a9f2c0a",
        "backend/migrations_local/versions/20261201_0030_local_weekly_domain.py": "5a8e474f56eb84c9d994d1ec1459f26b820d2027",
    },
}
FIXTURE_ENV = "LC_LEGACY_FIXTURE_ROOT"
TODO_FIRST = "LC-fixture-first-todo"
TODO_SECOND = "LC-fixture-second-todo"
PROMPT_TABLES = frozenset(
    {
        "local_personal_prompt_heads",
        "local_personal_prompt_versions",
        "local_prompt_bundles",
    }
)
IDENTITY_TABLES = frozenset({"local_continuity_state"})


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_generator_env() -> None:
    if os.environ.get("APP_DISABLE_DOTENV") != "1":
        raise RuntimeError("APP_DISABLE_DOTENV=1 is required for fixture generation")
    if not (sys.flags.isolated and sys.dont_write_bytecode and sys.flags.utf8_mode):
        raise RuntimeError("run fixture generation with python -I -B -X utf8")


def _git_blob_oid(data: bytes) -> str:
    # ZIP extraction on Windows may materialize CRLF.  Git blobs in this
    # repository store text with LF, so normalize line endings before hashing.
    normalized = data.replace(b"\r\n", b"\n")
    header = b"blob " + str(len(normalized)).encode("ascii") + b"\0"
    return hashlib.sha1(header + normalized).hexdigest()


def _verify_historical_tree(source_root: Path, role: str) -> dict[str, str]:
    verified: dict[str, str] = {}
    for relative, expected in HISTORICAL_KEY_BLOBS[role].items():
        path = source_root / relative
        if not path.is_file():
            raise RuntimeError(f"historical key file missing for {role}: {relative}")
        actual = _git_blob_oid(path.read_bytes())
        if actual != expected:
            raise RuntimeError(
                f"historical tree mismatch for {role}: {relative} blob {actual} != {expected}"
            )
        verified[relative] = actual
    return verified


def generate_history_fixture(
    *,
    source_root: str | os.PathLike[str],
    output_root: str | os.PathLike[str],
    role: str,
    commit: str | None = None,
) -> dict:
    """Generate B0/D1/B1 from one frozen historical tree in a fresh process.

    The caller must run this in a process that has not imported ``app`` or
    ``tests``.  No project module from the current working tree is used: the
    frozen tree is placed first on sys.path.  DPAPI is replaced in memory with
    a synthetic token vault before the old fixture runs.
    """
    role = role.upper()
    if role not in FIXED_COMMITS:
        raise ValueError(f"unsupported historical role: {role}")
    expected_commit, expected_head = FIXED_COMMITS[role]
    if commit is not None and commit != expected_commit:
        raise ValueError(f"commit does not match fixed {role}: {commit}")
    _require_generator_env()
    src = Path(source_root).resolve(strict=True)
    out = Path(output_root).resolve()
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f"fixture output root is not fresh: {out}")
    if src == out or src in out.parents or out in src.parents:
        raise ValueError("source and output roots must be disjoint")
    if not (src / "backend").is_dir() or not (src / "desktop").is_dir():
        raise ValueError(f"not a frozen source tree: {src}")
    if any(name in sys.modules for name in ("app", "tests", "tests.local")):
        raise RuntimeError("fixture generation must run in a fresh isolated process")
    verified_blobs = _verify_historical_tree(src, role)
    out.mkdir(parents=True, exist_ok=True)
    sys.path[:0] = [
        str(src / "backend"),
        str(src / "desktop"),
        str(src / "desktop" / "tests"),
    ]

    import app.local as app_local  # noqa: PLC0415

    if not Path(app_local.__file__).resolve().is_relative_to(src):
        raise RuntimeError("mixed historical source: app.local did not come from source_root")

    from alembic.script import ScriptDirectory  # noqa: PLC0415
    from app.local import backup_incremental as bi  # noqa: PLC0415
    from app.local import credentials as cr  # noqa: PLC0415
    from app.local import d1_digest as dg  # noqa: PLC0415
    from app.local import migrate as mi  # noqa: PLC0415
    from app.local import todo_repository as tr  # noqa: PLC0415
    from app.local import todo_service as ts  # noqa: PLC0415
    from app.local.backup_snapshot import SnapshotService  # noqa: PLC0415
    from app.local.runtime import LocalRuntime  # noqa: PLC0415
    from tests.local import backup_fixture_support as fx  # noqa: PLC0415

    vault: dict[bytes, bytes] = {}

    def memory_protect(plaintext: bytes, *_args, **_kwargs) -> bytes:
        token = b"lc-memory-" + os.urandom(32)
        vault[token] = bytes(plaintext)
        return token

    def memory_unprotect(token: bytes, *_args, **_kwargs) -> bytes:
        return vault[bytes(token)]

    cr._dpapi_protect = memory_protect
    cr._dpapi_unprotect = memory_unprotect

    head = mi.head_revision()
    heads = list(ScriptDirectory.from_config(mi.alembic_config()).get_heads())
    if heads != [head] or head != expected_head:
        raise AssertionError(f"historical head mismatch: {heads!r} != {expected_head!r}")

    data_dir = out / "runtime" / "data"
    credential_root = out / "runtime" / "credentials"
    data_dir.mkdir(parents=True)
    runtime = LocalRuntime(data_dir, credential_root=credential_root)
    runtime.prepare()
    runtime.launch_id = uuid.uuid4().hex
    seeded = fx.seed_existing_runtime(runtime)
    service = SnapshotService(
        runtime,
        app_version=f"LC-fixture-{role}",
        source_identity={"fixture": f"lc-{role}", "commit": expected_commit},
    )
    event = threading.Event()

    with runtime.session() as session:
        ts.create_todo(
            tr.SqlTodoRepository(session, seeded.profile_id),
            request_id=uuid.uuid4().hex,
            title=TODO_FIRST,
            due_date="2026-09-16",
        )
    b0 = out / "B0.kgmbackup"
    created0 = service.create(b0, password=None, cancel=event)
    assert created0.verified and b0.is_file()

    with runtime.session() as session:
        ts.create_todo(
            tr.SqlTodoRepository(session, seeded.profile_id),
            request_id=uuid.uuid4().hex,
            title=TODO_SECOND,
            due_date="2026-09-18",
        )
    b1 = out / "B1.kgmbackup"
    created1 = service.create(b1, password=None, cancel=event)
    assert created1.verified and b1.is_file()

    parent_name = "kgm-backup-20261220T080000Z-" + "a" * 32 + ".kgmbackup"
    d1 = out / "D1.kgmbackup"
    delta_result = bi.create_incremental(
        service,
        b0,
        b1,
        d1,
        parent_name=parent_name,
        password=None,
        cancel=event,
    )
    parsed, header_meta = bi._read_header_and_meta(d1)
    inspect_zip = out / "_inspect-delta.zip"
    bi._decrypt_to_zip(d1, parsed, header_meta, password=None, target=inspect_zip, cancel=event)
    delta_meta = bi._read_delta_zip(inspect_zip)
    inspect_zip.unlink()
    database_delta = delta_meta["database_delta"]
    if database_delta.get("kind") != "sqlite-pages" or not database_delta.get("changed"):
        raise AssertionError(f"delta is not a non-empty sqlite-pages layer: {database_delta!r}")
    if header_meta.get("parent_name") != parent_name:
        raise AssertionError("delta parent name mismatch")

    verified0 = service.verify(b0, password=None, cancel=event)
    manifest0 = json.loads(json.dumps(verified0.manifest))
    service.discard_verified(verified0)
    verified1 = service.verify(b1, password=None, cancel=event)
    manifest1 = json.loads(json.dumps(verified1.manifest))
    service.discard_verified(verified1)
    db_path = runtime.db_path
    runtime.dispose()

    with contextlib.closing(
        sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)
    ) as connection:
        todos = [row[0] for row in connection.execute("SELECT title FROM local_todos ORDER BY title")]
        revision = dg.single_revision(connection)
    if sorted(todos) != sorted([TODO_FIRST, TODO_SECOND]):
        raise AssertionError(f"unexpected fixture todos: {todos!r}")

    packages = {
        label: {
            "file": path.name,
            "sha256": sha256_file(path),
            "size": path.stat().st_size,
        }
        for label, path in (("B0", b0), ("D1", d1), ("B1", b1))
    }
    manifest = {
        "role": role,
        "source_commit": expected_commit,
        "head": head,
        "revision": revision,
        "todos": sorted(todos),
        "parent_name": parent_name,
        "verified_git_blobs": verified_blobs,
        "source_binding": "fixed Git blob SHA-1 checked with CRLF-to-LF normalization",
        "packages": packages,
        "delta": {
            "kind": database_delta["kind"],
            "page_size": database_delta.get("page_size"),
            "after_pages": database_delta.get("after_pages"),
            "changed_count": len(database_delta.get("changed", [])),
            "changed_pages": [int(item["page"]) for item in database_delta.get("changed", [])],
            "parent_name": header_meta["parent_name"],
            "parent_identity": header_meta["parent_identity"],
            "current_identity": header_meta["current_identity"],
            "parent_database_sha256": manifest0["database"]["sha256"],
            "parent_database_bytes": manifest0["database"]["bytes"],
            "target_database_sha256": delta_meta["database"]["sha256"],
            "target_database_bytes": delta_meta["database"]["bytes"],
            "create_result": delta_result,
        },
        "manifests": {
            "B0": {
                "database_revision": manifest0.get("database_revision"),
                "database_sha256": manifest0["database"]["sha256"],
                "database_bytes": manifest0["database"]["bytes"],
                "counts": manifest0["counts"],
                "snapshot_id": manifest0.get("snapshot_id"),
            },
            "B1": {
                "database_revision": manifest1.get("database_revision"),
                "database_sha256": manifest1["database"]["sha256"],
                "database_bytes": manifest1["database"]["bytes"],
                "counts": manifest1["counts"],
                "snapshot_id": manifest1.get("snapshot_id"),
            },
        },
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if (
        manifest["delta"]["target_database_sha256"]
        != manifest["manifests"]["B1"]["database_sha256"]
    ):
        raise AssertionError("D1 target database summary differs from B1 manifest")
    if role == "V":
        old = load_fixture("O", fixture_root=out.parent)
        cross = out / "cross"
        cross.mkdir()
        restore_confirm(
            old["B0"], cross / "seed", fixture_head=FIXED_COMMITS["O"][1],
            app_version="LC-cross-seed",
        )
        seed = open_runtime(cross / "seed", fresh=False)
        try:
            writer = SnapshotService(
                seed, app_version="LC-cross", source_identity={"commit": expected_commit}
            )
            full = cross / "target.kgmbackup"
            layer = cross / "layer.kgmbackup"
            assert writer.create(full, password=None, cancel=event).verified
            bi.create_incremental(
                writer, old["B0"], full, layer, parent_name=parent_name,
                password=None, cancel=event,
            )
            # Prove the historical reader itself accepts this writer's output.
            check = cross / "self.kgmbackup"
            bi.materialize_incremental(writer, old["B0"], layer, check, cancel=event)
            direct = writer.verify(full, password=None, cancel=event)
            try:
                rebuilt = writer.verify(check, password=None, cancel=event)
                try:
                    assert rebuilt.manifest == direct.manifest
                finally:
                    writer.discard_verified(rebuilt)
            finally:
                writer.discard_verified(direct)
            manifest["cross"] = {
                "parent": sha256_file(old["B0"]),
                "target": sha256_file(full),
                "layer": sha256_file(layer),
            }
        finally:
            seed.dispose()
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def load_fixture(role: str, *, fixture_root: Path | None = None) -> dict:
    raw_root = fixture_root or os.environ.get(FIXTURE_ENV)
    if not raw_root:
        raise AssertionError(
            f"{FIXTURE_ENV} must point at the dynamically generated fixtures; "
            "see the module docstring for the clean-checkout replay steps"
        )
    role = role.upper()
    root = Path(raw_root).resolve() / role
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise AssertionError(f"missing fixture manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected_commit, expected_head = FIXED_COMMITS[role]
    assert manifest["role"] == role
    assert manifest["source_commit"] == expected_commit
    assert manifest["head"] == expected_head
    assert manifest["todos"] == sorted([TODO_FIRST, TODO_SECOND])
    assert manifest["verified_git_blobs"] == HISTORICAL_KEY_BLOBS[role]
    delta = manifest["delta"]
    assert delta["kind"] == "sqlite-pages"
    assert delta["changed_count"] > 0
    assert delta["parent_name"] == manifest["parent_name"]
    assert delta["parent_database_sha256"] == manifest["manifests"]["B0"]["database_sha256"]
    assert delta["parent_database_bytes"] == manifest["manifests"]["B0"]["database_bytes"]
    assert delta["target_database_sha256"] == manifest["manifests"]["B1"]["database_sha256"]
    assert delta["target_database_bytes"] == manifest["manifests"]["B1"]["database_bytes"]
    packages: dict[str, Path] = {}
    for label in ("B0", "D1", "B1"):
        entry = manifest["packages"][label]
        path = root / entry["file"]
        assert path.is_file(), path
        assert path.stat().st_size == entry["size"]
        assert sha256_file(path) == entry["sha256"]
        packages[label] = path
    return {"role": role, "root": root, "manifest": manifest, **packages}


def install_memory_dpapi(monkeypatch) -> None:
    from app.local import credentials as cr  # noqa: PLC0415

    vault: dict[bytes, bytes] = {}

    def memory_protect(plaintext: bytes, *_args, **_kwargs) -> bytes:
        token = b"lc-memory-" + os.urandom(32)
        vault[token] = bytes(plaintext)
        return token

    def memory_unprotect(token: bytes, *_args, **_kwargs) -> bytes:
        return vault[bytes(token)]

    monkeypatch.setattr(cr, "_dpapi_protect", memory_protect)
    monkeypatch.setattr(cr, "_dpapi_unprotect", memory_unprotect)


def open_runtime(base: Path, *, fresh: bool):
    from app.local.runtime import LocalRuntime  # noqa: PLC0415

    if fresh:
        base.mkdir(parents=True, exist_ok=False)
    data_dir = base / "data"
    credential_root = base / "credentials"
    data_dir.mkdir(parents=True, exist_ok=True)
    runtime = LocalRuntime(data_dir, credential_root=credential_root)
    runtime.prepare()
    runtime.launch_id = uuid.uuid4().hex
    return runtime


def runtime_proof(runtime) -> dict:
    from app.local import backup_validate as bv  # noqa: PLC0415
    from app.local import d1_digest as dg  # noqa: PLC0415

    db_path, data_dir = runtime.db_path, runtime.data_dir
    with contextlib.closing(
        sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)
    ) as connection:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
        tables = {}
        table_names = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        ]
        for table in table_names:
            columns = [
                row[1]
                for row in connection.execute('PRAGMA table_info("' + table + '")')
            ]
            rows = sorted(connection.execute("SELECT * FROM " + table).fetchall(), key=repr)
            raw_hash = hashlib.sha256(repr(rows).encode("utf-8")).hexdigest()
            if table in PROMPT_TABLES:
                masked_columns = {
                    index
                    for index, name in enumerate(columns)
                    if name.lower() in {"created_at", "updated_at"}
                }
                placeholder = "<PROMPT_TIMESTAMP>"
                masked = [
                    tuple(
                        placeholder if index in masked_columns else value
                        for index, value in enumerate(row)
                    )
                    for row in rows
                ]
                masked_hash = hashlib.sha256(
                    repr(sorted(masked, key=repr)).encode("utf-8")
                ).hexdigest()
            else:
                masked_hash = raw_hash
            tables[table] = {
                "rows": len(rows),
                "raw": raw_hash,
                "masked": masked_hash,
            }
        continuity = []
        if "local_continuity_state" in table_names:
            for (
                profile_id,
                lineage_id,
                change_seq,
                last_change_at,
                modules,
                created_at,
            ) in (
                connection.execute(
                    "SELECT profile_id, lineage_id, change_seq, "
                    "last_change_at, changed_modules_json, created_at "
                    "FROM local_continuity_state ORDER BY profile_id"
                ).fetchall()
            ):
                continuity.append(
                    {
                        "profile_id": profile_id,
                        "lineage_id": lineage_id,
                        "lineage_len": (
                            len(lineage_id)
                            if isinstance(lineage_id, str)
                            else None
                        ),
                        "change_seq": change_seq,
                        "last_change_at": last_change_at,
                        "changed_modules_json": modules,
                        "created_at": created_at,
                    }
                )
        head = dg.single_revision(connection)
    resources = []
    for item in bv.iter_registered_resources(db_path):
        resource_path = data_dir / item["path"]
        assert resource_path.is_file(), resource_path
        resources.append(
            [
                item.get("kind"),
                item["path"],
                resource_path.stat().st_size,
                sha256_file(resource_path),
            ]
        )
    resources.sort()
    assert integrity == "ok"
    assert not foreign_keys
    return {
        "head": head,
        "tables": tables,
        "resources": resources,
        "continuity": continuity,
    }


def todo_titles(db_path: Path) -> list[str]:
    with contextlib.closing(
        sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)
    ) as connection:
        return sorted(row[0] for row in connection.execute("SELECT title FROM local_todos"))


def proof_at_base(base: Path) -> tuple[dict, list[str]]:
    runtime = open_runtime(base, fresh=False)
    try:
        return runtime_proof(runtime), todo_titles(runtime.db_path)
    finally:
        runtime.dispose()


def compare_proofs(actual: dict, reference: dict) -> dict:
    common = sorted(set(actual["tables"]) & set(reference["tables"]))
    return {
        "table_sets_equal": set(actual["tables"]) == set(reference["tables"]),
        "raw_diffs": sorted(
            table
            for table in common
            if actual["tables"][table]["raw"] != reference["tables"][table]["raw"]
        ),
        "masked_diffs": sorted(
            table
            for table in common
            if actual["tables"][table]["masked"] != reference["tables"][table]["masked"]
        ),
        "row_diffs": sorted(
            table
            for table in common
            if actual["tables"][table]["rows"] != reference["tables"][table]["rows"]
        ),
        "resources_equal": actual["resources"] == reference["resources"],
        "head_equal": actual["head"] == reference["head"],
    }


def assert_resource_inventory(proof: dict, fixture_entry: dict) -> set[str]:
    kinds = {item[0] for item in proof["resources"]}
    assert kinds == {"ai", "export", "original"}, kinds
    counts = fixture_entry["counts"]
    assert len(proof["resources"]) == counts["resources"]
    assert sum(item[2] for item in proof["resources"]) == counts["resources_bytes"]
    return kinds


def restore_confirm(
    package: Path,
    base: Path,
    *,
    fixture_head: str,
    app_version: str,
) -> tuple[dict, Path]:
    from app.local.restore_service import RestoreCore  # noqa: PLC0415
    from app.local.restore_types import MaintenanceHooks  # noqa: PLC0415

    class Hooks(MaintenanceHooks):
        def wait_host_idle(self, cancel: threading.Event) -> bool:
            return not cancel.is_set()

        def stop_transport(self) -> bool:
            return True

    runtime = open_runtime(base, fresh=True)
    core = RestoreCore(
        runtime,
        app_version=app_version,
        source_identity={"lc_test": app_version},
    )
    preview = core.preview(
        package,
        None,
        operation_id=uuid.uuid4().hex,
        cancel=threading.Event(),
    )
    assert preview.profile_present is True
    assert preview.source_revision == fixture_head
    prepared = core.prepare(preview, cancel=threading.Event())
    installed = core.install(prepared, hooks=Hooks(), cancel=threading.Event())
    assert installed.state == "installed_retired"
    assert installed.old_group_preserved is True
    protection = Path(installed.protection_display_path)
    assert protection.is_file() and protection.stat().st_size > 0
    assert core.reopen().state == "reopened"
    parent = runtime.data_dir.parent
    runtime.dispose()
    proof, _todos = proof_at_base(parent)
    return proof, protection


def _materialize_with_observer(bi, service, fixture: dict, rebuilt: Path, runtime) -> tuple[dict, dict]:
    observed: dict = {}
    original_materialize = bi._materialize_database

    def observe(parent_db, zip_path, metadata, target, *, cancel):
        parent_path = Path(parent_db)
        target_path = Path(target)
        observed["delta_kind"] = metadata["database_delta"].get("kind")
        observed["delta_page_size"] = metadata["database_delta"].get("page_size")
        observed["changed_pages"] = len(metadata["database_delta"].get("changed", []))
        observed["parent_size"] = parent_path.stat().st_size
        observed["parent_sha256"] = sha256_file(parent_path)
        observed["metadata_target_size"] = metadata["database"]["bytes"]
        observed["metadata_target_sha256"] = metadata["database"]["sha256"]
        original_materialize(parent_db, zip_path, metadata, target, cancel=cancel)
        observed["rebuilt_size"] = target_path.stat().st_size
        observed["rebuilt_sha256"] = sha256_file(target_path)

    bi._materialize_database = observe
    try:
        result = bi.materialize_incremental(
            service,
            fixture["B0"],
            fixture["D1"],
            rebuilt,
            cancel=threading.Event(),
        )
    finally:
        bi._materialize_database = original_materialize
        runtime.dispose()
    return result, observed


def _assert_materialize_observation(observed: dict, fixture: dict, rebuilt: Path, result: dict) -> None:
    manifest = fixture["manifest"]
    b0 = manifest["manifests"]["B0"]
    b1 = manifest["manifests"]["B1"]
    delta = manifest["delta"]
    assert observed["delta_kind"] == "sqlite-pages"
    assert observed["delta_page_size"] == delta["page_size"] == 4096
    assert observed["changed_pages"] == delta["changed_count"] > 0
    assert observed["parent_size"] == b0["database_bytes"] == delta["parent_database_bytes"]
    assert observed["parent_sha256"] == b0["database_sha256"] == delta["parent_database_sha256"]
    assert observed["metadata_target_size"] == b1["database_bytes"] == delta["target_database_bytes"]
    assert observed["metadata_target_sha256"] == b1["database_sha256"] == delta["target_database_sha256"]
    assert observed["rebuilt_size"] == b1["database_bytes"]
    assert observed["rebuilt_sha256"] == b1["database_sha256"]
    assert rebuilt.is_file()
    assert result["sha256"] == sha256_file(rebuilt)


def assert_upgraded_continuity_baseline(proof: dict) -> None:
    """Old-head restores upgrade independently: F is random, N starts at 0."""
    continuity_rows = proof.get("continuity")
    assert isinstance(continuity_rows, list) and len(continuity_rows) == 1
    item = continuity_rows[0]
    assert isinstance(item["profile_id"], str) and item["profile_id"]
    lineage_id = item["lineage_id"]
    assert isinstance(lineage_id, str) and 16 <= len(lineage_id) <= 64
    assert item["lineage_len"] == len(lineage_id)
    assert item["change_seq"] == 0
    assert item["last_change_at"] is None
    assert item["changed_modules_json"] is None
    datetime.strptime(item["created_at"], "%Y-%m-%d %H:%M:%S.%f")


def assert_independent_upgraded_continuity(
    actual: dict, reference: dict
) -> None:
    """Each independent old-archive upgrade gets its own F and N=0 baseline."""
    assert_upgraded_continuity_baseline(actual)
    assert_upgraded_continuity_baseline(reference)
    left = actual["continuity"][0]
    right = reference["continuity"][0]
    assert left["profile_id"] == right["profile_id"]
    assert left["lineage_id"] != right["lineage_id"]


def _assert_proofs_business_equal(actual: dict, reference: dict, fixture_entry: dict | None = None) -> None:
    comparison = compare_proofs(actual, reference)
    assert comparison["table_sets_equal"] is True
    assert comparison["row_diffs"] == []
    # The only permitted non-prompt hash difference is the explicitly
    # validated independent-upgrade continuity table; every other business
    # table must match exactly.
    assert comparison["masked_diffs"] == ["local_continuity_state"]
    assert set(comparison["raw_diffs"]) <= PROMPT_TABLES | IDENTITY_TABLES
    assert "local_continuity_state" in comparison["raw_diffs"]
    assert comparison["resources_equal"] is True
    assert comparison["head_equal"] is True
    assert_independent_upgraded_continuity(actual, reference)
    if fixture_entry is not None:
        assert_resource_inventory(actual, fixture_entry)
        assert_resource_inventory(reference, fixture_entry)


def test_fixture_manifests_are_from_fixed_historical_writers():
    for role in ("O", "V"):
        fixture = load_fixture(role)
        manifest = fixture["manifest"]
        assert manifest["delta"]["kind"] == "sqlite-pages"
        assert manifest["delta"]["changed_count"] > 0
        assert manifest["packages"]["B0"]["sha256"] != manifest["packages"]["B1"]["sha256"]
        assert manifest["packages"]["D1"]["sha256"] not in {
            manifest["packages"]["B0"]["sha256"],
            manifest["packages"]["B1"]["sha256"],
        }
        assert manifest["manifests"]["B0"]["database_revision"] == manifest["head"]
        assert manifest["manifests"]["B1"]["database_revision"] == manifest["head"]


def test_o_independent_b1_full_point_restores_and_cold_opens(tmp_path, monkeypatch):
    install_memory_dpapi(monkeypatch)
    fixture = load_fixture("O")
    before = sha256_file(fixture["B1"])
    proof, protection = restore_confirm(
        fixture["B1"],
        tmp_path / "restore_o_b1",
        fixture_head=fixture["manifest"]["head"],
        app_version="lc-test-o-b1",
    )
    assert sha256_file(fixture["B1"]) == before
    assert protection.is_file()
    from app.local import migrate as mi  # noqa: PLC0415

    assert proof["head"] == mi.head_revision()
    assert proof["tables"]["local_todos"]["rows"] == 2
    assert_resource_inventory(proof, fixture["manifest"]["manifests"]["B1"])
    assert todo_titles(tmp_path / "restore_o_b1" / "data" / "kindergarten.db") == sorted(
        [TODO_FIRST, TODO_SECOND]
    )


def test_v_same_head_incremental_chain_rebuilds_and_restores(tmp_path, monkeypatch):
    install_memory_dpapi(monkeypatch)
    fixture = load_fixture("V")
    before = {key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")}
    from app.local import backup_incremental as bi  # noqa: PLC0415
    from app.local.backup_snapshot import SnapshotService  # noqa: PLC0415

    runtime = open_runtime(tmp_path / "materialize_v", fresh=True)
    service = SnapshotService(
        runtime,
        app_version="lc-test-v-rebuild",
        source_identity={"lc_test": "v-same-head"},
    )
    rebuilt = tmp_path / "rebuilt_v.kgmbackup"
    result, observed = _materialize_with_observer(
        bi, service, fixture, rebuilt, runtime
    )
    _assert_materialize_observation(observed, fixture, rebuilt, result)
    assert {key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")} == before

    rebuilt_proof, rebuilt_protection = restore_confirm(
        rebuilt,
        tmp_path / "restore_v_rebuilt",
        fixture_head=fixture["manifest"]["head"],
        app_version="lc-test-v-rebuilt",
    )
    direct_proof, direct_protection = restore_confirm(
        fixture["B1"],
        tmp_path / "restore_v_direct",
        fixture_head=fixture["manifest"]["head"],
        app_version="lc-test-v-direct",
    )
    _assert_proofs_business_equal(
        rebuilt_proof, direct_proof, fixture["manifest"]["manifests"]["B1"]
    )
    assert rebuilt_protection.is_file() and direct_protection.is_file()


def test_o_cross_head_incremental_chain_rebuilds_and_restores(tmp_path, monkeypatch):
    install_memory_dpapi(monkeypatch)
    fixture = load_fixture("O")
    before = {key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")}
    from app.local import backup_incremental as bi  # noqa: PLC0415
    from app.local.backup_snapshot import SnapshotService  # noqa: PLC0415

    runtime = open_runtime(tmp_path / "materialize_o", fresh=True)
    service = SnapshotService(
        runtime,
        app_version="lc-test-o-rebuild",
        source_identity={"lc_test": "o-cross-head"},
    )
    rebuilt = tmp_path / "rebuilt_o.kgmbackup"
    result, observed = _materialize_with_observer(
        bi, service, fixture, rebuilt, runtime
    )
    _assert_materialize_observation(observed, fixture, rebuilt, result)
    assert {key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")} == before

    rebuilt_proof, rebuilt_protection = restore_confirm(
        rebuilt,
        tmp_path / "restore_o_rebuilt",
        fixture_head=fixture["manifest"]["head"],
        app_version="lc-test-o-rebuilt",
    )
    direct_proof, direct_protection = restore_confirm(
        fixture["B1"],
        tmp_path / "restore_o_direct",
        fixture_head=fixture["manifest"]["head"],
        app_version="lc-test-o-direct",
    )
    _assert_proofs_business_equal(
        rebuilt_proof, direct_proof, fixture["manifest"]["manifests"]["B1"]
    )
    assert rebuilt_protection.is_file() and direct_protection.is_file()
    assert todo_titles(tmp_path / "restore_o_rebuilt" / "data" / "kindergarten.db") == sorted(
        [TODO_FIRST, TODO_SECOND]
    )


def test_v_pages_written_against_upgraded_o_parent(tmp_path, monkeypatch):
    from app.local import backup_incremental as bi, backup_validate as bv
    from app.local.backup_snapshot import SnapshotService

    install_memory_dpapi(monkeypatch)
    old, new = load_fixture("O"), load_fixture("V")
    cross = new["root"] / "cross"
    parent, layer, target = old["B0"], cross / "layer.kgmbackup", cross / "target.kgmbackup"
    hashes = new["manifest"]["cross"]
    assert [sha256_file(p) for p in (parent, layer, target)] == [
        hashes["parent"], hashes["layer"], hashes["target"]
    ]
    runtime = open_runtime(tmp_path / "reader", fresh=True)
    service = SnapshotService(runtime, app_version="LC07", source_identity={"fixture": "LC07"})
    cancel = threading.Event()
    outputs = []
    validate = bv.validate_database

    def observe(path, **kwargs):
        outputs.append((Path(path), sha256_file(path)))
        return validate(path, **kwargs)

    try:
        with service._verify_source(target, password=None, cancel=cancel) as goal:
            expected = goal.manifest
        raw = old["manifest"]["manifests"]["B0"]
        with monkeypatch.context() as patch:
            patch.setattr(bv, "validate_database", observe)
            out = tmp_path / "rebuilt.kgmbackup"
            bi.materialize_incremental(service, parent, layer, out, cancel=cancel)
            assert len(outputs) == 1
            assert outputs[0][1] == raw["database_sha256"]
            assert not outputs[0][0].exists()
            # The current writer uses raw pages even for these same endpoints.
            fresh = tmp_path / "new.kgmbackup"
            bi.create_incremental(
                service, parent, target, fresh, parent_name=new["manifest"]["parent_name"],
                password=None, cancel=cancel,
            )
            outputs.clear()
            control = tmp_path / "control.kgmbackup"
            bi.materialize_incremental(service, parent, fresh, control, cancel=cancel)
            assert not outputs
        for path in (out, control):
            with service._verify_source(path, password=None, cancel=cancel) as actual:
                assert actual.manifest == expected
                assert actual.source_sha256 == expected["database"]["sha256"]
        assert sha256_file(parent) == hashes["parent"]
    finally:
        runtime.dispose()


def _long_materialize_base(
    tmp_path: Path, label: str, *, min_length: int = 99
) -> Path:
    """Build a path of at least ``min_length`` chars under ``tmp_path``.

    The fixture's longest resource path is about 104 chars; the private
    ``backup-work/materialize-<24hex>/resources`` prefix adds 60 chars.  A
    136-char base therefore makes an internal derivative target 300 chars
    (V base 146 chars -> 310 chars), while the short test path keeps the
    ordinary pytest root usable.  A normal ``tmp_path`` can already be longer
    than the requested target; in that case return a child path at or above
    the minimum instead of failing an exact-length assertion.
    """
    leaf = f"m{label}"
    bare_length = len(str(tmp_path)) + 1 + len(leaf)
    if bare_length >= min_length:
        base = tmp_path / leaf
    else:
        pad = max(1, min_length - len(str(tmp_path)) - 2 - len(leaf))
        base = tmp_path / ("l" * pad) / leaf
    assert len(str(base)) >= min_length, (
        str(base),
        len(str(base)),
        min_length,
    )
    return base


def test_long_work_path_o_v_materialize_cold_open_cancel_and_negative(
    tmp_path, monkeypatch
):
    install_memory_dpapi(monkeypatch)
    from app.local import backup_incremental as bi
    from app.local.backup_snapshot import SnapshotService

    for role in ("O", "V"):
        fixture = load_fixture(role)
        package_hashes = {
            key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")
        }
        short_base = tmp_path / f"short_{role}"
        short_runtime = open_runtime(short_base, fresh=True)
        short_service = SnapshotService(
            short_runtime,
            app_version=f"lc-long-short-{role}",
            source_identity={"lc_test": f"short-{role}"},
        )
        short_rebuilt = tmp_path / f"short_rebuilt_{role}.kgmbackup"
        short_result, short_observed = _materialize_with_observer(
            bi, short_service, fixture, short_rebuilt, short_runtime
        )
        _assert_materialize_observation(
            short_observed, fixture, short_rebuilt, short_result
        )
        short_restore_base = tmp_path / f"short_restore_{role}"
        short_proof, short_protection = restore_confirm(
            short_rebuilt,
            short_restore_base,
            fixture_head=fixture["manifest"]["head"],
            app_version=f"lc-long-short-restore-{role}",
        )
        assert short_protection.is_file()

        long_base = _long_materialize_base(tmp_path, f"{role.lower()}r")
        long_runtime = open_runtime(long_base, fresh=True)
        long_service = SnapshotService(
            long_runtime,
            app_version=f"lc-long-deep-{role}",
            source_identity={"lc_test": f"long-{role}"},
        )
        long_rebuilt = long_base / "rebuilt_long.kgmbackup"
        observed_targets: list[str] = []
        original_copy_stream = bi._copy_stream

        def observe_copy(source, target, *, cancel):
            observed_targets.append(str(target))
            return original_copy_stream(source, target, cancel=cancel)

        bi._copy_stream = observe_copy
        try:
            long_result, long_observed = _materialize_with_observer(
                bi, long_service, fixture, long_rebuilt, long_runtime
            )
        finally:
            bi._copy_stream = original_copy_stream
        derivative_targets = [
            target
            for target in observed_targets
            if "derivatives" in target and len(target) > 260
        ]
        assert derivative_targets, [
            (len(target), target) for target in observed_targets
        ]
        assert max(len(target) for target in observed_targets) > 260
        _assert_materialize_observation(
            long_observed, fixture, long_rebuilt, long_result
        )
        long_restore_base = tmp_path / f"long_restore_{role}"
        long_proof, long_protection = restore_confirm(
            long_rebuilt,
            long_restore_base,
            fixture_head=fixture["manifest"]["head"],
            app_version=f"lc-long-deep-restore-{role}",
        )
        assert long_protection.is_file()
        _assert_proofs_business_equal(
            long_proof, short_proof, fixture["manifest"]["manifests"]["B1"]
        )
        assert todo_titles(
            long_restore_base / "data" / "kindergarten.db"
        ) == sorted([TODO_FIRST, TODO_SECOND])
        cold_again, cold_todos = proof_at_base(long_restore_base)
        assert cold_again["head"] == long_proof["head"]
        assert cold_again["resources"] == long_proof["resources"]
        assert cold_todos == sorted([TODO_FIRST, TODO_SECOND])

        # Cancel on a long runtime work root must not create a package.
        cancel_base = _long_materialize_base(tmp_path, f"{role.lower()}c")
        cancel_runtime = open_runtime(cancel_base, fresh=True)
        cancel_service = SnapshotService(
            cancel_runtime,
            app_version=f"lc-long-cancel-{role}",
            source_identity={"lc_test": f"cancel-{role}"},
        )
        cancel_out = cancel_base / "cancelled.kgmbackup"
        cancel_event = threading.Event()
        cancel_event.set()
        cancel_error = None
        try:
            try:
                bi.materialize_incremental(
                    cancel_service,
                    fixture["B0"],
                    fixture["D1"],
                    cancel_out,
                    cancel=cancel_event,
                )
            except bi.IncrementalBackupError as exc:
                cancel_error = exc
        finally:
            cancel_runtime.dispose()
        assert cancel_error is not None and cancel_error.code == "BACKUP_CANCELLED"
        assert not cancel_out.exists()

        # Wrong parent negative on a long runtime work root.
        negative_base = _long_materialize_base(tmp_path, f"{role.lower()}n")
        negative_runtime = open_runtime(negative_base, fresh=True)
        negative_service = SnapshotService(
            negative_runtime,
            app_version=f"lc-long-negative-{role}",
            source_identity={"lc_test": f"negative-{role}"},
        )
        negative_out = negative_base / "wrong_parent.kgmbackup"
        negative_error = None
        try:
            try:
                bi.materialize_incremental(
                    negative_service,
                    fixture["B1"],
                    fixture["D1"],
                    negative_out,
                    cancel=threading.Event(),
                )
            except bi.IncrementalBackupError as exc:
                negative_error = exc
        finally:
            negative_runtime.dispose()
        assert negative_error is not None
        assert negative_error.code == "BACKUP_PARENT_MISMATCH"
        assert not negative_out.exists()
        assert {
            key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")
        } == package_hashes


def test_long_managed_output_path_o_v_materialize_preview_publish_and_cleanup(
    tmp_path, monkeypatch
):
    install_memory_dpapi(monkeypatch)
    from app.local import backup_fs
    from app.local import backup_incremental as bi
    from app.local.backup_snapshot import SnapshotService
    from app.local.restore_service import RestoreCore

    for role in ("O", "V"):
        fixture = load_fixture(role)
        package_hashes = {
            key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")
        }
        base_min = 136 if role == "O" else 146
        output_parent_min = 195 if role == "O" else 205
        base = _long_materialize_base(
            tmp_path, f"{role.lower()}deep", min_length=base_min
        )
        out_parent = _long_materialize_base(
            tmp_path, f"{role.lower()}out", min_length=output_parent_min
        )
        out_parent.mkdir(parents=True, exist_ok=True)
        out_name = "rebuilt_long.kgmbackup"
        output = out_parent / out_name
        assert len(str(out_parent)) >= output_parent_min
        assert len(str(output)) >= output_parent_min + 1 + len(out_name)
        # The pre-repair names nest output.name twice: a 56-char staged name
        # and a 78-char temp_out name.  Keep the regression at the observed
        # host-local depth (temp_out 274/284 chars) without shrinking the root
        # or the fixture.
        legacy_staged_name = f".{out_name}.build-{'0' * 16}.kgmbackup"
        legacy_temp_out_name = f".{legacy_staged_name}.tmp-{'0' * 16}"
        legacy_staged_len = len(str(out_parent)) + 1 + len(legacy_staged_name)
        legacy_temp_out_len = len(str(out_parent)) + 1 + len(legacy_temp_out_name)
        assert legacy_temp_out_len >= (274 if role == "O" else 284)
        assert legacy_staged_len >= (252 if role == "O" else 262)

        runtime = open_runtime(base, fresh=True)
        service = SnapshotService(
            runtime,
            app_version=f"lc-deep-output-{role}",
            source_identity={"lc_test": f"deep-output-{role}"},
        )
        observed_targets: list[str] = []
        validated: list[str] = []
        publishes: list[tuple[str, str, bool]] = []
        original_copy_stream = bi._copy_stream
        original_validate_tree = bi._validate_tree
        original_publish = backup_fs.publish_no_replace

        def observe_copy(source, target, *, cancel):
            observed_targets.append(str(target))
            return original_copy_stream(source, target, cancel=cancel)

        def observe_validate(manifest, db_path, resources_root, *, cancel):
            validated.append(str(resources_root))
            return original_validate_tree(
                manifest, db_path, resources_root, cancel=cancel
            )

        def observe_publish(temp, destination):
            temp_path = Path(temp)
            dest_path = Path(destination)
            publishes.append(
                (str(temp_path), str(dest_path), temp_path.is_file())
            )
            return original_publish(temp, destination)

        with monkeypatch.context() as patch:
            patch.setattr(bi, "_copy_stream", observe_copy)
            patch.setattr(bi, "_validate_tree", observe_validate)
            patch.setattr(backup_fs, "publish_no_replace", observe_publish)
            result, observed = _materialize_with_observer(
                bi, service, fixture, output, runtime
            )

        assert len(validated) == 1
        resource_targets = [
            target for target in observed_targets if "\\resources\\" in target
        ]
        assert resource_targets
        max_resource_len = max(len(target) for target in resource_targets)
        assert max_resource_len >= (300 if role == "O" else 310), (
            max_resource_len,
            max(resource_targets, key=len),
        )
        _assert_materialize_observation(observed, fixture, output, result)
        assert Path(result["path"]) == output
        assert len(publishes) == 1
        staged_temp, published_target, staged_was_file = publishes[0]
        assert staged_was_file is True
        assert Path(published_target) == output
        assert Path(staged_temp).parent == out_parent
        assert staged_temp != str(output)
        assert len(staged_temp) < 260, len(staged_temp)
        assert not Path(staged_temp).exists()
        assert sorted(path.name for path in out_parent.iterdir()) == [out_name]
        work_root = base / "backup-work"
        if work_root.exists():
            assert list(work_root.iterdir()) == []

        preview_base = tmp_path / f"deep_preview_{role}"
        preview_runtime = open_runtime(preview_base, fresh=True)
        try:
            core = RestoreCore(
                preview_runtime,
                app_version=f"lc-deep-preview-{role}",
                source_identity={"lc_test": f"deep-preview-{role}"},
            )
            preview = core.preview(
                output,
                None,
                operation_id=uuid.uuid4().hex,
                cancel=threading.Event(),
            )
            assert preview.profile_present is True
            assert preview.source_revision == fixture["manifest"]["head"]
        finally:
            preview_runtime.dispose()

        before = output.read_bytes()
        duplicate_runtime = open_runtime(tmp_path / f"deep_dup_{role}", fresh=True)
        try:
            duplicate_service = SnapshotService(
                duplicate_runtime,
                app_version=f"lc-deep-dup-{role}",
                source_identity={"lc_test": f"deep-dup-{role}"},
            )
            with pytest.raises(bi.IncrementalBackupError) as caught:
                bi.materialize_incremental(
                    duplicate_service,
                    fixture["B0"],
                    fixture["D1"],
                    output,
                    cancel=threading.Event(),
                )
            assert caught.value.code == "BACKUP_TARGET_EXISTS"
        finally:
            duplicate_runtime.dispose()
        assert output.read_bytes() == before
        assert sorted(path.name for path in out_parent.iterdir()) == [out_name]

        race_target = out_parent / "race_target.kgmbackup"
        race_runtime = open_runtime(tmp_path / f"deep_race_{role}", fresh=True)
        race_publishes: list[tuple[str, str, bool]] = []

        def racing_publish(temp, destination):
            temp_path = Path(temp)
            dest_path = Path(destination)
            race_publishes.append(
                (str(temp_path), str(dest_path), temp_path.is_file())
            )
            if not dest_path.exists():
                dest_path.write_bytes(b"concurrent-existing-target")
            return original_publish(temp, destination)

        try:
            race_service = SnapshotService(
                race_runtime,
                app_version=f"lc-deep-race-{role}",
                source_identity={"lc_test": f"deep-race-{role}"},
            )
            with monkeypatch.context() as patch:
                patch.setattr(
                    backup_fs, "publish_no_replace", racing_publish
                )
                with pytest.raises(backup_fs.BackupPathError) as caught:
                    bi.materialize_incremental(
                        race_service,
                        fixture["B0"],
                        fixture["D1"],
                        race_target,
                        cancel=threading.Event(),
                    )
            assert caught.value.code == "BACKUP_TARGET_EXISTS"
        finally:
            race_runtime.dispose()
        assert race_target.read_bytes() == b"concurrent-existing-target"
        assert len(race_publishes) == 1
        race_temp, race_dest, race_temp_file = race_publishes[0]
        assert race_temp_file is True
        assert Path(race_dest) == race_target
        assert len(race_temp) < 260, len(race_temp)
        assert not Path(race_temp).exists()
        assert sorted(path.name for path in out_parent.iterdir()) == sorted(
            [out_name, race_target.name]
        )
        assert {
            key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")
        } == package_hashes


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate fixed-tree LC fixtures")
    parser.add_argument("--generate-fixture", required=True, choices=sorted(FIXED_COMMITS))
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--commit", default=None)
    args = parser.parse_args(argv)
    manifest = generate_history_fixture(
        source_root=args.source_root,
        output_root=args.output_root,
        role=args.generate_fixture,
        commit=args.commit,
    )
    print(
        json.dumps(
            {
                "status": "generated",
                "role": manifest["role"],
                "head": manifest["head"],
                "todos": manifest["todos"],
                "delta": {
                    "kind": manifest["delta"]["kind"],
                    "changed_count": manifest["delta"]["changed_count"],
                },
                "packages": manifest["packages"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
