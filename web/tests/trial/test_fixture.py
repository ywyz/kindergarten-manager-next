"""Offline unit tests for the isolated trial fixture CLI.

These tests never open a database or network connection.  Optional backend
compatibility checks are skipped when the backend environment is absent.
"""

from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
import types
import unittest
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
TRIAL_DIR = ROOT / "web" / "trial"
if str(TRIAL_DIR) not in sys.path:
    sys.path.insert(0, str(TRIAL_DIR))

import fixture  # noqa: E402


SERVER_UUID = "3E11FA47-71CA-11E1-9E33-C80DD35B5AD8"


def valid_env(**overrides):
    env = {
        "KGM_COLLAB_DATABASE_URL": (
            "mysql+pymysql://kgwebp2:synthetic-pass@127.0.0.1:13329/kgwebp2"
        ),
        "KGM_COLLAB_TOKEN_PEPPER": "T" * 40,
        "KGM_COLLAB_PREVIEW_SECRET": "P" * 40,
        "WEB_TRIAL_DB_UUID": SERVER_UUID,
        "APP_DISABLE_DOTENV": "1",
    }
    env.update(overrides)
    return env


def identity_values(**overrides):
    values = {
        "server_uuid": SERVER_UUID.lower(),
        "database": "kgwebp2",
        "version": "8.4.6",
        "current_user": "kgwebp2@127.0.0.1",
        "login_user": "kgwebp2@localhost",
    }
    values.update(overrides)
    return values


class EnvConfigTests(unittest.TestCase):
    def test_valid_env_is_explicit_and_redacted(self):
        config = fixture.load_config(valid_env())
        self.assertEqual(config.server_uuid, str(uuid.UUID(SERVER_UUID)))
        rendered = repr(config)
        self.assertNotIn("synthetic-pass", rendered)
        self.assertNotIn("T" * 40, rendered)
        self.assertNotIn("P" * 40, rendered)
        self.assertEqual(config.database_url.count("13329"), 1)

    def test_database_url_only_accepts_strict_canonical_form(self):
        for password in ("abc123", "0123456789ABCDEF", "a-b_c.d~E9"):
            url = (
                f"mysql+pymysql://kgwebp2:{password}"
                "@127.0.0.1:13329/kgwebp2"
            )
            with self.subTest(valid=password):
                config = fixture.load_config(
                    valid_env(KGM_COLLAB_DATABASE_URL=url)
                )
                self.assertEqual(config.database_url, url)

        base = "mysql+pymysql://kgwebp2:abc123@127.0.0.1:13329/kgwebp2"
        invalid = (
            " " + base,
            base + " ",
            base + "\n",
            base + "\r\n",
            "\t" + base,
            base.replace("abc123", "ab\x00c"),
            base.replace("abc123", "ab\tc"),
            base.replace("abc123", "ab\nc"),
            "mysql+pymysql://kgwebp2:a@b@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:@@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:a%40b@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:a%2fb@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:a%252fb@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:abc%ZZ@127.0.0.1:13329/kgwebp2",
            base + "?",
            base + "?x=1",
            base + "#fragment",
            base + "/",
            "mysql+pymysql://kgwebp2:@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:ab c@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:ab/c@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:ab:c@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:ab+c@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:ab#c@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:密码@127.0.0.1:13329/kgwebp2",
            base + "\\x",
            "mysql+pymysql://KGwebp2:abc@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:abc@127.0.0.1:13329/KGwebp2",
            "mysql+pymysql://kgwebp2:abc@127.0.0.1:013329/kgwebp2",
            "mysql+pymysql://kgwebp2:abc@127.000.000.001:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:abc@LOCALHOST:13329/kgwebp2",
        )
        for url in invalid:
            with self.subTest(invalid=url):
                with self.assertRaises(fixture.FixtureError):
                    fixture.load_config(
                        valid_env(KGM_COLLAB_DATABASE_URL=url)
                    )

    def test_missing_or_invalid_environment_is_rejected(self):
        for name in (
            "KGM_COLLAB_DATABASE_URL",
            "KGM_COLLAB_TOKEN_PEPPER",
            "KGM_COLLAB_PREVIEW_SECRET",
            "WEB_TRIAL_DB_UUID",
        ):
            with self.subTest(missing=name):
                env = valid_env()
                del env[name]
                with self.assertRaises(fixture.FixtureError):
                    fixture.load_config(env)
        bad_urls = (
            "mysql://kgwebp2:pass@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://root:pass@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:@127.0.0.1:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:pass@localhost:13329/kgwebp2",
            "mysql+pymysql://kgwebp2:pass@127.0.0.1:3306/kgwebp2",
            "mysql+pymysql://kgwebp2:pass@127.0.0.1:13329/other",
            "mysql+pymysql://kgwebp2:pass@127.0.0.1:13329/kgwebp2?ssl=1",
        )
        for url in bad_urls:
            with self.subTest(url=url):
                with self.assertRaises(fixture.FixtureError):
                    fixture.load_config(
                        valid_env(KGM_COLLAB_DATABASE_URL=url)
                    )
        with self.assertRaises(fixture.FixtureError):
            fixture.load_config(valid_env(KGM_COLLAB_TOKEN_PEPPER="T" * 31))
        with self.assertRaises(fixture.FixtureError):
            fixture.load_config(
                valid_env(KGM_COLLAB_PREVIEW_SECRET="P" * 31)
            )
        with self.assertRaises(fixture.FixtureError):
            fixture.load_config(valid_env(WEB_TRIAL_DB_UUID="not-a-uuid"))


class IdentityGuardTests(unittest.TestCase):
    def test_matching_identity_and_queries_are_accepted(self):
        fixture.verify_database_with_query(
            lambda sql: identity_values()[
                next(
                    key
                    for key, query in fixture.IDENTITY_QUERIES.items()
                    if query == sql
                )
            ],
            SERVER_UUID,
        )
        fixture.verify_identity_values(
            expected_uuid=SERVER_UUID,
            server_uuid=SERVER_UUID,
            database="kgwebp2",
            version="8.4.5-commercial",
            current_user="'kgwebp2'@'localhost'",
            login_user="kgwebp2@::1",
        )

    def test_each_identity_mismatch_is_rejected(self):
        cases = (
            ("server_uuid", "00000000-0000-0000-0000-000000000000"),
            ("database", "other"),
            ("version", "8.0.36"),
            ("version", "8.40.0"),
            ("current_user", "kgwebp2@%"),
            ("current_user", "root@127.0.0.1"),
            ("login_user", "kgwebp2@10.0.0.2"),
            ("login_user", "not-an-account"),
        )
        for field, value in cases:
            with self.subTest(field=field, value=value):
                with self.assertRaises(fixture.FixtureError):
                    fixture.verify_identity_values(
                        expected_uuid=SERVER_UUID,
                        **identity_values(**{field: value}),
                    )


class SchemaAndSeedSpecTests(unittest.TestCase):
    def test_schema_and_empty_checks(self):
        fixture.ensure_schema_tables(fixture.ALL_TABLES)
        for missing in ("schools", "admin_codes", "weekly_plan_weeks"):
            with self.subTest(missing=missing):
                with self.assertRaises(fixture.FixtureError):
                    fixture.ensure_schema_tables(
                        set(fixture.ALL_TABLES) - {missing}
                    )
        self.assertNotIn("prompt_release_state", fixture.EMPTY_TABLES)
        self.assertIn("teachers", fixture.EMPTY_TABLES)
        self.assertIn("admin_codes", fixture.EMPTY_TABLES)
        counts = {table: 0 for table in fixture.EMPTY_TABLES}
        fixture.ensure_empty_counts(counts)
        for bad in (
            {**counts, "teachers": 1},
            {**counts, "admin_codes": 1},
            {key: value for key, value in counts.items() if key != "schools"},
        ):
            with self.assertRaises(fixture.FixtureError):
                fixture.ensure_empty_counts(bad)

    def test_synthetic_schools_classes_terms_and_identities(self):
        self.assertEqual(
            {(spec.key, spec.name) for spec in fixture.SCHOOL_SPECS},
            {("jia", "甲园"), ("yi", "乙园")},
        )
        jia_classes = {
            spec.display_name: spec
            for spec in fixture.CLASS_SPECS
            if spec.school_key == "jia"
        }
        self.assertEqual(set(jia_classes), {"中一班", "中二班"})
        self.assertEqual(jia_classes["中一班"].grade, "middle")
        self.assertEqual(jia_classes["中一班"].class_number, 1)
        self.assertEqual(jia_classes["中二班"].class_number, 2)
        yi_classes = [
            spec for spec in fixture.CLASS_SPECS if spec.school_key == "yi"
        ]
        self.assertEqual(len(yi_classes), 1)
        self.assertEqual(yi_classes[0].display_name, "中一班")
        self.assertEqual(yi_classes[0].grade, "middle")
        self.assertEqual(yi_classes[0].class_number, 1)

        expected_terms = {
            (date(2026, 8, 31), date(2027, 1, 29)),
            (date(2027, 2, 22), date(2027, 6, 25)),
        }
        for school in fixture.SCHOOL_SPECS:
            terms = [
                spec
                for spec in fixture.TERM_SPECS
                if spec.school_key == school.key
            ]
            self.assertEqual(len(terms), 2)
            self.assertEqual(
                {(spec.start_date, spec.end_date) for spec in terms},
                expected_terms,
            )
            ordered = sorted(terms, key=lambda spec: spec.start_date)
            self.assertLess(ordered[0].end_date, ordered[1].start_date)

        self.assertEqual(set(fixture.IDENTITIES), {"a", "b", "c", "d"})
        self.assertEqual(
            [spec.display_name for spec in fixture.TEACHER_SPECS],
            ["林老师", "陈老师", "周老师", "李老师"],
        )
        a, b, c, d = fixture.TEACHER_SPECS
        self.assertEqual((a.school_key, a.prebound_class_key), ("jia", None))
        self.assertEqual((b.school_key, b.prebound_class_key), ("jia", None))
        self.assertEqual(
            (c.school_key, c.prebound_class_key), ("jia", "jia-mid-2")
        )
        self.assertEqual(
            (d.school_key, d.prebound_class_key), ("yi", "yi-mid-1")
        )
        ids = (
            [spec.id for spec in fixture.SCHOOL_SPECS]
            + [spec.id for spec in fixture.CLASS_SPECS]
            + [spec.teacher_id for spec in fixture.TEACHER_SPECS]
            + [spec.id for spec in fixture.TERM_SPECS]
            + [fixture.ADMIN_ID]
        )
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(
            fixture.resolve_identity("a").teacher_id, a.teacher_id
        )
        for bad in ("e", str(a.teacher_id), "lin", "", None, 1):
            with self.subTest(bad=bad):
                with self.assertRaises(fixture.FixtureError):
                    fixture.resolve_identity(bad)
        self.assertEqual(fixture.ADMIN_USERNAME, "web-trial-fixture")
        self.assertFalse(
            fixture.ADMIN_PASSWORD_HASH.startswith("scrypt$")
        )


class CodeAndOutputTests(unittest.TestCase):
    def test_codes_are_high_entropy_manual_alphabet(self):
        codes = {fixture.generate_code() for _ in range(64)}
        self.assertEqual(len(codes), 64)
        allowed = set(fixture.CODE_ALPHABET)
        self.assertEqual(len(fixture.CODE_ALPHABET), 32)
        for code in codes:
            self.assertEqual(len(code), fixture.CODE_LENGTH)
            self.assertGreaterEqual(fixture.CODE_LENGTH, 20)
            self.assertTrue(set(code) <= allowed)
            self.assertFalse(set(code) & set("ILOU"))

    def test_ttl_and_purpose_validation(self):
        for value in (15, 30, 60, "15", "60", " 30 "):
            self.assertIn(fixture.parse_ttl_minutes(value), (15, 30, 60))
        for value in (14, 61, 0, -5, True, False, "14", "61", "abc", None):
            with self.subTest(value=value):
                with self.assertRaises(fixture.FixtureError):
                    fixture.parse_ttl_minutes(value)
        self.assertEqual(fixture.validate_purpose("join"), "join")
        self.assertEqual(fixture.validate_purpose("recovery"), "recovery")
        for bad in ("admin", "", None):
            with self.assertRaises(fixture.FixtureError):
                fixture.validate_purpose(bad)

    def test_private_directory_mode_helper(self):
        self.assertTrue(
            fixture.is_private_directory_mode(
                stat.S_IFDIR | 0o700, 1000, 1000
            )
        )
        self.assertFalse(
            fixture.is_private_directory_mode(
                stat.S_IFDIR | 0o750, 1000, 1000
            )
        )
        self.assertFalse(
            fixture.is_private_directory_mode(
                stat.S_IFDIR | 0o701, 1000, 1000
            )
        )
        self.assertFalse(
            fixture.is_private_directory_mode(
                stat.S_IFDIR | 0o700, 1000, 1001
            )
        )
        self.assertFalse(
            fixture.is_private_directory_mode(
                stat.S_IFREG | 0o600, 1000, 1000
            )
        )

    def test_written_json_is_exact_and_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            if os.name == "posix":
                os.chmod(directory, 0o700)
            path = os.path.join(directory, "code.json")
            code = fixture.generate_code()
            fixture.write_code_file(path, code)
            raw = Path(path).read_bytes()
            self.assertEqual(raw, ('{"code":"' + code + '"}').encode())
            self.assertEqual(json.loads(raw.decode("utf-8")), {"code": code})
            if os.name == "posix":
                self.assertEqual(
                    stat.S_IMODE(os.stat(path).st_mode), 0o600
                )
            with self.assertRaises(fixture.FixtureError):
                fixture.write_code_file(path, fixture.generate_code())
            self.assertEqual(Path(path).read_bytes(), raw)
            with self.assertRaises(fixture.FixtureError):
                fixture.validate_output_path(path)

    def test_missing_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = os.path.join(directory, "missing", "code.json")
            with self.assertRaises(fixture.FixtureError):
                fixture.write_code_file(missing, fixture.generate_code())

    @unittest.skipUnless(os.name == "posix", "POSIX permission and symlink checks")
    def test_insecure_directory_and_symlinks_are_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            os.chmod(root, 0o700)
            insecure = os.path.join(root, "insecure")
            os.mkdir(insecure)
            os.chmod(insecure, 0o755)
            with self.assertRaises(fixture.FixtureError):
                fixture.validate_output_path(
                    os.path.join(insecure, "code.json")
                )
            private = os.path.join(root, "private")
            os.mkdir(private)
            os.chmod(private, 0o700)
            target = os.path.join(private, "target.json")
            Path(target).write_text("{}", encoding="utf-8")
            link = os.path.join(private, "link.json")
            os.symlink(target, link)
            with self.assertRaises(fixture.FixtureError):
                fixture.validate_output_path(link)
            os.symlink(target, os.path.join(private, "dangling.json"))
            with self.assertRaises(fixture.FixtureError):
                fixture.validate_output_path(
                    os.path.join(private, "dangling.json")
                )
            real_dir = os.path.join(root, "real")
            os.mkdir(real_dir)
            os.chmod(real_dir, 0o700)
            dir_link = os.path.join(root, "dir-link")
            os.symlink(real_dir, dir_link)
            with self.assertRaises(fixture.FixtureError):
                fixture.validate_output_path(
                    os.path.join(dir_link, "code.json")
                )


class CliTests(unittest.TestCase):
    def invoke(self, argv, env):
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = fixture.main(
            argv, environ=env, stdout=stdout, stderr=stderr
        )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_seed_without_environment_fails_cleanly(self):
        missing_secret = valid_env()
        del missing_secret["KGM_COLLAB_TOKEN_PEPPER"]
        for env in (
            {},
            valid_env(KGM_COLLAB_DATABASE_URL="mysql://bad"),
            missing_secret,
        ):
            code, stdout, stderr = self.invoke(["seed"], env)
            self.assertEqual(code, 1)
            self.assertEqual(stdout, "")
            self.assertIn("fixture error:", stderr)
            self.assertNotIn("Traceback", stderr)
            self.assertNotIn("synthetic-pass", stderr)
            self.assertNotIn("T" * 40, stderr)

    def test_cli_requires_app_disable_dotenv_before_loading_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            if os.name == "posix":
                os.chmod(directory, 0o700)
            output = os.path.join(directory, "code.json")
            with (
                mock.patch.object(
                    fixture,
                    "load_config",
                    side_effect=AssertionError("load_config must not run"),
                ),
                mock.patch.object(
                    fixture,
                    "run_seed",
                    side_effect=AssertionError("run_seed must not run"),
                ),
                mock.patch.object(
                    fixture,
                    "run_issue",
                    side_effect=AssertionError("run_issue must not run"),
                ),
            ):
                for argv in (
                    ["seed"],
                    ["issue", "a", "--purpose", "join", "--output", output],
                ):
                    for flag in (None, "", "0", "true", " 1", "1 "):
                        env = valid_env()
                        if flag is None:
                            env.pop("APP_DISABLE_DOTENV", None)
                        else:
                            env["APP_DISABLE_DOTENV"] = flag
                        with self.subTest(argv=argv, flag=flag):
                            code, stdout, stderr = self.invoke(argv, env)
                            self.assertEqual(code, 1)
                            self.assertEqual(stdout, "")
                            self.assertIn(
                                "APP_DISABLE_DOTENV=1 is required", stderr
                            )
                            self.assertNotIn("synthetic-pass", stderr)
                            self.assertNotIn("T" * 40, stderr)
                            self.assertFalse(os.path.exists(output))

    def test_issue_rejects_unknown_identity_and_bad_arguments_before_db(self):
        with tempfile.TemporaryDirectory() as directory:
            if os.name == "posix":
                os.chmod(directory, 0o700)
            output = os.path.join(directory, "code.json")
            env = valid_env()
            cases = (
                (["issue", "z", "--purpose", "join", "--output", output],
                 "unknown synthetic identity"),
                (["issue", str(uuid.uuid4()), "join", "--output", output],
                 "unknown synthetic identity"),
                (["issue", "a", "--purpose", "admin", "--output", output],
                 "purpose must be join or recovery"),
                (["issue", "a", "--purpose", "join", "--ttl-minutes", "14",
                  "--output", output], "ttl minutes"),
                (["issue", "a", "--purpose", "join", "--ttl-minutes", "61",
                  "--output", output], "ttl minutes"),
                (["issue", "a", "--output", output], "purpose must be"),
                (["issue", "a", "join", "--purpose", "recovery", "--output",
                  output], "purpose was given twice"),
            )
            for argv, expected in cases:
                with self.subTest(argv=argv):
                    code, stdout, stderr = self.invoke(argv, env)
                    self.assertEqual(code, 1)
                    self.assertEqual(stdout, "")
                    self.assertIn(expected, stderr)
                    self.assertNotIn("synthetic-pass", stderr)
                    self.assertNotIn("T" * 40, stderr)
                    self.assertNotIn("Traceback", stderr)
                    self.assertFalse(os.path.exists(output))

    def test_issue_rejects_existing_output_before_db(self):
        with tempfile.TemporaryDirectory() as directory:
            if os.name == "posix":
                os.chmod(directory, 0o700)
            output = os.path.join(directory, "existing.json")
            Path(output).write_text('{"keep":true}', encoding="utf-8")
            code, stdout, stderr = self.invoke(
                ["issue", "a", "--purpose", "join", "--output", output],
                valid_env(),
            )
            self.assertEqual(code, 1)
            self.assertEqual(stdout, "")
            self.assertIn("output file already exists", stderr)
            self.assertEqual(
                Path(output).read_text(encoding="utf-8"), '{"keep":true}'
            )

    def test_successful_issue_output_never_contains_code(self):
        with tempfile.TemporaryDirectory() as directory:
            if os.name == "posix":
                os.chmod(directory, 0o700)
            output = os.path.join(directory, "new.json")
            report = fixture.IssueReport(
                identity="a",
                purpose="recovery",
                expires_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
                output_path=os.path.abspath(output),
            )
            for argv in (
                ["issue", "a", "--purpose", "recovery", "--output", output],
                ["issue", "a", "recovery", "--ttl", "45", "--output", output],
            ):
                with self.subTest(argv=argv):
                    with mock.patch.object(
                        fixture, "run_issue", return_value=report
                    ):
                        code, stdout, stderr = self.invoke(
                            argv, valid_env()
                        )
                    self.assertEqual(code, 0)
                    self.assertEqual(stderr, "")
                    self.assertIn("issued a recovery code", stdout)
                    self.assertNotIn("synthetic-pass", stdout)
                    self.assertNotIn("T" * 40, stdout)
                    self.assertNotIn('"code"', stdout)
                    self.assertNotIn("fixture error", stdout)


class _FakeResult:
    def __init__(self, *, scalar=None, rows=None):
        self._scalar = scalar
        self._rows = list(rows or [])

    def scalar_one(self):
        return self._scalar

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


class _FakeConnection:
    def __init__(self, *, tables, identity=None):
        self.tables = list(tables)
        self.identity = identity or {
            fixture.IDENTITY_QUERIES["server_uuid"]: SERVER_UUID,
            fixture.IDENTITY_QUERIES["database"]: "kgwebp2",
            fixture.IDENTITY_QUERIES["version"]: "8.4.6",
            fixture.IDENTITY_QUERIES["current_user"]: "kgwebp2@127.0.0.1",
            fixture.IDENTITY_QUERIES["login_user"]: "kgwebp2@localhost",
        }
        self.queries = []

    def exec_driver_sql(self, sql):
        self.queries.append(sql)
        if sql == fixture.TABLES_QUERY:
            return _FakeResult(rows=self.tables)
        if sql in self.identity:
            return _FakeResult(scalar=self.identity[sql])
        raise AssertionError(f"unexpected SQL in fake connection: {sql}")


class _FakeEngine:
    def __init__(self, connection):
        self.connection = connection
        self.connect_calls = 0
        self.disposed = False

    def connect(self):
        self.connect_calls += 1
        raise AssertionError("engine.connect must not be used for preflight")

    def dispose(self):
        self.disposed = True


class _FakeTransaction:
    def __init__(self, session):
        self.session = session

    def __enter__(self):
        self.session.events.append("begin")
        return self

    def __exit__(self, exc_type, exc, tb):
        self.session.events.append("rollback" if exc_type else "commit")
        return False


class _FakeSession:
    def __init__(self, engine):
        self.engine = engine
        self.connection_obj = engine.connection
        self.connection_calls = 0
        self.events = []
        self.statements = []
        self.added = []
        self.flushed = 0
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False

    def begin(self):
        return _FakeTransaction(self)

    def connection(self):
        self.connection_calls += 1
        self.events.append("connection")
        return self.connection_obj

    def execute(self, statement):
        self.statements.append(statement)
        self.events.append("execute")
        return _FakeResult(scalar=0)

    def add(self, obj):
        self.added.append(obj)
        self.events.append("add")

    def add_all(self, objects):
        self.added.extend(objects)

    def flush(self):
        self.flushed += 1
        self.events.append("flush")


def _install_fake_sqlalchemy(test_case, engine):
    sessions = []
    fake_sqlalchemy = types.ModuleType("sqlalchemy")
    fake_orm = types.ModuleType("sqlalchemy.orm")

    def fake_text(sql):
        return ("text", sql)

    def fake_sessionmaker(*, bind=None, **kwargs):
        if bind is not engine:
            raise AssertionError("sessionmaker must bind the fixture engine")

        def factory():
            session = _FakeSession(bind)
            sessions.append(session)
            return session

        return factory

    fake_sqlalchemy.text = fake_text
    fake_sqlalchemy.orm = fake_orm
    fake_orm.sessionmaker = fake_sessionmaker
    patcher = mock.patch.dict(
        sys.modules,
        {"sqlalchemy": fake_sqlalchemy, "sqlalchemy.orm": fake_orm},
    )
    patcher.start()
    test_case.addCleanup(patcher.stop)
    return sessions


class ConnectionBindingTests(unittest.TestCase):
    def setUp(self):
        self.config = fixture.load_config(valid_env())

    def test_seed_checks_and_inserts_share_one_transaction_connection(self):
        connection = _FakeConnection(tables=sorted(fixture.ALL_TABLES))
        engine = _FakeEngine(connection)
        sessions = _install_fake_sqlalchemy(self, engine)
        insert_calls = []

        def fake_insert(session, models, *, now):
            insert_calls.append(session)
            session.events.append("insert_seed")

        with (
            mock.patch.object(
                fixture, "_build_settings", return_value=object()
            ),
            mock.patch.object(fixture, "_load_models", return_value=object()),
            mock.patch.object(fixture, "_make_engine", return_value=engine),
            mock.patch.object(
                fixture, "_insert_seed_rows", side_effect=fake_insert
            ),
        ):
            fixture.run_seed(self.config)

        self.assertEqual(len(sessions), 1)
        session = sessions[0]
        self.assertEqual(session.connection_calls, 1)
        self.assertEqual(insert_calls, [session])
        self.assertEqual(engine.connect_calls, 0)
        self.assertTrue(engine.disposed)
        self.assertTrue(session.closed)
        self.assertEqual(len(session.statements), len(fixture.EMPTY_TABLES))
        for sql in (
            *fixture.IDENTITY_QUERIES.values(),
            fixture.TABLES_QUERY,
        ):
            self.assertIn(sql, connection.queries)
        self.assertEqual(
            session.events,
            ["begin", "connection"]
            + ["execute"] * len(fixture.EMPTY_TABLES)
            + ["insert_seed", "commit"],
        )

    def test_issue_checks_and_insert_share_connection_before_file_write(self):
        connection = _FakeConnection(tables=sorted(fixture.ALL_TABLES))
        engine = _FakeEngine(connection)
        sessions = _install_fake_sqlalchemy(self, engine)

        class FakeAdminCode:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                for key, value in kwargs.items():
                    setattr(self, key, value)

        models = SimpleNamespace(
            AdminCode=FakeAdminCode,
            AdminUser=object,
            Teacher=object,
            School=object,
        )
        verify_calls = []
        write_calls = []
        settings = object()

        def fake_verify(session, model_bundle, spec):
            verify_calls.append((session, model_bundle, spec))
            session.events.append("verify_seed")

        def fake_write(path, code):
            write_calls.append((path, code))
            sessions[0].events.append("write_file")

        with tempfile.TemporaryDirectory() as directory:
            if os.name == "posix":
                os.chmod(directory, 0o700)
            output = os.path.join(directory, "code.json")
            with (
                mock.patch.object(
                    fixture, "_build_settings", return_value=settings
                ),
                mock.patch.object(
                    fixture, "_load_models", return_value=models
                ),
                mock.patch.object(
                    fixture, "_make_engine", return_value=engine
                ),
                mock.patch.object(
                    fixture, "generate_code", return_value="FIXEDCODE"
                ),
                mock.patch.object(
                    fixture, "compute_code_hash", return_value="H" * 64
                ) as digest_mock,
                mock.patch.object(
                    fixture, "_verify_seed_identity", side_effect=fake_verify
                ),
                mock.patch.object(
                    fixture, "write_code_file", side_effect=fake_write
                ),
            ):
                report = fixture.run_issue(
                    self.config,
                    fixture.IDENTITIES["a"],
                    "recovery",
                    30,
                    output,
                )

        self.assertEqual(len(sessions), 1)
        session = sessions[0]
        self.assertEqual(session.connection_calls, 1)
        self.assertEqual(verify_calls, [
            (session, models, fixture.IDENTITIES["a"])
        ])
        self.assertEqual(engine.connect_calls, 0)
        self.assertTrue(engine.disposed)
        self.assertTrue(session.closed)
        for sql in (
            *fixture.IDENTITY_QUERIES.values(),
            fixture.TABLES_QUERY,
        ):
            self.assertIn(sql, connection.queries)
        self.assertEqual(write_calls, [(output, "FIXEDCODE")])
        self.assertEqual(
            session.events,
            [
                "begin",
                "connection",
                "verify_seed",
                "add",
                "flush",
                "write_file",
                "commit",
            ],
        )
        self.assertEqual(len(session.added), 1)
        row = session.added[0]
        self.assertIsInstance(row, FakeAdminCode)
        self.assertEqual(row.code_hash, "H" * 64)
        self.assertEqual(row.purpose, "recovery")
        self.assertEqual(row.teacher_id, fixture.IDENTITIES["a"].teacher_id)
        self.assertEqual(
            row.school_id, fixture.IDENTITIES["a"].school_id
        )
        self.assertEqual(row.created_by_admin_id, fixture.ADMIN_ID)
        self.assertIsNone(row.used_at)
        self.assertEqual(
            row.expires_at - row.created_at, timedelta(minutes=30)
        )
        digest_mock.assert_called_once_with(settings, "FIXEDCODE")
        self.assertEqual(report.identity, "a")
        self.assertEqual(report.purpose, "recovery")
        self.assertEqual(report.output_path, os.path.abspath(output))

    def test_issue_identity_failure_rolls_back_before_file_write(self):
        bad_identity = {
            fixture.IDENTITY_QUERIES["server_uuid"]: SERVER_UUID,
            fixture.IDENTITY_QUERIES["database"]: "kgwebp2",
            fixture.IDENTITY_QUERIES["version"]: "8.0.36",
            fixture.IDENTITY_QUERIES["current_user"]: "kgwebp2@127.0.0.1",
            fixture.IDENTITY_QUERIES["login_user"]: "kgwebp2@localhost",
        }
        connection = _FakeConnection(
            tables=sorted(fixture.ALL_TABLES), identity=bad_identity
        )
        engine = _FakeEngine(connection)
        sessions = _install_fake_sqlalchemy(self, engine)
        write_calls = []

        class FakeAdminCode:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        models = SimpleNamespace(
            AdminCode=FakeAdminCode,
            AdminUser=object,
            Teacher=object,
            School=object,
        )
        with tempfile.TemporaryDirectory() as directory:
            if os.name == "posix":
                os.chmod(directory, 0o700)
            output = os.path.join(directory, "code.json")
            with (
                mock.patch.object(
                    fixture, "_build_settings", return_value=object()
                ),
                mock.patch.object(
                    fixture, "_load_models", return_value=models
                ),
                mock.patch.object(
                    fixture, "_make_engine", return_value=engine
                ),
                mock.patch.object(
                    fixture, "generate_code", return_value="FIXEDCODE"
                ),
                mock.patch.object(
                    fixture, "compute_code_hash", return_value="H" * 64
                ),
                mock.patch.object(
                    fixture,
                    "_verify_seed_identity",
                    side_effect=AssertionError("must not verify seed"),
                ),
                mock.patch.object(
                    fixture,
                    "write_code_file",
                    side_effect=lambda path, code: write_calls.append(
                        (path, code)
                    ),
                ),
            ):
                with self.assertRaises(fixture.FixtureError):
                    fixture.run_issue(
                        self.config,
                        fixture.IDENTITIES["a"],
                        "join",
                        30,
                        output,
                    )

        self.assertEqual(write_calls, [])
        self.assertEqual(len(sessions), 1)
        session = sessions[0]
        self.assertEqual(session.added, [])
        self.assertIn("rollback", session.events)
        self.assertNotIn("commit", session.events)
        self.assertEqual(engine.connect_calls, 0)
        self.assertTrue(engine.disposed)
        self.assertTrue(session.closed)
        self.assertFalse(os.path.exists(output))


class BackendCompatibilityTests(unittest.TestCase):
    def test_optional_digest_matches_existing_admin_service(self):
        backend = str(ROOT / "backend")
        if backend not in sys.path:
            sys.path.insert(0, backend)
        try:
            from app.collaboration import admin_service
            from app.collaboration.config import CollaborationSettings
        except Exception as exc:  # pragma: no cover - env dependent
            self.skipTest(f"backend dependencies unavailable: {type(exc).__name__}")
        env = valid_env()
        settings = CollaborationSettings(
            database_url=env["KGM_COLLAB_DATABASE_URL"],
            token_pepper=env["KGM_COLLAB_TOKEN_PEPPER"],
            preview_secret=env["KGM_COLLAB_PREVIEW_SECRET"],
        )
        settings.validate()
        first = fixture.compute_code_hash(settings, "SYNTHETICCODE")
        second = fixture.compute_code_hash(settings, "SYNTHETICCODE")
        self.assertEqual(first, second)
        self.assertEqual(first, admin_service.digest_code(
            settings, "SYNTHETICCODE"
        ))
        self.assertEqual(len(first), 64)
        self.assertNotIn("SYNTHETICCODE", first)


if __name__ == "__main__":
    unittest.main()
