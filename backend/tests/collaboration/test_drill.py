"""Isolated tests for the P3.1 drill verify path.

Real Linux private-root rejection, registration, concurrency, backup
reconciliation, headless refusal and legacy receipt protection are
verified externally against real databases.  This module only exercises
the pure row validation, stored JSON parsing and the verify batch
behaviour through a recording fake connection, using monkeypatch inside
each test function so nothing leaks between tests.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from app.collaboration import drill
from app.collaboration.drill import (
    DrillError,
    _MISSING,
    _parsed_result,
    _validated_legacy_row,
    verify_legacy_receipts,
)

_TEACHER = "a" * 32
_OTHER = "d" * 32
_REQUEST = "0a000000-0000-0000-0000-0000000a0001"
_FINGERPRINT = "b" * 64
_PROOF = "c" * 64
_OTHER_FP = "e" * 64
_OTHER_PROOF = "f" * 64


class _State:
    def __init__(self, name, version=None, detail=None):
        self.name = name
        self.version = version
        self.detail = detail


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

class _Conn:
    """Recording connection serving only the legacy receipt SELECT."""

    def __init__(self, stored):
        self._stored = stored
        self.executed = []

    def exec_driver_sql(self, sql, params=None):
        self.executed.append(sql)
        if "FROM `teacher_start_over_receipts`" in sql:
            return _Result(self._stored)
        raise AssertionError(f"unexpected sql {sql!r}")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _Engine:
    def __init__(self, conn):
        self._conn = conn

    def connect(self):
        return self._conn


def _patch(monkeypatch, state="headless_0014", orphans=None):
    monkeypatch.setattr(drill, "_verify_frozen_sql", lambda: None)
    monkeypatch.setattr(drill, "_read_snapshot", lambda conn: {})
    monkeypatch.setattr(
        drill, "classify_collaboration_schema", lambda snapshot: _State(state)
    )
    monkeypatch.setattr(drill, "_find_orphans", lambda conn, version: list(orphans or []))


_ALIASES = {
    "teacher": "teacher_id",
    "request": "request_id",
    "fingerprint": "request_fingerprint",
    "proof": "verify_hash",
}


def _row(**over):
    base = {
        "teacher_id": _TEACHER,
        "request_id": _REQUEST,
        "request_fingerprint": _FINGERPRINT,
        "verify_hash": _PROOF,
    }
    for key, value in over.items():
        key = _ALIASES.get(key, key)
        if value is _MISSING:
            base.pop(key, None)
        else:
            base[key] = value
    return base

def test_validated_row_accepts_canonical():
    assert _validated_legacy_row(_row()) == (_TEACHER, _REQUEST, _FINGERPRINT, _PROOF)


def test_validated_row_rejects_non_dict():
    with pytest.raises(DrillError):
        _validated_legacy_row(["x"])


def test_validated_row_rejects_missing_field():
    with pytest.raises(DrillError):
        _validated_legacy_row(_row(verify_hash=_MISSING))


def test_validated_row_rejects_extra_field():
    with pytest.raises(DrillError):
        _validated_legacy_row(_row(extra=1))


def test_validated_row_rejects_non_string():
    with pytest.raises(DrillError):
        _validated_legacy_row(_row(teacher=123))


def test_validated_row_rejects_uppercase_teacher():
    with pytest.raises(DrillError):
        _validated_legacy_row(_row(teacher=_TEACHER.upper()))


def test_validated_row_rejects_short_teacher():
    with pytest.raises(DrillError):
        _validated_legacy_row(_row(teacher="a" * 31))


def test_validated_row_rejects_trailing_newline_teacher():
    with pytest.raises(DrillError):
        _validated_legacy_row(_row(teacher=_TEACHER + "\n"))


def test_validated_row_rejects_trailing_newline_fingerprint():
    with pytest.raises(DrillError):
        _validated_legacy_row(_row(fingerprint=_FINGERPRINT + "\n"))


def test_validated_row_rejects_trailing_newline_proof():
    with pytest.raises(DrillError):
        _validated_legacy_row(_row(proof=_PROOF + "\n"))

def test_validated_row_rejects_non_canonical_uuid():
    with pytest.raises(DrillError):
        _validated_legacy_row(_row(request=_REQUEST.upper()))


def test_validated_row_rejects_garbage_uuid():
    with pytest.raises(DrillError):
        _validated_legacy_row(_row(request="nope"))


def test_validated_row_rejects_bad_fingerprint_charset():
    with pytest.raises(DrillError):
        _validated_legacy_row(_row(fingerprint="z" * 64))


def test_validated_row_rejects_short_proof():
    with pytest.raises(DrillError):
        _validated_legacy_row(_row(proof="c" * 63))


def test_parsed_result_accepts_str_json():
    assert _parsed_result('{"k": 1}') == {"k": 1}


def test_parsed_result_accepts_dict():
    assert _parsed_result({"k": 1}) == {"k": 1}


def test_parsed_result_rejects_sql_null():
    assert _parsed_result(None) is _MISSING


def test_parsed_result_rejects_empty_string():
    assert _parsed_result("") is _MISSING


def test_parsed_result_rejects_malformed():
    assert _parsed_result("not json") is _MISSING


def test_parsed_result_rejects_non_dict_json():
    assert _parsed_result("[1, 2]") is _MISSING


def test_parsed_result_accepts_padded_json():
    assert _parsed_result('  {"k": 1}  ') == {"k": 1}


def test_parsed_result_rejects_bad_bytes():
    assert _parsed_result(b"\xff\xfe") is _MISSING

def test_verify_batch_mixed_rows(monkeypatch):
    _patch(monkeypatch)
    stored = [
        (_TEACHER, _REQUEST, _FINGERPRINT, _PROOF, '{"removed_game_configs": 0}'),
        (_OTHER, _REQUEST, _OTHER_FP, _OTHER_PROOF, '{"removed_game_configs": 1}'),
    ]
    conn = _Conn(stored)
    rows = [
        _row(),
        _row(proof="1" * 64),
        _row(verify_hash=123),
        _row(verify_hash=_MISSING),
        _row(extra=1),
        _row(teacher=_TEACHER + "\n"),
        _row(teacher=_OTHER, fingerprint=_OTHER_FP, proof=_OTHER_PROOF),
        _row(teacher=_OTHER, fingerprint=_FINGERPRINT),
        _row(teacher=_TEACHER, fingerprint=_OTHER_FP),
        _row(teacher=_OTHER, fingerprint=_OTHER_FP, proof=_PROOF),
        _row(request=_REQUEST.upper()),
        _row(request="0b000000-0000-0000-0000-0000000b0002"),
    ]
    result = verify_legacy_receipts(_Engine(conn), rows)
    assert result["matched"] == 2
    assert result["results"][0] == {"removed_game_configs": 0}
    for position in (1, 2, 3, 4, 5, 7, 8, 9, 10, 11):
        assert result["results"][position] is None
    assert result["results"][6] == {"removed_game_configs": 1}
    for sql in conn.executed:
        upper = sql.upper()
        assert not any(
            w in upper for w in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "COMMIT")
        )
    assert _PROOF not in json.dumps(result)
    assert _OTHER_PROOF not in json.dumps(result)

def test_verify_malformed_stored_json_excluded(monkeypatch):
    _patch(monkeypatch)
    stored = [(_TEACHER, _REQUEST, _FINGERPRINT, _PROOF, "not json")]
    result = verify_legacy_receipts(_Engine(_Conn(stored)), [_row()])
    assert result["matched"] == 0
    assert result["results"] == [None]


def test_verify_null_stored_json_excluded(monkeypatch):
    _patch(monkeypatch)
    stored = [(_TEACHER, _REQUEST, _FINGERPRINT, _PROOF, None)]
    result = verify_legacy_receipts(_Engine(_Conn(stored)), [_row()])
    assert result["matched"] == 0
    assert result["results"] == [None]


def test_verify_refuses_wrong_state(monkeypatch):
    _patch(monkeypatch, state="current_0015")
    with pytest.raises(DrillError):
        verify_legacy_receipts(_Engine(_Conn([])), [_row()])


def test_verify_refuses_orphans(monkeypatch):
    _patch(monkeypatch, orphans=[{"table": "t", "name": "fk"}])
    with pytest.raises(DrillError):
        verify_legacy_receipts(_Engine(_Conn([])), [_row()])


def test_verify_refuses_frozen_sql_drift(monkeypatch):
    _patch(monkeypatch)

    def boom():
        raise DrillError("frozen sql drift")

    monkeypatch.setattr(drill, "_verify_frozen_sql", boom)
    with pytest.raises(DrillError):
        verify_legacy_receipts(_Engine(_Conn([])), [_row()])
_TOKEN = "raw-synthetic-token-04"
_PEPPER = "raw-synthetic-pepper-042"
_OTHER_TOKEN = "raw-other-token-08"
_OTHER_REQUEST = "0c000000-0000-0000-0000-0000000c0003"

_RAW_ALIASES = {
    "teacher": "teacher_id",
    "request": "request_id",
    "fingerprint": "request_fingerprint",
    "token": "verify_token",
}


def _raw(**over):
    base = {
        "teacher_id": _TEACHER,
        "request_id": _REQUEST,
        "request_fingerprint": _FINGERPRINT,
        "verify_token": _TOKEN,
    }
    for key, value in over.items():
        key = _RAW_ALIASES.get(key, key)
        if value is _MISSING:
            base.pop(key, None)
        else:
            base[key] = value
    return base

class _NoConnect:
    def connect(self):
        raise AssertionError("context must be validated before the database")


class _GuardConn:
    """Recording connection replaying the register_0015 SQL surface."""

    def __init__(self, lock_result=1, header_rows=None):
        self.lock_result = lock_result
        self.header_rows = list(header_rows or [])
        self.executed = []
        self.committed = 0
        self.invalidated = False
        self.rollbacks = 0

    def exec_driver_sql(self, sql, params=None):
        self.executed.append((sql, params))
        if sql == "SELECT DATABASE()":
            return _Result([("k24ccprobe",)])
        if "GET_LOCK(" in sql:
            return _Result([(self.lock_result,)])
        if "RELEASE_LOCK(" in sql:
            return _Result([(1,)])
        if sql.startswith("CREATE TABLE IF NOT EXISTS"):
            return _Result([])
        if sql.startswith("SET TRANSACTION"):
            return _Result([])
        if sql.endswith("FOR UPDATE"):
            return _Result([])
        if "prompt_release_state" in sql:
            return _Result([(1, 0)])
        if sql.startswith("INSERT INTO"):
            return _Result([])
        raise AssertionError(f"unexpected sql {sql!r}")

    def commit(self):
        self.committed += 1

    def rollback(self):
        self.rollbacks += 1

    def invalidate(self):
        self.invalidated = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

def _fake_snapshot(header_rows=()):
    names = sorted(drill._load_manifest()["versions"]["15"]["tables"])
    tables = {name: {} for name in names}
    tables[drill.HEADER_TABLE] = {}
    return {
        "db_name": "k24ccprobe",
        "tables": tables,
        "header": {"present": True, "rows": list(header_rows)},
        "violations": [],
    }


def _patch_register(monkeypatch, states, digests, orphans_seq=None, header_rows=()):
    monkeypatch.setattr(drill, "validate_private_root", lambda value: None)
    monkeypatch.setattr(drill, "_verify_frozen_sql", lambda: None)
    monkeypatch.setattr(
        drill, "_read_snapshot", lambda conn: _fake_snapshot(header_rows)
    )
    seq = {"classify": 0, "digest": 0, "orphans": 0}

    def fake_classify(snapshot):
        index = seq["classify"]
        seq["classify"] += 1
        name, version, detail = states[index]
        return _State(name, version, detail)

    def fake_digest(conn, version):
        index = seq["digest"]
        seq["digest"] += 1
        return digests[index]

    def fake_orphans(conn, version):
        if orphans_seq is None:
            return []
        index = seq["orphans"]
        seq["orphans"] += 1
        return list(orphans_seq[index])

    monkeypatch.setattr(drill, "classify_collaboration_schema", fake_classify)
    monkeypatch.setattr(drill, "_rows_backup_digest", fake_digest)
    monkeypatch.setattr(drill, "_find_orphans", fake_orphans)


def _sql(seq):
    return [entry[0] if isinstance(entry, tuple) else entry for entry in seq]

def _raw_run(monkeypatch, stored, rows, **kw):
    _patch(
        monkeypatch,
        state=kw.get("state", "headless_0014"),
        orphans=kw.get("orphans"),
    )
    return drill.verify_raw_receipts(
        _Engine(_Conn(stored)),
        rows,
        teacher_id=kw.get("teacher_id", _TEACHER),
        pepper=kw.get("pepper", _PEPPER),
        reverified=kw.get("reverified", True),
    )


def test_raw_refuses_reverified_false():
    with pytest.raises(DrillError):
        drill.verify_raw_receipts(
            _NoConnect(), [_raw()], teacher_id=_TEACHER, pepper=_PEPPER,
            reverified=False,
        )


def test_raw_refuses_reverified_truthy_int():
    with pytest.raises(DrillError):
        drill.verify_raw_receipts(
            _NoConnect(), [_raw()], teacher_id=_TEACHER, pepper=_PEPPER,
            reverified=1,
        )


def test_raw_refuses_bad_teacher():
    with pytest.raises(DrillError):
        drill.verify_raw_receipts(
            _NoConnect(), [_raw()], teacher_id="zz", pepper=_PEPPER,
            reverified=True,
        )


def test_raw_refuses_empty_pepper():
    with pytest.raises(DrillError):
        drill.verify_raw_receipts(
            _NoConnect(), [_raw()], teacher_id=_TEACHER, pepper="",
            reverified=True,
        )


def test_raw_valid_context_reaches_database():
    with pytest.raises(AssertionError):
        drill.verify_raw_receipts(
            _NoConnect(), [_raw()], teacher_id=_TEACHER, pepper=_PEPPER,
            reverified=True,
        )

def test_raw_refuses_uppercase_teacher_context():
    with pytest.raises(DrillError):
        drill.verify_raw_receipts(
            _NoConnect(), [_raw()], teacher_id=_TEACHER.upper(), pepper=_PEPPER,
            reverified=True,
        )


def test_raw_row_defects_yield_none(monkeypatch):
    digest = drill.digest_bearer_token(_TOKEN, _PEPPER)
    stored = [(_TEACHER, _REQUEST, _FINGERPRINT, digest, '{"revoked_tokens": 1}')]
    rows = [
        _raw(),
        _raw(extra=1),
        _raw(token=_MISSING),
        _raw(token=""),
        _raw(token=7),
        _raw(teacher=_OTHER),
        _raw(request=_REQUEST.upper()),
        _raw(fingerprint="z" * 64),
        _raw(teacher=_TEACHER.upper()),
    ]
    result = _raw_run(monkeypatch, stored, rows)
    assert result["matched"] == 1
    assert result["results"][0] == {"revoked_tokens": 1}
    assert result["results"][1:] == [None] * 8


def test_raw_rejects_wrong_pepper(monkeypatch):
    digest = drill.digest_bearer_token(_TOKEN, _PEPPER)
    stored = [(_TEACHER, _REQUEST, _FINGERPRINT, digest, '{"revoked_tokens": 1}')]
    result = _raw_run(monkeypatch, stored, [_raw()], pepper="other-pepper")
    assert result == {"matched": 0, "results": [None]}

def test_raw_token_and_impersonation(monkeypatch):
    digest = drill.digest_bearer_token(_TOKEN, _PEPPER)
    stored = [(_TEACHER, _REQUEST, _FINGERPRINT, digest, '{"revoked_tokens": 1}')]
    result = _raw_run(
        monkeypatch, stored,
        [_raw(), _raw(token=_OTHER_TOKEN), _raw(token=digest)],
    )
    assert result["matched"] == 1
    assert result["results"][0] == {"revoked_tokens": 1}
    assert result["results"][1] is None
    assert result["results"][2] is None


def test_raw_result_shape_variants(monkeypatch):
    digest = drill.digest_bearer_token(_TOKEN, _PEPPER)
    requests = [
        "0d000000-0000-0000-0000-0000000d0004",
        "0e000000-0000-0000-0000-0000000e0005",
        "0f000000-0000-0000-0000-0000000f0006",
        "01000000-0000-0000-0000-000000010007",
        "02000000-0000-0000-0000-000000020008",
        "03000000-0000-0000-0000-000000030009",
    ]
    payloads = [
        '{"revoked_tokens": 1, "extra": 2}',
        '{"revoked_tokens": true}',
        '{"revoked_tokens": -1}',
        '{}',
        '{"revoked_tokens": 1.5}',
        '{"removed_memberships": 3}',
    ]
    stored = [
        (_TEACHER, request, _FINGERPRINT, digest, payload)
        for request, payload in zip(requests, payloads)
    ]
    rows = [_raw(request=request) for request in requests]
    result = _raw_run(monkeypatch, stored, rows)
    assert result["matched"] == 1
    assert result["results"][5] == {"removed_memberships": 3}
    assert result["results"][:5] == [None] * 5

def test_raw_batch_mixed_no_leak(monkeypatch):
    digest = drill.digest_bearer_token(_TOKEN, _PEPPER)
    other_digest = drill.digest_bearer_token(_OTHER_TOKEN, _PEPPER)
    stored = [
        (_TEACHER, _REQUEST, _FINGERPRINT, digest, '{"revoked_tokens": 1}'),
        (_TEACHER, _OTHER_REQUEST, _OTHER_FP, other_digest,
         '{"removed_memberships": 2}'),
    ]
    conn = _Conn(stored)
    _patch(monkeypatch)
    rows = [
        _raw(),
        _raw(token=_OTHER_TOKEN),
        _raw(teacher=_OTHER, request=_OTHER_REQUEST,
             fingerprint=_OTHER_FP, token=_OTHER_TOKEN),
        _raw(extra=1),
        _raw(token=_MISSING),
        _raw(request=_REQUEST.upper()),
        _raw(request=_OTHER_REQUEST, fingerprint=_OTHER_FP,
             token=_OTHER_TOKEN),
        _raw(token=_OTHER_PROOF),
    ]
    result = drill.verify_raw_receipts(
        _Engine(conn), rows,
        teacher_id=_TEACHER, pepper=_PEPPER, reverified=True,
    )
    assert result["matched"] == 2
    assert result["results"][0] == {"revoked_tokens": 1}
    assert result["results"][6] == {"removed_memberships": 2}
    for position in (1, 2, 3, 4, 5, 7):
        assert result["results"][position] is None
    for sql in conn.executed:
        upper = sql.upper()
        assert not any(
            w in upper
            for w in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "COMMIT")
        )
    dumped = json.dumps(result)
    assert _TOKEN not in dumped and _OTHER_TOKEN not in dumped
    assert digest not in dumped and other_digest not in dumped

def test_raw_refuses_wrong_state(monkeypatch):
    with pytest.raises(DrillError):
        _raw_run(monkeypatch, [], [_raw()], state="current_0015")


def test_raw_refuses_orphans(monkeypatch):
    with pytest.raises(DrillError):
        _raw_run(
            monkeypatch, [], [_raw()],
            orphans=[{"table": "t", "name": "fk"}],
        )



def _register_call(conn):
    return drill.register_0015(
        _Engine(conn), private_root="k24cc-guard",
        expected_db="k24ccprobe", backup_sha256="d" * 64,
    )


_HEADLESS = ("headless_0015", None, None)
_CURRENT = ("current_0015", None, None)
_LEGAL_HEADER = ("invalid_header", 15, {"rows": 0})

def test_register_guard_locks_header_and_tables(monkeypatch):
    _patch_register(
        monkeypatch, [_HEADLESS, _LEGAL_HEADER, _CURRENT], ["d" * 64, "d" * 64]
    )
    conn = _GuardConn()
    assert _register_call(conn) == {"ok": True, "created": True}
    texts = _sql(conn.executed)
    ddl_at = texts.index(drill.HEADER_DDL)
    assert texts[ddl_at + 1] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
    locks = [
        f"SELECT * FROM `{name}` FOR UPDATE"
        for name in sorted(drill._load_manifest()["versions"]["15"]["tables"])
    ]
    locks.append(f"SELECT * FROM `{drill.HEADER_TABLE}` FOR UPDATE")
    assert texts[ddl_at + 2:ddl_at + 2 + len(locks)] == locks
    insert_at = next(
        index for index, text in enumerate(texts) if text.startswith("INSERT INTO")
    )
    assert insert_at > ddl_at + 2 + len(locks)
    seeds = [
        i for i, t in enumerate(texts)
        if "prompt_release_state" in t and not t.endswith("FOR UPDATE")
    ]
    assert len(seeds) == 2 and seeds[0] < ddl_at
    assert ddl_at + 2 + len(locks) == seeds[1] < insert_at
    assert conn.committed == 1
    assert conn.executed[insert_at][1][2] == "k24ccprobe"
    assert not any(
        word in text.upper()
        for text in texts
        for word in ("UPDATE ", "DELETE ", "DROP ", "ALTER ")
    )

def test_register_guard_refuses_business_drift(monkeypatch):
    _patch_register(
        monkeypatch, [_HEADLESS, ("partial_ddl", None, None)], ["d" * 64, "d" * 64]
    )
    conn = _GuardConn()
    with pytest.raises(DrillError) as exc:
        _register_call(conn)
    assert "drift under lock" in str(exc.value)
    assert conn.invalidated and conn.committed == 0
    assert not any(t.startswith("INSERT INTO") for t in _sql(conn.executed))


def test_register_guard_refuses_bad_header(monkeypatch):
    _patch_register(
        monkeypatch,
        [_HEADLESS, ("invalid_header", 15, {"extra_indexes": ["ix_drift"]})],
        ["d" * 64, "d" * 64],
    )
    conn = _GuardConn()
    with pytest.raises(DrillError) as exc:
        _register_call(conn)
    assert "drift under lock" in str(exc.value)
    assert conn.invalidated and conn.committed == 0
    assert not any(t.startswith("INSERT INTO") for t in _sql(conn.executed))

def test_register_guard_refuses_header_with_rows(monkeypatch):
    _patch_register(
        monkeypatch, [_HEADLESS, ("invalid_header", 15, {"rows": 1})],
        ["d" * 64, "d" * 64],
    )
    conn = _GuardConn()
    with pytest.raises(DrillError) as exc:
        _register_call(conn)
    assert "drift under lock" in str(exc.value)
    assert conn.invalidated and conn.committed == 0
    assert not any(t.startswith("INSERT INTO") for t in _sql(conn.executed))


def test_register_guard_refuses_data_drift(monkeypatch):
    _patch_register(
        monkeypatch, [_HEADLESS, _LEGAL_HEADER], ["d" * 64, "e" * 64]
    )
    conn = _GuardConn()
    with pytest.raises(DrillError) as exc:
        _register_call(conn)
    assert "data digest" in str(exc.value)
    assert conn.invalidated and conn.committed == 0
    assert not any(t.startswith("INSERT INTO") for t in _sql(conn.executed))


def test_register_guard_refuses_orphans_drift(monkeypatch):
    _patch_register(
        monkeypatch, [_HEADLESS, _LEGAL_HEADER], ["d" * 64, "d" * 64],
        orphans_seq=[[], [{"table": "t", "name": "fk"}]],
    )
    conn = _GuardConn()
    with pytest.raises(DrillError) as exc:
        _register_call(conn)
    assert "orphans" in str(exc.value)
    assert conn.invalidated and conn.committed == 0
    assert not any(t.startswith("INSERT INTO") for t in _sql(conn.executed))

def test_register_idempotent_relocks_and_rechecks(monkeypatch):
    _patch_register(monkeypatch, [_CURRENT, _CURRENT], ["d" * 64, "d" * 64])
    conn = _GuardConn()
    assert _register_call(conn) == {"ok": True, "created": False}
    texts = _sql(conn.executed)
    joined = " ".join(texts)
    assert "CREATE TABLE" not in joined and "INSERT INTO" not in joined
    assert "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" in joined
    locks = [
        f"SELECT * FROM `{name}` FOR UPDATE"
        for name in sorted(drill._load_manifest()["versions"]["15"]["tables"])
    ]
    locks.append(f"SELECT * FROM `{drill.HEADER_TABLE}` FOR UPDATE")
    for lock in locks:
        assert lock in texts
    seeds = [
        i for i, t in enumerate(texts)
        if "prompt_release_state" in t and not t.endswith("FOR UPDATE")
    ]
    assert len(seeds) == 2
    assert conn.rollbacks == 1 and conn.committed == 0
    assert conn.invalidated is False


def test_register_idempotent_digest_drift(monkeypatch):
    _patch_register(monkeypatch, [_CURRENT, _CURRENT], ["d" * 64, "e" * 64])
    conn = _GuardConn()
    with pytest.raises(DrillError) as exc:
        _register_call(conn)
    assert "data digest" in str(exc.value)
    assert conn.rollbacks == 1 and conn.committed == 0
    assert conn.invalidated is True
    assert not any(t.startswith("INSERT INTO") for t in _sql(conn.executed))


def test_register_lock_failure_invalidates(monkeypatch):
    _patch_register(monkeypatch, [], [])
    conn = _GuardConn(lock_result=0)
    with pytest.raises(DrillError) as exc:
        _register_call(conn)
    assert "could not acquire" in str(exc.value)
    assert conn.invalidated is True
    texts = _sql(conn.executed)
    assert len(texts) == 1 and "GET_LOCK" in texts[0]

class _SideConn:
    """Serves the identity, seed and legacy-count reads of one side."""

    def __init__(self, db, business=None, legacy_rows=0, seed=(1, 0)):
        self.db = db
        self.business = business if business is not None else {}
        self.legacy_rows = legacy_rows
        self.seed = seed
        self.executed = []

    def exec_driver_sql(self, sql, params=None):
        self.executed.append(sql)
        if sql == "SELECT DATABASE()":
            return _Result([(self.db,)])
        if "prompt_release_state" in sql:
            return _Result([self.seed])
        if "COUNT(*)" in sql and "teacher_start_over_receipts" in sql:
            return _Result([(self.legacy_rows,)])
        raise AssertionError(f"unexpected sql {sql!r}")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _BrokenConn:
    def exec_driver_sql(self, sql, params=None):
        raise RuntimeError("read failed")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _NullCountConn:
    def exec_driver_sql(self, sql, params=None):
        if "COUNT(*)" in sql:
            return _Result([])
        raise AssertionError(f"unexpected sql {sql!r}")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

class _FreshConn:
    """Serves the identity and per-table freshness reads of one side."""

    def __init__(self, db, legacy_hit=False, current_hit=False, broken=False):
        self.db = db
        self.legacy_hit = legacy_hit
        self.current_hit = current_hit
        self.broken = broken
        self.executed = []

    def exec_driver_sql(self, sql, params=None):
        self.executed.append(sql)
        if sql == "SELECT DATABASE()":
            return _Result([(self.db,)])
        if "teacher_start_over_receipts" in sql and "WHERE" in sql:
            if self.broken:
                raise RuntimeError("read failed")
            return _Result([(1,)] if self.legacy_hit else [])
        if "start_over_receipts" in sql and "WHERE" in sql:
            if self.broken:
                raise RuntimeError("read failed")
            return _Result([(1,)] if self.current_hit else [])
        raise AssertionError(f"unexpected sql {sql!r}")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _patch_reconcile(monkeypatch, states, orphans=None):
    monkeypatch.setattr(drill, "_verify_frozen_sql", lambda: None)
    monkeypatch.setattr(
        drill,
        "_read_snapshot",
        lambda conn: {
            "db_name": conn.db,
            "tables": {},
            "header": {"present": False, "rows": []},
            "violations": [],
        },
    )
    monkeypatch.setattr(
        drill, "_business_state", lambda conn, version: conn.business
    )
    seq = {"classify": 0}

    def fake_classify(snapshot):
        index = seq["classify"]
        seq["classify"] += 1
        name, version, detail = states[index]
        return _State(name, version, detail)

    monkeypatch.setattr(drill, "classify_collaboration_schema", fake_classify)
    monkeypatch.setattr(drill, "_find_orphans", lambda conn, version: list(orphans or []))


def _patch_fresh(monkeypatch, legacy_state="headless_0014", current_state="headless_0015", orphans=None):
    """Two-sided compliant stubs for the fresh-id valid scenarios."""
    monkeypatch.setattr(drill, "_verify_frozen_sql", lambda: None)
    monkeypatch.setattr(
        drill,
        "_read_snapshot",
        lambda conn: {
            "db_name": conn.db,
            "tables": {},
            "header": {"present": False, "rows": []},
            "violations": [],
        },
    )
    seq = {"classify": 0}

    def fake_classify(snapshot):
        index = seq["classify"]
        seq["classify"] += 1
        return _State(legacy_state if index == 0 else current_state)

    monkeypatch.setattr(drill, "classify_collaboration_schema", fake_classify)
    monkeypatch.setattr(drill, "_find_orphans", lambda conn, version: list(orphans or []))

def test_census_counts_zero_rows_on_headless(monkeypatch):
    _patch(monkeypatch, state="headless_0014")
    conn = _SideConn("k24ccx", legacy_rows=0)
    result = drill.census_0014(_Engine(conn))
    assert result == {"ok": True, "legacy_rows": 0}
    assert conn.executed == [
        "SELECT COUNT(*) FROM `teacher_start_over_receipts`"
    ]


def test_census_counts_legacy_rows(monkeypatch):
    _patch(monkeypatch, state="legacy_0014")
    conn = _SideConn("k24ccx", legacy_rows=2)
    assert drill.census_0014(_Engine(conn)) == {"ok": True, "legacy_rows": 2}


def test_census_refuses_wrong_state(monkeypatch):
    _patch(monkeypatch, state="current_0015")
    with pytest.raises(DrillError):
        drill.census_0014(_Engine(_SideConn("k24ccx")))


def test_census_refuses_orphans(monkeypatch):
    _patch(monkeypatch, orphans=[{"table": "t", "name": "fk"}])
    with pytest.raises(DrillError):
        drill.census_0014(_Engine(_SideConn("k24ccx")))

def test_census_refuses_unreadable_count(monkeypatch):
    _patch(monkeypatch, state="headless_0014")
    with pytest.raises(DrillError) as exc:
        drill.census_0014(_Engine(_BrokenConn()))
    assert "could not count legacy receipts" in str(exc.value)
    assert "read failed" not in str(exc.value)


def test_census_refuses_null_count(monkeypatch):
    _patch(monkeypatch, state="headless_0014")
    with pytest.raises(DrillError):
        drill.census_0014(_Engine(_NullCountConn()))


def test_census_never_writes(monkeypatch):
    _patch(monkeypatch, state="legacy_0014")
    conn = _SideConn("k24ccx", legacy_rows=1)
    drill.census_0014(_Engine(conn))
    for sql in conn.executed:
        assert not any(
            w in sql.upper()
            for w in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER")
        )


_BUSINESS = {
    "alpha": ("CREATE TABLE alpha (id INT)", [(1,)]),
    "beta": ("CREATE TABLE beta (id INT)", [(2,)]),
}

def test_reconcile_v14_normal_route(monkeypatch):
    _patch_reconcile(
        monkeypatch, [("headless_0014", None, None), ("headless_0014", None, None)]
    )
    source = _SideConn("k24ccsrc", business=_BUSINESS, legacy_rows=0)
    target = _SideConn("k24cctgt", business=dict(_BUSINESS), legacy_rows=0)
    result = drill.reconcile_rebuild(
        _Engine(source), _Engine(target), version=14
    )
    expected = hashlib.sha256(
        repr(sorted(_BUSINESS.items())).encode("utf-8")
    ).hexdigest()
    assert result == {
        "ok": True,
        "digest": expected,
        "version": 14,
        "legacy_rows": 0,
        "route": "normal",
    }


def test_reconcile_v14_readonly_route(monkeypatch):
    _patch_reconcile(
        monkeypatch, [("legacy_0014", None, None), ("headless_0014", None, None)]
    )
    source = _SideConn("k24ccsrc", business=_BUSINESS, legacy_rows=1)
    target = _SideConn("k24cctgt", business=dict(_BUSINESS), legacy_rows=1)
    result = drill.reconcile_rebuild(
        _Engine(source), _Engine(target), version=14
    )
    assert result["route"] == "readonly"
    assert result["legacy_rows"] == 1
    assert result["version"] == 14


def test_reconcile_v15_no_route(monkeypatch):
    _patch_reconcile(
        monkeypatch, [("headless_0015", None, None), ("current_0015", None, None)]
    )
    source = _SideConn("k24ccsrc", business=_BUSINESS)
    target = _SideConn("k24cctgt", business=dict(_BUSINESS))
    result = drill.reconcile_rebuild(
        _Engine(source), _Engine(target), version=15
    )
    assert result["legacy_rows"] is None
    assert "route" not in result
    assert result["version"] == 15

def test_reconcile_refuses_same_database(monkeypatch):
    _patch_reconcile(monkeypatch, [("headless_0014", None, None)] * 2)
    source = _SideConn("k24ccsame", business=_BUSINESS)
    target = _SideConn("k24ccsame", business=dict(_BUSINESS))
    with pytest.raises(DrillError) as exc:
        drill.reconcile_rebuild(_Engine(source), _Engine(target), version=14)
    assert "two different databases" in str(exc.value)


def test_reconcile_refuses_bad_version():
    with pytest.raises(DrillError) as exc:
        drill.reconcile_rebuild(_NoConnect(), _NoConnect(), version=13)
    assert "only supports versions 14 and 15" in str(exc.value)


def test_reconcile_refuses_table_set_drift(monkeypatch):
    _patch_reconcile(
        monkeypatch, [("headless_0014", None, None), ("headless_0014", None, None)]
    )
    source = _SideConn("k24ccsrc", business=_BUSINESS)
    target = _SideConn(
        "k24cctgt",
        business={
            "alpha": _BUSINESS["alpha"],
            "gamma": ("CREATE TABLE gamma (id INT)", [(3,)]),
        },
    )
    with pytest.raises(DrillError) as exc:
        drill.reconcile_rebuild(_Engine(source), _Engine(target), version=14)
    assert "table sets differ" in str(exc.value)

def test_reconcile_refuses_row_drift(monkeypatch):
    _patch_reconcile(
        monkeypatch, [("headless_0014", None, None), ("headless_0014", None, None)]
    )
    source = _SideConn("k24ccsrc", business=_BUSINESS)
    drifted = dict(_BUSINESS)
    drifted["beta"] = ("CREATE TABLE beta (id INT)", [(2,), (9,)])
    target = _SideConn("k24cctgt", business=drifted)
    with pytest.raises(DrillError) as exc:
        drill.reconcile_rebuild(_Engine(source), _Engine(target), version=14)
    assert "differs on table 'beta'" in str(exc.value)


def test_reconcile_refuses_bad_state(monkeypatch):
    _patch_reconcile(
        monkeypatch, [("headless_0014", None, None), ("partial_ddl", None, None)]
    )
    source = _SideConn("k24ccsrc", business=_BUSINESS)
    target = _SideConn("k24cctgt", business=dict(_BUSINESS))
    with pytest.raises(DrillError) as exc:
        drill.reconcile_rebuild(_Engine(source), _Engine(target), version=14)
    assert "requires one of" in str(exc.value)


def test_reconcile_refuses_orphans(monkeypatch):
    _patch_reconcile(
        monkeypatch,
        [("headless_0014", None, None), ("headless_0014", None, None)],
        orphans=[{"table": "t", "name": "fk"}],
    )
    source = _SideConn("k24ccsrc", business=_BUSINESS)
    target = _SideConn("k24cctgt", business=dict(_BUSINESS))
    with pytest.raises(DrillError):
        drill.reconcile_rebuild(_Engine(source), _Engine(target), version=14)

def test_reconcile_refuses_seed_drift(monkeypatch):
    _patch_reconcile(
        monkeypatch, [("headless_0015", None, None), ("headless_0015", None, None)]
    )
    source = _SideConn("k24ccsrc", business=_BUSINESS, seed=(2, 0))
    target = _SideConn("k24cctgt", business=dict(_BUSINESS), seed=(1, 0))
    with pytest.raises(DrillError) as exc:
        drill.reconcile_rebuild(_Engine(source), _Engine(target), version=15)
    assert "prompt_release_state" in str(exc.value)


def test_reconcile_never_writes(monkeypatch):
    _patch_reconcile(
        monkeypatch, [("headless_0014", None, None), ("headless_0014", None, None)]
    )
    source = _SideConn("k24ccsrc", business=_BUSINESS, legacy_rows=0)
    target = _SideConn("k24cctgt", business=dict(_BUSINESS), legacy_rows=0)
    drill.reconcile_rebuild(_Engine(source), _Engine(target), version=14)
    for conn in (source, target):
        for sql in conn.executed:
            assert not any(
                w in sql.upper()
                for w in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER")
            )

def test_fresh_id_true_when_absent_both(monkeypatch):
    _patch_fresh(monkeypatch)
    result = drill.new_request_id_is_fresh(
        _Engine(_FreshConn("k24cclegacy")),
        _Engine(_FreshConn("k24cccurrent")),
        "0a000000-0000-0000-0000-0000000a0001",
    )
    assert result is True


def test_fresh_id_false_when_legacy_hit(monkeypatch):
    _patch_fresh(monkeypatch)
    result = drill.new_request_id_is_fresh(
        _Engine(_FreshConn("k24cclegacy", legacy_hit=True)),
        _Engine(_FreshConn("k24cccurrent")),
        "0a000000-0000-0000-0000-0000000a0001",
    )
    assert result is False


def test_fresh_id_false_when_current_hit(monkeypatch):
    _patch_fresh(monkeypatch)
    result = drill.new_request_id_is_fresh(
        _Engine(_FreshConn("k24cclegacy")),
        _Engine(_FreshConn("k24cccurrent", current_hit=True)),
        "0a000000-0000-0000-0000-0000000a0001",
    )
    assert result is False


def test_fresh_id_refuses_non_canonical():
    with pytest.raises(DrillError) as exc:
        drill.new_request_id_is_fresh(_NoConnect(), _NoConnect(), "nope")
    assert "canonical UUID" in str(exc.value)

def test_fresh_id_refuses_same_database(monkeypatch):
    _patch(monkeypatch)
    with pytest.raises(DrillError) as exc:
        drill.new_request_id_is_fresh(
            _Engine(_FreshConn("k24ccsame")),
            _Engine(_FreshConn("k24ccsame")),
            "0a000000-0000-0000-0000-0000000a0001",
        )
    assert "two different databases" in str(exc.value)


def test_fresh_id_refuses_bad_state(monkeypatch):
    _patch(monkeypatch, state="current_0015")
    with pytest.raises(DrillError):
        drill.new_request_id_is_fresh(
            _Engine(_FreshConn("k24cclegacy")),
            _Engine(_FreshConn("k24cccurrent")),
            "0a000000-0000-0000-0000-0000000a0001",
        )


def test_fresh_id_refuses_orphans(monkeypatch):
    _patch(monkeypatch, orphans=[{"table": "t", "name": "fk"}])
    with pytest.raises(DrillError):
        drill.new_request_id_is_fresh(
            _Engine(_FreshConn("k24cclegacy")),
            _Engine(_FreshConn("k24cccurrent")),
            "0a000000-0000-0000-0000-0000000a0001",
        )


def test_fresh_id_refuses_broken_read(monkeypatch):
    _patch_fresh(monkeypatch)
    with pytest.raises(DrillError) as exc:
        drill.new_request_id_is_fresh(
            _Engine(_FreshConn("k24cclegacy", broken=True)),
            _Engine(_FreshConn("k24cccurrent")),
            "0a000000-0000-0000-0000-0000000a0001",
        )
    assert "could not read" in str(exc.value)
    assert "read failed" not in str(exc.value)

def test_fresh_id_never_writes(monkeypatch):
    _patch_fresh(monkeypatch)
    legacy = _FreshConn("k24cclegacy")
    current = _FreshConn("k24cccurrent")
    drill.new_request_id_is_fresh(
        _Engine(legacy), _Engine(current),
        "0a000000-0000-0000-0000-0000000a0001",
    )
    for conn in (legacy, current):
        for sql in conn.executed:
            assert not any(
                w in sql.upper()
                for w in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER")
            )


def test_retained_matches_with_exact_context(monkeypatch):
    _patch(monkeypatch)
    digest = drill.digest_bearer_token(_TOKEN, _PEPPER)
    stored = [(_TEACHER, _REQUEST, _FINGERPRINT, digest, '{"revoked_tokens": 1}')]
    result = drill.verify_retained_receipts(
        _Engine(_Conn(stored)), [_raw()],
        teacher_id=_TEACHER, pepper=_PEPPER, reverified=True,
        key_version=drill._RETAINED_KEY_VERSION,
        identity_basis=drill._RETAINED_IDENTITY_BASIS,
    )
    assert result == {"matched": 1, "results": [{"revoked_tokens": 1}]}

def test_retained_refuses_wrong_key_version():
    with pytest.raises(DrillError) as exc:
        drill.verify_retained_receipts(
            _NoConnect(), [_raw()], teacher_id=_TEACHER, pepper=_PEPPER,
            reverified=True, key_version="v14-synthetic-2",
            identity_basis=drill._RETAINED_IDENTITY_BASIS,
        )
    assert "key_version" in str(exc.value)


def test_retained_refuses_arbitrary_identity_marker():
    with pytest.raises(DrillError) as exc:
        drill.verify_retained_receipts(
            _NoConnect(), [_raw()], teacher_id=_TEACHER, pepper=_PEPPER,
            reverified=True, key_version=drill._RETAINED_KEY_VERSION,
            identity_basis="any-nonempty-marker",
        )
    assert "identity_basis" in str(exc.value)


def test_retained_refuses_missing_identity_marker():
    with pytest.raises(DrillError):
        drill.verify_retained_receipts(
            _NoConnect(), [_raw()], teacher_id=_TEACHER, pepper=_PEPPER,
            reverified=True, key_version=drill._RETAINED_KEY_VERSION,
            identity_basis="",
        )


def test_retained_refuses_truthy_reverified():
    with pytest.raises(DrillError):
        drill.verify_retained_receipts(
            _NoConnect(), [_raw()], teacher_id=_TEACHER, pepper=_PEPPER,
            reverified=1, key_version=drill._RETAINED_KEY_VERSION,
            identity_basis=drill._RETAINED_IDENTITY_BASIS,
        )

def test_retained_refuses_bad_teacher_and_pepper():
    with pytest.raises(DrillError):
        drill.verify_retained_receipts(
            _NoConnect(), [_raw()], teacher_id="zz", pepper=_PEPPER,
            reverified=True, key_version=drill._RETAINED_KEY_VERSION,
            identity_basis=drill._RETAINED_IDENTITY_BASIS,
        )
    with pytest.raises(DrillError):
        drill.verify_retained_receipts(
            _NoConnect(), [_raw()], teacher_id=_TEACHER, pepper="",
            reverified=True, key_version=drill._RETAINED_KEY_VERSION,
            identity_basis=drill._RETAINED_IDENTITY_BASIS,
        )


def test_retained_valid_context_reaches_database():
    with pytest.raises(AssertionError):
        drill.verify_retained_receipts(
            _NoConnect(), [_raw()], teacher_id=_TEACHER, pepper=_PEPPER,
            reverified=True, key_version=drill._RETAINED_KEY_VERSION,
            identity_basis=drill._RETAINED_IDENTITY_BASIS,
        )


def test_retained_reuses_raw_proof_path(monkeypatch):
    _patch(monkeypatch)
    digest = drill.digest_bearer_token(_TOKEN, _PEPPER)
    stored = [(_TEACHER, _REQUEST, _FINGERPRINT, digest, '{"revoked_tokens": 1}')]
    rows = [
        _raw(),
        _raw(token=_OTHER_TOKEN),
        _raw(token=digest),
        _raw(extra=1),
    ]
    result = drill.verify_retained_receipts(
        _Engine(_Conn(stored)), rows,
        teacher_id=_TEACHER, pepper=_PEPPER, reverified=True,
        key_version=drill._RETAINED_KEY_VERSION,
        identity_basis=drill._RETAINED_IDENTITY_BASIS,
    )
    assert result["matched"] == 1
    assert result["results"][0] == {"revoked_tokens": 1}
    assert result["results"][1:] == [None] * 3
    assert _TOKEN not in json.dumps(result)

def test_retention_days_takes_longer():
    assert drill.retention_days(10, 3) == 10
    assert drill.retention_days(3, 10) == 10
    assert drill.retention_days(0, 0) == 0
    assert drill.retention_days(5, 5) == 5


def test_retention_days_refuses_unclear():
    bad = ((True, 1), (1, True), (-1, 0), (0, -1), (1.5, 0), ("10", 0), (None, 0))
    for oldest, query in bad:
        with pytest.raises(DrillError) as exc:
            drill.retention_days(oldest, query)
        assert "non-negative integer" in str(exc.value)