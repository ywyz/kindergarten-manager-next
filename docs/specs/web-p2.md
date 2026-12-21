# 教师共享周计划 P2–P4 隔离试用合同

**已存档。** 2026-12-21 按用户决定暂停部署和开发。以下保留试用时的合同和后续需求，未决定下一套架构。

工作树 codex/web-p2。P1 保留在原分支和工作树。新树从 e93ff17 单向合入 dev/0.1@71f51ad，合并基线 5255c95。仅 web/ 与相关文档变更。遵循 [分阶段方案](web-poc.md)。所有身份、加入码、班级、学期和正文仅限本轮合成数据。不得连接在线或个人环境。不得改动原 frontend、backend、desktop 或发布链。

## 部署与责任

- A OpenCode 仅 web/frontend、web/tests/frontend。主入口直接进入新试用，保留按天编辑、整周、冲突和回执。P1 的直接点击身份不再提供。页面所需身份、周次、班级、日期、学期、字段与版本来自服务。手机和宽屏都要可用。
- B Command Code 仅 web/server、web/tests/server。用原锁 FastAPI、Python 标准库 HTTP 客户端，入口 web/server/app.py 的 app，产物为 web/frontend/dist。FastAPI 仅提供页面静态资源及同源 /api/web，禁止任意代理、CORS、外部依赖或缓存敏感响应。移除旧模拟身份入口。Web 进程不访问数据库，不导入桌面或 backend。仅允许指定上游，杜绝跟随重定向、环境代理和正式地址。会话、令牌仅驻留进程，重启后重新登录。独立单元测试用合成上游并禁外联。
- C 独立试用夹具仅 web/trial、web/tests/trial。使用本树 backend/uv.lock 的独立环境。协作服务使用本树既有 app.collaboration.main:app。经现有迁移建立新 MySQL 8.4 专用合成库，仅连本次试用独占的回环实例。严禁环境回退、迁移旧库、全局清理、输出凭据或正文。本机临时材料位于忽略目录 local-data/web-poc/p2，服务器另设私有配置、数据卷和专用账号，均禁止加入 Git。Codex 负责隔离环境准备、独立验证、文档与 Git。

本地 HTTPS 默认 Origin 为 `https://127.0.0.1:8443`。获准的试用入口采用 Caddy 终止 TLS，443 反代至回环 Web 服务，使用 `WEB_TRIAL_ORIGIN` 显式指定唯一来源。请求 Host 需匹配，登录和写入强制校验 Origin，禁止信任转发头。上游仅限显式 `WEB_TRIAL_UPSTREAM=http://127.0.0.1:18029`，无配置拒绝启动。上游前缀 `/api/collaboration`。独立 MySQL 端口 13329。试用不开放 Vite 或上游端口。试用服务禁访问日志，设置 `APP_DISABLE_DOTENV=1`。单元测试禁外联。双端联调仅允许本轮获准的 HTTPS 入口，服务端业务连接仅限上述回环地址。

## 浏览器合同

1. API 前缀 /api/web，UTF-8 JSON。POST /session 仅传 {code:字符串} 兑换一次性加入码或恢复码，GET /session 读当前会话，DELETE /session 仅注销本 Web 会话（204）。登录、读取及 PUT /me/class 均返回完整 Context。禁止把令牌、加入码、正文放入 URL、日志或持久存储。前端同源 credentials，所有已认证请求（含 GET 周计划）带 X-CSRF-Token: Context.csrf，防止另一标签登录后旧页面混用身份。GET /session 和 POST /session 不需此头。短期会话 Cookie HttpOnly、Secure、SameSite=Strict、Path=/。退出不能撤销教师所有令牌。登录失败不得丢弃未保存内容。
2. Context = {teacher_id, name, school, class_id, class_name, classes, terms, csrf}。ID 均是 UUID 字符串，无班时 class_id、class_name 为 null，terms=[]。classes 为 [{class_id,display_name}]，terms 为 [{term_id,name,start_date,end_date}]，日期 ISO。未绑定时由教师选择，确认后 PUT /me/class 仅传 {class_id}，已绑定禁止改班。上游依次用 /redeem、/me、/classes、/me/class、/me/class/promotion。班级与权限以当前服务为准，每次读写验证。拒绝过期、成员失效、异园异班和越界学期周。不同教师使用独立浏览器上下文。
3. W = /classes/{class_id}/weekly/{term_id}/{week_start}，ISO 周一。GET W、POST W/save、POST W/confirm、GET W/confirmations/{id}、GET W/operations/{request_id} 的浏览器请求和响应保持 [P1 形状](web-p1.md)，除身份外不再硬编码。保存与确认的 request_id、expected_version 原样传递。回执 {kind,result} 只限原操作者。上游仅提供最新 confirmation，浏览器仍收 confirmations 数组。Web 可按班、学期、周在内存仅保留已见的摘要 ID，历史重读必须向上游按当前权限验证。只承诺本次运行中已见的历史列表。确认人显示经验证的教师名或“搭班老师”，无须泄露 UUID。所有内容必须由上游权威版本产生。上游服务器保存和确认附加字段剔除，禁止透传任意内容。
4. 同步支持空周 version=0。未保存不得确认。展示周一到周五且仅限完整落在学期内的工作周，第一周为首个完整工作周。默认选择包含当前日期的学期、本周，超出时选择可用邻近周；两套合成学期覆盖 2026-08-31 至 2027-01-29 和 2027-02-22 至 2027-06-25。上游 days 可空、非连续、字段 null，Web 补齐五天和四槽，null 文本转空串，日期动态。拒绝越界及未知字段，避免静默覆盖无法表示的上游内容。
5. 登录口令错误 401 或 422，登录后身份失效 401，越权 403/404，冲突 409，验证错误 422，超时/无法确定操作结果 502/503/504。错误 {detail:简明中文}。不回显敏感内容。会话过期后重登同一身份才能恢复本页草稿，禁止跨账号、班级或周复用。保留未保存提醒、差异选择、未知操作先查原回执、禁止自动重发。切换周或学期须防止误丢草稿、请求串周、迟到响应覆盖。刷新说明是主动刷新，无推送。
6. 入口显眼提示隔离试用、只用模拟数据。禁止输入正式凭据。手机可方便粘贴加入码、选择班级与学期、切周。搭班教师分别登录。无个人栏目、照片、AI、备份、Word、换班、升班或管理界面。

## 验收顺序

P2 为隔离库、既有协作服务及 Web 联调。双教师选同班，核对保存与旧版、历史快照、过期、退出、跨班与异园、两学期与至少两周、未知结果和服务重启。P3 为独立 HTTPS 入口、双端及弱网、软键盘和退出回退。P4 记录完成情况、卡点、实测范围和下一步。实机与模拟视口、技术结果与教师反馈分别登记，未收到的反馈不得推定。

## P4 决定的后续范围

根据[双端试用反馈](../bootstrap/web-p2-review.md#p4-现场反馈与决定)，下一阶段优先补全可交付的共享周计划。下列要求尚未进入 P2–P4 的代码。

1. 本周主题和本周重点、环境创设、生活习惯、家园共育四栏均由同班两位教师共同编辑。与已有共享内容同周、同版保存。跨端改同一项时核对两方内容，禁止静默覆盖。
2. 确认时固定完整周计划。两端按同一确认编号导出同一份 Word。新草稿或新确认不得改写此前确认版。文件生成与浏览器保存成功分别验收。
3. 按 [桌面周计划规格](desktop-weekly-plan.md)核对生活习惯与习惯文化、家园共育与家园合作的模板对应关系。现有桌面个人内容继续留在原处。后续单独设计共享接口、版本兼容、模板及权限，并使用独立合成库验证。
