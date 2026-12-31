# UP　升级前完整备份与回退保护验收记录

2026-12-31 · [实施方案](../specs/desktop-pre-upgrade-protection.md) · [验收标准](../specs/desktop-pre-upgrade-protection-acceptance.md) · [运行单](../specs/desktop-pre-upgrade-protection-runbook.md) · [当前任务](../tasks/current.md)

**UP 已合入并推送至 [`dev@e6ccff9`](https://github.com/ywyz/kindergarten-manager-next/commit/e6ccff94c1cbca2cd54134542d65b6c650117dae)。WD1 继续暂停。** 在 Windows 11 x64 源码合成环境中，0029 旧端仅凭升级前完整包就能在空目录取回资料和照片。迁移已提交但复核中断时，新版重启先复核，未通过前保持停写。

## 保护点与回退

| 什么时候使用 | 保留什么 | 能恢复到哪里 |
| --- | --- | --- |
| 迁移前校验 | 原有 `pre-D2-*.sqlite` 和清单 | 用于验证数据库。单独交给旧端会缺少外部图片 |
| 升级前回退 | 同一已验副本和登记资源生成的格式 1 完整包 `migration-backups/<操作号>/pre-upgrade.kgmbackup` | 用匹配的旧版在独立空目录恢复到升级前时点 |
| 确认换档 | 独立的 `pre-restore.kgmbackup` 与恢复日志 | 保留换档前本机独有的资料，即使已有升级保护也要生成 |
| 升级后另有编辑 | 各端新版完整包或保全的新版资料组 | 新编辑从对应新版资料找回。旧点不含后续编辑 |

已确认的本机自动保护规则是同卷独占建目录，访问限当前用户与 SYSTEM，原目录权限不变。升级前提示照片、未设密码、请勿分享、位置和空间需求。**普通保护包未加密**，不增加可携带的 AI 密钥段。默认保留，不上传、不计为计划成功、不自动删除。权限或空间无法保障时停止升级。换机或防范同盘损坏仍需另存独立副本。

回退先停止两端写入和共同发布，保全原组、保护点、日志、未保存输入及各自的新编辑。恢复日志优先，活动组不明时不切换。仅在受限的独立旧版空目录预览并确认恢复，冷开两次，核教学历史、图片及待办，再备份并另根试读。由教师确认选点后才能安排切换，不原位降级，不自动合并。旧版校验可能留下解包资料，须一并受限保管。

## 首败与复验

[WD1 首轮](desktop-webdav-wd1-g1-evidence.md)的故障在原始基线 S 和 [LC 提交 C](desktop-legacy-incremental-restore-review.md) 分别复现。M03 在数据库提交后复核失败，重启见 0030，未复核即开始补种。M04 只交 SQLite，旧端能开库却找不到登记的 12 份图片，重新打包返回 `BACKUP_PATH_INVALID`。M05 的旧版预制完整包可独立恢复，仅作为对照。

| 范围 | 核定结果 |
| --- | --- |
| UP01–05 | 0029 的 72 表升级为 0030 的 73 表。完整包内数据库与迁移前副本逐字节一致。独立旧端仅收包，阻断借用原库和缓存，恢复、两次冷开、再备份及另根读回通过。分别核 12 份观察资源和含 4 份倾听图的 16 份样本，另有无图和仅历史引用样本。WAL、占用和漂移按 G3 原件核对 |
| UP06、13 | 核预算等值及少 1 字节、权限拒绝、发布和读回失败。核普通点、口令包及显式携带合成配置的区别。未使用真实凭据 |
| UP07–11 | 最后状态为 `migrating` 时按实际库头判断。6 次提交前受控退出仍为 0029，重启各迁移一次。3 次提交后退出已为 0030，重启各复核一次，迁移重放为零。另连续两次复核异常均停写，持久读回 `verified` 后才放行。坏记录、图片、包、业务行及不明换档组均阻断启动写入 |
| UP12、LC01–14 | 旧端拒读新库和新完整包，原旧档可重开。普通 7 页和同目标 105 页变化均用原父。O → V 的 11 页历史特例只在匹配条件下重建一次私有基线。本机和回环 HTTPS 均验取消、再确认和恢复冷开，目标 1 条待办和 12 份资源相符 |
| UP14–16 | 单机双根核 11 个包。模拟选择 OA，保留另一旧点 OB。B 采用前的独立保护可取回本机原独有项，新编辑分别从 NA、NB 找回。宿主提示和暂停写入按源码核验，未运行安装包窗口 |

原 OpenCode Go 负责源码和仓库测试，Codex 分批审核。G2 第四批 Command Code 额度不足，按当轮授权由 Codex 另根补证。G3、G4 另有两个独立只读取证会话。各阶段结果按当时的候选区分。

- G2 先以 4 项失败、1 项通过固定首败。曾有候选放宽旧链的空 AI 合同，退修后将例外限于通过原头结构检查的 UP 入口。双未决时漏报暂停备份，退修后复验提示和停写。
- G3 先后复现 260 字符起复制失败、300 和 310 字符宿主临时包失败。最终候选 W 改用同目录随机短名，复验至 310 字符。此前受阻的 37 项和另 2 项已纳入正式 20 组，收集、执行、通过各 426 项，无跳过或漏跑。首败和重试未重复计数。
- G4 独立终验 95 个进程，86 个正常退出，9 个在指定位置退出并验证重启。涵盖 LC 后端、本机及回环入口。G3 原件另核，不合计为新执行。旧端恢复后每个受测根留有 8 个文件，包括解包数据库。当前候选普通和口令恢复对照未见同类残留。
- G3 两次汇总输出曾指向公共临时目录，已保留偏差并在独占根复验。G4 早期汇总摘要有冲突，以实物复算及更正记录为准。独立终验首次守卫误拦和 11 页样本待办数误判均保留首败，另根复验通过。

## 版本与逐文件核对

| 对象 | 身份 |
| --- | --- |
| 旧读端 O、历史写端 V | `e4e3cda98b0d69048f89131956403251a1499143`、`505051094fd878ccd34d48835631b3f65908cb6b` |
| 对照 S、唯一父 C | `706dd3a572d4b1acd4b60b6b9ed560d63d225af6`、`b07c80220e6f664dea1ccdb78c6a71ef1c796ebf` |
| 父树、冻结树 W | `87cd1d9dc0fda3e7d2b9f9cc2d5ee9109d87a093`、`945f41130b2d551bd691b7169419eb0fd57014b0` |
| 实际提交 | `e6ccff94c1cbca2cd54134542d65b6c650117dae`，提交树与 W 一致 |
| 环境 | 标准 GIL CPython 3.14.10，48 项桌面依赖锁未变。30 个本地修订，单头 `20261201_0030_local_weekly_domain` |
| 原执行依据 | `docs@f1c6ff0cb787900076480a8a6f5578c43822f4c8` 加当时的 5 改 1 新。执行时任务入口 SHA-256 为 `1d91628b7544d34b632e2828caac05024a888fb06dc1c692fc693243e1f7adb5` |

7 项修改、2 项新增，均为 `100644`。下表列出父提交与实际提交中的完整对象号。

| 文件 | C blob | W blob |
| --- | --- | --- |
| `backend/app/local/backup_incremental.py` | `684a29c38b4c419a0afe24bf9985a11c7039fcfc` | `ad00a189b06ec440d98ec67f9f25a1b4bc72a40b` |
| `backend/app/local/backup_snapshot.py` | `4efcb7b8dc8cc32d4be1af099d69c041cc9254c0` | `c24c1c1162f88427ac82fed7653156de1c648664` |
| `backend/app/local/backup_validate.py` | `3d5f9a544b42242b15b48e6e3672e11d0009835c` | `c20bcb76958f7ded8518e30fe531b5b93c1bbb21` |
| `backend/app/local/restore_recovery.py` | `eb7753ede47e63c7d9ce3484c6d73e83aac979ac` | `8e8189fa6b4634c4e339a20309f98ecb7e0b9d62` |
| `backend/app/local/runtime.py` | `96b604bc43948e21a361453e669c8a7b51229f22` | `186e4636d82b068719e8e9e091fb17523cc59acc` |
| `backend/app/local/upgrade_protection.py` | 新增 | `a861e2706c683bb15a57d43fa5ca9f19ebe9399f` |
| `backend/tests/local/test_backup_cross_revision.py` | `d37f865537e6e5df1586030e79f640bece133f95` | `3da68d3dde71562057c06d9b264a1599f05f3c4b` |
| `backend/tests/local/test_upgrade_protection.py` | 新增 | `1180d35f67372bb06f1453b09aea9892ebc69354` |
| `desktop/d1_main.py` | `ed7d23cf93994f236008f1a46e28d1d1252525d9` | `9ea03b10f6e157f1d94adebec677d22eb42f6468` |

## 开发线交接

原 OpenCode Go 在同一原生 `build` 会话使用 `opencode-go/deepseek-v4.1-flash#max`。它精确暂存 9 项，创建普通单父提交，再于独立工作树执行一次 `--ff-only` 快进。Codex 分步核对暂存树、提交对象、引用和工作树。两次只读检查分别因状态变量被覆盖和父树常量抄短而报错，原会话未先停交便自行更正复查。实际父树未变，三项 Git 写入各一次，首败均保留。

推送另行授权。原会话先只读核对远端并停止。Codex 独立比对远端、完整提交和 1,237 个路径，读回 1,232 个不同 blob，核对 14,157 项 G4 证据的既有校验记录。原会话紧邻推送再核远端仍为 C，仅按完整提交号普通推送一次至 `refs/heads/dev`。Codex 独立回读 7 个分支和 44 个标签，仅 `dev` 改变。默认分支仍为 `main`，没有推送修复分支或文档。远端 dev、本地 dev、`origin/dev` 与修复分支一致，两个代码工作树均干净。本轮未重跑产品测试。

## 后续验收边界

没有重启 [WD1](../specs/desktop-webdav-wd1-runbook.md)。后续如获授权，先按实际整合树复核 G0、G1 和 [ADR 0009 提案](../adr/0009-webdav-snapshot-lineage-proposal.md)。未来首次生成真实新头时，同批逐源头复验 LC 和 UP，包括 O → V 特例、旧端独立恢复和提交两侧中断。现有通过结果不能外推至新头。旧点抢发仍留待 WD2、WD3 验证。

未验范围包括实际断电、真实满盘、另一普通账户登录、真实 WebDAV、真实 DPAPI 和 AI、物理双机、原生窗口及关闭握手、教师操作、Windows 10、WPS、干净机及安装发行。源码合成结果不构成跨设备无损承诺。

## 受限证据索引

下表只列仓库外的相对名和摘要。原包、合成库、会话、首败和复验记录分开保留。

| 记录 | SHA-256 |
| --- | --- |
| `up01/UP_G0_G1_review.md` | `94eb49cfa053452a66dc68b7aeffa673e044c1f04e603250849f87e77db3119c` |
| `up02/UP_G2_04_review.md` | `94e564f186b6086a60a009c687e8af10786cb5432f4ed609f34b4005a2a66104` |
| `up03/UP_G2_review.md` | `f6e7fa6539c8eda1603fc05cd3f6e09955c8aa49260806e44a5278623b57f0ef` |
| `g3/UP_G3_review.md` | `8c3affe20724e4987d86f668958d9290df38f19ffe858c89431265d9c6b4e6ba` |
| `g3/UP_G3_index.json` | `8390ad9881d9600107a1df1fc48325b5954050604ce854e14cd797fe4615297c` |
| `g4/UP_G4_review.md` | `93fb321e56c17d85e177fdec441026dfd2e117845cbdaf88a95fe846d3ec64d9` |
| `g4/UP_G4_matrix.json` | `88b299a5af0d49d53894857959514f6bfea57d12a76b26474d33326f996353eb` |
| `g4/UP_G4_index.json` | `062290bae1a81e88ca46dcd867d1f29556a8cddf96f49232159fac9d3b2aec2d` |
| `g4/m/1/work/freeze.json` | `c9be6a90a8e9b3f225c6e5fa983c871b6130e37e78003d3217075310ae87dc44` |
| `g4/m/1/work/blobs.json` | `f74849cba41d4e40fc6cb574528a697e11f2b38d9e2b85412c0788f48c5cb4a2` |
| `g4/m/2/work/rollback-final.md` | `e30dc4beaa3d4a62ee3d160fa685e69d91d702152b7bc3b8f7dbfd4f0b7542ae` |
| `g4/retention.md` | `a3aaa1fbcbfc3cfa6f2768858e3eb21a8d7781efa89af7252a16b7d70f9a57b4` |
| `g4/m/2/work/future-final.md` | `090c740f5662e23d166c38cddfeb3ca6794fd9360f4b8d22490d0d588aea6a28` |
| `upgit01/UP-local-integration.md` | `eb9ca1811ca7b764cdec2bee6b3d4bea6bdf47345b0f4e693213b31ee549580b` |
| `upgit01/4-handoff.json` | `9835b51e5835646729401c65f9c25775da3449d97195eab7c8ab7ff1f9a55e99` |
| `upgit02/push-verified.json` | `504987f96c900b7d2143d195645638e29eb3ba907b3b2a3d8bf8e2cbc12e2435` |
