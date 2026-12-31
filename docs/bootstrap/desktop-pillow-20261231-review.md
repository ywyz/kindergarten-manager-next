# Pillow 依赖告警核查

2026-12-31，北京时间 20:00 初核，20:18 复核。见[当前任务](../tasks/current.md)和 [WD1 复审环境](desktop-webdav-wd1-reopen-20261231.md)。

**三个中危告警仍开放，等待正式修复版。** GitHub 依赖告警 #23、#24、#25 分别落在 `backend/uv.lock`、`desktop/requirements-d1.lock.txt`、`backend/pyproject.toml`。它们对应同一条 [Pillow 上游公告 GHSA-rr9w-vmjp-9cg9](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9)。

## 本轮核查

- 上游公告列出受影响范围 `<=13.0.0`，修复版为 `13.1.0`。两次读取 [PyPI 正式发行索引](https://pypi.org/project/pillow/#history)时最高稳定版仍为 `13.0.0`，没有 13.1.0 发行文件。仓库告警返回的首个已修复版本仍为空。
- `main@b512c48` 与 `dev@e6ccff9` 的三份文件逐一相同。本次 Windows x64、标准 GIL CPython 3.14.10 使用 Pillow 13.0.0。两份锁中均有 PyPI 所列 `pillow-13.0.0-cp314-cp314-win_amd64.whl` 的 SHA-256 `f7cbb7a64e7ec664775195e4f81923bc8a93d9451b963f844e59118f63147a7a`。
- 对两提交的已跟踪 Python 文件检索并核对导入。主线 33 个、开发线 34 个文件导入 PIL，未见直接使用 `ImageMath` 或 `_imagingmath`。间接调用、动态加载及外部组件仍有不确定性。不能据此判定不受影响。
- 已获升级许可。当前没有可锁定的正式修复版，保留原版本、告警和锁文件，未以预发行包或未发布源码替代。WD1 合成核查的结果仅适用于原锁。

## 可升级时的复验顺序

1. 核对公告、正式发行元数据和目标 Windows wheel。由原 OpenCode 在隔离开发副本同步更新依赖声明、后端锁和桌面锁，列出所有连带变化。Codex 独立比对来源、版本、摘要和实际安装结果。
2. 在新环境复验观察与倾听图片读写、方向及衍生图、Word 导出、完整备份及恢复冷开。按实际变化重核 WD1 基线。保留旧环境及失败样例。
3. 开发线验收和默认分支更新分别按当轮 Git 授权办理。待默认分支实际包含修复并由 GitHub 复扫后，逐条确认告警状态。

受限原件 `lcup01/pillow.json` 与 `lcup01/pillow-recheck.json` 的 SHA-256 分别为 `34cab78458c5dc24e777191334e303138c033e7959e616cef0cdd3b51169c72a`、`a1c12534e48e42a6c295d223d0eb69551cd52c36c463e71ca3b66ce00a2dd981`。
