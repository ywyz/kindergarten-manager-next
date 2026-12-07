"""Approved Windows VERSIONINFO for app, updater and installer loader.

The fixed notices are "Copyright (c) 2026 ywyz" (real symbol) and the on-disk
disclaimer pointing at the About page. Tests cover the rendered PyInstaller
version file, the metadata-only derived Inno Setup loader, the installer script
wiring and - when the verified Inno 6.7.3 toolchain is available - both signed
channel compile paths in isolated scratch roots. Nothing here signs, installs
or touches the installed toolchain.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import build_version_info as version_info

REPO = Path(__file__).resolve().parents[2]
ISCC_ENV = "KGM_INNO_ISCC"
SCRIPT = REPO / ".github" / "scripts" / "build-windows11-signed-preview-installer.ps1"
ISS = REPO / ".github" / "scripts" / "windows11-signed-preview-installer.iss"

COPYRIGHT = "Copyright \u00a9 2026 ywyz"
COMMENTS = (
    "\u672c\u8f6f\u4ef6\u6309\u73b0\u72b6\u63d0\u4f9b\u3002"
    "\u9879\u76ee\u539f\u521b\u4ee3\u7801\u548c\u6587\u6863\u91c7\u7528 MIT \u8bb8\u53ef\u8bc1\u3002"
    "\u5b8c\u6574\u8bb8\u53ef\u4e0e\u514d\u8d23\u58f0\u660e\u89c1\u7a0b\u5e8f\u5185"
    "\u300c\u8bbe\u7f6e \u2192 \u5173\u4e8e\u672c\u8f6f\u4ef6\u300d\u3002"
)


def test_approved_notices_are_fixed_and_exact():
    assert version_info.LEGAL_COPYRIGHT == COPYRIGHT
    assert version_info.COMMENTS == COMMENTS
    assert version_info.COMPANY_NAME == "Kindergarten Manager"


@pytest.mark.parametrize(
    ("value", "expected"),
    (
        ("1.0.1", (1, 0, 1, 0)),
        ("1.0.1-listening-test.20261206", (1, 0, 1, 0)),
        ("1.0.2-test.20261207v1", (1, 0, 2, 0)),
        ("1.0.2-test.20261207", (1, 0, 2, 0)),
        ("0.1.0", (0, 1, 0, 0)),
    ),
)
def test_numeric_version_accepts_release_shapes(value, expected):
    assert version_info.numeric_version(value) == expected


@pytest.mark.parametrize(
    "value",
    (
        "1.0",
        "1.0.1.2",
        "1.0.0-beta",
        "01.2.3",
        "",
        "1.0.0-listening-test.01",
        "1.0.2-test.20261207v0",
        "1.0.2-test.20261207v01",
        "1.0.2-listening-test.20261207v1",
        "1.0.2-test.20260230v1",
    ),
)
def test_numeric_version_rejects_other_shapes(value):
    with pytest.raises(version_info.VersionInfoError):
        version_info.numeric_version(value)

def test_rendered_version_file_parses_with_pyinstaller_loader(tmp_path):
    target = version_info.write_version_info_file(
        tmp_path / "app-version.txt",
        product_name="\u5e7c\u513f\u56ed\u4fe1\u606f\u7ba1\u7406\u7cfb\u7edf",
        original_filename="KindergartenManager.exe",
        version="1.0.1-listening-test.20261206",
        file_description="\u5e7c\u513f\u56ed\u4fe1\u606f\u7ba1\u7406\u7cfb\u7edf 1.0.1",
    )
    text = target.read_text(encoding="utf-8")
    # The PyInstaller loader only accepts its own primitives.
    assert "VSVersionInfo(" in text
    assert "StringStruct('Comments'" in text
    assert "StringStruct('LegalCopyright'" in text
    # Codepage 0409 (en-US) pairs with Translation [1033, 1200].
    assert "'040904b0'" in text
    assert "VarStruct('Translation', [1033, 1200])" in text
    assert text.startswith("# UTF-8\n")

    from PyInstaller.utils.win32 import versioninfo as pyi

    parsed = pyi.load_version_info_from_text_file(str(target))
    strings = {}
    for kid in parsed.kids:
        for table in getattr(kid, "kids", []):
            for item in getattr(table, "kids", []):
                if hasattr(item, "name"):
                    strings[item.name] = item.val
    assert strings["Comments"] == COMMENTS
    assert strings["LegalCopyright"] == COPYRIGHT
    assert strings["CompanyName"] == "Kindergarten Manager"
    assert strings["ProductName"] == "\u5e7c\u513f\u56ed\u4fe1\u606f\u7ba1\u7406\u7cfb\u7edf"
    assert strings["OriginalFilename"] == "KindergartenManager.exe"
    assert strings["ProductVersion"] == "1.0.1-listening-test.20261206"


def test_version_file_writer_refuses_overwrite(tmp_path):
    target = tmp_path / "existing.txt"
    target.write_text("keep", encoding="utf-8")
    with pytest.raises(version_info.VersionInfoError):
        version_info.write_version_info_file(
            target,
            product_name="P",
            original_filename="P.exe",
            version="1.0.0",
        )
    assert target.read_text(encoding="utf-8") == "keep"

def _iscc():
    raw = os.environ.get(ISCC_ENV)
    if raw:
        path = Path(raw)
        return path if path.is_file() else None
    for base in (
        os.environ.get("ProgramFiles(x86)"),
        os.environ.get("ProgramFiles"),
    ):
        if base:
            candidate = Path(base) / "Inno Setup 6" / "ISCC.exe"
            if candidate.is_file():
                return candidate
    return None


def _genuine_loader(iscc):
    return iscc.parent / version_info.INNO_LOADER_NAME


requires_toolchain = pytest.mark.skipif(
    _iscc() is None, reason="verified Inno Setup 6.7.3 toolchain is not installed"
)


def test_loader_pin_matches_the_shipped_module():
    assert version_info.INNO_LOADER_SHA256 == (
        "5475964893adbb33ccc420ad4d88bbdff27dfaaca7580cd6058ea2798893490d"
    )
    assert version_info.INNO_LOADER_NAME == "SetupLdr.e32"
    assert version_info.INNO_LOADER_SIGNATURE_NAME == "SetupLdr.e32.issig"


def test_patch_refuses_an_unpinned_original(tmp_path):
    fake = tmp_path / "SetupLdr.e32"
    fake.write_bytes(b"MZ" + b"\0" * 4096)
    with pytest.raises(version_info.VersionInfoError, match="pinned 6.7.3 digest"):
        version_info.patch_setup_loader(fake, tmp_path / "clone" / "SetupLdr.e32")
    assert not (tmp_path / "clone" / "SetupLdr.e32").exists()


def test_patch_refuses_existing_target(tmp_path):
    source = tmp_path / "SetupLdr.e32"
    source.write_bytes(b"MZ" + b"\0" * 4096)
    target = tmp_path / "clone.e32"
    target.write_bytes(b"keep")
    with pytest.raises(version_info.VersionInfoError):
        version_info.patch_setup_loader(source, target)
    assert target.read_bytes() == b"keep"

FULL_PREVIEW_VERSION = "1.0.2-test.20261207v1"


def _synthetic_version_blob(file_version):
    def text_node(name, value):
        return {
            "key": name,
            "value_type": 1,
            "value": version_info._text_value(value),
            "children": [],
        }

    table = {
        "key": "040904b0",
        "value_type": 1,
        "value": b"",
        "children": [
            text_node("Comments", "synthetic"),
            text_node("LegalCopyright", "synthetic"),
            text_node("FileVersion", file_version),
        ],
    }
    root = {
        "key": "VS_VERSION_INFO",
        "value_type": 0,
        "value": b"\0" * 52,
        "children": [
            {
                "key": "StringFileInfo",
                "value_type": 1,
                "value": b"",
                "children": [table],
            }
        ],
    }
    return version_info._compose_node(root)


def test_loader_file_version_slot_grows_inside_rt_version():
    truncated = "1.0.2-test.20261207v"
    original = _synthetic_version_blob(truncated)
    assert version_info.parse_version_blob(original)["strings"]["FileVersion"] == truncated
    patched = version_info._compose_patched_version_blob(
        original,
        {"FileVersion": FULL_PREVIEW_VERSION},
        {"FileVersion"},
    )
    assert version_info.parse_version_blob(patched)["strings"]["FileVersion"] == (
        FULL_PREVIEW_VERSION
    )
    assert len(patched) > len(original)
    with pytest.raises(version_info.VersionInfoError, match="string nodes are missing"):
        version_info._compose_patched_version_blob(
            original, {}, {"FileVersion"}
        )


@requires_toolchain
def test_derived_loader_changes_only_version_info(tmp_path):
    genuine = _genuine_loader(_iscc())
    original = genuine.read_bytes()
    assert version_info._sha256(original) == version_info.INNO_LOADER_SHA256
    target = tmp_path / "SetupLdr.e32"
    record = version_info.patch_setup_loader(
        genuine, target, file_version=FULL_PREVIEW_VERSION
    )
    assert record["original_sha256"] == version_info.INNO_LOADER_SHA256
    assert record["changed_outside_version_info"] == 0
    clone = target.read_bytes()
    assert len(clone) == len(original)
    changed = [i for i, (a, b) in enumerate(zip(original, clone)) if a != b]
    assert changed, "the derived loader must actually rewrite VERSIONINFO"
    start = record["version_info_offset"]
    end = start + record["version_info_size"]
    assert min(changed) >= start and max(changed) < end
    parsed = version_info.read_version_info(target)
    assert parsed["strings"]["Comments"] == COMMENTS
    assert parsed["strings"]["LegalCopyright"] == COPYRIGHT
    assert parsed["strings"]["FileVersion"] == FULL_PREVIEW_VERSION

def test_inno_script_declares_approved_directives_and_bound_loader():
    # UTF-8 with or without a BOM is fine: the verified 6.7.3 compiler
    # accepted this exact file. No extra file-format rule is required.
    text = ISS.read_bytes().decode("utf-8-sig")
    assert "VersionInfoCopyright=Copyright \u00a9 2026 ywyz" in text
    assert "VersionInfoCompany=Kindergarten Manager" in text
    assert text.count("VersionInfoCompany=") == 1
    # Only supported [Setup] directives are used; 6.7.3 has no
    # VersionInfoComments directive, and its absence is not a file-format
    # claim about the prose comments in the same file.
    directives = set(re.findall(r"^([A-Za-z][A-Za-z0-9]*)\s*=", text, re.M))
    assert "VersionInfoComments" not in directives
    assert "VersionInfoCopyright" in directives
    assert "VersionInfoTextVersion={#AppVersion}" in text
    assert "VersionInfoTextVersion={#AppVersion} ({#BuildId})" not in text
    assert "#ifdef DerivedSetupLdrSha256" in text
    assert 'GetSHA256OfFile(CompilerPath + "SetupLdr.e32") != DerivedSetupLdrSha256' in text
    assert "DisablePrecompiledFileVerifications=setupldr" in text
    # The exemption must not disable any other precompiled-file check.
    assert text.count("DisablePrecompiledFileVerifications=") == 1
    # The original header/AppComments contract still carries the build id.
    assert "AppComments={#MyComments}{#BuildId}" in text
    assert "SignTool=certum" in text and "SignedUninstaller=yes" in text


def test_wrapper_derives_a_private_verified_loader_for_both_paths():
    source = SCRIPT.read_text(encoding="utf-8-sig")
    assert "$vendorCompilerDir = Split-Path -Parent $IsccPath" in source
    assert "$genuineLoader = Join-Path $vendorCompilerDir 'SetupLdr.e32'" in source
    assert "$privateToolchainNonce = [guid]::NewGuid().ToString('N')" in source
    assert '("inno-build-" + $privateToolchainNonce)' in source
    assert "$privateCompilerDir = Join-Path $buildWorkDir 'compiler'" in source
    # Never write the genuine loader.
    assert "-Destination $genuineLoader" not in source
    assert "-Destination $genuineCopied" not in source
    assert "$derivedLoaderPath = Join-Path $privateCompilerDir 'SetupLdr.e32'" in source
    assert "--file-version $AppVersion" in source
    assert "Derived loader FileVersion slot does not hold the full AppVersion" in source
    assert "$installerInfo.FileVersion" in source
    assert "Installer FileVersion is not the full AppVersion" in source
    assert "changed_outside_version_info" in source
    assert '"/DDerivedSetupLdrSha256=$derivedLoaderSha256"' in source
    assert "private_compiler = $privateCompilerDir" in source
    assert "vendor_toolset_read_only = $true" in source
    assert "-ne $loaderPin" in source
    assert "if (Test-Overlaps $OutputDir $vendorCompilerDir)" in source
    assert "if (Test-Overlaps $buildWorkDir $guarded)" in source
    assert "FileVersionInfo]::GetVersionInfo($installer)" in source
    assert "[StringComparison]::Ordinal" in source


def test_wrapper_never_shadows_the_caller_build_id():
    source = SCRIPT.read_text(encoding="utf-8-sig")
    # PowerShell is case-insensitive: a scratch $buildId would clobber the
    # public $BuildId parameter that must match the signed payload identity.
    assert "$buildId =" not in source
    assert "$BuildId =" not in source
    assert '"/DBuildId=$BuildId"' in source
    assert "build_id = $BuildId" in source

def _write_identity(root, *, channel, version, build_id):
    payload = {
        "app_id": "kindergarten-manager-next",
        "app_name": "KindergartenManager",
        "channel": channel,
        "version": version,
        "build_id": build_id,
        "package_format": "pyinstaller-onedir-zip-v1",
        "platform": "windows",
        "arch": "x64",
        "python": "3.14.10",
        "database_revision": "synthetic",
    }
    (root / "_internal").mkdir(parents=True, exist_ok=True)
    (root / "_internal" / "build_identity.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )
    (root / "package-info.json").write_text(json.dumps(payload), encoding="utf-8")
    release = {
        "schema_version": 1,
        "provider": "github",
        "github_repo": "ywyz/kindergarten-manager-next",
        "metadata_path": "/repos/ywyz/kindergarten-manager-next/releases/latest",
        "channel": channel,
        "public_keys": {"synthetic": "abc"},
    }
    (root / "_internal" / "update_release.json").write_text(
        json.dumps(release), encoding="utf-8"
    )
    return release

def _run_wrapper(tmp_path, *, channel, version, build_id):
    iscc = _iscc()
    shell = shutil.which("pwsh") or shutil.which("powershell")
    assert shell and iscc
    app = tmp_path / ("app-" + channel)
    updater = tmp_path / ("updater-" + channel)
    app.mkdir(parents=True)
    updater.mkdir(parents=True)
    (app / "KindergartenManager.exe").write_bytes(b"MZ synthetic app")
    (updater / "KindergartenManagerUpdater.exe").write_bytes(b"MZ synthetic updater")
    release = _write_identity(app, channel=channel, version=version, build_id=build_id)
    (updater / "update_release.json").write_text(json.dumps(release), encoding="utf-8")
    runtime = tmp_path / ("webview2-" + channel + ".exe")
    runtime.write_bytes(b"MZ synthetic runtime")
    out = tmp_path / ("out-" + channel)
    completed = subprocess.run(
        [
            shell, "-NoProfile", "-NonInteractive", "-File", str(SCRIPT),
            "-AppSource", str(app), "-UpdaterSource", str(updater),
            "-OutputDir", str(out), "-AppVersion", version,
            "-NumericVersion", "1.0.1.0", "-BuildId", build_id,
            "-WebView2RuntimeInstaller", str(runtime),
            "-IsccPath", str(iscc), "-Channel", channel, "-SyntaxCheck",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=900,
    )
    return completed, out


def _exe_strings(path):
    from PyInstaller.utils.win32 import versioninfo as reader

    info = reader.read_version_info_from_executable(str(path))
    strings = {}
    for kid in info.kids:
        for table in getattr(kid, "kids", []):
            for item in getattr(table, "kids", []):
                if hasattr(item, "name"):
                    strings[item.name] = item.val
    return strings


@requires_toolchain
def test_preview_channel_keeps_build_id_and_exact_notices(tmp_path):
    completed, out = _run_wrapper(
        tmp_path,
        channel="preview",
        version="1.0.1-listening-test.20990101",
        build_id="preview-check",
    )
    assert completed.returncode == 0, (completed.stdout + completed.stderr)[-2000:]
    installer = out / "KGNext-Windows-x64-Preview-Setup.exe"
    summary = json.loads((out / "build-summary.json").read_text(encoding="utf-8"))
    assert summary["build_id"] == "preview-check"
    assert summary["version_info"]["comments_exact"] is True
    assert summary["version_info"]["legal_copyright_exact"] is True
    assert summary["version_info"]["changed_outside_version_info"] == 0
    strings = _exe_strings(installer)
    assert strings["Comments"] == COMMENTS
    assert strings["LegalCopyright"] == COPYRIGHT
    assert "preview-check" in strings["FileDescription"]

@requires_toolchain
def test_stable_channel_keeps_build_id_and_exact_notices(tmp_path):
    completed, out = _run_wrapper(
        tmp_path,
        channel="stable",
        version="1.0.1",
        build_id="stable-check",
    )
    assert completed.returncode == 0, (completed.stdout + completed.stderr)[-2000:]
    installer = out / "KGNext-Windows-x64-Setup.exe"
    summary = json.loads((out / "build-summary.json").read_text(encoding="utf-8"))
    assert summary["channel"] == "stable"
    assert summary["build_id"] == "stable-check"
    assert summary["version_info"]["comments_exact"] is True
    assert summary["version_info"]["legal_copyright_exact"] is True
    strings = _exe_strings(installer)
    assert strings["Comments"] == COMMENTS
    assert strings["LegalCopyright"] == COPYRIGHT
    assert "stable-check" in strings["FileDescription"]

@requires_toolchain
def test_wrapper_leaves_the_vendor_toolset_untouched(tmp_path):
    vendor = _iscc().parent
    watched = [
        name
        for name in (version_info.INNO_LOADER_NAME, "ISCmplr.dll", "Setup.e32")
        if (vendor / name).is_file()
    ]
    before = {name: version_info._sha256((vendor / name).read_bytes()) for name in watched}
    completed, _ = _run_wrapper(
        tmp_path,
        channel="preview",
        version="1.0.1-listening-test.20990101",
        build_id="readonly-check",
    )
    assert completed.returncode == 0, (completed.stdout + completed.stderr)[-2000:]
    after = {name: version_info._sha256((vendor / name).read_bytes()) for name in watched}
    assert after == before
    # No stray scratch directory was created beside the genuine toolset.
    assert not list(vendor.glob("inno-build-*"))