# 当前任务

## 2026-12-27　Windows C/S 与 WebDAV 跨电脑接续

[ADR 0008](../adr/0008-windows-local-first-and-webdav.md) 已确定当前方向。P1 六组修复在 `dev@706dd3a`，P2、P3 的 [F41 源码与十轮验收](../bootstrap/unified-desktop-web-archive-20261227.md) 已归档。原 P4-01 未启动，统一教师端的运行单、双会话提示词和后续分期不再执行。既有在线协作保持兼容，暂停新增。正式版的日计划、周计划和其余桌面模块继续接受教师反馈。

### 本轮 A01–A06

- A01、A02 以固定 S 和两份累计包核对 90 项变更，独立分支封存，重建并核验 1,307 项。
- A03 十轮索引逐项复读，独立保存受限证据、Git Bundle、原文档快照和中断清单。原现场保留。
- A04 新增 ADR 0008，标注 ADR 0007 和旧方案历史范围。
- A05 按开发线定点补齐日周计划、协作、[WebDAV](../specs/desktop-webdav-and-online-feedback.md)、[备份恢复](../specs/desktop-backup-restore.md)、[12 月 13 日完整包](../bootstrap/desktop-feedback-20261213-review.md)及[12 月 21 日周稿校验](../bootstrap/desktop-feedback-20261221-review.md)。其他历史报告按来源提交查阅。
- A06 本页为唯一当前入口。旧单由 Git 历史保留。此次不启动业务实现、迁移、真 AI、真实 WebDAV、构建、部署或发行。

归档分支 `archive/unified-desktop-web-20261227@5eff97e` 和档案调整 `docs@dd148e5` 已推送并按远端完整提交号复核。归档只供查阅。

### 专项队列

两个专项均已编制方案和验收标准。此次止于文档，以下为下次获授权后的执行顺序。不得用 P2、P3 归档源码或提示词开启实施，也不接管黑客松工作区的在途修复。

| 优先次序 | 入口 | 下一步与交付 |
| --- | --- | --- |
| 1　WebDAV | [WD0–WD8 实施方案](../specs/desktop-webdav-continuity.md) · [验收标准](../specs/desktop-webdav-continuity-acceptance.md) | WD0 先在受控合成环境重现办公室旧资料定时补跑。交 A/B 时间线、传输次序、状态对照、实际写入清单、旧包兼容与未验范围。再审 WD1–WD3 的修改记录、启动顺序和冲突保护 |
| 2　幼见明天 | [班务合同和表格范围](../modules/desktop-classroom.md) · [M0–M6 实施方案](../specs/desktop-classroom-implementation.md) · [验收标准](../specs/desktop-classroom-acceptance.md) | M0 文档完成。M1 等第十轮交付及冻结，独立复验 R10-01–17 和 A0。M2 前单列私密资料备份、园方规则、正式模板与迁移范围。禁止带入演示库和访客服务 |

### 共同核查

- 先核实际 dev、nightly、拟实施分支、来源树、依赖和已有改动。WebDAV 与班务共享本机迁移、快照校验、恢复、工作台和状态提示。每个共用文件指定唯一责任，先合入的迁移确定新基线，后一项从新头接续。独立样例和只读评审可并行。
- 记录源码、合成测试、数据库状态、实际桌面、双机、模板实开和教师体验各自结论。两台逻辑根不能替代两台电脑，演示预览不能替代正式表格。原始首败和未验限制必须保留。
- 当前仍使用 Windows 教师客户端与 WebDAV 完整快照。尚未验证自动接续或班务接入。旧客户端兼容和已有教师问题独立维护。
