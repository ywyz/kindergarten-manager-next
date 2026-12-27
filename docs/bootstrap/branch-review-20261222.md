# 分支现状审查与调整清理方案

> 2026-12-27 增补了只读用途的 [archive/unified-desktop-web-20261227](unified-desktop-web-archive-20261227.md)，只保存 F41。以下分支清理清单保留原日期，当前路线见 [ADR 0008](../adr/0008-windows-local-first-and-webdav.md)。

2026-12-22 · [已确认的分支职责](../specs/unified-desktop-web-architecture.md#十四-版本与发行管理) · [P1 详细计划](../specs/unified-desktop-web-p1.md) · [当前任务](../tasks/current.md)

**第四批复核与清理已完成。** 本地分支由 38 个减至 7 个，远端由 21 个减至 5 个。25 个工作树全部保留。见[审核决定](#审核决定)、[第一批](#第一批清理结果)、[第二批](#第二批清理结果)、[第三批](#第三批清理结果)和[第四批清理结果](#第四批清理结果)。下方原审查保留清理前的数量、名称和当时的建议。

**分支调整已完成。** 本地和远端的开发版均为 `dev`，主工作树已切到 `nightly`。当前共 8 个本地分支、6 个远端分支。见[开发线更名与在研线启用](#开发线更名与在研线启用)。

## 现场结论

快照取自首次推送 `docs` 至 `5c3bd03` 后、本报告提交前。当时远端默认分支为 `main`。本报告自身只会使 `docs` 继续前进，重算差量时使用新的远端快照。

| 检查 | 结果 |
| --- | --- |
| 本地与远端 | 本地 38 个，Git 实查远端 21 个，GitHub 分支接口同为 21 个。同名 21 对提交完全一致，仅本地 17 个，仅远端 0 个。符号引用 `origin/HEAD` 不计入 |
| 正式版与开发版 | 本地、远端的 `main`、`dev/0.1` 都在 `b512c48c29862e89d3bae6ebd0745323f153b0d4`。远端正式标签和 [正式发行 v1.0.4](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.4) 指向该提交。`v1.0.4-test.20261222v1` 也指向它，正式与预览发布物仍独立保留 |
| 祖先关系 | 35 个本地分支的尖端等于或已包含于 `main` 和 `dev/0.1`，含这两条主线自身。全部 27 条本地、16 条远端 `fix/*` 均已包含。另有独有提交的是 `docs`、`codex/web-p1` 和 `codex/web-p2` |
| GitHub 协作 | 查询时开放 PR 为 0，分支列表未返回受保护分支，可见的仓库规则集为 0。实际清理前重新检查 PR、规则、在途会话、外部构建和部署依赖。不能凭接口结果推定任何写入权限 |
| 工作树与 stash | 25 个工作树中 12 个绑定分支，13 个为分离 HEAD。6 个有改动或未跟踪项。另有 1 份 stash。所有分离 HEAD 的提交均已在主线历史中，未提交文件须独立处理 |
| 上游跟踪 | 3 个正确跟踪，12 个配置的上游已不存在，22 个未设，其中 17 个有同名远端。另 1 个误跟踪了相邻修复分支。跟踪配置与是否已合并分开判断 |

## 当前分支布局

2026-12-22 完成切换。主工作树是本机最初检出仓库的目录，默认分支由远端 HEAD 指定，两者各自独立。

| 分支 | 职责 | 当前用法 |
| --- | --- | --- |
| [main](https://github.com/ywyz/kindergarten-manager-next/tree/main) | 已确认的正式版 | 远端默认分支。保留正式版工作树，按发行决定接收已验收内容 |
| [dev](https://github.com/ywyz/kindergarten-manager-next/tree/dev) | 开发版与集成 | 旧开发线已更名，继续使用原开发集成工作树。P1 开工从这里冻结待验提交 S |
| [nightly](https://github.com/ywyz/kindergarten-manager-next/tree/nightly) | 正在开发的代码 | 从 `dev` 同一提交建立，当前主工作树检出。完成当轮验证后按授权整合到 `dev` |
| [docs](https://github.com/ywyz/kindergarten-manager-next/tree/docs) | 文档 | 继续使用独立工作树。正式规格、[当前任务](../tasks/current.md)及结果记录在此维护 |
| `fix/<问题>` | 修复版 | 按问题从受影响版本建立。验证后分别核对正式版、开发版和在研版是否需要接收 |

分支创建不会启动 P1、合并、自动构建或发行。历史记录中的 `dev/0.1` 保留当时的来源身份。旧分支切换提案见[调整前的历史版本](https://github.com/ywyz/kindergarten-manager-next/blob/5bb57e7038b3dd5c9cd66672e31ac1ac13bce3ad/docs/bootstrap/branch-review-20261222.md#建议的分支布局)。以下分组和计数对应清理前的审查快照。

## 分批清单

各组互斥。下表计数为本地名称数和其中同名的远端名称数。删除本地引用、删除远端引用、移除工作树分别审批和核验。

| 组别 | 本地 / 远端 | 建议处理 |
| --- | ---: | --- |
| 保留 | 3 / 3 | 稳定、开发、文档三条现有主线继续使用 |
| A | 12 / 12 | 第一批，已合并且没有工作树占用的同名修复分支。逐项复核后可清理两端，远端处理时保留本地恢复依据 |
| B | 10 / 0 | 第一批，仅本地、已合并、无工作树的修复分支，单独清理本地引用 |
| C | 2 / 0 | 第二批，已合并的历史设计和活动库分支，复核原轮次归档后再撤本地名称 |
| D | 4 / 3 | 延后。四个工作树的常规状态干净，但均有被忽略的路径。先核验日志、环境、输出及是否还在使用 |
| E | 2 / 1 | 暂停。当前主工作树与早期 Web 工作树均有未提交资料，先逐文件归属和保存 |
| F | 3 / 0 | 暂留。两条仍被构建流程引用，另一条占用历史归档工作树 |
| G | 2 / 2 | 冻结留存。两条旧 Web 试验分支含主线没有的提交，保留试用证据与原型，不并入统一架构 |

**数量预估。** 只执行 A+B 且不新建分支时，本地 38 → 16，远端 21 → 9。再批准 C 后本地为 14。新增 `nightly` 需另计。以下是本次完整快照，不可按前缀批量执行。

### 逐分支对照

**清理前快照更正。** 原表按名称相符将 12 条已不存在的同名上游误标为“正确”。本表已按实际远端更正为“上游已无”。其中 B 组 7 条随本地分支清理，其余 5 条仍保留。12 月 10 日分支原误跟踪 12 月 9 日，两者均已按各自真实提交完成清理。

“主线独有 / 本支独有”来自 `git rev-list --left-right --count main...该分支`。右侧为 0 表示尖端可从主线到达。表中短 OID 仅供阅读，操作前按完整 OID 复查。工作树“无”指未检出，“已检出”指常规状态干净，均不代表可以清理相关目录。

| 组 | 本地分支 | 快照提交 | 同名远端 | 主线独有 / 本支独有 | 工作树 | 上游 |
| --- | --- | --- | --- | ---: | --- | --- |
| 保留 | `dev/0.1` | `b512c48c2986` | 同值 | 0 / 0 | 已检出 | 正确 |
| 保留 | `docs` | `5c3bd030fc8e` | 同值 | 132 / 1 | 已检出 | 正确 |
| 保留 | `main` | `b512c48c2986` | 同值 | 0 / 0 | 已检出 | 正确 |
| A | `fix/copyright-notices` | `6772acbc595f` | 同值 | 60 / 0 | 无 | 未设 |
| A | `fix/daily-lesson-split-20261207` | `f65142a1be18` | 同值 | 58 / 0 | 无 | 未设 |
| A | `fix/desktop-feedback-20261201` | `4330555d1063` | 同值 | 78 / 0 | 无 | 未设 |
| A | `fix/desktop-feedback-20261202` | `5d429a26fec5` | 同值 | 72 / 0 | 无 | 未设 |
| A | `fix/desktop-feedback-20261205` | `6a1624829288` | 同值 | 62 / 0 | 无 | 未设 |
| A | `fix/desktop-feedback-20261208` | `d1294be788d6` | 同值 | 51 / 0 | 无 | 未设 |
| A | `fix/desktop-feedback-20261209` | `c721c9ceb789` | 同值 | 40 / 0 | 无 | 未设 |
| A | `fix/desktop-feedback-20261210` | `a0224f245bb5` | 同值 | 39 / 0 | 无 | 误指 12 月 9 日 |
| A | `fix/desktop-feedback-20261212` | `69328c571fd6` | 同值 | 36 / 0 | 无 | 未设 |
| A | `fix/desktop-feedback-20261212-v2` | `a638ad82ebf9` | 同值 | 27 / 0 | 无 | 未设 |
| A | `fix/desktop-preview-20261207` | `ca31f81e8811` | 同值 | 53 / 0 | 无 | 未设 |
| A | `fix/windows-10-installer` | `b8ccf0927bc4` | 同值 | 65 / 0 | 无 | 未设 |
| B | `fix/daily-lesson-split` | `7ac901a93757` | 无 | 127 / 0 | 无 | 未设 |
| B | `fix/desktop-feedback-20261122` | `9a43f22eb379` | 无 | 99 / 0 | 无 | 未设 |
| B | `fix/desktop-feedback-20261126` | `ee10463f48d1` | 无 | 93 / 0 | 无 | 上游已无 |
| B | `fix/desktop-feedback-20261128` | `4cd428589db4` | 无 | 91 / 0 | 无 | 上游已无 |
| B | `fix/desktop-feedback-20261129` | `7c4b55ce2fdc` | 无 | 84 / 0 | 无 | 上游已无 |
| B | `fix/desktop-feedback-20261130` | `e4e3cda98b0d` | 无 | 80 / 0 | 无 | 上游已无 |
| B | `fix/feedback-diagnostics` | `79d9fa2e9767` | 无 | 97 / 0 | 无 | 上游已无 |
| B | `fix/preview-feedback-20261117` | `54c5887d6458` | 无 | 104 / 0 | 无 | 上游已无 |
| B | `fix/preview-update` | `cf65082032b8` | 无 | 131 / 0 | 无 | 上游已无 |
| B | `fix/stable-plans-0.1.0` | `a985bdbe3153` | 无 | 74 / 0 | 无 | 未设 |
| C | `codex/school-activity-library` | `86cc985acbed` | 无 | 89 / 0 | 无 | 上游已无 |
| C | `codex/teaching-documents-design` | `54bce964b710` | 无 | 136 / 0 | 无 | 上游已无 |
| D | `fix/desktop-feedback-20261213` | `5215d044c610` | 同值 | 24 / 0 | 已检出 | 未设 |
| D | `fix/desktop-feedback-20261215` | `20735ecac395` | 同值 | 21 / 0 | 已检出 | 未设 |
| D | `fix/desktop-feedback-20261219` | `1dc7335c5840` | 同值 | 10 / 0 | 已检出 | 未设 |
| D | `fix/weekly-backup-validation` | `b512c48c2986` | 无 | 0 / 0 | 已检出 | 未设 |
| E | `fix/stable-modules-1.0.0` | `c30f8f0f0e89` | 同值 | 69 / 0 | 有改动 7 项 | 未设 |
| E | `codex/web-poc` | `a787e64a481c` | 无 | 8 / 0 | 有改动 3 项 | 未设 |
| F | `codex/desktop-one-to-one-listening` | `cd2b1a18e694` | 无 | 144 / 0 | 无 | 上游已无 |
| F | `codex/desktop-v2-foundation` | `f6c3da923db9` | 无 | 152 / 0 | 无 | 上游已无 |
| F | `codex/dependency-security-20261107` | `f588906b7ef3` | 无 | 151 / 0 | 已检出 | 上游已无 |
| G | `codex/web-p1` | `e93ff173a961` | 同值 | 8 / 1 | 已检出 | 未设 |
| G | `codex/web-p2` | `170a6f479b5c` | 同值 | 6 / 3 | 已检出 | 未设 |

## 暂缓事项与证据保护

### 旧 Web 和构建依赖

- `codex/web-p1` 的 `e93ff17` 是 `codex/web-p2` 的祖先。二者直接比较为 0 / 4。相对主线，P2 的 3 个独有提交已包含 P1 的 1 个，不能相加为 4。按[旧试验归档记录](https://github.com/ywyz/kindergarten-manager-next/blob/170a6f479b5c52b95ad3979c72e03d1517251359/docs/tasks/current.md)保留两端分支、原型、反馈与隔离资产，不恢复服务。旧 `0007-web-poc-isolation.md` 只属于当时试验，统一方案以 [ADR 0007](../adr/0007-unified-desktop-web-architecture.md) 为准。
- [Windows 验证工作流](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/.github/workflows/windows11-weekly-validation.yml#L9-L16) 的推送触发仍指向 `codex/desktop-v2-foundation`。手工倾听安装流程、两份构建脚本和[静态测试](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/desktop/tests/test_windows11_portable_static.py#L1723-L1762)仍引用 `codex/desktop-one-to-one-listening`。两条旧远端均已不存在。保留本地名称无法恢复远端触发。应单独决定旧流程退役或迁移，连同测试共同验收。
- `codex/dependency-security-20261107` 仍检出在历史归档工作树，归档归属核清前保留。现有 `stash@{0}` 的快照编号是 `939b09a`，关联旧桌面基础分支，含 6 个已跟踪差异和 3 个额外文件。仅记录身份，不应用或丢弃。

### 六个有未提交内容的工作树

按 `git status --porcelain=v1 --untracked-files=normal` 统计，未跟踪目录可能合并成一项。仅使用短标识，不在公开记录中写个人电脑绝对路径、数据或凭据。

| 工作树标识 | 已跟踪变化 / 未跟踪项 | 必须先处理 |
| --- | ---: | --- |
| `fix/stable-modules-1.0.0`，主工作树 | 1 / 6 | 变更的任务入口、五份架构原稿及工具目录。五份中 ADR 与依赖审查和已推送版本相同，其余三份有差异。保留原稿，不用远端覆盖。主工作树后续只在完成移交后另行切换 |
| `codex/web-poc` | 1 / 2 | 旧任务入口与两份未跟踪文档，三份内容均与 P2 同路径版本不同。先保留原始材料、解决 ADR 编号归属 |
| `kgb21/base`，`611131e` | 0 / 1 | 未跟踪的 `test_weekly_backup_history.py` 与主线版本不同，须查明试验用途，不能当作重复文件 |
| `qa26`，`8adbc1c` | 15 / 11 | 包含应用代码变动，先核实验证用途及独有改动，不覆盖或合入 |
| 归档 `kgm-deps-codex-1107`，`b17f869` | 12 / 6 | 含构建和依赖相关变化，保留当时的验证环境及现场 |
| 归档 `kgm-dev-0112-5fd2-review`，`d1a4261` | 0 / 1 | 未跟踪的核验目录另行盘点，不能按文件夹数量判断内容 |

其余 9 个常规状态干净的分离工作树保留原归档身份。分支删除与工作树移除分开处理，清理引用不会自动释放构建目录。不得批量清退工作树、清空忽略项或删除归档根。

### 跟踪设置与过期缓存

- `fix/desktop-feedback-20261210` 的实际远端同名分支和本地均为 `a0224f2`，配置却跟踪 `origin/fix/desktop-feedback-20261209`。显示领先 1 个提交源于比较对象不同。若保留，先对齐同名上游。若按 A 组清理，先独立核实 10 日分支已入主线，再处理 9 日分支。不能将这次误比较当成待推送变更。
- 其余失效上游随保留决定逐项解除或重新绑定。只给仍需协作的分支设置经确认的同名上游。禁止为消除“上游已无”自动重建历史远端分支。
- 本地 `refs/remotes/origin` 除符号引用外有 23 项。下列两项仅是本地过期记录，GitHub 对应 PR 已关闭、未合并，两个尖端各有一份主线未包含的补丁。先确认保留方式，能从经核验的备份恢复后才考虑按名称移除本地记录。无需删除远端分支，不做全量 prune。

| 本地过期记录 | 快照 | 关联 |
| --- | --- | --- |
| `origin/dependabot/npm_and_yarn/frontend/npm_and_yarn-63f9813d79` | `e6666b8` | [PR 1](https://github.com/ywyz/kindergarten-manager-next/pull/1) |
| `origin/dependabot/pip/desktop/pip-2c1d17b5f5` | `9f983c2` | [PR 2](https://github.com/ywyz/kindergarten-manager-next/pull/2) |

### 文档分支的历史内容

在 `5c3bd03`，`docs` 与主线的共同祖先为 `b5a1ea8`。文档分支仍有 745 个位于 `docs/` 之外且扩展名非 `.md` 的历史路径，包含代码、脚本和其他资源。按 Git 跟踪的 `*.md` 文件比较，主线独有 48 份、双方同路径不同内容 37 份、文档线独有 6 份。本报告未计入快照。

建议先执行“新增变更只写文档”，按主线正式版逐项补齐缺失的发行、模块和验收资料。冲突文件逐份保留决定与历史证据，任务入口只保留当前版本。若要求分支文件树也只含文档，应单独审核图片、受控模板、相对链接和需保留的根目录文件，形成具体路径清单后另行决定。不要以整树覆盖、直接合并主线或改写历史实现精简。

## 后续执行与验收条件

1. **刷新快照。** 用 `git ls-remote --symref origin HEAD 'refs/heads/*'` 获取真实分支，用 `git for-each-ref` 对照本地、上游和远端跟踪记录。复查 PR、在途工作、发布引用和 `git worktree list --porcelain`。任一候选发生变化，退出本批并重审该项。
2. **按名称复核。** 只使用批准的逐项清单。每项登记两端完整 OID、工作树、上游、依赖和恢复位置。分别用 `git merge-base --is-ancestor` 验证候选完整 OID 已在当时正式版和开发版历史中。两次均须退出 0。核对候选没有工作树占用、未完成交接或其他依赖。记录可重建的本地恢复依据，并核实独有数据另有保护。
3. **分批执行。** 先做经确认的纯本地项，再做双端项。双端项先保留本地引用，核对远端未移动后按名称处理，确认远端结果再处理本地。禁止通配符删除、强删、强推、覆盖在途提交、清空工作树或变更标签和发行。常规操作遭拒即停该项，复核实际归属。
4. **验收与恢复。** 逐项比对操作前后远端与本地完整引用集合，变化只能出现在本批获准名单中。默认分支、保留线尖端、标签、工作树、stash、未提交资料和发布状态保持原状。若需要恢复，从已核验的原 OID 重建缺失引用并核对上游。原名称已被新提交占用时停止，不覆盖新工作。逐项记录结果和未完成原因。

## 审核决定

2026-12-22，用户同意五项建议。四批 A–G 组均已复核，按各批指示清理可安全撤销的分支。

- [x] A+B 的 22 个本地、12 个远端修复分支已清理。C 组的 2 个本地分支已清理。D 组的 4 个本地、3 个远端分支已清理，4 个工作树保留。第四批清理 E 组两条分支和 F 组一条归档分支，F 组其余两条及 G 组两条保留。
- [x] 开发线已从 `dev/0.1` 更名为 `dev`，按用户后续指示从 `dev` 建立 `nightly` 并将主工作树切到该分支。
- [x] 保留 `fix/<问题>` 命名方式，允许不同修复并行，不建立扁平的 `fix` 分支。
- [x] 文档线先约束新增变更并补齐缺失资料，历史文件树精简另列清单。
- [x] 过期跟踪记录、旧 CI、Web 试验、工作树和 stash 分别保留至专项核验。

## 第一批清理结果

2026-12-22 · **A、B 两组全部完成，无跳过或失败。** 依据 [审核时的分支清单](https://github.com/ywyz/kindergarten-manager-next/blob/79addf9f16defaafea1f546f4dd9b7e09a0085a6/docs/bootstrap/branch-review-20261222.md)执行。保留 `fix/<问题>` 命名方式。本批无代码变更。

| 范围 | 清理前 | 移除 | 清理后 |
| --- | ---: | ---: | ---: |
| 本地分支 | 38 | 22 | 16 |
| 远端实际分支 | 21 | 12 | 9 |
| 其中本地 `fix/*` | 27 | 22 | 5 |
| 其中远端 `fix/*` | 16 | 12 | 4 |
| 本地远端跟踪引用，排除 `origin/HEAD` | 23 | 12 | 11 |

### 执行与验收

1. 以 `docs@79addf9` 的 A、B 明细为准。逐项核对名称、完整提交、上游、工作树和真实远端。所有候选均未被检出。查询时开放 PR 为 0，未发现指向这些修复分支的在途工作流、部署或发行引用。
2. 删除前和删除后分别对每个原提交执行两次祖先检查，针对 `main` 和 `dev/0.1` 各一次，全部通过。两条主线在两端均为 `b512c48c29862e89d3bae6ebd0745323f153b0d4`，对应正式版 `v1.0.4`。
3. 先用普通分支删除操作处理 B 组 10 个本地名称。A 组保留本地副本，远端按 12 个完整引用逐项预演、复核并原子删除。确认远端只剩预期的 9 条分支且保留提交未移动，再普通删除 A 组同名本地分支。未强删、强推或批量清退工作树。
4. 对比完整引用集合，删除项与批准清单完全一致。默认分支仍为 `main`。25 个工作树的绑定、HEAD 与常规状态列表在记录本次文档前一致，1 份 stash、32 条本地标签、44 条远端标签和 44 条 GitHub Release 的核对字段均一致。未修改其他分支的跟踪配置。结果记录单独推进 `docs`。
5. 保留 C–G 组、旧 Web 原型、旧 CI、归档和两条已过期的 Dependabot 跟踪记录。`dev/0.1` 尚未改名，`nightly` 尚未建立。保留的 4 个双端修复分支为 `fix/desktop-feedback-20261213`、`fix/desktop-feedback-20261215`、`fix/desktop-feedback-20261219`、`fix/stable-modules-1.0.0`。另保留仅本地的 `fix/weekly-backup-validation`。

### 逐项结果与恢复依据

下表列的是清理前的完整提交编号。A 组本地和远端原来同值，B 组原来只有本地。若后续需恢复，先核对原名称空闲、提交可读及目标范围，按原提交重建指定引用并复核结果。不要覆盖新工作、自动发布 B 组或恢复错误的上游绑定。

| 组 | 原分支 | 完整提交编号 | 清理前的上游 | 实际结果 |
| --- | --- | --- | --- | --- |
| B | `fix/daily-lesson-split` | `7ac901a93757c636654b66e022723957b58d753e` | 未设 | 本地已删，远端原无 |
| B | `fix/desktop-feedback-20261122` | `9a43f22eb37992b37efbcd71cbd015e7bd0e5b5b` | 未设 | 本地已删，远端原无 |
| B | `fix/desktop-feedback-20261126` | `ee10463f48d16e3a5524371cf7d80b16c3b1b781` | 同名上游已无 | 本地已删，远端原无 |
| B | `fix/desktop-feedback-20261128` | `4cd428589db4f952cbed1ff7870477959fa0b113` | 同名上游已无 | 本地已删，远端原无 |
| B | `fix/desktop-feedback-20261129` | `7c4b55ce2fdcc65bf854444e0098dd481a348649` | 同名上游已无 | 本地已删，远端原无 |
| B | `fix/desktop-feedback-20261130` | `e4e3cda98b0d69048f89131956403251a1499143` | 同名上游已无 | 本地已删，远端原无 |
| B | `fix/feedback-diagnostics` | `79d9fa2e9767c2aff922d6bacb15431cc93d13ba` | 同名上游已无 | 本地已删，远端原无 |
| B | `fix/preview-feedback-20261117` | `54c5887d64587f22a0af033a8fbd027f4b023903` | 同名上游已无 | 本地已删，远端原无 |
| B | `fix/preview-update` | `cf65082032b85eec1bef8f9b76651a86cd4a5304` | 同名上游已无 | 本地已删，远端原无 |
| B | `fix/stable-plans-0.1.0` | `a985bdbe31539b432e3ceb30259c6fe05c8d626e` | 未设 | 本地已删，远端原无 |
| A | `fix/copyright-notices` | `6772acbc595f36cc23be95dd28e10f4746c7d2c0` | 未设 | 本地、远端已删 |
| A | `fix/daily-lesson-split-20261207` | `f65142a1be18e2e6b7cfb9e5c1b7aba019293f00` | 未设 | 本地、远端已删 |
| A | `fix/desktop-feedback-20261201` | `4330555d10634c8b1535e9b8b2421d29e0b8480f` | 未设 | 本地、远端已删 |
| A | `fix/desktop-feedback-20261202` | `5d429a26fec5699cc56876467889e5c529b32fe5` | 未设 | 本地、远端已删 |
| A | `fix/desktop-feedback-20261205` | `6a1624829288f94d1f48454d9180fe77879bf39a` | 未设 | 本地、远端已删 |
| A | `fix/desktop-feedback-20261208` | `d1294be788d69f16852ad1ceed7544144658a6ad` | 未设 | 本地、远端已删 |
| A | `fix/desktop-feedback-20261209` | `c721c9ceb789ea95490a302ad9f865d029b24227` | 未设 | 本地、远端已删 |
| A | `fix/desktop-feedback-20261210` | `a0224f245bb5a5c0fe33c8c98df37ebce9f8a0b5` | 误指 12 月 9 日 | 本地、远端已删 |
| A | `fix/desktop-feedback-20261212` | `69328c571fd6c0126b7e518683c4df137526e0d4` | 未设 | 本地、远端已删 |
| A | `fix/desktop-feedback-20261212-v2` | `a638ad82ebf90d17493749b329619d5909ba76e8` | 未设 | 本地、远端已删 |
| A | `fix/desktop-preview-20261207` | `ca31f81e88114925ee38e26955c88da8501cf789` | 未设 | 本地、远端已删 |
| A | `fix/windows-10-installer` | `b8ccf0927bc4cdf0d9b7dcc65a4c292648fecfd1` | 未设 | 本地、远端已删 |

## 第二批清理结果

2026-12-22 19:12（UTC+8） · **C 组两条本地分支已清理，远端未删除分支。** 按[第一批完成时的清单](https://github.com/ywyz/kindergarten-manager-next/blob/c625ace4402b09d7cf2105741d4ebefaf47bc704/docs/bootstrap/branch-review-20261222.md)逐项复核后执行。继续采用 `fix/<问题>` 命名方式。D–G 组、`dev/0.1` 和现有工作树保持原状，未创建 `nightly`。

| 范围 | 本批前 | 本批移除 | 本批后 | 两批累计移除 |
| --- | ---: | ---: | ---: | ---: |
| 本地分支 | 16 | 2 | 14 | 24 |
| 远端实际分支 | 9 | 0 | 9 | 12 |
| 本地远端跟踪引用，排除 `origin/HEAD` | 11 | 0 | 11 | 12 |

### C 组逐项复核与恢复依据

| 已删除的本地分支 | 删除前完整提交编号 | 原轮次留存证据 |
| --- | --- | --- |
| `codex/school-activity-library` | `86cc985acbed42f06b1ad3ddaf59433d5fa3ad76` | [园本活动库复验记录](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-school-activity-library-review.md)在该提交和正式版中内容一致。该提交记录验证和发行结果，[11 月 29 日签名预览](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v0.1.0-listening-test.20261129)对应其父提交 `8d6b6f4` 的源码。后续提交 `5198b0d` 的第一父提交为 `86cc985` |
| `codex/teaching-documents-design` | `54bce964b7102f6dcadc81434fd7c9a06e831c36` | [课程审议](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-curriculum-deliberation-review.md)、[定向修改](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-directional-revision-review.md)、[备份恢复](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-backup-restore-release-review.md)和[多设备预览](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-multi-device-preview-review.md)均可追溯。[签名预览 20261114](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v0.1.0-listening-test.20261114)指向该提交，它也是合并提交 `d1a4261` 的第一父提交 |

1. **范围核对**　两条分支都没有独有提交，也没有绑定工作树。原同名上游均已失效，远端和本地远端跟踪区均无同名引用。复核时无开放 PR，未发现仍依赖这两个名称的构建、部署或发行任务。旧预览归档工作树以分离 HEAD 停在 `54bce96`，清理前后均保留。
2. **合并与删除**　删除前后，分别用 `git merge-base --is-ancestor` 核对两条完整提交均可从 `main` 和 `dev/0.1` 到达，两条主线均指向 `b512c48c29862e89d3bae6ebd0745323f153b0d4`。在已检出 `main` 的工作树用 `git branch -d` 精确指定上述两个本地名称，均成功。无强制删除、工作树切换或代码修改。
3. **状态对账**　与操作前快照比较，只有 C 组的两个本地分支及其失效上游配置消失。默认分支仍为 `main`。25 个工作树的绑定、提交和常规状态列表，1 份 stash、32 条本地标签、44 条远端标签及 44 条 GitHub Release 的核对字段均保持一致。清理记录单独提交到 `docs`。
4. **恢复方法**　若后续获准恢复，先确认名称空闲、表中原提交可读，再用原名称和完整提交编号重建对应本地分支，核对尖端。活动库按记录提交 `86cc985` 恢复，不能用预览源码标签替代。不要重建已失效的上游或覆盖同名新工作。

## 第三批清理结果

2026-12-22 19:19（UTC+8） · **D 组 4 个本地分支和 3 个远端分支已清理，4 个工作树及其中的文件均原地保留。** 依据[第二批完成时的清单](https://github.com/ywyz/kindergarten-manager-next/blob/804e2f82e7cb0732dc8878011dd3bf31f54380a5/docs/bootstrap/branch-review-20261222.md)执行。每个工作树均以分离 HEAD 指向原提交，仍可查看原环境和验证资料。本次未移除目录、清空缓存或释放这部分磁盘空间。

| 范围 | 本批前 | 本批移除 | 本批后 | 三批累计移除 |
| --- | ---: | ---: | ---: | ---: |
| 本地分支 | 14 | 4 | 10 | 28 |
| 远端实际分支 | 9 | 3 | 6 | 15 |
| 本地远端跟踪引用，不计 `origin/HEAD` | 11 | 3 | 8 | 15 |
| 工作树 | 25 | 0 | 25 | 0 |

### D 组逐项结果与恢复依据

四个本地分支均未设置上游。三个教师反馈分支删除前与同名远端提交一致。表中完整编号也是各工作树保留的提交。工作树仅列本机短标识。

| 原分支 | 原提交 | 工作树 | 分支结果 | 留存记录 |
| --- | --- | --- | --- | --- |
| `fix/desktop-feedback-20261213` | `5215d044c6102fc240e34781886bd42851a7b16d` | `kg13f` | 本地、远端已删 | [12 月 13 日复验](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-feedback-20261213-review.md) · [20261213v1](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.4-test.20261213v1) |
| `fix/desktop-feedback-20261215` | `20735ecac3951463045354f907989d4c6b959083` | `kg15f` | 本地、远端已删 | [12 月 15 日复验](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-feedback-20261215-review.md) · [20261215v1](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.4-test.20261215v1) |
| `fix/desktop-feedback-20261219` | `1dc7335c58404a800e6243eb370ec0edc88ab594` | `kg19f` | 本地、远端已删 | [12 月 19 日复验](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-feedback-20261219-review.md) · [20261220v1](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.4-test.20261220v1) |
| `fix/weekly-backup-validation` | `b512c48c29862e89d3bae6ebd0745323f153b0d4` | `kgb21/src` | 本地已删，远端原无 | [12 月 21 日复验](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-feedback-20261221-review.md) · [正式版 1.0.4](https://github.com/ywyz/kindergarten-manager-next/releases/tag/v1.0.4) |

前三个分支的原提交分别是预览标签对应提交 `48e06ca`、`80e37fd`、`39a93e8` 的第一父提交。恢复分支要使用表中完整编号。周备份验证分支原提交与正式版 `v1.0.4` 一致。独立对照工作树 `kgb21/base` 及其中未跟踪的测试文件不在本批范围内。

### 被忽略文件与保留资料

按实际文件计数，用 Git 忽略清单和文件系统元数据交叉核对。忽略目录和子目录不重复计数。四个目录未发现重解析点、额外未跟踪文件或索引隐藏修改标记。保留了全部 52,780 个被忽略的文件，共 647,405,595 字节。下表不含已跟踪文件。

| 工作树 | 前端依赖 | Python 虚拟环境 | pytest 缓存 | Python 字节码 | 工具文件 | 文件总数 | 字节数 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `kg13f` | 11,958 | 0 | 10 | 0 | 1 | 11,969 | 135,699,316 |
| `kg15f` | 11,958 | 0 | 5 | 9 | 1 | 11,973 | 136,859,605 |
| `kg19f` | 11,958 | 4,723 | 0 | 0 | 0 | 16,681 | 231,102,785 |
| `kgb21/src` | 11,958 | 0 | 5 | 193 | 1 | 12,157 | 143,743,889 |

- **验证现场**　`kg13f`、`kg15f`、`kgb21/src` 后端的 pytest `lastfailed` 缓存分别含 4、1、1 条记录，`kg13f` 桌面缓存为 0 条。保留原缓存及 `nodeids`，清理前后核对内容摘要。缓存仅反映原运行状态，本轮未重跑测试，也不据此改变原验收结论。
- **依赖与环境**　四份 `frontend/node_modules` 均保留。周备份验证树的依赖总字节数与前三份不同。`kg19f` 的 `desktop/.venv-d1` 单独保留，包括依赖包自带的证书文件。其他三份工具文件均为零字节的 `.commandcode/taste/taste.md`。未将本地环境或原始缓存提交到仓库。
- **检查边界**　按名称和位置筛查数据库、备份、文档、日志和导出物，没有发现上述分类以外的独立资料。对账使用文件路径、数量、大小、修改时间、属性、索引和指定缓存摘要，未逐字节读取所有依赖，未读取真实凭据。原目录继续保留，未制作额外副本。

### 第三批执行与验收

1. 核对原分支、工作树绝对路径、仓库归属、HEAD 和 Git 操作状态。未发现使用这四个目录路径的运行进程、待合并 PR 或依赖这些名称的在途工作流和部署。四个工作树均无暂存或未暂存差异。删除前后，四个提交对 `main` 和 `dev/0.1` 的祖先检查均通过。
2. 先在每个工作树按原提交解除分支绑定，重新比对清单。先删除仅本地的周备份验证分支，再按三个完整名称预演并原子删除远端修复分支，确认远端只剩预期 6 条后才普通删除本地同名分支。未强删、强推或执行批量清理。
3. 工作树总数保持 25，绑定分支的工作树从 12 个减至 8 个，分离 HEAD 从 13 个增至 17 个。清理前后四个目录的文件清单、元数据和指定缓存摘要一致。其余工作树状态、1 份 stash、32 条本地标签、44 条远端标签及 44 条 GitHub Release 的核对字段均未变化。除本批删除项及 `docs` 记录提交外，无其他分支变动。
4. 继续使用 `fix/<问题>`。E–G 组仍保留，未更名 `dev/0.1`，未创建 `nightly`。若后续需恢复，先核对原名称空闲、工作树未被重新使用且 HEAD 与表中提交一致，再按完整编号重建原本地分支并重新绑定。远端恢复须另行核准，周备份验证分支原来仅在本地。

## 第四批清理结果

2026-12-22 19:31（UTC+8） · **复核 E–G 组全部 7 个分支。清理 3 个本地分支、1 个远端分支，保留 2 条仍有构建引用的本地分支和 2 条旧 Web 原型分支。** 按[第三批后的清单](https://github.com/ywyz/kindergarten-manager-next/blob/84eda84bc0733b226dc1b9cf3676b142593fedfb/docs/bootstrap/branch-review-20261222.md)逐项核验。没有删除工作树或其中的文件。

| 范围 | 本批前 | 本批移除 | 本批后 | 四批累计移除 |
| --- | ---: | ---: | ---: | ---: |
| 本地分支 | 10 | 3 | 7 | 31 |
| 远端实际分支 | 6 | 1 | 5 | 16 |
| 本地远端跟踪引用，不计 `origin/HEAD` | 8 | 1 | 7 | 16 |
| 工作树 | 25 | 0 | 25 | 0 |

### E–G 逐项处理与恢复依据

| 组 | 原分支 | 清理前完整提交编号 | 处理与依据 |
| --- | --- | --- | --- |
| E | `fix/stable-modules-1.0.0` | `c30f8f0f0e89181afa26e6119ff5522ccf4f3636` | 删除本地和同名远端。主工作树保留在原提交。[正式版 1.0.0 记录](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-feedback-20261202-review.md)仍在主线，发布标签指向父提交 `3df43ec`，恢复本分支应使用表中记录提交 |
| E | `codex/web-poc` | `a787e64a481c0e29da810347a2b9acf9160969f1` | 仅删本地。保留原工作树和早期提案。该提交为 [12 月 20 日预览记录](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/docs/bootstrap/desktop-feedback-20261219-review.md)所在提交。旧试验的 ADR 0007 与[统一架构决定](../adr/0007-unified-desktop-web-architecture.md)分别保存 |
| F | `codex/dependency-security-20261107` | `f588906b7ef3928c1ce84db13ed0547d4935eac2` | 仅删本地，原同名上游已不存在。[PR 3](https://github.com/ywyz/kindergarten-manager-next/pull/3)已合入 `209fee5`，此次保留依赖复核归档工作树 |
| F | `codex/desktop-one-to-one-listening` | `cd2b1a18e6949b449bd59044ee3e8c2d3a600a20` | 保留本地。无绑定工作树。旧手工安装和验证脚本及[静态测试](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/desktop/tests/test_windows11_portable_static.py#L1723-L1762)仍按该名称判断 |
| F | `codex/desktop-v2-foundation` | `f6c3da923db917cca00c646664f9b5e2fe75c891` | 保留本地。无绑定工作树。[验证工作流](https://github.com/ywyz/kindergarten-manager-next/blob/b512c48c29862e89d3bae6ebd0745323f153b0d4/.github/workflows/windows11-weekly-validation.yml#L9-L16)仍引用该名称，旧 stash 也记录了该分支来源 |
| G | `codex/web-p1` | `e93ff173a961fab21b0c880279aafda3b8ad4fb2` | 保留本地、同名远端和工作树。相对主线有 1 个独有提交，复核时发现 2 个 Python 进程引用其目录，未干预 |
| G | `codex/web-p2` | `170a6f479b5c52b95ad3979c72e03d1517251359` | 保留本地、同名远端和工作树。相对主线有 3 个独有提交，含 P1 的 1 个。继续遵守[暂停试验和保留资料的决定](https://github.com/ywyz/kindergarten-manager-next/blob/170a6f479b5c52b95ad3979c72e03d1517251359/docs/bootstrap/web-p2-review.md) |

### 未提交资料与本地备份

- **主工作树**　`docs/tasks/current.md` 在原提交上增加了 6 行。未跟踪的 5 份架构原稿中，ADR 0007 和依赖审查与当时 `docs` 对应文件内容一致，产品方案、实施方案和验收标准存在差异。上述 6 份 Markdown 均保留原件并单独备份。另有一份未跟踪的本机工具设置，仅核对路径和元数据，未读取内容或纳入备份。26,911 个被忽略文件原地保留，含构建输出、验证资料、测试缓存及依赖环境。
- **早期 Web 规划工作树**　任务入口在原提交上增加了 6 行。未跟踪的 `docs/adr/0007-web-poc-isolation.md`、`docs/specs/web-poc.md` 与该入口均和旧 P2 的同路径版本不同。3 份原稿分别保存，不覆盖当前方案和任务入口。
- **依赖归档与旧暂存资料**　`kgm-deps-main-1107` 的跟踪、未跟踪和忽略项已核清，工作树干净。另一个 `kgm-deps-codex-1107` 是独立的分离工作树，有未提交改动和测试材料，保持原状。旧 `stash@{0}` 的固定编号为 `939b09a`，其中 6 份有改动文档和 3 份额外文档已另存，没有应用、删除或覆盖 stash。
- **两份旧 Web 原型**　工作树无暂存、未暂存或普通未跟踪变化。保留本地数据、验证记录、前端产物和环境，未启动或关闭服务，未访问部署数据卷。试验冻结状态不变。

本机仓库外保存 `branch-recovery-20261222.zip`，共 18 份 Markdown 及一份清单，分为 `E-stable`、`E-web-poc`、`F-stash`。清单逐份登记来源、状态、长度和 SHA-256。重新打开压缩包后校验 CRC 并逐项对比原始字节，全部相符。压缩包、工具设置、旧日志、数据库和凭据均未推送。该包用于恢复上述文档，其他资料仍在原工作树。

### 第四批执行与验收

1. 三条待清理分支的原提交在操作前后均可从 `main` 和 `dev/0.1` 到达。两条主线均为 `b512c48c29862e89d3bae6ebd0745323f153b0d4`。未发现依赖这三个名称的开放 PR、在途构建或部署。
2. 先备份，再将这三个工作树分别固定在表中原提交，解除分支绑定。核对未提交和未跟踪路径、Git 索引、文档内容摘要、文件清单、大小、时间及属性后才清理。先普通删除仅本地的两个分支，远端仅按完整名称预演和删除 `fix/stable-modules-1.0.0`，确认其余 5 个远端分支未变后再删除本地同名引用。没有强删、强推或清空目录。
3. **当前主工作树处于分离 HEAD，仍在 `c30f8f0`，原修改与未跟踪文件继续可见。** 25 个工作树中 5 个绑定分支，20 个为分离 HEAD。清理前后各工作树的常规状态列表一致，原 stash、32 条本地标签、44 条远端标签和 44 条 GitHub Release 的核对字段保持一致。除获准的删除项和本记录提交外，各分支尖端未变。
4. 如需恢复，先确认原名称空闲、表中完整提交可读、工作树仍在原提交且没有新的在途工作，再按原提交重建本地名称并重新绑定。三条分支中仅原正式版修复分支当时有同名远端。恢复文档前将备份解到新目录并按清单比对，不直接覆盖工作树或恢复失效上游。
5. 继续使用 `fix/<问题>` 命名方式，本批后无常驻修复分支。未更名 `dev/0.1`，未新建 `nightly`。旧 CI 的退役或迁移、旧 Web 试验的后续处置仍需分别决定。

## 开发线更名与在研线启用

2026-12-22 19:39（UTC+8）完成主工作树切换。承接[第四批清理](#第四批清理结果)后的本地 7 个、远端 5 个分支。本次仅新增一条在研线，本地为 8 个、远端为 6 个。此前四批记录中的分支名、分离 HEAD 和数量均按当时快照理解。

### 更名和创建结果

- 本地原开发工作树将 `dev/0.1` 更名为 `dev`。GitHub 直接更名返回 422，经临时名称中转后更名成功。完整远端引用核对确认旧名及临时名均已退出。仅移除本机已失效的旧开发线跟踪引用，保留其他过期缓存。
- 从 `refs/heads/dev` 建立 `nightly` 并推送同名远端。原开发集成工作树跟踪 `origin/dev`，主工作树跟踪 `origin/nightly`。创建时本地及远端的 `main`、`dev`、`nightly` 均为 [`b512c48c29862e89d3bae6ebd0745323f153b0d4`](https://github.com/ywyz/kindergarten-manager-next/commit/b512c48c29862e89d3bae6ebd0745323f153b0d4)。未合并或新增代码提交。
- 远端默认分支仍为 `main`，保留两条 Web 试验分支、旧构建引用、其他工作树、原 stash、标签与发行记录。25 个工作树中 6 个绑定分支、19 个处于分离 HEAD。文档提交只推进 `docs`。

### 主工作树交接

1. 切换前为分离 HEAD `c30f8f0`。在仓库外生成并校验旧开发线完整 Git bundle、六份 Markdown 原稿压缩包、原始任务文档和本地补丁。预检确认目标提交不会覆盖未跟踪文件和忽略项。
2. 目标版本更新了 `docs/tasks/current.md`，原文件另有本地新增的 6 行。首轮切换被 Git 的本地修改保护中止，原稿已复核。刷新索引后正常检出 `nightly`，将原 6 行保留在目标版本标题下。逐字节确认该段未变，去掉该段即为新基线全文。
3. 主工作树保留 1 份已修改的文档和 6 个未跟踪文件。五份未跟踪的架构文档核对了内容摘要，本机工具设置仅核对元数据。26,911 个被忽略文件的路径、大小、修改时间和属性一致。暂存区与新提交一致。上述本地资料均未提交或上传。
4. 原开发集成目录不变，P1 仍从 `dev` 冻结 S，从 `docs` 冻结 R。派发前按完整提交取证，主工作树中的未提交文档不替代正式入口。此轮未启动代码实施、应用测试、构建或发布。

### 其他克隆的接续

本次只处理本机仓库和 GitHub。其他克隆若保留旧名称，先检查本地独有提交、未提交资料、绑定工作树及远端实际提交。核对并保存后再处理旧的同名前缀和跟踪引用，分别为 `dev`、`nightly` 设置同名上游。已有同名分支或存在差异时先复核，避免覆盖本地工作。
