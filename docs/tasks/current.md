# 当前任务

## 统一教师端 P1 · 恢复前保护副本的验证目录

2026-12-23 · **待派发** · [上轮验收](../bootstrap/unified-desktop-web-p1-review.md#p1-path-01-windows-长路径备份复验) · [P1 详细计划](../specs/unified-desktop-web-p1.md) · [验收标准](../specs/unified-desktop-web-acceptance.md) · [分支职责](../bootstrap/branch-review-20261222.md#开发线更名与在研线启用)

恢复成功后，目标的 `backup-work` 还留有一份保护包的解压内容，包含数据库。短路径也能复现。下一轮先处理 `RestoreCore.install` 新建的这一份临时材料。保护包本身须完整保留，历史目录不纳入自动清理。

### P1-PROTECT-01 开工单

收到本轮实施指令后，Codex 将下表实值、当前运行单和相应的完整提示词分别交给两个原生会话。先核双方开工回报，再放行原版复现。只经 Codex 交换脱敏摘要。

| 字段 | 冻结值与方法 |
| --- | --- |
| 来源 | R 取开工时 `git rev-parse refs/heads/docs`，按 `git show <R>:docs/tasks/current.md` 读规则。S 取 `git rev-parse refs/heads/dev`，对照 B `b512c48c29862e89d3bae6ebd0745323f153b0d4`。记录分支、工作树、版本锁、已有差量和受影响的重放。禁用 docs 旧源码 |
| 分支 | 从实际 S 新建 `fix/restore-protection-cleanup`，同名先核，不覆盖。核 `fix/reset-anonymous-shares` 的 kgfxr1 清单 `7813f3bd5332560d` 和 `fix/backup-long-path` 的 kgfxp1 清单 `6d51a917106f084a`，不携入未提交差量。明确 S 已包含哪些修复。双方停写后由 Codex 冻结路径、文件摘要及完整树内容，分发三份独立副本 |
| 环境 | Windows 11 x64、CPython 3.14.10 标准 GIL，按 S 核锁。各分 OC、CC、V 仓外绝对新根，核祖先、链接、边界及旧根。每次用不存在的子根，合成配置、凭据、档案、缓存、包、目标、哨兵分开。清继承配置，设 APP_DISABLE_DOTENV=1、PYTHONDONTWRITEBYTECODE=1。预验主进程以及继承和重设 PYTHONPATH 的子进程守卫，禁外联，仅放行测试必需的回环和专属域内的权限及联接测试 |
| 样本 | 取 S 的倾听完整包原节点、`test_restore_core.py`、`test_restore_crash_recovery.py` 及 A5 合成定义。固定建档顺序、图像参数和输入摘要。各自新建短根，目标分别为空和已有不同档案。保留既有合法保护包、其他操作的验证目录与域外合成哨兵。记录真实路径长度，文档只写相对代号和摘要 |
| 会话 | 固定 DeepSeek V4.1 Flash max。OpenCode 使用 `opencode-go/deepseek-v4.1-flash#max`，Command Code 使用 `deepseek/deepseek-v4.1-flash --effort max`。各报原生会话身份、R/S/B、差量、新根、工具与锁、守卫和未提供项。按 AGENTS 使用 codebase-memory，核覆盖，缺边或过期处以实际源码和运行补证 |

### 写入范围

| 责任人 | 允许写入及交付 |
| --- | --- |
| OpenCode（OC） | 只写 `backend/app/local/restore_service.py` 的必要改动和本人仓外新根。核实保护包的核验结果由谁持有，最小修复，负责故障注入、A5 与整体回归 |
| Command Code（CC） | 只写 `backend/tests/local/test_restore_core.py`，崩溃边界确需新增断言时可写 `backend/tests/local/test_restore_crash_recovery.py`，以及本人仓外新根。负责先红后绿与失败保护 |
| Codex | 核定来源，监督交接，审核差量，在 V 独立复验，维护 docs 结果和唯一入口。若实际阻塞落在其他文件，先交首败、调用链和理由，停该处写入，按当轮授权核定 |

### 验收次序

1. **区分持有者。** 从原版独立复现。对目标的创建前、preview、prepare、install 保护阶段、切换、reopen 和全新进程冷开分段记身份与增量。独立调用 verify 的测试必须释放自身结果。核对新残留与保护包载荷、数据库、访问权限及创建调用。严禁用全目录为空代替所有权判断。
2. **先交失败证据。** CC 证明成功恢复也有新残留，另设不执行 install 的正常对照。覆盖核验后取消、宿主拒绝、清理异常和已有目录不变。Codex 确认测试在原实现因预期缺陷失败后才放行 OC。不得改断言、扩跳过、依赖随机目录名或依靠进程退出清场。
3. **释放边界。** 核清 `capture_maintenance_protection → verify → protection_ready` 的所有权。保留日志需要的版本、摘要和快照信息。调用既有按身份释放接口，确保切换前处理完本次核验产生的临时材料。释放失败须可见，拒绝不安全切换，保留首错、现场、旧档案和可用保护包。验证取消、忙、核验失败、日志失败、清理失败和重入。禁止通配删除、扫旧目录、跟随联接或放松 DACL、租约、目录身份和重解析点检查。
4. **重开及故障。** 在三份同一候选上核对完整恢复、核验并释放、原包与保护包各自恢复到空目标、冷开后版本指针、历史、图片、库头、完整性和外键。验证旧档案可恢复、外部哨兵与无关目录不变。强制退出与正常异常分开，逐个记录崩溃点的现场、重启选择和可恢复性。不可将进程被终止后的遗留自动纳入本轮删除。
5. **组合与独立复验。** OC 跑 T1、可隔离的 T2、A5 完整包和旧增量链，重点核恢复核心、崩溃恢复和周备份。CC 跑新增节点及两文件原有用例。Codex 独立跑短根、非空目标、异常拒绝、保护包反向恢复和新进程冷开。若 S 未含长路径修复，单列同源 T1 的历史长路径失败，保留原始长根和短根对照。若已含，须重放短根及 259、260、261、263 四档。T2 仍用私有索引与核锁 Pillow，未提供包、安装工具链或无法隔离的节点单列。保留定时成功点、取消线程和联接解码三项跟踪。观察导出与更新测试的联接警告另开调查，分别核对原始输出和解码环境，不改调度与更新逻辑。
6. **收口。** E1–E4 包含来源、精确命令与节点、起止、退出值、双流、首败、差量、各阶段身份与摘要、故障证据、残余和未验。确认只释放本次拥有的核验材料且没有错误切换或数据损失后才验收。任一越界、未知变化立即停该项并保护现场。P1 总出口、Linux 锁、前轮修复整合和桌面时序另判。无当轮授权不提交源码、合并、推送、部署或发布。后续源码 Git 由指定原会话按路径、blob、parent、tree 门槛执行，整合后另验。

## OpenCode 执行提示词

```text
你是 P1-PROTECT-01 唯一 OpenCode 原生会话 OC，固定 DeepSeek V4.1 Flash max，不 fork、不派子代理。收到本轮实施授权及冻结单后，先读工作树 AGENTS.md 和 git show <R>:AGENTS.md、git show <R>:docs/tasks/current.md，阅读本页链接的长路径复验、P1 详细计划及验收标准。按本页开工单报身份、R/S/B、分支和工作树、差量、根、版本锁、输入、守卫与未验。按 codebase-memory 核覆盖并读实际源码。
只在本人仓外新根重放 S。区分测试自身、preview、prepare、install 和保护包各次核验的持有者。核对保护包与临时解压内容，记录成功和各类拒绝、崩溃、重开路径。等 Codex 核完 CC 原版失败证据再改 backend/app/local/restore_service.py。仅处理本次保护核验结果的所有权和安全释放，保留日志元数据、保护包、旧档案和现有失败语义。禁止盲删、扫旧目录、放宽权限或隐藏清理失败。需要额外文件先交证据并停该处。
停写后等 Codex 冻结，在独立候选副本完成本页故障注入、双向恢复与冷开、T1、可隔离的 T2、A5，按 E1–E4 交差量、命令、首败、退出、双流、证据索引和未验。不得改测试、用真实档案或凭据、连接外部服务、真 AI、WebDAV、安装、构建、签名、运行受阻程序、提交或推送。
```

## Command Code 执行提示词

```text
你是 P1-PROTECT-01 唯一 Command Code 原生会话 CC，固定 DeepSeek V4.1 Flash max，不 fork、不派子代理。收到本轮实施授权及冻结单后，先读工作树 AGENTS.md 和 git show <R>:AGENTS.md、git show <R>:docs/tasks/current.md，阅读本页链接的长路径复验、P1 详细计划及验收标准。按开工单核来源、候选、独立新根和子进程守卫并回报。按 codebase-memory 核覆盖并读实际源码。
先在本人 S 实测。只写 backend/tests/local/test_restore_core.py，崩溃边界确需新增断言时可写同目录 test_restore_crash_recovery.py，另可写本人仓外新根。用短根在原版证明 install 后新增保护核验残留，排除测试自身持有与 preview 的影响，提供正常对照。分别检查成功、取消、拒绝、清理异常及恢复后的历史、保护包、其他操作目录和域外哨兵。测行为和身份，保持原断言，不改实现、不扩跳过、不硬编码机器目录。交首败及证据并停写。
等 Codex 冻结后在本人候选副本跑新增节点和两文件原用例，保留每次独立现场、执行命令、双流和退出值，按 E1–E4 汇总差量、重开、保护证据和未验。禁真实档案、凭据、外联、真 AI、WebDAV、安装、构建、签名、受阻程序、提交和推送。
```
