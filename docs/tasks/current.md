# 当前任务

## 2027-01-01　Windows C/S 与 WebDAV 跨电脑接续

[ADR 0008](../adr/0008-windows-local-first-and-webdav.md) 已确定当前方向。P1 六组修复的基线为 `706dd3a`，[LC](../bootstrap/desktop-legacy-incremental-restore-review.md) 为 `b07c802`，[UP](../bootstrap/desktop-pre-upgrade-protection-review.md) 已合入并推送至 `dev@e6ccff9`。P2、P3 的 [F41 源码与十轮验收](../bootstrap/unified-desktop-web-archive-20261227.md) 已归档。原 P4-01 未启动，统一教师端的运行单、双会话提示词和后续分期不再执行。既有在线协作保持兼容，暂停新增。正式版的日计划、周计划和其余桌面模块继续接受教师反馈。

**[WD1 G3 正式合成验收](../bootstrap/desktop-webdav-wd1-g3-20270101.md)通过。本轮目标为[完成 WD1 全部收尾](#wd1-执行提示词)，止于 WD1。** 原 OpenCode Go 和两个独立会话分工取证，Codex 逐项复验。候选树 `72530baefcd690f6fad3f08c0ee609f935557a07` 基于 `dev@e6ccff9`，仍在 `fix/wd1-local-coverage`，源码未提交、合并或推送。普通 MOVE 只有长度时仍待核，WD0 旧点抢发仍可复现。G4、WD2 未启动。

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
| WD1 G3 已交接 | [重开评审](../bootstrap/desktop-webdav-wd1-reopen-20261231.md) · [G1 退修复审](../bootstrap/desktop-webdav-wd1-g1-rework-20261231.md) · [WD1 G2 七批复核](../bootstrap/desktop-webdav-wd1-g2-20270101.md) · [WD1 G3 正式合成验收](../bootstrap/desktop-webdav-wd1-g3-20270101.md) · [运行单](../specs/desktop-webdav-wd1-runbook.md) · [交接](#wd1-执行提示词) | 已在同一候选按 1.1–1.6 复验，含 0031 单头、LC、UP、WD0 与第三点。本轮接续 G4，闭合退修、dev 整合及 docs 交接后结束 WD1 |

### 开发前核对结果

[核对与责任表](../bootstrap/desktop-development-readiness-20261227.md)已收录本轮四项文档工作，包括[WD1 差集和用例](../specs/desktop-webdav-wd1-test-matrix.md)、[启动及分歧](../specs/desktop-webdav-wd2-wd3-runbook.md)、[工作台及恢复](../specs/desktop-webdav-wd4-wd5-runbook.md)、[整合、双机和交付](../specs/desktop-webdav-wd6-wd8-runbook.md)、[班务运行单](../specs/desktop-classroom-runbook.md)和[数据及套表](../specs/desktop-classroom-test-matrix.md)。[ADR 0009](../adr/0009-webdav-snapshot-lineage-proposal.md)仍为提案。WD1 本机新头的实施见[WD1 G2 七批复核](../bootstrap/desktop-webdav-wd1-g2-20270101.md)，同树复验见[WD1 G3 正式合成验收](../bootstrap/desktop-webdav-wd1-g3-20270101.md)。其他阶段按实际来源单独补证。

当前只安排 WD1 收尾。WD2 及后续阶段分别授权。[正式使用和预览版升级](#正式使用前的范围与预览版升级)另列，不随 WD1 自动启动。

- [LC 交接](../bootstrap/desktop-legacy-incremental-restore-review.md) · [UP 交接](../bootstrap/desktop-pre-upgrade-protection-review.md) · [WD1](#wd1-执行提示词) · [WD2](#wd2-执行提示词) · [WD3](#wd3-执行提示词) · [WD4](#wd4-执行提示词) · [WD5](#wd5-执行提示词) · [WD6](#wd6-执行提示词) · [WD7](#wd7-执行提示词) · [WD8](#wd8-执行提示词)
- [M1](#m1-执行提示词) · [M2](#m2-执行提示词) · [M3](#m3-执行提示词) · [M4](#m4-执行提示词) · [M5](#m5-执行提示词) · [M6](#m6-执行提示词) · [独立复核](#后续阶段-codex-独立复核提示词)

### LC 执行提示词

LC 已结项，原执行提示词已撤下。按[验收与提交记录](../bootstrap/desktop-legacy-incremental-restore-review.md)复核版本、11 个文件和适用范围。旧提示词仅供查阅 `docs@f1c6ff0` 的历史，不再分派。

### UP 执行提示词

UP 已结项，原执行提示词已撤下。查阅[验收与提交记录](../bootstrap/desktop-pre-upgrade-protection-review.md)核对版本、9 项文件、保护规则、首败和复验范围。升级前完整包与恢复前保护各自保留，旧点之后的新编辑须从对应新版副本找回。

### WD1 执行提示词

本轮目标为 **完成 WD1 全部剩余工作，止于 WD1**。G0–G3 按[重开评审](../bootstrap/desktop-webdav-wd1-reopen-20261231.md)、[G1 复审](../bootstrap/desktop-webdav-wd1-g1-rework-20261231.md)、[G2 七批复核](../bootstrap/desktop-webdav-wd1-g2-20270101.md)及[G3 六项验收](../bootstrap/desktop-webdav-wd1-g3-20270101.md)接续。下列提示词供用户整轮下达，文件本身不授予 Git 写入或发行权限。

~~~text
本轮授权原 OpenCode Go / deepseek-v4.1-flash max 按门禁完成 WD1 全部收尾，包括两次 docs 交付、G4 判定与必要退修、源码提交、整合及普通推送 dev。Codex 负责逐步独立核查、退修复验、文档和最终交接。各步通过即接续，不能把“建议执行 G4”“G4 审完”或“仅本地提交”作为整轮完成。只做 WD1。

1. 先核实际工作树、远端引用、docs 父提交和三份文档。原会话仅提交 docs/bootstrap/desktop-webdav-wd1-g3-20270101.md、docs/specs/desktop-webdav-wd1-runbook.md 及 docs/tasks/current.md 的已核差异，普通推送 docs，Codex 复核远端。此前已交付且内容一致的步骤只读核实，不重复建提交。
2. 依 docs/specs/desktop-webdav-wd1-runbook.md 执行 G4。基线为 dev@e6ccff94c1cbca2cd54134542d65b6c650117dae，fix/wd1-local-coverage 候选树 72530baefcd690f6fad3f08c0ee609f935557a07。核对 55 改、13 增的路径、模式、逐项 blob、父树、依赖、0031 单头，重算接口、桥、表列、资源和写事务差集。来源变动先审差集，禁止直接套用旧结论。
3. 原会话交 G4 判定表。Codex 在全新独立合成根按 1.1–1.6 逐行复核 E1–E4、冷开、请求、显示及首败，核 T01–07、K01–09、V01–04、LC、UP、WD0 六组与第三点。重点复验 7→8、旧回调、重启不重发、采用与回退。普通 MOVE 仅有长度仍须待核。旧点抢发列为 WD2 首要阻断，不能宣称跨机接续可用。
4. 若 WD1 有漏记、误清、越档、丢失旧点、虚报成功、未知任务重发或缺证，阻断整合，保留首败。由 Codex 给出退修编号和文件边界，原会话修复本阶段问题，另根复验。候选树变化后重新冻结，重做受影响的 G2、G3 和 G4。无法闭合时交阻断原因、证据及恢复办法，不能判定通过。
5. G4 通过后，仅由原会话按 Codex 核准的逐文件清单精确暂存，核对暂存树，普通单父提交。在干净的 dev 工作树仅以 --ff-only 快进到核准提交。紧邻推送核远端基线，普通推送核准提交至 refs/heads/dev。Codex 分步独立验证 parent、tree、blob、提交及远端回读，确认无旁支或标签变化。出现分叉、额外改动或身份不符时停在该门禁，保留现场。
6. Codex 写 G4 结果，列实际提交、树、变更与验收表、退修、未验、升级回退、WD2 所需启动顺序及远端证明，更新运行单和当前任务，撤下已完成提示词。原会话再按门禁普通提交并推送结项 docs。Codex 回读远端 dev、docs、工作树和证据，给出完成范围及下一步建议。

执行 Git 写入前，原会话先交路径、blob、父提交、树及拟更新引用，Codex 核准后再写。禁止 add-all、amend、rebase、强推或推送修复分支。不得改 main、nightly、默认分支、标签或 Release。仅使用隔离合成资料和回环替身。不得启动 WD2、班务、真实 WebDAV、真 AI、安装、构建、签名或发行。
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

### 正式使用前的范围与预览版升级

这里的目标是两台 Windows 电脑之间的 WebDAV 接续。WD1 结项后，[验收标准](../specs/desktop-webdav-continuity-acceptance.md)还有 WD2–8 七个阶段、34 个主编号，不能按编号折算工期。班务另排，未接入时 6.6 记录排除范围。

| 阶段 | 正式使用前要解决的问题 | 主编号数 |
| --- | --- | ---: |
| [WD2–3](../specs/desktop-webdav-wd2-wd3-runbook.md) | 启动、重连先核对再发布，证明远端内容和来源，处理并发与分歧，保住两端独有修改 | 14 |
| [WD4–5](../specs/desktop-webdav-wd4-wd5-runbook.md) | 教师能辨认本机和远端状态，预览、确认接续、取消或失败后找回原档 | 9 |
| [WD6–8](../specs/desktop-webdav-wd6-wd8-runbook.md) | 同树整合、旧版兼容、两台实机与教师独立操作、实际制品升级回退和发行判定 | 11 |

**把常用预览版一步升级列为 WD8 的验收目标。** [版本记录](../bootstrap/branch-review-20261222.md)中，`1.0.4-test.20261222v1` 和正式版 `1.0.4` 同源于 `b512c48`，制品分开。[应用更新](../specs/desktop-application-update.md)按已装完整版本与所选检查渠道判定。12 月 12 日 v1、v2 及 13、15、20、22 日的 1.0.4 预览源码均以 0030 为库头。G3 已验证 0030 → 0031 的合成迁移，实际发行包能否直升仍待验证。

WD8 按实际在用的预览版、随装更新助手和正式版分别列支持表。优先验证 12 月 20 日、22 日预览和正式版 1.0.4 直达新候选，不预设必须逐版安装。核对更高版本、渠道、签名清单 `supported_source_revisions` 包含完整来源修订号、目标库头与实际程序一致。在隔离安装根验证更新交接、迁移前保护点、冷开、旧稿和照片、设置、失败恢复。旧更新记录待核时保留现场，按[历史更新复验](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-feedback-20261219-review.md)另测同渠道签名完整安装包的覆盖安装路径。

两机升级前各保存并验证旧端可读的完整备份。不同版本期间暂停向同一目录发布。按[升级与回退步骤](../specs/desktop-pre-upgrade-protection.md#两台电脑的升级和回退)保留新版独有编辑，旧端只能在独立副本恢复匹配旧点，不能直接打开 0031。WD8 通过后再提请发行决定。

### 专项队列

两个专项均已编制方案和验收标准。以下保留后续顺序和跨专项边界。不得用 P2、P3 归档源码或提示词开启实施，也不接管黑客松工作区的在途修复。

| 优先次序 | 入口 | 下一步与交付 |
| --- | --- | --- |
| 1　WebDAV | [WD0–WD8 实施方案](../specs/desktop-webdav-continuity.md) · [验收标准](../specs/desktop-webdav-continuity-acceptance.md) | LC、UP 已合入 → WD1 G3 已交接，本轮完成 G4 及整合 → WD2 启动 → WD3 分歧 → WD4–5 提示与接续 → WD6–8 兼容、双机及交付 |
| 2　幼见明天 | [班务合同和表格范围](../modules/desktop-classroom.md) · [M0–M6 实施方案](../specs/desktop-classroom-implementation.md) · [验收标准](../specs/desktop-classroom-acceptance.md) | M0 文档完成。M1 等第十轮交付及冻结，独立复验 R10-01–17 和 A0。M2 前单列私密资料备份、园方规则、正式模板与迁移范围。禁止带入演示库和访客服务 |

### 共同核查

- 先核实际 dev、nightly、拟实施分支、来源树、依赖和已有改动。WebDAV 与班务共享本机迁移、快照校验、恢复、工作台和状态提示。每个共用文件指定唯一责任，先合入的迁移确定新基线，后一项从新头接续。独立样例和只读评审可并行。
- 记录源码、合成测试、数据库状态、实际桌面、双机、模板实开和教师体验各自结论。两台逻辑根不能替代两台电脑，演示预览不能替代正式表格。原始首败和未验限制必须保留。
- 当前仍使用 Windows 教师客户端与 WebDAV 完整快照。尚未验证自动接续或班务接入。旧客户端兼容和已有教师问题独立维护。
