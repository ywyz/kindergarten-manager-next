"""D2 W6 G15 host degradation: the real ``d1_main`` executor startup wiring.

Covers:
* ``AiExecutor.start`` assigns its thread handle only after a successful
  ``start()``, so a genuine ``threading.Thread.start`` failure leaves no
  never-started thread to join (``dispose()`` confirms "no worker");
* ``_start_ai_executor`` degrades to "(no executor)" for an import /
  construction / real-start failure, keeping the manual path available;
* an *unconfirmed* worker (``dispose()`` returns False) is never released:
  ``build_runtime`` refuses startup, keeps the executor and does **not** release
  the runtime lock.
"""

from __future__ import annotations

import argparse

import pytest

import d1_main
from app.local.ai_executor import AiExecutor


def _args(tmp_path, **overrides):
    values = {
        "data": str(tmp_path / "data"),
        "frontend": str(tmp_path / "frontend"),
        "selftest": False,
        "phase": "first",
        "synthetic_provider_port": None,
        "synthetic_provider_ca": None,
        "synthetic_provider_ip": "127.0.0.1",
        "synthetic_executor_fail": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_ai_executor_start_failure_leaves_no_thread(tmp_path):
    from app.local.runtime import LocalRuntime

    runtime = LocalRuntime(str(tmp_path / "data"), credential_root=str(tmp_path / "cred"))
    runtime.prepare()
    try:
        executor = AiExecutor(
            runtime, thread_factory=d1_main._failing_start_thread_factory
        )
        with pytest.raises(RuntimeError):
            executor.start()
        # The never-started thread is not recorded, so the teardown can honestly
        # confirm "no worker" instead of joining a thread that never ran.
        assert executor._thread is None
        assert executor.is_runnable() is False
        assert executor.dispose() is True
    finally:
        runtime.dispose()


def test_start_ai_executor_construction_failure_degrades(tmp_path, monkeypatch):
    import app.local.ai_executor as ai_executor_mod
    from app.local.runtime import LocalRuntime

    runtime = LocalRuntime(str(tmp_path / "data"), credential_root=str(tmp_path / "cred"))
    runtime.prepare()
    try:
        executor, reason, unconfirmed = d1_main._start_ai_executor(
            runtime, _args(tmp_path, synthetic_executor_fail="construct")
        )
        assert executor is None
        assert "synthetic executor construction failure" in reason
        assert unconfirmed is False
    finally:
        runtime.dispose()


def test_start_ai_executor_import_failure_degrades(tmp_path, monkeypatch):
    import sys

    from app.local.runtime import LocalRuntime

    runtime = LocalRuntime(str(tmp_path / "data"), credential_root=str(tmp_path / "cred"))
    runtime.prepare()
    try:
        # A failed `from app.local.ai_executor import AiExecutor` must degrade to
        # "no executor" instead of failing the whole application.
        monkeypatch.setitem(sys.modules, "app.local.ai_executor", None)
        executor, reason, unconfirmed = d1_main._start_ai_executor(runtime, _args(tmp_path))
        assert executor is None
        assert unconfirmed is False
        assert "Error" in reason and "ai_executor" in reason
    finally:
        runtime.dispose()


def test_start_ai_executor_real_thread_start_failure_degrades(tmp_path):
    from app.local.runtime import LocalRuntime

    runtime = LocalRuntime(str(tmp_path / "data"), credential_root=str(tmp_path / "cred"))
    runtime.prepare()
    try:
        executor, reason, unconfirmed = d1_main._start_ai_executor(
            runtime, _args(tmp_path, synthetic_executor_fail="start")
        )
        # A genuine Thread.start failure with no worker degrades to "no
        # executor"; it never leaves a half-started executor behind.
        assert executor is None
        assert "threads can only be started once" in reason
        assert unconfirmed is False
    finally:
        runtime.dispose()


def test_start_ai_executor_unconfirmed_worker_kept(tmp_path, monkeypatch):
    import app.local.ai_executor as ai_executor_mod
    from app.local.runtime import LocalRuntime

    runtime = LocalRuntime(str(tmp_path / "data"), credential_root=str(tmp_path / "cred"))
    runtime.prepare()

    class UnconfirmedExecutor:
        def __init__(self, *a, **k):
            self.disposed = 0

        def start(self):
            raise RuntimeError("start failed with a live worker")

        def dispose(self):
            self.disposed += 1
            return False

    monkeypatch.setattr(ai_executor_mod, "AiExecutor", UnconfirmedExecutor)
    try:
        executor, reason, unconfirmed = d1_main._start_ai_executor(runtime, _args(tmp_path))
        assert isinstance(executor, UnconfirmedExecutor)
        assert unconfirmed is True
        # dispose was attempted before reporting the worker as unconfirmed.
        assert executor.disposed == 1
    finally:
        runtime.dispose()


def _spy_runtime(monkeypatch):
    import app.local.runtime as runtime_mod

    calls: list = []

    class Spy:
        def __init__(self, *a, **k):
            calls.append(("init", a, k))

        def prepare(self):
            calls.append(("prepare",))

        def dispose(self):
            calls.append(("dispose",))

    monkeypatch.setattr(runtime_mod, "LocalRuntime", Spy)
    return calls


def test_validate_refuses_missing_data_before_runtime(tmp_path, monkeypatch):
    calls = _spy_runtime(monkeypatch)
    for phase, port in (
        ("g15-noexec", None),
        ("w6-ui-verify", None),
        ("w6-ui", 1234),
        ("w6-resources", 1234),
        ("w5-ui", 1234),
    ):
        with pytest.raises(RuntimeError):
            d1_main.build_runtime(
                _args(
                    tmp_path,
                    selftest=True,
                    phase=phase,
                    data=None,
                    synthetic_provider_port=port,
                )
            )
    # No LocalRuntime was ever constructed: no default teacher root was touched.
    assert calls == []


def test_validate_requires_provider_for_ui_phase(tmp_path, monkeypatch):
    calls = _spy_runtime(monkeypatch)
    with pytest.raises(RuntimeError):
        d1_main.build_runtime(
            _args(tmp_path, selftest=True, phase="w6-ui", synthetic_provider_port=None)
        )
    assert calls == []


def test_validate_refuses_provider_for_verify_phase(tmp_path, monkeypatch):
    calls = _spy_runtime(monkeypatch)
    with pytest.raises(RuntimeError):
        d1_main.build_runtime(
            _args(
                tmp_path,
                selftest=True,
                phase="w6-ui-verify",
                synthetic_provider_port=12345,
            )
        )
    assert calls == []


def test_validate_refuses_interactive_injection(tmp_path, monkeypatch):
    calls = _spy_runtime(monkeypatch)
    with pytest.raises(RuntimeError):
        d1_main.build_runtime(
            _args(tmp_path, selftest=False, phase="first", synthetic_provider_port=12345)
        )
    assert calls == []


def test_resource_bundle_check_requires_exact_daily_and_observation_rows():
    from app.local.prompt_bundles import (
        HISTORICAL_BUNDLE_HASHES,
        PROMPT_BUNDLE_MANIFEST,
    )

    def rows(manifest):
        return [
            (
                b["task_type"],
                b["contract_version"],
                b["default_revision"],
                b["bundle_hash"],
            )
            for b in manifest
        ]

    # All 44 frozen manifest rows are literal
    # (task_type, contract_version, default_revision, bundle_hash) quadruples,
    # grouped by task family.  They must never be derived from runtime rows or
    # from production manifest helpers.
    expected_daily = {
        (
            "daily_lesson_split",
            1,
            1,
            "223a77eb9d2f992e910fd59a0d7793e7bb5c63fef1a5e190549c554094db28c5",
        ),
        (
            "daily_process_adapt",
            1,
            1,
            "33dd13f4800ae428f74b157cdaa484abf50588258b6a4a2e00c12af24f0c73e6",
        ),
        (
            "daily_other_activities",
            1,
            1,
            "a952d500a843acaf2f1cfeb851bffa90d93cb4d1026e4836d0d237f271cc135b",
        ),
        (
            "daily_lesson_split",
            1,
            2,
            "16c155a30a898e81d17ddd1a12be9c709cfb68209ce1be9541bb63bfa5b394b1",
        ),
        (
            "daily_process_adapt",
            1,
            2,
            "dd3aaf65c22a600e4aa50b85360f17bf9c2e6395ededdff5d9428491e7e98751",
        ),
        (
            "daily_process_adapt",
            1,
            3,
            "f2c4a308db6d74b0754ce1c9370d5d551f867ad91ca1e0bcb3e39ef713353e4e",
        ),
        (
            "daily_other_activities",
            1,
            2,
            "8ae36b156332244cf91536de3063060d5f9423c3ad375ca22a523c5ce7bf12ff",
        ),
        (
            "daily_lesson_split",
            2,
            1,
            "7de164e06d746bc8b0aae432566cd477a5b1587ae07b4cfd5b962209033f76bf",
        ),
        (
            "daily_process_adapt",
            2,
            1,
            "b731b062128e9b12d5b72ed48647af3f41a6498efb2c51b04417690e09f8d338",
        ),
        (
            "daily_process_adapt",
            3,
            1,
            "efa12997822347c0b2daddae4733c669294d5755f7f601cb7936da28eefbae28",
        ),
        (
            "daily_other_activities",
            1,
            3,
            "d5620c70362bb77685041cab6cd2c2098e787e75dc34e500ac2586aeadec152f",
        ),
        (
            "daily_reflection_generate",
            1,
            1,
            "923f317a101a7a6d00b56c9e207396730161226710f145cea28a438b762302c6",
        ),
        (
            "daily_reflection_generate",
            1,
            2,
            "292fe9087dfd9cdf74aedff8451fa4648c920702db80234917838becb7b80418",
        ),
        (
            "daily_reflection_generate",
            1,
            3,
            "ea6e281a73f1d07d4c9fb7aebfa3233ed73a66d2348aa7d03badc6992447da8a",
        ),
    }
    expected_observation = {
        (
            "game_observation_generate",
            1,
            1,
            "ad7736c073b48aff69f4b11be2847843abe74258e78058c606c3dc8b41ad94af",
        ),
        (
            "game_observation_rewrite",
            1,
            1,
            "00ce1c4125d24c6c15660de9f5c4e7174b91dd64a18960545dd283d142ace470",
        ),
        (
            "game_observation_generate",
            1,
            2,
            "9c8809d2b7c6e93261b1fee0e16324a769db79cd1ffb632d6176db321600772c",
        ),
        (
            "game_observation_rewrite",
            1,
            2,
            "a0d8ec0b587e1e4e1a9d625192b3ac4532a2157e76c412457d1a737fd12e8bce",
        ),
        (
            "game_observation_generate",
            1,
            3,
            "63ba9b179363772ba57b0c1999cc9430bda481c3af47904bdef07146c7cd83d7",
        ),
        (
            "game_observation_rewrite",
            1,
            3,
            "54e74ba73b30e4ee0a58a0678781cd7be9ccd5b349ea83152817ffc2436167bf",
        ),
    }
    expected_weekly = {
        (
            "weekly_games_select",
            2,
            1,
            "da07ef1e2b13a1008a93ad1b483584f2eb783bab899baf17ade38b0876a98d19",
        ),
        (
            "weekly_key_week_focus",
            1,
            1,
            "7bdc3b3a49f7b0aa852f6fa30945ec5b7d2b5280ea17f06f8252a0877f2bb1d5",
        ),
        (
            "weekly_environment_setup",
            1,
            1,
            "4440671ab39cee4d70b1348a89884f3374c2dc34bd604f98932ef1ed88f76daa",
        ),
        (
            "weekly_habit_culture",
            1,
            1,
            "9329fd4ad3b20f1e626a429fc5d058c46cf5b591bbf33771c00a73ac7fc7ece5",
        ),
        (
            "weekly_home_cooperation",
            1,
            1,
            "14196bd647c9ad632926637d7cd1187df333345b4ecff79d6b74bd0fe898effe",
        ),
        (
            "weekly_materials_generate",
            2,
            1,
            "5aa3f9bb73094b3b7772680dc48ae4ca9f4dcd903682d46773ef311c44416b82",
        ),
    }
    expected_weekly_domain = {
        (
            "weekly_activity_domain",
            1,
            1,
            "95f4fb70864e13996815833a3ecd5df6a60aa0e91bfbcd4fc8ca80275844aafe",
        ),
    }
    expected_listening = {
        (
            "listening_note_draft",
            1,
            1,
            "542f480f7725b52fa199b393b31da8b6fc63536d3645f8fa9eba4ed6e4330941",
        ),
        (
            "listening_note_draft",
            1,
            2,
            "9ea7c035fef086d2f01aaa4965cbc23f00dcc942e88e02a97e36253e1e11f976",
        ),
        (
            "listening_note_draft",
            1,
            3,
            "3f743197ad6cd4ed6dcff140087f61f481edf0d629c4bccaea6c940ee9e0573d",
        ),
        (
            "listening_domain_evaluate",
            1,
            1,
            "9c0e6fe07361032b665f67e5245a393d74f4d9e8714f68ce061844f8694d2a0b",
        ),
        (
            "listening_domain_evaluate",
            1,
            2,
            "5abdd3612afe6910bcb60b4b58dcd3e716bade199cbfcf997ec0952fa9c444b0",
        ),
        (
            "listening_group_notes",
            1,
            1,
            "7d6a4a8cd5cc13a633c8e9a44d925eb55d21cb2a0122e3023f0d67c341b24bab",
        ),
        (
            "listening_group_notes",
            1,
            2,
            "095747c36ca5dfe887e24fdb48d4d971baa43c1dabbf6a21abd025abc7cc3d33",
        ),
        (
            "listening_group_notes",
            1,
            3,
            "1200a246fcbbe6cb4bd312f6d9863c411138f687c74e94b2af7b841e354db403",
        ),
        (
            "listening_goal_suggest",
            1,
            1,
            "51151057611df43998c942f48b8aac20270daea64170d244c748fed860c242c2",
        ),
        (
            "listening_goal_suggest",
            1,
            2,
            "2cc9983fbb3a00f22cfdf596e226eddef285ae1ef1957e301eb222a9d75c7553",
        ),
    }
    expected_curriculum = {
        (
            "curriculum_split",
            1,
            1,
            "dcf5d53a0d75cf2668bdbfa6f711f1b3e2bd0a0529ba772b6ccb1996945a8bc1",
        ),
        (
            "curriculum_review",
            1,
            1,
            "03d0faf6530a5c18b9e0258fecfd7078fc1240f56444a984cfbfd91085d9b8dc",
        ),
        (
            "curriculum_edit",
            1,
            1,
            "0e8d035142e239029a4ef27ada657994bf2e2241fe21ea5b2b2f57b09de535ee",
        ),
    }
    expected_config = {
        (
            "class_game_config_extract",
            1,
            1,
            "e3c227d2e71c6669eb1b24f08b401d368ccec8cabccc92724fdc03a547e28bfb",
        ),
    }
    expected_directional = {
        (
            "directional_revision",
            1,
            1,
            "6540ce21570f1c89b1238994ac0b609d9b91cd6e924155f62fca397bb4957438",
        ),
        (
            "directional_revision",
            1,
            2,
            "336e54253b14889e145db4691e7fda167d7371268764187dcafc2d1835083ab8",
        ),
        (
            "directional_revision",
            1,
            3,
            "388f5e86dc9553c3975c1896cfcb6f04babb505e6d93225663b241a80560a271",
        ),
    }
    expected = (
        expected_daily
        | expected_observation
        | expected_weekly
        | expected_weekly_domain
        | expected_listening
        | expected_curriculum
        | expected_config
        | expected_directional
    )
    # Same-version historical conflict: the original 15-row list carried
    # ("daily_other_activities", 1, 2, 4700755f...), while the current fixed
    # contract ships 8ae36b15... for that exact triple.  The current manifest
    # must match 8ae36b15...; the original digest remains an accepted
    # historical archive hash rather than being silently discarded.
    assert (
        "4700755f7c65380c628bba4104d8f210ec3b6fea6656814f80eb81d593f87a75"
        in HISTORICAL_BUNDLE_HASHES[("daily_other_activities", 1, 2)]
    )
    exact = rows(PROMPT_BUNDLE_MANIFEST)
    assert len(exact) == 44
    assert len(set(exact)) == 44
    assert len({r[:3] for r in exact}) == 44
    assert len(expected) == 44
    assert set(exact) == expected
    assert {r for r in exact if r[0].startswith("daily_")} == expected_daily
    assert {
        r for r in exact if r[0].startswith("game_observation_")
    } == expected_observation
    assert {r for r in exact if r[0].startswith("weekly_")} == (
        expected_weekly | expected_weekly_domain
    )
    assert {
        r
        for r in exact
        if r[0].startswith("weekly_") and r[0] != "weekly_activity_domain"
    } == expected_weekly
    assert {
        r for r in exact if r[0] == "weekly_activity_domain"
    } == expected_weekly_domain
    assert {
        r for r in exact if r[0].startswith("listening_")
    } == expected_listening
    assert {
        r for r in exact if r[0].startswith("curriculum_")
    } == expected_curriculum
    assert {
        r for r in exact if r[0] == "class_game_config_extract"
    } == expected_config
    assert {
        r for r in exact if r[0].startswith("directional_")
    } == expected_directional
    assert d1_main._bundle_rows_match_manifest(exact, PROMPT_BUNDLE_MANIFEST)

    assert not d1_main._bundle_rows_match_manifest(
        [r for r in exact if r[2] == 1], PROMPT_BUNDLE_MANIFEST
    )
    assert not d1_main._bundle_rows_match_manifest(
        exact[:-1], PROMPT_BUNDLE_MANIFEST
    )
    assert not d1_main._bundle_rows_match_manifest(
        [r for r in exact if not (r[0] == "daily_process_adapt" and r[2] == 3)],
        PROMPT_BUNDLE_MANIFEST,
    )
    unknown = list(exact)
    unknown[0] = (unknown[0][0], unknown[0][1], 99, unknown[0][3])
    assert not d1_main._bundle_rows_match_manifest(unknown, PROMPT_BUNDLE_MANIFEST)
    wrong_hash = list(exact)
    wrong_hash[0] = (*wrong_hash[0][:3], "0" * 64)
    assert not d1_main._bundle_rows_match_manifest(wrong_hash, PROMPT_BUNDLE_MANIFEST)
    assert not d1_main._bundle_rows_match_manifest(
        exact + [exact[0]], PROMPT_BUNDLE_MANIFEST
    )

    # Removing either observation row, or changing either observation hash,
    # must be rejected independently of the daily rows.
    for protected_row in expected_observation | expected_weekly:
        assert not d1_main._bundle_rows_match_manifest(
            [r for r in exact if r != protected_row],
            PROMPT_BUNDLE_MANIFEST,
        )
        changed = [
            (*r[:3], "0" * 64) if r == protected_row else r for r in exact
        ]
        assert not d1_main._bundle_rows_match_manifest(
            changed, PROMPT_BUNDLE_MANIFEST
        )
    assert not d1_main._bundle_rows_match_manifest(
        exact + [next(iter(expected_observation))], PROMPT_BUNDLE_MANIFEST
    )

    # Every one of the 44 frozen rows must be independently protected against
    # a hash rewrite, row deletion, row duplication, or triple tampering.
    for protected_row in expected:
        assert not d1_main._bundle_rows_match_manifest(
            [r for r in exact if r != protected_row],
            PROMPT_BUNDLE_MANIFEST,
        )
        replacement_hash = (
            "0" * 64 if protected_row[3] != "0" * 64 else "1" * 64
        )
        changed_hash = [
            (*r[:3], replacement_hash) if r == protected_row else r
            for r in exact
        ]
        assert not d1_main._bundle_rows_match_manifest(
            changed_hash, PROMPT_BUNDLE_MANIFEST
        )
        assert not d1_main._bundle_rows_match_manifest(
            exact + [protected_row], PROMPT_BUNDLE_MANIFEST
        )
        tampered_triples = (
            (protected_row[0], protected_row[1], 99, protected_row[3]),
            (protected_row[0], 99, protected_row[2], protected_row[3]),
            (
                protected_row[0] + "_unexpected",
                protected_row[1],
                protected_row[2],
                protected_row[3],
            ),
        )
        for tampered in tampered_triples:
            changed_triple = [
                tampered if r == protected_row else r for r in exact
            ]
            assert not d1_main._bundle_rows_match_manifest(
                changed_triple, PROMPT_BUNDLE_MANIFEST
            )


def test_w6_resources_requires_explicit_data_before_runtime(tmp_path, monkeypatch):
    calls = _spy_runtime(monkeypatch)
    namespace = _args(
        tmp_path,
        selftest=True,
        phase="w6-resources",
        data=None,
        synthetic_provider_port=1234,
    )
    namespace.out = str(tmp_path / "out.json")
    with pytest.raises(RuntimeError):
        d1_main.run_w6_resources(namespace)
    assert calls == []


def test_build_runtime_refuses_and_keeps_lock_on_unconfirmed_worker(
    tmp_path, monkeypatch
):
    import app.local.ai_executor as ai_executor_mod
    import app.local.runtime as runtime_mod

    disposed: list[bool] = []

    class FakeRuntime:
        def __init__(self, data=None, **kwargs):
            self.data_dir = tmp_path
            self.db_path = tmp_path / "fake.db"
            self.credential_root = tmp_path / "cred"
            self.launch_id = None
            self.ai_executor = None

        def prepare(self):
            return None

        def dispose(self):
            disposed.append(True)

        def session(self):  # pragma: no cover - never reached
            raise AssertionError("session() must not be used here")

    class UnconfirmedExecutor:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("start failed with a live worker")

        def dispose(self):
            return False

    monkeypatch.setattr(runtime_mod, "LocalRuntime", FakeRuntime)
    monkeypatch.setattr(ai_executor_mod, "AiExecutor", UnconfirmedExecutor)
    with pytest.raises(d1_main._ExecutorUnconfirmed):
        d1_main.build_runtime(_args(tmp_path))
    # The runtime lock is deliberately not released for an unconfirmed worker.
    assert disposed == []
