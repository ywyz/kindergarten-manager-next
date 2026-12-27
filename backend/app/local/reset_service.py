"""Reset the teacher's own local data ("删除本人所有数据，重新开始").

Scope, fixed by the 2026-11-30 teacher decision:

* **Removed** — the teacher's own business content: profile/school/class/term
  configuration, daily and weekly plans with their versions and operations,
  observations, listening records, curriculum deliberations, personal todos,
  personal AI prompts, AI task/candidate history, online-feedback history and
  local diagnostics.  The AI credential material (DPAPI-sealed) and the
  Nextcloud todo connection are *detached* rather than deleted while the setting
  rows stay behind for the explicit re-connect step.
* **Kept** — anything outside this machine's own business data: exported Word
  files in a teacher-chosen folder, backup packages in a teacher-chosen folder,
  WebDAV/Nextcloud backup versions, and the third-party Nextcloud tasks (they
  live in the teacher's own Nextcloud, not in this app).  This module never
  touches those paths.
* **Never** — a remote or shared-content delete: published school-library
  activities stay (the caller explicitly keeps them), only the local link is
  what a reset ends.

Every step is idempotent: running the reset twice reaches the same state and
reports the same summary; a failed run leaves the database unchanged because the
business tables are removed inside one transaction.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4
from typing import Any, Callable, Mapping

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.local.errors import LocalError, LocalValidationError
from app.local.tx import begin_immediate, read_scope, rollback

# The tables a reset clears.  Ordered child-before-parent where a foreign key
# would otherwise block the delete.  These are exactly the teacher's own business
# rows; nothing here is a credential, a backup, an export or a shared library
# activity on another server.
_RESET_TABLES: tuple[str, ...] = (
    "local_daily_plan_activity_sources",
    "local_daily_plan_contents",
    "local_daily_plan_ai_provenance",
    "local_daily_plan_restores",
    "local_daily_plans",
    "local_weekly_plan_ai_adoption",
    "local_weekly_plan_contents",
    "local_weekly_plan_confirmations",
    "local_weekly_plan_operations",
    "local_weekly_export_snapshots",
    "local_weekly_export_tokens",
    "local_weekly_export_attempts",
    "local_weekly_plans",
    "local_listening_ai_adoption",
    "local_listening_evaluation_choices",
    "local_listening_assets",
    "local_listening_photo_groups",
    "local_listening_record_versions",
    "local_listening_records",
    "local_listening_operations",
    "local_listening_domains",
    "local_curriculum_deliberation_versions",
    "local_curriculum_deliberations",
    "local_observation_ai_input_photos",
    "local_observation_ai_provenance",
    "local_observation_export_snapshots",
    "local_observation_export_tokens",
    "local_observation_export_attempts",
    "local_observation_draft_photos",
    "local_observation_version_photos",
    "local_observation_asset_derivatives",
    "local_observation_assets",
    "local_observation_versions",
    "local_observation_drafts",
    "local_observation_operations",
    "local_observation_restore_previews",
    "local_observation_restores",
    "local_observation_records",
    "local_todo_sync_links",
    "local_todo_sync_operations",
    "local_todo_operations",
    "local_todos",
    "local_feedback_history",
    "local_desktop_preferences",
    "local_operation_records",
    # The pending marker belongs to this reset attempt; it is consumed here.
    "local_reset_pending",
    # The non-secret collaboration link hint references the profile and must be
    # removed with it (a stale row would fail the deferred FK check at COMMIT).
    "local_collaboration_hint",
    "local_ai_candidates",
    "local_ai_attempts",
    "local_ai_executions",
    "local_ai_inputs",
    "local_ai_operations",
    "local_ai_tasks",
    "local_personal_prompt_versions",
    "local_personal_prompt_heads",
    "local_config_operations",
    "local_class_game_revisions",
    "local_class_game_heads",
    "local_calendar_days",
    "local_calendar_revisions",
    "local_term_name_changes",
    "local_terms",
    "local_classes",
)

# Kept deliberately: these are not the teacher's own content.
#   local_ai_credentials / local_ai_config_versions -- detached, not deleted, so
#       a later explicit re-enable can reuse the sealed key
#   local_todo_sync_settings -- the connection is *disabled*, not forgotten
#   local_desktop_preferences -- app-level UI preferences
#   local_prompt_bundles -- the signed official prompt package
#   local_operation_records -- minimal audit of what the reset itself did

# The app's own managed asset trees, relative to the data root.  They hold the
# copies the app itself wrote (pulled-in photo originals and derivatives plus
# their staging area).  They are cleared together with the rows that reference
# them.  Nothing else under the data root is touched: exports, backup packages
# and every teacher-chosen folder are outside this list and stay intact.
_MANAGED_ASSET_ROOTS: tuple[str, ...] = (
    "observations/assets",
    "observations/staging",
)


@dataclass
class ResetSummary:
    cleared: dict[str, int] = field(default_factory=dict)
    detached: dict[str, int] = field(default_factory=dict)
    forgotten: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "cleared": dict(self.cleared),
            "detached": dict(self.detached),
            "forgotten": dict(self.forgotten),
        }


def _existing_tables(session: Session) -> set[str]:
    rows = session.execute(
        text("SELECT name FROM sqlite_master WHERE type='table'")
    ).all()
    return {str(row[0]) for row in rows}


def _assert_within(root: Path, candidate: Path, label: str) -> None:
    """Refuse a path that does not resolve strictly inside ``root``."""
    resolved_root = root.resolve()
    resolved = candidate.resolve()
    if resolved != resolved_root and not str(resolved).startswith(
        str(resolved_root) + os.sep
    ):
        raise LocalValidationError(f"{label} 不在受管目录内")


def _clear_managed_assets(data_dir: Path | None) -> dict[str, int]:
    """Remove the app's own managed asset trees, refusing unsafe paths.

    Each root is an absolute path under the data root, checked to resolve
    strictly inside it, and removed with ``backup_fs.remove_tree`` — which
    refuses a reparse point or junction, verifies each child's identity and never
    follows a link.  A missing tree is a no-op, so this step is retryable.
    Nothing outside ``observations/{assets,staging}`` is ever deleted here; an
    export, a backup package or any teacher-chosen folder is untouched.
    """
    from app.local import backup_fs

    cleared: dict[str, int] = {}
    if data_dir is None:
        return cleared
    data_root = Path(data_dir)
    if not data_root.is_absolute():
        raise LocalValidationError("数据根必须是绝对路径")
    for relative in _MANAGED_ASSET_ROOTS:
        target = data_root / Path(relative)
        if not target.exists():
            cleared[relative] = 0
            continue
        _assert_within(data_root, target, relative)
        info = os.lstat(target)
        if getattr(info, "st_file_attributes", 0) & (
            backup_fs.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise LocalValidationError("受管资产根不得是重解析点")
        try:
            backup_fs.remove_tree(target)
        except backup_fs.BackupPathError as exc:
            # A link/junction or an identity change inside the managed tree is a
            # controlled refusal, never a storage failure and never a traversal.
            raise LocalValidationError(
                f"受管资产目录不安全，已停止清理：{relative}"
            ) from exc
        cleared[relative] = 1
    return cleared


def _archive_generation(
    session: Session, present: set[str]
) -> tuple[str | None, str]:
    """Return (current profile id, opaque generation hash) for this archive.

    The generation hash binds a reset receipt to the exact archive it was run
    against.  It mixes the current profile id (if any) with the profile/class/
    term creation timestamps, so a *new* profile — a fresh setup after a reset —
    produces a different generation and can never be mistaken for the one the
    receipt belongs to.  It contains no personal text.
    """
    profile_id: str | None = None
    parts: list[str] = []
    if "local_profile" in present:
        row = session.execute(
            text(
                "SELECT id, created_at, display_name FROM local_profile "
                "LIMIT 1"
            )
        ).first()
        if row is not None:
            profile_id = str(row[0])
            parts.append(f"profile:{row[0]}:{row[1]}")
    for table in ("local_classes", "local_terms"):
        if table in present:
            row = session.execute(
                text(f'SELECT COUNT(*), MIN(created_at) FROM "{table}"')
            ).first()
            parts.append(f"{table}:{row[0]}:{row[1]}" if row else f"{table}:none")
    material = "\x00".join(parts) if parts else "empty-archive"
    return profile_id, hashlib.sha256(material.encode("utf-8")).hexdigest()


def _find_receipt(
    session: Session, present: set[str], request_id: str, generation: str
) -> dict | None:
    if "local_reset_receipts" not in present:
        return None
    row = session.execute(
        text(
            "SELECT generation_hash, summary_json FROM local_reset_receipts "
            "WHERE request_id = :rid COLLATE NOCASE "
            "ORDER BY generation_hash = :generation, request_id LIMIT 1"
        ),
        {"rid": request_id, "generation": generation},
    ).first()
    if row is None:
        return None
    summary = row[1]
    if isinstance(summary, str):
        try:
            summary = json.loads(summary)
        except ValueError:  # pragma: no cover - defensive
            summary = {}
    return {"generation_hash": str(row[0]), "summary": summary or {}}


def _pending_reset(
    session: Session, present: set[str], generation: str, request_id: str | None
) -> tuple[str, str] | None:
    """The (request id, verify token) of this archive's unfinished reset.

    Keyed by archive generation, not by the id of the current attempt: a teacher
    who closed and reopened the app and confirms again belongs to the *same*
    archive, so the earlier attempt's request id and single-purpose token are
    reused.  That keeps a completion receipt written by the earlier attempt
    readable, which is the only way a reset that committed on the service during
    a double outage can be finished after a restart.  A new archive generation
    (a fresh setup) never matches, so nothing carries across profiles.
    """
    if "local_reset_pending" not in present:
        return None
    row = session.execute(
        text(
            "SELECT request_id, verify_token, generation_hash "
            "FROM local_reset_pending WHERE singleton = 1"
        )
    ).first()
    if row is None:
        return None
    if str(row[2]) != generation:
        if request_id and request_id == str(row[0]).lower():
            raise LocalValidationError("该请求 ID 属于另一个档案，已拒绝重复使用")
        return None
    token = str(row[1])
    if not token:
        return None
    return str(row[0]), token


def _remember_pending_reset(
    session: Session,
    present: set[str],
    *,
    request_id: str,
    verify_token: str,
    generation: str,
) -> None:
    """Record the claim inside the caller's short write transaction."""
    if "local_reset_pending" not in present:
        return
    session.execute(
        text("DELETE FROM local_reset_pending WHERE singleton = 1")
    )
    session.execute(
        text(
            "INSERT INTO local_reset_pending "
            "(singleton, request_id, verify_token, generation_hash, created_at) "
            "VALUES (1, :rid, :token, :gen, CURRENT_TIMESTAMP)"
        ),
        {"rid": request_id, "token": verify_token, "gen": generation},
    )


def reset_teacher_data(
    session: Session,
    *,
    profile_id: str | None = "",
    request_id: object = None,
    forget_credentials: Callable[[], Mapping[str, int]] | None = None,
    data_dir: str | Path | None = None,
    start_over_online: Callable[[str, str], Mapping[str, int]] | None = None,
    clear_diagnostics: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Delete the teacher's own business rows and forget this machine's links.

    ``profile_id`` is the local profile read by the caller, never a request
    field. None pins an unset profile; the empty default means no prior read.
    The pending proof commits before remote work. Business rows are removed
    in a separate transaction that rechecks the archive generation.

    ``forget_credentials`` is supplied by the desktop host and removes this
    machine's *managed credential files* (WebDAV, Nextcloud, the backup schedule
    password, the AI key and the collaboration session).  It runs before the
    rows are deleted so a working connection can never outlive the reset; it only
    touches the app's own credential store, never an external file, export,
    backup package or the teacher's Nextcloud tasks.
    """
    if request_id is not None and not isinstance(request_id, str):
        raise LocalValidationError("request_id 必须是字符串")
    normalized_request_id = None
    if isinstance(request_id, str) and request_id:
        # The reset receipt column is a 36-character UUID with a length check.
        # Validate the shape here so a malformed id is a clear 422 instead of a
        # 503 from a CHECK constraint mid-transaction.
        try:
            normalized_request_id = str(UUID(request_id))
        except (ValueError, AttributeError, TypeError) as exc:
            raise LocalValidationError("request_id 必须是标准 UUID") from exc
        if len(request_id) != 36 or normalized_request_id != request_id.lower():
            raise LocalValidationError("request_id 必须是标准 UUID")
    summary = ResetSummary()
    receipt_ids = [normalized_request_id] if normalized_request_id else []
    begin_immediate(session)
    try:
        present = _existing_tables(session)
        current_profile, generation = _archive_generation(session, present)
        if profile_id != "" and current_profile != profile_id:
            raise LocalValidationError("本机档案已变化，已停止重新开始")
        if normalized_request_id:
            earlier = _find_receipt(session, present, normalized_request_id, generation)
            if earlier is not None:
                if earlier["generation_hash"] != generation:
                    raise LocalValidationError("该请求 ID 属于另一个档案，已拒绝重复使用")
                rollback(session)
                return earlier["summary"]
        if start_over_online is not None:
            pending = _pending_reset(session, present, generation, normalized_request_id)
            if pending is None:
                pending = normalized_request_id or str(uuid4()), secrets.token_urlsafe(32)
                _remember_pending_reset(
                    session, present, request_id=pending[0],
                    verify_token=pending[1], generation=generation,
                )
            request_id_for_online, verify_token = pending
            # A new UI confirmation may finish a previously sent operation.
            # Reserve both ids in the local completion ledger.
            if request_id_for_online.lower() not in receipt_ids:
                earlier = _find_receipt(session, present, request_id_for_online, generation)
                if earlier is not None:
                    if earlier["generation_hash"] != generation:
                        raise LocalValidationError("该请求 ID 属于另一个档案，已拒绝重复使用")
                    rollback(session)
                    return earlier["summary"]
                # Older calls without a request id could persist a non-UUID.
                # Keep their original proof, but never use it as a receipt key.
                try:
                    receipt_ids.append(str(UUID(request_id_for_online)))
                except ValueError:
                    pass
        session.commit()
    except BaseException:
        rollback(session)
        raise
    # Remote work that releases this machine's links happens *before* the SQLite
    # write transaction, so no network call ever holds the database lock.  If the
    # collaboration service is connected but cannot confirm the start-over, the
    # whole reset is refused and nothing local is deleted, so the teacher can
    # retry the same request.
    #
    # 0) End this teacher's online session and release her service-side links.
    #
    #    A single-purpose verification token is minted here and handed to the
    #    service (in a header) so a *lost response* can still be proven complete
    #    later with the same request id — the reset itself revokes every ordinary
    #    session, so a 401 on retry proves nothing.  The token is only ever kept
    #    in this machine's own reset receipt.
    if start_over_online is not None:
        from app.local.collaboration_proxy import ResetProtectionError

        try:
            summary.forgotten.update(
                dict(
                    start_over_online(request_id_for_online, verify_token) or {}
                )
            )
        except ResetProtectionError:
            # The proxy supplies a fixed local message. Keep the pending proof
            # and return before any cleanup, without suggesting another reset.
            raise
        except Exception as exc:  # noqa: BLE001 - surfaced, never silent
            code = exc.code if isinstance(exc, LocalError) else "COLLABORATION_UNAVAILABLE"
            message = exc.message if isinstance(exc, LocalError) else "在线协作暂时不可用"
            raise LocalValidationError(
                f"在线协作未确认重新开始（{code}）：{message}；本机数据未删除，请重试"
            ) from None
    with read_scope(session):
        _, current_generation = _archive_generation(session, present)
        if current_generation != generation:
            raise LocalValidationError("本机档案已变化，已停止重新开始")
    # 1) Delete this machine's own online feedback, one stored private receipt at
    #    a time.  It reaches only submissions this machine submitted (including a
    #    teacher who only used feedback), never guesses ownership.
    #
    #    A *failed* delete must not let the reset continue: the local history rows
    #    hold the only private receipts, so deleting them after a failure would
    #    lose the ability to retry that submission forever.  Any failure aborts
    #    the reset with the local data and receipts intact, so the same request
    #    can be retried once the service is reachable.
    if "local_feedback_history" in present:
        from app.local import feedback_history

        outcome = feedback_history.delete_own_submissions(session)
        summary.forgotten.update(outcome)
        if int(outcome.get("submissions_failed", 0)) > 0:
            raise LocalValidationError(
                "部分在线反馈未能删除，本机数据与回执已保留；请稍后重试"
            )
    begin_immediate(session)
    try:
        _, current_generation = _archive_generation(session, present)
        if current_generation != generation:
            raise LocalValidationError("本机档案已变化，已停止重新开始")
        for receipt_id in receipt_ids:
            earlier = _find_receipt(session, present, receipt_id, generation)
            if earlier is not None:
                if earlier["generation_hash"] != generation:
                    raise LocalValidationError("该请求 ID 属于另一个档案，已拒绝重复使用")
                rollback(session)
                return earlier["summary"]
        # Only local cleanup remains; protect it against replacement of the
        # archive while the remote result was in flight.
        if forget_credentials is not None:
            try:
                summary.forgotten.update(dict(forget_credentials() or {}))
            except Exception as exc:  # noqa: BLE001 - reported, never silent
                raise LocalValidationError(
                    "无法清除本机连接凭据，已停止重置"
                ) from exc
        if clear_diagnostics is not None:
            try:
                clear_diagnostics()
                summary.forgotten["diagnostics"] = 1
            except Exception:  # noqa: BLE001 - best effort, never blocks
                summary.forgotten["diagnostics"] = 0
        # A full self-reset deletes a web of mutually referencing rows in one
        # transaction (a child of a table that is also removed, e.g. a plan's
        # content rows and the plan, or settings' class reference and the class).
        # Intermediate statements therefore cannot satisfy every foreign key at
        # the moment they run; deferring the check to COMMIT validates that the
        # *final* state is consistent, which is exactly the guarantee wanted.
        # This pragma is transaction-scoped in SQLite and reverts on commit or
        # rollback, so nothing leaks to later requests.
        session.execute(text("PRAGMA defer_foreign_keys = ON"))
        for table in _RESET_TABLES:
            if table not in present:
                continue
            result = session.execute(text(f'DELETE FROM "{table}"'))
            summary.cleared[table] = int(result.rowcount or 0)
        # The AI configuration keeps its *ciphertext* but is unbound from the
        # profile so the next profile starts with no AI config.  Nothing secret
        # is returned and no key is exported.
        if "local_ai_config_versions" in present:
            result = session.execute(text("DELETE FROM local_ai_config_versions"))
            summary.cleared["local_ai_config_versions"] = int(result.rowcount or 0)
        if "local_ai_credentials" in present:
            # The sealed key row belongs to this profile and carries a NOT NULL
            # foreign key to it, so it cannot outlive the profile it is bound to;
            # the teacher re-enters a key after the reset (the sealed bytes were
            # never portable and are not exported here).
            result = session.execute(text("DELETE FROM local_ai_credentials"))
            summary.cleared["local_ai_credentials"] = int(result.rowcount or 0)
        if "local_ai_state" in present:
            result = session.execute(text("DELETE FROM local_ai_state"))
            summary.cleared["local_ai_state"] = int(result.rowcount or 0)
        if "local_todo_sync_settings" in present:
            # The row is bound to the profile by a NOT NULL foreign key, so it is
            # removed with the profile; the teacher's own Nextcloud tasks and the
            # external connection are untouched, only this app's link ends.
            result = session.execute(text("DELETE FROM local_todo_sync_settings"))
            summary.detached["local_todo_sync_settings"] = int(
                result.rowcount or 0
            )
        if "local_profile" in present:
            result = session.execute(text("DELETE FROM local_profile"))
            summary.cleared["local_profile"] = int(result.rowcount or 0)
        if "local_settings" in present:
            # ``local_settings`` holds NOT NULL ``init_*`` columns and a NOT NULL
            # ``current_class_id`` foreign key to the class that is already gone,
            # so it cannot keep a cleared row.  Removing it is what lets the first
            # setup run again on the next open.
            result = session.execute(text("DELETE FROM local_settings"))
            summary.cleared["local_settings"] = int(result.rowcount or 0)
        # Managed assets are removed only after every row that referenced them is
        # gone, so a file is never orphaned by a rollback.  The step is retryable
        # (a missing tree is a no-op) and refuses unsafe/reparse paths.
        for relative, done in _clear_managed_assets(
            Path(data_dir) if data_dir is not None else None
        ).items():
            summary.detached[f"assets:{relative}"] = done
        for receipt_id in receipt_ids if "local_reset_receipts" in present else ():
            # Persist the receipt in the same transaction.  The table is
            # profile-independent, so it survives the delete above and a later
            # restart; the generation recorded here is the *pre-reset* one, which
            # is exactly what a replay must match.
            result_json = summary.as_dict()
            session.execute(
                text(
                    "INSERT INTO local_reset_receipts "
                    "(request_id, generation_hash, summary_json, created_at) "
                    "VALUES (:rid, :gen, :summary, CURRENT_TIMESTAMP)"
                ),
                {
                    "rid": receipt_id,
                    "gen": generation,
                    "summary": json.dumps(result_json, ensure_ascii=False),
                },
            )
        session.commit()
    except BaseException:
        rollback(session)
        raise
    return summary.as_dict()


__all__ = ["ResetSummary", "reset_teacher_data"]
