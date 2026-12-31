# LC　历史增量链跨版本恢复运行单

2026-12-29 · LC 已合入 `dev`，验收范围见交接记录 · [方案](desktop-legacy-incremental-restore.md) · [验收 LC01–LC14](desktop-legacy-incremental-restore-acceptance.md) · [验收与提交记录](../bootstrap/desktop-legacy-incremental-restore-review.md)

## G0　固定来源和边界

1. 首报记录时区、工作树列表、各树状态、实际 dev／main／nightly／docs 与候选的完整提交和树。逐项复核[原始四端和锁](../bootstrap/desktop-webdav-wd1-g0-baseline.md)。S 为复现及差异基线。实施树须包含 P1。列出 S 至现树的入口、校验、迁移头和测试变化。不在 docs、归档或他人在途目录实现。
2. 原 OpenCode 为唯一实现与测试写入者，Codex 独立审核。下表是 S 的 Git 原始对象对照，非整表写权限。优先限定前两项和必要测试。校验器、恢复和宿主先只读，确有调用缺口才列入当批文件。新测试沿用 G0 提案 `backend/tests/local/test_backup_cross_revision.py` 和 `desktop/tests/test_webdav_legacy_restore.py`。逐项列已有 blob 或新增、责任、预期变更和撤出办法。
3. 使用隔离 Windows x64、标准 GIL CPython 3.14.10 和桌面锁，冻结依赖版本。每套建新短绝对根，核路径解析、无联接、无重叠、独立凭据／数据／临时目录，输入只读。启动器先设置 `APP_DISABLE_DOTENV=1`、`-I -B -X utf8`、禁外连／外部解析／未授权子进程／越界写并自测。仅放行当次回环 HTTPS 测试服务。用内存密钥和固定 AI 结果。无真实服务、用户数据、构建或安装。

| S 对照路径 | Git blob |
| --- | --- |
| `backend/app/local/backup_incremental.py` | `f7827ea350464ae53828bf701e5ed6cb323b2ff4` |
| `backend/app/local/backup_snapshot.py` | `b1dc9850f4e585f3a24f6d7b179e5cfbf9c97ea6` |
| `backend/app/local/backup_validate.py` | `3d5f9a544b42242b15b48e6e3672e11d0009835c` |
| `backend/app/local/restore_service.py` | `c4c93f9a2f9e91a7d12f9a5d2ee0fc6fe9d19881` |
| `desktop/maintenance_host.py` | `9d8d29fb9a4875cf5e6ff58cab339161c9c11d9d` |
| `backend/tests/local/test_backup_incremental.py` | `403115ca126ae28d8d7600285b8b1eaa83760518` |
| `backend/tests/local/test_backup_snapshot.py` | `132b4e9c732c6228b5dfca8a30574ae83ff6e66c` |
| `desktop/tests/test_maintenance_host.py` | `63a295b348b7657c63392380ab6fc4c3ae548b96` |
| `desktop/tests/test_webdav_backup.py` | `98f1d699d58b49a9e9411e01f6abd572fe94f4a8` |

## G1　先证明同一输入可区分成败

- 建立 source、inputs、expected、runs、evidence 五个隔离区域。导出 O、V、M、S 各自固定树。优先核对[原始证据](../bootstrap/desktop-webdav-wd1-g1-evidence.md)的索引及选中对象摘要后只复制必要合成包。原驱动只供审查，不直接在原目录复跑。
- 无原件时从 O 的合成夹具建含三类资源、历史和一条待办的完整 B0。在新根从 B0 恢复，新增第二条待办，生成目标完整 B1。使用同一旧树的 `create_incremental` 从 B0、B1 生成 D1。确认 `database_delta.kind=sqlite-pages` 且变化页非空，按原始父名保存。O 自读 B0+D1，再将 B1 与重建包分别冷开比较。新样本登记实际 ID、大小和摘要。
- 在新根让 V、M、S 各自读取同一 B0+D1。记录 `_materialize_database` 的输入摘要和预期父摘要、输出和预期目标摘要，禁止替换算法。S 另经维护宿主本机与回环分别选 D1，记录失败阶段、原活动组和远端对象。V 生成同头对照，O 重建完整包再交 S 验证。LC01 对不齐先查夹具，不能接着判修复。
- 固定 B2 及 D2，独立改变资源和数据页。另制加密、整库段、合法更早版本及逐一损坏副本。列出历史版本、口令与入口覆盖表。验明真实写端确能生成，专门构造的非法包只作反例。

### LC01–03 第一批边界

首个实现批只增加 `backend/tests/local/test_backup_cross_revision.py` 和 `desktop/tests/test_webdav_legacy_restore.py` 两份回归。前者用真实历史写端输出做原字节、直接完整点和同头对照，后者复用本机维护宿主及回环 TLS 夹具测试预览、取消和确认冷开。现有测试、夹具和产品文件此批只读。不得将旧数据库、包、脚本、口令、绝对路径或依赖本机证据目录的测试提交仓库。历史样本由冻结旧树在新根动态生成。按各自版本的受控环境分进程启动，测前核来源和样本摘要。同一进程不得混装新旧模块，测试不能绕过子进程守卫。若需要额外公共夹具先明确具体新增路径及原因。

原始合成输入只在[首轮证据根](../bootstrap/desktop-webdav-wd1-g1-evidence.md#运行证据)按下表复核。新生成样例各自取数，不要求随机容器与本表同值。

| 角色 | 原证据相对名 | 完整容器 SHA-256 |
| --- | --- | --- |
| B0 | `runo1/full.kgmbackup` | `9876743a089d802268b95305d2a64f9e71657a3458ef0f650947cde30a0cae12` |
| D1 | `rundelta/old-diff.kgmbackup` | `7803f7c074cdc016e51a1e103e77d48a3e9aebe20fdc604c1da7c042b9953f6c` |
| B1 | `rundelta/next.kgmbackup` | `0a45583aefbbf65156c83b34c619b39a8f45a8d2abe8b61f47b1062306d40088` |

校验层内数据库 SHA-256 另用 [L02 四个摘要](../bootstrap/desktop-webdav-wd1-g1-evidence.md#l02-直接证据)。首批出口为 O 自读、B1 直读和 V 同头对照成功，原 S 的跨头正向断言在预定节点真实失败。按正常“应能读回”编写回归，不把失败改写为期待异常或永久跳过。首批只交证据与测试差异，不单独合入会失败的套件。下一批才评审两个生产文件。

## G2　授权后逐批实施

| 批 | 范围 | 出批时交付 |
| --- | --- | --- |
| 01 | 先落可重复的 LC01–03 跨版本回归，旧树只作外部夹具来源 | O 成功、S 失败及普通完整点成功的三组独立证据，测试在修复前确实报错 |
| 02 | 抽取受限源验证，与普通 `verify` 共用严格前半段，明确结果所有权、清理和取消 | 同一旧完整包分别得到原头与目标头。普通完整包错误集合不变，源结果不能用于安装 |
| 03 | 修正重建输入、重封复验和各层交接。检查写端共用调用。仅按已确认差集调整宿主 | LC02–07 逐层日志，普通链终点前无输入升库。另核 [O → V 私有基线](../bootstrap/desktop-legacy-incremental-restore-review.md#交给-up-的约束)及反例。直接完整点和重建终点业务对照一致 |
| 04 | 补 LC08–14、关闭和故障清理，核教师可见错误、计划与保护 | 首败、退修和新根复验对应。无错误接受、越界清理或计划行为变化 |

每批交文件前后 blob、差异、夹具身份、原始结果和退路。失败保留输入与首次输出，下一次新建根。必须改协议、迁移或引入新依赖时停止该扩展，交具体缺口。

## G3　执行顺序和记录

1. 在已装守卫的测试进程，从候选根按下表逐组调用 `pytest.main`。参数 `-q --tb=short -p no:cacheprovider`，每次指定独立 `--basetemp`。先收集并记录节点、执行数、跳过／未收集及理由。后端相对 `backend/tests/local/`，宿主相对 `desktop/tests/`，文件均补 `.py`。新增套件显式列入。
2. 先跑核心、本机宿主，再启动仅本次可达的回环服务，分别重放同一输入。按 LC01–14 逐格对照，最后重启候选并用原读端再次校验输入。不能用测试总数代替逐格记录。

| 顺序 | 现有套件与专项 | 对应验收 |
| --- | --- | --- |
| 1 | 后端 test_backup_incremental、test_backup_snapshot、test_backup_schema_ddl 和 test_backup_cross_revision | LC01–07、09–11 |
| 2 | 后端 test_restore_core、test_restore_crash_recovery、test_restore_portable_ai、test_weekly_backup_history | LC03、05、10、12–13 |
| 3 | 宿主 test_maintenance_host、test_webdav_backup、test_backup_chain、test_maintenance_lifecycle、test_webdav_legacy_restore | LC02–08、11–13 |
| 4 | 宿主 test_backup_schedule_hours、test_backup_schedule_policy，另跑手动及定时真实生成的独立包读回 | LC14 |

## G4　交接或退修

交逐格 E1–E4、每层身份表、入口覆盖表、首败及未验、实际文件和新增路径、预期父、候选树、逐文件 blob 与工作树差异。Codex 另起新根抽取同一原链，独立走两入口及错父、取消和实际恢复，核所有必测证据。失败时撤出候选，原件及合法恢复结果保留。通过才把经核验的源验证接口和候选身份交 [UP 运行单](desktop-pre-upgrade-protection-runbook.md)。不自动提交源码、推送、开启 UP 或 WD1。
