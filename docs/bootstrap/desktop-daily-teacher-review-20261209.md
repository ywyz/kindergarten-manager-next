# 日计划教师审核与 Windows 签名预览 1.0.3-test.20261209v2

[GitHub 预览发行](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.3-test.20261209v2) · [已验收源码](https://github.com/ywyz/kindergarten-manager-next/commit/9745e5fc92ce0aac9ffaa257b592ab0439bd5a62) · [日计划规格](../specs/desktop-ai-daily-plan.md#2026-12-09-日计划拆分由教师审核适龄只标记实际变化)

## 教师使用与复验

在日计划粘贴教案后点「拆分教案并修改」。教师可以对照完整原文，检查模型给出的主题、目标、准备、重点、难点和过程，修改后保存。适龄判断使用当前六栏和年级。过程已合适时显示「无需调整」，替换或插入时只将所改的一级环节整段标红。

Codex 用原创合成教案《声音邮局》通过本地服务、任务执行器和回环 TLS 服务记录应用实际发出的请求，以受控回复重现模型改字、改数量和漏环节。基线 `74c328c` 将模型纠正的「声音」回填成原文「生音」。在本次来源上检查原始输入、未经教师编辑的候选和最终正文，并关闭重开。桌面核对使用 Windows 11 原生 WebView2、正式 Vue 页面及独立合成档案。

| 用例 | 观察结果 |
| --- | --- |
| 教师审核拆分 | 纠正错字、准备从 3 个纸筒变成 8 个、漏掉末环节、陌生排版均可审核。原文缺重点和缺难点分别处理。每份合法拆分只发出一次请求。 |
| 采用与原文 | 教师决定前检查数据库正文。编辑准备栏后保存重开，原文仍为最初粘贴的文本，初始候选可独立读回，保存版本保留拆分基准。 |
| 适龄定位 | 对两个同文环节替换第二个、从首位或中间插入、无需调整，核对实际请求的六栏和年级及页面计算后的颜色。每次只显示一份过程，顺延编号保持原色。 |
| 过期输入和失败 | 等待结果期间修改内容后保留教师输入。基于旧输入预览采用得到 `409 AI_SOURCE_CHANGED`。畸形 JSON、字段不符和越界操作均核对任务终态和请求次数。 |
| 版本兼容 | 旧候选、个人提示词和旧档案有独立样本。新版请求保留教师个人指导，两种旧签名包档案均能升级。新旧契约不兼容时，客户端回退到实际内置指导。新版签名合成包也可正常启用。 |

## 原会话返修与源码验证

OpenCode 在 `fix/desktop-feedback-20261209` 负责后端，Command Code 在同一工作树负责前端。两者使用 DeepSeek V4.1 Flash、最高推理强度。独立复验发现越界索引导致任务停留在执行中、缺操作的整篇回复被接受、既有签名提示词包与新默认修订发生冲突。桌面另复现教师确认前自动写入正文、手动适龄候选编辑后采用时返回 422、手工保存拆分稿后丢失来源，以及审核页同时显示两份过程。原会话处理后，Codex 复跑反例和相关回归。 原 OpenCode 按验收文件和 Git 树提交并快进合入 `dev/0.1`。核对远端十条 `fix/*` 分支后，全部分支头均已包含在本次构建来源中。

后端 34 个相关测试模块共 654 项通过，另有 214 个子测试通过。前端 TypeScript 检查、正式 D1 测试入口和日计划专项检查通过。六组 Windows 11 窗口用例覆盖教师修改并保存、取消、等待编辑、重复环节、首位及中间插入、手动适龄候选。原应用任务和模拟供应商之间通过本地 TLS 通信。测试使用新合成资料，每组网络守卫的外连尝试数为零。

新拆分与适龄使用契约 v2。对已开始并锁定 v1 的任务，两类固定系统提示词均与旧源码渲染结果逐字节一致。旧版生成的适龄候选可以查看。跨契约尝试采用时，服务返回 `409 AI_CONTRACT_OBSOLETE`。此前保存的正文和原稿可以继续打开。

本轮模型输出来自受控测试服务。上一个预览的真实供应商调用和教师原机问题分别保留在[上一轮报告](desktop-feedback-20261209-review.md)。本轮未重测 Windows 10、WPS、干净机或教师原机。

## Windows 预览发行

签名预览为 `1.0.3-test.20261209v2`，构建标识为 `0ddc475d-0e8e-4eac-bbf4-679e02350a2e`，来源提交为 `9745e5fc92ce0aac9ffaa257b592ab0439bd5a62`。从干净来源重新编译 Windows x64 主程序和独立更新器，并打包完整安装程序。核对主程序、更新器、安装和卸载程序的 Authenticode 签名与时间戳。更新清单经过签名校验。

| 签名文件 | SHA-256 |
| --- | --- |
| `KindergartenManager.exe` | `4283e360911144ada9f7ad61a4ccc86d32019c77b19b95fb5ade1ba62dfe1512` |
| `KindergartenManagerUpdater.exe` | `e16804ffb7e98547dbc547066a0a42f0a5a13b11b8991020945a75810a1d0829` |
| `KGNext-Windows-x64-Preview-Setup.exe` | `420d7a1ad3a569881d067d538d05ee68a11fd62bee7dfd011b1103c3cbbfd85b` |
| `uninstaller-signed.exe` | `38063c093dd2e8d20a9b653d8e159dbad781a7a2fc8d7c122b6b8e65c6444e9a` |

从公开签名预览 `1.0.3-test.20261209v1` 的安装副本启动旧主程序和随包更新器。升级正常关闭旧进程、安装新版本并打开页面，再正常退出。独立档案通过 SQLite 完整性与外键检查，五个模块的合成业务记录、日历记录、原快捷方式和更新器均已核对。旧更新器 SHA-256 为 `e3259f8d6e62b758ac574a2be8d79829ee84bd903e5c3e46885748981e59c0d1`。

GitHub 草稿四项资产已回读核对。公开后再次从下载地址核对全部字节、大小和 SHA-256，并复核公开安装程序的 Windows 签名与时间戳。正式发布频道仍指向 `v1.0.2`。

| 公开下载 | 字节 | SHA-256 |
| --- | ---: | --- |
| [KGNext-Windows-x64-Preview-Setup.exe](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.3-test.20261209v2/KGNext-Windows-x64-Preview-Setup.exe) | 49,839,848 | `420d7a1ad3a569881d067d538d05ee68a11fd62bee7dfd011b1103c3cbbfd85b` |
| [KindergartenManager-windows-x64.zip](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.3-test.20261209v2/KindergartenManager-windows-x64.zip) | 46,973,401 | `19a95e0baf0eec57cd2eb42db15b92f704dc770e58b738285a777bd254263bb9` |
| [update-manifest-windows-x64.json](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.3-test.20261209v2/update-manifest-windows-x64.json) | 1,733 | `24825de73ecc5b490a901facf0c99abe3f7afbbf27b1cd3ef08fde892338dc13` |
| [SHA256SUMS.txt](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.3-test.20261209v2/SHA256SUMS.txt) | 304 | `5feabba28c568d2783045945204ae59144125b870bcdddce04b6fc2bfd3b9960` |
