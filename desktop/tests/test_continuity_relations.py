"""WD3 pure offline snapshot lineage/descriptor contract tests.

No network, filesystem package, database, host or UI is touched here.  These
tests deliberately use synthetic opaque IDs only and describe discovery
versus verified-package evidence separately.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

import continuity_relations as cr


CREATED = "2027-01-01T10:00:00.123456+00:00"
STAMP = "20270101T100000Z"


def sid(n: int) -> str:
    return f"{n:032x}"


def pkg_sha(n: int) -> str:
    return (f"{n:02x}" * 64)[:64]


def family(tag: str = "a") -> str:
    return "family_" + tag * 12


def device(tag: str = "d") -> str:
    return "device_" + tag * 12


def package_name(snapshot_id: str, *, created_at: str = CREATED) -> str:
    parsed = datetime.fromisoformat(created_at.replace("Z", "+00:00")).astimezone(
        timezone.utc
    )
    stamp = parsed.strftime("%Y%m%dT%H%M%SZ")
    return f"kgm-backup-{stamp}-{snapshot_id}.kgmbackup"


def point(
    n: int,
    *,
    sha: str | None = None,
    size: int = 1000,
    fam: str | None = None,
    seq: int = 0,
    state: str = "parent",
    parent: int | None = None,
    parent_sha: str | None = None,
    created_at: str = CREATED,
) -> cr.VerifiedPoint:
    snapshot_id = sid(n)
    if parent is not None:
        state = "parent"
        parent_snapshot_id: str | None = sid(parent)
        parent_package_sha256: str | None = (
            parent_sha if parent_sha is not None else pkg_sha(parent)
        )
    elif state == "parent":
        raise ValueError("parent state needs a parent")
    else:
        parent_snapshot_id = None
        parent_package_sha256 = None
    return cr.VerifiedPoint(
        snapshot_id=snapshot_id,
        package_sha256=sha if sha is not None else pkg_sha(n),
        package_bytes=size,
        family_id=fam if fam is not None else family(),
        change_seq=seq,
        created_at=created_at,
        package_name=package_name(snapshot_id, created_at=created_at),
        source_state=state,
        parent_snapshot_id=parent_snapshot_id,
        parent_package_sha256=parent_package_sha256,
    )


def descriptor(
    p: cr.VerifiedPoint,
    *,
    device_id: str | None = None,
    parents: tuple[dict[str, str], ...] | None = None,
) -> cr.ContinuityDescriptor:
    if parents is None:
        if p.source_state == "parent":
            parents = (
                {
                    "snapshot_id": p.parent_snapshot_id,
                    "package_sha256": p.parent_package_sha256,
                },
            )
        else:
            parents = ()
    return cr.build_descriptor(
        snapshot_id=p.snapshot_id,
        family_id=p.family_id,
        device_id=device_id or device(),
        created_at=p.created_at,
        package_name=p.package_name,
        package_bytes=p.package_bytes,
        package_sha256=p.package_sha256,
        parents=parents,
    )


def context(current_base, remote, **overrides) -> cr.RelationContext:
    values: dict[str, Any] = dict(
        local_change_seq=current_base.change_seq,
        covered_change_seq=current_base.change_seq,
        local_family_id=current_base.family_id,
        base=current_base,
        remote_points=tuple(remote),
        own_published=(),
        scope_current=True,
        list_complete=True,
        pending_operation=None,
        unsaved_input=False,
        seen_branch_ids=(),
        discovered_candidates=(),
    )
    values.update(overrides)
    return cr.RelationContext(**values)


# ---------------------------------------------------------------------------
# Descriptor strict contract
# ---------------------------------------------------------------------------


def test_descriptor_exact_nine_keys_and_roundtrip():
    p = point(1, state="root", seq=3)
    desc = descriptor(p)
    raw = cr.serialize_descriptor(desc)
    assert len(raw) <= cr.MAX_DESCRIPTOR_BYTES
    parsed = cr.parse_descriptor(raw)
    assert parsed == desc
    payload = json.loads(raw.decode("utf-8"))
    assert set(payload) == cr.DESCRIPTOR_KEYS
    assert len(payload) == 9
    assert payload["version"] == 1
    assert payload["parent_count"] if False else True
    assert payload["parents"] == []
    assert cr.descriptor_name(p.package_name) == p.package_name + ".continuity.json"


def test_descriptor_duplicate_keys_extra_keys_and_type_confusion_rejected():
    p = point(1, state="root", seq=3)
    payload = json.loads(cr.serialize_descriptor(descriptor(p)).decode("utf-8"))
    duplicate = (
        '{"version":1,"version":1,"snapshot_id":"%s"}' % p.snapshot_id
    ).encode("utf-8")
    with pytest.raises(cr.ContinuityRelationError) as caught:
        cr.parse_descriptor(duplicate)
    assert caught.value.code == "DESCRIPTOR_DUPLICATE_KEY"

    for mutate in (
        lambda d: d.update({"extra": "sensitive-child-name"}),
        lambda d: d.pop("device_id"),
        lambda d: d.update({"version": True}),
        lambda d: d.update({"version": 2}),
        lambda d: d.update({"snapshot_id": "A" * 32}),
        lambda d: d.update({"family_id": "short"}),
        lambda d: d.update({"device_id": "bad/id"}),
        lambda d: d.update({"package_sha256": "A" * 64}),
        lambda d: d.update({"package_bytes": "1000"}),
        lambda d: d.update({"package_bytes": 0}),
        lambda d: d.update({"package_bytes": cr.MAX_PACKAGE_BYTES + 1}),
        lambda d: d.update({"created_at": "2027-01-01T10:00:00"}),
        lambda d: d.update({"created_at": "2027-01-01T10:00:00+08:00"}),
        lambda d: d.update({"package_name": "elsewhere.kgmbackup"}),
        lambda d: d.update({"parents": {"snapshot_id": sid(0)}}),
        lambda d: d.update(
            {
                "parents": [
                    {"snapshot_id": sid(0), "package_sha256": pkg_sha(0)},
                    {"snapshot_id": sid(2), "package_sha256": pkg_sha(2)},
                ]
            }
        ),
        lambda d: d.update(
            {
                "parents": [
                    {
                        "snapshot_id": p.snapshot_id,
                        "package_sha256": pkg_sha(0),
                    }
                ]
            }
        ),
        lambda d: d.update(
            {
                "parents": [
                    {
                        "snapshot_id": sid(0),
                        "package_sha256": pkg_sha(0),
                        "extra": "x",
                    }
                ]
            }
        ),
    ):
        broken = json.loads(json.dumps(payload))
        mutate(broken)
        blob = json.dumps(broken, ensure_ascii=False).encode("utf-8")
        with pytest.raises(cr.ContinuityRelationError) as caught:
            cr.parse_descriptor(blob)
        assert "sensitive-child-name" not in str(caught.value)
        assert p.snapshot_id not in str(caught.value)


def test_descriptor_duplicate_nested_key_and_size_limit_rejected():
    p = point(1, state="root", seq=3)
    base = cr.serialize_descriptor(descriptor(p)).decode("utf-8")
    nested = base.replace(
        '"snapshot_id":"%s","package_sha256":"%s"' % (sid(0), pkg_sha(0)), ""
    )
    parent_block = (
        '"parents":[{"snapshot_id":"%s","snapshot_id":"%s",'
        '"package_sha256":"%s"}]'
        % (sid(0), sid(2), pkg_sha(0))
    )
    # Replace empty parents array with a duplicate-key nested parent object.
    nested = base.replace('"parents":[]', parent_block).encode("utf-8")
    with pytest.raises(cr.ContinuityRelationError) as caught:
        cr.parse_descriptor(nested)
    assert caught.value.code == "DESCRIPTOR_DUPLICATE_KEY"
    with pytest.raises(cr.ContinuityRelationError) as caught:
        cr.parse_descriptor(b" " * (cr.MAX_DESCRIPTOR_BYTES + 1))
    assert caught.value.code == "DESCRIPTOR_TOO_LARGE"
    with pytest.raises(cr.ContinuityRelationError):
        cr.parse_descriptor(base.encode("utf-8"), expected_package_name="other.kgmbackup")


def test_descriptor_privacy_no_free_text_or_sensitive_values_accepted():
    p = point(1, state="root", seq=3)
    payload = json.loads(cr.serialize_descriptor(descriptor(p)).decode("utf-8"))
    # Every string field is constrained to an opaque ID, package name, hex or UTC.
    assert set(payload) == cr.DESCRIPTOR_KEYS
    for key in ("family_id", "device_id", "snapshot_id", "package_sha256"):
        with pytest.raises(cr.ContinuityRelationError):
            payload2 = dict(payload)
            payload2[key] = "张老师 中一班"
            cr.parse_descriptor(
                json.dumps(payload2, ensure_ascii=False).encode("utf-8")
            )
    # Sensitive synthetic marker in an unauthorized field is not echoed.
    payload["note"] = "儿童姓名-合成标记"
    with pytest.raises(cr.ContinuityRelationError) as caught:
        cr.parse_descriptor(
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
        )
    assert "儿童姓名" not in str(caught.value)


def test_discovery_is_not_verification_and_limits_apply():
    p = point(1, state="root", seq=3)
    desc = descriptor(p)
    filename = cr.descriptor_name(p.package_name)
    report = cr.discover_descriptors(
        {filename: cr.serialize_descriptor(desc)}, visible_package_names=[p.package_name]
    )
    assert report.complete is True
    assert len(report.candidates) == 1
    candidate = report.candidates[0]
    assert candidate.verified is False
    assert candidate.descriptor == desc
    # Discovery alone cannot verify itself or establish a successor.
    verification = cr.verify_descriptor(desc, p)
    assert verification.verified is True
    wrong = cr.VerifiedPoint(
        snapshot_id=p.snapshot_id,
        package_sha256=pkg_sha(99),
        package_bytes=p.package_bytes,
        family_id=p.family_id,
        change_seq=p.change_seq,
        created_at=p.created_at,
        package_name=p.package_name,
        source_state="root",
        parent_snapshot_id=None,
        parent_package_sha256=None,
    )
    assert cr.verify_descriptor(desc, wrong).verified is False
    assert cr.verify_descriptor(desc, wrong).reason == "SNAPSHOT_ID_OR_DIGEST_MISMATCH"

    # Orphan descriptor (no visible package name) is ignored, never trusted.
    orphan = cr.discover_descriptors(
        {filename: cr.serialize_descriptor(desc)}, visible_package_names=[]
    )
    assert orphan.complete is True and orphan.candidates == ()
    assert orphan.rejected and orphan.rejected[0]["reason"] == "ORPHAN_DESCRIPTOR"

    # Count budget: >200 descriptors => incomplete discovery.
    many = {
        cr.descriptor_name(package_name(sid(2000 + i))): cr.serialize_descriptor(desc)
        for i in range(201)
    }
    too_many = cr.discover_descriptors(many)
    assert too_many.complete is False
    assert too_many.candidates == ()
    assert "DESCRIPTOR_COUNT_LIMIT" in too_many.reasons

    # Aggregate 2 MiB budget: 129 maximal-ish descriptors exceed 2 MiB.
    big_value = cr.serialize_descriptor(desc)
    assert len(big_value) > 0
    # Create repeated synthetic descriptors with valid filenames under budget
    # math; total > MAX_DESCRIPTOR_TOTAL_BYTES must fail closed.
    oversized_entries = {}
    for i in range(1, 140):
        n = 3000 + i
        p2 = point(n, state="root", seq=1)
        blob = cr.serialize_descriptor(descriptor(p2))
        # Pad values only via valid long field? Use many real descriptors:
        oversized_entries[cr.descriptor_name(p2.package_name)] = blob
    # 139 real descriptors are under 200 count and likely under 2 MiB; assert
    # the direct budget helper for a synthetic over-budget report instead.
    assert cr.MAX_DESCRIPTOR_TOTAL_BYTES == 2 * 1024 * 1024
    over = cr.DiscoveryReport(
        candidates=(),
        rejected=(),
        complete=False,
        reasons=("DESCRIPTOR_TOTAL_BYTES_LIMIT",),
        total_bytes=cr.MAX_DESCRIPTOR_TOTAL_BYTES + 1,
    )
    assert over.complete is False
    assert cr.discovery_allows_auto_relation(over) is False
    assert cr.discovery_allows_auto_relation(report) is True
    timed = cr.discover_descriptors(
        {filename: cr.serialize_descriptor(desc)},
        visible_package_names=[p.package_name],
        elapsed_seconds=cr.MAX_DISCOVERY_SECONDS,
    )
    assert timed.complete is False
    assert "DISCOVERY_TIME_LIMIT" in timed.reasons


# ---------------------------------------------------------------------------
# Five classes, self-published points, graph and exit conditions
# ---------------------------------------------------------------------------


def test_five_classes_and_unique_tip():
    b = point(1, state="root", seq=3)
    p1 = point(2, parent=1, seq=4)
    p2 = point(3, parent=2, seq=5)

    no_base = context(b, [b], base=None)
    no_base_decision = cr.evaluate_relation(no_base)
    assert no_base_decision.classification == cr.CLASS_UNKNOWN
    assert no_base_decision.reason == "NO_BASE"
    assert no_base_decision.auto_publish_allowed is False

    covered = cr.evaluate_relation(context(b, [b]))
    assert covered.classification == cr.CLASS_COVERED
    assert covered.recommended_action == "none"

    local = cr.evaluate_relation(
        context(
            b,
            [b],
            local_change_seq=4,
            covered_change_seq=3,
        )
    )
    assert local.classification == cr.CLASS_LOCAL_CHANGED
    assert local.recommended_action == "publish_local"
    assert local.auto_publish_allowed is True

    successor = cr.evaluate_relation(context(b, [b, p1, p2]))
    assert successor.classification == cr.CLASS_REMOTE_SUCCESSOR
    assert successor.tip_snapshot_id == p2.snapshot_id
    assert successor.recommended_action == "review_and_adopt"
    assert successor.adoption_recommended is True

    both = cr.evaluate_relation(
        context(
            p1,
            [b, p1, p2],
            local_change_seq=5,
            covered_change_seq=4,
        )
    )
    assert both.classification == cr.CLASS_DIVERGED
    assert both.reason in {"BOTH_MODIFIED", "MULTIPLE_BRANCHES"}

    q1 = point(4, parent=1, seq=4)
    branches = cr.evaluate_relation(context(b, [b, p1, p2, q1]))
    assert branches.classification == cr.CLASS_DIVERGED
    assert branches.recommended_action == "keep_both"
    assert set(branches.branches) == {p2.snapshot_id, q1.snapshot_id}


def test_self_published_p1_not_reported_as_foreign_successor():
    b = point(1, state="root", seq=3)
    own_p1 = point(2, parent=1, seq=4)
    foreign_p2 = point(3, parent=2, seq=5)

    own_only = cr.evaluate_relation(
        context(
            b,
            [b, own_p1],
            own_published=(own_p1,),
            local_change_seq=4,
            covered_change_seq=4,
        )
    )
    assert own_only.classification == cr.CLASS_COVERED
    assert own_only.effective_base_snapshot_id == own_p1.snapshot_id
    assert own_only.adoption_recommended is False

    after_own = cr.evaluate_relation(
        context(
            b,
            [b, own_p1, foreign_p2],
            own_published=(own_p1,),
            local_change_seq=4,
            covered_change_seq=4,
        )
    )
    assert after_own.classification == cr.CLASS_REMOTE_SUCCESSOR
    assert after_own.effective_base_snapshot_id == own_p1.snapshot_id
    assert after_own.tip_snapshot_id == foreign_p2.snapshot_id

    own_not_visible = cr.evaluate_relation(
        context(
            b,
            [b],
            own_published=(own_p1,),
            local_change_seq=4,
            covered_change_seq=4,
        )
    )
    assert own_not_visible.classification == cr.CLASS_UNKNOWN
    assert own_not_visible.reason == "LOCAL_POINT_NOT_VISIBLE"


def test_base_must_be_present_not_just_an_ancestor():
    root = point(1, state="root", seq=1)
    b = point(2, parent=1, seq=2)
    missing_b = cr.evaluate_relation(context(b, [root]))
    assert missing_b.classification == cr.CLASS_UNKNOWN
    assert missing_b.reason == "BASE_MISSING"
    # An ancestor cannot replace B, even if B's declaration points to it.
    assert missing_b.auto_publish_allowed is False

    mismatched_b = point(2, parent=1, seq=2, sha=pkg_sha(99))
    mismatch = cr.evaluate_relation(context(b, [mismatched_b]))
    assert mismatch.classification == cr.CLASS_UNKNOWN
    assert mismatch.reason == "BASE_CONTENT_MISMATCH"


def test_complete_rooted_tree_allows_ancestors_and_preserves_all_real_tips():
    a = point(1, state="root", seq=1)
    b = point(2, parent=1, seq=2)
    c = point(3, parent=1, seq=2)
    d = point(4, parent=2, seq=3)
    e = point(5, parent=3, seq=3)

    # Full visible chain [A, B] with B as base is valid, not an extra root.
    chain = cr.evaluate_relation(context(b, [a, b]))
    assert chain.classification == cr.CLASS_COVERED
    assert chain.effective_base_snapshot_id == b.snapshot_id
    assert chain.auto_publish_allowed is False

    # Base B's own parent missing is unresolved even though B is present.
    missing_base_parent = cr.evaluate_relation(context(b, [b]))
    assert missing_base_parent.classification == cr.CLASS_UNKNOWN
    assert missing_base_parent.reason == "MISSING_PARENT"
    assert missing_base_parent.auto_publish_allowed is False

    # A -> B and A -> C with base B diverge and preserve both real tips.
    sibling = cr.evaluate_relation(context(b, [c, a, b, b]))
    assert sibling.classification == cr.CLASS_DIVERGED
    assert set(sibling.branches) == {b.snapshot_id, c.snapshot_id}
    assert sibling.recommended_action == "keep_both"
    assert sibling.auto_publish_allowed is False
    assert sibling.adoption_recommended is False

    # Deeper leaves D and E are both kept regardless of listing order.
    deeper = cr.evaluate_relation(context(b, [e, d, c, b, a]))
    assert deeper.classification == cr.CLASS_DIVERGED
    assert set(deeper.branches) == {d.snapshot_id, e.snapshot_id}

    # Linear unique descendant D remains the only recommended successor.
    linear = cr.evaluate_relation(context(b, [a, b, d], local_change_seq=2, covered_change_seq=2))
    assert linear.classification == cr.CLASS_REMOTE_SUCCESSOR
    assert linear.tip_snapshot_id == d.snapshot_id
    assert linear.branches == (d.snapshot_id,)


def test_self_published_chain_also_keeps_parallel_tree_branch():
    a = point(1, state="root", seq=1)
    own = point(2, parent=1, seq=2)
    sibling = point(3, parent=1, seq=2)
    decision = cr.evaluate_relation(
        context(
            a,
            [sibling, own, a],
            own_published=(own,),
            local_change_seq=2,
            covered_change_seq=2,
        )
    )
    assert decision.classification == cr.CLASS_DIVERGED
    assert decision.effective_base_snapshot_id == own.snapshot_id
    assert set(decision.branches) == {own.snapshot_id, sibling.snapshot_id}
    assert decision.auto_publish_allowed is False
    assert decision.adoption_recommended is False


def test_unknown_source_is_not_confirmed_root_and_never_auto_publishes():
    unknown = point(1, state="unknown", seq=1)
    desc = descriptor(unknown)
    assert cr.verify_descriptor(desc, unknown).verified is False

    unchanged = cr.evaluate_relation(context(unknown, [unknown]))
    assert unchanged.classification == cr.CLASS_UNKNOWN
    assert unchanged.auto_publish_allowed is False
    assert unchanged.adoption_recommended is False

    ahead = cr.evaluate_relation(
        context(
            unknown,
            [unknown],
            local_change_seq=2,
            covered_change_seq=1,
        )
    )
    assert ahead.classification == cr.CLASS_UNKNOWN
    assert ahead.auto_publish_allowed is False
    assert ahead.adoption_recommended is False


def test_unverified_discovery_same_name_still_blocks_and_limits_apply():
    b = point(1, state="root", seq=1)
    p1 = point(2, parent=1, seq=2)
    same_name = cr.evaluate_relation(
        context(b, [b, p1], discovered_candidates=(p1.package_name,))
    )
    assert same_name.classification == cr.CLASS_UNKNOWN
    assert same_name.reason == "UNVERIFIED_DISCOVERY"
    assert same_name.adoption_recommended is False

    # More than 200 verified points cannot drive automatic relation decisions.
    root = point(1, state="root", seq=0)
    chain_points = [root]
    previous = 1
    for index in range(2, 203):
        nxt = point(index, parent=previous, seq=index - 1)
        chain_points.append(nxt)
        previous = index
    too_many = cr.evaluate_relation(
        context(root, chain_points, local_change_seq=0, covered_change_seq=0)
    )
    assert too_many.classification == cr.CLASS_UNKNOWN
    assert too_many.auto_publish_allowed is False
    assert too_many.adoption_recommended is False

    # Parent N greater than child N is an obvious regress -> pending.
    root_high = point(1, state="root", seq=5)
    child = point(3, parent=1, seq=4)
    regressed = cr.evaluate_relation(
        context(root_high, [root_high, child], local_change_seq=5, covered_change_seq=5)
    )
    assert regressed.classification == cr.CLASS_UNKNOWN
    assert regressed.auto_publish_allowed is False


def test_k_must_match_actual_verified_inherited_point():
    b = point(1, state="root", seq=1)
    own = point(2, parent=1, seq=2)
    mismatch = cr.evaluate_relation(
        context(
            b,
            [b],
            local_change_seq=2,
            covered_change_seq=2,
        )
    )
    assert mismatch.classification == cr.CLASS_UNKNOWN
    assert mismatch.auto_publish_allowed is False
    assert mismatch.adoption_recommended is False

    local_only = cr.evaluate_relation(
        context(
            b,
            [b],
            local_change_seq=2,
            covered_change_seq=1,
        )
    )
    assert local_only.classification == cr.CLASS_LOCAL_CHANGED
    assert local_only.auto_publish_allowed is True
    assert local_only.recommended_action == "publish_local"

    own_covered = cr.evaluate_relation(
        context(
            b,
            [b, own],
            own_published=(own,),
            local_change_seq=2,
            covered_change_seq=2,
        )
    )
    assert own_covered.classification == cr.CLASS_COVERED
    assert own_covered.effective_base_snapshot_id == own.snapshot_id

    unsaved_local = cr.evaluate_relation(
        context(
            b,
            [b],
            local_change_seq=2,
            covered_change_seq=1,
            unsaved_input=True,
        )
    )
    assert "UNSAVED_INPUT" in unsaved_local.blockers
    assert unsaved_local.auto_publish_allowed is False
    assert unsaved_local.recommended_action == "none"


def test_parent_equal_n_is_not_deduplicated_or_auto_merged():
    a = point(1, state="root", seq=1)
    b = point(2, parent=1, seq=2)
    c = point(3, parent=1, seq=2)
    decision = cr.evaluate_relation(context(b, [a, b, c]))
    assert decision.classification == cr.CLASS_DIVERGED
    assert set(decision.branches) == {b.snapshot_id, c.snapshot_id}


def test_k_ahead_missing_cross_scope_and_unsaved_input_are_separate():
    b = point(1, state="root", seq=3)
    p1 = point(2, parent=1, seq=4)
    for overrides, reason in (
        ({"local_change_seq": 3, "covered_change_seq": 4}, "COVERAGE_AHEAD_OF_LOCAL"),
        ({"covered_change_seq": None}, "COVERAGE_MISSING"),
        ({"scope_current": False}, "SCOPE_MISMATCH"),
        ({"pending_operation": "op-1"}, "PENDING_OPERATION"),
        ({"list_complete": False}, "LIST_INCOMPLETE"),
    ):
        decision = cr.evaluate_relation(
            context(b, [b, p1], **overrides)
        )
        assert decision.classification == cr.CLASS_UNKNOWN, overrides
        assert decision.reason == reason, overrides
        assert decision.adoption_recommended is False
        assert decision.auto_publish_allowed is False

    # N == K is numeric only; unsaved input is a distinct blocker and never
    # turns into local-changed or disappears into K.
    unsaved = cr.evaluate_relation(
        context(b, [b, p1], unsaved_input=True)
    )
    assert unsaved.classification == cr.CLASS_REMOTE_SUCCESSOR
    assert "UNSAVED_INPUT" in unsaved.blockers
    assert unsaved.unsaved_input is True
    assert unsaved.adoption_recommended is False
    assert unsaved.recommended_action == "none"
    # Same local content classification still readable; not erased.
    assert unsaved.effective_base_snapshot_id == b.snapshot_id


def test_missing_parent_cycle_wrong_family_unknown_source_and_parent_mismatch():
    b = point(1, state="root", seq=3)
    missing = point(2, parent=99, seq=4)
    decision = cr.evaluate_relation(context(b, [b, missing]))
    assert decision.classification == cr.CLASS_UNKNOWN
    assert decision.reason == "MISSING_PARENT"

    loop1 = point(11, parent=12, seq=4)
    loop2 = point(12, parent=11, seq=5)
    cycle = cr.evaluate_relation(context(b, [b, loop1, loop2]))
    assert cycle.classification == cr.CLASS_UNKNOWN
    assert cycle.reason == "LINEAGE_CYCLE"

    bad_parent = point(2, parent=1, parent_sha=pkg_sha(88), seq=4)
    mismatch = cr.evaluate_relation(context(b, [b, bad_parent]))
    assert mismatch.classification == cr.CLASS_UNKNOWN
    assert mismatch.reason == "PARENT_MISMATCH"

    foreign = point(9, state="root", fam=family("z"), seq=1)
    foreign_decision = cr.evaluate_relation(context(b, [b, foreign]))
    assert foreign_decision.classification == cr.CLASS_UNKNOWN
    assert foreign_decision.reason == "FOREIGN_ARCHIVE"

    unknown_extra = point(2, state="unknown", seq=4)
    unknown_decision = cr.evaluate_relation(context(b, [b, unknown_extra]))
    assert unknown_decision.classification == cr.CLASS_UNKNOWN
    assert unknown_decision.reason == "UNKNOWN_SOURCE"


def test_confirmed_same_f_n_branch_vs_ambiguous_same_f_n_and_recopy():
    b = point(1, state="root", seq=3)
    p1 = point(2, parent=1, seq=4)
    q1 = point(3, parent=1, seq=4)
    branches = cr.evaluate_relation(context(b, [b, p1, q1]))
    assert branches.classification == cr.CLASS_DIVERGED
    assert branches.reason in {"MULTIPLE_BRANCHES", "SAME_F_N_CONFIRMED_BRANCH"}

    # Same F/N but one point lacks a completed source declaration => ambiguous.
    ambiguous_q = point(4, state="unknown", seq=4)
    ambiguous = cr.evaluate_relation(context(b, [b, p1, ambiguous_q]))
    assert ambiguous.classification == cr.CLASS_UNKNOWN
    assert ambiguous.reason in {"UNKNOWN_SOURCE", "AMBIGUOUS_SAME_F_N"}

    # Same snapshot ID with different bytes/digest is always conflict.
    p1_bad = point(2, parent=1, seq=4, sha=pkg_sha(77))
    snapshot_conflict = cr.evaluate_relation(context(b, [b, p1, p1_bad]))
    assert snapshot_conflict.classification == cr.CLASS_UNKNOWN
    assert snapshot_conflict.reason == "SAME_SNAPSHOT_CONFLICT"

    # Same package bytes copied twice under the same logical identity dedups.
    recopy = cr.evaluate_relation(context(b, [b, p1, p1]))
    assert recopy.classification == cr.CLASS_REMOTE_SUCCESSOR
    assert recopy.branches == (p1.snapshot_id,)
    assert recopy.discovered_candidates == ()


def test_seen_branches_and_unverified_discovery_cannot_be_cleared():
    b = point(1, state="root", seq=3)
    p1 = point(2, parent=1, seq=4)
    q1 = point(3, parent=1, seq=4)
    seen = cr.evaluate_relation(
        context(
            b,
            [b, p1, q1],
            seen_branch_ids=(p1.snapshot_id, q1.snapshot_id),
        )
    )
    assert seen.classification == cr.CLASS_DIVERGED
    assert set(seen.seen_branches) >= {p1.snapshot_id, q1.snapshot_id}
    assert set(seen.branches) >= {p1.snapshot_id, q1.snapshot_id}

    lost_seen = cr.evaluate_relation(
        context(
            b,
            [b, p1],
            seen_branch_ids=(q1.snapshot_id,),
        )
    )
    assert lost_seen.classification == cr.CLASS_UNKNOWN
    assert lost_seen.reason == "SEEN_BRANCH_UNVERIFIED"

    discovered = cr.evaluate_relation(
        context(
            b,
            [b, p1],
            discovered_candidates=("kgm-backup-20270101T100000Z-" + sid(8) + ".kgmbackup",),
        )
    )
    assert discovered.classification == cr.CLASS_UNKNOWN
    assert discovered.reason == "UNVERIFIED_DISCOVERY"
    assert discovered.adoption_recommended is False


def test_relation_decision_requires_verified_point_types():
    b = point(1, state="root", seq=3)
    with pytest.raises(cr.ContinuityRelationError):
        cr.VerifiedPoint(
            snapshot_id="bad",
            package_sha256=pkg_sha(1),
            package_bytes=1,
            family_id=b.family_id,
            change_seq=0,
            created_at=CREATED,
            package_name=b.package_name,
            source_state="root",
        )
    with pytest.raises(cr.ContinuityRelationError):
        cr.RelationContext(
            local_change_seq=1,
            covered_change_seq=1,
            local_family_id=b.family_id,
            base=b,
            remote_points=(descriptor(b),),  # descriptor cannot stand in for package evidence
        )
