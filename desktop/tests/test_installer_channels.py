"""Channel identity for the packaged installers and 360 sandbox NSIS script.

These are static/contract tests plus one optional real-NSIS syntax compile.
They never sign, install, download or touch business data.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import subprocess
from pathlib import Path

import pytest
from PIL import Image

import build_e14

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / ".github" / "scripts"
ASSETS = REPO / "desktop" / "assets"
ISS = SCRIPTS / "windows11-signed-preview-installer.iss"
INNO_WRAPPER = SCRIPTS / "build-windows11-signed-preview-installer.ps1"
NSI = SCRIPTS / "windows11-nsis-360-sandbox-preview.nsi"
NSIS_WRAPPER = SCRIPTS / "build-windows11-nsis-360-sandbox-preview.ps1"

STABLE_APP_ID = "D3E6F1A2-7B4C-4D8E-A1F9-5C2B8E6D4A70"
PREVIEW_APP_ID = "FD74C3C8-0EEB-4C88-9E7D-3F3042CFF823"
PREVIEW_SHORTCUT = "幼儿园信息管理系统（预览版）"
STABLE_SHORTCUT = "幼儿园信息管理系统"
SANDBOX_SHORTCUT = "幼儿园信息管理系统（360沙箱测试版）"
PREVIEW_ICON_SIZES = {(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)}


def _near(pixel, target, tolerance=28):
    return all(abs(int(a) - int(b)) <= tolerance for a, b in zip(pixel[:3], target[:3]))


def _count_near(image, target, tolerance=28):
    raw = image.convert("RGBA").tobytes()
    return sum(
        1
        for offset in range(0, len(raw), 4)
        if _near(raw[offset : offset + 4], target, tolerance)
    )


def test_preview_icon_has_all_sizes_and_channel_palette():
    formal = Image.open(ASSETS / "app_icon.ico")
    preview = Image.open(ASSETS / "app_icon_preview.ico")
    assert set(formal.info["sizes"]) == PREVIEW_ICON_SIZES
    assert set(preview.info["sizes"]) == PREVIEW_ICON_SIZES
    assert (ASSETS / "app_icon_preview_master.png").is_file()
    assert (ASSETS / "app_icon_preview_256.png").is_file()

    master = Image.open(ASSETS / "app_icon_preview_master.png")
    assert master.size == (1024, 1024)
    thumb = Image.open(ASSETS / "app_icon_preview_256.png").convert("RGBA")
    assert thumb.size == (256, 256)

    # Bright indigo tile, cream book and gold sprout must all be present.
    assert _count_near(thumb, (86, 72, 224)) > 8000
    assert _count_near(thumb, (246, 239, 221)) > 2500
    assert _count_near(thumb, (240, 180, 48)) > 200
    # The explicit preview badge is in the upper-right quadrant.
    badge = thumb.crop((150, 10, 256, 110))
    assert _count_near(badge, (246, 239, 221)) > 400
    assert _count_near(badge, (86, 72, 224)) > 100

    # Formal artwork is untouched: dark teal tile, not the preview indigo.
    formal_thumb = formal.convert("RGBA")
    assert _near(formal_thumb.getpixel((128, 20)), (16, 77, 82), 20)
    assert not _near(formal_thumb.getpixel((128, 20)), (86, 72, 224), 20)
    assert _near(thumb.getpixel((128, 20)), (86, 72, 224), 20)
    preview.size = (16, 16)
    preview.load()
    preview16 = preview.convert("RGBA")
    assert _near(preview16.getpixel((1, 1)), (86, 72, 224), 32)


def test_build_e14_selects_only_the_channel_icon(tmp_path, monkeypatch):
    assert build_e14.resolve_app_icon("stable") == build_e14.APP_ICON
    assert build_e14.resolve_app_icon("preview") == build_e14.APP_ICON_PREVIEW
    assert build_e14.APP_ICON.name == "app_icon.ico"
    assert build_e14.APP_ICON_PREVIEW.name == "app_icon_preview.ico"
    with pytest.raises(SystemExit):
        build_e14.resolve_app_icon("unknown")

    spec = tmp_path / "spec"
    spec.mkdir()

    def fake_version_file(spec_dir, **_kwargs):
        path = spec_dir / "synthetic-version.txt"
        path.write_text("synthetic", encoding="utf-8")
        return path

    monkeypatch.setattr(build_e14, "write_package_version_info", fake_version_file)
    commands = []
    monkeypatch.setattr(build_e14.subprocess, "run", lambda command, **_kw: commands.append(command))

    def build(channel, version, expected_icon):
        dist = tmp_path / ("dist-" + channel)
        package = dist / build_e14.APP_NAME
        package.mkdir(parents=True)
        (package / f"{build_e14.APP_NAME}.exe").write_bytes(b"MZ synthetic")
        build_e14.build_package(
            dist,
            tmp_path / "frontend",
            tmp_path / ("work-" + channel),
            spec,
            release_version=version,
            release_channel=channel,
        )
        command = commands[-1]
        assert command[command.index("--icon") + 1] == str(expected_icon)

    build("preview", "1.0.4-test.20261212v1", build_e14.APP_ICON_PREVIEW)
    build("stable", "1.0.4", build_e14.APP_ICON)


def test_isolated_nsis_layout_is_not_a_managed_preview_root(tmp_path, monkeypatch):
    import sys

    import update_paths

    exe = tmp_path / "runtime" / "KindergartenManager.exe"
    updater = tmp_path / "tools" / "KindergartenManagerUpdater.exe"
    exe.parent.mkdir()
    updater.parent.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert update_paths._executable_install_root() is None
    monkeypatch.setattr(sys, "executable", str(updater))
    assert update_paths._executable_install_root() is None
    # The regular managed layout is still recognised; only the sandbox is
    # deliberately outside it.
    managed = tmp_path / "app" / "KindergartenManager.exe"
    managed.parent.mkdir()
    monkeypatch.setattr(sys, "executable", str(managed))
    assert update_paths._executable_install_root() == tmp_path


def test_inno_installer_channel_names_publisher_and_icons():
    text = ISS.read_bytes().decode("utf-8-sig")
    stable = text.split("#ifdef Stable", 1)[1].split("#else", 1)[0]
    preview = text.split("#else", 1)[1].split("#endif", 1)[0]

    assert f'#define MyAppId "{{{{{STABLE_APP_ID}}}"' in stable
    assert f'#define MyAppId "{{{{{PREVIEW_APP_ID}}}"' in preview
    assert '#define MyDisplayName "幼儿园信息管理系统"' in stable
    assert f'#define MyDisplayName "{PREVIEW_SHORTCUT}"' in preview
    assert f'#define MyShortcutName "{STABLE_SHORTCUT}"' in stable
    assert f'#define MyShortcutName "{PREVIEW_SHORTCUT}"' in preview
    assert f'#define MyShortcutGroup "{STABLE_SHORTCUT}"' in stable
    assert f'#define MyShortcutGroup "{PREVIEW_SHORTCUT}"' in preview
    assert "MyFallbackShortcut" not in text
    assert f'#define MyUninstallKey "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{{{STABLE_APP_ID}}}_is1"' in stable
    assert f'#define MyUninstallKey "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{{{PREVIEW_APP_ID}}}_is1"' in preview
    assert STABLE_APP_ID in text and PREVIEW_APP_ID in text
    assert text.count("AppPublisher=岳炜") == 1
    assert "Check: CanWriteStartMenuShortcut" in text
    assert "Check: CanWriteDesktopShortcut" in text

    assert 'app_icon_preview.ico' in preview
    assert 'app_icon_preview.ico' not in stable
    assert '#define AppIcon "..\\..\\desktop\\assets\\app_icon.ico"' in stable

    # Both signed-channel controls survive; publisher/company stay 岳炜.
    assert "SignTool=certum" in text
    assert "SignedUninstaller=yes" in text
    assert "#ifdef UnsignedSyntaxCheck" in text
    assert "SignedUninstaller=no" in text
    assert "VersionInfoCompany=岳炜" in text
    assert "AppPublisher=岳炜" in text

    # The old exact-title checks stay, with a bounded read-only enumeration for
    # the new versioned native titles.  No process is closed or terminated.
    assert "GetTopWindow@user32.dll" in text
    assert "GetWindow@user32.dll" in text
    assert "function GetWindowTextW(hWnd: HWND; lpString: String;" in text
    assert "var lpString" not in text
    assert "GetWindowTextW@user32.dll" in text
    assert "GW_HWNDNEXT = 2" in text
    assert "MAX_TOP_WINDOW_SCAN = 512" in text
    assert "MAX_WINDOW_TITLE_CHARS = 512" in text
    assert "RunningApplicationWindowDetected" in text
    assert "AppWindowTitleMatches" in text
    assert "幼儿园信息管理系统（预览版） " in text
    assert "(First >= '0') and (First <= '9')" in text
    assert "FindWindowByWindowName('幼儿园信息管理系统')" in text
    assert "(FindWindowByWindowName('KindergartenManager Signed Preview') <> 0)" in text
    assert "or RunningApplicationWindowDetected()" in text
    assert "TerminateProcess" not in text
    assert "WM_CLOSE" not in text
    assert "PostMessage" not in text

    install_delete = text.split("[InstallDelete]", 1)[1].split("[Run]", 1)[0]
    assert not any(
        line.strip().startswith("Type: files") and ".lnk" in line
        for line in install_delete.splitlines()
    )
    assert "CreateOleObject('WScript.Shell')" in text
    assert "function GetShortcutTarget" in text
    assert "function ShortcutTargetEquals" in text
    assert "function RegisteredPreviewExe" in text
    assert "function TryMigrateOldPreviewShortcut" in text
    assert "procedure PrepareShortcutConflicts" in text
    assert "function CanWriteShortcut" in text
    can_write_body = text.split("function CanWriteShortcut", 1)[1].split(
        "function CanWriteStartMenuShortcut", 1
    )[0]
    assert "RegQueryStringValue" not in can_write_body
    assert "FileExists(ShortcutPath)" in can_write_body
    assert "function CanWriteStartMenuShortcut" in text
    assert "function CanWriteDesktopShortcut" in text
    assert "procedure RemoveOwnLegacyShortcuts" in text
    assert "DeleteShortcutIfTarget" in text
    assert "LegacyPreviewShortcutCollision" not in text
    assert "ShortcutIsForeign" not in text
    assert "if CurStep = ssInstall then" in text
    assert "PrepareShortcutConflicts();" in text
    assert "if CurStep = ssPostInstall then" in text
    assert "RemoveOwnLegacyShortcuts();" in text
    assert "GetSystemTimeAsFileTime@kernel32.dll" in text
    assert "procedure RecordInstallCompletion" in text
    assert "RegWriteStringValue(HKCU" in text
    assert "KGMInstallCompletedRecord" in text
    assert "KGM1|" in text
    assert "if CurStep = ssDone then" in text
    assert "RecordInstallCompletion();" in text
    assert "WriteRegStr" not in text
    assert "WriteRegDWORD" not in text
    assert r"{userprograms}\{#MyShortcutGroup}\{#MyShortcutName}.lnk" in text
    assert (
        r"{userprograms}\幼儿园信息管理系统（预览版）"
        r"\幼儿园信息管理系统（预览版）.lnk"
    ) in text
    assert "KindergartenManager Signed Preview\\KindergartenManager Signed Preview.lnk" in text
    assert "幼儿园信息管理系统（正式版）" in text
    assert "KindergartenManagerSignedPreview" not in install_delete

    # Shortcut paths are channel-scoped, so one channel cannot re-point another.
    assert r'Name: "{userprograms}\{#MyShortcutGroup}\{#MyShortcutName}"' in text
    assert r'Name: "{userdesktop}\{#MyShortcutName}"' in text
    assert "#define MyOtherUninstallKey" in text


def test_inno_wrapper_records_channel_icon():
    source = INNO_WRAPPER.read_text(encoding="utf-8-sig")
    assert "$channelIconName = if ($Channel -eq 'stable') { 'app_icon.ico' } else { 'app_icon_preview.ico' }" in source
    assert 'Join-Path $repoRoot ("desktop\\assets\\" + $channelIconName)' in source
    assert "Channel icon is missing" in source
    assert "channel_icon = $channelIcon" in source
    assert "channel_icon_sha256" in source
    assert "shortcut_name = if ($Channel -eq 'stable')" in source


def test_nsis_sandbox_script_is_isolated_and_uninstall_is_bounded():
    raw = NSI.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")

    assert "Unicode true" in text
    assert '!include "MUI2.nsh"' in text
    assert 'MUI_LANGUAGE "SimpChinese"' in text
    assert '!define MUI_ICON "${PreviewIcon}"' in text
    assert '!define MUI_UNICON "${PreviewIcon}"' in text
    assert text.index('!define MUI_ICON "${PreviewIcon}"') < text.index(
        "!insertmacro MUI_PAGE_WELCOME"
    )
    assert text.index('!define MUI_UNICON "${PreviewIcon}"') < text.index(
        "!insertmacro MUI_PAGE_WELCOME"
    )
    assert "RequestExecutionLevel user" in text
    assert "SetOverwrite off" in text
    assert "UninstallIcon" in text

    assert "ProgramFiles" not in text
    assert "KindergartenManagerNsis360Sandbox" in text
    assert "$LOCALAPPDATA\\KindergartenManagerNsis360Sandbox\\data" in text
    assert "$LOCALAPPDATA\\KindergartenManagerNsis360Sandbox\\credentials" in text
    assert SANDBOX_SHORTCUT in text
    assert 'Publisher" "岳炜"' in text
    assert 'VIAddVersionKey /LANG=2052 "CompanyName" "岳炜"' in text
    assert "Uninstall\\KindergartenManagerNsis360Sandbox" in text
    assert STABLE_APP_ID not in text and PREVIEW_APP_ID not in text
    assert "Software\\Microsoft\\Windows\\CurrentVersion\\Run" not in text

    # Isolated layout: not the managed app/ + updater/ preview layout.
    assert '!define RUNTIME_DIR "$INSTDIR\\runtime"' in text
    assert '!define TOOLS_DIR "$INSTDIR\\tools"' in text
    assert 'SetOutPath "${RUNTIME_DIR}"' in text
    assert 'SetOutPath "${TOOLS_DIR}"' in text
    assert '"$INSTDIR\\app\\' not in text
    assert '"$INSTDIR\\updater\\' not in text
    assert '"${RUNTIME_DIR}\\${APP_EXE}"' in text
    # NSIS preprocessor defines, not undefined runtime $variables.
    shortcut_args = "'--data \"${DATA_DIR}\" --credential-root \"${CREDENTIAL_DIR}\"'"
    assert text.count(shortcut_args) == 2
    assert '$DATA_DIR"' not in text
    assert '$CREDENTIAL_DIR"' not in text

    assert '!include "${PayloadManifest}"' in text
    assert "!insertmacro DeleteNsis360Payload" in text
    assert "!uninstfinalize" in text
    assert "${SignCommand}" in text
    assert "inetc" not in text.lower()
    assert "NSISdl" not in text
    assert "http://" not in text and "https://" not in text
    assert "360.cn" not in text

    uninstall = text.split('Section "Uninstall"', 1)[1]
    instructions = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith(";")
    )
    assert "RMDir /r" not in instructions
    assert "!insertmacro DeleteNsis360Payload" in uninstall
    assert 'IfFileExists "${INSTALL_MARKER}" 0 skip_payload_cleanup' not in text
    assert "DATA_DIR" not in uninstall
    assert "CREDENTIAL_DIR" not in uninstall
    assert "DeleteRegKey HKCU" in uninstall
    assert "DeleteRegKey HKLM" not in text
    assert 'Section /o "创建桌面快捷方式"' in text


def test_nsis_wrapper_requires_signed_preview_payload_and_external_signers():
    source = NSIS_WRAPPER.read_text(encoding="utf-8")
    assert "[Parameter(Mandatory = $true)][string]$AppSource" in source
    assert "[Parameter(Mandatory = $true)][string]$MakensisPath" in source
    assert "[string]$SignCommand = ''" in source
    assert "[switch]$SyntaxCheck" in source
    assert "$identity.channel -cne 'preview'" in source
    assert "requires a preview payload" in source
    assert "$identity.version -cne $AppVersion" in source
    assert "$identity.build_id -ne $BuildId" in source
    assert "Assert-ValidSignedFile $appExe" in source
    assert "Assert-ValidSignedFile $updaterExe" in source
    assert "PreviewIcon must be the repository desktop/assets/app_icon_preview.ico artwork." in source

    assert "$helperLine = $SignCommand.Replace('$f', '\"%~1\"')" in source
    assert "$uninstallSignCommand = '\"' + $signHelper + '\" \"%1\"'" in source
    assert '"/DSignCommand=$uninstallSignCommand"' in source
    assert "$SignCommand.Replace('$f', '\"' + $outputFile + '\"')" in source
    assert "KGNext-Windows-x64-NSIS360Sandbox-Preview-Setup.exe" in source
    assert "KGNext-Windows-x64-NSIS360Sandbox-Preview-Setup-UNSIGNED-SYNTAXCHECK.exe" in source
    assert "Get-AuthenticodeSignature -LiteralPath $outputFile" in source
    assert "Get-PayloadWhitelist" in source
    assert "Write-PayloadWhitelist" in source
    assert "payload-uninstall-whitelist.nsh" in source
    assert '"/DPayloadManifest=$payloadManifest"' in source
    assert "DeleteNsis360Payload" in source
    assert "sign-uninstaller.cmd" in source
    assert "uninstaller-signed.marker" in source
    assert "Uninstaller !uninstfinalize signing did not complete" in source
    assert "publishable = (-not $SyntaxCheck)" in source
    assert "Syntax-check output must be unsigned" in source
    assert "inno_uninstall_keys_written = $false" in source
    assert "uploads_to_360 = $false" in source
    assert "downloads_webview2 = $false" in source
    assert "Invoke-WebRequest" not in source
    assert "Start-BitsTransfer" not in source
    assert "URLDownloadToFile" not in source
    assert "WriteRegStr" not in source
    assert "WriteRegDWORD" not in source


@pytest.mark.skipif(
    not os.environ.get("KGM_INNO_ISCC"),
    reason="Inno Setup 6 ISCC is not configured",
)
def test_inno_both_channels_compile_syntax_only(tmp_path):
    """Compile the real .iss for stable and preview without signing."""
    iscc = Path(os.environ["KGM_INNO_ISCC"])
    assert iscc.is_file()
    loader = iscc.parent / "SetupLdr.e32"
    assert loader.is_file()
    loader_sha = hashlib.sha256(loader.read_bytes()).hexdigest()
    app = tmp_path / "app"
    updater = tmp_path / "updater"
    app.mkdir()
    updater.mkdir()
    (app / "KindergartenManager.exe").write_bytes(b"MZ synthetic app")
    (updater / "KindergartenManagerUpdater.exe").write_bytes(b"MZ synthetic updater")
    webview = tmp_path / "webview2-bootstrapper.exe"
    webview.write_bytes(b"MZ synthetic webview2")
    for channel in ("stable", "preview"):
        output = tmp_path / ("out-" + channel)
        args = [
            str(iscc),
            f"/DAppSource={app}",
            f"/DUpdaterSource={updater}",
            f"/DOutputDir={output}",
            "/DAppVersion="
            + ("1.0.4-test.20261212v1" if channel == "preview" else "1.0.4"),
            "/DNumericVersion=1.0.4.0",
            f"/DBuildId=inno-syntax-{channel}",
            f"/DChannel={channel}",
            f"/DWebView2RuntimeInstaller={webview}",
            f"/DDerivedSetupLdrSha256={loader_sha}",
            "/DUnsignedSyntaxCheck=1",
        ]
        if channel == "stable":
            args.append("/DStable=1")
        args.append(str(ISS))
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
        )
        assert completed.returncode == 0, (
            channel,
            (completed.stdout + completed.stderr)[-3000:],
        )
        expected = (
            "KGNext-Windows-x64-Setup.exe"
            if channel == "stable"
            else "KGNext-Windows-x64-Preview-Setup.exe"
        )
        assert (output / expected).is_file()


def _ico_frame_hashes(path):
    data = Path(path).read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data, 0)
    assert reserved == 0 and kind == 1 and count > 0
    hashes = set()
    for index in range(count):
        _w, _h, _colors, _reserved, _planes, _bpp, size, offset = (
            struct.unpack_from("<BBBBHHII", data, 6 + index * 16)
        )
        hashes.add(hashlib.sha256(data[offset : offset + size]).hexdigest())
    return hashes


def _pe_icon_group_hashes(path):
    pefile = pytest.importorskip("pefile")
    pe = pefile.PE(str(path), fast_load=True)
    try:
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]]
        )
        icons = {}
        groups = []
        for entry in pe.DIRECTORY_ENTRY_RESOURCE.entries:
            if entry.id not in (3, 14):
                continue
            for resource in entry.directory.entries:
                for language in resource.directory.entries:
                    blob = pe.get_data(
                        language.data.struct.OffsetToData,
                        language.data.struct.Size,
                    )
                    if entry.id == 3:
                        icons[resource.id] = blob
                    else:
                        groups.append(blob)
        result = []
        for group in groups:
            _reserved, _kind, count = struct.unpack_from("<HHH", group, 0)
            hashes = set()
            for index in range(count):
                _w, _h, _colors, _reserved, _planes, _bpp, _size, icon_id = (
                    struct.unpack_from("<BBBBHHIH", group, 6 + index * 14)
                )
                if icon_id not in icons:
                    hashes = set()
                    break
                hashes.add(hashlib.sha256(icons[icon_id]).hexdigest())
            if hashes:
                result.append(hashes)
        return result
    finally:
        pe.close()


def _assert_pe_uses_preview_icon(path):
    expected = _ico_frame_hashes(ASSETS / "app_icon_preview.ico")
    groups = _pe_icon_group_hashes(path)
    assert expected in groups, (path, groups, expected)


def _synthetic_nsis_payload(tmp_path, build_id="nsis-syntax-check"):
    app = tmp_path / "app"
    updater = tmp_path / "updater"
    (app / "_internal").mkdir(parents=True)
    updater.mkdir()
    (app / "KindergartenManager.exe").write_bytes(b"MZ synthetic app")
    (updater / "KindergartenManagerUpdater.exe").write_bytes(b"MZ synthetic updater")
    (app / "_internal" / "build_identity.json").write_text(
        json.dumps(
            {
                "app_id": "kindergarten-manager-next",
                "app_name": "KindergartenManager",
                "channel": "preview",
                "version": "1.0.4-test.20261212v1",
                "build_id": build_id,
                "package_format": "pyinstaller-onedir-zip-v1",
                "platform": "windows",
                "arch": "x64",
                "python": "3.14.10",
                "database_revision": "synthetic",
            }
        ),
        encoding="utf-8",
    )
    return app, updater


@pytest.mark.skipif(
    not os.environ.get("KGM_NSIS_MAKENSIS"),
    reason="official temporary NSIS 3 makensis is not configured",
)
def test_nsis_syntax_check_with_synthetic_preview_payload(tmp_path):
    makensis = Path(os.environ["KGM_NSIS_MAKENSIS"])
    shell = shutil.which("pwsh") or shutil.which("powershell")
    assert makensis.is_file() and shell
    app, updater = _synthetic_nsis_payload(tmp_path)
    output = tmp_path / "out"
    completed = subprocess.run(
        [
            shell,
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(NSIS_WRAPPER),
            "-AppSource",
            str(app),
            "-UpdaterSource",
            str(updater),
            "-OutputDir",
            str(output),
            "-AppVersion",
            "1.0.4-test.20261212v1",
            "-BuildId",
            "nsis-syntax-check",
            "-MakensisPath",
            str(makensis),
            "-SyntaxCheck",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
    )
    assert completed.returncode == 0, (completed.stdout + completed.stderr)[-3000:]
    unsigned = output / "KGNext-Windows-x64-NSIS360Sandbox-Preview-Setup-UNSIGNED-SYNTAXCHECK.exe"
    assert unsigned.is_file()
    assert not (output / "KGNext-Windows-x64-NSIS360Sandbox-Preview-Setup.exe").exists()
    _assert_pe_uses_preview_icon(unsigned)
    summary = json.loads((output / "build-summary.json").read_text(encoding="utf-8"))
    assert summary["channel"] == "preview-nsis-360-sandbox"
    assert summary["syntax_check"] is True
    assert summary["publishable"] is False
    assert summary["signature_status"] == "NotSigned"
    assert summary["uninstall_delete_mode"] == "build-time per-file whitelist + non-recursive RMDir"
    assert summary["uploads_to_360"] is False
    manifest = (output / "payload-uninstall-whitelist.nsh").read_text(encoding="utf-8-sig")
    assert "!macro DeleteNsis360Payload" in manifest
    assert 'Delete "$INSTDIR\\runtime\\KindergartenManager.exe"' in manifest
    assert 'Delete "$INSTDIR\\tools\\KindergartenManagerUpdater.exe"' in manifest
    assert 'RMDir "$INSTDIR\\runtime"' in manifest
    assert 'RMDir "$INSTDIR\\tools"' in manifest
    assert "RMDir /r" not in manifest


@pytest.mark.skipif(
    not os.environ.get("KGM_NSIS_MAKENSIS"),
    reason="official temporary NSIS 3 makensis is not configured",
)
def test_nsis_uninstfinalize_invokes_external_callback(tmp_path):
    """The callback is really executed; this is not a signature/trust test."""
    makensis = Path(os.environ["KGM_NSIS_MAKENSIS"])
    assert makensis.is_file()
    app, updater = _synthetic_nsis_payload(tmp_path, build_id="callback-check")
    manifest = tmp_path / "payload-manifest.nsh"
    manifest.write_text(
        "!macro DeleteNsis360Payload\n"
        '  Delete "$INSTDIR\\runtime\\KindergartenManager.exe"\n'
        '  Delete "$INSTDIR\\tools\\KindergartenManagerUpdater.exe"\n'
        '  RMDir "$INSTDIR\\runtime"\n'
        '  RMDir "$INSTDIR\\tools"\n'
        "!macroend\n",
        encoding="utf-8",
    )
    callback_log = tmp_path / "callback-out" / "uninstaller-callback.log"
    output = tmp_path / "callback-out"
    output.mkdir()
    installer = output / "callback-check.exe"
    helper = output / "fake-sign.cmd"
    helper.write_text(
        "@echo off\r\n"
        "> \"%~dp0uninstaller-callback.log\" echo %1\r\n"
        "copy /Y \"%~1\" \"%~dp0generated-uninstaller.exe\" >nul\r\n"
        "exit /b 0\r\n",
        encoding="ascii",
    )
    sign_command = f'"{helper}" "%1"'
    completed = subprocess.run(
        [
            str(makensis),
            "/V2",
            f"/DAppSource={app}",
            f"/DUpdaterSource={updater}",
            f"/DOutputFile={installer}",
            "/DAppVersion=1.0.4-test.20261212v1",
            "/DNumericVersion=1.0.4.0",
            "/DBuildId=callback-check",
            f"/DPreviewIcon={ASSETS / 'app_icon_preview.ico'}",
            f"/DPayloadManifest={manifest}",
            f"/DSignCommand={sign_command}",
            str(NSI),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
    )
    assert completed.returncode == 0, (completed.stdout + completed.stderr)[-3000:]
    assert installer.is_file()
    assert callback_log.is_file()
    assert callback_log.read_text(encoding="utf-8").strip()
    uninstaller = output / "generated-uninstaller.exe"
    assert uninstaller.is_file()
    _assert_pe_uses_preview_icon(uninstaller)
