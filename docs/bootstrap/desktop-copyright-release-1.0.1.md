# Windows 1.0.1 版权信息与双渠道发行复验

教师确认 Windows 10 22H2（19045.3803）上轮轻量预览的联网安装流程成功，并确认本次版权署名为 **Copyright © 2026 ywyz**。本轮由 OpenCode 与 Command Code 使用 DeepSeek V4.1 Flash（max）分工实现，Codex 复验后发布。两个发行标签均指向源码提交 `c6de6cd1c35b17aaacd2d5a57cb28fda8563dc4f`。Git 已确认本地 16 个及远端 6 个 `fix/*` 分支的分支头均已纳入该提交，`dev/0.1` 和 `main` 经快进合并纳入本次修复。

源码验证中，前端类型检查、完整界面测试和生产构建通过。桌面回归 281 项及 3 项子测试通过。备份、恢复及待办相关回归 188 项及 17 项子测试通过。安装器在私有构建副本中生成应用的 Windows 版本资源，两个渠道的成品均保留了对应的应用构建编号。

## 程序内与文件属性

「设置 → 关于本软件」展示确认稿中的版权与许可、免责声明和教学建议。原有「个人数据安全」入口保留。两份许可材料在构建时取自仓库的 [LICENSE](../../LICENSE) 和 [第三方说明](../../THIRD_PARTY_NOTICES.md)。在两个渠道的签名应用中，Codex 拦截外部页面请求，通过键盘逐项展开与收起两份文件，将显示全文与对应源码逐字核对，并打开原有个人数据设置以及五个教学模块。

Windows 读取两个渠道的主程序、独立更新器和安装包属性，六个文件的版权和备注均与确认稿一致。签名、颁发给发行者的证书以及时间戳通过复核。安装包外层的「文件版本」字段显示简短版本文字，完整版本号见发行标签。本轮从安装包头核对到的构建编号为正式版 `deba14c5-5edc-4095-a347-f1b44e419c94`、预览版 `4fdef97e-ea09-4b32-85fd-69ed0667c357`。两个签名安装向导均核对了 Windows 10 x64 支持、微软在线引导程序和可选 Nextcloud 组件。Codex 在独立合成档案中分别使用此前正式版和预览版的更新器升级，检查了业务数据、快捷方式和新程序启动。

## GitHub 发行

| 渠道 | 安装包 | 字节 | SHA-256 | 已验证升级来源 |
| --- | --- | ---: | --- | --- |
| 正式版 [发行说明](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.1) | [Windows x64 安装程序](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.1/KGNext-Windows-x64-Setup.exe) | 49,700,240 | `57ab808bf1d07480be184c855f808c4982f4217bc40499c9bcd0b89ee3263a8c` | `1.0.0` |
| 预览版 [发行说明](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.1-listening-test.20261207) | [Windows x64 预览安装程序](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.1-listening-test.20261207/KGNext-Windows-x64-Preview-Setup.exe) | 49,702,592 | `00ff6cf1866ece3da50a13a12102a046192401e96dfdae0350d6675e875a0e1d` | `1.0.1-listening-test.20261206` |

两个渠道分别发布完整安装包、应用更新 ZIP、签名更新清单及 SHA256SUMS。Codex 验证了每个发行草稿的四项上传文件，并从公开链接重新下载两个安装包，核对其摘要、数字签名和时间戳。上一正式版和上一预览版均从 GitHub 发现本渠道更新。GitHub Latest 指向正式版 `v1.0.1`。

Windows 10 的教师实机结论来自上一轮轻量预览。本次版权界面、安装向导、签名属性及实际升级在 Windows 11 x64 验证。
