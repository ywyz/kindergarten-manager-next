"""WD3 internal teacher action helpers (host uses these; no UI/bridge)."""

from __future__ import annotations

from typing import Any

CHOICES = frozenset({"later", "keep_both", "continue_local", "adopt_remote"})


def validate_choice_payload(
    choice: object,
    *,
    seen_branches: list[str] | tuple[str, ...],
    viewed_branches: list[str] | tuple[str, ...],
    selected_snapshot_id: str | None,
    unsaved_input: bool,
) -> dict[str, Any]:
    if choice not in CHOICES:
        return {"ok": False, "code": "CONTINUITY_CHOICE_INVALID"}
    if unsaved_input:
        return {"ok": False, "code": "CONTINUITY_UNSAVED_INPUT"}
    viewed = set(viewed_branches)
    if viewed != set(seen_branches):
        return {"ok": False, "code": "CONTINUITY_CHOICE_STALE"}
    if choice == "adopt_remote":
        if not isinstance(selected_snapshot_id, str) or selected_snapshot_id not in viewed:
            return {"ok": False, "code": "CONTINUITY_CHOICE_INVALID"}
    return {
        "ok": True,
        "choice": choice,
        "viewed_branches": sorted(viewed),
        "selected_snapshot_id": selected_snapshot_id,
    }


def descriptor_for_snapshot(
    *,
    snapshot_id: str,
    family_id: str,
    device_id: str,
    created_at: str,
    package_name: str,
    package_bytes: int,
    package_sha256: str,
    source: dict[str, Any],
) -> bytes:
    import continuity_relations as relations

    parents = []
    if source.get("state") == "parent":
        parents.append(
            {
                "snapshot_id": source["parent_snapshot_id"],
                "package_sha256": source["parent_package_sha256"],
            }
        )
    descriptor = relations.build_descriptor(
        snapshot_id=snapshot_id,
        family_id=family_id,
        device_id=device_id,
        created_at=created_at,
        package_name=package_name,
        package_bytes=package_bytes,
        package_sha256=package_sha256,
        parents=tuple(parents),
    )
    return relations.serialize_descriptor(descriptor)
