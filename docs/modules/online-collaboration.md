# 在线协作 Contract

本模块记录同班在线协作的当前实现边界。产品决定见 [ADR 0005](../adr/0005-optional-online-class-collaboration.md)，实施与联调证据见 [在线协作合成联调](../bootstrap/online-collaboration-integration-review.md)。本文件是模块合同，不是历史执行提示词。

## 教师使用的协作服务

本轮 Windows 签名预览使用正式协作服务，地址为 `https://manager-next.ywyz.tech`。兑换前核对桌面显示的服务地址与管理端签发地址。Windows 登录凭据按本地档案和服务地址分别加密保存，重开时由对应服务重新核实。[教师反馈复验](https://github.com/ywyz/kindergarten-manager-next/blob/706dd3a572d4b1acd4b60b6b9ed560d63d225af6/docs/bootstrap/desktop-feedback-20261210-review.md)

## 一次性码的签发服务

兑换时请核对桌面端显示的协作服务地址与管理员签发时使用的站点。首次加入码和换机恢复码仅在签发它们的服务有效。桌面端向当前服务提交一次；若服务拒绝，界面显示当前服务地址，便于管理员核对来源及有效期。管理页源码支持单独复制兑换码。[合成验证及部署范围](https://github.com/ywyz/kindergarten-manager-next/blob/706dd3a572d4b1acd4b60b6b9ed560d63d225af6/docs/bootstrap/desktop-feedback-20261209-review.md)

## 职责与数据归属

- 桌面个人业务仍以本地 SQLite 和受管业务文件为权威；在线服务只保存同班共享的身份、班级关系、班级游戏配置、共享周计划、园内分享的集体活动、教师主动提交的反馈与答复，以及提示词发布记录。
- 幼儿档案、照片、个人记录、个人 AI 指导、日计划正文和 Word 文件留在本地。共享周计划只投影晨谈、集体活动及游戏槽位所需的名称和日期；本地 Word 由桌面按已确认共享快照组装。
- 教师明确选择在线模式后才连接协作服务；离线或断网不自动把同一份在线周计划改写为本地继续编辑。换机和模式切换分别操作。
- 服务端数据库在私有网络内由服务端连接，桌面不持有数据库账号。当前联调环境使用 MySQL 8.4；早期 PostgreSQL 首段仅为历史提议。

## 身份、加入与选班

11 月 30 日教师确认了个人重置和自动分享的范围。已同意分享的日计划在本地保存成功后自动更新对应的园本活动，重开编辑器和重试同一版本都应指向同一份活动。上传使用园本库允许公开的栏目。个人原始教案、反思和儿童资料保存在本机。

设置中的「重新开始」应清理本系统服务器上的本人数据及关联，并保留同事的个人记录和已经发布的园本活动、班级共享周计划。教师自己在第三方保存的 Word、备份和 Nextcloud 待办由教师管理。完成回执须覆盖本机和已经连接的协作端。实现与部署进度见[本轮复验](https://github.com/ywyz/kindergarten-manager-next/blob/706dd3a572d4b1acd4b60b6b9ed560d63d225af6/docs/bootstrap/desktop-feedback-20261130-review.md)。

本人账号、登录凭据、恢复码、个人游戏配置和可识别本人的操作回执随清空移除。共享周计划和园本活动解除署名，同事已导入的游戏配置、班级升班历史继续可用。服务器若已完成清空但桌面未收到响应，桌面重开后使用随机请求编号和专用验证值核对结果。若操作尚未完成，桌面保留本机档案，提示教师重新连接原账号后继续。

- `POST /api/collaboration/redeem` 兑换管理员签发的 `join` 或 `recovery` 一次性码。兑换只绑定教师与园所身份，不自动选班；恢复码直接读取仍然有效的原班。
- 教师身份来自已认证会话。`GET /api/collaboration/me`、`GET /api/collaboration/classes`、`GET /api/collaboration/me/class`、`PUT /api/collaboration/me/class` 和 `DELETE /api/collaboration/me/class` 用于读取身份、列出班级、读取当前成员关系、自主选班和退出当前班。
- 同园同班按稳定班级 ID 自动配对；`GET /api/collaboration/classmates` 只返回同一班级的可见搭班信息。不得通过同名班级跨班取配置。
- 加入码、恢复码和管理员会话不随桌面档案保存。桌面页面不保存教师凭据。首次连接或兑换成功后，Windows 客户端在独立凭据目录中用当前用户的 DPAPI 保护教师凭据，按协作服务和本地档案隔离。凭据不进入业务数据库、导出文件或档案备份。
- 重新打开同一档案，首次查询协作状态时向原服务核对教师、园所身份。核对成功后显示已连接，当前班级以服务端为准。临时断网时保留重试机会。主动断开、凭据失效或清空账号后清除对应记录。旧版退出后未保留登录状态的教师，升级后需重新连接一次。切换预览与正式服务、换机或更换 Windows 用户时需重新连接。[12 月 8 日复验](https://github.com/ywyz/kindergarten-manager-next/blob/706dd3a572d4b1acd4b60b6b9ed560d63d225af6/docs/bootstrap/desktop-feedback-20261208-review.md)

## 班级游戏配置

- `GET /api/collaboration/game-config` **只读取本人已保存配置**，不返回搭班教师配置正文；搭班配置版本通过 `GET /api/collaboration/classmates` 读取。`PUT /api/collaboration/game-config` 保存本人配置。
- `POST /api/collaboration/game-config/preview` 预览另一教师配置的带入差异；教师明确确认后 `POST /api/collaboration/game-config/confirm` 才写入本人保存版本。来源版本变化时重新预览，取消不改变本人配置。原操作可用 `GET /api/collaboration/game-config/operations/{request_id}` 查询。

## 园所与班级显示名称

- 管理员在 `/admin` 维护园所和班级显示名称。园所列表为 `GET /api/collaboration/admin/schools`，园所内的班级列表为 `GET /api/collaboration/admin/schools/{school_id}/classes`。园所和班级的对应 `PATCH` 路径接收 `expected_name` 与 `new_name`，写入要求管理员会话和 CSRF 校验。
- 名称更新保留园所 ID、班级 ID、班级号、教师绑定及学期内的年级。原名称已变化时返回 409，已保存到目标名称的请求可重放，其他园所的班级 ID 返回 404。教师刷新园所身份、班级目录、当前班级或当前共享周时读取最新显示名称。
- 迁移 `mysql/0006_class_display_override.sql` 在 0005 后为班级增加可空显示名称覆盖。历史行默认为空，按既有班级名和升班规则显示。管理员明确设置的名称单独保存，已确认共享周仍使用其确认时冻结的班名。

## 删除园所、教师和班级

管理员在管理站选择园所、教师或班级后可执行删除。服务端在同一事务中检查所属园所和关联记录。空对象可以彻底删除。已有成员、兑换码、共享配置、周计划或其他历史记录时，页面先显示关联情况。管理员可取消，或再次确认停用并隐藏。停用保留对象的稳定 ID 及历史共享记录。

停用教师会撤销登录令牌。停用园所后，该园教师的在线协作入口关闭。停用班级后，教师可以重新选班。管理操作要求有效的管理员会话与 CSRF 校验。迁移 `mysql/0009_entity_deletion.sql` 为三类对象分别增加可空停用时间，原有记录继续有效。

## 升班与学期名称

- `GET /api/collaboration/me/class/promotion` 返回当前班级、年级、版本和可选学期项。学期项含 `term_id`、`name`、`start_date`、`end_date`。
- `POST /api/collaboration/me/class/promotion` 提交 `request_id`、`class_id`、`expected_version`、`target_grade`、`effective_term_id`；回执保留稳定班级 ID、班名、年级、版本和生效学期。
- `GET /api/collaboration/me/class/promotion/operations/{request_id}` 按原请求读取升班回执。失效基准返回 409，未知提交只按原请求查询。桌面沿用未决和关闭保护。按上海日期到达生效学期后更新年级及默认班名，班级 ID 保持稳定。
- 管理员通过 `GET /api/collaboration/admin/schools/{school_id}/terms` 读取学期，通过 `PATCH /api/collaboration/admin/schools/{school_id}/terms/{term_id}` 提交 `expected_name` 和 `new_name` 更新园所学期名称。更新要求 CSRF 管理员会话；陈旧 `expected_name` 返回 409，学期 ID 和日期保持不变。
- 已连接在线班级的教师可在设置页点击“读取园所学期名称”。起止日期唯一匹配时可预填本机表单，已有自定义名称保留。教师可编辑名称，再按本机预览和确认流程保存。
- 游戏观察和本机周计划可从指定历史版本预览并另存为当前本机学期名的确认版本。旧确认保留自己的名称、内容和日期，本机周计划工作草稿保留。一对一倾听沿用记录创建时的学期名称。在线共享周使用园所学期名称，确认时冻结该名称。

## 阿里云数据库的用途

现有管理站和协作 API 通过 ECS 私网访问阿里云 RDS MySQL。园所、教师身份、班级成员关系、班级游戏配置、共享周计划及确认快照由服务端统一保存。管理员还在管理站发布提示词版本、查看教师主动提交的反馈和附带的诊断事件。管理员可答复反馈并独立标记处理状态。教师凭该档案持有的私密回执查询进展，已取得的答复可在本机离线查看。桌面通过 HTTPS 访问业务 API，教师无需配置数据库账号。[部署联调记录](../bootstrap/online-collaboration-integration-review.md) · [在线反馈规格](../specs/desktop-webdav-and-online-feedback.md)

如果后续要进一步利用这台数据库，优先考虑已有共享业务。例如，管理员可以按版本和错误码统计反馈，将同一版本反复出现的 WebDAV 恢复故障集中处理。此类统计可直接使用现有反馈字段。若需要园所级的共享模板或管理操作历史，应先确认谁可发布、谁可查看和保留多久。以上是后续选项。教师个人档案、照片与计划正文继续由本地档案管理，换机恢复使用教师选择的备份位置。

## 园本活动库

2026-11-29 确认同园不同班的教师可以查找彼此主动发布的日计划栏目。协作服务保存活动条目、不可变版本和栏目正文，从认证会话取得园所与作者。个人工作稿、原教案和反思由教师本地管理。云端与本地字段、接口及带入规则见[园本活动库规格](../specs/desktop-school-activity-library.md)。

## 共享周计划

共享周路径为 `/api/collaboration/classes/{class_id}/weekly/{term_id}/{week_start}`，`week_start` 为 ISO 周一，服务端按园所学期范围和成员关系授权。

- `GET` 返回 `class_id, term_id, week_start, class_name, term_name, version, content, confirmation`。共享内容为 `{days, games}`；日项含 `date`、`morning_talk_topic`、`group_activity_theme`；游戏槽位固定为 `collective_1`、`collective_2`、`free_choice_1`、`focus_area`，各项为空或 `{name,date}`。
- `POST /save` 接受 `request_id`、`expected_version`、`content`，返回同一读取形状加 `request_id, replayed`。保存用显式基准版本和原请求 ID；冲突或断线保留教师输入，读取服务端版本后再明确保存。
- `POST /confirm` 接受 `request_id`、`expected_version`，冻结当时的班名、学期、共享字段和确认版本。返回形状含 `confirmation_id, confirmation_version, version, class_id, term_id, week_start, class_name, grade, term_name, content, confirmed_by, confirmed_at`。
- `GET /confirmations/{confirmation_id}` 重读确认快照；`GET /operations/{request_id}` 读取原操作回执。任一仍有本班权限的教师可确认最新已保存共享版本。
- 桌面通过本地受限代理 `/api/local/collaboration` 的同后缀访问上述服务端路径；不得把本地周计划正文、照片或 Word 文件上传到共享服务。
- 本地 Word 路径为 `GET /api/local/collaboration/classes/{class_id}/weekly/{term_id}/{week_start}/confirmations/{confirmation_id}/word`；可选查询参数 `weekly_plan_id` 与 `local_draft_version` 必须成对传入。服务端只返回确认版共享字段、班名、学期和确认版本；本地主题、栏目和材料只由桌面 Word 组装，不上传本地正文或文件。共享周计划的服务端确认不改变本地 SQLite 中原有周计划、历史版本或教师本地栏目。

## 提示词发布与客户端信任

- 管理端基路径为 `/api/collaboration/admin/prompt-releases`。`GET` 返回 `{editable,drafts,releases,latest}`；`POST /drafts` 接收 `{changes,notes}`；`POST /preview` 接收 `{draft_id}` 生成预览；`POST /stable` 接收 `{preview_sequence}` 将指定预览转为正式；`POST /rollback` 接收 `{target_sequence,expected_stable_sequence}`，使用目标正式版内容签出更高发布序号。写操作要求管理员 CSRF。
- 草稿冻结完整有效内容并记录正式基准；正式发布复用预览的确切指导内容，拒绝落后基准；回滚不重放旧序号。每个发布项的 `release_sequence`、渠道、默认修订和内容身份必须一致。
- 静态签名包路径为 `/prompt-packages/{channel}/v{release_sequence}-{sha256}.json`，清单为同目录 `latest.json`；`preview` 和 `stable` 是唯一渠道。清单签名为 Ed25519，签名域为 `b"kgm-prompt-manifest-v1\n"` 加不含 `signature` 的规范 UTF-8 JSON，签名为标准 base64；字段严格为 `format_version,channel,release_sequence,package_sha256,key_id,signature`，包按原始字节 SHA-256 和签名验证。
- 版本包是不可变文件，缓存策略为 `public, max-age=31536000, immutable`；清单和管理响应为 `no-store`，成功发布后才更新清单。客户端只从固定受信任 HTTPS 来源读取一个渠道，禁止重定向；渠道、序号、key id、包摘要或签名不符均拒绝。
- 历史待发草稿覆盖 7 项任务、19 个字段，已通过线上允许列表校验；模块目录不止该草稿，测试渠道现存预览 v9 和正式 v11，草稿尚未发布。普通签名 `20261114` 构建尚未嵌入提示词包来源及验签公钥，后续自动接收前必须配置发行信任；现有 v9/v11 的签名与包摘要已在真实 HTTPS 上核对。
- 11 月 29 日修复分支将桌面普通发行的提示词来源固定到 `https://manager-next.ywyz.tech` 的 stable 渠道。程序内固定 Ed25519 公钥，随包声明须与其匹配。源码与独立冻结环境分别复核了来源、渠道、公钥、清单、包摘要和默认修订。11 月 30 日正式 v13 将五类任务的指导文字同步到签名版内置修订。该版 EXE 可从 stable 渠道获取并启用新包，重开后沿用。[签名版实测](https://github.com/ywyz/kindergarten-manager-next/blob/706dd3a572d4b1acd4b60b6b9ed560d63d225af6/docs/bootstrap/desktop-feedback-20261129-review.md#11-月-30-日正式提示词-v13)

## 数据、失败与验证边界

- 本地 SQLite 仍保存个人档案、班级/学期设置、日计划、周计划本地栏目、观察、照片、AI 任务、历史和导出记录。在线服务保存同班共享内容、稳定身份、班名/学期快照、管理员记录和提示词发布记录。
- 网络失败、版本冲突、未知回执和关闭中断分别处理；未知写入只按原请求 ID 查询，不自动重复保存、确认、升班或兑换。在线失败不删除本地原文。
- 现有证据为隔离 RDS MySQL 8.4、独立 HTTPS 站点、两个独立 WebView2 档案和合成数据；实际第二台物理设备、安装包跨设备和正式生产数据迁移仍需单独验收。详细首失败、回执和测试数字见 [联调核查](../bootstrap/online-collaboration-integration-review.md)。
