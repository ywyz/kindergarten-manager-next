# WD1 G1 兼容验证记录

[主报告](desktop-webdav-wd1-g0-g1-review.md) · [基线代号](desktop-webdav-wd1-g0-baseline.md) · [字段全集](desktop-webdav-wd1-g1-fields.md)

## 方法和证据边界

2026-12-27，单台 Windows，独立新根和隔离进程。O 为真实 0029 源码，V 为 v1.0.2 标签，M 为 main，S 为 dev，后三者均为 0030。开发版还没有 WD1 迁移。合成未知头仅用于拒绝边界，未实现或演练未来迁移脚本。

在各自源码中调用 LocalRuntime、SnapshotService、RestoreCore 和既有数据夹具。默认按独立目录预览、准备、安装、重新打开，再销毁运行时并重建。对比 SQLite integrity_check、foreign_key_check、单头、各表行数及排序后行摘要、全部登记文件的用途与内容哈希。回环服务为 test_webdav_backup 的 TLS 夹具。宿主空闲和停止回调用合成钩子。密钥封装用内存替身，未触及真实 DPAPI。旧档均由合成样例生成，未读教师数据。

## 恢复和故障矩阵

| ID | 来源和动作 | 实得 | 判定和证据目录 |
| --- | --- | --- | --- |
| C01 | O 创建普通和加密可携带配置完整包，S 分别恢复 | 库头升到 0030，12 份资源相同，原任务状态保留。普通包提示凭据不可用，加密包在目标端可重新生成可携带配置 | 样例通过。runo1、runold |
| C02 | V → M、V → S，M 补一条待办再发包 → S | V 升入当前运行时会补种提示。M 写出的样例在 S 恢复 73 表与 12 个文件一致 | 样例通过。runv1、runmm、runmix |
| C03 | S 新档含日、周、观察、倾听、审议、待办、反馈及可选配置，分别发普通与口令加密包，M、V、S 各恢复两种 | 三个读端冷读均保留 16 个文件。普通包与源档整表差异只涉及待办设置和链接。加密包另有 AI 凭据重封。下节逐项列出 | 样例通过。runrich、runreadM、runreadV、runreadS |
| C04 | S 中先恢复 M 包，再采用 S 包，再恢复自动生成的 pre-restore.kgmbackup | 从 12 个资源到 16 个，再回到 12 个，末次 73 表和图片摘要与第一次一致 | 通过。runmix |
| C05 | O 读 S 的已升级活动库副本及 2 份 S 新完整包 | 活动库拒绝 LOCAL_DB_VERSION_UNSUPPORTED，原库内容摘要不变。两个包的 RestoreCore.preview 均拒绝 RESTORE_PACKAGE_INVALID，O 原档仍可读 | 符合旧端拒绝预期，不支持逆向读取。runback2 |
| C06 | M、S 对相同测试包只改变一个结构因素 | 见下方严格校验。重封对照通过，其余均拒绝 | 负对照成立。runnegM、runnegS |
| M01 | O 数据根复制到新目录，以 S 启动 | 自动生成 pre-D2 SQLite 与 JSON。72 表、12 个原资源与旧档相符。迁移后新增活动领域表，初次启动有提示补种，再冷读稳定 | 通过。runup |
| M02 | 分别在备份入口、迁移末尾提交前、提交后复核入口注入异常 | 前两者均保留 0029。提交前中断已有一份 SQLite 保护。提交后拒绝本次启动但保留已提交的 0030，未自动回滚 | 故障边界确认。runup |
| M03 | 将 M02 提交后异常现场复制到新根，用 S 再启动 | 单头已是 0030，正常启动，未再次调用上次的提交后复核方法。此处模拟复核入口抛错，没有模拟真实磁盘损坏 | 需要持久的待复核状态。runagain |
| M04 | O 只拿自动 SQLite 迁移副本启动，再尝试生成完整包 | 开库成功，登记的 12 个图片文件全部缺失，重新打包拒绝 BACKUP_PATH_INVALID | 不能单独回退。runback2 |
| M05 | O 在另一独立根仅为该样例补回摘要相符的 12 份资源，再对照直接恢复原始完整包 | 两组均回到原 72 表与 12 个文件，补资源后可重新生成完整包。未检验原机密钥还原 | 完整包回退样例成立。runback2 |
| L01 | O 从原完整包恢复后新添一条待办，生成仅一层的真实页差异包，再用 O 重建 | 重建并冷开成功，2 条待办、12 个文件和 72 表与目标相符 | 同库头对照通过。rundelta、runchainO |
| L02 | L01 原父包与原差异包分别交 V、M、S | 三个读端均在重建数据库摘要校验失败。没有产生可采用结果 | **失败，阻断迁移**。runchainV、runchainM、runchain |
| L03 | S 通过桌面维护宿主从本机目录、回环 HTTPS WebDAV 分别选择 L01 | 两条路径均在进入预览前失败，原活动档和登记文件保持原值。远端没有写入 | **失败，阻断迁移**。runhost |
| L04 | V 生成同为 0030 的差异包，S 重建并恢复，另跑两条宿主预览 | 两条预览均能进入并取消，实际恢复后待办两条，图片一致。提示包按运行时补种 | 同库头对照通过。rundeltaV、runsame、runhost |
| L05 | O 把 L01 重建成普通完整包后由 S 恢复，再用同一目标原完整包对照 | 均能恢复。业务表与登记资源吻合，仅提示相关表的自动补种记录有差异 | 手工桥接样例通过。runchainO、rundiag。未形成产品修复 |

### L02 直接证据

`backend/app/local/backup_snapshot.py:595–639` 在校验原始库后升级隔离工作副本，返回 source_database_path 与 database_path 两份路径。`backup_incremental.py:569–572,1033–1058` 验父后使用 parent.database_path 重建，再检查旧层目标摘要。运行时只观察 _materialize_database 的参数及返回结果，不替换算法或放宽校验。O、V、M、S 此文件内容相同。

L01 的差异类型为 sqlite-pages，页长 4096，变化 7 页。父库原始长度 1,552,384 字节，升级后 1,744,896 字节。原始父库和差异元数据中的父摘要一致，重建实际收到的却是迁移后的字节。下表记录一次运行的摘要。不同运行的迁移结果不要求逐字节相同。

| 对象 | SHA-256 |
| --- | --- |
| 差异层预期父库 | `fd998e58095c087e4d9e86aad75fe32bdccb5714d9f09b07099f848f6b8058ea` |
| 实际传入的已迁移父库 | `900cec6d89990904e629be88ce77d9efbeb422f011961917ac86dda4230cdb58` |
| 预期目标库 | `6921fe537e7ae6b916c9554f9898459a419c8a81ada48a0d2a40dcb36e63a5f7` |
| 实际重建库 | `2162b0907b49e2061c76d26f1ade102be56165bdf6689e98cd3c029ff8d39801` |

因此应在原版本字节上完成旧链重建与每层核验，再做一次隔离迁移。还需复核 `backup_incremental.py` 内创建层时取父库、写层及重建后再次校验的全部路径，防止中间层被提前迁移。`desktop/maintenance_host.py:1695,1836,1912` 的多种入口共用重建模块。本轮只证明这一组真实页差异会失败，未把其他类型、加密链或历史全量增量都判为失败。

| 宿主来源 | 路径 | 阶段及错误码 | 网络次序 |
| --- | --- | --- | --- |
| O 0029 | local | error BACKUP_DELTA_INVALID | 无 |
| O 0029 | dav | error BACKUP_DELTA_INVALID | PROPFIND → GET → PROPFIND → GET |
| V 0030 | local | preview 后取消 | 无 |
| V 0030 | dav | preview 后取消 | PROPFIND → GET → PROPFIND → GET |

### 严格校验负对照

基于 S 的独立明文完整包复制，在合成副本中构造一个变化。重新计算数据库长度、摘要和清单计数后重封，不改原件、不改读取程序。额外表或列为单独的非业务探针，没有写产品迁移，也没有用改版本号规避校验。

| 条件 | M 与 S 一致的实得 |
| --- | --- |
| 等价重封 | 校验成功 |
| 清单根多一个陌生字段 | BACKUP_MANIFEST_INVALID |
| 现有库头下多一张表 | BACKUP_DB_SCHEMA_UNTRUSTED |
| 现有库头下多一列 | BACKUP_DB_SCHEMA_UNTRUSTED |
| 未知数据库头 | BACKUP_DB_REVISION_UNSUPPORTED |

### 字段级恢复差异

- C03 包前为一个已启用并选定清单的合成待办账户。恢复后两项由 1、1 变成 0、0，链接状态变化，待办正文、反馈内容、主题与桌面偏好保留。`restore_service.py:230–283` 对恢复副本主动撤销绑定，不得据此触发新编辑或自动启用同步。
- 普通包在无设备密钥的目标显示 credential_unavailable。口令加密且显式选择携带 AI 的包，目标端重新封装，可用合成配置重新构造携带段。未调用真实服务。设备密文差异不能用于判定教师编辑。
- 合成偏好为深色、10 分钟自动保存、30 分钟待办同步、已看引导、已选分享和显示已完成待办。C03 有 2 个候选、2 个成功任务、1 个失败和 1 个结果未知，前后相符。没有真实派发或联网重试。
- M01 的 0029 → 0030 升级中，迁移提交后的探针只见原表中的版本号发生变化并新增一张表。完整启动后，个人提示头 21 → 22，个人版本 22 → 25，内置提示包 39 → 44。对比原 22 条的任务类型、版本、指导内容、孤立内容与操作类型均保留。新增一条 daily_lesson_split 的 action 为 edit，本次没有教师编辑动作。故完整启动之后的旧表摘要与保护点不同。迁移事务的摘要验证与启动后的业务差异要分别取证。
- `runtime.py:762–875,881–977` 负责备份、建保护摘要、提交后复核及启动动作。`migrations_local/env.py` 在显式事务内执行，0030 的 downgrade 明确拒绝。M03 仅观察到复核方法没有重跑，不能据此认定数据库损坏。

## 运行证据

归档时逐项核过 215 个索引对象。原索引 SHA-256 为 `7262e86a5a255b4e021dcfafec9ab86bcf07f238ff525d7c1f8a063d21fef5be`。原四份报告与索引的本机压缩包 SHA-256 为 `c0c310e71fcc71b3e385cafb45b22ab66eb7381e2c0072ee71bc2bc2de899c50`。本分支调整相对链接并补充归档说明，以上指纹对应原始交付物。

证据根 `%USERPROFILE%\wd1g`，下列路径相对于该根。每个 run 目录对应根下同名去掉 run 的外部 Python 驱动，保留 events.jsonl、out.log、exit。表与登记文件的原始对照在各目录的 JSON。`evidence.sha256` 仅在本机证据根的 review 目录保留，核对驱动、退出码、关键证据和合成包。原包、数据库、凭据、代码及日志均未随评审文档分发。

| 关键文件 | SHA-256 |
| --- | --- |
| `runo1/full.kgmbackup` | `9876743a089d802268b95305d2a64f9e71657a3458ef0f650947cde30a0cae12` |
| `runo1/opt.kgmbackup` | `7647d2e808a323e728ec700fda44b9ebec863b17f8e95ad16ed8f04d8dd98d3f` |
| `rundelta/old-diff.kgmbackup` | `7803f7c074cdc016e51a1e103e77d48a3e9aebe20fdc604c1da7c042b9953f6c` |
| `rundelta/next.kgmbackup` | `0a45583aefbbf65156c83b34c619b39a8f45a8d2abe8b61f47b1062306d40088` |
| `runchainO/rebuilt.kgmbackup` | `8f933cfd603145dbb15a25ecdf6ac7a7f0df18abb99343f102f8678e2559ce4b` |
| `runv1/full.kgmbackup` | `ec73bf8f0effd78e9b82be33d07f002c845226373ddfe4107bb2200ef88ef099` |
| `rundeltaV/old-diff.kgmbackup` | `80c30ea00e887f1c9589336d402a9e82a841b491b14c817ac5fcf97034067c7f` |
| `runmm/full.kgmbackup` | `d24c1c42e1da9869bbc4104f52d586db5b7f30c1853b4e93ae0f93e94839f87c` |
| `runrich/full.kgmbackup` | `c934b23a3abecbdfba27ec5baba219b6b6d149672379911e4190b3998960295c` |
| `runrich/opt.kgmbackup` | `bfed25cc2c0f546f7b08e032bf8d357f6ea0adcaad3ca23a450e9f7066605d59` |
| `runup/up.kgmbackup` | `a0a9f8ac2f895413ee42bc1fb5fa396b7a8444a23908af2286158557d724e6e3` |
| `runup/events.jsonl` | `be5a63f7fd0953058bcc32d46d159f2a482e30c9bf835cdbb657625548824e05` |
| `runback2/events.jsonl` | `7b316843b47fc5f956fe068e5e52f0f755e7d9950779292a2e9db38844150565` |
| `runhost/events.jsonl` | `6e099b67b2703aab77eea5fbcb97219dc6f80443c16ea2b560538d8b854cf6d0` |
| `rundiag/events.jsonl` | `4be65cc4241b53518d5df30bd13d9ff8feffe88263216bf0be7b849fa137e984` |

27 个独立驱动运行目录，其中 4 次进程返回非零。runchain、runchainM、runchainV 为 L02 三次产品路径首败。runback 是旧 DTO 无 credential_portable 字段导致的观察驱动首败。改为兼容读取后在新目录 runback2 完成，无产品修改。其余 23 次退出 0，其中包括按预期捕获的拒绝场景。结果依照断言和上述矩阵解释，不按退出码简单汇总为产品通过数。

runreg 运行 test_d2_migration_safety、test_backup_schema_ddl、test_backup_incremental、test_restore_portable_ai。50 项通过，另 8 个子测试通过，3 项按隔离范围未执行，包括持有已提交 WAL 的外部进程、外部占库和目录联接。测试进程使用受控内存密钥替身。回归通过没有消除 L02 的新失败样例。

runmap、runbase 分别读取选装及未装 Nextcloud 的本机 OpenAPI，200/193 条路径、226/219 种方法路径组合。扫描结果对照 WD0 文档的 226 项接口、48 个桥方法、43 个文件、137 个候选作用域、132 个显式提交点及 73 张表，差异为 0。没有把结构覆盖当作 WD1 每条业务行为的动态通过。尚未实际验证新库头、未来混用、密钥原生服务、Windows 安装包、双物理机和教师体验。
