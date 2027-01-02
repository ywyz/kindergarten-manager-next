# 当前任务

## 2027-01-02　每次完成一个大项

**[WD6 同树联验](../bootstrap/desktop-webdav-wd6-review.md)未通过。`dev@6823bf65` 撤出双机候选，开发分支不回退。** 下一步建议处理[两项退修](#wd6-执行提示词)，新候选复验通过后再安排 WD7。 [WebDAV 剩余大项](#正式使用前的范围与预览版升级)按顺序推进，班务与[学期资料中心](../specs/semester-materials-roadmap.md)按[专项队列](#专项队列)另排。

WD4、WD5 各算一项，班务 M1、M2 等也各算一项。G0–G4 和各验收编号都在本项内完成。获准执行整项后，逐关核查，发现问题就在本项内退修、复验，直到验收和交接完成。用户指定停点、需要新决定或缺少必要条件时，记录当前进度和待解决事项。

每项交接先报结果、未验范围和下一项建议。涉及 Git 的，按当轮授权完成提交、整合与推送，分别核对 GitHub 上的源码和文档分支，列出分支、提交链接及未推送内容。当前项未完成时不转项，交接后也不自动启动下一项。

## 2027-01-02　Windows C/S 与 WebDAV 跨电脑接续

[ADR 0008](../adr/0008-windows-local-first-and-webdav.md) 已确定当前方向。P1 六组修复的基线为 `706dd3a`，[LC](../bootstrap/desktop-legacy-incremental-restore-review.md) 为 `b07c802`，[UP](../bootstrap/desktop-pre-upgrade-protection-review.md) 已合入并推送至 `dev@e6ccff9`。P2、P3 的 [F41 源码与十轮验收](../bootstrap/unified-desktop-web-archive-20261227.md) 已归档。原 P4-01 未启动，统一教师端的运行单、双会话提示词和后续分期不再执行。既有在线协作保持兼容，暂停新增。正式版的日计划、周计划和其余桌面模块继续接受教师反馈。

**[WD6 6.1–6.6](../bootstrap/desktop-webdav-wd6-review.md)已完成本轮取证，G4 阻断。** 旧链、升级保护和待核发布阻断已在单机合成条件下复核。迁移测试未命中预期约束。恢复后读取新档失败时，界面可能混用旧身份与新状态。详见[逐项记录](../bootstrap/desktop-webdav-wd6-matrix.md)。

**[WD5 确认接续](../bootstrap/desktop-webdav-wd5-review.md)已完成 G0–G4，普通推送至 `dev@6823bf65`。** 只有唯一可信后继支持快捷选版。仍须预览、明确确认和保护原档。已安装但重开或记账失败时保留资料、暂停发布并核对。证据限源码、单机合成及 WebView2 组件，未发新版。

**[WD4 工作台与状态](../bootstrap/desktop-webdav-wd4-review.md)已完成 G0–G4，普通推送至 `dev@f8a32b26`。** 首页和详情共用本机状态。检查、确认目标许可、确认空目录起点分开执行。该轮未开放快捷接续。仅有源码、隔离合成和 WebView2 组件证据，未发新版。

[WD3 版本来源与分歧保护](../bootstrap/desktop-webdav-wd3-review.md)已完成 G0–G4，普通推送至 `dev@b8dbe069`。 [六项决定](../bootstrap/desktop-webdav-wd3-g0-g1-review.md)及 [ADR 0009](../adr/0009-webdav-snapshot-lineage-proposal.md)第三方案已落实到 0032 和内部宿主。现有目标不自动启用，启动和重连检查结束前不发包。本地完整备份仍可使用。

[WD2 启动与重连检查](../bootstrap/desktop-webdav-wd2-review.md) 已通过 G0–G4 源码和合成复验，普通推送至 `dev@d20ac8b2`。启动及重连检查完成前自动发布写请求为零。WD2 基线中真实版本关系尚无判定器，通用 WebDAV 的手动和计划发布均保持暂停，空目录也不放行。可继续使用本地完整备份。跨电脑接续尚未放行。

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
| WD1 已合入 dev | [重开评审](../bootstrap/desktop-webdav-wd1-reopen-20261231.md) · [G1 退修复审](../bootstrap/desktop-webdav-wd1-g1-rework-20261231.md) · [WD1 G2 七批复核](../bootstrap/desktop-webdav-wd1-g2-20270101.md) · [WD1 G3 正式合成验收](../bootstrap/desktop-webdav-wd1-g3-20270101.md) · [运行单](../specs/desktop-webdav-wd1-runbook.md) · [WD1 G4 审核与整合](../bootstrap/desktop-webdav-wd1-g4-20270101.md) · [交接](#wd1-执行提示词) | 1.1–1.6 按同树独立复验，含 0031 单头、LC、UP、WD0 与第三点。源码提交与审核树一致，旧点抢发交 WD2 |
| WD2 已合入 dev | [启动和重连运行单](../specs/desktop-webdav-wd2-wd3-runbook.md) · [G0–G4、退修与整合](../bootstrap/desktop-webdav-wd2-review.md) · [交接](#wd2-执行提示词) | 2.1–2.6 已按同树复验，六组均无旧点抢发。同源正例仅用替身 |
| WD3 已合入 dev | [来源与说明](../adr/0009-webdav-snapshot-lineage-proposal.md) · [核对、保护及交付](../bootstrap/desktop-webdav-wd3-review.md) · [交接](#wd3-执行提示词) | 3.1–3.8、K01–09、WD2、LC 和升级保护。分开记录已核上传与可接续状态，限隔离合成宿主 |
| WD4 已合入 dev | [工作台复验及整合](../bootstrap/desktop-webdav-wd4-review.md) · [交接](#wd4-执行提示词) | 4.1–4.4。已核上传、当前覆盖、未保存、未传和待核分开显示。整窗与教师独立操作另验 |
| WD5 已合入 dev | [确认接续复验及整合](../bootstrap/desktop-webdav-wd5-review.md) · [交接](#wd5-执行提示词) | 5.1–5.5。失效确认被拒，保护包可独立恢复。安装后待核须保留资料 |
| WD6 待退修 | [G0–G4 与退修](../bootstrap/desktop-webdav-wd6-review.md) · [103 行核对](../bootstrap/desktop-webdav-wd6-matrix.md) · [交接](#wd6-执行提示词) | R1 退回 WD1 事务测试，R2 退回 WD5 恢复与 WD4 状态衔接。未放行 WD7 |

### 开发前核对结果

[核对与责任表](../bootstrap/desktop-development-readiness-20261227.md)已收录本轮四项文档工作，包括[WD1 差集和用例](../specs/desktop-webdav-wd1-test-matrix.md)、[启动及分歧](../specs/desktop-webdav-wd2-wd3-runbook.md)、[工作台及恢复](../specs/desktop-webdav-wd4-wd5-runbook.md)、[整合、双机和交付](../specs/desktop-webdav-wd6-wd8-runbook.md)、[班务运行单](../specs/desktop-classroom-runbook.md)和[数据及套表](../specs/desktop-classroom-test-matrix.md)。[ADR 0009](../adr/0009-webdav-snapshot-lineage-proposal.md)已接受。WD1 本机新头的实施见[WD1 G2 七批复核](../bootstrap/desktop-webdav-wd1-g2-20270101.md)，同树复验见[WD1 G3 正式合成验收](../bootstrap/desktop-webdav-wd1-g3-20270101.md)。最终提交及边界见[WD1 G4 审核与整合](../bootstrap/desktop-webdav-wd1-g4-20270101.md)。其他阶段按实际来源单独补证。

WD1–WD5 的原轮次结论保留。WD6 待退修及同树重验。[正式使用和预览版升级](#正式使用前的范围与预览版升级)另列，不自动启动。

- [LC 交接](../bootstrap/desktop-legacy-incremental-restore-review.md) · [UP 交接](../bootstrap/desktop-pre-upgrade-protection-review.md) · [WD1](#wd1-执行提示词) · [WD2 交接](#wd2-执行提示词) · [WD3 交接](#wd3-执行提示词) · [WD4 交接](#wd4-执行提示词) · [WD5 交接](#wd5-执行提示词) · [WD6](#wd6-执行提示词) · [WD7](#wd7-执行提示词) · [WD8](#wd8-执行提示词)
- [M1](#m1-执行提示词) · [M2](#m2-执行提示词) · [M3](#m3-执行提示词) · [M4](#m4-执行提示词) · [M5](#m5-执行提示词) · [M6](#m6-执行提示词) · [独立复核](#后续阶段-codex-独立复核提示词)

### LC 执行提示词

LC 已结项，原执行提示词已撤下。按[验收与提交记录](../bootstrap/desktop-legacy-incremental-restore-review.md)复核版本、11 个文件和适用范围。旧提示词仅供查阅 `docs@f1c6ff0` 的历史，不再分派。

### UP 执行提示词

UP 已结项，原执行提示词已撤下。查阅[验收与提交记录](../bootstrap/desktop-pre-upgrade-protection-review.md)核对版本、9 项文件、保护规则、首败和复验范围。升级前完整包与恢复前保护各自保留，旧点之后的新编辑须从对应新版副本找回。

### WD1 执行提示词

WD1 已结项，原提示词保留在 `docs@56abb57e` 的历史中。按[WD1 G4 审核与整合](../bootstrap/desktop-webdav-wd1-g4-20270101.md)核对单父提交 `99baf5cdd48b118177ee74fbbca600d22d303b8c`、树 `72530baefcd690f6fad3f08c0ee609f935557a07`、68 项变更、六行验收与升级回退边界。前序证据见[重开评审](../bootstrap/desktop-webdav-wd1-reopen-20261231.md)、[G1 复审](../bootstrap/desktop-webdav-wd1-g1-rework-20261231.md)、[G2 七批](../bootstrap/desktop-webdav-wd1-g2-20270101.md)和[G3 六项](../bootstrap/desktop-webdav-wd1-g3-20270101.md)。

WD1 保留的旧点抢发已在 [WD2](../bootstrap/desktop-webdav-wd2-review.md) 重新取证。原复现只作基线对照。

### WD2 执行提示词

WD2 已结项，原提示词见 `docs@df5d7e46` 历史。[复验与整合](../bootstrap/desktop-webdav-wd2-review.md)列出单父提交 `d20ac8b2c19f58931d4169b3dde5ede70e6f39d2`、树 `6ce453d87833d06b829d3bf92425c84c5be7af9c`、11 个文件、R1–R3、首败和未验范围。原会话与独立复验均确认，六组启动未抢发，重连检查完成前无发布写请求。

### WebDAV 与班务的共同执行条件

按页首约定，只使用当前大项的提示词。阅读[交接总表](../bootstrap/desktop-development-readiness-20261227.md)、[WebDAV 验收](../specs/desktop-webdav-continuity-acceptance.md)或[班务验收](../specs/desktop-classroom-acceptance.md)。原 OpenCode 只在获准的实现轮写逐个核定的源码、测试和迁移文件。Codex 逐关独立复核并维护交接记录。M1、WD6–8、M6 默认只取证。不能从提示词推导后续阶段授权。

### WD3 执行提示词

WD3 已结项，原提示词见 `docs@a9f4f062` 历史。[方案与确认](../bootstrap/desktop-webdav-wd3-g0-g1-review.md)和[退修、验收及交付](../bootstrap/desktop-webdav-wd3-review.md)记录了单父提交 `b8dbe0694ca481e6511bcbc3c562e416703565c8`、树 `94f2c2355cd1df278452f4b35faf6137ae259055`、29 个文件及未验范围。旧端撤出须用原头保护包保留旧点，另存新版独有编辑。

### WD4 执行提示词

WD4 已结项，原提示词见 `docs@4c5e413d` 历史。[独立复验与整合](../bootstrap/desktop-webdav-wd4-review.md)记录单父提交 `f8a32b266793e39cd722261e205cb83d3fa74418`、树 `0ec584aae5f6a20fe656f2f54b01666316d3a23b`、21 个文件、首败与复验。撤出界面仍须保留账本、原本机编辑及关闭保护。下一项须重新核对候选与确认条件。

### WD5 执行提示词

WD5 已结项，原提示词见 `docs@945c6ebd` 历史。[复验与整合](../bootstrap/desktop-webdav-wd5-review.md)记录单父提交 `6823bf65c8bf0560bf921311ec98691f16e23577`、树 `1a8800ae53b62a034b0e1d8fd6fc630279993d8a`、17 个文件、首败、退修及未验范围。重开后第一次新保存仍须标为未上传。已安装的资料不得因记账异常而重复安装。

### WD6 执行提示词

本轮取证已结束，原提示词见 `docs@254ad8aa` 历史。[G4 结论](../bootstrap/desktop-webdav-wd6-review.md)与[逐格证据](../bootstrap/desktop-webdav-wd6-matrix.md)保留已验、首败和未验范围。以下为建议的下一项，须另行安排实施，未启动。

1. R1 由原 OpenCode 在获准的 WD1 测试范围内分开核对无显式事务拒写与两条具名 CHECK。用已支持的写事务验证数据库约束，保留业务守卫。
2. R2 由原 OpenCode 按 WD5 与 WD4 边界处理恢复后读取失败。不得继续以旧档身份就绪。重读失败、关闭、再试、迟答、重开、待核阻断与首次新编辑要有反例，不能重复安装。
3. 实施轮先核父、树和文件责任，逐关复验。新候选按[运行单](../specs/desktop-webdav-wd6-wd8-runbook.md)重新固定 G0、G1，再做 G2、G3 的 6.1–6.6 和 G4 交接。同一新树上核对旧链、升级、凭据、三层套件、WD0–5 及连续故障。不得沿用本轮结果直接签收或进入 WD7。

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

两台 Windows 电脑之间的 WebDAV 接续仍有 WD6 待重验、WD7 和 WD8 待验，共 [11 个验收主编号](../specs/desktop-webdav-continuity-acceptance.md)，不能按编号折算工期。各项操作见 [WD4–5 运行单](../specs/desktop-webdav-wd4-wd5-runbook.md)和 [WD6–8 运行单](../specs/desktop-webdav-wd6-wd8-runbook.md)。班务另排，未接入时 6.6 记录排除范围。

| 大项 | 本项交付 | 验收编号 |
| --- | --- | --- |
| [WD6 合成联验](#wd6-执行提示词) | 先处理 R1、R2，再按同一新候选重验各模块、旧版兼容和恢复 | 6.1–6.6 |
| [WD7 双机验收](#wd7-执行提示词) | 两台 Windows 实机交换角色，分别记录双方恢复和教师独立操作结果 | 7.1–7.3 |
| [WD8 交付审核](#wd8-执行提示词) | 核对实际制品的升级和回退证据，列出发行阻断项，另提发行决定 | 8.1–8.2 |

**把常用预览版一步升级列为 WD8 的验收目标。** [版本记录](../bootstrap/branch-review-20261222.md)中，`1.0.4-test.20261222v1` 和正式版 `1.0.4` 同源于 `b512c48`，制品分开。[应用更新](../specs/desktop-application-update.md)按已装完整版本与所选检查渠道判定。12 月 12 日 v1、v2 及 13、15、20、22 日的 1.0.4 预览源码均以 0030 为库头。WD1 已验证 0029 和 0030 到 0031，WD3 已验证 0029、0030、0031 到 0032 的合成迁移，实际发行包能否直升仍待验证。

WD8 按实际在用的预览版、随装更新助手和正式版分别列支持表。优先验证 12 月 20 日、22 日预览和正式版 1.0.4 直达新候选，不预设必须逐版安装。核对更高版本、渠道、签名清单 `supported_source_revisions` 包含完整来源修订号、目标库头与实际程序一致。在隔离安装根验证更新交接、迁移前保护点、冷开、旧稿和照片、设置、失败恢复。旧更新记录待核时保留现场，按[历史更新复验](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-feedback-20261219-review.md)另测同渠道签名完整安装包的覆盖安装路径。

两机升级前各保存并验证旧端可读的完整备份。不同版本期间暂停向同一目录发布。按[升级与回退步骤](../specs/desktop-pre-upgrade-protection.md#两台电脑的升级和回退)保留新版独有编辑，旧端只能在独立副本恢复匹配旧点，不能直接打开较新头。WD8 通过后再提请发行决定。

### 专项队列

WebDAV 与班务已有方案和验收标准。学期资料中心已完成模板整理与产品设计，列入后续专项。不得用 P2、P3 归档源码或提示词开启实施，也不接管黑客松工作区的在途修复。

| 优先次序 | 入口 | 下一步与交付 |
| --- | --- | --- |
| 1　WebDAV | [WD0–WD8 实施方案](../specs/desktop-webdav-continuity.md) · [验收标准](../specs/desktop-webdav-continuity-acceptance.md) | LC、UP、WD1、WD2、WD3、WD4、WD5 已合入 dev。余项按 WD6 → WD7 → WD8 逐项交接 |
| 2　幼见明天 | [班务合同和表格范围](../modules/desktop-classroom.md) · [M0–M6 实施方案](../specs/desktop-classroom-implementation.md) · [验收标准](../specs/desktop-classroom-acceptance.md) | M0 文档完成。M1 等第十轮交付及冻结，独立复验 R10-01–17 和 A0。M2 前单列私密资料备份、园方规则、正式模板与迁移范围。禁止带入演示库和访客服务 |
| 3　学期资料中心 | [S1–S8 开发计划与验收](../specs/semester-materials-roadmap.md) · [138 份模板与清单](../templates/semester-materials/README.md) · [三项试填](../specs/semester-materials-child-trial.md) | 尚未启动。先复用班务名册、关联观察和倾听、积累随手记，再依次实现班03 期中测评、班01 评估手册、班25 个体档案、交接合册和可选 AI 辅助 |

学期资料的首批目标是从系统内填写到按幼儿导出 Word，保留按项目合册。每项分别选 5 人。两位教师同班定稿互读、各自选人及在线交接已列为[产品需求](../specs/semester-materials-teacher-reuse.md)。按 ADR 0008，新增在线能力待架构与权限范围确认后再实施。当前只入库空白文档和匿名设计资料，不导入真实成稿或调整客户端资源。

### 共同核查

- 先核实际 dev、nightly、拟实施分支、来源树、依赖和已有改动。WebDAV 与班务共享本机迁移、快照校验、恢复、工作台和状态提示。每个共用文件指定唯一责任，先合入的迁移确定新基线，后一项从新头接续。仅同一大项内互不影响的样例和只读评审可并行。
- 记录源码、合成测试、数据库状态、实际桌面、双机、模板实开和教师体验各自结论。两台逻辑根不能替代两台电脑，演示预览不能替代正式表格。原始首败和未验限制必须保留。
- 当前仍使用 Windows 教师客户端与 WebDAV 完整快照。尚未验证自动接续或班务接入。旧客户端兼容和已有教师问题独立维护。
