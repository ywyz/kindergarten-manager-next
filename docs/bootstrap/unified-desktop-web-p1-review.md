# 统一教师端 P1 复验记录

2026-12-24 · [P1-INTEGRATE-01 开发线整合](#p1-integrate-01-开发线整合与双会话交接) · [P1-CLOSE-01 阶段总验收](#p1-close-01-阶段总验收) · [P1-PATH-01 长路径备份复验](unified-desktop-web-p1-review.md#p1-path-01-windows-长路径备份复验) · [P1-RESET-01 修复复验](unified-desktop-web-p1-review.md#p1-reset-01-修复复验) · [当前运行单](../tasks/current.md)

**最新结论**　本地 [dev@706dd3a 的三项出口已通过](#p1-integrate-01-开发线整合与双会话交接)，六组修复与整合提交均已落地。后续见 [P2a 和 P3a 首轮复验](unified-desktop-web-p2a-p3a-review.md)与[当前任务](../tasks/current.md)。未开放个人在线写入。各历史章节保留当时判定，首败、未验和发行条件按各次身份记录。

## 2026-12-22 原版 P1 核查

2026-12-22 · [P1 详细计划](../specs/unified-desktop-web-p1.md) · [验收标准](../specs/unified-desktop-web-acceptance.md) · [依赖审查](unified-desktop-web-dependency-review.md)

**P1 未通过，暂不进入 P2 或 P3。** 教师 A 重置后，服务端保留了共享周计划和园本活动。桌面端因署名已清空而拒绝同事的读取，周计划 Word 导出也随之失败。另一条路径中，同事查询或重放自己的旧操作仍能收到 A 的教师 ID。另外，Windows 倾听备份在较长的图片路径上失败。建议先修重置后的回执和读取，再独立修复长路径备份。

| 出口 | 判定 | 决定依据 |
| --- | --- | --- |
| P1.1 依赖与写入 | 通过 | S 与 B 相同。两方交接后按源文件和实际装配复核 D01–D18。写入、失败处理和下一责任范围见下表 |
| P1.2 原版重放 | 未通过 | 先执行 A4 再执行 A6，复现了读取故障和旧回执残留。T1 在长路径打包失败。自动回归、共同样本及保护限制分别计，见 T、A 两表 |
| P1.3 平台与事务 | 未完成 | Q 组有两种真实引擎证据。Linux 能实际处理日历和日模板，尚无匹配全套依赖的内容规则及平台冷启动证据 |

## 重置后同事读取与回执的三处故障

### 共享周稿与确认版 Word

Codex 用 A、B、C、D 新建两个园、三个班、两个学期。A、B 在同班同周，C 在同园异班，D 在异园同名班。使用 MySQL 8.4.11、0001–0015 结构及 S 的协作服务。调用 `get_weekly_plan`、`get_confirmation`，按协作 API 的 Pydantic 输出模型转 JSON。仅替换本机代理的传输，调用真实代理校验及 `weekly_collaboration_word`。未经过实际 HTTPS 和桌面窗口。

1. A 保存 w1，B 基于 1 保存 w2。重放 A 的编号仍答第 1 版，旧版本另存报 `WEEKLY_PLAN_VERSION_CONFLICT`。C 读写报 `MEMBERSHIP_CHANGED`，D 读写报 `CLASS_NOT_FOUND`。A 确认第 2 版，之后更名。B 查当前周见新班名，确认快照仍是旧班名。
2. A 重置前，B 的周读、确认详情和导出校验均通过，Word 路由返回 200、18,690 字节。重置提交后丢弃响应，用请求号和正确证明另查回执成功，错误证明不返回结果。相同身份再重置报 `TEACHER_NOT_FOUND`。
3. 同班教师、成员、周操作、确认数从 **2 / 2 / 3 / 1** 变为 **1 / 1 / 1 / 1**。A 被删除，B 仍在。B 从服务端重读，确认仍指第 2 版，正文完全相等，班名仍为更名前快照。确认人已置空。第二组独立对象复现同一正文摘要 `17f6531e1b58b1116ab496a4ceedb9dac860bf29831422a933676fd21cc77553`。
4. 服务端 `weekly_plan_service.py:342–344` 和 `weekly_plan_schemas.py:86` 允许 `confirmed_by=null`。本机 `collaboration_proxy.py:209,221,1439–1465,1537–1548` 要求字符串。周读的嵌套确认和详情均报 `string_type`。Word 路由返回 **502 / COLLABORATION_UPSTREAM_INVALID**。只改代理仍不够，`weekly_collaboration_export.py:99,336` 第二次校验也拒绝该值。

### 园本活动列表与详情

另建一组身份，A 用 `publish_activity` 发布含五栏的合成活动，B 通过 `list_activities`、`get_activity` 读取。用正式服务响应模型转 JSON，再走本机 `CollaborationProxy._validate`。重置前列表和详情通过，重置后列表仍有一项，五栏内容摘要前后均为 `b67c58752554062811100031dbb271d92bb4c683ab94d5dc59c0e6db9227548c`。以上两类内容摘要均对 `json.dumps(value, sort_keys=True)` 的 UTF-8 字节求 SHA-256。

`start_over.py:153–164` 保留匿名署名、清空作者和自动分享关联。服务端 `library_schemas.py:183` 允许 `author_teacher_id=null`，本机 `library_proxy.py:148` 要求 UUID。列表首项和详情分别报 `uuid_type`，代理均报 `COLLABORATION_UPSTREAM_INVALID`。列表按页校验，一项就能影响整页。前端 `library.ts:115`、`weekly-collaboration.ts:52` 也将对应字段声明为非空。保留 `LibraryBrowserDialog.vue:103–104` 的本人判断，不给无署名对象添加修改或撤回权。

Codex 再测一页两条活动，B 的正常活动和 A 的匿名活动同页。第 2 条署名为空，整页校验失败。服务端仍允许同园异班的 C 查看两项，异园 D 的列表为空，读详情报 `LIBRARY_ACTIVITY_NOT_FOUND`。B 本人的署名未改变。

### 同事保存和确认回执仍带旧教师 ID

1. 在 V 专用现行库新建另一组身份。A 确认周版 2，B 另用请求号确认同一版，取得相同的确认。B 再保存周版 3，保存回执内含这份确认。分别记录 B 的确认、保存两个请求号。
2. A 重置后另开连接，教师 A 不在，确认表的 `confirmed_by` 为空。B 读当前周与指定确认都得到空确认人。B 访问 A 私有回执被拒，错误为 `OPERATION_NOT_FOUND`。
3. B 用自己的两个请求号分别调 `get_operation`，确认结果的 `confirmed_by` 和保存结果的 `confirmation.confirmed_by` 均与已删除的 A 原 ID 相等，桌面校验均放行。B 按原请求再提交，两次均为 `replayed=true` 且仍回传旧 ID。重读剩 3 条 B 的周操作，当前周版仍为 3，确认仍指向 2。
4. `start_over.py:165–219` 清理 A 的操作并将确认表署名置空，未清除 B 的两种结果快照里的 A 标识。`weekly_plan_service.py:474–476,555–557,575–593,670–699` 直接返回已存 JSON。CC 原会话复核了这三条返回路径。该路径与 0015 **重置完成回执**分属不同的表。后者本轮没有身份列。

按 S 的[协作合同](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/modules/online-collaboration.md)，共享内容解除署名，同事仍能核对原操作。修复须兼顾重置事务、旧回执、查询和重放，保留同事的请求、版本与正文。单改桌面端无法消除服务端遗留。上述现象只在合成库复现，未核生产数据。

**本地历史单列。** `weekly.ts:538–545` 的 WeeklyConfirmationHistory 是本机确认历史，`local/weekly_plan_service.py:1950` 存的是档案 ID，`local/models.py:3398` 要求非空。这里保持原类型。共享确认的空署名仅适用于在线协作。P3 的账号保护仍需另验。

## 本轮冻结单及证据身份

| 项目 | 实际值 |
| --- | --- |
| 轮次 | P1-20261222-X。R 为 `docs@dd2c5eba728d32ee76e51caf39e7e1db7942797e`，S 与 B 同为 `dev@b512c48c29862e89d3bae6ebd0745323f153b0d4`。开工 dev、docs 干净，main、nightly 同指 B。nightly 原有未提交文档和工具目录未用于取样 |
| 来源 | 两方只读 `dev-integration`。执行用同一 S 的 git archive 独立展开，归档 SHA-256 `bad3358a84fc1472809890f947a3b96d6550b0514249afafd7d13d20f3301220`。本轮任务、原生提示词及分工可用 `git show dd2c5eba728d32ee76e51caf39e7e1db7942797e:docs/tasks/current.md` 重取。无 B→S 文件增删改，无需第二次重放 B |
| 派发 | OpenCode 原生会话 `ses_d626…ecPG`，`opencode-go/deepseek-v4.1-flash#max`。Command Code 原生会话 `b620ec8c…4085`，`deepseek/deepseek-v4.1-flash --effort max`。OC 初次连接中断，CC 遇本地模式拒绝、目录权限拒绝及轮次上限，均在原会话续办。各读 R 对应整段提示词，先交四条链再放行重放。未分叉或引入其他实现者 |
| 互斥 | 仓库外根别名 `kgp1_22x`，按 OC、CC、V 分为三份，G 留派发记录。两方收到相同 RUN.txt，SHA-256 `60e1a1f115cc5d885ff0ef4e18ef88529a1317eaa8a7ece530d36460ddf55d14`。WSL 独立临时根按 CC、V 分开。所有凭据、日志、合成库、快照、命令记录留在本机，未入库 |
| P1-F1 | 两份 F1.txt 同摘要 `5d7eaf0edbdb1d9f0005cf5b5570c28ffc744dd13fa38aaf2b274b7637fbd5f0`。上海时区，2026 春和秋，10 月 19 日教学、25 日非教学。日稿改集体活动标题，周稿改同一游戏文字，确认 w2。合成 PNG 32×32，缺件副本，未知发送和结果恢复各一编号。业务正文不入库。下述原夹具只按断言映射，不能替代跨端对账 |
| Windows | Windows 11 x64 26300，CPython 3.14.10 标准 GIL，逐项对桌面锁无差异，未沿用默认 3.14.11。Node 26.12.1，npm 11.20.0，满足 S 的版本条件。四份工作树文件 SHA-256 前 16 位依次为 `backend/uv.lock cc2ead5a7e01dcc6`、`desktop/requirements-d1.lock.txt 60b49440ef8cbfcf`、`frontend/package-lock.json d8077089e7132707`、`backend/requirements-collaboration.txt 2485289b5bc33cab`。Git 文本 LF 与工作副本 CRLF 分开核对。周模板 `weekly_plan.docx` SHA-256 为 `4cbfc3155fd6b717ed029d1c305f62f7ccd003435fd03423e25c529a8e2067a4`，日模板见 L2 |
| 旧包 | [12 月 20 日预览](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-feedback-20261219-review.md) `1.0.4-test.20261220v1` 的 public-verified 留样。安装程序 `24536dcab869f75514edca24c7f601657387275f86b73073809b52d4ea57cda8`，更新 ZIP `7b00f6452cb3e05a673251bc463f81fc6af9ea44729af3c68294d7abac5a1f00`。本轮只重算摘要，与留样清单一致。没有执行原包或把旧包视作 S 的构建 |

## P1.1　入口、写入与回退

OC 与 CC 各自的 `handoff.md`、`ledger.md` 保存逐路径明细。复核了两份清单中按下述目录简写标出的 90 条不同文件路径和起始行，并对关键链重读 S。codebase-memory 使用同代码提交的 nightly 索引（2026-12-22 11:40:05 UTC），检查覆盖与双向调用。协作 SQL 存在部分解析，日稿 `save` 入向为 0，实际有路由直接调用。动态代理和路由也会漏边。以下按 S 的源文件、注册、SQL 与测试核对，不以图谱零命中证明没有写入。

F 为 `frontend/src/d1/`，D 为 `desktop/`，L、C、SVC 分别为 `backend/app/` 下的 `local/`、`collaboration/`、`services/`。编号后列主责。所有行均以 S 为准，无新增文件差量。

| 编号 | 触发、对象与提交边界 | 失败、重读与后续边界 |
| --- | --- | --- |
| D01 CC | `frontend/package.json` 的 build:d1 经 `vite.d1.config.ts`、`d1.html` 到 F/main.ts。另有 `src/main.ts`。两套资源装配本身不写业务库 | T3。P2 分开入口与输出，旧入口冻结，不能直接把 D1 当浏览器入口 |
| D02 CC | F/App.vue:2582、bridge.ts 先注册关闭处理器、等待宿主 get_bootstrap。leave.ts、editorAutoSave.ts 在切页和关闭前触发保存 | A1、T3。无宿主在等待桥接时阻断。失败保留编辑，迟到响应按代次处理。P2 分开会话引导 |
| D03 CC | F/client.ts、weekly.ts、collaboration.ts、curriculum.ts 及 App.vue 直接请求，分别处理 JSON、图片、二进制、进度和导出。本机带 X-App-Session，提交由对应服务负责 | T3、A2、A6。读取失败不等于空正文，导出还要校验上游响应。P2 适配必须同时覆盖绕开 client 的入口 |
| D04 OC | D/d1_main.py 的 build_runtime、重开序列和自测经 d1_server.py 装配页面与回环。d1_host_api.py 管页面代次、启动票据，maintenance_host.py 接管维护 | T2、A5。启动失败释放受控资源，切换后按新运行时重开，旧页不继承资格。P2 保留原生桥边界 |
| D05 CC | L/app.py:144、310 的创建与中间件校验 Host、Origin、令牌、模块。L/api.py:142 按运行时取会话。L/runtime.py:68–69 模块级 WinDLL，旧 app/main.py 导入 config.py 全局设置 | L1–L3。导入与真正连接分开记录。P2/P3 只引入已验证的独立规则，服务按请求注入上下文 |
| D06 OC | L/profile_service.py:105、145、238 的单档案读取与初始化，校验重试和班级学期，272 提交。config_service.py 管配置变更 | A1、A5。重读当前上下文，旧计划头仍取当时快照。P2/P3 不用替换全局单例切换账号 |
| D07 OC | L/models.py:253–342 的有效班日唯一、内容指针和复合引用，L/sqlite.py 开外键，tx.py:33 先取屏障再 BEGIN IMMEDIATE，迁移头 0030 | Q1–Q5。失败 rollback，事务结束释放写入资格。P3 的个人键需补园所和教师，见下表 |
| D08 OC | L/api.py:762、895 直接进入 daily_plan_service.create_or_open、save。624、774 开写，723、883 提交。头、内容、来源和审计同事务 | A1。重复打开读现有记录，旧基准拒绝且不追加。P3/P4 新增同步记录时须与业务写入同事务 |
| D08 OC | L/daily_plan_history_service.restore:461 以预览、当前版本和请求号恢复，633 提交。ai_adoption.adopt:772 校验来源、目标及回执，1059 提交 | A1、A3。恢复追加版本，采用按基准更新指针，回执可查。失败回滚，不能把已发送当已采用 |
| D09 CC | C/app.py 注册在线教师、管理、活动库、周、反馈等路由。security.py 解析身份，admin_service.py 管兑换、班级和授权，模型按园所与成员约束 | T4、A4/A6。拒绝错园、错班和失效令牌。P3 不把旧协作权扩成个人档案权 |
| D10 CC | F/views/SettingsView.vue → L/api.reset_self → reset_service.reset_teacher_data。核请求和档案代次，待决证明 314 单独提交，409 调 app.py:220 的在线回调 | A4。丢答先查证明。本地按清单清表及写回执，528 提交，托管资产与凭据另清理。失败按原代次核对，不能误清新档案 |
| D10 CC | C/start_over.py:89–253 在一个事务中处理令牌、成员、本人配置、操作记录和导入关联，匿名化活动、解绑确认，227 删除教师，同事务写完成回执 | A4。0014 有身份旧表，0015 重建为无身份回执。P3 必须先保护旧请求与个人档案开通的竞态 |
| D11 CC | C/weekly_plan_service.py:437、521 各自用 session.begin，检查成员、周版本和请求回执，写共享周、操作及冻结确认 | A6。旧版冲突拒绝，重放返回原结果。L/weekly_collaboration_export.py 只从确认和指定版本本地稿组合个人栏目。空署名故障见首节 |
| D12 OC | L/weekly_plan_service.py 的建周、save_draft、refresh_sources、confirm，草稿和来源分别在 1318、1470 提交，确认分支在 1927、1974 提交。weekly_plan_operations.py 管重放 | A2、A5。来源重取、覆盖、确认重发各按原版本与预览条件核对，旧确认不随新稿变化 |
| D12 OC | L/weekly_ai_inputs.py、weekly_ai_sources.py 按 V1 日来源或 V2 已存周文和日依据投影，weekly_ai_adoption.py:843 提交，backup_validate.py 核历史引用 | A2。旧输入不可按新稿重算，归属、版本、来源错配必须拒绝。P4/P5 保留两代历史解释 |
| D13 OC | L/ai_task_service.py、ai_executor.py、ai_worker.py、ai_transport.py 分开建任务、领取、发送标记、网络、终态与采用。成功落盘 4694，失败 4841，启动恢复 5037。提示词包由 prompt_package_service/store 管 | A3。发送未知须保留待确认状态，候选与正文分开，结果落盘失败按本地恢复路径处理。后续不得靠自动重发恢复 |
| D14 OC | L/observation_service.py、listening_service.py 建记录和版本。observation_assets.py 管导入、移除。listening_assets.py 管组照和旋转，listening_batch_assets.py:614 批量提交 | A5。文件操作与库事务分开，对照对象归属、摘要、缩略图、版本引用和操作回执。丢件拒绝恢复，不能只按当前稿清理 |
| D15 OC | L/export_service.py、各模块 export_service 按指定快照取材，SVC/word_export_mapping.py 和 word_export_docx.py 映射和渲染。课程审议经 curriculum_service.save_record 保存版本，生成器反向引入 L/curriculum_content.py | A5、L2。模板、照片、归属或版本不符不得交付。渲染与系统文件交付分开。生成 XML 不代表 Word 实机排版 |
| D16 CC | F/todoSyncRunner.ts → L/todo_repository.py:91 本地提交，todo_sync_* 单独管理同步状态及重试。L/library_proxy.py 转园本活动请求，C/library_service.py 管发布、版本与撤回 | T1/T3/T4。待办失败保留待处理状态。活动库校验园和作者，新增空作者兼容缺口见首节。不能让匿名对象变成本人所有 |
| D16 CC | F/feedback.ts → L/feedback.py、feedback_history.py → C/feedback_api.py、feedback_service.py。提交、回执与本地历史分开 | T1/T3。按原请求核回执，未知结果不能伪造成功。本轮未连真实反馈或同步服务 |
| D17 OC | D/maintenance_host.py、backup_chain.py、webdav_credentials.py 管维护和目标。L/backup_barrier.py、backup_snapshot.py、backup_incremental.py 分离完整快照和旧链重建 | A5、Q5。等待在途写，拒绝新写。失败不得推进成功点。WebDAV 和受保护凭据只核调用与合成路径 |
| D17 OC | L/backup_validate.py、restore_service.py、restore_recovery.py、runtime.py 依次校验、保护、切换、重开，按日志判断旧组或新组 | A5。中断不能拼接两套文件，损坏链不得覆盖可用档案。保留首失败和可恢复来源 |
| D18 OC | D/build_d1.py、build_d2.py 为分期入口。核对 build_e14.py、build_update_helper.py、验证脚本、资源清单和 L/release_profile.py。update_identity、update_manifest、update_service、update_helper 分开校验与替换 | T2。版本、渠道、路径、签名、兼容性及就绪应答失败不得误报完成。本轮没有构建、签名或执行旧包 |

## P1.2　原版重放

### 环境与守卫

代码副本均核过 S 的 1,233 个受控文件，原始 Git blob 或统一换行后对应一致。对三份副本中 backend、desktop、frontend、.github 的 981 个受控文件逐字节复查。未把 Git 工作树的未提交资料带入验证。

Windows 测试用新进程清除既有配置，重定向 HOME、AppData、缓存、临时及凭据目录，设 APP_DISABLE_DOTENV=1、PYTHONDONTWRITEBYTECODE=1。Python 审计钩子、Node 预载守卫在父子进程生效，测试拒绝外部目的地。Python 仅准受控回环，Node 测试禁网，npm 离线。环境预检与各组分开记录。MySQL 用本机已有镜像 `mysql:8.4.11`（ID 前 16 位 `6ea90827b1100f8f`），容器禁网，服务器禁 TCP。经本机回环转到专用 Unix 套接字，CC 与 V 各自用单库授权的空库、现行库和 Q 库。初始化后锁住管理账户。实库验证完成后，核对专用容器 ID，正常停机退出 0，复核本轮回环端口不再监听。保留停机现场，不把连接串或原始日志放进文档。

### T 组

按[详细计划第五节](../specs/unified-desktop-web-p1.md#运行入口)的目录和命令，Python 使用 `-B -m pytest -p no:cacheprovider` 和 `-q -rs`。执行组以各自计数为准，不把子测试、针对性复跑、两个执行人或子集合相加。

| 组 | 首轮和复核 | 判定 |
| --- | --- | --- |
| T1 OC | 共 2,485 项。首轮 2,458 通过、26 失败、1 跳过，另 1,005 个子测试、179 条警告，退出 1。Codex 原节点短根 26 通过，长路径仍重现 | 失败，另有条件未验 |
| T2 OC | 共发现 1,430 项。首轮 1,402 通过、13 失败、9 跳过、6 项因保护条件未选，另 3 个子测试和 8 条警告，退出 1。隔离补验见下 | 有未验 |
| T3 CC | typecheck、test:d1、test:baseline 均退出 0，标准错误均空。Codex 三项独立复验均退出 0。磁盘与 PASS 清单均为 79 份且集合一致，D1 命令和实际链各 34 份。无 Vue 警告。HKO 1901–2100 共 200 个原始文件逐一校验摘要，73,049 日与边界通过，未设 TZ 探针变量，日历 7 项通过 | 通过 |
| T4 CC | 无库 202 通过、29 跳过。绑定独立零表空库运行 test_mysql_base.py，12 通过、8 个子测试，终点 0014。当前库排除此文件后 219 通过、67 个子测试。三轮退出 0。Codex 用两个专属库一次全组 231 通过、75 个子测试、0 跳过，再用无库环境复核同为 202/29，均退出 0。保留 TestClient 弃用提示 | 现有套件通过，组合故障另列 |

- **T1 独立抽验。** V1 在 tests/local 下按 A1–A6 选 13 个文件，初次 228 通过、21 失败、70 个子测试。21 条均是守卫误阻重设 PYTHONPATH 的恢复子进程。新进程只补传守卫路径，验证子进程仍拒绝外部解析，重放 test_restore_core.py、test_restore_crash_recovery.py、test_d2_w3_executor.py，67 通过，退出 0。没有改测试或业务。原版全组只跳过 test_prompt_package.py:1649，缺 KGM_PROMPT_V13_ORIGINALS。
- **T2 复核。** 首错为 `test_build_freeze_covers_notice_and_version_build_inputs`，build_e14.py:314 读不到 HEAD。8 个冻结用例因 git archive 不带 .git，5 个元数据用例因副本预期路径没有 Pillow 插件。Codex 在另一份 S 导出中显式绑定只读 dev 的 Git 元数据、私有索引与本方工作目录，补入同一锁定环境的 PIL 和许可。仅按首败 13 个节点名重跑，13 通过、1,417 未选，退出 0。原 `test_junction_staging_root_rejected_without_write` 在限定临时根的目录联接检查下另跑 1 通过。Codex 另跑 `desktop/tests/test_weekly_backup_roundtrip.py` 10 通过。退回后 OC 从 S 重新归档，校验包摘要不变，用相同隔离方式复跑 13 个节点全通过，另验目录联接 1 项通过。
- **T2 未验。** 9 个条件跳过为缺旧手工 AI 验证包 1、Inno Setup 5、NSIS 2、指定 WebView2 安装文件 1。其余未选为实际生成 PE 的 PyInstaller 测试 1、安装 PowerShell 语法及封装脚本测试 4，后者缺可验证的子进程隔离。保留 `test_app_updater_version_info.py` 和 `test_windows11_portable_static.py` 的原节点选择，不能称为桌面全绿。
- **T4 两条库头。** 空库测试显式绑定 EMPTY，升级后有 25 张 InnoDB 表，含 teacher_start_over_receipts。现行库从新库依次执行 0001 至 0015，25 表中已换成 start_over_receipts，只有 request_id、verify_hash、result_json、created_at。表数相同不足以分辨两者。部分跳过说明仍指向较早版本，不能据此用 0014 承接当前重置。CC 于 20:23 用同一现行库追加 `-v` 节点清单，不满足重跑另启新库的条件，只作定位，不计入验收。采信首次独立分组及 V 的专属库结果。

### T1 失败定位

- **25 个子进程用例。** 首错是 `test_private_cleanup_refuses_junction_and_preserves_external_marker`。22 次调用 cmd 创建测试目录联接、3 次调用 icacls 制作合成凭据权限异常，均被首轮守卫拒绝。其中一项被包装成 ObservationMaterialMissing。Codex 用只允许当次新根内的目录联接、原目标核对和特定测试凭据路径的守卫复验。第一次清理联接仍被拦，补核该测试创建的联接和目标后重放成功。最终用 25 个不同测试方法名选中原 26 个失败节点（一个导出方法由两个类执行），新短根下 26 通过、2,459 未选、2 个子测试，退出 0。没有重跑整组。OC 独立在新根按完整节点名复核，26 通过、2 个子测试，退出 0。长路径另验如下。
- **1 个备份用例。** `tests/local/test_listening_backup.py::test_full_listening_backup_restore_and_cold_open` 在 267 行调用 SnapshotService.create。临时区的观察图片衍生文件全路径为 263 个字符。L/backup_snapshot.py:1043、1057 添加 ZIP 条目时，`source.stat()` 报 FileNotFoundError / WinError 3，清理暂存区也报同错。原目标未产生备份包。
- **Codex 独立对照。** 仅调整全新 pytest 临时根长度。派生文件路径为 259 个字符时首轮通过打包和恢复，冷开子进程被原守卫拦下。用可传递守卫的另一个新根，259 全程通过。260、263 均在同一 stat 失败，均未生成目标包。保留两处失败现场。在 V 内对同一文件用普通路径复核均报 3，扩展路径只读 stat 得 59,893 和 59,952 字节。文件存在，普通路径读取及清理受阻。此结论限本机条件和该路径，不外推其他 Windows 环境，不与历史 WinError 206 合并。
- **修复边界。** 保留短根成功和长根失败。检查快照暂存、读取、压缩、失败清理及恢复时对路径的处理，保持原有父目录、联接和越界保护。不得通过永久缩短测试路径关闭此缺陷。

### A 组及恢复对账

| 场景 | 合成实测和原版自动化定位 | 判定范围 |
| --- | --- | --- |
| A1 | OC 的 A 建 d1、再开同一条、保存 d2、旧基准 409，改名后恢复 v1 形成 v3，重开保留旧名与三版历史。B 独立。Codex 首次只停 HTTP 服务未释放运行时，命中 LOCAL_APP_ALREADY_RUNNING。新根显式 dispose 后 A、B 各自完成同日冲突、预览恢复、相同编号重放及重开。每库一条计划、三个内容版本、一个恢复回执，当前指向 v3，内容等于 d1。SQLite 完整性 ok，外键空 | 同日、历史与档案隔离通过 |
| A2 | OC 首次合成凭据目录未带受保护 DACL，第二次取错验证对象的属性名，均保留。r3 重开后原 V1 和 V2 依赖摘要分别仍为 `bcb1d8d1733b`、`0a65fe077f98`，改日稿未重算旧任务。错版、篡改后重算摘要及备份候选错误均拒绝。V1 独立选集含 test_weekly_saved_input_flow.py 的四条历史、文本、来源及空白覆盖节点和 test_weekly_backup_history.py | 双版本原依据可回读 |
| A3 | 第一轮模拟未到发送标记，不能充作未知发送。新样本 F1-U 发送和标记各 1，结果 0，候选 0，重启仍 outcome_unknown，重试要求确认。F1-R 落盘故障时 dispatching，解除后 succeeded，发送、接收、候选各 1。重启不增加。独立复验覆盖 test_recovery_unknown_after_dispatch、test_result_persistence_failure_then_local_recovery 和 test_post_send_teardown_exception_classified_unknown | 模拟调用和恢复，不涉及供应商 |
| A4 | OC 首次模拟在线失败，本地保留，带待决证明重试完成。重启重放没有清掉新档案或一条新待办。test_reset_self.py、test_start_over.py 含代次、证明、同事配置、重复及异园拒绝。现行库实证删除 A 及匿名保留，见首节 | 旧行为已证，P3 仍阻塞 |
| A5 | 首份 w2 试图覆盖不存在的条目被拒。OC 在新根完成完整包、增量、错父、截断及切换中断。旧库移动后故障返回 failed_keep_old。停机钩子失败也保留旧态。r3 补验双空目标和源附件缺失。Codex 另读 r2 样本独立恢复并测试包内缺件，见下 | 短根相应场景通过，长路径失败 |
| A6 | test_weekly_plan_sync.py 覆盖两位同班教师的首写、竞写、重放和确认冻结，test_weekly_collaboration_export.py 覆盖个人补充、错周和版本拒绝。CC 在同一旧版 1 实际竞写，B 到 2、A 冲突。重读确认 1 引用周版 2，一次确认记录，两个保存和两个确认操作。CC 在更名后确认，Codex 在更名前确认，分别冻结对应班名。OC 另验本人确认单周及范围导出，跨档案标识拒绝。组合导出另见下文 | 正常共享与重放有证。重置后读取与旧回执有缺陷 |

**A6 组合导出对照。** OC 在独立的传输替身上，用共享确认版 4 和本地稿 2 组成 Word，返回 200、18,786 字节。提取到共享晨谈、集体活动、游戏和本机主题、栏目、材料，未带入不应出现的本机日话题。将确认人改为 null 后，代理读确认、经代理导出及匿名确认回执校验均报 502。直接送入第二层导出校验则报 422 / WEEKLY_COLLABORATION_EXPORT_INVALID。活动匿名列表、详情均报 502。该夹具的确认号与首节 MySQL 样例分开。两组结果共同说明应同时修代理、导出及回执处理。

**A2 独立恢复。** Codex 核对并复制 OC 的 A2-r4。包 SHA-256 前 16 位 `ec0231477505ff62`，内库为 `9b9b09d4f83e439d`。两者分列，原摘要中的 9b9b 指库。向空目标安装，生成保护副本并重开，再释放运行时重启。V1、V2 分别引用周稿 2 和 3，原选中游戏文字分别为 w1、w2，日来源各 1。按原版本运行 validate_stored_weekly_input，依赖摘要前 12 位分别为 `8b745cfb2acf`、`81db481978cc`。两项任务均成功，候选版本分别为 1、2。重开前后相同，完整性 ok，外键空。r3 与 r4 的对象 ID 独立，跨根只对账业务值。

**A5 独立恢复。** 只读 OC 的 A5-r2 留样，拷贝前后核 SHA-256。首包、增量、第二完整包摘要前 16 位依次为 `18c38de8d3e48b67`、`c2c89fea2ba76cab`、`7fdc8287a4d9c186`。首包 3 个资源，第二包 6 个。用 `materialize_incremental` 重新生成第二恢复点，分别将第二完整包和重建包送入两个空目标的 RestoreCore，执行 preview、prepare、install、reopen，再释放运行时冷启动。两者均有保护副本，状态 installed_retired → reopened。还原库头 `20261201_0030_local_weekly_domain`，库内容 SHA-256 均为 `7b77216be432f08f294cd0abee088e653222f6b91b397bd9de9a305ab2f1e57c`。一条日计划含两个内容版本，三个周稿版本，唯一确认版 1 引用稿 3，一项任务、一份候选、两条图片引用逐条核对原图哈希。分别对每个已恢复目标预览缺一张原图的合成包，均在预览时报 RESTORE_PACKAGE_INVALID。重开后计数、指针和附件一致，完整性 ok、外键无违规。

## P1.3　平台与事务

### Linux 冷进程

WSL Ubuntu，单独解压 S 的 backend，用 `env -i` 只传新 HOME/TMPDIR、最小 PATH、禁 dotenv 与字节码等。每项在 `unshare -Urn` 的新命名空间和新进程执行，只有未启用的回环，无路由。没有使用 Windows 运行库、伪造模块或安装依赖。

| 项 | 观察和判定 |
| --- | --- |
| L1 日历 | 两端 `default_state` 和 `build_calendar_candidate` 实调。chinesecalendar 1.11.0 相同，7 日，首日 teaching、末日 non_teaching。独立日历边界通过，含 ORM 的读取器另列 |
| L1 内容 | Windows 对 `prepare_content` 传合法集体活动，内容相等。错把主题传成列表报 ContentValidationError。Linux 3.14.4 现有环境 pydantic 2.13.5、core 2.46.5，S 锁为 2.14.3、2.50.4。缺匹配证据，不能把日历通过当作日稿通过 |
| L2 模板 | 两端均用 lxml 6.1.3 与 `daily_plan.docx`，模板 SHA-256 `606651551620982428bbfa56b3df5c43c8162b7f1452d42bf43758241b219fea`。Codex 直接输入相同视图，T、第 8 周、合成班级和 d2。两段表头、36 个单元格，按 0 起算第 0、1、11 格分别核周、日期、主题。`word/document.xml` 两端 SHA-256 均为 `b8e058245a3acc91a349b5e5631c9ba159fd5f61d84d9a733d69f600cd6266e2`。成功路径未见业务文件写入、网络或子进程。日模板生成通过。课程审议生成器导入会拉入 L/curriculum_content.py 和 L/errors.py，不可假定整个服务层独立 |
| L3 负对照 | Linux 现有 SQLAlchemy 2.0.54、FastAPI 0.141.1、pydantic-settings 2.15.0，锁分别为 2.0.57、0.162.0、2.16.2。Codex 另用干净系统解释器分进程捕获首错。local.app、app.main 先缺 fastapi。local.runtime、两种 calendar_read 先缺 sqlalchemy。config、daily_plan_content 先缺 pydantic。系统解释器在到达平台代码前已停止。非锁环境的实际首错见下 |

**非锁定版本的对照。** CC 用现有 Linux 虚拟环境执行了 L1 日稿和日历、L2 映射与 L3 冷启动。Codex 在独立目录、独立命名空间复核日稿及以下导入链，文件写入、连接和子进程审计均未触发。两组结果与上表的系统解释器首错分开记录。

- Linux 上日稿可往返，CC 五种损坏字段均按原合同拒绝。独立日历统计 5 个教学日、2 个非教学日。ORM 读取只验导入。CC 另跑映射后的日模板和课程审议模板，Windows 与 Linux 的文本 SHA-256 前 16 位分别为 `130e7f93fd63ea2b`、`aed2bb3a9c304bb2`，两端各自相同。包字节数不同，未据此判断原因或认定版式一致。
- 直接导入 L/runtime.py 在 68 行触发 WinDLL。导入 L/app.py 先经 api.py:34、config_ai_service.py:29、ai_config_service.py:59，在 credentials.py:195 触发 WinDLL，均为导入期 AttributeError。启动应用和凭据实现应留在桌面侧。
- 单独导入旧 config 即实例化 Settings。app.main 和 SVC/calendar_read_service.py 都带入 app.config、app.database，未连接数据库。后续抽取以显式参数传规则、模板和上下文，不能整体导入旧应用。锁版本不符，以上可用于定位，不能替代匹配依赖的验收。

### 双数据库对照

本机现有模型是单档案下的有效班日键，不代表在线多教师键。试验表在独立库运行，不改应用模型或迁移。Codex 用独立连接复核 SQLite 3.50.4（外键 1，BEGIN IMMEDIATE）及 MySQL 8.4.11（InnoDB，外键 1，READ COMMITTED）。头的当前版本必须属于本计划，版本表以计划和版本为键。Q 组新键的日期依次选 20 日、22 日和 21 日，均在同一合成学期。

| 项 | 实际顺序与持久状态 |
| --- | --- |
| Q1 首版 | SQLite 的延迟复合外键允许先插指向 1 的父记录再写首版，同事务提交可行，缺版提交失败。MySQL 直接插该父记录报 1452。回滚后在同一事务插空指针父记录、插首版、按空指针更新一行再提交。外部连接提交前见 0，重开各一条、头指 1。可空指针需要业务侧保证不能在中途提交，试验未选定正式表结构 |
| Q2 有效键 | SQLite 按有效状态做条件唯一索引，MySQL 用有效时为 1、失效时 NULL 的生成列参与唯一键。键含园、教师、稳定班级、日期。A 同键重复分别报 SQLITE_CONSTRAINT_UNIQUE、1062。B 同班及 D 异园同名班独立。20 日失效旧行仍在，新行有效 |
| Q3 竞争 | 两连接交错。首写持锁，22 日另一创建者等提交后唯一冲突。对 T 同一旧版 1 先写候选再按基准推进，赢家更新一行，另一方更新 0 行并回滚，重读只存两版。Codex SQLite 两次等待约 0.24/0.28 秒，MySQL 约 0.23/0.23 秒。OC 首轮 3 号候选先取得锁，另一方更新 0 行，试验却预期固定赢家而判 FAIL。保留首份结果，第二次复核与 Codex 独立顺序分列。该试验不能据以允许业务跳号 |
| Q4 故障 | 在父插入后、内容插入后、指针更新后分别停止并回滚。其他连接提交前及回滚后重读与前态相同。错指 99 分别报 SQLITE_CONSTRAINT_FOREIGNKEY、1452，原指针不动 |
| Q5 屏障 | Codex 首次探针把 active_counts 元组当成函数，报 TypeError。新根改读属性。本机真实 runtime 上通过 tx.begin_immediate 占用写入，另一线程申请快照，后入写返回 LOCAL_BACKUP_BUSY。前一写提交后取得独占再备份，快照重开同时见两行试验标记及原计划，完整性 ok、外键空。两引擎跨连接可见性另测均为提交前 2、提交后 3。MySQL 的事务可见性不能替代本机文件屏障，未做在线备份实验 |

CC 以默认 REPEATABLE READ 另核 Q3–Q5。旧基准更新用 20 日重建行，两方一方成功推进到 2，另一方收到 1213，独立回读无第二次推进。Codex 另在 T、READ COMMITTED 下验证更新行数为 0 的冲突路径。CC 的一致性快照保留旧视图。改成 READ COMMITTED 分两次查询，可先读到版本 4 内容，再读到已变为 5 的指针，单条联查读到匹配的 5。后续应用须按固定版本或同一一致性视图读取，不能把两次当前值拼为快照。MySQL 对 BEGIN IMMEDIATE 报 1064。

## 本机证据索引

以下是专属根内的相对位置。复验须另建新根，不能在留样上原地重跑。时间为 12 月 22 日北京时间。原始材料仅供本机复核，公开记录只列代号、计数与摘要。

| 责任与记录 | 从哪里复查 |
| --- | --- |
| 派发与盘点 | G 留两方开工、交接、续办和退出记录。OC、CC 各留 RUN.txt、PROMPT.txt、F1.txt、handoff.md、ledger.md、result.md。两方的分项判断以本页复核为准 |
| OC | `OC/runs/<组>/` 下的 meta.txt、stdout.log、stderr.log，停止状态看文件末尾。T1 为 20:06:15–21:37:02，T2 为 20:07:18–20:14:38，首轮 stderr 均空。A1–A6、L-windows、Q-sqlite 及其 -r 后缀目录与 `OC/checks/`、`OC/artifacts/` 对照。T1-recheck26 在 21:42:03–21:42:38 复核，T2-recheck13 在 21:41:25–21:41:45 复核，T2-recheck-junction 在 21:42:47–21:42:48 复核，三项退出均为 0。A4A6-collab 于 21:44:20–21:44:25 复现异常并以预期拒绝断言退出 0 |
| CC | `CC/runs/` 的 t3-20261222-201119 于 20:11:20–20:21:50 顺序执行三项，t4-nod、t4-empty、t4-current 分别在 20:13:35–20:13:53、20:14:48–20:14:55、20:16:16–20:16:35 执行。各有 summary.json、标准输出和标准错误，stderr 均空。f1-a4-a6、q-result 和 l1/l2-win 的 JSON 对应 `CC/tools/` |
| V 复验 | `V/` 中 V1、V1c、Vt1Selected、Vlisten259/259b/260/263、Stage、T2r、Vj1/1r/2、Vacl、V2、V3/3d/3t、V4/4n 保存分组结果。A1/A1r、A2、A46、Boundary、Library、Receipt、A5、Q、Q5/Q5r 保存操作及结果。LX、LX3 留 Linux 命令，`V/Linux/manifest.txt` 校验 66 份 CC 和 V 的 Linux 过程文件。回环转发和保活的两个 WSL 外层命令退出值为 1，未用作测试成功依据。停机结论以容器状态和监听检查为准 |
| 守卫 | 按三个角色的本轮临时目录统计激活行，含预检和补验。OC 446 次，子进程拦截 28 次（T1 25 次，另 3 次 cmd.exe）。CC 140 次，拦截 0。V 217 次，解析拦截 3 次，子进程或继承配置拦截 32 次。激活行与测试数无一一对应关系。T1 补验所用守卫 SHA-256 前 16 位 `7ac3fe00bb532ca3` |

**核查偏差。** Codex 首次统计守卫日志时有一个路径变量解析错误，通配符误读了运行根外的安装日志。未写入该文件或将其纳入证据。上表重新从已核定的角色目录读取，只计当轮 Python 和 Node 守卫日志。

## 复验与下一步

- 先在 `fix/reset-anonymous-shares` 复现并处理同事回执残留和空署名读取。长路径备份另用 `fix/backup-long-path`。原版核查结束时两个分支均未启动。当时的运行单与两份原生提示词见 `git show 1cb9ec9:docs/tasks/current.md`，后续结果见下节。
- P2 后续评审范围为 F/main.ts、App.vue、bridge.ts、client.ts、leave.ts、editorAutoSave.ts 及直接请求点的入口、会话代次和档案边界。桌面保留回环与原生能力。P3 先定义账号、成员、个人档案和旧重置的互斥规则，再讨论首版指针及同步事务。当前不会把服务端删除教师解释为兼容保护。
- 本轮不覆盖 E5、安装包、系统 Word、教师实测、真实业务库、真实 AI、外部同步、生产服务或部署。两方未提交仓库文件。Codex 只在 docs 更新本记录和任务入口。dev、main、nightly 引用与开工一致，主工作树的原有改动保留。

## P1-RESET-01 修复复验

2026-12-23 · [本轮详细计划](../specs/unified-desktop-web-p1.md) · [下一轮长路径复验](unified-desktop-web-p1-review.md#p1-path-01-windows-长路径备份复验)

**三项缺陷在组合候选 C 上通过修复验收。P1 尚未通过，暂不进入 P2。** A 重置后，B 可以读共享周计划、导出本人补充的 Word、读同园匿名活动。B 的确认和保存操作不再返回 A 的 ID。新重置已在同一事务清除两类回执里的引用。既有库中已残留的 JSON 仅在读取和重放时遮蔽，本轮未批量清理。备份长路径失败、环境缺口与两项间歇失败另列。结果只属于下表组合副本，未上线。

### 冻结单和组合候选

| 核对项 | 记录 |
| --- | --- |
| 冻结单 | 用户本轮授权修复前三项及补验。R 为 `docs` 的 `1cb9ec9dae44f0d351e48b7fccad3821041332cc`，可用 `git show 1cb9ec9:docs/tasks/current.md` 取回本轮分工与原提示词。S 为 `dev` 的 `b512c48c29862e89d3bae6ebd0745323f153b0d4`，与 B 相同。开工时两树干净。由 Codex 从 S 新建 `fix/reset-anonymous-shares` 独立工作树，初始无差量 |
| 输入 | 资料根代号 `kgrs01`，只读 RUN、F1、RESET 的 SHA-256 依次为 `5ab50acbfdd108f647fc8f521ea2b056cab67fbefd92c11892ae278dd04f95e3`、`5d7eaf0edbdb1d9f0005cf5b5570c28ffc744dd13fa38aaf2b274b7637fbd5f0`、`c24fd1ea9be5ddb0ab52261e939323db259e28ce2e01d07fccbdac1d1bb13b4e`。沿用上文 S 归档哈希与 F1 日程，仅复用无数据探针和已核日历文件。ID、档案、库与备份全部新建 |
| 实施 | 两方均用 DeepSeek V4.1 Flash max。OpenCode 原生会话 `ses_d61f867caffeJKvjHx8ZN6L2Dm` 用 `opencode-go/deepseek-v4.1-flash#max`，负责后端。Command Code 原生会话 `b10c3904-084e-4564-a56c-91e3d88d7600` 用 `deepseek/deepseek-v4.1-flash --effort max`，负责前端和 Linux。首次目录读取受限，CC0 退出 9。CC0b 以同一会话按明确路径重试。后续原生调用均退出 0，测试退出值单列。两份 ready 核对后放行。Codex 在 V 独立复验，未修改仓库内的产品代码或测试 |
| 环境 | Windows 11 x64，CPython 3.14.10 标准 GIL，50 项锁记录匹配，Node 26.12.1，npm 11.20.0。沿用上文锁摘要，独立依赖副本。隔离 HOME、缓存、导出和临时目录，禁 dotenv 与字节码。先校验 Python、重设 PYTHONPATH 的子进程和 Node 的断网守卫，仅开放合成回环。Linux 用独立用户和网络命名空间。旧图仅辅助定位，按工作树源码、实际装配和调用复核 |
| 数据库 | OC、V 各自专用 MySQL 8.4.11，InnoDB，校验单库授权、外键、唯一约束与 25 张现行表。空库、0015 现行库、Q 事务库互斥。追加独立实例用于退修。两实例关闭网络，只以受控回环转本地套接字，管理员在建库后锁定。CC 不接实库。真实资料、远端、付费业务 AI、构建和发行均未使用 |
| 候选 C | 停写后生成三份独立副本。S 加下表 16 个文件，`G/C.manifest` SHA-256 为 `7813f3bd5332560dec4a841c3dd259641130a9ad4cd1d3e60e9f2d7f348122c1`，全树摘要 `cebce45e2ba8d82437d0802fe43c09333e2aa8beab5c11df7b86bc4589539187`。源码保留在 fix 工作树，分支提交点仍为 S。无源码提交、整合或推送 |

**差量清单。** 以下为原始工作文件 SHA-256 的前 16 位。完整摘要按仓库相对路径排序，每行使用完整摘要、两个空格、路径和 LF。完整树摘要用同一规则覆盖 S 归档全部文件，按清单覆盖差量，不含解压后另配的运行依赖。

| 文件 | 摘要 | 核查点 |
| --- | --- | --- |
| `backend/app/collaboration/start_over.py` | 0cc5ebbd0749a934 | 先锁教师及受影响班级。按园、班、学期、周、确认与教师限定更新，和解除署名在同一事务提交 |
| `backend/app/collaboration/weekly_plan_service.py` | 8aa92e3e42c23c1a | 两种结构只复制需变更的层，旧回执查询与同号重放核对有效确认 |
| `backend/app/local/collaboration_proxy.py` | bd4cf811815da844 | 共享确认保留必填，可传显式 null |
| `backend/app/local/weekly_collaboration_export.py` | 7c95dabb3f415e38 | 导出第二层校验同步 |
| `backend/app/local/library_proxy.py` | 1068835b297e015a | 活动作者 UUID 可为 null |
| `backend/tests/collaboration/test_start_over.py` | 56da565e5b99e424 | 回执、活动、回滚、保存和重复确认竞态、双重置 |
| `backend/tests/collaboration/test_weekly_plan_sync.py` | 887f331b23aabc4d | 旧 JSON 遮蔽与重放 |
| `backend/tests/local/test_weekly_collaboration_proxy.py` | acbb28a46d15abd2 | 确认和操作载荷 |
| `backend/tests/local/test_weekly_collaboration_export.py` | b794b3679daf9199 | 两次校验与 Word |
| `backend/tests/local/test_library_collaboration_proxy.py` | adb46edc96cebf81 | 混排、详情与坏输入 |
| `frontend/src/d1/weekly-collaboration.ts` | 2e764317308e7015 | 仅线上确认人类型 |
| `frontend/src/d1/library.ts` | 97b97d77944d46af | 仅活动作者类型 |
| `frontend/src/d1/d1.weekly-core.test.mjs` | e122658e134851fb | 类型及线上接口 |
| `frontend/src/d1/d1.weekly-ui.test.mjs` | ab7b57dd2bcd640c | 读周、导出、确认、回执及迟到响应 |
| `frontend/src/d1/library.test.mjs` | 2c66a09c9dec0bf7 | 活动类型和请求 |
| `frontend/src/d1/library-ui.test.mjs` | 9ce00a29de7a2179 | 权限、迟到响应、带入和原稿保护 |

### 首败、退修与重新验证

- 原版 F1-RESET 主组在甲园中一班由 A 保存 w1、B 保存 w2、A 确认第二版。更名后，B 用自己的本机档案读原确认。A 重置前导出 200，确认仍为中一班，当前为树叶班。重置后服务端确认和活动五栏正文摘要都未变。桌面读周、确认详情和 Word 均报 `COLLABORATION_UPSTREAM_INVALID`，正常与匿名活动混排和匿名详情同样受阻。
- 第二组由 B 再确认同一版并保存 v3。原版 A 重置后，确认回执顶层和保存回执内嵌确认的 `confirmed_by` 仍含 A 的 ID。查回执、按原号重放和经代理读回都能取得。仅把桌面模型改为可空无法清除这些数据。
- OC 在原版上运行新增节点，10 项均失败。CC 的原版类型探针在活动、线上确认与本机历史三个位置报 TS2322。OC 调试探针时的 s 库有三次中断，开发库 c4 也有重复执行，出现事务重复开启、UUID 类型比较和试验数据互扰。均只作排查。OC 在全新 x1 库重证原版，在 c3 库重放 C。CC 测试夹具曾误用模块方法、重复声明 FileReader、误调状态字段。保留原生输出，另以 fix-final 新副本复核。V 首探漏导入，第二次未对齐时间格式。改在新库 c4 以同一响应模型比较、另核原始快照，Orig3 留作原版证据。
- Codex 在独立开发副本 `V/DualDev` 发现初稿在同时重置时产生死锁。A 确认 v2，B 保存并确认 v3，两个请求分别先删本人回执，再在锁同班前会合。一个完成，另一个报 MySQL 1213，重开仍有一名教师与三条操作。退回同一 OC 会话。OC 在 x2 以新回归复现失败。把班级锁移到删除和刷新前，在 x3 的五个文件 58 项、32 个子测试通过。V 先用 x1 验证后端，再用独立 c 库和组合 C 重放。

### 同一候选上的三条验收路径

| 路径 | 实测与边界 |
| --- | --- |
| 共享周和 Word | V 在两个独立本机档案中生成不同的个人补充。经真实协作服务及响应模型，只有 `_send` 被进程内传输替换。重置前后 B 读当前稿和确认详情成功。共享正文 SHA-256 前 16 位 `17f6531e1b58b111`，保存版本 2、确认序号 1，确认 ID 不变。Word 两次 200，提取正文摘要均为 `2b6c8f0ec2299ad6`，含中一班、B 的主题材料及原游戏，无 A 私有文字、B 后续改稿或新班名。错确认号和个人版本仍拒绝。共享端无个人栏目。仅验包内数据，未做 Word 实机排版 |
| 园本活动 | A 的活动显示“已重置的教师”，ID 显式为空，五栏摘要前 16 位 `b67c587525540628`，与 B 的正常活动同页可读。B 修改和撤回 A 的活动均报 LIBRARY_NOT_AUTHOR。C 同园异班能查看活动，不能访问甲班周计划。D 在异园同名班，看不到甲园活动，直取活动和周计划均被拒绝 |
| 确认与保存回执 | B 两种操作在重置提交后用独立连接回读，顶层和嵌套作者均为 null。查询、同号重放及本机代理响应均无旧 ID。对照请求号、指纹和 JSON，除署名外无差量。回放响应另核 replayed 及同模型时间格式。重放后仍为 1 条确认、B 的 3 条操作、当前 v3。换内容或期望版本复用请求号报 REQUEST_CONFLICT，不能取 A 的操作 |
| 并发与回滚 | V 在提交完成回执或写入同事操作前挂起先发事务，分别让重置与 B 保存、同版确认互换先后。四次均观测到等待，完成后存储和回读均为空署名。双重置同一会合点两笔都成功，两名教师和本人操作都已移除，两份确认仍在且已匿名。注入完成回执插入失败，教师、署名、活动、原操作与回执状态回滚。新事务重试成功 |
| 前端和反例 | V 在 S 编译确认、重放、保存嵌套、活动列表和详情的类型探针，5 处显式 null 失败，C 均通过。两版均拒绝缺字段、错类型及本机确认人为空。CC 以组件和传输替身验证无本人 ID、匿名及他人记录不获本人管理权，带入已有栏目须显式替换，关页或重开后不接收旧响应。周计划核对导出路径及个人稿版本、原请求回执和跨班拒绝。 |

### 存量、部署和回退边界

对旧库状态的合成副本，V 明确把两种旧 JSON 放回独立库。按同园、同班、同学期、同周的确认号核实已匿名，读回及两个重放入口均隐藏旧 ID，随后核库仍见原值。缺字段、非法类型、无效 ID 不会被修成合法空署名。本轮没有清理存量、上线或执行迁移。

1. 另行授权后先统计涉及园所、确认与两类操作的数量，区分可关联、孤立和格式异常。不把 ID、正文或凭据写入报表。检查副本、备份和保留策略。
2. 先让桌面读取、Word 与前端兼容匿名值，协调所有协作写入端切换至同一锁序和回执保护。旧写入端混跑可能再次写回旧 ID。读写切换后按园分批处理已确认匿名的历史操作，保留异常单独核对。
3. 执行前准备受保护的恢复点。逐批在事务内比对操作、指纹、版本与正文，复核两类重放。异常中止并回滚未提交批次。已提交部分优先向前修复，回退时维持读屏蔽和写入隔离，避免旧版重新暴露身份。恢复旧备份须再次核验。

### 组合回归和 P1 补验

本节只计 C 的实际结果。T 组沿用详细计划第五至七节的命令。T1、T2、T4 用 `python -B -m pytest -p no:cacheprovider` 加对应路径和 `-q -rs`。T3 在前端目录分开执行。子测试和重跑不相加。

| 组 | 执行结果 | 判定与保留项 |
| --- | --- | --- |
| T1 本机 | OC 于 12 月 22 日 22:42 至 23 日 00:11 跑完 2,488 项。2,486 通过，1 失败，1 跳过，另 1,005 个子测试、180 条警告，退出 1。缺 KGM_PROMPT_V13_ORIGINALS。唯一失败是倾听备份，261 字符，`backup_snapshot.py:1057`。普通路径读取和清理失败，未生成目标包。观察导出联接测试另报子进程输出解码线程警告 | V 单独跑三个本机变更测试文件和 test_reset_self，39 通过，13 个子测试、1 条警告。V 复验同一倾听节点，259 字符通过，260、263 在 `source.stat()` 及清理均报 WinError 3。路径问题单列 |
| T2 桌面 | OC 发现 1,430 项，1,416 通过、9 跳过、5 未选，另 3 个子测试、9 条警告，退出 0。V 新根整组复跑同样 1,416 通过，9 跳过、5 未选，3 个子测试、8 条警告，退出 0。OC 的联接测试另报子进程输出 UTF-8 解码线程警告，V 将同类线程警告升为错误后独跑该节点通过。 | 私有 Git 索引和按锁复制的 Pillow 已补齐，联接节点已运行。缺原验证包 1、Inno 5、NSIS 2、WebView2 1。未运行需实际构建的 PE 节点和 4 个不能隔离的安装脚本节点。下述两项间歇失败仍需跟踪 |
| T3 前端 | CC 与 V 分别执行 npm run typecheck、test:d1、test:baseline，均退出 0。D1 为 34 个文件，属于全量 79 个文件的子集。全量发现、执行及通过列表相同 | 三对标准输出逐字节一致，标准错误均为空，未见 Vue 警告。HKO 200 份文件已核，命中 73049 天和 7 个检查的两个成功标志，未设置时区快捷探针 |
| T4 协作 | OC、V 各跑两轮。无库均为 202 通过、36 跳过。实库均为 238 通过、零跳过。各轮另 75 个子测试、1 条警告，均退出 0 | 两个变量分别绑定空库和现行库。OC 用 c，V 用 c2。明确设置 `KGM_COLLAB_TEST_EMPTY_DATABASE_URL` 与 `KGM_COLLAB_TEST_DATABASE_URL`。空库由零表变 25 表，保留 teacher_start_over_receipts，止于 0014。现行库前后均 25 表且为 start_over_receipts，0015。未回退或串库 |
| A1、A2 | 同日双开、旧基准拒绝、恢复和重开后，V 两档案各一条有效计划，当前指针 3。周输入候选保留两种版本，错来源、错依赖或篡改值拒绝 | V 对 OC 新包另验库摘要前缀 `cdf40a3458a2`，冷开后 V1、V2 输入依赖摘要前缀分别为 `81d383506c60`、`0bf816da52c8`，各一条日依据，保留各自游戏文字 |
| A3、A4 | 结果未知组模拟发 1 次，重启仍 outcome_unknown、0 候选。落盘故障组发 1 次，恢复后 succeeded、1 候选。两组重启均 0 重发。旧重置本机首败未删档，重试后重开，新档案未被旧请求覆盖 | 独立合成库模拟完成响应丢失。凭原摘要能找回回执，错误摘要不能取回。直接重复重置返回 TEACHER_NOT_FOUND。旧重置仍实际删教师。P3 需要另定个人档案规则 |
| A5、A6 | OC 核损坏、中断、切换和恢复。V 从完整包及增量重建包分别恢复至空目标并冷开，均为 0030、库摘要前缀 `118148d20d29`、6 个资源。1 条日计划、2 版日内容、3 版周稿、1 次确认、1 个任务、1 个候选、2 条观察资产。完整性 ok、无外键错误 | 两路去掉原图均报 RESTORE_PACKAGE_INVALID，原有效目标数据未改变。A6 另核历史确认导出和范围导出。线上 Word 见上表，未跨档复用证据 |

**T2 首败。** V 在完整套件中，`test_backup_chain.py:939` 的第二次定时备份在 5 秒内未观察到成功文件名推进。目标有一份手动、两份不同名的同秒自动合成文件。另在 `test_update_u1.py:1493` 观察到 cancelled 后下载线程仍存活。首轮 1,414 通过、2 失败、9 跳过、5 未选，另 3 个子测试、8 条警告，退出 1。S 和 C 各在三个新根成对重放这两个节点，全部通过。保留当次现场，另查成功点持久化次序、取消状态与线程退出次序。未定因，不计已修复。

**L1–L3。** CC 与 V 以同一组合后端分别核对。Linux 为 Python 3.14.4。pydantic、core、SQLAlchemy、FastAPI、Starlette、pydantic-settings 实际为 2.13.5、2.46.5、2.0.54、0.141.1、1.6.0、2.15.0，锁为 2.14.3、2.50.4、2.0.57、0.162.0、1.10.0、2.16.2。Linux 缺 Pillow。版本有差异的项目仅作对照，锁定组合未验。 V 在Windows 和 Linux 分别启动新进程。日历使用 chinesecalendar 1.11.0，10 月 19–25 日共七天，首尾为教学日和非教学日。合法日稿保持，错字段报 ContentValidationError。lxml 6.1.3 生成的日计划 `word/document.xml` 摘要均为 `b8e058245a3acc91a349b5e5631c9ba159fd5f61d84d9a733d69f600cd6266e2`，两段表头、36 格，0、1、11 格一致。审议生成器仍引入 local.curriculum_content。Linux 侧 local.app 链在 credentials.py:195、local.runtime 在 68 行遇到 WinDLL。app.main 与 services.calendar_read_service 导入 config 和 database，local.calendar_read 未引入这两者。成功的独立路径未触发审计中的写文件、连接或子进程。

**Q1–Q5。** B 到 S 无差量。因改动涉及锁序、回执与回滚，V 在 C 复放 SQLite、MySQL READ COMMITTED 及本机屏障。首版 SQLite 延迟检查，MySQL 原顺序报 1452，按先建父项、补内容再设指针的顺序提交并重开。A 重复被唯一约束拒绝，B、D 独立，旧记录失效后可重建。同键竞争仅一方创建，旧版本竞争另一方更新零行。三处注入均回滚，错误引用被拒绝。第二连接提交前后见 2 到 3。快照申请等待在途写，后入写报 LOCAL_BACKUP_BUSY，提交后备份重开两行标记及原稿均在，完整性 ok，外键检查空。仅为试验表与本机既有屏障，未执行线上迁移或在线备份。

### 证据与交接

- 本机 `kgrs01/G` 保存冻结清单、分阶段派发与回报。OC 的 `baseline.md`、`phase1.md`、`review.md`、`combined.md` 与 CC 的 `baseline.md`、`phase1.md`、`combined.md` 分别留存。敏感运行上下文不入库。工作树代号 `kgfxr1`。仓外 `G/C.patch` 的 SHA-256 为 `1810b1933df839362b9fd8d1e3ab042b1c7bdca373eff06bf85dfef39ab4ba67`，在 S 副本通过 `git apply --check`。末次逐文件校验三方 S、C 各 1,233 个文件，摘要一致，无清单外源码差量。
- OC 的 `phase1_work` 和 `rework` 留首败与退修。组合结果在 `OC/combined_runs` 的 t1、t2、t4_nourl、t4_db、a_runs 和 a_artifacts。T2 命令含 5 个未选项的完整节点。CC 的 `t3-20261222`、`evidence/fix-final` 与 `evidence/linux-L-20261222-2` 留各项命令或报告、退出值与双流输出。
- V 的 Orig、Orig2、Orig3、DualDev、Pre2、Candidate、Types 为独立回放。V1、V1P、Listen259、Open259、Listen260、Listen263 为本机重放。Open259 实际捕获 8 个 259 字符的暂存图片路径。V1P 在短根分项复验上轮 26 个失败节点，26 通过。V2、PairS1–3、PairC1–3、V2r、V2J 留桌面首败和复跑。V1P、V2J 均已把 pytest 未处理线程异常升为错误。V3t、V3d、V3 为 T3。V4n、V4、DBpre、DBpost 为 T4 和库头。A1、DbManifest、A2、A5、Q 和 Q5 为合成档案、恢复及事务探针。
- Linux 资料在 V 的 LX、LX3、Linux 和 CC 的 linux、evidence 下。关闭实库回环后，WSL 临时根被回收。重新从 C 复制，两方 Linux 后端文件清单摘要均为 `6a4df3d0d087ba3c7be5ad12abe5e22fe689cc1beb0dfbb3181aa818622d8543`。新根重放并即时保留 Windows 副本。CC 用网络命名空间隔离，V 另加审计钩子，两者分列。
- Windows 守卫激活行含准备和复验。OC 458、CC 167、V 619。三方的网络与解析拒绝各一次，均在预检。子进程拒绝 OC 12 次、V 15 次，守卫仅记类别，不能据此断言每次被拒的具体程序。两套合成实例及回环转发均已停，退出 0。保留合成现场，未接触真实资料。

当时建议下一轮按 P1-PATH-01 先解决能稳定复现的倾听备份失败，另追踪两项桌面时序现象。P1.1 保留原版定位，本文补充署名兼容和事务锁序。P1.2 的全量回归仍有失败和未验，P1.3 的 Linux 锁和平台限制保持。旧重置删除教师仍为 P3 独立阻塞。后续如获源码提交授权，指定原会话先核 C 的清单与暂存内容，按路径、blob、parent、tree 门槛处理，整合后另验。

## P1-PATH-01 Windows 长路径备份复验

2026-12-23 · [当轮计划](../specs/unified-desktop-web-p1.md) · [上轮路径证据](unified-desktop-web-p1-review.md#p1-reset-01-修复复验) · [下一轮运行单与提示词](../tasks/current.md)

**Windows 长路径备份专项通过，P1 整体仍未通过。** 最终候选在本机五档真实图片路径上均可备份、释放源端暂存、恢复并冷开。另发现恢复前保护包的核验目录残留，包含旧档案数据库和图片，短路径也会出现。建议下一轮优先处理该残留。

### 开工与候选

| 项目 | 核定事实 |
| --- | --- |
| 身份 | R 为 `docs` 的 `449e797bc825263e9e05b62bc8af2f0b92a38e39`，可用 `git show 449e797:docs/tasks/current.md` 读取原单。S 为 `dev` 的 `b512c48c29862e89d3bae6ebd0745323f153b0d4`，与 B 相同。开工时两个分支工作树干净。Codex 从 S 单独建立 `fix/backup-long-path`，工作树代号 kgfxp1，初始无差量 |
| 上轮隔离 | kgfxr1 中 16 文件与上轮清单 `7813f3bd5332560d` 逐项匹配，未带入。没有验证两项修复的组合版本。保留 nightly 原有资料 |
| 分工 | 两个原生会话均为 DeepSeek V4.1 Flash max。OpenCode 的 `ses_d5e6d4b96ffenPkz1FCubtEHBv` 用 `opencode-go/deepseek-v4.1-flash#max`，实现与 T1、T2、A5 归 OC。Command Code 的 `0bd7e604-5170-4e02-986f-76f635adeacc` 用 `deepseek/deepseek-v4.1-flash --effort max`，测试归 CC。核双方开工回报、原生命令、OC 的 139 条助手模型记录与 CC 的 155 条请求结束事件，均为指定模型及 max，未另派实现者。Codex 在 V 独立复验 |
| 冻结 | 本机证据根代号 `kgpt01`。三方 RUN.txt 的 SHA-256 均为 `f09558ae14c9992ac94e1770cd7ca423291482eac8fa5f1f79d8c5eeccf28044`。S.zip 为 `bad3358a84fc1472809890f947a3b96d6550b0514249afafd7d13d20f3301220`，1,233 文件。每人各有独立 S 和候选副本。本轮只复用已核的 F1 定义和无数据探针，全部库、包、凭据和恢复目标均为新建合成材料 |
| 环境 | Windows 11 x64 26300，CPython 3.14.10 标准 GIL。首次预检误把桌面清单单独按 50 项计，实际 48 项。新根分开核对这 48 项及协作附加两条，版本无差异。没有连接协作库。守卫摘要前缀 `7ac3fe00bb532ca3`，主进程、继承或重设 PYTHONPATH 的子进程均拦截域名解析与非回环连接。禁 dotenv 和字节码，分离 HOME、临时目录、配置和缓存 |
| 定位 | 初始图谱连接中断，默认 CLI 版本冲突。通过本机已运行的 0.12.1 核图，代次 `2026-12-22T11:40:05Z`，两组共 15 路径元数据匹配。核对归档和清理 7 个符号及核验与恢复 4 个符号。图未分辨 install 内动态取服务的边，另读源码和实测。修改后按文件差量和运行取证 |

组合候选 C 在双方停写后冻结。4 文件清单 SHA-256 为 `5fe74db44d9d961d5bf945fdc11623e29b88a362f1b4eaa6a012cd408fe1be08`。按相对路径排序，逐文件原始 SHA-256、两个空格、相对路径、LF 拼接后取 SHA-256。1,233 文件全树从 S 的 `02b273ed606df334c7b449bea771d15ffe520bd900063abc3533a89d0f0a797c` 变为 `5d27f08ccd21823364f707ecf5663858f2c47d9a6c6d31e535aa27435395157e`。清单外的 T2 依赖单独核对。

| 文件 | 责任人 | SHA-256 前 16 位 | 差量 |
| --- | --- | --- | --- |
| `backend/app/local/backup_fs.py` | OC | `81127c026b533492` | +5 / −5 |
| `backend/app/local/backup_snapshot.py` | OC | `30c7ac8a5c32e740` | +13 / −13 |
| `backend/tests/local/test_backup_snapshot.py` | CC | `70c1be167a154917` | 仅追加 35 行 |
| `backend/tests/local/test_listening_backup.py` | CC | `c53ce6092f171e92` | 仅追加 297 行 |

### 首败与代码审核

CC 首次用文件工具从本人根读修复工作树被 CLI 拒绝，进程退出 0，事件为 permission_denied。续用同一会话，在 CC/redcopy 交付。OC 在 OC/stageimpl 以 S 和首版有效测试交付。Codex 核对各方停写、允许路径、源文件身份及原始字节后将两方文件原样同步到 kgfxp1。没有放宽工具权限。

- CC 首两次新增用例因拼接与缩进错误在收集时失败，保留 r9439be9 和 rd60d372，不作产品首败。r38bdd88 核 577 个后端文件，仅两个测试有差量。短根与 259 通过，260、261、263 均在 `_zip_add` 的 stat 和后续清理失败。268 字符私有目录在 `backup_fs.py:506` 的 lstat 失败，合计 4 失败、2 通过，退出 1。Codex 核证后放行 OC。
- V 用 Trace260 记录 260 字符的清理首错，落在 `remove_tree:525` 的 `entry.inode()`，尚未执行 unlink。Sdeep 用普通路径检查探针自身的边界先失败。换新根以扩展形式核实同一边界，Sdeep2 中 276 字符目录及 283 字符文件通过私有权限、文件读取与错误身份拒绝，重命名两级目录均被拒绝，清理仍在读取子目录 inode 时失败。
- Codex 要求 CC 去掉负例末尾吞掉清理错误的处理，在成功释放后断言目录和嵌套文件确已消失，并用 pytest 独立前缀控制实际长度。首次修改漏设变量，在 rb115c35 出现 NameError。又发现改动波及原节点的包路径，校正后两个测试文件均逐字节保留原有全部内容。最终 r323b69e 在 S 上重放 6 项仍为 4 失败、2 通过，退出 1。OC 在首版测试和两文件修复的独立副本上 6 项通过，另验原节点短根及 263 均通过。随后冻结首版候选 C 进行整组回归。
- OC 的 `_zip_add` 在同一 FileLease 上取长度及分块读，保留取消检查、ZIP 相对名称、时间、权限位及存储方式。清理对 lstat、scandir、rmdir、unlink 使用现有扩展路径，子项仍从逻辑父路径与条目名组合。逐级目录句柄、身份比对、不跟随重解析点及错误传播均保留。未改系统长路径策略，也未改外部目标、格式、密钥或调度和更新模块。

### 首版候选的两项保护回归与退修

首版 C 未通过。CC 两文件 47 通过、2 失败，V 五文件 103 通过、2 失败。OC 清理保护组 8 通过、2 失败。三方均在 `test_backup_snapshot.py` 的 `test_detached_cleanup_swap_keeps_outside_marker`、`test_canonical_schema_cleanup_swap_keeps_outside_marker` 遇到 `attempted` 为假。V 另在 S 单跑 2 通过，C 单跑 2 失败。TraceSwapC 证实 remove_tree 调用了扩展路径的 lstat，两处注入按普通路径比较，没能触发改名。单看外部哨兵尚在无法证明保护生效。

CC 在 recheck 中只改这两处测试路径匹配，使用现有 `backup_fs._normalized` 对齐普通及扩展表示。保留目标等值或所属根检查、实际改名、联接路径和全部断言。首次调用把参数合并，退出 4，未执行。分开传参后在 S 和 C 的独立副本各 2 通过。Codex 核对差量后同步该测试文件并重新冻结。V 的 TraceSwapC2 记录到 verify 目录和临时结构库目录各发生一次真实改名，均在清理期间被 Windows 以共享冲突 WinError 32 拒绝。两项测试均通过且外部哨兵完好。

**正式候选 C2** 的两个实现文件与 C 字节相同，倾听测试亦相同。快照测试相对 S 为 +44 / −3，摘要前缀 `5e205deea494a8be`。最终 4 文件清单 SHA-256 为 `6d51a917106f084a69f55355bc79885b60b4686d656aca49f930af14ba913a92`，完整树为 `54af36dbb0b39ca1ff9d4b8e96107d374f176c51c33ca0e0c979fdb71c1134f7`。以下专项结论以 C2 为准。

### 原版和候选的路径对照

S 的 `test_listening_backup.py` 摘要前缀 `739fe68da90c53bd`，`backup_fixture_support.py` 为 `31d9feae36f13f42`。使用原测试的档案构造顺序、观察原图及衍生件、两个同名幼儿和四张 80×60 的倾听照片。每次重新建档。V 对 16 个资源逐个计算 SHA-256，把排序后的十六进制串数组按 JSON 默认分隔符编码为 UTF-8，再算 SHA-256，输入为 `9ea6ef0b1224c30800b8ba286d566c4af692c14de83a8c9ab508f4ba723df1e5`。不同档案的随机 ID 和数据库摘要各按当次对账。

S 在 `backup_snapshot.py:1057` 由 `_capture_container → _write_payload_zip → _zip_add` 读取暂存图片大小。普通绝对路径到 260 个字符时，`source.stat()` 报 WinError 3，未到读正文和发布。异常附注保留清理同错。V 在隔离现场用扩展形式只读 stat 证实文件仍在。260、261、263 三档均未生成目标包，保留首个暂存目录，原数据、既有目标和哨兵未变。

OC 的短根对应 245 字符，CC 原节点对应 236 字符，V 对应 234 字符。三方短根和 259 均成功，三方 260、261、263 的首错和附加清理错误一致。以下为 V 对普通绝对路径的实测值。V 的 C2/backend 工作目录长 34，工作子目录是测试节点的独立目录。表中“核验”指显式 verify 解压后的衍生图，“恢复”列出空目标下数据库和最长图片路径。

| 暂存衍生图 | 临时根 / 工作子目录 | 原图及衍生件最长 / 包路径 | S 制作 | C2 制作至冷开 | C2 核验 | C2 恢复 | C2 包内数据库 SHA-256 前 16 位 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 234 | 34 / 66 | 183 / 81 | 成功 | 通过 | 232 | 94 / 183 | `6da7efeec35f26f2` |
| 259 | 59 / 91 | 208 / 106 | 成功 | 通过 | 257 | 119 / 208 | `f407a32008a2d97b` |
| 260 | 60 / 92 | 209 / 107 | 失败 | 通过 | 258 | 120 / 209 | `ffe6d0b5fc31bb9a` |
| 261 | 61 / 93 | 210 / 108 | 失败 | 通过 | 259 | 121 / 210 | `ec4c395a5cff896d` |
| 263 | 63 / 95 | 212 / 110 | 失败 | 通过 | 261 | 123 / 212 | `ca4f2b3ad3bcf88b` |

- 每档用调用跟踪记录 8 个实际衍生图路径、确认 8 个文件全部读入并清理。源端 snapshot 和显式释放后的 verify 均无残留。包长 2,280,210 字节，SHA-256 与返回值一致。18 个 ZIP 成员依序为清单、数据库及 16 个资源，CRC、相对名和资源内容逐个核对。无绝对路径、反斜杠或扩展前缀。
- 恢复至空目标，核 installed_retired、reopened、断开运行时和新进程冷开。库头 `20261201_0030_local_weekly_domain`，日内容 4、周内容 2、确认 1、观察原件 4、衍生件 8、倾听记录 2、倾听附件 4。对账数据库及资源指纹、日与周版本和确认指针、两条倾听详情。完整性 ok，外键开启且无违规。冷进程再核档案、记录、10 个领域、30 个照片组和 4 张照片摘要。
- **双向读包。** V 的 FinalSC 用 C2 读 S 在 259 生成的包，摘要前缀 `60082338a1bc74a3`。FinalCS 用 S 读 C2 在 263 生成的包，摘要前缀 `312695ef7b96bd75`。两组均在新短根校验并释放、恢复、重开和冷开，16 个资源及库指纹相符，包未变。
- **故障保护。** V 在 263 档进入衍生图归档时取消，报 SnapshotCancelled，未发布。发布前并发创建同名目标，报 BACKUP_TARGET_EXISTS，保留并发写入的字节。去掉一个衍生件并更新头长度报 BACKUP_PAYLOAD_INVALID，截断报 BACKUP_SIZE_INVALID。有效包仍可核验和释放。三组均核源端清理，原件、库和版本、既有目标及域外合成哨兵不变。
- **清理防护。** V 的 FinalDeep 重放 276 / 283 组合，包含中文路径。当前用户权限、文件读和两级改名拒绝（WinError 32）均有效。错误目录或文件身份和目录联接均报 BACKUP_CLEANUP_UNSAFE，正确身份的深目录清理成功。联接目标哨兵摘要前缀 `e70ff5c8c3499f36` 未变。


### 恢复前保护包的核验残留

V 在 S 的短根首次把“目标冷开后不再有 verify 目录”作为额外断言，失败前归档、还原和冷开都已完成。随后逐阶段量测，没有把这个失败改记为通过。

| 持有者 | 独立证据 |
| --- | --- |
| 源档案核验 | 原倾听节点在 `test_listening_backup.py:268` 自行 verify，未显式释放。该节点执行后的源端目录有明确持有者。V 与新增测试在独立调用后显式 discard，另核源端清理 |
| 目标预览 | 空目标先无核验目录，preview 后 1 个，prepare 完成后为 0。install 开始前没有该预览的残留 |
| 目标保护副本 | `restore_service.py:994–1034` 的 `RestoreCore.install` 制作保护包后，另调 verify，使用结果的两个版本号写日志，未见释放这个结果。install 及冷开后新留 1 个 `verify-*`。经 PrivateDirectoryGuard 校验，目录受当前用户私有权限限制。空档案的 payload.zip 与本次保护包去掉 128 字节头部的内容相同，长 1,413,257 字节，另有两份数据库 |
| 非空目标 | V 的 ProtectS 以另一份有内容的档案为目标。保护包 2,280,196 字节，摘要前缀 `944fc2d48edda1d0`。冷开后的残留有同一份 2,280,068 字节明文载荷。两个数据库文件的摘要前缀都是 `e602fe8b7f03bd01`，副本业务指纹均与切换前相同，解压的 16 个资源也逐项匹配。用保护包反向恢复到另一新空目标，旧档案、历史、资源与冷开均匹配，输入和保护包字节未变。V 的 FinalProtect 在 C2 的 263 档包与非空短根目标上重放，保护包摘要前缀 `9b6e8561bbfc9b49`，两份旧库均为 `f53530fb1b9c87a7`，16 个资源与反向恢复结论相同。 |

本轮保留隔离现场。该现象在短路径也出现，涉及恢复安装时的所有权，超出本轮两个实现文件的权限。目录权限检查通过仍有磁盘占用和旧档案明文额外留存的风险。建议 P1-PROTECT-01 在切换前释放本次核验结果，复核取消、清理拒绝及崩溃重入。保留正式保护包，禁止扫删未知目录。

### 组合回归和独立重放

2026-12-23，时间均为 UTC+8。各次单独使用新根。下列测试入口共同使用 `python -B -m pytest -p no:cacheprovider`。T1 在各副本 backend 中接 `tests/local -q -rs`，使用默认临时目录。T2 在副本根接 `desktop/tests -q -rs` 和五个保护性未选参数。V 的 A5 及路径探针另用 `python -B -` 从本地保存的脚本输入。

| 组合 | 结果 | 复核 |
| --- | --- | --- |
| T1 首版 C | OC 15:40–17:17，2,488 通过、2 失败、1 跳过、1,005 个子测试通过、185 条警告，退出 1。失败仅为两处清理注入未触发 | 首版未验收 |
| T1 最终 C2 | OC 16:11–17:45，2,490 通过、0 失败、1 跳过、1,005 个子测试通过、185 条警告，退出 0 | 两轮缺 KGM_PROMPT_V13_ORIGINALS。两轮原倾听节点的默认临时根均为 61 字符，按已校准规则对应 261 字符，均生成完整包。两轮同有观察导出联接线程警告 |
| 长路径及保护 | OC 原倾听节点短根、263 各 1 通过，新增 5 档、取消与损坏 11 项、清理身份及联接 10 项、兼容与维护 6 项均通过。CC 16:11–16:18 两文件 49 通过、10 条警告。V 16:09–16:26 五文件 105 通过、37 条警告。均退出 0 | CC 用 `-v -rs`，V 用 `-q -rs`。两方在 `tests/local/` 跑 test_listening_backup.py、test_backup_snapshot.py。V 另含 test_backup_incremental.py、test_restore_core.py、test_restore_crash_recovery.py。各组有重叠，不相加 |
| T2 最终 C2 | OC 16:11–16:21 和 V 16:09–16:18 各 1,416 通过、9 跳过、5 未选、3 个子测试，退出 0。OC 9 条警告，V 8 条。C 的两方数字分别相同 | 锁定 Pillow 13.0.0 的 PIL 与发行元数据 133 + 8 个文件逐字节核对，使用各自私有 Git 索引。原验证包 1、Inno 5、NSIS 2、指定 WebView2 1 未提供。另排除须实际构建的 PE 节点和 4 个不能隔离的安装脚本节点。OC 的 C2 标准错误只有 40 个短横线 |
| A5 最终 C2 | OC 首个 checks2 脚本仍导入 checks，留在 a5_attempt1_checks，排除。改正测试工具包导入后，确认 checks2 与 C2/backend。16:19–16:20 新根重放，完整包、旧增量链、错父包、截断、切换故障与重开通过，退出 0。两次切换故障均 failed_keep_old | V 16:23 独立核 full-1、full-2、delta-1-to-2 摘要前缀 `72bda739631a7ab3`、`a5ab09647d3e15a1`、`3b94b6e853273e9c`。只读核原包，再在 V 新根用副本分别恢复 full-2 和重建包。验证的库 SHA-256 均为 `b9c528a489fea22b6342ba8f1671722183a9acdc19991d893881dc652f65bad7`，6 个资源。重开及销毁运行时后再开，日计划 1 条、日内容 2、周内容 3、确认 1 对应草稿 3、合成任务和候选各 1、观察原件 2。缺件拒绝 RESTORE_PACKAGE_INVALID，已有档案不变，退出 0 |

两轮 T1 的 `test_observation_export.py::ObservationExportCase::test_junction_swap_is_refused_and_outside_files_survive` 均出现子进程读线程 UTF-8 解码失败，位置 177、字节 0xb4。V 在 C2 的 FinalJunction 将未处理线程异常升为错误后独跑，1 通过。与下列联接警告一并跟踪。

### 桌面三个指定节点

- `test_backup_chain.py::test_manual_full_and_scheduled_points_are_all_full` 通过。首个定时成功名非空，补跑后名称改变，当前头是完整包，未调用增量实现。保留上轮 5 秒内名称未变的失败。
- `test_update_u1.py::test_download_body_cancel_interrupts_barrier` 通过。取消调用返回，状态为 cancelled，工作线程退出，服务端尚未放行且下载目录未保留。上轮先见取消但线程仍存活的现象未关闭。
- `test_update_u1.py::test_junction_staging_root_rejected_without_write` 拒绝联接并保住外部目录。OC 在 C 和 C2 的整组及单跑均出现子进程读线程 UnicodeDecodeError，UTF-8 解码在字节 0xb4 失败。V 在 C 三个新根、C2 一个新根以 `-W error::pytest.PytestUnhandledThreadExceptionWarning` 重放三节点，每次 3 通过。**另列桌面测试环境调查**，复核 cmd 子进程原始输出、代码页、解码方式与完整的线程退出证据。不能因断言通过消除已发生的警告。本轮未修改更新和定时逻辑。

### 本轮证据和交接

- `kgpt01/G` 保留运行单、原生调用及退出记录、C 和 C2 清单。OC 的 baseline、phase2、combined、combined2、T1-final 与 CC 的 red、red2、combined、repair、combined2 报告提供命令、运行目录、时间、退出值与双流索引。OC 的 combined_runs 和 combined2 分别对应首版和最终候选，T2 完整排除参数见各自 t2/command.txt。最终 A5 采用 checks2 下 A5-20261223-162002-650fe6。CC 最终整组在 r93a6c72/ev-c2-suite。
- V 的 Sshort、Oshort、O259、S260、O261、O263、Trace260、Sdeep 和 Sdeep2 留原版与探针首败。SwapS、SwapC、TraceSwapC 和 TraceSwapC2 核对保护注入。Finalshort、Final259、Final260、Final261、Final263 是正式独立重放。FinalDeep、FinalNegcancel、FinalNegrace、FinalNegcorrupt、FinalSC、FinalCS、FinalProtect 和 FinalA5 留反例、交叉恢复与反向恢复。FinalV1、FinalV2、FinalV2nodes 为 pytest 双流与退出记录。各探针同名 .command.txt、.begin、.out、.err 和 .receipt 保留脚本及结果，pytest 用 .end 记录退出值。
- Windows 守卫激活行计入准备与全部复验，OC 903、CC 52、V 602。各自 3 次解析和 3 次连接拒绝均在预检。子进程拒绝按日志上一条程序名归类，OC 81、CC 9、V 36，均为 cmd.exe。日志不含完整参数，不能断言每次调用的具体用途。仅在测试根内开放受限的联接及权限用例。
- 最终本地恢复补丁 `G/C2.patch` 的 SHA-256 为 `05cd2173e1dc3b5295d92f10e7fa578d336e12e6967596c6920ed9b81c8630a9`，在 V 的 S 副本通过 `git apply --check`。末次逐项核对 OC、CC、V 的 S 和 C2 各 1,233 个源码文件，与清单一致，排除单独配给的 Pillow 后没有额外文件。另核 kgfxp1 四文件和 kgfxr1 十六文件均与各自冻结值相符，未暂存。
- 未提交源码、合并、推送、部署、安装、签名或发布。没有真 AI、WebDAV、真实档案或受阻程序操作。两处修复工作树独立保留。待用户授权后由指定原会话核文件、blob、parent、tree 再处理源码 Git，整合后另验。Linux 锁定组合、桌面条件缺口和时序问题照旧跟踪。本轮不重签 P1 其余项目，未进入 P2 或 P3。

## P1-CLOSE-01 阶段总验收

**2026-12-24，Codex 独立复验通过。** 本结论绑定 F2 的 1,233 个文件。六组修复尚未提交到开发线。开发线整合、发行、实机与教师体验另验。

| 出口 | 判定 | 签收依据与边界 |
| --- | --- | --- |
| P1.1 | 通过 | D01–D18 及全部 27 项差量已核，分组与整体补丁都能重建，候选没有迁移或锁变化 |
| P1.2 | 通过 | T1–T4、A1–A6 与受影响回归通过。正常恢复只释放本次保护包核验材料。时序与拒绝分支已对账。11 项发行条件测试未验，具体影响与补验方式见下文 |
| P1.3 | 通过 | 适用 Linux 锁一致，L1–L3、SQLite 和 MySQL 8.4 的 Q1–Q5 已实跑。负对照说明 Windows 宿主和旧配置仍需隔离。试验表仅用于验证约束与事务 |

### 冻结与执行责任

2026-12-23 冻结，12 月 24 日按原 ID 续验，本地时间 UTC+8。原始运行单和两份角色提示词可用 `git show 6ca409787999e52765522acd3b855eca01415c1c:docs/tasks/current.md` 复核。历史记录保留各自候选身份。

| 项目 | 本轮实测 |
| --- | --- |
| 文档 R 与代码 S | R 为上述 docs 提交。S 取 dev 的 `b512c48c29862e89d3bae6ebd0745323f153b0d4`，等于 B。两分支起始干净。未取 nightly 的工作区或 docs 的旧源码 |
| 运行单 | 仓外根代号 `kgcl01`。`G/RUN.txt`、OC 和 CC 的 `RUN.txt` 摘要均为 `09096626095abcd125a131078f76f9d0eedf812b9117a8c61c4e4ee1aa452b7d`。F1.txt 为 `5d7eaf0edbdb1d9f…`。按 [P1-F1](../specs/unified-desktop-web-p1.md#五p12-原版本回归和恢复) 分别新建档案、库、图片、任务、备份和恢复目标 |
| 原版和未修组合 | 复核 kgpt01/S.zip `bad3358a84fc1472…`，展开 1,233 文件，清单 `02b273ed606df334…`。kgfxr1 的 16 文件、kgfxp1 的 C2 四文件与原清单逐项一致。两补丁联合 git apply --check 通过。按工作树原始字节覆盖，差量 `ef7c847f9e2e2da5125ed484d664dc14233950e189f83f2788924fc18e5af125`，三方 C 全树 `c240236102aaeb8850d5b5ff733add4a26819519d73236453da1102d992812e4` |
| 实施与签收 | OpenCode `ses_d5d6f4118ffeB9gW7B7XZ6jLpR`，`opencode-go/glm-5.3`，负责产品修复、Windows、SQLite。Command Code `b360dae9-d00e-427d-b91c-e346f415d037`，`deepseek/deepseek-v4.1-flash --effort max`，负责回归用例、前端、Linux 和 MySQL。`G/id24.identity` 核得 OC 504 条助手消息、CC 609 条模型请求结束事件，模型与 CC 推理档位无偏差。Codex 负责冻结、审核、独立重放与文档 |
| Windows | Windows 11 x64 26300，CPython 3.14.10 标准 GIL，桌面及协作锁 50 项匹配，Node 26.12.1。uv.lock、桌面、协作、前端锁和日模板摘要依次为 `cc2ead5a7e01dcc6`、`60b49440ef8cbfcf`、`2485289b5bc33cab`、`d8077089e7132707`、`6066515516209824`。CC、V 各 68 个已装前端包版本匹配，无非可选缺件。HKO 两份来源均核 1901–2100 年共 200 个文件，清单 `bab90dedb91ce5c3` |
| 进程 | 三方各有独立运行根、临时目录、HOME、缓存和凭据根。禁 dotenv 和字节码。Python 父进程及继承、重设 PYTHONPATH 的子进程、Node 各核拒绝外联。按用例限制回环、联接和权限操作。原生 CLI 的开发模型与业务模拟发送分开 |
| Linux | Ubuntu x86_64 CPython 3.14.4，两个独立 venv。uv 按原锁预判缺 8 件，冻结同步禁构建和下载解释器，按复制方式配给。含平台标记适用的 28 个直接和间接依赖与实际分发清单完全相同，uv pip check 均通过。pydantic/core 2.14.3/2.50.4、SQLAlchemy 2.0.57、FastAPI 0.162.0、Starlette 1.10.0、pydantic-settings 2.16.2、Pillow 13.0.0、lxml 6.1.3、chinesecalendar 1.11.0。两方各三进程在独立网络命名空间只见 lo，外联拒绝 errno 101 |
| 数据库 | 本机镜像 `6ea90827b1100f8f…`，MySQL 8.4.11，CC、V 分容器，禁容器网络与服务器 TCP。仅本机回环分别转专用套接字。建库后锁管理账号，逐库核单库授权、外键、唯一检查、InnoDB 和表列。空库、现行库、A 业务库和 Q 的 RC、RR 库分别分配。续验再启同镜像的独立 Q 实例，只开放同类本机转发。凭据不进入仓库 |

### 首败和退修依据

- **保护包。** OC 对 S、C 做无 install、空目标、已有档案三种对照。V 在两版短根实测衍生图路径 234 字符，准备后清零，切换、重开和冷开后各留本次 verify 目录。非空目标核到库文件指纹与旧档案相等、16 个资源一致，payload.zip 等于正式保护包去头后的载荷。原包和正式保护包均可反向恢复。V 拦截专属释放接口时旧版直接进入宿主静止与停传，返回 installed_retired。旧流程没有调用该接口。
- **有效红测。** CC 首两轮遇到夹具根未就绪、权限保护位和合成凭据不匹配，单列为夹具失败。修正隔离输入后，`redcopy-gates-3`、`redcombo-gates-1` 各 8 失败、1 通过。空与非空目标、取消、宿主拒绝、忙、写日志失败、静止后崩溃均能发现本次残留，释放异常用例证实遗漏调用。核验本身失败的对照原已能拒绝切换。按该结果放行 OC。
- **定时成功点。** V 用事件让另一 ScheduleStore 的正常 rb 读句柄覆盖补跑的原子替换。S、C 都出现 WinError 5，两个包都发布且两个操作均为 completed，成功名仍停在首次。单改共享读参数仍失败。OC 的 ReplaceFileW 试稿能推进，但 V 的 `permissionTrial` 表明遇继承权限的已有文件，替换后仍缺 DACL 保护位，同输入原版能恢复保护。另在成功写入前让另一实例落盘 revision 2、禁用，原版与双读试稿都会回写 revision 1、启用。证据 `revisionS`、`revisionTrial`。两种试稿均不签收。
- **下载取消。** V 在两个版本的 cancelled 发布后暂停工作线程，已收 999 字节，响应已关闭、暂存已移除，原断言仍在工作线程退出前读取 is_alive 而失败。OC 的二次关闭交错给出相同次序。取消请求、终态和线程退出须分别观察。
- **联接。** V 在 S、C 单独运行两节点并把未处理线程警告升为错误，四次都在读线程以 UTF-8 解码 cmd 输出时遇 `0xb4`。必须继续验证实际联接、退出码、越界拒绝和外部文件。

### 组合 F 首次总测与再次退修

原版 S 与两项历史修复组合 C 的证据只用于对照。首版 F 全树 `bcd619bab7cf72d34d9d4a3f6f2bccb7cba0efdebf7a71e360785052686ad9b3`，未签收。V 已逐文件复核三方的 S、C、F 共九份副本，均与各自冻结清单一致。原始证据见 `G/F-mid-verify.log`、`OC/g3.md`、`CC/runs/g3`、`V/ev/F*`。初报中宣称一次 A5 综合脚本完成全部长路径、反向与独立冷开，集成导入证明无旧配置，这两项经查脚本不成立。退回按实际操作分别补测。以下均按原始计时与最终输出记录，失败未并入后续候选。

- **T1、T2 启动。** V 在整组前完成 F 四个单节点。OC 的观察联接单跑实际在其 T1 启动后。T2 在 20:10 和 20:12 的启动器分别未留下有效运行根、仅有 `rf344ecd` 的 guard-active 与空双流，两次都没有退出记录。保留原生轨迹，部分同名启动器、PID 与临时根指针被重写。第三次 20:18:04 由独立脚本启动，Codex 在 Python 进程仍运行时绑定句柄，核参数、双流和退出。
- **T1 首败。** OC 的 `r8814ece` 退出 1，2,501 通过、1 失败、1 跳过。模拟任务 `test_late_response_after_deadline_rejected` 等待已发送后超时，实际为 paused、executor_unavailable、not_sent。首轮日志未保存启动及管道的具体中断点。下文按发送标记复核。
- **T2 首败。** OC 的 `r0226651` 20:18–20:32，1,421 通过、1 失败、9 跳过、1 未选，退出 1。V 的 `Fdeskfull` 20:14–20:26，1,422 通过、9 跳过、1 未选，退出 0。各有 3 个子测试、8 条弃用警告。两份 XML 与收集清单各 1,431 项一一相符。`test_update_u2.py::test_new_process_migration_failure_is_unknown_and_not_rolled_back` 失败于等候合成旧进程的 old-ready 满 20 秒。此时还没有授权或启动更新助手。原夹具将子进程双流送往 DEVNULL，无法从首败确定子进程内原因。V 在 `Sready`、`Fready` 留存旧进程输出，分别约 4.06、4.03 秒就绪，助手均在就绪后启动，结果 unknown、INSTALL_READY_TIMEOUT，未知库头保留且完整性 ok。保留首败，未改更新代码、夹具和期限。
- **设置落盘。** CC 同一节点单跑通过，`g3-full-test_backup_chain` 全文件 53 通过、1 失败。暂停成功点写者后提交禁用设置，后者抛“无法保存备份计划”。`rce92c0e` 的计划仍为启用的 revision 1，前一笔成功名已经保存。原测试只展示外层异常。V `Fwhy` 的 40 对真实并发无异常，`FrealDeny` 额外持不共享删除的真实读句柄，设置发布被拒，保留原状态，释放后显式保存成功。另在两个新根各预定上限 320 对、遇首错即停，均无拒绝注入。`Fburst` 在第 59 对的设置写入、`Fwinprobe` 在第 119 对的成功点写入实测 `backup_chain.py:821 os.replace` 抛 Windows 错误 5。后者返回错误后检查两文件均能再打开。由此证实，即使进程内互斥，原子替换本身仍可能失败。没有证据把首败归因于特定外部程序。按该缺口退回同一 OC 与 CC。
- **其它对照。** V `Fkey1` 14 文件 262 通过，`Fkey2` 10 文件 299 通过，另 4 个 PowerShell 节点通过。T3 三命令退出 0，34/79 文件、73,049 天、两时区和零 Vue 警告核准。T4 无库 202 通过、36 跳过，专库 238 通过，均 75 个子测试。CC 的恢复文件首次只有部分输出，独立根 `g3-full-test_restore_core-2` 39 通过。以上仅作诊断与前后对照。
- **首轮专库处置不合规。** 首版 F 的 CC4 达到 180 轮上限，退出 8，按原 ID 续验。CC 在 F 的 Q2 夹具遇意外 1062，初次进程虽退出 0，结果含 fatal。`g3-q-reset` 在两个专属 Q 库核表后移除试验表再建。A 探针先后遇初始化种子行、事务状态以及局部变量遮蔽 SQL 函数，`g3-a-cleanup`、`g3-a-cleanup-2` 删除本轮合成行后复用 A 库。均违反每次重放另起库的要求。首败双流和摘要保留，原行状态不全。排除 CC 该版的 Q、A 结论。范围只涉及隔离合成数据。另有 D1 首次只有运行参数，后次另存，不补作完整证据。最终另配 CC、V 共 10 个新库，先核只读事务中的全表行数、授权及列结构，禁用上述清理脚本，按新运行记录重判。

### Windows 计划文件替换的二次审核

- OC 用独立的 320 对计划保存无注入复现 3 次错误 5，第一次在第 23 对。V 在 `Fthrow` 额外用精确拒绝核实，只有一次瞬时失败也会失去成功点，临时文件在失败前被移走时，原有按名称清理还会误删同名的新文件。
- OC 的 `schedio` 中间稿 `51b1e88a3789e8dd…` 只在 Windows 上遇 5、32 时检查后原子补发一次。V 的 `F07burst` 实测 320 对到 revision 640，记录 6 个固定码。`F07held` 真实占用不放行，`F07perm` 的新建与已有文件 DACL 检查通过。该稿仍退回。`F07throw` 和 `F07ident` 证明原来缺失的目标后来出现、不同临时文件字节相同、目标原地改动并还原时间戳时会误发布。失败清理也会删除已更换的临时文件。原稿、拒绝证据及样本均保留。

### 最终候选 F2 与可复原材料

首版 F 退修后只再改计划发布与对应测试。双方停写，重新冻结 F2。G2 只同步核准的原始文件。四棵新工作树均从 S 建立。所有修复仍是各自工作树的未提交差量。下表路径均相对各自项目根。分组补丁取 Git 完整 blob 差异，表列补丁 SHA-256 前 16 位。

| 来源 | 文件与分工 | 补丁 |
| --- | --- | --- |
| kgfxr1 · `fix/reset-anonymous-shares` | 16 路径，沿用[重置复验](#p1-reset-01-修复复验) | `kgrs01/G/C.patch` · `1810b1933df83936` |
| kgfxp1 · `fix/backup-long-path` | 4 路径，沿用[长路径 C2](#p1-path-01-windows-长路径备份复验) | `kgpt01/G/C2.patch` · `05cd2173e1dc3b52` |
| kgfxc1 · `fix/restore-protection-cleanup` | OC 的 backend/app/local/restore_service.py，CC 的 backend/tests/local/test_restore_core.py | `kgfxc1.patch` · `5e5db6713c078956` |
| kgfxs1 · `fix/scheduled-backup-success` | OC 的 desktop/backup_chain.py、maintenance_host.py，CC 的 desktop/tests/test_backup_chain.py | `kgfxs1.patch` · `1ab3821eaa1aa8f8` |
| kgfxu1 · `fix/update-cancel-wait` | CC 的 desktop/tests/test_update_u1.py，取消节点 | `kgfxu1.patch` · `267bb6ada26f37e3` |
| kgfxj1 · `fix/junction-output-capture` | CC 的同一更新文件联接节点、backend/tests/local/test_observation_export.py | `kgfxj1.patch` · `8ea1d049a7203de7` |

- `kgcl01/G/F2` 保存后四份补丁、下列清单和整包。两处更新测试修改按原始行逐段重建，与 CC 的组合稿一致，SHA-256 为 `1adeac8eee0d1723583ba7f6914a2f943b058aa4f8eea97d86ef0dafcc7ca2ce`。`G/F2-approval.txt` 列出两项替换，最终交接见 `G/syncF2.json`、`G/F2.json`、`G/F2-transfer.log`。
- `new.manifest` 新增差量 7 个不同路径，`b121d6c7ba8fdfc44c15e4e90aee76a2357fe5af24a87644377cde6f24e4be48`。`delta.manifest` 共 27 路径，`547410e10af4f28a74eeeff339139e189445f20d1f9ece71a77bfe679f0d7dab`。`all.manifest` 共 1,233 文件，`8af101e878979f72774dce203913f119ac74a5e39eab301aa08b7caac6002fc0`。按仓库相对路径排序，以原始文件 SHA-256、两个空格、路径和 LF 逐行计算。依赖与隔离材料不入源码清单。
- `F2.patch` 为 `3bb840daaf5f3a98bb9393dce18b33608bfac113eff8833b624f349b6b79544e`。V 用私有索引从 S 生成，独立在原版路径副本分别对整包和六组补丁执行 `git apply --check --no-index --whitespace=error-all` 并实际应用。两者各 27 项逐项比对通过。唯一行尾差异为 test_restore_core.py 保留原前缀 CRLF，新增测试使用 LF，Git 重放时规范化。`G/F2-patch.log` 保留结果。精确复现原始字节须用上述工作树或核准副本。V 用 `G/verify24.py` 再次核对六棵工作树、七份补丁和两次应用结果。

### P1.1 入口、写入和回退复核

沿用[原版逐项台账](#p11入口写入与回退)的目录简写、对象和提交边界。下表给出 F2 的增量和复核点。两方先交 `handoff.md`，再交 `ledger.md`。V 复核实际源码、路由、装配、迁移、构建清单与回归。`kgm-dev1212` 图谱基于 12 月 19 日 12:53 UTC 的 dev 工作树，对未提交差量没有覆盖。首次分六组核 52 个路径，SQL 有部分解析、资源有缺项，`capture_maintenance_protection` 等反向边不全。`G/C-source` 和 `G/F2-source` 的 routes、effects、frontend、backend、desktop 清单用于定位，路由、动态装配和写入另读源码。续验再核 43 个目标路径和 4 个执行器相关文件。图谱只覆盖 dev，F2 实际扫描得到 347 处路由装饰器和 2,817 处候选调用，沿各 D 项调用链核查读写。

| 编号与主责 | 在 F2 核对的路径、边界和回归 |
| --- | --- |
| D01、D02 CC | 逐项核 build:d1、D1 和旧页面入口、bridge 注册、get_bootstrap、切页自动保存和关闭。无新装配或存储。T3、A1。P2 保留离开前保存和代次校验 |
| D03 CC | 除 client 外核 App、weekly、collaboration、curriculum、图片、下载和导出。library.ts 与 weekly-collaboration.ts 仅把作者类型扩到 null。令牌、JSON、二进制和错误处理仍有多处直连。T3、A6 |
| D04 OC、D05 CC | d1_main、d1_server、d1_host_api 到维护宿主，L/app 中间件仍查 Host、Origin、会话与模块，L/api 取本次运行时。新退役互斥见 D17。T2、L3。旧云端和 Windows 入口都不能直接作新服务引导 |
| D06、D07 OC | 单档案、班级、学期、历史班名和配置提交未改。L/models 的有效班日索引、延迟复合引用、SQLite 外键、屏障与写事务未改，库头 0030。A1、A5、Q1–Q5 |
| D08 OC | L/api.py:895 的 PATCH 直接调 daily_plan_service.save:740。774 起写，832、843 加记录，833、855 flush，857 更新，883 提交，885 回滚。另核 create_or_open、历史恢复及采用的请求号、旧基准、头与版本。A1、A3 |
| D09、D10 CC | 协作装配、令牌与园班成员检查保持。L/reset_service.py:314 先提交待决证明，409 在线回调，528 本地提交。C/start_over.py:103 起同一事务，先锁教师，再按 ID 锁相关班级，再核本人数据、确认及同事操作。248–280 按序锁定确认和回执，292 删除教师，309 写无身份完成回执。故障回滚。T4、A4 |
| D11 CC | C/weekly_plan_service.py:546、630 事务核班级、版本和参数指纹。新重置同步清理同事操作快照。570、653 重放与 799 查询均核当前园、班、学期、周次和确认已匿名，仅屏蔽合法历史 UUID，原行不改写。L/collaboration_proxy、weekly_collaboration_export 的确认署名可空。A4→A6 |
| D12、D13 OC | 周稿、来源刷新、确认、采用以及模拟任务从创建、发送标记到候选落盘与重启恢复无新写入。核 V1/V2 解释、旧确认、失败恢复和禁止重发。A2、A3、A5 |
| D14、D15 OC | 核观察、倾听和批量照片的原件、衍生件、身份与版本引用，核日、周、审议映射及导出。观察联接测试保留真实目录和域外哨兵。匿名共享仅在指定确认与本机个人稿组合。A5、A6、L2 |
| D16 CC | L/library_proxy 的活动作者允许 null，列表与详情、前端所有权及正常作者同测。待办同步、反馈和本地历史无新入口，失败仍按原回执恢复。T1、T3、T4、A6 |
| D17 OC | L/backup_snapshot._zip_add 及 backup_fs.remove_tree、_unlink_file 按长路径、租约、祖先和身份核读写。恢复先发布正式保护包，核验后留日志标量，按 staging_identity 释放本次副本，再写 protection_ready 和切换。定时读写和退休顺序见下。T1、T2、A5、Q5 |
| D18 OC | 核 build_d1、build_d2、build_e14、build_update_helper、资源及 release_profile。版本、渠道、签名、路径、就绪与应答拒绝仍在原入口。更新产品和脚本未改，取消及联接只改测试。T2 条件项另列 |

回退按原因分组。匿名共享须整组保留写入端、读取端和测试，既有匿名记录不能经由旧读端还原身份。长路径修复和保护核验清理分别核包与目标，不用旧程序清理新现场。定时记录保护不改变文件格式。两个更新测试涉及同一文件的不同段，合并按片段保留。没有数据库迁移、版本锁、模板、打包或教师操作变化。

### P1.2 同一候选回归

以下各组独立计数。子测试、单跑和双方重复执行均不累加。V 逐节点比对 OC 的收集清单与实际 JUnit，T1、T2 都没有漏项、额外节点、失败或错误。线程未处理异常统一升为错误。保留原弃用警告。

| 组 | F2 原生会话结果 | V 复核与独立重放 |
| --- | --- | --- |
| T1 本地 | OC 12 月 23 日 `r50201cf`，2,503 项，2,502 通过、1 跳过，另有 1,005 个子测试通过，194 条警告。5,885.85 秒，退出 0 | JUnit SHA-256 前缀 `5ecfb429967639c4`。24 日 `F2key1` 独立覆盖保护清理、崩溃、导出、快照、倾听、旧链、匿名共享、重置、周来源和任务恢复共 14 文件，262 通过、40 个子测试通过、48 条弃用警告，1,049.37 秒，退出 0 |
| T2 桌面 | OC `ra1b2b10`，发现 1,439 项，1,429 通过、9 跳过、1 未选，另有 3 个子测试通过，8 条警告。379.67 秒，退出 0 | JUnit 前缀 `089262f00de38b77`。V `F2key2` 10 个文件 306 通过，`F2powershell` 4 项通过。两方均先独跑定时、取消及两处联接。CC 的恢复核心、崩溃、观察导出、备份链和更新 U1 分别为 39、16、31、61、35 通过 |
| T3 前端 | CC 的 typecheck、test:d1、test:baseline 均退出 0。34 个 D1 文件是 79 个完整基线文件的子集 | V 独立运行同三命令，实际 PASS 清单与磁盘发现的 79 文件相同。HKO 73,049 行、日历 7 项、跨时区对照通过，三组标准错误为空，无 Vue 警告 |
| T4 协作 | CC 与 V 各自无库 202 通过、36 跳过，绑定真实库后各 238 通过，每次另有 75 子测试 | 两个变量先移除，再分别显式绑定两个专库。V `F2nodb`、`F2realdb` 均退出 0。空库测试到 0014，teacher_start_over_receipts 六列、复合主键。现行库 0015，start_over_receipts 四列、request_id 主键。两库均 25 表，回执结构不同。A、Q 不共用它们 |

OC 的 T1 与 T2 运行根分别留下 186、43 份 Python 守卫激活记录。T1 的 `py-26424.log` 在同一秒阻止三次 cmd.exe 子进程创建，日志没有保留参数，无法反推具体命令。实际受控联接创建与拒绝另有独立节点证据。两组均没有未处理线程异常或对外连接放行记录。

**两项首版失败的补证。** V 确认 F、F2 和 S 的执行器、任务服务、相应超时测试、更新服务与 U2 用例字节一致。以下分别核预期状态与原始失败边界。

- `late24exact` 在 F2 以原 600 ms 预算执行延迟 1.5 秒的模拟响应，原节点通过。V 的独立读取脚本初次误把任务键当成尝试表的列，报错保留。改由执行表关联，另起四个根，`aicheck-F-*`、`aicheck-F2-*` 在引导管道发送前延迟 850 ms，两版都重现 paused、executor_unavailable、not_sent，无发送标记、无候选。取消注入后，两版都先写发送标记，模拟发送一次，迟到结果为 outcome_unknown，零候选。首败只能定位到未发送类别，无法推定具体系统调用。A3 另验重启、未重发与落盘失败。
- 更新首败发生在模拟旧进程就绪前，当时没有进入更新切换。F2 的相同节点在整组通过。V 的 `R24ready` 记录旧进程约 1.02 秒就绪，之后才启动测试助手，结果 unknown、INSTALL_PROCESS_EXITED。未知库头仍是原值，完整性 ok。与 S、F 的超时码分列。首版旧进程内部迟滞的成因未明，未改等待上限，保留为环境跟踪项。

上述两次首败未涉及本轮改动的执行链。依据持久状态、受控反例、实际触发位置和 F2 全组结果判定相应 P1 路径，未声称消除所有环境时序波动。

### 发行条件节点逐项处置

以下为本轮**未验**的 11 项。按 F2 实际发现清单、测试体和输入文件核对。未改提示词信任链、发布标识、打包入口、安装器脚本、渠道图标、升级助手或更新服务。下列依赖只验证既有发布材料或生成物，不控制本轮恢复、自动备份、模拟未决任务、真实旧链、更新取消与越界、匿名协作、平台规则或事务路径。受影响的源码节点另跑并核终值。按[签收口径](../specs/unified-desktop-web-p1.md#最终组合的签收口径)列为发行前限制，不计入通过数。补验由对应发布材料保管方提供输入，OC 在另获准的发行验证根执行，Codex 复验。

| 入口，节点名省略 test_ | 条件、本轮影响和补验动作 |
| --- | --- |
| T1 test_prompt_package.py · `public_v13_package_applies_weekly_and_ignores_daily` | 未提供 `KGM_PROMPT_V13_ORIGINALS` 下序号 13 的正式 manifest 与 package。只限制该签名包周生效、日忽略的结论。提供两份原件后离线核签名及摘要再跑，保留原信任键 |
| T2 test_d2_manual_ai.py · `archive_module_scope_covers_host_and_same_origin` | 缺原 `KGNext-D2Verify.exe`。仅核历史 D2 宿主和同源模块清单。按原身份提供后只读解包核指纹，禁止启动旧程序 |
| T2 test_installer_channels.py · `inno_both_channels_compile_syntax_only` | 未配 `KGM_INNO_ISCC`。只有渠道安装脚本编译语法未证，按核定的 Inno 6.7.3 工具链授权重验 |
| T2 test_installer_version_info.py · `derived_loader_changes_only_version_info` | 缺指定 Inno 工具链。补核私有 loader 只改版本资源 |
| 同文件 · `preview_channel_keeps_build_id_and_exact_notices`、`stable_channel_keeps_build_id_and_exact_notices` | 同上。按预览和正式两个渠道分别核构建号、版权及通知 |
| 同文件 · `wrapper_leaves_the_vendor_toolset_untouched` | 同上。另核发行封装前后供应商目录指纹 |
| T2 test_installer_channels.py · `nsis_syntax_check_with_synthetic_preview_payload`、`nsis_uninstfinalize_invokes_external_callback` | 未配 NSIS 3 的 `KGM_NSIS_MAKENSIS`。分别补合成载荷语法、卸载封装外部回调，继续禁用真实签名 |
| T2 test_windows11_portable_static.py · `signed_wrapper_accepts_genuine_runtime_when_supplied` | 缺 `KGM_WEBVIEW2_RUNTIME_INSTALLER_X64` 的固定原件。仅限制真安装文件正例，按原钉住摘要核验，不能用占位文件代替正例 |
| T2 test_app_updater_version_info.py · `actual_pyinstaller_pe_has_main_and_updater_version_resources` | 唯一显式未选。测试会用 PyInstaller 实际构建两个探针，本轮未授权构建。补验主程序和更新助手 PE 资源，不在受阻设备执行 |

T2 另四个节点来自 test_windows11_portable_static.py。V 在 C 上首先记录守卫拒绝和系统 Windows PowerShell 的脚本策略拒绝。未改变系统执行策略。改用已有 PowerShell 7，仅对摘要、目录和参数匹配的解析夹具及必拒绝的封装输入放行，编译器和实际应用均不存在。`installer_powershell_parses_and_derives_release_identity`、`signed_wrapper_rejects_unrelated_file_with_matching_caller_sha`、`signed_wrapper_rejects_invalid_runtime_paths`、`signed_wrapper_syntax_check_keeps_bounds_without_pin` 由 OC 和 V 在 F2 实测。仅给出解析及拒绝路径结论。

### 恢复、定时与线程的复验

**保护核验。** `RestoreCore.install` 对保护包的二次 verify 先保存 source_revision 和 target_revision，正式包的路径、摘要和 snapshot_id 取自创建结果。`restore_service.py:1020` 调原 `discard_verified`，成功后才进入 `protection_ready`。原根、目录身份、祖先、联接和文件租约检查保持。未加目录扫描或历史清扫。

- V 的 `R24fault` 在释放时注入 OSError，`R24identity` 在同一位置实际移开已核目录、另建同名目录及标记。后者由原清理逻辑报 BACKUP_CLEANUP_UNSAFE。两次均仅到 release，未进入 wait_host_idle 或 stop_transport，返回 failed_keep_old、RESTORE_PROTECTION_FAILED，旧资料和租约状态正确。正式包再核旧库及 16 份资源。独立操作正常重试后，失败现场的 24 个文件与无关核验仍在，各自释放自己的材料。旧保护包、替换标记与域外哨兵未变。
- `R24reverse` 把 263 字符档生成的包安装到另一非空档案，再将正式保护包恢复到新空目标。原档案与目标的 ID、旧库指纹、历史、资源摘要、当前指针、两份正式包重开一致，完整性 ok、外键零异常。正常退出和新进程冷开没有本次 verify 残留。
- 新增 ProtectionCleanupGateCase 的 9 项覆盖空和非空、反向恢复、取消、忙、宿主拒绝、核验失败、写日志失败、释放失败重入和 quiesced 后强制退出。另核原崩溃组的 16 节点，含旧库及资产移开、新库及资产安装、installed 日志、终态日志六个强退点。安装完成前回到完整旧组，完成标记后保留新组及所需旧现场。保留 WAL、日志损坏、回执失败与拒绝写入的断言。

**计划记录。** `backup_chain.SCHEDULE_STORE_LOCK` 是进程内共享可重入锁，包住实际文件读与原子替换。成功和失败在锁内重读、核 revision 并提交，成功还要 enabled。设置保存按最新记录保留已完成点，推进 revision。V 在一次中间稿将旧成功写者停在 save 入口，宿主已退出仍能写盘。又注入仅针对计划文件的替换失败，同一操作出现 unknown 和 ok 两条终态。两项均退回 OC。最终退休标志按宿主锁再计划锁更新，停止工作线程和清扫在外。无反向取宿主锁的操作。写入失败仅记录固定码 BACKUP_SCHEDULE_WRITE_FAILED，不含路径与异常文本，不重发备份。文件系统的受限补发见下。

- CC 初稿用未经过 ScheduleStore 的裸句柄，另一例等待超时后未实际落盘。V 排除复制未完成时的未发现节点，复核 `ccTrial05b` 一败、一例超时后表面通过。改用真正的读者、两方写入完成证据和独立释放事件。`testgate-schedulegate-red` 两败，`testgate-schedverify-green` 两过，再进入 F。
- F2 上 V `R24overlapLock` 实测读者见首次完整记录，释放前没有原子替换，补跑后新读者见第二个包。`R24revision` 最终为 revision 2、禁用，`R24retire` 最后一次获准写在退休返回前，随后成功与失败均不能再写。`R24permissions` 核新文件与已有普通文件均受限。`R24persist` 对计划文件注入拒绝，第二包保留、成功点不推进，恰一条备份成功终态及一个固定码告警。进程外未共享读句柄仍可导致真实写入失败，未承诺跨进程互斥。

**更新取消与联接。** 取消测试初稿在原终态等待后另加 5 秒，退回。最终保留 1 秒取消响应，终态和 join 共用原 8 秒，不延长服务端 10 秒屏障。V 在 `R24cancel` 暂停终态发布后的工作线程，确认测试等待退出，响应已关闭、暂存已移除、服务端未主动放行。两处 mklink 捕获改为直接保留原始字节。CP936 下联接真实创建且退出码 0，仍拒绝越界和保护哨兵。未修改下载、更新服务或系统代码页。

**Windows 拒绝替换文件时的行为。** F2 限计划配置文件的原子替换。仅错误 5、32 可在校验后对原临时文件再尝试一次。复核临时文件身份、单链接、权限、字节和目标的原缺失状态或原身份、长度、时间与内容摘要。不得再次写包、延长等待、放宽权限或循环。第二次成功报固定码 BACKUP_SCHEDULE_PUBLISH_REISSUED。无法核实时保留首错，不移除未知文件。

| V 独立试验 | 观察与判定 |
| --- | --- |
| `F2throw`、`F2ident`、`F2edge` | 目标新出现、消失、换身份、保时间改内容，临时文件被换、同字节换身份、碰撞、硬链接、超限和不可核验等反例均保住受保护对象。可安全补发的情形核实际替换次数及日志 |
| `F2burst` | 对同一计划预设 320 轮，227 轮并发配对完成后，在下一轮**单独重新启用**时遭 WinError 5，进程退出 1。现场仅有配置文件，仍为 revision 454、禁用，保留成功名。没有到达下一对并发动作。该压力试验未跑满，不计通过 |
| `F2trace`、`F2denySolo` | 单调用者连续保存 1,200 次，1,181 次直接写入、12 次首拒后写入、7 次连续两次错误 5。七次均明确拒绝、原字节不变，最终 revision 1,194。另持真实不共享删除句柄使写者连续被拒，保留上一成功名，释放后显式保存成功。原首败未记录第二次系统调用，无法指定占用者 |
| `iso24` | 另设 320 个独立起始目录，逐对暂停旧成功写者后提交禁用。320 对均按成功记录、设置更新的顺序各写一次，落盘 revision 2、禁用、成功名保留，零遗留临时文件。与连续更新同一文件的压力试验分列 |

签收范围为进程内锁序、可见拒绝与失败保护。Windows 仍可能拒绝保存。成功打包后若成功点写入被拒，正式包仍保留，旧成功名不变并有固定码告警。不能据此承诺任意占用或连续高频写入都能成功。

### P1.2 业务操作、恢复和重开

本轮以 P1-F1 的 A、B、C、D 为合成角色，固定 2026 年 10 月 19 日和 25 日、当地时区、两学期和历史班名。以下为 V 在 `V/ev` 下的独立重放。`F2` 与 24 日补验的 `R24` 均对应同一最终候选。引用参考夹具时重新建档，并用新的探针直读库、资源或服务返回。

| 场景 | 实际操作和持久结果 | 相对证据 |
| --- | --- | --- |
| A1 | A、B 两档案各自同日 POST 201 后 200，返回同一日计划。按 1 保存到 2，旧基准拒绝 409 VERSION_CONFLICT。预览并恢复 1 到 3，同请求重放仍为 3。各自重开只有一份有效计划和三版，指向恢复内容，班名中一班，两档案 ID 不同 | `F2A1` |
| A2 | V1、V2 对应当时的日稿 2 和 3。重开后核候选、周稿、来源与游戏文字。V2 改来源重算摘要、V1 错 schema 均被 WEEKLY_AI_INPUT_INVALID 拒绝。篡改包逻辑校验失败。合法包恢复后逐版相等 | `F2seed2`、`F2A2` |
| A3 | F1-U 发送一次，结果未知，候选 0，再试须确认。F1-R 在写结果时中断，dispatching 状态不可重跑，解除故障后原结果落盘、候选 1。两例重启发送数均为 0，未采用没有正文推进 | `F2seed3` |
| A4 本机 | 失答后返回 422，本机旧计划可读，保留原请求和核验凭据。重试复用两者，完成 200 后待决清零。另建新档案后旧请求返回 422，保留新待办 | `F2seed4` |
| A5 档案 | 实际制作两个完整包与旧增量链，分别验证完整包和重建包。0030 库摘要相等。日计划 1、日稿 2、周稿 3、确认 1 指向周稿 3，模拟任务和候选各 1，观察资源 2。缺原件时拒绝，重开后数量、指针和图片摘要不变。错父与错链另见 T1 | `F2seed5`、`F2A5` |
| A6 本机 | 核个人补充、确认版本、跨园班与错误版本拒绝。另接下一表 A4 的实际在线重置结果，解析重置前后 DOCX 的正文与表格 | `F2seed6`、`F2A46`、`R24A46v24` |

**A4 后接 A6。** 两次各建独立 MySQL 0015 业务库，A、B 在同班同周产生共享周稿、确认、活动及同事操作。重置和后续读取使用同一批业务对象。V 通过真实服务与库完成写入，受控响应接入本机代理和导出。没有调用真实园所端点。

| 核对点 | 结果 |
| --- | --- |
| 业务重读 | 重置前后 B 所见确认和活动内容摘要不变。作者可空，实名与匿名混排，详情可读。不得以匿名项的作者身份修改。个人栏目未进共享，Word 仅有 B 的补充，正文摘要一致。错班、错园、错个人稿、错确认和过期版本被拒 |
| 回执 | 核确认操作顶层与保存操作嵌套的 confirmed_by。新重置后，落库、查询、同号重放、代理四处皆空。模拟合法存量时库内仍为原值，后三处皆空。核请求参数指纹与存量快照未被读操作改写。错参重放 REQUEST_CONFLICT，越权回执 OPERATION_NOT_FOUND。必需字段缺失和非法类型拒绝 |
| 故障和锁序 | 完成回执插入前故障，事务回滚，整组记录摘要未变，后续显式重试成功。保存或确认各与重置交换先后共四组，实测后到者等待，最后落库和返回均无署名。两教师并发重置均完成，二人和相关周操作记录清零，两份确认保持匿名 |
| 后续风险 | 原协议仍能删除教师。本次只验证匿名共享及原协议恢复。P3 须先保护已关联账号、处理旧客户端和清空请求，再考虑个人档案开通 |

V 在 `R24A1`、`R24f1_a2` 至 `R24f1_a6` 另起新根复验。两次 A4→A6 中，重置前后导出均为 200，正文摘要 `2b6c8f0ec2299ad6…`。第二库执行前只含初始种子行，执行后 9 条无教师列的完成回执，库头、权限与表结构复核见 `G/a24before.log`、`G/a24after.log`。只对照生成的文档内容，没有在 Word 中验排版。

**A5 路径与包。** V 的 `R24short`、`R24259`、`R24260`、`R24261`、`R24263` 各自按普通绝对路径实际测得 234、259、260、261、263 字符，逐档核 8 张衍生图的打开与释放、16 个载荷、正式包、空目标、重开与独立冷开，正常终态无本次临时副本。核 F2 模块来源及测试子进程。取消、并发抢占同名目标和包损坏在 `F2negCancel`、`F2negRace`、`F2negCorrupt` 验证。两向互读见 `F2readsS`、`R24SreadsF`。S 恢复 F2 的包后仍有原版那一个核验目录，不把 S 当作修复版。OC 另用独立根完成四档长路径及两向恢复，跨版本制包的 208 字符普通路径不折算为长路径证据。

### P1.3 平台边界和双库事务

V 在 Windows 与匹配锁的 Linux 各设 9 个冷进程场景。Linux 先按 F2 清单逐个核对 backend。`V/ev/F2w0` 至 `F2w8`、`V/ev/lxF2` 与 `V/ev/lx24` 记录参数、模块、文件来源、异常栈和副作用。Linux 由 `env -i`、独立 HOME、`unshare -Urn` 和审计钩子隔离。按预期结果判定，负对照的退出 0 表示成功捕获既有阻断。

| 入口 | 两平台对账和后续边界 |
| --- | --- |
| L1 | `prepare_content` 通过 d1、d2，两种列表、对象、布尔、整数错误字段均拒绝。`default_state`、`build_calendar_candidate` 实际生成 10 月 19–25 日七天，首日教学、末日非教学。另用内存行验证 `explain_range` 的可选日和周次投影。日历及日稿各引入 13、3 个 app 模块，两端集合和业务输出相同 |
| L2 | 原模板经 `generate_daily_export_docx` 渲染，正文 XML 摘要 `b8e058245a3acc91…`。36 格、2 个表外段落，核园名、班名、教师、第 8 周、19 日和第 11 格（从 0 起）的“比较两种树叶”。日导出与审议分别引入 2、5 个 app 模块。审议生成器仍反向依赖 `app.local.curriculum_content`，拆出内容校验后再接服务 |
| L3 | Windows 可导入本机入口。Linux 的 local.app:26 经 api:34、config_ai_service:29、ai_config_service:59 首阻于 credentials:195，直接导入 local.runtime 阻于第 68 行，均为导入期 ctypes.WinDLL。旧 app.main 及 services.calendar_read_service 在两端均带入 app.config 和 app.database。local.calendar_read 可独立加载。后续由服务注入配置、会话、日历和凭据接口，原生能力留在 Windows |
| 副作用 | V 成功试片记录的写文件、读 dotenv、子进程、建目录、改名、删除和网络请求事件均为零。成功试片未加载旧配置、数据库初始化模块、凭据、runtime 或原生窗口。入口探针仅导入，未启动真实服务 |

Windows 的 `F2w5`、`F2w6` 首轮退出 1。导入 SQLAlchemy 期间，Python 的 platform 查询系统版本，尝试在 subprocess 准备阶段读写打开空设备，被审计钩子拒绝。尚未定位到应用平台边界。相同守卫及脚本在独立冷进程 `F2w5check`、`F2w6check` 分别实际导入 runtime 和 app.main，后者确实带入配置与数据库。Linux 两轮均逐一捕获预期边界。环境查询的间歇行为保留，不视为应用已消除平台依赖。

Q 的试验表单独建在隔离库，未写迁移。单教师 SQLite 原模型按班级、日和有效状态约束，Q 试验另含园、教师。`V/ev/F2Q` 使用独立连接、SQLite 外键和条件唯一索引，MySQL 两个专库使用 InnoDB、有效行生成列与唯一键。复读时同时核版本和指针。

| 项 | V 实测 | 交接 |
| --- | --- | --- |
| Q1 | SQLite 延迟复合外键允许先指向将写入的首版。MySQL 立即拒绝 1452，改为同一事务内父行空指针、首版、回填指针。提交前另一连接均看不到半成品，重开一条父行、一版及一个相符指针 | P3 在提交前核指针完整，事务外不得暴露空指针 |
| Q2 | A 同键重复被 SQLITE_CONSTRAINT_UNIQUE 或 1062 拒绝。B 同班、D 异园可各建一条。另一日期先失效再新建，旧版本仍在且仅一条有效 | 身份和有效性同时入键 |
| Q3 | 同键竞建后只余一条，按旧版本竞写只推进 1→2，竞争者更新 0 行后回滚，无多余版本。SQLite 等约 0.28/0.28 秒，MySQL RC 约 0.22/0.23 秒，RR 约 0.23/0.23 秒 | 时间只描述本轮事件交错。冲突须可辨认并重读 |
| Q4 | 写父行、写内容、回填指针后提交前分别中断。外部连接在事务中与回滚后均与前态一致。错指针被 SQLITE_CONSTRAINT_FOREIGNKEY 或 1452 拒绝 | 保留约束和三处回滚 |
| Q5 | 提交前后新连接看到完整 2→3。再写第 4 版，读事务在 RC 看到 4，在 RR 仍为 3，结束后均见 4，正文同版。`V/ev/F2Q5`、`R24Q5` 另用本机实际写事务与屏障，已有写者时快照未生成，新写被 LOCAL_BACKUP_BUSY 拒绝。提交后快照读到两行和一致指针，完整性 ok、外键零异常 | 本机屏障不跨服务器工作进程。服务端一致性与备份另定，不把试验表当线上设计验收 |

CC 的 F2 专库首轮在 JSON 输出后因仓外脚本缺少 sys 导入而退出 1。即使离线断言成功，也排除这对库的通过结论。12 月 24 日改用新实例的两个零表库。实例准备时首次沿用错误的迁移输入目录，尚未建库即停止。核定容器、套接字及 CC 的 F2 后继续。CC 的只读预检首轮有脚本语法错误，修正后先核库，再对 RC、RR 各执行一次，双流、退出 0 及独立断言见 `CC/runs/F2q24`。两库均实测竞建 1062、竞写一方更新 0 行、三处回滚和读可见性。V 只读复查 `G/q24before.log` 与 `G/q24after.log`，各有 9 条父记录、7 条内容记录，按场景区分约束单测与完整计划。另核 OC 的 SQLite 试验与 V 自建的双库结果。

### 证据索引与交接

- 仓外相对路径以 `kgcl01` 为根。`G/index24.txt` 收录 858 份主要证据的相对路径与 SHA-256，索引摘要为 `f684016d8d6b07686670e6a1ae1bf440b2128ec82b0c06a67034b1d6985ebaa7`。E1 位于 `kgcl01/G` 的 RUN.txt、id24.identity、F2-freeze.log、F2-patch.log、F2.json、F2-source、linux-setup.log、linux-pre.log、q24before.log、q24after.log、a24before.log 和 a24after.log。原始提示词、命令、起止和返回值按 OC0–12、CC0–7 分段保留。原生会话退出码与测试进程退出码分别核对。
- OC 见 `OC/F2-final24.md`、`OC/evidence/F2-*` 和各运行代号的 JUnit、双流、包与指纹。CC 见 `CC/F2-g3.md`、`CC/F2-final24.md`、`CC/runs/F2` 与 `CC/runs/F2q24` 的独立断言。V 的 E2–E4 见 `V/ev` 对应代号的 begin、end、out、err、输入副本和独立数据根，Linux 用 start、end、exit。失败根和未知遗留不清理。数据库核对结束后按容器 ID、镜像和套接字挂载核实，停止本轮三个转发端口和三个 MySQL 实例，保留隔离库。
- 当时建议按 [P1-INTEGRATE-01](#p1-integrate-01-开发线整合与双会话交接) 先整合到实际开发线。P2 交接页面入口、桥、会话与档案边界。P3 交接旧重置删除教师、身份防护和双库事务风险。未启用个人在线写入或正式迁移，未执行产品构建、真实 AI、真实同步、签名、推送和发布。

## P1-INTEGRATE-01 开发线整合与双会话交接

### 冻结依据与权限

2026-12-24，按 `git show ae4b465cd5950826751035dc4cb1d3e8ab3cbff1:docs/tasks/current.md` 中的 G0–G4 执行。R 为该 docs 提交，S 与 B 均为 `b512c48c29862e89d3bae6ebd0745323f153b0d4`。本轮授权本地普通源码提交、整合到 dev、隔离 Linux 锁依赖与 MySQL、复验后启动 P2/P3 技术交接和 docs 提交。未授权远端推送。原生 OpenCode 使用 `opencode-go/glm-5.3`，唯一源码 Git 执行人。原生 Command Code 使用 `deepseek/deepseek-v4.1-flash --effort max`，只读源码。Codex 负责逐步门禁、独立复验和文档。

- 仓外新根 `ki01` 下 G 保存冻结、双流、起止与门禁。实值表 `G/RUN.txt` SHA-256 为 `0cd2c03901e7af71a3ae9c555f97c71194aa1d7370ceadcd8af84662ab6f85b4`。OC、CC、V 分别使用自己的归档、恢复目标、运行目录和凭据。原始材料只在本机。启动时逐树核工作树清单、HEAD、索引、未跟踪和在途操作。六个修复树仅有核准修改，dev、main、docs 干净。nightly 和其它工作树原样保留。
- 同一 B 归档 1,233 个路径，SHA-256 前缀 `bad3358a84fc1472`，清单 `02b273ed606df334`。P1-F1 `5d7eaf0edbdb1d9f`，HKO 200 份 `bab90dedb91ce5c3`，日模板 `6066515516209824`。重新只读核对 1.0.4-test.20261220v1 的 public-verified 安装器和更新 ZIP，分别为 `24536dcab869f755`、`7b00f6452cb3e05a`，与前述留样一致。
- Windows 11 26300 x64、标准 GIL CPython 3.14.10、Node 26.12.1。桌面和协作锁 50 项相符。每次运行先启用独立环境、禁 dotenv 与字节码，验证 Python、Node 及子进程拒绝外联。仅限受控测试回环、合成凭据、受限权限及联接夹具。Linux 两个新环境按 backend/uv.lock 离线安装，28 项一致。Ubuntu 进程在独立网络命名空间中运行。MySQL 8.4.11 两个新实例禁外网、禁数据库 TCP，由本机受控代理连接专有套接字。锁定初始化账号，每个别名单库权限，外键与唯一检查均开启。
- 准备阶段的目录误认、清单默认编码和 WSL 脚本行尾错误均留在 G。改查真实候选文件，显式读 UTF-8 并用 LF 传递脚本。仅在本轮实例的套接字目录给专属组穿越权，逐库核权限后才放行。旧库、旧结果及首败目录不作测试输入。
- 开工图谱 `kgm-dev1212` 为 12 月 19 日快照。复查 43 条路径及三个范围后按实际文件补核。例如 `RestoreCore.install` 通过 `_service()` 调用保护捕获，不能依据图谱零入边删除。

### G1 与 G2 提交对账

两名执行者和 V 分别核过六组差量。OC 按分组重建，CC 从 B 独立归档应用组合补丁。V 二进制读取原文件，同时按分组和整包执行 `git apply --no-index --whitespace=error-all` 的检查与应用。各组 `git diff --binary --full-index HEAD` 与冻结补丁逐字节相符。全量、差量和补丁三项 SHA-256 分别为 `8af101e878979f72774dce203913f119ac74a5e39eab301aa08b7caac6002fc0`、`547410e10af4f28a74eeeff339139e189445f20d1f9ece71a77bfe679f0d7dab`、`3bb840daaf5f3a98bb9393dce18b33608bfac113eff8833b624f349b6b79544e`。

| 父级均为 B 的本地分支 | 文件 | 提交 | tree |
| --- | ---: | --- | --- |
| fix/reset-anonymous-shares | 16 | `a3b0e87706d15cbb076308308a2903fd2ccd5c8c` | `f8d06bf497dcf549b414bbb4e04d217ca3404f1a` |
| fix/backup-long-path | 4 | `600b1028df1a89a94a70449c51919f7b707a1666` | `b058208f9e10b6f83b1dbbcb433770ab14331a3a` |
| fix/restore-protection-cleanup | 2 | `42b8f74a46d75c1fe40ef72a8d8e5bbbd8cdad29` | `e4c07e6f1987ac6c17b79f9102b86b77b33f53bb` |
| fix/scheduled-backup-success | 3 | `bbd63a291d406c12e4d7a31f79b5083dd38c529a` | `d25af93bf6549ec49e2cd2854cd62062a75e1560` |
| fix/update-cancel-wait | 1 | `c1584114d59b88947dea0e1982ba79bc3812954d` | `bd3cbfd33cae8a4a0da521ae59be0cfc89b40cc1` |
| fix/junction-output-capture | 2 | `7802b8ed5bcc85503ea7516d29163e7d2c1830ef` | `c8f4062cb9b1f9491d4bbf67a04f5a1923655d42` |

- **实际 dev** 为 `706dd3a572d4b1acd4b60b6b9ed560d63d225af6`，tree `f73259729d8494e2cec4bac48ec824cffe62b676`。第一父级 B，后六个父级依表序。OC 按逐次实值单核每个路径、模式、原始字节、blob、暂存检查和 write-tree。Codex 逐次重读全部 1,233 条目及余差后发下一单。dev 另行核准，通过 `git merge --no-ff --no-commit -s octopus` 后先核暂存与父序，再普通提交。六个分支保留。需要退回时先冻结现场，B 可重建原版，六条分支可分组重放。整合提交可按第一父级另做逆向提交，重验受影响路径。未回退或重写历史。
- **文件核对** 共改 27 个路径，新增 4,361 行、删除 87 行。其余 1,206 个文件及全体模式保持不变。末两组在 `desktop/tests/test_update_u1.py` 的联接与取消节点同时存在，SHA-256 前缀 `1adeac8eee0d1723`，blob `9f4425416e89a00d4dd8537d5aaa3df1c55506d4`。
- **行尾** `backend/tests/local/test_restore_core.py` 原始 B blob 为 1,091 个 LF。F2 工作树为 1,091 个 CRLF 和 721 个 LF，摘要前缀 `4e043ee27dccab55`。dev 的 Windows 归档为 1,812 个 CRLF，摘要前缀 `b13a8703fc1f4c39`。还原为 LF 后两者字节完全相同，blob `4e6264873831eb9a8da6b6647228212a4bc5ea18`。三方另取实际 dev 归档 `a410a8d7cd0c24f84f9a270c780434a1f888e2e66419797cb6560f9b42d608c3`，清单 `5ce953b17e680ddebd1fedc2b6f49d6a59a985569866a123459dde0132ba54c3`。下文各根中的 F2 目录为本轮新导出副本。
- **预演首败** OC 初报行尾误读，仓外重建先后遇到路径索引、集合序列化、混合行尾和缩写索引行比对错误。在 `g1/run-20261224-194333` 与 V 的 `G/gate2.log` 对齐。CC 的 `g1/result1.json`、`result2.json` 核到 27 个新旧 blob。首次写前门禁把字节串与文本比较，停在 HEAD 校验，无暂存。OC 修正检查工具后原门禁通过，见 `g2/run-20261224-195012`、`G/steps.log`、`G/int.json` 和 `G/pack.log`。

### 实际集成树回归

2026-12-24，时间为 UTC+8。OC、CC 的报告见各自 `g2.md`。T1、T2、T4 均使用隔离解释器 `-B -m pytest -p no:cacheprovider -W error::pytest.PytestUnhandledThreadExceptionWarning`。两端 T3 均为独立的离线依赖目录。下表不把子测试、独立复核和重复执行累加成通过总数。

| 套件 | 原生执行结果 | Codex 独立证据 |
| --- | --- | --- |
| T1 本机 | OC `r72778fd`，19:55:48 至 21:42:28，`backend/tests/local` 发现 2,503，2,502 通过、1 跳过，另 1,005 子测试通过、194 警告，退出 0 | JUnit `3b07c158ff018008`。V `F2key1` 14 文件 262 通过、40 子测试通过、48 警告，含保护、崩溃、快照、长路径、旧链、匿名共享、重置及来源恢复 |
| T2 桌面 | OC `rdd67385`，19:55:50 至 20:06:06，`desktop/tests` 发现 1,439，1,429 通过、9 跳过、1 未选，另 3 子测试通过、8 警告，退出 0 | JUnit `e05ae8dede8ce484`。V `F2key2` 10 文件 306 通过，`F2powershell` 4 项解析和拒绝路径通过。核对两份 JUnit 均无失败、无错误，两份标准错误均空 |
| T3 前端 | CC 20:07:33 至 20:19:05，依次 `npm run typecheck`、`npm run test:d1`、`npm run test:baseline`，全部退出 0 | V 逐条独立运行同三条命令，均退出 0。两方 34 个 D1 文件包含于 79 个完整基线文件，磁盘清单与 PASS 逐项相等，三条标准错误均空。日历 73,049 行、7 项及跨时区对照通过 |
| T4 协作 | CC 20:02:19 至 20:04:02，`backend/tests/collaboration` 无库 202 通过、36 跳过。再显式绑定不同空库与现行库，238 通过、无跳过。各另 75 子测试通过，退出 0 | JUnit `1676af88bd7bd6c8` 与 `6eec8694a6cd640c`。V `F2nodb`、`F2realdb` 计数相同。CC 与 V 各自的 A4→A6、MySQL RC/RR 和 Linux 冷进程均完成。CC 七个冷根各核 577 个后端文件 |

**发行条件。** 逐项对照[上轮的 11 个条件节点和补验方式](#发行条件节点逐项处置)，与此次实际 JUnit 和未选参数一致。T1 缺正式提示词 v13 原件。T2 缺 D2 原验证包 1 项、Inno 工具链 5 项、NSIS 2 项、WebView2 安装器正例 1 项。另 1 项需用 PyInstaller 真构建主程序和助手资源探针，显式未选。27 个路径未改变这些材料的签名、安装编译、PE 资源、宿主归档或运行库钉住逻辑。更新与联接变化均在测试节点，已直接实跑。11 项保留发行未验，不用于证明本轮通过。发行验收人取得原材料和当轮权限后按原表补验。

**探针首败和恢复依据。**

1. CC 的 `f2-t4-schema` 正确输出表列后以退出 1 结束。它误要求 0014 套件执行后仍无数据。预检实证运行前零表，0005 已插入单例，实库套件还写入测试数据。CC 对保留的 JSON 独立核结构，V 的 `F2postChecks` 用自己的新连接复读，两边 0014 的 9 张非空表及行数一致。仅据预检、运行日志和实库重开签收。未清空或重跑失败库。
2. OC `rbf9748b` 旧组合探针要求拒绝显式空署名，违反本次匿名合同。T1 明确通过 `test_explicit_null_confirmed_by_accepted_but_missing_or_bad_type_rejected`。V 的 A46 同时核保存与确认回执。新清空后的存储、查询、重放和代理无旧身份。构造的旧存量仍有原 ID，但后三个读通道均屏蔽。存量清洗和恢复后再核另列 P3 风险。OC 的旧进程顺序探针初次缺少后端导入根，另根 `r018cce4` 留下就绪后再启动助手的双流和结果。
3. OC 与 V 的第一版发送探针直接查询尝试表不存在的 task_id。V 改从执行表关联。第一次重放有一次未发送的启动尝试，标记序列为 0、1，仅一次 sent，单次尝试断言失败。再在两个新根分别验证，`F2notSent3` 延迟 850 ms，停在分配后，未就绪、未标记、未发送，状态 paused / not_sent。`F2marked3` 无注入，ready、marked、sent、persisted 顺序成立，唯一一次已发送超时为 outcome_unknown，两例候选均为零。原 600 ms 预算的 `F2exactDeadline` 和 T1 原节点通过。保留时序敏感性，不推断任意负载下的耗时。
4. V 的 A1 两个独立档案分别验证旧基准 409 和恢复重放仍为 v3。A2 重开核 V1、V2 的周稿及日依据摘要。A3 的 F1-U 标记和发送各一次，重开仍未知，无重发。F1-R 在落盘故障解除后恢复成功，只生成一份候选。A5 完整包、增量链和附件缺失分别重开，缺件返回 RESTORE_PACKAGE_INVALID，原库、历史和图片摘要保持。见 `F2A1`、`F2seed2–6`、`F2A2`、`F2A5`。
5. `G/post.log` 复核 OC、CC、V 的基线与实际归档各 1,233 个文件，未发现增删或内容漂移。三方各记录自检 DNS 拒绝 6 次、连接拒绝 6 次、Node 拒绝 4 次。各运行根日志还记录 cmd.exe 子进程拒绝，OC 39、CC 9、V 18 次，其中 T1 主进程 3 次。受控联接及权限用例已实跑，未放宽守卫。两个 MySQL 容器均正常停机，转发已关闭，保留现场。

### 故障、恢复和平台的独立复核

以下均为 V 在本次开发线新副本的实测。括号中为 `V/ev` 下的证据名，省略本轮目录前缀 `F2`。每个 Windows 动态项可以从 begin 和 end 追到独立运行根、命令、时间、退出值、out、err 与守卫日志。

- **定时成功记录**（overlapLock、revision、retire、permissions、persist）。另一读者持锁时不发布半条记录，释放后读到新包。变更设置最终为 revision 2 且停用。退休前已取得锁的操作先完成，退休返回后不再发布。持续拒绝时第二个正式包仍在，成功名保留旧值，终态只有一次备份成功，另记 `BACKUP_SCHEDULE_WRITE_FAILED`。包已生成与设置已保存分别核对。
- **替换与异物**（throw、ident、edge、burst、deny、publish）。复核临时文件与目标的身份、内容、链接、权限和首错。同一路径 320 对读写，最终 revision 640，出现两次受控补发告警。真实占用导致两次替换均拒绝，配置字节和 revision 1 不动，释放后另一次明确保存才到 2。另做 100 次设置变更，100 次写成。重试计数只描述本机本次运行。
- **取消与更新**（soloSched、soloCancel、soloJd、soloJb、cancel、ready）。先单跑四节点。两处联接创建及越界保护通过。暂停线程时已发布取消，响应和暂存已释放，随后等线程退出。更新负例记录旧进程启动、就绪、助手启动、未知结果的顺序。未知库头未回退，原进程退出 0，标准错误空，SQLite 完整性 ok。仅使用源码中的合成进程。
- **恢复**（short、259、260、261、263、negCancel、negRace、negCorrupt、reverse、fault、identity、readS、SreadsF）。短根与四个长度下重开，日内容 4、周内容 2、确认 1、观察原件 4、衍生件 8、倾听 2、倾听附件 4。复核指针、原图、冷开、外键及临时材料。B 在 259 和 dev 在 263 新制的包由另一版本核验、恢复及冷开。取消、改名竞争、损坏均保留原件和域外哨兵。非空目标的保护包可恢复回旧档案。释放失败与目录换身份各保留 24 份现场材料，独立重试成功且未误删异物。
- **共享和重置**（A46、dual、dbpost）。0014 库的 `teacher_start_over_receipts` 为六列，主键 teacher_id、request_id。0015 库的 `start_over_receipts` 为四列，以 request_id 为主键。两者均有 25 张表。用错凭据不返回完成回执。回执写入前注入故障，独立重读数据不变，另行重试成功。重置与同事保存、确认各交换先后顺序，四次均观测到等待，落盘与读取署名均为空。双教师同时重置后两名教师和双方私有操作均删除，共享确认保留。**旧路径仍可删除教师。** 禁止直接用此路径管理有关联个人档案的身份。
- **数据库**（Q、Q5）。SQLite 可延迟校验首版外键，MySQL 的相同顺序报 1452。先建允许空指针的父项、插入内容再回填指针，可在同一事务提交。外部连接看不到半成品。同键创建只有一个成功，MySQL 另一写入报 1062，旧版本竞争的另一更新影响 0 行。三个注入位置分别回滚，错误引用拒绝。读已提交在原事务见 v4，可重复读仍见 v3，重开均为 v4。本机快照在已有写提交后进入，快照完整性 ok，无外键违规，竞争写入报 LOCAL_BACKUP_BUSY。试验表不作为产品迁移。
- **冷进程**（I01、linux.log）。Linux 九个入口独立执行。教学日与非教学日、合法和损坏日稿、日模板 36 个单元格及 2 段、审议生成器对 local 的反向依赖均有记录。导入本机 app 与 runtime 触发 WinDLL 缺失。旧 main 与 calendar_read_service 导入会加载旧配置和数据库模块。未启动真实服务。

### G3 双会话交接与 G4 签收

本轮复核 [D01–D18](../specs/unified-desktop-web-p1.md#四p11-依赖写入和回退清单) 时，S 与 B 无差量。逐项对照[候选写入与回退台账](#p11-入口写入和回退复核)及上述 27 个路径。开发线没有引入 F2 以外的装配、写入或迁移变化。

| 开发线出口 | 本地 dev@706dd3a 的结论 | 适用范围 |
| --- | --- | --- |
| P1.1 | 通过 | E1。六组可分拆复原，27 个路径与所有未变文件、模式和父序对账完成 |
| P1.2 | 通过 | E1、E2、E4。T1–T4、A1–A6 和受影响回归通过。保留上列时序现象、首败、11 个发行条件项和旧重置限制 |
| P1.3 | 通过 | E1–E3。L1–L3、Q1–Q5 有实际平台和双库证据。Windows 专用导入与旧配置的副作用已定位 |

在 T1 收尾和独立复核完成后，由原两名执行者按同一 dev 树启动技术交接。CC 于 21:44:45 至 21:50:52 交 `CC/p3a.md`，OC 于 21:45:29 至 21:52:05 交 `OC/p2a.md`。两次均退出 0。双方只读代码，未实施 P2、P3 产品、测试或迁移。

- **OC → P2a，D01–D06。** `frontend/d1.html` 与 `src/d1/main.ts` 装配 D1。`App.vue` 现有启动流程在 `bridge.ts` 等待 `window.pywebview.api`。`client.ts` 之外还有周计划、协作、审议的直接请求和宿主另存、导出通道。核对 `d1_server.py` 的本机应用、精确来源及启动令牌，`d1_host_api.py` 的关闭协调，`leave.ts` 的编辑检查及本机单一档案。会话、编辑器和档案各有不同的失效时点。P2.1、P2.6 首先验证无桥启动、越权拒绝、迟答、关闭失败与重开。未把现有代次机制判为已完成跨端隔离。
- **CC → P3a，D05、D07–D11。** 先验证独立 Linux 生命周期与 P3.1 库头识别。0014 按教师和请求定位，0015 用请求和验证凭据查已完成结果。0015 脚本会删除旧表，有存量时须保全回执并先确定转换办法。`local/reset_service.py` 经协作代理调用 `collaboration/start_over.py`，旧路径仍删除教师。P3.5 要求旧清空与开通在同一教师身份上串行并重查关联，两个先后次序都不能留下孤儿。关联保护、撤销与丢答核对完成前禁止开通。P3.6 需按园、教师、班和日期验证唯一性，再验同号重放、版本竞争、首版指针和失败回滚。以上新保护尚未实现。
- **共同样本。** 双方对齐 S1、甲园、A、101、PA、W1、会话 7、编辑器 3 和 2026-10-19 的日稿。O1 以基准 1 写 H2，提交后丢答只能核对原 v2。区分同号换文、旧基准、撤销、错身份、换站和迟答。首轮独立切片、文件分工、负例和两份执行提示词见 `git show 4ae77f77e3900e214d0f4489ed1ed2c163b576d5:docs/tasks/current.md`。

本机 `ki01/G/index-final.txt` 按相对路径列出 1,540 份材料的 SHA-256，索引摘要为 `fc4d62b9137332772b1978c1589efc5fc843ca76d5b78ce006db7eb894aa07e8`。核对时由 `G/RUN.txt`、`G/steps.log`、`G/post.log` 进入两方 `g1.md`、`g2.md`、交接报告及 V 的独立证据。原生会话标识、双流和未脱敏现场留在本机。仅本地提交，未推送，未改 main 或 nightly。E5 的实机、Word 与教师体验另验，Windows 10、WPS 和干净机条件未补。未连接真实服务、执行真实 AI、安装升级、打包、签名或发行。
