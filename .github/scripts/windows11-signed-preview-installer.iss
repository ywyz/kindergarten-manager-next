; Signed per-user Windows x64 installer.
; Stable and preview both admit Windows 10 and 11 x64. The desktop runtime
; requires WebView2, which is verified separately.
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
; Both channels use the same Windows 10 x64 floor; WebView2 is verified separately.
MinVersion=10.0
RestartApplications=no
CloseApplications=no
UninstallDisplayIcon={app}\app\{#AppExeName}
UninstallDisplayName={#MyDisplayName}
Uninstallable=yes
CreateUninstallRegKey=yes
VersionInfoVersion={#NumericVersion}
VersionInfoProductVersion={#NumericVersion}
VersionInfoTextVersion={#AppVersion} ({#BuildId})
VersionInfoProductName={#MyDisplayName}
VersionInfoDescription={#MyDisplayName} {#BuildId}
VersionInfoOriginalFileName={#MyOutputBase}.exe
VersionInfoCompany=Kindergarten Manager
; The signed branch must declare SignTool before SignedUninstaller.
#ifdef UnsignedSyntaxCheck
SignedUninstaller=no
#else
SignTool=certum
SignedUninstaller=yes
#endif

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: unchecked

[Files]
; Two explicitly verified inputs: application payload and updater payload
; (including the release-prepared trust JSON). No private key is accepted.
Source: "{#AppSource}\*"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#UpdaterSource}\*"; DestDir: "{app}\updater"; Flags: ignoreversion recursesubdirs createallsubdirs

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
    Result := '程序安装目录不能与业务数据或凭据目录相同或相互包含。请返回安装位置页面重新选择。';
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
