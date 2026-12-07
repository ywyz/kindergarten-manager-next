; Signed per-user Windows x64 installer.
; Stable and preview both admit Windows 10 and 11 x64. The desktop runtime
; requires WebView2; the wrapper supplies the genuine Microsoft-signed x64
; Evergreen online bootstrapper (MicrosoftEdgeWebview2Setup.exe) via
; /DWebView2RuntimeInstaller=<absolute exe path>. The bootstrapper is embedded
; dontcopy, extracted and run only after explicit consent when the runtime is
; missing; it then downloads the matching x64 runtime from Microsoft, so the
; teacher device needs Internet. An already installed runtime is detected and
; skipped. Silent setup never installs it implicitly.
; AppSource/UpdaterSource/OutputDir/AppVersion/NumericVersion/BuildId are
; injected with /D... by build-windows11-signed-preview-installer.ps1.
; Signed build: pass /Scertum="<SignTool command containing $f>"; the signed
; branch declares SignTool=certum before SignedUninstaller=yes. Inno 6.7.3
; otherwise enters manual uninstaller signing and exits non-zero.
; Syntax-only build: pass /DUnsignedSyntaxCheck=1 with private placeholders.
; There is no [Run] entry that starts the application.  The single conditional
; [Run] invocation below runs the packaged exe with --refresh-shortcut-only,
; which re-points an *existing* desktop shortcut at the freshly installed
; payload/icon and exits without creating a window or touching any data.

#ifndef AppSource
  #error AppSource is required (pass /DAppSource=<verified app directory>)
#endif
#ifndef UpdaterSource
  #error UpdaterSource is required (pass /DUpdaterSource=<verified updater directory>)
#endif
#ifndef OutputDir
  #error OutputDir is required (pass /DOutputDir=<absolute output directory>)
#endif
#ifndef AppVersion
  #error AppVersion is required (pass /DAppVersion=<explicit display version>)
#endif
#ifndef NumericVersion
  #error NumericVersion is required (pass /DNumericVersion=<major.minor.patch.build>)
#endif
#ifndef BuildId
  #error BuildId is required (pass /DBuildId=<opaque build id>)
#endif
#ifndef WebView2RuntimeInstaller
  #error WebView2RuntimeInstaller is required (pass /DWebView2RuntimeInstaller=<absolute WebView2 x64 bootstrapper>)
#endif
#ifdef Stable
  #define MyAppId "{{D3E6F1A2-7B4C-4D8E-A1F9-5C2B8E6D4A70}"
  #define MyDisplayName "幼儿园信息管理系统（正式版）"
  #define MyDefaultDir "{localappdata}\Programs\KindergartenManager"
  #define MyDataDir "{localappdata}\KindergartenManager\data"
  #define MyCredentialDir "{localappdata}\KindergartenManager\credentials"
  #define MyShortcutGroup "幼儿园信息管理系统（正式版）"
  #define MyShortcutName "幼儿园信息管理系统（正式版）"
  #define MyOutputBase "KGNext-Windows-x64-Setup"
  #define MyComments "Windows 10 / 11 x64; build "
  #define MyOtherDefaultDir "{localappdata}\Programs\KindergartenManagerSignedPreview"
  #define MyOtherDataDir "{localappdata}\KindergartenManagerSignedPreview\data"
  #define MyOtherCredentialDir "{localappdata}\KindergartenManagerSignedPreview\credentials"
  #define MyOtherUninstallKey "Software\Microsoft\Windows\CurrentVersion\Uninstall\{FD74C3C8-0EEB-4C88-9E7D-3F3042CFF823}_is1"
#else
  #define MyAppId "{{FD74C3C8-0EEB-4C88-9E7D-3F3042CFF823}"
  #define MyDisplayName "幼儿园信息管理系统（签名预览）"
  #define MyDefaultDir "{localappdata}\Programs\KindergartenManagerSignedPreview"
  #define MyDataDir "{localappdata}\KindergartenManagerSignedPreview\data"
  #define MyCredentialDir "{localappdata}\KindergartenManagerSignedPreview\credentials"
  #define MyShortcutGroup "幼儿园信息管理系统"
  #define MyShortcutName "幼儿园信息管理系统"
  #define MyOutputBase "KGNext-Windows-x64-Preview-Setup"
  #define MyComments "Windows 10 / 11 x64; build "
  #define MyOtherDefaultDir "{localappdata}\Programs\KindergartenManager"
  #define MyOtherDataDir "{localappdata}\KindergartenManager\data"
  #define MyOtherCredentialDir "{localappdata}\KindergartenManager\credentials"
  #define MyOtherUninstallKey "Software\Microsoft\Windows\CurrentVersion\Uninstall\{D3E6F1A2-7B4C-4D8E-A1F9-5C2B8E6D4A70}_is1"
#endif

#define AppExeName "KindergartenManager.exe"
; The installer and its uninstall entry share the application icon artwork
; (repo desktop/assets/app_icon.ico); shortcut icons come from the exe itself.
#define AppIcon "..\..\desktop\assets\app_icon.ico"

[Setup]
AppId={#MyAppId}
SetupIconFile={#AppIcon}
AppName={#MyDisplayName}
AppVersion={#AppVersion}
AppVerName={#MyDisplayName} {#AppVersion} ({#BuildId})
AppPublisher=Kindergarten Manager
AppComments={#MyComments}{#BuildId}
DefaultDirName={#MyDefaultDir}
DefaultGroupName={#MyShortcutGroup}
DisableDirPage=no
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
UsePreviousGroup=yes
UsePreviousTasks=yes
DirExistsWarning=auto
OutputDir={#OutputDir}
OutputBaseFilename={#MyOutputBase}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64compatible
; Both channels use the same Windows 10 x64 floor.
MinVersion=10.0
RestartApplications=no
CloseApplications=no
UninstallDisplayIcon={app}\app\{#AppExeName}
UninstallDisplayName={#MyDisplayName}
Uninstallable=yes
CreateUninstallRegKey=yes
VersionInfoVersion={#NumericVersion}
VersionInfoProductVersion={#NumericVersion}
VersionInfoTextVersion={#AppVersion}
VersionInfoProductName={#MyDisplayName}
VersionInfoDescription={#MyDisplayName} {#BuildId}
VersionInfoOriginalFileName={#MyOutputBase}.exe
; Approved Windows VERSIONINFO notices. Inno 6.7.3 has no
; VersionInfoComments directive and never writes Comments, so the outer
; Setup EXE would inherit the compiler loader default. The wrapper starts
; from the pinned genuine 6.7.3 loader, rewrites only its RT_VERSION
; (Comments, LegalCopyright and the FileVersion slot that Inno overwrites)
; and passes the derived digest below; the digest re-check fails the compile
; for anything else. The genuine vendor toolset is never written.
#ifdef DerivedSetupLdrSha256
  #if GetSHA256OfFile(CompilerPath + "SetupLdr.e32") != DerivedSetupLdrSha256
    #error SetupLdr.e32 does not match the derived loader digest
  #endif
  DisablePrecompiledFileVerifications=setupldr
#endif
VersionInfoCompany=Kindergarten Manager
VersionInfoCopyright=Copyright © 2026 ywyz
; The signed branch must declare SignTool before SignedUninstaller.
#ifdef UnsignedSyntaxCheck
SignedUninstaller=no
#else
SignTool=certum
SignedUninstaller=yes
#endif

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: unchecked
; The single optional component. It is unchecked on a fresh install and its
; choice is kept by the ordinary uninstall registry entry, so an overwrite
; setup (and an in-app ZIP update, which replaces only {app}\app) restores the
; previous choice and can re-enable or deselect it. Selecting it installs no
; external Nextcloud client or server: it writes one registration file outside
; the app tree that enables the built-in Nextcloud file backup target and the
; Nextcloud Tasks (CalDAV) two-way todo sync. Nothing is deleted when it is
; deselected; existing credentials and data stay untouched.
Name: "nextcloud"; Description: "Nextcloud 文件备份与待办同步（可选；需在设置中另行连接账户）"; GroupDescription: "可选组件："; Flags: unchecked
; Backstop for overwrite installs: when the teacher deselects the task on
; this run, remove ONLY the provider descriptor.  Credentials and business
; data are never touched; a separate neutral choice record is written by
; CurStepChanged so a legacy install can still be distinguished.

[Files]
; Genuine Microsoft-signed x64 Edge WebView2 Evergreen bootstrapper. It is
; embedded as-is (nocompression), never copied into app/ or updater/, and
; extracted to {tmp} only after the missing-runtime confirmation below; it then
; downloads the matching x64 runtime from Microsoft. Keep this entry first so
; solid compression never has to decompress prior application files to extract it.
Source: "{#WebView2RuntimeInstaller}"; DestDir: "{tmp}"; DestName: "MicrosoftEdgeWebview2Setup.exe"; Flags: dontcopy noencryption nocompression
; Two explicitly verified inputs: application payload and updater payload
; (including the release-prepared trust JSON). No private key is accepted.
Source: "{#AppSource}\*"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#UpdaterSource}\*"; DestDir: "{app}\updater"; Flags: ignoreversion recursesubdirs createallsubdirs
; Selected-only optional component registration. This real provider descriptor
; lives at {app}\optional-components\nextcloud-component.json, OUTSIDE
; {app}\app, so an ordinary ZIP update (which replaces only the app tree)
; keeps it. It is never installed for a fresh or explicitly deselected setup;
; the runtime reads it to enable both Nextcloud integrations.
Source: "nextcloud-component.json"; DestDir: "{app}\optional-components"; DestName: "nextcloud-component.json"; Flags: ignoreversion; Tasks: nextcloud

[Icons]
; New shortcuts point at the canonical payload and preserve signed-preview
; business and credential roots.  IconFilename is stated explicitly so a
; shortcut (newly created or refreshed by an overwrite install) never depends
; on an older icon association: the shell resolves the icon from the current
; exe resource at this exact path.
Name: "{userprograms}\{#MyShortcutGroup}\{#MyShortcutName}"; Filename: "{app}\app\{#AppExeName}"; IconFilename: "{app}\app\{#AppExeName}"; IconIndex: 0; WorkingDir: "{app}\app"; Parameters: "--data ""{#MyDataDir}"" --credential-root ""{#MyCredentialDir}"""
Name: "{userdesktop}\{#MyShortcutName}"; Filename: "{app}\app\{#AppExeName}"; IconFilename: "{app}\app\{#AppExeName}"; IconIndex: 0; WorkingDir: "{app}\app"; Parameters: "--data ""{#MyDataDir}"" --credential-root ""{#MyCredentialDir}"""; Tasks: desktopicon

[InstallDelete]
; Preview may remove only its previously verified legacy Start Menu shortcut.
; Stable installs remove nothing from an existing preview/data tree. Neither
; channel deletes app/, updater/, business data or credentials from the other.
#ifndef Stable
Type: files; Name: "{userprograms}\KindergartenManager Signed Preview\KindergartenManager Signed Preview.lnk"
#endif
; The provider descriptor exists only while the component is selected.
; Deselecting it on an overwrite install removes just this one file.
Type: files; Name: "{app}\optional-components\nextcloud-component.json"; Tasks: not nextcloud

[Run]
; Refresh (never create) an existing desktop shortcut during an overwrite
; install, so a shortcut the teacher already has keeps its custom arguments
; but is re-pointed at the current payload and icon.  The application itself
; performs the same refresh on first start after an in-app update.
Filename: "{app}\app\{#AppExeName}"; Parameters: "--refresh-shortcut-only"; Flags: runhidden waituntilterminated; Check: DesktopShortcutExists

[Code]
function DesktopShortcutExists(): Boolean;
begin
  { Only refresh a shortcut the teacher already has; never create one here. }
  Result := FileExists(ExpandConstant('{userdesktop}\{#MyShortcutName}.lnk'));
end;

function WithTrailingSlash(Value: String): String;
begin
  Result := Lowercase(Value);
  if Copy(Result, Length(Result), 1) <> '\' then
    Result := Result + '\';
end;

function SameOrNested(Left, Right: String): Boolean;
var
  LeftPath, RightPath: String;
begin
  LeftPath := WithTrailingSlash(Left);
  RightPath := WithTrailingSlash(Right);
  Result := (LeftPath = RightPath)
    or (Pos(LeftPath, RightPath) = 1)
    or (Pos(RightPath, LeftPath) = 1);
end;

function RegisteredOtherRoot(): String;
var
  Value: String;
begin
  Result := '';
  if RegQueryStringValue(HKCU, '{#MyOtherUninstallKey}', 'InstallLocation', Value) then
    Result := Trim(Value);
  if (Length(Result) >= 2) and (Copy(Result, 1, 1) = '"')
    and (Copy(Result, Length(Result), 1) = '"') then
    Result := Copy(Result, 2, Length(Result) - 2);
end;

function AppRootConflicts(AppDir: String): Boolean;
var
  DataDir, CredentialDir, OtherDir: String;
begin
  DataDir := ExpandConstant('{#MyDataDir}');
  CredentialDir := ExpandConstant('{#MyCredentialDir}');
  OtherDir := RegisteredOtherRoot();
  Result := SameOrNested(AppDir, DataDir)
    or SameOrNested(AppDir, CredentialDir)
    or SameOrNested(AppDir, ExpandConstant('{#MyOtherDefaultDir}'))
    or SameOrNested(AppDir, ExpandConstant('{#MyOtherDataDir}'))
    or SameOrNested(AppDir, ExpandConstant('{#MyOtherCredentialDir}'));
  if (OtherDir <> '') and SameOrNested(AppDir, OtherDir) then
    Result := True;
end;

{ Reject empty/malformed pv values and all-zero values such as 0.0.0.0. }
function IsNonZeroWebView2Version(Value: String): Boolean;
var
  Index: Integer;
  VersionText: String;
  SegmentHasDigit, AnyDigit, AnyNonZero: Boolean;
begin
  Result := False;
  VersionText := Trim(Value);
  if VersionText = '' then
    Exit;
  SegmentHasDigit := False;
  AnyDigit := False;
  AnyNonZero := False;
  for Index := 1 to Length(VersionText) do
  begin
    if (VersionText[Index] >= '0') and (VersionText[Index] <= '9') then
    begin
      SegmentHasDigit := True;
      AnyDigit := True;
      if VersionText[Index] <> '0' then
        AnyNonZero := True;
    end
    else if VersionText[Index] = '.' then
    begin
      if not SegmentHasDigit then
        Exit;
      SegmentHasDigit := False;
    end
    else
      Exit;
  end;
  Result := AnyDigit and SegmentHasDigit and AnyNonZero;
end;

{ Microsoft-documented WebView2 detection: per-user HKCU/HKCU32 and the
  machine-wide 32-bit EdgeUpdate Clients key, requiring a nonzero pv value. }
function WebView2RuntimeInstalled(): Boolean;
var
  Value: String;
begin
  Result := False;
  if RegQueryStringValue(HKCU,
    'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}',
    'pv', Value) and IsNonZeroWebView2Version(Value) then
  begin
    Result := True;
    Exit;
  end;
  if RegQueryStringValue(HKCU32,
    'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}',
    'pv', Value) and IsNonZeroWebView2Version(Value) then
  begin
    Result := True;
    Exit;
  end;
  if RegQueryStringValue(HKLM32,
    'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}',
    'pv', Value) and IsNonZeroWebView2Version(Value) then
    Result := True;
end;

{ Optional component choice record, kept in the optional-components directory
  outside the application payload, so an ordinary ZIP update (which replaces
  only the app payload) preserves the choice.  The provider descriptor is
  installed separately by the [Files] entry with the nextcloud task; this
  neutral record only distinguishes an explicit deselection from a setup that
  never asked.  Neither file contains credentials or business data. }
function OptionalComponentChoicePath(): String;
begin
  Result := ExpandConstant('{app}\optional-components\nextcloud-choice.json');
end;

function SerializeOptionalComponentChoice(Enabled: Boolean): String;
var
  Value: String;
begin
  if Enabled then
    Value := 'true'
  else
    Value := 'false';
  Result := '{"version":1,"component":"nextcloud","enabled":' + Value + '}';
end;

function WriteOptionalComponentChoice(Enabled: Boolean): Boolean;
var
  ChoicePath, ChoiceDir: String;
begin
  ChoicePath := OptionalComponentChoicePath();
  ChoiceDir := ExtractFileDir(ChoicePath);
  Result := ForceDirectories(ChoiceDir);
  if not Result then
    Exit;
  Result := SaveStringToFile(
    ChoicePath, SerializeOptionalComponentChoice(Enabled), False);
end;

function EnsureWebView2Runtime(): String;
var
  InstallerPath: String;
  ResultCode: Integer;
begin
  Result := '';
  if WebView2RuntimeInstalled() then
    Exit;
  if WizardSilent then
  begin
    Result := '缺少 Microsoft Edge WebView2 Runtime。静默安装不会在未确认的情况下安装运行时；请先手动安装 WebView2 Runtime，或以交互方式运行本安装器。';
    Exit;
  end;
  if MsgBox('未检测到 Microsoft Edge WebView2 Runtime，程序需要它才能打开界面。' + #13#10 + #13#10
    + '是否现在安装 Microsoft WebView2 Runtime？安装器会运行微软官方小程序，从网上下载与 x64 设备匹配的运行时；此过程需要 Internet 连接，但不会更改教师档案。' + #13#10 + #13#10
    + '若设备当前未联网，请先联网再继续；也可以稍后手动安装 WebView2 Runtime 后重新运行本安装器。',
    mbConfirmation, MB_YESNO or MB_DEFBUTTON1) <> IDYES then
  begin
    Result := '安装已取消：程序需要 Microsoft Edge WebView2 Runtime 才能启动。请手动安装后再运行本安装器。';
    Exit;
  end;
  try
    ExtractTemporaryFile('MicrosoftEdgeWebview2Setup.exe');
  except
    Result := '无法从安装包中解压 Microsoft WebView2 Runtime 安装程序。请重新下载完整的安装包后重试；程序文件尚未写入。';
    Exit;
  end;
  InstallerPath := ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe');
  if not FileExists(InstallerPath) then
  begin
    Result := '无法从安装包中解压 Microsoft Edge WebView2 Runtime 安装程序。';
    Exit;
  end;
  ResultCode := -1;
  if not Exec(InstallerPath, '/silent /install', '', SW_SHOW,
    ewWaitUntilTerminated, ResultCode) then
  begin
    Result := '无法启动 Microsoft Edge WebView2 Runtime 安装程序。请确认设备已联网后重试，或手动安装 WebView2 Runtime。';
    Exit;
  end;
  if not WebView2RuntimeInstalled() then
  begin
    Result := Format('Microsoft Edge WebView2 Runtime 安装未完成（退出代码 %d）。该运行时需要联网下载：请检查设备网络连接后重试；也可以手动安装 WebView2 Runtime 后重新运行本安装器。', [ResultCode]);
    Exit;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = wpSelectDir then
  begin
    if AppRootConflicts(WizardDirValue) then
    begin
      MsgBox('程序安装目录不能与业务数据或凭据目录相同或相互包含。请选择其他安装位置；本安装器不会移动或覆盖现有业务数据。', mbError, MB_OK);
      Result := False;
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  NeedsRestart := False;
  Result := '';
  if AppRootConflicts(ExpandConstant('{app}')) then
  begin
    Result := '程序安装目录不能与业务数据或凭据目录相同或相互包含。请返回安装位置页面重新选择。';
    Exit;
  end;
  Result := EnsureWebView2Runtime();
end;

{ Record the optional-component choice AFTER the payload is installed.
  The provider descriptor is installed by [Files] with the nextcloud task;
  this neutral record distinguishes an explicit deselection from a setup that
  never asked.  It contains no credentials or business data.  A write failure
  is surfaced: the app is installed, but the component choice was not saved. }
procedure CurStepChanged(CurStep: TSetupStep);
var
  Selected: Boolean;
begin
  if CurStep = ssPostInstall then
  begin
    Selected := IsTaskSelected('nextcloud');
    if not WriteOptionalComponentChoice(Selected) then
      MsgBox('无法写入可选组件选择记录。程序本身已安装；如需使用或停用 Nextcloud 文件备份与待办同步，请重新运行安装器并重新选择该组件。现有凭据和数据未被更改。',
        mbInformation, MB_OK);
  end;
end;

function InitializeSetup(): Boolean;
begin
  Result := True;
  { Never silently close a running old or new application. The teacher must
    save and exit first; no business or credential data is touched here. }
  if (FindWindowByWindowName('幼儿园信息管理系统') <> 0)
    or (FindWindowByWindowName('KindergartenManager Signed Preview') <> 0)
    or (FindWindowByWindowName('KindergartenManager') <> 0) then
  begin
    MsgBox('检测到幼儿园信息管理系统正在运行。请先保存并退出程序，再重新运行安装器；安装器不会自动关闭程序，也不会删除业务数据或凭据。', mbError, MB_OK);
    Result := False;
  end;
end;
