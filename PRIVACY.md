# Privacy and network behavior

The Toolkit has no telemetry, analytics, advertising, account system, or automatic upload of console data. Disk inspection, formatting, migration, browsing, editing, auditing, and export run locally.

Network access occurs only in these documented cases:

- **Migration engine download:** when the verified PS3HDDTool CLI is not already present, the Toolkit downloads its pinned release ZIP from GitHub over HTTPS and checks its SHA-256 before extraction. GitHub and the network provider can see ordinary connection metadata, but the Toolkit does not send console keys or registry files to GitHub.
- **User-requested console recovery:** the optional **Push xRegistry** command connects over unencrypted FTP to the PS3 IP address entered by the user and writes the selected registry/activation files to that console. Use it only on a trusted network. Credentials may be visible to local process inspection, and FTP does not provide transport encryption.

Session logs, journals, listings, previews, exports, and settings stay on the local machine unless the user chooses to share them. New WPF sessions default to the per-user `%LOCALAPPDATA%\PS3DriveMigrator\sessions` directory. They can contain personal paths, disk identifiers, filenames, file contents, account-related data, or console secrets. Review them before sharing; never publish console keys or unreviewed session folders.

GitHub release downloads and any third-party services used to obtain Python, `cryptography`, .NET, signing, or PS3HDDTool are governed by those providers' own privacy terms.
