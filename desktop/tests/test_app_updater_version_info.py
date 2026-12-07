"""Windows VERSIONINFO wiring for the E14 app and independent updater.

The real builders must keep their existing CLI/default behavior while passing a
generated PyInstaller ``--version-file``.  The last test builds two actual
PyInstaller executables and reads their PE RT_VERSION resources directly; it is
skipped off Windows or when PyInstaller is unavailable.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import build_e14
import build_update_helper
import build_version_info
import update_identity


def _capture_pyinstaller(monkeypatch, module):
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        command = list(command)
        commands.append(command)
        name = command[command.index("--name") + 1]
        dist_root = Path(command[command.index("--distpath") + 1])
        package = dist_root / name
        package.mkdir(parents=True, exist_ok=True)
        (package / f"{name}.exe").write_bytes(b"MZ")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    return commands


def _pairs(command: list[str]) -> dict[str, str]:
    return dict(zip(command, command[1:]))


def _version_text(version_file: str) -> str:
    return Path(version_file).read_text(encoding="utf-8")


def test_e14_main_package_version_info_uses_shipped_identity(monkeypatch, tmp_path):
    commands = _capture_pyinstaller(monkeypatch, build_e14)
    build_e14.build_package(
        tmp_path / "dist",
        tmp_path / "frontend",
        tmp_path / "work",
        tmp_path / "spec",
        release_version="1.0.1-listening-test.20261213",
        release_channel="preview",
    )

    pairs = _pairs(commands[0])
    version_file = Path(pairs["--version-file"])
    assert version_file.is_file()
    assert version_file.name == f"{build_e14.APP_NAME}.version-info.txt"
    text = _version_text(pairs["--version-file"])
    assert "'OriginalFilename', 'KindergartenManager.exe'" in text
    assert f"'ProductName', '{update_identity.APP_NAME}'" in text
    assert "'FileVersion', '1.0.1-listening-test.20261213'" in text
    assert "'ProductVersion', '1.0.1-listening-test.20261213'" in text
    assert f"'LegalCopyright', '{build_version_info.LEGAL_COPYRIGHT}'" in text
    assert "'Comments', '" in text


def test_e14_main_package_accepts_indexed_date_preview(monkeypatch, tmp_path):
    commands = _capture_pyinstaller(monkeypatch, build_e14)
    build_e14.build_package(
        tmp_path / "dist",
        tmp_path / "frontend",
        tmp_path / "work",
        tmp_path / "spec",
        release_version="1.0.2-test.20261207v1",
        release_channel="preview",
    )

    pairs = _pairs(commands[0])
    text = _version_text(pairs["--version-file"])
    assert "'FileVersion', '1.0.2-test.20261207v1'" in text
    assert "'ProductVersion', '1.0.2-test.20261207v1'" in text
    assert build_version_info.numeric_version(
        "1.0.2-test.20261207v1"
    ) == (1, 0, 2, 0)


def test_e14_package_defaults_to_current_source_identity(monkeypatch, tmp_path):
    commands = _capture_pyinstaller(monkeypatch, build_e14)
    build_e14.build_package(
        tmp_path / "dist",
        tmp_path / "frontend",
        tmp_path / "work",
        tmp_path / "spec",
    )

    pairs = _pairs(commands[0])
    text = _version_text(pairs["--version-file"])
    assert f"'OriginalFilename', 'KindergartenManager.exe'" in text
    assert f"'ProductVersion', '{update_identity.APP_VERSION}'" in text
    assert f"'ProductName', '{update_identity.APP_NAME}'" in text


def test_e14_package_reuses_spec_dir_with_unique_version_files(
    monkeypatch, tmp_path
):
    commands = _capture_pyinstaller(monkeypatch, build_e14)
    spec_dir = tmp_path / "spec"
    build_e14.build_package(
        tmp_path / "dist-first",
        tmp_path / "frontend-first",
        tmp_path / "work-first",
        spec_dir,
    )
    build_e14.build_package(
        tmp_path / "dist-second",
        tmp_path / "frontend-second",
        tmp_path / "work-second",
        spec_dir,
        release_version="1.0.1-listening-test.20261213",
        release_channel="preview",
    )

    first_file = Path(_pairs(commands[0])["--version-file"])
    second_file = Path(_pairs(commands[1])["--version-file"])
    assert first_file.is_file() and second_file.is_file()
    assert first_file != second_file
    assert first_file.name == f"{build_e14.APP_NAME}.version-info.txt"
    assert second_file.name.startswith(f"{build_e14.APP_NAME}.")
    assert "'FileVersion', '1.0.1-listening-test.20261213'" in _version_text(
        str(second_file)
    )


def test_updater_build_writes_version_info_for_both_channels(monkeypatch, tmp_path):
    commands = _capture_pyinstaller(monkeypatch, build_update_helper)

    build_update_helper.build(
        tmp_path / "dist-default",
        tmp_path / "work-default",
        tmp_path / "spec-default",
    )
    build_update_helper.build(
        tmp_path / "dist-preview",
        tmp_path / "work-preview",
        tmp_path / "spec-preview",
        version="1.0.1-listening-test.20261213",
    )
    build_update_helper.build(
        tmp_path / "dist-stable",
        tmp_path / "work-stable",
        tmp_path / "spec-stable",
        version="1.2.3",
        channel="stable",
    )

    default_text = _version_text(_pairs(commands[0])["--version-file"])
    preview_text = _version_text(_pairs(commands[1])["--version-file"])
    stable_text = _version_text(_pairs(commands[2])["--version-file"])
    assert f"'OriginalFilename', '{build_update_helper.ORIGINAL_FILENAME}'" in default_text
    assert f"'ProductVersion', '{update_identity.APP_VERSION}'" in default_text
    assert "'FileVersion', '1.0.1-listening-test.20261213'" in preview_text
    assert "'FileVersion', '1.2.3'" in stable_text

    with pytest.raises(SystemExit):
        build_update_helper.build(
            tmp_path / "dist-bad",
            tmp_path / "work-bad",
            tmp_path / "spec-bad",
            version="1.2.3",
            channel="preview",
        )


def test_updater_build_reuses_spec_dir_with_unique_version_files(
    monkeypatch, tmp_path
):
    commands = _capture_pyinstaller(monkeypatch, build_update_helper)
    spec_dir = tmp_path / "spec"
    build_update_helper.build(
        tmp_path / "dist-first",
        tmp_path / "work-first",
        spec_dir,
    )
    build_update_helper.build(
        tmp_path / "dist-second",
        tmp_path / "work-second",
        spec_dir,
        version="1.2.3",
        channel="stable",
    )

    first_file = Path(_pairs(commands[0])["--version-file"])
    second_file = Path(_pairs(commands[1])["--version-file"])
    assert first_file.is_file() and second_file.is_file()
    assert first_file != second_file
    assert first_file.name == f"{build_update_helper.APP_NAME}.version-info.txt"
    assert second_file.name.startswith(f"{build_update_helper.APP_NAME}.")
    assert "'FileVersion', '1.2.3'" in _version_text(str(second_file))


def test_updater_cli_preserves_existing_callers_and_accepts_preview(
    monkeypatch, tmp_path
):
    calls: list[dict] = []

    def fake_build(dist_root, work_dir, spec_dir, **kwargs):
        calls.append(
            {
                "dist": Path(dist_root),
                "work": Path(work_dir),
                "spec": Path(spec_dir),
                **kwargs,
            }
        )
        return Path(dist_root) / build_update_helper.APP_NAME

    monkeypatch.setattr(build_update_helper, "build", fake_build)
    common = [
        "build_update_helper.py",
        "--dist-root",
        str(tmp_path / "dist"),
        "--work-dir",
        str(tmp_path / "work"),
        "--spec-dir",
        str(tmp_path / "spec"),
    ]
    monkeypatch.setattr(sys, "argv", common)
    assert build_update_helper.main() == 0
    assert calls[-1]["version"] is None
    assert calls[-1]["channel"] is None

    monkeypatch.setattr(
        sys,
        "argv",
        [*common, "--version", "1.0.1-listening-test.20261213"],
    )
    assert build_update_helper.main() == 0
    assert calls[-1]["version"] == "1.0.1-listening-test.20261213"
    assert calls[-1]["channel"] is None


def test_build_freeze_covers_notice_and_version_build_inputs():
    build_required = {
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "desktop/build_version_info.py",
        "desktop/build_update_helper.py",
        ".github/scripts/build-windows11-signed-preview-installer.ps1",
        ".github/scripts/windows11-signed-preview-installer.iss",
    }
    verification_required = {
        "desktop/tests/test_app_updater_version_info.py",
    }
    assert build_required <= set(build_e14.SOURCE_GROUPS["build"])
    assert verification_required <= set(build_e14.SOURCE_GROUPS["verification"])
    freeze = build_e14.source_freeze()
    frozen_paths = {
        item["path"].replace("\\", "/") for item in freeze["files"]
    }
    assert (build_required | verification_required) <= frozen_paths


@pytest.mark.skipif(
    not sys.platform.startswith("win"),
    reason="PE VERSIONINFO can only be read on Windows",
)
def test_actual_pyinstaller_pe_has_main_and_updater_version_resources(tmp_path):
    pytest.importorskip("PyInstaller")
    probe = tmp_path / "probe.py"
    probe.write_text("print('version-info probe')\n", encoding="utf-8")

    cases = (
        (
            "KindergartenManager",
            "KindergartenManager.exe",
            update_identity.APP_VERSION,
        ),
        (
            "KindergartenManagerUpdater",
            "KindergartenManagerUpdater.exe",
            "1.0.1-listening-test.20261213",
        ),
    )
    for name, original_filename, version in cases:
        root = tmp_path / name
        root.mkdir()
        version_file = build_version_info.write_version_info_file(
            root / "version-info.txt",
            product_name=name,
            original_filename=original_filename,
            version=version,
        )
        dist = root / "dist"
        work = root / "work"
        spec = root / "spec"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "--noconfirm",
                "--clean",
                "--onedir",
                "--windowed",
                "--log-level",
                "ERROR",
                "--name",
                name,
                "--version-file",
                str(version_file),
                "--distpath",
                str(dist),
                "--workpath",
                str(work),
                "--specpath",
                str(spec),
                str(probe),
            ],
            check=True,
            cwd=tmp_path,
            timeout=180,
        )
        executable = dist / name / f"{name}.exe"
        info = build_version_info.read_version_info(executable)
        strings = info["strings"]
        assert strings["OriginalFilename"] == original_filename
        assert strings["ProductName"] == name
        assert strings["FileVersion"] == version
        assert strings["ProductVersion"] == version
        assert strings["LegalCopyright"] == build_version_info.LEGAL_COPYRIGHT
        assert strings["Comments"] == build_version_info.COMMENTS
        assert info["file_version"] == build_version_info.numeric_version(version)
        assert info["product_version"] == build_version_info.numeric_version(version)
