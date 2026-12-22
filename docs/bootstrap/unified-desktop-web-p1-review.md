# 统一教师端 P1 复验记录

2026-12-22 · [P1 详细计划](../specs/unified-desktop-web-p1.md) · [验收标准](../specs/unified-desktop-web-acceptance.md) · [依赖审查](unified-desktop-web-dependency-review.md) · [下一轮运行单](../tasks/current.md)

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

- 先在 `fix/reset-anonymous-shares` 复现并处理同事回执残留和空署名读取。长路径备份另用 `fix/backup-long-path`。两个分支都没有启动。下一轮的人员、读写边界、样例和补验要求见[运行单与两份原生提示词](../tasks/current.md)。
- P2 后续评审范围为 F/main.ts、App.vue、bridge.ts、client.ts、leave.ts、editorAutoSave.ts 及直接请求点的入口、会话代次和档案边界。桌面保留回环与原生能力。P3 先定义账号、成员、个人档案和旧重置的互斥规则，再讨论首版指针及同步事务。当前不会把服务端删除教师解释为兼容保护。
- 本轮不覆盖 E5、安装包、系统 Word、教师实测、真实业务库、真实 AI、外部同步、生产服务或部署。两方未提交仓库文件。Codex 只在 docs 更新本记录和任务入口。dev、main、nightly 引用与开工一致，主工作树的原有改动保留。
