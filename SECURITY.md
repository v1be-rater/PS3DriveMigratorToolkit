# Security policy

## Reporting a vulnerability

Please report security issues privately by opening a **draft security advisory**
(GitHub → Security → Advisories) or by contacting the maintainers directly.
Do **not** open a public issue with exploits, keys, or personal data.

Include: affected version/commit, steps to reproduce, and the impact you observed
(e.g. “wrong disk formatted”, “key material logged”, “path traversal”).

## Scope notes for this tool

- This utility performs **raw physical-disk writes** when you run
  Format / Migrate / Recover or enable Live Browser editing. That is its purpose.
  Run only one Toolkit operation at a time and do not use other disk/partition tools on the selected
  disk concurrently. When elevation crosses Windows accounts, install the Toolkit and Python only in
  directories not writable by a less-trusted account; elevated execution intentionally runs that local code.
  The GUI/CLI block Windows system/boot disks and mounted volumes, require
  Administrator rights, and ask for explicit confirmation — never bypass those
  checks unless you have personally verified the target disk (exact model,
  serial, and capacity). Live Browser list/preview/export remain read-only. Recursive export
  preflights the whole tree and publishes only a complete no-clobber directory with a SHA-256
  manifest. Cancellation uses a fresh marker; WPF pre-creates the unique empty staging directory,
  Windows CLI staging is created atomically with an owned NT handle, and failure cleanup deletes
  only the recorded root identity through handle-bound descendant traversal; child links are never
  followed. Non-Windows failures leave staging for manual review. WPF retains
  the original root identity for handle-bound descendant cleanup after forced process cancellation.
  Reparse-point children are deleted as links, replacement paths are not adopted, and published
  output is preserved.
  Rendered image previews
  accept only bounded, validated PNG/JPEG/BMP/GIF input, including bounded dimensions for every
  animated GIF frame, and preserve aspect ratio without upscaling.
- Migration verification exit 131 is a durable pause, not success or ordinary cancellation. Keep
  the destination offline and unchanged, preserve the journal without editing `state.json`, and
  either resume full verification with fresh event-log/cancel-marker paths or explicitly recover.
- Live Browser edit journals are source- and geometry-bound security-sensitive
  recovery artifacts. Their sector backups are hashed and fsynced before writes;
  batch/folder-upload and recursive-delete backups need approximately the total affected content size plus metadata overhead, but a journal
  is not a raw backup. Keep journals private and unchanged, never
  apply one to another source, and reopen read-only plus run a full audit after
  every edit or rollback attempt. Physical edits repeat identity, offline,
  unmounted, and system/boot safety checks immediately before flushing sectors.
- Your `eid_root_key` (48 B) and `xRegistry.sys` (256 KiB) are **secrets**.
  The key is read locally and is not transmitted by the Toolkit. xRegistry is transmitted only when
  you explicitly use **Push xRegistry**, which sends it (and optional ATRAC data) over unencrypted FTP
  to the PS3 IP you enter; use that feature only on a trusted network. `inputs/` plus `gui_settings.json`
  are git-ignored. Never commit these secrets, attach them to issues, or share session folders containing them.
- The bundled migration engine (`PS3HDDTool CLI` v1.4.0) is SHA-256-verified
  before its first offline extraction. Keep the installation and `cli/` private;
  tampered extracted files or an explicit `--cli` path are not authenticated by
  that archive check.
- Session logs, Live Browser listings/previews/exports, and edit journals may contain
  file paths, account directory names, filenames, file contents, disk model/serial,
  image paths, and raw filesystem metadata. Exported saves or licences can also be
  console- or account-sensitive. Review all of these before sharing publicly; never
  publish a raw disk image, key, registry, or unreviewed session/journal folder.
- Screenshots for public documentation must use non-secret staging paths and be
  visually reviewed for local paths, disk identifiers, account names, and file data.

## Supported versions

Only the latest release on `main` is supported. Older tags will not receive
security fixes.
