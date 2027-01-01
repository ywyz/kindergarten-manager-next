"""Pure offline snapshot lineage, descriptor and relation evaluation.

This module imports only the Python standard library and never touches the
network, filesystem packages, database, host, ledgers or UI.  External
continuity descriptors are discovery metadata only; relation decisions use
verified package facts (:class:`VerifiedPoint`) and never trust a descriptor by
itself.  All identifiers are opaque application-generated values and error
messages never echo untrusted descriptor content.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

DESCRIPTOR_VERSION = 1
DESCRIPTOR_SUFFIX = ".continuity.json"
DESCRIPTOR_KEYS = frozenset(
    {
        "version",
        "snapshot_id",
        "family_id",
        "device_id",
        "created_at",
        "package_name",
        "package_bytes",
        "package_sha256",
        "parents",
    }
)
PARENT_KEYS = frozenset({"snapshot_id", "package_sha256"})
MAX_DESCRIPTOR_BYTES = 16 * 1024
MAX_DESCRIPTOR_TOTAL_BYTES = 2 * 1024 * 1024
MAX_DESCRIPTORS = 200
MAX_VERIFIED_POINTS = 200
MAX_DISCOVERY_SECONDS = 30.0
MAX_PACKAGE_BYTES = 8 * 1024 * 1024 * 1024

IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
SNAPSHOT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PACKAGE_NAME_RE = re.compile(
    r"^kgm-backup-(\d{8}T\d{6}Z)-([0-9a-f]{32})\.kgmbackup$"
)
CREATED_AT_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)$"
)

CLASS_UNKNOWN = "unknown"
CLASS_COVERED = "covered"
CLASS_LOCAL_CHANGED = "local_changed"
CLASS_REMOTE_SUCCESSOR = "remote_successor"
CLASS_DIVERGED = "diverged"
CLASSIFICATIONS = frozenset(
    {
        CLASS_UNKNOWN,
        CLASS_COVERED,
        CLASS_LOCAL_CHANGED,
        CLASS_REMOTE_SUCCESSOR,
        CLASS_DIVERGED,
    }
)

SOURCE_STATES = frozenset({"unknown", "root", "parent"})


class ContinuityRelationError(ValueError):
    """Fail-closed relation/descriptor contract error without input echo."""

    def __init__(self, code: str, message: str | None = None):
        super().__init__(message or "快照关系输入不合法")
        self.code = code


class _DuplicateKey(ValueError):
    pass


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise ContinuityRelationError(code, message)


def _exact_int(value: object, *, minimum: int, maximum: int) -> bool:
    return (
        type(value) is int
        and minimum <= value <= maximum
    )


def _valid_snapshot_id(value: object) -> bool:
    return type(value) is str and bool(SNAPSHOT_ID_RE.fullmatch(value))


def _valid_sha256(value: object) -> bool:
    return type(value) is str and bool(SHA256_RE.fullmatch(value))


def _valid_identifier(value: object) -> bool:
    return type(value) is str and bool(IDENTIFIER_RE.fullmatch(value))


def _parse_created_at(value: object) -> datetime:
    if type(value) is not str or not CREATED_AT_RE.fullmatch(value):
        raise ContinuityRelationError(
            "DESCRIPTOR_CREATED_AT_INVALID", "快照说明时间不合法"
        )
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ContinuityRelationError(
            "DESCRIPTOR_CREATED_AT_INVALID", "快照说明时间不合法"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ContinuityRelationError(
            "DESCRIPTOR_CREATED_AT_INVALID", "快照说明时间必须为UTC"
        )
    return parsed.astimezone(timezone.utc)


def _validate_package_name(
    value: object, *, snapshot_id: object, created_at: object
) -> str:
    if type(value) is not str:
        raise ContinuityRelationError(
            "DESCRIPTOR_PACKAGE_NAME_INVALID", "快照包名不合法"
        )
    match = PACKAGE_NAME_RE.fullmatch(value)
    if match is None or not _valid_snapshot_id(snapshot_id):
        raise ContinuityRelationError(
            "DESCRIPTOR_PACKAGE_NAME_INVALID", "快照包名不合法"
        )
    parsed = _parse_created_at(created_at)
    expected_stamp = parsed.strftime("%Y%m%dT%H%M%SZ")
    if (
        match.group(1) != expected_stamp
        or match.group(2) != snapshot_id
    ):
        raise ContinuityRelationError(
            "DESCRIPTOR_PACKAGE_NAME_INVALID", "快照包名与时间或标识不匹配"
        )
    return value


def _validate_parent_pairs(
    parents: object, *, own_snapshot_id: str | None = None
) -> tuple["DescriptorParent", ...]:
    if isinstance(parents, (str, bytes)) or not isinstance(
        parents, (Sequence, tuple, list)
    ):
        raise ContinuityRelationError(
            "DESCRIPTOR_PARENT_INVALID", "快照来源父点列表不合法"
        )
    if len(parents) > 1:
        raise ContinuityRelationError(
            "DESCRIPTOR_PARENT_INVALID", "快照来源父点至多一个"
        )
    result: list[DescriptorParent] = []
    for item in parents:
        if isinstance(item, DescriptorParent):
            parent = item
        elif isinstance(item, Mapping):
            if set(item) != PARENT_KEYS:
                raise ContinuityRelationError(
                    "DESCRIPTOR_PARENT_INVALID", "快照来源父点字段不合法"
                )
            if not _valid_snapshot_id(item["snapshot_id"]) or not _valid_sha256(
                item["package_sha256"]
            ):
                raise ContinuityRelationError(
                    "DESCRIPTOR_PARENT_INVALID", "快照来源父点取值不合法"
                )
            parent = DescriptorParent(
                snapshot_id=item["snapshot_id"],
                package_sha256=item["package_sha256"],
            )
        else:
            raise ContinuityRelationError(
                "DESCRIPTOR_PARENT_INVALID", "快照来源父点类型不合法"
            )
        if own_snapshot_id is not None and parent.snapshot_id == own_snapshot_id:
            raise ContinuityRelationError(
                "DESCRIPTOR_PARENT_INVALID", "快照不得以自身为父点"
            )
        result.append(parent)
    return tuple(result)


@dataclass(frozen=True)
class DescriptorParent:
    snapshot_id: str
    package_sha256: str

    def __post_init__(self) -> None:
        _require(
            _valid_snapshot_id(self.snapshot_id)
            and _valid_sha256(self.package_sha256),
            "DESCRIPTOR_PARENT_INVALID",
            "快照来源父点取值不合法",
        )

    def as_dict(self) -> dict[str, str]:
        return {
            "snapshot_id": self.snapshot_id,
            "package_sha256": self.package_sha256,
        }


@dataclass(frozen=True)
class ContinuityDescriptor:
    snapshot_id: str
    family_id: str
    device_id: str
    created_at: str
    package_name: str
    package_bytes: int
    package_sha256: str
    parents: tuple[DescriptorParent, ...] = ()

    def __post_init__(self) -> None:
        if not _valid_snapshot_id(self.snapshot_id):
            raise ContinuityRelationError(
                "DESCRIPTOR_SNAPSHOT_ID_INVALID", "快照说明标识不合法"
            )
        if not _valid_identifier(self.family_id):
            raise ContinuityRelationError(
                "DESCRIPTOR_FAMILY_ID_INVALID", "快照说明档案标识不合法"
            )
        if not _valid_identifier(self.device_id):
            raise ContinuityRelationError(
                "DESCRIPTOR_DEVICE_ID_INVALID", "快照说明设备标识不合法"
            )
        _parse_created_at(self.created_at)
        _validate_package_name(
            self.package_name,
            snapshot_id=self.snapshot_id,
            created_at=self.created_at,
        )
        if not _exact_int(
            self.package_bytes, minimum=1, maximum=MAX_PACKAGE_BYTES
        ):
            raise ContinuityRelationError(
                "DESCRIPTOR_PACKAGE_BYTES_INVALID", "快照说明包大小不合法"
            )
        if not _valid_sha256(self.package_sha256):
            raise ContinuityRelationError(
                "DESCRIPTOR_PACKAGE_SHA_INVALID", "快照说明整包摘要不合法"
            )
        normalized = _validate_parent_pairs(
            self.parents, own_snapshot_id=self.snapshot_id
        )
        if normalized != self.parents:
            object.__setattr__(self, "parents", normalized)

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": DESCRIPTOR_VERSION,
            "snapshot_id": self.snapshot_id,
            "family_id": self.family_id,
            "device_id": self.device_id,
            "created_at": self.created_at,
            "package_name": self.package_name,
            "package_bytes": self.package_bytes,
            "package_sha256": self.package_sha256,
            "parents": [parent.as_dict() for parent in self.parents],
        }


def _no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKey()
        result[key] = value
    return result


def build_descriptor(
    *,
    snapshot_id: str,
    family_id: str,
    device_id: str,
    created_at: str,
    package_name: str,
    package_bytes: int,
    package_sha256: str,
    parents: Sequence[Mapping[str, str] | DescriptorParent] = (),
) -> ContinuityDescriptor:
    normalized_parents = _validate_parent_pairs(
        parents, own_snapshot_id=snapshot_id if _valid_snapshot_id(snapshot_id) else None
    )
    return ContinuityDescriptor(
        snapshot_id=snapshot_id,
        family_id=family_id,
        device_id=device_id,
        created_at=created_at,
        package_name=package_name,
        package_bytes=package_bytes,
        package_sha256=package_sha256,
        parents=normalized_parents,
    )


def serialize_descriptor(descriptor: ContinuityDescriptor) -> bytes:
    if not isinstance(descriptor, ContinuityDescriptor):
        raise ContinuityRelationError(
            "DESCRIPTOR_INVALID", "快照说明对象不合法"
        )
    raw = json.dumps(
        descriptor.as_dict(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(raw) > MAX_DESCRIPTOR_BYTES:
        raise ContinuityRelationError(
            "DESCRIPTOR_TOO_LARGE", "快照说明超过大小上限"
        )
    return raw


def parse_descriptor(
    raw: bytes | str, *, expected_package_name: str | None = None
) -> ContinuityDescriptor:
    if isinstance(raw, str):
        try:
            data = raw.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ContinuityRelationError(
                "DESCRIPTOR_INVALID", "快照说明编码不合法"
            ) from exc
    elif isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
    else:
        raise ContinuityRelationError(
            "DESCRIPTOR_INVALID", "快照说明类型不合法"
        )
    if len(data) > MAX_DESCRIPTOR_BYTES:
        raise ContinuityRelationError(
            "DESCRIPTOR_TOO_LARGE", "快照说明超过大小上限"
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ContinuityRelationError(
            "DESCRIPTOR_INVALID", "快照说明编码不合法"
        ) from exc
    try:
        payload = json.loads(text, object_pairs_hook=_no_duplicate_pairs)
    except _DuplicateKey as exc:
        raise ContinuityRelationError(
            "DESCRIPTOR_DUPLICATE_KEY", "快照说明含重复键"
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise ContinuityRelationError(
            "DESCRIPTOR_INVALID", "快照说明不是合法JSON"
        ) from exc
    if not isinstance(payload, dict):
        raise ContinuityRelationError(
            "DESCRIPTOR_INVALID", "快照说明根必须为对象"
        )
    if set(payload) != DESCRIPTOR_KEYS:
        raise ContinuityRelationError(
            "DESCRIPTOR_KEYS_INVALID", "快照说明字段集合不合法"
        )
    if type(payload["version"]) is not int or payload["version"] != 1:
        raise ContinuityRelationError(
            "DESCRIPTOR_VERSION_INVALID", "快照说明版本不合法"
        )
    parents_raw = payload["parents"]
    if not isinstance(parents_raw, list):
        raise ContinuityRelationError(
            "DESCRIPTOR_PARENT_INVALID", "快照来源父点列表不合法"
        )
    descriptor = ContinuityDescriptor(
        snapshot_id=payload["snapshot_id"],
        family_id=payload["family_id"],
        device_id=payload["device_id"],
        created_at=payload["created_at"],
        package_name=payload["package_name"],
        package_bytes=payload["package_bytes"],
        package_sha256=payload["package_sha256"],
        parents=_validate_parent_pairs(
            parents_raw, own_snapshot_id=payload["snapshot_id"]
        ),
    )
    if (
        expected_package_name is not None
        and descriptor.package_name != expected_package_name
    ):
        raise ContinuityRelationError(
            "DESCRIPTOR_PACKAGE_NAME_MISMATCH", "快照说明与原包名不匹配"
        )
    return descriptor


def descriptor_name(package_name: str) -> str:
    if (
        type(package_name) is not str
        or PACKAGE_NAME_RE.fullmatch(package_name) is None
    ):
        raise ContinuityRelationError(
            "DESCRIPTOR_PACKAGE_NAME_INVALID", "快照包名不合法"
        )
    return package_name + DESCRIPTOR_SUFFIX


@dataclass(frozen=True)
class VerifiedPoint:
    """Verified package facts read from the package's isolated database."""

    snapshot_id: str
    package_sha256: str
    package_bytes: int
    family_id: str
    change_seq: int
    created_at: str
    package_name: str
    source_state: str = "unknown"
    parent_snapshot_id: str | None = None
    parent_package_sha256: str | None = None

    def __post_init__(self) -> None:
        if not _valid_snapshot_id(self.snapshot_id):
            raise ContinuityRelationError(
                "POINT_SNAPSHOT_ID_INVALID", "快照标识不合法"
            )
        if not _valid_sha256(self.package_sha256):
            raise ContinuityRelationError(
                "POINT_PACKAGE_SHA_INVALID", "快照整包摘要不合法"
            )
        if not _exact_int(
            self.package_bytes, minimum=1, maximum=MAX_PACKAGE_BYTES
        ):
            raise ContinuityRelationError(
                "POINT_PACKAGE_BYTES_INVALID", "快照包大小不合法"
            )
        if not _valid_identifier(self.family_id):
            raise ContinuityRelationError(
                "POINT_FAMILY_ID_INVALID", "快照档案标识不合法"
            )
        if type(self.change_seq) is not int or self.change_seq < 0:
            raise ContinuityRelationError(
                "POINT_CHANGE_SEQ_INVALID", "快照序号不合法"
            )
        _parse_created_at(self.created_at)
        _validate_package_name(
            self.package_name,
            snapshot_id=self.snapshot_id,
            created_at=self.created_at,
        )
        if self.source_state not in SOURCE_STATES:
            raise ContinuityRelationError(
                "POINT_SOURCE_INVALID", "快照来源类型不合法"
            )
        if self.source_state == "parent":
            if (
                not _valid_snapshot_id(self.parent_snapshot_id)
                or not _valid_sha256(self.parent_package_sha256)
                or self.parent_snapshot_id == self.snapshot_id
            ):
                raise ContinuityRelationError(
                    "POINT_PARENT_INVALID", "快照父点声明不合法"
                )
        elif (
            self.parent_snapshot_id is not None
            or self.parent_package_sha256 is not None
        ):
            raise ContinuityRelationError(
                "POINT_PARENT_INVALID", "无父快照不得携带父点"
            )


@dataclass(frozen=True)
class DescriptorVerification:
    verified: bool
    reason: str | None = None


def verify_descriptor(
    descriptor: ContinuityDescriptor, point: VerifiedPoint
) -> DescriptorVerification:
    if not isinstance(descriptor, ContinuityDescriptor) or not isinstance(
        point, VerifiedPoint
    ):
        raise ContinuityRelationError(
            "VERIFY_INPUT_INVALID", "说明核对输入不合法"
        )
    if desc_identity_mismatch(descriptor, point):
        return DescriptorVerification(
            False, "SNAPSHOT_ID_OR_DIGEST_MISMATCH"
        )
    if descriptor.package_bytes != point.package_bytes:
        return DescriptorVerification(False, "PACKAGE_SIZE_MISMATCH")
    if descriptor.package_name != point.package_name:
        return DescriptorVerification(False, "PACKAGE_NAME_MISMATCH")
    if descriptor.family_id != point.family_id:
        return DescriptorVerification(False, "FAMILY_MISMATCH")
    if _parse_created_at(descriptor.created_at) != _parse_created_at(
        point.created_at
    ):
        return DescriptorVerification(False, "DESCRIPTOR_POINT_MISMATCH")
    if len(descriptor.parents) == 0:
        if point.source_state == "unknown":
            return DescriptorVerification(
                False, "SOURCE_NOT_CONFIRMED_ROOT"
            )
        if point.source_state == "parent":
            return DescriptorVerification(False, "PARENT_MISMATCH")
    else:
        parent = descriptor.parents[0]
        if (
            point.source_state != "parent"
            or parent.snapshot_id != point.parent_snapshot_id
            or parent.package_sha256 != point.parent_package_sha256
        ):
            return DescriptorVerification(False, "PARENT_MISMATCH")
    return DescriptorVerification(True, None)


def desc_identity_mismatch(
    descriptor: ContinuityDescriptor, point: VerifiedPoint
) -> bool:
    return (
        descriptor.snapshot_id != point.snapshot_id
        or descriptor.package_sha256 != point.package_sha256
    )


@dataclass(frozen=True)
class DiscoveredCandidate:
    filename: str
    package_name: str
    descriptor: ContinuityDescriptor
    verified: bool = False


@dataclass(frozen=True)
class DiscoveryReport:
    candidates: tuple[DiscoveredCandidate, ...] = ()
    rejected: tuple[dict[str, str], ...] = ()
    complete: bool = True
    reasons: tuple[str, ...] = ()
    total_bytes: int = 0


def discover_descriptors(
    entries: Mapping[str, bytes | str],
    *,
    visible_package_names: Sequence[str] | None = None,
    elapsed_seconds: float = 0.0,
    max_seconds: float = MAX_DISCOVERY_SECONDS,
) -> DiscoveryReport:
    """Parse bounded external descriptors only; never verifies a package."""
    if not isinstance(entries, Mapping):
        raise ContinuityRelationError(
            "DISCOVERY_INPUT_INVALID", "说明发现输入不合法"
        )
    if (
        isinstance(elapsed_seconds, bool)
        or not isinstance(elapsed_seconds, (int, float))
        or elapsed_seconds < 0
    ):
        raise ContinuityRelationError(
            "DISCOVERY_INPUT_INVALID", "说明发现耗时输入不合法"
        )
    if (
        isinstance(max_seconds, bool)
        or not isinstance(max_seconds, (int, float))
        or max_seconds <= 0
    ):
        raise ContinuityRelationError(
            "DISCOVERY_INPUT_INVALID", "说明发现预算输入不合法"
        )
    descriptor_entries: list[tuple[str, bytes | str]] = []
    for name, value in entries.items():
        if type(name) is not str:
            raise ContinuityRelationError(
                "DISCOVERY_INPUT_INVALID", "说明发现项目类型不合法"
            )
        if not name.endswith(DESCRIPTOR_SUFFIX):
            continue
        if not isinstance(value, (bytes, bytearray, str)):
            raise ContinuityRelationError(
                "DISCOVERY_INPUT_INVALID", "说明内容类型不合法"
            )
        descriptor_entries.append((name, value))

    def _size(value: bytes | str) -> int:
        if isinstance(value, str):
            return len(value.encode("utf-8"))
        return len(value)

    total_bytes = sum(_size(value) for _name, value in descriptor_entries)
    if elapsed_seconds >= max_seconds:
        return DiscoveryReport(
            candidates=(),
            rejected=(),
            complete=False,
            reasons=("DISCOVERY_TIME_LIMIT",),
            total_bytes=total_bytes,
        )
    reasons: list[str] = []
    if len(descriptor_entries) > MAX_DESCRIPTORS:
        reasons.append("DESCRIPTOR_COUNT_LIMIT")
    if total_bytes > MAX_DESCRIPTOR_TOTAL_BYTES:
        reasons.append("DESCRIPTOR_TOTAL_BYTES_LIMIT")
    if reasons:
        return DiscoveryReport(
            candidates=(),
            rejected=(),
            complete=False,
            reasons=tuple(reasons),
            total_bytes=total_bytes,
        )
    visible: set[str] | None = None
    if visible_package_names is not None:
        if isinstance(visible_package_names, (str, bytes)):
            raise ContinuityRelationError(
                "DISCOVERY_INPUT_INVALID", "可见包名集合不合法"
            )
        visible = {str(name) for name in visible_package_names}
    candidates: list[DiscoveredCandidate] = []
    rejected: list[dict[str, str]] = []
    for name, value in sorted(descriptor_entries, key=lambda item: item[0]):
        package_name = name[: -len(DESCRIPTOR_SUFFIX)]
        try:
            descriptor = parse_descriptor(
                value, expected_package_name=package_name
            )
        except ContinuityRelationError as exc:
            rejected.append({"filename": name, "reason": exc.code})
            continue
        if visible is not None and package_name not in visible:
            rejected.append({"filename": name, "reason": "ORPHAN_DESCRIPTOR"})
            continue
        candidates.append(
            DiscoveredCandidate(
                filename=name,
                package_name=package_name,
                descriptor=descriptor,
                verified=False,
            )
        )
    return DiscoveryReport(
        candidates=tuple(candidates),
        rejected=tuple(rejected),
        complete=True,
        reasons=(),
        total_bytes=total_bytes,
    )


def discovery_allows_auto_relation(report: DiscoveryReport) -> bool:
    """Only a complete, clean discovery may be handed to relation checks."""
    if not isinstance(report, DiscoveryReport):
        raise ContinuityRelationError(
            "DISCOVERY_INPUT_INVALID", "说明发现报告不合法"
        )
    return bool(report.complete and not report.rejected and not report.reasons)


@dataclass(frozen=True)
class RelationContext:
    local_change_seq: int
    covered_change_seq: int | None
    local_family_id: str
    base: VerifiedPoint | None
    remote_points: tuple[VerifiedPoint, ...]
    own_published: tuple[VerifiedPoint, ...] = ()
    scope_current: bool = True
    list_complete: bool = True
    pending_operation: str | None = None
    unsaved_input: bool = False
    seen_branch_ids: tuple[str, ...] = ()
    discovered_candidates: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.local_change_seq) is not int or self.local_change_seq < 0:
            raise ContinuityRelationError(
                "CONTEXT_LOCAL_N_INVALID", "本机序号不合法"
            )
        if self.covered_change_seq is not None and (
            type(self.covered_change_seq) is not int
            or self.covered_change_seq < 0
        ):
            raise ContinuityRelationError(
                "CONTEXT_COVERAGE_INVALID", "覆盖序号不合法"
            )
        if not _valid_identifier(self.local_family_id):
            raise ContinuityRelationError(
                "CONTEXT_FAMILY_INVALID", "本机档案标识不合法"
            )
        if self.base is not None and not isinstance(
            self.base, VerifiedPoint
        ):
            raise ContinuityRelationError(
                "CONTEXT_BASE_INVALID", "基准点必须为已核快照事实"
            )
        if isinstance(self.remote_points, (str, bytes)) or not isinstance(
            self.remote_points, Sequence
        ):
            raise ContinuityRelationError(
                "CONTEXT_POINTS_INVALID", "远端点集合不合法"
            )
        remote_points = tuple(self.remote_points)
        if any(not isinstance(point, VerifiedPoint) for point in remote_points):
            raise ContinuityRelationError(
                "CONTEXT_POINTS_INVALID", "远端点必须为已核快照事实"
            )
        object.__setattr__(self, "remote_points", remote_points)
        if isinstance(self.own_published, (str, bytes)) or not isinstance(
            self.own_published, Sequence
        ):
            raise ContinuityRelationError(
                "CONTEXT_POINTS_INVALID", "本机已发点集合不合法"
            )
        own = tuple(self.own_published)
        if any(not isinstance(point, VerifiedPoint) for point in own):
            raise ContinuityRelationError(
                "CONTEXT_POINTS_INVALID", "本机已发点必须为已核快照事实"
            )
        object.__setattr__(self, "own_published", own)
        for label, value in (
            ("scope_current", self.scope_current),
            ("list_complete", self.list_complete),
            ("unsaved_input", self.unsaved_input),
        ):
            if type(value) is not bool:
                raise ContinuityRelationError(
                    "CONTEXT_FLAG_INVALID", "关系判定标志不合法"
                )
        if self.pending_operation is not None and (
            type(self.pending_operation) is not str
            or not self.pending_operation
        ):
            raise ContinuityRelationError(
                "CONTEXT_PENDING_INVALID", "未决操作标识不合法"
            )
        for field_name in ("seen_branch_ids", "discovered_candidates"):
            value = getattr(self, field_name)
            if isinstance(value, (str, bytes)) or not isinstance(
                value, Sequence
            ):
                raise ContinuityRelationError(
                    "CONTEXT_LIST_INVALID", "关系判定列表不合法"
                )
            if any(type(item) is not str or not item for item in value):
                raise ContinuityRelationError(
                    "CONTEXT_LIST_INVALID", "关系判定列表项不合法"
                )
            object.__setattr__(self, field_name, tuple(value))


@dataclass(frozen=True)
class RelationDecision:
    classification: str
    reason: str | None = None
    recommended_action: str = "none"
    auto_publish_allowed: bool = False
    adoption_recommended: bool = False
    effective_base_snapshot_id: str | None = None
    tip_snapshot_id: str | None = None
    branches: tuple[str, ...] = ()
    seen_branches: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()
    discovered_candidates: tuple[str, ...] = ()
    unsaved_input: bool = False


def _decision(
    classification: str,
    *,
    reason: str | None,
    ctx: RelationContext,
    effective_base_snapshot_id: str | None = None,
    tip_snapshot_id: str | None = None,
    branches: tuple[str, ...] = (),
    seen_branches: tuple[str, ...] = (),
    blockers: tuple[str, ...] = (),
    recommended_action: str = "none",
    auto_publish_allowed: bool = False,
    adoption_recommended: bool = False,
) -> RelationDecision:
    return RelationDecision(
        classification=classification,
        reason=reason,
        recommended_action=recommended_action,
        auto_publish_allowed=auto_publish_allowed,
        adoption_recommended=adoption_recommended,
        effective_base_snapshot_id=effective_base_snapshot_id,
        tip_snapshot_id=tip_snapshot_id,
        branches=branches,
        seen_branches=seen_branches,
        blockers=blockers,
        discovered_candidates=tuple(ctx.discovered_candidates),
        unsaved_input=ctx.unsaved_input,
    )


def _unknown(
    reason: str,
    ctx: RelationContext,
    *,
    effective_base_snapshot_id: str | None = None,
    seen_branches: tuple[str, ...] = (),
    blockers: tuple[str, ...] = (),
) -> RelationDecision:
    return _decision(
        CLASS_UNKNOWN,
        reason=reason,
        ctx=ctx,
        effective_base_snapshot_id=effective_base_snapshot_id,
        seen_branches=seen_branches,
        blockers=blockers,
    )


def evaluate_relation(ctx: RelationContext) -> RelationDecision:
    """Evaluate one relation strictly from verified package facts."""
    if not isinstance(ctx, RelationContext):
        raise ContinuityRelationError(
            "CONTEXT_INVALID", "关系判定上下文不合法"
        )
    base_blockers = ("UNSAVED_INPUT",) if ctx.unsaved_input else ()
    if ctx.base is None:
        return _unknown("NO_BASE", ctx, blockers=base_blockers)
    base = ctx.base
    base_id = base.snapshot_id
    if not ctx.scope_current:
        return _unknown(
            "SCOPE_MISMATCH",
            ctx,
            effective_base_snapshot_id=base_id,
            blockers=base_blockers,
        )
    if ctx.pending_operation is not None:
        return _unknown(
            "PENDING_OPERATION",
            ctx,
            effective_base_snapshot_id=base_id,
            blockers=base_blockers,
        )
    if not ctx.list_complete:
        return _unknown(
            "LIST_INCOMPLETE",
            ctx,
            effective_base_snapshot_id=base_id,
            blockers=base_blockers,
        )
    if ctx.covered_change_seq is None:
        return _unknown(
            "COVERAGE_MISSING",
            ctx,
            effective_base_snapshot_id=base_id,
            blockers=base_blockers,
        )
    if ctx.covered_change_seq > ctx.local_change_seq:
        return _unknown(
            "COVERAGE_AHEAD_OF_LOCAL",
            ctx,
            effective_base_snapshot_id=base_id,
            blockers=base_blockers,
        )
    if base.family_id != ctx.local_family_id:
        return _unknown(
            "FOREIGN_ARCHIVE",
            ctx,
            effective_base_snapshot_id=base_id,
            blockers=base_blockers,
        )
    if len(ctx.remote_points) > MAX_VERIFIED_POINTS:
        return _unknown(
            "POINT_LIMIT",
            ctx,
            effective_base_snapshot_id=base_id,
            blockers=base_blockers,
        )

    # Deduplicate exact copies; same identity with different bytes conflicts.
    points: dict[str, VerifiedPoint] = {}
    content_by_sha: dict[str, str] = {}
    for point in ctx.remote_points:
        existing = points.get(point.snapshot_id)
        if existing is not None:
            if existing != point:
                return _unknown(
                    "SAME_SNAPSHOT_CONFLICT",
                    ctx,
                    effective_base_snapshot_id=base_id,
                    blockers=base_blockers,
                )
            continue
        other_id = content_by_sha.get(point.package_sha256)
        if other_id is not None and other_id != point.snapshot_id:
            return _unknown(
                "SAME_PACKAGE_CONFLICT",
                ctx,
                effective_base_snapshot_id=base_id,
                blockers=base_blockers,
            )
        points[point.snapshot_id] = point
        content_by_sha[point.package_sha256] = point.snapshot_id
    if len(points) > MAX_VERIFIED_POINTS:
        return _unknown(
            "POINT_LIMIT",
            ctx,
            effective_base_snapshot_id=base_id,
            blockers=base_blockers,
        )

    # Family check precedes graph validation so foreign archives fail closed.
    for point in points.values():
        if point.family_id != ctx.local_family_id:
            return _unknown(
                "FOREIGN_ARCHIVE",
                ctx,
                effective_base_snapshot_id=base_id,
                blockers=base_blockers,
            )
    if base.snapshot_id not in points:
        return _unknown(
            "BASE_MISSING",
            ctx,
            effective_base_snapshot_id=base_id,
            blockers=base_blockers,
        )
    remote_base = points[base.snapshot_id]
    if remote_base != base:
        return _unknown(
            "BASE_CONTENT_MISMATCH",
            ctx,
            effective_base_snapshot_id=base_id,
            blockers=base_blockers,
        )

    # Own published points must be present as verified remote facts.
    for own in ctx.own_published:
        remote = points.get(own.snapshot_id)
        if remote is None or remote != own:
            return _unknown(
                "LOCAL_POINT_NOT_VISIBLE",
                ctx,
                effective_base_snapshot_id=base_id,
                blockers=base_blockers,
            )

    # Unknown source is never a confirmed root, including when used as B.
    for point in points.values():
        if point.source_state == "unknown":
            return _unknown(
                "UNKNOWN_SOURCE",
                ctx,
                effective_base_snapshot_id=base_id,
                blockers=base_blockers,
            )

    # Every declared parent edge must be present with the verified digest.
    for point in points.values():
        if point.source_state != "parent":
            continue
        parent_id = point.parent_snapshot_id
        if parent_id not in points:
            return _unknown(
                "MISSING_PARENT",
                ctx,
                effective_base_snapshot_id=base_id,
                blockers=base_blockers,
            )
        parent = points[parent_id]
        if point.parent_package_sha256 != parent.package_sha256:
            return _unknown(
                "PARENT_MISMATCH",
                ctx,
                effective_base_snapshot_id=base_id,
                blockers=base_blockers,
            )

    roots = [
        point for point in points.values() if point.source_state == "root"
    ]
    if not roots:
        return _unknown(
            "MISSING_ROOT",
            ctx,
            effective_base_snapshot_id=base_id,
            blockers=base_blockers,
        )
    if len(roots) > 1:
        return _unknown(
            "MULTIPLE_ROOTS",
            ctx,
            effective_base_snapshot_id=base_id,
            blockers=base_blockers,
        )
    root = roots[0]

    # Cycle detection precedes sequence checks so a loop stays fail-closed.
    cycle_state: dict[str, int] = {}

    def visit(snapshot_id: str) -> bool:
        state = cycle_state.get(snapshot_id, 0)
        if state == 1:
            return True
        if state == 2:
            return False
        cycle_state[snapshot_id] = 1
        point = points[snapshot_id]
        if point.source_state == "parent":
            parent_id = point.parent_snapshot_id
            if parent_id in points and visit(parent_id):
                return True
        cycle_state[snapshot_id] = 2
        return False

    for snapshot_id in points:
        if visit(snapshot_id):
            return _unknown(
                "LINEAGE_CYCLE",
                ctx,
                effective_base_snapshot_id=base_id,
                blockers=base_blockers,
            )

    # Parent N may not exceed child N; equal N is not inferred as same.
    for point in points.values():
        if point.source_state != "parent":
            continue
        parent = points[point.parent_snapshot_id]
        if parent.change_seq > point.change_seq:
            return _unknown(
                "SEQUENCE_REGRESSION",
                ctx,
                effective_base_snapshot_id=base_id,
                blockers=base_blockers,
            )

    # Only one complete provable rooted tree may be accepted.
    for point in points.values():
        cursor = point
        seen: set[str] = set()
        while cursor.source_state == "parent":
            if cursor.snapshot_id in seen:
                return _unknown(
                    "LINEAGE_CYCLE",
                    ctx,
                    effective_base_snapshot_id=base_id,
                    blockers=base_blockers,
                )
            seen.add(cursor.snapshot_id)
            cursor = points[cursor.parent_snapshot_id]
        if cursor.snapshot_id != root.snapshot_id:
            return _unknown(
                "MULTIPLE_ROOTS",
                ctx,
                effective_base_snapshot_id=base_id,
                blockers=base_blockers,
            )

    children: dict[str, list[VerifiedPoint]] = {}
    for point in points.values():
        if point.source_state == "parent":
            children.setdefault(point.parent_snapshot_id, []).append(point)

    depths: dict[str, int] = {root.snapshot_id: 0}
    queue = [root.snapshot_id]
    while queue:
        current = queue.pop(0)
        for child in children.get(current, ()):
            if child.snapshot_id not in depths:
                depths[child.snapshot_id] = depths[current] + 1
                queue.append(child.snapshot_id)

    def is_descendant_or_same(point_id: str, ancestor_id: str) -> bool:
        cursor_id = point_id
        steps = 0
        while True:
            if cursor_id == ancestor_id:
                return True
            cursor_point = points[cursor_id]
            if cursor_point.source_state != "parent":
                return False
            cursor_id = cursor_point.parent_snapshot_id
            steps += 1
            if steps > len(points):
                return False

    # Effective local base follows verified own published descendants.
    effective_base = base
    own_by_id: dict[str, VerifiedPoint] = {}
    for own in ctx.own_published:
        existing_own = own_by_id.get(own.snapshot_id)
        if existing_own is not None and existing_own != own:
            return _unknown(
                "LOCAL_BRANCH_CONFLICT",
                ctx,
                effective_base_snapshot_id=base_id,
                blockers=base_blockers,
            )
        own_by_id[own.snapshot_id] = own
        if not is_descendant_or_same(own.snapshot_id, base_id):
            return _unknown(
                "LOCAL_POINT_NOT_VERIFIED",
                ctx,
                effective_base_snapshot_id=base_id,
                blockers=base_blockers,
            )
    descendants_own = [
        point
        for point in own_by_id.values()
        if point.snapshot_id != base_id
    ]
    if descendants_own:
        max_depth = max(depths[point.snapshot_id] for point in descendants_own)
        furthest = [
            point
            for point in descendants_own
            if depths[point.snapshot_id] == max_depth
        ]
        if len(furthest) != 1:
            return _unknown(
                "LOCAL_BRANCH_CONFLICT",
                ctx,
                effective_base_snapshot_id=base_id,
                blockers=base_blockers,
            )
        effective_base = furthest[0]
    effective_id = effective_base.snapshot_id

    # Seen branch evidence must remain present and verified; it is never cleared.
    seen_branches_list: list[str] = []
    for seen_id in ctx.seen_branch_ids:
        if not _valid_snapshot_id(seen_id) or seen_id not in points:
            return _unknown(
                "SEEN_BRANCH_UNVERIFIED",
                ctx,
                effective_base_snapshot_id=effective_id,
                blockers=base_blockers,
            )
        if seen_id not in seen_branches_list:
            seen_branches_list.append(seen_id)
    seen_branches = tuple(seen_branches_list)

    # Discovery names are unverified, even when one equals a verified name.
    if ctx.discovered_candidates:
        return _unknown(
            "UNVERIFIED_DISCOVERY",
            ctx,
            effective_base_snapshot_id=effective_id,
            seen_branches=seen_branches,
            blockers=base_blockers,
        )

    if ctx.local_change_seq < effective_base.change_seq:
        return _unknown(
            "BASE_AHEAD_OF_LOCAL",
            ctx,
            effective_base_snapshot_id=effective_id,
            seen_branches=seen_branches,
            blockers=base_blockers,
        )
    if ctx.covered_change_seq != effective_base.change_seq:
        return _unknown(
            "COVERAGE_BASE_MISMATCH",
            ctx,
            effective_base_snapshot_id=effective_id,
            seen_branches=seen_branches,
            blockers=base_blockers,
        )
    local_dirty = ctx.local_change_seq > effective_base.change_seq

    # All leaves of the complete rooted tree are real tips, preserved as-is.
    leaves = [
        point
        for point in points.values()
        if not children.get(point.snapshot_id)
    ]
    leaves.sort(key=lambda point: point.snapshot_id)
    branch_ids = tuple(point.snapshot_id for point in leaves)

    if len(leaves) > 1:
        return _decision(
            CLASS_DIVERGED,
            reason="MULTIPLE_BRANCHES",
            ctx=ctx,
            effective_base_snapshot_id=effective_id,
            branches=branch_ids,
            seen_branches=seen_branches,
            blockers=base_blockers,
            recommended_action="keep_both",
        )
    if len(leaves) != 1:
        return _unknown(
            "TREE_INCOMPLETE",
            ctx,
            effective_base_snapshot_id=effective_id,
            seen_branches=seen_branches,
            blockers=base_blockers,
        )
    tip = leaves[0]
    if tip.snapshot_id == effective_id:
        if local_dirty:
            allowed = not base_blockers
            return _decision(
                CLASS_LOCAL_CHANGED,
                reason="LOCAL_CHANGED",
                ctx=ctx,
                effective_base_snapshot_id=effective_id,
                branches=branch_ids,
                seen_branches=seen_branches,
                blockers=base_blockers,
                recommended_action="publish_local" if allowed else "none",
                auto_publish_allowed=allowed,
            )
        return _decision(
            CLASS_COVERED,
            reason="COVERED",
            ctx=ctx,
            effective_base_snapshot_id=effective_id,
            branches=branch_ids,
            seen_branches=seen_branches,
            blockers=base_blockers,
        )
    if not is_descendant_or_same(tip.snapshot_id, effective_id):
        return _unknown(
            "TREE_INCOMPLETE",
            ctx,
            effective_base_snapshot_id=effective_id,
            seen_branches=seen_branches,
            blockers=base_blockers,
        )
    if local_dirty:
        return _decision(
            CLASS_DIVERGED,
            reason="BOTH_MODIFIED",
            ctx=ctx,
            effective_base_snapshot_id=effective_id,
            tip_snapshot_id=tip.snapshot_id,
            branches=branch_ids,
            seen_branches=seen_branches,
            blockers=base_blockers,
            recommended_action="keep_both",
        )
    adoption = not base_blockers
    return _decision(
        CLASS_REMOTE_SUCCESSOR,
        reason="UNIQUE_SUCCESSOR",
        ctx=ctx,
        effective_base_snapshot_id=effective_id,
        tip_snapshot_id=tip.snapshot_id,
        branches=branch_ids,
        seen_branches=seen_branches,
        blockers=base_blockers,
        recommended_action="review_and_adopt" if adoption else "none",
        adoption_recommended=adoption,
    )

__all__ = [
    "CLASS_COVERED",
    "CLASS_DIVERGED",
    "CLASS_LOCAL_CHANGED",
    "CLASS_REMOTE_SUCCESSOR",
    "CLASS_UNKNOWN",
    "CLASSIFICATIONS",
    "ContinuityDescriptor",
    "ContinuityRelationError",
    "DESCRIPTOR_KEYS",
    "DESCRIPTOR_SUFFIX",
    "DESCRIPTOR_VERSION",
    "DescriptorParent",
    "DescriptorVerification",
    "DiscoveredCandidate",
    "DiscoveryReport",
    "MAX_DESCRIPTOR_BYTES",
    "MAX_DESCRIPTOR_TOTAL_BYTES",
    "MAX_DESCRIPTORS",
    "MAX_VERIFIED_POINTS",
    "MAX_DISCOVERY_SECONDS",
    "MAX_PACKAGE_BYTES",
    "RelationContext",
    "RelationDecision",
    "VerifiedPoint",
    "build_descriptor",
    "descriptor_name",
    "discover_descriptors",
    "discovery_allows_auto_relation",
    "evaluate_relation",
    "parse_descriptor",
    "serialize_descriptor",
    "verify_descriptor",
]
