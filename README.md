# kindergarten-manager-next

面向幼儿园教师的本地教育工作支持应用。Windows 10 / 11 x64 正式版 1.0.3 支持日计划、周计划、游戏观察、一对一倾听和课程审议。项目由个人维护，原创内容采用 MIT 许可，暂无商业发行计划。

默认分支 `main` 保存稳定源码，`dev/0.1` 用于开发集成，`docs` 用于文档维护。

**更新前请先备份档案。** 首次安装、调整 Nextcloud 待办组件或旧版本无法发现预览更新时，请下载完整安装程序。缺少 WebView2 时，向导会询问是否联网补装。已安装 12 月 13 日预览的教师可在「设置 → 应用更新」检查预览更新。若旧版因自选游戏目标校验无法备份，请保留原档与已有备份，升级后先新建本地完整备份，核对成功后再备份到 WebDAV。

| 渠道 | 完整安装程序 | 发行说明 |
| --- | --- | --- |
| 正式版 1.0.3 | [下载正式版](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.3/KGNext-Windows-x64-Setup.exe) | [查看正式版说明](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.3) |
| 签名预览版 1.0.4-test.20261215v1 | [下载预览版](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.4-test.20261215v1/KGNext-Windows-x64-Preview-Setup.exe) | [查看预览版说明](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.4-test.20261215v1) |

本次预览修复自选游戏补目标后无法备份的问题。周计划支持保留原目标并补足 3 项，单周导出用周次命名，等待 AI 时可以离开。长日计划的右栏随工具栏高度调整。设置中单列「应用更新」，可检查版本并选择正式版或预览版。本次安装程序使用 Inno Setup。[本轮复验](docs/bootstrap/desktop-feedback-20261215-review.md) · [此前 360 告警核查](docs/bootstrap/desktop-feedback-20261208-review.md)。如遇拦截，请暂停安装或更新，保留防护。

在「设置 → 关于本软件」可查看版权署名、免责声明及两份离线许可材料。[1.0.3 正式版复验](docs/bootstrap/desktop-feedback-20261212-review.md) · [版权与许可复验](docs/bootstrap/desktop-copyright-release-1.0.1.md) · [任务进度、过程标红与预览版复验](docs/bootstrap/desktop-preview-20261207-review.md) · [当前任务](docs/tasks/current.md)

**预览版的自动备份会占用更多空间。** 从本版起，原定时计划沿用频率，每次生成完整包。请先检查目标空间或远端配额。进入「设置 → 备份与恢复」选择本地或 WebDAV 备份和恢复。Nextcloud 文件目录可通过 WebDAV 连接，待办同步保持独立。要换机携带 AI 密钥，请在加密备份中勾选携带 AI 配置和密钥，保管好备份密码。恢复旧增量版本仍需原始完整包和中间所有前序文件。[备份与恢复说明](docs/specs/desktop-backup-restore.md)

The Windows 10 and 11 x64 stable edition includes daily and weekly planning, game observation, one-to-one listening and curriculum discussion. Personal records stay on the teacher’s computer. Original code and documentation are MIT licensed. [Maintainer](https://github.com/ywyz)

## 正式版功能

- 从工作台日期打开日计划，拆分原教案、调整活动过程或编辑其它栏目。只显示一份过程，改动的内容标红。当天活动各栏填好后，在「今日活动状况」写一句观察或下一步设想即可生成反思。生成后自动保存并定位到「一日反思」。[日计划说明](docs/modules/daily-plans.md)
- 使用本人的日计划和手填内容制作周计划，一次带入周游戏与重点区域。缺少领域的集体活动可由 AI 判断。游戏、栏目和材料可以分别生成，结果直接进入相应草稿。选定确认版本后可导出 Word。[周计划规格](docs/specs/desktop-weekly-plan.md)
- 五个模块均可在编辑页查看 AI 进度和供应商返回的思考内容。成功结果带入教师发起生成时选定的内容。教师在等待期间改写的文字得以保留。遇到可重试的生成失败时自动再试一次。发送后断流会标记结果未知，请先核对回执。
- 在「设置 → 备份与更新」使用本地文件夹、WebDAV 或 Nextcloud，手动创建完整或增量备份，也可按小时间隔自动备份。手动备份和自动备份计划均可在启用密码加密后勾选携带 AI 配置和密钥，供换机恢复。[备份与恢复说明](docs/specs/desktop-backup-restore.md)
- 使用本地教师档案、班级及学期配置，无需旧版账号注册和管理员分班。
- 在工作台或设置中打开问题反馈，查看本机提交的反馈、管理员答复和处理状态。[在线反馈说明](docs/specs/desktop-webdav-and-online-feedback.md)
- 在「个人待办」输入标题后按回车即可创建，默认隐藏已完成项。连接自己的 Nextcloud 清单后，可设置自动同步间隔或手动同步。[待办同步](docs/adr/0006-optional-nextcloud-tasks.md)

- 记录一对一倾听、整理游戏观察文字和照片，或编写课程审议。已有记录可从对应模块继续编辑。[倾听规格](docs/specs/desktop-one-to-one-listening.md) · [课程审议规格](docs/specs/desktop-curriculum-deliberation.md) · [五模块复验](docs/bootstrap/desktop-feedback-20261202-review.md)

当前桌面正式版面向 Windows 10 / 11 x64。当前采用 Vue 3、TypeScript、Element Plus，Python/FastAPI、SQLAlchemy/Alembic、SQLite，以及 pywebview/WebView2。系统架构见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 开发状态

2026-11-06 历史桌面候选的关闭／恢复修复已在原 Windows 11 测试机用 `b657363` 同源候选验证；结果按原候选身份保留。普通保存关闭、渲染器与浏览器故障后明确重开、独立冷启动读回已保存内容均通过。同一候选的渲染器故障提示也通过了 Enter／Escape 人工补验。具体制品、退出回执及仍待观测的内部行为见[测试机报告 §10](docs/bootstrap/desktop-windows11-white-concurrency-review.md#10-2026-11-06b657363-原-windows-11-关闭恢复增量)。

周计划首片的指定 Word 和教师确认、后续周 AI 与材料的实际操作各有独立记录。旧候选的结果按各自来源保存；Windows 10、WPS、其它显示配置及干净机仍待验证。见[周计划目标机收口](docs/bootstrap/desktop-weekly-target-test-closeout.md)和[周 AI 目标机报告](docs/bootstrap/desktop-weekly-ai-windows11-target-review.md)。

一对一倾听记录和课程审议已实现并纳入当前桌面源码；可选同班在线协作分别部署到正式与预览服务，桌面仍以本地 SQLite 保存个人资料，在线服务保存同班共享字段。见[倾听产品规格](docs/specs/desktop-one-to-one-listening.md)、[倾听工程设计](docs/specs/desktop-one-to-one-listening-engineering.md)、[课程审议规格](docs/specs/desktop-curriculum-deliberation.md)及[当前任务](docs/tasks/current.md)。

应用更新通过本项目 GitHub Releases 判断版本，普通代码提交不会触发更新提示；源码运行只读检查版本，禁止下载／安装替换仓库程序。正式版默认从正式渠道接收更新。需要同时体验预览功能时，可另行安装上方的签名预览版。预览版检查正式版时，按北京时间比较发布日期，同日或更早的正式版不会提示更新。从 `1.0.2-test.20261207v1` 起，可在预览程序的工作台选择「检查更新 → 预览」，下载并验签后选择「安装并重启」。AI 失败时保留原内容，结果不明的重试须确认可能重复处理或计费。[在线更新核查](docs/bootstrap/desktop-update-fix-20261117-review.md)和[多设备反馈](docs/bootstrap/desktop-multi-device-preview-review.md)保留各版本的验证边界。

## 数据和 AI

业务数据保存在使用者电脑上。启用 AI 后，应用会按使用者发起的操作，将相应文字和照片发送到其配置的供应商；AI 不是完全离线能力。当前应用供应商范围是 DeepSeek 官方 API 与 MiMo 标准 API。开发工具使用的 OpenCode 套餐不是应用内供应商接口。

不要将真实儿童资料、业务数据库、导出文件、API 密钥、证件或账单提交到仓库和 Issue。反馈问题时请使用合成资料，先删除个人信息。

## 从源码运行

以下命令用于 **Windows PowerShell 下的新克隆目录**。本轮经用户确认沿用 **CPython 3.14.10、Windows x64、标准 GIL**，依赖锁保持不变；旧3.14.7结果保留原身份，不代表所有Python版本均已验证。需准备 WebView2 Runtime、满足 [frontend/package.json](frontend/package.json) 引擎要求的 Node.js，以及 uv。已有开发环境应复用原环境，避免覆盖既有验证包或数据目录。

```powershell
git clone --branch dev/0.1 --single-branch https://github.com/ywyz/kindergarten-manager-next.git
Set-Location kindergarten-manager-next

# 先确认所选解释器为 CPython 3.14.10 x64 标准 GIL，再创建新环境。
py -3.14 --version
py -3.14 -m venv desktop/.venv-d1
$sourcePython = Join-Path $PWD 'desktop/.venv-d1/Scripts/python.exe'

# 安装现有锁定集合；不重新求解或升级依赖。
$wheelOnly = ((Get-Content desktop/requirements-d1.lock.txt |
    Select-String '^([A-Za-z0-9][A-Za-z0-9_.-]*)==') |
    ForEach-Object { $_.Matches[0].Groups[1].Value } |
    Where-Object { $_ -notin @('proxy-tools', 'proxy_tools') }) -join ','
if (-not $wheelOnly) { throw '未读到锁定包名，停止安装' }
uv pip sync desktop/requirements-d1.lock.txt --python $sourcePython --require-hashes --build-constraints desktop/requirements-d1-build-constraints.txt --only-binary $wheelOnly --strict --default-index https://pypi.org/simple --no-python-downloads --no-managed-python
if ($LASTEXITCODE -ne 0) { throw '依赖安装失败，保留环境和日志，不跳过校验' }

npm --prefix frontend ci
if ($LASTEXITCODE -ne 0) { throw '前端依赖安装失败' }
npm --prefix frontend run build:d1 -- --outDir ../build/source-preview/frontend --emptyOutDir
if ($LASTEXITCODE -ne 0) { throw '前端构建失败' }

# 首次源码体验使用专用数据与凭据目录。已有体验环境继续使用原来的配置。
$previewRoot = Join-Path $env:LOCALAPPDATA 'KGNext-New-Source-Review'
$previewData = Join-Path $previewRoot 'data'
$previewCredentials = Join-Path $previewRoot 'credentials'
$env:APP_DISABLE_DOTENV = '1'
& $sourcePython -X utf8 desktop/d1_main.py --frontend build/source-preview/frontend --data $previewData --credential-root $previewCredentials
```

从源码首次启动时，先填写 AI 服务地址、模型和 API Key，再选择是否使用 WebDAV 备份，随后填写本地教师档案。两个连接都可以稍后在设置中补填，手工编写、保存和导出也可以直接使用。选择 WebDAV 时，填写服务提供的目录地址、用户名和专用密码。推荐使用[中国科技云数据胶囊](https://data.cstcloud.cn/)。

源码更新后应先查看迁移说明，并继续使用明确指定的数据目录。请避免同时开启多个实例操作同一份数据。

以上是源码运行方式，不是已完成签名的发行包安装说明。当前开发机无需为了源码体验关闭 Windows 安全保护。

## 维护、许可和项目资料

- [维护者说明 / Maintainer statement](MAINTAINERS.md)
- [MIT 许可证](LICENSE)
- [第三方依赖与资源说明](THIRD_PARTY_NOTICES.md)
- [Certum 开源证书申请资料](docs/opensource/certum-application.md)
- [开源准备检查记录](docs/bootstrap/open-source-readiness-review.md)
- [项目规格与阶段证据](docs/bootstrap/README.md)

MIT 许可适用于本项目有权授权的原创内容；第三方依赖、运行时、商标及其他来源材料保留各自权利和许可。Word 模板的授权范围以资源说明及开源准备检查记录为准。未来若提供商业版本，需要分别处理源码许可、第三方许可及代码签名证书用途。
