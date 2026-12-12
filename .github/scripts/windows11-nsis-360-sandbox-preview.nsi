; Independent NSIS 3 Unicode "360 sandbox" preview installer.
;
; This is a separate test channel, not the main signed preview installer:
;   * same verified preview app/updater payload as the Inno preview package;
;   * separate install/data/credential roots and a separate uninstall key;
;   * payload in isolated runtime/ and tools/ subdirectories, not the managed
;     app/ + updater/ layout used by the regular preview updater;
;   * a distinct "（360沙箱测试版）" shortcut and uninstall display name;
;   * publisher 岳炜;
;   * no upgrade/overwrite, no autostart, no real teacher data and no network
;     or 360 upload code;
;   * it never reads or removes the Inno stable/preview uninstall keys and is
;     therefore not a target of the application's preview updater.
;
; Build interface (all values are passed by
; build-windows11-nsis-360-sandbox-preview.ps1 and by Codex when compiling the
; official temporary NSIS toolchain):
;   makensis.exe
;     /DAppSource=<verified signed preview app directory>
;     /DUpdaterSource=<verified signed preview updater directory>
;     /DOutputFile=<absolute output .exe path>
;     /DAppVersion=<full display version>
;     /DNumericVersion=<major.minor.patch.build>
;     /DBuildId=<opaque build id>
;     /DPreviewIcon=<absolute desktop\assets\app_icon_preview.ico>
;     /DPayloadManifest=<build-time uninstall whitelist .nsh>
;     [/DSyntaxCheck=1 | /DSignCommand=<external sign command containing %1>]
;     windows11-nsis-360-sandbox-preview.nsi
;
; On a signed build /DSignCommand must sign the uninstaller before it is packed.
; The wrapper signs the outer installer after makensis returns.  A syntax-check
; build is unsigned and is not distributable.  Nothing in this script downloads
; WebView2 or anything else, contacts 360, or writes HKLM.

Unicode true

!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"

!ifndef AppSource
  !error "AppSource is required (pass /DAppSource=<directory>)"
!endif
!ifndef UpdaterSource
  !error "UpdaterSource is required (pass /DUpdaterSource=<directory>)"
!endif
!ifndef OutputFile
  !error "OutputFile is required (pass /DOutputFile=<absolute .exe path>)"
!endif
!ifndef AppVersion
  !error "AppVersion is required (pass /DAppVersion=<display version>)"
!endif
!ifndef NumericVersion
  !error "NumericVersion is required (pass /DNumericVersion=<major.minor.patch.build>)"
!endif
!ifndef BuildId
  !error "BuildId is required (pass /DBuildId=<opaque build id>)"
!endif
!ifndef PreviewIcon
  !error "PreviewIcon is required (pass /DPreviewIcon=<app_icon_preview.ico>)"
!endif
!ifndef PayloadManifest
  !error "PayloadManifest is required (pass /DPayloadManifest=<build-time whitelist .nsh>)"
!endif
!ifndef SignCommand
  !ifndef SyntaxCheck
    !error "A signed build requires /DSignCommand=<sign command containing %1>"
  !endif
!endif

!define PRODUCT_NAME "幼儿园信息管理系统（360沙箱测试版）"
!define SHORTCUT_NAME "幼儿园信息管理系统（360沙箱测试版）"
!define APP_EXE "KindergartenManager.exe"
!define INSTALL_DIR "$LOCALAPPDATA\Programs\KindergartenManagerNsis360Sandbox"
!define DATA_DIR "$LOCALAPPDATA\KindergartenManagerNsis360Sandbox\data"
!define CREDENTIAL_DIR "$LOCALAPPDATA\KindergartenManagerNsis360Sandbox\credentials"
!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\KindergartenManagerNsis360Sandbox"
!define INSTALL_MARKER "$INSTDIR\.kgm-nsis-360-sandbox-install"
!define UNINSTALLER_NAME "Uninstall-360Sandbox.exe"
!define RUNTIME_DIR "$INSTDIR\runtime"
!define TOOLS_DIR "$INSTDIR\tools"

; Build-time whitelist: one Delete per installed payload file, followed by
; non-recursive RMDir lines from the deepest directory up.  Never replace this
; with RMDir /r: files added after installation must survive uninstall.
!include "${PayloadManifest}"

; Sign the generated uninstaller before NSIS adds it to the installer payload.
; %1 is replaced by NSIS with the uninstaller path.  This is compile-time only;
; the installer itself never invokes a signer or any network tool.
!ifdef SignCommand
  !uninstfinalize '${SignCommand}'
!endif

Name "${PRODUCT_NAME}"
OutFile "${OutputFile}"
InstallDir "${INSTALL_DIR}"
RequestExecutionLevel user
SetCompressor /SOLID lzma
; A fresh root is required below.  SetOverwrite off is a second guard so a
; layout mistake can never silently replace an existing file.
SetOverwrite off
CRCCheck on
XPStyle on
BrandingText "${PRODUCT_NAME}"
Icon "${PreviewIcon}"
UninstallIcon "${PreviewIcon}"

VIProductVersion "${NumericVersion}"
VIAddVersionKey /LANG=2052 "ProductName" "${PRODUCT_NAME}"
VIAddVersionKey /LANG=2052 "CompanyName" "岳炜"
VIAddVersionKey /LANG=2052 "LegalCopyright" "Copyright © 2026 ywyz"
VIAddVersionKey /LANG=2052 "FileDescription" "幼儿园信息管理系统 360 沙箱测试版 ${BuildId}"
VIAddVersionKey /LANG=2052 "FileVersion" "${AppVersion}"
VIAddVersionKey /LANG=2052 "ProductVersion" "${AppVersion}"

; MUI2's Interface.nsh supplies its own default icon when a page macro is
; expanded; define the channel artwork before the first page so both the
; installer and the generated uninstaller keep the preview purple icon.
!define MUI_ICON "${PreviewIcon}"
!define MUI_UNICON "${PreviewIcon}"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Function .onInit
  ; No directory page exists, but a command-line /D could still override the
  ; target.  Reject anything except the dedicated sandbox root so this channel
  ; cannot be pointed at the Inno stable/preview or a teacher data directory.
  StrCmp "$INSTDIR" "${INSTALL_DIR}" install_dir_ok
    MessageBox MB_ICONSTOP|MB_OK "360 沙箱测试版只能安装到独立目录：$\r$\n${INSTALL_DIR}$\r$\n$\r$\n当前目标：$INSTDIR"
    Abort
  install_dir_ok:
FunctionEnd

Section "安装 360 沙箱测试版" SEC_MAIN
  SectionIn RO
  SetShellVarContext current

  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP|MB_OK "本安装包仅支持 Windows x64。"
    Abort
  ${EndIf}

  ; Never upgrade, overwrite or merge into an existing directory.  An empty
  ; directory is acceptable; any existing file makes this a hard stop.
  IfFileExists "$INSTDIR\*.*" 0 no_existing_dir
    MessageBox MB_ICONSTOP|MB_OK "目标目录已存在且非空：$\r$\n$INSTDIR$\r$\n$\r$\n360 沙箱测试版不执行升级或覆盖。请先卸载旧沙箱测试版，或手动确认并移走该目录。"
    Abort
  no_existing_dir:

  ReadRegStr $0 HKCU "${UNINSTALL_KEY}" "InstallLocation"
  StrCmp $0 "" no_existing_reg
    MessageBox MB_ICONSTOP|MB_OK "检测到已注册的 360 沙箱测试版：$\r$\n$0$\r$\n$\r$\n请先通过“应用和功能”卸载旧沙箱测试版，再运行本安装包。"
    Abort
  no_existing_reg:

  ; Detect WebView2 but never download it.  The payload needs the runtime;
  ; this sandbox installer deliberately has no network code.
  ReadRegStr $0 HKCU "Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" "pv"
  StrCmp $0 "" 0 webview2_ready
  ReadRegStr $0 HKLM "Software\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" "pv"
  StrCmp $0 "" 0 webview2_ready
    MessageBox MB_ICONEXCLAMATION|MB_OK "未检测到 Microsoft Edge WebView2 Runtime。本沙箱安装包不会联网下载运行时；请先手动安装 WebView2 Runtime，再启动程序。安装本身仍会继续。"
  webview2_ready:

  ; Isolated payload layout: the main exe is not under a directory named "app"
  ; and the helper is not under "updater", so update_paths cannot mistake this
  ; sandbox for the managed preview install and offer/apply a regular update.
  SetOutPath "${RUNTIME_DIR}"
  File /r "${AppSource}\*.*"
  SetOutPath "${TOOLS_DIR}"
  File /r "${UpdaterSource}\*.*"
  SetOutPath "$INSTDIR"

  WriteUninstaller "$INSTDIR\${UNINSTALLER_NAME}"

  ; Marker records provenance only.  Uninstall removes files from the
  ; build-time whitelist and never relies on this marker to recurse.
  FileOpen $0 "${INSTALL_MARKER}" w
  FileWrite $0 "product=${PRODUCT_NAME}$\r$\n"
  FileWrite $0 "channel=preview-nsis-360-sandbox$\r$\n"
  FileWrite $0 "version=${AppVersion}$\r$\n"
  FileWrite $0 "build_id=${BuildId}$\r$\n"
  FileClose $0

  CreateDirectory "$SMPROGRAMS\${PRODUCT_NAME}"
  CreateShortCut "$SMPROGRAMS\${PRODUCT_NAME}\${SHORTCUT_NAME}.lnk" \
    "${RUNTIME_DIR}\${APP_EXE}" \
    '--data "${DATA_DIR}" --credential-root "${CREDENTIAL_DIR}"' \
    "${RUNTIME_DIR}\${APP_EXE}" 0 SW_SHOWNORMAL "" "${PRODUCT_NAME}"

  ; Per-user uninstall entry only.  This key is intentionally distinct from
  ; the Inno stable/preview AppIds and is not read by the preview updater.
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "${PRODUCT_NAME}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${AppVersion}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "${RUNTIME_DIR}\${APP_EXE}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "Publisher" "岳炜"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\${UNINSTALLER_NAME}"'
  WriteRegStr HKCU "${UNINSTALL_KEY}" "QuietUninstallString" '"$INSTDIR\${UNINSTALLER_NAME}" /S'
  WriteRegStr HKCU "${UNINSTALL_KEY}" "Channel" "preview-nsis-360-sandbox"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "BuildId" "${BuildId}"
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
SectionEnd

; Unchecked by default: the sandbox normally uses only the Start-menu shortcut.
Section /o "创建桌面快捷方式" SEC_DESKTOP
  SetShellVarContext current
  CreateShortCut "$DESKTOP\${SHORTCUT_NAME}.lnk" \
    "${RUNTIME_DIR}\${APP_EXE}" \
    '--data "${DATA_DIR}" --credential-root "${CREDENTIAL_DIR}"' \
    "${RUNTIME_DIR}\${APP_EXE}" 0 SW_SHOWNORMAL "" "${PRODUCT_NAME}"
SectionEnd

Section "Uninstall"
  SetShellVarContext current

  ; Remove only this channel's exact shortcuts.  Inno stable/preview shortcuts
  ; and unknown desktop files are never touched.
  Delete "$SMPROGRAMS\${PRODUCT_NAME}\${SHORTCUT_NAME}.lnk"
  RMDir "$SMPROGRAMS\${PRODUCT_NAME}"
  Delete "$DESKTOP\${SHORTCUT_NAME}.lnk"

  ; Delete exactly the files present in the build-time payload whitelist, then
  ; try non-recursive RMDir from the deepest directory up.  No RMDir /r is
  ; used anywhere: unknown files inside runtime/tools or at the install root
  ; survive and keep their directories.  The marker is not trusted as a
  ; recursive-delete switch; it is only removed after the whitelist runs.
  !insertmacro DeleteNsis360Payload
  ; A failed non-recursive RMDir simply means an unknown file remains; it must
  ; not make the whole uninstall report an error.
  ClearErrors
  Delete "${INSTALL_MARKER}"

  Delete "$INSTDIR\${UNINSTALLER_NAME}"
  ; This only removes the directory when it is already empty; unknown files at
  ; the install root survive and stop the removal.
  RMDir "$INSTDIR"
  ClearErrors
  DeleteRegKey HKCU "${UNINSTALL_KEY}"
SectionEnd
