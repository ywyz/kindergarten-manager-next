# WD0 跨电脑接续复现与兼容性核查

2026-12-27 · [实施方案](../specs/desktop-webdav-continuity.md) · [验收标准 WD0-01](../specs/desktop-webdav-continuity-acceptance.md) · [业务写入清单](desktop-webdav-wd0-write-inventory.md) · [WD1 运行单](../specs/desktop-webdav-wd1-runbook.md)

**本机合成复现成立。** 办公室 A 保留周稿 v2，家中 B 已发布周稿 v3。周一 A 的首次计划检查可以把 v2 再发成一个新完整包，排在 v3 前面。即使主动查询列表且请求已经发出，补跑仍能先完成。六组均未覆盖或删除原包。旧界面列出文件，打开列表时清空选择，仍须教师选定。风险在于旧内容排到首位、两边修改无提示。没有观察到自动恢复首项，也无法据此认定某台教师电脑的现场原因。

## E1 范围与隔离

- 规则来源为 `docs@07eb7e6d1337565257b5e7971ddb6baedb8133d5`。六组均用 `dev@706dd3a572d4b1acd4b60b6b9ed560d63d225af6`，树 `f73259729d8494e2cec4bac48ec824cffe62b676`。`main` 与 `nightly` 核查时为 `b512c48c29862e89d3bae6ebd0745323f153b0d4`，另取 main 源码作旧读端。没有使用归档源码或 docs 工作树的业务实现。
- Windows 11 x64，构建 26300，标准 GIL CPython 3.14.10，pytest 9.2.0。`desktop/requirements-d1.lock.txt` 的 48 项发行包版本逐一匹配，锁 SHA-256 为 `60b49440ef8cbfcf552c1a30f66113108d4f077638d9c2811147c671e9f73e78`。同一库头 `20261201_0030_local_weekly_domain` 下可有任意多业务版本。没有构建或安装。
- 本机新证据根 `%USERPROFILE%\wd0a`。从提交导出 ZIP 到 S、M，先检查绝对路径和越界。S 的 1,233 文件清单 SHA-256 为 `5ce953b17e680ddebd1fedc2b6f49d6a59a985569866a123459dde0132ba54c3`，结束后复算一致，M 也逐文件对照原 ZIP。所有执行驱动均在源码树外。`-I -B -X utf8`，最小环境，独立用户、数据、凭据、临时、工作和导出目录，`APP_DISABLE_DOTENV=1`。审计钩子拒绝外联、子进程和越界写，禁用业务 DPAPI 路径。只用回环服务、自签测试证书和合成账号。主用例明文包显式选择，无 AI 配置。
- 单机每组独立 A、B，设备别名与随机号由夹具记录。程序没有接续设备 ID、档案谱系、恢复代、未传位置和发布父点。设备凭据由合成存储提供，两端共享目标，各有独立计划目录。无法验证尚不存在的设备继承与回调隔离。`source_identity` 为测试构建来源，P0 → P1 由实际复制、采用顺序和内容历史证明。
- 只替换进程内 `backup_snapshot` 和 `backup_chain` 的时间来源，时区 UTC+8。业务测试日期在合成学期内，SQL 记录、TLS 和系统时钟保持真实时间。WebDAV 服务的修改时间固定。前后顺序用单调时钟与操作号，不能拿文件修改时间推断。合成维护钩子模拟宿主空闲和停止传输。E4 未运行 WebView2、安装版、双物理机、真实供应商和教师体验。

## WD0-01 重放方法与 E2 结果

采用 `desktop/tests/test_weekly_backup_roundtrip.py` 的宿主构造、等待与合成凭据，`test_webdav_backup.py` 的 HTTPS 服务和客户端。取 `backend/tests/local/test_weekly_free_choice_backup_regression.py` 的建档日周计划流程，跳过 AI 配置，用 `backup_fixture_support` 创建观察并导入 320×240 JPEG。使用真实 LocalRuntime、保存服务、ScheduleStore、MaintenanceHost、SnapshotService 和 RestoreCore。客户端走回环 TLS，记录请求序号、方法、Depth、对象、应答码及应答时刻，主场景不记录认证头。每次重放须换全新根，不能复用原脚本的固定目录。

| 步骤 | 实际操作 | 观察与判定 |
| --- | --- | --- |
| 1 | 周五 12 月 25 日 16:00，A 建日 v1、周 v1 后保存主题 W0 为周 v2，关联照片。冷开，计划修订 1，首次触发 `first` | 完整包 P0，读回日 v1、周 v1–2、照片。A 计划成功 16:00。日 v1 的原教案为空，用 D0 标识，正文含合成晨谈与游戏 |
| 2 | B 从版本列表下载 P0、校验预览、确认、重开并冷读。22:00 改主题 W1，手动发布 P1 | 日 v1、周 v1–3，前两版内容哈希不变。B 的计划成功仍为空。主组列表 P1、P0 |
| 3 | 周一 12 月 28 日 08:00，A 冷开。调用真实 `start_schedule_worker`，观察首轮决定，终态后停线程。延迟组另在首轮前发起列表，服务端构造含 P1 的响应后暂扣 | 补跑把 A 周 v2 发为 P2，计划成功变为周一 08:00。迟到列表仍为 P1、P0，再查为 P2、P1、P0。再次检查无第二次补跑。原版没有自动前置列表，延迟请求是夹具主动发起 |
| 4 | 指定 P1，下载、预览、取消，再次下载和预览后确认 | 六组取消均保留 A 原值。确认后均生成 `pre-restore.kgmbackup`，逐包验证原值与照片。A 两次销毁运行时再冷开，B 冷开，均为日 v1、周 v1–3，W1 与图片一致 |
| 5 | 新根中周六 22:00，A 无网络操作，另存原教案 D-A-offline 为日 v2 | A 补发日 v2、周 v2。B 保留日 v1、周 v3。两边均有独有内容，原版照常上传。采用 P1 后 A 活动档变日 v1、周 v3，日 v2 仍在保护包和 P2 |
| 6 | 从分歧组复制包。分别把保护包和 P1 恢复到独立根，冷开核对。另从 P2 继续，预览 P1 后让 C 从 P1 保存周 v4 并发布 P3，再确认之前的预览 | 两份可分别打开。确认时新增远端请求 0 次，A 按选中的 P1 落到周 v3，P3 仍在。旧版无“保留两份、继续 A、采用 B”分歧向导，以上为等价手工副本和旧恢复路径。重启提醒、第三点重判、自动保护策略均待后续验收 |

六组照片原件 SHA-256 均为 `fbe3b7424d7990b93698740f906144739abcf7a866f540ca5305c5bb9cb179f8`。核对日版本及原教案、周历史内容哈希、当前照片关联、资源文件和完整包校验。没有逐字段比对全库。冷开指重新构造 LocalRuntime 并 prepare，未重启 Windows。

## E3 请求次序与对照

所有时间均为合成当地时间。每行从空目录开始，间隔为整天时固定 16:00。每次用新的调度宿主，轮询等待设为 90 秒，采首轮决定。短标识为各自 snapshot_id 前八位，完整值、操作号和包摘要在原记录。

| 组 | 间隔与下一到期 | 周一首轮 | 列表从上到下 | P0 / P1 / P2 | 全程请求 |
| --- | --- | --- | --- | --- | ---: |
| delay | 6 h，周五 22:00，延迟列表 | catch_up 一次 | P2、P1、P0 | a0c61606 / d447994a / 94e36d7a | 19 |
| early | 96 h，周二 16:00 | 未到期，0 请求 | P1、P0 | aeef7aa6 / 328c62e6 / 无 | 14 |
| due | 48 h，周日 16:00 | due 一次 | P2、P1、P0 | a40ae1b9 / a1f61d66 / 65b966f0 | 18 |
| catch | 6 h，周五 22:00，无并行查询 | catch_up 一次 | P2、P1、P0 | 8767cfd4 / 82b7fba7 / f42e0a74 | 18 |
| skew | 6 h，B 写包时钟调到周五 14:00 | catch_up 一次 | P2、P0、P1 | 4b3a1be9 / 1b7dc904 / ca48a992 | 18 |
| fork | 6 h，A 另改日稿 | catch_up 一次 | P2、P1、P0 | e4cbd612 / 3ebc8aba / 2501c1d5 | 18 |

delay 的首个计划操作 `9e931a60`，B 手动 `a5e2442d`，A 补跑 `fec81fdb`。请求 1–4 发布 P0，5–6 列表与下载，7–10 发布 P1，11 在 B 核列表。下表为同一服务启动后相对秒数，应答为服务端开始发送状态码。17 再列，18、19 各为一次主动下载 P1。

| 序号 | 请求 | 进入 → 应答 | 结果 |
| --- | --- | --- | --- |
| 12 | PROPFIND Depth 1 | 9.1094 → 10.2799 | 207，列表已含 P1，最后放行 |
| 13 | PROPFIND Depth 0 | 10.1886 → 10.1889 | 207，只探测目录 |
| 14 | PUT 临时文件 | 10.1965 → 10.2244 | 201 |
| 15 | MOVE 到 P2 | 10.2379 → 10.2394 | 201 |
| 16 | HEAD P2 | 10.2443 → 10.2445 | 200，长度确认 |

六组共 105 次请求，PROPFIND 36、GET 18、PUT / MOVE / HEAD 各 17、DELETE 0。已有 P0、P1 字节摘要均未变化。小目录逐项对照完整，未模拟分页截断。P2 可由文件校验读出旧内容。仅凭 HEAD 成功不能推断业务先后。时钟倒置组在 A 补跑前已有 P0 排到 P1 前的现象。

## 因果核查与边界

1. `desktop/d1_main.py` 建立维护宿主时启动调度。`maintenance_host.py:1074–1259` 首轮即读计划，活动备份或恢复可推迟，远端版本查询没有构成前置门槛。`backup_chain.py:581–660` 按上次计划成功与间隔判定 first、due 或 catch_up。
2. `maintenance_host.py:2963` 起生成完整包并传入清单时间。`webdav_backup.py:116,213,463,628` 用时间与快照号命名，版本列表按名倒序，最多 200 项，响应上限 2 MiB。`BackupRestorePanel.vue:666–706` 展示返回顺序，初始未选。依靠顺序或最近一次计划成功，均无从区分 v2、v3。
3. `maintenance_host.py:2074,2092,3059` 核实上传后记系列，计划成功另记。`BackupRestorePanel.vue:1849` 显示计划成功。手工发布没有更新该字段。WD1 须先区分内容冻结位置、实际覆盖与调度，WD2 再拦截旧点发布，WD3–WD5 再处理分支与交互。此处没有修复。

## 旧读端和独立功能

`runcompat2` 用 dev，`runmain2` 用 main，均在独立进程和空根读取 delay 的副本。保持原包不变。对照重封装清单、数据库、资源及包头，改库头时同步修正清单版本、长度、摘要。下列结果在两份源码相同。

| 输入 | 实得 | 对 WD1 的约束 |
| --- | --- | --- |
| 3 个完整包，各加同名附加 `.json` 文件 | Depth 1 仍只列原 3 包。原 P0、P1 及等价重封的 P1 校验通过，确认恢复 P1 成功 | 只证明小列表忽略陌生文件，未证明新协议或大目录兼容 |
| 仅增加根字段 `continuity_probe` | `BACKUP_MANIFEST_INVALID` | 不得在既有清单直接加字段 |
| 合成未知库头 `wd0_future` | `BACKUP_DB_REVISION_UNSUPPORTED` | 新库头可能让旧客户端无法接续。不能把旧包可读反推成新包可回退 |
| 用现有增量模块从 P0、P1 制作测试差异包，按 P0 重建并校验 | 重建点为日 v1、周 v1–3，与 P1 证据相同 | 仅用于旧链兼容。未取教师旧包，也未恢复生产增量发布 |
| 切换到另一回环端口与账号，带入旧列表目标指纹 | 新目录为空，`WEBDAV_ENDPOINT_CHANGED`，没有 GET | 同目标重存凭据、在途回调仍待测 |
| 单独本地文件夹计划 | first 生成完整包且通过校验，WebDAV 请求增量 0 | 本地成功只能记本地 |

## 回归、首败与可追溯证据

- `runreg2` 执行 desktop/tests 下 test_webdav_backup、test_backup_chain、test_backup_schedule_hours、test_backup_schedule_policy 四组，113 过，2 项尝试 DPAPI 被守卫阻断。`runreg3` 单独用内存令牌替身重跑 `scheduled_webdav_opt_in` 和 `absent_optional_nextcloud_schedule`，2 过。`runtodo` 用同种替身与 FakeNextcloud，双向修改完成、两边冲突、远端删除保留本地 3 过。没有验证系统密钥服务或真实 Nextcloud。
- 首次环境探测 `runinventory` 发现 3.14.11 和依赖不符，正式盘点改用 `runmap`、`runbase`。`runreg` 的 Windows 空设备、`runpilot` 的扩展路径被驱动误拒，修正路径归一化后仍限制在新根。`runp2` 用错版本表名，`runp3` 改读 LOCAL_VERSION_TABLE 后成功。`runcompat` 与 `runmain1` 首次构造差异包未传取消事件，verify 访问空值失败，复测显式给事件。各次目录及错误均保留，未更改产品代码。
- 本机根下 `series.py`、`branches.py`、`compat2.py`、`main2.py`、`scan.py` 与 `verify.py` 为外部核查驱动。每轮 `out.log`、`exit` 和 `events.jsonl` 分开留存。`checks.sha256` 覆盖 76 个驱动、来源及结果文件，摘要 `f5fdb3f00fb95dd3ec1e8560b32aec06e79d14367c583db9a8713ad459275968`。原始包、密钥、数据库和脚本均不入公开库。
- `runseries/events.jsonl` SHA-256 为 `e185c8a0bd2ff6bc77ef1748681023a1196d7973331d547d562d2ac13b340312`。`runbranches/events.jsonl` 为 `785fa519bc2ba9eab784ac8965245eafc6892bf90c2885ced85f69b6d6484735`。`runcompat2/events.jsonl` 为 `77165557397b14181256806d5ec454053c39628e3299bb11280b3a8ca0848bea`。`runmain2/events.jsonl` 为 `2ae31fd9dddd7f7115a0877f117a2f7a3dcb4f3b011904b697682864552331ea`。

WD0 交付为现象与范围核查。WD1–WD8 仍按各自标准验证。实际双机、受阻环境、安装更新、加密口令链、故障注入矩阵、未传提醒和教师确认均不能从本次结果继承通过。
