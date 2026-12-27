# G1 字段判定与恢复读回

[结论](desktop-webdav-wd1-g0-g1-review.md) · [用例与证据](desktop-webdav-wd1-g1-evidence.md)

输入为 dev 的实际 0030 合成库及 WD0 写入清单。按 SQLite 表信息复核 73 表、719 列，以下省略统一前缀 `local_`。这是计数建议，不改变备份内容，不要求从快照删除技术表。每个字段只归一列。每次提交按整组业务结果最多计一次。关联键、业务版本与历史记录只有共同证明业务事实时才计入。仅刷新时间、重写相同值、技术性换键不增。行删除也要比较前态。纯辅助字段继续受原有完整性、恢复和数据保护规则约束。

- **计入业务比较** 表示写组的业务内容、依赖关系或历史身份。受管图片还须校验文件。相同值但正式新增的确认或还原版本要计。应用自身切换、校验、迁移记账不当作教师编辑。
- **按语义判定** 必须看操作来源和有效结果，特别是自动补种、重试、授权和错误。技术列保存了不可丢弃的状态时，必须由所在组证明可恢复。没有可靠标记就保留待核，不可自动清除提醒。
- **不独立计数** 不说明字段一定不会入包。技术性落盘、授权与导出可能发生实际提交。仅访问、预览或生成外部 Word 不应报新业务修改。
- **读回** 为修改后行数 / 普通包 / 口令加密且选择携带 AI 的包。分别取 runrich、runreadS 的 initial、plain、encrypted，按列顺序对行排序后比较整表摘要。同行数不代表同内容。空仅表示两边均空。异表示整表摘要变化，按复核列和证据解释。本组 59 表有数据，14 张空表只完成结构分类。该读回不等同于逐列独立修改、失败回滚或 WD1 的计数通过。

## 受管资源

| 类别 | 实际覆盖 | 判断 |
| --- | --- | --- |
| 观察原件 | observation_assets，结合 draft_photos、version_photos、ai_input_photos | 新增、替换、移除、说明、排序或历史变化要计，保留仅被历史引用的文件 |
| 观察衍生物 | observation_asset_derivatives 的用途、参数版本、内容及归属 | 引用、字节、哈希与图片有效性一起核。无业务变化的等价再生不另计 |
| 倾听原件 | listening_assets 与 listening_photo_groups、领域和版本 | 导入、替换、移除、分组、旋转、排序和批处理按提交记，半成品不计为已备份 |

来源为 `backup_validate.iter_registered_resources`。每次冷读都核对所有登记文件存在且内容哈希与登记相符，比较用途及哈希多重集，并核对引用表。此组共 16 个文件，明文与加密包均一致。

## 字段全集

| 表 | 计入业务比较 | 按语义判定 | 不独立计数 | 读回 | 复核要点 |
| --- | --- | --- | --- | --- | --- |
| `activity_domain_judgement` | `id`、`profile_id`、`daily_plan_id`、`content_id`、`content_version`、`title`、`domain`、`candidate_id`、`source_revision` | — | `created_at` | 0 / 空 / 空 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `ai_attempts` | — | `state`、`dispatch_marked_at`、`evidence_code` | `id`、`execution_id`、`attempt_no`、`ended_at`、`http_status`、`provider_request_id`、`returned_model`、`usage_json`、`duration_ms`、`created_at` | 4 / 同 / 同 | 尝试是否影响未知结果及可安全重试。仅时长、用量、供应商诊断不增 |
| `ai_candidates` | `id`、`profile_id`、`execution_id`、`task_id`、`source_kind`、`source_id`、`observation_id`、`daily_plan_id`、`weekly_plan_id`、`listening_record_id`、`listening_domain`、`listening_group_id`、`input_id`、`task_type`、`contract_version`、`schema_version`、`raw_candidate_json`、`candidate_hash` | — | `created_at` | 2 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `ai_config_versions` | — | `version`、`protocol_id`、`base_url`、`model` | `profile_id`、`credential_id`、`created_at` | 2 / 同 / 同 | 按可恢复的协议、地址、模型和选择，版本或凭据轮转本身不计。只保留可公开状态 |
| `ai_credentials` | — | — | `id`、`profile_id`、`key_id`、`nonce`、`ciphertext`、`state`、`created_at`、`updated_at` | 1 / 同 / 异 | 设备密文和重封不计。若用户显式要求携带密钥，随包覆盖另记，未成功不能表示密钥已传 |
| `ai_executions` | — | `state` | `id`、`task_id`、`source_kind`、`source_id`、`observation_id`、`daily_plan_id`、`weekly_plan_id`、`listening_record_id`、`listening_domain`、`listening_group_id`、`input_id`、`task_type`、`generation`、`launch_id`、`permit_id`、`config_version`、`profile_id`、`personal_revision`、`contract_version`、`default_revision`、`runtime_meta_json`、`started_at`、`created_at`、`ended_at` | 4 / 同 / 同 | 只计可恢复的执行结果变化。领取、代号、心跳和进度不单独计 |
| `ai_inputs` | `id`、`profile_id`、`source_kind`、`source_id`、`observation_id`、`source_revision`、`daily_plan_id`、`content_id`、`content_version`、`weekly_plan_id`、`weekly_draft_id`、`listening_record_id`、`listening_domain`、`listening_group_id`、`task_type`、`target_grade`、`input_schema_version`、`payload_json`、`dependencies_json`、`dependency_hash`、`target_hashes_json` | — | `create_operation_id`、`created_at` | 4 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `ai_operations` | — | — | `id`、`profile_id`、`request_id`、`operation_kind`、`request_fingerprint`、`fingerprint_kind`、`fingerprint_key_id`、`result_json`、`created_at` | 9 / 同 / 同 | 仅辅助状态，仍须满足原恢复合同 |
| `ai_state` | — | `current_config_version` | `profile_id`、`database_uuid`、`blocked_config_version`、`blocked_reason`、`created_at`、`updated_at` | 1 / 同 / 同 | 按所选配置有效值变化，阻断状态与数据库 UUID 不计为编辑或档案身份 |
| `ai_tasks` | `id`、`profile_id`、`source_kind`、`source_id`、`observation_id`、`daily_plan_id`、`weekly_plan_id`、`listening_record_id`、`listening_domain`、`listening_group_id`、`task_type`、`input_id` | `status`、`reason` | `current_execution_id`、`generation`、`runtime_meta_json`、`created_at`、`updated_at` | 4 / 同 / 同 | 待处理、可续、失败、未知及结果的实际语义变化要计，不能由时间或字符串变化直接触发 |
| `alembic_version` | — | — | `version_num` | 1 / 同 / 同 | 仅辅助状态，仍须满足原恢复合同 |
| `calendar_days` | `revision_id`、`date`、`base_state`、`base_library_version`、`override_state`、`override_reason`、`effective_state` | — | — | 244 / 同 / 同 | 只要改变可恢复日历或覆盖原因就计，纯启动读取不计 |
| `calendar_revisions` | `id`、`term_id`、`revision_no`、`library_version`、`created_by` | — | `created_at` | 2 / 同 / 同 | 年度自动修复若改变教学日期或计划来源，标出自动来源并计入 |
| `class_game_heads` | `class_id`、`current_revision_id` | — | `created_at`、`updated_at` | 1 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `class_game_revisions` | `id`、`class_id`、`revision_no`、`payload_json`、`payload_hash` | — | `created_at` | 2 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `classes` | `id`、`name`、`grade`、`header_teacher_names`、`caregiver_name` | — | `created_at`、`updated_at` | 1 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `collaboration_hint` | — | — | `profile_id`、`school_id`、`teacher_id`、`linked_at` | 0 / 空 / 空 | 关联提示仍须保留以供清空判断，连接及兑换写入不代表个人正文变更 |
| `config_operations` | — | — | `id`、`request_id`、`input_fingerprint`、`result_json`、`config_version`、`created_at` | 4 / 同 / 同 | 仅辅助状态，仍须满足原恢复合同 |
| `curriculum_deliberation_versions` | `id`、`record_id`、`profile_id`、`version`、`content_json`、`content_hash`、`document_json` | — | `created_at` | 1 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `curriculum_deliberations` | `id`、`profile_id`、`class_id`、`version`、`activity_name`、`activity_date`、`content_json`、`content_hash`、`document_json` | — | `created_at`、`updated_at` | 1 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `daily_plan_activity_sources` | `content_id`、`section_code`、`daily_plan_id`、`content_version`、`activity_id`、`version_no` | — | `created_at` | 0 / 空 / 空 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `daily_plan_ai_provenance` | `content_id`、`daily_plan_id`、`content_version`、`baseline_candidate_id`、`adopted_candidate_id`、`selected_targets_json`、`adopted_payload_hash` | — | `created_at` | 4 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `daily_plan_contents` | `id`、`daily_plan_id`、`version`、`raw_lesson_plan`、`split_baseline`、`adopted_content`、`editor_id` | — | `created_at` | 4 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `daily_plan_restores` | `id`、`profile_id`、`daily_plan_id`、`source_content_id`、`source_content_version`、`before_content_id`、`before_content_version`、`result_content_id`、`result_content_version` | — | `request_id`、`request_fingerprint`、`created_at` | 1 / 同 / 同 | 有效还原产生的新版本同一事务记一次 |
| `daily_plans` | `id`、`class_id`、`term_id`、`plan_date`、`creator_id`、`week_number`、`weekday`、`calendar_revision_id`、`current_content_id`、`current_content_version`、`creator_display_name`、`school_name`、`class_name`、`grade`、`deleted_at`、`deleted_by` | — | `created_at`、`updated_at` | 1 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `desktop_preferences` | `profile_id`、`auto_save_minutes`、`todo_sync_minutes`、`first_run_guide_seen`、`daily_share_choice`、`show_completed_todos` | — | `updated_at` | 1 / 同 / 同 | 偏好值可随包恢复。仅写 updated_at 不推进 |
| `feedback_history` | — | `delivery_state`、`received_at`、`content`、`contact`、`status`、`admin_reply`、`replied_at` | `id`、`request_id`、`receipt`、`frozen_body`、`diagnostics_json`、`last_error`、`server_submission_id`、`app_version`、`created_at`、`updated_at` | 1 / 同 / 同 | 仅核对教师可见历史和回复。回执、诊断、冻结请求与传输时间不独立计 |
| `listening_ai_adoption` | `id`、`profile_id`、`source_kind`、`record_id`、`domain`、`group_id`、`scope_key`、`target_key`、`candidate_id`、`input_id`、`before_hash`、`after_hash`、`revision_before`、`revision_after` | — | `operation_id`、`created_at` | 0 / 空 / 空 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `listening_assets` | `id`、`record_id`、`relative_path`、`display_name`、`mime_type`、`content_hash`、`byte_size`、`width`、`height`、`orientation`、`rotation_quarters` | — | `created_at` | 4 / 同 / 同 | 旋转、顺序与内容要核，引用归属与历史一起校验 |
| `listening_domains` | `record_id`、`domain`、`template_version`、`template_sha256`、`observation_date_text`、`adult_count_text`、`child_age_text`、`goal`、`observation_area`、`overall_evaluation`、`support_strategy` | — | `created_at`、`updated_at` | 10 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `listening_evaluation_choices` | `record_id`、`domain`、`item_id`、`stars` | — | `updated_at` | 58 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `listening_operations` | — | — | `id`、`profile_id`、`request_id`、`operation_kind`、`record_id`、`request_fingerprint`、`status`、`result_json`、`created_at` | 12 / 同 / 同 | 仅辅助状态，仍须满足原恢复合同 |
| `listening_photo_groups` | `id`、`record_id`、`domain`、`position`、`work_date_text`、`listening_text`、`asset_id` | — | `created_at`、`updated_at` | 30 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `listening_record_versions` | `id`、`record_id`、`profile_id`、`version`、`content_json`、`content_hash` | — | `created_at` | 12 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `listening_records` | `id`、`profile_id`、`class_id`、`term_id`、`grade`、`child_name`、`revision` | — | `created_at`、`updated_at` | 2 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `observation_ai_input_photos` | `id`、`profile_id`、`source_kind`、`source_id`、`observation_id`、`input_id`、`asset_id`、`derivative_id`、`sort_order`、`caption`、`original_hash`、`work_hash` | — | — | 3 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `observation_ai_provenance` | `id`、`profile_id`、`source_kind`、`source_id`、`observation_id`、`version`、`candidate_id`、`adopted_targets_json`、`input_hash`、`output_hash` | — | `created_at` | 1 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `observation_asset_derivatives` | `id`、`observation_id`、`asset_id`、`purpose`、`params_version`、`content_hash`、`mime_type`、`width`、`height`、`relative_path` | — | `created_at` | 8 / 同 / 同 | 随原件及引用共同覆盖，不单独累加。缺失不得确认 |
| `observation_assets` | `id`、`observation_id`、`relative_path`、`display_name`、`mime_type`、`content_hash`、`byte_size`、`width`、`height`、`orientation` | — | `created_at` | 4 / 同 / 同 | 导入替换和移除引用要计，孤儿暂存不计 |
| `observation_draft_photos` | `observation_id`、`asset_id`、`sort_order`、`caption` | — | — | 3 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `observation_drafts` | `observation_id`、`revision`、`payload_json`、`payload_hash` | — | `created_at`、`updated_at` | 3 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `observation_export_attempts` | — | — | `id`、`profile_id`、`snapshot_id`、`export_id_hash`、`filename_fingerprint`、`status`、`result_hash`、`byte_size`、`started_at`、`ended_at`、`created_at` | 0 / 空 / 空 | 仅辅助状态，仍须满足原恢复合同 |
| `observation_export_snapshots` | — | — | `id`、`profile_id`、`launch_id`、`session_scope_hash`、`manifest_json`、`manifest_hash`、`created_at`、`expires_at` | 0 / 空 / 空 | 仅辅助状态，仍须满足原恢复合同 |
| `observation_export_tokens` | — | — | `id`、`snapshot_id`、`profile_id`、`token_hash`、`expires_at`、`consumed_at`、`created_at` | 0 / 空 / 空 | 仅辅助状态，仍须满足原恢复合同 |
| `observation_operations` | — | — | `id`、`profile_id`、`request_id`、`operation_kind`、`observation_id`、`request_fingerprint`、`status`、`result_json`、`created_at` | 15 / 同 / 同 | 仅辅助状态，仍须满足原恢复合同 |
| `observation_records` | `id`、`creator_profile_id`、`observation_date`、`record_type`、`start_time`、`end_time`、`term_id`、`term_snapshot_json`、`school_name`、`class_name`、`observer_name`、`adult_count`、`child_count`、`age_years`、`subjects_json`、`environment`、`current_draft_revision`、`current_version` | — | `created_at`、`updated_at` | 3 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `observation_restore_previews` | — | — | `id`、`token_hash`、`profile_id`、`observation_id`、`source_version`、`source_hash`、`base_draft_revision`、`base_draft_hash`、`effective_term_id`、`term_snapshot_hash`、`effective_payload_hash`、`material_hash`、`request_id`、`expires_at`、`consumed_at`、`created_at` | 1 / 同 / 同 | 仅辅助状态，仍须满足原恢复合同 |
| `observation_restores` | `id`、`profile_id`、`observation_id`、`source_version`、`result_version`、`before_draft_revision`、`before_version`、`changed`、`term_decision`、`effective_term_id`、`effective_payload_hash` | — | `operation_id`、`created_at` | 1 / 同 / 同 | changed 为假且无业务版本不计 |
| `observation_version_photos` | `version_id`、`asset_id`、`observation_id`、`sort_order`、`caption` | — | — | 9 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `observation_versions` | `id`、`observation_id`、`version`、`payload_json`、`payload_hash`、`source_kind`、`creator_profile_id` | — | `created_at` | 8 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `operation_records` | — | — | `id`、`created_at`、`actor_id`、`action`、`target_type`、`target_id`、`target_version_after` | 39 / 同 / 同 | 仅辅助状态，仍须满足原恢复合同 |
| `personal_prompt_heads` | — | `current_revision`、`required_contract_version`、`latest_default_revision` | `profile_id`、`task_type`、`created_at`、`updated_at` | 22 / 同 / 同 | 教师选择、接受和拒绝才计。启动可自动刷新，先核个人内容 |
| `personal_prompt_versions` | — | `revision`、`contract_version`、`based_default_revision`、`guidance_json`、`orphaned_guidance_json`、`action`、`rejected_default_revision` | `profile_id`、`task_type`、`created_at` | 23 / 同 / 同 | 核保存、适配、拒绝与个人内容。自动补种也能写 edit，缺来源留待核 |
| `profile` | `id`、`display_name` | — | `singleton`、`created_at`、`updated_at` | 1 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `prompt_bundles` | — | — | `task_type`、`contract_version`、`default_revision`、`input_schema_json`、`output_schema_json`、`guidance_defaults_json`、`bundle_hash`、`created_at` | 44 / 同 / 同 | 内置包补种不独立计，验证被引用的历史依赖未丢 |
| `reset_pending` | — | — | `singleton`、`request_id`、`verify_token`、`generation_hash`、`created_at` | 0 / 空 / 空 | 仅辅助状态，仍须满足原恢复合同 |
| `reset_receipts` | — | — | `request_id`、`generation_hash`、`summary_json`、`created_at` | 0 / 空 / 空 | 仅辅助状态，仍须满足原恢复合同 |
| `settings` | `id`、`school_name`、`current_class_id`、`config_version`、`ui_theme`、`ui_theme_version` | — | `singleton`、`init_request_id`、`init_input_fingerprint`、`created_at`、`updated_at` | 1 / 同 / 同 | 主题独立版本。初始化请求和纯技术冲突回执排除 |
| `term_name_changes` | `id`、`term_id`、`old_name`、`new_name`、`update_existing_documents`、`config_version`、`changed_at` | — | — | 0 / 空 / 空 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `terms` | `id`、`name`、`start_date`、`end_date`、`current_calendar_revision_id` | — | `created_at`、`updated_at` | 1 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `todo_operations` | — | — | `profile_id`、`request_id`、`action`、`todo_id`、`input_fingerprint`、`result_json`、`created_at` | 1 / 同 / 同 | 仅辅助状态，仍须满足原恢复合同 |
| `todo_sync_links` | — | — | `profile_id`、`todo_id`、`server_url`、`username`、`list_href`、`remote_uid`、`remote_href`、`remote_etag`、`pushed_state`、`remote_missing`、`created_at`、`updated_at` | 1 / 异 / 异 | 恢复会解除链接。标识、ETag 和推送状态不计待办正文 |
| `todo_sync_operations` | — | — | `profile_id`、`request_id`、`action`、`input_fingerprint`、`result_json`、`created_at` | 3 / 同 / 同 | 仅辅助状态，仍须满足原恢复合同 |
| `todo_sync_settings` | — | — | `profile_id`、`enabled`、`server_url`、`username`、`list_href`、`list_name`、`setting_version`、`last_sync_at`、`last_result`、`created_at`、`updated_at` | 1 / 异 / 异 | 恢复禁用并清掉清单选项。属于设备连接，不标为可接续设置 |
| `todos` | `id`、`profile_id`、`title`、`due_date`、`completed`、`version`、`archived_at` | — | `created_at`、`updated_at` | 1 / 同 / 同 | 包括标题、日期、完成、归档、删除。同步落地与手改同判 |
| `weekly_export_attempts` | — | — | `id`、`profile_id`、`snapshot_id`、`token_id`、`export_id_hash`、`filename_fingerprint`、`status`、`result_hash`、`byte_size`、`started_at`、`ended_at`、`created_at` | 0 / 空 / 空 | 仅辅助状态，仍须满足原恢复合同 |
| `weekly_export_snapshots` | — | — | `id`、`profile_id`、`launch_id`、`session_scope_hash`、`manifest_json`、`manifest_hash`、`created_at`、`expires_at` | 0 / 空 / 空 | 仅辅助状态，仍须满足原恢复合同 |
| `weekly_export_tokens` | — | — | `id`、`snapshot_id`、`profile_id`、`token_hash`、`expires_at`、`consumed_at`、`parent_attempt_id`、`created_at` | 0 / 空 / 空 | 仅辅助状态，仍须满足原恢复合同 |
| `weekly_plan_ai_adoption` | `id`、`profile_id`、`source_kind`、`weekly_plan_id`、`draft_id`、`draft_version`、`candidate_id`、`target_key`、`before_hash`、`after_hash` | — | `operation_id`、`created_at` | 0 / 空 / 空 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `weekly_plan_confirmations` | `id`、`weekly_plan_id`、`version`、`draft_id`、`draft_version`、`schema_version`、`snapshot_json`、`snapshot_hash`、`facts_json`、`facts_hash`、`note`、`confirmed_by`、`confirmed_at` | — | — | 1 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `weekly_plan_contents` | `id`、`weekly_plan_id`、`version`、`schema_version`、`content_json`、`content_hash`、`editor_profile_id` | — | `created_at` | 4 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
| `weekly_plan_operations` | — | — | `id`、`profile_id`、`request_id`、`weekly_plan_id`、`action`、`input_fingerprint`、`result_draft_id`、`result_draft_version`、`result_confirmed_id`、`result_confirmed_version`、`result_snapshot_id`、`result_token_id`、`launch_id`、`session_scope_hash`、`result_json`、`created_at` | 5 / 同 / 同 | 仅辅助状态，仍须满足原恢复合同 |
| `weekly_plans` | `id`、`profile_id`、`class_id`、`term_id`、`week_anchor_date`、`week_number_snapshot`、`term_start_date`、`term_end_date`、`calendar_revision_id`、`header_json`、`header_hash`、`current_draft_id`、`current_draft_version`、`current_confirmed_id`、`current_confirmed_version` | — | `created_at`、`updated_at` | 2 / 同 / 同 | 有效新增、删除或值变化。关联键与业务版本一起判断 |
