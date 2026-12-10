# 2026-12-10 日计划集体活动调整签名预览 v2

Windows x64 教师实测预览 `1.0.3-test.20261210v2` 已发布。构建来自修复分支 `fix/desktop-feedback-20261209` 的提交 `1bec831051bba9f26758f999e7d9a66c307a837b`，源码树为 `39c8c30138e3bc15caf10707dbebd97b9a9a189a`，构建标识为 `23de9c7e-9b37-4155-a888-c0381822ecfa`。教学效果待教师实测反馈。发布后再次核对 GitHub 最新正式版仍为 `v1.0.2`。[GitHub Release](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.3-test.20261210v2)

## 教师使用

采用原教案形成集体活动时，需要根据本班情况修改或新增至少一个一级教学环节。教师可以审核 AI 的建议或手动修改，并对照拆分基准核对最终采用的内容。[产品规格](../specs/desktop-ai-daily-plan.md#日计划集体活动必须调整一个教学环节)

[本轮教案验证和失败原因](desktop-required-lesson-adaptation-20261210.md)

## Windows 升级与签名

在 Windows 11 x64 的合成档案中，使用上一公开预览 `1.0.3-test.20261210v1` 的应用及原更新器执行升级。新版页面就绪后正常关闭，已有业务记录、日历和快捷方式均已核对。已检查主程序、更新器、安装程序和卸载程序的 Authenticode 签名与时间戳，使用旧版信任配置验证在线更新清单和 ZIP。此处的实际安装升级验证限于 Windows 11 x64。

## 公开下载

草稿和公开预发布的四项资产都已回读，与本机构建产物逐字节核对，公开下载的 Setup 已再次验证签名和时间戳。

| 公开资产 | 字节 | SHA-256 |
| --- | ---: | --- |
| [KGNext-Windows-x64-Preview-Setup.exe](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.3-test.20261210v2/KGNext-Windows-x64-Preview-Setup.exe) | 49,859,840 | `de9f8d6f7a221a5f72676ce88b6d4ab1b791f5f34ead39f59c26bb2e0c8013ad` |
| [KindergartenManager-windows-x64.zip](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.3-test.20261210v2/KindergartenManager-windows-x64.zip) | 46,998,871 | `a43ec42a15867a5cfbe74ad812ded064217a25bf6c0d4eb27ae68a9cdded989a` |
| [update-manifest-windows-x64.json](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.3-test.20261210v2/update-manifest-windows-x64.json) | 2,726 | `e8f2f79acd8089418df88e7a5940a3aa58a00953be927a2eb62ce3ad04421fec` |
| [SHA256SUMS.txt](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.3-test.20261210v2/SHA256SUMS.txt) | 304 | `bd3caee675e84369005f992cab8dd926543b814c3083dacedc797a3ff1de19f7` |
