"""WD3 host-facing continuity helpers (pure evaluation + safe remote probes).

Used by the production MaintenanceHost when no legacy test decider is
injected.  No UI/bridge capability is added here.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

import continuity_relations as relations
import webdav_backup


def _parse_created_at(value: str) -> datetime:
    text = str(value or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _package_name(snapshot_id: str, created_at: str) -> str:
    return webdav_backup.remote_name_for(
        snapshot_id, now=_parse_created_at(created_at)
    )


def verified_points(scope: dict[str, Any]) -> dict[str, relations.VerifiedPoint]:
    """Build verified points from per-scope ledger facts; ignore invalid rows."""
    result: dict[str, relations.VerifiedPoint] = {}
    packages = scope.get("verified_packages")
    if not isinstance(packages, dict):
        return result
    for snapshot_id, fact in packages.items():
        if not isinstance(fact, dict):
            continue
        try:
            point = relations.VerifiedPoint(
                snapshot_id=str(fact.get("snapshot_id") or snapshot_id),
                package_sha256=str(fact.get("package_sha256") or ""),
                package_bytes=int(fact.get("package_size") or 0),
                family_id=str(fact.get("family_id") or ""),
                change_seq=int(fact.get("change_seq") or 0),
                created_at=str(fact.get("created_at") or ""),
                package_name=_package_name(
                    str(fact.get("snapshot_id") or snapshot_id),
                    str(fact.get("created_at") or ""),
                ),
                source_state=str(fact.get("source_state") or "unknown"),
                parent_snapshot_id=fact.get("parent_snapshot_id"),
                parent_package_sha256=fact.get("parent_package_sha256"),
            )
        except Exception:  # noqa: BLE001 - incomplete fact cannot authorize
            continue
        result[point.package_name] = point
    return result


def source_declaration_for_publish(
    scope: dict[str, Any],
    *,
    profile_id: str | None,
) -> dict[str, Any] | None:
    """Return explicit root/parent source spec or None when not provable."""
    consent = scope.get("target_consent")
    inherited = scope.get("inherited_point")
    packages = scope.get("verified_packages")
    if not isinstance(packages, dict):
        packages = {}
    if isinstance(inherited, dict):
        snapshot_id = inherited.get("snapshot_id")
        package_sha = inherited.get("package_sha256")
        fact = packages.get(snapshot_id) if isinstance(snapshot_id, str) else None
        if (
            isinstance(snapshot_id, str)
            and isinstance(package_sha, str)
            and isinstance(fact, dict)
            and fact.get("snapshot_id") == snapshot_id
            and fact.get("package_sha256") == package_sha
            and fact.get("source_state") in ("root", "parent")
        ):
            return {
                "state": "parent",
                "parent_snapshot_id": snapshot_id,
                "parent_package_sha256": package_sha,
            }
    if (
        isinstance(consent, dict)
        and consent.get("consented") is True
        and consent.get("empty_root_confirmed") is True
        and not isinstance(scope.get("base"), dict)
    ):
        return {"state": "root"}
    return None


def _descriptor_map(
    discovery,
) -> tuple[dict[str, relations.ContinuityDescriptor], str | None]:
    report = getattr(discovery, "report", None)
    if report is None:
        return {}, "DESCRIPTOR_DISCOVERY_MISSING"
    if not getattr(report, "complete", False):
        reasons = getattr(report, "reasons", ()) or ()
        return {}, str(reasons[0]) if reasons else "DESCRIPTOR_DISCOVERY_INCOMPLETE"
    rejected = getattr(report, "rejected", ()) or ()
    if rejected:
        first = rejected[0] if isinstance(rejected[0], dict) else {}
        return {}, str(first.get("reason") or "DESCRIPTOR_REJECTED")
    result: dict[str, relations.ContinuityDescriptor] = {}
    for candidate in getattr(report, "candidates", ()) or ():
        name = getattr(candidate, "package_name", None)
        descriptor = getattr(candidate, "descriptor", None)
        if not isinstance(name, str) or not isinstance(
            descriptor, relations.ContinuityDescriptor
        ):
            return {}, "DESCRIPTOR_INVALID"
        if name in result:
            return {}, "DESCRIPTOR_DUPLICATE"
        result[name] = descriptor
    return result, None


def evaluate_check(
    scope: dict[str, Any],
    listing,
    discovery,
    *,
    profile_id: str | None,
    observed_n: int | None,
    unsaved_input: bool = False,
    session_proofs: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate one real production check without any fake decider.

    ``session_proofs`` contains package bytes verified in this live host
    session (explicit teacher verification or the just-published package).
    Old ledger history alone is never enough to release a publish gate.
    """
    consent = scope.get("target_consent")
    consented = isinstance(consent, dict) and consent.get("consented") is True
    root_confirmed = consented and consent.get("empty_root_confirmed") is True
    versions = tuple(getattr(listing, "versions", ()) or ())
    listing_names = [str(item.name) for item in versions]
    is_empty = (
        getattr(listing, "complete", False) is True
        and getattr(listing, "truncated", False) is False
        and int(getattr(listing, "raw_valid_count", 0) or 0) == 0
        and int(getattr(listing, "descriptor_count", 0) or 0) == 0
        and int(getattr(listing, "partial_count", 0) or 0) == 0
        and int(getattr(listing, "unknown_count", 0) or 0) == 0
        and not listing_names
    )
    if is_empty:
        if not consented:
            return {
                "verdict": "unknown",
                "reason": "CONSENT_REQUIRED",
                "source": None,
            }
        if isinstance(scope.get("base"), dict):
            return {
                "verdict": "unknown",
                "reason": "BASE_MISSING",
                "source": None,
            }
        if not root_confirmed:
            return {
                "verdict": "unknown",
                "reason": "EMPTY_TARGET_UNCONFIRMED",
                "source": None,
            }
        return {
            "verdict": "safe_same_source",
            "reason": "EMPTY_ROOT_CONFIRMED",
            "source": {"state": "root"},
        }
    if not consented:
        return {
            "verdict": "unknown",
            "reason": "CONSENT_REQUIRED",
            "source": None,
        }
    report = getattr(discovery, "report", None)
    if discovery is None or not getattr(discovery, "complete", False):
        reasons = tuple(getattr(discovery, "reasons", ()) or ())
        return {
            "verdict": "unknown",
            "reason": reasons[0] if reasons else "DESCRIPTOR_DISCOVERY_INCOMPLETE",
            "source": None,
        }
    if report is not None and (not report.complete or report.rejected):
        reason = "DESCRIPTOR_REJECTED"
        if report.reasons:
            reason = str(report.reasons[0])
        elif report.rejected:
            first = report.rejected[0]
            if isinstance(first, dict):
                reason = str(first.get("reason") or reason)
        return {"verdict": "unknown", "reason": reason, "source": None}
    descriptors, descriptor_error = _descriptor_map(discovery)
    if descriptor_error is not None:
        return {
            "verdict": "unknown",
            "reason": descriptor_error,
            "source": None,
        }
    if len(set(listing_names)) != len(listing_names):
        return {
            "verdict": "unknown",
            "reason": "LISTING_DUPLICATE_OBJECT",
            "source": None,
        }
    if set(descriptors) != set(listing_names):
        return {
            "verdict": "unknown",
            "reason": (
                "ORPHAN_DESCRIPTOR"
                if set(descriptors) - set(listing_names)
                else "PACKAGE_DESCRIPTOR_MISSING"
            ),
            "source": None,
        }
    points_by_name = verified_points(scope)
    points_by_id = {point.snapshot_id: point for point in points_by_name.values()}
    proofs = session_proofs if isinstance(session_proofs, Mapping) else {}
    visible: list[relations.VerifiedPoint] = []
    for item in versions:
        name = str(item.name)
        point = points_by_name.get(name)
        if point is None:
            return {
                "verdict": "unknown",
                "reason": "PACKAGE_UNVERIFIED",
                "source": None,
            }
        proof = proofs.get(name)
        if not isinstance(proof, Mapping):
            return {
                "verdict": "unknown",
                "reason": "REMOTE_CONTENT_UNVERIFIED",
                "source": None,
            }
        if (
            proof.get("snapshot_id") != point.snapshot_id
            or proof.get("package_sha256") != point.package_sha256
            or proof.get("package_size") != point.package_bytes
        ):
            return {
                "verdict": "unknown",
                "reason": "REMOTE_CONTENT_UNVERIFIED",
                "source": None,
            }
        if int(item.size) > 0 and int(item.size) != point.package_bytes:
            return {
                "verdict": "unknown",
                "reason": "REMOTE_SIZE_MISMATCH",
                "source": None,
            }
        descriptor = descriptors.get(name)
        if descriptor is None:
            return {
                "verdict": "unknown",
                "reason": "PACKAGE_DESCRIPTOR_MISSING",
                "source": None,
            }
        try:
            verified_descriptor = relations.verify_descriptor(descriptor, point)
        except relations.ContinuityRelationError:
            return {
                "verdict": "unknown",
                "reason": "DESCRIPTOR_INVALID",
                "source": None,
            }
        if not verified_descriptor.verified:
            return {
                "verdict": "unknown",
                "reason": verified_descriptor.reason or "DESCRIPTOR_MISMATCH",
                "source": None,
            }
        visible.append(point)
    base_fact = scope.get("base")
    if not isinstance(base_fact, dict):
        return {
            "verdict": "unknown",
            "reason": "BASE_UNVERIFIED",
            "source": None,
        }
    base_id = base_fact.get("snapshot_id")
    base_point = points_by_id.get(str(base_id or ""))
    if base_point is None or base_fact.get("package_sha256") != base_point.package_sha256:
        return {
            "verdict": "unknown",
            "reason": "BASE_UNVERIFIED",
            "source": None,
        }
    if all(point.snapshot_id != base_point.snapshot_id for point in visible):
        return {
            "verdict": "unknown",
            "reason": "BASE_MISSING",
            "source": None,
        }
    own_ids = scope.get("own_published")
    own_points: list[relations.VerifiedPoint] = []
    if isinstance(own_ids, list):
        for own_id in own_ids:
            point = points_by_id.get(str(own_id))
            if point is None:
                return {
                    "verdict": "unknown",
                    "reason": "OWN_POINT_UNVERIFIED",
                    "source": None,
                }
            own_points.append(point)
    coverage = scope.get("coverage") if isinstance(scope.get("coverage"), dict) else {}
    covered_k = coverage.get("k")
    if type(covered_k) is not int:
        return {
            "verdict": "unknown",
            "reason": "COVERAGE_MISSING",
            "source": None,
        }
    local_n = observed_n if type(observed_n) is int and observed_n >= 0 else base_point.change_seq
    family = base_point.family_id
    if not isinstance(profile_id, str) or not profile_id:
        profile_id = str(scope.get("profile_id") or family)
    context = relations.RelationContext(
        local_change_seq=local_n,
        covered_change_seq=covered_k,
        local_family_id=profile_id,
        base=base_point,
        remote_points=tuple(visible),
        own_published=tuple(own_points),
        scope_current=True,
        list_complete=True,
        pending_operation=None,
        unsaved_input=bool(unsaved_input),
        seen_branch_ids=tuple(scope.get("seen_branches") or ()),
        discovered_candidates=(),
    )
    decision = relations.evaluate_relation(context)
    choice = scope.get("choice")
    retained = None
    if (
        decision.classification == relations.CLASS_DIVERGED
        and not unsaved_input
        and isinstance(choice, dict)
        and not choice.get("invalidated")
        and choice.get("choice") == "continue_local"
        and set(choice.get("viewed_branches") or ())
        == set(decision.branches)
        and set(choice.get("retained_branches") or ())
        == set(decision.branches)
        and (
            choice.get("local_n") is None
            or choice.get("local_n") == local_n
        )
    ):
        source = source_declaration_for_publish(scope, profile_id=profile_id)
        if source is not None:
            retained = list(decision.branches)
            return {
                "verdict": "safe_same_source",
                "reason": "TEACHER_CONTINUE_LOCAL",
                "source": source,
                "relation": decision.classification,
                "branches": list(decision.branches),
                "effective_base_snapshot_id": decision.effective_base_snapshot_id,
                "retained_branches": retained,
            }
    if decision.classification in (
        relations.CLASS_COVERED,
        relations.CLASS_LOCAL_CHANGED,
    ):
        source = source_declaration_for_publish(scope, profile_id=profile_id)
        if source is not None and not unsaved_input and not decision.blockers:
            return {
                "verdict": "safe_same_source",
                "reason": decision.reason or decision.classification,
                "source": source,
                "relation": decision.classification,
                "branches": list(decision.branches),
                "effective_base_snapshot_id": decision.effective_base_snapshot_id,
            }
    return {
        "verdict": "unknown",
        "reason": decision.reason or decision.classification,
        "source": None,
        "relation": decision.classification,
        "branches": list(decision.branches),
        "effective_base_snapshot_id": decision.effective_base_snapshot_id,
    }


def verify_remote_object(
    client, name: str, *, expected_size: int, expected_sha256: str
) -> tuple[str, dict[str, Any] | None]:
    """Return ('match'|'mismatch'|'absent'|'unknown', proof)."""
    probe = getattr(client, "_probe_final", None)
    try:
        if callable(probe):
            state, proof = probe(name, cancel=None)
            if state == "absent":
                return "absent", None
            if state == "present" and proof is not None:
                size, sha = proof
                if size == expected_size and sha == expected_sha256:
                    return "match", {"size": size, "sha256": sha}
                return "mismatch", {"size": size, "sha256": sha}
            return "unknown", None
    except Exception:  # noqa: BLE001 - uncertain read
        return "unknown", None
    return "unknown", None
