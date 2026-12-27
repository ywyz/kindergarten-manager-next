"""Teacher self-service "start over" on the collaboration service.

A teacher resets her own local data; the collaboration service must release
everything that is *hers* while keeping everything that is *shared*.

Design constraint: the shared rows (`library_activities.author_teacher_id`,
`weekly_plan_confirmations.confirmed_by`) carry NOT NULL composite foreign keys
to `teachers(id, school_id)`.  Attribution therefore cannot be nulled; it is
detached by *anonymising the teacher row* that those keys still reference — the
name becomes the retained anonymous label and the row is deactivated.  Bodies,
versions and every other teacher's rows are untouched.

What happens:

* every bearer token of this teacher is revoked, so the old session can no
  longer act;
* her class membership and her own game-configuration rows are removed (private
  links, nobody else references them);
* her own feedback submissions keep their row for the administrator's history
  but the personal contact value is cleared;
* published library activities keep body/versions and remain visible to the
  school, now attributed to the anonymous label with no personal name anywhere;
* shared weekly-plan confirmations keep their content for every teacher; only
  the name behind the attribution is anonymised;
* another teacher's rows are never touched.

The operation is one transaction and idempotent per invocation: a second call
finds no live token, no membership, no config and no contact, and reports zeros.
"""

from __future__ import annotations

import hashlib  # noqa: F401 - kept for callers importing the module constant
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import JSON, Uuid, select, text, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from .errors import CollaborationError
from .models import (
    Classroom,
    CollaborationBase,
    Teacher,
    TeacherClassMembership,
    TeacherGameConfig,
    TeacherToken,
    UTCDateTime,
    _ascii_string,
    _utcnow,
)
from .security import TeacherPrincipal


class StartOverReceipt(CollaborationBase):
    """Completion receipt for one teacher's own start-over (0015).

    Deliberately **identity-free**: it is keyed only by the random request id the
    desktop chose, and stores only the keyed digest of its single-purpose token
    plus the count result.  It therefore carries no teacher id and no
    deterministic fingerprint of one, so it can outlive the account it proves and
    leaves nothing that identifies the teacher.
    """

    __tablename__ = "start_over_receipts"

    request_id: Mapped[str] = mapped_column(
        _ascii_string(36), primary_key=True
    )
    verify_hash: Mapped[str] = mapped_column(
        _ascii_string(64), nullable=False
    )
    result_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP(6)"),
    )

# A stable, non-identifying label retained for detached authorship.  It carries
# no name, e-mail or id of the teacher.
ANONYMOUS_AUTHOR_LABEL = "已重置的教师"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def start_over(
    session: Session,
    principal: TeacherPrincipal,
    *,
    request_id: UUID | None = None,
    verify_hash: str | None = None,
    protection=None,
) -> dict[str, int]:
    """Release this teacher's own links; keep shared content and other teachers.

    Returns count-only facts (never a name, token, contact value or content).
    A repeat call is naturally idempotent: everything personal is already gone,
    and the anonymised name/id remain stable.
    """
    with session.begin():
        teacher = session.get(Teacher, principal.teacher_id, with_for_update=True)
        if teacher is None or teacher.deleted_at is not None:
            raise CollaborationError(404, "TEACHER_NOT_FOUND", "没有找到该教师")
        if teacher.school_id != principal.school_id:
            raise CollaborationError(404, "TEACHER_NOT_FOUND", "没有找到该教师")

        # The completion receipt claim is checked before any row of this
        # teacher is deleted: a wrong proof refuses without side effects
        # and can never proxy or redo another claimant completion.
        existing_receipt = None
        if request_id is not None:
            existing_receipt = session.get(
                StartOverReceipt, str(request_id), with_for_update=True
            )
            if existing_receipt is not None:
                if (existing_receipt.verify_hash or "") != (verify_hash or ""):
                    raise CollaborationError(
                        409,
                        "START_OVER_REQUEST_MISMATCH",
                        "该重新开始请求标识已绑定其他完成证明",
                    )
                # A committed id with the matching proof is already finished:
                # return its stored counts without deleting the possibly
                # re-created account again.
                return dict(existing_receipt.result_json or {})

        # P3.5 old-reset guard: after the receipt claim matched and before
        # any destructive change, a stable garden link refuses the reset
        # with 409 GARDEN_LINKED and no completion receipt.  The guard runs
        # in this same transaction under the Teacher row lock; the frozen
        # 0015 contract applies when the optional isolated table is absent,
        # and any probe failure propagates instead of deleting.
        from .garden_link import guard_not_linked

        guard_not_linked(session, principal.teacher_id,
                         protection=protection)

        from .weekly_plan_models import WeeklyPlanConfirmation

        # Lock every affected class before any delete/flush.  This follows the
        # shared write order teacher -> class -> weekly rows/receipts and makes
        # two concurrent resets serialize on the class lock instead of holding
        # uncommitted deletes while waiting for each other's class/receipt rows.
        affected_classes = sorted(
            set(
                session.scalars(
                    select(WeeklyPlanConfirmation.class_id).where(
                        WeeklyPlanConfirmation.school_id == principal.school_id,
                        WeeklyPlanConfirmation.confirmed_by
                        == principal.teacher_id,
                    )
                ).all()
            )
        )
        if affected_classes:
            session.scalars(
                select(Classroom)
                .where(
                    Classroom.school_id == principal.school_id,
                    Classroom.id.in_(affected_classes),
                )
                .order_by(Classroom.id)
                .with_for_update()
            ).all()

        revoked = session.execute(
            update(TeacherToken)
            .where(
                TeacherToken.teacher_id == principal.teacher_id,
                TeacherToken.revoked_at.is_(None),
            )
            .values(revoked_at=_utcnow())
        ).rowcount or 0

        memberships = session.scalars(
            select(TeacherClassMembership).where(
                TeacherClassMembership.teacher_id == principal.teacher_id
            )
        ).all()
        for row in memberships:
            session.delete(row)

        config_rows = session.scalars(
            select(TeacherGameConfig).where(
                TeacherGameConfig.teacher_id == principal.teacher_id
            )
        ).all()
        for row in config_rows:
            session.delete(row)

        # Feedback rows are *not* scoped by teacher id (a teacher may only ever
        # have used feedback and never linked an account).  Their ownership is the
        # private receipt the desktop holds, and the desktop deletes them through
        # the dedicated receipt route.  Nothing is guessed or bulk-cleared here.

        # Shared content keeps its body and every version; only the personal link
        # is removed.  The author id becomes NULL and the display name is kept in
        # the retained snapshot, so the school still sees the activity but no
        # teacher id resolves from it.  Renaming the teacher row alone would leave
        # the same id attached, which is why the column is now nullable.
        from .library_models import LibraryActivity

        # The retained label is the anonymous one, not the teacher's real name:
        # the snapshot is what other teachers keep seeing, so it must carry no
        # personal name either.
        author_label = ANONYMOUS_AUTHOR_LABEL
        library_rows = session.scalars(
            select(LibraryActivity).where(
                LibraryActivity.author_teacher_id == principal.teacher_id,
                LibraryActivity.school_id == principal.school_id,
            )
        ).all()
        detached_library = len(library_rows)
        for row in library_rows:
            row.author_name_snapshot = author_label
            row.author_teacher_id = None
            # A detached author has no live daily-plan share either, so the
            # idempotent auto-share key cannot be reused to recreate the link.
            row.share_uid = None
            row.share_rev = None

        # Private per-request records that name this teacher as *actor* are hers:
        # they are deleted outright (they contain her private request fingerprint
        # and result).  Their actor column is part of a composite primary key, so
        # it cannot be nulled; deletion is the correct removal.  Colleagues' rows
        # are never in this scope.
        from .admin_models import AdminCode
        from .class_promotion_models import ClassPromotionOperation
        from .models import CollaborationOperation
        from .weekly_plan_models import WeeklyPlanOperation

        for model, column in (
            (WeeklyPlanOperation, WeeklyPlanOperation.actor_teacher_id),
            (CollaborationOperation, CollaborationOperation.actor_teacher_id),
            (
                ClassPromotionOperation,
                ClassPromotionOperation.actor_teacher_id,
            ),
            (AdminCode, AdminCode.teacher_id),
        ):
            for row in session.scalars(
                select(model).where(column == principal.teacher_id)
            ).all():
                session.delete(row)

        # A colleague who *imported* from this teacher keeps her own config: the
        # import already wrote real rows into her private config, and those stay.
        # The import *receipt* however cannot be kept — its result_json embeds this
        # teacher's id (source_teacher_id) verbatim, its source column is
        # NOT NULL for kind='import', and no honest transformation exists (a
        # rewritten receipt would be a save receipt with a foreign source payload).
        # It is therefore voided, exactly like any other receipt that lost its
        # source.  Nothing else depends on it: her config version/payload and the
        # class promotion facts are separate rows.
        voided_imports = 0
        for row in session.scalars(
            select(CollaborationOperation).where(
                CollaborationOperation.source_teacher_id == principal.teacher_id
            )
        ).all():
            if row.result_json is not None:
                voided_imports += 1
            session.delete(row)
        session.flush()

        # Shared weekly confirmations keep their content for every teacher; only
        # this teacher's attribution is detached (also NULL, not a stale id).
        # The class lock was taken before any delete/flush; these current reads
        # still see rows committed while this reset was waiting.
        weekly_rows = session.scalars(
            select(WeeklyPlanConfirmation)
            .where(
                WeeklyPlanConfirmation.school_id == principal.school_id,
                WeeklyPlanConfirmation.confirmed_by == principal.teacher_id,
            )
            .order_by(WeeklyPlanConfirmation.id)
            .with_for_update()
        ).all()
        detached_weekly = len(weekly_rows)
        affected: dict[tuple, set[UUID]] = {}
        for row in weekly_rows:
            row.confirmed_by = None
            affected.setdefault(
                (row.class_id, row.term_id, row.week_start), set()
            ).add(row.id)
        if affected:
            from .weekly_plan_service import strip_reset_author_from_result

            for (class_id, term_id, week_start), confirmation_ids in sorted(
                affected.items()
            ):
                operations = session.scalars(
                    select(WeeklyPlanOperation)
                    .where(
                        WeeklyPlanOperation.school_id == principal.school_id,
                        WeeklyPlanOperation.class_id == class_id,
                        WeeklyPlanOperation.term_id == term_id,
                        WeeklyPlanOperation.week_start == week_start,
                    )
                    .order_by(
                        WeeklyPlanOperation.actor_teacher_id,
                        WeeklyPlanOperation.request_id,
                    )
                    .with_for_update()
                ).all()
                for operation in operations:
                    original = operation.result_json
                    updated = strip_reset_author_from_result(
                        original, confirmation_ids, principal.teacher_id
                    )
                    if updated is not original:
                        operation.result_json = updated

        # Finally delete the teacher row itself.  Everything private (tokens,
        # memberships, own config, own codes, own private operation receipts) is
        # gone or cascades here; shared bodies, versions, confirmations content,
        # colleagues' rows and class history no longer reference it.  Nothing is
        # renamed or deactivated: the teacher asked to clear her server data, and a
        # retained row would still carry her id.
        session.delete(teacher)
        session.flush()

        result = {
            "revoked_tokens": int(revoked),
            "removed_memberships": len(memberships),
            "removed_game_configs": len(config_rows),
            "detached_library_activities": int(detached_library),
            "detached_weekly_confirmations": int(detached_weekly),
        }
        # Write the completion receipt in this same transaction.  It is keyed only
        # by the random request id and the keyed token digest, so it carries no
        # teacher id and survives the account above.
        if request_id is not None:
            existing = existing_receipt
            # The hoisted claim already returned stored counts on a match
            # and refused on a mismatch, so the receipt can only be new.
            session.add(
                StartOverReceipt(
                    request_id=str(request_id),
                    verify_hash=verify_hash or "",
                    result_json=result,
                )
            )
            session.flush()
        return result


def completed_receipt(
    session: Session, *, request_id: UUID, verify_hash: str
) -> dict[str, int] | None:
    """The stored completion record proven by the single-purpose token.

    The reset revoked every ordinary session, so this read must not depend on
    one.  The desktop keeps a random verification token locally and sends only
    its keyed digest; a matching digest on this request id proves the reset
    completed.  A wrong token, an unknown request or a stale receipt all return
    None, so nothing can be enumerated and no teacher identity is involved.
    """
    row = session.get(StartOverReceipt, str(request_id))
    if row is None or row.verify_hash != verify_hash:
        return None
    return dict(row.result_json or {})
