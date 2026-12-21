# 双教师共享周计划 · P1

仅供本机体验。向日葵幼儿园中一班、两位教师和第 17 周的活动都是模拟数据。请勿填写真实信息。两个页面各自记住身份，手动刷新才会看到搭班老师的修改。服务重启后恢复初始示例，浏览器重载会丢失本页未保存内容。

## 启动

在本实验工作树根目录打开两个 PowerShell 终端。使用本机 Python 3.14、uv 和 Node.js 26。首次准备依赖需要本地缓存或软件包源。下面使用独立缓存和各自目录内的环境。端口占用时先查明原因，保留原进程。

第一个终端启动内存服务。

```powershell
$env:APP_DISABLE_DOTENV = '1'
$env:UV_CACHE_DIR = Join-Path (Get-Location) 'local-data/web-poc/p1/uv-cache'
Set-Location web/server
uv sync --frozen --python 3.14 --link-mode copy
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8018 --no-access-log
```

第二个终端启动页面。

```powershell
Set-Location web/frontend
npm ci --no-audit --no-fund
npm run dev
```

在同一台电脑打开两个 [周计划页面](http://127.0.0.1:5178/)。用浏览器的设备模拟模式试用 390 像素宽度，另一页可以保留电脑宽度。结束时分别在两个终端按 Ctrl+C。

## 验证

在工作树根目录运行以下命令。接口测试在内存中完成，不需要启动两个服务。

```powershell
$env:APP_DISABLE_DOTENV = '1'
$env:PYTHONUTF8 = '1'
.\web\server\.venv\Scripts\python.exe -m unittest discover -s web/tests/server -p 'test_*.py'
Set-Location web/frontend
npm run typecheck
npm test
npm run build
```

## 两人试一次

1. 第一页选林老师，第二页选陈老师。林老师填入周一晨谈并保存。
2. 陈老师在页面内刷新，补充集体活动，给集体游戏二填写名称和日期，保存。
3. 林老师在页面内刷新，核对全周并确认。陈老师刷新后也能查看同一份确认版。
4. 两边同时改同一栏，只让林老师先保存。陈老师再保存时核对两份内容，选择需要保留的一份，再明确保存。打开之前的确认版，核对旧内容仍在。

P1 只共享晨谈、集体活动和四个游戏槽位。个人栏目、Word、真实登录、手机网络访问和线上协作均未启用。分阶段边界见 [P1 合同](../docs/specs/web-p1.md)。
