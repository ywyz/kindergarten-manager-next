# LC　旧增量链恢复验收与开发线交接

2026-12-29 · [方案](../specs/desktop-legacy-incremental-restore.md) · [LC01–14](../specs/desktop-legacy-incremental-restore-acceptance.md) · [运行单](../specs/desktop-legacy-incremental-restore-runbook.md) · [下一步](../tasks/current.md#up-执行提示词)

**LC 已合入并推送到 `dev`。** 结论限 Windows 11 x64、CPython 3.14.10 标准 GIL、桌面锁和合成源码环境。原 OpenCode Go 在同一原生会话以 `deepseek-v4.1-flash#max` 完成正式提交。Codex 复核通过后，原会话在独立开发工作树快进，再以完整提交号单独推送 `refs/heads/dev`。未推修复分支，未改默认分支、标签或发行。

## 提交与冻结清单

| 对象 | 核定身份 |
| --- | --- |
| LC 正式提交 C | [`b07c80220e6f664dea1ccdb78c6a71ef1c796ebf`](https://github.com/ywyz/kindergarten-manager-next/commit/b07c80220e6f664dea1ccdb78c6a71ef1c796ebf) |
| 唯一父 S | `706dd3a572d4b1acd4b60b6b9ed560d63d225af6` |
| 父树 | `f73259729d8494e2cec4bac48ec824cffe62b676` |
| G4 候选树 D 与 C 的实际树 | `87cd1d9dc0fda3e7d2b9f9cc2d5ee9109d87a093` |
| 迁移 | 30 个修订，唯一头 `20261201_0030_local_weekly_domain`，未新增迁移 |
| 执行依据 | `docs@f1c6ff0cb787900076480a8a6f5578c43822f4c8` 的 LC 运行单、验收标准及当轮任务入口 |

Codex 在推送前和推送后分别从 Git 读取提交及树对象，核对父数、文件模式、路径集合、原始内容、索引和工作树。9 处修改、2 份新增，均为 `100644`。5 个产品文件、6 个测试文件，新增 2,454 行，删除 280 行。下表中的“新增”表示父树无此路径。

| 文件 | S blob | C blob（与 D 一致） |
| --- | --- | --- |
| `backend/app/local/backup_incremental.py` | `f7827ea350464ae53828bf701e5ed6cb323b2ff4` | `684a29c38b4c419a0afe24bf9985a11c7039fcfc` |
| `backend/app/local/backup_snapshot.py` | `b1dc9850f4e585f3a24f6d7b179e5cfbf9c97ea6` | `4efcb7b8dc8cc32d4be1af099d69c041cc9254c0` |
| `backend/tests/local/test_backup_cross_revision.py` | 新增 | `d37f865537e6e5df1586030e79f640bece133f95` |
| `backend/tests/local/test_backup_incremental.py` | `403115ca126ae28d8d7600285b8b1eaa83760518` | `e9a3c19754a0d4f2849872341914e3c9a1f688d5` |
| `backend/tests/local/test_backup_snapshot.py` | `132b4e9c732c6228b5dfca8a30574ae83ff6e66c` | `c6bbbc1578bd095368ac10405df6dadb1f9f52b1` |
| `desktop/backup_chain.py` | `eb71ae1107e5e57dc6d8c91039519299ac91f606` | `181a4954c96a6816c969cb8700064411b36b0fd9` |
| `desktop/maintenance_host.py` | `9d8d29fb9a4875cf5e6ff58cab339161c9c11d9d` | `4be582804ab1d17b5c5f304cbb9e69e6bb05f0df` |
| `desktop/tests/test_backup_chain.py` | `54c8003b3233aea9fc79dc69131bea59ab0d3af1` | `bdd33bf9b497c46dd3cb4e8477efecde1497d7a1` |
| `desktop/tests/test_maintenance_host.py` | `63a295b348b7657c63392380ab6fc4c3ae548b96` | `239acad5a38aea2cb6c4934b8c3cd5f01c53a06d` |
| `desktop/tests/test_webdav_legacy_restore.py` | 新增 | `3729cc310872b87172a8bd032ca09378c8355946` |
| `desktop/webdav_backup.py` | `4bd4e6266c435054d871f02e939b35e3e17a446f` | `55c67e574e045e1bb93bce4afb96bfcf067451ba` |

推送后独立重算 G4 冻结副本 1,235 个文件的 Git blob，路径和内容全部匹配。修复分支 `fix/legacy-incremental-restore`、本地 `dev`、`origin/dev` 及远端实际 `refs/heads/dev` 均为 C，两工作树干净。远端 7 个分支中仅 `dev` 改变。首份清单只保存了 4 个指定分支，复核时在推送前补取全部分支，再对照同范围结果。无额外合并提交。

## 验收依据与边界

- **LC01–03**　[首败](desktop-webdav-wd1-g1-evidence.md)在原 V、M、S 复现。O 的原父库为 1,552,384 字节，原错误输入为升级后的 1,744,896 字节。修复后 7 个 4,096 字节变化页重建的目标与独立完整点一致。本机及回环 HTTPS 均完成预览、确认、恢复与再次冷开，核到 73 表、2 条待办、12 份资源。
- **LC04–07**　七个历史写端覆盖 0023、0024、0026、0029 和三个 0030 来源，核多层、增减页、未变、整库段、历史独占资源及受支持口令组合。0025、0027、0028 仅作迁移经过。O → V 另按下节验证。
- **LC08–12**　错父、坏页、坏中间层、非法来源、资源不符、取消及失效操作未造成错误安装。层数和容量的缩限、替身及故障注入与实际小包分记。未扩展多口令交互。
- **LC13–14**　四个受控中断后依次恢复旧、旧、旧、新组，四个保护点另根反向恢复通过。手动和定时仍各写独立完整包。包格式、教师备份方式、锁与计划未改。
- **执行与复核**　G3 的 15 个文件有 336 个独立节点和另计 15 个子测试通过，无跳过。G4 独立实跑 40 组，核 171 条重建层、420 个业务状态。恢复专项回环共 114 次 PROPFIND、107 次 GET、零写请求。正式提交轮复核 786 份 G4 证据和提交内容，未重新执行整套功能测试。
- **未验**　原生 WebView2、真实资料与凭据、外部服务、真实双机、教师操作、Win10、WPS、干净机、构建与发行均无本轮结论。旧点抢发留给 WD2、WD3。没有启动 UP 或 WD1。

## 交给 UP 的约束

普通链逐层用原版本父库。例外仅限[固定 O 和 V](desktop-webdav-wd1-g0-baseline.md)写出的特定 0029 → 0030 页差异。V 记录原父身份，实际差异基于升级副本。只有两端来源、版本、运行时目标头、4,096 字节页、库增长及新增页未全覆盖等条件均符合，且页已验，才在私有副本复现一次基线。实测样本为 11 个变化页，第二层零变化未重复升级，七项反例均拒绝。不得在失败后试换基线。未来实际新头出现时必须用同一历史样本重新评审。

`SnapshotService._verify_source` 仅在上下文中借出已验证的原库和资源。UP 可评估复用源验证，普通恢复仍走完整 `verify` 和恢复流程，不能安装源结果。联验先分进程按 O、V 顺序生成真实夹具并设置 `LC_LEGACY_FIXTURE_ROOT`。若出现退化，保留首败、原件、保护点和合法恢复结果，未知活动组停写。

[M03 和 M04](desktop-webdav-wd1-g1-evidence.md)仍须在 C 上重新取证。建议下一轮从 [UP G0、G1](../specs/desktop-pre-upgrade-protection-runbook.md)开始，先核旧端独立恢复与提交后重启复核。自动普通保护的提示和保留方式待产品核准。WD1 新迁移继续暂停。

## 受限证据索引

证据按各轮目录保存。公开文档仅列相对名与 SHA-256，原始包、会话和运行目录留在仓库外。

| 记录 | SHA-256 |
| --- | --- |
| `lcv04/G2_review.md` | `9bdb9adda145b483cc1bbceb6718842d85cb084c035d7c5cf71ad965096051b2` |
| `lg3/G3_review.md` | `a0d299be8624582a739fd32940ded68fdbcfd363d6b8bfd486bbd646cd0a119d` |
| `lg4/G4_review.md` | `638f38a623dead2812bd67efe1c6de045d957b7a5bde0673e743ac3c163db8b8` |
| `lg4/gate/sha256.csv` | `abec7f38d59965f3cba73f224f365287b2b415a989b4854f376815bc26db1ca4` |
| `lg4/gate/files.csv` | `d32185c7f3272e602ca0dbc56277246c5ab95fe54ccc631b885bc0fe3361a948` |
| `lcgit/gate/commit-verified.json` | `6e8b3e5a60e3e71ee0fd61a5f5b431a50bcc25bf79cfecfb66dc0729b5b4258d` |
| `lcgit/gate/pushed-verified.json` | `ee233f0d10a9667dfd6aece801ade8414befb100456ce5425732b72d0206632c` |
