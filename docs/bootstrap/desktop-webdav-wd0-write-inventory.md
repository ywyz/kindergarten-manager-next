# WD0 本机业务写入清单

2026-12-27 · [复现报告与环境](desktop-webdav-wd0-review.md) · [WD1 运行单](../specs/desktop-webdav-wd1-runbook.md) · [验收 1.1–1.6](../specs/desktop-webdav-continuity-acceptance.md)

## 核查口径

范围为 `dev@706dd3a572d4b1acd4b60b6b9ed560d63d225af6` Windows D1 本机档案。教师操作、自动保存、后台提交、恢复和配置都计入入口。纯服务器数据按本机接口边界列出。未把旧 D0、合成驱动、容量验证、在线服务库、未落地班务算作本机业务。此表记录实际入口及拟采用的 WD1 计数规则，不代表它们已有变化序号或逐项动态通过。

| 对照 | 结果 |
| --- | --- |
| `backend/app/local/app.py:144,366–391` | 用两个新 LocalRuntime 实例分别固定可选 Nextcloud 组件存在、缺席，读取 create_local_app 的 OpenAPI。默认全功能口径，安装限制仍按实际发行配置。缺席 193 条路径、219 个方法，存在 200 条路径、226 个方法，差集为 7 个待办同步接口 |
| 路由与调用 | 对照装饰器、方法、路径、operationId、函数及源码行，226 项一一匹配。GET 113、POST 95、PATCH 10、PUT 4、DELETE 4。列表中的编号按路径，同一路径的不同方法分别判断。按 HTTP 方法直接计数会错 |
| 提交端 | 对本机 Python 源码做 AST 扫描并查 SQL、仓储、后台、资源文件和桌面桥。43 文件，137 个函数或模块作用域命中写候选，含 132 处显式 commit 调用。包含包装转发、无变化提交与失败分支。另查上下文提交，不能把 132 当成业务操作数 |
| 权威数据 | 实际合成库 sqlite_master 73 表，LocalBase 68 表，另有迁移版本、协作提示、桌面偏好及两张重置表。完整包复制数据库并单独收取登记资源。逐表与下方清单无差集 |
| 前端与宿主 | 核对 `frontend/src/d1` 编辑器、API 客户端、待办同步、备份页面及 `desktop/d1_host_api.py` 48 个公开方法。另查宿主启动、重开、调度、外部文件与生命周期。图谱为 12 月 19 日旧索引，调度与快照已变化，行号均取实际 S 源码 |
| 可追溯 | WD0 根下 `runmap`、`runbase`、`scan.py` 和 `index.json`。后者为初筛，人工复查补入 181 兑换成功后的本机提示写入（collaboration_proxy.py:1936–1945），从远改为混。初筛文件 SHA-256 为 `02585b1d083d6da06f52fe6d5087e8e4d16539d386e14d4e3bfc8649796b6636`。新增路由、SQL、资源或表时重新盘点，禁止沿用旧计数证明覆盖 |

### 如何使用

先按下面的业务组找到路径编号，再查文末的入口方法和提交点。WD1 每项需补充触发用例、实际事务、前后值、快照内容、失败回滚、冷开及结论。当前分类按写入结果，条件不明须保留“待核对”。

- **业 39**　可直接产生教师资料、版本或个人设置。仅有效变更推进。重开已有计划、请求重放、无变化回执不推进。
- **任 22**　创建或控制可持久化任务。核实提交的任务、输入、候选与最终结果。后台同样适用。进度轮询和请求本身不推进。
- **混 11**　配置、同意、账号、设备、反馈、同步等混合路径。按下列实际业务投影判断，不能整条放行或忽略。
- **代 2**　建档、清空属身份边界，另查桌面恢复。**辅 26**　预览、令牌、导出和辅助查询，即便产生技术记录也不单独推进。**远 13**　服务端操作，在本机另行落地时按对应本机写判断。**读 113**　读接口只观察，伴随的独立修复、同步、补种须按各自事务判断。

## 逐业务组核查

| 编号与触发面 | 实际写入和判定 | 必做反例 |
| --- | --- | --- |
| 004–010，SetupView、SettingsView | profile_service.initialize 建档。config_service.apply 分 profile、current_class、term_create、term_update、class_games、calendar_override。包括升班、表头、学期更名和园历修订。005 进入 reset_service | 初始化重放、仅预览、无变化的回执、清空中断和清空后同名重建 |
| 011–027、052，设置、个人提示词、主题与桌面偏好 | 班级游戏生成任务与采纳后应用分开。appearance_service 独立 ui_theme_version。桌面偏好用 SQL UPSERT。提示词手改、接受、拒绝、适配有独立事务。AI 配置区分可恢复设置、设备授权和可选随包密钥 | 相同主题仍有 commit。仅更新检查、仅换设备密钥或仅自动刷新内置包不可冒充教学修改 |
| 028–039、050–051，任务中心、定向修订、反馈 | 取消、恢复、重试进 ai_task_service。定向生成可形成候选，写回正文再按各自编辑器提交。反馈意图、确认、未知及回复分别查 feedback 与 feedback_history | 反馈已有业务历史按可见内容判，查询、回执时间戳和诊断不算。未知请求不得为对账自动重发 |
| 040–049，CurriculumEditorView | 首次、继续、另存、历史内容或候选回填最终看 049 save_record，版本随同一事务写。043 另建 AI 任务 | 无独立采用、删除或历史恢复写接口。预览 Word、只看历史、回填未保存均不计正文提交 |
| 053–064，todos、todoSyncRunner | create、update、batch、delete、unarchive 经 todo_service → todo_repository。勾选、归档按实际行变化。手动同步和后台工作线程经 todo_sync_service，可多次独立提交本机待办 | 批处理单事务一次。禁止按同步整批只记一次。纯远端写、游标、ETag、重连与凭据不计本机待办修改 |
| 065–078，EditorView、editorAutoSave、history | create_or_open 新建、save 手改或自动保存、活动来源、restore 新增版本、adopt 采用与来源证明。离开前保存及撤销后再保存沿同一写口 | 打开已有、选历史、预览、未落地撤销、旧版本冲突不增。没有日计划 DELETE |
| 079–103，ObservationEditorView、observation-photos | 创建、保存草稿与版本、历史恢复、AI 采用。照片导入、说明、移除、排序、保存时替换引用，原件及衍生图共同核。091 有预览记录 | 预览令牌、只读图、顺序未变、陈旧 revision 和导入中断。移除当前引用后历史仍须可读 |
| 113–136，ListeningEditorView、listening | 建记录、改姓名、分领域保存、评价选择、照片组导入与替换、整批、重排、旋转、删除、候选采用和留史 | 分组替换与批写看事务边界。没有单独的历史恢复或整记录 DELETE。读取旋转信息、模板及版本不推进 |
| 144–169，WeeklyPlanEditorView、weekly-editor | 新建、草稿自动或手动保存、来源刷新、确认、活动领域请求与结果、游戏／栏目／材料任务、候选采用。确认和来源即使正文相似也要核对是否新增业务版本 | 创建预览、重复打开、刷新预览、确认预览、采用预览、无新增版本的重放、只读确认历史。无整周删除或历史恢复写接口 |
| 078、104–112、137–143、170–177、200，Word 和打印 | 日与审议 Word、倾听生成／固定／释放、观察和周计划导出快照、令牌、重试及交付结果均为辅助动作。观察和周计划可实际 commit | 仅导出全程不增。若先触发保存或周确认，只计那次业务事务。保护导出中间文件的原生命周期 |
| 178–200，collaboration、weekly-collaboration、library | 连接或兑换后成功关联教师，均可经 _remember_link 写 collaboration_hint。选退班、升班、共享周稿保存确认、游戏配置、园本库发布编辑自动分享撤回属远端。带入本机后核 009、067、147、151、153 等实际提交 | 远端变化不等于本机已保存或已备份。承接协作内容的本机来源及覆盖修改不能漏计 |

### 不经页面保存的入口

1. `runtime.prepare`、重开和升级。`calendar_repair.repair_current_calendars` 会提交园历修订，按可恢复内容判断。`prompt_bundles` 的缺失补种、随内置默认升版、回退以及个人版本迁移须区分。`_invalidate_weekly_attempts` 只处理技术状态。新增业务修复不得被“启动只读”掩盖。
2. `ai_executor` 经 `ai_task_service` 领取、派发、结束、暂停、失败、未知、重试等待、关闭撤权、启动恢复。`finalize_success` 可同时写候选、观察评审信息或 `commit_candidate_domain`。输入、教师可续任务、候选及决定持久化要计。只有租约、重试计时、诊断、授权清理不计。每次真实业务提交独立核，禁止按一次用户点击合并。
3. `todo_api._schedule_todo_sync` → `schedule_background_sync` → `_background_worker` → `run_sync / _run_engine`，包括丢失创建结果认领、拉入新条目、编辑与完成。按每次 commit 中本机业务变化认定，无本地变化时不计。
4. `feedback_submit` 在 581、633、654 行分别使用 `with session.begin()`，上下文正常退出可提交。`collaboration_hint.record_hint` 直接用 sqlite3。`desktop_preferences_api` 有模块级 SQL。仓储包装、原生连接、批量 SQL、flush 后提交和异常回滚均要覆盖。
5. `reset_service` 的 pending、远程确认与最终清空分段处理。`restore_service` 的 prepare、install、reopen、recover、授权清理、待办授权复位、可选 AI 重新封装属于整档切换。`backup_snapshot` 的隔离副本、保护包及旧包升级不能给活动档平白增加编辑，切换必须换代并重建基准。
6. `backup_validate.iter_registered_resources:6006` 从观察原件、观察衍生物、倾听原件取资源。文件暂存和原子移入并非业务完成，必须与引用、历史和摘要一起核。失败孤儿、界面缓存、外部 Word、日志、暂存、设备凭据不作为独立业务修改。不存在班务写入，本机引入 M2 时另补资源、表和迁移联验。

## 按表核对快照语义

每个名字省略统一前缀 local_，下列 73 名各出现一次。物理随包与是否单独推进变化是两个判断。下列为 WD1 实施建议，遇到未确定的持久内容按待核对处理。

| 类别 | 表名 | 判断依据 |
| --- | --- | --- |
| 档案与配置 | `profile`、`classes`、`settings`、`class_game_heads`、`class_game_revisions`、`terms`、`term_name_changes`、`calendar_days`、`calendar_revisions`、`desktop_preferences` | 配置值、偏好和可追溯的有效修订 |
| 日 | `daily_plans`、`daily_plan_contents`、`daily_plan_activity_sources`、`daily_plan_ai_provenance`、`daily_plan_restores` | 正文、来源及还原后版本同事务一次 |
| 周 | `weekly_plans`、`weekly_plan_contents`、`weekly_plan_confirmations`、`weekly_plan_ai_adoption`、`activity_domain_judgement` | 草稿、来源、确认、采用或持久领域结果 |
| 观察 | `observation_records`、`observation_drafts`、`observation_versions`、`observation_restores`、`observation_assets`、`observation_asset_derivatives`、`observation_draft_photos`、`observation_version_photos`、`observation_ai_input_photos`、`observation_ai_provenance` | 受管资源、草稿、历史、候选依赖和引用。变化须随最终事务 |
| 倾听 | `listening_records`、`listening_record_versions`、`listening_domains`、`listening_evaluation_choices`、`listening_assets`、`listening_photo_groups`、`listening_ai_adoption` | 版本、领域、评价及资源组 |
| 审议、待办、反馈 | `curriculum_deliberations`、`curriculum_deliberation_versions`、`todos`、`feedback_history` | 逐条可恢复内容。反馈传输元数据另判 |
| 持久任务 | `ai_inputs`、`ai_tasks`、`ai_candidates`、`ai_executions`、`ai_attempts` | 计入可续输入、任务状态语义、结果和候选，排除纯调度及流量指标 |
| 个性化和 AI | `personal_prompt_heads`、`personal_prompt_versions`、`prompt_bundles`、`ai_state`、`ai_config_versions`、`ai_credentials` | 个人值、可恢复选择与版本要计。内置缓存和设备密文不独立推进，密钥能否携带按加密及显式选择另报 |
| 外部连接 | `todo_sync_settings`、`todo_sync_links`、`collaboration_hint` | 区分可恢复设置与设备授权、链接状态。只有链接、目标标识或心跳更新不计。恢复后不可自动授权 |
| 技术回执 | `operation_records`、`config_operations`、`ai_operations`、`weekly_plan_operations`、`observation_operations`、`listening_operations`、`todo_operations`、`todo_sync_operations`、`observation_restore_previews` | 去重、审计、预览不得单独推进 |
| 导出 | `observation_export_tokens`、`observation_export_snapshots`、`observation_export_attempts`、`weekly_export_tokens`、`weekly_export_snapshots`、`weekly_export_attempts` | 仅生成、重试、回报、清理不计 |
| 维护 | `alembic_version`、`reset_pending`、`reset_receipts` | 迁移版本不衡量修改。清空完成由代次规则处理 |

## 桌面桥全表

`desktop/d1_host_api.py` 中方法名后为定义行。确认恢复是整档写入口，备份属于覆盖记账，保存导出可间接调用回执。其余以设备状态、检查和访问为主，关闭时仍须核对编辑器保存与任务收尾。

| 路径 | 公开方法 |
| --- | --- |
| 启动与状态 | `page_business_ready@1754`、`get_startup_maintenance_state@1822` |
| 本机备份、校验、确认切换与查询取消 | `choose_backup_target@1836`、`choose_restore_source@1859`、`start_backup@1887`、`start_restore_verify@1907`、`confirm_restore@1924`、`query_maintenance@1942`、`cancel_maintenance@1951` |
| 远端、目录、计划和传输 | `webdav_get_config@1966`、`save_webdav_config@1978`、`webdav_list_versions@2000`、`nextcloud_get_config@2018`、`save_nextcloud_config@2027`、`nextcloud_list_versions@2049`、`start_nextcloud_backup@2066`、`start_nextcloud_download@2090`、`start_webdav_backup@2113`、`get_backup_schedule@2138`、`set_backup_schedule@2161`、`choose_backup_schedule_folder@2178`、`start_webdav_download@2218`、`release_webdav_selection@2240` |
| 界面与离开保护 | `get_ui_state@2264`、`set_ui_state@2272`、`get_bootstrap@2315`、`page_ready@2347`、`set_page_busy@2405` |
| 版本、安装与缓存 | `get_app_identity@2590`、`check_for_update@2595`、`set_update_channel@2609`、`start_update_download@2631`、`cancel_update_download@2658`、`install_update@2666`、`get_update_state@2702`、`get_update_storage_stats@2783`、`cleanup_update_storage@2787` |
| 关闭握手 | `complete_close@2792`、`get_close_state@2809` |
| Word、导出回执与核对 | `save_docx@2819`、`get_save_result@3011`、`save_observation_export@3051`、`get_observation_export_result@3150`、`reconcile_observation_export_result@3191`、`save_listening_export@3491`、`get_listening_export_result@3590`、`save_weekly_export@4006`、`get_weekly_export_result@4405` |

## 事务和写入定位表

均位于 `backend/app/local/`。方法名后为起始行，箭头指函数内显式 commit 行。表中 global@1 为模块作用域，桌面偏好 UPSERT 在第 67 行。没有箭头的候选含语句定义、辅助写、加锁、外层提交或上下文提交，不能由此推断独立事务。最后以落盘前后值判别。

| 文件 | 候选位置 |
| --- | --- |
| `ai_adoption.py` | `adopt@772` → 1059 |
| `ai_config_service.py` | `patch_config@659` → 890,968<br>`_store_receipt_and_audit@975`<br>`clear_secret@1025` → 1152,1210 |
| `ai_portable_backup.py` | `restore_section@309` → 404 |
| `ai_task_service.py` | `_cleanup_credentials@943`<br>`_store_receipt@991`<br>`create_task@1419` → 1680<br>`create_curriculum_task@1771` → 1920<br>`create_directional_revision_task@1952` → 2090<br>`cancel_task@2267` → 2385<br>`_requeue@2529` → 2567<br>`resume_task@2701`<br>`retry_task@2769`<br>`_pick_candidate@3469` → 3523,3527,3538,3542,3547,3553,3559,3563,3593,3597,3603,3607,3631<br>`_apply_pause_for_pick@3832` → 3858<br>`claim_next@3866` → 3897,3913,3969,4031<br>`commit_dispatch_mark@4105` → 4120,4126,4135<br>`finalize_success@4400` → 4694<br>`_end_paused@4824` → 4841<br>`_end_unknown@4848` → 4863<br>`_end_failed@4870` → 4888<br>`_retry_wait@4895` → 4923<br>`revoke_all_for_close@4930` → 4987<br>`recover_on_start@4994` → 5037 |
| `appearance_service.py` | `update_appearance@57` → 81 |
| `calendar_repair.py` | `_append_calendar_revision@57`<br>`repair_current_calendars@202` → 264 |
| `collaboration_hint.py` | `record_hint@53` → 81 |
| `config_ai_service.py` | `create_task@180` → 330 |
| `config_service.py` | `_store_receipt@1436`<br>`_record_operation@1458`<br>`apply@1553` → 1643,1655<br>`_apply_change@1662`<br>`_insert_revision@1842` |
| `curriculum_history.py` | `record_initial_version_no_tx@86`<br>`append_save_no_tx@104` |
| `curriculum_service.py` | `save_record@157` → 215,274 |
| `daily_plan_history_service.py` | `restore@461` → 633 |
| `daily_plan_service.py` | `_insert_activity_sources@230`<br>`create_or_open@576` → 723<br>`save@740` → 883<br>`_record_operation@890` |
| `desktop_preferences_api.py` | `global@1`<br>`put_desktop_preferences@177` → 190 |
| `feedback.py` | `feedback_submit@537` |
| `feedback_history.py` | `freeze_intent@103`<br>`mark_confirmed@144`<br>`mark_result_unknown@163`<br>`refresh_reply@351` → 439 |
| `listening_ai_adoption.py` | `adopt@650` → 1004 |
| `listening_ai_service.py` | `create_task@190` → 395 |
| `listening_assets.py` | `_import_group_photo_impl@292` → 471<br>`remove_group_photo@484` → 586<br>`reorder_groups@599` → 720<br>`rotate_group_photo@781` → 900 |
| `listening_batch_assets.py` | `_import_batch_impl@395` → 614 |
| `listening_history.py` | `record_initial_version_no_tx@86`<br>`append_save_no_tx@107` |
| `listening_service.py` | `_operation@270`<br>`_audit@296`<br>`_retain_history_no_tx@332`<br>`create_record@679` → 837<br>`patch_record_name@975` → 1066<br>`save_domain@1178` → 1329 |
| `observation_ai_service.py` | `create_observation_task@785` → 1011<br>`store_candidate_review_metadata@1503`<br>`adopt@2018` → 2337 |
| `observation_assets.py` | `_operation@264`<br>`_import_asset_impl@1257` → 1479<br>`reorder_photos@1531` → 1606,1652<br>`set_caption@1665` → 1729,1761<br>`remove_photo@1774` → 1875 |
| `observation_export_service.py` | `_cleanup_expired_snapshots@287` → 405<br>`_audit_export@476`<br>`prepare_export@1214` → 1328<br>`preview_export@1338` → 1448<br>`create_export@1658` → 1831<br>`start_attempt@2018` → 2094<br>`finish_attempt@2188` → 2269 |
| `observation_history_service.py` | `preview_restore@448` → 577<br>`restore_observation@640` → 925 |
| `observation_service.py` | `_operation@276`<br>`_audit@302`<br>`_replace_draft_photos@425`<br>`_create_version@448`<br>`create_observation@743` → 867<br>`save_observation@1071` → 1209 |
| `profile_service.py` | `initialize@238` → 272<br>`_create_initialized@280` |
| `prompt_bundles.py` | `_ensure_missing_observation_prompt_seeds@2393`<br>`_auto_advance_default_only@2494`<br>`revert_default_only_to_builtin@2575` → 2683<br>`_migrate_same_shape_personal_prompt@2690`<br>`sync_prompt_bundles@2764` → 2960 |
| `prompt_service.py` | `_store_receipt@321`<br>`_new_version@358`<br>`save_prompt@470` → 562<br>`accept_default@581` → 679<br>`reject_default@686` → 768<br>`adapt_prompt@775` → 878 |
| `reset_service.py` | `_remember_pending_reset@292` → 314<br>`reset_teacher_data@317` → 528 |
| `restore_service.py` | `_apply_todo_sync_consent_reset@230` → 277,279<br>`_apply_auth_cleanup@285` → 301,303 |
| `runtime.py` | `_invalidate_weekly_attempts@1009` → 1016 |
| `todo_repository.py` | `begin_write@87`<br>`commit@90` → 91<br>`insert_todo@104`<br>`update_todo@119`<br>`delete_todo@128`<br>`insert_operation@135` |
| `todo_service.py` | `_commit@44` → 47 |
| `todo_sync_service.py` | `_insert_receipt@303`<br>`connect_account@329` → 424<br>`select_list@469` → 544<br>`disable@551` → 593<br>`_adopt_lost_create@635` → 683,701<br>`_run_engine@744` → 898,919,925,944,949,969,989,1005,1021,1076,1114,1140,1202,1207<br>`_persist_result@1262` → 1267,1272<br>`run_sync@1278` → 1303 |
| `tx.py` | `begin_immediate@33` |
| `weekly_activity_domain_service.py` | `_store_domain@59`<br>`request_domain@268` → 408 |
| `weekly_ai_adoption.py` | `adopt@634` → 843 |
| `weekly_ai_service.py` | `create_weekly_tasks@280` → 530 |
| `weekly_plan_export_service.py` | `create_export@1474` → 1654<br>`start_attempt@1811` → 1907<br>`finish_attempt@1942` → 2063<br>`retry_export@2070` → 2255 |
| `weekly_plan_operations.py` | `store_receipt@305`<br>`invalidate_in_progress@340` |
| `weekly_plan_service.py` | `_insert_content@600`<br>`create_or_open@843` → 924,976,1045<br>`save_draft@1217` → 1318<br>`refresh_sources@1379` → 1470<br>`confirm@1693` → 1927,1974 |

## 本机 API 全表

`backend/app/local/` 相对文件。类别见上文，读接口也列入负例核对。编号 058–064 仅在选装组件时挂载。

| 路径号 | 类 | 方法和路径 | 文件、行与函数 |
| --- | --- | --- | --- |
| 001 | 读 | `GET /api/local/health` | `app.py:340 health` |
| 002 | 读 | `GET /api/local/components` | `api.py:173 get_components` |
| 003 | 读 | `GET /api/local/context` | `api.py:195 get_context` |
| 004 | 代 | `POST /api/local/initialize` | `api.py:208 initialize` |
| 005 | 代 | `POST /api/local/reset-self` | `api.py:244 reset_self` |
| 006 | 读 | `GET /api/local/calendar` | `api.py:279 get_calendar` |
| 007 | 读 | `GET /api/local/terms/{term_id}/daily-plans` | `api.py:305 list_term_daily_plans` |
| 008 | 辅 | `POST /api/local/config/preview` | `api.py:323 config_preview` |
| 009 | 业 | `POST /api/local/config/apply` | `api.py:336 config_apply` |
| 010 | 读 | `GET /api/local/config/operations/{request_id}` | `api.py:353 config_operation` |
| 011 | 读 | `GET /api/local/config/class-games` | `api.py:362 config_class_games_read` |
| 012 | 任 | `POST /api/local/config/class-games/ai-tasks` | `api.py:374 create_config_ai_task` |
| 013 | 读 | `GET /api/local/config/class-games/ai-tasks/latest` | `api.py:407 get_latest_config_ai_task` |
| 014 | 读 | `GET /api/local/config/class-games/ai-tasks/{task_id}` | `api.py:418 get_config_ai_task` |
| 015 | 读 | `GET /api/local/config/class-games/ai-candidates/{candidate_id}` | `api.py:430 get_config_ai_candidate` |
| 016 | 读 | `GET /api/local/appearance` | `api.py:444 appearance_get` |
| 016 | 业 | `PATCH /api/local/appearance` | `api.py:450 appearance_patch` |
| 017 | 读 | `GET /api/local/ai/config` | `api.py:468 ai_config_get` |
| 017 | 混 | `PATCH /api/local/ai/config` | `api.py:479 ai_config_patch` |
| 018 | 混 | `POST /api/local/ai/config/clear-secret` | `api.py:500 ai_config_clear_secret` |
| 019 | 读 | `GET /api/local/ai/operations/{request_id}` | `api.py:517 ai_operations_get` |
| 020 | 读 | `GET /api/local/ai/prompt-package` | `api.py:558 ai_prompt_package_status` |
| 021 | 混 | `POST /api/local/ai/prompt-package/check` | `api.py:565 ai_prompt_package_check` |
| 022 | 读 | `GET /api/local/ai/prompts` | `api.py:573 ai_prompts_list` |
| 023 | 读 | `GET /api/local/ai/prompts/{task_type}/defaults/{contract_version}/{default_revision}` | `api.py:593 ai_prompt_default` |
| 024 | 读 | `GET /api/local/ai/prompts/{task_type}` | `api.py:612 ai_prompt_get` |
| 024 | 业 | `PATCH /api/local/ai/prompts/{task_type}` | `api.py:624 ai_prompt_patch` |
| 025 | 业 | `POST /api/local/ai/prompts/{task_type}/accept-default` | `api.py:646 ai_prompt_accept_default` |
| 026 | 业 | `POST /api/local/ai/prompts/{task_type}/reject-default` | `api.py:669 ai_prompt_reject_default` |
| 027 | 业 | `POST /api/local/ai/prompts/{task_type}/adapt` | `api.py:689 ai_prompt_adapt` |
| 028 | 读 | `GET /api/local/ai/tasks` | `api.py:980 list_ai_tasks` |
| 029 | 读 | `GET /api/local/ai/observation-tasks` | `api.py:994 list_observation_tasks` |
| 030 | 读 | `GET /api/local/ai/tasks/{task_id}` | `api.py:1019 get_ai_task` |
| 031 | 读 | `GET /api/local/ai/tasks/{task_id}/progress` | `api.py:1163 get_ai_task_progress` |
| 032 | 任 | `POST /api/local/ai/tasks/{task_id}/cancel` | `api.py:1176 cancel_ai_task` |
| 033 | 任 | `POST /api/local/ai/tasks/{task_id}/resume` | `api.py:1221 resume_ai_task` |
| 034 | 任 | `POST /api/local/ai/tasks/{task_id}/retry` | `api.py:1258 retry_ai_task` |
| 035 | 读 | `GET /api/local/feedback/status` | `feedback.py:507 feedback_status` |
| 036 | 读 | `GET /api/local/feedback/diagnostics-events` | `feedback.py:519 feedback_diagnostics_events` |
| 037 | 混 | `POST /api/local/feedback/submissions` | `feedback.py:537 feedback_submit` |
| 038 | 读 | `GET /api/local/feedback/history` | `feedback_history.py:493 feedback_history` |
| 039 | 混 | `POST /api/local/feedback/history/{request_id}/refresh` | `feedback_history.py:510 feedback_history_refresh` |
| 040 | 读 | `GET /api/local/curriculum-deliberations` | `curriculum_api.py:103 list_curriculum_deliberations` |
| 041 | 读 | `GET /api/local/curriculum-deliberations/{record_id}/export-preview` | `curriculum_api.py:115 preview_curriculum_export` |
| 042 | 读 | `GET /api/local/curriculum-deliberations/{record_id}/word` | `curriculum_api.py:130 export_curriculum_word` |
| 043 | 任 | `POST /api/local/curriculum-deliberations/{record_id}/ai/tasks` | `curriculum_api.py:158 create_curriculum_ai_task` |
| 043 | 读 | `GET /api/local/curriculum-deliberations/{record_id}/ai/tasks` | `curriculum_api.py:211 list_curriculum_ai_tasks` |
| 044 | 读 | `GET /api/local/curriculum-deliberations/{record_id}/ai/tasks/{task_id}` | `curriculum_api.py:245 read_curriculum_ai_task` |
| 045 | 读 | `GET /api/local/curriculum-deliberations/{record_id}/ai/tasks/{task_id}/progress` | `curriculum_api.py:268 read_curriculum_ai_task_progress` |
| 046 | 读 | `GET /api/local/curriculum-deliberations/{record_id}` | `curriculum_api.py:288 read_curriculum_deliberation` |
| 047 | 读 | `GET /api/local/curriculum-deliberations/{record_id}/versions` | `curriculum_api.py:303 read_curriculum_versions` |
| 048 | 读 | `GET /api/local/curriculum-deliberations/{record_id}/versions/{version}` | `curriculum_api.py:319 read_curriculum_version` |
| 049 | 业 | `POST /api/local/curriculum-deliberations/{record_id}/save` | `curriculum_api.py:336 save_curriculum_deliberation` |
| 050 | 任 | `POST /api/local/directional-revisions` | `directional_revision_api.py:67 create_directional_revision` |
| 051 | 读 | `GET /api/local/directional-revisions/{task_id}` | `directional_revision_api.py:115 get_directional_revision` |
| 052 | 读 | `GET /api/local/todos/desktop-preferences` | `desktop_preferences_api.py:169 get_desktop_preferences` |
| 052 | 业 | `PUT /api/local/todos/desktop-preferences` | `desktop_preferences_api.py:177 put_desktop_preferences` |
| 053 | 读 | `GET /api/local/todos` | `todo_api.py:145 list_todos` |
| 053 | 业 | `POST /api/local/todos` | `todo_api.py:180 create_todo` |
| 054 | 业 | `POST /api/local/todos/batch` | `todo_api.py:157 batch_todos` |
| 055 | 读 | `GET /api/local/todos/operations/{request_id}` | `todo_api.py:171 read_operation` |
| 056 | 业 | `PATCH /api/local/todos/{todo_id}` | `todo_api.py:200 update_todo` |
| 056 | 业 | `DELETE /api/local/todos/{todo_id}` | `todo_api.py:254 delete_todo` |
| 057 | 业 | `POST /api/local/todos/{todo_id}/unarchive` | `todo_api.py:233 unarchive_todo` |
| 058 | 读 | `GET /api/local/todos/nextcloud/status` | `todo_sync_api.py:99 sync_status` |
| 059 | 混 | `POST /api/local/todos/nextcloud/connect` | `todo_sync_api.py:112 sync_connect` |
| 060 | 辅 | `POST /api/local/todos/nextcloud/lists` | `todo_sync_api.py:133 sync_lists` |
| 061 | 混 | `POST /api/local/todos/nextcloud/select` | `todo_sync_api.py:146 sync_select` |
| 062 | 混 | `POST /api/local/todos/nextcloud/sync` | `todo_sync_api.py:166 sync_run` |
| 063 | 混 | `POST /api/local/todos/nextcloud/disable` | `todo_sync_api.py:180 sync_disable` |
| 064 | 读 | `GET /api/local/todos/nextcloud/operations/{request_id}` | `todo_sync_api.py:200 sync_operation` |
| 065 | 读 | `GET /api/daily-plans` | `api.py:710 list_daily_plans` |
| 065 | 业 | `POST /api/daily-plans` | `api.py:756 create_daily_plan` |
| 066 | 读 | `GET /api/daily-plans/by-date` | `api.py:736 get_daily_plan_by_date` |
| 067 | 读 | `GET /api/daily-plans/{plan_id}` | `api.py:782 get_daily_plan` |
| 067 | 业 | `PATCH /api/daily-plans/{plan_id}` | `api.py:890 patch_daily_plan` |
| 068 | 读 | `GET /api/daily-plans/{plan_id}/history` | `api.py:800 list_daily_plan_history` |
| 069 | 读 | `GET /api/daily-plans/{plan_id}/history/{version}` | `api.py:819 get_daily_plan_history` |
| 070 | 辅 | `POST /api/daily-plans/{plan_id}/history/preview-restore` | `api.py:834 preview_daily_plan_restore` |
| 071 | 业 | `POST /api/daily-plans/{plan_id}/history/restore` | `api.py:855 restore_daily_plan` |
| 072 | 读 | `GET /api/daily-plans/{plan_id}/history/restore-operations/{request_id}` | `api.py:877 get_daily_plan_restore_operation` |
| 073 | 任 | `POST /api/daily-plans/{plan_id}/ai-tasks` | `api.py:923 create_ai_task` |
| 074 | 读 | `GET /api/daily-plans/{plan_id}/ai-candidates` | `api.py:1306 list_ai_candidates` |
| 075 | 读 | `GET /api/daily-plans/{plan_id}/ai-candidates/{candidate_id}` | `api.py:1322 get_ai_candidate` |
| 076 | 辅 | `POST /api/daily-plans/{plan_id}/ai-candidates/{candidate_id}/preview-adoption` | `api.py:1337 preview_ai_adoption` |
| 077 | 业 | `POST /api/daily-plans/{plan_id}/ai-candidates/{candidate_id}/adopt` | `api.py:1362 adopt_ai_candidate` |
| 078 | 辅 | `POST /api/exports/daily-plans` | `api.py:1393 export_daily_plans` |
| 079 | 业 | `POST /api/observations` | `observation_api.py:236 create_observation` |
| 079 | 读 | `GET /api/observations` | `observation_api.py:258 list_observations` |
| 080 | 读 | `GET /api/observations/operations/{request_id}` | `observation_api.py:288 read_observation_create_operation` |
| 081 | 读 | `GET /api/observations/{observation_id}` | `observation_api.py:303 read_observation` |
| 081 | 业 | `PATCH /api/observations/{observation_id}` | `observation_api.py:318 save_observation` |
| 082 | 读 | `GET /api/observations/{observation_id}/operations/{request_id}` | `observation_api.py:342 read_observation_operation` |
| 083 | 读 | `GET /api/observations/{observation_id}/photos` | `observation_api.py:366 list_observation_photos` |
| 083 | 业 | `POST /api/observations/{observation_id}/photos` | `observation_api.py:382 import_observation_photo` |
| 084 | 业 | `PATCH /api/observations/{observation_id}/photos/{asset_id}` | `observation_api.py:440 update_observation_photo` |
| 084 | 业 | `DELETE /api/observations/{observation_id}/photos/{asset_id}` | `observation_api.py:482 remove_observation_photo` |
| 085 | 业 | `POST /api/observations/{observation_id}/photos/order` | `observation_api.py:462 reorder_observation_photos` |
| 086 | 读 | `GET /api/observations/{observation_id}/photos/{asset_id}/content` | `observation_api.py:501 read_observation_photo` |
| 087 | 读 | `GET /api/observations/{observation_id}/photos/{asset_id}/derivatives/{purpose}/content` | `observation_api.py:538 read_observation_photo_derivative` |
| 088 | 读 | `GET /api/observations/{observation_id}/history` | `observation_api.py:577 list_observation_history` |
| 089 | 读 | `GET /api/observations/{observation_id}/history/restore-operations/{request_id}` | `observation_api.py:592 read_observation_restore_operation` |
| 090 | 读 | `GET /api/observations/{observation_id}/history/{version}` | `observation_api.py:611 read_observation_history_version` |
| 091 | 辅 | `POST /api/observations/{observation_id}/history/preview-restore` | `observation_api.py:629 preview_observation_restore` |
| 092 | 业 | `POST /api/observations/{observation_id}/history/restore` | `observation_api.py:655 restore_observation` |
| 093 | 任 | `POST /api/observations/{observation_id}/ai-tasks` | `observation_api.py:699 create_observation_ai_task` |
| 093 | 读 | `GET /api/observations/{observation_id}/ai-tasks` | `observation_api.py:749 list_observation_ai_tasks` |
| 094 | 读 | `GET /api/observations/{observation_id}/ai-tasks/{task_id}` | `observation_api.py:771 get_observation_ai_task` |
| 095 | 读 | `GET /api/observations/{observation_id}/ai-tasks/{task_id}/progress` | `observation_api.py:785 get_observation_ai_task_progress` |
| 096 | 任 | `POST /api/observations/{observation_id}/ai-tasks/{task_id}/cancel` | `observation_api.py:799 cancel_observation_ai_task` |
| 097 | 任 | `POST /api/observations/{observation_id}/ai-tasks/{task_id}/resume` | `observation_api.py:853 resume_observation_ai_task` |
| 098 | 任 | `POST /api/observations/{observation_id}/ai-tasks/{task_id}/retry` | `observation_api.py:899 retry_observation_ai_task` |
| 099 | 读 | `GET /api/observations/{observation_id}/ai-operations/{request_id}` | `observation_api.py:948 read_observation_ai_operation` |
| 100 | 读 | `GET /api/observations/{observation_id}/ai-candidates` | `observation_api.py:966 list_observation_ai_candidates` |
| 101 | 读 | `GET /api/observations/{observation_id}/ai-candidates/{candidate_id}` | `observation_api.py:987 get_observation_ai_candidate` |
| 102 | 辅 | `POST /api/observations/{observation_id}/ai-candidates/{candidate_id}/preview-adoption` | `observation_api.py:1006 preview_observation_adoption` |
| 103 | 业 | `POST /api/observations/{observation_id}/ai-candidates/{candidate_id}/adopt` | `observation_api.py:1036 adopt_observation_candidate` |
| 104 | 辅 | `POST /api/observation-exports/prepare` | `observation_export_api.py:38 prepare_observation_export` |
| 105 | 辅 | `POST /api/observation-exports/preview` | `observation_export_api.py:58 preview_observation_export` |
| 106 | 辅 | `POST /api/observation-exports` | `observation_export_api.py:79 create_observation_export` |
| 107 | 读 | `GET /api/observation-exports/operations/{request_id}` | `observation_export_api.py:102 read_observation_export_operation` |
| 108 | 读 | `GET /api/observation-exports/{export_id}/content` | `observation_export_api.py:125 read_observation_export_content` |
| 109 | 辅 | `POST /api/observation-exports/{export_id}/attempts` | `observation_export_api.py:163 start_observation_export_attempt` |
| 110 | 读 | `GET /api/observation-exports/{export_id}/attempts/latest` | `observation_export_api.py:185 read_latest_observation_export_attempt` |
| 111 | 读 | `GET /api/observation-exports/{export_id}/attempts/{attempt_id}` | `observation_export_api.py:204 read_observation_export_attempt` |
| 112 | 辅 | `POST /api/observation-exports/{export_id}/attempts/{attempt_id}/result` | `observation_export_api.py:226 finish_observation_export_attempt` |
| 113 | 业 | `POST /api/listening/records` | `listening_api.py:120 create_listening_record` |
| 113 | 读 | `GET /api/listening/records` | `listening_api.py:136 list_listening_records` |
| 114 | 读 | `GET /api/listening/records/operations/{request_id}` | `listening_api.py:158 read_listening_operation` |
| 115 | 读 | `GET /api/listening/templates` | `listening_api.py:171 read_listening_templates` |
| 116 | 读 | `GET /api/listening/records/{record_id}` | `listening_api.py:189 read_listening_record` |
| 116 | 业 | `PATCH /api/listening/records/{record_id}` | `listening_api.py:202 patch_listening_record` |
| 117 | 读 | `GET /api/listening/records/{record_id}/operations/{request_id}` | `listening_api.py:223 read_listening_record_operation` |
| 118 | 业 | `PATCH /api/listening/records/{record_id}/domains/{domain}` | `listening_api.py:243 save_listening_domain` |
| 119 | 读 | `GET /api/listening/records/{record_id}/photos/rotations` | `listening_api.py:266 read_listening_rotations` |
| 120 | 业 | `POST /api/listening/records/{record_id}/domains/{domain}/photos/order` | `listening_api.py:281 reorder_listening_photos` |
| 121 | 业 | `POST /api/listening/records/{record_id}/domains/{domain}/photos/{group_id}` | `listening_api.py:305 import_listening_photo` |
| 121 | 业 | `DELETE /api/listening/records/{record_id}/domains/{domain}/photos/{group_id}` | `listening_api.py:490 remove_listening_photo` |
| 122 | 业 | `POST /api/listening/records/{record_id}/domains/{domain}/photos/{group_id}/rotate` | `listening_api.py:339 rotate_listening_photo` |
| 123 | 业 | `POST /api/listening/records/{record_id}/photos/batch` | `listening_api.py:459 import_listening_photos_batch` |
| 124 | 读 | `GET /api/listening/records/{record_id}/assets/{asset_id}/content` | `listening_api.py:511 read_listening_asset` |
| 125 | 读 | `GET /api/listening/records/{record_id}/versions` | `listening_api.py:539 read_listening_record_versions` |
| 126 | 读 | `GET /api/listening/records/{record_id}/versions/{version}` | `listening_api.py:555 read_listening_record_version` |
| 127 | 任 | `POST /api/listening/records/{record_id}/ai/tasks` | `listening_ai_api.py:71 create_task` |
| 127 | 读 | `GET /api/listening/records/{record_id}/ai/tasks` | `listening_ai_api.py:132 list_tasks` |
| 128 | 读 | `GET /api/listening/records/{record_id}/ai/operations/{request_id}` | `listening_ai_api.py:117 get_operation` |
| 129 | 读 | `GET /api/listening/records/{record_id}/ai/tasks/{task_id}` | `listening_ai_api.py:153 get_task` |
| 130 | 读 | `GET /api/listening/records/{record_id}/ai/tasks/{task_id}/progress` | `listening_ai_api.py:170 get_progress` |
| 131 | 读 | `GET /api/listening/records/{record_id}/ai/tasks/{task_id}/candidate` | `listening_ai_api.py:187 get_candidate` |
| 132 | 辅 | `POST /api/listening/records/{record_id}/ai/candidates/{candidate_id}/preview-adoption` | `listening_ai_api.py:204 preview_adoption` |
| 133 | 业 | `POST /api/listening/records/{record_id}/ai/candidates/{candidate_id}/adopt` | `listening_ai_api.py:230 adopt` |
| 134 | 任 | `POST /api/listening/records/{record_id}/ai/tasks/{task_id}/cancel` | `listening_ai_api.py:262 cancel_task` |
| 135 | 任 | `POST /api/listening/records/{record_id}/ai/tasks/{task_id}/resume` | `listening_ai_api.py:313 resume_task` |
| 136 | 任 | `POST /api/listening/records/{record_id}/ai/tasks/{task_id}/retry` | `listening_ai_api.py:340 retry_task` |
| 137 | 辅 | `POST /api/listening-exports/preview` | `listening_export_api.py:71 preview_listening_export` |
| 138 | 辅 | `POST /api/listening-exports/generate` | `listening_export_api.py:91 generate_listening_export` |
| 139 | 读 | `GET /api/listening-exports/operations/{request_id}` | `listening_export_api.py:107 read_listening_export_operation` |
| 140 | 读 | `GET /api/listening-exports/{export_id}/meta` | `listening_export_api.py:116 read_listening_export_meta` |
| 141 | 读 | `GET /api/listening-exports/{export_id}/content` | `listening_export_api.py:125 read_listening_export_content` |
| 142 | 辅 | `POST /api/listening-exports/{export_id}/pin` | `listening_export_api.py:154 pin_listening_export` |
| 143 | 辅 | `POST /api/listening-exports/{export_id}/unpin` | `listening_export_api.py:164 unpin_listening_export` |
| 144 | 辅 | `POST /api/weekly-plans/create-preview` | `weekly_plan_api.py:36 weekly_create_preview` |
| 145 | 业 | `POST /api/weekly-plans` | `weekly_plan_api.py:56 weekly_create` |
| 145 | 读 | `GET /api/weekly-plans` | `weekly_plan_api.py:95 weekly_list` |
| 146 | 读 | `GET /api/weekly-plans/operations/{request_id}` | `weekly_plan_api.py:121 weekly_operation` |
| 147 | 读 | `GET /api/weekly-plans/{plan_id}` | `weekly_plan_api.py:134 weekly_detail` |
| 147 | 业 | `PATCH /api/weekly-plans/{plan_id}` | `weekly_plan_api.py:188 weekly_save` |
| 148 | 任 | `POST /api/weekly-plans/{plan_id}/activity-domain` | `weekly_plan_api.py:147 weekly_activity_domain` |
| 149 | 读 | `GET /api/weekly-plans/{plan_id}/activity-context` | `weekly_plan_api.py:172 weekly_activity_context` |
| 150 | 辅 | `POST /api/weekly-plans/{plan_id}/refresh-preview` | `weekly_plan_api.py:207 weekly_refresh_preview` |
| 151 | 业 | `POST /api/weekly-plans/{plan_id}/refresh-sources` | `weekly_plan_api.py:228 weekly_refresh` |
| 152 | 辅 | `POST /api/weekly-plans/{plan_id}/confirmation-preview` | `weekly_plan_api.py:251 weekly_confirmation_preview` |
| 153 | 业 | `POST /api/weekly-plans/{plan_id}/confirm` | `weekly_plan_api.py:273 weekly_confirm` |
| 154 | 读 | `GET /api/weekly-plans/{plan_id}/confirmations` | `weekly_plan_api.py:300 weekly_confirmations` |
| 155 | 读 | `GET /api/weekly-plans/{plan_id}/confirmations/{confirmation_id}` | `weekly_plan_api.py:314 weekly_confirmation` |
| 156 | 任 | `POST /api/weekly-plans/{plan_id}/ai/games` | `weekly_ai_api.py:153 create_games` |
| 157 | 任 | `POST /api/weekly-plans/{plan_id}/ai/columns` | `weekly_ai_api.py:176 create_columns` |
| 158 | 任 | `POST /api/weekly-plans/{plan_id}/ai/materials` | `weekly_ai_api.py:199 create_materials` |
| 159 | 读 | `GET /api/weekly-plans/{plan_id}/ai/operations/{request_id}` | `weekly_ai_api.py:220 get_operation` |
| 160 | 读 | `GET /api/weekly-plans/{plan_id}/ai/tasks` | `weekly_ai_api.py:244 list_tasks` |
| 161 | 读 | `GET /api/weekly-plans/{plan_id}/ai/tasks/{task_id}` | `weekly_ai_api.py:268 get_task` |
| 162 | 读 | `GET /api/weekly-plans/{plan_id}/ai/tasks/{task_id}/progress` | `weekly_ai_api.py:279 get_progress` |
| 163 | 任 | `POST /api/weekly-plans/{plan_id}/ai/tasks/{task_id}/cancel` | `weekly_ai_api.py:292 cancel_task` |
| 164 | 任 | `POST /api/weekly-plans/{plan_id}/ai/tasks/{task_id}/resume` | `weekly_ai_api.py:338 resume_task` |
| 165 | 任 | `POST /api/weekly-plans/{plan_id}/ai/tasks/{task_id}/retry` | `weekly_ai_api.py:375 retry_task` |
| 166 | 读 | `GET /api/weekly-plans/{plan_id}/ai/candidates` | `weekly_ai_api.py:415 list_candidates` |
| 167 | 读 | `GET /api/weekly-plans/{plan_id}/ai/candidates/{candidate_id}` | `weekly_ai_api.py:438 get_candidate` |
| 168 | 辅 | `POST /api/weekly-plans/{plan_id}/ai/adoption-preview` | `weekly_ai_api.py:453 adoption_preview` |
| 169 | 业 | `POST /api/weekly-plans/{plan_id}/ai/adopt` | `weekly_ai_api.py:473 adopt` |
| 170 | 辅 | `POST /api/weekly-exports/preview` | `weekly_plan_export_api.py:131 preview_weekly_export` |
| 171 | 辅 | `POST /api/weekly-exports` | `weekly_plan_export_api.py:150 create_weekly_export` |
| 172 | 辅 | `POST /api/weekly-exports/snapshots/{snapshot_id}/retry` | `weekly_plan_export_api.py:172 retry_weekly_export` |
| 173 | 读 | `GET /api/weekly-exports/operations/{request_id}` | `weekly_plan_export_api.py:198 read_weekly_export_operation` |
| 174 | 辅 | `POST /api/weekly-exports/{export_id}/attempts` | `weekly_plan_export_api.py:213 start_weekly_export_attempt` |
| 175 | 读 | `GET /api/weekly-exports/{export_id}/attempts/latest` | `weekly_plan_export_api.py:234 read_latest_weekly_export_attempt` |
| 176 | 辅 | `POST /api/weekly-exports/{export_id}/attempts/result` | `weekly_plan_export_api.py:251 finish_weekly_export_attempt` |
| 177 | 读 | `GET /api/weekly-exports/{export_id}/content` | `weekly_plan_export_api.py:305 read_weekly_export_content` |
| 178 | 读 | `GET /api/local/collaboration/status` | `collaboration_proxy.py:1862 collaboration_status` |
| 179 | 混 | `POST /api/local/collaboration/connect` | `collaboration_proxy.py:1869 collaboration_connect` |
| 180 | 远 | `POST /api/local/collaboration/disconnect` | `collaboration_proxy.py:1923 collaboration_disconnect` |
| 181 | 混 | `POST /api/local/collaboration/redeem` | `collaboration_proxy.py:1930 collaboration_redeem` |
| 182 | 读 | `GET /api/local/collaboration/classes` | `collaboration_proxy.py:1950 collaboration_classes` |
| 183 | 读 | `GET /api/local/collaboration/class` | `collaboration_proxy.py:1957 collaboration_membership` |
| 183 | 远 | `PUT /api/local/collaboration/class` | `collaboration_proxy.py:1964 collaboration_select_class` |
| 183 | 远 | `DELETE /api/local/collaboration/class` | `collaboration_proxy.py:1972 collaboration_leave_class` |
| 184 | 读 | `GET /api/local/collaboration/promotion` | `collaboration_proxy.py:1980 collaboration_promotion` |
| 184 | 远 | `POST /api/local/collaboration/promotion` | `collaboration_proxy.py:1987 collaboration_promote` |
| 185 | 读 | `GET /api/local/collaboration/promotion/operations/{request_id}` | `collaboration_proxy.py:1998 collaboration_promotion_operation` |
| 186 | 读 | `GET /api/local/collaboration/classmates` | `collaboration_proxy.py:2006 collaboration_classmates` |
| 187 | 读 | `GET /api/local/collaboration/classes/{class_id}/weekly/{term_id}/{week_start}` | `collaboration_proxy.py:2016 collaboration_weekly` |
| 188 | 远 | `POST /api/local/collaboration/classes/{class_id}/weekly/{term_id}/{week_start}/save` | `collaboration_proxy.py:2029 collaboration_weekly_save` |
| 189 | 远 | `POST /api/local/collaboration/classes/{class_id}/weekly/{term_id}/{week_start}/confirm` | `collaboration_proxy.py:2043 collaboration_weekly_confirm` |
| 190 | 读 | `GET /api/local/collaboration/classes/{class_id}/weekly/{term_id}/{week_start}/confirmations/{confirmation_id}` | `collaboration_proxy.py:2057 collaboration_weekly_confirmation` |
| 191 | 读 | `GET /api/local/collaboration/classes/{class_id}/weekly/{term_id}/{week_start}/operations/{request_id}` | `collaboration_proxy.py:2075 collaboration_weekly_operation` |
| 192 | 读 | `GET /api/local/collaboration/game-config` | `collaboration_proxy.py:2086 collaboration_game_config` |
| 192 | 远 | `PUT /api/local/collaboration/game-config` | `collaboration_proxy.py:2093 collaboration_save_game_config` |
| 193 | 远 | `POST /api/local/collaboration/game-config/preview` | `collaboration_proxy.py:2103 collaboration_preview_game_config` |
| 194 | 远 | `POST /api/local/collaboration/game-config/confirm` | `collaboration_proxy.py:2113 collaboration_confirm_game_config` |
| 195 | 读 | `GET /api/local/collaboration/game-config/operations/{request_id}` | `collaboration_proxy.py:2124 collaboration_game_config_operation` |
| 196 | 读 | `GET /api/local/collaboration/library/activities` | `library_proxy.py:503 local_library_query` |
| 196 | 远 | `POST /api/local/collaboration/library/activities` | `library_proxy.py:538 local_library_publish` |
| 197 | 读 | `GET /api/local/collaboration/library/activities/{activity_id}` | `library_proxy.py:529 local_library_activity` |
| 197 | 远 | `PUT /api/local/collaboration/library/activities/{activity_id}` | `library_proxy.py:567 local_library_update` |
| 198 | 远 | `POST /api/local/collaboration/library/activities/auto-share` | `library_proxy.py:550 local_library_auto_share` |
| 199 | 远 | `POST /api/local/collaboration/library/activities/{activity_id}/withdraw` | `library_proxy.py:578 local_library_withdraw` |
| 200 | 读 | `GET /api/local/collaboration/classes/{class_id}/weekly/{term_id}/{week_start}/confirmations/{confirmation_id}/word` | `weekly_collaboration_export.py:297 weekly_collaboration_word` |
