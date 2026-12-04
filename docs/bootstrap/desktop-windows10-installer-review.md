# Windows 10 安装器复验

## 1.0.0 的拒绝条件

教师在 Windows 10 打开正式版安装包时收到系统不受支持的提示，记得版本可能显示为“2009”。原机完整内部版本待确认。

Codex 核对了 GitHub 上 1.0.0 的安装程序摘要，随后按 Inno Setup 6.7.3 的格式读取同摘要 EXE 内的 Setup Header，核验压缩数据的 CRC。读出的产品版本为 `1.0.0`、架构条件为 `x64os`、最低 Windows NT 版本为 `10.0.22000`。安装程序的 SHA-256 为 `1a7e4867cd081714040be264814e723ace60f067c0d5a33acdafc040f6127e9b`。该门槛来自签名安装脚本，同时作用于原正式版和签名预览版。Windows 10 的 20H2（19042）和 22H2（19045）均在安装前被排除。[1.0.0 安装脚本](https://github.com/ywyz/kindergarten-manager-next/blob/3df43ec57df712c4087b832025aba5d912613746/.github/scripts/windows11-signed-preview-installer.iss#L90) · [Inno Setup 版本对照](https://jrsoftware.org/inno-setup/documentation/topic_winvernotes.htm)

## 源码与安装门槛

首轮候选将正式版最低内部版本设为 19042。原机仅有“2009”的线索，无法据此排除更早的 Windows 10。Codex 将这一项退回原 OpenCode 会话。用户随后指定先发布签名预览，OpenCode 将同一修复应用到预览安装器。

Codex 使用项目的 Inno 编译器，分别编译正式和预览条件下的合成安装程序，再从两个 EXE 内部读取设置。两者的最低系统均为 `10.0`，架构均为 `x64os`。正式与预览仍分别读出原有的不同安装登记 ID。通过安装门槛的系统还需具备可用的 WebView2 Runtime 才能打开桌面界面。

## 实机验收

使用 Windows 10 22H2 简体中文 x64，在 `winver` 记录完整内部版本。核对签名和安装程序摘要后，以普通用户完成安装。打开应用，使用合成资料建档，进入工作台，关闭后重新打开并读回同一档案。记录安装提示、WebView2 Runtime 状态和首启结果。若再次失败，记录发生在打开安装器、复制文件还是首次打开主窗口，并退回本轮实现会话。正式发行须待用户的 Windows 10 实机通过。
