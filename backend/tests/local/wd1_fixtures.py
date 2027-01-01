"""WD1 G2 batch 01 shared fixtures and T/K/V case index.

Only synthetic constants and read-only metadata live here.  ``baseline_tests``
contains only actual test function names implemented in batch 01; every other
row is explicitly marked 待核 instead of pointing at a fictional probe.
"""

from __future__ import annotations

from dataclasses import dataclass

FIXED_R1_REQUEST_ID = "11111111-1111-4111-8111-111111111111"
FIXED_R1_RECEIPT = "WD1_R1_FIXED_RECEIPT_TOKEN_000001"
FIXED_R1_CONTENT = "WD1 R1 合成反馈：冻结失败不得留下可见记录"
FIXED_R1_APP_VERSION = "WD1-G2-01-fixed"
FIXED_R1_SERVER_SUBMISSION_ID = "22222222-2222-4222-8222-222222222222"
FIXED_R1_RECEIVED_AT = "2026-12-31T09:00:00+00:00"

R1_FREEZE_ROLLBACK_TEST = (
    "test_r1_feedback_submit_freeze_failure_is_real_transaction_rollback"
)
R1_LATE_UNKNOWN_TEST = (
    "test_r1_late_unknown_cannot_downgrade_confirmed_feedback"
)
R1_LEGACY_BODY_TEST = (
    "test_r1_legacy_null_frozen_body_is_not_replayed_or_replaced"
)
R2_IMMEDIATE_TEST = (
    "test_r2_immediate_worker_success_records_plan_revision_17"
)
R2_MARKED_FIRST_TEST = (
    "test_r2_marked_first_control_records_once_revision_17"
)
R3_MOVE_PROOF_TEST = (
    "test_r3_ordinary_move_length_only_is_not_content_proof"
)
R3_DUPLICATE_PROOF_TEST = (
    "test_r3_duplicate_same_bytes_has_sha256_proof"
)
R3_COLLISION_TEST = (
    "test_r3_same_length_different_package_is_collision_not_replaced"
)
R3_NO_LENGTH_TEST = (
    "test_r3_missing_length_is_unverified_not_content_proof"
)
WD0_ORDER_TEST = "test_wd0_order_fixture_gated_list_and_catch_up_publish"
CASE_INDEX_TEST = "test_wd1_case_index_covers_all_t_k_v_cases"

ACTUAL_BATCH01_TESTS = frozenset(
    {
        R1_FREEZE_ROLLBACK_TEST,
        R1_LATE_UNKNOWN_TEST,
        R1_LEGACY_BODY_TEST,
        R2_IMMEDIATE_TEST,
        R2_MARKED_FIRST_TEST,
        R3_MOVE_PROOF_TEST,
        R3_DUPLICATE_PROOF_TEST,
        R3_COLLISION_TEST,
        R3_NO_LENGTH_TEST,
        WD0_ORDER_TEST,
        CASE_INDEX_TEST,
    }
)


@dataclass(frozen=True)
class CaseIndexEntry:
    case_id: str
    area: str
    acceptance: str
    planned_batch: str
    focus: str
    baseline_tests: tuple[str, ...] = ()

    @property
    def baseline_status(self) -> str:
        return "已建基线" if self.baseline_tests else "待核"


def _entry(case_id, area, acceptance, batch, focus, tests=()):
    assert all(test in ACTUAL_BATCH01_TESTS for test in tests)
    return CaseIndexEntry(
        case_id, area, acceptance, batch, focus, tuple(tests)
    )


WD1_CASE_INDEX = {
    entry.case_id: entry
    for entry in (
        _entry(
            "T01",
            "transaction",
            "1.1/1.3",
            "03/04",
            "同值重放与同正文新确认版本",
            (R1_LEGACY_BODY_TEST,),
        ),
        _entry("T02", "transaction", "1.1/1.2", "03", "同事务多模块/多 flush/批量/删除只计一次", ()),
        _entry(
            "T03",
            "transaction",
            "1.3/1.5",
            "03",
            "保存点撤销、整笔回滚、丢答重查",
            (R1_FREEZE_ROLLBACK_TEST,),
        ),
        _entry("T04", "resource", "1.2/1.5", "03/04", "三类受管资源落地、引用、历史与缺失", ()),
        _entry(
            "T05",
            "background",
            "1.1-1.3",
            "03",
            "任务/反馈/待办后台写入与未知不重派",
            (R1_LATE_UNKNOWN_TEST,),
        ),
        _entry("T06", "repair", "1.2/1.6", "03", "迁移、提示补种、日历修复、清空重建", ()),
        _entry("T07", "read-only", "1.3/1.5", "03/06", "未保存输入、只读、预览及离开保存", ()),
        _entry("K01", "coverage", "1.4", "04/05", "冻结 7 后保存 8，先确认 7 仍显示 8 未传", ()),
        _entry("K02", "coverage", "1.4", "05", "确认 8 后倒序/重复回包不倒退不重复", ()),
        _entry("K03", "coverage", "1.4", "05", "本地/列表/下载/取消不推进 WebDAV K", ()),
        _entry(
            "K04",
            "plan",
            "1.4",
            "05",
            "手动/计划分离、立即完成及失效迟到",
            (R2_IMMEDIATE_TEST, R2_MARKED_FIRST_TEST),
        ),
        _entry(
            "K05",
            "proof",
            "1.4",
            "05",
            "MOVE 失联/缺长度/仅长度/同长异包/重名",
            (
                R3_MOVE_PROOF_TEST,
                R3_DUPLICATE_PROOF_TEST,
                R3_COLLISION_TEST,
                R3_NO_LENGTH_TEST,
            ),
        ),
        _entry("K06", "ledger", "1.5", "05", "意图/冻结失败、崩溃与账本写中断", ()),
        _entry("K07", "scope", "1.6", "05", "改配置/凭据/目标/档案/退休后旧回调", ()),
        _entry("K08", "adoption", "1.6", "04/05", "可信采用不改上传时间，首次编辑未传", ()),
        _entry("K09", "generation", "1.6", "04/05", "恢复旧点、异档、同号异包、K>N", ()),
        _entry("V01", "version", "V01", "02", "空根/旧活动档/重建的 F、初始 N 与空 K", ()),
        _entry("V02", "version", "V02", "02/04", "旧包/旧链/可选携带包先验源后升终点", ()),
        _entry("V03", "version", "V03", "02", "新头旧端拒读、原档不变、旧包可独立恢复", ()),
        _entry("V04", "version", "V04", "02/04/05", "提交前后/复核/换档中断及两端独有内容", ()),
    )
}

EXPECTED_CASE_IDS = frozenset(
    [f"T{i:02d}" for i in range(1, 8)]
    + [f"K{i:02d}" for i in range(1, 10)]
    + [f"V{i:02d}" for i in range(1, 5)]
)

# Fixed WD0 sequence fixture times (UTC).  Snapshot names sort by UTC stamp,
# newest first, matching the immutable WebDAV naming contract.
WD0_T0 = "2026-12-25T08:00:00+00:00"
WD0_T1 = "2026-12-26T08:00:00+00:00"
WD0_T2 = "2026-12-28T00:00:00+00:00"
WD0_SCHEDULE_NOW = "2026-12-28T00:00:00+00:00"
WD0_LAST_SUCCESS = "2026-12-25T08:00:00+00:00"
WD0_FIXED_IDS = (
    "000000000000000000000000000000a1",
    "000000000000000000000000000000b2",
    "000000000000000000000000000000c3",
)
