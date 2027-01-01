"""Runtime capture of teacher-visible business projection changes.

The capture mechanism is connection-local and transient: it installs SQLite
TEMP triggers and a TEMP, digest-only journal on every local application
connection.  No persistent schema, migration, backup manifest or format-1
contract changes.  Journal rows contain only table names, hashed primary keys
and hashes of the declared business projection columns; no business text,
credentials or file bytes are copied into the journal or the persistent
continuity state.

Triggers follow ordinary SQLite semantics for INSERT/UPDATE/DELETE/REPLACE,
bulk SQL, foreign-key cascades and savepoints.  At outer explicit commit the
journal is folded per (table, primary key) to first-old vs final-new business
projections, so same-value writes, A->B->A and technical-only updates add zero.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import struct
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session

CONTINUITY_TABLE = "local_continuity_state"
_JOURNAL_TABLE = "_wd1_bc_journal"
_STATE_TABLE = "_wd1_bc_state"

# Generated from docs/bootstrap/desktop-webdav-wd1-g1-fields.md (73 tables,
# 719 columns) plus 0031 local_continuity_state (6 columns) and 0032
# local_snapshot_source (8 technical columns): every column of all 75 tables
# appears exactly once as either a business or technical column.
_CATALOG_TEXT = """\
local_activity_domain_judgement|weekly_plan|id,profile_id,daily_plan_id,content_id,content_version,title,domain,candidate_id,source_revision|created_at
local_ai_attempts|ai|state,dispatch_marked_at,evidence_code|id,execution_id,attempt_no,ended_at,http_status,provider_request_id,returned_model,usage_json,duration_ms,created_at
local_ai_candidates|ai|id,profile_id,execution_id,task_id,source_kind,source_id,observation_id,daily_plan_id,weekly_plan_id,listening_record_id,listening_domain,listening_group_id,input_id,task_type,contract_version,schema_version,raw_candidate_json,candidate_hash|created_at
local_ai_config_versions|ai|version,protocol_id,base_url,model|profile_id,credential_id,created_at
local_ai_credentials|-|-|id,profile_id,key_id,nonce,ciphertext,state,created_at,updated_at
local_ai_executions|ai|state|id,task_id,source_kind,source_id,observation_id,daily_plan_id,weekly_plan_id,listening_record_id,listening_domain,listening_group_id,input_id,task_type,generation,launch_id,permit_id,config_version,profile_id,personal_revision,contract_version,default_revision,runtime_meta_json,started_at,created_at,ended_at
local_ai_inputs|ai|id,profile_id,source_kind,source_id,observation_id,source_revision,daily_plan_id,content_id,content_version,weekly_plan_id,weekly_draft_id,listening_record_id,listening_domain,listening_group_id,task_type,target_grade,input_schema_version,payload_json,dependencies_json,dependency_hash,target_hashes_json|create_operation_id,created_at
local_ai_operations|-|-|id,profile_id,request_id,operation_kind,request_fingerprint,fingerprint_kind,fingerprint_key_id,result_json,created_at
local_ai_state|ai|current_config_version|profile_id,database_uuid,blocked_config_version,blocked_reason,created_at,updated_at
local_ai_tasks|ai|id,profile_id,source_kind,source_id,observation_id,daily_plan_id,weekly_plan_id,listening_record_id,listening_domain,listening_group_id,task_type,input_id,status,reason|current_execution_id,generation,runtime_meta_json,created_at,updated_at
local_alembic_version|-|-|version_num
local_calendar_days|calendar|revision_id,date,base_state,base_library_version,override_state,override_reason,effective_state|-
local_calendar_revisions|calendar|id,term_id,revision_no,library_version,created_by|created_at
local_class_game_heads|profile|class_id,current_revision_id|created_at,updated_at
local_class_game_revisions|profile|id,class_id,revision_no,payload_json,payload_hash|created_at
local_classes|profile|id,name,grade,header_teacher_names,caregiver_name|created_at,updated_at
local_collaboration_hint|-|-|profile_id,school_id,teacher_id,linked_at
local_config_operations|-|-|id,request_id,input_fingerprint,result_json,config_version,created_at
local_continuity_state|-|-|profile_id,lineage_id,change_seq,last_change_at,changed_modules_json,created_at
local_curriculum_deliberation_versions|curriculum|id,record_id,profile_id,version,content_json,content_hash,document_json|created_at
local_curriculum_deliberations|curriculum|id,profile_id,class_id,version,activity_name,activity_date,content_json,content_hash,document_json|created_at,updated_at
local_daily_plan_activity_sources|daily_plan|content_id,section_code,daily_plan_id,content_version,activity_id,version_no|created_at
local_daily_plan_ai_provenance|daily_plan|content_id,daily_plan_id,content_version,baseline_candidate_id,adopted_candidate_id,selected_targets_json,adopted_payload_hash|created_at
local_daily_plan_contents|daily_plan|id,daily_plan_id,version,raw_lesson_plan,split_baseline,adopted_content,editor_id|created_at
local_daily_plan_restores|daily_plan|id,profile_id,daily_plan_id,source_content_id,source_content_version,before_content_id,before_content_version,result_content_id,result_content_version|request_id,request_fingerprint,created_at
local_daily_plans|daily_plan|id,class_id,term_id,plan_date,creator_id,week_number,weekday,calendar_revision_id,current_content_id,current_content_version,creator_display_name,school_name,class_name,grade,deleted_at,deleted_by|created_at,updated_at
local_desktop_preferences|desktop_preferences|profile_id,auto_save_minutes,todo_sync_minutes,first_run_guide_seen,daily_share_choice,show_completed_todos|updated_at
local_feedback_history|feedback|delivery_state,received_at,content,contact,status,admin_reply,replied_at|id,request_id,receipt,frozen_body,diagnostics_json,last_error,server_submission_id,app_version,created_at,updated_at
local_listening_ai_adoption|listening|id,profile_id,source_kind,record_id,domain,group_id,scope_key,target_key,candidate_id,input_id,before_hash,after_hash,revision_before,revision_after|operation_id,created_at
local_listening_assets|listening|id,record_id,relative_path,display_name,mime_type,content_hash,byte_size,width,height,orientation,rotation_quarters|created_at
local_listening_domains|listening|record_id,domain,template_version,template_sha256,observation_date_text,adult_count_text,child_age_text,goal,observation_area,overall_evaluation,support_strategy|created_at,updated_at
local_listening_evaluation_choices|listening|record_id,domain,item_id,stars|updated_at
local_listening_operations|-|-|id,profile_id,request_id,operation_kind,record_id,request_fingerprint,status,result_json,created_at
local_listening_photo_groups|listening|id,record_id,domain,position,work_date_text,listening_text,asset_id|created_at,updated_at
local_listening_record_versions|listening|id,record_id,profile_id,version,content_json,content_hash|created_at
local_listening_records|listening|id,profile_id,class_id,term_id,grade,child_name,revision|created_at,updated_at
local_observation_ai_input_photos|observation|id,profile_id,source_kind,source_id,observation_id,input_id,asset_id,derivative_id,sort_order,caption,original_hash,work_hash|-
local_observation_ai_provenance|observation|id,profile_id,source_kind,source_id,observation_id,version,candidate_id,adopted_targets_json,input_hash,output_hash|created_at
local_observation_asset_derivatives|observation|id,observation_id,asset_id,purpose,params_version,content_hash,mime_type,width,height,relative_path|created_at
local_observation_assets|observation|id,observation_id,relative_path,display_name,mime_type,content_hash,byte_size,width,height,orientation|created_at
local_observation_draft_photos|observation|observation_id,asset_id,sort_order,caption|-
local_observation_drafts|observation|observation_id,revision,payload_json,payload_hash|created_at,updated_at
local_observation_export_attempts|-|-|id,profile_id,snapshot_id,export_id_hash,filename_fingerprint,status,result_hash,byte_size,started_at,ended_at,created_at
local_observation_export_snapshots|-|-|id,profile_id,launch_id,session_scope_hash,manifest_json,manifest_hash,created_at,expires_at
local_observation_export_tokens|-|-|id,snapshot_id,profile_id,token_hash,expires_at,consumed_at,created_at
local_observation_operations|-|-|id,profile_id,request_id,operation_kind,observation_id,request_fingerprint,status,result_json,created_at
local_observation_records|observation|id,creator_profile_id,observation_date,record_type,start_time,end_time,term_id,term_snapshot_json,school_name,class_name,observer_name,adult_count,child_count,age_years,subjects_json,environment,current_draft_revision,current_version|created_at,updated_at
local_observation_restore_previews|-|-|id,token_hash,profile_id,observation_id,source_version,source_hash,base_draft_revision,base_draft_hash,effective_term_id,term_snapshot_hash,effective_payload_hash,material_hash,request_id,expires_at,consumed_at,created_at
local_observation_restores|observation|id,profile_id,observation_id,source_version,result_version,before_draft_revision,before_version,changed,term_decision,effective_term_id,effective_payload_hash|operation_id,created_at
local_observation_version_photos|observation|version_id,asset_id,observation_id,sort_order,caption|-
local_observation_versions|observation|id,observation_id,version,payload_json,payload_hash,source_kind,creator_profile_id|created_at
local_operation_records|-|-|id,created_at,actor_id,action,target_type,target_id,target_version_after
local_personal_prompt_heads|prompt|current_revision,required_contract_version,latest_default_revision|profile_id,task_type,created_at,updated_at
local_personal_prompt_versions|prompt|revision,contract_version,based_default_revision,guidance_json,orphaned_guidance_json,action,rejected_default_revision|profile_id,task_type,created_at
local_profile|profile|id,display_name|singleton,created_at,updated_at
local_prompt_bundles|-|-|task_type,contract_version,default_revision,input_schema_json,output_schema_json,guidance_defaults_json,bundle_hash,created_at
local_reset_pending|-|-|singleton,request_id,verify_token,generation_hash,created_at
local_reset_receipts|-|-|request_id,generation_hash,summary_json,created_at
local_settings|profile|id,school_name,current_class_id,config_version,ui_theme,ui_theme_version|singleton,init_request_id,init_input_fingerprint,created_at,updated_at
local_snapshot_source|-|-|profile_id,snapshot_id,family_id,change_seq,source_state,parent_snapshot_id,parent_package_sha256,created_at
local_term_name_changes|profile|id,term_id,old_name,new_name,update_existing_documents,config_version,changed_at|-
local_terms|profile|id,name,start_date,end_date,current_calendar_revision_id|created_at,updated_at
local_todo_operations|-|-|profile_id,request_id,action,todo_id,input_fingerprint,result_json,created_at
local_todo_sync_links|-|-|profile_id,todo_id,server_url,username,list_href,remote_uid,remote_href,remote_etag,pushed_state,remote_missing,created_at,updated_at
local_todo_sync_operations|-|-|profile_id,request_id,action,input_fingerprint,result_json,created_at
local_todo_sync_settings|-|-|profile_id,enabled,server_url,username,list_href,list_name,setting_version,last_sync_at,last_result,created_at,updated_at
local_todos|todo|id,profile_id,title,due_date,completed,version,archived_at|created_at,updated_at
local_weekly_export_attempts|-|-|id,profile_id,snapshot_id,token_id,export_id_hash,filename_fingerprint,status,result_hash,byte_size,started_at,ended_at,created_at
local_weekly_export_snapshots|-|-|id,profile_id,launch_id,session_scope_hash,manifest_json,manifest_hash,created_at,expires_at
local_weekly_export_tokens|-|-|id,snapshot_id,profile_id,token_hash,expires_at,consumed_at,parent_attempt_id,created_at
local_weekly_plan_ai_adoption|weekly_plan|id,profile_id,source_kind,weekly_plan_id,draft_id,draft_version,candidate_id,target_key,before_hash,after_hash|operation_id,created_at
local_weekly_plan_confirmations|weekly_plan|id,weekly_plan_id,version,draft_id,draft_version,schema_version,snapshot_json,snapshot_hash,facts_json,facts_hash,note,confirmed_by,confirmed_at|-
local_weekly_plan_contents|weekly_plan|id,weekly_plan_id,version,schema_version,content_json,content_hash,editor_profile_id|created_at
local_weekly_plan_operations|-|-|id,profile_id,request_id,weekly_plan_id,action,input_fingerprint,result_draft_id,result_draft_version,result_confirmed_id,result_confirmed_version,result_snapshot_id,result_token_id,launch_id,session_scope_hash,result_json,created_at
local_weekly_plans|weekly_plan|id,profile_id,class_id,term_id,week_anchor_date,week_number_snapshot,term_start_date,term_end_date,calendar_revision_id,header_json,header_hash,current_draft_id,current_draft_version,current_confirmed_id,current_confirmed_version|created_at,updated_at
"""


@dataclass(frozen=True)
class TableSpec:
    table: str
    module: str | None
    business_columns: tuple[str, ...]
    technical_columns: tuple[str, ...]
    projection_columns: tuple[str, ...]


def _split_columns(raw: str) -> tuple[str, ...]:
    if raw == "-":
        return ()
    return tuple(part for part in raw.split(",") if part)


def _projection_columns(
    table: str, business_columns: tuple[str, ...]
) -> tuple[str, ...]:
    if table == "local_desktop_preferences":
        # Defaults are equivalent to the absent row; profile_id is the row key.
        return tuple(
            column
            for column in business_columns
            if column != "profile_id"
        )
    if table == "local_feedback_history":
        # Server receipt time is transport metadata, not a visible business edit.
        return tuple(
            column for column in business_columns if column != "received_at"
        )
    if table == "local_todos":
        # version increments on same-value updates; identity/content fields decide.
        return tuple(column for column in business_columns if column != "version")
    if table == "local_ai_attempts":
        # dispatch_marked_at alone is a lease/timing marker, not a result.
        return tuple(
            column
            for column in business_columns
            if column != "dispatch_marked_at"
        )
    return business_columns


def _build_catalog() -> dict[str, TableSpec]:
    specs: dict[str, TableSpec] = {}
    for line in _CATALOG_TEXT.splitlines():
        if not line.strip():
            continue
        table, module, business, technical = line.split("|")
        business_columns = _split_columns(business)
        technical_columns = _split_columns(technical)
        if module == "-":
            module = None
        if module is None and business_columns:
            raise AssertionError(f"business table without module: {table}")
        columns = business_columns + technical_columns
        if len(set(columns)) != len(columns):
            raise AssertionError(f"duplicate columns in catalog: {table}")
        specs[table] = TableSpec(
            table=table,
            module=module,
            business_columns=business_columns,
            technical_columns=technical_columns,
            projection_columns=_projection_columns(table, business_columns),
        )
    if len(specs) != 75:
        raise AssertionError(f"expected 75 catalog tables, got {len(specs)}")
    total_columns = sum(
        len(spec.business_columns) + len(spec.technical_columns)
        for spec in specs.values()
    )
    if total_columns != 733:
        raise AssertionError(f"expected 733 catalog columns, got {total_columns}")
    return specs


TABLE_SPECS = _build_catalog()
KNOWN_TABLES = frozenset(TABLE_SPECS)
BUSINESS_TABLES = frozenset(
    table
    for table, spec in TABLE_SPECS.items()
    if spec.module is not None and spec.projection_columns
)
TABLE_MODULES = {
    table: spec.module for table, spec in TABLE_SPECS.items() if spec.module
}
BUSINESS_COLUMNS = {
    table: spec.business_columns
    for table, spec in TABLE_SPECS.items()
    if spec.module is not None
}
TECHNICAL_COLUMNS = {
    table: spec.technical_columns for table, spec in TABLE_SPECS.items()
}
PROJECTION_COLUMNS = {
    table: spec.projection_columns
    for table, spec in TABLE_SPECS.items()
    if table in BUSINESS_TABLES
}

# Three managed resource classes are represented by their registered DB rows
# and content-hash/relative-path columns; orphan files alone do not count.
RESOURCE_DOMAINS = {
    "observation_original": {
        "module": "observation",
        "tables": (
            "local_observation_assets",
            "local_observation_draft_photos",
            "local_observation_version_photos",
            "local_observation_ai_input_photos",
        ),
    },
    "observation_derivative": {
        "module": "observation",
        "tables": ("local_observation_asset_derivatives",),
    },
    "listening_original": {
        "module": "listening",
        "tables": (
            "local_listening_assets",
            "local_listening_photo_groups",
        ),
    },
}

_DEFAULT_PREFERENCES_VALUES = (5, 15, 0, "unset", 0)
_EMPTY_EQUIVALENTS: dict[str, str] = {}


def _digest_values(domain: str, table: str, values: tuple[Any, ...]) -> str:
    digest = hashlib.sha256()
    digest.update(domain.encode("utf-8"))
    digest.update(b"\0")
    digest.update(table.encode("utf-8"))
    for value in values:
        if value is None:
            token = b"N"
        elif isinstance(value, bool):
            token = b"B1" if value else b"B0"
        elif isinstance(value, int):
            token = b"I" + str(value).encode("ascii")
        elif isinstance(value, float):
            token = b"F" + struct.pack(">d", value)
        elif isinstance(value, str):
            token = b"S" + value.encode("utf-8")
        elif isinstance(value, (bytes, bytearray, memoryview)):
            token = b"X" + bytes(value)
        else:
            token = b"O" + repr(value).encode("utf-8")
        digest.update(b"\0")
        digest.update(len(token).to_bytes(8, "big"))
        digest.update(token)
    return digest.hexdigest()


def _inactive_digest(table: str) -> str:
    return _digest_values("inactive", table, ())


def _config_projection(
    protocol_id: Any, base_url: Any, model: Any
) -> str:
    # Effective selected AI configuration: history version rows, credential
    # rotation/clearing and blocked-state diagnostics are not visible edits.
    return _digest_values(
        "semantic_config",
        "local_ai_state",
        (protocol_id, base_url, model),
    )


def _projection_udf(table: str, *values: Any) -> str:
    if table in ("local_ai_config_versions", "local_ai_state"):
        # Effective selected configuration is compared from real outer
        # transaction start/end state (cross-table protocol/base_url/model),
        # so these two table triggers are intentionally semantic-inert.
        return _inactive_digest(table)
    columns = PROJECTION_COLUMNS.get(table)
    if columns is None or len(values) != len(columns):
        raise ValueError(f"invalid projection call for {table}")
    mutable = tuple(values)
    if table in ("local_ai_executions", "local_ai_attempts"):
        state = mutable[0] if mutable else None
        if state in ("pending", "claimed", "retry_wait"):
            return _inactive_digest(table)
    elif table == "local_ai_tasks":
        status_index = columns.index("status")
        status = mutable[status_index]
        if status in ("pending", "claimed", "retry_wait"):
            normalized = list(mutable)
            normalized[status_index] = "pending"
            # The queued/lease states share one semantic waiting state; a
            # retry reason only becomes a new fact with an actual outcome.
            normalized[columns.index("reason")] = None
            mutable = tuple(normalized)
    elif table == "local_observation_restores":
        index = columns.index("changed")
        if mutable[index] in (0, False):
            return _inactive_digest(table)
    return _digest_values("projection", table, mutable)


def _key_udf(table: str, *values: Any) -> str:
    if table not in KNOWN_TABLES:
        raise ValueError(f"unknown table for key: {table}")
    return _digest_values("key", table, tuple(values))


# Compute the absent-row equivalent for desktop preferences after functions.
_EMPTY_EQUIVALENTS["local_desktop_preferences"] = _digest_values(
    "projection",
    "local_desktop_preferences",
    _DEFAULT_PREFERENCES_VALUES,
)
_EMPTY_EQUIVALENTS["local_ai_config_versions"] = _inactive_digest(
    "local_ai_config_versions"
)
_EMPTY_EQUIVALENTS["local_ai_state"] = _inactive_digest(
    "local_ai_state"
)
_EMPTY_EQUIVALENTS["local_ai_executions"] = _inactive_digest(
    "local_ai_executions"
)
_EMPTY_EQUIVALENTS["local_ai_attempts"] = _inactive_digest(
    "local_ai_attempts"
)
_EMPTY_EQUIVALENTS["local_observation_restores"] = _inactive_digest(
    "local_observation_restores"
)

_CAPTURE_LOCK = threading.RLock()
_CAPTURED_CONNECTIONS: dict[int, sqlite3.Connection] = {}
# Registered outer write transaction token per captured physical connection.
# A business write is accepted only while the owning transaction token is set
# and SQLite is inside its real write transaction.
_CONNECTION_OWNERS: dict[int, object] = {}
_CAPTURE_EXPECTED_SQL: dict[int, dict[tuple[str, str], str]] = {}
_MIGRATION_ENGINE_FLAG = "_wd1_bc_installed"
_CONFIG_BASELINE_KEY = "_wd1_bc_ai_config_baseline"
_CONFIG_UNAVAILABLE = object()
_INTERNAL_CAPTURE_MODIFY = threading.local()
_VACUUM_OPERATION = threading.local()
_VACUUM_STATEMENT_RE = re.compile(r"^\s*VACUUM\b", re.IGNORECASE)


def _vacuum_operation_active(raw: sqlite3.Connection) -> bool:
    return id(raw) in getattr(_VACUUM_OPERATION, "connections", ())


def _update_vacuum_operation(
    raw: sqlite3.Connection, statement: str, active: bool
) -> None:
    connections = getattr(_VACUUM_OPERATION, "connections", None)
    if connections is None:
        connections = set()
        _VACUUM_OPERATION.connections = connections
    if active and statement and _VACUUM_STATEMENT_RE.match(statement):
        connections.add(id(raw))
    else:
        connections.discard(id(raw))


@contextmanager
def _internal_capture_ops():
    """Allow only in-process capture maintenance to modify managed TEMP objects."""
    previous = bool(getattr(_INTERNAL_CAPTURE_MODIFY, "active", False))
    _INTERNAL_CAPTURE_MODIFY.active = True
    try:
        yield
    finally:
        _INTERNAL_CAPTURE_MODIFY.active = previous


def _internal_capture_active() -> bool:
    return bool(getattr(_INTERNAL_CAPTURE_MODIFY, "active", False))


def _capture_sql_digest(sql: str) -> str:
    normalized = " ".join(str(sql or "").split())
    # SQLite stores TEMP-schema objects in sqlite_temp_master without the
    # explicit TEMP keyword; normalize both sides identically.
    if normalized[:13].upper() == "CREATE TEMP T":
        normalized = "CREATE T" + normalized[13:]
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _read_effective_config(raw: sqlite3.Connection) -> object:
    """Read the selected effective AI config via its pointer join (no scan)."""
    cursor = raw.cursor()
    try:
        row = cursor.execute(
            "SELECT v.protocol_id, v.base_url, v.model "
            "FROM local_profile AS p "
            "LEFT JOIN local_ai_state AS s ON s.profile_id = p.id "
            "LEFT JOIN local_ai_config_versions AS v "
            "  ON v.profile_id = s.profile_id "
            " AND v.version = s.current_config_version "
            "WHERE p.singleton = 1 LIMIT 1"
        ).fetchone()
    except sqlite3.Error as exc:
        if "no such table" in str(exc).lower():
            return _CONFIG_UNAVAILABLE
        from app.local import continuity as continuity_module

        raise continuity_module.ContinuityStateError(
            "AI配置有效值读取失败"
        ) from exc
    finally:
        cursor.close()
    if row is None:
        return _config_projection(None, None, None)
    return _config_projection(row[0], row[1], row[2])


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _quote_sql_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _raw_connection(connection_or_session: Any) -> sqlite3.Connection | None:
    raw = connection_or_session
    if isinstance(connection_or_session, Session):
        try:
            compiled = connection_or_session.connection()
        except Exception:  # noqa: BLE001 - no active connection
            return None
        raw = compiled
    if isinstance(raw, sqlite3.Connection):
        return raw
    wrapped = getattr(raw, "connection", None)
    if wrapped is None:
        return None
    driver = getattr(wrapped, "driver_connection", None)
    if isinstance(driver, sqlite3.Connection):
        return driver
    if isinstance(wrapped, sqlite3.Connection):
        return wrapped
    return None


def _projection_expressions(
    table: str, spec: TableSpec, prefix: str
) -> tuple[str, ...]:
    return tuple(
        f"{prefix}.{_quote_ident(column)}"
        for column in spec.projection_columns
    )


def _build_insert_trigger(table: str, spec: TableSpec) -> str:
    projection = ", ".join(_projection_expressions(table, spec, "NEW"))
    return (
        f"CREATE TEMP TRIGGER {_quote_ident('_wd1_bc_i_' + table)} "
        f"AFTER INSERT ON {_quote_ident(table)} "
        f"WHEN (SELECT active FROM {_STATE_TABLE} WHERE id=1) = 1 BEGIN "
        f"INSERT INTO {_JOURNAL_TABLE} "
        "(table_name, row_key, old_digest, new_digest) "
        f"VALUES ({_quote_sql_string(table)}, "
        f"wd1_bc_key({_quote_sql_string(table)}, "
        + ", ".join(
            f"NEW.{_quote_ident(column)}" for column in spec.pk_columns
        )
        + f"), NULL, wd1_bc_projection({_quote_sql_string(table)}, {projection})); "
        "END"
    )


def _build_delete_trigger(table: str, spec: TableSpec) -> str:
    projection = ", ".join(_projection_expressions(table, spec, "OLD"))
    return (
        f"CREATE TEMP TRIGGER {_quote_ident('_wd1_bc_d_' + table)} "
        f"AFTER DELETE ON {_quote_ident(table)} "
        f"WHEN (SELECT active FROM {_STATE_TABLE} WHERE id=1) = 1 BEGIN "
        f"INSERT INTO {_JOURNAL_TABLE} "
        "(table_name, row_key, old_digest, new_digest) "
        f"VALUES ({_quote_sql_string(table)}, "
        f"wd1_bc_key({_quote_sql_string(table)}, "
        + ", ".join(
            f"OLD.{_quote_ident(column)}" for column in spec.pk_columns
        )
        + f"), wd1_bc_projection({_quote_sql_string(table)}, {projection}), NULL); "
        "END"
    )


def _build_update_trigger(table: str, spec: TableSpec) -> str:
    columns = sorted(
        set(spec.projection_columns) | set(spec.pk_columns)
    )
    column_list = ", ".join(_quote_ident(column) for column in columns)
    projection_old = ", ".join(_projection_expressions(table, spec, "OLD"))
    projection_new = ", ".join(_projection_expressions(table, spec, "NEW"))
    key_old = ", ".join(
        f"OLD.{_quote_ident(column)}" for column in spec.pk_columns
    )
    key_new = ", ".join(
        f"NEW.{_quote_ident(column)}" for column in spec.pk_columns
    )
    table_literal = _quote_sql_string(table)
    computed = (
        f"SELECT wd1_bc_key({table_literal}, {key_old}) AS ok, "
        f"wd1_bc_key({table_literal}, {key_new}) AS nk, "
        f"wd1_bc_projection({table_literal}, {projection_old}) AS op, "
        f"wd1_bc_projection({table_literal}, {projection_new}) AS np"
    )
    body = (
        f"INSERT INTO {_JOURNAL_TABLE} "
        "(table_name, row_key, old_digest, new_digest) "
        f"SELECT {table_literal}, k.ok, k.op, k.np FROM ({computed}) AS k "
        "WHERE k.ok = k.nk AND k.op IS NOT k.np; "
        f"INSERT INTO {_JOURNAL_TABLE} "
        "(table_name, row_key, old_digest, new_digest) "
        f"SELECT {table_literal}, k.ok, k.op, NULL FROM ({computed}) AS k "
        "WHERE k.ok IS NOT k.nk; "
        f"INSERT INTO {_JOURNAL_TABLE} "
        "(table_name, row_key, old_digest, new_digest) "
        f"SELECT {table_literal}, k.nk, NULL, k.np FROM ({computed}) AS k "
        "WHERE k.ok IS NOT k.nk;"
    )
    return (
        f"CREATE TEMP TRIGGER {_quote_ident('_wd1_bc_u_' + table)} "
        f"AFTER UPDATE OF {column_list} ON {_quote_ident(table)} "
        f"WHEN (SELECT active FROM {_STATE_TABLE} WHERE id=1) = 1 "
        f"BEGIN {body} END"
    )


def _drop_capture_temp_objects(connection: sqlite3.Connection) -> None:
    """Remove any transient capture objects (failed/forgotten setup only)."""
    with _internal_capture_ops():
        cursor = connection.cursor()
        try:
            triggers = [
                row[0]
                for row in cursor.execute(
                    "SELECT name FROM sqlite_temp_master WHERE type='trigger' "
                    "AND name LIKE '_wd1_bc_%'"
                ).fetchall()
            ]
            for name in triggers:
                cursor.execute(f"DROP TRIGGER IF EXISTS temp.{_quote_ident(name)}")
            tables = [
                row[0]
                for row in cursor.execute(
                    "SELECT name FROM sqlite_temp_master WHERE type='table' "
                    "AND name IN (?, ?)",
                    (_STATE_TABLE, _JOURNAL_TABLE),
                ).fetchall()
            ]
            for name in tables:
                cursor.execute(f"DROP TABLE IF EXISTS temp.{_quote_ident(name)}")
        finally:
            cursor.close()


def _capture_state_registered(raw: sqlite3.Connection) -> bool:
    return _CAPTURED_CONNECTIONS.get(id(raw)) is raw


def install_connection_capture(connection: sqlite3.Connection) -> bool:
    """Install TEMP capture objects on one DBAPI connection when schema ready."""
    if not isinstance(connection, sqlite3.Connection):
        return False
    with _CAPTURE_LOCK:
        if _capture_state_registered(connection):
            return True
        _CAPTURED_CONNECTIONS.pop(id(connection), None)
        _CONNECTION_OWNERS.pop(id(connection), None)
        _CAPTURE_EXPECTED_SQL.pop(id(connection), None)
    try:
        connection.set_authorizer(None)
    except sqlite3.Error:
        pass
    cursor = connection.cursor()
    try:
        tables = {
            row[0]
            for row in cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        if CONTINUITY_TABLE not in tables:
            return False
        # A prior failed/forgotten installation must be rebuilt completely
        # rather than trusting partially-created TEMP objects.
        cursor.close()
        _drop_capture_temp_objects(connection)
        cursor = connection.cursor()
        cursor.execute("PRAGMA temp_store=MEMORY")
        cursor.execute("PRAGMA recursive_triggers=ON")
        state_sql = (
            f"CREATE TEMP TABLE {_STATE_TABLE} ("
            "id INTEGER PRIMARY KEY CHECK(id = 1), "
            "active INTEGER NOT NULL)"
        )
        cursor.execute(state_sql)
        cursor.execute(
            f"INSERT INTO {_STATE_TABLE} (id, active) VALUES (1, 1)"
        )
        journal_sql = (
            f"CREATE TEMP TABLE {_JOURNAL_TABLE} ("
            "seq INTEGER PRIMARY KEY, "
            "table_name TEXT NOT NULL, "
            "row_key TEXT NOT NULL, "
            "old_digest TEXT, "
            "new_digest TEXT)"
        )
        cursor.execute(journal_sql)
        expected_sql: dict[tuple[str, str], str] = {
            ("table", _STATE_TABLE): _capture_sql_digest(state_sql),
            ("table", _JOURNAL_TABLE): _capture_sql_digest(journal_sql),
        }
        connection.create_function(
            "wd1_bc_projection", -1, _projection_udf, deterministic=True
        )
        connection.create_function(
            "wd1_bc_key", -1, _key_udf, deterministic=True
        )
        for table in sorted(BUSINESS_TABLES):
            if table not in tables:
                continue
            spec = TABLE_SPECS[table]
            info = cursor.execute(
                f"PRAGMA table_info({_quote_ident(table)})"
            ).fetchall()
            actual_columns = {row[1] for row in info}
            pk_columns = tuple(
                row[1]
                for row in sorted(
                    (row for row in info if int(row[5]) > 0),
                    key=lambda row: int(row[5]),
                )
            )
            if not pk_columns:
                pk_columns = ("rowid",)
                if "rowid" in actual_columns:
                    raise RuntimeError(
                        f"table without explicit PK has rowid column: {table}"
                    )
            needed = set(spec.projection_columns) | {
                column for column in pk_columns if column != "rowid"
            }
            if not needed <= actual_columns:
                missing = sorted(needed - actual_columns)
                raise RuntimeError(
                    f"business capture missing columns for {table}: {missing}"
                )
            # pk columns are carried on a local view object for trigger builders.
            trigger_spec = _TriggerSpec(spec, pk_columns)
            for prefix, builder in (
                ("_wd1_bc_i_", _build_insert_trigger),
                ("_wd1_bc_u_", _build_update_trigger),
                ("_wd1_bc_d_", _build_delete_trigger),
            ):
                trigger_sql = builder(table, trigger_spec)
                cursor.execute(trigger_sql)
                expected_sql[("trigger", prefix + table)] = _capture_sql_digest(
                    trigger_sql
                )
        connection.set_authorizer(_make_authorizer(connection))
        with _CAPTURE_LOCK:
            _CAPTURED_CONNECTIONS[id(connection)] = connection
            _CONNECTION_OWNERS.pop(id(connection), None)
            _CAPTURE_EXPECTED_SQL[id(connection)] = expected_sql
        return True
    except BaseException:
        try:
            connection.set_authorizer(None)
            _drop_capture_temp_objects(connection)
        except BaseException:
            pass
        with _CAPTURE_LOCK:
            _CAPTURED_CONNECTIONS.pop(id(connection), None)
            _CONNECTION_OWNERS.pop(id(connection), None)
            _CAPTURE_EXPECTED_SQL.pop(id(connection), None)
        raise
    finally:
        try:
            cursor.close()
        except sqlite3.Error:
            pass


class _TriggerSpec:
    __slots__ = ("spec", "pk_columns")

    def __init__(self, spec: TableSpec, pk_columns: tuple[str, ...]):
        self.spec = spec
        self.pk_columns = pk_columns

    def __getattr__(self, name: str) -> Any:
        return getattr(self.spec, name)


_MANAGED_TEMP_TABLES = frozenset({_STATE_TABLE, _JOURNAL_TABLE})


def _managed_temp_name(name: str) -> bool:
    return bool(name) and (
        name in _MANAGED_TEMP_TABLES or name.startswith("_wd1_bc_")
    )


def _make_authorizer(raw: sqlite3.Connection):
    modify_actions = {
        sqlite3.SQLITE_INSERT,
        sqlite3.SQLITE_UPDATE,
        sqlite3.SQLITE_DELETE,
    }
    create_temp_actions = {
        sqlite3.SQLITE_CREATE_TEMP_TABLE,
        sqlite3.SQLITE_CREATE_TEMP_TRIGGER,
        sqlite3.SQLITE_CREATE_TEMP_VIEW,
        sqlite3.SQLITE_CREATE_TEMP_INDEX,
    }
    drop_actions = {
        sqlite3.SQLITE_DROP_TEMP_TABLE,
        sqlite3.SQLITE_DROP_TEMP_TRIGGER,
        sqlite3.SQLITE_DROP_TEMP_VIEW,
        sqlite3.SQLITE_DROP_TEMP_INDEX,
        sqlite3.SQLITE_DROP_TRIGGER,
        sqlite3.SQLITE_DROP_TABLE,
    }

    def authorizer(action, arg1, arg2, dbname, source):  # noqa: ANN001
        dbname_s = str(dbname or "").casefold()
        name1 = str(arg1 or "")
        name2 = str(arg2 or "")
        if action in modify_actions:
            table = name1
            # VACUUM copies rows into its private internal database using
            # INSERT/UPDATE/DELETE on ordinary tables.  That copy is not a
            # teacher edit and must not be blocked as an untracked write.
            if dbname_s.startswith("vacuum_") and _vacuum_operation_active(raw):
                return sqlite3.SQLITE_OK
            if dbname_s == "temp":
                if table in _MANAGED_TEMP_TABLES:
                    if _internal_capture_active():
                        return sqlite3.SQLITE_OK
                    source_s = str(source or "")
                    if source_s.startswith("_wd1_bc_"):
                        return sqlite3.SQLITE_OK
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            if table.startswith("sqlite_"):
                return sqlite3.SQLITE_OK
            if table not in KNOWN_TABLES:
                return sqlite3.SQLITE_DENY
            if table in BUSINESS_TABLES:
                if not _capture_state_registered(raw):
                    return sqlite3.SQLITE_DENY
                if _CONNECTION_OWNERS.get(id(raw)) is None:
                    return sqlite3.SQLITE_DENY
                try:
                    in_transaction = bool(raw.in_transaction)
                except sqlite3.Error:
                    in_transaction = False
                if not in_transaction:
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        if action in create_temp_actions:
            if _managed_temp_name(name1) or _managed_temp_name(name2):
                if _internal_capture_active():
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        if action in drop_actions:
            if _internal_capture_active():
                return sqlite3.SQLITE_OK
            if dbname_s == "temp" and (
                _managed_temp_name(name1) or _managed_temp_name(name2)
            ):
                return sqlite3.SQLITE_DENY
            if action in (
                sqlite3.SQLITE_DROP_TEMP_TABLE,
                sqlite3.SQLITE_DROP_TEMP_TRIGGER,
            ) and (_managed_temp_name(name1) or _managed_temp_name(name2)):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
            # VACUUM attaches its private database internally.  A user-attached
            # schema could otherwise impersonate that name or bypass the
            # managed-table checks above.
            if _internal_capture_active() or _vacuum_operation_active(raw):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_ALTER_TABLE:
            if not _internal_capture_active() and (
                name1 in _MANAGED_TEMP_TABLES
                or name2 in _MANAGED_TEMP_TABLES
                or name1.startswith("_wd1_bc_")
                or name2.startswith("_wd1_bc_")
            ):
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    return authorizer


def capture_archive_present(connection_or_session: Any) -> bool:
    """Whether this connection's database has the continuity schema table."""
    raw = _raw_connection(connection_or_session)
    if raw is None:
        return True
    cursor = raw.cursor()
    try:
        row = cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (CONTINUITY_TABLE,),
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return True
    finally:
        cursor.close()


def forget_connection_capture(connection: sqlite3.Connection) -> None:
    with _CAPTURE_LOCK:
        _CAPTURED_CONNECTIONS.pop(id(connection), None)
        _CONNECTION_OWNERS.pop(id(connection), None)
        _CAPTURE_EXPECTED_SQL.pop(id(connection), None)


def _reset_connection_capture(raw: sqlite3.Connection) -> bool:
    if not _capture_state_registered(raw):
        return False
    if raw.in_transaction:
        raise sqlite3.OperationalError("capture reset during active transaction")
    with _internal_capture_ops():
        cursor = raw.cursor()
        try:
            cursor.execute(f"DELETE FROM {_JOURNAL_TABLE}")
            cursor.execute(f"UPDATE {_STATE_TABLE} SET active = 1 WHERE id = 1")
        finally:
            cursor.close()
    _verify_capture_integrity(raw)
    with _CAPTURE_LOCK:
        _CONNECTION_OWNERS.pop(id(raw), None)
    raw.set_authorizer(_make_authorizer(raw))
    return True


def _verify_capture_integrity(raw: sqlite3.Connection) -> None:
    expected = _CAPTURE_EXPECTED_SQL.get(id(raw))
    if not expected:
        from app.local import continuity as continuity_module

        raise continuity_module.ContinuityStateError("连续性捕获对象未登记")
    cursor = raw.cursor()
    try:
        rows = cursor.execute(
            "SELECT type, name, sql FROM sqlite_temp_master "
            "WHERE type IN ('table', 'trigger')"
        ).fetchall()
    except sqlite3.Error as exc:
        from app.local import continuity as continuity_module

        raise continuity_module.ContinuityStateError(
            "连续性捕获对象无法核对"
        ) from exc
    finally:
        cursor.close()
    actual: dict[tuple[str, str], str] = {}
    for kind, name, sql in rows:
        if sql is not None:
            actual[(str(kind), str(name))] = _capture_sql_digest(str(sql))
    for key, digest in expected.items():
        if actual.get(key) != digest:
            from app.local import continuity as continuity_module

            raise continuity_module.ContinuityStateError(
                "连续性捕获对象缺失或被改写"
            )


_DML_RE = re.compile(
    r"^\s*(?:"
    r"INSERT(?:\s+OR\s+\w+)?\s+INTO|REPLACE\s+INTO|"
    r"UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM"
    r")\s+(?:(?:main|temp)\s*\.\s*)?"
    r"(?:\"([^\"]+)\"|`([^`]+)`|\[([^\]]+)\]|([A-Za-z_][A-Za-z0-9_]*))",
    re.IGNORECASE | re.DOTALL,
)


def _statement_table(statement: str) -> str | None:
    match = _DML_RE.match(statement or "")
    if match is None:
        return None
    for group in match.groups():
        if group:
            return group
    return None


def _guard_statement(raw: sqlite3.Connection, statement: str) -> None:
    if not _capture_state_registered(raw):
        return
    table = _statement_table(statement)
    if table is None:
        return
    if table not in KNOWN_TABLES:
        if not table.startswith("sqlite_"):
            from app.local import continuity as continuity_module

            raise continuity_module.ContinuityStateError(
                "业务连续性捕获未覆盖的数据表写入"
            )
        return
    if table in BUSINESS_TABLES:
        if (
            _CONNECTION_OWNERS.get(id(raw)) is None
            or not raw.in_transaction
        ):
            from app.local import continuity as continuity_module

            raise continuity_module.ContinuityTransactionRequired()


def install_engine(engine) -> None:  # noqa: ANN001
    """Attach capture setup and guard listeners to a local SQLAlchemy engine."""
    if getattr(engine, _MIGRATION_ENGINE_FLAG, False):
        return
    setattr(engine, _MIGRATION_ENGINE_FLAG, True)

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, _record):  # noqa: ANN001
        install_connection_capture(dbapi_connection)

    @event.listens_for(engine, "close")
    def _on_close(dbapi_connection, _record):  # noqa: ANN001
        if isinstance(dbapi_connection, sqlite3.Connection):
            _update_vacuum_operation(dbapi_connection, "", False)
        forget_connection_capture(dbapi_connection)

    @event.listens_for(engine, "checkout")
    def _on_checkout(
        dbapi_connection, _connection_record, _connection_proxy
    ):  # noqa: ANN001
        if not isinstance(dbapi_connection, sqlite3.Connection):
            return
        try:
            if not _capture_state_registered(dbapi_connection):
                install_connection_capture(dbapi_connection)
                return
            _reset_connection_capture(dbapi_connection)
        except sqlite3.Error as exc:
            from app.local import continuity as continuity_module

            raise continuity_module.ContinuityStateError(
                "连续性捕获清理失败"
            ) from exc

    @event.listens_for(engine, "checkin")
    def _on_checkin(dbapi_connection, _record):  # noqa: ANN001
        if not isinstance(dbapi_connection, sqlite3.Connection):
            return
        if not _capture_state_registered(dbapi_connection):
            return
        try:
            if dbapi_connection.in_transaction:
                dbapi_connection.rollback()
            _reset_connection_capture(dbapi_connection)
        except BaseException:
            # Never leave a partially reset connection with live TEMP
            # triggers/authorizer for the next borrower; next checkout will
            # rebuild capture from scratch.
            with _CAPTURE_LOCK:
                _CAPTURED_CONNECTIONS.pop(id(dbapi_connection), None)
                _CONNECTION_OWNERS.pop(id(dbapi_connection), None)
            try:
                dbapi_connection.set_authorizer(None)
            except sqlite3.Error:
                pass

    @event.listens_for(engine, "before_cursor_execute")
    def _before_cursor(
        conn, cursor, statement, parameters, context, executemany
    ):  # noqa: ANN001
        raw = _raw_connection(conn)
        if raw is not None:
            _update_vacuum_operation(raw, statement, True)
            _guard_statement(raw, statement)

    @event.listens_for(engine, "after_cursor_execute")
    def _after_cursor(
        conn, cursor, statement, parameters, context, executemany
    ):  # noqa: ANN001
        raw = _raw_connection(conn)
        if raw is not None:
            _update_vacuum_operation(raw, statement, False)

    @event.listens_for(engine, "handle_error")
    def _on_engine_error(context):  # noqa: ANN001
        try:
            raw = _raw_connection(getattr(context, "connection", None))
        except Exception:  # noqa: BLE001 - best effort cleanup
            raw = None
        if raw is not None:
            _update_vacuum_operation(raw, "", False)


def ensure_connection_capture(connection_or_session: Any) -> bool:
    raw = _raw_connection(connection_or_session)
    if raw is None:
        return False
    with _CAPTURE_LOCK:
        if _capture_state_registered(raw):
            return True
    return install_connection_capture(raw)


def _has_explicit(session: Session) -> bool:
    try:
        from app.local import continuity as continuity_module

        return continuity_module.has_explicit_write(session)
    except Exception:  # noqa: BLE001 - import/setup fallback
        return False


@event.listens_for(Session, "after_begin")
def _after_begin(session: Session, transaction, connection) -> None:  # noqa: ANN001
    if getattr(transaction, "nested", False):
        return
    raw = _raw_connection(connection)
    if raw is None:
        return
    if _capture_state_registered(raw):
        session.info["_wd1_bc_conn"] = raw
    elif install_connection_capture(raw):
        session.info["_wd1_bc_conn"] = raw


@event.listens_for(Session, "before_flush")
def _before_flush(session: Session, flush_context, instances) -> None:  # noqa: ANN001
    if _has_explicit(session):
        return
    raw = _raw_connection(session)
    if raw is None or not _capture_state_registered(raw):
        return
    from app.local import continuity as continuity_module

    for obj in list(session.new) + list(session.deleted) + list(session.dirty):
        table = getattr(obj.__class__, "__tablename__", None)
        if table is None:
            continue
        if table in BUSINESS_TABLES:
            raise continuity_module.ContinuityTransactionRequired()
        if table not in KNOWN_TABLES:
            raise continuity_module.ContinuityStateError(
                "业务连续性捕获未覆盖的数据表写入"
            )


@event.listens_for(Session, "after_transaction_end")
def _after_transaction_end(session: Session, transaction) -> None:  # noqa: ANN001
    if getattr(transaction, "parent", None) is not None:
        return
    # The SQLAlchemy transaction has already released its pooled connection.
    # Never touch the raw DBAPI connection here; pool checkin/checkout resets
    # capture while holding the connection, so a new borrower cannot be wiped.
    session.info.pop("_wd1_bc_conn", None)
    session.info.pop("_wd1_bc_owner", None)
    session.info.pop("_wd1_bc_suppressed", None)
    session.info.pop(_CONFIG_BASELINE_KEY, None)


def abort_explicit_transaction(session: Session) -> None:
    """Clear this session's capture ownership without touching released raw."""
    raw = session.info.pop("_wd1_bc_conn", None)
    token = session.info.pop("_wd1_bc_owner", None)
    session.info.pop("_wd1_bc_suppressed", None)
    session.info.pop(_CONFIG_BASELINE_KEY, None)
    if raw is None or token is None:
        return
    with _CAPTURE_LOCK:
        if (
            _capture_state_registered(raw)
            and _CONNECTION_OWNERS.get(id(raw)) is token
        ):
            _CONNECTION_OWNERS.pop(id(raw), None)


def begin_explicit_transaction(session: Session) -> bool:
    """Prepare and register the outer real write transaction's capture."""
    raw = _raw_connection(session)
    if raw is None:
        from app.local import continuity as continuity_module

        raise continuity_module.ContinuityStateError("连续性捕获连接不可用")
    if not _capture_state_registered(raw):
        if capture_archive_present(raw):
            from app.local import continuity as continuity_module

            raise continuity_module.ContinuityStateError(
                "连续性捕获不可用或缺失"
            )
        return False
    existing = session.info.get("_wd1_bc_owner")
    if existing is not None:
        if _CONNECTION_OWNERS.get(id(raw)) is existing:
            return True
        from app.local import continuity as continuity_module

        raise continuity_module.ContinuityStateError("连续性写事务归属不一致")
    if not raw.in_transaction:
        from app.local import continuity as continuity_module

        raise continuity_module.ContinuityStateError("未进入真实写事务")
    with _internal_capture_ops():
        cursor = raw.cursor()
        try:
            cursor.execute(f"DELETE FROM {_JOURNAL_TABLE}")
            cursor.execute(f"UPDATE {_STATE_TABLE} SET active = 1 WHERE id = 1")
            active = cursor.execute(
                f"SELECT active FROM {_STATE_TABLE} WHERE id = 1"
            ).fetchone()
        except sqlite3.Error as exc:
            from app.local import continuity as continuity_module

            raise continuity_module.ContinuityStateError(
                "连续性捕获初始化失败"
            ) from exc
        finally:
            cursor.close()
    if active is None or int(active[0]) != 1:
        from app.local import continuity as continuity_module

        raise continuity_module.ContinuityStateError("连续性捕获状态异常")
    baseline = _read_effective_config(raw)
    token = object()
    with _CAPTURE_LOCK:
        if not _capture_state_registered(raw):
            from app.local import continuity as continuity_module

            raise continuity_module.ContinuityStateError("连续性捕获不可用")
        _CONNECTION_OWNERS[id(raw)] = token
    session.info["_wd1_bc_conn"] = raw
    session.info["_wd1_bc_owner"] = token
    session.info[_CONFIG_BASELINE_KEY] = baseline
    session.info.pop("_wd1_bc_suppressed", None)
    return True


def suppress_capture(session: Session) -> None:
    """Suppress business capture for the current explicit transaction."""
    session.info["_wd1_bc_suppressed"] = True
    raw = session.info.get("_wd1_bc_conn") or _raw_connection(session)
    if raw is None:
        from app.local import continuity as continuity_module

        raise continuity_module.ContinuityStateError("连续性捕获连接不可用")
    if not _capture_state_registered(raw):
        if capture_archive_present(raw):
            from app.local import continuity as continuity_module

            raise continuity_module.ContinuityStateError("连续性捕获不可用")
        return
    owner = session.info.get("_wd1_bc_owner")
    if owner is None or _CONNECTION_OWNERS.get(id(raw)) is not owner:
        from app.local import continuity as continuity_module

        raise continuity_module.ContinuityStateError("连续性写事务未登记")
    session.info["_wd1_bc_conn"] = raw
    with _internal_capture_ops():
        cursor = raw.cursor()
        try:
            cursor.execute(f"UPDATE {_STATE_TABLE} SET active = 0 WHERE id = 1")
            cursor.execute(f"DELETE FROM {_JOURNAL_TABLE}")
        except sqlite3.Error as exc:
            from app.local import continuity as continuity_module

            raise continuity_module.ContinuityStateError(
                "连续性捕获抑制失败"
            ) from exc
        finally:
            cursor.close()


def is_suppressed(session: Session) -> bool:
    return bool(session.info.get("_wd1_bc_suppressed"))


def _journal_rows(
    session: Session,
) -> tuple[int, set[str], set[str]]:
    from app.local import continuity as continuity_module

    explicit = _has_explicit(session)
    raw = session.info.get("_wd1_bc_conn")
    owner = session.info.get("_wd1_bc_owner")
    if raw is None:
        raw = _raw_connection(session)
    if raw is None:
        if explicit:
            raise continuity_module.ContinuityStateError("连续性捕获不可用")
        return 0, set(), set()
    if not _capture_state_registered(raw):
        if capture_archive_present(raw):
            raise continuity_module.ContinuityStateError(
                "连续性捕获不可用或缺失"
            )
        return 0, set(), set()
    if explicit:
        if owner is None or _CONNECTION_OWNERS.get(id(raw)) is not owner:
            raise continuity_module.ContinuityStateError(
                "连续性写事务未登记或归属不一致"
            )
    elif owner is not None and _CONNECTION_OWNERS.get(id(raw)) is not owner:
        raise continuity_module.ContinuityStateError("连续性写事务归属不一致")
    _verify_capture_integrity(raw)
    try:
        cursor = raw.cursor()
        try:
            rows = cursor.execute(
                f"SELECT table_name, row_key, old_digest, new_digest "
                f"FROM {_JOURNAL_TABLE} ORDER BY seq"
            ).fetchall()
        finally:
            cursor.close()
    except sqlite3.Error as exc:
        raise continuity_module.ContinuityStateError(
            "连续性捕获日志不可读"
        ) from exc
    folded: dict[tuple[str, str], list[str | None]] = {}
    for table, row_key, old_digest, new_digest in rows:
        key = (str(table), str(row_key))
        slot = folded.get(key)
        if slot is None:
            folded[key] = [old_digest, new_digest]
        else:
            slot[1] = new_digest
    modules: set[str] = set()
    changed_tables: set[str] = set()
    for (table, _row_key), (origin, final) in folded.items():
        spec = TABLE_SPECS.get(table)
        if spec is None or spec.module is None:
            raise continuity_module.ContinuityStateError(
                "业务连续性捕获记录了未覆盖的数据表"
            )
        empty = _EMPTY_EQUIVALENTS.get(table)
        left = empty if origin is None else origin
        right = empty if final is None else final
        if left != right:
            modules.add(spec.module)
            changed_tables.add(table)
    baseline = session.info.get(_CONFIG_BASELINE_KEY, _CONFIG_UNAVAILABLE)
    if baseline is not _CONFIG_UNAVAILABLE:
        final_config = _read_effective_config(raw)
        if final_config is not _CONFIG_UNAVAILABLE and final_config != baseline:
            modules.add("ai")
            changed_tables.add("local_ai_state")
    return len(rows), modules, changed_tables


def captured_modules(session: Session) -> tuple[int, set[str], set[str]]:
    """Return (journal_event_count, changed_modules, changed_tables)."""
    return _journal_rows(session)


__all__ = [
    "BUSINESS_COLUMNS",
    "BUSINESS_TABLES",
    "CONTINUITY_TABLE",
    "KNOWN_TABLES",
    "PROJECTION_COLUMNS",
    "RESOURCE_DOMAINS",
    "TABLE_MODULES",
    "TABLE_SPECS",
    "TECHNICAL_COLUMNS",
    "abort_explicit_transaction",
    "begin_explicit_transaction",
    "capture_archive_present",
    "captured_modules",
    "ensure_connection_capture",
    "forget_connection_capture",
    "install_connection_capture",
    "install_engine",
    "is_suppressed",
    "suppress_capture",
]
