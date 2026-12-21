# 双教师共享周计划 · 试用存档

**2026-12-21 已暂停。** 试用入口已切换到维护响应，Web、协作实例和专用测试库已停止。保留 [现场反馈与审核记录](../docs/bootstrap/web-p2-review.md)。以下为当时的试用、验证和部署说明，重新启用和架构选择另议。

请只用测试码和模拟内容。试用入口仅共享晨谈、集体活动和四个游戏槽位。请勿输入真实姓名、幼儿资料、正式凭据或业务正文。试用数据保存在专用测试库中。个人栏目、Word、照片、备份和 AI 保持原有边界。

## 两人试一次

1. 一位老师用手机扫码，另一位用电脑打开同一 HTTPS 地址。二维码只含地址，测试码分别取得。请用不同设备或独立浏览器配置，普通标签页会共用登录状态。
2. 分别使用林老师、陈老师的一次性测试码。尚未选班时，两人都核对甲园并选中一班。已选班的身份会直接进入原班。检查学期、周次和日期。
3. 林老师填周一晨谈并保存。陈老师在页面内刷新，补充集体活动、游戏名称和日期并保存。林老师再刷新，核对整周并确认。两人分别查看同一份只读确认版。
4. 两人同时改同一栏。林老师先保存，陈老师再保存。陈老师核对两份内容并选择保留项，明确保存后，再看旧确认版是否保持原文。
5. 在另一周或另一学期核对内容是否分开。若保存时网络中断，恢复连接后先核实原操作，避免重复提交。换周前保存草稿。页面重载会丢失未保存的内容。
6. 用页面内的退出按钮结束试用。重启 Web 服务后需使用新的测试码。记录每人完成的步骤、卡住的位置、屏幕键盘是否遮挡输入或操作按钮，以及是否需要个人栏目。请勿在反馈中附带凭据。

原本机模拟版仍在 `codex/web-p1`，可按该分支的说明独立运行。两套环境互不传输周计划或登录信息。

## 独立验证

在本实验工作树根目录启动 PowerShell，使用独立的 Python 3.14 环境、uv 和 Node.js 26。以下测试使用模拟响应，无需运行数据库。试用夹具的 POSIX 权限检查需在 Linux 环境运行。

```powershell
$env:APP_DISABLE_DOTENV = '1'
$env:PYTHONUTF8 = '1'
$env:UV_CACHE_DIR = Join-Path (Get-Location) 'local-data/web-poc/p2/uv-cache'
$env:UV_LINK_MODE = 'copy'
uv sync --project web/server --frozen --python 3.14
$env:UV_PROJECT_ENVIRONMENT = Join-Path (Get-Location) 'local-data/web-poc/p2/collab-env'
uv sync --project backend --frozen --python 3.14
Remove-Item Env:UV_PROJECT_ENVIRONMENT
.\web\server\.venv\Scripts\python.exe -B -m unittest discover -s web/tests/server
.\local-data\web-poc\p2\collab-env\Scripts\python.exe -B -m unittest discover -s web/tests/trial
Set-Location web/frontend
npm ci --no-audit --no-fund
npm run typecheck
npm test
npm run build
```

## 部署边界

- 对外只提供 HTTPS 试用入口。反向代理保留 Host 与 Origin，关闭访问日志。后端提供构建完成的 `web/frontend/dist` 与同源 `/api/web`。禁止把开发服务器、桌面 API、数据库或协作管理端直接放到公网。
- 在 `web/server` 下单进程运行 `python -B -m uvicorn app:app --host 127.0.0.1 --port 18028 --no-access-log --no-proxy-headers`。设置唯一的 `WEB_TRIAL_ORIGIN` 与固定的 `WEB_TRIAL_UPSTREAM=http://127.0.0.1:18029`。Web 账号不持有数据库配置。
- 同一版本的独立协作服务在 `backend` 下运行 `python -B -m uvicorn app.collaboration.main:app --host 127.0.0.1 --port 18029 --no-access-log --no-proxy-headers`。两项服务均设置 `APP_DISABLE_DOTENV=1`，只允许回环业务连接。
- 新建独占的 MySQL 8.4 实例和空库 `kgwebp2`，仅绑定 `127.0.0.1:13329`。核对实例 UUID、账号、目标库和空库后，由专用迁移账号依次应用 `backend/migrations_collaboration/mysql` 的 0001 至 0015，然后锁定迁移账号。运行账号 `kgwebp2` 仅有该库增删改查权限。协作服务和夹具的配置由私有环境文件注入，禁止复用已有部署的配置。
- 夹具运行方法与环境变量见 [fixture.py](trial/fixture.py)。仅对已核验的新库执行一次 `seed`。用 `issue` 为指定身份签发 15 至 60 分钟内有效的一次性测试码，存入专属私有目录的新文件。a、b 供搭班试用，c、d 分别验证跨班和异园。禁止将凭据加入链接、二维码、截图、仓库或日志。
- 停用时先撤掉试用入口，停止本轮 Web、协作服务及专用数据库，保留数据卷。再次启用前重新核对实例身份、版本及来源。详见 [P2–P4 合同](../docs/specs/web-p2.md)。
