"""Stable-release capability profile.

A trustworthy frozen package whose packaged identity declares either the
stable or preview channel opens the full module set. Source checkouts also keep
every module. A frozen package with a missing, damaged or unknown identity
stays restricted to the plan modules, because it cannot be trusted as a valid
release package. The profile is computed from the trusted package identity,
never from an environment variable, command-line switch or front-end
preference.
"""

from __future__ import annotations

FULL = "full"
STABLE_PLANS = "stable-plans"
PROFILES = (FULL, STABLE_PLANS)

MODULES = (
    "workbench",
    "todos",
    "daily",
    "weekly",
    "observations",
    "listening",
    "curriculum",
    "collaboration",
    "settings",
)
HIDDEN_MODULES = ("observations", "listening", "curriculum")
STABLE_MODULES = tuple(module for module in MODULES if module not in HIDDEN_MODULES)

OBSERVATION_TASK_TYPES = (
    "game_observation_generate",
    "game_observation_rewrite",
)
LISTENING_TASK_TYPES = (
    "listening_note_draft",
    "listening_domain_evaluate",
    "listening_group_notes",
    "listening_goal_suggest",
)
CURRICULUM_TASK_TYPES = (
    "curriculum_split",
    "curriculum_review",
    "curriculum_edit",
)
HIDDEN_TASK_TYPES = (
    *OBSERVATION_TASK_TYPES,
    *LISTENING_TASK_TYPES,
    *CURRICULUM_TASK_TYPES,
)
HIDDEN_SOURCE_KINDS = (
    "game_observation",
    "one_to_one_listening",
    "curriculum_deliberation",
)
HIDDEN_HTTP_PREFIXES = (
    "/api/observations",
    "/api/observation-exports",
    "/api/listening",
    "/api/listening-exports",
    "/api/local/curriculum-deliberations",
    "/api/local/ai/observation-tasks",
)


def normalize_profile(value: object) -> str:
    return value if value in PROFILES else FULL


def resolve_release_profile(
    *, frozen: bool, identity_valid: bool, channel: str | None
) -> str:
    """A frozen package is restricted unless its identity is a known channel.

    Source runs keep the full suite.  Both the stable and preview channels are
    valid, trusted release identities and therefore open every module.  A
    frozen package with a missing/damaged identity or an unknown channel stays
    restricted rather than silently opening the held modules.
    """
    if not frozen:
        return FULL
    if identity_valid and channel in ("stable", "preview"):
        return FULL
    return STABLE_PLANS


def allowed_modules(profile: object) -> tuple[str, ...]:
    return STABLE_MODULES if normalize_profile(profile) == STABLE_PLANS else MODULES


def module_enabled(profile: object, module: object) -> bool:
    return module in allowed_modules(profile)


def task_type_enabled(profile: object, task_type: object) -> bool:
    if normalize_profile(profile) != STABLE_PLANS:
        return True
    return task_type not in HIDDEN_TASK_TYPES


def task_enabled(
    profile: object,
    *,
    source_kind: object,
    task_type: object,
    listening_record_id: object = None,
) -> bool:
    if normalize_profile(profile) != STABLE_PLANS:
        return True
    if source_kind in HIDDEN_SOURCE_KINDS:
        return False
    if task_type in HIDDEN_TASK_TYPES:
        return False
    # Directional revision is a shared weekly capability, but a revision that
    # targets a hidden listening record belongs to the hidden module.
    if task_type == "directional_revision" and listening_record_id is not None:
        return False
    return True


def http_path_enabled(profile: object, path: str) -> bool:
    if normalize_profile(profile) != STABLE_PLANS:
        return True
    return not any(
        path == prefix or path.startswith(prefix + "/")
        for prefix in HIDDEN_HTTP_PREFIXES
    )


__all__ = [
    "FULL",
    "STABLE_PLANS",
    "PROFILES",
    "MODULES",
    "HIDDEN_MODULES",
    "STABLE_MODULES",
    "HIDDEN_TASK_TYPES",
    "HIDDEN_SOURCE_KINDS",
    "HIDDEN_HTTP_PREFIXES",
    "normalize_profile",
    "resolve_release_profile",
    "allowed_modules",
    "module_enabled",
    "task_type_enabled",
    "task_enabled",
    "http_path_enabled",
]
