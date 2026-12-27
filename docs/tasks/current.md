# 当前任务

## 2026-12-27　Windows C/S 与 WebDAV 跨电脑接续

[ADR 0008](../adr/0008-windows-local-first-and-webdav.md) 已确定当前方向。P1 六组修复在 `dev@706dd3a`，P2、P3 的 [F41 源码与十轮验收](../bootstrap/unified-desktop-web-archive-20261227.md) 已归档。原 P4-01 未启动，统一教师端的运行单、双会话提示词和后续分期不再执行。既有在线协作保持兼容，暂停新增。正式版的日计划、周计划和其余桌面模块继续接受教师反馈。

### 已完成 A01–A06

- A01、A02 以固定 S 和两份累计包核对 90 项变更，独立分支封存，重建并核验 1,307 项。
- A03 十轮索引逐项复读，独立保存受限证据、Git Bundle、原文档快照和中断清单。原现场保留。
- A04 新增 ADR 0008，标注 ADR 0007 和旧方案历史范围。
- A05 按开发线定点补齐日周计划、协作、[WebDAV](../specs/desktop-webdav-and-online-feedback.md)、[备份恢复](../specs/desktop-backup-restore.md)、[12 月 13 日完整包](../bootstrap/desktop-feedback-20261213-review.md)及[12 月 21 日周稿校验](../bootstrap/desktop-feedback-20261221-review.md)。其他历史报告按来源提交查阅。
- A06 本页为唯一当前入口。旧单由 Git 历史保留。该阶段未启动业务实现、迁移、真 AI、真实 WebDAV、构建、部署或发行。

归档分支 `archive/unified-desktop-web-20261227@5eff97e` 和档案调整 `docs@dd148e5` 已推送并按远端完整提交号复核。归档只供查阅。

### WD0 核查结论

[六组接续复现与旧读端核查](../bootstrap/desktop-webdav-wd0-review.md)已完成。A 补跑可把旧周稿发成列表首项，原 P1 仍可找回。双方修改的保护包和 P1 已在独立合成根恢复冷开。旧读端拒绝未知清单字段和未知库头。[业务写入清单](../bootstrap/desktop-webdav-wd0-write-inventory.md)列出 226 个方法与路径组合、48 个桥方法、73 张实表和后台入口。此轮限合成验证和文档，未改业务代码，无实际双机、教师或发行结论。

### 下一阶段 WD1

先读[详细运行单](../specs/desktop-webdav-wd1-runbook.md)和[验收 1.1–1.6](../specs/desktop-webdav-continuity-acceptance.md)。目标是准确反映本机已保存修改与当前 WebDAV 目标确认覆盖的位置。WD1 尚未启动。启动前置检查归 WD2，不能在 WD1 结束后宣称已消除旧点抢发。

#### 原 OpenCode 执行提示词（后续获授权后使用）

~~~text
你是本轮 WD1 唯一源码、迁移及测试写入者。先核当轮授权和实际工作树，读取 docs 分支的 AGENTS.md、docs/tasks/current.md、docs/adr/0008-windows-local-first-and-webdav.md、docs/bootstrap/desktop-webdav-wd0-review.md、docs/bootstrap/desktop-webdav-wd0-write-inventory.md、docs/specs/desktop-webdav-wd1-runbook.md、docs/specs/desktop-webdav-continuity.md 和 docs/specs/desktop-webdav-continuity-acceptance.md。仅执行 WD1，不接管其他在途工作，不 fork 或另派代理，不在 docs 工作树实现。

首报为 G0。给出实际 dev、nightly、main、docs、实施副本完整提交和树、来源差异、已有改动、迁移头、锁依赖、拟改逐文件路径及 blob、新文件、合成根、守卫自测和回滚点。以含 P1 的 dev@706dd3a572d4b1acd4b60b6b9ed560d63d225af6 对照，禁止拿较早的 nightly 或 F41 作起点。保留不属于你的改动。

G1 逐项提交写入清单差集、73 表及资源的计数判定、同事务证明方案、设备与目标隔离、冻结与记账状态转移、新旧包兼容及回退实证。先解决未知库头会被旧客户端拒绝的问题。任何新迁移、包格式或通信决定按运行单审查，不自行扩展。未获对应授权时交只读核查和缺口。

在确认的范围内按 G2 的 01–07 顺序串行实施。各批只写逐文件核定范围，交实际变更、首败与复验。修改位置与业务同事务，设备记账独立。冻结 N 后本机又保存到 N+1，确认 N 只能记到 N。迟到、异档、换目标、未核实和失败均不得误清。禁止用 WAL、时间、列表首项或计划成功推断一致。保持 P1 调度锁、修订检查、旧链恢复、教师手工路径及离开保护。

G3 每条 1.1–1.6 按前置、操作、预期、实得、证据路径及摘要、判定、未验、退修号交表。重放 WD0 六组和第三点插入。分别交来源、自动化、数据、请求、交互证据。遇到资料损失、漏记或虚报立即停止相关操作，保全首败，在新根复验。只用回环隔离服务与合成档案、凭据和图片。禁 dotenv、外联、真实密钥、真 AI、真实 WebDAV、构建、发布和系统时间修改。

G4 交文件清单、逐个 blob、候选树、父提交、回退与 WD2 遗留，等 Codex 独立复核。未经本轮明确授权不提交、合并、推送源码或进入 WD2。不改 main、docs、归档和发布设置。
~~~

#### Codex 独立复核提示词

~~~text
按 docs/specs/desktop-webdav-wd1-runbook.md 的 G0–G4 审核唯一实施者的逐批交付。先锁定实际文件与来源，复核入口和表差集，关注非 ORM、后台、任务和资源。验证兼容取舍与批准范围。只在全新隔离副本运行，独立核对 1.1–1.6 的事务前后值、冻结包、原始请求、迟到结果和冷开，保留失败。按 E1–E4 分列通过、失败、未验，不用替身代替真机。逐项核白名单、父、树、blob 和工作树差异，给出退修或交接结论。维护正式文档，不接管业务代码和测试实现，不自动释放下一阶段权限。
~~~

### 专项队列

两个专项均已编制方案和验收标准。以下保留后续顺序和跨专项边界。不得用 P2、P3 归档源码或提示词开启实施，也不接管黑客松工作区的在途修复。

| 优先次序 | 入口 | 下一步与交付 |
| --- | --- | --- |
| 1　WebDAV | [WD0–WD8 实施方案](../specs/desktop-webdav-continuity.md) · [验收标准](../specs/desktop-webdav-continuity-acceptance.md) | WD0 单机合成核查完成。WD1 先核兼容与本机修改，随后 WD2 检查启动顺序，WD3 保护双方资料 |
| 2　幼见明天 | [班务合同和表格范围](../modules/desktop-classroom.md) · [M0–M6 实施方案](../specs/desktop-classroom-implementation.md) · [验收标准](../specs/desktop-classroom-acceptance.md) | M0 文档完成。M1 等第十轮交付及冻结，独立复验 R10-01–17 和 A0。M2 前单列私密资料备份、园方规则、正式模板与迁移范围。禁止带入演示库和访客服务 |

### 共同核查

- 先核实际 dev、nightly、拟实施分支、来源树、依赖和已有改动。WebDAV 与班务共享本机迁移、快照校验、恢复、工作台和状态提示。每个共用文件指定唯一责任，先合入的迁移确定新基线，后一项从新头接续。独立样例和只读评审可并行。
- 记录源码、合成测试、数据库状态、实际桌面、双机、模板实开和教师体验各自结论。两台逻辑根不能替代两台电脑，演示预览不能替代正式表格。原始首败和未验限制必须保留。
- 当前仍使用 Windows 教师客户端与 WebDAV 完整快照。尚未验证自动接续或班务接入。旧客户端兼容和已有教师问题独立维护。
