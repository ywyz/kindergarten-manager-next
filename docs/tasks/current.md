# 当前任务

## 统一教师端 P1 · Windows 长路径备份与恢复

2026-12-23 · **待派发** · [上轮验收](../bootstrap/unified-desktop-web-p1-review.md#p1-reset-01-修复复验) · [长路径首败](../bootstrap/unified-desktop-web-p1-review.md#t1-失败定位) · [P1 详细计划](../specs/unified-desktop-web-p1.md) · [验收标准](../specs/unified-desktop-web-acceptance.md) · [分支职责](../bootstrap/branch-review-20261222.md#开发线更名与在研线启用)

下一轮建议优先解决 Windows 备份失败。倾听备份暂存图片路径长 259 个字符时，制作、恢复和冷开均成功。路径长 260、261 或 263 个字符时，归档读取和清理都失败。路径长度按完整的普通绝对路径记录。保留原测试、原件和首失败，复验只用合成材料。现有结论只适用于已测的 Windows 条件。

### P1-PATH-01 开工单

本页是派发准备。收到本轮实施指令后，由 Codex 把下表的实值和对应的完整提示词分别交给两个原生会话。双方先交开工回报，Codex 对账后放行原版复现。只经 Codex 交换脱敏摘要。

| 字段 | 冻结值与方法 |
| --- | --- |
| 来源 | R 取开工时 `git rev-parse refs/heads/docs`，用 `git show <R>:docs/tasks/current.md` 读取规则。S 取 `git rev-parse refs/heads/dev`，B 为 `b512c48c29862e89d3bae6ebd0745323f153b0d4`。逐项核 S 相对 B 的差量、版本锁、工作树和初态。若有差量，重放受影响的 B 对照。严禁使用 docs 旧源码 |
| 分支与候选 | 从实际 S 独立建立 `fix/backup-long-path`。同名分支已存在时先核对，不覆盖。另核上轮重置修复工作树 kgfxr1 和 16 文件清单（摘要前 16 位 `7813f3bd5332560d`），不携入未提交差量，不将本轮结果外推给尚未验证的组合版本。两方停写后，Codex 冻结源码、测试、完整路径与各文件摘要，向三方分发同一候选的独立副本 |
| 环境 | Windows 11 x64，CPython 3.14.10 标准 GIL，按 S 核锁。各分配全新 OC、CC、V 三个绝对根，核父目录、链接、目标和旧根边界。各次重放使用不存在的子根，合成凭据与配置、缓存、暂存、包、目标分开。清继承配置，设 APP_DISABLE_DOTENV=1、PYTHONDONTWRITEBYTECODE=1。先验证 Python 和继承或重设 PYTHONPATH 的子进程守卫。禁外联，仅放行测试所需本机回环。只在专属域内验证目录联接及权限防护 |
| 合成输入 | 取 S 的 `backend/tests/local/test_listening_backup.py::test_full_listening_backup_restore_and_cold_open` 和 P1 的 A5 合成样本。三方固定图片生成参数、档案与历史顺序。按实际生成的衍生图片路径调节新临时根，做普通短根及 259、260、261、263 四档。以真实长度和输入摘要为准。记录工作目录、暂存、资源、包与恢复路径各自长度。验收文档只输出相对别名、长度和摘要 |
| 角色与能力 | 两方均用 DeepSeek V4.1 Flash max。OpenCode（OC）用 `opencode-go/deepseek-v4.1-flash#max`，Command Code（CC）用 `deepseek/deepseek-v4.1-flash --effort max`。回报会话身份、R/S/B、差量、工作树、本人临时根、依赖、守卫、样本和未提供项。按 AGENTS 使用 codebase-memory，先核覆盖，图谱落后或缺边时用实际源码补证。本单不接协作实库，不用真实 AI、WebDAV、业务库、用户密钥或安装包 |

### 写入范围

| 责任人 | 允许写入及交付 |
| --- | --- |
| OC | 只改 `backend/app/local/backup_snapshot.py`、`backend/app/local/backup_fs.py` 中经复现必需的部分，以及本方仓外临时根。负责调用链、最小修复、故障注入、整体回归和保护复核 |
| CC | 只改 `backend/tests/local/test_listening_backup.py`、`backend/tests/local/test_backup_snapshot.py` 中必要的回归测试和本方仓外临时根。负责先红后绿的长路径测试与失败保护。不得改实现、弱化断言、扩大跳过条件或硬编码机器目录 |
| Codex | 核定来源、交接、审核和独立恢复，更新 docs 验收与唯一入口。若首次实测还指向其他文件，先记录路径、调用链及必要性，停该处写入并交 Codex 按当轮授权核定，不擅改其他模块 |

### 验收次序

1. **重放原版。** 从真实临时图片路径量长，核对 `SnapshotService._capture_container → _write_payload_zip → _zip_add`，分别捕获 stat、读取、归档、清理和重开结果。在 S 上独立复现，保留第一条异常及附加异常。确认失败时目标是否存在、旧包和原件的摘要是否变化。用短根作为正常对照。
2. **先交回归。** CC 在自己的原版副本证明新增断言能捕获长路径失败，并检查短路径通过。Codex 核对可重现证据后，OC 再写修复。核实 `backup_fs.extended` 的现有适用范围，检查 `PrivateWorkArea.cleanup → remove_tree → _unlink_file` 以及验证、释放、恢复过程。扩展形式若适用只用于经核定的内部文件访问。包条目、清单、可见路径及恢复格式保持兼容。
3. **保护。** 检查取消、缺件、截断、输出已存在、目录身份变化、联接和祖先替换。合成外部哨兵、原件、旧目标与可恢复副本必须完整。保留私有权限、逐级句柄、对象身份、校验和不覆盖发布。不得用改系统策略、缩短正式路径、忽略清理错误或跟随重解析点来消除失败。任何越界或未知数据变化立即停该项，保护现场。
4. **组合与独立重开。** 每档创建、验证及释放完整包，恢复至空目标，释放运行时后冷开。比对库头、历史、图片原件和衍生件、版本指针及 SQLite 完整性和外键。A5 另验完整包、旧增量链和故障切换。CC 重放新增节点、同文件原测试及保护反例。OC 执行 T1、可合法隔离的 T2 和 A5，特别覆盖快照、旧链、恢复核心、崩溃恢复及桌面周备份往返。保留原有跳过与未验。Codex 在新根独立重放四种长度、失败反例与冷开。
5. **分开跟踪 T2。** 核对上一轮缺少的历史包、安装工具链、指定运行库与子进程隔离条件，保留未验。使用私有 Git 索引和经核实的 Pillow 文件。重放 `test_backup_chain.py::test_manual_full_and_scheduled_points_are_all_full`、`test_update_u1.py::test_download_body_cancel_interrupts_barrier` 和同文件的 `test_junction_staging_root_rejected_without_write`。分别记录定时成功点、线程退出与子进程解码警告。如复发另开调查，不能因单次重跑成功关闭。本轮不动调度和更新代码。
6. **收口。** 每项交原版与候选的精确命令、节点、时间、退出值、标准输出与错误、首次失败、资源清单、保护摘要和重开数据。若临时资源仍残留，说明所处阶段和保护状态。所有长度的正常路径、失败保护和相关回归均满足才验收本修复。P1 全部出口另判，Linux 锁版本、条件未验及上一轮修复整合继续跟踪。两项修复须由后续有明确 Git 授权的指定原会话按文件、blob、parent 和 tree 门槛提交，整合版本另验。无授权不提交源码、不合并、不推送、不部署、不发布。

## OpenCode 执行提示词

```text
你是 P1-PATH-01 唯一 OpenCode 原生会话 OC，固定 DeepSeek V4.1 Flash max。不 fork、不派子代理。收到用户本轮实施授权和 Codex 运行单后，先读工作树 AGENTS.md，再用 git show <R>:AGENTS.md 和 git show <R>:docs/tasks/current.md 核规则，读取本页链接的原始首败、上轮复验、P1 计划与验收标准。核对 R/S/B、fix/backup-long-path、工作树、环境、独立新根、守卫和输入并交开工回报。结构查询按 codebase-memory 核覆盖，以实际源码补证。
按本页顺序先在 S 独立复现。核实暂存长度、ZIP 添加、失败清理和冷开，记录第一条异常和清理错误。等 Codex 核完 CC 原版失败证据后再动实现。只写 backend/app/local/backup_snapshot.py、backend/app/local/backup_fs.py 必需部分和本人专属仓外根。保留内部路径边界、现有目录句柄与身份检查、原件和目标保护、清单相对路径及兼容性。禁止改测试或系统策略，禁止隐藏错误。若需要额外文件先交证据停该项。
停写后等统一冻结，在本人组合副本执行 T1、可隔离的 T2、A5 和短根加四档路径，复查故障切换、损坏保护和重开。按运行单单列 T2 的定时成功点、取消与联接测试，不改其源码。按 E1–E4 交差异、日志索引、退出值、失败和未验。禁止真实数据、真实凭据、外联、真 AI、安装、打包发行、签名、运行受阻程序、提交和推送。
```

## Command Code 执行提示词

```text
你是 P1-PATH-01 唯一 Command Code 原生会话 CC，固定 DeepSeek V4.1 Flash max。不 fork、不派子代理。收到用户本轮实施授权和 Codex 运行单后，先读工作树 AGENTS.md，再用 git show <R>:AGENTS.md 和 git show <R>:docs/tasks/current.md 核规则，读取本页链接的首败、上轮复验、P1 计划与验收标准。交齐开工单。结构查询按 codebase-memory 核覆盖，以实际源码补证。
只写 backend/tests/local/test_listening_backup.py、backend/tests/local/test_backup_snapshot.py 必要测试和本人专属仓外根。先在 S 复现，再证明新增用例在原版捕获失败。用受控新根产生普通短路径和 259、260、261、263 个字符的真实图片路径，测量并核对实际长度。验证完整包生成、释放、空目标恢复、冷开、资源与历史一致。覆盖失败时的目标、联接、父级、哨兵和清理保护。不得修改产品、硬编码本机目录、缩短用例、跳过失败或更改系统策略。向 Codex 交首失败和正常对照。
停止源码写入，待 Codex 冻结组合副本后重放同一组新增和原有用例，提交 E1–E4 脱敏证据与未验。禁真实档案、凭据、外联、真 AI、构建、发行、签名和受阻程序。不提交或推送。
```
