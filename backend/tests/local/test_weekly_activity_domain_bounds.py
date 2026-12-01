"""Offline: long lesson context is bounded; one bad day is isolated."""

from __future__ import annotations

import pytest

from app.local import weekly_activity_domain_contracts as contracts


LONG_PROCESS = "小组练习与同伴商定后轮流表达感谢。" * 400


def test_a_long_legal_process_is_excerpted_not_rejected():
    assert len(LONG_PROCESS) > contracts.MAX_PROCESS_CHARS
    clean = contracts.validate_input(
        {"title": "美好的礼貌用语", "objectives": None, "process": LONG_PROCESS, "grade": "middle"}
    )
    assert clean["process"] == LONG_PROCESS[: contracts.MAX_PROCESS_CHARS]
    assert clean["title"] == "美好的礼貌用语"


def test_the_excerpt_is_deterministic_for_the_same_source():
    payload = {"title": "美好的礼貌用语", "objectives": "观察", "process": LONG_PROCESS, "grade": "middle"}
    first = contracts.validate_input(payload)
    second = contracts.validate_input(payload)
    assert first == second
    assert contracts.domain_cache_title(first["title"]) == "美好的礼貌用语"
