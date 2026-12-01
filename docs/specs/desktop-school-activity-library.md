# 园本活动库与教师日计划

2026-11-29 用户确认本轮范围。桌面 SQLite 继续保存教师的工作稿和内容版本。阿里云协作 MySQL 保存教师主动发表的园内副本。课程审议不参与此流程。

## 教师如何分享

1. 教师打开已保存的日计划，选择「分享到园本活动库」。如有未保存编辑，提示本次取自最近保存的内容，允许先返回编辑。
2. 默认取当前年级，可修改标题、适用年级，选填摘要、标签和教学提示。新分享默认不勾选栏目，先显示通用标题。勾选后建议标题只取已选栏目的内容。教师手动改写的标题在切换栏目时保留。教师自行勾选有内容的栏目，并可在发布预览中编辑、去名或删减文字。
3. 可分享的栏目依次是晨间活动（morning_games）、晨间谈话（morning_talk）、集体活动（group_activity）、活动后游戏（post_group_games）和下午户外（afternoon_outdoor）。只提交勾选、预览过的结构化内容。反思、今日活动状况、原始教案、儿童资料、照片、班级和日期、本地标识及 AI 对话均留在原档案。分享后原计划仍由教师自己维护。
4. 同园跨班可见。作者可把修订发布为下一版本或撤回整条活动，园内有权限的管理员可撤回。库内展示实际作者及更新时间。

## 教师如何查找和带入

日计划提供「从园本活动库查找」，五个栏目各有按栏查找入口。初次查询默认当前年级，从栏目进入再限定该栏目，可切换条件。关键词匹配标题、标签和已分享栏目内的文字。结果显示标题、作者、适用年级、栏目、更新时间和匹配摘要。可继续加载同一查询的下一批活动。详情展示所选版本的内容与教学提示。例如老师可以用「放大镜」找到在活动准备中列出这种材料的集体活动。

进入详情后，可选一个或多个栏目。从某个栏目进入默认勾选该栏。带入前逐栏对照「我已写的」和「库中内容」。空栏可直接填入，已有内容一律默认保留，含尚未保存的输入。替换每个已有栏目须逐项明确选择。应用到工作稿时按实时工作稿再核对。取消或查询失败均保留编辑现场。目标日期、班级、学期、教师、原始教案、今日活动状况、反思及其余栏目的内容与行标识保持原值。跨班导入的场地按本班可选值匹配，无法匹配时提示教师在本班重新选取。

带入只改变正在编辑的表单。已有计划点击原「保存」才创建后续内容版本，新建计划同样等到首次保存才落库。发送方游戏和分组的本地标识不得沿用。对真正带入的栏目，由本地保存事务把来源（activity_id、version_no）与目标内容版本关联，旧数据无来源照常读取和保存。作者后续更新或撤回不改已带入的计划，导出、重开、历史查看继续读取教师本地已保存的内容。

## MySQL 表与索引

沿用协作库的 ID、时间、字符集及迁移约定。以下字段名同时作为服务端与客户端对接依据。

| 表 | 字段 | 关联与查询 |
| --- | --- | --- |
| library_activities | id CHAR(32)，school_id CHAR(32)，author_teacher_id CHAR(32)，status（published／withdrawn），current_version_no 正整数，created_at、updated_at、withdrawn_at（可空） | id 主键，关联园所和教师，以 school_id、status、updated_at 支持本园列表 |
| library_activity_versions | activity_id、version_no、title、age_band（small／middle／large）、summary 可空、tags_json（字符串数组）、teaching_tip 可空、published_at | 联合主键 (activity_id, version_no)，关联活动，按适用年级筛选 |
| library_activity_sections | activity_id、version_no、section_code、section_title、content_json、content_schema_version、search_text | 联合主键 (activity_id, version_no, section_code)，外键关联版本，按栏目筛选。search_text 从该版本实际发布的栏目文本派生 |

版本追加、当前版指针及栏目写入同一事务，更新时校验预期版本。普通查找只展示本园已发布活动的当前版；打开详情时携带列表版本，确认看到的版本即为带入的版本。服务端从登录身份取得作者和园所，每次读取、修改、撤回均核对作用域。数据库不收集导入教师的本地计划、班级、日期或使用记录。

## 接口与本地存储约定

桌面经现有协作代理访问。教师端基础路径为 `/api/local/collaboration/library/activities`，服务端对应 `/api/collaboration/library/activities`。

- GET 集合接收 q、age_band、section_code、offset、limit，返回 {items,total}。条目含 id、version_no、title、age_band、summary、tags、author_teacher_id、author_name、section_codes、updated_at、snippet。
- GET /{id} 可带 version_no。详情在条目字段上增加 teaching_tip 和 sections。每个栏目为 {section_code,section_title,content_schema_version,content}。content 采用现有 adopted_content 对应栏目的值，经允许字段投影；两个游戏分组栏目为数组，其余为对象。只使用公开栏目字段。
- POST 集合接收 title、age_band、summary、tags、teaching_tip、sections 并返回详情。发布请求的每个栏目传 section_code、content 及可选的 content_schema_version。PUT /{id} 追加 expected_version_no；POST /{id}/withdraw 撤回。服务端使用稳定栏目代码生成展示名，缺省 content_schema_version 为 1。
- 管理站沿用现有管理员会话及 CSRF 校验。管理员选定园所后通过 POST /api/collaboration/admin/schools/{school_id}/library/activities/{activity_id}/withdraw 撤回活动。服务端核对该条目属于所选园所。
- 日计划新建／保存请求可附 activity_sources，按栏目代码映射 {activity_id,version_no}。保存与内容版本一致；旧客户端省略时按已有版本继承已有来源；新建缺省为空。来源不进入 Word 正文、AI 输入或分享正文。

## 验收

使用隔离 MySQL、两个同园不同班的合成教师账号和独立本机档案。甲只发表选中栏，乙可按栏目和正文搜索。乙已有已保存和未保存的文字时分别验证默认保留、取消和逐栏显式替换；核对带入前后及保存重开的逐栏数据、来源版本与原教案。作者更新或撤回后，乙既有计划可独立使用。跨园访问与其他作者编辑应拒绝。
