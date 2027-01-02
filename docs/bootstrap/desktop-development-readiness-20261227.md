# Windows C/S 开发前文档核对与责任表

2026-12-27 · [唯一当前任务及提示词](../tasks/current.md) · [ADR 0008](../adr/0008-windows-local-first-and-webdav.md) · [WebDAV 总方案](../specs/desktop-webdav-continuity.md) · [班务合同](../modules/desktop-classroom.md)

**结论**　已补齐本轮可在开发前编制的方案、验收、样例、运行单和交接指令。建议下一代码轮先让两份测试稳定重现 LC01–03，再修旧链。旧链兼容、升级回退、跨机接续和班务都没有因本次文档工作变成已通过。保留 G1 未通过结论。

## 基线与依据

| 项目 | 核对结果 |
| --- | --- |
| 审核起点 | docs `379ed19d1fafde942dfc0d5bd2c3c51368da4a0a`，dev S `706dd3a572d4b1acd4b60b6b9ed560d63d225af6`，树 `f73259729d8494e2cec4bac48ec824cffe62b676`。当时 main 和 nightly 均为 `b512c48c29862e89d3bae6ebd0745323f153b0d4`。必须从含 P1 的实际获准副本起步 |
| 已验证范围 | [WD0 六组及旧端](desktop-webdav-wd0-review.md)、[写入清单](desktop-webdav-wd0-write-inventory.md)、[首次 G0 版本和拟改文件](desktop-webdav-wd1-g0-baseline.md)、[首次 G1 实测](desktop-webdav-wd1-g1-evidence.md)、[字段](desktop-webdav-wd1-g1-fields.md)和[建议](desktop-webdav-wd1-g0-g1-review.md)。限所列源码及隔离单机合成样本 |
| 源码定位 | 结构索引为 12 月 19 日，不能替代 P1 后源码。按固定开发树复读启动、列表、上传、增量及恢复入口，核对 92 个目标文件的 Git 内容与隔离副本（统一换行）。图中未解析的动态调用以 S 源码为准 |
| 班务来源 | 本机来源目录的最后已提交对照仍为 `069e37412215f3b0a017179250fe9d6313c83052`，工作区有在途修改。未取其内容作为新交付。M1 仍待固定第十轮候选及完整复审 |
| 限制 | 未执行应用、新测试、迁移、构建、原生窗口、实机网络、安装、出纸或教师验收。未更改业务代码或受保护数据。本轮只校对历史证据、合成期望、文档和 Git 范围 |

## 场景与交付索引

输入及步骤点击运行单。表中证据目录为**未来独立根下的相对位置**，未产生的证据不得预填通过。WD 编号见[总验收](../specs/desktop-webdav-continuity-acceptance.md)，班务编号见[独立验收](../specs/desktop-classroom-acceptance.md)。相同短编号必须附带阶段。

| 教师场景与阶段 | 版本及输入 → 执行步骤 | 文件责任组 | 验收与证据位置 |
| --- | --- | --- | --- |
| 换机后旧稿抢发 WD0 | S 两根 P0、P1 → [旧路径与证据](desktop-webdav-wd0-review.md) | H、W 只读 | WD0-01 及六组，原证据根保留 |
| 读旧增量 LC | O、V 原始包及更早真实写端 → [运行单](../specs/desktop-legacy-incremental-restore-runbook.md) | 首批测试，后 B | [LC01–14](../specs/desktop-legacy-incremental-restore-acceptance.md)，`LC/层号/入口` |
| 升级或回退 UP | LC 后旧头 0029 → 0030，再对每个新头重验 → [运行单](../specs/desktop-pre-upgrade-protection-runbook.md) | B、R | [UP01–16](../specs/desktop-pre-upgrade-protection-acceptance.md)，`UP/故障点/重启次数` |
| 本机未传 WD1 | 同一整合树 → [运行单](../specs/desktop-webdav-wd1-runbook.md)及[测试表](../specs/desktop-webdav-wd1-test-matrix.md) | R、B、H、W、U | 1.1–1.6，`WD1/入口键/事务号` |
| 打开、重连和补跑 WD2 | 到期、迟答、截断 → [启动检查](../specs/desktop-webdav-wd2-wd3-runbook.md) | H、W | 2.1–2.6，`WD2/组名/请求号` |
| 双方修改 WD3 | 同基点、并列或第三点 → [版本判定](../specs/desktop-webdav-wd2-wd3-runbook.md) | H、W、B | 3.1–3.8，`WD3/关系组/操作号` |
| 最近成功 WD4 | 状态组合与时钟序列 → [首页和详情](../specs/desktop-webdav-wd4-wd5-runbook.md) | H、U | 4.1–4.4，`WD4/状态/界面` |
| 接续与取消 WD5 | 可信后继及有歧义的旧点 → [预览到重开](../specs/desktop-webdav-wd4-wd5-runbook.md) | B、H、U | 5.1–5.5，`WD5/选点/切换阶段` |
| 整合回归 WD6 | 同树全套 → [兼容和故障](../specs/desktop-webdav-wd6-wd8-runbook.md) | 候选只读 | [R2、R1 与新候选 G4](desktop-webdav-wd6-retest.md) · [逐项记录](desktop-webdav-wd6-retest-matrix.md)。单机合成复验通过，6.6 班务排除 |
| 实际换机 WD7 | 两台 Windows 受控目标 → [互换角色](../specs/desktop-webdav-wd6-wd8-runbook.md) | 同版实机 | 7.1–7.3，`WD7/场景/设备代号` |
| 交付判定 WD8 | 新制品、原版升级 → [发行前核对](../specs/desktop-webdav-wd6-wd8-runbook.md) | 独立制品证据 | 8.1–8.2，`WD8/候选/环境` |
| 班务 M0、M1 | [设计来源](../specs/desktop-classroom-implementation.md) → [第十轮复验](../specs/desktop-classroom-runbook.md) | 来源只读 | R10-01–17、A0，`M1/来源/编号` |
| 旧档引入班务 M2 | Q0、Q2、Q6 → [模型与迁移](../specs/desktop-classroom-runbook.md) | M、R、B | C01、02、10、11、13，`M2/版本/升级点` |
| 名册与人数 M3 | Q1–3 → [日期、名单与确认](../specs/desktop-classroom-runbook.md) | M、U | C02–04、R10-05、A0.1–3 考勤，`M3/日期/名单版` |
| 病缺与费用 M4 | Q1、Q3–4 → [更正与确认](../specs/desktop-classroom-runbook.md) | M、U | R10-01–14、A0、C04–06、08–09，`M4/月份/业务版` |
| 纸面和表格 M5 | 固定业务版 → [逐表签收](../specs/desktop-classroom-test-matrix.md) | M、U、H | 01–11、C07–08、13，`M5/表号/页版` |
| 班务换机 M6 | Q5、Q6 → [联合验收](../specs/desktop-classroom-test-matrix.md) | M、R、B、H、W、U 复验 | 适用 R10、A0、C01–14，`M6/候选/设备代号` |

## 责任与顺序

原 OpenCode 为获准的实现、测试、迁移及源码整合写入者。Codex 独立核查、维护规格与结果。下列缩写只定位文件，不代表整个目录获准写入。每批先列既有路径和 blob，拟新增逐个列相对名、依赖及退出办法。共享文件只能串行交接。若源码基线变化，更新受影响项后再动笔。

| 组 | S 的主要位置 | 交接约束 |
| --- | --- | --- |
| B 备份和恢复 | backend/app/local 的 backup_incremental、backup_snapshot、backup_validate、restore_service、restore_group、restore_recovery | LC 先源验证，再 UP 旧头打包。WD1、WD5、M2 分批接，普通包仍核全部内容 |
| R 本机档案 | 同目录 runtime、migrate、models、tx、reset_service、profile_service 与 backend/migrations_local | LC、UP 不新增迁移。WD1 批 02 及班务分别从实际唯一头追加，每次新头重验保护与回退 |
| H 宿主 | desktop 的 d1_main、maintenance_host、d1_host_api | 先 WD1 记账、WD2 调度、WD3 判定，再 WD4–5 桥及恢复。班务打印与关闭后接 |
| W 传输 | desktop 的 backup_chain、webdav_backup 和拟新增设备账本、关系判定 | 先分离计划与上传，再检查和证明。目标与凭据代次变化使在途结果失效 |
| U 页面 | frontend/src/d1 的 App.vue、client.ts、bridge.ts、backupMaintenance.ts、views 下的 WorkbenchView、WorkbenchHomePanel、BackupRestorePanel | WD4–5 的工作台和换档保护先验，M3 再串行增加班务入口。旧教学编辑器回归 |
| M 班务 | 拟新增 backend/app/local/classroom 业务文件及 frontend/src/d1/views/classroom 页面 | M1 只查来源。M2 从已审查规则重建，M3–5 逐项接入。不得引入访客、演示和独立引擎 |

M1 收资料和核口径可与 WebDAV 文档、独立样例并行。M2 先核 WD1 的库头、快照、计数与共同文件，不能抢号或并行改写。若 WD6 已先通过，班务引入后重新冻结同树，重做 WD6 和双机相关格。M6 在联合候选上与 WD7 共用真实设备证据时须引用同一身份和操作序列，不能用早先无班务结果代签。

## 共同运行条件和证据模板

1. **G0** 核实际时间、工作树、远端、本地父／树、迁移单头、依赖、候选身份、逐文件边界和撤出办法。Windows 本机标准 GIL CPython 3.14.10、锁定依赖。前端先核实际 Node 与锁，禁止借有差异的目录。来源仓库另按自身锁核。
2. **G1** 新短绝对根，核真实解析、源目标分离与无重叠。合成档案、图片、口令、凭据和导出目录。`APP_DISABLE_DOTENV=1`、隔离启动、网络与越界写守卫先自测。禁真 AI、真实供应商、原始资料、旧根写入和未授权子进程。只允许本次合成回环服务。WD7／M6 跨机另核隔离服务授权。受阻机器不重试受阻程序。
3. **G2** 先跑原行为与新断言，再按批实施。每批交文件差异、原始输出、失败位置、退路及下一批依赖。进入异常边界停止相关写入和自动发布，保留两边。首败保留，新建根复验。未确定实际头和活动组前不得降级或换档。
4. **G3** Codex 取独立副本，逐项复核编号、输入、数据和真实操作，分开判通过、失败、受阻、未验、不适用。不适用须有版本或业务依据。不得将未收集、预期拒绝以外的异常、构建成功或模拟输出计入真实验收。
5. **G4** 核完整改动清单、父、树、blob、状态、首败和未验。先归档结果和后续依赖，再更新当前任务。未获本轮对应授权不执行 Git 源码交付、联网联调、安装、构建、签名或发行。

每个运行根拟用 `阶段/用例/尝试号` 作外层，将上表的业务维度作为子目录。只用合成代号。证据保存原始命令与退出码、脱敏输出、校验索引和首败。公开报告仅列必要摘要和相对定位，禁止提交数据库、备份包、真实凭据、原始模板与未脱敏日志。

| 记录 | 每个子例必填 |
| --- | --- |
| E1 来源 | 阶段、验收编号、尝试号、执行时间与时区、来源提交树或制品指纹、锁版本、操作系统、迁移头、入口、配置代、合成输入摘要 |
| E2 数据 | 步骤与故障注入、预期和实得分列、数据库及资源摘要、业务版、F/G/N/K、前后活动组、保护点、旧端试读和冷开结论 |
| E3 时序 | 操作号、计划修订、请求方法和顺序、脱敏对象、挂起／释放、受理与核实、迟答、发布和删除次数。应为零时也记录观察范围 |
| E4 体验 | 预期文案、实际显示、点击顺序、可取消时点、键盘和焦点、原生／模拟、教师是否需帮助、截图或视频相对位置 |
| 判定 | 证据相对路径及 SHA-256、通过／失败／受阻／未验／不适用、差异、责任、首败号、复验号、下一步。无证据不能填通过 |

## 待决事项

| 决定与到期阶段 | 当前可做 | 未核准时的处理 |
| --- | --- | --- |
| LC 旧写端及跨层口令 | 按[版本表](../specs/desktop-legacy-incremental-restore.md#读写版本与口令边界)核单口令、明文和历史组合 | 多口令交互不自动扩项。原件始终保留 |
| UP 自动完整点访问与留存 | 按[本机方案](../specs/desktop-pre-upgrade-protection.md)先做合成故障与旧端回退 | 普通本机点、告知方式和保留政策需在真实启用前确认，不能自行外发或降级 |
| WD1 迁移、WD3 远端说明与来源绑定 | [ADR 0009 提案](../adr/0009-webdav-snapshot-lineage-proposal.md)和独立候选对照。实际新头需对应授权 | 未批准不增交换物，不声称能自动选版。未决不阻碍 LC、UP |
| 班务来源与隐私 | M1 固定交付、许可清单。M2 前核最小字段、原明文计划、授权目标和保留期限 | 未确认仅做合成档案，不采真实身份及账户，不自动外发 |
| 园方规则与模板 | M3 前核工作日、半天与区间，M4 前核费用单位、分档、舍入、结算及更正，M5 前核空表许可与映射 | A0 仅作对照。规则不明保留待核，正式格、Office 实开及出纸不得代签 |
| 双机、受控制品与教师 | 提前准备 WD7、WD8 和 M6 操作卡及环境矩阵 | 无授权环境列受阻，不能替代真实验收或启动发行 |

## 本轮独立核对与下一批

本次按固定样例的 215 个证据对象摘要和 27 次驱动记录复核。逐表校对 73 表 719 列及原行数，14 张原空表都有补样步骤。逐项对照 LC 14、UP 16、WD1–8 共 40 个主验收号和 T/K/V 20 个细项，以及 R10 17 项、A0 四步、C01–14 和 11 张表。当前任务集中提供 16 个阶段的提示词。覆盖计数用于检查文档遗漏，不代表自动化或手工通过。

复算 A0.2 到 A0.3，76 人日守恒，全天到 55 → 54、部分到 1、全天缺 20 → 21，伙食 160 → 170 元，丁保教 286 → 457.60 元。A0.4 晚托合计 110.53 元，增 5.27 元。独立 R10-03 净增 26.32 元。五张假条两页，病缺两人日三个时段。上述为算术核对，非业务程序通过。

首批只拟新增 `backend/tests/local/test_backup_cross_revision.py` 与 `desktop/tests/test_webdav_legacy_restore.py`。S 中这两条路径均不存在。按 [LC 运行单](../specs/desktop-legacy-incremental-restore-runbook.md) G0、G1 和 G2 批 01，先核原始 B0、D1、B1 并动态生成可重复夹具。证明同头、旧端和直接完整包对照通过，S 跨头的核心与两条宿主路径在预期位置失败。若失败原因不同，先核输入与环境。批 02 再审 `backup_snapshot.py` 的内部源验证，批 03 审 `backup_incremental.py` 的原父重建，不跨批提前改库头、依赖、宿主和产品页面。
