# 统一教师端代码依赖及改造范围审查

2026-12-22 · [ADR 0007](../adr/0007-unified-desktop-web-architecture.md) · [实施方案](../specs/unified-desktop-web-implementation.md) · [验收标准](../specs/unified-desktop-web-acceptance.md)

## 结论与先后次序

1. **保留现有桌面教学流程，先分离启动、认证和运行环境。** 直接将 D1 页面复制到 Web 会等待原生宿主。直接导入本地应用又会加载 Windows 运行库。
2. **先收紧旧重置和身份路径，再允许线上写个人档案。** 旧客户端重置会触达协作端删除教师身份。仅隐藏新版按钮保护不了旧客户端。
3. **先做日计划的事务与版本闭环。** 现有服务自行提交，若在 HTTP 返回后才追加待同步信息，崩溃时可能出现“内容已保存、没有待传记录”。保存、历史恢复、AI 采用等写入路径都需纳入。
4. **冻结旧教师入口，保留共用能力。** 旧目录中仍有被当前桌面端使用的内容规范、日历、Word 和模板。课程审议导出还存在反向依赖。
5. **完整档案迁移和个人 WebDAV 自动备份排在同步、附件和历史验证之后。** 设备副本可能只有当前学期和部分照片，必须区分本机恢复点、服务器个人包与整站恢复。

## 证据身份与方法

| 项目 | 本次范围 |
| --- | --- |
| 产品依据 | [统一方案](../specs/unified-desktop-web-architecture.md)原始分析基线 `611131e`，三轮 50 项决定 |
| 被审查源码 | `dev/0.1@b512c48c29862e89d3bae6ebd0745323f153b0d4`，开发集成工作树。审阅时干净 |
| 文档工作区 | 在存有三轮原稿的工作区编制，起点 `fix/stable-modules-1.0.0@c30f8f0`。下文路径与行号按被审查提交，不能拿当前修复分支的同名文件代替 |
| 差量 | 从 `611131e` 到 `b512c48` 有 4 个提交，涉及 63 个文件。含周计划来源与备份、执行器相关测试、前端生命周期及 Vue 零警告基线。未将其视为已重新发行的安装包 |
| 证据边界 | 只读依赖审查与文档核对。未启动应用、数据库迁移、构建、自动测试、付费 AI 或远端操作。所有新测试仍待运行 |

使用 codebase-memory 的 `kgm-dev1212` 图谱定位入口、调用和符号。会话连接中断后，使用本机已安装的匹配版本 0.12.1 CLI 只读查询。图谱生成时间为 2026-12-19 12:53 UTC，早于开发线最近变化。按前后端、桌面、协作、迁移、测试、依赖和相关文档选取 806 个路径，分 7 批核对覆盖。706 个路径未报告问题且元数据匹配，61 个元数据变化，24 个未记录新鲜度，15 个 SQL 路径部分解析。覆盖结果只用于定位缺口。

对上述路径补做源码或文本检索，专项阅读入口、事务、版本、关键 SQL、重置、测试条件及变更文件。图谱对 `daily_plan_service.save` 报告 0 个调用方，源码 `backend/app/local/api.py:895` 有直接调用，以下以源码为准。数量不代表完整调用图，也不包含模板版式、运行时动态导入或所有打包资源的证明。

### 复核口径

在仓库根按固定提交读取，无需切换分支。以下只读查询可复核典型证据。

```powershell
git diff --stat 611131e b512c48
git show b512c48:backend/app/local/daily_plan_service.py
git grep -n -E 'daily_plan_service\.save|expected_content_version' b512c48 -- backend/app/local/api.py
git grep -lE 'from app\.services' b512c48 -- 'backend/app/local/*.py'
git grep -lE '/api/local' b512c48 -- 'frontend/src/d1/*.ts' 'frontend/src/d1/*.vue'
git ls-tree -r --name-only b512c48 backend/migrations_local/versions backend/migrations_collaboration/mysql
```

| 范围及文件类型 | 文件量 | 文本命中与含义 |
| --- | ---: | --- |
| `frontend/src/d1` 下 TS 和 Vue | 90 | 27 个含 `/api/local`。14 个命中宿主或桥接线索，如 pywebview、hostGlobal、pageHost、HostApi、原生导出与 bridge 导入 |
| `backend/app/local` 下 Python | 135 | 43 个命中 begin_immediate、BEGIN IMMEDIATE、sqlite_where 或 PRAGMA。26 个命中档案上下文或 singleton，12 个关联 app.state.runtime 或直接导入本地 runtime |
| 同一本地 Python 范围 | 135 | 9 个含 WinDLL、windll、wintypes 等 Windows 线索，20 个含 `from app.services`。其中有条件导入和函数内调用，需区分导入时和调用时依赖 |
| `backend/app/collaboration` 下 Python | 34 | 核对独立应用和身份、班级、共享周、活动库、管理、提示词与反馈边界。不能推定已支持全部个人教学业务 |
| 测试文件 | 分列 | `backend/tests/local` 162、`backend/tests/collaboration` 17、`desktop/tests` 69 个 `test_*.py`。前端 `frontend/src` 79 个 `*.test.mjs`。均为文件清单，不是测试通过数 |

同一文件可命中多个模式。注释、类型、可选分支也可能命中。统计用于划分复查范围，不得直接据此安排批量改写。

## 调用链与改造清单

以下 `D` 指 `desktop/`，`F` 指 `frontend/src/d1/`，`L` 指 `backend/app/local/`，`C` 指 `backend/app/collaboration/`，`S` 指 `backend/app/services/`。符号与路径均相对上表提交。阶段编号与实施、验收文档共用。

### 入口、依赖方向和原生能力

| 编号 | 现有路径和事实 | 保留与改造范围 | 阶段 |
| --- | --- | --- | --- |
| D01 | `frontend/package.json` 的 `build:d1` 使用 `vite.d1.config.ts:13–17`，入口 `d1.html`，目标 chrome120。原 `frontend/src/main.ts` 是另一入口 | 从 D1 提取教师应用和组件。桌面与 Web 各自装配、输出隔离。Web 浏览器支持范围需实测。旧入口不追赶新功能 | P1–P2 |
| D02 | `F/App.vue:2582–2609` 的 bootstrap 等待 `bridge.ts` 中的宿主并取得启动令牌。该文件还装配关闭、更新、备份、待办和视图切换 | 拆分桌面启动与 Web 会话初始化。保留 `leave.ts`、`editorAutoSave.ts:31–109` 保存保护。按账号和页面代次丢弃过期响应；Web 不等待桌面注入 | P2、P9 |
| D03 | `F/client.ts:8–20,83,155,186` 使用 X-App-Session 与同源请求。`App.vue:1154`、`weekly.ts`、`collaboration.ts`、`curriculum.ts` 等直接使用本机路径 | 抽出教学接口与会话适配，覆盖 JSON、二进制、图片、进度和错误回执。不将本机令牌发给远程服务。检查绕开通用客户端的导出对话框 | P2–P7 |
| D04 | `D/d1_main.py:572,610,8126,8186,8297` 装配运行时、服务与窗口，`D/d1_server.py:21–58` 组合静态资源和 `create_local_app`。另有自测路径 | 继续内置页面、回环和原生能力。核对启动、重启、升级、恢复后的独立装配。受信任本机窗口才可使用 `d1_host_api.py` 与 `maintenance_host.py` | P2、P8–P9 |
| D05 | `L/app.py:144–216` 绑定启动会话、运行时和协作代理。`L/api.py:142` 从应用状态取 session。`L/runtime.py:68–69` 导入即加载 Windows 库 | Linux 入口独立装配，不导入本地应用。按请求注入已核验身份、存储和事务。保留本地 Host、Origin、令牌与发布模块限制 | P1–P3 |

平台依赖命中的 9 个文件为 `L/runtime.py`、`credentials.py`、`backup_fs.py`、`restore_fs.py`、`observation_assets.py`、`weekly_plan_export_service.py`、`ai_executor.py`、`ai_transport.py` 和 `ai_worker.py`。Linux 需分别验证冷导入、任务执行、照片读写、Word 生成和恢复，单独通过导入测试仍不足以覆盖函数内调用。

### 档案、数据和高风险写入

| 编号 | 现有路径和事实 | 保留与改造范围 | 阶段 |
| --- | --- | --- | --- |
| D06 | `L/profile_service.py:105–150` 用 `LocalProfile.singleton == 1` 读取本机上下文。多个模块调用 require_context | 保留单教师本机档案。在线采用园所、教师、稳定班级和档案范围。设备偏好及受保护工作副本独立，禁止把在线账号切换实现为替换全局单例 | P2–P4 |
| D07 | `L/models.py:253–306` 日计划按班级和日期设置 SQLite 条件唯一索引，内容指针有延迟外键。`L/tx.py:33–55` 以 BEGIN IMMEDIATE 与备份屏障协调写入 | MySQL 另定有效记录唯一性、内容指针写入顺序和并发检查。本人同日唯一必须含园所、教师、班级及日期。保留本地备份屏障 | P3–P4 |
| D08 | `L/api.py:750–778,887–905` → `daily_plan_service.create_or_open/save`。服务在 723、883 行自行 commit，782、862–871 行核基准版本与更新行数。历史恢复有单独操作查询 | 在同一事务接入业务写入与待传信息，不能在响应后补登记。分别检查创建、自动保存、直接保存、历史恢复、AI 采用、来源变更。幂等编号与内容版本解决不同问题 | P4 |
| D09 | `C/app.py:145–157` 挂载协作、管理、反馈、活动库、提示词等路由。`C/models.py` 有 Teacher、TeacherToken 和成员关系。`admin_service.py:1601` 为现有兑换流程 | 保留历史身份。新增注册、审核、会话、设备核验、在线个人权限和撤销。登录、账号恢复及加入园所分开。禁止把旧 bearer 或管理员权限直接升级为个人档案读取权 | P3 |
| D10 | `L/reset_service.py:317`、`L/app.py:220–283` 关联本机重置与协作代理。`C/start_over.py:89–227` 解除共享署名后实际执行 session.delete(teacher) | 最高优先级兼容问题。先部署兼容保护再开放个人档案写入。区分旧请求、退出、清空本机、停用与删除。保护检查与档案开通须防并发竞态；不能只改新 UI | P3、P8–P10 |
| D11 | `C/weekly_plan_service.py:290–400` 可见 for_update、request_id 和 expected_version；`L/weekly_collaboration_export.py` 按确认快照组合个人栏目 | 复用回执与权限思路，不复用共享周的对象粒度。个人同步另建版本、变更序列、回执、删除标记与冲突处理。共享确认不能由离线个人版本覆盖 | P4–P5 |

### 模块、资产与运行维护

| 编号 | 关键文件 | 影响和边界 | 阶段 |
| --- | --- | --- | --- |
| D12 | `L/weekly_plan_service.py`、`weekly_plan_operations.py`、`weekly_ai_inputs.py:4379`、`weekly_ai_sources.py`、`backup_validate.py` | V1 历史输入按当时日来源重建，V2 使用受验证历史及已保存周稿文字。传输需保留来源、原始与已改值、覆盖证据、草稿版本、回执和确认快照。不可用当前日稿补写旧证据 | P5、P8 |
| D13 | `L/ai_task_service.py`、`ai_executor.py`、`ai_transport.py`、`ai_worker.py`、`ai_adoption.py`、`prompt_package_service.py`，`C/prompt_release_service.py` | Windows 继续本机调用，Linux 增加独立 Web 执行器。共用输入与候选校验；任务进度、发送证据和业务结果分开。提示词发布与验证保留，未知状态不重发 | P4–P7 |
| D14 | `L/observation_assets.py:472,572`、`listening_assets.py`、`listening_batch_assets.py`、各自的导出和历史服务 | 倾听复用观察的底层资产方法。先抽取受控附件操作，再按模块验证所有权、缩略图、批量顺序、历史快照、离线缺图和恢复。禁止开放本机路径 | P6–P8 |
| D15 | `L/export_service.py`、`weekly_plan_export_service.py:186`、`observation_export_service.py`、`listening_export_service.py`、`curriculum_service.py:26` | 复用 `S/word_export_*.py` 的模板和映射，分开读取、渲染、保存与下载。`S/word_export_curriculum.py:24` 反向依赖 `L/curriculum_content.py`，后者又引入本地错误，需一起审查后移入可共用边界 | P4–P7 |
| D16 | `F/todoSyncRunner.ts`、`L/todo_repository.py`、`todo_sync_merge.py`、`todo_sync_caldav.py`、`library_proxy.py`、`feedback.py` | 在线待办独立于 Nextcloud 清单；原分享和软件反馈按原范围维护。后续教学检查另建提交与反馈关联，不能复用软件诊断上传通道 | P5、后续专项 |
| D17 | `D/maintenance_host.py:355`、`webdav_credentials.py`、`L/backup_snapshot.py`、`backup_validate.py`、`restore_service.py`、`restore_journal.py`、`restore_recovery.py` | Windows 备份保留本机执行和凭据。服务器独立实现 Web 定时计划、个人导出和整站恢复。对不完整副本、设备队列、已提交回执、旧增量链做差异化验证 | P8 |
| D18 | `D/build_d1.py`、`build_d2.py`、`build_e14.py`、`update_service.py`、`update_helper.py`、`L/release_profile.py` | 保留构建与渠道选择差异。核实实际发行入口、资源清单、迁移前保护、旧版拒绝和失败重开。探针或某个构建脚本存在不能证明它就是当前正式入口 | P9–P10 |

## 依赖与迁移边界

- **共享库。** `L` 中 20 个文件仍从 `app.services` 导入代码。重点保留 `daily_plan_content.py`、`calendar_service.py`、`config_normalize.py`、`config_errors.py`、Word 生成与映射。保留原模板授权、校验及素材清单。禁止整目录删除旧 services 或把旧 `backend/app/main.py` 的注册、模型与配置整体接回。
- **依赖锁。** `backend/pyproject.toml`、`backend/uv.lock` 管理 FastAPI、SQLAlchemy、Alembic、PyMySQL、日历、lxml、Pillow、cryptography 等。`backend/requirements-collaboration.txt` 是协作补充。`desktop/requirements-d1.in` 与锁文件含 pywebview、pythonnet、clr-loader、PyInstaller 等桌面依赖。Linux 用现有业务依赖做独立解析验证，不能复制 Windows 虚拟环境或为省事升级锁。前端沿用 package-lock 与隔离构建输出。
- **三条数据库历史。** `backend/alembic-local.ini` 与 `migrations_local/versions/` 到 0030。协作使用 `backend/migrations_collaboration/mysql/` 的 0001–0015；0013 调整署名，0014 与 0015 的重置回执结构不同，0015 替换此前表。不得对存量实例盲重放。旧云端 `backend/alembic.ini` 和非 MySQL 的历史建库资料不能充当新个人档案迁移入口。后续按实际库头核实新增迁移编号。
- **最新回归。** 查看开发基线中的 `docs/bootstrap/desktop-feedback-20261221-review.md` 与 `frontend/scripts/test-vue-baseline.mjs`。新鲜度变化的周计划、诊断存储、宿主和测试文件按源码复查。当前工作区未必有这些新文件，验收时应使用候选开发提交。

## 本次审查未证明的事项

服务端新个人业务、离线队列、登录核验、真实 MySQL 升级、跨机重连、Linux 包、浏览器兼容性及真实 Word 版式仍需逐项验证。持久状态、模块内直接提交点、延迟任务和外部发布路径在每个切片前须按当时提交重查。实施期先验证 D05、D07、D08、D10 的边界，再扩大模块覆盖。不得从本报告推导未命中代码无依赖或生产库已有某个迁移版本。
