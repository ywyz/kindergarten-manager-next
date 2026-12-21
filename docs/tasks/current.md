# 当前任务

## 2026-12-21　教师浏览器端 P2–P4 已暂停并存档

按用户决定，停止当前部署与实现，保留代码、试用反馈和隔离数据卷。试用域名返回维护状态。新架构尚未决定，不自动恢复服务或启动后续实现。

`codex/web-p2` 从 `codex/web-p1@e93ff17` 新建工作树，先单向同步 `dev/0.1@71f51ad` 的 Vite 修复，再接入独立协作服务和 MySQL 合成库。范围限双教师共享周计划。[试用和验证](../../web/README.md) · [试用合同](../specs/web-p2.md) · [独立审核和试用记录](../bootstrap/web-p2-review.md) · [分阶段方案](../specs/web-poc.md) · [ADR 0007](../adr/0007-web-poc-isolation.md)。

复盘保留两位教师共享本周主题和四栏、按同一个确认版本导出 Word 的需求，尚未实现。P1 原分支和工作树仍保留[本机模拟版](../bootstrap/web-p1-review.md)。本树禁止连接正式数据库。以下为继承的桌面记录，本树不执行桌面构建、更新、合并或发布。

## 2026-12-20 预览版更新故障与旧程序清理

故障机 12 月 10 日的更新在新版进程退出后留下未确认结果。已修复故障提示和恢复核验，并提供更新文件占用统计和安全清理。所有符合条件的旧程序副本均可清理，需要旧版时由用户自行下载。修复分支 `fix/desktop-feedback-20261219` 已合入 `dev/0.1`。[更新规则](../specs/desktop-application-update.md)和[复验记录](../bootstrap/desktop-feedback-20261219-review.md)

[Windows x64 签名预览版 1.0.4-test.20261220v1](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.4-test.20261220v1) 已发布，正式版保持 1.0.3。已验证隔离安装、连续升级、旧程序清理、公开下载和本机预览版覆盖安装。故障机尚未验证恢复。该机请先备份并退出，使用签名安装包覆盖原预览版目录，再从原快捷方式打开原档案，核对「设置 → 应用更新」。[安装验证与已知限制](../bootstrap/desktop-feedback-20261219-review.md#2026-12-20-签名预览版发行与安装复验)

## 2026-12-15 周计划、日计划与备份

`fix/desktop-feedback-20261215` 已合入开发线。日计划调整长页面侧栏，周计划修复目标补齐、材料进度、离开页面和单周导出。已复现并修复自选游戏补目标导致的备份校验失败。[Windows x64 签名预览 1.0.4-test.20261215v1](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.4-test.20261215v1) 已发布，上一预览版隔离升级和公开下载校验通过。正式版保持 1.0.3。[复现、回归及验证范围](../bootstrap/desktop-feedback-20261215-review.md)

## 2026-12-13 周计划与备份复验

在开发线验收周计划逐日晨谈、自选目标、材料和四栏字数，以及周计划 Word 表头。手动与定时备份均改用完整包，旧增量仍可按原链恢复。设置中单列应用更新。[Windows x64 签名预览 1.0.4-test.20261213v1](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.4-test.20261213v1) 已发布，提供 Inno Setup 安装程序与应用内更新文件。上一预览版升级及公开下载校验通过。正式版保持 1.0.3。[验收与发行记录](../bootstrap/desktop-feedback-20261213-review.md)

## 2026-12-13 第 16 周生成与双安装包预览

[签名预览 1.0.4-test.20261212v2](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.4-test.20261212v2) 已发布。第 16 周合成档案经真实 AI 请求验证，补填主题后可一键补齐自选游戏、四栏和材料。同步调整窗口关闭、升级状态、渠道标识、备份导航和 Nextcloud 待办范围。正式版保持 1.0.3。常规预览使用 Inno Setup，NSIS 包仅供 360 沙箱云新装测试。[复验与发行记录](../bootstrap/desktop-feedback-20261212-v2-review.md)

## 2026-12-12 Windows 正式版和周计划联动

[正式版 1.0.3](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.3) 和 [签名预览 1.0.4-test.20261212v1](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.4-test.20261212v1) 已发布。完成第 15 周日计划、周计划一键补齐、AI 提示及 Word 复验。从 1.0.3 正式版和 12 月 11 日预览版使用各自随包更新器升级成功。旧正式版曾保留更早更新器时，切换预览可能需要先覆盖安装正式版。[升级处理、签名与复验记录](../bootstrap/desktop-feedback-20261212-review.md)

## 2026-12-11 Windows 签名预览与教师反馈复验

Windows x64 签名预览 `1.0.3-test.20261211v1` 已发布。日计划采用与日期切换、周计划 AI、更新进度与交接、正式在线协作地址已修复并复验。旧更新器已完成实际升级并重开合成档案。[复验记录](../bootstrap/desktop-feedback-20261210-review.md) · [GitHub Release](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.3-test.20261211v1)

## 2026-12-10 日计划集体活动调整签名预览 v2

已从 `fix/desktop-feedback-20261209` 提交 `1bec831051bb` 发布教师实测预览 `1.0.3-test.20261210v2`。已从上一签名预览升级并重开合成档案。教学效果待教师实测反馈。[发行与校验记录](../bootstrap/desktop-preview-20261210v2-review.md) · [GitHub Release](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.3-test.20261210v2)

## 2026-12-10 日计划集体活动调整要求

本园要求每篇采用原教案的集体活动至少新增或实质修改一个一级教学环节。12 月 10 日 v2 教师预览已执行这条规则。「无需调整」、照抄原文或只改排版均不能通过定稿。此前 v1 的复验结果按当时允许「无需调整」的规则解读。[产品规格及验收用例](../specs/desktop-ai-daily-plan.md#日计划集体活动必须调整一个教学环节)

## 2026-12-10 日计划教案签名预览

已从 `dev/0.1` 提交 `89a5a75455ea` 构建并发布 Windows x64 预览 `1.0.3-test.20261210v1`。已从上一签名预览升级并重开合成档案。[发行与校验记录](../bootstrap/desktop-preview-20261210-review.md) · [GitHub Release](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.3-test.20261210v1)

## 2026-12-10 教案真实 AI 复验

指定 Word、教材目录和屈老师网站共 60 篇小中大班教案，均完成两轮拆分、适龄审核、采用和重开。动作说明误入教学环节及旧档案兼容问题已在本地 fix 分支复验。判定基线为 12 月 9 日的 v2，最新签名包见上方发行记录。[逐篇结果、修复和用量](../bootstrap/desktop-paid-daily-lessons-20261210.md)

补充复验了四篇幼师贝壳 Word 教案。修复了拆分偶发遗漏课堂操作提示的问题，六个教案与年级组合均通过两轮真实 AI 验证。[四篇教案的逐项结果](../bootstrap/desktop-paid-beike-lessons-20261210.md)

扩大抽样覆盖六册教材的全部 40 个主题，每册 30 篇，另测幼师贝壳云盘三篇。新增教师粘贴专项，核对活动步骤内的操作提示、屈老师来源水印前后的教学文字，以及原稿保存重开。[结果与失败原因](../bootstrap/desktop-semester-lessons-20261210.md) · [183 篇逐篇记录](../bootstrap/desktop-semester-lessons-detail-20261210.md)

## 2026-12-09 日计划教师审核与签名预览

日计划拆分与适龄调整已通过独立复验，源码 `9745e5fc92ce` 已合入 `dev/0.1`。Windows 签名预览 `1.0.3-test.20261209v2` 已发布。教师可直接审核六栏，编辑后保存。适龄结果标明实际改动的一级环节。[复验、升级和下载摘要](../bootstrap/desktop-daily-teacher-review-20261209.md) · [GitHub Release](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.3-test.20261209v2)

## 2026-12-09 教材拆分与 Windows 签名预览

[签名预览版 1.0.3-test.20261209v1](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.3-test.20261209v1) 已发布。正式版仍为 1.0.2。两轮真实 AI 已复验教材和独立 Word 的拆分、采用、保存与重开，覆盖小班、中班、大班。已用正式版 1.0.2 和 12 月 8 日预览版随包更新器分别完成 Windows 11 升级并核对已有合成档案。[本轮复验和使用说明](../bootstrap/desktop-feedback-20261209-review.md)

## 2026-12-08 教师反馈与 Windows 签名预览

[签名预览版 1.0.3-test.20261208v1](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.3-test.20261208v1) 已发布，正式版仍为 1.0.2。`fix/desktop-feedback-20261208` 已快进合入 `dev/0.1`。已复验 Word 教案拆分、单个环节调整、跨年备课、周次跳转、在线协作重连和上一版签名预览升级。360 沙箱样本对应正式版 1.0.1，现场拦截文件缺少摘要，本预览版在该环境下仍待复验。[问题、复验与限制](../bootstrap/desktop-feedback-20261208-review.md)

## 2026-12-07 Windows 1.0.2 正式版

[正式版发行页面](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.2) · [下载完整安装程序](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.2/KGNext-Windows-x64-Setup.exe) · [复验记录和限制](../bootstrap/desktop-release-1.0.2.md)

教师验收预览版后，五个模块用真实 AI 完成 7 项任务。断流和完整空答的请求次数已分开复验。签名正式版已在 Windows 11 上验证从 1.0.1 升级及数据保留。正式版用户可在应用内检查更新。同日的预览版按日期规则不提示切换，切换渠道时请先备份，退出正在运行的程序后使用完整安装程序。

## 2026-12-07 上一轮五模块任务、日计划过程与更新提示

[签名预览版 1.0.2-test.20261207v1](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.2-test.20261207v1) 已发布。五个模块的 AI 任务与进度直接展示可用的供应商思考内容。日计划只显示一份过程并标红修改。检查正式版时按北京时间比较发布日期。首次切换到带 v 序号的版本，请先备份再运行[完整安装程序](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.2-test.20261207v1/KGNext-Windows-x64-Preview-Setup.exe)。当时正式版为 1.0.1。[复验与限制](../bootstrap/desktop-preview-20261207-review.md)

## 2026-12-07 上一轮日计划拆分与预览编号

[签名预览版 1.0.1-test.20261208](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.1-test.20261208) 已发布。用真实 AI 复验了 Word 教案粘贴后的拆分、采用、保存和重开。旧预览版无法发现新编号，请先备份并运行[完整安装程序](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.1-test.20261208/KGNext-Windows-x64-Preview-Setup.exe)。当时正式版为 1.0.1。[复验和基线差异](../bootstrap/desktop-daily-split-20261207-review.md)

## 2026-12-05 Windows 1.0.1 正式版与上一轮签名预览

[正式版](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.1) · [签名预览](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.1-listening-test.20261207) · [版权、升级与公开下载复验](../bootstrap/desktop-copyright-release-1.0.1.md)

教师已确认 Windows 10 22H2（19045.3803）通过轻量安装程序的实机验收，并确认使用 `Copyright © 2026 ywyz`。预览版和正式版均在「设置 → 关于本软件」提供版权与许可、免责声明以及可离线查看的 MIT 许可全文和第三方说明。主程序、更新器和安装包的 Windows 文件属性保留相同署名。

## 2026-12-05 轻量安装与跨机恢复

在 `fix/desktop-feedback-20261205` 修复 WebView2 联网补装、Nextcloud 可选安装、WebDAV 加密自动备份携带 AI 密钥，以及恢复版本列表中文日期。签名预览已发布，教师随后确认 Windows 10 实机测试成功。[本轮复验](../bootstrap/desktop-feedback-20261205-review.md) · [下载签名预览安装程序](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.1-listening-test.20261206/KGNext-Windows-x64-Preview-Setup.exe) · [发行说明](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.1-listening-test.20261206)

## 2026-12-04 Windows 10 安装问题

已从 `fix/windows-10-installer@0acee3c` 构建并发布签名预览 `1.0.1-listening-test.20261205`。完整安装程序内含微软签名的 WebView2 x64 离线安装程序，缺少时征得同意后补装。Codex 已核对公开下载文件、签名、内嵌原件、Windows 11 安装向导和上一版实际升级。[下载签名预览安装包](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.1-listening-test.20261205/KGNext-Windows-x64-Preview-Setup.exe) · [复验记录](../bootstrap/desktop-windows10-installer-review.md#webview2-离线安装复验)

上一预览在 Windows 10 22H2 内部版本 19045.3803 已完成安装，用户确认安装包证书正常，首启提示缺少 WebView2。12 月 5 日教师反馈离线预览测试成功，随后要求提供更小的联网安装包。

## 2026-12-03 已发布 Windows 11 正式版 1.0.0

12 月 2 日报告中的首次引导、自动保存与本地每小时增量备份、三栏设置和首次 WebDAV 恢复已修复。修复分支为 `fix/desktop-feedback-20261202`。签名预览通过上一版实际升级和公开下载核验后，`fix/stable-modules-1.0.0` 开放了游戏观察、一对一倾听和课程审议。[签名预览版](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v0.1.0-listening-test.20261203)

正式版从 `main@3df43ec57df7` 构建。使用 0.1.0 原更新器直接升到 1.0.0，已读回原档案。五个教学模块、反馈版本、首次恢复、公开安装包签名和正式渠道检查均已通过。后续版本按主版本、功能版本、修复版本递增。[正式版发行](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.0) · [复验记录](../bootstrap/desktop-feedback-20261202-review.md) · [版本号规则](../specs/desktop-application-update.md#正式版本号)

阿里云正式协作已清理 14 个测试园和 30 个测试账号，保留正式园的共享周计划和确认版本。搬瓦工预览协作已独立部署，在公网完成管理员登录和教师加入码兑换。[协作部署与清理验收](../bootstrap/online-collaboration-integration-review.md#2026-12-02-正式与预览协作服务分开部署)

## Windows 11 正式版 0.1.0（历史）

本轮正式版只开放日计划、周计划。一对一倾听、游戏观察和课程审议暂缓开放。已从 `dev/0.1` 合入 `main`，从 [`fdd66920ff9f`](https://github.com/ywyz/kindergarten-manager-next/commit/fdd66920ff9ff1d82856a831828e0dadf8dc6cd1) 构建并发布了签名安装包与更新文件。Windows 11 签名程序、从前一预览版转入正式版、公开下载及正式渠道更新检查均已通过。[GitHub Release](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v0.1.0) · [正式版发行记录](../bootstrap/desktop-stable-0.1.0-review.md)

## 2026-12-01 教师初测反馈

教师报告中的一日反思、周计划来源与生成、各记录模块三栏编辑已修复。OpenCode 和 Command Code 使用 DeepSeek V4.1 Flash max 分工修复，Codex 独立复现并把失败项退回原会话。两条分支 `fix/desktop-feedback-20261201`、`dev/0.1` 已收到验收源码。[12 月 1 日教师初测复验](../bootstrap/desktop-feedback-20261201-review.md)

已从 [`630d05233578`](https://github.com/ywyz/kindergarten-manager-next/commit/630d05233578b32a3a9056b00e7e4dd994593fde) 重新构建并发布 Windows 11 x64 签名预览 `v0.1.0-listening-test.20261202`。已验证正式 DeepSeek 请求、16 组桌面操作、Microsoft Word、完整备份恢复、上一版实际升级和公开安装包下载。[GitHub 预览发行](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v0.1.0-listening-test.20261202)

## 2026-11-30 晚间教师反馈与周计划

11 月 30 日教师反馈已修复并合入 `dev/0.1`，已清理 13 个合并完成的远端分支。12 月 1 日又修正了 Word 周计划「本周重点」的段首和续行缩进。从 `0212031b0690` 重新构建的签名版已在 Windows 11 用 Microsoft Word 复验，并通过上一版就地升级和公开下载核验。[复验记录](../bootstrap/desktop-feedback-20261130-review.md) · [GitHub 发行](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v0.1.0-listening-test.20261201)

管理站已从 `3ffbfbc73a03` 部署，经受保护备份、迁移及两位合成教师复验。周计划的栏目条数、材料和分页规则见[周计划合同](../modules/weekly-plans.md)。个人重置对同班教师和共享内容的处理见[在线协作合同](../modules/online-collaboration.md)。

## 2026-11-30 首次启动引导

在 `fix/desktop-feedback-20261129` 实现分步配置 AI 和可选 WebDAV。首屏保留从备份恢复的入口。本次提交到修复分支，待后续引导一起发行。[首启规格](../specs/desktop-foundation-plan.md#61-首次打开时的配置引导2026-11-30) · [Windows 复验](../bootstrap/desktop-feedback-20261129-review.md#11-月-30-日首次启动引导)

## 2026-11-29 新装 Windows 11 教师反馈

本轮在 `fix/desktop-feedback-20261129` 处理教师报告的 22 项反馈。OpenCode 与 Command Code 使用 DeepSeek V4.1 Flash max 实现，Codex 负责复验与预览发行。工作台日期跳转、个人待办、设置、自动备份、反馈回执以及日计划拆分和适龄采用的实测结果见[本轮复验](../bootstrap/desktop-feedback-20261129-review.md)。

签名预览 [v0.1.0-listening-test.20261130](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v0.1.0-listening-test.20261130) 已发布，阿里云反馈表已部署。11 月 30 日签名版已实测获取、启用并在重开后保留[正式提示词 v13](../bootstrap/desktop-feedback-20261129-review.md#11-月-30-日正式提示词-v13)。教师后续可在新预览上体验周计划、游戏观察、课程审议和一对一倾听。新安装机上的下载提示和 SAC 表现按实际版本分别记录。

## 2026-11-29 园本活动库

在 `codex/school-activity-library` 实现[日计划分享、查找、逐栏带入及 MySQL 表结构](../specs/desktop-school-activity-library.md)。OpenCode 负责编辑页、本地草稿与版本来源，Command Code 负责园内服务、MySQL 迁移和本地协作代理。均使用 DeepSeek V4.1 Flash max。Codex 以两个同园不同班的合成账号独立核对已写栏目的保留及显式替换。双账号桌面复验已通过。乙老师可以填入空栏、保留未保存的文字，也可以逐栏明确替换；保存后原有游戏标识和旧栏目的字段结构均保留。验证使用独立 MySQL 8.4.11 和本地档案。[复验记录](../bootstrap/desktop-school-activity-library-review.md)

阿里云 MySQL 迁移 0010 已完成。同园不同班的两位线上测试教师从日计划页面复验了空栏带入、默认保留已有文字、逐栏替换和保存重开。11 月 28 日版已用自带更新器升级到 11 月 29 日版，档案数据通过核对。Windows 11 x64 签名安装包已发布并通过公开回下载核验。[GitHub Release](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v0.1.0-listening-test.20261129)

## 2026-11-28 本机恢复、桌面图标与教师生成流程

本轮从 11 月 26 日已发布预览所在分支的 `ee10463` 建立 `fix/desktop-feedback-20261128`。OpenCode 和 Command Code 均使用 DeepSeek V4.1 Flash、max。OpenCode 负责教师生成流程、设置界面及增量容器，Command Code 负责恢复、备份计划、WebDAV 版本链及快捷方式。Codex 使用教师授权的隔离副本和独立合成档案复验。[本轮核查记录](../bootstrap/desktop-feedback-20261128-review.md)

- 核对 WebDAV 下载、口令校验、恢复前保护副本、安装及重开。教师原机在预览处结束检查，使用隔离目标验证实际替换。

  11 月 28 日本机 11 月 26 日版可以下载、解密并预览由 11 月 24 日版创建的备份。此前同机失败事件为 `RESTORE_INSTALL_FAILED`。对应安装回执从 `preparing` 进入 `failed_keep_old`。使用教师授权的隔离副本复现时，恢复前保护副本在 `backup_validate._listening_checks` 拒绝了合法的 `listening_asset_batch_import` 与 `listening_asset_rotate` 回执。Command Code 需按实际写入端合同校验两种回执及其关联，保留非法归属拒绝和恢复前保护。复验应覆盖生产入口创建的回执、还原和重开。
- 验证已有桌面快捷方式在应用内更新、覆盖安装后的图标，以及首次安装时创建的快捷方式。
- 日计划、一对一倾听、周计划、游戏观察和课程审议的生成进度显示在编辑页右下方。第一次确认生成失败后，进度处提示并自动再试一次。第二次失败后显示失败原因与手动重试按钮。
- 日计划使用「填写今日活动状况（生成一日活动反思）」入口，填写后在同一流程点击「生成一日活动反思」。打开「修改指定内容」即提供栏目下拉框和修改要求输入框。
- 追加手动完整备份、增量备份及自动定时备份。完整备份可单独恢复，增量仅记录相对上个成功恢复点的变化。恢复指定版本时在隔离区校验所需基线和增量，重建后走现有预览、确认、保护当前档案及重开流程。现有 1 号格式完整包继续可用。验收覆盖定时与手动竞争、停用、错过执行时间、凭据不可用、失败重试、断链和加密。
- 2026 年 11 月 29 日，已发布来自 `893fd6a` 的 Windows 11 x64 签名预览。11 月 26 日版自带的更新器已通过升级、重开、数据保留及快捷方式复验。[GitHub Release](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v0.1.0-listening-test.20261128)

源码已通过 829 项后端回归、542 项桌面回归和 65 个前端测试文件。教师原机故障已在授权副本上使用原备份完成恢复，桌面快捷方式已在原机刷新。[恢复、生成及备份复验](../bootstrap/desktop-feedback-20261128-review.md)

### 本轮新增备份的实现分工

OpenCode 负责前端及 `backend/app/local/backup_incremental.py` 的增量容器、合成测试。Command Code 负责 `backup_validate.py` 的回执兼容、桌面维护宿主、本机与 WebDAV 版本链、计划执行及 Windows 快捷方式。两个会话按以下接口对接。

- 增量模块提供 `inspect_incremental(path)`（完整包返回 None，增量返回含 encrypted 的字典）、`read_parent(path, *, password)`（返回直接前序版本的安全文件名）、`create_incremental(service, parent_full, current_full, output, *, parent_name, password, cancel)`、`materialize_incremental(service, parent_full, delta, output, *, password, cancel)`。参数中的 full 是已生成或逐级重建的完整包。每一级按内部快照身份和内容摘要核对。重建输出可由现有完整包读取器校验。不得在加密包之外另存明文资产或口令作为链的依赖。
- 原生 `start_backup`、`start_webdav_backup` 接受可选 `backup_mode`（`full` 或 `incremental`，缺省保持旧行为）。首次没有基线时创建完整点。选择恢复点后，宿主解析本地同目录或当前 WebDAV 备份集合中的依赖，并在原有口令／预览流程里完成校验。相同目录／端点的并发写入不能覆盖成功版本，失败的上传不得推进已成功位置。
- 原生 `get_backup_schedule()` 及 `set_backup_schedule(payload)` 成功时返回 `{ok:true, schedule:{enabled, destination, local_time, interval_days, folder_display, encrypted, last_success, last_error}}`。教师选本地文件夹使用原生 `choose_backup_schedule_folder()`，成功返回 `{ok:true,folder_id,display_name}`。保存可带 `folder_id`、`password`、`explicit_plaintext`。地址、路径边界及凭据由宿主管理，页面只显示目标摘要。计划口令沿用 Windows 用户受保护存储，留空修改时保留已有选择。首次启用需要明确选择加密或明文。
- 教师于北京时间 22:00 确认，应用打开时才执行定时备份，错过多个时段在下次打开补一次。首次自动备份创建完整点，以后默认每天增量。后续完整备份由教师手动触发。同一目的地手动创建的完整点可作为下一次增量的基线。界面提供增量运行的时间和间隔，不提供自动完整周期。验收覆盖跨七天与更久的补做、手动完整点之后的增量、两种目标。

## 2026-11-26 教师反馈修复与签名预览

从 `dev/0.1` 的 `79d9fa2` 建立 `fix/desktop-feedback-20261126`。本轮由 OpenCode GLM-5.3 与 Command Code GLM-5.3 Flash 分工实现，Codex 用合成档案、任务、备份与服务端数据独立复验。OpenCode 达到本期用量上限后，用户指定原 Command Code 会话接手 WebDAV 和 Nextcloud 的剩余修复。通过后从本轮提交重新构建并签署 Windows 预览版，在 GitHub 发布安装程序、完整更新 ZIP、签名清单和校验和。

- 日计划根据是否已有原教案切换操作，扩大拆分后的文本区。在主操作点一次「生成其他活动内容」，同一次任务生成晨间活动、晨间谈话、活动后游戏和下午户外四栏。「修改指定内容」仍可定向处理一栏。当天各项活动均有内容才能生成一日反思，沿用实施材料约束。校验候选在输入保持或改变时的采用行为。
- WebDAV 备份允许选择独立密码，复核从下载至重开档案的恢复流程，以及在线反馈中的恢复失败诊断。
- 应用使用原创图标，大更新包通过既有加速地址并行下载。
- 教师可开启 Nextcloud 待办联动，在所选清单双向同步新增、编辑与完成状态。[待办同步决定](../adr/0006-optional-nextcloud-tasks.md)
- 管理员删除园所、教师或班级时，关联对象停用并隐藏，保留历史，空对象可彻底删除。
- 按现有数据归属评估阿里云数据库用途。用户已授权将验证通过的管理功能与增量迁移部署到现有管理站。部署前保留受保护的数据库备份，现网保留已有数据，删除行为用隔离的合成对象验收。

修复源码 `3691259` 的 Windows 11 x64 签名预览版已于北京时间 11 月 27 日发布。发布前用 11 月 24 日版自带的更新器完成升级，复核了程序替换、新版重启和旧档案迁移。教师、学期、日计划和待办的合成记录均完整保留。阿里云管理站已完成保留现有数据的增量部署。[预览版下载](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v0.1.0-listening-test.20261126) · [本轮独立复验与发行记录](../bootstrap/desktop-feedback-20261126-review.md)

## 2026-11-24 在线反馈免码与诊断日志

从 `dev/0.1` 的 `9a43f22` 开始，在 `fix/feedback-diagnostics` 实现。教师无需获取反馈码。反馈默认附带近期操作的诊断日志，可在发送前预览或取消，管理员登录后在对应反馈中查看。字段、重试及验收约定见[在线反馈规格](../specs/desktop-webdav-and-online-feedback.md#应用内在线反馈)。

协作服务和 MySQL 增量迁移已部署，Windows 签名预览版已从 `1e8de32` 发布。11 月 22 日更新器已通过加速器下载并验证公开的签名清单和完整更新包，进入可安装状态。教师原机安装重启和正常关闭仍待测试。[预览版下载](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v0.1.0-listening-test.20261124) · [免码反馈与诊断日志验收](../bootstrap/desktop-feedback-diagnostics-20261124-review.md)

## 2026-11-22 教师反馈与 Dependabot #21

开发基线为 `dev/0.1` 的 `e0bc2b4`。修复已从 `fix/desktop-feedback-20261122` 整合到开发分支，Dependabot #21 的依赖补丁同时进入 `main`。该轮的 Windows 签名预览已[发布到 GitHub](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v0.1.0-listening-test.20261122)，截至 11 月 24 日教师尚未开始真机测试。

- 从工作台进入日计划先显示月历，点选日期后打开该日完整的一日活动计划。常用操作依次为「拆分教案并修改」「修改指定内容」「保存」「导出 Word」。
- 各记录编辑页提供一个「任务」入口，可查看该记录的 AI 任务和版本历史。倾听和课程审议从本轮起每次保存完整版本，支持打开查看。工作台、模块列表、各编辑页、设置和管理页均按实际用途精简重复操作。
- 工作台主页提供「在线反馈」，教师已连接或未连接在线协作时都可直接打开反馈表单。
- 更新下载使用 `https://github.ywyz.tech/` 加原始 GitHub 文件地址。使用教师提供的 WebDAV 地址 `https://data.cstcloud.cn/dav/` 核实证书验证故障。
- OpenCode 使用 GLM-5.3，Command Code 使用 GLM-5.3 Flash。各会话维护互斥文件，Codex 用合成数据验证修复、将失败项退回原会话，并维护规格和验收记录。

本轮源码已通过 Codex 独立验收，日计划按最后确认的月历入口交付。修复内容、实测结果及环境限制见[11 月 22 日验收记录](../bootstrap/desktop-preview-feedback-20261122-review.md)。

## 此前交付

- [11 月 19–20 日修复、WebDAV 及在线反馈验收](../bootstrap/desktop-preview-feedback-20261119-review.md)
- [11 月 18 日体验修复、MySQL 联调及签名预览](../bootstrap/desktop-preview-feedback-20261118-review.md)
- [11 月 17 日体验修复](../bootstrap/desktop-preview-feedback-20261117-review.md)
- [在线更新修复及 20261117 预览](../bootstrap/desktop-update-fix-20261117-review.md)
