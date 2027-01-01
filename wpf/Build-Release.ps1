# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
# Build a complete Windows binary staging directory with source-dependent
# backends and all required notices. Sign it afterwards with Sign-Release.ps1.
[CmdletBinding()]
param(
    [string]$OutputDir,
    [string]$DotNetExe = 'dotnet'
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($OutputDir)) {
    $OutputDir = Join-Path $PSScriptRoot 'release\PS3DriveMigratorToolkit'
}
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$runtime = Join-Path $PSScriptRoot 'release\.runtime'
$destination = [System.IO.Path]::GetFullPath($OutputDir)
$allowedRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot 'release'))
if (-not $destination.StartsWith($allowedRoot + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw "OutputDir must be inside $allowedRoot so an existing directory is never removed unexpectedly."
}

Remove-Item -LiteralPath $runtime -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $destination -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $runtime, $destination | Out-Null
& $DotNetExe publish (Join-Path $PSScriptRoot 'PS3DriveMigratorWpf.csproj') -c Release -r win-x64 --self-contained -o $runtime
if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed with exit $LASTEXITCODE." }
Copy-Item -Path (Join-Path $runtime '*') -Destination $destination -Recurse -Force
Remove-Item -LiteralPath $runtime -Recurse -Force

$runtimeFiles = @(
    'ps3_drive_migrator.py', 'preboot_audit.py', 'live_browser.py', 'ufs2.py', 'ufs2_edit.py',
    'gui_core.py', 'gui.pyw', 'requirements.txt',
    'setup.bat', 'run.bat', 'run_gui.cmd',
    'README.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md', 'SECURITY.md', 'PRIVACY.md', 'SIGNING.md', 'RELEASE.md'
)
foreach ($name in $runtimeFiles) {
    Copy-Item -LiteralPath (Join-Path $root $name) -Destination (Join-Path $destination $name) -Force
}
New-Item -ItemType Directory -Force -Path (Join-Path $destination 'inputs') | Out-Null
Copy-Item -LiteralPath (Join-Path $root 'inputs\README.md') -Destination (Join-Path $destination 'inputs\README.md') -Force
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'licenses') -Destination (Join-Path $destination 'licenses') -Recurse -Force
Copy-Item -LiteralPath (Join-Path $root 'licenses\PS3HDDTool') -Destination (Join-Path $destination 'licenses\PS3HDDTool') -Recurse -Force
$engineArtifacts = @{
    'PS3HDDTool-CLI-v1.4.0-win-x64.zip' = 'f99c2ae51e3664ecd7e7d5b3350a766748e7d61bae83a67db2577dc83f8d4666'
    'PS3HDDTool-v1.4.0-source.zip' = 'bdf78ccabf50840c08149ad925d0601b31601e5be859e476572dd6e6d4c803df'
}
foreach ($name in $engineArtifacts.Keys) {
    $artifact = Join-Path $root "vendor\PS3HDDTool\$name"
    if (-not (Test-Path -LiteralPath $artifact -PathType Leaf) -or
        (Get-FileHash -LiteralPath $artifact -Algorithm SHA256).Hash.ToLowerInvariant() -ne $engineArtifacts[$name]) {
        throw "Bundled engine artifact is missing or has the wrong SHA-256: $name"
    }
}
Copy-Item -LiteralPath (Join-Path $root 'vendor\PS3HDDTool') -Destination (Join-Path $destination 'vendor\PS3HDDTool') -Recurse -Force

# Replace the maintained runtime copies with the exact notices from the resolved
# runtime packs. A runtime update must never silently ship stale license text.
$runtimeConfig = Get-Content -LiteralPath (Join-Path $destination 'PS3DriveMigratorToolkit.runtimeconfig.json') -Raw | ConvertFrom-Json
$netVersion = ($runtimeConfig.runtimeOptions.includedFrameworks | Where-Object name -eq 'Microsoft.NETCore.App').version
$desktopVersion = ($runtimeConfig.runtimeOptions.includedFrameworks | Where-Object name -eq 'Microsoft.WindowsDesktop.App').version
if (-not $netVersion -or -not $desktopVersion) { throw 'Could not resolve self-contained runtime versions.' }
$packageOutput = & $DotNetExe nuget locals global-packages --list
if ($LASTEXITCODE -ne 0) { throw 'Could not locate the NuGet global-packages directory.' }
$packageLine = $packageOutput | Where-Object { $_ -match '^global-packages:\s*\S' } | Select-Object -First 1
if (-not $packageLine) { throw 'Could not parse the NuGet global-packages directory.' }
$packagesRoot = ($packageLine -replace '^global-packages:\s*', '').Trim()
$exactNotices = @(
    @{ Source = "microsoft.netcore.app.runtime.win-x64\$netVersion\LICENSE.TXT"; Destination = 'dotnet-LICENSE.txt' },
    @{ Source = "microsoft.netcore.app.runtime.win-x64\$netVersion\THIRD-PARTY-NOTICES.TXT"; Destination = 'dotnet-THIRD-PARTY-NOTICES.txt' },
    @{ Source = "microsoft.windowsdesktop.app.runtime.win-x64\$desktopVersion\LICENSE"; Destination = 'dotnet-windowsdesktop-LICENSE.txt' }
)
foreach ($notice in $exactNotices) {
    $source = Join-Path $packagesRoot $notice.Source
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "Resolved runtime license file is missing: $source" }
    Copy-Item -LiteralPath $source -Destination (Join-Path $destination ('licenses\' + $notice.Destination)) -Force
}

Write-Host "Complete binary staging directory: $destination" -ForegroundColor Green
Write-Host "Next: sign the Toolkit EXE/DLL and generate SHA256SUMS.txt with wpf\Sign-Release.ps1."
