"""Stable plans-only release profile and hidden-module API refusal."""

from __future__ import annotations

from pathlib import Path
import uuid

from fastapi.testclient import TestClient

from app.local import daily_plan_service, profile_service, release_profile as profiles
from app.local.app import create_local_app
from app.local.errors import LocalModuleUnavailable
from app.local.normalize import normalize_initialization
from app.local.runtime import LocalRuntime


def test_only_frozen_validated_stable_identity_restricts_modules():
    assert (
        profiles.resolve_release_profile(
            frozen=False, identity_valid=True, channel="stable"
        )
        == profiles.FULL
    )
    assert (
        profiles.resolve_release_profile(
            frozen=True, identity_valid=False, channel="stable"
        )
        == profiles.STABLE_PLANS
    )
    assert (
        profiles.resolve_release_profile(
            frozen=True, identity_valid=False, channel=None
        )
        == profiles.STABLE_PLANS
    )
    assert (
        profiles.resolve_release_profile(
            frozen=True, identity_valid=True, channel="preview"
        )
        == profiles.FULL
    )
    assert (
        profiles.resolve_release_profile(
            frozen=True, identity_valid=True, channel="stable"
        )
        == profiles.STABLE_PLANS
    )


def test_stable_profile_allows_only_plan_modules_and_fulldays_keep_hidden():
    stable = profiles.allowed_modules(profiles.STABLE_PLANS)
    assert set(stable) == {
        "workbench", "todos", "daily", "weekly", "collaboration", "settings"
    }
    for module in profiles.HIDDEN_MODULES:
        assert not profiles.module_enabled(profiles.STABLE_PLANS, module)
        assert profiles.module_enabled(profiles.FULL, module)
    assert profiles.task_enabled(
        profiles.STABLE_PLANS,
        source_kind="daily_plan",
        task_type="daily_lesson_split",
    )
    assert profiles.task_enabled(
        profiles.STABLE_PLANS,
        source_kind="weekly_plan",
        task_type="weekly_games_select",
    )
    assert not profiles.task_enabled(
        profiles.STABLE_PLANS,
        source_kind="game_observation",
        task_type="game_observation_generate",
    )
    assert not profiles.task_enabled(
        profiles.STABLE_PLANS,
        source_kind="one_to_one_listening",
        task_type="listening_note_draft",
    )
    assert not profiles.task_enabled(
        profiles.STABLE_PLANS,
        source_kind="curriculum_deliberation",
        task_type="curriculum_review",
    )
    assert profiles.task_enabled(
        profiles.STABLE_PLANS,
        source_kind="directional_revision",
        task_type="directional_revision",
        listening_record_id=None,
    )
    assert not profiles.task_enabled(
        profiles.STABLE_PLANS,
        source_kind="directional_revision",
        task_type="directional_revision",
        listening_record_id="listen-1",
    )


def test_stable_http_guard_blocks_hidden_module_paths_only():
    for path in (
        "/api/observations",
        "/api/observations/obs-1",
        "/api/observation-exports/preview",
        "/api/listening/records",
        "/api/listening-exports/preview",
        "/api/local/curriculum-deliberations",
        "/api/local/curriculum-deliberations/record-1/word",
        "/api/local/ai/observation-tasks",
    ):
        assert not profiles.http_path_enabled(profiles.STABLE_PLANS, path)
        assert profiles.http_path_enabled(profiles.FULL, path)
    for path in (
        "/api/local/context",
        "/api/daily-plans",
        "/api/weekly-plans",
        "/api/weekly-exports/preview",
        "/api/local/ai/tasks",
        "/api/local/todos",
    ):
        assert profiles.http_path_enabled(profiles.STABLE_PLANS, path)


def test_stable_app_refuses_hidden_http_paths_before_handlers(tmp_path: Path):
    runtime = LocalRuntime(
        tmp_path / "data", credential_root=tmp_path / "credentials"
    )
    runtime.prepare()
    port = 43127
    token = "synthetic-session-token"
    app = create_local_app(
        port=port,
        session_token=token,
        runtime=runtime,
        release_profile=profiles.STABLE_PLANS,
    )
    headers = {
        "X-App-Session": token,
        "Origin": f"http://127.0.0.1:{port}",
    }
    try:
        with TestClient(
            app, base_url=f"http://127.0.0.1:{port}", headers=headers
        ) as client:
            for path in (
                "/api/observations",
                "/api/observation-exports/not-a-real-export/meta",
                "/api/listening/records",
                "/api/listening-exports/not-a-real-export/meta",
                "/api/local/curriculum-deliberations",
                "/api/local/ai/observation-tasks",
            ):
                response = client.get(path)
                assert response.status_code == 404, (path, response.text)
                assert response.json()["error"]["code"] == (
                    LocalModuleUnavailable.code
                )

            listening_scope = {
                "request_id": str(uuid.uuid4()),
                "scope": {
                    "kind": "listening_record",
                    "record_id": "listen-1",
                    "version": 1,
                    "field": "text",
                },
                "field_text": "原稿",
                "selection": {"start": 0, "end": 1, "text": "原"},
                "instruction": "改得更好",
            }
            blocked_direction = client.post(
                "/api/local/directional-revisions", json=listening_scope
            )
            assert blocked_direction.status_code == 404
            assert blocked_direction.json()["error"]["code"] == (
                LocalModuleUnavailable.code
            )
            weekly_scope = {
                **listening_scope,
                "request_id": str(uuid.uuid4()),
                "scope": {
                    "kind": "weekly_record",
                    "record_id": "week-1",
                    "version": 1,
                    "field": "theme",
                },
            }
            weekly_direction = client.post(
                "/api/local/directional-revisions", json=weekly_scope
            )
            assert weekly_direction.status_code != 404
            assert weekly_direction.json()["error"]["code"] != (
                LocalModuleUnavailable.code
            )

            allowed = client.get("/api/local/context")
            assert allowed.status_code == 200
            assert allowed.json()["status"] == "uninitialized"
            assert app.state.release_profile == profiles.STABLE_PLANS
            assert runtime.release_profile == profiles.STABLE_PLANS
    finally:
        runtime.dispose()


def test_stable_prompt_list_and_hidden_prompt_edits_are_filtered(tmp_path: Path):
    runtime = LocalRuntime(
        tmp_path / "prompt-data", credential_root=tmp_path / "prompt-credentials"
    )
    runtime.prepare()
    with runtime.session() as session:
        profile_service.initialize(
            session,
            normalize_initialization(
                request_id=str(uuid.uuid4()),
                display_name="合成教师",
                class_name="合成中班",
                grade="middle",
                term_name="合成学期",
                start_date="2026-09-01",
                end_date="2027-07-15",
                school_name="合成园",
            ),
        )
    port = 43128
    token = "synthetic-session-token"
    app = create_local_app(
        port=port,
        session_token=token,
        runtime=runtime,
        release_profile=profiles.STABLE_PLANS,
    )
    try:
        with TestClient(
            app,
            base_url=f"http://127.0.0.1:{port}",
            headers={"X-App-Session": token},
        ) as client:
            listed = client.get("/api/local/ai/prompts?scope=all")
            assert listed.status_code == 200, listed.text
            task_types = {
                item["task_type"] for item in listed.json().get("items", [])
            }
            assert "daily_lesson_split" in task_types
            assert any(item.startswith("weekly_") for item in task_types)
            for hidden in profiles.HIDDEN_TASK_TYPES:
                assert hidden not in task_types
            for hidden in (
                "game_observation_generate",
                "listening_note_draft",
                "curriculum_review",
            ):
                response = client.get(f"/api/local/ai/prompts/{hidden}")
                assert response.status_code == 404, response.text
                assert response.json()["error"]["code"] == (
                    LocalModuleUnavailable.code
                )
    finally:
        runtime.dispose()
