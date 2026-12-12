<#
.SYNOPSIS
    Compiles the signed Windows x64 KindergartenManager installer.

.DESCRIPTION
    Validates the packaged app/updater payload and the WebView2 runtime
    bootstrapper, compiles windows11-signed-preview-installer.iss with the
    verified Inno Setup compiler, and verifies the resulting Setup signature.

    Signed builds require signed app/updater inputs, a Certum SignTool command
    and the genuine Microsoft-signed x64 Evergreen online WebView2 bootstrapper.
    -SyntaxCheck compiles an unsigned placeholder instead; that output is not a
    distributable installer.

.PARAMETER WebView2RuntimeInstaller
    Absolute path to the official Microsoft-signed x64 Evergreen online
    WebView2 bootstrapper (MicrosoftEdgeWebview2Setup.exe). The file must exist
    outside the repository and outside AppSource, UpdaterSource and OutputDir.
    Parent traversal, control characters, alternate data streams and reparse
    points are rejected.

    Signed builds identify the package by its pinned official SHA-256 plus a
    valid Microsoft Corporation Authenticode signer with an RFC3161 timestamp.
    The bootstrapper downloads the matching x64 runtime from Microsoft at
    install time, so the target device needs Internet only when the runtime is
    missing. The genuine file is an Edge Update Setup outer binary, so its outer
    PE type, names and product version do not identify the runtime and are not
    used as gates; the digest pin rejects unrelated Microsoft binaries. Refresh
    the pin from the vendor download when Microsoft publishes a new
    bootstrapper, and never accept a caller digest in place of the pin. The
    path is passed to Inno as /DWebView2RuntimeInstaller.

.PARAMETER WebView2RuntimeInstallerSha256
    Optional additional expected SHA-256 of the WebView2 runtime installer as
    64 hexadecimal digits. When supplied, the verified bytes must match before
    compilation; it can never replace the official pin on a signed build. The
    digest of the bytes actually compiled is always recorded in
    build-summary.json.

.PARAMETER CertumSignCommand
    Inno SignTool command for signed builds. It must contain the $f file
    placeholder, /fd sha256, RFC3161 /tr <url> and /td sha256. Omit it only with
    -SyntaxCheck.

.PARAMETER SyntaxCheck
    Compiles an unsigned placeholder for syntax only. The WebView2 runtime
    bootstrapper must still exist at a bounded path, but the Microsoft
    signature is not asserted. Do not distribute the result.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$AppSource,
    [Parameter(Mandatory = $true)][string]$UpdaterSource,
    [Parameter(Mandatory = $true)][string]$OutputDir,
    [Parameter(Mandatory = $true)][string]$AppVersion,
    [Parameter(Mandatory = $true)][string]$BuildId,
    [Parameter(Mandatory = $true)][string]$WebView2RuntimeInstaller,
    [string]$WebView2RuntimeInstallerSha256 = '',
    [string]$NumericVersion = '',
    [Parameter(Mandatory = $true)][string]$IsccPath,
    [ValidateSet('preview', 'stable')][string]$Channel = 'preview',
    [string]$CertumSignCommand = '',
    [switch]$SyntaxCheck
)

$ErrorActionPreference = 'Stop'
$AppSource = [IO.Path]::GetFullPath($AppSource)
$UpdaterSource = [IO.Path]::GetFullPath($UpdaterSource)
$OutputDir = [IO.Path]::GetFullPath($OutputDir)
$IsccPath = [IO.Path]::GetFullPath($IsccPath)
$issPath = Join-Path $PSScriptRoot 'windows11-signed-preview-installer.iss'
$appExe = Join-Path $AppSource 'KindergartenManager.exe'
$updaterExe = Join-Path $UpdaterSource 'KindergartenManagerUpdater.exe'
$publicCaRelativePath = '_internal/certifi/cacert.pem'
$publicCaSha256 = '2ef52ad56b4803e264045c915e55c236cbfa045b84b81efefc218a19eb44bd2b'
# Official Microsoft x64 Evergreen online WebView2 bootstrapper, as offered by
# the Microsoft Evergreen bootstrapper link
# https://go.microsoft.com/fwlink/p/?LinkId=2124703 (MicrosoftEdgeWebview2Setup.exe).
# The genuine file is an Edge Update Setup outer binary (PE machine 0x14c,
# MicrosoftEdgeUpdateSetup.exe, version 1.3.323.19); its outer PE type and
# names do not identify the runtime, so the exact official bytes are pinned.
# It downloads the matching x64 runtime from Microsoft on the target device.
# Refresh this pin from the vendor download when Microsoft publishes a new
# bootstrapper; never accept a caller digest instead.
$webView2OfficialSha256 = '10fd2720374297d03886c70bb3ef26dcdf985d55b30ef885da05233037fa0375'
$webView2OfficialSourceUrl = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703'

function Assert-NoVisibleReparse([string]$Path, [string]$Label) {
    $current = [IO.Path]::GetFullPath($Path)
    while (-not [string]::IsNullOrEmpty($current)) {
        $item = Get-Item -LiteralPath $current -Force -ErrorAction SilentlyContinue
        if ($null -ne $item -and (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
            throw "$Label contains a visible reparse point: $current"
        }
        $parent = [IO.Path]::GetDirectoryName($current)
        if ([string]::IsNullOrEmpty($parent) -or $parent -eq $current) { break }
        $current = $parent
    }
}

function Test-PathSameOrNested([string]$Left, [string]$Right) {
    $leftPath = [IO.Path]::GetFullPath($Left).TrimEnd('\') + '\'
    $rightPath = [IO.Path]::GetFullPath($Right).TrimEnd('\') + '\'
    return $leftPath.Equals($rightPath, [StringComparison]::OrdinalIgnoreCase) -or
        $leftPath.StartsWith($rightPath, [StringComparison]::OrdinalIgnoreCase) -or
        $rightPath.StartsWith($leftPath, [StringComparison]::OrdinalIgnoreCase)
}

function Assert-DisjointPaths([string]$Left, [string]$Right, [string]$Label) {
    if (Test-PathSameOrNested $Left $Right) {
        throw "$Label must not overlap or contain one another: $Left ; $Right"
    }
}

function Assert-InputDirectory([string]$Path, [string]$Label) {
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) {
        throw "$Label is not a directory: $Path"
    }
}

function Assert-AbsolutePlainPath([string]$RawPath, [string]$Label) {
    if ([string]::IsNullOrWhiteSpace($RawPath)) {
        throw "$Label must be a non-empty absolute path."
    }
    if ($RawPath -match '[\x00-\x1f"]') {
        throw "$Label must not contain control characters or quotes: $RawPath"
    }
    foreach ($segment in $RawPath.Split([char[]]@('\', '/'))) {
        if ($segment -ceq '..') {
            throw "$Label must not contain parent traversal: $RawPath"
        }
    }
    if ($RawPath -notmatch '^(?:[A-Za-z]:\\|\\\\)') {
        throw "$Label must be an absolute drive or UNC path: $RawPath"
    }
    if ($RawPath -match '^[A-Za-z]:.*:') {
        throw "$Label must not address an alternate data stream: $RawPath"
    }
}


function Assert-MicrosoftSigner($Signature, [string]$Label) {
    $subject = [string]$Signature.SignerCertificate.Subject
    if ($subject -notmatch '(?i)(?:^|,\s*)CN=Microsoft Corporation(?:,|$)') {
        throw "$Label signer is not Microsoft Corporation: $subject"
    }
    if ($subject -notmatch '(?i)(?:^|,\s*)O=Microsoft Corporation(?:,|$)') {
        throw "$Label signer organization is not Microsoft Corporation: $subject"
    }
}


function Get-VerifiedEntrySignature([string]$Path, [string]$Label) {
    $signature = Get-AuthenticodeSignature -LiteralPath $Path
    if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate) {
        throw "$Label is not validly Authenticode-signed: $($signature.Status)"
    }
    if ($null -eq $signature.TimeStamperCertificate) {
        throw "$Label has no timestamp countersignature."
    }
    return $signature
}

function Assert-NoPrivateKeyMaterial($Value, [string]$Path) {
    if ($null -eq $Value) { return }
    if ($Value -is [string]) {
        if ($Value -match '-----BEGIN [A-Z ]*PRIVATE KEY-----') {
            throw "Private key material found in release config: $Path"
        }
        return
    }
    if ($Value -is [System.Collections.IEnumerable] -and -not ($Value -is [string])) {
        $index = 0
        foreach ($item in $Value) {
            Assert-NoPrivateKeyMaterial $item "$Path[$index]"
            $index += 1
        }
        return
    }
    if ($Value -is [pscustomobject]) {
        foreach ($property in $Value.PSObject.Properties) {
            if ($property.Name -match '(?i)(private[_-]?key|privatekey|pfx|p12|secret|password)') {
                throw "Private key material found in release config: $Path.$($property.Name)"
            }
            Assert-NoPrivateKeyMaterial $property.Value "$Path.$($property.Name)"
        }
    }
}

function Read-PublicReleaseConfig([string]$Path, [string]$Label) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "$Label release config is missing: $Path"
    }
    $raw = Get-Content -LiteralPath $Path -Raw
    if ([string]::IsNullOrWhiteSpace($raw)) {
        throw "$Label release config is empty: $Path"
    }
    if ($raw -match '-----BEGIN [A-Z ]*PRIVATE KEY-----') {
        throw "$Label release config contains a private key: $Path"
    }
    try {
        $parsed = $raw | ConvertFrom-Json -ErrorAction Stop
    } catch {
        throw "$Label release config is not valid JSON: $Path"
    }
    Assert-NoPrivateKeyMaterial $parsed $Label
    return [pscustomobject]@{
        path = $Path
        sha256 = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
        data = $parsed
    }
}

# @@WEBVIEW2_VALIDATION_BEGIN
Assert-AbsolutePlainPath $WebView2RuntimeInstaller 'WebView2RuntimeInstaller'
$webView2Path = [IO.Path]::GetFullPath($WebView2RuntimeInstaller)
if (-not (Test-Path -LiteralPath $webView2Path -PathType Leaf)) {
    throw "WebView2RuntimeInstaller is not a file: $webView2Path"
}
Assert-NoVisibleReparse $webView2Path 'WebView2RuntimeInstaller'
Assert-DisjointPaths $webView2Path $AppSource 'WebView2RuntimeInstaller/AppSource'
Assert-DisjointPaths $webView2Path $UpdaterSource 'WebView2RuntimeInstaller/UpdaterSource'
Assert-DisjointPaths $webView2Path $OutputDir 'WebView2RuntimeInstaller/OutputDir'
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$repoPrefix = $repoRoot.TrimEnd('\') + '\'
if (($webView2Path + '\').StartsWith($repoPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw "WebView2RuntimeInstaller must stay outside the repository: $webView2Path"
}
# Channel artwork is a build input too: stable must keep app_icon.ico and the
# preview must use the indigo app_icon_preview.ico.  The .iss selects the same
# files; recording the path/hash here makes a channel mismatch visible.
$channelIconName = if ($Channel -eq 'stable') { 'app_icon.ico' } else { 'app_icon_preview.ico' }
$channelIcon = Join-Path $repoRoot ("desktop\assets\" + $channelIconName)
if (-not (Test-Path -LiteralPath $channelIcon -PathType Leaf)) {
    throw "Channel icon is missing: $channelIcon"
}
Assert-NoVisibleReparse $channelIcon 'ChannelIcon'
if ($WebView2RuntimeInstallerSha256 -and
    $WebView2RuntimeInstallerSha256 -notmatch '^[0-9A-Fa-f]{64}$') {
    throw 'WebView2RuntimeInstallerSha256 must be 64 hexadecimal digits.'
}
$webView2Item = Get-Item -LiteralPath $webView2Path -Force
$webView2Sha256 = (Get-FileHash -LiteralPath $webView2Path -Algorithm SHA256).Hash.ToLowerInvariant()
if ($WebView2RuntimeInstallerSha256 -and
    $webView2Sha256 -ne $WebView2RuntimeInstallerSha256.ToLowerInvariant()) {
    throw "WebView2RuntimeInstaller SHA-256 mismatch: got $webView2Sha256"
}
if (-not $SyntaxCheck -and $webView2Sha256 -ne $webView2OfficialSha256) {
    throw "WebView2RuntimeInstaller is not the pinned official Microsoft-signed x64 WebView2 bootstrapper: got $webView2Sha256"
}
# @@WEBVIEW2_VALIDATION_END

Assert-InputDirectory $AppSource 'AppSource'
Assert-InputDirectory $UpdaterSource 'UpdaterSource'
if (-not (Test-Path -LiteralPath $appExe -PathType Leaf)) {
    throw "AppSource is missing the canonical KindergartenManager.exe: $appExe"
}
if (-not (Test-Path -LiteralPath $updaterExe -PathType Leaf)) {
    throw "UpdaterSource is missing KindergartenManagerUpdater.exe: $updaterExe"
}
if ($AppSource -eq $UpdaterSource) {
    throw 'AppSource and UpdaterSource must be distinct verified directories.'
}
Assert-NoVisibleReparse $AppSource 'AppSource'
Assert-NoVisibleReparse $UpdaterSource 'UpdaterSource'
if (Test-Path -LiteralPath $OutputDir) {
    throw "OutputDir must be a new, non-existing directory: $OutputDir"
}
Assert-NoVisibleReparse $OutputDir 'OutputDir'
Assert-DisjointPaths $OutputDir $AppSource 'OutputDir/AppSource'
Assert-DisjointPaths $OutputDir $UpdaterSource 'OutputDir/UpdaterSource'
if (-not (Test-Path -LiteralPath $IsccPath -PathType Leaf)) {
    throw "ISCC.exe not found: $IsccPath"
}
$isccSignature = Get-AuthenticodeSignature -LiteralPath $IsccPath
if ($isccSignature.Status -ne 'Valid' -or $null -eq $isccSignature.SignerCertificate) {
    throw "ISCC.exe is not validly Authenticode-signed: $($isccSignature.Status)"
}
$isccInfo = (Get-Item -LiteralPath $IsccPath).VersionInfo
if ($isccInfo.FileDescription -notlike '*Inno Setup*Command-Line Compiler*') {
    throw "Unexpected ISCC.exe description: $($isccInfo.FileDescription)"
}
if ($BuildId -notmatch '^[A-Za-z0-9._+-]{1,80}$') {
    throw 'BuildId must be 1..80 characters of A-Z a-z 0-9 . _ + -'
}
if ($AppVersion -notmatch '^[A-Za-z0-9._+-]{1,80}$') {
    throw 'AppVersion must be 1..80 characters of A-Z a-z 0-9 . _ + -'
}
if ([string]::IsNullOrWhiteSpace($NumericVersion)) {
    $match = [regex]::Match($AppVersion, '^(\d+)\.(\d+)\.(\d+)')
    if (-not $match.Success) {
        throw 'AppVersion must start with major.minor.patch when NumericVersion is omitted.'
    }
    $NumericVersion = "$($match.Groups[1].Value).$($match.Groups[2].Value).$($match.Groups[3].Value).0"
}
if ($NumericVersion -notmatch '^\d+\.\d+\.\d+\.\d+$') {
    throw 'NumericVersion must be four numeric components (e.g. 0.1.0.0).'
}

# The installer channel must match the trusted packaged build identity. This
# prevents a stable payload from being wrapped with preview registry/shortcut
# roots (or vice versa) merely by passing a different installer argument.
$identityPath = Join-Path $AppSource '_internal\build_identity.json'
if (-not (Test-Path -LiteralPath $identityPath -PathType Leaf)) {
    throw "AppSource is missing the packaged build identity: $identityPath"
}
try {
    $identity = Get-Content -LiteralPath $identityPath -Raw | ConvertFrom-Json -ErrorAction Stop
} catch {
    throw "Packaged build identity is not valid JSON: $identityPath"
}
if ($identity.app_id -cne 'kindergarten-manager-next' -or
    $identity.app_name -cne 'KindergartenManager' -or
    $identity.package_format -cne 'pyinstaller-onedir-zip-v1' -or
    $identity.platform -cne 'windows' -or
    $identity.arch -cne 'x64') {
    throw 'Packaged build identity is not the expected Windows x64 product identity.'
}
if ($identity.channel -cne $Channel) {
    throw "Installer Channel=$Channel does not match packaged identity channel=$($identity.channel)."
}
if ($identity.version -cne $AppVersion) {
    throw "Installer AppVersion=$AppVersion does not match packaged identity version=$($identity.version)."
}
if ($identity.build_id -ne $BuildId) {
    throw "Installer BuildId=$BuildId does not match packaged identity build_id=$($identity.build_id)."
}
$packageInfoPath = Join-Path $AppSource 'package-info.json'
if (Test-Path -LiteralPath $packageInfoPath -PathType Leaf) {
    try {
        $packageInfo = Get-Content -LiteralPath $packageInfoPath -Raw | ConvertFrom-Json -ErrorAction Stop
    } catch {
        throw "App package-info.json is not valid JSON: $packageInfoPath"
    }
    if ($packageInfo.version -cne $identity.version -or
        $packageInfo.channel -cne $identity.channel -or
        $packageInfo.build_id -ne $identity.build_id -or
        $packageInfo.database_revision -cne $identity.database_revision) {
        throw 'App package-info.json does not match the packaged build identity.'
    }
} elseif (-not $SyntaxCheck) {
    throw "AppSource is missing package-info.json for a signed build: $packageInfoPath"
}
$appConfig = Read-PublicReleaseConfig (Join-Path $AppSource '_internal\update_release.json') 'App'
$updaterConfig = Read-PublicReleaseConfig (Join-Path $UpdaterSource 'update_release.json') 'Updater'
if ($appConfig.sha256 -ne $updaterConfig.sha256) {
    throw 'App and updater update_release.json must have identical content.'
}
foreach ($config in @($appConfig, $updaterConfig)) {
    if ($config.data.channel -cne $Channel) {
        throw "Release config channel=$($config.data.channel) does not match installer Channel=$Channel."
    }
    if ($config.data.provider -cne 'github' -or
        $config.data.github_repo -cne 'ywyz/kindergarten-manager-next' -or
        $config.data.metadata_path -cne '/repos/ywyz/kindergarten-manager-next/releases/latest') {
        throw 'Release config is not the fixed formal GitHub update source.'
    }
    if ($null -eq $config.data.public_keys -or
        $config.data.public_keys.PSObject.Properties.Count -lt 1) {
        throw 'Release config carries no public update keys.'
    }
    foreach ($forbidden in @('test_only', 'ca_pem', 'connect_host', 'connect_port', 'server_hostname')) {
        if ($null -ne $config.data.PSObject.Properties[$forbidden]) {
            throw "Release config contains test-only field: $forbidden"
        }
    }
}

# The only PEM admitted into installer inputs is certifi's public CA bundle at
# its exact package-relative path and pinned SHA-256. All other key material is
# refused; this block only hashes public bytes and never reads a private key.
foreach ($source in @($AppSource, $UpdaterSource)) {
    $keyFiles = @(Get-ChildItem -LiteralPath $source -Recurse -File -ErrorAction Stop |
        Where-Object { $_.Extension -in @('.pfx', '.p12', '.pem', '.key') })
    foreach ($keyFile in $keyFiles) {
        $prefix = $source.TrimEnd('\') + '\'
        if (-not $keyFile.FullName.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            throw "Key material escaped its installer input root: $($keyFile.FullName)"
        }
        $relative = $keyFile.FullName.Substring($prefix.Length).Replace('\', '/')
        $isAppCertifiCa = [string]::Equals($source, $AppSource, [StringComparison]::OrdinalIgnoreCase) -and
            $relative -ceq $publicCaRelativePath
        if ($isAppCertifiCa) {
            $actual = (Get-FileHash -LiteralPath $keyFile.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($actual -cne $publicCaSha256) {
                throw "certifi public CA hash mismatch: $actual"
            }
            continue
        }
        throw "Private-key material is not allowed in installer inputs: $($keyFile.FullName)"
    }
}

if (-not (Test-Path -LiteralPath $issPath -PathType Leaf)) {
    throw "Installer script not found: $issPath"
}
$signedInputsOnly = $false
$appSignature = $null
$updaterSignature = $null
$webView2Signature = $null
if ($SyntaxCheck) {
    if ($CertumSignCommand) {
        throw 'Do not combine -SyntaxCheck with -CertumSignCommand.'
    }
} else {
    if ([string]::IsNullOrWhiteSpace($CertumSignCommand)) {
        throw 'Signed build requires -CertumSignCommand; use -SyntaxCheck only for an unsigned placeholder.'
    }
    if (-not $CertumSignCommand.Contains('$f')) {
        throw 'CertumSignCommand must contain the Inno SignTool file placeholder $f.'
    }
    if ($CertumSignCommand -notmatch '(?i)/fd\s+sha256') {
        throw 'CertumSignCommand must include /fd sha256.'
    }
    if ($CertumSignCommand -notmatch '(?i)/tr\s+\S+' -or $CertumSignCommand -notmatch '(?i)/td\s+sha256') {
        throw 'CertumSignCommand must include RFC3161 /tr <url> and /td sha256.'
    }
    $appSignature = Get-VerifiedEntrySignature $appExe 'KindergartenManager.exe'
    $updaterSignature = Get-VerifiedEntrySignature $updaterExe 'KindergartenManagerUpdater.exe'
    $webView2Signature = Get-VerifiedEntrySignature $webView2Path 'WebView2RuntimeInstaller'
    Assert-MicrosoftSigner $webView2Signature 'WebView2RuntimeInstaller'
    $signedInputsOnly = $true
}

# Approved Windows VERSIONINFO notices. Inno Setup 6.7.3 has no
# VersionInfoComments directive and never writes Comments, so the outer Setup
# EXE would otherwise inherit the compiler loader placeholder. The genuine
# vendor toolset is strictly READ-ONLY here: nothing is ever written to the
# directory that supplies ISCC.exe.
$approvedCopyright = 'Copyright ' + [char]0x00A9 + ' 2026 ywyz'
$approvedComments = '本软件按现状提供。项目原创代码和文档采用 MIT 许可证。完整许可与免责声明见程序内「设置 → 关于本软件」。'
$loaderPin = '5475964893adbb33ccc420ad4d88bbdff27dfaaca7580cd6058ea2798893490d'
$versionInfoModule = [IO.Path]::GetFullPath(
    (Join-Path $PSScriptRoot '..\..\desktop\build_version_info.py'))
if (-not (Test-Path -LiteralPath $versionInfoModule -PathType Leaf)) {
    throw "VERSIONINFO build module not found: $versionInfoModule"
}
$derivePython = Get-Command 'python.exe' -ErrorAction SilentlyContinue
if ($null -eq $derivePython) {
    $derivePython = Get-Command 'python' -ErrorAction SilentlyContinue
}
if ($null -eq $derivePython) {
    throw 'Python is required to derive the approved installer VERSIONINFO loader.'
}
$vendorCompilerDir = Split-Path -Parent $IsccPath
$genuineLoader = Join-Path $vendorCompilerDir 'SetupLdr.e32'
if (-not (Test-Path -LiteralPath $genuineLoader -PathType Leaf)) {
    throw "Genuine Inno Setup loader not found: $genuineLoader"
}
if ((Get-FileHash -LiteralPath $genuineLoader -Algorithm SHA256).Hash.ToLowerInvariant() -ne $loaderPin) {
    throw "Vendor Inno Setup loader is not the pinned 6.7.3 original: $genuineLoader"
}
# Every write below happens inside a brand-new, owned build directory under
# OutputDir. It must not overlap the vendor compiler directory, the app or the
# updater inputs; fail closed instead of writing anywhere near them.
$privateToolchainNonce = [guid]::NewGuid().ToString('N')
$buildWorkDir = [IO.Path]::GetFullPath((Join-Path $OutputDir ("inno-build-" + $privateToolchainNonce)))
function Test-Overlaps([string]$Left, [string]$Right) {
    $l = [IO.Path]::GetFullPath($Left).TrimEnd('\') + '\'
    $r = [IO.Path]::GetFullPath($Right).TrimEnd('\') + '\'
    return $l.StartsWith($r, [StringComparison]::OrdinalIgnoreCase) -or
        $r.StartsWith($l, [StringComparison]::OrdinalIgnoreCase)
}
# OutputDir itself must never sit inside (or contain) the vendor toolset, or
# the summary and build-work writes would touch genuine vendor files.
if (Test-Overlaps $OutputDir $vendorCompilerDir) {
    throw "OutputDir overlaps the vendor compiler directory: $OutputDir / $vendorCompilerDir"
}
foreach ($guarded in @($vendorCompilerDir, $AppSource, $UpdaterSource, $webView2Path)) {
    if (Test-Overlaps $buildWorkDir $guarded) {
        throw "Private build directory overlaps a protected input: $buildWorkDir / $guarded"
    }
}
if (Test-Path -LiteralPath $buildWorkDir) {
    throw "Private build directory already exists: $buildWorkDir"
}
$privateCompilerDir = Join-Path $buildWorkDir 'compiler'
New-Item -ItemType Directory -Path $privateCompilerDir | Out-Null
# Copy the vendor toolset as ordinary files, deliberately EXCLUDING the genuine
# SetupLdr.e32. Copies are made with -Force inside a directory that is proven
# fresh above, so no genuine path is overwritten. Support modules, ISL assets
# and ISCC/ISCmplr plus their original .issig sidecars are copied verbatim so
# every built-in verification other than the derived loader stays intact.
Get-ChildItem -LiteralPath $vendorCompilerDir -File -Force |
    Where-Object { $_.Name -ne 'SetupLdr.e32' } |
    ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $privateCompilerDir $_.Name)
    }
Get-ChildItem -LiteralPath $vendorCompilerDir -Directory -Force |
    Where-Object { $_.Name -in @('Languages') } |
    ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $privateCompilerDir $_.Name) -Recurse
    }
$privateIscc = Join-Path $privateCompilerDir (Split-Path -Leaf $IsccPath)
$privateCompilerDll = Join-Path $privateCompilerDir 'ISCmplr.dll'
$privateCompilerSig = Join-Path $privateCompilerDir 'ISCmplr.dll.issig'
foreach ($required in @($privateIscc, $privateCompilerDll, $privateCompilerSig)) {
    if (-not (Test-Path -LiteralPath $required -PathType Leaf)) {
        throw "Private compiler copy is incomplete: $required"
    }
}
$vendorIsccSha = (Get-FileHash -LiteralPath $IsccPath -Algorithm SHA256).Hash.ToLowerInvariant()
$privateIsccSha = (Get-FileHash -LiteralPath $privateIscc -Algorithm SHA256).Hash.ToLowerInvariant()
if ($privateIsccSha -ne $vendorIsccSha) {
    throw 'Private ISCC.exe copy does not match the vendor executable.'
}
$vendorDllSha = (Get-FileHash -LiteralPath (Join-Path $vendorCompilerDir 'ISCmplr.dll') -Algorithm SHA256).Hash.ToLowerInvariant()
$privateDllSha = (Get-FileHash -LiteralPath $privateCompilerDll -Algorithm SHA256).Hash.ToLowerInvariant()
if ($privateDllSha -ne $vendorDllSha) {
    throw 'Private ISCmplr.dll copy does not match the vendor module.'
}
# Derive the metadata-only loader directly at its final path inside the private
# compiler copy. The genuine loader is only ever read.
$deriveRecord = Join-Path $buildWorkDir 'derived-loader.json'
$derivedLoaderPath = Join-Path $privateCompilerDir 'SetupLdr.e32'
if (Test-Path -LiteralPath $derivedLoaderPath) {
    throw "Derived loader target already exists: $derivedLoaderPath"
}
& $derivePython.Source $versionInfoModule patch-loader `
    --source $genuineLoader `
    --target $derivedLoaderPath `
    --file-version $AppVersion `
    --json-out $deriveRecord
if ($LASTEXITCODE -ne 0) {
    throw "Derived VERSIONINFO loader failed (exit $LASTEXITCODE)"
}
$derive = Get-Content -LiteralPath $deriveRecord -Raw -Encoding utf8 | ConvertFrom-Json
if ([string]$derive.original_sha256 -ne $loaderPin) {
    throw "Derived loader came from an unexpected original: $($derive.original_sha256)"
}
if ([int]$derive.changed_outside_version_info -ne 0) {
    throw 'Derived loader changed bytes outside VERSIONINFO.'
}
if ([string]$derive.comments -ne $approvedComments) {
    throw 'Derived loader Comments does not match the approved notice.'
}
if ([string]$derive.legal_copyright -ne $approvedCopyright) {
    throw 'Derived loader LegalCopyright does not match the approved notice.'
}
if (-not [string]::Equals([string]$derive.file_version, $AppVersion, [StringComparison]::Ordinal)) {
    throw "Derived loader FileVersion slot does not hold the full AppVersion: [$($derive.file_version)] != [$AppVersion]"
}
$derivedLoaderSha256 = (Get-FileHash -LiteralPath $derivedLoaderPath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($derivedLoaderSha256 -ne [string]$derive.patched_sha256) {
    throw 'Derived loader digest changed while staging the private compiler.'
}
# Prove the vendor toolset is still byte-identical to what was validated.
if ((Get-FileHash -LiteralPath (Join-Path $vendorCompilerDir 'SetupLdr.e32') -Algorithm SHA256).Hash.ToLowerInvariant() -ne $loaderPin) {
    throw 'Vendor Inno Setup loader changed during this build.'
}
if ((Get-FileHash -LiteralPath $IsccPath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $vendorIsccSha) {
    throw 'Vendor ISCC.exe changed during this build.'
}
# Hold a read handle (FileShare.Read: no writer, delete or rename) from the
# final digest verification through ISCC so the bytes compiled are exactly the
# bytes verified. The handle is always released, including on failure.
$webView2Handle = $null
try {
    $webView2Handle = [IO.File]::Open(
        $webView2Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
    $heldSha256 = (Get-FileHash -LiteralPath $webView2Path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($heldSha256 -ne $webView2Sha256) {
        throw "WebView2RuntimeInstaller changed during validation: $webView2Path"
    }
    New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
    $isccArgs = @(
        "/DAppSource=$AppSource",
        "/DUpdaterSource=$UpdaterSource",
        "/DOutputDir=$OutputDir",
        "/DAppVersion=$AppVersion",
        "/DNumericVersion=$NumericVersion",
        "/DBuildId=$BuildId",
        "/DChannel=$Channel",
        "/DWebView2RuntimeInstaller=$webView2Path",
        "/DDerivedSetupLdrSha256=$derivedLoaderSha256"

    )
    if ($Channel -eq 'stable') {
        $isccArgs += '/DStable=1'
    }
    if ($SyntaxCheck) {
        $isccArgs = @('/DUnsignedSyntaxCheck=1') + $isccArgs
    } else {
        $isccArgs = @("/Scertum=$CertumSignCommand") + $isccArgs
    }
    $isccArgs += $issPath
    $compileLog = Join-Path $OutputDir 'installer-compile.log'
    & $privateIscc @isccArgs 2>&1 | Tee-Object -FilePath $compileLog
    if ($LASTEXITCODE -ne 0) {
        throw "ISCC failed with exit code $LASTEXITCODE; see $compileLog"
    }
} finally {
    if ($null -ne $webView2Handle) { $webView2Handle.Dispose() }
}
$compileText = Get-Content -LiteralPath $compileLog -Raw
$engineMatch = [regex]::Match(
    $compileText,
    'Compiler engine version:\s*(Inno Setup\s+[0-9.]+)'
)
if (-not $engineMatch.Success -or $engineMatch.Groups[1].Value -notmatch '6\.7\.3') {
    throw 'Compile log does not contain the verified Inno Setup 6.7.3 engine banner.'
}
$isccEngineVersion = $engineMatch.Groups[1].Value.Trim()
$installerName = if ($Channel -eq 'stable') {
    'KGNext-Windows-x64-Setup.exe'
} else {
    'KGNext-Windows-x64-Preview-Setup.exe'
}
$installer = Join-Path $OutputDir $installerName
if (-not (Test-Path -LiteralPath $installer -PathType Leaf)) {
    throw "Compiler did not produce $installer"
}
# The approved notices must read back exactly (ordinal, no padding) from the
# finished outer setup EXE through the real Windows version-information API.
$installerInfo = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($installer)
if (-not [string]::Equals($installerInfo.FileVersion, $AppVersion, [StringComparison]::Ordinal)) {
    throw "Installer FileVersion is not the full AppVersion: [$($installerInfo.FileVersion)] != [$AppVersion]"
}
if (-not [string]::Equals($installerInfo.LegalCopyright, $approvedCopyright, [StringComparison]::Ordinal)) {
    throw "Installer LegalCopyright is not the approved notice: [$($installerInfo.LegalCopyright)]"
}
if (-not [string]::Equals($installerInfo.Comments, $approvedComments, [StringComparison]::Ordinal)) {
    throw "Installer Comments is not the approved notice: [$($installerInfo.Comments)]"
}
$summaryLoader = [ordered]@{
    module = $versionInfoModule
    pinned_original_sha256 = $loaderPin
    derived_sha256 = $derivedLoaderSha256
    derived_bytes = [long](Get-Item -LiteralPath $derivedLoaderPath).Length
    changed_outside_version_info = [int]$derive.changed_outside_version_info
    file_version = [string]$installerInfo.FileVersion
    file_version_exact = [bool]($installerInfo.FileVersion -ceq $AppVersion)
    comments_exact = [bool]($installerInfo.Comments -ceq $approvedComments)
    legal_copyright_exact = [bool]($installerInfo.LegalCopyright -ceq $approvedCopyright)
}
$signature = Get-AuthenticodeSignature -LiteralPath $installer
if ($SyntaxCheck) {
    if ($signature.Status -ne 'NotSigned') {
        throw "Syntax-check output must be unsigned, found $($signature.Status)"
    }
} else {
    if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate) {
        throw "Signed Setup is not valid: $($signature.Status)"
    }
    if ($null -eq $signature.TimeStamperCertificate) {
        throw 'Signed Setup has no timestamp countersignature.'
    }
}
$summary = [ordered]@{
    compiled_at = (Get-Date).ToUniversalTime().ToString('o')
    syntax_check = [bool]$SyntaxCheck
    app_source = $AppSource
    app_exe = 'KindergartenManager.exe'
    app_exe_sha256 = (Get-FileHash -LiteralPath $appExe -Algorithm SHA256).Hash.ToLowerInvariant()
    updater_source = $UpdaterSource
    updater_exe = 'KindergartenManagerUpdater.exe'
    updater_exe_sha256 = (Get-FileHash -LiteralPath $updaterExe -Algorithm SHA256).Hash.ToLowerInvariant()
    channel = $Channel
    packaged_identity_channel = [string]$identity.channel
    channel_icon = $channelIcon
    channel_icon_sha256 = (Get-FileHash -LiteralPath $channelIcon -Algorithm SHA256).Hash.ToLowerInvariant()
    shortcut_name = if ($Channel -eq 'stable') { '幼儿园信息管理系统' } else { '幼儿园信息管理系统（预览版）' }
    webview2_runtime_installer = $webView2Path
    webview2_runtime_installer_bytes = $webView2Item.Length
    webview2_runtime_installer_sha256 = $webView2Sha256
    webview2_runtime_installer_expected_sha256 = if ($WebView2RuntimeInstallerSha256) { $WebView2RuntimeInstallerSha256.ToLowerInvariant() } else { $null }
    webview2_runtime_installer_official_sha256 = $webView2OfficialSha256
    webview2_runtime_installer_official_source = $webView2OfficialSourceUrl
    webview2_runtime_installer_kind = 'online-evergreen-bootstrapper'
    webview2_runtime_installer_downloads_runtime = $true
    webview2_runtime_installer_signature_status = if ($webView2Signature) { [string]$webView2Signature.Status } else { $null }
    webview2_runtime_installer_signer_subject = if ($webView2Signature -and $webView2Signature.SignerCertificate) { $webView2Signature.SignerCertificate.Subject } else { $null }
    webview2_runtime_installer_timestamp_subject = if ($webView2Signature -and $webView2Signature.TimeStamperCertificate) { $webView2Signature.TimeStamperCertificate.Subject } else { $null }
    public_ca_exception = $publicCaRelativePath
    public_ca_sha256 = $publicCaSha256
    packaged_identity_version = [string]$identity.version
    app_version = $AppVersion
    numeric_version = $NumericVersion
    build_id = $BuildId
    signed_inputs_only = $signedInputsOnly
    app_signature_status = if ($appSignature) { [string]$appSignature.Status } else { $null }
    app_signer_subject = if ($appSignature -and $appSignature.SignerCertificate) { $appSignature.SignerCertificate.Subject } else { $null }
    app_timestamp_subject = if ($appSignature -and $appSignature.TimeStamperCertificate) { $appSignature.TimeStamperCertificate.Subject } else { $null }
    updater_signature_status = if ($updaterSignature) { [string]$updaterSignature.Status } else { $null }
    updater_signer_subject = if ($updaterSignature -and $updaterSignature.SignerCertificate) { $updaterSignature.SignerCertificate.Subject } else { $null }
    updater_timestamp_subject = if ($updaterSignature -and $updaterSignature.TimeStamperCertificate) { $updaterSignature.TimeStamperCertificate.Subject } else { $null }
    release_config_sha256 = if ($appConfig) { $appConfig.sha256 } else { $null }
    release_configs_identical = if ($appConfig -and $updaterConfig) { $appConfig.sha256 -eq $updaterConfig.sha256 } else { $null }
    iscc = $IsccPath
    private_compiler = $privateCompilerDir
    private_build_dir = $buildWorkDir
    vendor_compiler = $vendorCompilerDir
    vendor_toolset_read_only = $true
    installed_loader_untouched = $true
    iscc_file_version_metadata = $isccInfo.FileVersion
    iscc_engine_version = $isccEngineVersion
    iscc_signature_status = [string]$isccSignature.Status
    iscc_signer_subject = if ($isccSignature.SignerCertificate) { $isccSignature.SignerCertificate.Subject } else { $null }
    installer = $installer
    version_info = $summaryLoader
    installer_bytes = (Get-Item -LiteralPath $installer).Length
    installer_sha256 = (Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash.ToLowerInvariant()
    signature_status = [string]$signature.Status
    signer_subject = if ($signature.SignerCertificate) { $signature.SignerCertificate.Subject } else { $null }
    signer_thumbprint = if ($signature.SignerCertificate) { $signature.SignerCertificate.Thumbprint } else { $null }
    timestamp_subject = if ($signature.TimeStamperCertificate) { $signature.TimeStamperCertificate.Subject } else { $null }
    timestamp_not_after = if ($signature.TimeStamperCertificate) { $signature.TimeStamperCertificate.NotAfter.ToString('o') } else { $null }
}
$summary | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $OutputDir 'build-summary.json') -Encoding utf8
$summary | ConvertTo-Json -Depth 4

