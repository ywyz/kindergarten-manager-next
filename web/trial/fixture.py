#!/usr/bin/env python3
"""Synthetic fixture CLI for the isolated P2-P4 trial database.

Run from the repository root on the Linux trial host::

    PYTHONPATH=backend APP_DISABLE_DOTENV=1 \\
        python web/trial/fixture.py seed

    PYTHONPATH=backend APP_DISABLE_DOTENV=1 \\
        python web/trial/fixture.py issue a --purpose recovery \\
        --output /path/to/private-dir/new-code.json

The CLI requires ``APP_DISABLE_DOTENV=1`` before loading settings.  Only the
explicitly named environment variables are read:
``KGM_COLLAB_DATABASE_URL``, ``KGM_COLLAB_TOKEN_PEPPER``,
``KGM_COLLAB_PREVIEW_SECRET`` and ``WEB_TRIAL_DB_UUID``.  The database
connection is guarded by the strict canonical URL, the server UUID, the
database name, MySQL 8.4 and the runtime account on the same connection as
the write transaction.  No migration, DDL or cleanup is performed here.
Secrets, SQL, tracebacks and code plaintext are never printed; issued codes
are written only to a new 0600 JSON file in an existing private directory.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import stat
import sys
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Callable, Mapping, TextIO

# Explicit trial database identity.  No environment fallback is consulted.
DATABASE_SCHEME = "mysql+pymysql"
DATABASE_USER = "kgwebp2"
DATABASE_HOST = "127.0.0.1"
DATABASE_PORT = 13329
DATABASE_NAME = "kgwebp2"
ALLOWED_ACCOUNT_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MYSQL_84_VERSION_RE = re.compile(r"^8\.4(?:\.\d+)?$")
MIN_SECRET_CHARS = 32
# Canonical URL only: fixed scheme/user/host/port/database, unreserved
# ASCII password characters (this round: random hex), no escapes or extras.
DATABASE_URL_RE = re.compile(
    r"mysql\+pymysql://kgwebp2:[A-Za-z0-9._~-]+@127\.0\.0\.1:13329/kgwebp2",
    re.ASCII,
)

IDENTITY_QUERIES = {
    "server_uuid": "SELECT @@server_uuid",
    "database": "SELECT DATABASE()",
    "version": "SELECT VERSION()",
    "current_user": "SELECT CURRENT_USER()",
    "login_user": "SELECT USER()",
}
TABLES_QUERY = (
    "SELECT table_name FROM information_schema.tables "
    "WHERE table_schema = DATABASE()"
)

# Final table set after backend/migrations_collaboration/mysql/0001-0015.
ALL_TABLES = frozenset(
    {
        "schools",
        "classes",
        "teachers",
        "teacher_tokens",
        "teacher_class_memberships",
        "teacher_game_configs",
        "operations",
        "admin_users",
        "admin_sessions",
        "admin_codes",
        "terms",
        "class_promotion_states",
        "class_promotion_history",
        "class_promotion_operations",
        "weekly_plan_weeks",
        "weekly_plan_confirmations",
        "weekly_plan_operations",
        "prompt_release_state",
        "prompt_release_drafts",
        "prompt_releases",
        "feedback_submissions",
        "library_activities",
        "library_activity_versions",
        "library_activity_sections",
        "start_over_receipts",
    }
)
# 0005 inserts one prompt_release_state row; every other table is empty on a
# freshly migrated synthetic database.
EMPTY_TABLES = tuple(sorted(ALL_TABLES - {"prompt_release_state"}))

SEED_NAMESPACE = uuid.UUID("5c0a8f5e-6f3a-5d6b-8f7e-4a2b1c9d0e3f")


def _seed_id(kind: str, key: str) -> uuid.UUID:
    return uuid.uuid5(SEED_NAMESPACE, f"web-p2/{kind}/{key}")


@dataclass(frozen=True)
class SchoolSpec:
    key: str
    id: uuid.UUID
    name: str


@dataclass(frozen=True)
class ClassSpec:
    key: str
    id: uuid.UUID
    school_key: str
    grade: str
    class_number: int
    display_name: str


@dataclass(frozen=True)
class TeacherSpec:
    key: str
    teacher_id: uuid.UUID
    school_key: str
    display_name: str
    prebound_class_key: str | None

    @property
    def school_id(self) -> uuid.UUID:
        return SCHOOL_BY_KEY[self.school_key].id


@dataclass(frozen=True)
class TermSpec:
    key: str
    id: uuid.UUID
    school_key: str
    name: str
    start_date: date
    end_date: date


SCHOOL_SPECS = (
    SchoolSpec("jia", _seed_id("school", "jia"), "甲园"),
    SchoolSpec("yi", _seed_id("school", "yi"), "乙园"),
)
SCHOOL_BY_KEY = {spec.key: spec for spec in SCHOOL_SPECS}

CLASS_SPECS = (
    ClassSpec(
        "jia-mid-1",
        _seed_id("class", "jia-mid-1"),
        "jia",
        "middle",
        1,
        "中一班",
    ),
    ClassSpec(
        "jia-mid-2",
        _seed_id("class", "jia-mid-2"),
        "jia",
        "middle",
        2,
        "中二班",
    ),
    ClassSpec(
        "yi-mid-1",
        _seed_id("class", "yi-mid-1"),
        "yi",
        "middle",
        1,
        "中一班",
    ),
)
CLASS_BY_KEY = {spec.key: spec for spec in CLASS_SPECS}

# a/b are initially unbound in 甲园 and can both select 甲园中一班; c is
# prebound to the same-garden other class; d is prebound in 乙园.
TEACHER_SPECS = (
    TeacherSpec("a", _seed_id("teacher", "a"), "jia", "林老师", None),
    TeacherSpec("b", _seed_id("teacher", "b"), "jia", "陈老师", None),
    TeacherSpec("c", _seed_id("teacher", "c"), "jia", "周老师", "jia-mid-2"),
    TeacherSpec("d", _seed_id("teacher", "d"), "yi", "李老师", "yi-mid-1"),
)
IDENTITIES = {spec.key: spec for spec in TEACHER_SPECS}

TERM_DEFINITIONS = (
    ("first", "2026-2027第一学期", date(2026, 8, 31), date(2027, 1, 29)),
    ("second", "2026-2027第二学期", date(2027, 2, 22), date(2027, 6, 25)),
)
TERM_SPECS = tuple(
    TermSpec(
        key=f"{school.key}-{term_key}",
        id=_seed_id("term", f"{school.key}-{term_key}"),
        school_key=school.key,
        name=name,
        start_date=start_date,
        end_date=end_date,
    )
    for school in SCHOOL_SPECS
    for term_key, name, start_date, end_date in TERM_DEFINITIONS
)

ADMIN_ID = _seed_id("admin", "fixture")
ADMIN_USERNAME = "web-trial-fixture"
# Not a password hash: administrator login is disabled and seed creates no
# password or redeem code.
ADMIN_PASSWORD_HASH = "!fixture-disabled-no-password"

# Unambiguous high-entropy code: 24 Crockford base32 characters = 120 bits.
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 24
PURPOSES = ("join", "recovery")
MIN_TTL_MINUTES = 15
MAX_TTL_MINUTES = 60
DEFAULT_TTL_MINUTES = 30


class FixtureError(Exception):
    """Safe, already-redacted fixture diagnostic."""


@dataclass(frozen=True)
class TrialConfig:
    database_url: str = field(repr=False)
    token_pepper: str = field(repr=False)
    preview_secret: str = field(repr=False)
    server_uuid: str


@dataclass(frozen=True)
class IssueReport:
    identity: str
    purpose: str
    expires_at: datetime
    output_path: str


def _require_env(environ: Mapping[str, str], name: str) -> str:
    raw = environ.get(name)
    if not isinstance(raw, str) or raw.strip() == "":
        raise FixtureError(f"missing required environment variable: {name}")
    return raw


def _validate_database_url(url: object) -> None:
    if (
        not isinstance(url, str)
        or not url
        or url != url.strip()
        or DATABASE_URL_RE.fullmatch(url) is None
    ):
        raise FixtureError("KGM_COLLAB_DATABASE_URL is invalid")


def require_dotenv_disabled(environ: Mapping[str, str]) -> None:
    if environ.get("APP_DISABLE_DOTENV") != "1":
        raise FixtureError("APP_DISABLE_DOTENV=1 is required")


def load_config(environ: Mapping[str, str] | None = None) -> TrialConfig:
    source = os.environ if environ is None else environ
    database_url = _require_env(source, "KGM_COLLAB_DATABASE_URL")
    token_pepper = _require_env(source, "KGM_COLLAB_TOKEN_PEPPER")
    preview_secret = _require_env(source, "KGM_COLLAB_PREVIEW_SECRET")
    raw_uuid = _require_env(source, "WEB_TRIAL_DB_UUID").strip()

    _validate_database_url(database_url)
    if len(token_pepper) < MIN_SECRET_CHARS:
        raise FixtureError("KGM_COLLAB_TOKEN_PEPPER is invalid")
    if len(preview_secret) < MIN_SECRET_CHARS:
        raise FixtureError("KGM_COLLAB_PREVIEW_SECRET is invalid")
    try:
        normalized_uuid = str(uuid.UUID(raw_uuid))
    except (ValueError, AttributeError, TypeError):
        raise FixtureError("WEB_TRIAL_DB_UUID is invalid") from None
    return TrialConfig(
        database_url=database_url,
        token_pepper=token_pepper,
        preview_secret=preview_secret,
        server_uuid=normalized_uuid,
    )


def _normalize_uuid(value: object) -> str:
    if not isinstance(value, str):
        raise FixtureError("database server UUID mismatch")
    try:
        return str(uuid.UUID(value.strip()))
    except (ValueError, AttributeError, TypeError):
        raise FixtureError("database server UUID mismatch") from None


def _verify_account(value: object) -> None:
    if not isinstance(value, str):
        raise FixtureError("database account mismatch")
    text = value.strip()
    if "@" not in text:
        raise FixtureError("database account mismatch")
    account, host = text.rsplit("@", 1)
    account = account.strip().strip("'\"`")
    host = host.strip().strip("'\"`")
    if account != DATABASE_USER or host not in ALLOWED_ACCOUNT_HOSTS:
        raise FixtureError("database account mismatch")


def verify_identity_values(
    *,
    server_uuid: object,
    database: object,
    version: object,
    current_user: object,
    login_user: object,
    expected_uuid: str,
) -> None:
    if _normalize_uuid(server_uuid) != _normalize_uuid(expected_uuid):
        raise FixtureError("database server UUID mismatch")
    if database != DATABASE_NAME:
        raise FixtureError("database name mismatch")
    if not isinstance(version, str):
        raise FixtureError("MySQL 8.4 is required")
    base_version = version.strip().split("-", 1)[0].split("+", 1)[0]
    if MYSQL_84_VERSION_RE.fullmatch(base_version) is None:
        raise FixtureError("MySQL 8.4 is required")
    _verify_account(current_user)
    _verify_account(login_user)


def verify_database_with_query(
    query: Callable[[str], object], expected_uuid: str
) -> None:
    values = {key: query(sql) for key, sql in IDENTITY_QUERIES.items()}
    verify_identity_values(expected_uuid=expected_uuid, **values)


def verify_database_identity(connection, expected_uuid: str) -> None:
    def query(sql: str) -> object:
        return connection.exec_driver_sql(sql).scalar_one()

    verify_database_with_query(query, expected_uuid)


def ensure_schema_tables(table_names) -> None:
    present = {str(name) for name in table_names}
    if not ALL_TABLES.issubset(present):
        raise FixtureError("database migrations are incomplete")


def check_schema(connection) -> None:
    rows = connection.exec_driver_sql(TABLES_QUERY).scalars().all()
    ensure_schema_tables(rows)


def ensure_empty_counts(counts: Mapping[str, object]) -> None:
    for table in EMPTY_TABLES:
        value = counts.get(table)
        if isinstance(value, bool) or not isinstance(value, int) or value != 0:
            raise FixtureError(
                "database is not empty; seed requires a fresh migrated "
                "synthetic database"
            )


def generate_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def parse_ttl_minutes(value: object) -> int:
    if isinstance(value, bool):
        raise FixtureError("ttl minutes must be an integer between 15 and 60")
    if isinstance(value, int):
        minutes = value
    elif isinstance(value, str):
        text = value.strip()
        if not text or not text.lstrip("+").isdigit():
            raise FixtureError(
                "ttl minutes must be an integer between 15 and 60"
            )
        minutes = int(text)
    else:
        raise FixtureError("ttl minutes must be an integer between 15 and 60")
    if not (MIN_TTL_MINUTES <= minutes <= MAX_TTL_MINUTES):
        raise FixtureError("ttl minutes must be an integer between 15 and 60")
    return minutes


def validate_purpose(value: object) -> str:
    if value not in PURPOSES:
        raise FixtureError("purpose must be join or recovery")
    return str(value)


def resolve_identity(key: object) -> TeacherSpec:
    if not isinstance(key, str) or key not in IDENTITIES:
        raise FixtureError("unknown synthetic identity; expected a, b, c or d")
    return IDENTITIES[key]


def compute_code_hash(settings, code: str) -> str:
    from app.collaboration.admin_service import digest_code

    return digest_code(settings, code)


def is_private_directory_mode(mode: int, uid: int, euid: int) -> bool:
    return (
        stat.S_ISDIR(mode)
        and uid == euid
        and (stat.S_IMODE(mode) & 0o077) == 0
    )


def _iter_path_components(absolute: str):
    drive, tail = os.path.splitdrive(absolute)
    if os.altsep:
        tail = tail.replace(os.altsep, os.sep)
    if tail.startswith(os.sep):
        current = drive + os.sep
        tail = tail[len(os.sep) :]
    else:
        current = drive
    for part in (piece for piece in tail.split(os.sep) if piece):
        current = os.path.join(current, part) if current else part
        yield current


def validate_output_path(path: object) -> str:
    """Validate a new file path without following or creating symlinks."""
    if not isinstance(path, str) or not path or "\x00" in path:
        raise FixtureError("output path is invalid")
    absolute = os.path.abspath(path)
    components = list(_iter_path_components(absolute))
    if len(components) < 2:
        raise FixtureError(
            "output path must name a new file inside an existing private directory"
        )
    parent_stat = None
    for component in components[:-1]:
        try:
            current_stat = os.lstat(component)
        except OSError:
            raise FixtureError("output directory does not exist") from None
        if stat.S_ISLNK(current_stat.st_mode):
            raise FixtureError("output path must not contain symbolic links")
        parent_stat = current_stat
    if parent_stat is None or not stat.S_ISDIR(parent_stat.st_mode):
        raise FixtureError("output directory does not exist")
    if os.name == "posix":
        if parent_stat.st_uid != os.geteuid():
            raise FixtureError(
                "output directory must be owned by the current user"
            )
        if stat.S_IMODE(parent_stat.st_mode) & 0o077:
            raise FixtureError("output directory must be private")
    try:
        final_stat = os.lstat(components[-1])
    except FileNotFoundError:
        pass
    except OSError:
        raise FixtureError("output path is invalid") from None
    else:
        if stat.S_ISLNK(final_stat.st_mode):
            raise FixtureError("output path must not be a symbolic link")
        raise FixtureError("output file already exists")
    return absolute


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write")
        view = view[written:]


def write_code_file(path: object, code: str) -> None:
    absolute = validate_output_path(path)
    parent = os.path.dirname(absolute)
    name = os.path.basename(absolute)
    payload = json.dumps(
        {"code": code}, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    if os.name == "posix":
        directory_flags = (
            os.O_RDONLY
            | getattr(os, "O_DIRECTORY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        try:
            dir_fd = os.open(parent, directory_flags)
        except OSError:
            raise FixtureError(
                "output directory could not be opened safely"
            ) from None
        try:
            file_flags = (
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_NOFOLLOW", 0)
            )
            try:
                fd = os.open(name, file_flags, 0o600, dir_fd=dir_fd)
            except FileExistsError:
                raise FixtureError("output file already exists") from None
            except OSError:
                raise FixtureError(
                    "output file could not be created safely"
                ) from None
            try:
                os.fchmod(fd, 0o600)
                _write_all(fd, payload)
                os.fsync(fd)
            except OSError:
                try:
                    os.close(fd)
                except OSError:
                    pass
                try:
                    os.unlink(name, dir_fd=dir_fd)
                except OSError:
                    pass
                raise FixtureError(
                    "output file could not be written safely"
                ) from None
            else:
                os.close(fd)
        finally:
            os.close(dir_fd)
    else:
        file_flags = (
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        )
        try:
            fd = os.open(absolute, file_flags, 0o600)
        except FileExistsError:
            raise FixtureError("output file already exists") from None
        except OSError:
            raise FixtureError("output file could not be created safely") from None
        try:
            _write_all(fd, payload)
            os.fsync(fd)
        except OSError:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                os.unlink(absolute)
            except OSError:
                pass
            raise FixtureError("output file could not be written safely") from None
        else:
            os.close(fd)


def _remove_regular_output_file(path: str) -> None:
    try:
        current_stat = os.lstat(path)
    except OSError:
        return
    if stat.S_ISREG(current_stat.st_mode):
        try:
            os.unlink(path)
        except OSError:
            pass


def _build_settings(config: TrialConfig):
    from app.collaboration.config import CollaborationSettings

    settings = CollaborationSettings(
        database_url=config.database_url,
        token_pepper=config.token_pepper,
        preview_secret=config.preview_secret,
    )
    try:
        settings.validate()
    except Exception:
        raise FixtureError("collaboration settings are invalid") from None
    return settings


def _load_models():
    from app.collaboration.admin_models import AdminCode, AdminUser
    from app.collaboration.class_promotion_models import (
        ClassPromotionState,
        CollaborationTerm,
    )
    from app.collaboration.models import (
        Classroom,
        School,
        Teacher,
        TeacherClassMembership,
    )

    return SimpleNamespace(
        AdminCode=AdminCode,
        AdminUser=AdminUser,
        ClassPromotionState=ClassPromotionState,
        CollaborationTerm=CollaborationTerm,
        Classroom=Classroom,
        School=School,
        Teacher=Teacher,
        TeacherClassMembership=TeacherClassMembership,
    )


def _make_engine(settings):
    from app.collaboration.db import create_collaboration_engine

    return create_collaboration_engine(settings)


def _ensure_session_empty(session) -> None:
    from sqlalchemy import text

    counts: dict[str, int] = {}
    for table in EMPTY_TABLES:
        counts[table] = int(
            session.execute(
                text(f"SELECT COUNT(*) FROM `{table}`")
            ).scalar_one()
        )
    ensure_empty_counts(counts)


def _insert_seed_rows(session, models, *, now: datetime) -> None:
    session.add(
        models.AdminUser(
            id=ADMIN_ID,
            username=ADMIN_USERNAME,
            password_hash=ADMIN_PASSWORD_HASH,
            active=False,
            failed_attempts=0,
            locked_until=None,
        )
    )
    session.add_all(
        [models.School(id=spec.id, name=spec.name) for spec in SCHOOL_SPECS]
    )
    session.flush()
    session.add_all(
        [
            models.Classroom(
                id=spec.id,
                school_id=SCHOOL_BY_KEY[spec.school_key].id,
                display_name=spec.display_name,
                display_name_override=None,
            )
            for spec in CLASS_SPECS
        ]
    )
    session.add_all(
        [
            models.Teacher(
                id=spec.teacher_id,
                school_id=spec.school_id,
                display_name=spec.display_name,
                active=True,
            )
            for spec in TEACHER_SPECS
        ]
    )
    session.flush()
    session.add_all(
        [
            models.ClassPromotionState(
                class_id=spec.id,
                school_id=SCHOOL_BY_KEY[spec.school_key].id,
                class_number=spec.class_number,
                base_grade=spec.grade,
                version=1,
            )
            for spec in CLASS_SPECS
        ]
    )
    session.add_all(
        [
            models.CollaborationTerm(
                id=spec.id,
                school_id=SCHOOL_BY_KEY[spec.school_key].id,
                name=spec.name,
                start_date=spec.start_date,
                end_date=spec.end_date,
            )
            for spec in TERM_SPECS
        ]
    )
    session.flush()
    session.add_all(
        [
            models.TeacherClassMembership(
                teacher_id=spec.teacher_id,
                school_id=spec.school_id,
                class_id=CLASS_BY_KEY[spec.prebound_class_key].id,
                membership_generation=uuid.uuid4(),
                selected_at=now,
                updated_at=now,
            )
            for spec in TEACHER_SPECS
            if spec.prebound_class_key is not None
        ]
    )
    session.flush()


def run_seed(config: TrialConfig) -> None:
    settings = _build_settings(config)
    models = _load_models()
    from sqlalchemy.orm import sessionmaker

    engine = _make_engine(settings)
    try:
        session_factory = sessionmaker(
            bind=engine, autoflush=False, expire_on_commit=False
        )
        with session_factory() as session:
            with session.begin():
                # Identity, schema, empty check and inserts all run on the
                # connection owned by this one write transaction.
                connection = session.connection()
                verify_database_identity(connection, config.server_uuid)
                check_schema(connection)
                _ensure_session_empty(session)
                _insert_seed_rows(
                    session, models, now=datetime.now(timezone.utc)
                )
    finally:
        try:
            engine.dispose()
        except Exception:
            pass


def _verify_seed_identity(session, models, spec: TeacherSpec) -> None:
    admin = session.get(models.AdminUser, ADMIN_ID)
    teacher = session.get(models.Teacher, spec.teacher_id)
    school = session.get(models.School, spec.school_id)
    if (
        admin is None
        or admin.username != ADMIN_USERNAME
        or teacher is None
        or school is None
    ):
        raise FixtureError(
            "synthetic seed data is missing or changed; run seed first"
        )
    if (
        teacher.school_id != spec.school_id
        or teacher.display_name != spec.display_name
        or not teacher.active
        or teacher.deleted_at is not None
        or school.name != SCHOOL_BY_KEY[spec.school_key].name
        or school.deleted_at is not None
    ):
        raise FixtureError(
            "synthetic seed data is missing or changed; run seed first"
        )


def run_issue(
    config: TrialConfig,
    spec: TeacherSpec,
    purpose: str,
    ttl_minutes: int,
    output_path: str,
) -> IssueReport:
    validate_purpose(purpose)
    if (
        isinstance(ttl_minutes, bool)
        or not isinstance(ttl_minutes, int)
        or not (MIN_TTL_MINUTES <= ttl_minutes <= MAX_TTL_MINUTES)
    ):
        raise FixtureError("ttl minutes must be an integer between 15 and 60")
    if IDENTITIES.get(spec.key) != spec:
        raise FixtureError("unknown synthetic identity; expected a, b, c or d")
    validate_output_path(output_path)
    settings = _build_settings(config)
    models = _load_models()
    from sqlalchemy.orm import sessionmaker

    engine = _make_engine(settings)
    code = generate_code()
    code_hash = compute_code_hash(settings, code)
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=ttl_minutes)
    written = False
    try:
        session_factory = sessionmaker(
            bind=engine, autoflush=False, expire_on_commit=False
        )
        try:
            with session_factory() as session:
                with session.begin():
                    # Preflight and code insertion share this transaction's
                    # single connection before the file is written.
                    connection = session.connection()
                    verify_database_identity(connection, config.server_uuid)
                    check_schema(connection)
                    _verify_seed_identity(session, models, spec)
                    session.add(
                        models.AdminCode(
                            id=uuid.uuid4(),
                            code_hash=code_hash,
                            purpose=purpose,
                            teacher_id=spec.teacher_id,
                            school_id=spec.school_id,
                            created_by_admin_id=ADMIN_ID,
                            created_at=now,
                            expires_at=expires_at,
                            used_at=None,
                        )
                    )
                    session.flush()
                    write_code_file(output_path, code)
                    written = True
        except Exception:
            if written:
                _remove_regular_output_file(os.path.abspath(output_path))
            raise
    finally:
        try:
            engine.dispose()
        except Exception:
            pass
    return IssueReport(
        identity=spec.key,
        purpose=purpose,
        expires_at=expires_at,
        output_path=os.path.abspath(output_path),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fixture.py",
        description=(
            "Seed or issue one-time codes for the isolated synthetic trial "
            "database. Secrets and codes are never printed."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser(
        "seed",
        help="insert the fixed synthetic baseline into a fresh migrated database",
    )
    issue_parser = subparsers.add_parser(
        "issue",
        help="issue a one-time join/recovery code for a fixed synthetic identity",
    )
    issue_parser.add_argument(
        "identity",
        metavar="a|b|c|d",
        help="fixed synthetic teacher identity",
    )
    issue_parser.add_argument(
        "purpose_arg",
        nargs="?",
        metavar="join|recovery",
        help="code purpose (alternative to --purpose)",
    )
    issue_parser.add_argument(
        "--purpose",
        dest="purpose_option",
        metavar="join|recovery",
        help="code purpose",
    )
    issue_parser.add_argument(
        "--ttl-minutes",
        "--ttl",
        dest="ttl_minutes",
        default=str(DEFAULT_TTL_MINUTES),
        metavar="15..60",
        help="code lifetime in minutes (default 30)",
    )
    issue_parser.add_argument(
        "--output",
        required=True,
        metavar="FILE",
        help="new JSON file inside an existing private directory",
    )
    return parser


def _resolve_purpose(args: argparse.Namespace) -> str:
    if (
        args.purpose_arg is not None
        and args.purpose_option is not None
        and args.purpose_arg != args.purpose_option
    ):
        raise FixtureError("purpose was given twice with different values")
    value = (
        args.purpose_option
        if args.purpose_option is not None
        else args.purpose_arg
    )
    if value is None:
        raise FixtureError("purpose must be join or recovery")
    return validate_purpose(value)


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    env_source = os.environ if environ is None else environ
    try:
        # The real CLI refuses to continue unless dotenv loading is disabled
        # before any collaboration settings or connection are loaded.
        require_dotenv_disabled(env_source)
        if args.command == "seed":
            config = load_config(env_source)
            run_seed(config)
            print(
                "seed complete: synthetic fixture data inserted",
                file=out,
            )
            return 0
        if args.command == "issue":
            spec = resolve_identity(args.identity)
            purpose = _resolve_purpose(args)
            ttl_minutes = parse_ttl_minutes(args.ttl_minutes)
            validate_output_path(args.output)
            config = load_config(env_source)
            report = run_issue(
                config, spec, purpose, ttl_minutes, args.output
            )
            print(
                f"issued {report.identity} {report.purpose} code; "
                f"expires_at={report.expires_at.isoformat()}; "
                f"output={report.output_path}",
                file=out,
            )
            return 0
        raise FixtureError("unknown command")
    except FixtureError as exc:
        print(f"fixture error: {exc}", file=err)
        return 1
    except Exception as exc:
        print(f"fixture error: {type(exc).__name__}", file=err)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
