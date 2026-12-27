# 统一教师端 P2、P3 归档与恢复记录

2026-12-27 · [当前架构决定](../adr/0008-windows-local-first-and-webdav.md) · [原始产品审核](../specs/unified-desktop-web-architecture.md) · [当前任务](../tasks/current.md)

Windows 教师个人使用、资料保护和跨电脑接续优先。P1 的六组修复已合入开发线，详见 [P1 整合验收](unified-desktop-web-p1-review.md#p1-integrate-01-开发线整合与双会话交接)。P2、P3 保留同一份隔离验证候选。原 P4–P10 和教学检查专项暂停，未启动 P4。旧的两条 `codex/web-p1`、`codex/web-p2` 分支只保存更早的共享周计划原型，不能用来恢复本轮候选。

## 源码身份和核验

| 对象 | 固定依据 |
| --- | --- |
| 原开发基线 S | `706dd3a572d4b1acd4b60b6b9ed560d63d225af6`，tree `f73259729d8494e2cec4bac48ec824cffe62b676`，1,233 项 |
| 原文档 | [docs 999bde0](https://github.com/ywyz/kindergarten-manager-next/tree/999bde09e45564a77b6d37f0fdd253a5f20a34d8/docs)，含[未启动的 P4-01 运行单及两份提示词](https://github.com/ywyz/kindergarten-manager-next/blob/999bde09e45564a77b6d37f0fdd253a5f20a34d8/docs/tasks/current.md) |
| 冻结分支 | `archive/unified-desktop-web-20261227`，唯一新增提交 [5eff97e](https://github.com/ywyz/kindergarten-manager-next/commit/5eff97e5f8517fd624050b41d66c5ff5ef93bf84)，唯一父级为 S |
| 归档树 | `a4750eba9d983464c180a7a969d7d99ac627142e`，1,307 项。74 项新增、16 项修改，无删除，原路径及文件模式保留 |
| 交接包 | [F41 G4 清单](unified-desktop-web-p3-close-review.md#g4-交接与回退)的 OC 41 项与 CC 49 项互斥。OC 负责 Windows、Vue、本机服务与相应测试，CC 负责协作、园所、联合保护、迁移与相应测试 |
| 复原目标 | `F41.manifest` SHA-256 `e9107565cb9cfcde1aeb1d22bab86d1f49ebc30dbdfe8406736dd8548bd8fb06` |
| 本地独立 Git Bundle | `unified-desktop-web-F41.bundle`，含祖先，SHA-256 `5ec1769e83e8bfa7b06f65831c09683c7b1507b30f53c773e53cfad59551cbff` |

A01–A03 核对了 S、两包来源及基线、文件清单、候选摘要、Git 路径、模式、内容与父级。公开范围限 90 项已验源码、测试和迁移。检查新增的地址、凭据样式、个人路径等命中，复核了测试夹具。验收原件、凭据、数据库和运行环境留在受限存储。未重新构建、执行用例或部署。

**按原字节复原。** 从只读 Bundle 克隆至独立空目录或按固定提交取源。先校验父级和树。以 Windows 当轮 S 的归档或 `git -c core.autocrlf=true archive --format=zip 706dd3a572d4b1acd4b60b6b9ed560d63d225af6` 产生基线，对照 `S.manifest`。用 S 到归档提交的 90 个路径的 Git 原始 blob 字节替换或新增，读取二进制流，不经过文本重定向或换行转换。另一条路径是 S 配合 G4 两份累计包各应用一次，不叠加任何早期包。两条路径均逐文件对照 F41，并检查没有遗漏或额外条目。部分文件混用 CRLF 和 LF，直接比较普通检出目录或按行统计不能证明同版。已用独立 Bundle 裸克隆复核上述 Git 路径及全部 1,307 项内容。

## 十轮证据

每轮按原报告核索引摘要，按每行 SHA-256 与相对路径读源，复制后从独立压缩包逐项读回。共 31,138 个索引条目，含跨轮重复记录，不能折算成独立用例数。完整摘要和包大小见受限副本 `03-evidence/verified.json`，该文件 SHA-256 为 `b3fdfe29e8398874c8720ee78104260e8674d11150eafc7c95983e996ae1fe20`。

| 轮次及原始报告 | 证据标识 | 条目 | 索引 SHA-256 前 12 位 |
| --- | --- | ---: | --- |
| [P2a / P3a 第一轮](unified-desktop-web-p2a-p3a-review.md) | k23a | 1,658 | `57db4371e044` |
| [第二轮](unified-desktop-web-p2a-p3a-round2-review.md) | k23b | 1,683 | `3c938ac0aae3` |
| [第三轮](unified-desktop-web-p2a-p3a-round3-review.md) | k23c | 3,457 | `d7082c7e8a79` |
| [第四轮](unified-desktop-web-p2a-p3a-round4-review.md) | k23d | 2,695 | `f5dffee8dedf` |
| [第五轮](unified-desktop-web-p2a-p3a-round5-review.md) | k23e | 4,183 | `4c630053e6c1` |
| [第六轮](unified-desktop-web-p2a-p3a-round6-review.md) | k23f | 4,050 | `c65dfdd131b1` |
| [P2b / P3b](unified-desktop-web-p2b-p3b-review.md) | k23b1 | 3,370 | `3bdcae219378` |
| [P2c / P3c](unified-desktop-web-p2c-p3c-review.md) | k23c1 | 2,706 | `71135a56efd0` |
| [P3d](unified-desktop-web-p3d-review.md) | k23d1 | 3,065 | `939e4d484dd4` |
| [P3 收口](unified-desktop-web-p3-close-review.md) | k23g1 | 4,271 | `256945138c70` |

各轮索引含当时选入的日志、清单、脚本和截图。中断的 `k23e1` 另存 F32 现场清单及 21 项差异，保留原现场，未将 F32 计入通过版。同名旧包按所属轮次、路径与摘要区分。十份索引以外的原运行库、恢复目标、敏感配置、浏览器档案及原始首败现场留在原处，不因本次归档清理或对外传输。备份位置及核对方法写入本机归档说明。

## 可复用边界

- P2 复核了两种启动入口、设备偏好、离线副本、核验到期及浏览器同设备双稿。P2.6 方案 B 和 P3.1 原证明只读查回规则仅按原证据解释。
- P3 复核了合成身份、双库保护、旧重置、授权、预置正文和个人版本的并发、回执、变更与恢复。历史班错配拒绝开通，原版本保留只读边界。F41 现场是 Windows 单机双根与隔离 Linux 路径，实际两台设备、真实旧库和证明来源、个人档案正式开通、生产迁移、正式部署、发行和教师体验均未签收。
- 归档分支不接收日常提交，不向开发或稳定线合并。重启前先明确新的产品决定和许可，逐项复核迁移、数据归属、旧协议、依赖和现行桌面兼容性，再从新候选重验。已归档的入口、供应商安排和白名单失效。
