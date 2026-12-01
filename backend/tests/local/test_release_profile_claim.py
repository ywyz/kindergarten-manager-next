"""Stable plans profile never claims hidden-module AI tasks."""

from __future__ import annotations

import uuid

from app.local import ai_task_service, listening_ai_service
from app.local import release_profile as profiles
from app.local.base import utc_now
from tests.local import test_listening_ai_executor as _listening_fixture


def test_stable_profile_skips_pending_listening_task_without_rewriting_it():
    case = _listening_fixture.ListeningAIExecutorTests(
        methodName="test_fake_worker_note_photo_only_and_domain"
    )
    case.setUp()
    try:
        created, _ = listening_ai_service.create_task(
            case.session,
            runtime=case.runtime,
            profile_id=case.profile_id,
            record_id=case.record_id,
            domain="health",
            group_id=None,
            task_type="listening_domain_evaluate",
            expected_revision=case.revision,
            request_id=str(uuid.uuid4()),
        )
        case.runtime.release_profile = profiles.STABLE_PLANS
        assert ai_task_service.claim_next(
            case.runtime, now=utc_now(), started_ticks=12
        ) is None
        recovery = ai_task_service.recover_on_start(
            case.session,
            now=utc_now(),
            release_profile=profiles.STABLE_PLANS,
        )
        assert recovery == {
            "paused": 0, "unknown": 0, "execution_ended": 0
        }
        revoked = ai_task_service.revoke_all_for_close(
            case.session,
            now=utc_now(),
            release_profile=profiles.STABLE_PLANS,
        )
        assert revoked == {"paused": 0, "unknown": 0, "touched": 0}
        task = listening_ai_service.get_task(
            case.session,
            profile_id=case.profile_id,
            record_id=case.record_id,
            task_id=created["task_id"],
        )
        assert task["status"] == "pending"

        case.runtime.release_profile = profiles.FULL
        claim = ai_task_service.claim_next(
            case.runtime, now=utc_now(), started_ticks=12
        )
        assert claim is not None
        assert claim.task_type == "listening_domain_evaluate"
        assert claim.source_kind == "one_to_one_listening"
    finally:
        case.doCleanups()
