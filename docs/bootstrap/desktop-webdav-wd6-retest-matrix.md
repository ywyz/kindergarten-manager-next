# WD6 退修后同树重验逐项记录

[修复、首败与重验结论](desktop-webdav-wd6-retest.md) · [6.1–6.6 运行单](../specs/desktop-webdav-wd6-wd8-runbook.md) · [验收标准](../specs/desktop-webdav-continuity-acceptance.md)

2027-01-02，`dev@62c0ca4e`，Windows 11 x64，UTC+8。下列 103 行与原会话 G1 表逐行对应。逐格记录 Codex 独立取证，原会话的执行范围及交叉复验见主报告。行数包括对照、同一套件的补充核对和明确排除的班务，不能当作通过项数。

## 来源与读法

|代号|提交|唯一迁移头|冻结文件|
|---|---|---|---:|
|H|`893fd6a8f4f9a01e708edd5428afad2f0e450949`|20261126_0023_local_todo_nextcloud_sync|1074|
|J|`8d6b6f407767d446049ef4ad30c218729becfc60`|20261129_0024_local_daily_activity_sources|1092|
|K|`5198b0d3df00c65dcb31b17def0c66bf7de7a86c`|20261129_0026_local_desktop_preferences|1116|
|O|`e4e3cda98b0d69048f89131956403251a1499143`|20261129_0029_local_collaboration_hint|1134|
|V|`505051094fd878ccd34d48835631b3f65908cb6b`|20261201_0030_local_weekly_domain|1169|
|M|`b512c48c29862e89d3bae6ebd0745323f153b0d4`|20261201_0030_local_weekly_domain|1233|
|S|`706dd3a572d4b1acd4b60b6b9ed560d63d225af6`|20261201_0030_local_weekly_domain|1233|
|U|`e6ccff94c1cbca2cd54134542d65b6c650117dae`|20261201_0030_local_weekly_domain|1237|
|P|`d20ac8b2c19f58931d4169b3dde5ede70e6f39d2`|20261231_0031_local_continuity|1251|
|D|`62c0ca4e41ef9641e7ed1638d9812381e7bb51fc`|20270101_0032_snapshot_lineage|1270|

默认由 D 写入和读取，在 0032 的新合成根运行。除明列的独立口令和携带用例外，用无口令、无可携带配置的完整包或显式旧链。真实写端生成 B0、差异层和各层直接完整点。普通旧链夹具含 12 个登记文件，升级夹具有 16 个和无图两型。未在每条链上穷举所有凭据组合。回环只使用隔离测试对象。代号 P 是源码版本，P0、P1 是远端快照。

尝试号对照本机受限证据目录 w6sq。普通编号对应 f/run 加编号，带旧端前缀的按相应根查找。native 开头的直接对应 f 下同名目录，含 console.txt、挂载与操作脚本及 view-*.png。validated 对应 f/web/validated。此前首候选和原失败现场保留在另一根，单列于主报告。原始路径、包、账号与截图不推入仓库。

每行末列列出尝试号和 SHA-256 前 16 位。逐个取 proofall.json 中对应记录的 sha，以“尝试号、空格、完整 sha”为一行，按列出顺序用 LF 分隔，末尾无换行，按 UTF-8 计算。单份记录按相对路径排序，对文件摘要字典取 Python json.dumps(sort_keys=True) 的 SHA-256。索引含 256 组，完整摘要为 `1be8d8ba1ec4e9b63925cd16903671e516b2ce4c9a0e14b2efef1a91050274fb`。对照退出还须核对重开和实际内容。各行在注明的合成范围内判定，最后一行排除。

### 旧写端实测数据

普通多层链的源数据库 SHA-256 前 16 位。B0 是基包，B1、B2 是第一及第二层重建后、迁移前的数据库。每一行都另从本地文件与回环 WebDAV 确认安装两次，分别选择中间点和末点，每次使用新根。

|写端 → D|B0|B1|B2|安装次数|
|---|---|---|---|---:|
|H → D|`416a71f3570942b2`|`5acd4b7201a37368`|`7bd52da668490b5d`|4|
|J → D|`372b94ce541b672e`|`491d08d6e5056a3f`|`1048bf4e52cd2d72`|4|
|K → D|`f55e206a8e3fcd08`|`c2d38bb0f479fbea`|`b0bbe4d6c848cf91`|4|
|O → D|`b3153f29de83c388`|`b289119ba19d15b4`|`d72eb7bfbae59034`|4|
|V → D|`bcc17d0d976afa8c`|`f0c08ff658096d90`|`98b0fd49c5c67304`|4|
|M → D|`c5bc57de90d962b3`|`1dd199d4ab6d5352`|`7fbc99eafc36acaa`|4|
|S → D|`1a6ba67078d96130`|`ca23dd3495e8bff6`|`73490b13d44dc675`|4|
|P → D|`c02a6e03328cfc9f`|`270573a985bd2bc7`|`ddc0c50f0e159053`|4|

## 6.1 旧链与升级保护

|编号|输入与预期核对|实得与边界|尝试号及摘要|
|---|---|---|---|
|LC01|O 单层由 O 自读，V、M、S 复现旧失败|O 自读通过。V、M、S 均报 BACKUP_DELTA_INVALID。S 本机与回环入口均在预览前拒绝，活动档未变|seto histv histm hists2 · `2a563f259c7e4c80`|
|LC02|O 0029 单层交 D，末点双入口恢复|重建源摘要与 B1 相同。先验证旧库，再升到 0032，重开与完整点相同|checko xb0 xd0 · `737c7613ccdc1daf`|
|LC03|V 同头读写、O 重建完整包、独立口令和可携带包|S 可读 V 链和 O 重建完整点。D 普通、加密与可携带路径通过|hists2 checkv encrypted xb5 · `27aa1f2785668aa0`|
|LC04|八个旧写端各两层选中间和末点，另测不变层和 full 数据段|中间、末点分别比对，双入口均确认。零页变更可重建。V 改页大小产生的两条 full 数据段也能在 D 还原|checkh checkj checkk checko checkv checkm checks checkp crossv fullcross2 · `83b861ff1d9df3b4`|
|LC05|V→D 三层增加、替换、移除登记图片|三次确认后 14、15、14 份登记文件。逐件解码验摘要。每点保留 1 份仅历史引用的照片，未登记残留不入包|pics picread · `5fae562b5c4b58c2`|
|LC06|V→D 密码链、明转密及异常口令|三种合法组合通过。缺口令、错密、改密文和取消均未发布。两个宿主入口错密均可重试，未进入确认|keys2 encrypted mixed immediate reject3 · `8e389872c9e1dd93`|
|LC07|最早可得真实链、跨头页差异、0031 前一头与 0032 同头|0023、0024、0026、0029、0030、0031 均能重建。D 同头单层和多层通过。未把更早完整包等同于能生成链|checkh checkj checkk checko checkv checkp xb0 xd0 · `1501a8f9f689c6b2`|
|LC08|缺父、同名调包、列表歧义、循环或越界|缺父报链断，异包报父不符。重复列表拒绝。路径与链解析用宿主测试另核|remfix2 xb0 xd0 remotewatch remretry remlater2 remlater3 remlater4 · `981fa3ab9f93da25`|
|LC09|页序、重复页、长度、目标身份、成员和截断|21 份畸形输入均拒绝，输出文件为零，未进入目标库迁移|damagefinal · `b1edb30afc8cf87f`|
|LC10|坏图、登记不符、DDL、未知头、清单与外键错误|错误输入未被接受为可信结果。另核同头新增列、同长图片篡改和缺原件|xb0 xb1 xb3 badbyte badddl badmissing · `83f077b09e5fdd04`|
|LC11|链长、成员、读写空间及目标同名|解析与暂存替身分别验证 250000 和 250001。页变化 8192 与 8193 分界正确。另测缩小常量、拒写和耗尽，未实际生成极限体积大包|limits xd0 · `7d8de89985ef27de`|
|LC12|层间断网、下载变化、目标切换、退役及取消|200 点可见父，超限拒绝。退役确认报 RESTORE_PREVIEW_STALE。取消保留原档。两次即时清理断言失败，另观测 44 次均撤销映射并完成清理，详见主报告|remfix2 cancels barriers remotewatch remretry remlater2 remlater3 remlater4 · `73e2f1300bf51d01`|
|LC13|未保存、在途任务、原档保护失败与切换中断|失败未越过首次移动。切换日志重开选旧组或已安装完整组。歧义时拒绝启动两次，保护点仍能恢复|barriers sdirty sprotect xb4 cut0 cut2 cut3 · `39994a39fbaa067c`|
|LC14|手动、定时生成完整点并单独取回|两类新点不依赖旧链。核对计划锚点、历史写端及恢复前保护包|xd0 xd2 tsuccess · `7a835166f197b39c`|
|UP01|S 重放 M01–05，D 升级 O|S 单独还原 SQLite 后缺图，提交后中断再开也会漏验。O 补齐同源资源后再备份成功。D 升级前核完整点，另验 12 图夹具|sx/histup O/histback2 upo xb6 · `f0fea2804437612e`|
|UP02|空、当前、旧、未知、多头、损坏和非受管根|合法旧根先保护，空根不补造旧点。拒绝异常头，不擅自盖版本章|xb2 xb6 hnoid · `c851a0261c3efd4b`|
|UP03|已提交 WAL、事务回滚、外部占用、二启和源变化|受控外部持有的 WAL 数据进入保护。占库、来源变化拒绝，事务失败保留原头|xb2 xb6 badconcurrent · `e76cf9bb306e8990`|
|UP04|仅用升级前完整包回旧端|O、U、P 各自从空根恢复，冷开及再备份后第二空根可读。16 份登记文件含仅历史引用项。U 另用无图但有业务数据的旧库走完相同往返|upo upu upp O/upback U/upback P/upback U/blank upblank U/backblank · `979986f6e7deebc4`|
|UP05|缺图、同长改图、发布中途改图及错误结构|分别拒绝缺资源、资源哈希不符、来源漂移、结构不可信，保留 0029|badmissing badbyte badconcurrent badddl xb1 · `ed51f67661267ab5`|
|UP06|空间恰足和少一字节，以及发布、读回、权限等失败|夹具同卷预检需 124898773 字节，少一字节拒绝，恰足升级至 0032。同名目标内容保留，刷盘和发布注错均不升头。未验第二 Windows 用户|badunder badexact badoccupied badflush badpublish badread badacl xb2 · `4e4c1f8dbb0b3bff`|
|UP07|意图、包已落盘未登记、保护完成分别退出|各以 73 退出，再开一次迁移，第二次不重复。SQLite 落盘故障由迁移套件补核|phintent phpublished phprotected xb2 · `b62c455572245630`|
|UP08|迁移标记后、事务内、提交前中断|未提交回到原头。三个旧头重开各执行一次活动库迁移，校验用临时库不混计|phmigrating ucbeforeo ucbeforeu ucbeforep xb2 · `cf9e95a8182a39b4`|
|UP09|已提交未记状态、已记待复核、复核中故障和完成标记前中断|重开先复核，活动库迁移次数均为 0。再次失败不落已核标记，不允许正常启动|phcommitted phcommittedpendingverify phunmarked ucaftero ucafteru ucafterp · `dcf0c6034042b5e3`|
|UP10|待核时逐项改变保护包、照片、旧行、库头、记录、顺序或活动文件身份|七种各重开两次均拒绝，原有保护未被新包覆盖，未再次迁移|phpackage phimage phrow phheader phstate phorder phfile · `422557c9cff762f4`|
|UP11|升级记录与恢复日志并存，或下次合法升级|不明确的活动组在写恢复日志前拒绝。已完成后允许换组和下一轮升级|xb6 · `8ed2c4030ed87c31`|
|UP12|旧读端接触新活动库与新完整包|O、U、P 均拒绝 0032 完整包，也拒绝直接启动活动库副本，原文件摘要未改|O/upback U/upback P/upback · `5bee2c263775dfed`|
|UP13|本机保护、独立口令和显式携带配置|本机保护留在本地。密钥仅用内存替身。新根重封后内容一致，不以跨根密文字节相等作标准|xb5 hallow encrypted mixed mprivacy · `7ffd36392c3cdd13`|
|UP14|U 双根同源分开改，先升 A，再由 B 选择 A 的点|OA、OB 独立。B 在自身保护后采用 A 的完整点。保留各自旧点及各自新编辑|U/dua U/dub newa newb · `32aa3f4331623deb`|
|UP15|两根分别回旧版，另取新版独有内容|分别用各自保护包回到 OA、OB，再备份再恢复。NA、NB 分别用新读端取回并核对，未将新编辑逆写旧库|newa newb U/backa U/backb · `78dd41f1f485c64f`|
|UP16|启动提示、取消、空间、提交后失败、身份失效和放行时序|实际宿主入口配合对话框替身。确认后才进入保护，核验完成后才修复日历和补种提示。取消、保护失败或复核失败不启动服务。未代签教师体验|hcancel hspace hallow hpending hgap hnoid · `a29be8c7c416f663`|

## 6.2 凭据和隐私

|编号|输入与预期核对|实得与边界|尝试号及摘要|
|---|---|---|---|
|PLAINTEXT|普通完整包与旧链恢复，保留历史与附件|O 至 P 各基线实测。D 核对原头和升头后的登记摘要、外键及历史，另核周稿历史、来源和自由选择栏目|checko checkv checkp xb3 xb8 xb13 · `ceade843ede5ee0c`|
|PASSWORD|独立口令、换根与不正确口令|加密成功后可在新根冷开。错密、缺密和破损未触发安装，也未擅自更新原档|encrypted reject3 xb5 · `9ce78dd2ed91b162`|
|PORTABLE-AI|显式携带合成供应商配置及混合链|按选项解封。新根密文字节可不同，可携带段内容相等，冷开后本机密封稳定。未发模型请求|keys2 mixed immediate encrypted xb5 · `9e8784019a4e8ffe`|
|LOCAL-PROTECTION|本机升级点与切换前保护|旧读端只用保护包即可恢复。切换后另从原档保护包还原旧内容。临时密封不作跨机授权|upo O/upback tsuccess hallow · `afcff0b5d70bb51c`|
|IDENTITY|B 采用 A，保留 B 的身份、配置和许可边界|不带入 A 的设备身份与目标授权。采用未记为 B 上传。B 再编辑显示未传。冷开未重派未知任务|tsuccess sync6 xd1 · `f83aa6f3c10d27b2`|
|PRIVACY|逐项查公开说明、目标、本机标识和敏感合成标记|发布说明仅九个键。设备使用别名。检查合成回环内容与公开状态，未见不应出站的本机明文。鉴权仅用替身，未审计真实服务端|mprivacy xd1 xd4 · `ba7eca56b89e7f66`|
|NEXTCLOUD|已绑定待办先检查及发布，再整组恢复和冷开|拉入和修改只各计一次。发布及检查仍绑定。整组恢复保留任务和链接记录，停同步、清远端定位和标签，标远端缺失。源档未改，待办 PUT 为零|sync6 atodopull xb9 · `47e5cdae23849182`|

## 6.3 三层套件和 Windows 入口

|编号|输入与预期核对|实得与边界|尝试号及摘要|
|---|---|---|---|
|SUITE-BACKEND-LC-RESTORE|链、结构、迁移、快照、恢复、升级与周历史|迁移测试逐条区分业务拒写与数据库约束。两个具名 CHECK、回滚复读和正常写入均符合预期，后端 15 批合计 858 个节点|xb0 xb1 xb2 aftercheck xb3 xb4 xb5 xb6 xb8 · `1d992f81a26bab2f`|
|SUITE-BACKEND-WD1-SUPP|写入、AI 替身、任务、反馈、五模块、待办和资源|写入、连续性和扩展测试均纳入 858 个后端节点。单列受控进程、资源和目录联接实测|xb7 xb9 xb10 xb11 xb12 xb13 xb14 · `3b688f00c2361429`|
|SUITE-HOST|宿主、生命周期、关闭、计划、待办、状态、更新防护|独立侧 819 节点通过。原会话列表测试连接重置另作复验。未实际运行安装与更新|xd0 xd1 xd2 xd3 xd4 xd5 xd6 xd7 xd8 xd9 xd10 · `207ed20cbb7730cf`|
|SUITE-FRONTEND-TYPE-D1|检查脚本展开及实际导入|类型检查、含 34 条命令的 D1 均退出 0。另跑错误显示、工作台、备份及恢复后偏好重读|validated/typecheck validated/test-d1 validated/d1.backup-error-render validated/d1.workbench validated/d1.backup-integration validated/d1.backup-ui validated/d1.backup-continuity validated/d1.desktop-feedback-20261129 · `b28d2a47873d86bf`|
|SUITE-FRONTEND-BASELINE|全基线和离线历表比对|同锁新副本，核实 200 份历表原始输入。基线 81／81，历表和周编辑单独运行也通过|validated/test-baseline validated/workbench-calendar-authoritative validated/d1.weekly-ui · `74fd56841a8dea50`|
|CTRL-NPM-THREE|同锁新副本依次跑三条 npm 脚本|独立侧依次退出 0、0、0。未联网补装或改锁|g0 validated/typecheck validated/test-d1 validated/test-baseline · `bef8a2222a0f08e0`|
|CTRL-WINDOWS-OCCUPANCY|子进程实际占库|外部占用时升级拒绝，目标保持旧头|xb2 · `4c9edc02eefce40a`|
|CTRL-WAL|持有已提交 WAL 帧|核对备份内容包含尚未并回主文件的已提交行|xb2 · `4c9edc02eefce40a`|
|CTRL-JUNCTION|Windows 目录联接指向另一个隔离位置|备份路径联接被拒绝。另以回归套件核对资源边界|xb2 xb10 xb11 · `382a1e41ff983699`|
|CTRL-CRASH|受控故障退出再启动|恢复崩溃套件 16 项。额外区分真实子进程退出 73、异常注入与逻辑重开|xb4 phintent phcommitted cut0 cut7 · `b9f0c1913c9216a6`|
|CTRL-OLD-THREE|核旧轮三处未执行分支|本轮在同树独立收集并执行占用、WAL 和联接三项。旧轮未验记录原样保留|cb2 xb2 · `a6ff9890da07e160`|

## 6.4 保存、调度、分歧和采用

|编号|输入与预期核对|实得与边界|尝试号及摘要|
|---|---|---|---|
|WD0-DELAY|挂起启动列表并触发补跑|只收到一次深度 1 的列表请求。未许可手动拒绝，检查前后均未发布旧稿。另用已许可目标核正例|wd0 mretry · `0c59adb8dc5085ff`|
|WD0-EARLY|计划未到点|未启动计划，原成功时间保留，远端仍为 P0、P1|wd0 · `66059183c4187299`|
|WD0-DUE|恰好到点|判定 due，不抢发。取消预览保留原档，采用后冷开见新周稿|wd0 · `66059183c4187299`|
|WD0-CATCH|跨过计划点|判定 catch_up，旧点未发。另在已核同源条件下只补一次|wd0 mretry · `0c59adb8dc5085ff`|
|WD0-SKEW|夹具时钟回拨|没有改系统时间。无覆盖，保留原成功锚点。未用时钟差确定版本|wd0 · `66059183c4187299`|
|WD0-FORK|A 离线改日，B 修改周|原档保护能取回 A 的日稿。采用 B 后其周稿及旧历史仍可读|wd0 mrace · `5de348afdd91a20b`|
|THIRD-POINT|并列两点后新增第三点，或在预览到确认间改列表|旧决定不能直接采用，旧确认不生效。并发分支在两个空根分别恢复|sthird jthird mrace xd4 xd6 · `f1ca0216e2413b3b`|
|WD1-T01|N 为 7 时保存、重放、同值、异号及新确认|依次 8、8、8、8、9。另测过期请求仍为 8|aseriesnum · `82c8b6b8f8b6a060`|
|WD1-T02|单事务多次写、批量替换删除、独立提交|按事务最终投影计数。技术字段及净零不加，独立有效提交单计，连接归还后不串用|xb7 apool · `aa8eac9e7a18ce73`|
|WD1-T03|嵌套事务、保存点、回滚、重复请求|保存点按净变化合并，全回滚不计，重放不再计。原 SQL 无显式事务时被拒，在受支持写事务内分别触发两条具名 CHECK|araw xb7 aseriesnum xb2 aftercheck · `09cd0fd3c80a3148`|
|WD1-T04|资源复制、历史保留、引用与缺件|引用和版本随事务，未引用文件未入包，历史图可恢复。缺失及坏图不能证明已覆盖|apicround pics picread xb7 xd1 · `9c559eb71fc855cf`|
|WD1-T05|合成任务、候选、反馈、待办、封存|派发和结果分开核。未知状态未自动重发。待办 0→1→1→1→2→2。仅重封不计新增|agate asemantic atodopull xb7 xb12 xd7 · `a336e9760915f3f0`|
|WD1-T06|迁移、自动补种、手动编辑、日历和重置|旧头建初始状态。自动补种不加，业务变化按最终内容计。清空换代，旧档不凭数字继承本机上传|xb7 xd1 upo hallow aproof · `8b2ac60202955702`|
|WD1-T07|输入未存、查询、两次预览导出、离开保存|查询预览导出均为 9，保存后及冷开为 10。未存项独立挡确认。未用 Word 客户端验版式|aseriesnum sdirty slatedirty · `0393d25bd66ed79c`|
|WD1-K01|冻结 7，挂起上传另存 8，再确认 7|冻结内容仍为 7。7 的成功已记，8 仍未传|xb7 xd1 abook · `891a445819bba75c`|
|WD1-K02|确认 8 后迟到 7 和重复 8|仍为 8。确认时间没有倒退，也没有因重复刷新|abook xd1 · `eda2032be93f8459`|
|WD1-K03|本机包、检查、下载和取消|没有把非发布操作计入 K。下载不算已采用|xd1 kdownloaded tsuccess · `a40063d377725ba3`|
|WD1-K04|手动、计划、立即回调和停用后迟答|手动未推迟计划。修订 17 快速确认一次。旧修订结果未改新计划|xd1 xd0 mnormal mretry · `3adb0c91dd51064d`|
|WD1-K05|响应丢失、无长度、同长度异包和同名重放|只据大小不能新增 K。串流读回内容核对。异包不覆盖，原操作可重查|xd1 abook realmove · `39980d312565c2fc`|
|WD1-K06|意图、冻结、发送中、证明和落账故障|意图未存不发送。上传中断状态未知，重开未自动重发，证明落账失败不结算计划|abook xd1 realput · `9d47ab67976a23c7`|
|WD1-K07|换目标、账号、档案、重存凭据与宿主退役|新作用域未借旧成功。在途检查和旧回调失效。另核传输、重授权与退役时预览|xd1 starget ktransfer wrenew wrevive wduring · `4652191a1395411b`|
|WD1-K08|A 确认采用 B 后先只读再编辑|本机身份保留。12／12→13／13 为采用，14／13 显示未传。最近上传未随采用更新|tsuccess nativefu0 · `a14257a2aa99fdf7`|
|WD1-K09|同编号分支、恢复早期点、换档与 K 大于 N|旧代失效，不能靠相同编号合并。K 超前时待核|aproof abook xd1 · `7ce42c1b98d0fb9c`|
|WD1-V01|空档、0029、0030、重建|旧档先保护再建本机序列。空档不补旧点，重建换谱系，重开保留有效身份|xb7 xb6 upo upu · `ca38287f430b4fc1`|
|WD1-V02|各头完整包、原始链和可携带包|历史链验源再迁移。0032 的新增表与列受结构校验，三类资源按登记重读|checkh checko checkp encrypted xb0 xb7 · `ea1b7c5d5490389f`|
|WD1-V03|旧读端分别接触新库、新包、旧点|三种旧头拒绝新版并保留原件，用各自旧点独立回退|O/upback U/upback P/upback · `5bee2c263775dfed`|
|WD1-V04|升级、换档中断和两根独有编辑|见 UP07–15。未决时无正常业务放行，分别取回旧版和新版独有内容|ucbeforeo ucaftero phorder xb4 newa newb U/backa U/backb · `15ff67289a4b63e1`|
|WD2-2.1|未配置或只作本机备份|无配置时零 WebDAV 请求。检查挂起不妨碍本机包|xd1 xd0 · `157b568585489ace`|
|WD2-2.2|启动、恢复、未决和慢检查|档案就绪后才检查。重连挂起时日稿可保存并冷开。未决恢复先核。未测整窗首屏时延|xd1 mreconnect pendledger pendreopen · `2c5dbb24d925e79b`|
|WD2-2.3|超时、401、拒绝访问、404、断线和迟答|核对有界重试及旧作用域失效。真实回环 401、404、503 无创建目录。成功事实未被失败清空|xd1 mreconnect mretry · `14f5812c1db07f1d`|
|WD2-2.4|计划与手动并发、停用、跨多期与退休|同一在途计划挡手动。获准后补跑最多一次。旧计划迟答不重结算|xd1 xd2 wd0 mretry · `60cb49ecf67d37aa`|
|WD2-2.5|混杂对象、截断、父代遗漏和 XML 体积|独立侧另根连续四次核对 199、200、201、混杂对象与 2 MiB 边界。缺父或列表不全不判空、不快捷采用。原会话保留首次连接重置|xd1 remfix2 remotewatch list0 list1 list2 list3 list4 remretry remlater2 remlater3 remlater4 · `31521475683bd3fa`|
|WD2-2.6|列表挂起时刷新、改配置、重连及关闭|旧批次作废。检查期间只列目录，原稿可保留，未解决恢复不提前写|xd1 mreconnect wd0 xd7 · `6632bd29ee1befe6`|
|WD3-3.1|无基准、相同、仅本机、唯一后继与双方改|状态区分。并列分支自动发布受阻，本机编辑仍能保留|xd1 xd4 mrace mreconnect · `2547d8b3d5662ffa`|
|WD3-3.2|回拨、同序异内容、旧包拷回与重名|按内容和来源区分，不按时间排先后。跨时区使用隔离脚本，未改物理机时区|wd0 xd1 xd4 aproof validated/test-baseline · `9b4e6c2f3c5f516d`|
|WD3-3.3|两端先读旧列表，同时上传，以及延迟显现|两条独立写路径，两份最终内容保留。再检查为分歧。延迟后回读核原号，未重传|mrace mdelay · `1b2f38f5fec9e250`|
|WD3-3.4|上传或说明后丢答、同名冲突、长度缺失|受理、内容已核、说明是否可读分别判定。断点沿原操作查，不另造点|realput realmove realdesc xd1 xd4 · `f91351cbd9912b86`|
|WD3-3.5|孤立说明、替包、父缺失、循环及旧式普通包|不把异常来源推为唯一后继。旧式包可经手工预览，改包使确认失效|xd1 xd4 sreplace checko · `2dd859b77a84ffe8`|
|WD3-3.6|继续本机、稍后、分别保留和接续时出现第三点|分支仍然可查。已显示选择不能压掉新分支。逐根复核保留内容|xd4 mrace jthird sthird tsuccess · `4b60442706bb33b0`|
|WD3-3.7|仅外部说明、非法字段、敏感标记、长度和来源不符|外部线索不足以授权。非法或重复键拒绝，说明不能覆盖已有不同内容。独立核明文键集合|xd1 xd4 mprivacy mnoc · `951313e5145f3845`|
|WD3-3.8|空间不足、保护后新编辑或远端另生分支|保护失败不切换。旧选择失效，两端独有资料分别还原冷开|sprotect slateday sthird mrace · `66bc8910335c0940`|
|WD4-4.1|本机上传、计划、本机包、失败、查看与他机发布|只确认本机目标的已核发布。核对首页与详情用同源状态。检查、采用和本地包不刷新最近上传|xd5 xd1 mnormal mretry tsuccess · `40e23e9cd6ae4b84`|
|WD4-4.2|未配置、检查、上传、分歧、未传和离线|状态及可操作原因用文字呈现。复核旧失败、离线与未传的组合，待核禁用快捷动作|xd5 validated/d1.workbench nativescreenrestart · `03bd6631934a3824`|
|WD4-4.3|回拨、换目标、无记录、仅保护与采用他机|依作用域及确认顺序，换目标不借旧时间，采用不作本机成功|abook xd5 nativefu0 · `a7c35b89ef9ec8d1`|
|WD4-4.4|旧回调、不同宿主、受限动作、窄窗与键盘|三种 CSS 视口下核焦点、受限原因、备份控件及设置页重进。极窄视口待办提示高度另列。未替代整窗、系统缩放和教师独立操作|validated/d1.workbench nativescreenack nativescreenfocus nativescreenpopup nativescreendenied nativefu5 · `af6ecb740896e85b`|
|WD5-5.1|空档或已有档走快捷预览，口令和取消|唯一后继先预览再确认。密码问题可重试，取消未采用。无可信基准不跳过核对|dempty tpassword tsuccess xd6 nativescreenpass nativescreenchoose · `c826d4f04266d158`|
|WD5-5.2|下载、暂存、解包、保护、替换及重开故障|移动前失败保留原档。已移动按日志判整组。另从独立保护包取回，未决不擅自切回|ddownload dcopy dunpack dwork dguard sprotect xb4 vafternewdb vafternewassets · `30d80cfa49d10ad1`|
|WD5-5.3|预览后改日稿、换目标、第三点、双击或迟答|旧请求失效。保护附近及在途另测。确认只能安装一次，旧页不能推进新基准|sday jday starget sthird jthird stwice slatepage xd6 · `9c3da6adbdc99774`|
|WD5-5.4|下载取消、成功后重读、只读、再编辑及已有未知任务|等待及失败时旧身份、旧待办和业务页面均已撤下。两次失败后重试可读新档，同 ID 也重建待办。旧答与双击不重复确认。再编辑为 14／13，未知任务未重派|tsuccess nativefu0 nativefu1 nativefu2 nativefu4 nativefu5 nativescreenend xd1 xb12 nativefu3 validated/d1.backup-continuity validated/d1.backup-ui · `54fe6e23ddda3122`|
|WD5-5.5|已安装后重开失败、记账失败或仅回执归档告警|已安装后重开或落账失败时保持受阻，允许安全关窗，必须重启核对。无自动重读和重装。仅回执归档告警时重读新档，关系仍须核对|treopen tledger xreceipt nativefu1 nativescreenrestart nativescreenreceipt nativefu2 validated/d1.backup-ui · `da761c53b3e0e8fb`|

## 6.5 连续故障

|编号|输入与预期核对|实得与边界|尝试号及摘要|
|---|---|---|---|
|UPGRADE-RESTART-FAIL|提交前后退出，复核时再失败|操作系统退出码 73，提交后重开不重迁，二次复核失败继续拒绝业务。保护点可用|ucbeforeo ucaftero ucafteru ucafterp phcommittedpendingverify phunmarked · `d9755c404582561f`|
|SWITCH-RESTART-FAIL|已安装后重开或落账失败，下次启动再注错|沿同一操作核对。两次冷开继续阻止手动与到期发布，不再安装。仅回执归档失败另测重新授权，仍无抢发|pendledger pendreopen doubleledger doublereopen pendreceipt receiptopt nativescreenrestart · `249049e1cbe5bead`|
|UPLOAD-RESTART-FAIL|暂存 PUT 或最终 MOVE 已执行后丢答，重建宿主后读回再失败|回环服务再拒读，手动报 WEBDAV_CHECK_PENDING，计划无写。恢复读取后暂存未虚增 K，MOVE 成功仅补说明|realput realmove · `45147a66951009f2`|
|RELATION-PENDING-FAIL|说明 PUT 已执行后失联，重开再次读失败|按原操作重查，手动和定时均未发。恢复后读回已有说明，零重复写。只有外部线索或来源缺失时仍限制发布|realdesc mnoc receiptopt · `171a7c7b253384e4`|

## 6.6 班务范围

|编号|输入与预期核对|实得与边界|尝试号及摘要|
|---|---|---|---|
|CLASSROOM-EXCLUDED|核 0032 表、附件和班级模块现状|排除。当前有班级与班级游戏配置，未接入班务名册、考勤、餐费及点名策略。C10–14 和 M6 未运行，无班务通过结论|g0 xb7 upo · `19ce86c1d00502f8`|

## 6.3 独立回归批次

均先收集再运行，收集退出码均为 0。收集与执行按完整 pytest 节点逐一比较。下表列首轮，P、F、S 依次为通过、失败、跳过的节点数。子用例另计。b 为 backend/tests/local，d 为 desktop/tests，文件省略 test_ 和 .py。每行摘要依次覆盖收集 c 和执行 x 的同编号尝试。

|批次|文件|收集／有执行报告|P／F／S|子用例通过|执行退出|摘要|
|---|---|---:|---:|---:|---:|---|
|b0|backup_cross_revision, backup_incremental, backup_schema_ddl|25／25|25／0／0|10|0|`4293ce495f9cb38d`|
|b1|backup_snapshot|44／44|44／0／0|0|0|`ce99d8cdddf1c2d9`|
|b2|d2_migration_safety, d2_runtime, migrations, d2_schema|90／90|90／0／0|139|0|`a6ff9890da07e160`|
|b3|restore_core|39／39|39／0／0|0|0|`91cec62028eefdfe`|
|b4|restore_crash_recovery|16／16|16／0／0|0|0|`d2bd9db10d69fb8c`|
|b5|restore_portable_ai, ai_portable_backup, ai_portable_manifest|23／23|23／0／0|17|0|`b8a63861a45b689d`|
|b6|upgrade_protection|13／13|13／0／0|0|0|`2c60ab24702b7a58`|
|b7|wd1_baseline, wd1_business, wd1_continuity, wd1_feedback, wd1_snapshot, wd3_snapshot|103／103|103／0／0|0|0|`a2bcb5512d69d292`|
|b8|weekly_backup_history, weekly_free_choice_backup_regression, weekly_ai_backup, weekly_backup_diagnostic_store, weekly_plan_backup, weekly_plan_snapshot, weekly_saved_backup|84／84|84／0／0|81|0|`2ad6853eb5d3c6ea`|
|b9|todo_service, todo_sync_caldav, todo_sync_nextcloud_acceptance, todo_sync_service|45／45|45／0／0|0|0|`8e9420f069a15b0a`|
|b10|listening_assets, listening_backup, observation_assets|49／49|49／0／0|24|0|`b159e001d8c507e6`|
|b11|daily_activity_sources, daily_plans, feedback, feedback_history, curriculum_history, observation_history, listening_history|119／119|119／0／0|45|0|`40c34d479af71e0c`|
|b12|d2_w3_tasks, d2_w4_api, optional_component_routes, optional_components|62／62|62／0／0|21|0|`980734e80b54f330`|
|b13|weekly_ai_adoption, weekly_plan_service, weekly_input_history, weekly_source_evidence|108／108|108／0／0|7|0|`023051e8ee8a29dd`|
|b14|observation_ai_contracts, listening_ai_contracts, curriculum_deliberation|38／38|38／0／0|31|0|`b20000cbdffa20a2`|
|d0|backup_chain, backup_schedule_hours, backup_schedule_policy, webdav_backup, webdav_legacy_restore|123／123|123／0／0|0|0|`c351eac0d60825d8`|
|d1|continuity_relations, continuity_startup, wd1_baseline, wd1_host_ledger|86／86|86／0／0|0|0|`b47b5b0d7ccea671`|
|d2|d1_maintenance_api, maintenance_host, maintenance_lifecycle, d1_host_save, d1_diagnostics_events|170／170|170／0／0|0|0|`f69e3ba8b7be7d9a`|
|d3|maintenance_source_guard|6／6|6／0／0|0|0|`1f514d8c8e90cfad`|
|d4|wd3_actions, wd3_host, wd3_ledger, wd3_recovery, wd3_webdav|48／48|48／0／0|0|0|`87de5fc696672650`|
|d5|wd4_bridge, wd4_status|24／24|24／0／0|0|0|`85743d799b0134ea`|
|d6|wd5_continuation|47／47|47／0／0|0|0|`fcc0790f000c1412`|
|d7|d1_close, d2_close_barrier, nextcloud_target, weekly_ai_lifecycle, weekly_backup_diagnostics, weekly_backup_roundtrip|113／113|113／0／0|3|0|`f29138a3a2f11a6f`|
|d8|maintenance_source_cases, maintenance_source_entry|33／33|33／0／0|0|0|`471b54c25395d84c`|
|d9|update_storage, update_cleanup, update_exit_diagnostics, reopen_service_app, renderer_recovery|64／64|64／0／0|0|0|`ee70717510e35f9c`|
|d10|d1_ui_state, update_completion_recovery, update_failure_recovery|105／105|105／0／0|0|0|`43b573a6ee1e22f2`|

节点按完整标识去重。额外探针与子用例均不重复计入。去重节点记录 uniqueall.json 的 SHA-256 为 `13ac46166aeb540caa6b62e4e50108f64b3be6cc390d49516b00ad9cb842f3be`。
