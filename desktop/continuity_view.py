"""WD4 read-only workbench status projection.

This module is pure: it never touches the network, disk, database, host
locks, credentials or mutable process state.  The host gathers one coherent
same-generation snapshot (ledger facts, check result, active operation ids,
unsaved flag) and this projection strips every raw identifier, path, account,
URL, error payload and untrusted string before a view is returned.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Mapping, Sequence

MAIN_TEXT = {
    "maintenance_blocked": "升级或恢复尚未核验，已暂停写入",
    "config_pending": "目标配置保存尚未确认，已暂停写入",
    "ledger_corrupt": "本机覆盖记录损坏，已暂停写入与自动发布",
    "ledger_unavailable": "本机覆盖记录不可读，已暂停写入与自动发布",
    "unconfigured": "尚未配置 WebDAV",
    "no_trusted_base": "请选择接续来源",
    "upload_unknown": "上次上传结果待核对",
    "diverged": "两边都有修改，请先保留两份",
    "external_clue": "可能有新版本，请核对",
    "remote_successor": "另一台电脑有新版本",
    "local_unuploaded": "本机有修改未上传",
    "relation_unknown": "版本关系待核对",
    "checking": "正在检查远端备份",
    "offline": "当前离线，可继续在本机工作",
    "uploading": "正在上传已保存的版本",
    "covered": "本机已保存内容已备份到此目标",
    "first_backup_required": "请先完成首次手动备份",
    "unavailable": "暂时无法读取备份状态",
}

PARALLEL_TEXT = {
    "unsaved_input": "还有输入未保存",
    "unuploaded": "本机仍有修改未上传",
    "uploading": "正在上传已保存的版本",
    "upload_unknown": "上次上传结果待核对",
    "offline": "当前离线，远端情况未核实",
    "verified_package_info": "备份已上传，接续信息待核对",
    "diverged": "两边都有修改，请先保留两份",
}

RELATION_CLASSES = {
    "unknown",
    "covered",
    "local_changed",
    "remote_successor",
    "diverged",
}

EXTERNAL_CLUE_REASONS = {
    "PACKAGE_UNVERIFIED",
    "REMOTE_CONTENT_UNVERIFIED",
    "UNVERIFIED_DISCOVERY",
}

SAFE_CHECK_REASONS = {
    "CONSENT_REQUIRED",
    "EMPTY_ROOT_CONFIRMED",
    "EMPTY_TARGET_UNCONFIRMED",
    "BASE_MISSING",
    "BASE_UNVERIFIED",
    "REMOTE_CONTENT_UNVERIFIED",
    "PACKAGE_UNVERIFIED",
    "EMPTY_ROOT_CONFIRMED",
    "EMPTY_TARGET_UNCONFIRMED",
    "INCOMPLETE_LISTING",
    "REMOTE_SIZE_MISMATCH",
    "COVERAGE_MISSING",
    "COVERAGE_BASE_MISMATCH",
    "BASE_AHEAD_OF_LOCAL",
    "LOCAL_BRANCH_CONFLICT",
    "LOCAL_POINT_NOT_VERIFIED",
    "SEEN_BRANCH_UNVERIFIED",
    "TREE_INCOMPLETE",
    "NO_BASE",
    "SCOPE_MISMATCH",
    "UNSAVED_INPUT",
    "RELATION_BRANCH_CHANGED",
    "TEACHER_CONTINUE_LOCAL",
    "EXPLICIT_SAFE_RELATION",
    "DESCRIPTOR_DISCOVERY_MISSING",
    "DESCRIPTOR_DISCOVERY_INCOMPLETE",
    "UNVERIFIED_DISCOVERY",
    "MULTIPLE_BRANCHES",
    "BOTH_MODIFIED",
    "LOCAL_CHANGED",
    "COVERED",
    "UNIQUE_SUCCESSOR",
    "OWN_POINT_UNVERIFIED",
    "DESCRIPTOR_REJECTED",
    "DESCRIPTOR_MISSING",
    "DESCRIPTOR_MISSING_FINAL",
    "DESCRIPTOR_INVALID",
    "DESCRIPTOR_MISMATCH",
    "DESCRIPTOR_DUPLICATE",
    "DESCRIPTOR_VERIFY_FAILED",
    "ORPHAN_DESCRIPTOR",
    "PACKAGE_DESCRIPTOR_MISSING",
    "LISTING_DUPLICATE_OBJECT",
    "LISTING_INCOMPLETE",
    "TRUNCATED_OVER_200",
    "RELATION_UNKNOWN",
    "RELATION_DISCOVERY_INCOMPLETE",
    "RELATION_DISCOVERY_MISSING",
    "REMOTE_CHANGED_DURING_VERIFY",
    "DESCRIPTOR_COUNT_LIMIT",
    "DESCRIPTOR_TOTAL_BYTES_LIMIT",
    "DESCRIPTOR_TOO_LARGE",
    "DESCRIPTOR_TIME_LIMIT",
    "DISCOVERY_TIME_LIMIT",
    "PAYLOAD_TOO_LARGE",
    "INCOMPLETE_RESPONSE",
    "WEBDAV_AUTH_FAILED",
    "WEBDAV_COLLECTION_FAILED",
    "WEBDAV_TIMEOUT",
    "WEBDAV_CONNECT_FAILED",
    "WEBDAV_TRANSFER_INCOMPLETE",
    "WEBDAV_HTTP_ERROR",
    "WEBDAV_RESPONSE_INVALID",
    "WEBDAV_CHECK_FAILED",
    "WEBDAV_CHECK_CANCELLED",
    "WEBDAV_LIST_INCOMPLETE",
    "UNKNOWN",
}

CHECK_CLASSIFICATIONS = {
    "not_started",
    "checking",
    "safe_same_source",
    "needs_wd3",
    "blocked",
    "list_incomplete",
    "auth_failed",
    "collection_missing",
    "timeout",
    "offline",
    "response_invalid",
    "retry_exhausted",
    "error",
    "worker_start_failed",
    "invalidated",
    "cancelled",
    "unknown",
}

CHECK_STATES = {
    "not_started",
    "pending",
    "checking",
    "retry_wait",
    "complete",
    "blocked",
    "error",
    "cancelled",
    "invalidated",
    "unknown",
}

FAILURE_MESSAGES = {
    "CONTINUITY_PROOF_MISMATCH": "上传内容核对不一致",
    "CONTINUITY_ADOPTION_UNVERIFIED": "恢复采用尚未核实",
    "CONTINUITY_SCOPE_CHANGED": "目标已变化，本次未计入",
    "CONTINUITY_RESULT_STALE": "结果已过期，未计入",
    "CONTINUITY_LEDGER_WRITE_FAILED": "覆盖记录未保存",
    "BACKUP_UPLOAD_UNKNOWN": "上传结果待核对",
    "BACKUP_UPLOAD_UNVERIFIED": "上传结果待核对",
    "BACKUP_UPLOAD_SIZE_ONLY": "仅确认文件大小，结果待核对",
    "BACKUP_UPLOAD_PROOF_INVALID": "上传证明不完整，结果待核对",
    "WEBDAV_VERSION_COLLISION": "远端版本冲突，结果待核对",
    "WEBDAV_DESCRIPTOR_UPLOAD_FAILED": "接续说明尚未保存",
    "WEBDAV_DESCRIPTOR_UNVERIFIED": "接续说明尚未核实",
    "HOST_RETIRED": "维护服务已退休，本次未计入",
    "WEBDAV_UPLOAD_FAILED": "远端上传未确认成功",
    "WEBDAV_VERIFY_FAILED": "远端内容核对不一致",
    "WEBDAV_SIZE_LIMIT": "备份大小超过限制",
    "BACKUP_FAILED": "备份未确认成功",
}

REASON_DETAILS = {
    "PACKAGE_UNVERIFIED": "发现尚未核实的远端版本线索，请核对来源，不会自动确认后继。",
    "REMOTE_CONTENT_UNVERIFIED": "远端内容尚未核验，请核对来源或输入备份密码后重查。",
    "UNVERIFIED_DISCOVERY": "仅发现外部线索，请核对来源，不会自动确认后继。",
    "BASE_UNVERIFIED": "本机基准点或原件尚未核实，请重新核对。",
    "BASE_MISSING": "尚未找到可信基准点，请选择接续来源或核对原件。",
    "COVERAGE_MISSING": "覆盖范围尚未确认，请核对本机与远端记录。",
    "COVERAGE_BASE_MISMATCH": "覆盖位置与可信基准不一致，请重新核对。",
    "BASE_AHEAD_OF_LOCAL": "可信基准晚于本机保存位置，请核对当前档案。",
    "TREE_INCOMPLETE": "版本来源关系不完整，请核对原件。",
    "LOCAL_BRANCH_CONFLICT": "本机存在多个无法合并的来源分支，请核对原件。",
    "SEEN_BRANCH_UNVERIFIED": "此前见过的分支尚未核实，请重新核对完整集合。",
    "OWN_POINT_UNVERIFIED": "本机已发布点尚未核实，请重新核对。",
    "DESCRIPTOR_MISSING": "远端版本缺少接续说明，请手动核对原件。",
    "DESCRIPTOR_INVALID": "远端接续说明不合法，已忽略，请手动核对原件。",
    "DESCRIPTOR_MISMATCH": "远端接续说明与原件不一致，请核对原件。",
    "DESCRIPTOR_REJECTED": "远端接续说明未通过核对，请手动核对原件。",
    "PACKAGE_DESCRIPTOR_MISSING": "存在没有接续说明的远端包，请核对来源。",
    "ORPHAN_DESCRIPTOR": "存在孤立的接续说明，已忽略，请核对原件。",
    "REMOTE_SIZE_MISMATCH": "远端包大小与已核记录不一致，请重新核对。",
    "LISTING_DUPLICATE_OBJECT": "远端列表存在重复对象，请核对原件。",
    "LISTING_INCOMPLETE": "远端列表不完整，请重新检查。",
    "TRUNCATED_OVER_200": "远端列表超过上限，无法确认完整关系，请手动核对。",
    "CONSENT_REQUIRED": "尚未取得当前目标许可，请先确认后核对。",
}


def _safe_int(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _safe_bool(value: object) -> bool:
    return value is True


def _safe_text(value: object, limit: int = 80) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > limit:
        return None
    if any(ord(ch) < 32 for ch in text):
        return None
    return text


def _safe_time(value: object) -> str | None:
    text = _safe_text(value, limit=64)
    if text is None:
        return None
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return text


def _safe_reason(value: object) -> str | None:
    text = _safe_text(value, limit=80)
    if text is None:
        return None
    return text if text in SAFE_CHECK_REASONS else None


def _wd1_local_save_time(value: object) -> str | None:
    """Convert WD1's strict naive-UTC text to a self-describing UTC instant."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d %H:%M:%S.%f")
    except (TypeError, ValueError):
        return None
    canonical = (
        f"{parsed.year:04d}-{parsed.month:02d}-{parsed.day:02d} "
        f"{parsed.hour:02d}:{parsed.minute:02d}:{parsed.second:02d}."
        f"{parsed.microsecond:06d}"
    )
    if canonical != value:
        return None
    return (
        f"{parsed.year:04d}-{parsed.month:02d}-{parsed.day:02d}T"
        f"{parsed.hour:02d}:{parsed.minute:02d}:{parsed.second:02d}."
        f"{parsed.microsecond:06d}Z"
    )


def _safe_check_id(value: object) -> str | None:
    text = _safe_text(value, limit=64)
    if (
        text is None
        or len(text) < 8
        or any(
            ch not in "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-_"
            for ch in text
        )
    ):
        return None
    return text


CHECK_VERDICTS = {
    "safe_same_source",
    "unknown",
    "blocked",
    "needs_wd3",
    "error",
}


def _safe_decision(value: object) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    verdict = _safe_text(value.get("verdict"), limit=40)
    if verdict not in CHECK_VERDICTS:
        verdict = None
    relation = _safe_text(value.get("relation"), limit=40)
    if relation not in RELATION_CLASSES:
        relation = None
    reason = _safe_reason(value.get("reason"))
    branches = value.get("branches")
    branch_count = 0
    if isinstance(branches, Sequence) and not isinstance(
        branches, (str, bytes)
    ):
        branch_count = sum(1 for _ in branches)
    if verdict is None and relation is None and reason is None:
        return None
    return {
        "verdict": verdict,
        "relation": relation,
        "reason": reason,
        "branch_count": branch_count,
    }


def _safe_relation(
    raw_relation: object,
    check: Mapping[str, Any],
) -> dict[str, Any] | None:
    relation = raw_relation if isinstance(raw_relation, Mapping) else {}
    decision = (
        check.get("decision")
        if isinstance(check.get("decision"), Mapping)
        else {}
    )
    classification = decision.get("relation")
    if classification not in RELATION_CLASSES:
        classification = relation.get("classification")
    if classification not in RELATION_CLASSES:
        if decision.get("verdict") == "safe_same_source":
            classification = "covered"
        elif relation or decision:
            classification = "unknown"
        else:
            return None
    reason = _safe_reason(decision.get("reason"))
    if reason is None:
        reason = _safe_reason(check.get("reason"))
    if reason is None:
        reason = _safe_reason(relation.get("reason"))
    if reason is None:
        reason = "UNKNOWN"
    branch_count = 0
    if type(decision.get("branch_count")) is int:
        branch_count = max(0, decision["branch_count"])
    if branch_count == 0:
        branches = relation.get("branches")
        if isinstance(branches, Sequence) and not isinstance(
            branches, (str, bytes)
        ):
            branch_count = sum(1 for _ in branches)
    return {
        "classification": classification,
        "reason": reason,
        "branch_count": branch_count,
    }


def _safe_check(raw_check: object) -> dict[str, Any]:
    check = raw_check if isinstance(raw_check, Mapping) else {}
    state = _safe_text(check.get("state"), limit=40) or "not_started"
    if state not in CHECK_STATES:
        state = "unknown"
    classification = _safe_text(check.get("classification"), limit=40) or "not_started"
    if classification not in CHECK_CLASSIFICATIONS:
        classification = "unknown"
    if state in ("checking", "retry_wait", "pending"):
        classification = "checking"
    decision = _safe_decision(check.get("decision"))
    decision_valid = bool(
        decision is not None
        and state in ("complete", "blocked")
        and classification in ("safe_same_source", "needs_wd3")
    )
    if not decision_valid:
        decision = None
    reason = _safe_reason(check.get("reason"))
    if reason is None and decision is not None:
        reason = decision.get("reason")
    completed_at = _safe_time(check.get("completed_at"))
    updated_at = _safe_time(check.get("updated_at"))
    created_at = _safe_time(check.get("created_at"))
    return {
        "state": state,
        "classification": classification,
        "reason": reason,
        "check_id": _safe_check_id(check.get("check_id")),
        "decision": decision,
        "decision_verdict": decision.get("verdict") if decision else None,
        "decision_relation": decision.get("relation") if decision else None,
        "last_at": completed_at or updated_at or created_at,
        "completed_at": completed_at,
    }


def _safe_failure(raw_failure: object) -> dict[str, Any] | None:
    if not isinstance(raw_failure, Mapping):
        return None
    raw_code = _safe_text(raw_failure.get("code"), limit=80)
    if raw_code is None:
        code = "OPERATION_FAILED"
        message = "操作未确认成功"
    elif raw_code in FAILURE_MESSAGES:
        code = raw_code
        message = FAILURE_MESSAGES[raw_code]
    else:
        code = "OPERATION_FAILED"
        message = "操作未确认成功"
    return {
        "at": _safe_time(raw_failure.get("at")),
        "code": code,
        "message": message,
    }


def _safe_relation_reason(raw: Mapping[str, Any], relation: dict[str, Any] | None, check: dict[str, Any]) -> str | None:
    check_reason = check.get("reason")
    if check_reason is not None:
        return check_reason
    if relation is not None:
        reason = relation.get("reason")
        if reason != "UNKNOWN":
            return reason
    return None


def _relation_detail(reason: str | None) -> str:
    if reason and reason in REASON_DETAILS:
        return REASON_DETAILS[reason]
    if reason in ("BOTH_MODIFIED", "MULTIPLE_BRANCHES"):
        return "两边都有修改或存在多个分支，请先保留两份。"
    return "版本关系或原件尚未核对完整，请手动预览、重查或输入备份密码。"


def _history_times(
    raw: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    scope: Mapping[str, Any],
    *,
    scope_valid: bool,
    local_valid: bool,
) -> dict[str, Any]:
    latest_upload = None
    if scope_valid:
        if "latest_confirmed_upload" in scope:
            candidate = scope.get("latest_confirmed_upload")
        else:
            candidate = scope.get("last_confirmed_upload")
        if isinstance(candidate, Mapping):
            at = _safe_time(candidate.get("at"))
            if at is not None:
                trigger = candidate.get("trigger")
                latest_upload = {
                    "at": at,
                    "trigger": trigger
                    if trigger in ("manual", "scheduled")
                    else None,
                }
    adopted_at = None
    if scope_valid and isinstance(scope.get("last_adoption"), Mapping):
        adopted_at = _safe_time(scope["last_adoption"].get("at"))

    local_at = None
    local_success = snapshot.get("last_local_success")
    if (
        local_valid
        and isinstance(local_success, Mapping)
        and isinstance(snapshot.get("device_id"), str)
        and isinstance(snapshot.get("generation"), str)
        and isinstance(snapshot.get("profile_id"), str)
    ):
        if (
            local_success.get("device_id") == snapshot.get("device_id")
            and local_success.get("generation") == snapshot.get("generation")
            and local_success.get("profile_id") == snapshot.get("profile_id")
        ):
            local_at = _safe_time(local_success.get("at"))

    plan_at = None
    plan_success = snapshot.get("plan_success")
    target = _safe_text(raw.get("target"), limit=128)
    config_generation = _safe_text(raw.get("config_generation"), limit=128)
    if (
        scope_valid
        and isinstance(plan_success, Mapping)
        and plan_success.get("destination") == "webdav"
        and target is not None
        and config_generation is not None
        and isinstance(snapshot.get("device_id"), str)
        and isinstance(snapshot.get("generation"), str)
        and isinstance(snapshot.get("profile_id"), str)
        and plan_success.get("device_id") == snapshot.get("device_id")
        and plan_success.get("generation") == snapshot.get("generation")
        and plan_success.get("profile_id") == snapshot.get("profile_id")
        and plan_success.get("target") == target
        and plan_success.get("config_generation") == config_generation
    ):
        plan_at = _safe_time(plan_success.get("at"))

    return {
        "last_confirmed_upload_at": latest_upload["at"] if latest_upload else None,
        "last_confirmed_upload_trigger": latest_upload["trigger"] if latest_upload else None,
        "adopted_at": adopted_at,
        "last_local_backup_at": local_at,
        "last_plan_success_at": plan_at,
    }


def _operation_flags(
    operations: object,
    active_ids: set[str],
) -> dict[str, bool]:
    uploading = False
    upload_unknown = False
    descriptor_pending = False
    verified_waiting = False
    if isinstance(operations, Sequence) and not isinstance(
        operations, (str, bytes)
    ):
        for op in operations:
            if not isinstance(op, Mapping):
                continue
            op_id = op.get("operation_id")
            stage = op.get("stage")
            verified = op.get("package_verified") is True
            descriptor_required = op.get("descriptor_required") is True
            descriptor_state = op.get("descriptor_state")
            relation_state = op.get("relation_state")
            active = isinstance(op_id, str) and op_id in active_ids
            if stage == "uploading":
                if active:
                    uploading = True
                else:
                    upload_unknown = True
            elif stage == "pending_result":
                upload_unknown = True
            elif (
                op.get("possibly_sent") is True
                and not verified
                and stage not in ("intent", "frozen", "uploading")
            ):
                upload_unknown = True
            if verified and descriptor_required and descriptor_state in (
                "pending",
                "failed",
            ):
                descriptor_pending = True
                verified_waiting = True
            if (
                verified
                and descriptor_required
                and relation_state in (None, "pending")
            ):
                verified_waiting = True
    return {
        "uploading": uploading,
        "upload_unknown": upload_unknown,
        "descriptor_pending": descriptor_pending,
        "verified_waiting": verified_waiting,
    }


def build_backup_workbench_status(
    raw: Mapping[str, Any],
) -> dict[str, Any]:
    """Project one same-generation host snapshot into a display-safe view."""
    base = (
        raw.get("ledger_status")
        if isinstance(raw.get("ledger_status"), Mapping)
        else {}
    )
    snapshot = (
        raw.get("snapshot")
        if isinstance(raw.get("snapshot"), Mapping)
        else {}
    )
    scope = (
        snapshot.get("scope")
        if isinstance(snapshot.get("scope"), Mapping)
        else {}
    )
    check = _safe_check(raw.get("check"))
    relation = _safe_relation(scope.get("relation"), check)
    operations = snapshot.get("operations")
    active_ids = {
        str(item)
        for item in (raw.get("active_operation_ids") or [])
        if isinstance(item, str) and item
    }
    op_flags = _operation_flags(operations, active_ids)

    available = (
        raw.get("available") is True and base.get("available", True) is True
    )
    configured = raw.get("configured") is True
    unsaved_input = raw.get("unsaved_input") is True
    recovery_required = raw.get("recovery_required") is True
    scope_identity = _safe_text(raw.get("scope_identity"), limit=512)
    scope_code = (
        "scope_" + hashlib.sha256(scope_identity.encode("utf-8")).hexdigest()[:24]
        if scope_identity
        else None
    )

    base_state = _safe_text(base.get("state"), limit=40) or "unknown"
    reasons_raw = base.get("reasons")
    reasons = [
        item
        for item in (
            reasons_raw if isinstance(reasons_raw, Sequence) else ()
        )
        if isinstance(item, str)
    ]
    reasons_set = set(reasons)
    restore_pending = (
        base.get("restore_pending") is True
        or snapshot.get("restore_pending") is True
        or base_state == "restore_pending"
        or "CONTINUITY_RESTORE_PENDING" in reasons_set
    )
    config_pending = (
        base.get("config_pending") is True
        or snapshot.get("config_pending") is True
        or base_state == "config_pending"
        or "CONTINUITY_CONFIG_PENDING" in reasons_set
    )
    ledger_corrupt = (
        base_state == "ledger_corrupt"
        or "CONTINUITY_LEDGER_CORRUPT" in reasons_set
    )
    ledger_unavailable = (
        base_state == "ledger_unavailable"
        or "CONTINUITY_LEDGER_UNAVAILABLE" in reasons_set
    )
    ledger_missing = snapshot.get("ledger_present") is False
    archive_profile = _safe_text(raw.get("archive_profile_id"), limit=128)
    archive_profile_valid = bool(
        archive_profile
        and 16 <= len(archive_profile) <= 64
        and all(
            ch.isascii() and (ch.isalnum() or ch in "_-")
            for ch in archive_profile
        )
    )
    archive_change_seq_raw = raw.get("archive_change_seq")
    archive_n_valid = (
        type(archive_change_seq_raw) is int and archive_change_seq_raw >= 0
    )
    last_local_save_at = (
        _wd1_local_save_time(raw.get("archive_last_change_at"))
        if raw.get("available") is True
        and archive_profile_valid
        and archive_n_valid
        and archive_change_seq_raw > 0
        else None
    )
    snapshot_profile = snapshot.get("profile_id")
    profile_match = bool(
        isinstance(archive_profile, str)
        and archive_profile
        and isinstance(snapshot_profile, str)
        and snapshot_profile
        and archive_profile == snapshot_profile
    )
    archive_mismatch = (
        "CONTINUITY_ARCHIVE_CHANGED" in reasons_set
        or (
            isinstance(archive_profile, str)
            and archive_profile
            and isinstance(snapshot_profile, str)
            and snapshot_profile
            and archive_profile != snapshot_profile
        )
    )
    archive_unverified = bool(
        "CONTINUITY_ARCHIVE_UNVERIFIED" in reasons_set
        or "CONTINUITY_LEDGER_MISSING" in reasons_set
        or ledger_missing
        or not profile_match
    )
    raw_target_issue = _safe_text(raw.get("target_issue"), limit=80)
    target_issue = (
        raw_target_issue
        if raw_target_issue
        in (
            "CONTINUITY_TARGET_UNCONFIGURED",
            "CONTINUITY_TARGET_UNVERIFIED",
        )
        else None
    )
    archive_problem = archive_mismatch or archive_unverified
    if archive_problem:
        scope_valid = False
    else:
        scope_valid = bool(
            available
            and configured
            and not restore_pending
            and not config_pending
            and not ledger_corrupt
            and not ledger_unavailable
            and not ledger_missing
            and target_issue not in (
                "CONTINUITY_TARGET_UNVERIFIED",
            )
        )
    local_valid = bool(
        available
        and not recovery_required
        and not restore_pending
        and not ledger_corrupt
        and not ledger_unavailable
        and not ledger_missing
        and not archive_problem
        and not recovery_required
    )
    times = _history_times(
        raw,
        snapshot,
        scope,
        scope_valid=scope_valid,
        local_valid=local_valid,
    )

    consent = scope.get("target_consent")
    consented = isinstance(consent, Mapping) and consent.get("consented") is True
    empty_root_confirmed = (
        isinstance(consent, Mapping)
        and consent.get("empty_root_confirmed") is True
    )
    base_fact = scope.get("base")
    trusted_base = isinstance(base_fact, Mapping) or (
        consented and empty_root_confirmed
    )

    local_seq = _safe_int(base.get("local_change_seq"))
    covered_seq = _safe_int(base.get("covered_change_seq"))
    has_unuploaded = base.get("has_unuploaded_changes")
    if type(has_unuploaded) is not bool:
        has_unuploaded = None
    if archive_problem:
        covered_seq = None
        has_unuploaded = None

    upload_unknown = (
        base.get("upload_unknown") is True or op_flags["upload_unknown"]
    )
    uploading = base.get("uploading") is True or op_flags["uploading"]
    descriptor_pending = op_flags["descriptor_pending"]
    relation_pending = op_flags["verified_waiting"]
    package_verified_waiting = op_flags["verified_waiting"]

    check_state = check["state"]
    check_class = check["classification"]
    decision = (
        check.get("decision")
        if isinstance(check.get("decision"), Mapping)
        else None
    )
    decision_verdict = decision.get("verdict") if decision else None
    decision_relation = decision.get("relation") if decision else None
    decision_reason = decision.get("reason") if decision else None
    check_usable = bool(
        not archive_problem
        and not ledger_missing
        and check_state in ("complete", "blocked")
        and check_class in ("safe_same_source", "needs_wd3")
        and decision is not None
        and decision_verdict in CHECK_VERDICTS
    )
    is_checking = check_state in ("checking", "retry_wait", "pending") or (
        check_state == "unknown" and check_class == "checking"
    )
    offline = check_class in ("offline", "timeout")
    check_reason = _safe_relation_reason(raw, relation, check)
    relation_cls = relation["classification"] if relation else None
    relation_reason = relation["reason"] if relation else None
    actual_reason = check_reason or (
        relation_reason if relation_reason != "UNKNOWN" else None
    )
    diverged = (
        relation_cls == "diverged"
        or actual_reason in ("BOTH_MODIFIED", "MULTIPLE_BRANCHES")
    )
    external_clue = (
        not diverged
        and actual_reason in EXTERNAL_CLUE_REASONS
        and relation_cls in (None, "unknown")
    )
    remote_successor = bool(
        not diverged
        and check_usable
        and has_unuploaded is not True
        and (
            (
                decision_relation == "remote_successor"
                and decision_reason == "UNIQUE_SUCCESSOR"
            )
            or (
                check_state == "blocked"
                and check_class == "needs_wd3"
                and check_reason == "UNIQUE_SUCCESSOR"
                and relation_cls == "remote_successor"
            )
        )
    )
    needs_relation_check = check_class in {
        "needs_wd3",
        "list_incomplete",
        "auth_failed",
        "collection_missing",
        "response_invalid",
        "retry_exhausted",
        "error",
        "worker_start_failed",
        "unknown",
    }
    relation_problem = bool(
        package_verified_waiting
        or descriptor_pending
        or relation_cls == "unknown"
        or needs_relation_check
    )
    if external_clue:
        relation_problem = False

    coverage = (
        scope.get("coverage")
        if isinstance(scope.get("coverage"), Mapping)
        else {}
    )
    same_generation_evidence = bool(
        times["last_confirmed_upload_at"] is not None
        or times["adopted_at"] is not None
        or (
            coverage.get("established_by") == "upload"
            and _safe_time(coverage.get("confirmed_at")) is not None
        )
        or (
            coverage.get("established_by") == "adoption"
            and _safe_time(coverage.get("adopted_at")) is not None
        )
    )
    coverage_k = _safe_int(coverage.get("k"))
    green_light = bool(
        base_state == "covered"
        and available
        and configured
        and trusted_base
        and same_generation_evidence
        and not archive_problem
        and not ledger_missing
        and target_issue is None
        and check_usable
        and check_state == "complete"
        and check_class == "safe_same_source"
        and decision_verdict == "safe_same_source"
        and relation_cls in ("covered", "local_changed")
        and has_unuploaded is False
        and type(local_seq) is int
        and type(covered_seq) is int
        and type(coverage_k) is int
        and local_seq == covered_seq
        and coverage_k == covered_seq
        and not relation_pending
        and not package_verified_waiting
        and not descriptor_pending
        and not upload_unknown
        and not uploading
        and not offline
        and not is_checking
        and not restore_pending
        and not config_pending
        and not recovery_required
        and not ledger_corrupt
        and not ledger_unavailable
    )
    first_backup_required = bool(
        available
        and configured
        and consented
        and empty_root_confirmed
        and trusted_base
        and not same_generation_evidence
        and not archive_problem
        and not ledger_missing
        and target_issue is None
        and check_usable
        and check_state == "complete"
        and check_class == "safe_same_source"
        and decision_verdict == "safe_same_source"
        and relation_cls in ("covered", "local_changed")
        and has_unuploaded is not True
        and not relation_pending
        and not package_verified_waiting
        and not descriptor_pending
        and not upload_unknown
        and not uploading
        and not offline
        and not is_checking
        and not restore_pending
        and not config_pending
        and not recovery_required
        and not ledger_corrupt
        and not ledger_unavailable
    )

    main_status = "relation_unknown"
    main_detail = ""
    if raw.get("available") is not True or base.get("available") is False:
        main_status = "unavailable"
        main_detail = "暂时无法读取本机备份状态，本机备份与恢复仍可使用。"
    elif recovery_required or restore_pending:
        main_status = "maintenance_blocked"
        main_detail = "上次升级或恢复尚未核验，请查看保护说明后再继续。"
    elif config_pending:
        main_status = "config_pending"
        main_detail = "目标配置保存尚未确认，请重新保存并核对。"
    elif ledger_corrupt:
        main_status = "ledger_corrupt"
        main_detail = "本机覆盖记录损坏，已暂停自动发布，请保留现场并核对。"
    elif ledger_unavailable:
        main_status = "ledger_unavailable"
        main_detail = "本机覆盖记录不可读，已暂停自动发布，请核对权限或重新打开。"
    elif archive_problem:
        main_status = "relation_unknown"
        main_detail = (
            "当前档案与备份记录不一致，旧记录无当前归属，请重新核对。"
        )
    elif target_issue == "CONTINUITY_TARGET_UNVERIFIED":
        main_status = "relation_unknown"
        main_detail = "目标配置尚未核实，请重新保存或核对配置。"
    elif not configured:
        main_status = "unconfigured"
        main_detail = "本机备份仍可使用；配置 WebDAV 后可选择接续来源。"
    elif not trusted_base:
        main_status = "no_trusted_base"
        main_detail = "尚无已核实的基准点，请选择接续来源，不会自动发布。"
    elif upload_unknown:
        main_status = "upload_unknown"
        main_detail = "上次上传结果尚未核验，请核对原操作；保留未传与历史成功。"
    elif diverged:
        main_status = "diverged"
        main_detail = "两边都有修改或存在多个分支，请先保留两份。"
    elif external_clue:
        main_status = "external_clue"
        main_detail = _relation_detail(actual_reason)
    elif remote_successor:
        main_status = "remote_successor"
        main_detail = "发现可信唯一后继；可预览并确认后接续工作，未保存输入需先处理。"
    elif has_unuploaded is True:
        main_status = "local_unuploaded"
        main_detail = "本机已保存位置的修改尚未被当前目标有效覆盖。"
    elif relation_problem:
        main_status = "relation_unknown"
        main_detail = (
            "备份已上传，接续信息待核对。"
            if package_verified_waiting or descriptor_pending
            else _relation_detail(actual_reason)
        )
    elif is_checking:
        main_status = "checking"
        main_detail = "正在检查远端备份，本机仍可继续工作。"
    elif offline:
        main_status = "offline"
        main_detail = "当前离线，远端情况未核实；可继续在本机工作。"
    elif uploading:
        main_status = "uploading"
        main_detail = "正在上传已保存的版本，上传中产生的新修改会另行显示。"
    elif green_light:
        main_status = "covered"
        main_detail = "本机已保存内容已备份到此目标；不代表其他电脑已收到。"
    elif first_backup_required:
        main_status = "first_backup_required"
        main_detail = (
            "当前空目录起点已核验，尚无成功的 WebDAV 备份记录；"
            "请完成首次手动备份后再核对。"
        )
    else:
        main_status = "relation_unknown"
        main_detail = _relation_detail(actual_reason)

    parallel: list[dict[str, str]] = []

    def add_parallel(code: str) -> None:
        if any(item["code"] == code for item in parallel):
            return
        parallel.append({"code": code, "text": PARALLEL_TEXT[code]})

    if unsaved_input:
        add_parallel("unsaved_input")
    if has_unuploaded is True and main_status != "local_unuploaded":
        add_parallel("unuploaded")
    if uploading and main_status != "uploading":
        add_parallel("uploading")
    if upload_unknown and main_status != "upload_unknown":
        add_parallel("upload_unknown")
    if offline and main_status != "offline":
        add_parallel("offline")
    if package_verified_waiting:
        add_parallel("verified_package_info")
    if diverged and main_status != "diverged":
        add_parallel("diverged")

    failure = None
    if scope_valid:
        failure = _safe_failure(scope.get("last_failure"))

    result: dict[str, Any] = {
        "available": available,
        "configured": configured,
        "consented": consented,
        "empty_root_confirmed": empty_root_confirmed,
        "has_trusted_base": trusted_base and not archive_problem,
        "scope_code": scope_code,
        "main_status": main_status,
        "main_text": MAIN_TEXT[main_status],
        "main_detail": main_detail,
        "parallel": parallel,
        "local_change_seq": local_seq,
        "covered_change_seq": covered_seq,
        "has_unuploaded_changes": has_unuploaded,
        "has_unsaved_input": unsaved_input,
        "upload_unknown": upload_unknown,
        "uploading": uploading,
        "package_verified_waiting_descriptor": package_verified_waiting,
        "descriptor_pending": descriptor_pending,
        "relation_pending": relation_pending,
        "restore_pending": restore_pending,
        "config_pending": config_pending,
        "offline": offline,
        "recovery_required": recovery_required,
        "last_confirmed_upload_at": times["last_confirmed_upload_at"],
        "last_confirmed_upload_trigger": times[
            "last_confirmed_upload_trigger"
        ],
        "adopted_at": times["adopted_at"],
        "last_local_backup_at": times["last_local_backup_at"],
        "last_plan_success_at": times["last_plan_success_at"],
        "last_local_save_at": last_local_save_at,
        "last_check_at": check["last_at"] if not archive_problem else None,
        "last_check_completed_at": check["completed_at"]
        if not archive_problem
        else None,
        "last_check_state": check_state
        if not archive_problem
        else "not_started",
        "last_check_result": check_class
        if not archive_problem
        else "not_started",
        "last_check_reason": check_reason if not archive_problem else None,
        "last_failure": failure,
        "relation": relation,
        "check_id": check["check_id"] if not archive_problem else None,
        "first_backup_required": first_backup_required,
    }
    canonical = json.dumps(
        result,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    result["view_revision"] = "rev_" + hashlib.sha256(canonical).hexdigest()[:24]
    return result
