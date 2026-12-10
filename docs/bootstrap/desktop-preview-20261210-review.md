# 2026-12-10 日计划教案审核 Windows 签名预览

Windows x64 预览版 `1.0.3-test.20261210v1` 已发布到预览渠道。应用和更新器从 `dev/0.1` 提交 `89a5a75455ea053ecb364e89fc87c6b55c9306b5` 的独立干净检出构建，构建标识为 `f6569e3e-1fff-41ee-9515-95832c0fc6b0`。本次公开为 GitHub 预发布，稳定版频道仍为 1.0.2。[GitHub Release](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.3-test.20261210v1)

## 构建来源

本次采用 [六册教材及幼师贝壳复验](desktop-semester-lessons-20261210.md) 中源码树 `ad2b80145c9d137e7c9b90f15880554507124137` 的七个后端与测试文件。提交前逐文件核对 Git blob，整合后的提交另含验收报告与规格。拆分保留步骤内提示和动作关系，省去网页来源水印。适龄建议仍由教师核对后采用。测试教案的完整原文和个人档案保留在本机。

## 签名、安装与升级

复核主程序、独立更新器、Setup 和卸载器的 Authenticode 签名、证书与时间戳，核对完整 ZIP 和已签名的更新清单。从上一版签名预览 `1.0.3-test.20261209v2` 的隔离安装副本启动原更新器，执行到本版的升级。已核对新程序启动和页面就绪、正常退出、既有合成档案与快捷方式。Windows 10 和教师原机的使用情况待实测。

## 发布资产

公开 Release 使用同一来源提交。上传草稿后回读四项资产，公开后再次核对公开下载与本机产物的字节和摘要，并核验下载的 Setup 签名。

| 公开资产 | 字节 | SHA-256 |
| --- | ---: | --- |
| [KGNext-Windows-x64-Preview-Setup.exe](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.3-test.20261210v1/KGNext-Windows-x64-Preview-Setup.exe) | 49,841,704 | `94255fd78289908e1f2d3144463a4d855a2740b286dd301433fb739958375daf` |
| [KindergartenManager-windows-x64.zip](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.3-test.20261210v1/KindergartenManager-windows-x64.zip) | 46,983,945 | `6ff85bac52819d3bbeed57358119394e38eeb7b574bb8655d473d601dbeb338e` |
| [update-manifest-windows-x64.json](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.3-test.20261210v1/update-manifest-windows-x64.json) | 2,674 | `74aa5266c2c5e80d2187ef310a83aeb93daff0ac46109cb1ac9d131b1238ab65` |
| [SHA256SUMS.txt](https://github.com/ywyz/kindergarten-manager-next/releases/download/v1.0.3-test.20261210v1/SHA256SUMS.txt) | 304 | `01fe14b9b48f06b2cc382c89ad8c9bd09fdda8a6c666c155177dff21d80e1668` |
