# P1 双教师共享周计划 · 本机模拟合同

本轮只在 codex/web-p1 的独立工作树验证交互。遵循 [ADR 0007](../adr/0007-web-poc-isolation.md) 和 [分阶段方案](web-poc.md)，以下是 P1 两端的共同约定。仅模拟，禁止填写真实信息。服务重启清空，页面重载须重选身份。无需账号、真实服务器、持久化、个人栏目、AI、导入或导出。

## 同源接口

开发入口 http://127.0.0.1:5178 ，仅将 /api/web/ 代理到 http://127.0.0.1:8018 ，端口严格固定，均只监听回环。JSON UTF-8，禁止缓存。下列路径均以 /api/web 为前缀。仅限本机模拟阶段，每个页面用内存中的随机短期会话，通过 Authorization: Bearer <token> 传递，避免同浏览器两个标签串号。拒绝异源写入，禁止把正文和令牌放入地址、日志或持久存储。无外部资源与请求。

- POST /session 传 {"teacher":"a"}，可选 a 林老师、b 陈老师，同属向日葵幼儿园 · 中一班。另有 c 同园异班、d 异园，仅用于拒绝测试。返回 {token,teacher,name,school,class_name}。DELETE /session 仅退出当前会话。
- W = /classes/sun-1/weekly/autumn-26/2026-12-21 。固定 2026 学年第一学期第 17 周，周一至周五 12.21–12.25。GET W 返回 Week，形状为 {class_id,term_id,week_start,class_name,term_name,version,content,confirmations}。version 为整数。初始 v1，周一晨谈留空，其他日期和游戏有贴近冬季的合成示例与留白。
- content = {days,games}。days 按顺序五项，每项 {date,morning_talk_topic,group_activity_theme}，日期为 ISO 字符串，正文均为字符串，可空，各至多 2000 字。games 固定四键 collective_1、collective_2、free_choice_1、focus_area，中文分别为集体游戏一、集体游戏二、自选游戏、重点区域。每键为 null 或 {name,date}，名称非空且至多 200 字，日期为本周五日之一或 null。拒绝其他字段和无效日期。
- POST W/save 传 {request_id,expected_version,content}，返回 Week。POST W/confirm 只传 {request_id,expected_version}，返回 Snapshot。保存基于版本原子递增。确认只冻结已保存版，不推进草稿版本，同一草稿版本不重复生成确认版。
- confirmations 为摘要数组，最新在前。摘要 {confirmation_id,confirmation_version,version,confirmed_by,confirmed_at}，确认序号从 1 起，version 指草稿版本，confirmed_by 为教师显示名，时间为含时区 ISO 字符串。GET W/confirmations/{confirmation_id} 及确认返回的 Snapshot 为摘要加 content。所有历史确认均可从双方重读，内容深拷贝。
- request_id 为浏览器生成的 UUID。GET W/operations/{request_id} 仅对原操作者返回 {kind:"save"|"confirm",result:Week或Snapshot}。相同请求重放返回原结果，同编号不同操作或正文拒绝。所有路径检查身份和班级、学期、周。401 会话无效，403 拒绝，404 无记录，409 版本冲突或编号复用，422 数据错误。错误响应为 {detail:字符串} 或验证错误数组。

## 验收

1. 两个独立会话选甲、乙。手机窄屏按天编辑、随时看整周，桌面默认整周核对并能进入编辑。能看园所、班级、教师、周次和保存状态。甲保存周一晨谈，乙主动刷新并补集体活动与游戏名称、日期。甲刷新并明确确认，双方能核对同一只读快照。再改草稿、再次确认后，旧快照仍可打开。
2. 乙在旧版编辑，甲先保存。乙保存冲突时保留本人输入和最新内容，展示差异，避免整周误覆盖。教师明确处理后才能再次保存。防止未保存刷新、退出或切换丢稿。保存确认期间避免重复提交和覆盖新输入。
3. 网络失联或结果未知时保留输入和原编号，先查原操作，不能假报成功、自动重写或换号重发。测试会话过期、异班、异园、编号复用、并发、重新启动和历史快照隔离。
4. 约 390 像素和宽屏验证，记录实测视口与限制。无真实身份或业务文件、桌面依赖、网络外联和桌面发行改动。独立锁文件、测试、构建均在 web/ 内，证据限本树 local-evidence/web-poc/p1/。P2 的真实会话、成员变更和服务联调待另立任务。
