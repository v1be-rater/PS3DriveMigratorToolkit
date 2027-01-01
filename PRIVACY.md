# Privacy and network behavior

The Toolkit has no telemetry, analytics, advertising, account system, or automatic upload of console data. Disk inspection, formatting, migration, browsing, editing, auditing, and export run locally.

Network access occurs only in these documented cases:

- **User-requested console recovery:** the optional **Push xRegistry** command connects over unencrypted FTP to the PS3 IP address entered by the user and writes the selected registry/activation files to that console. Use it only on a trusted network. Credentials may be visible to local process inspection, and FTP does not provide transport encryption.

Session logs, journals, listings, previews, exports, and settings stay on the local machine unless the user chooses to share them. New WPF sessions default to the per-user `%LOCALAPPDATA%\PS3DriveMigrator\sessions` directory. They can contain personal paths, disk identifiers, filenames, file contents, account-related data, or console secrets. Review them before sharing; never publish console keys or unreviewed session folders.

The PS3HDDTool CLI and its source are bundled, so engine setup performs no network access. Any third-party services you use to obtain Python, `cryptography`, .NET development tools, or signing services are governed by those providers' own privacy terms.
