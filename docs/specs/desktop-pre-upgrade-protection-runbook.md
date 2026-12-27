# UP　升级前完整备份及回退保护运行单

2026-12-27 · 仅在 LC 交接及当轮授权后执行 · [方案](desktop-pre-upgrade-protection.md) · [验收 UP01–UP16](desktop-pre-upgrade-protection-acceptance.md) · [唯一执行提示词](../tasks/current.md#up-执行提示词)

## G0　首报与责任

- 按 [LC 运行单](desktop-legacy-incremental-restore-runbook.md) 的 G0 重建隔离环境并重新自测守卫。复核 [G0 来源](../bootstrap/desktop-webdav-wd1-g0-baseline.md)、LC 交付父／树／逐文件 blob、实际开发线与各工作树差异、单头、桌面锁、安装形态及在途班务 M2。特殊核对旧客户端的占用、启动自动写及外层宿主是否在 prepare 失败后仍能启动计划。
- 表内为 S 的 Git 对象，开工须另列 LC 后实际对象。原 OpenCode 独占获准文件，Codex 独立审核。优先限定 runtime、快照内部写包、独立本机维护记录及测试。拟新增 `backend/app/local/upgrade_protection.py`、`backend/tests/local/test_upgrade_protection.py`。其余先只读。宿主提示如需调整，先定位真实错误出口并列明路径和 blob。不得重写历史迁移、插入 WD1 新头或放宽普通包校验。
- 确认保护目录、访问权限、普通包提示和保留方式，列明各卷预算与无空间时退路。输入、参考旧端、故障副本、候选、回退根、保护点副本和证据根物理分开。禁止在真实用户目录、原证据或同步目录做升级。

| S 对照路径 | Git blob |
| --- | --- |
| `backend/app/local/runtime.py` | `96b604bc43948e21a361453e669c8a7b51229f22` |
| `backend/app/local/backup_snapshot.py` | `b1dc9850f4e585f3a24f6d7b179e5cfbf9c97ea6` |
| `backend/app/local/backup_validate.py` | `3d5f9a544b42242b15b48e6e3672e11d0009835c` |
| `backend/app/local/migrate.py` | `db3aae9e8b5c566c8c647e9c5b865bfb2d25f83e` |
| `backend/migrations_local/env.py` | `97c413ed1cafc4c4dfda603107a4383d5e5b5efc` |
| `backend/app/local/restore_recovery.py` | `eb7753ede47e63c7d9ce3484c6d73e83aac979ac` |
| `backend/app/local/restore_journal.py` | `fc9535fca6db8f535b5ff280e718dff68fb14141` |
| `backend/tests/local/test_d2_migration_safety.py` | `1835be092a7f4f1f89eeb85da0be9776a1379258` |
| `backend/tests/local/test_d2_runtime.py` | `3953dbbe867650105309d4a39d3d9139e97aea81` |
| `backend/tests/local/test_restore_crash_recovery.py` | `f1022b85ac08c335e39628e9e9d3204cf7430b24` |

## G1　准备可复核现场

1. 从 O 建一套含教学历史和三类资源的旧根 Q，保留已核原始普通完整点与口令完整点。另备无资源、仅历史图片、当前头、空库和不支持库。必要时核索引后复制旧合成样本，严禁覆盖首败。记录读端提交、原始头、全表摘要、单独业务摘要、资源清单和输入指纹。
2. 每次从干净关库的 Q 复制到不同空根。已提交 WAL 和占用按独立受控夹具另造，禁止热复制活动库。原 S 重跑 [M01–M05](../bootstrap/desktop-webdav-wd1-g1-evidence.md)。分别停在保护入口、提交前、提交后复核入口，保存实际头和调用序列。提交后失败副本再次启动，证明原路径跳过复核。
3. 用 O 在一处新根只拿原 SQLite 开库并试打包，在另一新根从原完整包恢复、冷开和再备份。把“能开库但缺图”与“完整可回退”固定为两条断言。用候选追加的升级前完整点重复后一条，不能借原素材目录。
4. 在空白运行表中列出每个故障对应的最后持久阶段、预期头、可用保护点、允许继续的操作、禁止的写入和提示。明确哪些只允许在独立受控进程执行。实测结论在执行后填写。

## G2　逐批实施

| 批 | 实施动作 | 核准下一批前的证据 |
| --- | --- | --- |
| 01 | 落 UP01、04、09 及门禁顺序回归，固定时钟和注入点 | 修复前确实能观察到缺独立完整点和跳过复核，能判明提交前后差别 |
| 02 | 在旧头路径冻结已验 SQLite，核权限和空间，枚举登记资源，按现有格式写包与源验证，独占发布 | 原库与包内摘要一致，旧端空根冷开和再备份通过。资源或空间异常时事务次数为零 |
| 03 | 将 intent、protected、migrating 和待复核、完成状态接入根锁及事务前后，绑定守卫和活动组 | 按真实头判断中断。持久化迁移意图早于事务。复核通过并持久后才准启动写入 |
| 04 | 完成重启处理、恢复日志协调、宿主受阻提示、关停和清理 | 首次失败、重启再失败、故障解除后再启分别可查。多份未决、错组与残缺证据均拒绝 |
| 05 | 整组回归和双根演练，核 LC 两入口及新旧矩阵 | UP01–16 按本轮版本逐项出表，未验单列，后续 WD1 重跑表保留空白 |

每批列触及路径、改前后对象、风险、首败、复验和撤出方案。同一副本不得反复改条件直至通过。

## G3　实跑次序

### 先做旧端冷恢复

- 在候选运行时记录保护包校验完成和迁移开始顺序。关库后核原清单、SQLite、包和保护记录。只将一份保护包送到未挂接原资源的空根，使用匹配原头的旧程序源码独立进程预览、确认、关闭并重开。核一条旧周计划历史、观察原图与衍生物、倾听图及其余全表摘要。重新备份并交另一个旧端根复读。
- 另取升级后的活动组副本与新包，由旧读端试开。失败后核其原档、文件及可启动性。旧端可能只报包无效，保留实得，不改写成新版目标文案。

### 再逐窗中断

| 窗口 | 取证点与重启预期 | 验收 |
| --- | --- | --- |
| 启动分流至双点就绪 | 记录占用、权限、WAL、空间和每次落盘。未就绪绝不能开迁移事务 | UP02–07 |
| 进入显式事务至 COMMIT 之前 | 观察守卫、最后成功语句和回滚。先在副本只读核头，再让候选按日志处理 | UP08 |
| COMMIT 返回至写待复核之前 | 保留 migrating 状态与已提交的目标头。全新进程必须先复核，不能再跑迁移或直接返回当前 | UP09 |
| 待复核至 verified 读回 | 分别中断、破坏保护和替换状态副本，观察复核失败及二次启动。成功后再改一条真实合成业务 | UP09–11 |
| 两种维护记录并存 | 复用原恢复中断组合，记录活动组归属与两类保护互不覆盖 | UP11–13 |

只在测试进程引入故障，不能修改运行环境全局时间或终止未知进程。记录守卫、复核、引擎开放、日历修复、周稿处理、提示同步与宿主启动顺序。原轮未执行的已提交 WAL、外进程占库和联接测试须单列。采用独立受控夹具，只允许明确的合成子进程和根内联接目标，不能整体关闭守卫。条件不具备则记受阻，不能算通过。

### 最后做两根交接和回退

A 和 B 从同一旧点分开修改，分别生成 OA、OB，旧读端各冷开。保留两端后由测试操作者选定 O★。先只升级 A，B 暂停写入。再升级 B，经预览、恢复保护及确认采用 NA。两端各做一笔新版独有编辑并独立保护，另开旧版空根分别回读 OA、OB 或 O★。列出两份独有编辑在哪里能找回。核无共同目标自动发布，验证 UP14–16。另行登记实机与教师未验。

### 套件与输出

沿用 LC 的受控 pytest 参数，每组独立 basetemp。`backend/tests/local/` 依次跑 test_d2_migration_safety、test_d2_runtime、test_migrations、test_backup_schema_ddl、新保护套件、test_backup_snapshot、test_restore_core、test_restore_crash_recovery、test_restore_portable_ai、test_backup_incremental 及 LC 新套件。`desktop/tests/` 跑 test_maintenance_lifecycle、test_maintenance_host、test_webdav_backup、test_backup_schedule_policy。以上文件均补 `.py`。列出收集、执行、跳过和故障实测，汇总不能代替逐点核查。

## G4　撤出与交接

提交候选版本、父／树／文件 blob、全部 E1–E4、各窗口最后阶段与真实头、旧端冷开证据、首败和复验、两机回退表与未验项。Codex 重取新根独立核冷恢复、提交缝隙、坏记录、恢复冲突及 LC 回归。

保护失败留原组。提交前失败先核回滚。已提交失败封闭写入并保全整组，不能撤回程序版本后让旧端直接开新库。按[回退步骤](desktop-pre-upgrade-protection.md)验证独立旧根。通过仅将实测版本、保护接口和必重跑用例交 [WD1 G0、G1](desktop-webdav-wd1-runbook.md)。不自动开迁移、提交源码、发布或启用自动上传。
