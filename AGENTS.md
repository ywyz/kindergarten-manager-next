<!-- codebase-memory-mcp:start -->
For structural codebase exploration, use the installed `codebase-memory` skill.
<!-- codebase-memory-mcp:end -->

# kindergarten-manager-next

## 当前阶段与入口

当前开发集成使用 `dev/0.1`，`main` 为稳定线，`docs` 用于文档维护。教师反馈在 `fix/<问题>` 上修复，每轮验收通过后合入开发分支。Windows 10 / 11 x64 正式版 1.0.3 已发布，开放日计划、周计划、游戏观察、一对一倾听和课程审议。正式发行从已验收的 `dev/0.1` 合入 `main` 后构建。执行入口为[当前任务](docs/tasks/current.md)，证据见[12 月 19 日更新复验](docs/bootstrap/desktop-feedback-20261219-review.md)、[12 月 15 日预览复验](docs/bootstrap/desktop-feedback-20261215-review.md)、[12 月 13 日预览复验](docs/bootstrap/desktop-feedback-20261213-review.md)、[1.0.3 正式版复验](docs/bootstrap/desktop-feedback-20261212-review.md)、[1.0.2 正式版复验](docs/bootstrap/desktop-release-1.0.2.md)、[1.0.1 双渠道复验](docs/bootstrap/desktop-copyright-release-1.0.1.md)、[正式版 1.0.0 发行记录](docs/bootstrap/desktop-feedback-20261202-review.md)和[此前教师初测复验](docs/bootstrap/desktop-feedback-20261201-review.md)。

此前教师反馈见[11 月 26 日](docs/bootstrap/desktop-feedback-20261126-review.md)、[11 月 28 日](docs/bootstrap/desktop-feedback-20261128-review.md)、[11 月 29 日](docs/bootstrap/desktop-feedback-20261129-review.md)和[11 月 30 日](docs/bootstrap/desktop-feedback-20261130-review.md)的复验记录。在线协作见[模块合同](docs/modules/online-collaboration.md)和[部署联调](docs/bootstrap/online-collaboration-integration-review.md#2026-11-12-管理端学期更名部署与联调)。其它 Windows 体验及旧测试机证据见[多设备预览](docs/bootstrap/desktop-multi-device-preview-review.md)、[倾听核查](docs/bootstrap/desktop-one-to-one-listening-review.md)和[原测试机记录](docs/bootstrap/desktop-windows11-white-concurrency-review.md)。

Codex 维护正式规格和审核记录。已结束轮次的写入白名单与原生会话权限归各轮结果，后续工作按当轮责任执行。

## 产品与架构原则

这是clean-slate实现，旧kindergartenManager只作业务、模板、规则和历史经验参考，不因旧代码存在就复制迁移；复用须审查。产品行为由用户决定，不擅加需求、改教师流程、为技术方便扩大范围或重构无关功能。

当前架构以 [ARCHITECTURE.md](ARCHITECTURE.md)、[ADR](docs/adr/)及[模块Contract](docs/modules/)为准：Vue3／TypeScript／Vite／Element Plus；Python／FastAPI；SQLAlchemy2／Alembic＋SQLite；pywebview／WebView2与PyInstaller当前桌面路径。桌面手动及定时备份均生成完整包。新目标可选本地文件夹或 WebDAV。仍支持恢复旧增量链，保留既有计划及独立的 Nextcloud 待办同步。数据库业务版本及确认快照为历史权威，Git 不作业务存储。

本地模式面向教师个人，支持 Windows 10 / 11 x64。使用一个本地档案及全新数据。班级维护／同班升班、多学期及旧计划编辑已确认，多班新增／切换后置。可选在线协作按 [ADR 0005](docs/adr/0005-optional-online-class-collaboration.md) 独立管理。教师自主选班，同园同班自动配对，班级游戏配置经预览和确认后带入。在线数据库按当前任务的隔离合成门槛验证。

日计划、游戏观察、周计划已有各自的产品规格和验证记录。周计划支持手工制作、本人来源、确认版本 Word，以及分别发起游戏、栏目和材料 AI 操作。可选在线班级的同周共享晨谈、集体活动和游戏，其他栏目由一位老师在本地填写。人数、缺勤／退费、拍照点名等另定。应用供应商是 DeepSeek 官方与 MiMo 标准 API，开发 Go 套餐只用于开发工具。

## 权限与文件责任

OpenCode是实现、测试、迁移及构建脚本写入者；Command Code仅在当轮明确授权和互斥文件责任内参与。Codex负责规划／规格、技术审核、执行验证、文档及Git／发布管理，不另起业务实现者。已有授权内持续推进，不重复索要确认；历史某轮的修复、真AI、部署或签名授权不自动延续。

原生会话的当轮A/B/C/D互斥白名单及G0–G4门槛按相应结果记录保留，固定DeepSeek V4.1 Flash max；不fork／另派子代理，不并行改同一文件，不接管在途任务或还原他方修改。已完成责任归结果记录，不重放旧在途白名单。原OpenCode负责 `dev/0.1` 共享整合和最终Git；按Codex具体文件/blob/parent/tree门禁普通提交推送。`main` 只在用户当轮明确要求且合并条件满足时接收整合；`docs` 分支只写文档，`fix/preview-update` 只承接预览更新修复，不写无关功能。不 add-all、amend、rebase／force 或改默认分支、可见性、tag、Release。

代码与迁移／候选构建、付费AI、远程操作、签名、发行各按当前实际范围，不从架构确认、提示词准备或历史结论推导自动启动。

## 环境、数据与验证

Windows11原生开发；当前基线为CPython3.14.10／Windows x64／标准GIL，锁定依赖保持。此前另机按用户明确授权补齐3.14.10并使用独立环境构建，原3.14.7环境及临时构建链接已复位；旧3.14.7证据保留其身份，不迁移通过结论。WSL只作独立辅助，不共享venv、node_modules或运行库。不擅装新工具／Skill／MCP，不升级依赖或做无关全面环境审计。Skills/MCP先审计再决定KEEP／DISABLE／REMOVE-CANDIDATE；不因全局存在某Skill/MCP就认定项目必须使用，普通Git、文件搜索、测试不要求图谱。

验证使用新合成库／图片／凭据／导出根或授权副本；真实原业务库、密钥／DPAPI、原件、旧包与首失败现场保留，只复核已有保护指纹。写入／递归清理前验证绝对路径及源／目标／旧根边界，不删未知文件、不全局kill。网络守卫与APP_DISABLE_DOTENV按相应验证合同执行，不读真实secret或自动重发未知AI任务。

已知SAC4551电脑不执行受阻新旧EXE／helper，不改名、换路径、降低保护、去来源标记重试；不自动签名、真AI、WebDAV、安装更新、远控或公开发行。新包必须新来源freeze、合法新根、实际静态／运行证据，旧源码／包／Word结果不跨身份复用。源码、自动、静态、目标、Word与教师体验分别记。

微软拼音已通过，不重测或穷举输入法。W6跨120秒睡眠不再追测，白屏／额外任务按同类复发处理；不把不追测写成已修复。原无guard历史缺口、长根WinError206、Win10／WPS／干净机及其它显示条件未验保持；详见维护核查归并原文和所指实际报告。

仓库MIT、已公开；受控模板授权按开源准备记录。当前文件清理不等于Git历史安全，不重写历史／强推或改可见性。旧远程资源及v1失败／未验保留，不自动续跑云端任务，不作为桌面全部阻塞。

## 架构与文档治理

ARCHITECTURE.md只写当前系统级架构事实。单一Feature不得自行修改；改变一级技术栈、依赖方向、模块边界、数据权威或通信机制，先提ADR并获确认后再实施。

- `docs/adr/`：架构决定和原因；`docs/modules/`：模块Contract。
- `docs/specs/`：产品／工程规格与范围；`docs/bootstrap/`：入口、审计与结果。
- `docs/tasks/current.md`：唯一当前执行提示词；最新状态不散落在旧提示词中。

任务完成或替代时，先把独有决定／未验归规格或结果，再删除已跟踪旧提示词并修引用，由Git留历史；不新增prompt-final-v2/v3或归档副本堆积。未跟踪独有资料不直接删。日期旧的规格／失败证据不等于无用，应标适用范围和历史身份。AGENTS保持简短，旧轮次计数／哈希移结果，不当项目百科。
