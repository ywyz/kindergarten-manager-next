# 当前任务

## 2026-12-31　Windows C/S 与 WebDAV 跨电脑接续

[ADR 0008](../adr/0008-windows-local-first-and-webdav.md) 已确定当前方向。P1 六组修复的基线为 `706dd3a`，[LC](../bootstrap/desktop-legacy-incremental-restore-review.md) 为 `b07c802`，[UP](../bootstrap/desktop-pre-upgrade-protection-review.md) 已合入并推送至 `dev@e6ccff9`。P2、P3 的 [F41 源码与十轮验收](../bootstrap/unified-desktop-web-archive-20261227.md) 已归档。原 P4-01 未启动，统一教师端的运行单、双会话提示词和后续分期不再执行。既有在线协作保持兼容，暂停新增。正式版的日计划、周计划和其余桌面模块继续接受教师反馈。

**[WD1 G1 退修复审](../bootstrap/desktop-webdav-wd1-g1-rework-20261231.md)通过，限设计和失败回归方案。下一轮完成 [WD1 G2 全部七批](../specs/desktop-webdav-wd1-runbook.md#g2-串行实施与批次交接)，当前尚未启动。** LC、UP 联合文档已归档至 `docs@19ae1b0`。当前 0029 → 0030 合成兼容前置条件已满足。开发线仍为 `dev@e6ccff9`，三个原始失效场景保留。未实施修复、计数或迁移。物理双机、安装包和未来新头另验。

### 已完成 A01–A06

- A01、A02 以固定 S 和两份累计包核对 90 项变更，独立分支封存，重建并核验 1,307 项。
- A03 十轮索引逐项复读，独立保存受限证据、Git Bundle、原文档快照和中断清单。原现场保留。
- A04 新增 ADR 0008，标注 ADR 0007 和旧方案历史范围。
- A05 按开发线定点补齐日周计划、协作、[WebDAV](../specs/desktop-webdav-and-online-feedback.md)、[备份恢复](../specs/desktop-backup-restore.md)、[12 月 13 日完整包](../bootstrap/desktop-feedback-20261213-review.md)及[12 月 21 日周稿校验](../bootstrap/desktop-feedback-20261221-review.md)。其他历史报告按来源提交查阅。
- A06 本页为唯一当前入口。旧单由 Git 历史保留。该阶段未启动业务实现、迁移、真 AI、真实 WebDAV、构建、部署或发行。

归档分支 `archive/unified-desktop-web-20261227@5eff97e` 和档案调整 `docs@dd148e5` 已推送并按远端完整提交号复核。归档只供查阅。

### WD0 核查结论

[六组接续复现与旧读端核查](../bootstrap/desktop-webdav-wd0-review.md)已完成。A 补跑可把旧周稿发成列表首项，原 P1 仍可找回。双方修改的保护包和 P1 已在独立合成根恢复冷开。旧读端拒绝未知清单字段和未知库头。[业务写入清单](../bootstrap/desktop-webdav-wd0-write-inventory.md)列出 226 个方法与路径组合、48 个桥方法、73 张实表和后台入口。此轮限合成验证和文档，未改业务代码，无实际双机、教师或发行结论。

### WD1 首轮结论与当前顺序

[核查结论](../bootstrap/desktop-webdav-wd1-g0-g1-review.md) · [版本、环境及文件](../bootstrap/desktop-webdav-wd1-g0-baseline.md) · [兼容实测](../bootstrap/desktop-webdav-wd1-g1-evidence.md) · [字段及资源](../bootstrap/desktop-webdav-wd1-g1-fields.md)

首轮 G0 已核，G1 当时因兼容性未通过而暂停 G2。真实 0029 页差异在三个 0030 读端均未能重建。首轮还观察到仅 SQLite 保护缺图、提交后复核失败再启动可能漏检。LC 已通过旧链恢复合成验收。UP 在 LC 基线上重现了后两项问题，随后验证了旧端只凭升级前完整包即可找回照片，提交后重启也须先完成复核。WD1 首轮的兼容性结论保留。

| 顺序 | 入口 | 完成标志 |
| --- | --- | --- |
| 文档已核 | [场景与交付索引](../bootstrap/desktop-development-readiness-20261227.md#场景与交付索引) | 已按场景、输入、责任、验收、步骤和证据位置对照。执行证据按阶段另记 |
| LC 已合入 dev | [旧链方案](../specs/desktop-legacy-incremental-restore.md) · [LC01–14](../specs/desktop-legacy-incremental-restore-acceptance.md) · [运行单](../specs/desktop-legacy-incremental-restore-runbook.md) · [验收与提交](../bootstrap/desktop-legacy-incremental-restore-review.md) | G4 冻结树与正式提交一致。原头与包格式不变 |
| UP 已合入 dev | [升级保护方案](../specs/desktop-pre-upgrade-protection.md) · [UP01–16](../specs/desktop-pre-upgrade-protection-acceptance.md) · [运行单](../specs/desktop-pre-upgrade-protection-runbook.md) · [验收与提交](../bootstrap/desktop-pre-upgrade-protection-review.md) | G4 冻结树与提交一致。旧端独立恢复、中断重启和 LC 两个入口已复核 |
| 依赖告警待修复版 | [Pillow 核查](../bootstrap/desktop-pillow-20261231-review.md) | 三条中危告警对应同一公告。核查时 13.1.0 未正式发布，锁未变。发布后按核查记录升级与复验 |
| WD1 下一轮完成 G2 全部 01–07 批 | [重开评审](../bootstrap/desktop-webdav-wd1-reopen-20261231.md) · [WD1 G1 退修复审](../bootstrap/desktop-webdav-wd1-g1-rework-20261231.md) · [运行单](../specs/desktop-webdav-wd1-runbook.md) · [提示词](#wd1-执行提示词) | 同轮串行完成基准与夹具、身份和事务、业务接入、快照和恢复、宿主记账、最小显示及整合联验。以批 07 同一候选的独立复核结果交接 |

### 开发前核对结果

[核对与责任表](../bootstrap/desktop-development-readiness-20261227.md)已收录本轮四项文档工作，包括[WD1 差集和用例](../specs/desktop-webdav-wd1-test-matrix.md)、[启动及分歧](../specs/desktop-webdav-wd2-wd3-runbook.md)、[工作台及恢复](../specs/desktop-webdav-wd4-wd5-runbook.md)、[整合、双机和交付](../specs/desktop-webdav-wd6-wd8-runbook.md)、[班务运行单](../specs/desktop-classroom-runbook.md)和[数据及套表](../specs/desktop-classroom-test-matrix.md)。[ADR 0009](../adr/0009-webdav-snapshot-lineage-proposal.md)仍为提案。外部资料、实际新头、实现和真机结果按各自阶段补证。

下列后续提示词只在对应阶段另行授权后使用。UP 的交付不自动开启 WD1、班务、构建或发行。

- [LC 交接](../bootstrap/desktop-legacy-incremental-restore-review.md) · [UP 交接](../bootstrap/desktop-pre-upgrade-protection-review.md) · [WD1](#wd1-执行提示词) · [WD2](#wd2-执行提示词) · [WD3](#wd3-执行提示词) · [WD4](#wd4-执行提示词) · [WD5](#wd5-执行提示词) · [WD6](#wd6-执行提示词) · [WD7](#wd7-执行提示词) · [WD8](#wd8-执行提示词)
- [M1](#m1-执行提示词) · [M2](#m2-执行提示词) · [M3](#m3-执行提示词) · [M4](#m4-执行提示词) · [M5](#m5-执行提示词) · [M6](#m6-执行提示词) · [独立复核](#后续阶段-codex-独立复核提示词)

### LC 执行提示词

LC 已结项，原执行提示词已撤下。按[验收与提交记录](../bootstrap/desktop-legacy-incremental-restore-review.md)复核版本、11 个文件和适用范围。旧提示词仅供查阅 `docs@f1c6ff0` 的历史，不再分派。

### UP 执行提示词

UP 已结项，原执行提示词已撤下。查阅[验收与提交记录](../bootstrap/desktop-pre-upgrade-protection-review.md)核对版本、9 项文件、保护规则、首败和复验范围。升级前完整包与恢复前保护各自保留，旧点之后的新编辑须从对应新版副本找回。

### WD1 执行提示词

**[WD1 G1 退修复审](../bootstrap/desktop-webdav-wd1-g1-rework-20261231.md)已完成。** 下一轮范围为 G2 批 01–07，包含批 02 本机单头迁移和批 07 整合联验。原 OpenCode Go / deepseek-v4.1-flash max 会话负责实施，Codex 逐批独立核验、退修复验和交接。每批通过后在同一轮接续下一批。先核来源差异，保留 [R1–R3 原始反例](../bootstrap/desktop-webdav-wd1-reopen-20261231.md)。WD1 目标是准确反映本机已保存修改与当前 WebDAV 目标确认覆盖的位置。WD2 处理启动顺序，WD1 结束不代表旧点抢发已经消除。

#### 原 OpenCode 执行提示词（下一轮 G2 全部七批）

~~~text
你是本轮 WD1 唯一源码、迁移及测试写入者。先核当轮授权和实际工作树，读取 docs 分支的 AGENTS.md、docs/tasks/current.md、docs/adr/0008-windows-local-first-and-webdav.md、docs/bootstrap/desktop-webdav-wd0-review.md、docs/bootstrap/desktop-webdav-wd0-write-inventory.md、docs/specs/desktop-webdav-wd1-runbook.md、docs/specs/desktop-webdav-continuity.md 和 docs/specs/desktop-webdav-continuity-acceptance.md。补读 docs/specs/desktop-webdav-wd1-test-matrix.md 和 ADR 0009 的当前状态。先取 LC、UP 的 G4 和同一候选复验记录。仅执行 WD1，不接管其他在途工作，不 fork 或另派代理，不在 docs 工作树实现。

先读 docs/bootstrap/desktop-webdav-wd1-reopen-20261231.md。对照已核 G0 报身份差异，基线有变化时重算受影响项。给出实际 dev、nightly、main、docs、实施副本完整提交和树、来源差异、已有改动、迁移头、锁依赖、拟改逐文件路径及 blob、新文件、合成根、守卫自测和回滚点。以含 P1 的 dev@706dd3a572d4b1acd4b60b6b9ed560d63d225af6 对照，以包含 P1、LC、UP 的实际整合树为准，禁止拿较早的 nightly 或 F41 作起点。保留不属于你的改动。

以 docs/bootstrap/desktop-webdav-wd1-g1-rework-20261231.md 为 R1–R3 的设计与反例基准。若来源或合同改变，先复核受影响的 G0、G1 项，逐项提交写入清单差集、73 表及资源的计数判定、同事务证明方案、设备与目标隔离、冻结与记账状态转移、新旧包兼容及回退实证。审查旧版拒读时的升级顺序、旧端可读保护点、回退及两端独有编辑保全。把首次 73 表 719 列的样例与当前树对照，补核 14 张空表和自动补种。任何新迁移、包格式或通信决定按运行单审查，不自行扩展。未获对应授权时交只读核查和缺口。

在同一轮按运行单串行完成 G2 全部七批。批 01 在旧树复现 R1–R3，建立 T01–T07、K01–K09、V01–V04 用例索引。批 02 先核迁移范围、当前单头、旧端拒读与回退点，再实施档案身份和事务计数。首次生成真实新头后立即重跑 LC、UP 跨版矩阵和 V01–V04，未过不进批 03。批 03 接入业务写入并修复 R1。批 04 核快照冻结和恢复换代。批 05 修复 R2、R3，区分计划、传输与覆盖。批 06 完成备份面板最小只读显示。批 07 冻结同一整合候选，重跑整组并提交联验记录。各批只写逐文件核定范围，交实际变更、首败与复验。修改位置与业务同事务，设备记账独立。冻结 N 后本机又保存到 N+1，确认 N 只能记到 N。迟到、异档、换目标、未核实和失败均不得误清。禁止用 WAL、时间、列表首项或计划成功推断一致。保持 P1 调度锁、修订检查、旧链恢复、教师手工路径及离开保护。

批 07 按 G3 的记录格式为 1.1–1.6 准备联验证据，逐条列出前置、操作、预期、实得、证据路径及摘要、判定、未验和退修号。重放 WD0 六组和第三点插入。分别交来源、自动化、数据、请求、交互证据。遇到资料损失、漏记或虚报立即停止相关操作，保全首败，在新根复验。只用回环隔离服务与合成档案、凭据和图片。禁 dotenv、外联、真实密钥、真 AI、真实 WebDAV、构建、发布和系统时间修改。

批 07 交文件清单、逐个 blob、候选树、父提交、回退与 WD2 遗留，等 Codex 独立复核。本轮范围止于 G2，不自动进入 G3 正式验收或 G4。未经本轮明确授权不提交、合并、推送源码或进入 WD2。不改 main、docs、归档和发布设置。
~~~

#### Codex 独立复核提示词

~~~text
先按 docs/bootstrap/desktop-webdav-wd1-g1-rework-20261231.md 和 docs/bootstrap/desktop-webdav-wd1-reopen-20261231.md 对照修订设计与原始反例，再按 docs/specs/desktop-webdav-wd1-runbook.md 在同轮独立核验 G2 批 01–07。每批通过即交接下一批，未过则在该批退修、另根复验。批 07 核完同一候选的七批证据后给出 G2 结论和下一步建议。先锁定实际文件与来源，复核入口和表差集，关注非 ORM、后台、任务和资源。验证 LC、UP 交付、兼容取舍与批准范围。在批 02 核真实新头的旧链、旧端读回和中断复核，在批 07 对整合候选重验。只在全新隔离副本运行，独立核对 1.1–1.6 的事务前后值、冻结包、原始请求、迟到结果和冷开，保留失败。按 E1–E4 分列通过、失败、未验，不用替身代替真机。逐项核白名单、父、树、blob 和工作树差异，给出退修或交接结论。维护正式文档，不接管业务代码和测试实现，不自动释放下一阶段权限。
~~~

### WD2 至 WD8 和班务各阶段的共同执行条件

下列每段单独按对应阶段使用。阅读[交接总表](../bootstrap/desktop-development-readiness-20261227.md)、[WebDAV 验收](../specs/desktop-webdav-continuity-acceptance.md)或[班务验收](../specs/desktop-classroom-acceptance.md)。原 OpenCode 只在获准的实现轮写逐个核定的源码、测试和迁移文件。Codex 独立复验与维护结果。M1、WD6–8、M6 默认只取证。不能从提示词推导后续阶段授权。

### WD2 执行提示词

~~~text
仅执行 WD2。先读 docs/tasks/current.md 共同条件、交接总表和 docs/specs/desktop-webdav-wd2-wd3-runbook.md 的 WD2。G0 核 WD1 树、计划修订、启动线程及宿主退休入口。G1 先交首屏、检查和首个写请求顺序与逐文件范围。G2 用回环服务闸门先复现旧点抢发，再实施先查后发、过期响应作废和完整性判断。主窗与本地计划可用。G3 验 2.1–2.6、WD0 六组，重点第 201 项、401/404、迟答、断网和停计划。G4 交零提前写证据、受控替身边界及撤出条件。来源不明不解锁自动发布，不进入 WD3。
~~~

### WD3 执行提示词

~~~text
仅执行 WD3。按 docs/tasks/current.md 共同条件、交接总表、ADR 0009 当前状态和 docs/specs/desktop-webdav-wd2-wd3-runbook.md 核 WD2 实际交付。G0、G1 先报通信和迁移决定，未批准只做获准的离线判定和本机保护，不写新远端对象。G2 用同父、严格后继、缺父、错档、同号异包及第三点样例，独立证明内容、来源和教师选择。先留双方再选择。G3 验 3.1–3.8 及 K01–09，分别核包和说明丢答。同长不能证明已传。G4 交完整关系、操作账和两端空根恢复结果。任何覆盖即停。
~~~

### WD4 执行提示词

~~~text
仅执行 WD4。读 docs/tasks/current.md 共同条件、交接总表、docs/specs/desktop-webdav-wd4-wd5-runbook.md 和 WD1–3 实际状态合同。G0、G1 列桥白名单、作用域、文案、时间来源、共享页面及退出保护。G2 先做状态夹具和首屏／详情同源读取，再接操作。不得给页面任意文件或账号能力。G3 按 4.1–4.4 重放 09:00–15:00 序列、未保存与离线并列、重启换目标及迟答。G4 分列组件、原生、教师证据和撤出方案。无内容证明不报成功。
~~~

### WD5 执行提示词

~~~text
仅执行 WD5。读 docs/tasks/current.md 共同条件、交接总表和 docs/specs/desktop-webdav-wd4-wd5-runbook.md。G0、G1 对照 LC、UP、WD3–4，交候选绑定、预览失效、切换时序和撤出边界。G2 复用既有下载、原验证、一次确认、原组完整保护、安装与重开。无基准和旧链走人工核对。G3 实跑 5.1–5.5，包括口令重试、预览后编辑、第三点、双击、安装后中断和账本失败。G4 核原档可找回、重开后首笔编辑和零错误上传。任何失效确认仍可写入立即停。
~~~

### WD6 执行提示词

~~~text
按 docs/tasks/current.md 共同条件和 docs/specs/desktop-webdav-wd6-wd8-runbook.md 仅执行 WD6 独立合成联验。G0 冻结同一完整候选及锁。G1 建写端、读端、包、故障、入口交叉表。G2、G3 按 6.1–6.6 复跑 LC、UP、WD1 T/K/V、WD0 全组、WD2–5、三层套件及已接班务。区分收集、执行、未验与原生结果。G4 给逐格证据与退修项。不改实现，不把双逻辑根当物理双机。
~~~

### WD7 执行提示词

~~~text
仅按 docs/tasks/current.md 共同条件和 docs/specs/desktop-webdav-wd6-wd8-runbook.md 执行 WD7。G0 核 WD6 身份、两台获准 Windows 和双方可达的隔离服务，核受阻设备限制。G1 留 OA、OB 和旧版可读证明。G2、G3 按 7.1–7.3 两端交换角色，验离线、上传中编辑、延迟、双改、第三点、升级回退及教师独立操作。G4 交两条时间线、实机和教师分别判定。条件不足只列未验，不操控真实账号或扩大网络权限。
~~~

### WD8 执行提示词

~~~text
读取 docs/tasks/current.md 共同条件、交接总表与 docs/specs/desktop-webdav-wd6-wd8-runbook.md，执行 WD8 范围内的交付审核。G0、G1 核 WD6、WD7、源码树、依赖、授权、模板和制品身份。G2、G3 依 8.1–8.2 区分已获准的实际升级、旧点回退、操作卡和未验证平台。G4 交阻断、可读旧点、未验及是否提请发行决策。没有新制品只审材料，不自动构建、签名、安装、改分支、标签或发布。
~~~

### M1 执行提示词

~~~text
仅读取获交付的班务来源。按 docs/tasks/current.md 共同条件、docs/specs/desktop-classroom-runbook.md 和 desktop-classroom-test-matrix.md 执行 M1。G0 核第十轮固定版本、文件、制品、许可与在途差异。G1 核隔离库和访客目录。G2、G3 按 R10-01–17、原 114 项覆盖差集和 A0 独立复审，另核前端实际制品与原 0005 升级。G4 列复用、改写、排除和未验。未有固定候选就只交材料缺口，不改来源或主项目。
~~~

### M2 执行提示词

~~~text
仅执行 M2。按 docs/tasks/current.md 共同条件、docs/modules/desktop-classroom.md 和 docs/specs/desktop-classroom-runbook.md 核 M1 清单、最新单头、WD1 范围及隐私决定。G0、G1 列文件、字段约束、有效范围、操作回执和回退。G2 仅在对应迁移授权下接入本机模型、事务及严格备份恢复。G3 验 Q0、Q2、Q6，C01、02、10、11、13 及 LC、UP、V01–04。G4 交新增写口、列、资源和旧端可恢复点。不导入演示库、访客、真实资料或未核准目标。
~~~

### M3 执行提示词

~~~text
仅执行 M3。读 docs/tasks/current.md 共同条件和 docs/specs/desktop-classroom-runbook.md、desktop-classroom-test-matrix.md。G0、G1 核 M2 树、WD4 共享页面、班籍日期、园历版和未保存保护。G2 接名册、时段例外、确认其余名单、假段更正和首页汇总。G3 用 Q1–3 验 C02–04、R10-05、A0.1–3 的人数和段，核旧名单、过期、跨月和教学模块回归。G4 交有效事实与更正历史。不将待确认算全勤，不越权显示明细。
~~~

### M4 执行提示词

~~~text
仅执行 M4。按 docs/tasks/current.md 共同条件和 docs/specs/desktop-classroom-runbook.md、desktop-classroom-test-matrix.md 核 M3 实际事实。G0、G1 固定费用依据和纸面版本。G2 先病缺与联系，再三类试算、差额和单据页确认。G3 跑 A0、R10-01–14 适用业务、C04–06、08–09，核旧月迟答、两连接竞争、丢答重试和恢复后旧确认。G4 交逐人逐月分值、页历史及未核规则。规则未定限合成试算，不付款、不实际联系。
~~~

### M5 执行提示词

~~~text
仅执行 M5。按 docs/tasks/current.md 共同条件及 docs/specs/desktop-classroom-runbook.md、desktop-classroom-test-matrix.md 核 M4 版次和模板许可。G0、G1 为 01–11 各建取数、空格、分页、签名和授权表。G2 日常与表格中心使用同一冻结数据，过期撤下打印层。G3 验 C07、08、13 和 R10-06–10、14。G4 分别交简表、正式套表、实开、实际出纸和缺口。不取未授权模板，不自动打印。
~~~

### M6 执行提示词

~~~text
仅执行 M6 联合验证。读 docs/tasks/current.md 共同条件、docs/specs/desktop-classroom-runbook.md 和 desktop-classroom-test-matrix.md。G0、G1 冻结班务与 WebDAV 同一候选、实际入口差集和敏感目标范围。G2、G3 重做适用 R10、A0、C01–14，重点 Q5 两端分别改晚托与电访、Q6 越界显示和备份限制。先本机，后在获准真实双机验 WD6、WD7。G4 交两份独立可恢复点、未验及退修。本机与实机分开签，不改生产数据或启动发布。
~~~

### 后续阶段 Codex 独立复核提示词

~~~text
仅核当轮指定的单个阶段。按 docs/bootstrap/desktop-development-readiness-20261227.md 对照该阶段提示词、运行单、验收编号和实际前序交接。核版本、树、逐文件对象、写入边界、来源依据和权限。另取新根，独立复算关键正例、失败、取消、重启及反例。按 E1–E4 对齐输入、实得、脱敏原始证据、首败和退修号。分开标出源码、模拟、原生、双机、教师、Office、出纸及发行证据。未核项不能借其它版本签收。给出退修、待证或本阶段可交接范围。只维护授权文档，不接管实现或释放下一阶段权限。
~~~

### 专项队列

两个专项均已编制方案和验收标准。以下保留后续顺序和跨专项边界。不得用 P2、P3 归档源码或提示词开启实施，也不接管黑客松工作区的在途修复。

| 优先次序 | 入口 | 下一步与交付 |
| --- | --- | --- |
| 1　WebDAV | [WD0–WD8 实施方案](../specs/desktop-webdav-continuity.md) · [验收标准](../specs/desktop-webdav-continuity-acceptance.md) | LC 已合入。UP 待授权 → WD1 复核与实施 → WD2 启动 → WD3 分歧 → WD4–5 提示与接续 → WD6–8 兼容、双机及交付 |
| 2　幼见明天 | [班务合同和表格范围](../modules/desktop-classroom.md) · [M0–M6 实施方案](../specs/desktop-classroom-implementation.md) · [验收标准](../specs/desktop-classroom-acceptance.md) | M0 文档完成。M1 等第十轮交付及冻结，独立复验 R10-01–17 和 A0。M2 前单列私密资料备份、园方规则、正式模板与迁移范围。禁止带入演示库和访客服务 |

### 共同核查

- 先核实际 dev、nightly、拟实施分支、来源树、依赖和已有改动。WebDAV 与班务共享本机迁移、快照校验、恢复、工作台和状态提示。每个共用文件指定唯一责任，先合入的迁移确定新基线，后一项从新头接续。独立样例和只读评审可并行。
- 记录源码、合成测试、数据库状态、实际桌面、双机、模板实开和教师体验各自结论。两台逻辑根不能替代两台电脑，演示预览不能替代正式表格。原始首败和未验限制必须保留。
- 当前仍使用 Windows 教师客户端与 WebDAV 完整快照。尚未验证自动接续或班务接入。旧客户端兼容和已有教师问题独立维护。
