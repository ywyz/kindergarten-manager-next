"""D2 W2 package prompt bundles and pure contract validation.

This module is the *package manifest* source of truth for the three daily
prompt bundles (engineering spec §5.3, §7 W2), plus the two observation
bundles registered as data for the later E06/E07 slices. The frozen contract
v1 / default revision 1 literals are the D2 initial snapshot adopted from the
W1 migration ``20261017_0004_local``; they are reproduced here as plain data so
the runtime never imports the Alembic migration module. ``bundle_hash`` uses
the same canonical-JSON algorithm as the migration, so a bundle registered by
this manifest hashes identically to the seeded row.

Responsibilities:

* register the manifest bundles and advance each personal prompt head's
  ``required_contract_version`` / ``latest_default_revision`` atomically
  (``sync_prompt_bundles``); the same key with different content is refused
  and an already-newer registered contract is never silently downgraded;
* validate a model candidate against the frozen output contract with a local,
  dependency-free (Pydantic-only) recursive ``extra=forbid`` schema:
  six nullable split strings, adapt-process-only, other-activities with at
  least one board, exactly one collective and one free_choice morning group
  each holding exactly one game, no unknown IDs / reflection / explicit null,
  and the engineering capacity caps.

Task-source projection, calendar ±7-day context, execution version pinning
and candidate adoption are W3/W4 and are deliberately *not* implemented here.
"""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ids import new_opaque_id
from app.local import (
    config_ai_contracts,
    curriculum_ai_contracts,
    directional_revision_contracts,
    weekly_activity_domain_contracts,
)
from app.local.base import utc_now
from app.local.errors import (
    LocalPromptBundleConflict,
    LocalPromptContractRegression,
    LocalStorageError,
    LocalValidationError,
)
from app.local.models import (
    LocalPersonalPromptHead,
    LocalPersonalPromptVersion,
    LocalProfile,
    LocalPromptBundle,
)
from app.local.tx import begin_immediate, rollback

# Daily task types remain the only UI/executable set in this slice.  The
# observation types are registered data for the later E06/E07 slices; they must
# not become visible in prompt editors or claimable by the existing daily
# worker merely because their bundles exist.
TASK_TYPES: tuple[str, ...] = (
    "daily_lesson_split",
    "daily_process_adapt",
    "daily_other_activities",
    "daily_reflection_generate",
)
# The original three daily types are the hard initialization gate.  A new
# package task (including reflection) may seed a personal prompt when present,
# but must not block manual setup on an older/degraded package.
INITIAL_REQUIRED_TASK_TYPES: tuple[str, ...] = (
    "daily_lesson_split",
    "daily_process_adapt",
    "daily_other_activities",
)
OBSERVATION_TASK_TYPES: tuple[str, ...] = (
    "game_observation_generate",
    "game_observation_rewrite",
)
WEEKLY_TASK_TYPES: tuple[str, ...] = (
    "weekly_games_select",
    "weekly_key_week_focus",
    "weekly_environment_setup",
    "weekly_habit_culture",
    "weekly_home_cooperation",
    "weekly_materials_generate",
)
LISTENING_TASK_TYPES: tuple[str, ...] = (
    "listening_note_draft",
    "listening_domain_evaluate",
    "listening_group_notes",
    "listening_goal_suggest",
)
CONFIG_TASK_TYPES: tuple[str, ...] = config_ai_contracts.TASK_TYPES
CURRICULUM_TASK_TYPES: tuple[str, ...] = curriculum_ai_contracts.TASK_TYPES
DIRECTIONAL_TASK_TYPES: tuple[str, ...] = (
    directional_revision_contracts.TASK_TYPE,
)
# Purpose-built weekly task: judge the five-domain label of an unlabelled
# collective-activity title.  Registered so the formal lifecycle can pin and
# validate it; its own contract module owns the schema and guidance.
WEEKLY_DOMAIN_TASK_TYPES: tuple[str, ...] = (
    weekly_activity_domain_contracts.TASK_TYPE,
)
NEW_TASK_TYPES: tuple[str, ...] = (
    OBSERVATION_TASK_TYPES
    + WEEKLY_TASK_TYPES
    + LISTENING_TASK_TYPES
    + CONFIG_TASK_TYPES
    + CURRICULUM_TASK_TYPES
    + DIRECTIONAL_TASK_TYPES
    + WEEKLY_DOMAIN_TASK_TYPES
)
REGISTERED_TASK_TYPES: tuple[str, ...] = TASK_TYPES + NEW_TASK_TYPES
# Missing personal heads are backfilled for these newly added task types only.
# Existing daily/reflection text and revisions are never rewritten.
BACKFILL_TASK_TYPES: tuple[str, ...] = NEW_TASK_TYPES + ("daily_reflection_generate",)

# Package contract delivered by this application build. A future build that
# ships contract 2 or default r2/r3 only has to add manifest entries and bump
# these; the sync path already advances heads and never rewrites personal text.
PACKAGE_CONTRACT_VERSION = 1
# The frozen initial default revision stays r1; r2 is the current content
# default shipped alongside it (same schemas/field set). Keeping the r1
# literals and hashes unchanged is required for existing archives.
PACKAGE_DEFAULT_REVISION = 1
PACKAGE_LATEST_DEFAULT_REVISION = 2
# 2026-12-09: the new split/adapt prompts ship as an independent contract
# identity, not as new default revisions inside contract 1.  Contract 1 is
# shared with signed packages installed by earlier builds (including their
# split r3 / adapt r4 rows), so reusing a (task, contract, revision) key there
# can never be made collision-free by choosing another small revision number.
# Historical contract-1 rows stay untouched; new tasks use this contract.
DAILY_REVIEW_CONTRACT_VERSION = 2
DAILY_REVIEW_DEFAULT_REVISION = 1
# The 2026-12-10 requirement applies only to adapt: every lesson must add or
# substantively change one top-level stage.  Adapt gets an independent contract
# so the already-signed contract-2 package bytes never move; split stays on 2.
ADAPT_REVIEW_CONTRACT_VERSION = 3
# Other-activities r3 only tightens the post-group-games wording; the output
# schema and every other board stay identical to r2.
PACKAGE_OTHER_DEFAULT_REVISION = 3
# Observation r2 tightens the evidence/disclaimer wording; the schema is
# unchanged from r1.
PACKAGE_OBSERVATION_R2_REVISION = 2
# Observation r3 explicitly permits a small, teacher-reviewed child-quote
# draft while keeping existing teacher quotes and all evidence limits.
PACKAGE_OBSERVATION_R3_REVISION = 3
PACKAGE_OBSERVATION_DEFAULT_REVISION = PACKAGE_OBSERVATION_R3_REVISION
# Listening note/group r2 and directional r2 are manifest-layer guidance
# revisions only; their frozen contract r1 literals stay untouched.
PACKAGE_LISTENING_QUOTE_DEFAULT_REVISION = 2
PACKAGE_LISTENING_HANDWRITING_DEFAULT_REVISION = 3
PACKAGE_LISTENING_EVIDENCE_DEFAULT_REVISION = 2
PACKAGE_DIRECTIONAL_QUOTE_DEFAULT_REVISION = 2
PACKAGE_DIRECTIONAL_CURRENT_FORM_DEFAULT_REVISION = 3
# Reflection is local-only (not in PACKAGE_TASK_TYPES), so a newer text revision
# can ship independently without changing a remotely publishable identity.
PACKAGE_REFLECTION_DEFAULT_REVISION = 2
# r3 changes only the reflection wording/voice (r1/r2 stay frozen for archives).
PACKAGE_REFLECTION_R3_DEFAULT_REVISION = 3
# Exact known historical hashes for a key whose content was validly shipped by
# an earlier build but differs from this build's manifest (for example the
# 0007 synthetic archive's one-character "不伪造/不虚构" wording).  Only these
# exact, locally re-computed digests are accepted; any other same-key content
# or a copied digest still fails closed.
HISTORICAL_BUNDLE_HASHES: dict[tuple[str, int, int], frozenset[str]] = {
    ("daily_other_activities", 1, 2): frozenset(
        {"4700755f7c65380c628bba4104d8f210ec3b6fea6656814f80eb81d593f87a75"}
    ),
    # fa9d342 shipped this exact guidance text before it was restored to the
    # 4d2043e published identity.  The stored digest is re-derived from the
    # actual schemas/guidance before this whitelist is consulted.
    ("weekly_materials_generate", 2, 1): frozenset(
        {"d03ca0d68a54172c46c75a5822ee6f5073238c9f53bbc50a394061dd1b7094ef"}
    ),
}

GUIDANCE_MAX_CHARS = 8000
# Engineering capacity caps (spec §5.3): serialized candidate/teacher edit is
# at most 1 MiB, a single string at most 100000 chars and an array at most 100
# items. These are safety limits, never a silent truncation of material.
MAX_SERIALIZED_CHARS = 1_048_576
MAX_STRING_CHARS = 100_000
MAX_ARRAY_ITEMS = 100
# Product/engineering cap for one observation AI request.  The transport has a
# matching constant; a contract test keeps the two values from drifting.
MAX_OBSERVATION_PHOTOS = 600
OBSERVATION_TARGETS: tuple[str, ...] = (
    "observation_goal",
    "observation_process",
    "analysis_evaluation",
    "support_strategy",
)

_JSON_SCHEMA_DRAFT = "https://json-schema.org/draft/2020-12/schema"

# ---------------------------------------------------------------------------
# Frozen contract v1 / default r1 literals (adopted from 0004; must not drift)
# ---------------------------------------------------------------------------

_SPLIT_INPUT_SCHEMA = {
    "$schema": _JSON_SCHEMA_DRAFT,
    "type": "object",
    "properties": {
        "raw_lesson_plan": {"type": "string"},
        "grade": {"type": "string", "enum": ["small", "middle", "large"]},
    },
    "required": ["raw_lesson_plan", "grade"],
    "additionalProperties": False,
}
_SPLIT_OUTPUT_SCHEMA = {
    "$schema": _JSON_SCHEMA_DRAFT,
    "type": "object",
    "properties": {
        "group_activity": {
            "type": "object",
            "properties": {
                "theme": {"type": "string"},
                "objectives": {"type": "string"},
                "preparation": {"type": "string"},
                "key_points": {"type": "string"},
                "difficult_points": {"type": "string"},
                "process": {"type": "string"},
            },
            "required": [
                "theme",
                "objectives",
                "preparation",
                "key_points",
                "difficult_points",
                "process",
            ],
            "additionalProperties": False,
        }
    },
    "required": ["group_activity"],
    "additionalProperties": False,
}
_SPLIT_GUIDANCE = {
    "theme": "从原始教案中摘出集体活动的活动主题名称；只用教案已有的表述；教案未写主题时输出空字符串，不要编造。",
    "objectives": "从原始教案摘出活动目标；保留原文语句与顺序，多条用换行分隔；未写时输出空字符串。",
    "preparation": "从原始教案摘出活动准备内容（物质准备、经验准备等）；保留原文表述；未写时输出空字符串。",
    "key_points": "从原始教案摘出活动重点；保留原文语句；未写时输出空字符串。",
    "difficult_points": "从原始教案摘出活动难点；保留原文语句；未写时输出空字符串。",
    "process": "从原始教案摘出活动过程，保持原文的动作步骤顺序和语句，不补写教案里没有的环节；未写时输出空字符串。",
}

_SPLIT_GUIDANCE_R2 = {
    "theme": "从原始教案中摘出集体活动的活动主题名称；只用教案已有的表述；主题是短单值，不编号。教案未写主题时输出空字符串，不要编造。",
    "objectives": "从原始教案摘出活动目标；保留原文语句、顺序和教学含义。原文已有多个条目时，每条使用真实换行，并以“1. ”、“2. ”、“3. ”依次编号；数量按原文实际，不强行凑三条，不扩写或补写。未写时输出空字符串。",
    "preparation": "从原始教案摘出活动准备内容（物质准备、经验准备等）；保留原文表述、顺序和含义。原文已有多个条目时，每条使用真实换行并依次编号；数量按实际，不强行凑三条。未写时输出空字符串。",
    "key_points": "从原始教案摘出活动重点；保留原文语句、顺序和含义。原文已有多个要点时，每条使用真实换行并依次编号；数量按实际，不强行凑三条，不扩写。未写时输出空字符串。",
    "difficult_points": "从原始教案摘出活动难点；保留原文语句、顺序和含义。原文已有多个难点时，每条使用真实换行并依次编号；数量按实际，不强行凑三条，不扩写。未写时输出空字符串。",
    "process": "从原始教案摘出活动过程，保持原文的动作步骤顺序、语句和教学含义，不补写教案里没有的环节。原文已有可识别的多个步骤时，整理为每条真实换行并以“1. ”、“2. ”、“3. ”依次编号；数量按实际，不强行凑三条，不扩写或改写原文事实。未写时输出空字符串。",
}
_ADAPT_INPUT_SCHEMA = {
    "$schema": _JSON_SCHEMA_DRAFT,
    "type": "object",
    "properties": {
        "process_source": {"type": "string"},
        "grade": {"type": "string", "enum": ["small", "middle", "large"]},
    },
    "required": ["process_source", "grade"],
    "additionalProperties": False,
}
_ADAPT_OUTPUT_SCHEMA = {
    "$schema": _JSON_SCHEMA_DRAFT,
    "type": "object",
    "properties": {"process": {"type": "string"}},
    "required": ["process"],
    "additionalProperties": False,
}
_ADAPT_GUIDANCE = {
    "process": "根据班级年级调整输入活动过程的年龄适宜性，保留活动主题和主要教学意图，可调整表达、步骤和难度。返回完整的调整后过程；无需调整时返回原过程。结果供教师比较和选择，不编造已发生的课堂事实。",
}
_ADAPT_GUIDANCE_R2 = {
    "process": "根据班级年级调整输入活动过程的年龄适宜性，保留活动主题和主要教学意图，可调整表达、步骤和难度。返回完整的调整后过程；最终过程按实际步骤使用真实换行并以“1. ”、“2. ”、“3. ”依次编号，数量按实际，不强行凑三条；即使无需年龄适宜性调整，也保留原教学内容并整理编号和换行。结果供教师比较和选择，不编造已发生的课堂事实。",
}
_ADAPT_GUIDANCE_R3 = {
    "process": "根据班级年级调整输入活动过程的年龄适宜性，保留活动主题和主要教学意图，可调整表达、步骤和难度。返回完整的调整后过程；按实际步骤真实换行并以“1. ”、“2. ”、“3. ”依次编号，数量按实际，不强行凑三条。每个环节都要写出教师可直接说的具体话语：在关键处包含引导语、提问和教师的预设回应或支持语，简短自然、衔接操作、适合目标年龄；补充教师话语时保持目标年级适宜的活动难度，不因话语增加认知或表达要求。即使无需年龄适宜性调整，也保留原教学内容、整理编号和换行，并为每个环节补齐教师可直接说的具体话语。回应可写成条件式建议，不虚构已经发生的课堂事实或幼儿实际回答，不要求扩成全程逐字稿。结果供教师比较和选择。",
}
# 2026-12-09: the adapt task now sees the whole collective activity and returns
# one local patch instead of a full rewritten process.  The model text mirrors
# the product prompt; the local expander keeps every other stage byte-for-byte.
_ADAPT_GUIDANCE_R4 = {
    "process": "阅读活动六栏、适用年级和系统给出的一级环节位置。先判断活动过程是否适合该年龄。已经适合时只返回 {\"operation\":\"no_change\"}。确需调整时，选最有价值的一处：替换用 replace 和 step_index，插入用 insert 和 after_step_index（0 表示最前），text 写完整的新环节正文。一级环节从 1 起算，保留其余环节，只返回 JSON。每个新增或替换的环节写出教师可直接说的具体话语，简短自然、衔接操作、适合目标年龄；不虚构已经发生的课堂事实或幼儿实际回答。",
}
# 2026-12-10: every lesson must be adjusted for the class.  This is a new
# default revision for the same contract; r4 stays frozen for old archives.
_ADAPT_GUIDANCE_R5 = {
    "process": "阅读活动六栏、适用年级和系统给出的一级环节位置。每篇活动都必须结合本班幼儿实际新增或实质修改一个一级教学环节；即使原教案标注年龄相同，也要给出本班可实施的调整。不得返回 no_change，只能返回 replace 或 insert 一个操作：替换用 replace 和 step_index，插入用 insert 和 after_step_index（0 表示最前），text 写完整的新环节正文；一级环节从 1 起算，保留其余环节。不得照抄原环节、只改编号/标点/换行/错别字或来源水印，也不得复制原稿已有步骤冒充新增；新增或替换的环节必须有实际教学内容和教师可直接说的具体话语，不能只改标题或只写“无需调整”。保留原文的数字、时长、角色分工、每一次/每一句/最后一次、节拍或动作切换点、范围、频次和前后依赖，不得把“每一句/每次”改成“最后一句/最后一次”，不得改变核心规则或事实。提供本班组织或支持方式时，不得编造班级人数、幼儿已有行为、观察或既成事实；只调整参与方式、支持语、分组和材料呈现等。原文明确交给幼儿选择、决定或表达的主体必须保留；备选例子不能改成教师指定，可让幼儿自己指选，再猜测、观察和比较。原文先写幼儿选择、紧接一个具体例子时，把该例子写成可替换例子，不因例子本身有歧义就判整段错误。显式插入只提供定位锚点或标题时，不得猜写未提供的具体图案、颜色、材料、角色或答案；应使用当前插入点已有的真实教学线索，或写开放可操作指令（如看眼前实物、指认、复述次序），不得预支下一环节材料。普通自由适龄涉及多种材料时，只按当前环节实际可用的材料核对。短动作也可以是有效调整，不用字数门槛或动词白名单判断。只返回 JSON。",
}
_SPLIT_GUIDANCE_R3 = {
    "theme": "整理集体活动的活动主题名称。优先使用原文已有的主题或活动名称；原文没有单列时，可根据目标、准备或过程归纳一个简短明确的主题。主题是短单值，不编号，不超过 256 UTF-8 字节。",
    "objectives": "整理活动目标。先纠正上下文能确定的明显错别字，保留原有教学意图和条目顺序；有多条时每条使用真实换行，并以“1. ”、“2. ”、“3. ”依次编号，数量按实际，不强行凑数。",
    "preparation": "整理活动准备。保留原文的材料名称、数量、经验和物质准备及先后关系；先纠正上下文能确定的明显错别字；有多条时每条使用真实换行并依次编号，数量按实际，不强行凑数。",
    "key_points": "整理活动重点。原文已写重点时按原意整理并保留关键内容；原文没有单列重点时，依据本课活动和目标归纳一点，不引入无关内容。",
    "difficult_points": "整理活动难点。原文已写难点时按原意整理并保留关键内容；原文没有单列难点时，依据本课活动和目标归纳一点，不引入无关内容。",
    "process": "整理活动过程。保留活动的材料、数量、教学动作和先后顺序；先纠正上下文能确定的明显错别字。用“一、”“二、”分一级环节，用“1.”“2.”分子步骤，师幼话语和小结按需分行。原文没有的内容不要编造。",
}
_OTHER_INPUT_SCHEMA = {
    "$schema": _JSON_SCHEMA_DRAFT,
    "type": "object",
    "properties": {
        "plan_date": {"type": "string", "format": "date"},
        "week_number": {"type": "integer", "minimum": 1},
        "calendar_context": {
            "type": "object",
            "properties": {
                "effective_state": {
                    "type": "string",
                    "enum": ["teaching", "non_teaching", "unknown"],
                },
                "weekday": {"type": "integer", "minimum": 1, "maximum": 7},
                "holiday_context": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "date": {"type": "string", "format": "date"},
                            "name": {"type": "string", "minLength": 1},
                        },
                        "required": ["date", "name"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["effective_state", "weekday", "holiday_context"],
            "additionalProperties": False,
        },
        "game_config": {
            "type": ["object", "null"],
            "properties": {
                "locations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "kind": {
                                "type": "string",
                                "enum": ["area", "special_room", "outdoor"],
                            },
                            "name": {"type": "string", "minLength": 1, "maxLength": 80},
                            "guidance": {"type": ["string", "null"], "maxLength": 2000},
                        },
                        "required": ["kind", "name"],
                        "additionalProperties": False,
                    },
                },
                "game_scope": {"type": ["string", "null"], "maxLength": 8000},
                "guidance": {"type": ["string", "null"], "maxLength": 8000},
            },
            "required": ["locations", "game_scope", "guidance"],
            "additionalProperties": False,
        },
        "daily_plan_snapshot": {
            "type": "object",
            "properties": {
                "group_activity": {
                    "type": ["object", "null"],
                    "properties": {
                        "theme": {"type": ["string", "null"]},
                        "objectives": {"type": ["string", "null"]},
                        "preparation": {"type": ["string", "null"]},
                        "key_points": {"type": ["string", "null"]},
                        "difficult_points": {"type": ["string", "null"]},
                        "process": {"type": ["string", "null"]},
                    },
                    "additionalProperties": False,
                },
                "morning_games": {
                    "type": ["array", "null"],
                    "items": {
                        "type": "object",
                        "properties": {
                            "group_kind": {
                                "type": "string",
                                "enum": ["collective", "free_choice"],
                            },
                            "games": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {"name": {"type": "string"}},
                                    "required": ["name"],
                                    "additionalProperties": False,
                                },
                            },
                            "focus_guidance": {"type": ["string", "null"]},
                            "shared_objectives": {"type": ["string", "null"]},
                            "guidance_points": {"type": ["string", "null"]},
                        },
                        "required": ["group_kind", "games"],
                        "additionalProperties": False,
                    },
                    "allOf": [
                        {
                            "contains": {
                                "type": "object",
                                "properties": {"group_kind": {"const": "collective"}},
                                "required": ["group_kind"],
                            },
                            "minContains": 0,
                            "maxContains": 1,
                        },
                        {
                            "contains": {
                                "type": "object",
                                "properties": {"group_kind": {"const": "free_choice"}},
                                "required": ["group_kind"],
                            },
                            "minContains": 0,
                            "maxContains": 1,
                        },
                    ],
                },
                "morning_talk": {
                    "type": ["object", "null"],
                    "properties": {
                        "topic": {"type": ["string", "null"]},
                        "questions": {"type": ["string", "null"]},
                    },
                    "additionalProperties": False,
                },
                "post_group_games": {
                    "type": ["array", "null"],
                    "items": {
                        "type": "object",
                        "properties": {
                            "context_kind": {
                                "type": "string",
                                "enum": ["area", "outdoor", "special_room"],
                            },
                            "games": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {"name": {"type": "string"}},
                                    "required": ["name"],
                                    "additionalProperties": False,
                                },
                            },
                            "area": {"type": ["string", "null"]},
                            "focus_guidance": {"type": ["string", "null"]},
                            "objectives": {"type": ["string", "null"]},
                            "guidance": {"type": ["string", "null"]},
                            "support_strategy": {"type": ["string", "null"]},
                        },
                        "required": ["context_kind", "games"],
                        "additionalProperties": False,
                    },
                },
                "afternoon_outdoor": {
                    "type": ["object", "null"],
                    "properties": {
                        "games": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {"name": {"type": "string"}},
                                "required": ["name"],
                                "additionalProperties": False,
                            },
                        },
                        "area": {"type": ["string", "null"]},
                        "observation_focus": {"type": ["string", "null"]},
                        "objectives": {"type": ["string", "null"]},
                        "guidance": {"type": ["string", "null"]},
                        "support_strategy": {"type": ["string", "null"]},
                    },
                    "required": ["games"],
                    "additionalProperties": False,
                },
            },
            "additionalProperties": False,
        },
        "target_grade": {"type": "string", "enum": ["small", "middle", "large"]},
    },
    "required": [
        "plan_date",
        "week_number",
        "calendar_context",
        "game_config",
        "daily_plan_snapshot",
        "target_grade",
    ],
    "additionalProperties": False,
}
_OTHER_OUTPUT_SCHEMA = {
    "$schema": _JSON_SCHEMA_DRAFT,
    "type": "object",
    "minProperties": 1,
    "properties": {
        "morning_games": {
            "type": "array",
            "minItems": 2,
            "maxItems": 2,
            "items": {
                "type": "object",
                "properties": {
                    "group_kind": {
                        "type": "string",
                        "enum": ["collective", "free_choice"],
                    },
                    "games": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string", "minLength": 1}
                            },
                            "required": ["name"],
                            "additionalProperties": False,
                        },
                    },
                    "focus_guidance": {"type": "string"},
                    "shared_objectives": {"type": "string"},
                    "guidance_points": {"type": "string"},
                },
                "required": ["group_kind", "games"],
                "additionalProperties": False,
            },
            "allOf": [
                {
                    "contains": {
                        "type": "object",
                        "properties": {"group_kind": {"const": "collective"}},
                        "required": ["group_kind"],
                    },
                    "minContains": 1,
                    "maxContains": 1,
                },
                {
                    "contains": {
                        "type": "object",
                        "properties": {"group_kind": {"const": "free_choice"}},
                        "required": ["group_kind"],
                    },
                    "minContains": 1,
                    "maxContains": 1,
                },
            ],
        },
        "morning_talk": {
            "type": "object",
            "properties": {
                "topic": {"type": "string"},
                "questions": {"type": "string"},
            },
            "additionalProperties": False,
        },
        "post_group_games": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "context_kind": {
                        "type": "string",
                        "enum": ["area", "outdoor", "special_room"],
                    },
                    "games": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string", "minLength": 1}
                            },
                            "required": ["name"],
                            "additionalProperties": False,
                        },
                    },
                    "area": {"type": "string"},
                    "focus_guidance": {"type": "string"},
                    "objectives": {"type": "string"},
                    "guidance": {"type": "string"},
                    "support_strategy": {"type": "string"},
                },
                "required": ["context_kind", "games"],
                "additionalProperties": False,
            },
        },
        "afternoon_outdoor": {
            "type": "object",
            "properties": {
                "games": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "minLength": 1}
                        },
                        "required": ["name"],
                        "additionalProperties": False,
                    },
                },
                "area": {"type": "string"},
                "observation_focus": {"type": "string"},
                "objectives": {"type": "string"},
                "guidance": {"type": "string"},
                "support_strategy": {"type": "string"},
            },
            "required": ["games"],
            "additionalProperties": False,
        },
    },
    "additionalProperties": False,
}
_OTHER_GUIDANCE = {
    "morning_games": "根据日期、周次、班级年级、可用游戏配置和当前日计划，提出晨间集体与自选/自主游戏建议，可含共用目标、指导要点和重点指导。可生成新游戏建议，不伪造日计划引用或活动事实。节日仅供参考，不强制安排节日活动。",
    "morning_talk": "根据日期、周次、班级年级和当前日计划，提出晨间谈话话题与问题；无建议时省略本板块，不清空已保存正文。",
    "post_group_games": "根据班级年级、可用游戏配置和当前日计划，生成集体活动之后的室内区域/户外/专用室游戏建议，可含目标、指导和支持策略。可提出新游戏建议，不把生成内容声称为真实日计划来源。节日仅供参考。",
    "afternoon_outdoor": "根据班级年级、可用户外游戏配置和当前日计划，生成一组下午户外游戏安排建议，可含区域、游戏名称、观察重点、目标、指导和支持策略。可提出新游戏建议，不伪造真实来源或活动事实。节日仅供参考。",
}

_OTHER_GUIDANCE_R2 = {
    "morning_games": "根据日期、周次、班级年级、可用游戏配置和当前日计划，提出晨间集体与自选/自主游戏建议。两项均为户外活动，不得使用区域游戏、室内或专用室活动（包括建构区、美工区、阅读室等）；优先使用 game_config 中 kind=outdoor 的场地及限制，没有户外场地配置时只给一般户外建议并明确未结合配置，不冒充已配置场地。多项游戏、目标、指导或要点使用真实换行并以“1. ”、“2. ”、“3. ”依次编号，数量按实际，不强行凑三条；名称等短单值不编号。可生成新游戏建议，不伪造日计划引用或活动事实。节日仅供参考，不强制安排节日活动。",
    "morning_talk": "根据日期、周次、班级年级和当前日计划，提出晨间谈话话题与问题。多个问题或要点使用真实换行并以“1. ”、“2. ”、“3. ”依次编号，数量按实际，不强行凑三条；话题等短单值不编号。无建议时省略本板块，不清空已保存正文。",
    "post_group_games": "根据班级年级、可用游戏配置和当前日计划，生成集体活动之后的室内区域/户外/专用室游戏建议，可含目标、指导和支持策略。多项游戏、目标、指导或支持策略使用真实换行并依次编号，数量按实际，不强行凑三条。可提出新游戏建议，不把生成内容声称为真实日计划来源。节日仅供参考。",
    "afternoon_outdoor": "根据班级年级、可用户外游戏配置和当前日计划，生成一组下午户外游戏安排建议，可含区域、游戏名称、观察重点、目标、指导和支持策略。多个游戏、目标或指导要点使用真实换行并以“1. ”、“2. ”、“3. ”依次编号，数量按实际，不强行凑三条；名称等短单值不编号。可提出新游戏建议，不虚构真实来源或活动事实。节日仅供参考。",
}
_OTHER_GUIDANCE_R3 = {
    **_OTHER_GUIDANCE_R2,
    "post_group_games": "根据班级年级、可用游戏配置和当前日计划，生成集体活动之后的室内区域/户外/专用室游戏建议，可含目标、指导和支持策略。必须先承接 daily_plan_snapshot.group_activity 中真实提供的主题、目标、准备和过程；游戏目标、重点指导和支持策略要能看出与该集体活动的衔接。不得写“集体活动未提供”“以下是一般性建议”“信息不足”等说明；即使集体活动正文为空，也直接写教师可执行的游戏目标、指导和支持策略，不解释缺失、不冒充已结合不存在的内容。多项游戏、目标、指导或支持策略使用真实换行并依次编号，数量按实际，不强行凑三条。可提出新游戏建议，不把生成内容声称为真实日计划来源。节日仅供参考。",
}
_REFLECTION_INPUT_SCHEMA = {
    "$schema": _JSON_SCHEMA_DRAFT,
    "type": "object",
    "properties": {
        "plan_date": {"type": "string"},
        "week_number": {"type": "integer", "minimum": 1},
        "weekday": {"type": "integer", "minimum": 1, "maximum": 7},
        "target_grade": {"type": "string", "enum": ["small", "middle", "large"]},
        "plan_snapshot": {
            "type": "object",
            "properties": {
                "group_activity": {
                    "type": "object",
                    "properties": {
                        "theme": {"type": "string"},
                        "objectives": {"type": "string"},
                        "preparation": {"type": "string"},
                        "key_points": {"type": "string"},
                        "difficult_points": {"type": "string"},
                        "process": {"type": "string"},
                    },
                    "required": [
                        "theme",
                        "objectives",
                        "preparation",
                        "key_points",
                        "difficult_points",
                        "process",
                    ],
                    "additionalProperties": False,
                }
            },
            "required": ["group_activity"],
            "additionalProperties": False,
        },
        "implementation_materials": {
            "type": "string",
            "minLength": 1,
            "maxLength": 5000,
        },
    },
    "required": [
        "plan_date",
        "week_number",
        "weekday",
        "target_grade",
        "plan_snapshot",
        "implementation_materials",
    ],
    "additionalProperties": False,
}
_REFLECTION_OUTPUT_SCHEMA = {
    "$schema": _JSON_SCHEMA_DRAFT,
    "type": "object",
    "properties": {"reflection": {"type": "string"}},
    "required": ["reflection"],
    "additionalProperties": False,
}
_REFLECTION_GUIDANCE = {
    "reflection": "根据已保存的日计划与教师提供的活动实施材料，写一段可直接使用的活动反思。材料只代表教师提供的实施情况，计划只代表原定安排；不得把计划中的步骤写成已经发生的事实，不得编造材料没有提到的幼儿反应、对话、结果或时间。材料不足时只写材料能支持的内容，并明确还需要教师补充观察；不要补写未发生的课堂。"
}
_REFLECTION_GUIDANCE_R2 = {
    "reflection": "根据教师提供的活动实施材料写一段可直接使用的活动反思。implementation_materials 是唯一的实施事实来源，已保存日计划只表示原定安排；不得把计划步骤写成已经发生的事实，不得编造材料没有提到的幼儿反应、对话、结果、困难或时间。以自然段落书写，围绕今日亮点、存在问题、调整策略，篇幅约100～200字；不单列“一、二、三”标题，不使用 Markdown 或列表编号。材料不足时只写材料能支持的内容，并明确还需要教师补充观察。"
}
# r3 keeps every fact rule of r2 and changes only the output shape/voice: the
# teacher often writes just one sentence (for example trying a new format), and
# the earlier "point out missing observations" wording made the model answer
# with a long disclaimer instead of something the teacher can act on.
_REFLECTION_GUIDANCE_R3 = {
    "reflection": "根据教师提供的活动实施材料写一段可直接使用的活动反思。implementation_materials 是唯一的实施事实来源，已保存日计划只表示原定安排；不得把计划步骤写成已经发生的事实，不得编造材料没有提到的幼儿反应、对话、结果、困难或时间，也不得虚构幼儿的发言表现。篇幅按材料多少决定：材料完整（有多条实施情况）时约100～200字；教师只写一句话时，直接围绕这句话写出简短、能落地的一日反思或下一步设想，约50～150字，用将来语气（例如“下次可以……”“接下来尝试……”），以自然段落书写，不单列标题或编号。不要输出“材料不足”“还需要教师补充观察”“信息不足”“无法判断”等说明，也不要要求教师补充材料；只写材料支持的内容并给出可执行的下一步。"
}

# Observation bundles are registered as data for E06/E07.  They are not added
# to the daily input/output models or prompt editor in this slice.  The schema
# is deliberately broad enough for the V07 actual-send list: all photos carry
# original/work hashes, order and caption; rewrite has an explicit target and
# the five-domain object for evaluation.  No runtime validator is enabled here.
_OBSERVATION_PHOTO_SCHEMA = {
    "type": "object",
    "properties": {
        "asset_id": {"type": "string", "minLength": 1},
        "content_hash": {"type": "string", "pattern": "^[0-9a-fA-F]{64}$"},
        "work_hash": {"type": "string", "pattern": "^[0-9a-fA-F]{64}$"},
        "format": {
            "type": "string",
            "enum": ["jpeg", "png", "webp", "gif", "bmp"],
        },
        "width": {"type": "integer", "minimum": 1},
        "height": {"type": "integer", "minimum": 1},
        "orientation": {
            "type": ["integer", "null"],
            "minimum": 1,
            "maximum": 8,
        },
        "sort_order": {"type": "integer", "minimum": 0},
        "caption": {"type": ["string", "null"]},
    },
    "required": [
        "asset_id",
        "content_hash",
        "work_hash",
        "format",
        "width",
        "height",
        "sort_order",
    ],
    "additionalProperties": False,
}
_OBSERVATION_EVALUATION_SCHEMA = {
    "type": "object",
    "properties": {
        "health": {"type": ["string", "null"]},
        "language": {"type": ["string", "null"]},
        "social": {"type": ["string", "null"]},
        "science": {"type": ["string", "null"]},
        "arts": {"type": ["string", "null"]},
    },
    "required": ["health", "language", "social", "science", "arts"],
    "additionalProperties": False,
}
_OBSERVATION_INPUT_SCHEMA = {
    "$schema": _JSON_SCHEMA_DRAFT,
    "$id": "https://kindergarten-manager.local/schemas/game-observation-input-v1.json",
    "title": "game_observation_input_v1",
    "description": "V07 base business fields, four existing columns, ordered photo/work hashes and rewrite target/context.",
    "type": "object",
    "properties": {
        "record_type": {"type": "string", "enum": ["public", "indoor", "outdoor"]},
        "observation_date": {"type": ["string", "null"]},
        "start_time": {"type": ["string", "null"]},
        "end_time": {"type": ["string", "null"]},
        "adult_count": {"type": ["integer", "null"], "minimum": 0},
        "child_count": {"type": ["integer", "null"], "minimum": 0},
        "age_years": {"type": ["integer", "null"], "minimum": 0},
        "subjects": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
                "additionalProperties": False,
            },
        },
        "environment": {"type": ["string", "null"]},
        "observation_goal": {"type": ["string", "null"]},
        "observation_process": {"type": ["string", "null"]},
        "analysis_evaluation": _OBSERVATION_EVALUATION_SCHEMA,
        "support_strategy": {"type": ["string", "null"]},
        "photos": {
            "type": "array",
            "items": _OBSERVATION_PHOTO_SCHEMA,
        },
        "target": {
            "type": ["string", "null"],
            "enum": [
                None,
                "observation_goal",
                "observation_process",
                "analysis_evaluation",
                "support_strategy",
            ],
        },
        "rewrite_source": {"type": ["string", "null"]},
    },
    "required": ["record_type", "photos"],
    "additionalProperties": False,
}
_OBSERVATION_GENERATE_OUTPUT_SCHEMA = {
    "$schema": _JSON_SCHEMA_DRAFT,
    "$id": "https://kindergarten-manager.local/schemas/game-observation-generate-output-v1.json",
    "title": "game_observation_generate_output_v1",
    "description": "Exactly four columns; evaluation keeps the fixed five domains.",
    "type": "object",
    "properties": {
        "observation_goal": {"type": "string"},
        "observation_process": {"type": "string"},
        "analysis_evaluation": {
            "type": "object",
            "properties": {
                "health": {"type": "string"},
                "language": {"type": "string"},
                "social": {"type": "string"},
                "science": {"type": "string"},
                "arts": {"type": "string"},
            },
            "required": ["health", "language", "social", "science", "arts"],
            "additionalProperties": False,
        },
        "support_strategy": {"type": "string"},
    },
    "required": [
        "observation_goal",
        "observation_process",
        "analysis_evaluation",
        "support_strategy",
    ],
    "additionalProperties": False,
}
_OBSERVATION_REWRITE_OUTPUT_SCHEMA = {
    "$schema": _JSON_SCHEMA_DRAFT,
    "$id": "https://kindergarten-manager.local/schemas/game-observation-rewrite-output-v1.json",
    "title": "game_observation_rewrite_output_v1",
    "description": "One target only; evaluation target carries the full five-domain object.",
    "type": "object",
    "properties": {
        "target": {
            "type": "string",
            "enum": [
                "observation_goal",
                "observation_process",
                "analysis_evaluation",
                "support_strategy",
            ],
        },
        "text": {"type": "string"},
        "analysis_evaluation": {
            "type": "object",
            "properties": {
                "health": {"type": "string"},
                "language": {"type": "string"},
                "social": {"type": "string"},
                "science": {"type": "string"},
                "arts": {"type": "string"},
            },
            "required": ["health", "language", "social", "science", "arts"],
            "additionalProperties": False,
        },
    },
    "required": ["target"],
    "additionalProperties": False,
    "oneOf": [
        {
            "properties": {
                "target": {
                    "enum": [
                        "observation_goal",
                        "observation_process",
                        "support_strategy",
                    ]
                },
                "text": {"type": "string"},
            },
            "required": ["target", "text"],
            "additionalProperties": False,
        },
        {
            "properties": {
                "target": {"const": "analysis_evaluation"},
                "analysis_evaluation": {
                    "type": "object",
                    "properties": {
                        "health": {"type": "string"},
                        "language": {"type": "string"},
                        "social": {"type": "string"},
                        "science": {"type": "string"},
                        "arts": {"type": "string"},
                    },
                    "required": ["health", "language", "social", "science", "arts"],
                    "additionalProperties": False,
                },
            },
            "required": ["target", "analysis_evaluation"],
            "additionalProperties": False,
        },
    ],
}
_OBSERVATION_GUIDANCE = {
    "observation_goal": "写清本次观察想了解的重点，结合已有资料，不虚构未提供的目标。",
    "observation_process": "依据照片、已填资料和情境写观察记录；可补对话与动作衔接，不造未提供的精确分钟、持续时长或完整新事件。",
    "analysis_evaluation": "按健康、语言、社会、科学、艺术五个领域分析；证据不足如实说明，不硬凑。",
    "support_strategy": "提出与观察证据对应的后续支持策略，不把AI补写当作已核实事实。",
}
_OBSERVATION_REWRITE_GUIDANCE = {
    "target": "只重写目标栏，返回目标字段名；评价分析目标必须返回五领域完整对象。",
    "text": "重写文本须与观察证据一致；多人无法对应姓名时写共同情境，不猜姓名动作。",
    "analysis_evaluation": "评价分析目标返回健康、语言、社会、科学、艺术五领域完整对象；证据不足如实说明。",
}
_OBSERVATION_GUIDANCE_R2 = {
    "observation_goal": "写清本次观察想了解的重点，结合已有资料，不虚构未提供的目标。",
    "observation_process": "观察记录以照片和教师已填资料能够支持的动作、材料、场景、顺序和幼儿表现为事实基础；可以在有依据处补写匿名情境中的对话和动作衔接，但不把对话或动作归到具体姓名、不声称从静态照片听到了原话、不编造未提供的完整新事件、精确分钟/时长、心理活动或因果关系。教师明确给出的原话、时间和人物对应优先。不得把“照片未呈现”“仅凭静态照片无法确认”“信息不足”“无法判断”等模型局限、证据缺口或免责说明写进观察记录。",
    "analysis_evaluation": "按健康、语言、社会、科学、艺术五个领域写有证据的教学判断：说明可观察到的表现、对应的学习经验和后续支持依据，不写空泛套话；AI补写的匿名对话和动作衔接只作情境衔接，不作为已核实的评价依据。不得把模型局限、证据缺口或免责说明写进评价。",
    "support_strategy": "提出与观察证据对应的后续支持策略，写教师可执行的步骤；不把AI补写的匿名情境当作已核实事实，不写模型局限或证据缺口说明。",
}
_OBSERVATION_REWRITE_GUIDANCE_R2 = {
    "target": "只重写目标栏，返回目标字段名；评价分析目标必须返回五领域完整对象。",
    "text": "重写文本须与观察证据一致；可保留或补写贴合证据的匿名情境对话和动作衔接，但不归到具体姓名、不声称从静态照片听到原话、不编造完整新事件、精确分钟/时长、心理活动或因果关系；教师明确给出的原话、时间和人物对应优先。不得把“照片未呈现”“仅凭静态照片无法确认”“信息不足”“无法判断”等模型局限、证据缺口或免责说明写进目标正文。",
    "analysis_evaluation": "评价分析目标返回健康、语言、社会、科学、艺术五领域完整对象；用有证据的教学判断说明可观察表现和支持依据，AI补写的匿名对话和动作衔接不作为已核实的评价依据，不写模型局限或证据缺口说明。",
}
_OBSERVATION_GUIDANCE_R3 = {
    "observation_goal": _OBSERVATION_GUIDANCE_R2["observation_goal"],
    "observation_process": (
        "观察记录以照片和教师已填资料能够支持的动作、材料、场景、顺序和幼儿表现为事实基础。"
        "可以依据教师已保存文字、照片可见互动和观察情境，拟写少量幼儿原话作为可编辑候选；"
        "已有教师原话、人物对应和顺序必须保留。拟写话语是 AI 建议，不冒充录音、实际听到或已采集事实，"
        "也不归到照片无法确认的具体姓名。不得编造完整新事件、参与者身份、精确分钟/时长、动作经过、"
        "心理活动或发展评价。AI 拟写的幼儿话语只能作为情境候选，需教师核对后采用，"
        "不能反用为已核实的评价或星级依据。不得把模型局限、证据缺口或免责说明写进正文。"
    ),
    "analysis_evaluation": (
        "按健康、语言、社会、科学、艺术五个领域写有证据的教学判断：说明可观察到的表现、"
        "对应的学习经验和后续支持依据，不写空泛套话；AI 拟写的幼儿话语只作情境候选，"
        "不能反用为已核实的评价或星级依据，评价必须来自可核对的观察证据。"
        "不得把模型局限、证据缺口或免责说明写进评价。"
    ),
    "support_strategy": (
        "提出与观察证据对应的后续支持策略，写教师可执行的步骤；"
        "不把 AI 拟写的幼儿话语或匿名情境当作已核实事实，不以拟写内容反推评价或星级，"
        "不写模型局限或证据缺口说明。"
    ),
}
_OBSERVATION_REWRITE_GUIDANCE_R3 = {
    "target": "只重写目标栏，返回目标字段名；评价分析目标必须返回五领域完整对象。",
    "text": (
        "重写文本须与观察证据一致；重写观察记录文本时，可以依据已保存文字、观测情境和照片可见互动，"
        "保留或拟写少量幼儿原话作为可编辑候选；已有教师原话、人物对应和顺序优先保留。"
        "拟写话语是 AI 建议，不冒充录音、实际听到或已采集事实，不归到照片无法确认的具体姓名，"
        "不编造完整新事件、参与者身份、精确分钟/时长、动作经过、心理活动或发展评价。"
        "重写目标或支持策略时保持栏目属性，不把幼儿话语当作目标或策略事实。"
        "不得把模型局限、证据缺口或免责说明写进目标正文。"
    ),
    "analysis_evaluation": (
        "评价分析目标返回健康、语言、社会、科学、艺术五领域完整对象；"
        "用有证据的教学判断说明可观察表现和支持依据，AI 拟写的幼儿话语只作情境候选，"
        "不能反用为已核实的评价或星级依据；不写模型局限或证据缺口说明。"
    ),
}
_LISTENING_NOTE_GUIDANCE_R2 = {
    "text": (
        "根据教师已保存的本组倾听记录和/或作品照片，起草可直接放回“一对一倾听记录”栏的正文。"
        "可以依据教师已存文字、照片可见互动和倾听情境，拟写少量幼儿话语（幼儿原话）作为可编辑候选；"
        "已有教师原话、人物对应和顺序必须保留。拟写话语是 AI 建议，不冒充录音、实际听到或已采集事实，"
        "也不冒充幼儿已说过的原话；需要教师核对后才可回填。不得虚构完整新事件、未出现的经过、"
        "参与者身份、精确时长、家庭情况或发展评价。"
        "若只有照片，正文须明确以照片可见内容为限，并在 uncertainties 中用简短问题列出需要教师核实的线索；"
        "不得把不确定内容写成已发生事实。保留教师原文中已有的字词与语气，不扩写无关背景。"
    ),
    "uncertainties": (
        "列出需要教师向幼儿或现场核实的简短问题；没有则返回空数组。"
        "不要输出材料中不存在的姓名、文件名、记录编号或图片编号。"
    ),
}
_LISTENING_GROUP_GUIDANCE_R2 = {
    "mode": "group_notes",
    "groups": (
        "按输入 groups 的实际 position 逐图位返回，不增加、遗漏、重复或重排图位。"
        "每组只写照片中可见的画面事实和教师已保存的日期/文字；可以依据已存文字、照片可见互动和情境，"
        "拟写少量幼儿话语（幼儿原话）作为可编辑候选，已有教师原话、人物对应和顺序必须保留。"
        "拟写话语是 AI 建议，不冒充录音、实际听到或已采集事实，不归到照片无法确认的具体姓名；"
        "不得虚构完整新事件、未出现的经过、参与者身份、精确时长或发展评价；"
        "信息不足时写空字符串并在 uncertainties 中列出需要教师核实的简短问题。"
        "空槽不会出现在输入中，也不得为未发送图位返回内容。"
    ),
}
_LISTENING_HANDWRITING_RULE = (
    "先读教师已录入的倾听正文；若有，逐字保留，不重写、不替换、不改变顺序和语气。"
    "再看作品照片：照片上如有教师可辨字迹，先按原文识别并把可辨文字放入候选，"
    "保留原措辞、顺序、语气和可辨标点；不润色、不补写，不把模糊字迹猜成确定文字。"
    "只有该组既没有教师已录文字，也没有可辨教师字迹时，才可依据画面拟写少量幼儿话语；"
    "这类内容必须在正文或 uncertainties 中明确标为 AI 拟写建议，不是已采集的原话或事实。"
    "模糊或看不清时保留可辨部分并在 uncertainties 列出需教师核对处，无法辨认则留空。"
    "同时，每段返回的倾听正文必须在 uncertainties 中加入且只加入一个固定来源标记，"
    "作为独立条目放在最前，标记文本必须逐字一致："
    "正文完全来自教师已录文字或照片可辨字迹的识读时用「provenance:teacher_clear」；"
    "照片字迹部分不清、保留可辨部分并有待核对处时用「provenance:unclear」；"
    "该组没有任何可辨字迹、正文是按画面拟写的建议时用「provenance:ai_draft」。"
    "来源标记之后才列需要教师核实的简短问题；不得改写、省略或重复标记，也不得用标记代替核对问题。"
    "不得新增未出现的完整事件、参与者身份、精确时长、家庭情况或发展评价；"
    "不得把 AI 拟写话语反推为评价或星级依据。"
)
_LISTENING_NOTE_GUIDANCE_R3 = {
    "text": (
        "根据教师当前本组倾听记录和/或作品照片，起草可直接放回“一对一倾听记录”栏的正文。"
        + _LISTENING_HANDWRITING_RULE
        + "保留教师原文中已有的字词与语气，不扩写无关背景。"
    ),
    "uncertainties": (
        "列出需要教师向幼儿或现场核实的简短问题；没有则返回空数组。"
        "照片字迹模糊、拟写内容或无法确认的线索必须在这里说明，"
        "不得输出材料中不存在的姓名、文件名、记录编号或图片编号。"
    ),
}
_LISTENING_GROUP_GUIDANCE_R3 = {
    "mode": "group_notes",
    "groups": (
        "按输入 groups 的实际 position 逐图位返回，不增加、遗漏、重复或重排图位。"
        + _LISTENING_HANDWRITING_RULE
        + "空槽不会出现在输入中，也不得为未发送图位返回内容。"
    ),
}
_LISTENING_GOAL_GUIDANCE_R2 = {
    "goal": (
        "依据教师当前领域文字、作品照片、已知年级和绑定模板要求，起草一条可直接放回“目标”栏的观察目标。"
        "照片上的教师字迹先按原文识别和保留；只有没有教师文字和可辨字迹时，"
        "AI 拟写的幼儿话语才可作为情境候选，并明确标为建议，不得当作已核实原话、事实、评价或星级依据。"
        "目标应具体、可观察、适合教师后续核实；材料不足时写空字符串并在 uncertainties 中提出简短核实问题。"
    ),
    "uncertainties": (
        "列出需要教师核实的简短问题；没有则返回空数组。"
        "说明照片字迹模糊或 AI 拟写内容；不要输出姓名、文件名、记录编号或图片编号。"
    ),
}
_LISTENING_DOMAIN_GUIDANCE_R2 = {
    "overall_evaluation": (
        "依据教师当前领域目标、实际图文与绑定模板标准，写一段供教师预览修改的综合评价。"
        "照片上的教师字迹先按原文识别和保留；AI 拟写幼儿话语只作情境候选，"
        "不得当作已核实原话、事实或星级依据；不补造未出现的幼儿行为、引语或家庭情况。"
    ),
    "support_strategy": (
        "写一段与当前表现直接对应的支持策略，供教师预览修改；"
        "不虚构已实施的活动或结果，不把 AI 拟写幼儿话语当作已核实事实；材料不足时写空字符串。"
    ),
    "items": (
        "对每个 item_id 依据对应逐档标准给出 1、2、3 或 null 的建议星级，并在 basis 中简短说明可见依据。"
        "教师已录文字和照片可见事实优先；AI 拟写的幼儿话语不能反向充当评价或星级依据。"
        "不得改动 item_id 集合，不得输出材料之外的编号；没有足够依据时 stars 返回 null，basis 说明缺什么。"
        "建议只是候选，教师会逐项确认或跳过。"
    ),
}
_LISTENING_DIRECTIONAL_CURRENT_FORM_R3 = (
    "只修改教师选中的文字，保留未选内容的含义、顺序、事实和语气。"
    "输入文字来自教师当前表单（当前记录表单）的最新有效值，可能尚未保存；不得假设已保存版本，也不得引入未提供的幼儿原话、"
    "现场问答、观察经过、家庭情况、评价结果、日期、姓名、园所、照片内容或内部标识。"
    "仅当 source=listening 且 target=listening_text 时，才可在没有教师文字和可辨字迹可沿用的情况下拟写少量幼儿话语，"
    "并明确作为 AI 建议；已有教师原话、人物对应和顺序优先保留。拟写话语不冒充录音、实际听到或已采集事实。"
    "weekly 计划、评价、星级、目标、支持策略及其他字段仍不得补写未提供的幼儿原话或事实；材料不足时返回 clarify 或 no_change。"
)
_DIRECTIONAL_FIDELITY_R2 = (
    "只修改教师选中的文字，保留未选内容的含义、顺序、事实和语气。"
    "仅当 source=listening 且 target=listening_text 时，可以依据选区和上下文拟写少量幼儿话语（幼儿原话），"
    "作为可编辑候选；已有教师原话、人物对应和顺序优先保留。拟写话语不冒充录音、实际听到或已采集事实。"
    "weekly 计划、评价、星级、目标、支持策略及其他字段仍不得补写未提供的幼儿原话、现场问答、"
    "观察经过、家庭情况、评价结果、日期、姓名、园所、照片内容或内部标识；材料不足时返回 clarify 或 no_change。"
)
_DIRECTIONAL_LISTENING_EVIDENCE_R2 = (
    "一对一倾听记录是教师已保存的证据。仅 listening_text 字段可以拟写少量幼儿话语（幼儿原话）作为可编辑候选；"
    "已有教师原话和顺序必须保留，拟写话语不冒充录音或实际采集事实，需教师核对后才采用。"
    "不得生成新事件、未出现的经过、参与者身份、精确时长、发展评价，"
    "不得改写或新增评价条目星级；星级始终由现有逐条控件确认。"
)


def canonical_json(value: Any) -> str:
    """Canonical JSON used for bundle hashes: sorted keys, no extra whitespace."""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def bundle_hash(input_schema: Any, output_schema: Any, guidance: Any) -> str:
    """sha256 over the canonical bundle payload (identical to 0004)."""
    return hashlib.sha256(
        canonical_json(
            {
                "input_schema_json": input_schema,
                "output_schema_json": output_schema,
                "guidance_defaults_json": guidance,
            }
        ).encode("utf-8")
    ).hexdigest()


def _bundle(
    task_type: str,
    input_schema: dict,
    output_schema: dict,
    guidance: dict,
    *,
    contract_version: int = PACKAGE_CONTRACT_VERSION,
    default_revision: int = PACKAGE_DEFAULT_REVISION,
) -> dict:
    guidance = dict(guidance)
    return {
        "task_type": task_type,
        "contract_version": contract_version,
        "default_revision": default_revision,
        "input_schema_json": input_schema,
        "output_schema_json": output_schema,
        "guidance_defaults_json": guidance,
        "bundle_hash": bundle_hash(input_schema, output_schema, guidance),
    }


# The package manifest: three daily tasks plus two observation data bundles.
# The daily three remain the only prompt-editor/executable set in this slice.
PROMPT_BUNDLE_MANIFEST: tuple[dict, ...] = (
    _bundle(
        "daily_lesson_split",
        _SPLIT_INPUT_SCHEMA,
        _SPLIT_OUTPUT_SCHEMA,
        _SPLIT_GUIDANCE,
    ),
    _bundle(
        "daily_process_adapt",
        _ADAPT_INPUT_SCHEMA,
        _ADAPT_OUTPUT_SCHEMA,
        _ADAPT_GUIDANCE,
    ),
    _bundle(
        "daily_other_activities",
        _OTHER_INPUT_SCHEMA,
        _OTHER_OUTPUT_SCHEMA,
        _OTHER_GUIDANCE,
    ),
    # Content revision r2: same contract/schema/field set, new defaults only.
    # The r1 entries above (and their hashes) remain frozen for existing heads.
    _bundle(
        "daily_lesson_split",
        _SPLIT_INPUT_SCHEMA,
        _SPLIT_OUTPUT_SCHEMA,
        _SPLIT_GUIDANCE_R2,
        default_revision=PACKAGE_LATEST_DEFAULT_REVISION,
    ),
    _bundle(
        "daily_process_adapt",
        _ADAPT_INPUT_SCHEMA,
        _ADAPT_OUTPUT_SCHEMA,
        _ADAPT_GUIDANCE_R2,
        default_revision=PACKAGE_LATEST_DEFAULT_REVISION,
    ),
    _bundle(
        "daily_process_adapt",
        _ADAPT_INPUT_SCHEMA,
        _ADAPT_OUTPUT_SCHEMA,
        _ADAPT_GUIDANCE_R3,
        default_revision=3,
    ),
    # 2026-12-09 new contract identity: independent of every contract-1
    # signed-package revision.  The schemas and guidance field sets are the
    # same as v1, so a same-shape profile can be migrated locally without
    # losing its explicit personal text.
    _bundle(
        "daily_lesson_split",
        _SPLIT_INPUT_SCHEMA,
        _SPLIT_OUTPUT_SCHEMA,
        _SPLIT_GUIDANCE_R3,
        contract_version=DAILY_REVIEW_CONTRACT_VERSION,
        default_revision=DAILY_REVIEW_DEFAULT_REVISION,
    ),
    _bundle(
        "daily_process_adapt",
        _ADAPT_INPUT_SCHEMA,
        _ADAPT_OUTPUT_SCHEMA,
        _ADAPT_GUIDANCE_R4,
        contract_version=DAILY_REVIEW_CONTRACT_VERSION,
        default_revision=DAILY_REVIEW_DEFAULT_REVISION,
    ),
    _bundle(
        "daily_process_adapt",
        _ADAPT_INPUT_SCHEMA,
        _ADAPT_OUTPUT_SCHEMA,
        _ADAPT_GUIDANCE_R5,
        contract_version=ADAPT_REVIEW_CONTRACT_VERSION,
        default_revision=DAILY_REVIEW_DEFAULT_REVISION,
    ),
    _bundle(
        "daily_other_activities",
        _OTHER_INPUT_SCHEMA,
        _OTHER_OUTPUT_SCHEMA,
        _OTHER_GUIDANCE_R2,
        default_revision=PACKAGE_LATEST_DEFAULT_REVISION,
    ),
    _bundle(
        "daily_other_activities",
        _OTHER_INPUT_SCHEMA,
        _OTHER_OUTPUT_SCHEMA,
        _OTHER_GUIDANCE_R3,
        default_revision=PACKAGE_OTHER_DEFAULT_REVISION,
    ),
    # #27 is a new independent daily task; existing three bundle identities
    # above stay byte-for-byte unchanged.
    _bundle(
        "daily_reflection_generate",
        _REFLECTION_INPUT_SCHEMA,
        _REFLECTION_OUTPUT_SCHEMA,
        _REFLECTION_GUIDANCE,
    ),
    _bundle(
        "daily_reflection_generate",
        _REFLECTION_INPUT_SCHEMA,
        _REFLECTION_OUTPUT_SCHEMA,
        _REFLECTION_GUIDANCE_R2,
        default_revision=PACKAGE_REFLECTION_DEFAULT_REVISION,
    ),
    _bundle(
        "daily_reflection_generate",
        _REFLECTION_INPUT_SCHEMA,
        _REFLECTION_OUTPUT_SCHEMA,
        _REFLECTION_GUIDANCE_R3,
        default_revision=PACKAGE_REFLECTION_R3_DEFAULT_REVISION,
    ),
    # Observation data foundation only: fixed package bundles, no editor and no
    # claimable execution in this slice.
    _bundle(
        "game_observation_generate",
        _OBSERVATION_INPUT_SCHEMA,
        _OBSERVATION_GENERATE_OUTPUT_SCHEMA,
        _OBSERVATION_GUIDANCE,
    ),
    _bundle(
        "game_observation_rewrite",
        _OBSERVATION_INPUT_SCHEMA,
        _OBSERVATION_REWRITE_OUTPUT_SCHEMA,
        _OBSERVATION_REWRITE_GUIDANCE,
    ),
    _bundle(
        "game_observation_generate",
        _OBSERVATION_INPUT_SCHEMA,
        _OBSERVATION_GENERATE_OUTPUT_SCHEMA,
        _OBSERVATION_GUIDANCE_R2,
        default_revision=PACKAGE_OBSERVATION_R2_REVISION,
    ),
    _bundle(
        "game_observation_rewrite",
        _OBSERVATION_INPUT_SCHEMA,
        _OBSERVATION_REWRITE_OUTPUT_SCHEMA,
        _OBSERVATION_REWRITE_GUIDANCE_R2,
        default_revision=PACKAGE_OBSERVATION_R2_REVISION,
    ),
    _bundle(
        "game_observation_generate",
        _OBSERVATION_INPUT_SCHEMA,
        _OBSERVATION_GENERATE_OUTPUT_SCHEMA,
        _OBSERVATION_GUIDANCE_R3,
        default_revision=PACKAGE_OBSERVATION_R3_REVISION,
    ),
    _bundle(
        "game_observation_rewrite",
        _OBSERVATION_INPUT_SCHEMA,
        _OBSERVATION_REWRITE_OUTPUT_SCHEMA,
        _OBSERVATION_REWRITE_GUIDANCE_R3,
        default_revision=PACKAGE_OBSERVATION_R3_REVISION,
    ),
    # Class game-config import is deliberately outside the daily three: its
    # prompt bundle exists so the formal task lifecycle can pin/validate it,
    # but prompt_service only lists TASK_TYPES (the daily three).
    _bundle(
        config_ai_contracts.TASK_TYPE,
        config_ai_contracts.INPUT_SCHEMA,
        config_ai_contracts.OUTPUT_SCHEMA,
        config_ai_contracts.GUIDANCE,
    ),
)


def _weekly_bundle_manifest() -> tuple[dict, ...]:
    from app.local.weekly_ai_contracts import weekly_bundle_definitions

    def guidance(value):
        return {
            str(key): (
                "true" if item is True else "false" if item is False else str(item)
            )
            for key, item in dict(value).items()
        }

    return tuple(
        _bundle(
            item["task_type"],
            item["input_schema_json"],
            item["output_schema_json"],
            guidance(item["guidance_defaults_json"]),
            contract_version=item["contract_version"],
            default_revision=item["default_revision"],
        )
        for item in weekly_bundle_definitions()
    )


def _listening_bundle_manifest() -> tuple[dict, ...]:
    from app.local import listening_ai_contracts

    items: list[dict] = []
    for item in listening_ai_contracts.bundle_definitions():
        items.append(
            _bundle(
                item["task_type"],
                item["input_schema_json"],
                item["output_schema_json"],
                dict(item["guidance_defaults_json"]),
            )
        )
        if item["task_type"] == listening_ai_contracts.TASK_NOTE:
            guidance = dict(item["guidance_defaults_json"])
            guidance["text"] = _LISTENING_NOTE_GUIDANCE_R2["text"]
            guidance["uncertainties"] = _LISTENING_NOTE_GUIDANCE_R2["uncertainties"]
            items.append(
                _bundle(
                    item["task_type"],
                    item["input_schema_json"],
                    item["output_schema_json"],
                    guidance,
                    default_revision=PACKAGE_LISTENING_QUOTE_DEFAULT_REVISION,
                )
            )
            guidance = dict(item["guidance_defaults_json"])
            guidance["text"] = _LISTENING_NOTE_GUIDANCE_R3["text"]
            guidance["uncertainties"] = _LISTENING_NOTE_GUIDANCE_R3["uncertainties"]
            items.append(
                _bundle(
                    item["task_type"],
                    item["input_schema_json"],
                    item["output_schema_json"],
                    guidance,
                    default_revision=PACKAGE_LISTENING_HANDWRITING_DEFAULT_REVISION,
                )
            )
        elif item["task_type"] == listening_ai_contracts.TASK_GROUP:
            guidance = dict(item["guidance_defaults_json"])
            guidance["mode"] = _LISTENING_GROUP_GUIDANCE_R2["mode"]
            guidance["groups"] = _LISTENING_GROUP_GUIDANCE_R2["groups"]
            items.append(
                _bundle(
                    item["task_type"],
                    item["input_schema_json"],
                    item["output_schema_json"],
                    guidance,
                    default_revision=PACKAGE_LISTENING_QUOTE_DEFAULT_REVISION,
                )
            )
            guidance = dict(item["guidance_defaults_json"])
            guidance["mode"] = _LISTENING_GROUP_GUIDANCE_R3["mode"]
            guidance["groups"] = _LISTENING_GROUP_GUIDANCE_R3["groups"]
            items.append(
                _bundle(
                    item["task_type"],
                    item["input_schema_json"],
                    item["output_schema_json"],
                    guidance,
                    default_revision=PACKAGE_LISTENING_HANDWRITING_DEFAULT_REVISION,
                )
            )
        elif item["task_type"] == listening_ai_contracts.TASK_GOAL:
            guidance = dict(item["guidance_defaults_json"])
            guidance["goal"] = _LISTENING_GOAL_GUIDANCE_R2["goal"]
            guidance["uncertainties"] = _LISTENING_GOAL_GUIDANCE_R2["uncertainties"]
            items.append(
                _bundle(
                    item["task_type"],
                    item["input_schema_json"],
                    item["output_schema_json"],
                    guidance,
                    default_revision=PACKAGE_LISTENING_EVIDENCE_DEFAULT_REVISION,
                )
            )
        elif item["task_type"] == listening_ai_contracts.TASK_DOMAIN:
            guidance = dict(item["guidance_defaults_json"])
            guidance["overall_evaluation"] = _LISTENING_DOMAIN_GUIDANCE_R2[
                "overall_evaluation"
            ]
            guidance["support_strategy"] = _LISTENING_DOMAIN_GUIDANCE_R2[
                "support_strategy"
            ]
            guidance["items"] = _LISTENING_DOMAIN_GUIDANCE_R2["items"]
            items.append(
                _bundle(
                    item["task_type"],
                    item["input_schema_json"],
                    item["output_schema_json"],
                    guidance,
                    default_revision=PACKAGE_LISTENING_EVIDENCE_DEFAULT_REVISION,
                )
            )
    return tuple(items)


def _weekly_domain_bundle_manifest() -> tuple[dict, ...]:
    return tuple(
        _bundle(
            item["task_type"],
            item["input_schema_json"],
            item["output_schema_json"],
            dict(item["guidance_defaults_json"]),
            contract_version=item["contract_version"],
            default_revision=item["default_revision"],
        )
        for item in weekly_activity_domain_contracts.bundle_definitions()
    )


def _curriculum_bundle_manifest() -> tuple[dict, ...]:
    return tuple(
        _bundle(
            item["task_type"],
            item["input_schema_json"],
            item["output_schema_json"],
            dict(item["guidance_defaults_json"]),
            contract_version=item["contract_version"],
            default_revision=item["default_revision"],
        )
        for item in curriculum_ai_contracts.bundle_definitions()
    )


def _directional_bundle_manifest() -> tuple[dict, ...]:
    from app.local import directional_revision_contracts

    items: list[dict] = []
    for item in directional_revision_contracts.bundle_definitions():
        items.append(
            _bundle(
                item["task_type"],
                item["input_schema_json"],
                item["output_schema_json"],
                dict(item["guidance_defaults_json"]),
                contract_version=item["contract_version"],
                default_revision=item["default_revision"],
            )
        )
        guidance = dict(item["guidance_defaults_json"])
        guidance["fidelity"] = _DIRECTIONAL_FIDELITY_R2
        guidance["listening_evidence"] = _DIRECTIONAL_LISTENING_EVIDENCE_R2
        items.append(
            _bundle(
                item["task_type"],
                item["input_schema_json"],
                item["output_schema_json"],
                guidance,
                contract_version=item["contract_version"],
                default_revision=PACKAGE_DIRECTIONAL_QUOTE_DEFAULT_REVISION,
            )
        )
        guidance = dict(item["guidance_defaults_json"])
        guidance["fidelity"] = _LISTENING_DIRECTIONAL_CURRENT_FORM_R3
        guidance["listening_evidence"] = _DIRECTIONAL_LISTENING_EVIDENCE_R2
        items.append(
            _bundle(
                item["task_type"],
                item["input_schema_json"],
                item["output_schema_json"],
                guidance,
                contract_version=item["contract_version"],
                default_revision=PACKAGE_DIRECTIONAL_CURRENT_FORM_DEFAULT_REVISION,
            )
        )
    return tuple(items)


PROMPT_BUNDLE_MANIFEST = (
    PROMPT_BUNDLE_MANIFEST
    + _weekly_bundle_manifest()
    + _weekly_domain_bundle_manifest()
    + _listening_bundle_manifest()
    + _curriculum_bundle_manifest()
    + _directional_bundle_manifest()
)

GUIDANCE_FIELDS: dict[str, tuple[str, ...]] = {
    bundle["task_type"]: tuple(bundle["guidance_defaults_json"].keys())
    for bundle in PROMPT_BUNDLE_MANIFEST
}


# ---------------------------------------------------------------------------
# Output contract (local pure validation, G06)
# ---------------------------------------------------------------------------


class _StrictModel(BaseModel):
    # Recursive extra=forbid and no explicit null: a candidate may never carry
    # an unlisted/ID/reflection key or an explicit null where the contract
    # says "", omit or a real string.
    model_config = ConfigDict(extra="forbid", strict=True)

    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_null(cls, data: Any) -> Any:
        if isinstance(data, dict):
            for key, value in data.items():
                if value is None:
                    raise ValueError(f"{key} 不能为显式 null（应省略或使用空字符串）")
        return data


class _Game(_StrictModel):
    name: StrictStr = Field(..., min_length=1, max_length=MAX_STRING_CHARS)


class _SplitGroupActivity(_StrictModel):
    theme: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    objectives: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    preparation: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    key_points: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    difficult_points: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    process: StrictStr = Field(..., max_length=MAX_STRING_CHARS)

    @field_validator("theme")
    @classmethod
    def _theme_utf8_limit(cls, value: str) -> str:
        # The activity short name is the one field the report fixes at 256
        # UTF-8 bytes; the other five fields keep the existing 100k char cap.
        if len(value.encode("utf-8")) > 256:
            raise ValueError("theme 不能超过 256 UTF-8 字节")
        return value


class SplitCandidate(_StrictModel):
    group_activity: _SplitGroupActivity


class _AdaptProcessChange(_StrictModel):
    """UI-facing operation metadata of one local adapt patch (no material)."""

    operation: Literal["replace", "insert", "no_change"]
    step_index: StrictInt | None = None
    after_step_index: StrictInt | None = None

    @model_validator(mode="after")
    def _validate_operation(self) -> "_AdaptProcessChange":
        if self.operation == "no_change":
            if self.step_index is not None or self.after_step_index is not None:
                raise ValueError("no_change 不得携带索引")
        elif self.operation == "replace":
            if (
                self.step_index is None
                or self.step_index < 1
                or self.after_step_index is not None
            ):
                raise ValueError("replace 必须只携带从 1 起的 step_index")
        else:
            if (
                self.after_step_index is None
                or self.after_step_index < 0
                or self.step_index is not None
            ):
                raise ValueError("insert 必须只携带从 0 起的 after_step_index")
        return self


class _AdaptGroupActivity(_StrictModel):
    process: StrictStr = Field(..., max_length=MAX_STRING_CHARS)


class AdaptCandidate(_StrictModel):
    # Historical adapt candidates store only the final process.  New candidates
    # (2026-12-09) also expose the one operation that produced it.
    process: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    process_change: _AdaptProcessChange | None = None
    group_activity: _AdaptGroupActivity | None = None

    @model_validator(mode="after")
    def _shape(self) -> "AdaptCandidate":
        if self.process is not None:
            if self.process_change is not None or self.group_activity is not None:
                raise ValueError("process 不能与 process_change/group_activity 同时出现")
            return self
        if self.process_change is None or self.group_activity is None:
            raise ValueError("候选必须提供 process 或 process_change+group_activity")
        return self


class ReflectionCandidate(_StrictModel):
    reflection: StrictStr = Field(..., max_length=MAX_STRING_CHARS)


class _MorningGroup(_StrictModel):
    group_kind: Literal["collective", "free_choice"]
    games: list[_Game] = Field(..., min_length=1, max_length=MAX_ARRAY_ITEMS)
    # Optional output fields may only be *omitted*; an explicit null is rejected
    # by ``_StrictModel`` and omission stays dropped in the canonical output.
    focus_guidance: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    shared_objectives: StrictStr | None = Field(
        default=None, max_length=MAX_STRING_CHARS
    )
    guidance_points: StrictStr | None = Field(
        default=None, max_length=MAX_STRING_CHARS
    )


class _MorningTalk(_StrictModel):
    topic: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    questions: StrictStr = Field(..., max_length=MAX_STRING_CHARS)


class _PostGroupGame(_StrictModel):
    context_kind: Literal["area", "outdoor", "special_room"]
    games: list[_Game] = Field(..., min_length=1, max_length=MAX_ARRAY_ITEMS)
    area: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    focus_guidance: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    objectives: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    guidance: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    support_strategy: StrictStr | None = Field(
        default=None, max_length=MAX_STRING_CHARS
    )


class _AfternoonOutdoor(_StrictModel):
    games: list[_Game] = Field(..., min_length=1, max_length=MAX_ARRAY_ITEMS)
    area: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    observation_focus: StrictStr | None = Field(
        default=None, max_length=MAX_STRING_CHARS
    )
    objectives: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    guidance: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    support_strategy: StrictStr | None = Field(
        default=None, max_length=MAX_STRING_CHARS
    )


class _BaseOtherActivitiesCandidate(_StrictModel):
    """Read-only previous candidate reference; legal fields, not a new output."""

    morning_games: list[_MorningGroup] | None = Field(
        default=None, max_length=MAX_ARRAY_ITEMS
    )
    morning_talk: _MorningTalk | None = None
    post_group_games: list[_PostGroupGame] | None = Field(
        default=None, max_length=MAX_ARRAY_ITEMS
    )
    afternoon_outdoor: _AfternoonOutdoor | None = None


class OtherActivitiesCandidate(_StrictModel):
    morning_games: list[_MorningGroup] | None = Field(
        default=None, max_length=MAX_ARRAY_ITEMS
    )
    morning_talk: _MorningTalk | None = None
    post_group_games: list[_PostGroupGame] | None = Field(
        default=None, max_length=MAX_ARRAY_ITEMS
    )
    afternoon_outdoor: _AfternoonOutdoor | None = None

    @model_validator(mode="after")
    def _validate_boards(self) -> "OtherActivitiesCandidate":
        if (
            self.morning_games is None
            and self.morning_talk is None
            and self.post_group_games is None
            and self.afternoon_outdoor is None
        ):
            raise ValueError("至少需要提供一个活动板块")
        if self.morning_games is not None:
            kinds = [group.group_kind for group in self.morning_games]
            if len(kinds) != 2:
                raise ValueError("晨间游戏必须恰好一组集体和一组自选")
            if kinds.count("collective") != 1 or kinds.count("free_choice") != 1:
                raise ValueError("晨间游戏必须恰好一集体一自选")
            for group in self.morning_games:
                if len(group.games) != 1:
                    raise ValueError("晨间每组游戏必须恰好一个")
        return self


_OUTPUT_MODELS: dict[str, type[BaseModel]] = {
    "daily_lesson_split": SplitCandidate,
    "daily_process_adapt": AdaptCandidate,
    "daily_other_activities": OtherActivitiesCandidate,
    "daily_reflection_generate": ReflectionCandidate,
}


# ---------------------------------------------------------------------------
# Input contract (local pure validation)
# ---------------------------------------------------------------------------
#
# Inputs are *not* symmetric with outputs: the split/adapt inputs carry strict
# non-null strings, while the manual de-identified OTHER-activities input (the
# D1 snapshot and an optional game config) may legitimately carry empty strings
# or null for "not filled yet". These models mirror the frozen 0004 input
# schemas exactly; the real source projection is W3/W4.


class _InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SplitInput(_InputModel):
    raw_lesson_plan: StrictStr
    grade: Literal["small", "middle", "large"]
    source_outline: list[StrictStr] | None = Field(default=None, max_length=64)
    classroom_process_text: StrictStr | None = None
    post_lesson_text: StrictStr | None = None
    revision_instruction: StrictStr | None = None
    base_candidate: SplitCandidate | None = None


class _AdaptActivity(_InputModel):
    """The six collective-activity fields sent with a 2026-12-09 adapt task.

    The frozen bundle input schema still describes the historical
    ``process_source``/``grade`` shape; this optional runtime context lets new
    requests carry the whole activity without changing the frozen identity.
    Historical inputs omit it and keep their original payload/hash.
    """

    theme: StrictStr | None = None
    objectives: StrictStr | None = None
    preparation: StrictStr | None = None
    key_points: StrictStr | None = None
    difficult_points: StrictStr | None = None
    process: StrictStr | None = None


class AdaptInput(_InputModel):
    process_source: StrictStr
    grade: Literal["small", "middle", "large"]
    activity: _AdaptActivity | None = None
    # 2026-12-10: the selected saved/frozen source text (including its
    # preparation and post-body appendices) is provided as the factual basis
    # for age adaptation.  Historical inputs omit it and keep their hash.
    raw_lesson_plan: StrictStr | None = None
    # #20 regeneration: the server-verified current candidate process and the
    # teacher's direction. Both are optional so historical inputs stay valid.
    base_candidate_process: StrictStr | None = None
    revision_instruction: StrictStr | None = None
    split_baseline_process: StrictStr | None = None


class _HolidayRef(_InputModel):
    date: StrictStr
    name: StrictStr = Field(..., min_length=1)


class _CalendarContext(_InputModel):
    effective_state: Literal["teaching", "non_teaching", "unknown"]
    weekday: StrictInt = Field(..., ge=1, le=7)
    holiday_context: list[_HolidayRef] = Field(..., max_length=MAX_ARRAY_ITEMS)


class _InputGameLocation(_InputModel):
    kind: Literal["area", "special_room", "outdoor"]
    name: StrictStr = Field(..., min_length=1, max_length=80)
    guidance: StrictStr | None = Field(default=None, max_length=2000)


class _InputGameConfig(_InputModel):
    locations: list[_InputGameLocation] = Field(..., max_length=MAX_ARRAY_ITEMS * 3)
    game_scope: StrictStr | None = Field(default=None, max_length=8000)
    guidance: StrictStr | None = Field(default=None, max_length=8000)


class _InputGame(_InputModel):
    name: StrictStr


class _InputMorningGroup(_InputModel):
    group_kind: Literal["collective", "free_choice"]
    games: list[_InputGame] = Field(..., max_length=MAX_ARRAY_ITEMS)
    focus_guidance: StrictStr | None = None
    shared_objectives: StrictStr | None = None
    guidance_points: StrictStr | None = None


class _InputGroupActivity(_InputModel):
    theme: StrictStr | None = None
    objectives: StrictStr | None = None
    preparation: StrictStr | None = None
    key_points: StrictStr | None = None
    difficult_points: StrictStr | None = None
    process: StrictStr | None = None


class _InputMorningTalk(_InputModel):
    topic: StrictStr | None = None
    questions: StrictStr | None = None


class _InputPostGroup(_InputModel):
    context_kind: Literal["area", "outdoor", "special_room"]
    games: list[_InputGame] = Field(..., max_length=MAX_ARRAY_ITEMS)
    area: StrictStr | None = None
    focus_guidance: StrictStr | None = None
    objectives: StrictStr | None = None
    guidance: StrictStr | None = None
    support_strategy: StrictStr | None = None


class _InputAfternoonOutdoor(_InputModel):
    games: list[_InputGame] = Field(..., max_length=MAX_ARRAY_ITEMS)
    area: StrictStr | None = None
    observation_focus: StrictStr | None = None
    objectives: StrictStr | None = None
    guidance: StrictStr | None = None
    support_strategy: StrictStr | None = None


class _DailyPlanSnapshot(_InputModel):
    group_activity: _InputGroupActivity | None = None
    morning_games: list[_InputMorningGroup] | None = Field(
        default=None, max_length=MAX_ARRAY_ITEMS
    )
    morning_talk: _InputMorningTalk | None = None
    post_group_games: list[_InputPostGroup] | None = Field(
        default=None, max_length=MAX_ARRAY_ITEMS
    )
    afternoon_outdoor: _InputAfternoonOutdoor | None = None

    @model_validator(mode="after")
    def _morning_group_counts(self) -> "_DailyPlanSnapshot":
        # Frozen input schema: morning_games allows at most one group per kind
        # (minContains 0 / maxContains 1). This is the *input* rule; it is not
        # the output rule (which requires exactly one collective and one
        # free_choice). null, an empty list or a single kind remain legal.
        if self.morning_games:
            kinds = [group.group_kind for group in self.morning_games]
            if kinds.count("collective") > 1 or kinds.count("free_choice") > 1:
                raise ValueError("晨间游戏每种 group_kind 最多一组")
        return self


class OtherActivitiesInput(_InputModel):
    revision_instruction: StrictStr | None = None
    base_candidate: _BaseOtherActivitiesCandidate | None = None
    plan_date: StrictStr
    week_number: StrictInt = Field(..., ge=1)
    calendar_context: _CalendarContext
    game_config: _InputGameConfig | None
    daily_plan_snapshot: _DailyPlanSnapshot
    target_grade: Literal["small", "middle", "large"]


class _ReflectionGroupActivity(_InputModel):
    theme: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    objectives: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    preparation: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    key_points: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    difficult_points: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    process: StrictStr = Field(..., max_length=MAX_STRING_CHARS)


class _ReflectionPlanSnapshot(_InputModel):
    group_activity: _ReflectionGroupActivity


class ReflectionInput(_InputModel):
    plan_date: StrictStr
    week_number: StrictInt = Field(..., ge=1)
    weekday: StrictInt = Field(..., ge=1, le=7)
    target_grade: Literal["small", "middle", "large"]
    plan_snapshot: _ReflectionPlanSnapshot
    implementation_materials: StrictStr = Field(..., min_length=1, max_length=5000)
    revision_instruction: StrictStr | None = Field(default=None, max_length=500)
    current_reflection: StrictStr | None = Field(default=None, max_length=100000)


# ---------------------------------------------------------------------------
# Observation input/output contract (E06/E07)
# ---------------------------------------------------------------------------


class _ObservationCleanTextModel(_StrictModel):
    """Trim only observation text; daily candidate text stays byte-stable."""

    @model_validator(mode="after")
    def _trim_observation_text(self) -> "_ObservationCleanTextModel":
        for name in type(self).model_fields:
            value = getattr(self, name)
            if isinstance(value, str):
                setattr(
                    self,
                    name,
                    value.replace("\r\n", "\n").replace("\r", "\n").strip(),
                )
        return self


class ObservationEvaluationOutput(_ObservationCleanTextModel):
    health: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    language: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    social: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    science: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    arts: StrictStr = Field(..., max_length=MAX_STRING_CHARS)


class ObservationGenerateCandidate(_ObservationCleanTextModel):
    observation_goal: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    observation_process: StrictStr = Field(..., max_length=MAX_STRING_CHARS)
    analysis_evaluation: ObservationEvaluationOutput
    support_strategy: StrictStr = Field(..., max_length=MAX_STRING_CHARS)


class ObservationRewriteCandidate(_ObservationCleanTextModel):
    target: Literal[
        "observation_goal",
        "observation_process",
        "analysis_evaluation",
        "support_strategy",
    ]
    text: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    analysis_evaluation: ObservationEvaluationOutput | None = None

    @model_validator(mode="after")
    def _target_shape(self) -> "ObservationRewriteCandidate":
        if self.target == "analysis_evaluation":
            if self.analysis_evaluation is None or self.text is not None:
                raise ValueError("评价分析目标必须且只能返回五领域对象")
        else:
            if self.text is None or self.analysis_evaluation is not None:
                raise ValueError("文本目标必须且只能返回 text")
        return self


_OUTPUT_MODELS.update(
    {
        "game_observation_generate": ObservationGenerateCandidate,
        "game_observation_rewrite": ObservationRewriteCandidate,
    }
)


class ObservationInputPhoto(_InputModel):
    # Internal asset ids stay in local photo rows; the provider projection
    # omits them, so the runtime input validator accepts their absence.
    asset_id: StrictStr | None = Field(default=None, max_length=32)
    content_hash: StrictStr = Field(..., pattern=r"^[0-9a-fA-F]{64}$")
    work_hash: StrictStr = Field(..., pattern=r"^[0-9a-fA-F]{64}$")
    format: Literal["jpeg", "png", "webp", "gif", "bmp"]
    width: StrictInt = Field(..., ge=1)
    height: StrictInt = Field(..., ge=1)
    orientation: StrictInt | None = Field(default=None, ge=1, le=8)
    sort_order: StrictInt = Field(..., ge=0)
    caption: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)


class ObservationEvaluationInput(_InputModel):
    health: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    language: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    social: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    science: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    arts: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)


class ObservationInput(_InputModel):
    record_type: Literal["public", "indoor", "outdoor"]
    observation_date: StrictStr | None = None
    start_time: StrictStr | None = None
    end_time: StrictStr | None = None
    adult_count: StrictInt | None = Field(default=None, ge=0)
    child_count: StrictInt | None = Field(default=None, ge=0)
    age_years: StrictInt | None = Field(default=None, ge=0)
    subjects: list[dict[str, StrictStr]] = Field(
        default_factory=list, max_length=MAX_ARRAY_ITEMS
    )
    environment: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    observation_goal: StrictStr | None = Field(default=None, max_length=MAX_STRING_CHARS)
    observation_process: StrictStr | None = Field(
        default=None, max_length=MAX_STRING_CHARS
    )
    analysis_evaluation: ObservationEvaluationInput | None = None
    support_strategy: StrictStr | None = Field(
        default=None, max_length=MAX_STRING_CHARS
    )
    photos: list[ObservationInputPhoto] = Field(
        default_factory=list, max_length=MAX_OBSERVATION_PHOTOS
    )
    target: (
        Literal[
            "observation_goal",
            "observation_process",
            "analysis_evaluation",
            "support_strategy",
        ]
        | None
    ) = None
    rewrite_source: StrictStr | None = Field(
        default=None, max_length=MAX_STRING_CHARS
    )

    @model_validator(mode="after")
    def _photo_order_and_subjects(self) -> "ObservationInput":
        seen: set[str] = set()
        for index, photo in enumerate(self.photos):
            if photo.sort_order != index:
                raise ValueError("photos.sort_order 必须等于数组下标")
            if photo.asset_id is not None:
                if photo.asset_id in seen:
                    raise ValueError("photos.asset_id 不得重复")
                seen.add(photo.asset_id)
        for index, subject in enumerate(self.subjects):
            if set(subject.keys()) != {"name"}:
                raise ValueError("subjects 每项必须只含 name")
            if not subject["name"].strip():
                raise ValueError(f"subjects[{index}].name 不能为空")
        return self


_INPUT_MODELS: dict[str, type[BaseModel]] = {
    "daily_lesson_split": SplitInput,
    "daily_process_adapt": AdaptInput,
    "daily_other_activities": OtherActivitiesInput,
    "daily_reflection_generate": ReflectionInput,
    "game_observation_generate": ObservationInput,
    "game_observation_rewrite": ObservationInput,
}


class CandidateInvalid(ValueError):
    """A model candidate failed the frozen output contract."""


def _ensure_capacity(value: Any) -> None:
    """Refuse a candidate whose canonical UTF-8 serialization exceeds 1 MiB.

    The spec cap is a byte cap, so the length is measured on the UTF-8 encoded
    canonical JSON, never on the (shorter) character count.
    """
    try:
        encoded = canonical_json(value).encode("utf-8")
    except (TypeError, ValueError):
        raise CandidateInvalid("候选无法序列化") from None
    if len(encoded) > MAX_SERIALIZED_CHARS:
        raise CandidateInvalid("候选序列化总量超过工程上限")


def _safe_field_summary(exc: ValidationError) -> str:
    """A safe, material-free summary: field location + rule type only.

    Never embeds Pydantic's ``input_value`` or the original exception text, so
    a validation failure can be returned to the client or logged without
    leaking the candidate / material.
    """
    parts: list[str] = []
    for error in exc.errors(include_url=False, include_input=False):
        loc = ".".join(str(item) for item in error.get("loc", ()))
        parts.append(f"{loc}:{error.get('type', 'invalid')}")
    return "; ".join(parts[:32]) or "invalid"


def validate_candidate(task_type: str, candidate: Any) -> dict:
    """Validate one model candidate against the frozen output contract.

    Returns the canonical candidate dict (JSON-safe). Raises ``CandidateInvalid``
    for unknown task types, structure violations, explicit null, extra/ID or
    reflection keys, or capacity overflow (spec §5.3, G06). The raised message
    carries only safe field locations and rule types; the raw Pydantic error
    (which contains ``input_value`` and the whole material) is never chained or
    re-exposed. Structure validation is deliberately separate from dynamic
    source cross-checking (W4).
    """
    if task_type in LISTENING_TASK_TYPES:
        from app.local import listening_ai_contracts

        try:
            return listening_ai_contracts.validate_candidate(task_type, candidate)
        except listening_ai_contracts.ListeningAIContractError as exc:
            raise CandidateInvalid(str(exc)) from None
    if task_type not in _OUTPUT_MODELS:
        raise CandidateInvalid(f"未知任务类型 {task_type!r}")
    if not isinstance(candidate, dict):
        raise CandidateInvalid("候选必须是 JSON 对象")
    _ensure_capacity(candidate)
    model = _OUTPUT_MODELS[task_type]
    try:
        parsed = model.model_validate(candidate)
    except ValidationError as exc:
        raise CandidateInvalid(
            "候选结构无效：" + _safe_field_summary(exc)
        ) from None
    except Exception:
        raise CandidateInvalid("候选结构无效") from None
    return parsed.model_dump(exclude_none=True, mode="json")


def _validate_iso_date(value: str) -> str:
    from datetime import date as _date

    try:
        _date.fromisoformat(value)
    except ValueError:
        raise ValueError("日期必须是 ISO 格式")
    return value


def validate_input(task_type: str, payload: Any) -> dict:
    """Validate a business input payload against the frozen input contract.

    Unlike the output contract, the manual OTHER-activities input may carry
    empty strings or null for "not filled yet" (the D1 snapshot and an optional
    game config). Fields not provided stay omitted. Raises ``CandidateInvalid``
    for unknown task types or contract violations. The real de-identified
    source projection is W3/W4; this only checks the frozen contract shape.
    """
    if task_type in LISTENING_TASK_TYPES:
        from app.local import listening_ai_contracts

        try:
            return listening_ai_contracts.validate_input(task_type, payload)
        except listening_ai_contracts.ListeningAIContractError as exc:
            raise CandidateInvalid(str(exc)) from None
    if task_type not in _INPUT_MODELS:
        raise CandidateInvalid(f"未知任务类型 {task_type!r}")
    if not isinstance(payload, dict):
        raise CandidateInvalid("输入必须是 JSON 对象")
    try:
        parsed = _INPUT_MODELS[task_type].model_validate(payload)
    except ValidationError as exc:
        raise CandidateInvalid(
            "输入结构无效：" + _safe_field_summary(exc)
        ) from None
    except Exception:
        raise CandidateInvalid("输入结构无效") from None
    dumped = parsed.model_dump(exclude_unset=True, mode="json")
    if task_type == "daily_other_activities":
        try:
            _validate_iso_date(dumped["plan_date"])
            for item in dumped["calendar_context"]["holiday_context"]:
                _validate_iso_date(item["date"])
        except (KeyError, ValueError):
            raise CandidateInvalid("输入结构无效：日期字段格式") from None
    elif task_type in OBSERVATION_TASK_TYPES:
        _validate_observation_input(task_type, dumped)
    return dumped


def _validate_observation_input(task_type: str, dumped: dict[str, Any]) -> None:
    """Runtime shape rules shared by submission, claim and adoption."""
    from datetime import date as _date
    import re as _re

    try:
        if dumped.get("observation_date") is not None:
            _date.fromisoformat(dumped["observation_date"])
        for key in ("start_time", "end_time"):
            value = dumped.get(key)
            if value is not None and not _re.match(r"^(?:[01]\d|2[0-3]):[0-5]\d$", value):
                raise ValueError(key)
        photos = dumped.get("photos") or []
        if len(photos) > MAX_OBSERVATION_PHOTOS:
            raise ValueError("photos")
        for index, photo in enumerate(photos):
            if photo.get("sort_order") != index:
                raise ValueError("photos.sort_order")
        if task_type == "game_observation_generate":
            if dumped.get("target") is not None or dumped.get("rewrite_source") is not None:
                raise ValueError("generate target")
        else:
            target = dumped.get("target")
            if target not in OBSERVATION_TARGETS:
                raise ValueError("target")
            if target == "analysis_evaluation":
                if dumped.get("rewrite_source") is not None:
                    raise ValueError("rewrite_source")
            elif not isinstance(dumped.get("rewrite_source"), str):
                raise ValueError("rewrite_source")
    except (KeyError, TypeError, ValueError):
        raise CandidateInvalid("输入结构无效：观察字段格式") from None


def validate_guidance_map(task_type: str, mapping: Any) -> dict[str, str]:
    """Validate a full guidance map for one task against the frozen fields."""
    if task_type not in TASK_TYPES:
        raise LocalValidationError("不支持的日任务类型")
    if not isinstance(mapping, dict):
        raise LocalValidationError("guidance 必须是对象")
    expected = GUIDANCE_FIELDS[task_type]
    if sorted(mapping.keys()) != sorted(expected):
        raise LocalValidationError("guidance 字段集必须与当前契约完全一致")
    normalized: dict[str, str] = {}
    for key, value in mapping.items():
        if not isinstance(value, str):
            raise LocalValidationError(f"指导字段 {key} 必须是字符串")
        if len(value) > GUIDANCE_MAX_CHARS:
            raise LocalValidationError(
                f"指导字段 {key} 不能超过 {GUIDANCE_MAX_CHARS} 个字符"
            )
        normalized[key] = value
    return normalized


# ---------------------------------------------------------------------------
# Bundle registration and head synchronization
# ---------------------------------------------------------------------------


def _normalize_manifest(bundles) -> dict[tuple[str, int, int], dict]:
    items: dict[tuple[str, int, int], dict] = {}
    for bundle in bundles:
        try:
            task_type = bundle["task_type"]
            contract = bundle["contract_version"]
            default = bundle["default_revision"]
            guidance = dict(bundle["guidance_defaults_json"])
        except (KeyError, TypeError) as exc:
            raise LocalValidationError("提示词包清单项不完整") from exc
        if task_type not in REGISTERED_TASK_TYPES:
            raise LocalValidationError("提示词包清单包含未登记任务类型")
        if (
            not isinstance(contract, int)
            or isinstance(contract, bool)
            or contract < 1
            or not isinstance(default, int)
            or isinstance(default, bool)
            or default < 1
        ):
            raise LocalValidationError("提示词包版本必须是正整数")
        for key, value in guidance.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise LocalValidationError("默认指导字段必须是字符串")
            if len(value) > GUIDANCE_MAX_CHARS:
                raise LocalValidationError("默认指导字段超过长度上限")
        expected = bundle.get("bundle_hash") or bundle_hash(
            bundle["input_schema_json"], bundle["output_schema_json"], guidance
        )
        actual = bundle_hash(
            bundle["input_schema_json"], bundle["output_schema_json"], guidance
        )
        if expected != actual:
            raise LocalValidationError("提示词包摘要有误")
        key = (task_type, contract, default)
        if key in items:
            raise LocalValidationError("提示词包清单存在重复键")
        items[key] = {
            "input_schema_json": bundle["input_schema_json"],
            "output_schema_json": bundle["output_schema_json"],
            "guidance_defaults_json": guidance,
            "bundle_hash": actual,
        }
    return items


def _contract_shape(
    input_schema: Any, output_schema: Any, guidance: dict
) -> tuple[str, str, tuple[str, ...]]:
    """The structural identity of a contract: schemas + guidance field set.

    Within one ``(task_type, contract_version)`` a new ``default_revision`` may
    only change the *text*; a different input/output schema or guidance field
    set must ship as a new contract version (it cannot bypass required-field
    adaptation through an ordinary default update).
    """
    return (
        canonical_json(input_schema),
        canonical_json(output_schema),
        tuple(sorted(guidance.keys())),
    )


def _targets(items: dict[tuple[str, int, int], dict]) -> dict[str, dict]:
    targets: dict[str, dict] = {}
    for (task_type, contract, default) in items:
        current = targets.get(task_type)
        if current is None or contract > current["required_contract_version"]:
            targets[task_type] = {
                "required_contract_version": contract,
                "latest_default_revision": default,
            }
        elif contract == current["required_contract_version"]:
            if default > current["latest_default_revision"]:
                current["latest_default_revision"] = default
    return targets


def initial_prompt_seed() -> dict[str, dict]:
    """Effective initial bundle per task for a brand-new archive."""
    targets = _targets(_normalize_manifest(PROMPT_BUNDLE_MANIFEST))
    seed: dict[str, dict] = {}
    for task_type, target in targets.items():
        match = [
            bundle
            for bundle in PROMPT_BUNDLE_MANIFEST
            if bundle["task_type"] == task_type
            and bundle["contract_version"] == target["required_contract_version"]
            and bundle["default_revision"] == target["latest_default_revision"]
        ]
        bundle = match[0]
        seed[task_type] = {
            "contract_version": bundle["contract_version"],
            "default_revision": bundle["default_revision"],
            "guidance": dict(bundle["guidance_defaults_json"]),
        }
    return seed


def effective_prompt_seed(
    session: Session,
    *,
    task_types: tuple[str, ...] | None = None,
    required_task_types: tuple[str, ...] | None = None,
    builtin_only: bool = False,
) -> dict[str, dict]:
    """Effective initial bundle per task from the *registered* bundles only.

    A brand-new archive must seed its first personal version from bundles that
    are actually committed in ``local_prompt_bundles`` (normally the frozen
    contract v1 / default r1 seeded by migration 0004, plus any default that a
    successful startup sync registered). It never references an unregistered
    manifest entry, so a refused package sync (``PROMPT_BUNDLE_CONFLICT``) can
    no longer leave initialization pointing at a missing bundle. The highest
    ``(contract_version, default_revision)`` per task wins.

    ``required_task_types`` defaults to the requested set.  Profile creation
    asks for all registered types but only requires the daily three, so a
    degraded observation package never blocks manual initialization.
    """
    requested = tuple(task_types or TASK_TYPES)
    required = set(required_task_types if required_task_types is not None else requested)
    if builtin_only:
        # No verified package cache: prefer this build's manifest target, but
        # fall back to the frozen contract-v1/r1 row that migration 0004 (or a
        # later task registration) actually committed.  This keeps a refused
        # package sync from blocking manual first-time setup while never
        # selecting an arbitrary historical remote revision.
        builtin = initial_prompt_seed()
        seed = {}
        for task_type in requested:
            item = builtin.get(task_type)
            row = None
            if item is not None:
                row = session.get(
                    LocalPromptBundle,
                    (
                        task_type,
                        item["contract_version"],
                        item["default_revision"],
                    ),
                )
            if row is None:
                row = session.get(LocalPromptBundle, (task_type, 1, 1))
            if row is None:
                if task_type in required:
                    raise LocalStorageError(
                        "内置提示词包未登记，无法建立初版个人指导"
                    )
                continue
            guidance = row.guidance_defaults_json
            if not isinstance(guidance, dict):
                raise LocalStorageError("提示词包默认指导损坏")
            seed[task_type] = {
                "contract_version": row.contract_version,
                "default_revision": row.default_revision,
                "guidance": dict(guidance),
            }
        return seed
    rows = session.scalars(
        select(LocalPromptBundle).where(LocalPromptBundle.task_type.in_(requested))
    ).all()
    best: dict[str, LocalPromptBundle] = {}
    for row in rows:
        current = best.get(row.task_type)
        if current is None or (
            row.contract_version,
            row.default_revision,
        ) > (current.contract_version, current.default_revision):
            best[row.task_type] = row
    seed: dict[str, dict] = {}
    for task_type in requested:
        row = best.get(task_type)
        if row is None:
            if task_type in required:
                raise LocalStorageError("提示词包缺失，无法建立初版个人指导")
            continue
        guidance = row.guidance_defaults_json
        if not isinstance(guidance, dict):
            raise LocalStorageError("提示词包默认指导损坏")
        seed[task_type] = {
            "contract_version": row.contract_version,
            "default_revision": row.default_revision,
            "guidance": dict(guidance),
        }
    return seed


def _ensure_missing_observation_prompt_seeds(
    session: Session,
    items: dict[tuple[str, int, int], dict],
    targets: dict[str, dict],
    now,
) -> int:
    """Add only missing extended personal version/head pairs.

    This backfills newly added task types (observation/weekly/listening/
    configuration/reflection) for existing profiles.  Existing daily and
    extended personal text is never updated.  A head without its current
    version, or a version without a head, is treated as corrupt instead of
    being silently half-repaired.
    """
    extended_targets = {
        task_type: targets[task_type]
        for task_type in BACKFILL_TASK_TYPES
        if task_type in targets
    }
    if not extended_targets:
        return 0
    seeded = 0
    profile_ids = list(session.scalars(select(LocalProfile.id)).all())
    for profile_id in profile_ids:
        for task_type, target in extended_targets.items():
            head = session.get(LocalPersonalPromptHead, (profile_id, task_type))
            if head is not None:
                version = session.get(
                    LocalPersonalPromptVersion,
                    (profile_id, task_type, head.current_revision),
                )
                if version is None:
                    raise LocalStorageError("扩展个人指导头缺少当前版本")
                continue
            existing_version = session.scalars(
                select(LocalPersonalPromptVersion).where(
                    LocalPersonalPromptVersion.profile_id == profile_id,
                    LocalPersonalPromptVersion.task_type == task_type,
                )
            ).first()
            if existing_version is not None:
                raise LocalStorageError("扩展个人指导版本存在但头缺失")
            key = (
                task_type,
                target["required_contract_version"],
                target["latest_default_revision"],
            )
            item = items.get(key)
            if item is None:
                raise LocalStorageError("扩展提示词包目标缺失")
            session.add(
                LocalPersonalPromptVersion(
                    profile_id=profile_id,
                    task_type=task_type,
                    revision=1,
                    contract_version=target["required_contract_version"],
                    based_default_revision=target["latest_default_revision"],
                    guidance_json=dict(item["guidance_defaults_json"]),
                    orphaned_guidance_json=None,
                    action="initial",
                    rejected_default_revision=None,
                    created_at=now,
                )
            )
            session.add(
                LocalPersonalPromptHead(
                    profile_id=profile_id,
                    task_type=task_type,
                    current_revision=1,
                    required_contract_version=target["required_contract_version"],
                    latest_default_revision=target["latest_default_revision"],
                    created_at=now,
                    updated_at=now,
                )
            )
            seeded += 1
    return seeded


def _head_target_decision(
    task_type: str,
    current_required: int,
    current_latest: int,
    required: int,
    latest: int,
) -> str:
    """Decide whether a sync may advance, keep or must refuse a head.

    A later default already registered by a verified package is kept, not
    treated as a downgrade.  A higher required contract than this build knows
    is still refused: that needs a compatible application build.
    """
    if current_required > required:
        raise LocalPromptContractRegression(details={"task_type": task_type})
    if current_required == required and current_latest > latest:
        return "keep"
    if current_required != required or current_latest != latest:
        return "update"
    return "same"


def _auto_advance_default_only(
    session: Session,
    targets: dict[str, dict],
    *,
    profile_ids: list[str] | None = None,
    now=None,
) -> int:
    """Move untouched personal defaults to a newly registered default revision.

    Only a personal version that is still the application-initialized default
    may move: ``action == "initial"``, no rejected revision, the same required
    contract, and text equal to the bundle it was based on.  Explicit edits,
    accepts, rejects and adaptations are preserved verbatim.  Historical
    versions and in-flight execution pins are never updated; a new version is
    appended and the head's current revision advances.
    """
    if profile_ids is None:
        profile_ids = list(session.scalars(select(LocalProfile.id)).all())
    advanced = 0
    timestamp = now or utc_now()
    for profile_id in profile_ids:
        for task_type, target in targets.items():
            head = session.get(LocalPersonalPromptHead, (profile_id, task_type))
            if head is None:
                continue
            version = session.get(
                LocalPersonalPromptVersion,
                (profile_id, task_type, head.current_revision),
            )
            if version is None:
                raise LocalStorageError("个人指导头缺少当前版本")
            required = target["required_contract_version"]
            latest = target["latest_default_revision"]
            if version.contract_version != required:
                continue
            if version.action != "initial":
                continue
            if version.rejected_default_revision is not None:
                continue
            old_bundle = session.get(
                LocalPromptBundle,
                (
                    task_type,
                    version.contract_version,
                    version.based_default_revision,
                ),
            )
            if old_bundle is None:
                raise LocalStorageError("个人指导版本指向未登记的默认修订")
            if dict(version.guidance_json or {}) != dict(
                old_bundle.guidance_defaults_json or {}
            ):
                # The personal text no longer matches its declared default;
                # treat it as a teacher edit and never overwrite it.
                continue
            new_bundle = session.get(
                LocalPromptBundle, (task_type, required, latest)
            )
            if new_bundle is None:
                raise LocalStorageError("提示词包默认修订缺失")
            revision = head.current_revision + 1
            session.add(
                LocalPersonalPromptVersion(
                    profile_id=profile_id,
                    task_type=task_type,
                    revision=revision,
                    contract_version=required,
                    based_default_revision=latest,
                    guidance_json=dict(new_bundle.guidance_defaults_json),
                    orphaned_guidance_json=None,
                    action="initial",
                    rejected_default_revision=None,
                    created_at=timestamp,
                )
            )
            head.current_revision = revision
            head.updated_at = timestamp
            advanced += 1
    return advanced


def revert_default_only_to_builtin(
    session: Session,
    *,
    task_types: tuple[str, ...] | None = None,
    profile_ids: list[str] | None = None,
    now=None,
) -> int:
    """Return untouched default-only heads to the build's built-in default.

    This is the real fallback when no verified package cache is available.
    It appends a new ``initial`` personal version and moves the head; explicit
    edits/accepts/rejects/adaptations and every historical version remain
    untouched, and in-flight executions keep their pinned revisions.
    """
    allowed = set(task_types or REGISTERED_TASK_TYPES)
    manifest = _normalize_manifest(PROMPT_BUNDLE_MANIFEST)
    targets = _targets(manifest)
    timestamp = now or utc_now()
    reverted = 0
    begin_immediate(session)
    try:
        if profile_ids is None:
            profile_ids = list(
                session.scalars(select(LocalProfile.id)).all()
            )
        for profile_id in profile_ids:
            for task_type, target in targets.items():
                if task_type not in allowed:
                    continue
                head = session.get(
                    LocalPersonalPromptHead, (profile_id, task_type)
                )
                if head is None:
                    continue
                version = session.get(
                    LocalPersonalPromptVersion,
                    (profile_id, task_type, head.current_revision),
                )
                if version is None:
                    raise LocalStorageError("个人指导头缺少当前版本")
                required = target["required_contract_version"]
                latest = target["latest_default_revision"]
                if (
                    head.required_contract_version != required
                    or version.contract_version != required
                ):
                    continue
                new_bundle = session.get(
                    LocalPromptBundle, (task_type, required, latest)
                )
                if new_bundle is None:
                    raise LocalStorageError("内置提示词包默认修订缺失")
                pure_default = (
                    version.action == "initial"
                    and version.rejected_default_revision is None
                )
                if pure_default:
                    old_bundle = session.get(
                        LocalPromptBundle,
                        (
                            task_type,
                            version.contract_version,
                            version.based_default_revision,
                        ),
                    )
                    if old_bundle is not None and dict(
                        version.guidance_json or {}
                    ) == dict(old_bundle.guidance_defaults_json or {}):
                        if (
                            version.based_default_revision == latest
                            and head.latest_default_revision == latest
                            and dict(version.guidance_json or {})
                            == dict(new_bundle.guidance_defaults_json or {})
                        ):
                            continue
                        revision = head.current_revision + 1
                        session.add(
                            LocalPersonalPromptVersion(
                                profile_id=profile_id,
                                task_type=task_type,
                                revision=revision,
                                contract_version=required,
                                based_default_revision=latest,
                                guidance_json=dict(
                                    new_bundle.guidance_defaults_json
                                ),
                                orphaned_guidance_json=(
                                    dict(version.orphaned_guidance_json)
                                    if version.orphaned_guidance_json
                                    else None
                                ),
                                action="initial",
                                rejected_default_revision=None,
                                created_at=timestamp,
                            )
                        )
                        head.current_revision = revision
                        head.latest_default_revision = latest
                        head.updated_at = timestamp
                        reverted += 1
                        continue
                # Explicit personal text, a rejected default, or an
                # initial-looking version whose text diverged: move only the
                # latest-default pointer to the available built-in revision.
                if head.latest_default_revision != latest:
                    head.latest_default_revision = latest
                    head.updated_at = timestamp
                    reverted += 1
        session.commit()
    except BaseException:
        rollback(session)
        raise
    return reverted


def _migrate_same_shape_personal_prompt(
    session: Session,
    head: LocalPersonalPromptHead,
    *,
    required: int,
    latest: int,
    now,
) -> bool:
    """Carry one personal prompt version onto an independent new contract.

    Only used for the 2026-12-09 daily split/adapt contract 1 -> 2 move, whose
    input/output schema and guidance field set are identical.  A pure initialized
    default takes the new contract's default text; explicit personal text is
    preserved byte-for-byte.  Historical versions and in-flight execution pins
    are never changed.
    """
    if head.task_type not in ("daily_lesson_split", "daily_process_adapt"):
        return False
    version = session.get(
        LocalPersonalPromptVersion,
        (head.profile_id, head.task_type, head.current_revision),
    )
    if version is None:
        raise LocalStorageError("个人指导头缺少当前版本")
    if version.contract_version != head.required_contract_version:
        return False
    new_bundle = session.get(
        LocalPromptBundle, (head.task_type, required, latest)
    )
    if new_bundle is None:
        raise LocalStorageError("新合同默认指导缺失")
    old_bundle = session.get(
        LocalPromptBundle,
        (
            head.task_type,
            version.contract_version,
            version.based_default_revision,
        ),
    )
    pure_default = (
        version.action == "initial"
        and version.rejected_default_revision is None
        and old_bundle is not None
        and dict(version.guidance_json or {})
        == dict(old_bundle.guidance_defaults_json or {})
    )
    guidance = (
        dict(new_bundle.guidance_defaults_json)
        if pure_default
        else dict(version.guidance_json or {})
    )
    revision = head.current_revision + 1
    session.add(
        LocalPersonalPromptVersion(
            profile_id=head.profile_id,
            task_type=head.task_type,
            revision=revision,
            contract_version=required,
            based_default_revision=latest,
            guidance_json=guidance,
            orphaned_guidance_json=(
                dict(version.orphaned_guidance_json)
                if version.orphaned_guidance_json
                else None
            ),
            action="initial" if pure_default else version.action,
            rejected_default_revision=None,
            created_at=now,
        )
    )
    head.current_revision = revision
    return True


def sync_prompt_bundles(
    session: Session,
    bundles=None,
    *,
    auto_advance_defaults: bool = False,
) -> dict[str, int]:
    """Register package bundles and advance personal heads atomically.

    * a manifest key ``(task_type, contract_version, default_revision)`` that
      already exists with a different content hash is refused and nothing is
      written (``PROMPT_BUNDLE_CONFLICT``); the manual path and existing
      personal text are never touched;
    * each head's required/latest pointers are advanced to the manifest target;
      a head already pointing at a *newer* required contract is refused, while
      a later default for the same contract is kept because it may belong to a
      verified remote package;
    * only head pointers change for existing heads; a missing extended task
      version/head pair (observation/weekly/listening/configuration/reflection)
      is created once for existing profiles on the default package sync, and a
      restart never bumps a personal revision;
    * with ``auto_advance_defaults`` (only used when enabling a verified remote
      package), a personal version that is still an untouched application
      default is advanced to the new default by appending a version.  Explicit
      personal text and in-flight execution pins are never changed.

    Returns counts of registered bundles, updated heads, observation personal
    seeds created and untouched defaults advanced.
    """
    default_manifest = bundles is None
    items = _normalize_manifest(bundles if bundles is not None else PROMPT_BUNDLE_MANIFEST)
    if not items:
        return {
            "registered": 0,
            "heads_updated": 0,
            "observation_seeded": 0,
            "defaults_advanced": 0,
        }
    targets = _targets(items)
    now = utc_now()
    registered = 0
    heads_updated = 0
    observation_seeded = 0
    defaults_advanced = 0

    begin_immediate(session)
    from app.local import business_continuity

    business_continuity.suppress_capture(session)
    try:
        existing = {
            (row.task_type, row.contract_version, row.default_revision): row
            for row in session.scalars(
                select(LocalPromptBundle).where(
                    LocalPromptBundle.task_type.in_(REGISTERED_TASK_TYPES)
                )
            )
        }
        # Within one contract version, existing and new default revisions must
        # share the input/output schema and guidance field set; only text may
        # differ. A structural change is refused and must ship as a new
        # contract version, so required-field adaptation is never bypassed.
        contract_shapes: dict[tuple[str, int], tuple] = {}
        for (tt, contract, _default), row in existing.items():
            shape = _contract_shape(
                row.input_schema_json,
                row.output_schema_json,
                row.guidance_defaults_json,
            )
            prev = contract_shapes.get((tt, contract))
            if prev is not None and prev != shape:
                raise LocalValidationError(
                    "同一契约的默认修订结构不一致，必须使用新的契约版本"
                )
            contract_shapes[(tt, contract)] = shape
        for (tt, contract, _default), item in items.items():
            shape = _contract_shape(
                item["input_schema_json"],
                item["output_schema_json"],
                item["guidance_defaults_json"],
            )
            prev = contract_shapes.get((tt, contract))
            if prev is not None and prev != shape:
                raise LocalValidationError(
                    "同一契约的默认修订结构不一致，必须使用新的契约版本"
                )
            contract_shapes[(tt, contract)] = shape
        for key, row in existing.items():
            computed = bundle_hash(
                row.input_schema_json,
                row.output_schema_json,
                row.guidance_defaults_json,
            )
            if computed != row.bundle_hash:
                raise LocalPromptBundleConflict(
                    details={
                        "task_type": key[0],
                        "contract_version": key[1],
                        "default_revision": key[2],
                    }
                )
        for key, item in items.items():
            row = existing.get(key)
            if row is not None:
                if row.bundle_hash != item["bundle_hash"]:
                    if row.bundle_hash in HISTORICAL_BUNDLE_HASHES.get(
                        key, frozenset()
                    ):
                        # The stored digest was just re-computed from the actual
                        # schemas/guidance above.  Only that exact historical
                        # content is accepted; a copied digest with different
                        # content already failed the integrity check.
                        continue
                    raise LocalPromptBundleConflict(
                        details={
                            "task_type": key[0],
                            "contract_version": key[1],
                            "default_revision": key[2],
                        }
                    )
                continue
            session.add(
                LocalPromptBundle(
                    task_type=key[0],
                    contract_version=key[1],
                    default_revision=key[2],
                    input_schema_json=item["input_schema_json"],
                    output_schema_json=item["output_schema_json"],
                    guidance_defaults_json=item["guidance_defaults_json"],
                    bundle_hash=item["bundle_hash"],
                    created_at=now,
                )
            )
            registered += 1
        # Flush new bundle rows before the (non-deferrable) head FK is checked.
        session.flush()
        if default_manifest:
            observation_seeded = _ensure_missing_observation_prompt_seeds(
                session, items, targets, now
            )
            session.flush()

        heads = session.scalars(
            select(LocalPersonalPromptHead).where(
                LocalPersonalPromptHead.task_type.in_(REGISTERED_TASK_TYPES)
            )
        ).all()
        for head in heads:
            target = targets.get(head.task_type)
            if target is None:
                continue
            required = target["required_contract_version"]
            latest = target["latest_default_revision"]
            decision = _head_target_decision(
                head.task_type,
                head.required_contract_version,
                head.latest_default_revision,
                required,
                latest,
            )
            if decision == "keep":
                # A verified remote package may have registered a later default
                # revision than this build's built-in manifest.  A normal
                # startup must not treat that as a downgrade or rewind it; the
                # final reference check below still proves the pointed bundle
                # exists, and the package service re-verifies its cache.
                continue
            if decision == "update":
                if (
                    head.required_contract_version < required
                    and contract_shapes.get(
                        (head.task_type, head.required_contract_version)
                    )
                    == contract_shapes.get((head.task_type, required))
                ):
                    # Same schema/field shape: carry the personal text to the
                    # independent new contract so an upgrade never blocks AI
                    # and an untouched default immediately uses the new text.
                    _migrate_same_shape_personal_prompt(
                        session,
                        head,
                        required=required,
                        latest=latest,
                        now=now,
                    )
                head.required_contract_version = required
                head.latest_default_revision = latest
                head.updated_at = now
                heads_updated += 1
        # A head must never reference a bundle that is not registered.
        for head in heads:
            if not session.get(
                LocalPromptBundle,
                (head.task_type, head.required_contract_version, head.latest_default_revision),
            ):
                raise LocalStorageError("提示词头指向未登记的默认修订")
        if auto_advance_defaults:
            defaults_advanced = _auto_advance_default_only(
                session, targets, now=now
            )
        session.commit()
    except BaseException:
        rollback(session)
        raise
    return {
        "registered": registered,
        "heads_updated": heads_updated,
        "observation_seeded": observation_seeded,
        "defaults_advanced": defaults_advanced,
    }


__all__ = [
    "TASK_TYPES",
    "OBSERVATION_TASK_TYPES",
    "WEEKLY_TASK_TYPES",
    "LISTENING_TASK_TYPES",
    "CONFIG_TASK_TYPES",
    "CURRICULUM_TASK_TYPES",
    "DIRECTIONAL_TASK_TYPES",
    "BACKFILL_TASK_TYPES",
    "INITIAL_REQUIRED_TASK_TYPES",
    "REGISTERED_TASK_TYPES",
    "PACKAGE_CONTRACT_VERSION",
    "PACKAGE_DEFAULT_REVISION",
    "PACKAGE_LATEST_DEFAULT_REVISION",
    "DAILY_REVIEW_CONTRACT_VERSION",
    "DAILY_REVIEW_DEFAULT_REVISION",
    "ADAPT_REVIEW_CONTRACT_VERSION",
    "PACKAGE_OTHER_DEFAULT_REVISION",
    "PACKAGE_OBSERVATION_DEFAULT_REVISION",
    "PACKAGE_REFLECTION_DEFAULT_REVISION",
    "HISTORICAL_BUNDLE_HASHES",
    "GUIDANCE_FIELDS",
    "GUIDANCE_MAX_CHARS",
    "MAX_SERIALIZED_CHARS",
    "MAX_STRING_CHARS",
    "MAX_ARRAY_ITEMS",
    "PROMPT_BUNDLE_MANIFEST",
    "CandidateInvalid",
    "bundle_hash",
    "canonical_json",
    "effective_prompt_seed",
    "initial_prompt_seed",
    "revert_default_only_to_builtin",
    "sync_prompt_bundles",
    "validate_candidate",
    "validate_input",
    "validate_guidance_map",
]
