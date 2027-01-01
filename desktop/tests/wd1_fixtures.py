"""Shared synthetic helpers for WD1 G2 batch 01 baseline tests.

All helpers create fresh data under the caller-provided temporary root,
never touch production paths and never open an external network connection.
The deterministic package wrapper fixes the snapshot clock and snapshot id
while still executing the real SnapshotService and SQLite copy/validation.
"""

from __future__ import annotations

import hashlib
import threading
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from app.local import profile_service
from app.local.normalize import normalize_initialization
from app.local.runtime import LocalRuntime
from app.local.tx import begin_immediate, rollback
from sqlalchemy import select

APP_VERSION = "WD1-G2-01-fixed"
SOURCE_IDENTITY = {"fixture": "wd1-g2-batch01"}


class FixedDatetime(datetime):
    """datetime subclass returning one fixed aware UTC instant."""

    fixed: datetime = datetime(2026, 12, 31, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return cls.fixed.replace(tzinfo=None)
        return cls.fixed.astimezone(tz)


def fixed_datetime(when: datetime | str):
    moment = when
    if isinstance(moment, str):
        moment = datetime.fromisoformat(moment)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment.astimezone(timezone.utc)

    class _Fixed(FixedDatetime):
        fixed = moment

    return _Fixed


def initialize_runtime(root: Path, *, request_id: str, display_name: str) -> LocalRuntime:
    data = root / "data"
    credential = root / "cred"
    runtime = LocalRuntime(data, credential_root=credential)
    runtime.prepare()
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
    finally:
        session.close()
    return runtime


def set_auto_save_preference(runtime: LocalRuntime, minutes: int) -> None:
    from app.local import desktop_preferences_api as prefs

    session = runtime.session()
    try:
        begin_immediate(session)
        try:
            context = profile_service.load_context(session, date(2026, 9, 8))
            assert context.profile is not None
            prefs.write_preferences(
                session,
                context.profile.id,
                prefs.DesktopPreferencesOut(autoSaveMinutes=minutes),
            )
            session.commit()
        except BaseException:
            rollback(session)
            raise
    finally:
        session.close()


def auto_save_preference(runtime: LocalRuntime) -> int:
    from app.local import desktop_preferences_api as prefs

    session = runtime.session()
    try:
        profile = session.execute(
            select(profile_service.LocalProfile.id)
        ).scalar_one()
        return prefs.read_preferences(session, profile).autoSaveMinutes
    finally:
        session.close()


def create_fixed_snapshot(
    runtime: LocalRuntime,
    output: Path,
    *,
    when: datetime | str,
    snapshot_hex: str,
):
    from app.local import backup_snapshot

    output.parent.mkdir(parents=True, exist_ok=True)
    with (
        patch.object(backup_snapshot, "datetime", fixed_datetime(when)),
        patch.object(
            backup_snapshot.uuid,
            "uuid4",
            return_value=UUID(hex=snapshot_hex),
        ),
    ):
        service = backup_snapshot.SnapshotService(
            runtime,
            app_version=APP_VERSION,
            source_identity=dict(SOURCE_IDENTITY),
        )
        result = service.create(
            output,
            password=None,
            cancel=threading.Event(),
        )
    assert result.verified is True
    assert output.is_file()
    assert hashlib.sha256(output.read_bytes()).hexdigest() == result.sha256
    return result


class DeterministicWebdavBackup:
    """Minimal real-shaped backup engine for R2 scheduling order tests."""

    def __init__(
        self,
        *,
        snapshot_id: str = "c" * 32,
        created_at: str = "2026-12-31T12:00:00+00:00",
        payload: bytes = b"WD1-R2-FIXED-PACKAGE",
    ) -> None:
        self.snapshot_id = snapshot_id
        self.created_at = created_at
        self.payload = payload
        self.calls = 0
        self.runtime = None

    def create(self, target, *, password, cancel, progress, ai_portable=None):
        self.calls += 1
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.payload)
        if progress is not None:
            progress(
                {"stage": "verify", "done": 1, "total": 1, "message": "校验完成"}
            )
        return SimpleNamespace(
            path=path,
            snapshot_id=self.snapshot_id,
            size=len(self.payload),
            sha256=hashlib.sha256(self.payload).hexdigest(),
            verified=True,
            manifest={
                "snapshot_id": self.snapshot_id,
                "created_at": self.created_at,
            },
        )


@contextmanager
def preserve_attr(obj, name, value):
    had = hasattr(obj, name)
    old = getattr(obj, name, None)
    setattr(obj, name, value)
    try:
        yield
    finally:
        if had:
            setattr(obj, name, old)
        else:
            try:
                delattr(obj, name)
            except AttributeError:
                pass
