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
; Channel identity: the stable installer keeps the original app id, roots,
; app_icon.ico and plain product shortcut; the preview installer keeps its own
; app id/roots, uses app_icon_preview.ico and adds （预览版） to every visible
; name so the two channels never share a shortcut path.  Both publish 岳炜.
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
  #define MyDisplayName "幼儿园信息管理系统"
  #define MyDefaultDir "{localappdata}\Programs\KindergartenManager"
  #define MyDataDir "{localappdata}\KindergartenManager\data"
  #define MyCredentialDir "{localappdata}\KindergartenManager\credentials"
  #define MyShortcutGroup "幼儿园信息管理系统"
  #define MyShortcutName "幼儿园信息管理系统"
  #define MyUninstallKey "Software\Microsoft\Windows\CurrentVersion\Uninstall\{D3E6F1A2-7B4C-4D8E-A1F9-5C2B8E6D4A70}_is1"
  #define MyOutputBase "KGNext-Windows-x64-Setup"
  #define MyComments "Windows 10 / 11 x64; build "
  #define MyChannel "stable"
  #define MyOtherDefaultDir "{localappdata}\Programs\KindergartenManagerSignedPreview"
  #define MyOtherDataDir "{localappdata}\KindergartenManagerSignedPreview\data"
  #define MyOtherCredentialDir "{localappdata}\KindergartenManagerSignedPreview\credentials"
  #define MyOtherUninstallKey "Software\Microsoft\Windows\CurrentVersion\Uninstall\{FD74C3C8-0EEB-4C88-9E7D-3F3042CFF823}_is1"
  ; Stable keeps the original app id/root and the original dark-teal artwork.
  #define AppIcon "..\..\desktop\assets\app_icon.ico"
#else
  #define MyAppId "{{FD74C3C8-0EEB-4C88-9E7D-3F3042CFF823}"
  ; The channel marker is part of the visible display name, Start-menu group and
  ; shortcut name so a preview install can never share a shortcut path with the
  ; stable install.
  #define MyDisplayName "幼儿园信息管理系统（预览版）"
  #define MyDefaultDir "{localappdata}\Programs\KindergartenManagerSignedPreview"
  #define MyDataDir "{localappdata}\KindergartenManagerSignedPreview\data"
  #define MyCredentialDir "{localappdata}\KindergartenManagerSignedPreview\credentials"
  #define MyShortcutGroup "幼儿园信息管理系统（预览版）"
  #define MyShortcutName "幼儿园信息管理系统（预览版）"
  #define MyUninstallKey "Software\Microsoft\Windows\CurrentVersion\Uninstall\{FD74C3C8-0EEB-4C88-9E7D-3F3042CFF823}_is1"
  #define MyOutputBase "KGNext-Windows-x64-Preview-Setup"
  #define MyComments "Windows 10 / 11 x64; build "
  #define MyChannel "preview"
  #define MyOtherDefaultDir "{localappdata}\Programs\KindergartenManager"
  #define MyOtherDataDir "{localappdata}\KindergartenManager\data"
  #define MyOtherCredentialDir "{localappdata}\KindergartenManager\credentials"
  #define MyOtherUninstallKey "Software\Microsoft\Windows\CurrentVersion\Uninstall\{D3E6F1A2-7B4C-4D8E-A1F9-5C2B8E6D4A70}_is1"
  ; Preview uses the distinct bright indigo/cream/gold artwork with a "P" badge.
  #define AppIcon "..\..\desktop\assets\app_icon_preview.ico"
#endif

#define AppExeName "KindergartenManager.exe"

[Setup]
AppId={#MyAppId}
SetupIconFile={#AppIcon}
AppName={#MyDisplayName}
AppVersion={#AppVersion}
AppVerName={#MyDisplayName} {#AppVersion} ({#BuildId})
AppPublisher=岳炜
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
VersionInfoCompany=岳炜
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
; Channel-scoped shortcut paths: stable uses the plain product name while the
; preview uses the explicit （预览版） marker, so installing or refreshing one
; channel never re-points the other channel's shortcut.  New shortcuts point at
; the canonical payload and preserve signed-preview business and credential
; roots.  IconFilename is stated explicitly so a shortcut (newly created or
; refreshed by an overwrite install) never depends on an older icon
; association: the shell resolves the icon from the current exe resource at
; this exact path, and the preview exe carries app_icon_preview.ico.
Name: "{userprograms}\{#MyShortcutGroup}\{#MyShortcutName}"; Filename: "{app}\app\{#AppExeName}"; IconFilename: "{app}\app\{#AppExeName}"; IconIndex: 0; WorkingDir: "{app}\app"; Parameters: "--data ""{#MyDataDir}"" --credential-root ""{#MyCredentialDir}"""; Check: CanWriteStartMenuShortcut
Name: "{userdesktop}\{#MyShortcutName}"; Filename: "{app}\app\{#AppExeName}"; IconFilename: "{app}\app\{#AppExeName}"; IconIndex: 0; WorkingDir: "{app}\app"; Parameters: "--data ""{#MyDataDir}"" --credential-root ""{#MyCredentialDir}"""; Tasks: desktopicon; Check: CanWriteDesktopShortcut

[InstallDelete]
; No shortcut is deleted here by name: the [Code] migration below verifies the
; .lnk target first and only removes this channel's own old shortcut.  Another
; channel's shortcut, payload, business data and credentials are never touched.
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
const
  GW_HWNDNEXT = 2;
  MAX_TOP_WINDOW_SCAN = 512;
  MAX_WINDOW_TITLE_CHARS = 512;

type
  TFileTimeRecord = record
    LowDateTime: Longword;
    HighDateTime: Longword;
  end;

procedure GetSystemTimeAsFileTime(var FileTime: TFileTimeRecord);
  external 'GetSystemTimeAsFileTime@kernel32.dll stdcall';

function GetTopWindow(hWnd: HWND): HWND;
  external 'GetTopWindow@user32.dll stdcall';
function GetWindow(hWnd: HWND; uCmd: UINT): HWND;
  external 'GetWindow@user32.dll stdcall';
function GetWindowTextW(hWnd: HWND; lpString: String;
  nMaxCount: Integer): Integer;
  external 'GetWindowTextW@user32.dll stdcall';

{ Read-only, bounded title match for the new versioned native titles:
  幼儿园信息管理系统 <version>
  幼儿园信息管理系统（预览版） <version>
  The prefix must start the title and the next character must be a digit, so
  the installer's own "Setup - ..." title is not mistaken for the app. }
function AppWindowTitleMatches(Title: String): Boolean;
var
  Prefix: String;
  First: Char;
begin
  Result := False;
  Prefix := '幼儿园信息管理系统（预览版） ';
  if (Pos(Prefix, Title) = 1) and (Length(Title) > Length(Prefix)) then
  begin
    First := Title[Length(Prefix) + 1];
    Result := (First >= '0') and (First <= '9');
    if Result then
      Exit;
  end;
  Prefix := '幼儿园信息管理系统 ';
  if (Pos(Prefix, Title) = 1) and (Length(Title) > Length(Prefix)) then
  begin
    First := Title[Length(Prefix) + 1];
    Result := (First >= '0') and (First <= '9');
  end;
end;

{ Bounded top-level window enumeration.  It only reads titles; it never sends
  messages to, closes, terminates or modifies another process. }
function RunningApplicationWindowDetected(): Boolean;
var
  H: HWND;
  Index, Count: Integer;
  Title: String;
begin
  Result := False;
  H := GetTopWindow(0);
  for Index := 1 to MAX_TOP_WINDOW_SCAN do
  begin
    if H = 0 then
      Break;
    SetLength(Title, MAX_WINDOW_TITLE_CHARS);
    Count := GetWindowTextW(H, Title, MAX_WINDOW_TITLE_CHARS);
    if Count > 0 then
    begin
      if Count > MAX_WINDOW_TITLE_CHARS then
        Count := MAX_WINDOW_TITLE_CHARS;
      Title := Copy(Title, 1, Count);
      if AppWindowTitleMatches(Title) then
      begin
        Result := True;
        Exit;
      end;
    end;
    H := GetWindow(H, GW_HWNDNEXT);
  end;
end;

{ Read a .lnk target through the shell.  An unreadable shortcut returns ''.
  No shortcut is ever created or modified by this helper. }
function GetShortcutTarget(ShortcutPath: String): String;
var
  Shell, Link: Variant;
  Value: String;
begin
  Result := '';
  if not FileExists(ShortcutPath) then
    Exit;
  try
    Shell := CreateOleObject('WScript.Shell');
    Link := Shell.CreateShortcut(ShortcutPath);
    Value := Link.TargetPath;
    Result := Trim(Value);
  except
    Result := '';
  end;
end;

function ShortcutTargetEquals(ShortcutPath, ExpectedTarget: String): Boolean;
var
  Target: String;
begin
  Target := GetShortcutTarget(ShortcutPath);
  Result := (Target <> '')
    and (Lowercase(Target) = Lowercase(ExpectedTarget));
end;

procedure DeleteShortcutIfTarget(ShortcutPath, ExpectedTarget: String);
begin
  if ShortcutTargetEquals(ShortcutPath, ExpectedTarget) then
    DeleteFile(ShortcutPath);
end;

{ Only an old preview registered under the preview uninstall key may be moved
  to the new （预览版） name.  Unknown or unreadable shortcuts never match. }
function RegisteredPreviewExe(): String;
var
  Root: String;
begin
  Result := '';
#ifdef Stable
  if RegQueryStringValue(HKCU, '{#MyOtherUninstallKey}', 'InstallLocation', Root) then
  begin
    Root := Trim(Root);
    if (Length(Root) >= 2) and (Copy(Root, 1, 1) = '"')
      and (Copy(Root, Length(Root), 1) = '"') then
      Root := Copy(Root, 2, Length(Root) - 2);
    if (Length(Root) > 0)
      and (Copy(Root, Length(Root), 1) = '\') then
      Root := Copy(Root, 1, Length(Root) - 1);
    if Root <> '' then
      Result := Root + '\app\{#AppExeName}';
  end;
#endif
end;

{ Rename only a proven registered-old-preview shortcut, and only when the new
  （预览版） destination is free.  Returns True only after a successful rename. }
function TryMigrateOldPreviewShortcut(
  OldPath, NewPath, OurExe: String): Boolean;
var
  Target, PreviewExe: String;
begin
  Result := False;
  if not FileExists(OldPath) then
    Exit;
  Target := GetShortcutTarget(OldPath);
  if (Target = '') or (Lowercase(Target) = Lowercase(OurExe)) then
    Exit;
  PreviewExe := RegisteredPreviewExe();
  if (PreviewExe = '') or (Lowercase(Target) <> Lowercase(PreviewExe)) then
    Exit;
  if FileExists(NewPath) then
    Exit;
  if not ForceDirectories(ExtractFileDir(NewPath)) then
    Exit;
  Result := RenameFile(OldPath, NewPath);
end;

{ Handle the two shortcut locations independently before [Icons] runs.  A
  conflicting start-menu file must not block the desktop file or vice versa. }
procedure PrepareShortcutConflicts();
var
  OurExe: String;
begin
#ifdef Stable
  OurExe := ExpandConstant('{app}\app\{#AppExeName}');
  TryMigrateOldPreviewShortcut(
    ExpandConstant('{userprograms}\幼儿园信息管理系统\幼儿园信息管理系统.lnk'),
    ExpandConstant('{userprograms}\幼儿园信息管理系统（预览版）\幼儿园信息管理系统（预览版）.lnk'),
    OurExe);
  TryMigrateOldPreviewShortcut(
    ExpandConstant('{userdesktop}\幼儿园信息管理系统.lnk'),
    ExpandConstant('{userdesktop}\幼儿园信息管理系统（预览版）.lnk'),
    OurExe);
#endif
end;

{ A shortcut may be created only when the exact full path is absent or already
  targets this installation's exe.  Unknown/unreadable targets are preserved. }
function CanWriteShortcut(ShortcutPath, ExpectedTarget: String): Boolean;
begin
  Result := (not FileExists(ShortcutPath))
    or ShortcutTargetEquals(ShortcutPath, ExpectedTarget);
end;

function CanWriteStartMenuShortcut(): Boolean;
begin
  Result := CanWriteShortcut(
    ExpandConstant('{userprograms}\{#MyShortcutGroup}\{#MyShortcutName}.lnk'),
    ExpandConstant('{app}\app\{#AppExeName}'));
end;

function CanWriteDesktopShortcut(): Boolean;
begin
  Result := CanWriteShortcut(
    ExpandConstant('{userdesktop}\{#MyShortcutName}.lnk'),
    ExpandConstant('{app}\app\{#AppExeName}'));
end;

{ Remove only this channel's former default shortcut names, and only after the
  .lnk target proves it points at this installation's exe.  No InstallDelete
  entry deletes a shortcut by name.  Another channel's shortcut is preserved. }
procedure RemoveOwnLegacyShortcuts();
var
  ExePath: String;
begin
  ExePath := ExpandConstant('{app}\app\{#AppExeName}');
#ifdef Stable
  { （正式版） is never created; this only cleans the old stable name. }
  DeleteShortcutIfTarget(
    ExpandConstant('{userprograms}\幼儿园信息管理系统（正式版）\幼儿园信息管理系统（正式版）.lnk'),
    ExePath);
  DeleteShortcutIfTarget(
    ExpandConstant('{userdesktop}\幼儿园信息管理系统（正式版）.lnk'),
    ExePath);
  RemoveDir(ExpandConstant('{userprograms}\幼儿园信息管理系统（正式版）'));
#else
  DeleteShortcutIfTarget(
    ExpandConstant('{userprograms}\KindergartenManager Signed Preview\KindergartenManager Signed Preview.lnk'),
    ExePath);
  DeleteShortcutIfTarget(
    ExpandConstant('{userprograms}\幼儿园信息管理系统\幼儿园信息管理系统.lnk'),
    ExePath);
  DeleteShortcutIfTarget(
    ExpandConstant('{userdesktop}\幼儿园信息管理系统.lnk'),
    ExePath);
  RemoveDir(ExpandConstant('{userprograms}\KindergartenManager Signed Preview'));
  RemoveDir(ExpandConstant('{userprograms}\幼儿园信息管理系统'));
#endif
end;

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

{ Write one atomic independent full-install completion record into this
  channel's existing HKCU uninstall key only after a successful setup reaches
  ssDone.  The single string contains version, build, channel and a UTC
  FILETIME split into low:high parts; no key/file last-write time is proof. }
procedure RecordInstallCompletion();
var
  FileTime: TFileTimeRecord;
  RecordValue: String;
begin
  if not RegKeyExists(HKCU, '{#MyUninstallKey}') then
    Exit;
  GetSystemTimeAsFileTime(FileTime);
  RecordValue := 'KGM1|' + '{#AppVersion}' + '|' + '{#BuildId}' + '|'
    + '{#MyChannel}' + '|' + IntToStr(FileTime.LowDateTime) + ':'
    + IntToStr(FileTime.HighDateTime);
  RegWriteStringValue(HKCU, '{#MyUninstallKey}', 'KGMInstallCompletedRecord',
    RecordValue);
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
  if CurStep = ssInstall then
    PrepareShortcutConflicts();
  if CurStep = ssPostInstall then
  begin
    RemoveOwnLegacyShortcuts();
    Selected := IsTaskSelected('nextcloud');
    if not WriteOptionalComponentChoice(Selected) then
      MsgBox('无法写入可选组件选择记录。程序本身已安装；如需使用或停用 Nextcloud 文件备份与待办同步，请重新运行安装器并重新选择该组件。现有凭据和数据未被更改。',
        mbInformation, MB_OK);
  end;
  if CurStep = ssDone then
    RecordInstallCompletion();
end;

function InitializeSetup(): Boolean;
begin
  Result := True;
  { Never silently close a running old or new application. The teacher must
    save and exit first; no business or credential data is touched here. }
  if (FindWindowByWindowName('幼儿园信息管理系统') <> 0)
    or (FindWindowByWindowName('KindergartenManager Signed Preview') <> 0)
    or (FindWindowByWindowName('KindergartenManager') <> 0)
    or RunningApplicationWindowDetected() then
  begin
    MsgBox('检测到幼儿园信息管理系统正在运行。请先保存并退出程序，再重新运行安装器；安装器不会自动关闭程序，也不会删除业务数据或凭据。', mbError, MB_OK);
    Result := False;
  end;
end;
