# WD1 G4 审核与整合

2027-01-01 · [当前交接](../tasks/current.md#wd1-执行提示词) · [运行单](../specs/desktop-webdav-wd1-runbook.md) · [测试矩阵](../specs/desktop-webdav-wd1-test-matrix.md) · [G2 七批](desktop-webdav-wd1-g2-20270101.md) · [G3 正式合成验收](desktop-webdav-wd1-g3-20270101.md)

**WD1 的 1.1–1.6 在隔离合成范围通过。源码已快进并普通推送到 `dev`。** 备份面板能区分本机已保存的位置和有证据确认上传的位置。上传期间有新编辑时，旧包完成不能消除新编辑的未传提醒。普通 MOVE 只返回长度时仍待核。**启动时旧点仍可能抢先发布，跨机接续尚不能放行。** 本轮止于 WD1。

## 审核来源和推送

原 OpenCode Go 会话使用 `deepseek-v4.1-flash` 的 max 档位，复核 G3 的 461 份关联摘要及候选源码，提交六行判定表和 68 项提案。Codex 独立复算候选，在三个全新副本复跑，并逐步核对暂存、提交、快进和远端。所有 Git 写操作由原会话执行。

| 步骤 | 核准值与回读 |
| --- | --- |
| 先交付 G3、运行单及当前任务 | `docs` 由 `9b8b71449e682d3d94fa5d76b750d45e5cfe6a5c` 单父提交并普通推送到 `56abb57ee64c6837911574e1c51cbf3a0fabe4d3`，树 `d3c06525116c34be1cacd250f422f8062736fa88`。本轮提示词由该提交保留 |
| 源码基线 | `dev` 与 `fix/wd1-local-coverage` 同起于 `e6ccff94c1cbca2cd54134542d65b6c650117dae`，树 `945f41130b2d551bd691b7169419eb0fd57014b0` |
| 逐项暂存并单父提交 | 仅本地修复分支提交 `99baf5cdd48b118177ee74fbbca600d22d303b8c`。父为上列基线。审核、暂存、提交三者的树均为 `72530baefcd690f6fad3f08c0ee609f935557a07` |
| 整合与普通推送 | 干净的 `dev` 用 `--ff-only` 快进。紧邻推送远端仍为基线。仅向 `refs/heads/dev` 推送核准提交，回读 `99baf5cdd48b118177ee74fbbca600d22d303b8c`。本地两工作树均干净。未推送修复分支 |

两次推送各自对照远端 HEAD、7 条分支和 44 条标签引用，每次只有目标分支变化。默认分支为 `main`，它与 `nightly` 均在 `b512c48c29862e89d3bae6ebd0745323f153b0d4`。结项文档独立在上述 `docs` 提交之后交付，最终远端回读随本轮交接留存。

## 源码差集

父树 1,237 项，提交树 1,250 项。55 改、13 增、无删除，变更后模式均为 `100644`。逐路径、模式、前后 blob 见文末。9 项依赖输入不变。31 个迁移文件，唯一头 `20261231_0031_local_continuity`，接在 `20261201_0030_local_weekly_domain` 之后，只增本机状态表 `local_continuity_state`。历史迁移不变。

| 对象 | 基线 → 提交 | 重算依据 |
| --- | --- | --- |
| 本机 HTTP | 200 路径、226 个方法与路径组合，均不变 | GET 113、POST 95、PATCH 10、DELETE 4、PUT 4 |
| 桌面桥 | 48 → 50 | 仅增加 `get_backup_continuity_status`、`get_continuity_status` |
| 实表及列 | 73 / 719 → 74 / 725 | ORM 68 / 698 → 69 / 704，另 5 表 21 列不变。用新库逐表读列核对 |
| 资源 | 三类，涉及七张关联表 | 观察原图、观察衍生图、倾听原图。验证登记、字节及历史引用 |
| 写入候选 | 43 → 45 个文件，137 → 145 个作用域，132 → 135 个显式提交点 | 静态清单用于寻找入口，实际计数按事务与冷开核对 |

## 六项判定

E1 共用上列版本。Windows x64、CPython 3.14.10 标准 GIL，隔离合成档案、合成凭据、受控回环与网络守卫。X、Y、Z 指本机 `w1g2/g4x`、`w1g2/g4y`、`w1g2/g4z`。三份源码清单的 SHA-256 均为 `471dbfac7fd62814134f5ea5d86f707753ba716ba2e50716f609fcd4eeab3548`。下表短名如 Z/`k6` 对应 `g4z/runk6/`。另在 `w1g4/independent-a`、`-b`、`-c` 重跑专项探针。

以下 N 为本机已保存的变更序号，K 为当前范围内已核实的覆盖位置。N/K 只在相应档案 F、设备 D、恢复代 G、目标 T 和配置代 C 下判读。操作、前置值、预期、实际结果及 T01–07、K01–09、V01–04 的 20 个映射见本轮 `matrix.json`。

| 判定与样例 | E2 数据与冷开 | E3 请求与 E4 交互 |
| --- | --- | --- |
| 1.1 业务事务通过 · T01–03、T05 · Z/`chainfive`、`seriesnum`、`eqretry`，Y/`check` | 五模块同档从 1/1 起，分段证明前为 3/1、6/3、9/6、11/9、13/11，最终冷开 13/13。周稿从 7 保存到 8，重放、同值及 409 保持 8，确认到 9，另存冷开 10。另核连接复用、保存点、批量、回滚、原生 SQL | 六包各一次 PROPFIND、PUT、MOVE、HEAD。10 组服务探针逐步核对 105 个动作和冷开。有效外层事务只加一，查询及重放不增加 |
| 1.2 资源和配置通过 · T04–06、V02 · Z/`picround`、`todopull`，Y/`richb`、`readb` | 增删、旋转、排序和历史绑定后 N=12，完整包 10 件资源。恢复冷开原图摘要、两张历史图与两张批量图相符。14 张空表补样逐行核回，明文和加密样本各核 16 件资源 | 只重封凭据时不计数。待办初拉到 1，重复与同值不动，改名拉到 2，冷开仍为 2，反向 PUT 零。缺图、错引用或同长异内容不得显示已确认。班务尚未接入 |
| 1.3 只读与输入通过 · T01、T07、K03 · Z/`seriesnum`、`tickproof`、`typed2`、`panel-audit.json` | 重复预览、导出为 9，另存后导出及冷开为 10。多轮只读仍 13/13，检查更新失败后冷开仍 1/1 | 查询与更新检查不增加 WebDAV 请求。渲染 59 个组件场景，仅 8 个符合确认显示。单纯键入不入账，离开保存失败保留输入，卡住及重试另测。无独立打印入口 |
| 1.4 冻结与覆盖通过 · K01–05 · Z/`k6`、`book`、`local` | 手动、定时各先确认 6，冻结 7 并挂起 PUT，保存 8 后放行。8/6 → 8/7 仍未传，8/8 才清除，重启一致。迟到 7 不倒退，重复 8 不改确认时间 | 两根共六包，回环实物位置各为 6、7、8。完整内容回执由受控探针给出。普通 MOVE 仅长度时 7/6 待核。手动上传不改调度，359 分钟未发，360 分钟触发 |
| 1.5 中断与持久化通过 · T03–04、K05–06、V04 · Y/`fc*`，Z/`cutcold`、`recheck` | 冻结、未知、确认、刷新四对 SQL 提交前后分别中断，冷读的 N 分别为 0 与 1、1 与 2、1 与 2、2 与 3。另在冻结后、MOVE 后、记账前、记账后中断，冷开 K 分别为 6、6、6、7 | 四次重开无新增请求，依次显示未传、待核、待核、覆盖。两次显式 GET 对照原操作，首次从 8/6 到 8/7，重复不改时间。待核重启请求数 9 → 9，无盲重发 |
| 1.6 隔离与回退通过 · T06、K07–09、V01–04 · Z/`target`、`adoptk`、`other`、`rebuild` | 取消保留原档。可信旧点经确认成为 7/7，编辑后冷开 8/7。异档和同号分叉按所选实物确认，编辑后冷开 9/8。原档可独立冷开到 8 | 换目标、重存凭据、换档和重建分别核对。重建更换 F/G/C，D 保留，旧回调失效。新代独立确认后冷开 1/1，请求数 14 → 14。失证时不带入旧 K 和时间 |

### 事务观察与异常复核

Y/`grouped.json` 八组中 1,915 笔业务变动和 597 笔有效语义变动各加一，289 笔语义未变和 181 笔技术变动保持原值。对三笔写业务表后序号不动的事件逐笔追查。两笔同内容观察恢复只增回执，位置分别为 5 → 5 和 2 → 2。另一笔偏好缺行补默认值为 0 → 0。Z/`eqretry` 对照同值恢复 6/6、另存后恢复 8/6 及重复请求，冷开 8/6。偏好缺行、修改、重复、改回四步的位置依次为 1、2、2、3。

另列 1,084 次基线及 23 条未包裹记录，含测试直接准备、变造及中断导出清理。迁移或初始化时尚不可读的版本表、提示和设置采集事件分别为 17,289、1,722 和 574 条。以上均未计入有效业务变动。

### 跨版及旧点抢发

- [LC](desktop-legacy-incremental-restore-review.md) 旧完整包及多层链两入口共 28 组，376 次业务读回、56 次安装到合成档案根、113 个独立初始谱系、4 次中断恢复。旧链回环只有 PROPFIND 83 次、GET 81 次。四点分别核回 12、14、15、14 件资源，再备份 14 件。四个坏引用或方向样本均拒绝。见 X/`lca/receipt.json`、`lctarget`、`cleanup2`。
- [UP](desktop-pre-upgrade-protection-review.md) 分别从 0029 的 `e4e3cda98b0d69048f89131956403251a1499143` 和 0030 的 `e6ccff94` 升到 0031。每代 80 次进程，71 次正常退出、9 次预期硬中断。另有 28 次宿主补测。旧端拒绝新头和新包，旧端可在空根恢复匹配的升级前完整点。见 X/`o29`、`s30`、`xa` 及 `joined-cross.json`。
- [WD0](desktop-webdav-wd0-review.md) 六组 delay、early、due、catch、skew、fork 共 55 次业务读取、12 次恢复读回、105 次请求。PROPFIND 36、GET 18、PUT、MOVE、HEAD 各 17。提前启动组在该周一未发包，其他五组各有一次 MOVE。原 P1 包含新周稿 W1，后发 P2 仍为旧稿 W0。另在选中后插入第三点，第三点保留，原选 B 可采用。10 次读取、7 次请求，确认新增请求零。见 X/`startup.json`。

## 复验、首败与证据

- 99 份运行目录含 87 次正常退出和 12 次预期硬退出。22 组 pytest 累计 1,403 项通过，另有 288 个子测试通过、204 条警告，无跳过。独立专项另有 20 项通过、26 条警告、35 项未选中。不同套件有重叠，不合计为独立用例。跨版进程和前端单列。
- Z/`safestatus.json` 22 组宿主核对共 PROPFIND 52、PUT 40、MOVE 40、HEAD 36、GET 15。前端核 34 个 D1 入口、错误渲染、类型检查及守卫共 37 项。组件使用隔离的 Vue 渲染和替身桥，宿主请求另验。
- **G4-Q1**　Z/`typed` 的探针相对导入少了 `src/d1/`，报 `ERR_MODULE_NOT_FOUND`。保留首败，只修探针路径，在 Z/`typed2` 重跑四组通过。两份脚本逐字比较，仅导入路径变化。
- **G4-Q2**　暂存前第二遍复核时，源码中三处资源表名为元组，JSON 回读为列表，核查脚本直接比较失败。保留 `source.py`、`q2.json`，用 `verify.py` 先锁原始摘要、逐字比较序列化内容，再仅将三处元组转成列表复核。原始清单未变，此后每道源码门禁均通过。
- G3 的首败按原报告保留。本轮未发现需要退回修改 WD1 源码的阻断项，未更换候选。以下为本轮本机证据的 SHA-256。合成档案、故障现场与请求日志留在隔离根。

| 记录 | SHA-256 |
| --- | --- |
| `w1oc/g4/g4.json` 原会话判定 | `607d27950a2e179971d230122c4cd66aad64f725190b19956fad5b65faa47192` |
| `w1oc/g4/proposed.json` 精确清单 | `d87b12d3d855b8b3f0e360ae2a94e7670a004b887ddc3e3e84f23df376176319` |
| `w1g4/identity.json` 来源 | `b80995edd41c47dc3dbdce794d346b9b1d63a8f43b67ca891b6029ac996ca7c9` |
| `w1g4/matrix.json` 六行、20 个映射 | `4b0bfe0a16777c20fddc013f62a1d53c77173b74356a9026f6daa34e891a4d7d` |
| `w1g4/index.json` 99 份运行、463 份关联摘要 | `1682a704a1f6dac20045c5b0c21aa15bb5aace72a9c1e19d782ca9c968424c09` |
| `w1g4/supplement.json` 专项及前端复验 | `30f3ac39dc3c457db496f97269a3f4fb482a9277b1ce028a6fa95f6c45b09bfc` |
| `w1g4/dev.refs` 源码推送后回读 | `81132b7a306bbc616ca589b8bd226b32a9a14790345746ed9587a776ea388522` |

## 剩余风险及交接

1. 下一步建议单独授权 [WD2](../specs/desktop-webdav-wd2-wd3-runbook.md)。先重放旧点抢发。升级或换档未决先完成本机复核。已配置 WebDAV 时，启动、换档、换目标或重连先建立待检查状态，允许编辑和只读核对。检查完成之前自动发布写请求必须为零。核对列表完整性、第 201 项、401/404、断网、迟答和停计划。档案、目标、配置、宿主或计划修订变化时废弃旧结果。来源未明继续待核，本地计划独立运行。
2. WD3 仍需在当前作用域内把远端实物与冻结包、原操作及可信来源关系对应起来，验证并发和分歧。名称、长度、一次 MOVE 或列表顺序均不足以确认。压力样本保留 136 条未决操作，获完整证明后剩 128 条终态。长期只有长度回执会累积，账本达 2 MiB 边界会拒写，未做多年运行实测。
3. [升级与回退](../specs/desktop-pre-upgrade-protection.md#两台电脑的升级和回退)须保留两端原档、升级前完整点、恢复前保护点和升级后独有编辑。混用版本时暂停向同一目录发布。旧端只能在独立副本恢复对应完整点，不直接打开 0031 活动库。预览版直升仍需 [WD8 的真实制品验证](../tasks/current.md#正式使用前的范围与预览版升级)。
4. 未验证真实 WebDAV、真实凭据、真 AI、物理双机、原生 EXE 或 WebView2、Win10、干净机、Word 排版、WPS、实际打印和教师操作。未进入 WD2 或班务，未安装应用、构建、部署、签名或发行。

<details>
<summary>68 项变更清单，含完整 Git 对象号</summary>

以下为 `git diff --raw --no-abbrev` 在上列父提交和源码提交之间的输出。每行依次列出原模式、新模式、原 blob、新 blob、状态和路径。新增项原模式和原对象为零。

```text
:100644 100644 ad00a189b06ec440d98ec67f9f25a1b4bc72a40b 1f5c220239e606830537b26fd386f0d9d22a5a74 M	backend/app/local/backup_incremental.py
:100644 100644 c24c1c1162f88427ac82fed7653156de1c648664 e2bc4cc5f370b626f0a9d5745f9a511f455a098c M	backend/app/local/backup_snapshot.py
:100644 100644 c20bcb76958f7ded8518e30fe531b5b93c1bbb21 c44a55519e1ca2cb4888409009f8cebc78e598bb M	backend/app/local/backup_validate.py
:000000 100644 0000000000000000000000000000000000000000 8a56ac90dd10382ed9cc0c48311a293eca7e2674 A	backend/app/local/business_continuity.py
:100644 100644 036b7f0ca0715b7adf4ca5fdaa886c6da606524d 00733b1f1e4080996a4d82060ca330a660344d52 M	backend/app/local/collaboration_hint.py
:000000 100644 0000000000000000000000000000000000000000 9924760615f7e17425d4614187d154bc9a9862ae A	backend/app/local/continuity.py
:100644 100644 0b880b6c0f32b1991b2092db2216c8bdbcb6d3fc b5a6c6c587398d145b8fbfbdee9a74c041e211bc M	backend/app/local/feedback.py
:100644 100644 967135531a3770b7ca22fe9f697fa20cf7b5b72a e057c62780b5becf7c563d3eac27e9b22b180fc9 M	backend/app/local/feedback_history.py
:100644 100644 587ec8581e1afcd8314b45d0a90ef266b30f48bd c19078aa583aba699a91f86d53d26b4c1eb86c01 M	backend/app/local/models.py
:100644 100644 4c627e75ddd6c711c3f81e376f1b3046406028b8 6b936d5e40e2a350175b462d445d42528e95854c M	backend/app/local/profile_service.py
:100644 100644 7d698e087b76ccb389f95f18d73158122f6e6e5d b7cc6df208b676ddfb797477537dd10bc320734a M	backend/app/local/prompt_bundles.py
:100644 100644 b58ab3cbe1cca661151954f9955f7204408dc49b 37d199c29f588c7babf65d28f254100b801a4f38 M	backend/app/local/reset_service.py
:100644 100644 c4c93f9a2f9e91a7d12f9a5d2ee0fc6fe9d19881 90ce31ada42734e022ce8640ed1a4275616eee24 M	backend/app/local/restore_service.py
:100644 100644 186e4636d82b068719e8e9e091fb17523cc59acc b9f8f99f73506f3e7df286126185f16ffd50f10d M	backend/app/local/runtime.py
:100644 100644 ed7a4b93fab7de14f4053f066cb522f9f37e4411 898dcc3b1d410a504a75fbe91c0364a6138e323f M	backend/app/local/sqlite.py
:100644 100644 b012586b59fc8d0103b5c6123a43b93bfd71e04e 67d96963628d0612d7a43629b2a6ec5f8a6fa8f8 M	backend/app/local/tx.py
:000000 100644 0000000000000000000000000000000000000000 7667b5590958b35655b9cc89a9b7fb0494d28baf A	backend/migrations_local/versions/20261231_0031_local_continuity.py
:100644 100644 56f539e28f453139cd4e5b008214741cb5eaf355 a16e098acb7e09b40e5fbc1fd8979dd7bc247ca8 M	backend/tests/local/backup_fixture_support.py
:100644 100644 3da68d3dde71562057c06d9b264a1599f05f3c4b 59789c8697cec4c0fa3c0a169c64a509e06d4376 M	backend/tests/local/test_backup_cross_revision.py
:100644 100644 e9a3c19754a0d4f2849872341914e3c9a1f688d5 efb73f55d64beb6788f28dba9eae52b3d8be29d7 M	backend/tests/local/test_backup_incremental.py
:100644 100644 c6bbbc1578bd095368ac10405df6dadb1f9f52b1 2d146b6502cdeb0aa08fcc9ff2f576ad4b4d8e47 M	backend/tests/local/test_backup_snapshot.py
:100644 100644 03477e8101bcc1bfe01049a91e15596883a49ecc e587090575040978550da47dbbf442303b3c6ae8 M	backend/tests/local/test_curriculum_deliberation.py
:100644 100644 dd527cabe7373079b364c25f1a267f30d1203b4f 220d6673f0de891b1d603411c88f149632ffef2f M	backend/tests/local/test_d2_w2_prompts.py
:100644 100644 557358813e42399876a241636fe3436fd663c2bb 02793d21d6aa0d81ac2c1a099f3951de20df24d4 M	backend/tests/local/test_d2_w3_tasks.py
:100644 100644 6c4c5a135831bec684f86df835272c8351ca6dde 6d7906a7c26366c614d8442fe63864e4180ccbbf M	backend/tests/local/test_d2_w4_candidates.py
:100644 100644 60b25b9b989b7d5f980799e8487da4438cb72141 0eb934effca38af6845d066c7c48a2aa9ee015fa M	backend/tests/local/test_daily_dec09_split_adapt.py
:100644 100644 4d99077d7d367f5e5c024c490c2f9de6d488056b 78e9e0d02e2f895b80daf2c8de04f153b8a771f2 M	backend/tests/local/test_feedback.py
:100644 100644 ddfa98abb940e221562f9dd60fd423da26bd17e9 aa01ef0f608fcda9987f97d6de9bbb3916dfa956 M	backend/tests/local/test_listening_history.py
:100644 100644 b320325276c46d946339d54e2df00a94254dea82 a4addd9164c5dea5e1844625b6ac705699f5d324 M	backend/tests/local/test_observation_ai.py
:100644 100644 5430d33272a90a25c42bbc95db1a463739e789bd a5637d991229453145b23c9141fe150b30e87df3 M	backend/tests/local/test_observation_api.py
:100644 100644 c9c324c730e52cb965de6512ada55d2d12017208 2db8e9b7fbb70336388c599f33ea9a68cf0617c9 M	backend/tests/local/test_observation_assets.py
:100644 100644 d47bead35c9b5600889e3091f9da9e37f5f417ad a430dfa44fac88eda91b927fb115fd3ca1b96643 M	backend/tests/local/test_observation_history.py
:100644 100644 bd6f4fc46aef882201a90bf0eaa217894d25ea15 17e8f57ea9040976584315c8e210df047793d0c4 M	backend/tests/local/test_observation_models.py
:100644 100644 dc81f4a2cc10257e833544d5c5dc05c741adbb56 1e966c902d7a30fcc7d10828f3f93cdd2c62809e M	backend/tests/local/test_observation_terms.py
:100644 100644 1180d35f67372bb06f1453b09aea9892ebc69354 ac8594b5c9053ce95c0430315bdb3d6ca07002d4 M	backend/tests/local/test_upgrade_protection.py
:000000 100644 0000000000000000000000000000000000000000 c5c2a20ff35e3c053c2b56d4b78dcb371736681f A	backend/tests/local/test_wd1_baseline.py
:000000 100644 0000000000000000000000000000000000000000 6b79817975228a531e55b828acb8ac044e1e3edf A	backend/tests/local/test_wd1_business.py
:000000 100644 0000000000000000000000000000000000000000 4754ac174e9c316f53a00de91669f30197625408 A	backend/tests/local/test_wd1_continuity.py
:000000 100644 0000000000000000000000000000000000000000 c76cdb7eb63fef07803a9b224e49657b01719a65 A	backend/tests/local/test_wd1_feedback.py
:000000 100644 0000000000000000000000000000000000000000 588a917d146da2d500a87054f13ca3dc37f99027 A	backend/tests/local/test_wd1_snapshot.py
:100644 100644 4efba57fb91253adde2430014bd80b0701a13ac1 f5dfd2f0d5f3c8b3724ca1af7165c56bc7fd1181 M	backend/tests/local/test_weekly_ai_adoption.py
:100644 100644 de1530eae88300543e2dcb379500681a44554a80 3ad3676d02e2ca3f7cb07de530ccb24c291f7d5b M	backend/tests/local/test_weekly_ai_api.py
:100644 100644 ca760bd361a71b906175e8bac2117eabdd33b222 421e4a8079064665f6181f04fc19004e8271a929 M	backend/tests/local/test_weekly_ai_backup.py
:100644 100644 169ba1001bb74d8bdc9dbf21a323ce40394417ac 88581c368a293ae6045d970e6ae64d45cfe92934 M	backend/tests/local/test_weekly_ai_service.py
:100644 100644 b4b7f6f510fc62fddf7240710a36c3c4a64dbbdf d295e696bcdd62a3a013b8abd38192df010f7aaf M	backend/tests/local/test_weekly_input_history.py
:100644 100644 bc1268ca48c2c5ac8b7226c2287d9a34a5773e2b 90c1e7045916d96811539792073d56a5492a196d M	backend/tests/local/test_weekly_plan_backup.py
:100644 100644 f227a06150256cb8128a32c655013e5c326be0d4 16cde04ae91986d2f78ab9879163ef70bd8e0af4 M	backend/tests/local/test_weekly_plan_export.py
:100644 100644 cd2d4968d30c5fe66280ae8c7598b4392b267da8 a43a0ce300a6c101c3d1e4404685645b656f1ba7 M	backend/tests/local/test_weekly_plan_integrity.py
:100644 100644 98d79dac65fc79748d6028d35638daccf6d33b28 bc40042d0978621ae55041e1c2c55d4a0598f607 M	backend/tests/local/test_weekly_plan_service.py
:100644 100644 ebee34d99fb6450327d632641b27b7827a399690 32a8fa56355d511867ed247503a0d4cbffb103ca M	backend/tests/local/test_weekly_saved_backup.py
:000000 100644 0000000000000000000000000000000000000000 c214476fc32632bd239e393fae742f37088a7d98 A	backend/tests/local/wd1_fixtures.py
:100644 100644 74c9432045d1077809943251ef563645fe817b4b 7aad2178c712c28d19392e6753a2bd6121bd731c M	desktop/backup_schedule_secret.py
:000000 100644 0000000000000000000000000000000000000000 71494467b9045bb2d4093f382c0773d15ae6d143 A	desktop/continuity_store.py
:100644 100644 6ce92a3fca74328db5bde4b6f3d5718ed7400cf8 ffe681f95cc35bf50690dc2a3594194f64f3b967 M	desktop/d1_host_api.py
:100644 100644 9ea03b10f6e157f1d94adebec677d22eb42f6468 c4e1d220c2760a361436d0218a847c0099b5ac89 M	desktop/d1_main.py
:100644 100644 4be582804ab1d17b5c5f304cbb9e69e6bb05f0df 56a83fb08e8e7862cb24a3b51d0763360373d1a2 M	desktop/maintenance_host.py
:000000 100644 0000000000000000000000000000000000000000 adf619daee780f00a753835f663a23bf77a5f51b A	desktop/tests/test_wd1_baseline.py
:000000 100644 0000000000000000000000000000000000000000 aabff60fd802ddd3aece319c25031c0ad83e741a A	desktop/tests/test_wd1_host_ledger.py
:100644 100644 3729cc310872b87172a8bd032ca09378c8355946 104ac7297cd5d42a5591db5169038ee0e7540b1c M	desktop/tests/test_webdav_legacy_restore.py
:000000 100644 0000000000000000000000000000000000000000 a22c9cfd121bd0f7cddb4b07549662bd908eaf72 A	desktop/tests/wd1_fixtures.py
:100644 100644 55c67e574e045e1bb93bce4afb96bfcf067451ba 68daf2df2624cf064bafbf3c5ed40e6d73887c72 M	desktop/webdav_backup.py
:100644 100644 3db276ed3d9ab369682456a20c64c1d311411634 ce87e140e577af04470355c77743174d4773a7e0 M	desktop/webdav_credentials.py
:100644 100644 69c34ccf1469216926bdf22c72613ca8123fac20 fba0f9f36c2d86994041126843518a6cefa2b774 M	frontend/src/d1/backupMaintenance.ts
:100644 100644 83c0dbffc70e5ab403b6d779f77485e4b5c70389 7e881a922f823367a7e24c19b6c0906eee85d084 M	frontend/src/d1/bridge.ts
:100644 100644 0b3d84901219036175efa009762e256177fac02e 28395c7f3396439076cc7137c1b4e7bb8a8d20b0 M	frontend/src/d1/d1.backup-error-render.test.mjs
:100644 100644 af7aaff7c058fb78b00a630d6e554ebb586c4a6c 0abefe0ceb45bd009c0a0839f57932d2327d0e78 M	frontend/src/d1/d1.backup-integration.test.mjs
:100644 100644 91edfd6f8fa178d0c40250fb9b3f69e5d4edbf3a b6c2359327de86f2fc78bf1029e7efc33aa718f2 M	frontend/src/d1/d1.backup-ui.test.mjs
:100644 100644 6b67a6b6434fe791e053cfde8bd22ef55886110f c7e69723a4a4be62c89ff644f121cfd5f11e9595 M	frontend/src/d1/views/BackupRestorePanel.vue
```

</details>
