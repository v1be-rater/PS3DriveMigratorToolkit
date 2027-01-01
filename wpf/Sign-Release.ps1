# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
# Sign only the Toolkit's own managed apphost and assembly. Do not re-sign
# Microsoft/runtime or other third-party binaries in a self-contained publish.
[CmdletBinding()]
param(
    [string]$PublishDir,
    [Parameter(Mandatory = $true)][string]$CertificateThumbprint,
    [ValidateSet('CurrentUser', 'LocalMachine')][string]$StoreLocation = 'CurrentUser',
    [string]$TimestampUrl = 'http://timestamp.digicert.com',
    [string]$SignToolPath
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($PublishDir)) {
    $PublishDir = Join-Path $PSScriptRoot 'release\PS3DriveMigratorToolkit'
}

if (-not $SignToolPath) {
    $sdkRoot = 'C:\Program Files (x86)\Windows Kits\10\bin'
    $SignToolPath = Get-ChildItem -LiteralPath $sdkRoot -Filter signtool.exe -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match '\\x64\\signtool\.exe$' } |
        Sort-Object { [version]($_.FullName -replace '^.*\\10\.0\.(\d+)\.\d+\\.*$', '$1') } -Descending |
        Select-Object -First 1 -ExpandProperty FullName
}
if (-not $SignToolPath -or -not (Test-Path -LiteralPath $SignToolPath -PathType Leaf)) {
    throw 'Install the Windows SDK or pass -SignToolPath with the x64 SignTool path.'
}

$thumbprint = ($CertificateThumbprint -replace '\s', '').ToUpperInvariant()
if ($thumbprint -notmatch '^[0-9A-F]{40}$') { throw 'CertificateThumbprint must be a 40-character SHA-1 thumbprint.' }
$certPath = "Cert:\$StoreLocation\My\$thumbprint"
$cert = Get-Item -LiteralPath $certPath -ErrorAction Stop
if (-not $cert.HasPrivateKey) { throw "The selected certificate has no accessible private key: $certPath" }
if ($cert.NotAfter -lt [DateTime]::Now) { throw "The selected certificate expired on $($cert.NotAfter)." }

$publish = (Resolve-Path -LiteralPath $PublishDir).Path
$targets = @(
    (Join-Path $publish 'PS3DriveMigratorToolkit.exe'),
    (Join-Path $publish 'PS3DriveMigratorToolkit.dll')
)
foreach ($target in $targets) {
    if (-not (Test-Path -LiteralPath $target -PathType Leaf)) { throw "Required release file is missing: $target" }
    Write-Host "Signing $target"
    $signArgs = @('sign', '/sha1', $thumbprint)
    if ($StoreLocation -eq 'LocalMachine') { $signArgs += '/sm' }
    $signArgs += @('/fd', 'SHA256', '/tr', $TimestampUrl, '/td', 'SHA256', $target)
    & $SignToolPath @signArgs
    if ($LASTEXITCODE -ne 0) { throw "SignTool signing failed for $target (exit $LASTEXITCODE)." }
    & $SignToolPath verify /pa /v $target
    if ($LASTEXITCODE -ne 0) { throw "SignTool verification failed for $target (exit $LASTEXITCODE)." }
}

$manifest = Join-Path $publish 'SHA256SUMS.txt'
$lines = Get-ChildItem -LiteralPath $publish -File -Recurse |
    Where-Object { $_.FullName -ne $manifest } |
    Sort-Object FullName | ForEach-Object {
        $relative = $_.FullName.Substring($publish.Length).TrimStart('\').Replace('\', '/')
        "$((Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant())  $relative"
    }
[System.IO.File]::WriteAllLines($manifest, [string[]]$lines, [System.Text.UTF8Encoding]::new($false))
Write-Host "Signed and verified the Toolkit files. Full-payload hashes: $manifest" -ForegroundColor Green
