"""Build the small independent U2 updater (Windows PyInstaller support).

The updater is a separate onedir program under the registered install root's
``updater`` directory (``{app}/updater``) and never loads the application
package it is switching.  This script is build support only; the U2 engineering
round does not execute it or build/run a frozen package.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import d0_paths
import update_identity
from build_version_info import VersionInfoError, write_version_info_file

APP_NAME = "KindergartenManagerUpdater"
ORIGINAL_FILENAME = "KindergartenManagerUpdater.exe"


def resolve_release_identity(
    version: str | None = None, channel: str | None = None
) -> tuple[str, str]:
    """Resolve the updater's stable default or an explicit release pair.

    Existing callers pass neither value, so the updater follows the current
    source identity.  A preview caller may pass only ``version``; its channel
    is inferred from the approved preview shape.
    """
    if version is None and channel is None:
        return update_identity.APP_VERSION, update_identity.CHANNEL
    if version is None:
        raise SystemExit("--channel 需要同时提供 --version")
    if not isinstance(version, str) or not version:
        raise SystemExit("--version 必须是非空字符串")
    if channel is None:
        channel = (
            "preview"
            if update_identity.is_preview_version(version)
            else "stable"
        )
    if channel not in ("stable", "preview"):
        raise SystemExit("--channel 必须是 stable 或 preview")
    try:
        update_identity.version_key(version)
    except ValueError as exc:
        raise SystemExit(f"版本不是正式版或预览版形状：{version}") from exc
    if update_identity.is_preview_version(version) != (channel == "preview"):
        raise SystemExit(f"版本与渠道不匹配：{version} / {channel}")
    return version, channel


def _version_info_path(spec_dir: Path) -> Path:
    base = spec_dir / f"{APP_NAME}.version-info.txt"
    if not base.exists():
        return base
    # Keep repeated builds working without deleting an earlier build artifact.
    return spec_dir / f"{APP_NAME}.{uuid.uuid4().hex}.version-info.txt"


def build(
    dist_root: Path,
    work_dir: Path,
    spec_dir: Path,
    *,
    version: str | None = None,
    channel: str | None = None,
) -> Path:
    release_version, _release_channel = resolve_release_identity(version, channel)
    try:
        version_file = write_version_info_file(
            _version_info_path(spec_dir),
            product_name=APP_NAME,
            original_filename=ORIGINAL_FILENAME,
            version=release_version,
        )
    except (VersionInfoError, OSError) as exc:
        raise SystemExit(f"更新器版本资源生成失败：{exc}") from exc
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--version-file",
        str(version_file),
        "--name",
        APP_NAME,
        "--distpath",
        str(dist_root),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(spec_dir),
        "--paths",
        str(d0_paths.APP_DIR),
        "--hidden-import",
        "cryptography.hazmat.primitives.asymmetric.ed25519",
        str(d0_paths.APP_DIR / "update_helper.py"),
    ]
    subprocess.run(command, check=True, cwd=d0_paths.REPO_ROOT)
    package = dist_root / APP_NAME
    executable = package / f"{APP_NAME}.exe"
    if not executable.is_file():
        raise SystemExit(f"更新器打包输出异常：{package}")
    return package


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the independent U2 updater")
    parser.add_argument("--dist-root", default=str(d0_paths.REPO_ROOT / "build" / "desktop-update" / "package"))
    parser.add_argument("--work-dir", default=str(d0_paths.REPO_ROOT / "build" / "desktop-update" / "work"))
    parser.add_argument("--spec-dir", default=str(d0_paths.REPO_ROOT / "build" / "desktop-update" / "spec"))
    parser.add_argument(
        "--version",
        default=None,
        help=(
            "full release version (stable X.Y.Z or preview "
            "X.Y.Z-test.YYYYMMDD[vK] / X.Y.Z-test.N / historical "
            "X.Y.Z-listening-test.N); default is the current APP_VERSION"
        ),
    )
    parser.add_argument(
        "--channel",
        choices=("stable", "preview"),
        default=None,
        help="release channel; inferred from --version when omitted",
    )
    parser.add_argument(
        "--release-config",
        default=None,
        help="build-time fixed release trust config copied beside the updater exe",
    )
    args = parser.parse_args()
    package = build(
        Path(args.dist_root),
        Path(args.work_dir),
        Path(args.spec_dir),
        version=args.version,
        channel=args.channel,
    )
    if args.release_config:
        shutil.copy2(args.release_config, package / "update_release.json")
    print(package)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
