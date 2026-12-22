# 当前任务

## 统一教师端 P1 补验与教师重置后的回执、读取修复

2026-12-22 · **待派发。** [上轮验收与三条复现路径](../bootstrap/unified-desktop-web-p1-review.md) · [P1 详细计划](../specs/unified-desktop-web-p1.md) · [验收标准](../specs/unified-desktop-web-acceptance.md) · [阶段方案](../specs/unified-desktop-web-implementation.md) · [ADR 0007](../adr/0007-unified-desktop-web-architecture.md)

教师重置后，同事查询或重放自己的操作不能再得到已重置教师的 ID。同班同事仍能查看和导出已确认的周计划，同园教师仍能查看匿名活动。保持其他教师的原操作、正文、版本、权限和重放能力。补齐 P1 缺口后再决定是否进入 P2。此页是下一轮唯一运行单，仅供派发准备。尚未实施、合并、推送或发行。

**优先级依据。** 旧教师标识仍能经同事回执返回，正常的匿名内容也读不到。这两类故障在同一重置操作后出现，先按同一份合成数据端到端复核。Windows 长路径备份有独立成因，按下文另开修复分支，保持 P1.2 阻塞。

### 开工单

由 Codex 先核[分支交接](../bootstrap/branch-review-20261222.md#开发线更名与在研线启用)，在用户下达本轮修复指令后填写下列动态字段。将同一张冻结单和对应的整段提示词分别交给 OC、CC。两人只经 Codex 交换脱敏样例。先在完全相同的 S 重现，再各改本人清单内的文件。组合验证前停止写入，核对候选文件摘要，以同一份组合候选的独立副本复验。

| 字段 | 派发值与核对方法 |
| --- | --- |
| 轮次与来源 | 轮次 P1-RESET-01。对照 B 为 `b512c48c29862e89d3bae6ebd0745323f153b0d4`。开工时 Codex 解析 `git rev-parse refs/heads/docs` 得完整 R（含本页），`git rev-parse refs/heads/dev` 得 S。两人收到相同 R、S、B、初态、差量和输入摘要。用 `git show <R>:<路径>` 读文档，不能用 docs 历史源码验证 |
| 分支 | 本轮获用户修复授权后，由 Codex 按分支职责核定从 S 建立的独立 `fix/reset-anonymous-shares` 工作树。已存在时先核来源与状态，不能覆盖。两人只写下表各自文件。main、dev、nightly、旧证据与现有未提交材料保持原状 |
| 环境 | Windows 11、锁定 CPython 3.14.10 x64 标准 GIL，Node 满足 S。Codex 交付经绝对路径、父级、链接检查的全新 OC、CC、V 根及 CC 独立 Linux 根。各自隔离用户目录、缓存、临时区、导出与凭据。守卫先验证 Python、Node、重设 PYTHONPATH 的子进程及 Linux，设置 APP_DISABLE_DOTENV=1、PYTHONDONTWRITEBYTECODE=1。默认断网，只放行合成回环及指定试验库 |
| 合成输入 | 复用 P1-F1 的业务代号、日期、时区和顺序，核对[上一轮摘要](../bootstrap/unified-desktop-web-p1-review.md#本轮冻结单及证据身份)。先由 Codex 从 P1-20261222-X 留样取 F1.txt，核对后各发只读副本。原件不可用时另定新摘要并列差异。各自生成新数据与 ID。追加 F1-RESET，A 确认 w2 并发布五栏活动，B 在重置前后重读，C 同园异班，D 异园同名班。B 发布一条正常活动，同页比较。另设一组，A 确认 v2，B 用新请求号确认同版本，再存 v3。A 重置后 B 用自己的原请求号查询与重放两种回执。A/B 本地不同档案。记录更名前确认、重置后原内容和当前班名 |
| 数据库 | 每个需要联调的代码版本，由 OC 和 Codex 分别准备三个专属库，MySQL 8.4 InnoDB 空库、0001–0015 现行库、独立事务库。空库套件止于 0014 的结论不可外推。只交别名，不传连接串。T4 首轮不设库，实库轮显式绑定 `KGM_COLLAB_TEST_EMPTY_DATABASE_URL` 和 `KGM_COLLAB_TEST_DATABASE_URL`，核对表数、库头和权限，禁止回退串库。CC 不接实库。新 SQLite 文件开外键。每次复跑，包括补录节点明细，都另建根和库 |
| 资源缺口 | 按 S 锁复核 Linux 的 pydantic、core、SQLAlchemy、FastAPI、Starlette 及配置依赖。T1 缺旧提示词原件。T2 的历史验证包、安装工具链、指定 WebView2 文件、子进程隔离和构建权限仍需分别记录。重放 T2 前核对 S 的 Git 元数据、私有索引和锁定 Pillow 插件及许可。核对现有资源，缺失时保留未验，不安装、不降级、不借用实际服务。复用已核 200 个 HKO 文件，KGM_CALENDAR_TZ_PROBE 不设置 |
| 开工回报 | 两个原生会话均使用 DeepSeek V4.1 Flash max。OC 使用 `opencode-go/deepseek-v4.1-flash#max`，CC 使用 `deepseek/deepseek-v4.1-flash --effort max`。逐项回报真实会话、完整 R/S/B、绝对工作树与本方新根、守卫、依赖、数据库别名或未提供项。缺开工信息只做静态核对。由 Codex 确认两方回报一致再放行对应操作 |

### 文件分工和验收顺序

| 责任人 | 唯一写入范围 |
| --- | --- |
| OpenCode（OC） | `backend/app/local/collaboration_proxy.py`、`backend/app/local/weekly_collaboration_export.py`、`backend/app/local/library_proxy.py`。`backend/tests/local/` 下的 `test_weekly_collaboration_proxy.py`、`test_weekly_collaboration_export.py`、`test_library_collaboration_proxy.py`。另含 `backend/app/collaboration/` 下的 `start_over.py`、`weekly_plan_service.py` 和 `backend/tests/collaboration/` 下的 `test_start_over.py`、`test_weekly_plan_sync.py`。负责重置事务、回执、代理、导出和后端回归 |
| Command Code（CC） | `frontend/src/d1/` 下的 `weekly-collaboration.ts`、`library.ts`、`d1.weekly-core.test.mjs`、`d1.weekly-ui.test.mjs`、`library.test.mjs`、`library-ui.test.mjs`。按需修改。`weekly.ts` 的本机确认人仍要求档案 ID，保持原状。负责前端兼容及 Linux 只读补验 |
| Codex | 监督、源码与测试审核、独立回放及 docs 记录。只在两方停写后冻结组合候选的基准提交、路径、文件摘要和测试输入，不用未改的 S 代表修复版。无用户另行授权不合入或推送 |

1. **先复现。** OC 在未改的 S 上用两组合成身份分别复现空署名造成的两处拒绝，以及同事回执返回旧教师 ID。CC 核对类型和既有界面行为。保留首失败与正常对照。回传脱敏字段名、空值、所用版本和错误码，不能交换可写目录。
2. **再修复。** 按 S 的协作合同清除两类回执中对已重置教师的引用，检查服务端实际存储、查询和同请求重放。桌面端仅新增对两个既有字段显式 null 的兼容，其他校验按原合同执行。重置后保留历史副本、确认版本及匿名标签，不能恢复教师身份，不能绕过代次、角色或对象校验。若实际缺陷需触及白名单外文件，报告路径和必要性，由 Codex 核定后再动该项。
3. **回执验收。** 核对确认回执顶层、保存回执中嵌套确认、重置与同事写入竞态、提交前回滚、跨园隔离和重复处理。新重置提交后，用独立连接核实 B 的两类回执中不再留有 A 的旧 ID。操作号、请求指纹、确认号、版本和内容不变。同请求重放不产生新历史，相同请求号换内容仍报冲突。另以合成副本验证旧回执的读取不会带回旧 ID。对存量 JSON 的清理单列影响范围、兼容次序和回滚建议，本轮不动已有库。
4. **分项验证。** OC 检查读周、确认详情、同请求重放、当前稿与历史确认、含本地补充的 Word、活动列表和详情。CC 核验正常和匿名混排、个人按钮、带入和原稿保留。双方覆盖缺字段、非法类型、跨班、跨园、迟到回执以及确认号或本地版本错配。C 不得访问甲班共享周，但能按同园规则读活动。D 两者均拒绝。
5. **组合复验。** 按 [P1 第五至七节](../specs/unified-desktop-web-p1.md)执行 T1–T4 和 A1–A6。核对 P1.3 缺口，Q 组按 S 差量和被影响范围决定重放。不能把旧身份计入新测试数。Codex 使用独立现行库和两份本机档案复现 F1-RESET，验证匿名后内容、冻结班名与确认版本相同，服务端不记录个人栏目，B 不得取得 A 的作者权。核对 L1–L3 实际导入的模块差集和屏障、首版及回滚证据。
6. **收口。** 两方交逐文件差异、测试节点、标准输出与标准错误、退出值、首失败、重开计数及未验。Codex 将结果追加到正式 P1 核查并替换本入口。三个出口均通过且受影响回归通过才建议 P2。P3 的旧重置删教师仍单独阻塞。源码提交只在后续明确门禁下由指定原会话处理。

### 退出条件与独立的备份缺陷

本单以三条故障在 S 上可复现、在同一组合候选上不再出现，且回执、快照与权限回归均通过为修复验收条件。逐项报告原版与候选的差异。旧回执若只在读取时遮蔽，必须单列存储残留和后续治理，不得宣称已清理。任一未解释的串园、错班、非本人写入、正文变化、自动重发或恢复损坏，立即停该项并保留首个现场。

Windows 备份问题单独跟踪为 `fix/backup-long-path`，**不在本单写入范围**。本单 T1 保留原测试并注明完整路径长度。后续由 OC 核 `backend/app/local/backup_snapshot.py`、暂存清理调用方和 `backend/tests/local/test_listening_backup.py`，Codex 复核。以[本轮失败定位](../bootstrap/unified-desktop-web-p1-review.md#t1-失败定位)的三种长度重放，核实暂存、压缩、清理、空目标恢复和冷开，另验失败时旧包、原件和越界防护。缩短临时目录只能作为对照。该问题及 T、L 组缺口未关闭前，重置修复即使通过也不进入 P2。

## OpenCode 执行提示词

```text
你是 P1-RESET-01 唯一 OpenCode 原生会话 OC，固定 DeepSeek V4.1 Flash max。不 fork、不派子代理、不接管在途工作。用户本轮授权和 Codex 冻结单到齐后执行。先读工作树 AGENTS.md，再用 git show <R>:AGENTS.md、git show <R>:docs/tasks/current.md 核现行规则，读该页链接的 P1 复验、详细计划、ADR 0007 及验收标准。只用冻结的 S 与指定 fix 工作树。先回报开工单全部字段。结构查询用 codebase-memory，核覆盖后用源码补证。
只写本页 OC 十个白名单文件中确有必要的部分和专属仓外临时根。不写前端、清单外服务、迁移、锁、构建、文档或 Git 引用。先按 F1-RESET 在原版保存三条路径的首失败。用真实 MySQL 8.4 现行合成库，经正式协作响应模型对接本机代理与 Word 路由。用传输替身时只替换传输并说明。与 Codex 交换脱敏字段和错误。先加能在原版失败的回归。按 S 的 docs/modules/online-collaboration.md 处理同事回执里旧署名，核对 start_over 事务、save/confirm 两层结果、查询和同请求重放。保留同事的请求指纹、操作、确认版本和正文。旧记录、并发及回滚按运行单逐项验证，禁止批量改存量库。然后兼容 confirmed_by 和 author_teacher_id 的显式 null，覆盖周读嵌套、详情、重放、导出第二次校验、活动混排和详情。不可放宽其他字段或身份校验、伪造 UUID、恢复署名或把失败当空内容。
按运行单对照原作者、匿名、缺字段、非法值、错误班级/学期/确认/周稿版本与代次。B 仍可读，署名为空的对象无作者权限。C 同园可看活动但不可看甲班周。D 跨园拒绝。检查导出单元格、本人补充和持久状态。执行 T1、T2、T4 和 A 组，记录倾听备份临时图片路径长度，只登记备份问题，分列空库 0014 与现行 0015、首失败和缺口。保护门槛不满足只停有关项。禁止真实数据/密钥、外联、外部服务、真 AI、安装、打包、签名、受阻程序和发布。向 Codex 交付差异、E1–E4、未验与材料索引，停写待审，不提交或推送。
```

## Command Code 执行提示词

```text
你是 P1-RESET-01 唯一 Command Code 原生会话 CC，固定 DeepSeek V4.1 Flash max。不 fork、不派子代理、不接管在途工作。用户本轮授权和 Codex 冻结单到齐后执行。先读工作树 AGENTS.md，再用 git show <R>:AGENTS.md、git show <R>:docs/tasks/current.md 核现行规则，读该页链接的 P1 复验、详细计划、ADR 0007 及验收标准。只用冻结的 S 与指定 fix 工作树。先回报开工单全部字段。结构查询用 codebase-memory，核覆盖后用源码补证。
只写本页 CC 指定的前端类型和必要测试文件、本人仓外临时根。后端只读，Linux 只做隔离复验。核 F1-RESET 下 confirmed_by、author_teacher_id 两处线上可空字段的全部类型、取用点、组件与编辑权限。按既有界面契约兼容显式 null，weekly.ts 的 WeeklyConfirmationHistory 是本地历史，禁止改为可空。不改教师流程，无署名或没有当前教师 ID 时不显示本人管理权。验证正常与匿名混排、周读内嵌确认及详情、导出发起、活动带入与已有文字保留、非本人操作拒绝、切页后迟到响应。保持同园活动与同班周权限的区别。不把空作者等同登录教师，禁止临时伪造值或屏蔽错误。
按运行单先在原版记录对照，再做最小修改。独立执行 npm run typecheck、npm run test:d1、npm run test:baseline，核发现与执行的文件集合、HKO 200 份摘要及 73049 天、时区测试成功标志、标准输出和标准错误和 Vue 警告。Linux 独立依赖先对 S 锁，守卫生效后按 L1–L3 每项新进程实调合成内容、坏字段、日历、模板，捕获真实平台与旧配置阻断，记录差集。缺依赖不安装，不借 Windows 运行库，不伪造平台。禁实库、真服务、真实资料与密钥、外联、真 AI、构建、签名、部署、发行。交付逐文件差异、测试、首失败、未验和材料索引给 Codex，停写待审，不提交或推送。
```
