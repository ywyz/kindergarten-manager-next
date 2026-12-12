<#
.SYNOPSIS
    Compiles the independent NSIS 3 Unicode 360-sandbox preview installer.

.DESCRIPTION
    Validates the same signed preview app/updater payload as the Inno preview
    package, then compiles windows11-nsis-360-sandbox-preview.nsi with a
    caller-supplied official NSIS 3 makensis.exe.  A signed build also signs
    the outer setup with an external SignTool command.  The NSIS script signs
    the generated uninstaller through !uninstfinalize before packing it.

    This is a separate test channel: it uses its own install/data/credential
    roots, shortcut name and uninstall registry key, never writes the Inno
    stable/preview keys, never downloads WebView2 or uploads to 360, and is not
    an upgrade target.  Payload goes to isolated runtime/tools directories and
    the wrapper generates a build-time per-file uninstall whitelist (never a
    recursive delete).  It is not part of the normal release pipeline.

    The wrapper never downloads NSIS.  Codex supplies the official temporary
    NSIS toolchain and the signing command.

.PARAMETER SignCommand
    External sign command containing the $f file placeholder.  It must include
    /fd sha256, RFC3161 /tr <url> and /td sha256.  Ignored with -SyntaxCheck.
    The same command is passed to !uninstfinalize with $f replaced by "%1".

.PARAMETER SyntaxCheck
    Compiles an unsigned placeholder for syntax only.  The result is not
    distributable and no payload signature is asserted.

.EXAMPLE
    pwsh .\build-windows11-nsis-360-sandbox-preview.ps1 `
        -AppSource C:\verified\app -UpdaterSource C:\verified\updater `
        -OutputDir C:\release\nsis-360-sandbox -AppVersion 1.0.4-test.20261212v1 `
        -BuildId <build-id> -MakensisPath C:\nsis\makensis.exe `
        -SignCommand '"C:\sign\signtool.exe" sign /fd sha256 /tr <rfc3161-url> /td sha256 /sha1 <thumbprint> $f'
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$AppSource,
    [Parameter(Mandatory = $true)][string]$UpdaterSource,
    [Parameter(Mandatory = $true)][string]$OutputDir,
    [Parameter(Mandatory = $true)][string]$AppVersion,
    [Parameter(Mandatory = $true)][string]$BuildId,
    [string]$NumericVersion = '',
    [Parameter(Mandatory = $true)][string]$MakensisPath,
    [string]$SignCommand = '',
    [string]$PreviewIcon = '',
    [switch]$SyntaxCheck
)

$ErrorActionPreference = 'Stop'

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

function Assert-ValidSignedFile([string]$Path, [string]$Label) {
    $signature = Get-AuthenticodeSignature -LiteralPath $Path
    if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate) {
        throw "$Label is not validly Authenticode-signed: $($signature.Status)"
    }
    if ($null -eq $signature.TimeStamperCertificate) {
        throw "$Label has no timestamp countersignature."
    }
    return $signature
}

function ConvertTo-NsisLiteral([string]$Value) {
    if ($Value -match '["\x00-\x1f]') {
        throw "Payload path contains a quote or control character: $Value"
    }
    # NSIS expands $var inside quoted strings; double it so file names stay
    # literal.  This is an uninstall whitelist, never a recursive delete.
    return $Value.Replace('$', '$$')
}

function Get-PayloadWhitelist([string]$Root, [string]$InstallRelative, [string]$Label) {
    $fullRoot = [IO.Path]::GetFullPath($Root).TrimEnd('\')
    $prefix = $fullRoot + '\'
    $files = @()
    $dirs = @([pscustomobject]@{ Path = $InstallRelative; Depth = 0 })
    foreach ($item in @(Get-ChildItem -LiteralPath $fullRoot -Recurse -Force -ErrorAction Stop)) {
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "$Label contains a reparse point: $($item.FullName)"
        }
        $full = [IO.Path]::GetFullPath($item.FullName)
        if (-not $full.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            throw "$Label entry escaped its source root: $full"
        }
        $relative = $full.Substring($prefix.Length)
        if ($relative -match '(^|\\)\.\.(\\|$)') {
            throw "$Label entry contains parent traversal: $relative"
        }
        $target = $InstallRelative + '\' + $relative
        if ($item.PSIsContainer) {
            $dirs += [pscustomobject]@{
                Path = $target
                Depth = ($relative.Split([char]92)).Count
            }
        } else {
            $files += $target
        }
    }
    return [pscustomobject]@{ Files = $files; Directories = $dirs }
}

function Write-PayloadWhitelist([string]$ManifestPath, [string]$AppSource, [string]$UpdaterSource) {
    $app = Get-PayloadWhitelist $AppSource 'runtime' 'AppSource'
    $updater = Get-PayloadWhitelist $UpdaterSource 'tools' 'UpdaterSource'
    $lines = @(
        '; Generated build-time uninstall whitelist. Do not hand-edit.',
        '; Uninstall deletes exactly these files and then tries non-recursive',
        '; RMDir from the deepest directory up; unknown files are preserved.',
        '!macro DeleteNsis360Payload'
    )
    $payloadFiles = @($app.Files) + @($updater.Files)
    foreach ($path in $payloadFiles) {
        $lines += ('  Delete "$INSTDIR\' + (ConvertTo-NsisLiteral $path) + '"')
    }
    $directories = @(@($app.Directories) + @($updater.Directories)) |
        Sort-Object -Property Depth -Descending
    foreach ($directory in $directories) {
        $lines += ('  RMDir "$INSTDIR\' + (ConvertTo-NsisLiteral $directory.Path) + '"')
    }
    $lines += '!macroend'
    $utf8Bom = New-Object System.Text.UTF8Encoding($true)
    [IO.File]::WriteAllLines($ManifestPath, $lines, $utf8Bom)
    return [pscustomobject]@{
        path = $ManifestPath
        file_count = @($app.Files).Count + @($updater.Files).Count
        directory_count = @($directories).Count
    }
}

$AppSource = [IO.Path]::GetFullPath($AppSource)
$UpdaterSource = [IO.Path]::GetFullPath($UpdaterSource)
$OutputDir = [IO.Path]::GetFullPath($OutputDir)
$MakensisPath = [IO.Path]::GetFullPath($MakensisPath)
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$nsiPath = Join-Path $PSScriptRoot 'windows11-nsis-360-sandbox-preview.nsi'
$canonicalPreviewIcon = Join-Path $repoRoot 'desktop\assets\app_icon_preview.ico'
if ([string]::IsNullOrWhiteSpace($PreviewIcon)) {
    $PreviewIcon = $canonicalPreviewIcon
}
$PreviewIcon = [IO.Path]::GetFullPath($PreviewIcon)

Assert-AbsolutePlainPath $AppSource 'AppSource'
Assert-AbsolutePlainPath $UpdaterSource 'UpdaterSource'
Assert-AbsolutePlainPath $OutputDir 'OutputDir'
Assert-AbsolutePlainPath $MakensisPath 'MakensisPath'
Assert-AbsolutePlainPath $PreviewIcon 'PreviewIcon'
foreach ($pair in @(
    @($AppSource, 'AppSource'),
    @($UpdaterSource, 'UpdaterSource'),
    @($OutputDir, 'OutputDir'),
    @($MakensisPath, 'MakensisPath'),
    @($PreviewIcon, 'PreviewIcon')
)) {
    Assert-NoVisibleReparse $pair[0] $pair[1]
}

if (-not (Test-Path -LiteralPath $AppSource -PathType Container)) {
    throw "AppSource is not a directory: $AppSource"
}
if (-not (Test-Path -LiteralPath $UpdaterSource -PathType Container)) {
    throw "UpdaterSource is not a directory: $UpdaterSource"
}
if ($AppSource -eq $UpdaterSource) {
    throw 'AppSource and UpdaterSource must be distinct directories.'
}
$appExe = Join-Path $AppSource 'KindergartenManager.exe'
$updaterExe = Join-Path $UpdaterSource 'KindergartenManagerUpdater.exe'
if (-not (Test-Path -LiteralPath $appExe -PathType Leaf)) {
    throw "AppSource is missing the canonical KindergartenManager.exe: $appExe"
}
if (-not (Test-Path -LiteralPath $updaterExe -PathType Leaf)) {
    throw "UpdaterSource is missing KindergartenManagerUpdater.exe: $updaterExe"
}
if (-not (Test-Path -LiteralPath $MakensisPath -PathType Leaf)) {
    throw "makensis.exe not found: $MakensisPath"
}
if (-not (Test-Path -LiteralPath $PreviewIcon -PathType Leaf)) {
    throw "PreviewIcon not found: $PreviewIcon"
}
if (-not (Test-Path -LiteralPath $nsiPath -PathType Leaf)) {
    throw "NSIS script not found: $nsiPath"
}
if (Test-Path -LiteralPath $OutputDir) {
    throw "OutputDir must be a new, non-existing directory: $OutputDir"
}
Assert-DisjointPaths $OutputDir $AppSource 'OutputDir/AppSource'
Assert-DisjointPaths $OutputDir $UpdaterSource 'OutputDir/UpdaterSource'
Assert-DisjointPaths $OutputDir $PreviewIcon 'OutputDir/PreviewIcon'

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
if ($identity.channel -cne 'preview') {
    throw "360 sandbox installer requires a preview payload, got channel=$($identity.channel)."
}
if ($identity.version -cne $AppVersion) {
    throw "AppVersion=$AppVersion does not match packaged identity version=$($identity.version)."
}
if ($identity.build_id -ne $BuildId) {
    throw "BuildId=$BuildId does not match packaged identity build_id=$($identity.build_id)."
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
$releaseConfigs = @(
    @((Join-Path $AppSource '_internal\update_release.json'), 'App'),
    @((Join-Path $UpdaterSource 'update_release.json'), 'Updater')
)
$releaseRaw = @{}
foreach ($entry in $releaseConfigs) {
    $configPath = $entry[0]
    $label = $entry[1]
    if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) {
        if ($SyntaxCheck) { continue }
        throw "$label release config is missing: $configPath"
    }
    $raw = Get-Content -LiteralPath $configPath -Raw
    try {
        $config = $raw | ConvertFrom-Json -ErrorAction Stop
    } catch {
        throw "$label release config is not valid JSON: $configPath"
    }
    if ($config.channel -cne 'preview') {
        throw "$label release config channel=$($config.channel) does not match the preview sandbox channel."
    }
    if ($config.provider -cne 'github' -or
        $config.github_repo -cne 'ywyz/kindergarten-manager-next' -or
        $config.metadata_path -cne '/repos/ywyz/kindergarten-manager-next/releases/latest') {
        throw "$label release config is not the fixed formal GitHub update source."
    }
    if ($null -eq $config.public_keys -or
        $config.public_keys.PSObject.Properties.Count -lt 1) {
        throw "$label release config carries no public update keys."
    }
    $releaseRaw[$label] = $raw
}
if ($releaseRaw.ContainsKey('App') -and $releaseRaw.ContainsKey('Updater') -and
    $releaseRaw['App'] -cne $releaseRaw['Updater']) {
    throw 'App and updater update_release.json must have identical content.'
}

$appSignature = $null
$updaterSignature = $null
$previewIconSha256 = (Get-FileHash -LiteralPath $PreviewIcon -Algorithm SHA256).Hash.ToLowerInvariant()
if ($SyntaxCheck) {
    if ($SignCommand) {
        throw 'Do not combine -SyntaxCheck with -SignCommand.'
    }
} else {
    if ([string]::IsNullOrWhiteSpace($SignCommand)) {
        throw 'Signed build requires -SignCommand; use -SyntaxCheck only for an unsigned placeholder.'
    }
    if (-not $SignCommand.Contains('$f')) {
        throw 'SignCommand must contain the sign-tool file placeholder $f.'
    }
    if ($SignCommand -match '[\r\n]') {
        throw 'SignCommand must be a single line.'
    }
    if ($SignCommand -notmatch '(?i)/fd\s+sha256') {
        throw 'SignCommand must include /fd sha256.'
    }
    if ($SignCommand -notmatch '(?i)/tr\s+\S+' -or $SignCommand -notmatch '(?i)/td\s+sha256') {
        throw 'SignCommand must include RFC3161 /tr <url> and /td sha256.'
    }
    if (-not (Test-Path -LiteralPath $canonicalPreviewIcon -PathType Leaf)) {
        throw "Canonical preview icon is missing: $canonicalPreviewIcon"
    }
    $canonicalIconSha256 = (Get-FileHash -LiteralPath $canonicalPreviewIcon -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($previewIconSha256 -ne $canonicalIconSha256) {
        throw 'PreviewIcon must be the repository desktop/assets/app_icon_preview.ico artwork.'
    }
    $appSignature = Assert-ValidSignedFile $appExe 'KindergartenManager.exe'
    $updaterSignature = Assert-ValidSignedFile $updaterExe 'KindergartenManagerUpdater.exe'
}

# The release name is reserved for a fully signed build.  A syntax-check build
# gets an unmistakable filename so it cannot be published by accident.
if ($SyntaxCheck) {
    $installerName = 'KGNext-Windows-x64-NSIS360Sandbox-Preview-Setup-UNSIGNED-SYNTAXCHECK.exe'
} else {
    $installerName = 'KGNext-Windows-x64-NSIS360Sandbox-Preview-Setup.exe'
}
if ($installerName -in @('KGNext-Windows-x64-Setup.exe', 'KGNext-Windows-x64-Preview-Setup.exe')) {
    throw 'NSIS sandbox output name collides with an Inno channel installer.'
}
$outputFile = Join-Path $OutputDir $installerName
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$payloadManifest = Join-Path $OutputDir 'payload-uninstall-whitelist.nsh'
$manifestInfo = Write-PayloadWhitelist $payloadManifest $AppSource $UpdaterSource

$makensisArgs = @(
    '/V2',
    "/DAppSource=$AppSource",
    "/DUpdaterSource=$UpdaterSource",
    "/DOutputFile=$outputFile",
    "/DAppVersion=$AppVersion",
    "/DNumericVersion=$NumericVersion",
    "/DBuildId=$BuildId",
    "/DPreviewIcon=$PreviewIcon",
    "/DPayloadManifest=$payloadManifest"
)
$uninstallerSignMarker = $null
if ($SyntaxCheck) {
    $makensisArgs += '/DSyntaxCheck=1'
} else {
    # NSIS passes the temporary uninstaller path through %1.  A tiny callback
    # wrapper runs SignTool, propagates its exit code and only then writes a
    # success marker.  After makensis we require that marker, so a failed
    # uninstaller signature cannot silently produce a release-looking package.
    $uninstallerSignMarker = Join-Path $OutputDir 'uninstaller-signed.marker'
    $signHelper = Join-Path $OutputDir 'sign-uninstaller.cmd'
    Remove-Item -LiteralPath $uninstallerSignMarker -Force -ErrorAction SilentlyContinue
    $helperLine = $SignCommand.Replace('$f', '"%~1"')
    $helperText = "@echo off`r`nsetlocal`r`n" +
        $helperLine + "`r`nif errorlevel 1 exit /b 1`r`n" +
        "> `"$uninstallerSignMarker`" echo signed`r`nexit /b 0`r`n"
    $oemEncoding = [Text.Encoding]::GetEncoding(
        [Globalization.CultureInfo]::CurrentCulture.TextInfo.OEMCodePage)
    [IO.File]::WriteAllText($signHelper, $helperText, $oemEncoding)
    $uninstallSignCommand = '"' + $signHelper + '" "%1"'
    $makensisArgs += "/DSignCommand=$uninstallSignCommand"
}
$makensisArgs += $nsiPath
& $MakensisPath @makensisArgs
if ($LASTEXITCODE -ne 0) {
    throw "makensis failed with exit code $LASTEXITCODE"
}
if (-not (Test-Path -LiteralPath $outputFile -PathType Leaf)) {
    throw "makensis did not produce $outputFile"
}
if (-not $SyntaxCheck) {
    if (-not (Test-Path -LiteralPath $uninstallerSignMarker -PathType Leaf)) {
        throw 'Uninstaller !uninstfinalize signing did not complete; refusing the build.'
    }
    $markerText = (Get-Content -LiteralPath $uninstallerSignMarker -Raw).Trim()
    if ($markerText -ne 'signed') {
        throw "Uninstaller signing marker is invalid: [$markerText]"
    }
}

$signature = $null
if ($SyntaxCheck) {
    $signature = Get-AuthenticodeSignature -LiteralPath $outputFile
    if ($signature.Status -ne 'NotSigned') {
        throw "Syntax-check output must be unsigned, found $($signature.Status)"
    }
} else {
    $expandedSignCommand = $SignCommand.Replace('$f', '"' + $outputFile + '"')
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $env:ComSpec
    $psi.Arguments = '/d /s /c "' + $expandedSignCommand + '"'
    $psi.UseShellExecute = $false
    $process = [System.Diagnostics.Process]::Start($psi)
    $process.WaitForExit()
    if ($process.ExitCode -ne 0) {
        throw "Outer installer sign command failed with exit code $($process.ExitCode)."
    }
    $signature = Get-AuthenticodeSignature -LiteralPath $outputFile
    if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate) {
        throw "Signed NSIS setup is not valid: $($signature.Status)"
    }
    if ($null -eq $signature.TimeStamperCertificate) {
        throw 'Signed NSIS setup has no timestamp countersignature.'
    }
}

$summary = [ordered]@{
    compiled_at = (Get-Date).ToUniversalTime().ToString('o')
    syntax_check = [bool]$SyntaxCheck
    publishable = (-not $SyntaxCheck)
    channel = 'preview-nsis-360-sandbox'
    installer = $outputFile
    installer_bytes = (Get-Item -LiteralPath $outputFile).Length
    installer_sha256 = (Get-FileHash -LiteralPath $outputFile -Algorithm SHA256).Hash.ToLowerInvariant()
    app_source = $AppSource
    app_exe_sha256 = (Get-FileHash -LiteralPath $appExe -Algorithm SHA256).Hash.ToLowerInvariant()
    updater_source = $UpdaterSource
    updater_exe_sha256 = (Get-FileHash -LiteralPath $updaterExe -Algorithm SHA256).Hash.ToLowerInvariant()
    app_version = $AppVersion
    numeric_version = $NumericVersion
    build_id = $BuildId
    packaged_identity_channel = [string]$identity.channel
    preview_icon = $PreviewIcon
    preview_icon_sha256 = $previewIconSha256
    payload_manifest = $manifestInfo.path
    payload_manifest_sha256 = (Get-FileHash -LiteralPath $manifestInfo.path -Algorithm SHA256).Hash.ToLowerInvariant()
    payload_manifest_file_count = $manifestInfo.file_count
    payload_manifest_directory_count = $manifestInfo.directory_count
    uninstall_delete_mode = 'build-time per-file whitelist + non-recursive RMDir'
    makensis = $MakensisPath
    makensis_file_version = (Get-Item -LiteralPath $MakensisPath).VersionInfo.FileVersion
    app_signature_status = if ($appSignature) { [string]$appSignature.Status } else { $null }
    updater_signature_status = if ($updaterSignature) { [string]$updaterSignature.Status } else { $null }
    uninstaller_signing = '!uninstfinalize external SignCommand helper (success marker verified)'
    uninstaller_sign_marker = $uninstallerSignMarker
    uninstaller_sign_marker_verified = [bool](-not $SyntaxCheck)
    outer_signing = if ($signature -and -not $SyntaxCheck) { 'external SignCommand' } else { $null }
    signature_status = if ($signature) { [string]$signature.Status } else { $null }
    signer_subject = if ($signature) { $signature.SignerCertificate.Subject } else { $null }
    timestamp_subject = if ($signature) { $signature.TimeStamperCertificate.Subject } else { $null }
    inno_uninstall_keys_written = $false
    uploads_to_360 = $false
    downloads_webview2 = $false
}
$summary | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $OutputDir 'build-summary.json') -Encoding utf8
$summary | ConvertTo-Json -Depth 4
