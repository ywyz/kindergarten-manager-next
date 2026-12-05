# Windows 10 安装器复验

## 1.0.0 的拒绝条件

教师在 Windows 10 打开正式版安装包时收到系统不受支持的提示，记得版本可能显示为“2009”。原机完整内部版本待确认。

Codex 核对了 GitHub 上 1.0.0 的安装程序摘要，随后按 Inno Setup 6.7.3 的格式读取同摘要 EXE 内的 Setup Header，核验压缩数据的 CRC。读出的产品版本为 `1.0.0`、架构条件为 `x64os`、最低 Windows NT 版本为 `10.0.22000`。安装程序的 SHA-256 为 `1a7e4867cd081714040be264814e723ace60f067c0d5a33acdafc040f6127e9b`。该门槛来自签名安装脚本，同时作用于原正式版和签名预览版。Windows 10 的 20H2（19042）和 22H2（19045）均在安装前被排除。[1.0.0 安装脚本](https://github.com/ywyz/kindergarten-manager-next/blob/3df43ec57df712c4087b832025aba5d912613746/.github/scripts/windows11-signed-preview-installer.iss#L90) · [Inno Setup 版本对照](https://jrsoftware.org/inno-setup/documentation/topic_winvernotes.htm)

## 源码与安装门槛

首轮候选将正式版最低内部版本设为 19042。原机仅有“2009”的线索，无法据此排除更早的 Windows 10。Codex 将这一项退回原 OpenCode 会话。用户随后指定先发布签名预览，OpenCode 将同一修复应用到预览安装器。

Codex 使用项目的 Inno 编译器，分别编译正式和预览条件下的合成安装程序，再从两个 EXE 内部读取设置。两者的最低系统均为 `10.0`，架构均为 `x64os`。正式与预览仍分别读出原有的不同安装登记 ID。通过安装门槛的系统还需具备可用的 WebView2 Runtime 才能打开桌面界面。

## 签名预览包与 Windows 11 复验

预览 `1.0.1-listening-test.20261204` 从 `fix/windows-10-installer` 的 `2e4b1633d0fb044e4b13367e48c8eccbefc24bac` 重新构建，构建 ID 为 `b275c4a1-74ab-4fcc-94c1-60c581e2b265`。冻结包通过 63 项静态检查，便携归档通过 74 项。应用与更新器共 167 个 Windows 二进制文件通过签名核查，其中本轮签署的 29 个带时间戳，138 个供应商签名文件的内容摘要与签名前一致。安装程序和卸载程序分别通过 Authenticode 与时间戳校验。

在最终签名的 `KGNext-Windows-x64-Preview-Setup.exe` 中读出了预览安装登记、`x64os` 和最低版本 `10.0`。Windows 11 x64（内部版本 26300）实际显示了对应版本和构建 ID 的安装向导。点取消并确认退出后安装器正常关闭。前两次自动核查分别因验证脚本未匹配临时进程路径、未定位取消确认对话框而超时，修正定位后用同一安装文件重验通过。

另用 12 月 3 日预览自带的更新器在独立目录完成升级，新程序、服务和工作台就绪，原合成档案可读。在新签名程序内实际打开日计划、周计划、游戏观察、一对一倾听和课程审议。七项读取或导出请求成功，四份照片摘要一致，反馈入口读取的版本正确。

源码独立回归通过 207 项桌面版本、构建和更新测试，另有 72 项安装器与许可证测试通过。补录了历史升级回归，最终版本测试文件的 9 项全部通过。另核查一项既有提示词清单用例，`test_resource_bundle_check_requires_exact_daily_and_observation_rows` 预期 15 行，实际清单有 41 行。在原 `main@c30f8f0` 和本次修复上均能复现，此项仍待单独维护。

## GitHub 下载与在线检查

四个附件在 GitHub 草稿中回下载后，安装程序、更新 ZIP、签名清单和 SHA256SUMS 均与本地文件逐字节一致。发布为预览版后，匿名下载的安装程序为 47,841,008 字节，SHA-256 为 `7fa78ae0e79585497b932af9f789113eb8292315a9709cd159f06b6c40b7238d`，Authenticode 签名和时间戳有效。上一版预览在线识别到本次版本和构建 ID，并允许下载 46,834,122 字节的更新包。GitHub Latest 仍为 `v1.0.0`。[下载签名预览安装包](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.1-listening-test.20261204/KGNext-Windows-x64-Preview-Setup.exe) · [GitHub 预览版](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.1-listening-test.20261204)

## Windows 10 实机验收

12 月 4 日用户在新装的 Windows 10 22H2（内部版本 `19045.3803`）上报告：安装器已打开并完成安装，原来的系统版本拦截未再出现。SmartScreen 显示“未识别的应用”，用户核对的安装包证书签名正常。首次打开应用提示未检测到 WebView2 Runtime，尚未进入工作台。

该次实机使用的 .20261204 预览安装器未附带运行时。Codex 核对了启动器使用的产品 GUID、当前用户与系统安装的注册表位置，均与微软的 x64 检测说明一致。7 项合成检测测试通过。仅凭首启提示无法区分未安装与安装登记异常。此机可用同一 Windows 账号运行微软 Evergreen Standalone Installer（x64），再重开预览版，核对建档与重开后的读取结果。[微软运行时下载](https://developer.microsoft.com/zh-cn/microsoft-edge/webview2/#download) · [微软检测说明](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution#detect-if-a-webview2-runtime-is-already-installed)

使用 Windows 10 22H2 简体中文 x64，在 `winver` 记录完整内部版本。核对签名和安装程序摘要后，以普通用户完成安装。打开应用，使用合成资料建档，进入工作台，关闭后重新打开并读回同一档案。记录安装提示、WebView2 Runtime 状态和首启结果。若再次失败，记录发生在打开安装器、复制文件还是首次打开主窗口，并退回本轮实现会话。正式发行须待用户的 Windows 10 实机通过。

## WebView2 离线安装复验

用户选择随完整安装包附带微软 x64 Evergreen Standalone Installer。Codex 从微软 x64 下载地址取得 294,666,976 字节的原件，核实 Microsoft Corporation 的 Authenticode 签名和时间戳。原件 SHA-256 为 `e5b687c6ac28691e4d367f2f697e702f387cac7d41c3eacb28a81af1661ad81b`。其外层文件的产品名为 Microsoft Edge Update，内部原始文件名为 MicrosoftEdgeUpdateSetup.exe。构建按微软官方 x64 文件的摘要和签名认证输入。更新该摘要前需重新从微软取得并核验原件。[微软离线分发说明](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution#offline-deployment)

OpenCode 修正安装脚本后，两套渠道配置均通过 Inno Setup 6.7.3 编译并读回各自的安装登记和 Windows 10 门槛。Command Code 首次编写的输入检查会误拒微软原件，Codex 复现后退回同一会话修正。隔离测试执行了实际 Pascal 判断和真实内嵌文件解包，模拟注册表、用户选择及微软安装程序的返回状态。9 种情形通过，覆盖已安装、静默缺失、拒绝、解包失败、无法启动、安装失败、返回成功但未登记、登记成功和全零版本。实际测试机上的运行时安装、建档及重开待验。

## 内置运行时的签名预览

预览 `1.0.1-listening-test.20261205` 冻结自 `0acee3c323db75631456e874a13613b388f7007f`，构建 ID 为 `d97bedf2-272c-4907-8956-cac90b9a9690`。Codex 用真实微软原件执行了安装、运行时检测、许可布局和版本回归，88 项通过。冻结包和便携归档分别通过 63 项和 74 项静态检查。签名后的应用与更新器共通过 167 项 PE 签名核查，29 项为本轮签署并带时间戳。安装器和卸载器均通过发布证书与时间戳验证。

最终安装器为 342,507,328 字节。从其 Inno 数据中读回了正确的预览登记、x64 架构、Windows 10 门槛、内嵌文件名与摘要，并与微软原件逐字节核对。应用更新 ZIP 为 46,834,653 字节，未包含离线运行时安装程序。Windows 11 实际打开了新签名安装向导，旧预览 `.20261204` 自带的更新器成功升级，桌面、服务和工作台就绪，合成档案及既有快捷方式保留。新版实际打开了五个教学模块。

GitHub 以 Pre-release 发布。草稿四项资产与本地文件相符。匿名回下载的安装程序 SHA-256 为 `9e458f12d4e454868184243a2c0437de87f46cc74676bd1a0acdebffb0ab3e43`，证书签名和时间戳有效。上一预览的工作台识别到了此次版本。Latest 仍为 `v1.0.0`。[下载签名预览安装包](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.1-listening-test.20261205/KGNext-Windows-x64-Preview-Setup.exe) · [预览发行说明](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.1-listening-test.20261205)

## Windows 10 实机反馈（2026-12-05）

教师在此前报告的 Windows 10 22H2（19045.3803）上反馈离线预览测试成功，随后因安装包较大，选择改用微软在线引导程序。新一轮轻量预览需单独验证联网补装流程。
