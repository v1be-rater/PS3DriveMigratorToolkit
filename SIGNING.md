# Windows release signing

The Toolkit uses **Authenticode** for its Windows apphost and managed assembly. A valid signature identifies the publisher and detects changes after signing; it does not make raw-disk operations safe, and it does not guarantee immediate SmartScreen reputation.

## Recommended options

1. **SignPath Foundation** is the first option to evaluate for this public open-source project. Qualifying projects receive free managed-HSM signing tied to the repository and build pipeline. Apply after the public repository and reproducible build are available: <https://signpath.org/>.
2. **Azure Artifact Signing** (formerly Trusted Signing) is Microsoft's managed non-Store option. As of December 2026, Microsoft lists approximately **US$9.99/month**, identity validation that can take several business days, individual availability in the USA/Canada, and organization availability in the USA/Canada/EU/UK. It supports GitHub Actions and keeps private keys in managed HSMs: <https://learn.microsoft.com/en-us/azure/artifact-signing/overview>.
3. A public-CA **OV code-signing certificate** is the traditional alternative. Expect paid identity validation and hardware-backed key storage. EV certificates are not worth buying solely for SmartScreen: Microsoft states that EV has not provided an instant reputation bypass since 2024.

A self-signed certificate is useful for local testing only. Other computers will not trust it by default, so it is not a substitute for public release signing. Do not install a self-signed certificate into users' Trusted Root stores to imitate public trust.

## Prepare a signed build

Build in Release mode with the .NET 10 LTS SDK selected by `global.json`, using `wpf/Build-Release.ps1`, and include the project and exact runtime licence notices with the binary package. Before publishing a binary, the release notes and packaged notices must identify a durable, no-charge URL to the exact matching public source commit containing all Corresponding Covered Source Material and build/install helpers; an unsigned or signed binary without that simultaneous source access is not release-ready. Do not commit a PFX, private key, certificate password, Azure credential, or signing token.

For a certificate already installed with an accessible private key, `wpf/Sign-Release.ps1`:

- selects the certificate by SHA-1 thumbprint;
- signs only `PS3DriveMigratorToolkit.exe` and `PS3DriveMigratorToolkit.dll` (it does not replace third-party signatures);
- uses SHA-256 file/timestamp digests and an RFC 3161 timestamp;
- verifies both Authenticode signatures; and
- writes `SHA256SUMS.txt` covering the complete publish payload.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\wpf\Sign-Release.ps1 `
  -PublishDir .\wpf\release\PS3DriveMigratorToolkit `
  -CertificateThumbprint YOUR_40_CHARACTER_THUMBPRINT
```

The default timestamp endpoint is `http://timestamp.digicert.com`. Select a timestamp service approved by your signing provider with `-TimestampUrl`. Keep the private key in a CA token/HSM, protected certificate store, or managed signing service. Never put its password in scripts, process arguments, logs, or GitHub files.

For Azure Artifact Signing or SignPath, use their documented GitHub Actions integration rather than exporting private keys into CI. Use GitHub environments with required reviewers for production signing, restrict workflow-token permissions, pin actions by commit SHA, and keep signing credentials in GitHub/Azure secrets.

## Verify before upload

```powershell
$signtool = 'C:\Program Files (x86)\Windows Kits\10\bin\10.0.26100.0\x64\signtool.exe'
& $signtool verify /pa /v .\wpf\release\PS3DriveMigratorToolkit\PS3DriveMigratorToolkit.exe
& $signtool verify /pa /v .\wpf\release\PS3DriveMigratorToolkit\PS3DriveMigratorToolkit.dll
Get-FileHash .\wpf\release\PS3DriveMigratorToolkit\PS3DriveMigratorToolkit.exe -Algorithm SHA256
Get-FileHash .\wpf\release\PS3DriveMigratorToolkit\PS3DriveMigratorToolkit.dll -Algorithm SHA256
```

Treat SignTool warnings or nonzero exits as release failures. Check that Windows Properties shows the intended publisher and that the signature remains valid after packaging. Upload the exact verified files, not a later rebuild. Attach the full-payload `SHA256SUMS.txt` and a checksum for the release ZIP as separate release assets.

Even OV, EV, Azure, or SignPath signing can show SmartScreen reputation prompts for a new publisher/file. Consistent signing identities and release history help build reputation; signing is not an instant bypass.

Official references:

- <https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/code-signing-options>
- <https://learn.microsoft.com/en-us/windows/win32/seccrypto/using-signtool-to-sign-a-file>
- <https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation>
