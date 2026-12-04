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

使用 Windows 10 22H2 简体中文 x64，在 `winver` 记录完整内部版本。核对签名和安装程序摘要后，以普通用户完成安装。打开应用，使用合成资料建档，进入工作台，关闭后重新打开并读回同一档案。记录安装提示、WebView2 Runtime 状态和首启结果。若再次失败，记录发生在打开安装器、复制文件还是首次打开主窗口，并退回本轮实现会话。正式发行须待用户的 Windows 10 实机通过。
