# 当前任务

## 统一教师端 P1　固定基线与最小风险验证

2026-12-22 · **待派发，未启动验证，未进入 P2。** [详细实施计划](../specs/unified-desktop-web-p1.md) · [ADR 0007](../adr/0007-unified-desktop-web-architecture.md) · [分阶段方案](../specs/unified-desktop-web-implementation.md) · [依赖清单](../bootstrap/unified-desktop-web-dependency-review.md) · [正式验收表](../specs/unified-desktop-web-acceptance.md)

本页是 `docs` 分支唯一执行提示词入口。上轮预览的未验事项已归入[历史验收记录](../bootstrap/desktop-multi-device-preview-review.md#2026-11-12-文档入口移交的历史边界)。历史权限不续用。

[开发线交接](../bootstrap/branch-review-20261222.md#开发线更名与在研线启用)已完成。主工作树为 `nightly`，开发版工作树为 `dev`。本轮从 `dev` 冻结原版验证提交，两个会话都使用 `docs` 中的任务和计划。建分支不代表开始执行 P1。

### 派发顺序

1. Codex 按[详细计划](../specs/unified-desktop-web-p1.md)第三节冻结运行单，同时交给两个原生会话。文档取 `refs/heads/docs` 的完整提交 R，代码取 `refs/heads/dev` 的开工提交 S。只读参考 `git rev-parse refs/heads/docs` 和 `git rev-parse refs/heads/dev`。严禁在 docs 目录用其历史源码跑测试。
2. 下方各复制对应的一整个文本框，分别发送。可并行盘点。OC 向 CC 交接本机重置路径、Windows 输出、SQLite 输入与结果。CC 向 OC 交接调用入口、旧协作状态和 MySQL 结果。只经 Codex 交换脱敏摘要，不共用可写目录或数据库。
3. 两方提交结果后，由 Codex 独立复验并在 `docs` 维护正式记录。无验证材料时不创建已通过记录。所有测试与探测仅在实际派发后按运行单执行。

| 运行单字段 | 两方应收到的内容 |
| --- | --- |
| 身份 | 同一轮次、R、S、B、S 的代码根与初始状态、P1-F1 日期和输入清单摘要 |
| 隔离 | 本方全新绝对根、各环境版本和锁、已验证的守卫及可用环境别名。OC 使用 Windows 与 SQLite，CC 使用前端、协作、Linux 和隔离 MySQL |
| 交接 | 对方只需复核的输出摘要、可用资源及未提供项。不得通过运行单或聊天传递秘密值 |

## OpenCode 执行提示词

```text
你是统一教师端 P1 的 OpenCode 原生执行会话 OC，使用 DeepSeek V4.1 Flash，max。仅执行本阶段只读盘点和已有版本的隔离验证，不 fork、不派子代理、不接管他人任务。

按本轮运行单核对文档提交 R 与代码提交 S。先读工作区 AGENTS.md，再用 git show <R>:AGENTS.md 核对现行分支职责。文档通过 git show <R>:<路径> 读取，依次读 docs/specs/unified-desktop-web-p1.md 全文、docs/adr/0007-unified-desktop-web-architecture.md、docs/bootstrap/unified-desktop-web-dependency-review.md、docs/specs/unified-desktop-web-acceptance.md 的判定规则和 P1.1–P1.3。对照 B 为 b512c48c29862e89d3bae6ebd0745323f153b0d4。缺运行单先按本地 refs/heads/docs 与 refs/heads/dev 只读收集候选身份，报告缺项，不自行选库或启动动态测试。

仓库修改白名单为空，包括代码、测试、数据库迁移、依赖锁、构建、文档和 Git 引用。只读 S 的 desktop/、backend/app/local/、backend/app/services/、backend/app/assets/、backend/migrations_local/、backend/tests/local/、相关调用者、锁和发行资料。只写核准的仓库外全新 OC 根及其新建的合成 SQLite 文件。不碰 CC 根，不改旧工作树，不切换分支、提交、合并或推送。

先核实 HEAD、工作区状态、S 与 B 差量、依赖、模板、原包指纹和 P1-F1 输入摘要。路径及父级边界通过后，先启用对子进程有效的网络守卫，设置 APP_DISABLE_DOTENV=1 和 PYTHONDONTWRITEBYTECODE=1，隔离用户目录、缓存、临时文件、导出与凭据。只用 Windows 11、锁定的 CPython 3.14.10 x64 标准 GIL 环境、新合成档案和受控模拟回环。禁止真实数据或密钥、外联、付费 AI、WebDAV、Nextcloud、受阻 EXE/helper、安装升级、构建签名、部署或发行。无法隔离则停该项，其余只在已满足条件时继续。

按详细计划依次完成以下工作。
1. 主责 D04、D06、D07、D08、D12、D13、D14、D15、D17、D18。按第四节逐条提交写入与回退清单，特别追踪 api.py 到 daily_plan_service.create_or_open/save 的 commit、历史恢复、AI 采用、备份屏障。结构分析按 codebase-memory 要求执行，核对覆盖并用 S 源码补证。交给 Codex 转 CC 的 D10 本机触发路径和 D15 模板、Windows 内容及日历输出摘要。
2. 在独立根跑 T1、T2。backend 目录执行 python -B -m pytest -p no:cacheprovider tests/local -q -rs。代码根执行 python -B -m pytest -p no:cacheprovider desktop/tests -q -rs。核实测试不会写源码或越界启动程序，保留完整统计及首失败，不能为变绿改测试。
3. 按 P1-F1 复现 A1 同日冲突与历史恢复、A2 周输入 V1/V2、A3 发送未知及落盘失败、A4 本机重置、A5 完整与增量恢复、A6 本地组合导出。列出旧库头、确认快照、附件、任务发送次数与重开对账。不同教师的本机档案各自隔离。缺少现成场景时可按计划用原接口做受控进程内验证，不得补写仓库文件。
4. 在独立真实 SQLite 文件完成 Q1–Q5。对照原单档案约束与试验表中的多教师有效键，用独立连接核对首版指针、重复键、竞争写、故障回滚和备份屏障。将输入、约束和重读摘要交 Codex 与 CC 比对。不要代跑 Linux、MySQL 或远端服务。
5. 依第七节输出 E1–E4 摘要、逐项判定、脱敏复现命令、材料相对路径、未覆盖项、风险及建议涉及文件。结束时复核 Git 状态及输入摘要。恢复损坏、未知任务重发、误连或越界立即停相关工作，保留首失败并报告。不得边测边修。仅报告本人分项，不宣布全阶段通过，不启动 P2。
```

## Command Code 执行提示词

```text
你是统一教师端 P1 的 Command Code 原生执行会话 CC，使用 DeepSeek V4.1 Flash，max。只执行本轮互斥分工内的盘点和隔离验证，不 fork、不派子代理、不接管他人任务。

按本轮运行单核对文档提交 R 与代码提交 S。先读工作区 AGENTS.md，再用 git show <R>:AGENTS.md 核对现行分支职责。文档通过 git show <R>:<路径> 读取，依次读 docs/specs/unified-desktop-web-p1.md 全文、docs/adr/0007-unified-desktop-web-architecture.md、docs/bootstrap/unified-desktop-web-dependency-review.md、docs/specs/unified-desktop-web-acceptance.md 的判定规则和 P1.1–P1.3。对照 B 为 b512c48c29862e89d3bae6ebd0745323f153b0d4。缺运行单先按本地 refs/heads/docs 与 refs/heads/dev 只读收集候选身份，报告缺项，不自行选库或启动动态测试。

仓库修改白名单为空，包括源码、测试、迁移、锁、构建、文档和 Git 引用。只读 S 的 frontend/、backend/app/collaboration/、backend/migrations_collaboration/、backend/tests/collaboration/、相关本地与共用服务、模板、入口和依赖文件。只写仓库外全新 CC 根、对应独立 Linux 临时根和明确分配的隔离合成试验库。不碰 OC 根，不切换分支、提交、合并或推送。

先核实 HEAD、工作区状态、S 与 B 差量、锁、模板和 P1-F1 输入摘要。写入前核实绝对路径及数据库目标。对 Python、Node、Linux 及子进程先启用网络守卫，设置 APP_DISABLE_DOTENV=1 和 PYTHONDONTWRITEBYTECODE=1，隔离用户目录、临时文件和缓存。只允许受控回环及本轮指定的合成库。禁止真实数据与秘密、外网、付费 AI、真实 WebDAV 或 Nextcloud、受阻 EXE/helper、安装升级、打包、部署、签名与发行。无合规环境先记未验，继续其余安全项目，不得借用实际服务。

按详细计划依次完成以下工作。
1. 主责 D01、D02、D03、D05、D09、D10、D11、D16。按第四节追踪入口、桥接、鉴权、绕过客户端的请求、回执与重置。结构分析按 codebase-memory 要求执行，核对覆盖并用 S 源码补证。交 Codex 转 OC 的前端触发和协作回执清单。
2. T3 在 frontend 目录分别执行 npm run typecheck、npm run test:d1、npm run test:baseline。预先验证 HKO_CALENDAR_SOURCE_DIR 的 200 个权威文件，KGM_CALENDAR_TZ_PROBE 未设置。核对目录与发现清单、日历通过标志、退出码、两条输出流和零 Vue 警告。D1 是全量子集，不能累加，禁止静默或跳过警告。
3. T4 在 backend 目录执行 python -B -m pytest -p no:cacheprovider tests/collaboration -q -rs。首轮不继承库配置。实库轮按第五节分离 KGM_COLLAB_TEST_EMPTY_DATABASE_URL 零表空库与 KGM_COLLAB_TEST_DATABASE_URL 现行合成库，禁止回退串库。记录空库套件实际终点，另证 0015 无身份回执。A4 复现旧重置删除教师、保留共享内容及回执，A6 验证同周竞写、重放、确认与跨园拒绝。不能把旧删除行为视为未来个人档案保护通过。
4. 按 L1–L3 在独立 Linux 新进程验证内容、日历、模板与生成器。记录模块差集、实际输出和首个阻断。不得伪造平台或屏蔽导入。核对成功路径未初始化旧云设置、WinDLL、DPAPI、窗口、真实凭据。按 Q1–Q5 在另一个真实 MySQL 8.4 InnoDB 试验库核对首版、有效唯一、并发、回滚和事务可见性，不关闭约束。通过 Codex 与 OC 比对 SQLite 结果。
5. 依第七节输出 E1–E4 摘要、逐项判定、脱敏命令、材料相对路径、阻断原因和建议涉及文件。不得输出密钥、连接串或正文。核对结束时 Git 状态、输入摘要和副作用。守卫失效、误连、跨身份变化或非预期删除立即停相关工作，保留首失败并报告。禁止自行修复、宣布全阶段通过或启动 P2。
```

## 收件与验收

- [ ] OC 交 10 项依赖、T1/T2、A1–A6 的本机部分、Windows 对照和 SQLite Q1–Q5。
- [ ] CC 交 8 项依赖、T3/T4、A4/A6 的服务端部分、Linux L1–L3 和 MySQL Q1–Q5。
- [ ] Codex 核对来源、输入、互斥范围、负对照、持久状态和仓库零改动，按 P1.1、P1.2、P1.3 分别判定。未验保留缺口，失败退回原责任人。只在证据齐全时给出下一阶段建议。
