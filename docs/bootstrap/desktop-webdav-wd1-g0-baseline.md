# WD1 G0 来源、环境与拟改文件

2026-12-27，Windows 11 x64，构建 26300。主报告见 [G0、G1 结论](desktop-webdav-wd1-g0-g1-review.md)。时间以 Windows UTC+8 记录，G0 首次取数 13:55，原始事件另存 UTC 时间。运行单和执行提示词来自下表 G。仅作来源核查、外部合成验证和建议，不改代码、迁移或仓库文件，不创建实施分支。

## 提交身份

| 代号 | 引用 | 提交 | 树 |
| --- | --- | --- | --- |
| G | `docs` | `3a07e8582d9ab4ce84da652ddb0aa39d8fcef5b7` | `4d409ec20ab7b271215a47969a4674b7b56d711f` |
| S | `dev` | `706dd3a572d4b1acd4b60b6b9ed560d63d225af6` | `f73259729d8494e2cec4bac48ec824cffe62b676` |
| M | `main` | `b512c48c29862e89d3bae6ebd0745323f153b0d4` | `74329bcd3ccd6f87339cce8271b1d6a1689635c3` |
| N | `nightly` | `b512c48c29862e89d3bae6ebd0745323f153b0d4` | `74329bcd3ccd6f87339cce8271b1d6a1689635c3` |
| V | `v1.0.2` | `505051094fd878ccd34d48835631b3f65908cb6b` | `b568ba6571868375b1b0e0d7e96895db5ffad324` |
| O | `e4e3cda98b0d69048f89131956403251a1499143` | `e4e3cda98b0d69048f89131956403251a1499143` | `b9c8376b184120e579212389c9a8d1bc0382a21e` |

G、S、M、N 的远端头与本地一致。G 为 docs，S 为含 P1 的 dev，M 为 main，N 为 nightly。V 为本地发布标签 v1.0.2 对应提交，O 为引入 0030 的提交 `630d052` 的父提交，使用当时的真实 0029 读取与写入逻辑。O 不代表具体发布安装包。实施基准只用 S。隔离副本由提交导出，无 Git 写入。未启动原 OpenCode、Command Code 或其他业务写入者。

| 副本 | 文件数 | 导出清单 SHA-256 |
| --- | ---: | --- |
| S | 1233 | `5ce953b17e680ddebd1fedc2b6f49d6a59a985569866a123459dde0132ba54c3` |
| M | 1233 | `02b273ed606df334c7b449bea771d15ffe520bd900063abc3533a89d0f0a797c` |
| V | 1169 | `b96f9d90ec7957590395bfac6d7ae540a3879e2762e6a3e920fcd6d588592f44` |
| O | 1134 | `33a78b54b54ad43ece177f572bc2da0ec48cc738846a7d3af2c216d2813946b0` |

每个文件复读并对照导出 ZIP 的字节，S 清单与 WD0 一致。M、S、G 工作树干净。N 保有原有改动，未纳入本轮。仅检查相关工作树，其他历史工作树从 git worktree list 留存位置，不展开旧档案或并行工程。原始 worktrees.txt、refs.json、remote.txt、delta.txt 在隔离根。

### nightly 原有状态

~~~text
## nightly...origin/nightly
 M docs/tasks/current.md
?? .commandcode/
?? docs/adr/0007-unified-desktop-web-architecture.md
?? docs/bootstrap/unified-desktop-web-dependency-review.md
?? docs/specs/unified-desktop-web-acceptance.md
?? docs/specs/unified-desktop-web-architecture.md
?? docs/specs/unified-desktop-web-implementation.md
~~~

### main 到 dev 的 27 项差异

变化包含计划成功、备份路径、恢复保护及协作修复。迁移目录没有变更。未发现命名含 wd1、webdav、class、hack 的远端实施分支，相关活动树没有新增迁移，不能由此判断其他会话的本地工作。仍以班务 M2 接入前再次核对为准。

~~~text
M	backend/app/collaboration/start_over.py
M	backend/app/collaboration/weekly_plan_service.py
M	backend/app/local/backup_fs.py
M	backend/app/local/backup_snapshot.py
M	backend/app/local/collaboration_proxy.py
M	backend/app/local/library_proxy.py
M	backend/app/local/restore_service.py
M	backend/app/local/weekly_collaboration_export.py
M	backend/tests/collaboration/test_start_over.py
M	backend/tests/collaboration/test_weekly_plan_sync.py
M	backend/tests/local/test_backup_snapshot.py
M	backend/tests/local/test_library_collaboration_proxy.py
M	backend/tests/local/test_listening_backup.py
M	backend/tests/local/test_observation_export.py
M	backend/tests/local/test_restore_core.py
M	backend/tests/local/test_weekly_collaboration_export.py
M	backend/tests/local/test_weekly_collaboration_proxy.py
M	desktop/backup_chain.py
M	desktop/maintenance_host.py
M	desktop/tests/test_backup_chain.py
M	desktop/tests/test_update_u1.py
M	frontend/src/d1/d1.weekly-core.test.mjs
M	frontend/src/d1/d1.weekly-ui.test.mjs
M	frontend/src/d1/library-ui.test.mjs
M	frontend/src/d1/library.test.mjs
M	frontend/src/d1/library.ts
M	frontend/src/d1/weekly-collaboration.ts
~~~

## 环境与保护

- 四份源码实际 Alembic ScriptDirectory.get_heads 均为单头。O 为 `20261129_0029_local_collaboration_hint`，V、M、S 为 `20261201_0030_local_weekly_domain`。S 有 30 份迁移。未分配下一编号。
- Windows 标准 GIL CPython 3.14.10，pytest 9.2.0。复用已有受控解释器，各进程核对 48 个桌面依赖版本。没有安装、变更依赖或构建。Node v26.12.1。前端锁 101 项含根，原独立依赖目录的 68 个包核对内部锁版本、完整性声明和磁盘包声明版本，另外 32 个均属可选。主工作树已有 node_modules 的元数据有 24 项差异，未使用。前端实施前须重新冻结匹配环境。本轮未启动前端。
- 证据根 `%USERPROFILE%\wd1g`，驱动与运行目录在源码树外。每次新建根，路径解析、无覆盖检查，独立数据、凭据和临时目录，最小环境，`-I -B -X utf8`、`APP_DISABLE_DOTENV=1`。守卫自测分别拒绝外连、外部解析、子进程启动和越界写。回环 HTTPS 测试服务记录方法与对象。内存随机令牌替代 DPAPI，只有合成密钥。Nextcloud 使用 FakeNextcloud，AI 用固定候选，不请求真实服务。
- G0 回退点为未动的四份来源、独立初始包和未修改的源档案。失败另起新根。保存 runback 的夹具首败及全部旧链失败，未对原现场重试写入。G1 回退见主报告，自动迁移备份不能单独承担资源恢复。

| 锁文件 | S 的 SHA-256 |
| --- | --- |
| `backend/uv.lock` | `cc2ead5a7e01dcc6c934751b3063a4269e0ceedafc5d1c3e830e006c65ef9cfc` |
| `desktop/requirements-d1.lock.txt` | `60b49440ef8cbfcf552c1a30f66113108d4f077638d9c2811147c671e9f73e78` |
| `frontend/package-lock.json` | `d8077089e713270789f7f4f44176132c812d2c7baf208b5407f373d376da6726` |

## 开发前逐文件复核

这些是 S 的 Git blob，供后续比较。优先修复范围待另行授权，身份与事务方案仍待决定。只读依赖和业务覆盖复审只作核查，不能直接变成批量写入白名单。优先证明公共事务覆盖，再按漏项补具体服务。所有新增文件均为预定路径，现阶段没有 blob。由原 OpenCode 串行写入，Codex 逐批复核。班务共享迁移、模型、快照、恢复、宿主和状态展示文件，任一新头合入后须重新核查。

| 用途 | 路径 | S blob |
| --- | --- | --- |
| 优先复核旧链 | `backend/app/local/backup_incremental.py` | `f7827ea350464ae53828bf701e5ed6cb323b2ff4` |
| 优先复核旧链 | `backend/app/local/backup_snapshot.py` | `b1dc9850f4e585f3a24f6d7b179e5cfbf9c97ea6` |
| 优先复核旧链 | `backend/app/local/backup_validate.py` | `3d5f9a544b42242b15b48e6e3672e11d0009835c` |
| 身份与事务候选 | `backend/app/local/models.py` | `587ec8581e1afcd8314b45d0a90ef266b30f48bd` |
| 身份与事务候选 | `backend/app/local/tx.py` | `b012586b59fc8d0103b5c6123a43b93bfd71e04e` |
| 身份与事务候选 | `backend/app/local/runtime.py` | `96b604bc43948e21a361453e669c8a7b51229f22` |
| 身份与事务候选 | `backend/app/local/profile_service.py` | `4c627e75ddd6c711c3f81e376f1b3046406028b8` |
| 身份与事务候选 | `backend/app/local/reset_service.py` | `b58ab3cbe1cca661151954f9955f7204408dc49b` |
| 身份与事务候选 | `backend/app/local/backup_barrier.py` | `2f7dd0c3e3e770e8fd203300bcc0d6369e09f8ab` |
| 身份与事务候选 | `backend/app/local/restore_service.py` | `c4c93f9a2f9e91a7d12f9a5d2ee0fc6fe9d19881` |
| 宿主候选 | `desktop/maintenance_host.py` | `9d8d29fb9a4875cf5e6ff58cab339161c9c11d9d` |
| 宿主候选 | `desktop/backup_chain.py` | `eb71ae1107e5e57dc6d8c91039519299ac91f606` |
| 宿主候选 | `desktop/d1_main.py` | `ed7d23cf93994f236008f1a46e28d1d1252525d9` |
| 宿主候选 | `desktop/d1_host_api.py` | `6ce92a3fca74328db5bde4b6f3d5718ed7400cf8` |
| 只读显示候选 | `frontend/src/d1/backupMaintenance.ts` | `69c34ccf1469216926bdf22c72613ca8123fac20` |
| 只读显示候选 | `frontend/src/d1/bridge.ts` | `83c0dbffc70e5ab403b6d779f77485e4b5c70389` |
| 只读显示候选 | `frontend/src/d1/views/BackupRestorePanel.vue` | `6b67a6b6434fe791e053cfde8bd22ef55886110f` |
| 回归候选 | `backend/tests/local/test_backup_incremental.py` | `403115ca126ae28d8d7600285b8b1eaa83760518` |
| 回归候选 | `backend/tests/local/test_backup_schema_ddl.py` | `202f8a81a916416b162ebf7212cbafeec6d9b686` |
| 回归候选 | `backend/tests/local/test_restore_core.py` | `4e6264873831eb9a8da6b6647228212a4bc5ea18` |
| 回归候选 | `backend/tests/local/test_d2_migration_safety.py` | `1835be092a7f4f1f89eeb85da0be9776a1379258` |
| 回归候选 | `backend/tests/local/test_backup_snapshot.py` | `132b4e9c732c6228b5dfca8a30574ae83ff6e66c` |
| 回归候选 | `desktop/tests/test_backup_chain.py` | `54c8003b3233aea9fc79dc69131bea59ab0d3af1` |
| 回归候选 | `desktop/tests/test_maintenance_host.py` | `63a295b348b7657c63392380ab6fc4c3ae548b96` |
| 回归候选 | `desktop/tests/test_d1_maintenance_api.py` | `b2aca5380cad237c24fafa4f3cce7dbcf593834d` |
| 回归候选 | `desktop/tests/test_weekly_backup_roundtrip.py` | `31949aefae6e4092adcd87a6c411b0eab6459411` |
| 回归候选 | `frontend/src/d1/d1.backup-integration.test.mjs` | `af7aaff7c058fb78b00a630d6e554ebb586c4a6c` |
| 回归候选 | `frontend/src/d1/d1.backup-ui.test.mjs` | `91edfd6f8fa178d0c40250fb9b3f69e5d4edbf3a` |
| 依赖只读 | `backend/migrations_local/env.py` | `97c413ed1cafc4c4dfda603107a4383d5e5b5efc` |
| 依赖只读 | `backend/migrations_local/versions/20261201_0030_local_weekly_domain.py` | `5a8e474f56eb84c9d994d1ec1459f26b820d2027` |
| 依赖只读 | `backend/app/local/migrate.py` | `db3aae9e8b5c566c8c647e9c5b865bfb2d25f83e` |
| 依赖只读 | `backend/app/local/sqlite.py` | `ed7a4b93fab7de14f4053f066cb522f9f37e4411` |
| 依赖只读 | `backend/app/local/d1_digest.py` | `fa700fd62651bad02d07b066f49005a76d57ab13` |
| 依赖只读 | `backend/app/local/restore_group.py` | `90e9b5075a98f512b57c2f3281e91942ad0d877c` |
| 依赖只读 | `desktop/webdav_backup.py` | `4bd4e6266c435054d871f02e939b35e3e17a446f` |
| 依赖只读 | `desktop/webdav_credentials.py` | `3db276ed3d9ab369682456a20c64c1d311411634` |
| 业务覆盖复审 | `backend/app/local/ai_adoption.py` | `beb83948d4eed50ae39569f301a5021ed0640ecd` |
| 业务覆盖复审 | `backend/app/local/ai_config_service.py` | `5153b52ebe4fed9a2ac369aa9808875f246f58b1` |
| 业务覆盖复审 | `backend/app/local/ai_portable_backup.py` | `7b21d47c99dcdf002cd3fca71b91d69623a5c403` |
| 业务覆盖复审 | `backend/app/local/ai_task_service.py` | `890fc7c6b7861e32b5c8bc4098443d0db29b0682` |
| 业务覆盖复审 | `backend/app/local/appearance_service.py` | `6827a4b485d6cdf72872ce456c6af68e3bec2d7c` |
| 业务覆盖复审 | `backend/app/local/calendar_repair.py` | `80dac1f2a11c544a29d712b54e52cb22a6b5139b` |
| 业务覆盖复审 | `backend/app/local/collaboration_hint.py` | `036b7f0ca0715b7adf4ca5fdaa886c6da606524d` |
| 业务覆盖复审 | `backend/app/local/config_ai_service.py` | `46d99ed7836291fa35317c2c7e82d9da2636ce18` |
| 业务覆盖复审 | `backend/app/local/config_service.py` | `4a7f14391a136020472317069aca291cd9e41cc6` |
| 业务覆盖复审 | `backend/app/local/curriculum_history.py` | `7e8a294f8c2b0cc36e8eab00488741feeb728e0e` |
| 业务覆盖复审 | `backend/app/local/curriculum_service.py` | `c6492a9a01ed27104818ff0cf65711471bec29d6` |
| 业务覆盖复审 | `backend/app/local/daily_plan_history_service.py` | `ee375234260ac2a1811b1615963c8f17e48561c2` |
| 业务覆盖复审 | `backend/app/local/daily_plan_service.py` | `acb16a5331fb6523317ab14206536a2d17d223d1` |
| 业务覆盖复审 | `backend/app/local/desktop_preferences_api.py` | `b520bec5da5dc6eecbe3ce444cdf07304da4d2dc` |
| 业务覆盖复审 | `backend/app/local/feedback.py` | `0b880b6c0f32b1991b2092db2216c8bdbcb6d3fc` |
| 业务覆盖复审 | `backend/app/local/feedback_history.py` | `967135531a3770b7ca22fe9f697fa20cf7b5b72a` |
| 业务覆盖复审 | `backend/app/local/listening_ai_adoption.py` | `cc37b11ecde684af3c2341e354678da01ad9d0db` |
| 业务覆盖复审 | `backend/app/local/listening_ai_service.py` | `8c378060a41df8765eb61deeb11e0b82b60ac192` |
| 业务覆盖复审 | `backend/app/local/listening_assets.py` | `f9fd5992bdf57384e4e409cdc2f0f8b426e5d01a` |
| 业务覆盖复审 | `backend/app/local/listening_batch_assets.py` | `f3283d97fabeec0a215389fae244775cfd9d8fd7` |
| 业务覆盖复审 | `backend/app/local/listening_history.py` | `756c7bfe77f5016531188dd96167a0a9d97d6d09` |
| 业务覆盖复审 | `backend/app/local/listening_service.py` | `3925684708d1833cdc3ec3b7d1e11c980054c643` |
| 业务覆盖复审 | `backend/app/local/observation_ai_service.py` | `c69e83067f2cab9b546c2d99af6fac1a27d4d4b4` |
| 业务覆盖复审 | `backend/app/local/observation_assets.py` | `d6a5b8d4c9bfbd40507f4ebf980f860b3975d1b4` |
| 业务覆盖复审 | `backend/app/local/observation_export_service.py` | `b350643b9f603199ff9b6890d8db372bcd5f1bf0` |
| 业务覆盖复审 | `backend/app/local/observation_history_service.py` | `357743dc46eb376902bc0784f5197c25f581292e` |
| 业务覆盖复审 | `backend/app/local/observation_service.py` | `dcb557b0d271d70af3a8cdbeaa44c93629835791` |
| 业务覆盖复审 | `backend/app/local/prompt_bundles.py` | `7d698e087b76ccb389f95f18d73158122f6e6e5d` |
| 业务覆盖复审 | `backend/app/local/prompt_service.py` | `7db787d2d5541fd5e45701c300534cf3ddc60359` |
| 业务覆盖复审 | `backend/app/local/todo_repository.py` | `2f329c6b694fca627545cf933df7304c5987067f` |
| 业务覆盖复审 | `backend/app/local/todo_service.py` | `820248ec5d091ead153cc191aeb93cc82682c770` |
| 业务覆盖复审 | `backend/app/local/todo_sync_service.py` | `e36335f0b8a1b9322e5c813b337c2631acd95809` |
| 业务覆盖复审 | `backend/app/local/weekly_activity_domain_service.py` | `478c66a1d8f174c95f573372d03e6aa27dc11b2a` |
| 业务覆盖复审 | `backend/app/local/weekly_ai_adoption.py` | `c167080c81ba79adf03ad3fc8ddc7b6e7dece137` |
| 业务覆盖复审 | `backend/app/local/weekly_ai_service.py` | `a4746c623d87029a986e97eb655526775263b490` |
| 业务覆盖复审 | `backend/app/local/weekly_plan_export_service.py` | `0bffbaefadc7748c0d623f80c8efdd21f9548598` |
| 业务覆盖复审 | `backend/app/local/weekly_plan_operations.py` | `a86d2d6665e41a92b20d1c81609f1493b3230114` |
| 业务覆盖复审 | `backend/app/local/weekly_plan_service.py` | `a38ccac76a86cd822ddb77bc225c7bfecc0a9260` |
| 新文件提案 | `backend/tests/local/test_backup_cross_revision.py` | 未创建 |
| 新文件提案 | `desktop/tests/test_webdav_legacy_restore.py` | 未创建 |
| 新文件提案 | `backend/app/local/continuity.py` | 未创建 |
| 新文件提案 | `desktop/continuity_store.py` | 未创建 |
| 新文件提案 | `backend/tests/local/test_continuity.py` | 未创建 |
| 新文件提案 | `desktop/tests/test_continuity_store.py` | 未创建 |
| 新文件提案 | `frontend/src/d1/d1.backup-continuity.test.mjs` | 未创建 |

迁移仅预留职责，不抢号。若批准在库中保存谱系和事务序号，落点为 `backend/migrations_local/versions/<实际日期>_<下一单头编号>_local_continuity.py`。本轮既未选定 revision，也未改任何历史迁移。实施者在新基线先报完整文件名、父头与回退点。新文件和复审候选需按批核准。
