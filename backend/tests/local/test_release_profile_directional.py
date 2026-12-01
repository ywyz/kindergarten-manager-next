"""Stable profile directional revision boundaries: listening blocked, weekly kept."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.local import release_profile as profiles
from app.local.app import create_local_app
from app.local.models import LocalAICandidate
from tests.local import test_directional_revision as _directional


def _stable_client(runtime, port: int):
    token = "synthetic-directional-session"
    app = create_local_app(
        port=port,
        session_token=token,
        runtime=runtime,
        release_profile=profiles.STABLE_PLANS,
    )
    return TestClient(
        app,
        base_url=f"http://127.0.0.1:{port}",
        headers={
            "X-App-Session": token,
            "Origin": f"http://127.0.0.1:{port}",
        },
    )


def test_stable_profile_blocks_listening_directional_create_and_read():
    case = _directional.DirectionalServiceTests(
        methodName="test_http_subset_scope_and_get"
    )
    case.setUp()
    try:
        text = "小明说：老师你看。"
        result, created = case._create(
            scope=case._record_scope(),
            field_text=text,
            selection=_directional._selection(text),
            instruction="改语气",
        )
        assert created
        with _stable_client(case.runtime, 43231) as client:
            read = client.get(
                f"/api/local/directional-revisions/{result['id']}"
            )
            assert read.status_code == 404, read.text
            assert read.json()["error"]["code"] == "MODULE_UNAVAILABLE"
            body = {
                "request_id": str(uuid.uuid4()),
                "scope": {
                    "kind": "listening_record",
                    "record_id": case.record_id,
                    "version": case.revision,
                    "domain": "health",
                    "group_id": case.group_id,
                    "field": "listening_text",
                },
                "field_text": text,
                "selection": _directional._selection(text),
                "instruction": "改语气",
            }
            for _attempt in range(2):
                created_response = client.post(
                    "/api/local/directional-revisions", json=body
                )
                assert created_response.status_code == 404, created_response.text
                assert (
                    created_response.json()["error"]["code"]
                    == "MODULE_UNAVAILABLE"
                )
    finally:
        case.doCleanups()


def test_stable_profile_keeps_weekly_directional_read_available():
    case = _directional.DirectionalWeeklyTests(
        methodName="test_weekly_candidate_uses_current_draft_and_old_candidate_source"
    )
    case.setUp()
    try:
        _task_id, candidate_id = case._succeed_games()
        candidate = case.session.get(LocalAICandidate, candidate_id)
        name = candidate.raw_candidate_json["outdoor_game_slots"][
            "collective_1"
        ]["name"]
        task, created = case._create_candidate_task(
            candidate_id=candidate_id,
            version=case.version,
            field="slot.collective_1.name",
            field_text=name,
            selection=_directional._selection(name),
        )
        assert created
        with _stable_client(case.runtime, 43232) as client:
            read = client.get(
                f"/api/local/directional-revisions/{task['id']}"
            )
            assert read.status_code == 200, read.text
            assert read.json()["id"] == task["id"]
    finally:
        case.doCleanups()
