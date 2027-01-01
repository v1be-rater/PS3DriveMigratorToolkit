# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
# Export a reviewed, allowlisted public-source tree. Never archive the workspace.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$OutputDir
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$destination = [System.IO.Path]::GetFullPath($OutputDir)
if ($destination -eq $root -or $destination.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'OutputDir must be outside the working tree and must be a new, empty directory.'
}
if (Test-Path -LiteralPath $destination) {
    if (Get-ChildItem -LiteralPath $destination -Force | Select-Object -First 1) {
        throw "OutputDir is not empty: $destination"
    }
} else {
    New-Item -ItemType Directory -Path $destination -Force | Out-Null
}

$files = @(
    '.gitignore', 'global.json', 'gui.pyw', 'gui_core.py', 'LICENSE', 'live_browser.py',
    'pc_format_test.cmd', 'pc_format_test.py', 'PRIVACY.md', 'preboot_audit.py',
    'ps3_drive_migrator.py', 'README.md', 'RELEASE.md', 'requirements.txt', 'run.bat',
    'run_gui.cmd', 'SECURITY.md', 'setup.bat', 'SIGNING.md', 'THIRD_PARTY_NOTICES.md',
    'ufs2.py', 'ufs2_edit.py', 'Export-Source.ps1', 'inputs/README.md',
    'dev/test_editor.py', 'dev/test_live_browser.py', 'dev/test_live_browser_large_upload.py',
    'dev/test_live_browser_tree_upload.py', 'dev/test_live_browser_delete.py',
    'dev/test_live_browser_directory_export.py', 'dev/test_live_browser_image_preview.py',
    'dev/test_ufs2_security.py', 'dev/test_preboot_audit.py',
    'wpf/App.xaml', 'wpf/App.xaml.cs', 'wpf/app.manifest', 'wpf/Build-Release.ps1',
    'wpf/Core.cs', 'wpf/ProcessJob.cs', 'wpf/LiveBrowser.cs', 'wpf/MainWindow.xaml', 'wpf/MainWindow.xaml.cs',
    'wpf/PS3DriveMigratorWpf.csproj', 'wpf/ShotHelper.cs', 'wpf/Sign-Release.ps1',
    'wpf/Assets/app.ico', 'wpf/Assets/app.png', 'wpf/Assets/generate_logo.py',
    'docs/images/migration-workspace-v1.0.0.png',
    'vendor/PS3HDDTool/README.md',
    'vendor/PS3HDDTool/PS3HDDTool-CLI-v1.4.0-win-x64.zip',
    'vendor/PS3HDDTool/PS3HDDTool-v1.4.0-source.zip'
)
$files += Get-ChildItem -LiteralPath (Join-Path $root 'licenses') -File -Recurse |
    Sort-Object FullName | ForEach-Object { $_.FullName.Substring($root.Length).TrimStart('\').Replace('\', '/') }
$files += Get-ChildItem -LiteralPath (Join-Path $root 'wpf\licenses') -File |
    Sort-Object Name | ForEach-Object { 'wpf/licenses/' + $_.Name }
# Focused release-safety tests are included only when their maintained filenames are present.
$files += Get-ChildItem -LiteralPath (Join-Path $root 'dev') -Filter 'test_release_safety_*.py' -File |
    Sort-Object Name | ForEach-Object { 'dev/' + $_.Name }

$requiredArtifactHashes = @{
    'vendor/PS3HDDTool/PS3HDDTool-CLI-v1.4.0-win-x64.zip' = 'f99c2ae51e3664ecd7e7d5b3350a766748e7d61bae83a67db2577dc83f8d4666'
    'vendor/PS3HDDTool/PS3HDDTool-v1.4.0-source.zip' = 'bdf78ccabf50840c08149ad925d0601b31601e5be859e476572dd6e6d4c803df'
}
foreach ($relative in $requiredArtifactHashes.Keys) {
    $artifact = Join-Path $root ($relative -replace '/', '\')
    if (-not (Test-Path -LiteralPath $artifact -PathType Leaf) -or
        (Get-FileHash -LiteralPath $artifact -Algorithm SHA256).Hash.ToLowerInvariant() -ne $requiredArtifactHashes[$relative]) {
        throw "Bundled artifact is missing or has the wrong SHA-256: $relative"
    }
}

foreach ($relative in $files) {
    $source = Join-Path $root ($relative -replace '/', '\')
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "Required export file is missing: $relative" }
    $target = Join-Path $destination ($relative -replace '/', '\')
    New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
    Copy-Item -LiteralPath $source -Destination $target
}

$exported = Get-ChildItem -LiteralPath $destination -File -Recurse
$allowedArchives = @(
    (Join-Path $destination 'vendor\PS3HDDTool\PS3HDDTool-CLI-v1.4.0-win-x64.zip'),
    (Join-Path $destination 'vendor\PS3HDDTool\PS3HDDTool-v1.4.0-source.zip')
)
$forbiddenNames = $exported | Where-Object {
    $_.Name -match '^(eid_root_key|xRegistry.*\.sys|idps\.bin|psid\.bin|atrac\.bin)$' -or
    ($_.Extension -in '.img', '.iso', '.zip', '.pup', '.jsonl', '.ndjson', '.part', '.log' -and
        $_.FullName -notin $allowedArchives)
}
if ($forbiddenNames) {
    throw "Private/build artifact filenames found in export: $($forbiddenNames.FullName -join ', ')"
}
$manifest = Join-Path $destination 'SHA256SUMS.txt'
$lines = $exported | Sort-Object FullName | ForEach-Object {
    $relative = $_.FullName.Substring($destination.Length).TrimStart('\').Replace('\', '/')
    "$((Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant())  $relative"
}
[System.IO.File]::WriteAllLines($manifest, [string[]]$lines, [System.Text.UTF8Encoding]::new($false))
Write-Host "Sanitized source export: $destination ($($exported.Count) files)" -ForegroundColor Green
Write-Host 'Review the exported file list and diff before creating any Git repository or upload.'
