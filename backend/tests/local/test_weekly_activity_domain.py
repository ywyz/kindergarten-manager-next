"""Offline weekly activity-domain judgement contract/service tests."""

from __future__ import annotations

import pytest

from app.local import (
    prompt_bundles,
    weekly_activity_domain_contracts as contracts,
    weekly_activity_domain_service as service,
)


def test_task_registered_for_the_formal_lifecycle():
    assert contracts.TASK_TYPE in prompt_bundles.REGISTERED_TASK_TYPES
    entries = [
        bundle
        for bundle in prompt_bundles.PROMPT_BUNDLE_MANIFEST
        if bundle["task_type"] == contracts.TASK_TYPE
    ]
    assert len(entries) == 1
    assert entries[0]["default_revision"] == 1
    assert set(entries[0]["guidance_defaults_json"]) == {"domain"}


def test_candidate_must_be_one_of_the_five_domains():
    assert contracts.validate_candidate({"domain": "社会"}) == {"domain": "社会"}
    for bad in ({"domain": "数学"}, {"domain": "社会", "reason": "x"}, {}, {"domain": ""}):
        with pytest.raises(contracts.DomainCandidateError):
            contracts.validate_candidate(bad)


def test_explicit_domain_is_detected_and_never_rejudged():
    assert contracts.explicit_domain("语言：牵牛花") == "语言"
    assert contracts.explicit_domain("社会:合作") == "社会"
    assert contracts.explicit_domain("美好的礼貌用语") is None
    assert contracts.explicit_domain("语言：") is None
    assert contracts.explicit_domain("美术：颜色") is None


def test_input_requires_a_title_and_bounded_context():
    clean = contracts.validate_input(
        {"title": "美好的礼貌用语", "objectives": None, "process": None, "grade": "middle"}
    )
    assert clean["title"] == "美好的礼貌用语"
    with pytest.raises(contracts.DomainInputError):
        contracts.validate_input(
            {"title": "   ", "objectives": None, "process": None, "grade": "middle"}
        )
    with pytest.raises(contracts.DomainInputError):
        contracts.validate_input(
            {"title": "活动", "objectives": None, "process": None, "grade": "college"}
        )
