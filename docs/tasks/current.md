# 当前任务

## 统一教师端 P1 全阶段验收

2026-12-23 · **P1-CLOSE-01 待派发** · [详细计划与判定](../specs/unified-desktop-web-p1.md) · [正式验收标准](../specs/unified-desktop-web-acceptance.md) · [原版及两轮修复记录](../bootstrap/unified-desktop-web-p1-review.md) · [分支职责](../bootstrap/branch-review-20261222.md#开发线更名与在研线启用)

**下次实施覆盖 P1.1、P1.2、P1.3，直至出具一次总验收。** P1-PROTECT-01 作为本轮的恢复修复项，原单见 `git show 2488f88:docs/tasks/current.md`。两项已验修复、保护包核验清理、桌面间歇问题、Linux 锁和双库验证在同一轮推进。遇到失败由原责任人在本轮修正并复验。独立项继续，缺条件的必验项保留阻塞。三个出口全部满足后才建议下一阶段。

### G0 先确认能跑完整轮次

收到本轮实施指令后，Codex 在启动长测前完成资源核对。向两个原生会话分别交同一张实值运行单、角色提示词和各自的隔离输入。两人先回报，Codex 核对一致后放行。实施时用实际值替换代号。先给每项缺口列出责任人和本轮补齐办法。Linux 和专用库准备可与 Windows 复现并行，时序试验先单独运行，再参加整组回归。

| 冻结项 | 取值和核对方法 |
| --- | --- |
| 文档与代码 | R 取 `git rev-parse refs/heads/docs`，用 `git show <R>:docs/tasks/current.md` 取本单。S 取 `git rev-parse refs/heads/dev`，B 为 `b512c48c29862e89d3bae6ebd0745323f153b0d4`。核分支、工作树、锁和 B→S 的每项差量，S 与 B 相同可共用原版对照。禁用 docs 旧源码和 nightly 未提交内容 |
| 会话 | 本轮按用户指定，OpenCode（OC）使用 `opencode-go/glm-5.3`，Command Code（CC）使用 `deepseek/deepseek-v4.1-flash --effort max`。核原生会话 ID、实际模型和 CC 的 max 事件。仅两名原生执行者，不 fork、不另派、不静默换模。按原 ID 续审 |
| 三方隔离 | 各给 OC、CC、Codex 独立复验方 V 全新绝对根，先核祖先、链接、目标、旧根边界。每次重放另起不存在的子根和库。分离 HOME、临时区、缓存、凭据、原件、包、导出、恢复目标。清继承配置，设 APP_DISABLE_DOTENV=1、PYTHONDONTWRITEBYTECODE=1。预验 Python、Node、Linux、继承与重设 PYTHONPATH 的子进程守卫，仅放行指定本机回环、隔离合成库及本方受控联接和权限测试。记录拒绝和异常 |
| Windows 与前端 | Windows 11 x64、CPython 3.14.10 标准 GIL，核后端、桌面、协作与前端锁、Node、模板。以 B 为对照，uv.lock、桌面锁、协作要求、package-lock.json 和日模板 SHA-256 前 16 位依次为 `cc2ead5a7e01dcc6`、`60b49440ef8cbfcf`、`2485289b5bc33cab`、`d8077089e7132707`、`6066515516209824`。核 HKO 的 T1901c.txt 至 T2100c.txt 共 200 份，前次两份留样的相对路径清单摘要均为 `bab90dedb91ce5c3`，只取已核输入 |
| Linux | CC 与 V 分别在独立 Linux 环境核架构、解释器、适用平台标记和 `backend/uv.lock` 的直接、间接依赖。B 要求 Python ≥3.12。上次 Linux Python 3.14.4 环境的六项依赖版本偏差和缺少 Pillow 仍需解决。B 对应 pydantic 2.14.3、pydantic-core 2.50.4、SQLAlchemy 2.0.57、FastAPI 0.162.0、Starlette 1.10.0、pydantic-settings 2.16.2、Pillow 13.0.0，另核 lxml 6.1.3 和 chinesecalendar 1.11.0。优先核现成匹配环境或已验证的离线依赖。若需另备环境，开工即列缺件及所需授权。不共用 Windows 运行库、不改版本锁、不把缺依赖当作平台拒绝 |
| 数据与输入 | 固定 [P1-F1 与 T/A 操作](../specs/unified-desktop-web-p1.md#五p12-原版本回归和恢复) 的角色、两学期、同日、非教学日、班名、d1/d2、w1/w2、确认、图片、模拟任务和时区，历史 F1.txt 摘要前缀 `5d7eaf0edbdb1d9f`。三方各自从零建立。另核身份明确的 SQLite 和真实 MySQL 8.4 InnoDB、本机端口、合成账号范围、空库、现行库、Q 试验库和 A 业务库，逐组分开。只交别名，不打印连接串或密钥 |

**条件项逐个核实。** 以 [T1 与 T2 历史清单](../bootstrap/unified-desktop-web-p1-review.md#组合回归和独立重放) 为起点。上轮 T1 跳过 1 项，T2 跳过 9 项、未选 5 项。开工时分三类检查。

- T1 核 `KGM_PROMPT_V13_ORIGINALS` 中发布序号 13 的 `production-prompt-manifest.json` 与 `production-prompt-package.json`，保留签名和摘要校验。
- T2 核原验证包 `KGNext-D2Verify.exe` 的静态模块指纹 1 项，不执行旧程序。核 Inno 6.7.3（`KGM_INNO_ISCC`）5 项、NSIS 3（`KGM_NSIS_MAKENSIS`）2 项、指定 WebView2 安装文件（`KGM_WEBVIEW2_RUNTIME_INSTALLER_X64`）1 项。
- T2 另核 PyInstaller PE 资源探针 1 项、PowerShell 解析与封装脚本 4 项，逐项区分只读检查、构建授权和子进程隔离条件。

按实际候选重新收集节点，逐项给来源、环境、能否执行、影响、补验动作及结果。不能沿用旧排除列表默认跳过，也不能把无法隔离的脚本直接放行。受影响或必验项缺条件时先报具体缺口，不以其它通过数抵扣。

### G1 组装候选，核对 P1.1

**12 月 23 日只读预检。** 此次规划时 S=B。两棵工作树都指向 B，分别只含下表差量，20 个路径无重叠。Codex 已逐文件核 SHA-256，在仓外用原版对应文件执行两份补丁的联合 `git apply --check --no-index --whitespace=error-all`，退出 0。此项只说明可应用，尚无组合运行结论。

| 既有输入 | 核验身份 | 交接限制 |
| --- | --- | --- |
| [重置与匿名共享](../bootstrap/unified-desktop-web-p1-review.md#p1-reset-01-修复复验) | `fix/reset-anonymous-shares`，kgfxr1，16 文件，kgrs01/G/C.manifest 前缀 `7813f3bd5332560d`，同目录 C.patch 前缀 `1810b1933df83936` | 后端、前端与测试一起保留，禁止混用旧写入端和新读取端 |
| [Windows 长路径](../bootstrap/unified-desktop-web-p1-review.md#p1-path-01-windows-长路径备份复验) | `fix/backup-long-path`，kgfxp1，4 文件，kgpt01/G/C2.manifest 前缀 `6d51a917106f084a`，同目录 C2.patch 前缀 `05cd2173e1dc3b52` | 取通过的 C2，保留两项真实改名注入，不能误取首版 C |

1. Codex 核清已入 S、待带入及冲突文件。以 S 新建独立 `fix/restore-protection-cleanup` 工作树承接本项修复，同名先核不覆盖。其它已证实问题用对应独立修复工作树。两处历史工作树保持不动。未合入的 16+4 项只在仓外由 Codex 按审核原始字节组装，不把多项差量混写到单项修复分支。
2. 若 S=B 且两份来源不变，按仓库相对路径排序，以“原始字节 SHA-256、两个空格、路径、LF”逐行计算。预期合并差量清单为 `ef7c847f9e2e2da5125ed484d664dc14233950e189f83f2788924fc18e5af125`，在 B 的 1,233 文件归档 kgpt01/S.zip（摘要前缀 `bad3358a84fc1472`）上覆盖后预计全树为 `c240236102aaeb8850d5b5ff733add4a26819519d73236453da1102d992812e4`。Git 补丁校验与工作树字节分列。若 S 已前移，逐路径对照并重算，防止重复应用、覆盖或带入无关变更。
3. 按详细计划第四节分工复核 D01–D18。先交接 D05、D07、D08、D10，再专项核 D03、D11、D14、D16、D17、D18。每项关联真实装配、符号、身份和版本、读写对象、事务与锁序、回执、失败恢复、责任和用例。明确核 `api.py → daily_plan_service.save` 到提交点。按 codebase-memory 核覆盖及时效，索引不含未提交差量时逐文件核源码、路由、构建清单及测试。原版已验项目逐项指向证据，新增及受影响链不得漏验。

### G2 先复现，再按互斥范围修复

以下是下一次收到实施指令后的责任。双方只写本人仓外根和下列核准文件。由 Codex 交接经过摘要确认的文件和脱敏结果，必要时从隔离副本原样同步，不接管实现或还原他人改动。同一文件同时只有一个写入者。发现额外阻塞先留首败与调用链，Codex 在本轮授权范围内核定归属，记录具体文件和理由后才放行。本轮内完成退修和重验。已有两项修复若出现组合回归，只在新副本上按核定分工修正，保留原始差量。

| 主责 | 允许改动的范围 | 补验责任 |
| --- | --- | --- |
| OC | `backend/app/local/restore_service.py`。时序缺陷有产品证据时才改 `desktop/maintenance_host.py`、`desktop/backup_chain.py` 或 `desktop/update_service.py` 的必要部分 | Windows、T1/T2、A1–A3/A5、本机 A4 与 A6 导出、Windows 平台对照、SQLite 及 Q5 屏障 |
| CC | `backend/tests/local/test_restore_core.py`、必要时 `backend/tests/local/test_restore_crash_recovery.py`，另限 `desktop/tests/test_backup_chain.py`、`desktop/tests/test_update_u1.py` 和 `backend/tests/local/test_observation_export.py` 的相应用例 | 先红后绿、T3/T4、A4→A6 协作与匿名共享、Linux L1–L3、MySQL Q1–Q5 |
| Codex | 正式文档、运行单、Git 管理与仓外独立验证。不得代写业务实现或仓内测试 | 核证据与差量、决定放行或退修、独立复验，唯一本轮总验收人 |

**保护副本核验清理。** [原始现场](../bootstrap/unified-desktop-web-p1-review.md#恢复前保护包的核验残留) 显示，恢复成功后旧库和图片仍在目标的私有 verify 目录。按下列顺序完成 P1-PROTECT-01。

1. 在原版及未修复组合中分别复现。固定倾听完整包、A5、建档顺序、图像参数、实际路径长度和输入摘要。在短根分别设空目标和已有不同档案的非空目标。设不执行 install 的正常对照，保留旧保护包、其它操作验证目录和域外合成哨兵。对创建前、preview、prepare、install、切换、reopen 和全新进程冷开逐段核身份、目录增量、权限、载荷和库指纹。测试自己取得的 verify 结果显式释放，禁止依靠进程退出清场。不能用整个目录为空代替所有权判断。
2. CC 先证成功路径残留及预期拒绝点。Codex 核对失败原因后，OC 才修 `capture_maintenance_protection → verify → protection_ready`。保留日志所需的版本、摘要和快照，切换前用已有按身份释放接口处理本次临时材料。释放失败须可见，拒绝不安全切换，保留首错、现场、旧档案和可用保护包。严禁通配清理、扫描删除历史目录、跟随联接或放宽 DACL、租约和身份检查。
3. 验证取消、忙、宿主拒绝、核验失败、日志失败、释放异常、重新进入。强制退出逐崩溃点另核重启选择和可恢复性。原包和正式保护包各还原到新空目标并冷开，确认两个档案各自的版本、历史、图片、库头、完整性与外键。无关目录与哨兵不变。保留崩溃现场，不自动回收任何未知旧目录。

**桌面时序和联接。** 对照[两项历史首败](../bootstrap/unified-desktop-web-p1-review.md#组合回归和-p1-补验)和[单跑与整组差异](../bootstrap/unified-desktop-web-p1-review.md#桌面三个指定节点)。调查期间保持调度和更新逻辑不变。在新根以事件或屏障稳定重现关键交错，同时测试正常与拒绝分支。每项给出触发条件、产品或测试归因、修正或排除依据、同条件复验和整组结果。未定因的受影响失败继续阻塞，不得加长等待、放宽断言、吞异常或靠重复直到通过。

- `test_manual_full_and_scheduled_points_are_all_full` 追踪手动、首次、补跑，记录实际发布、计划 revision、成功点持久化与另一次读取顺序。核 `MaintenanceHost._run_schedule_tick`、`_record_scheduled_success` 和 ScheduleStore。成功时名称与完整包对应，失败、禁用、更改或退休不得错写成功点。
- `test_download_body_cancel_interrupts_barrier` 核对首块已收、响应关闭、cancel 返回、状态发布和工作线程真正退出的次序。保留服务端屏障未释放、无 ready、无临时下载和无死锁断言。区分取消请求与终态可见性，不能仅凭字符串判成功。
- `test_junction_staging_root_rejected_without_write` 和 `test_junction_swap_is_refused_and_outside_files_survive` 从字节 `0xb4` 解码失败追查 cmd 原始输出、代码页、管道解码及读线程退出。若为测试捕获问题，只修对应测试，保持真实联接、退出码、越界拒绝和外部文件断言。以 `-W error::pytest.PytestUnhandledThreadExceptionWarning` 复验独跑和相关整组，确保无同类线程警告。

### G3 同一最终候选完成 P1.2 与 P1.3

双方停写，Codex 审核差异、测试强度与保护范围，冻结最终候选 F。记录 S、全量差量清单、全树与输入摘要，三份独立副本核对一致。F 变化时重新冻结，重新执行受影响的验收，最终整组、重开和双方报告须能追溯到同一 F。前次候选的通过数仅供对照。

| 项目 | 在 F 上完成的动作与门槛 |
| --- | --- |
| T1、T2 | 按详细计划第五节跑本机和桌面，先核发现清单、每个跳过或未选原因与授权。T1 用默认临时路径，T2 用私有 Git 索引及核锁的 Pillow，明确实际源码与 HEAD 差量。复核启动、关闭、维护、周备份和更新拒绝。原版首败与修复后同节点同条件对照。T1、T2 相关整组均将未处理的线程警告视为错误 |
| T3 | 在 frontend 分开运行 `npm run typecheck`、`npm run test:d1`、`npm run test:baseline`。HKO 200 份文件显式绑定，KGM_CALENDAR_TZ_PROBE 不设置。核日历权威校验、时区和完整测试发现清单。原 34 个 D1 文件属于 79 个全量文件，增减逐个说明。无漏跑或 Vue 警告 |
| T4 | 先明确移除测试库变量，再分别绑定 KGM_COLLAB_TEST_EMPTY_DATABASE_URL 和 KGM_COLLAB_TEST_DATABASE_URL。零表空库核历史测试实际终点 0014，现行库从新库升级到 0015，分别核回执表名、列、授权和库头。禁止变量回退或按表数判断。实库组必须实际运行，另开 A 业务库和 Q 试验库 |
| A1–A3 | 两个独立档案重放同日双开、旧基准冲突、恢复和历史。V1/V2 核当时日依据、游戏文字及错来源拒绝。模拟结果未知和落盘失败，重启后核发送次数、任务、候选、版本和零重发，未采用不写正文 |
| A4→A6 | 用同一合成班级先形成共享周、确认、活动与同事回执，再重置。核本机未决、响应丢失、查回执、重复和错凭据。重置后 B 实读周计划、确认与个人补充 Word、匿名混排活动和详情。保存与确认回执查回和同号重放均核顶层及嵌套身份，包括历史与新回执的 `confirmed_by`。核新回执落库、存量只读屏蔽、无效值拒绝、并发锁序及故障回滚。同周冲突、换参数重放、跨班跨园拒绝。个人栏目不得进入共享写入。旧重置删除教师事实与 P3 账号保护分开 |
| A5 | 短根及 259、260、261、263 字符的实际衍生图普通绝对路径均须实测。逐档制作、验证及释放、空目标恢复、运行时释放和冷开。双向读取新旧包，重放完整包、旧增量链、错父包、缺件、截断、取消、并发同名目标、错误身份、联接、祖先替换、日志故障及切换中断。核包内相对路径、原件与衍生件、确认版本、两向恢复、原档案和哨兵，无本次正常流程的残留。核探针和子进程实际导入 F |
| L1–L3 | 在核锁的 Linux 与 Windows 各起新进程。真实调用合法与损坏日稿、教学日与非教学日，渲染日模板并核正文、关键单元格和映射。另验审议反向依赖。独立负对照定位 local.app、runtime、旧云端入口首次阻断和拟替代接口。成功路径不得加载旧配置、WinDLL、DPAPI、原生窗口或真实凭据，记录文件、网络及子进程副作用 |
| Q1–Q5 | 真实 SQLite 开外键、MySQL 8.4 用专属 InnoDB 试验库。相同逻辑对象依次核首版与指针、有效唯一性及身份区分、两连接竞建竞写、三个提交前故障及错引用、快照屏障与提交可见性。独立连接重读，核只有一次推进、回滚无孤儿。保留 MySQL RR 与 RC 的锁等待、冲突或死锁及版本与指针一致性。单教师原模型和试验表分列，不作线上迁移 |

**V 独立复验。** 在 F 的独立新根核 D 全表和差量。按计划第七节独立验证 T 组关键节点、A1–A6，特别是 A4 后接 A6、本次非空目标反向恢复、四档长路径、故障保护和时序。另起 Linux 冷进程和专属数据库复验 L1–L3、Q1–Q5。核对两方 E1–E4 与重开持久状态。不得只读两方汇总后签字。

### G4 退修、总验收与交接

- 逐项交 E1–E4 和相对证据索引。记录实际命令、节点、起止、双流、退出、发现与执行清单、跳过与未选、首次失败、守卫、库头、摘要和重开数据。首败不覆盖，复跑不累加。按三项出口列通过、失败、未验和有依据的不适用。错误持久化、越界、真实端点、未知任务重发或恢复损坏立即停相关项并保护现场。
- 在本轮持续完成可处理的修复和复验。Codex 把最终组合、实际缺口、判定和下一阶段边界写入复验记录并更新唯一入口。仅当 P1.1–P1.3 和全部受影响回归通过，才建议进入下一阶段。否则明确哪一项、哪份资源或哪条证据阻塞，不改口径。P2 只交页面入口、会话和档案边界，P3 只交身份保护、旧重置与事务风险。
- 无当轮明确授权，不安装或升级依赖，不执行实际构建、真实 AI、WebDAV、Nextcloud、受阻程序、远程操作、签名、发行、源码提交、合并或推送。若已授权本地源码整合，由指定原生 OC 按 Codex 核定的路径、blob、parent、tree 逐个普通提交，再核开发线实际树与 F 一致并复验。禁止 add-all、amend、rebase、强推，不动 main 或 nightly。未整合时保留全部可复原补丁和摘要，分列候选结论与 dev 状态。

## OpenCode 执行提示词

```text
你是 P1-CLOSE-01 唯一 OpenCode 原生会话 OC，按用户本轮指定使用 opencode-go/glm-5.3，不换模、不 fork、不另派。收到实施指令和实值运行单后，先读 S 工作树 AGENTS.md、git show <R>:AGENTS.md 和 git show <R>:docs/tasks/current.md。读本单链接的 P1 详细计划、正式验收表、原版与两轮修复记录。本轮目标是 P1.1、P1.2、P1.3 一次总验收。逐项执行 G0–G4，不能在保护包修复通过后停止。
交 G0 的会话、R/S/B、两份独立差量、组合输入、工作树、专属根、版本锁、保护、可用条件和未提供项。按 codebase-memory 核覆盖并读实际源码。按原计划交 OC 主责 D 项、跨组交接和 Windows 对照。先重放原版及未修复组合。等 Codex 核准 CC 的预期首败后，只在 G2 的 OC 白名单内按证据修复。对 install 本次保护核验结果按身份释放，保留日志、保护包和其它操作材料，失败时阻止不安全切换。核清定时成功点与取消线程的真实次序。不得代改测试、放松安全检查或修改历史工作树。
停写交摘要。按 Codex 冻结的 F，在本人独立副本执行 T1、T2、A1–A3、A5、本机 A4 及 A6 组合导出、Windows 规则和模板对照、真实 SQLite Q1–Q5。核长路径、旧链、双向恢复、故障切换与冷开，单列条件项。按 E1–E4 交首败、命令、双流、终值、保护证据和未验。配合本轮退修、再冻结和重跑直至交接。仅在本方新根使用合成数据和获准测试环境。禁真实服务、真 AI、受阻程序及未授权构建、安装、Git 写或发布。只有收到当轮明确的源码 Git 授权及 Codex 逐文件门槛后才执行指定 Git 动作。
```

## Command Code 执行提示词

```text
你是 P1-CLOSE-01 唯一 Command Code 原生会话 CC，固定 deepseek/deepseek-v4.1-flash --effort max，不换模、不 fork、不另派。收到实施指令和实值运行单后，先读 S 工作树 AGENTS.md、git show <R>:AGENTS.md 和 git show <R>:docs/tasks/current.md。读本单链接的 P1 详细计划、验收表及历轮复验。逐项执行 G0–G4，为三个 P1 出口提供同一候选证据。
交 G0 全部字段，开工即核 HKO、Linux 适用锁、真实 MySQL 8.4 隔离、库头和守卫。按 codebase-memory 核覆盖并读实际源码，交 CC 主责 D 项与跨组边界。只写 G2 的 CC 测试白名单及本人专属新根。先用正常对照和原版失败证明保护核验残留，隔离测试持有的目录，覆盖非空目标、取消、拒绝、释放异常、崩溃重入、旧包和域外哨兵。核两项时序与联接读线程，保留真实触发、断言和首败。禁止改产品、延长等待掩盖问题或扩跳过。交 Codex 核定后停写，等统一冻结。
在 F 独立副本重跑新增节点和受影响文件全组、T3 三命令、T4 无库和实库、A4 后接 A6。明确区分 0014 空库测试终点、0015 现行库、A 业务库和 Q 试验库。核共享确认、匿名活动混排、嵌套回执、重放、竞写回滚与跨园拒绝。完成匹配锁的 Linux L1–L3 和真实 MySQL Q1–Q5，与 OC 对账。按 E1–E4 交首败、双流、时间、退出值、清单、数据库及重开证据。退修在本轮完成，停写后再验。只用合成资料与授权环境，禁真实配置、外联、真 AI、安装、实际构建、受阻程序、提交和推送。
```
