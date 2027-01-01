# PS3 Drive Migrator Toolkit

<img src="wpf/Assets/app.png" alt="PS3 Drive Migrator Toolkit icon" width="72">

> **Unofficial community tool. Not affiliated with, endorsed by, or certified by Sony Interactive Entertainment. “PS3” and “PlayStation” are trademarks of their respective owners; they are used here only nominatively to describe compatibility. Use at your own risk — see [Safety](#safety-rollback--recovery) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).**

A **Windows 11** tool that migrates a PlayStation 3 internal drive to a larger target drive
(1 TB, 2 TB, ...), **designed to preserve** saves, trophies, licences, installed
games, homebrew, ROMs, ISOs, and settings while making the **full capacity** of the new
drive usable. No Linux, no BSD VM, no Backup Utility restore dance. Preservation and verification
are limited by the tested configurations and risks documented below; always keep an independent raw backup.

It's a guided wrapper around the verified
[PS3HDDTool migration engine](https://github.com/Buyukcaglar/PS3HDDTool) plus its own
PS3 crypto / partition-table detection so it can auto-detect the console and drive
layout for you.

## What it can do

- Guide PS3 HDD/SSD migration with preflight checks, progress, verification, and journal recovery.
- Prepare a larger target without the capacity limit of a raw clone.
- Create resumable raw or decrypted full-disk backups, and decrypt an existing raw image offline.
- Browse, preview, and export PS3 files; opt in to bounded, journaled live edits with undo support.
- Run read-only filesystem audits before returning a migrated or edited drive to the console.

![Sanitized demonstration of the PS3 Drive Migrator Toolkit migration workspace](docs/images/migration-overview.png)

*Sanitized demonstration view with synthetic drive details—no local paths, console keys, disk serials, or session data.*

> Status: NAND (fat CECHA/B/C/E) path validated on a real console & drive set;
> NOR/Slim (XTS-128) is supported by the same code paths (synthetic-tested upstream).

---

## Why not just clone the drive?

A raw clone copies the old partition table and UFS2 superblock, so the PS3 still
only sees the **old** capacity (the filesystem never grows by itself). This tool
instead has the PS3 format the new target drive at full size, then performs a **verified,
journaled, file-system-level migration** of the old `USERDATA` (`/dev_hdd0`) tree
into it. The migration engine is designed to copy and verify every file, inode attribute, hard link,
sparse layout and xattr while the destination keeps its full-size geometry.

---

## Features

- **Auto-detection** of PS3 drives: NAND (CBC-192 + bswap16) and NOR/Slim (XTS-128 + bswap16)
- Derives the HDD keys in memory from your 48-byte `eid_root_key` (never stored/logged)
- Decrypts and parses the PS3 partition table to find `USERDATA` automatically
- Verifies the source UFS2 filesystem and that the destination SSD is PS3-prepared
- Handles the **shared USB-bridge serial number** case (drives in the same dock)
- Takes both drives offline, builds `request.json`, runs **plan → copy → optional verify**
- Streams live progress (phase, %, nodes) from the migration engine
- Automatic **rollback** on failure + `recover` / `status` commands for the journal
- Resume paused destination verification from the durable journal with fresh logs and cancellation
  controls; exit 131 means **incomplete**, never successful migration or ordinary cancellation
- `push-registry` helper: FTP-restores `xRegistry.sys` (accounts) on NOR consoles
- `capture`: raw disk-to-image backup helper; optional on-the-fly decryption (`--decrypt --key ...`)
- `decrypt-image`: decrypt a previously captured raw image later (once keys are available)
  to a plaintext image, offline (no admin/disk needed)
- **Live Browser:** native UFS2 directory tree and file listing, bounded text/hex and rendered
  PNG/JPEG/BMP/GIF previews, streamed SHA-256 file export, and recursive folder export with a
  versioned hash manifest from backup images or physical PS3 disks. Browsing is read-only by
  default; separately opt-in editing supports bounded rename, overwrite, atomic multi-file batches,
  recursive folder imports, and file/recursive-folder deletion with source-bound undo journals and
  verified rollback.

---

## Requirements

**Console**
- PS3 that can run **full CFW** (not HEN-only): fat CECHA–Q, Slim 20xx/21xx, or 25xx with factory FW ≤ 3.56.
  *(Only CFW can dump the ERK — PS3HEN cannot.)*
- The original internal HDD (source) and a new 2.5" SATA SSD/HDD **≥ old drive capacity** (1 TB / 2 TB fine).

**PC**
- **Windows 10/11 x64**, Python **3.10+** (`python` on PATH)
- `python -m pip install -r requirements.txt` (installs `cryptography`)
- **Administrator** rights (UAC) for physical-disk access; image browsing, preview, export,
  and synthetic-image editing do not require elevation
- One drive at a time is supported: capture the source PS3 HDD to a raw image, safely disconnect it,
  then connect the destination SSD and migrate from that image. Simultaneous connection is optional
  (direct SATA ideal; USB dock works — identical bridge serials are OK)
- ~2 GB free host space for migration journal/logs, plus space for exported files, Live Browser
  edit journals, and the old-drive size if capturing a source image
- PS3HDDTool CLI v1.4.0 and its corresponding source are bundled (offline use; SHA-256 verified before extraction; no .NET install needed)

## Backup checklist (do this BEFORE removing the old drive)

**Required for this tool**

| Item | Size | How to get it |
|---|---|---|
| `eid_root_key` | 48 bytes | On **CFW**: XMB → Network → Custom Firmware Tools → Dump Tools → **Dump ERK** → save as `inputs/eid_root_key`. *(PS3HEN cannot dump the ERK.)* |
| `xRegistry.sys` | 262,144 bytes | Copy `/dev_flash2/etc/xRegistry.sys` (FTP / file manager) → `inputs/xRegistry.sys`. Needed to match console state (mandatory for NOR, recommended for NAND) |

**Recommended (not required by the tool, useful for recovery / licences)**
- `/dev_flash2/etc/backup/xRegistry.sys` and `/dev_flash2/etc/activation/atrac` (1 byte)
- `idps.bin`, `psid.bin` (CFW Tools → Dump Tools)
- `/dev_hdd0/exdata/*.rap` and `/dev_hdd0/home/<user>/exdata/` (`act.dat` + `.rif` licences)
- a full NOR/NAND flash dump
- a **Backup Utility** backup on a FAT32 USB (sync trophies to PSN separately first)

Put the required files in `inputs/` (git-ignored). **The ERK cannot be recovered later** from a dead
console or a flash dump — dump it while CFW is running.

**No ERK? (qCFW/BadWDSD)** You can pass a **pre-derived HDD key** as `--key` instead:
- **24-byte ATA key** (NAND / CBC-192) or **32-byte data+tweak key** (NOR / XTS-128) — dumped by
  qCFW (CFW Tools → Dump Tools → Dump HDD Key qCFW)
- The tool auto-detects the key type by file size: 48 = ERK, 24 = NAND derived, 32 = NOR derived.
- `xRegistry.sys` is still required (copy from `/dev_flash2/etc/xRegistry.sys`).
- *(PS3HEN itself can neither dump the ERK nor read these keys — HEN-only consoles must use
  the PS3's own format + Backup Utility restore instead.)*

**Destination:** either let the PS3 format the new drive once, or run `prepare-dest` on the PC (see below).

---

## Quick start (easiest)

**Windows GUI (recommended):** double-click **`setup.bat`** once — it finds/installs
Python + `cryptography`, runs the crypto self-test, then launches the app. Or, if you
already have Python 3.10+:

```
python -m pip install -r requirements.txt
python ps3_drive_migrator.py selftest
```

**Native WPF app:** `wpf\publish\PS3DriveMigratorToolkit.exe` (self-contained build, no
Python install needed for the UI itself; the disk work still calls the Python CLI
underneath, so Python + `cryptography` are still required for operations).
The legacy Tkinter launcher is `run_gui.cmd` → `gui.pyw`.

```
python -m pip install -r requirements.txt
python ps3_drive_migrator.py selftest
python ps3_drive_migrator.py info --key inputs\eid_root_key
python ps3_drive_migrator.py migrate --key inputs\eid_root_key --registry inputs\xRegistry.sys
```

The example above uses the same `xRegistry.sys` for source and target, which is correct for
NAND consoles (xRegistry lives in console flash, unaffected by the HDD swap).

Typical layout:

```
PS3DriveMigrator/
  setup.bat                   (one-click: Python + deps + selftest + launch)
  ps3_drive_migrator.py
  preboot_audit.py
  live_browser.py             (Live Browser JSON CLI: browse/preview/export/edit/rollback)
  ufs2.py                     (shared read-only UFS2 transport)
  ufs2_edit.py                (bounded journaled UFS2 editor)
  pc_format_test.py
  gui.pyw                     (legacy Tkinter GUI launcher)
  gui_core.py                 (GUI logic: settings, commands, NDJSON progress)
  wpf/                        (native WPF app source + Assets\app.ico/app.png logo)
    publish/                  (built Toolkit exe; git-ignored build output)
  run.bat                     (CLI launcher)
  run_gui.cmd                 (legacy Tkinter launcher, pythonw, self-elevates)
  requirements.txt
  THIRD_PARTY_NOTICES.md
  SECURITY.md
  PRIVACY.md                   (network behavior and sensitive-data handling)
  SIGNING.md                   (Authenticode release-signing workflow)
  RELEASE.md                   (public source/binary release checklist)
  inputs/
    eid_root_key            (48 bytes)
    xRegistry_source.sys    (256 KiB, from old state)
    xRegistry_target.sys    (256 KiB, from new state; can be same file on NAND)
    atrac.bin               (optional, 1-byte activation flag)
```

For the migrate step the tool looks in `inputs/`, the script folder, the current folder and
the `--key` / `--registry*` arguments.

---

## GUI launcher

**Preferred: the native WPF app** — `wpf\publish\PS3DriveMigratorToolkit.exe`
(double-click; self-elevates with one UAC prompt; maximized on open with the
Toolkit HDD logo in the header, title bar, taskbar and Start Menu). The legacy
Tkinter launcher (`run_gui.cmd` → `gui.pyw`) is kept as a fallback for the core
migration/backup workflows; the native Live Browser is WPF-only. Both are tabbed
utilities with live validation badges, system-disk
guards, confirmations for every destructive action, real NDJSON progress, a
graceful Cancel (engine rollback), session history, and **Browse… / Auto-detect**
path pickers in Settings (Auto re-detects `inputs\` + `sessions\` inside the repo).

- **Migrate tab:** source selector (**backup image** or **live physical PS3 disk**),
  `eid_root_key` / derived key, `xRegistry.sys` and crypto (`auto` / `nand` / `nor`) with
  live validation badges; target disk picker with capacity, bus, serial, PS3 layout and
  **system/boot disk warnings**; source-vs-target size and same-disk guards; options
  (`Verify after copy`, `Pre-boot filesystem audit`, `Overwrite (--force)`); action buttons
  **Format + Migrate SSD**, **Format only**, **Migrate only**, **Audit FS only** and
  **Recover journal...**, with an explicit destructive-operation confirmation dialog. Verification
  stays enabled by default; disabling it shows a persistent warning and requires an extra confirmation
  because a finished copy without final verification is **unverified**.
- **Backup tab:** source disk picker, output image path with estimated size / free-space /
  resume check, **Backup raw (encrypted)** and **Backup decrypted**, plus offline
  **Decrypt existing image...** (`decrypt-image`).
- **Live Browser tab:** opens an image or physical PS3 disk **read-only**, with a directory
  tree, file list, bounded preview, and no-clobber export. Live edit is separately enabled
  and individually confirmed; it provides same-directory rename, non-growing regular-file
  overwrite, atomic multi-file upload, recursive folder import, file/recursive-folder deletion, and
  journal-based undo. See [Live Browser](#live-browser).
- **Tools & Sessions tab:** journal `status`/`resume verification`/`recover` browser, `selftest`, `info`,
  `push-registry`, environment checklist (admin, Python, `cryptography`, engine CLI),
  and a **session history** list with Open folder / View progress / Load journal actions.
- **Progress & log:** real numeric progress from the migration engine's NDJSON event
  stream (phase label, bytes/nodes, rate, phase ETA, approximate overall percentage —
  engine percentages are phase-local, so the overall bar is a weighted estimate),
  step progress for format/audit/capture/decrypt, a **Cancel** button (graceful engine
  rollback via `cancel.flag` first, second click terminates a stuck step), plus
  Copy log / Save log / Open session folder.

It runs the same `ps3_drive_migrator.py` / `preboot_audit.py` steps as the CLI and writes
each session under a GUID-suffixed `<session base>/gui-YYYYMMDD-HHMMSS-…/` directory
(`session.json`, `run.log`, migration NDJSON logs, `prepare.log`, `preboot_audit.txt`).
The WPF default session base is `%LOCALAPPDATA%\PS3DriveMigrator\sessions`; an existing custom
base is honored. Settings are remembered in `gui_settings.json` (git-ignored). Defaults can be
overridden with `PS3_SOURCE_IMAGE`, `PS3_SESSION_BASE`, `PS3_KEY_FILE` and `PS3_REGISTRY_FILE`.

---

## Live Browser

The **Live Browser** reads the PS3 `USERDATA` UFS2 filesystem directly through the toolkit's
crypto backend. It works with a raw full-disk backup image or a physical PS3 disk and uses the
key and crypto selection on the Migrate tab. Image browsing needs no Administrator rights;
raw physical-disk access does.

### Read-only browse, preview, and export

1. Keep **Backup image** selected, choose the raw image, and click **Open read-only**. For a
   physical source, run as Administrator, choose **Physical PS3 disk**, select the exact disk,
   and open it read-only. Never initialize the disk in Windows. **Audit FS** on this tab runs the
   same read-only filesystem audit on the selected physical disk without changing the Migrate source.
2. Navigate the directory tree and file list. **Preview** reads at most 64 KiB from the selected
   regular file and displays printable UTF-8 as text or other data as hex. For PNG, JPEG, BMP, and
   GIF candidates, WPF first requests a complete rendered preview capped at 16 MiB compressed,
   16,384 pixels per axis, and 64 Mi decoded pixels, including every animated GIF frame. WPF fits
   the decode within 1200×900 without upscaling or distorting aspect ratio; oversized, malformed,
   or unsupported images fall back to the bounded text/hex view.
3. **Export** copies a regular file to a new host filename, or a selected directory to one new host
   directory. File export is streamed, checks free space, refuses to overwrite either an existing
   output or the source image, fsyncs the temporary file, atomically finalizes it without clobbering
   another file, and reports its SHA-256. Recursive export preflights the complete tree, preserves
   nested and empty directories, streams and hashes every regular file, and publishes the directory
   by no-clobber rename only after all content and its versioned SHA-256 manifest are durable.
   WPF cancellation uses a fresh marker and pre-creates a unique empty sibling staging path before
   launch. On Windows, direct CLI staging is created atomically with an owned NT directory handle;
   failure/interruption cleanup compares that root identity and locks each descendant handle before
   deletion; reparse-point children are removed as links without traversing their targets.
   Non-Windows failure cleanup conservatively leaves staging for manual review. WPF
   retains the original root identity and uses handle-bound, reparse-point-aware descendant cleanup
   after forced process-tree cancellation, without deleting a successfully published output.
   Sparse regions become exact zero-filled bytes. Cycles/shared directories, special inodes, sibling
   output-name collisions, and depth over 256 are rejected instead of partially published.

Read-only list, preview, and export open the source with read-only OS file modes and do not enable
the UFS2 write path. Exported saves, licences, account data, filenames, and logs can be sensitive;
review them before sharing.

The JSON CLI used by the GUI is also available for automation:

```powershell
# Root listing (inode 2)
python live_browser.py list --image source.img --key inputs\eid_root_key --dir-ino 2

# Bounded regular-file preview; data is returned as base64 and optional UTF-8 text
python live_browser.py preview --image source.img --key inputs\eid_root_key --ino 4 --length 4096

# Bounded rendered image preview (base64 plus validated dimensions/MIME)
python live_browser.py preview-image --image source.img --key inputs\eid_root_key --ino 4

# Export to a new path; existing outputs are never overwritten
python live_browser.py export --image source.img --key inputs\eid_root_key --ino 4 --out exported.txt

# Recursively export to one NEW directory with a SHA-256 manifest
python live_browser.py export-dir --image source.img --key inputs\eid_root_key --dir-ino 8 --out exported-folder
```

Use `python live_browser.py <command> --help` for all arguments. Physical sources use `--disk N`
instead of `--image FILE`; edit and rollback operations on physical disks additionally require the
exact `--expect-model`, `--expect-serial`, and `--expect-size` identity values shown by the GUI.

### Bounded live editing — can corrupt the filesystem

**Read-only is the default and the recommended mode.** Live edit is not a general-purpose UFS2
writer. It supports only:

- renaming an existing entry within the same directory;
- overwriting a regular file without growing its block allocation (input is capped at 64 MiB;
  shrinking is allowed);
- streaming one new regular file or an atomic batch of new regular files, with each file limited to
  **68,753,227,776 bytes** (about **64.03 GiB**), using direct, single-indirect, or double-indirect
  UFS2 blocks; and
- importing a host folder as one new directory, recursively preserving its regular files,
  subdirectories, and empty directories. Host symlinks, junctions/reparse points, hard-link identity,
  ACLs, and special files are not imported; symlinks/reparse points and special files are rejected
  rather than silently followed or flattened. Files use mode `0644` and directories use `0755`; and
- deleting one regular file or recursively deleting a selected directory tree, including empty and
  nested directories, as one atomic operation. Regular files with `nlink != 1`, special entries,
  directory cycles/shared storage, nesting beyond 256 levels, and triple-indirect deletion layouts
  are refused during preflight rather than modified speculatively.

Every batch, folder tree, or deletion uses one shared allocation plan, journal, verification, and rollback unit.
All destination names must be new; folder import never merges or overwrites an existing directory.
Initialized free inode slots and sufficient aggregate space must be available, and the editor never
grows `cg_initediblk`. New directories are pre-sized where possible. Existing-parent growth is limited
to allocated logical tails, contiguous same-block fragment tails, and new direct blocks. Relocation,
noncontiguous tail growth, and growth of an existing indirect directory are cleanly refused during
preflight. Recursive scan depth is limited to 256 directories.

Uploads hash every complete input, stream regular-file contents in bounded chunks, verify every
uploaded SHA-256, and require host journal space for the allocated data and metadata sectors—
approximately the total upload size plus filesystem overhead. Deletion journals likewise back up all
deleted data and affected metadata before mutation, so recursive deletion needs approximately the
selected tree's content size plus metadata overhead. These operations can therefore take substantial
time and temporary disk space. A PKG is only **staged** by copying it; it is not installed by Live
Browser. ISOs and ROMs are likewise only copied. Use the console's package manager or backup manager
afterwards as appropriate.

The editor does **not** support moving entries, growing an existing file, arbitrary existing-directory
relocation, triple-indirect uploads, symlink/hard-link creation, or general permission/xattr editing.
The GUI requires the typed word `EDIT`, acknowledgement of a current raw backup, a corruption warning,
and a separate confirmation for every operation. Test the workflow on a disposable image first. After
uploading or deleting, run a full read-only filesystem audit before returning the disk to the console;
content hashes and allocation checks alone do not establish overall filesystem health.

Each edit creates a host-side JSONL journal plus a binary backup of every sector to be changed.
The journal is bound to the source identity, encrypted partition-sector hash, and UFS geometry;
image identity includes path, size, and file identity, while physical identity includes exact model,
serial, and capacity. Backup blobs are hash-checked and fsynced before mutation. Verification follows
the write, and every edit or rollback attempt invalidates the browser state: reopen the source
read-only before doing anything else.

For physical edits, the backend requires Administrator rights and rechecks exact model, serial,
capacity, offline state, lack of Windows-mounted letters/partitions, and non-system/non-boot status.
Those checks run when editing opens and again immediately before the first physical-sector flush.
If any check fails, the operation stops rather than guessing a disk.

### Live-edit undo and manual recovery

Keep the source unchanged and keep the journal directory. A journal is an undo record for specific
sectors, **not** a substitute for a current raw backup. **Undo last edit** rolls back only the latest
unrolled mutation in the selected journal. To recover manually from a backup image:

```powershell
python live_browser.py rollback --image source.img --key inputs\eid_root_key `
  --confirm EDIT --backup-confirmed --journal path\to\edit-YYYYMMDD-HHMMSS-PID-id.jsonl
```

For a physical source, use `--disk N` and the same exact `--expect-model`, `--expect-serial`, and
`--expect-size` values required for the original edit. Run elevated, with that disk still offline and
unmounted. Rollback validates the journal's source binding and backup hashes, restores the sectors,
flushes them, and reads them back for verification. If several independent operation journals must be
undone, use them in reverse chronological order; never apply a journal to a different source.

After **any** edit, rollback, interrupted write, or failed rollback, stop using cached browser state.
Reopen read-only and run a full pre-boot audit before returning the disk to the console:

```powershell
python preboot_audit.py --image source.img --key inputs\eid_root_key --out post-edit-audit.txt
```

Do not keep writing after a failed verification or audit. Preserve the logs and journal, and restore
from the raw backup if exact recovery cannot be confirmed.

---

## Step-by-step

### 0) On your PS3: what to dump / back up first (CFW vs HEN)

You need the **48-byte `eid_root_key` (ERK)** — it is the root of the console's HDD
encryption and cannot be recovered later from a dead console or from a flash dump.

| Console jailbreak | Can dump ERK? | What to do |
|---|---|---|
| **CFW** (Evilnat, Rebug, Ferrox — fat CECHA–Q, Slim 20xx/21xx, some 25xx ≤ 3.56) | ✅ **Yes** | Dump the ERK (step 1 below). This is what this tool needs. |
| **qCFW** (BadWDSD modchip on 25xx/3xxx/4xxx) | ⚠️ No ERK, but CFW Tools can dump **ATA / ENCDEC** keys | PS3HDDTool CLI takes pre-derived keys (`KeyKind: derived`); this wrapper currently expects `eid_root_key` |
| **PS3HEN** (HFW 4.8x–4.93 on 25xx/3xxx/SuperSlim, or OFW 4.80–4.82) | ❌ **No** — HEN has no lv1/metldr access | Without a saved ERK you can still try the **Frameshift lv1 route**: run the `PS3HENKeyDump` homebrew (runs Frameshift if needed, dumps RAM/LV1/SPE/ENCDEC to USB) and scan the dumps with `find-key` to recover the derived ATA/ENCDEC key — or use Backup Utility restore |

**Dump these while the console is on CFW — BEFORE removing the drive:**

1. **EID Root Key (ERK)** — REQUIRED for this tool:
   XMB → Network → **Custom Firmware Tools** → **Dump Tools** → **Dump ERK**
   → writes `eid_root_key` (48 bytes) to USB root (or `/dev_hdd0/tmp/`).
   Copy to your PC as `inputs/eid_root_key`.
2. **xRegistry.sys** (accounts/settings, 256 KiB) — needed to match console state
   (mandatory for NOR/Slim, recommended for NAND):
   `/dev_flash2/etc/xRegistry.sys` → `inputs/xRegistry.sys`
   (also save `/dev_flash2/etc/backup/xRegistry.sys`; for NOR save
   `/dev_flash2/etc/activation/atrac` → `inputs/atrac.bin`)
3. Optional but smart backups (not required by this tool):
   - `idps.bin`, `psid.bin` (CFW Tools → Dump Tools)
   - `/dev_hdd0/exdata/*.rap` + `/dev_hdd0/home/<user>/exdata/` (act.dat + .rif licences)
   - NOR/NAND flash dump (brick insurance)
   - a full **Backup Utility** backup on FAT32 USB

> **PS3HEN users:** HEN cannot dump the ERK, so this tool cannot decrypt your drive.
> (qCFW users can dump ATA/ENCDEC keys from CFW Tools instead — ask if you need a
> derived-key mode added.)

### 1) Prepare the NEW SSD in the PS3 (creates the full-capacity layout + CFW)
> Do **not** initialize/format the new SSD in Windows.

1. Power off, swap the old HDD for the new SSD (keep the old HDD untouched!).
2. USB stick (FAT32, MBR) with your **Evilnat CFW PUP** at:
   `PS3/UPDATE/PS3UPDAT.PUP`
3. Boot the PS3 → accept the format prompt → it formats the SSD at full capacity and
   installs the CFW. Finish setup (language, date/time, network, a temporary user).
4. Install **webMAN MOD** (`webMAN_MOD_1.47.50_Installer.pkg` from USB) – hold **L1**
   through the reboot for the full edition. Needed for FTP.
5. **NOR/Slim only:** restore the old `xRegistry` on the new drive, then reboot:
   ```
   python ps3_drive_migrator.py push-registry --ip 192.168.1.50 --file inputs\xRegistry.sys --atrac inputs\atrac.bin
   ```
   (NAND consoles: skip — xRegistry is in NAND flash and stays put.)
6. Power off the PS3 and remove the SSD.

### 2) Connect both drives to the PC
- Old HDD = **source**, new SSD = **destination**.
- Direct SATA ports are ideal; a USB dock/duplicator that presents both drives also works.
- **Do not initialize, format or repartition either drive in Windows.**
- Run in an **Administrator** terminal (or use `run.bat`; the tool self-elevates).

### 3) Detect & verify
```
python ps3_drive_migrator.py info --key inputs\eid_root_key
```
You should see something like:
```
Disk  Bus  Size        Model                Serial        Status
   2  USB  80.03 GB    TOSHIBA MK8052GSX    <serial>      PS3 NAND (cbc192-bswap16) USERDATA@sec 524320
   3  USB  1000.20 GB  PNY 1TB SATA SSD     <serial>      PS3 NAND (cbc192-bswap16) USERDATA@sec 524320
```
(The tool only uses serial+size as device identity, so identical dock serials are fine as
long as the capacities differ — as they do here.)

### 4) Migrate
```
python ps3_drive_migrator.py migrate --key inputs\eid_root_key --registry inputs\xRegistry.sys --verify
```
What happens:
1. both disks are taken **offline** in Windows (`Set-Disk -IsOffline $true`);
2. `direct-plan` (read-only) validates geometry, free space, keys, registries → prints plan;
3. asks `YES` confirmation;
4. `direct-run` copies the tree with a metadata undo journal (rollback on error), verifies
   everything, commits clean markers;
5. optional `direct-verify` re-hashes both sides;
6. logs (`plan.ndjson`, `copy.ndjson`, `verify.ndjson`, `request.json`, `journal/`) are kept
   in the session folder for audit.

### 5) Finish
1. Shut down / safely remove the drives. Put the **new SSD** into the PS3 and boot.
2. Check accounts, saves, trophies, games and reported capacity (~1 TB).
3. Optional: reclaim the ~7% UFS reserve from the PS3 browser:
   `http://127.0.0.1/unlockhdd.ps3?enable` (webMAN) or the *PS3 Unlock HDD Space* app.
4. **Keep the old HDD untouched** until you are satisfied.

---

## Command reference

| Command | Description |
|---|---|
| `selftest` | Verify crypto code (XTS IEEE-1619 test vector, CBC roundtrip, PS3PT parser) |
| `list [--key FILE]` | List physical drives; with key also show model/crypto/layout |
| `info [--key FILE]` | Same as list, with detailed detection output |
| `migrate` | Full migration (see options below) |
| `find-key` | Scan HEN/LV1/RAM dumps for the console's derived ATA/ENCDEC key (NAND 24 B / NOR 32 B) — no ERK needed |
| `push-registry --ip IP --file FILE [--atrac FILE]` | Upload xRegistry (and atrac) to PS3 `/dev_flash2` over FTP |
| `capture --disk N --out FILE [--decrypt --key FILE --crypto auto|nand|nor]` | Backup a physical disk to an image. Without `--decrypt` it is a raw encrypted image (no key needed). With `--decrypt` it writes a plaintext image (key required; `auto` detects NAND/NOR, can decrypt while capturing). Resumable. |
| `decrypt-image --image RAW.img --out PLAIN.img --key FILE [--crypto auto|nand|nor] [--force]` | Decrypt an existing raw encrypted capture later (offline, no admin) when keys become available. Auto-detects NAND/NOR from sector 0 when `--crypto auto`. |
| `prepare-dest --dest N [--source M]` | Format a blank drive as a PS3 drive on the PC (partition table + fresh UFS2 + copy VFLASH/CACHE) — no PS3 needed |
| `status --journal DIR` | Show saved migration journal state (needs no disk/key) |
| `resume-verification --journal DIR --event-log NEW_LOG --cancel-file NEW_UNUSED_MARKER` | Revalidate saved endpoints/source hashes, restart full destination verification, and commit only after every check passes; no payload is recopied |
| `recover --journal DIR` | Roll back an interrupted migration (writes destination) |

### Live Browser CLI (`live_browser.py`)

| Command | Description |
|---|---|
| `list --image FILE --key FILE [--dir-ino N]` | Read-only JSON directory listing; `--disk N` selects a physical source |
| `preview --ino N [--offset N] [--length N]` | Read at most 64 KiB from a regular file; returns base64 plus optional printable UTF-8 |
| `preview-image --ino N` | Validate and return a complete bounded PNG/JPEG/BMP/GIF for rendered preview; invalid images remain available through text/hex preview |
| `export --ino N --out FILE` | Stream a regular file to a new, no-clobber host output and report SHA-256 |
| `export-dir --dir-ino N --out NEW_DIR [--cancel-file MARKER]` | Preflight and recursively export a complete tree, including empty folders and a versioned SHA-256 manifest; publish only on success and clean staging on cancellation/failure |
| `rename`, `overwrite`, `upload` | Bounded live edits; require `--confirm EDIT`, `--backup-confirmed`, `--journal-dir DIR`, operation-specific stale-object checks, and source identity checks |
| `rollback --journal FILE` | Restore and verify the latest unrolled mutation in one source-bound edit journal; also requires edit confirmation and backup acknowledgement |

Live-edit CLI details and physical identity arguments are documented under
[Live Browser](#live-browser) and in each subcommand's `--help`. These commands are separate from
migration-journal `status` / `recover`: a Live Browser edit journal must be recovered with
`live_browser.py rollback`, not `ps3_drive_migrator.py recover`.

### `migrate` options
```
--source N              source disk number (default: auto-detect PS3 disk)
--source-image FILE     use a raw full-disk image (e.g. made with `capture`) as the source
                        instead of a physical disk — recommended when the old drive/dock is flaky
--dest M                destination disk number (default: auto-detect)
--key FILE              eid_root_key (48 B) OR derived HDD key (24 B NAND / 32 B NOR) — auto-detected
--registry FILE         same xRegistry.sys for source and target (NAND default)
--registry-src FILE     source xRegistry.sys snapshot
--registry-dst FILE     target xRegistry.sys snapshot (if different -> ConsoleStateRestoreRequired)
--session DIR           session folder (default: sessions/<timestamp>)
--cli PATH              path to PS3HddTool.Migrate.exe (bundled copy extracted if absent)
--yes                   skip the confirmation prompt
--plan-only             stop after read-only plan
--verify                run direct-verify after a successful copy (default)
--no-verify             skip final direct-verify; the finished copy remains UNVERIFIED
--no-offline            don't call Set-Disk (you took disks offline manually)
--allow-console-state   continue even if ConsoleStateRestoreRequired is true
--source-recovery detached-directory   advanced orphan-recovery view
--target-recovery detached-directory   advanced (needs --target-preservation)
--target-preservation DIR              verified target preservation archive
```

Exit codes: 0 ok; 2 usage/destination not prepared; 3 console state unresolved; other = CLI error
(130 cancelled/rolled back, **131 verification paused and incomplete**, 4 recovery required,
5 integrity failure, 6 reporting failure — see `copy.ndjson`). After 131, keep the destination
offline and unchanged, retain the journal, and either resume full verification with fresh log/marker
paths or explicitly recover. Never edit `state.json` or treat the pause as a successful migration.

### `find-key` — HEN-only consoles (no ERK)

PS3HEN cannot dump the ERK, but with the **Frameshift** lv1 exploit (built into PS3HEN 3.6.1
open beta for 4.93, or the standalone Frameshift PKG on 4.82–4.93 HFW/OFW + HEN) HEN gets
lv1 peek/poke. The companion homebrew **`PS3HENKeyDump`** (see `..\PS3HENKeyDump`) dumps
physical RAM (256 MB), the lv1 window (16 MB), the SPE local-store windows and ENCDEC
registers to USB. `find-key` then looks for the derived **ATA key** (NAND, 24 bytes,
CBC-192) or **ATA/ENCDEC key** (NOR, 32 bytes, XTS data+tweak) in those dumps **without an
ERK**: it trial-decrypts disk sector 0 with every candidate window and checks the PS3
partition-table magic (`0face0ff` @0x14 / `deadface` @0x1C). If the key survives in the
dumps, a valid derived key file is produced and works everywhere `--key` is accepted.

**Tested (Evilnat CFW 4.93, phat CECHx NAND):** the dumper completed (`ALL DUMPS COMPLETE`)
and `find-key` confirmed the ERK-derived key decrypts the drive, but the derived key was
**not** found in the 256 MB RAM / 16 MB lv1 / SPE / ENCDEC dumps. PS3 derives the ATA key in
`lv1ldr` at boot and loads it into the ENCDEC chip; the ERK itself lives in metldr / the
isolated SPU local store (see `psdevwiki HDD_Encryption`: the key exists only in the
isolated SPU, not in XDR). On HEN-only consoles plan for the Backup Utility / qCFW route
unless a dump happens to catch key material.

```
python ps3_drive_migrator.py find-key --dump <dumps-folder> --image <source.img> --out inputs\derived_key.bin
python ps3_drive_migrator.py find-key --dump <dumps-folder> --disk 2 --out inputs\derived_key.bin      # admin, live drive
python ps3_drive_migrator.py find-key --dump <dumps-folder> --image ... --erk inputs\eid_root_key      # if you do have the ERK (exact search, instant)
```

Options: `--dump FILE|DIR` (repeatable), `--image FILE` / `--disk N` / `--ct-file FILE`
(encrypted sector 0 test vector), `--mode auto|nand|nor`, `--step N` (candidate alignment,
default 8), `--erk FILE` (exact-match derived keys), `--out FILE`, `--start/--end` byte range.
Scans large dumps in parallel (multiprocessing).

---

## How it works

- **NAND fat (CECHA/B/C/E):** AES-CBC-192 per 512-byte sector with zero IV, plus `bswap16`
  on the ciphertext. Keys derived from the 48-byte `eid_root_key`.
- **NOR / Slim:** AES-XTS-128 (data+tweak keys from the same ERK), `bswap16`, tweak = sector LBA.
- **Partition table:** decrypted sector 0; entries at `0x30` (VFLASH), `0xC0` (USERDATA),
  `0x150` (CACHE). USERDATA start is passed to the migration engine.
- **UFS2 check:** magic `0x19540119` at superblock offset `0x55C`.
- **Migration engine:** PS3HDDTool CLI v1.4.0 (`direct-plan` / `direct-run` / `direct-verify`):
  decrypts, copies the complete UFS2 tree into the destination's full-size filesystem,
  journaled rollback, full verification.

## Formatting the destination on the PC (no PS3 needed)

Normally the new SSD has to be PS3-formatted once (Evilnat PUP + format). This tool can
also **create the PS3 layout from scratch on Windows** (`prepare-dest`), so the destination
never has to go into the PS3 before the migration:

- writes the encrypted **PS3 partition table** (VFLASH / USERDATA / CACHE)
- writes a **fresh big-endian UFS2** USERDATA occupying the whole disk
  (block 16384, fragment 4096, 36992 inodes/group, 73900 fragments/group — Sony's
  `sys_fs_newfs` geometry) with a valid root inode/directory, bitmaps, summaries,
  backup superblocks, clean flag
- **raw-copies VFLASH** (256 MB, same LBA 8 — accounts/firmware state) and **CACHE**
  (~2 GB; raw for NAND, decrypt+re-encrypt for NOR because the XTS tweak uses the LBA)
  from the old PS3 drive
- encrypts every written sector with your console's derived keys

```
# with both drives connected (old PS3 HDD = source, blank SSD = dest)
python ps3_drive_migrator.py prepare-dest --dest 3 --source 2

# without the source connected (VFLASH/CACHE left zero for now; pass crypto explicitly)
python ps3_drive_migrator.py prepare-dest --dest 3 --crypto nand

# format a disk image instead (used by the tests)
python ps3_drive_migrator.py prepare-dest --image test.img --size-bytes 1280000000 --crypto nand
```

The generated filesystem was validated end-to-end against PS3HDDTool itself on test
images: `direct-plan` OK, `direct-run` OK (`Phase=complete`, exit 0), `direct-verify` OK.

**Important inode-table detail:** every CG advertises `cg_initediblk = 128` (the first
128 inode slots are "initialized" in UFS2). The PC formatter therefore zeroes those
128 inode slots in every CG before writing root inode 2. Without that, stale inodes left
on a previously used SSD by an older filesystem/install remain in the initialized slots;
the PS3's repair/fsck then adopts them as allocated orphan inodes, which can make the
first boot prompt for a filesystem repair. With the slots zeroed, the first console boot
is clean.

A one-shot end-to-end test driver is included:

```
pc_format_test.cmd          # self-elevates once (one UAC prompt)
  Step 1: prepare-dest (PC format of the SSD, with the inode-slot zeroing fix)
  Step 2: migrate 80GB backup image + verify
  Step 3: preboot_audit.py (full filesystem audit before the console boots)
```

`preboot_audit.py` scans every CG header/bitmap/cluster map, the CS summary table, checks
that no free inode slot inside `cg_initediblk` still has a non-zero mode, and walks the
whole tree (orphans, link counts, errors). A clean result is `PREBOOT AUDIT: PASS` with
orphans `[0, 1]`.

*Note:* if a `.cmd` window pauses with its title starting with `Select ...` (QuickEdit
selection mode), press **Enter** or **Space** in that window to resume. The script is
paused until then.

`pc_format_test.py` honors optional environment overrides for non-default setups:
`PS3_SOURCE_IMAGE`, `PS3_SESSION_BASE`, `PS3_KEY`, `PS3_REGISTRY`,
`PS3_TARGET_SERIAL`. Older probe / diagnostics / analysis scripts live in `dev/`.

Validated on a real NAND CECH phat console: PNY 1 TB SSD PC-formatted + migrated with
this build booted cleanly with no repair prompt.

Note: `prepare-dest` writes VFLASH/CACHE only when `--source` is given. If the old drive
was not connected during formatting, reconnect it and re-run
`prepare-dest --dest <d> --source <s> --force` to copy those two regions. For image
sources (`migrate --source-image old.img`), pass `--source-image` to `prepare-dest` too
so VFLASH/CACHE are copied from the image.


---

## Safety, rollback & recovery

> ⚠️ **This tool writes raw physical disks.** Formatting erases the target completely.
> Wrong-disk selection can destroy data. You are responsible for verifying the target
> (number, capacity, bus, serial) before confirming — disk numbers change after reconnects.

- **Hard format guards (GUI + CLI):** the destination is refused if it is the Windows
  system/boot disk, has mounted drive letters, contains Windows partitions, or is the
  same disk as the source. `prepare-dest` re-checks this in Python
  (`assert_disk_safe_to_format`) even with `--force`. The pre-boot audit is read-only.
- The **source is always opened read-only** by the engine.
- Destination writes are protected by a metadata undo journal; normal failures / Ctrl+C
  roll back automatically.
- If the process dies or rollback can't finish:
  1. keep the destination offline,
  2. do not reformat it,
  3. run `python ps3_drive_migrator.py recover --journal <session>\journal`
     (needs only the destination + journal; no key/registry/source).
- Never reuse a journal folder for a new attempt — use a new session folder.
- **Live Browser reads are non-mutating; Live Browser edits are raw writes.** Image and physical
  browsing, preview, and export stay read-only. Rename, overwrite, upload, and edit rollback can
  corrupt UFS2 if misused or interrupted; use a disposable image first and keep a current raw backup.
- Live-edit journals are bound to one source and geometry and contain hashed sector backups. Do not
  rename the source, substitute another image/disk, edit a backup blob, or reuse a journal after other
  writes. Recover these journals with `live_browser.py rollback`, then reopen read-only and run
  `preboot_audit.py`; see [Live-edit undo and manual recovery](#live-edit-undo-and-manual-recovery).
- Physical Live Browser edits require elevation, exact model/serial/capacity, and an offline,
  unmounted, non-system/non-boot disk. Identity and Windows safety are checked again immediately
  before writes. A failed or interrupted rollback is still a write attempt: stop, preserve the
  journal/logs, and do not continue editing stale browser state.
- Keep your own Backup Utility backup / old HDD as the ultimate fallback.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `CreateFile failed ... (Administrator required?)` | Run from an Administrator terminal; run `run.bat` and accept UAC |
| Destination "not PS3-prepared" | Do the PS3 format step (Evilnat PUP) first — see Step 1 |
| `PLAN FAILED` / geometry errors | Check `plan.ndjson`; verify you picked the right disks (`info`) |
| `ConsoleStateRestoreRequired` | NOR: run `push-registry` then reboot the PS3 and take a fresh `xRegistry_target.sys`. NAND: use the same snapshot for both |
| GUI shows `NOT ADMIN` / empty disk list | Run `run_gui.cmd` and accept UAC, or launch from an elevated terminal; without admin the GUI only shows a limited disk preview |
| GUI progress pauses at 99% during verify | Wait for the terminal `result` event and exit code 0; copy-tree 100% alone does not mean completion |
| `Identities must differ` / same drive | Use different disks; serial+size must differ |
| USB dock gives same serial | Fine — identity includes size; don't pass `--no-offline` |
| After boot a PSN game asks for activation | PSN → Account Management → System Activation → Game (act.dat/.rif are migrated) |
| Free space looks ~7% smaller | Run `http://127.0.0.1/unlockhdd.ps3?enable` from the PS3 browser (or PS3 Unlock HDD Space) |
| Copy fails at the end | Keep logs; run `status`, then `recover` if needed; don't use the drive until verified |
| Live Browser edit buttons are disabled | Open the source read-only, click **Live edit...**, type `EDIT`, acknowledge the raw backup and corruption risk, then confirm the individual operation |
| Live edit says the object/input changed | Reopen read-only and reselect the file; stale inode/size/ctime or changed input is intentionally refused |
| Live edit or rollback failed | Stop writing, preserve the journal/logs, reopen read-only, and run a full audit; use `live_browser.py rollback` only with the matching source-bound journal |
| Export says the output exists | Choose a new filename; export deliberately never overwrites an existing output or `.part` file |

---

## Contributor verification and build

Run these commands from the repository root. The suites generate a deterministic disposable test key;
they do not require or read your console's `inputs/eid_root_key`.
The editor suites create and format disposable sparse NAND images, write test journals/audits
under `dev/` and logs under `sessions/`, and never open or write a physical disk. Allow enough host
space and time; do not substitute a real disk path.

```bat
run.bat selftest
python dev\test_editor.py
python dev\test_live_browser.py
python dev\test_live_browser_large_upload.py
python dev\test_live_browser_tree_upload.py
python dev\test_live_browser_delete.py
python -m unittest -v dev.test_ufs2_security
python dev\test_preboot_audit.py
python -m unittest -v dev.test_release_safety_core
python -m unittest -v dev.test_release_safety_live_identity
```

The tests cover synthetic upload/rename/overwrite/rollback, fragment-tail preservation, streamed
single/double-indirect boundaries, multiple second-level indirect blocks, cross-cylinder-group
allocation, atomic multi-file batches, recursive folder trees and directory boundaries, source-change
fault injection, regular-file/recursive-folder deletion, directory-record coalescing, sparse files,
full-tree export/hash verification, automatic/manual rollback, read-only source timestamps, and full
post-edit/post-rollback audits. They do not prove every journal-tamper/export-race case, interactive
WPF edit confirmations, host symlink/reparse-point rejection on every Windows configuration, or
large/batch/folder uploads and deletions on physical media. Those require separate focused tests;
never use a mounted, system, or boot disk for experimentation.

### Maintainer hardware validation

On 2026-12-30, an explicitly authorized 80 GB OEM Toshiba NAND disk passed the focused physical
validation sequence:

- exact model/serial/capacity and offline/unmounted/non-system/non-boot guards;
- read-only listing, preview, export, large-file range reads, and rejection of accidental writes;
- upload/readback, same-directory rename, non-growing overwrite, and verified rollback of all
  three operations, with the final directory listing identical to its initial state;
- a post-edit audit identical to the pre-existing known-dirty baseline except elapsed timings;
- full PC format, clean fresh-format audit, image migration, internal destination verification,
  and an independent `direct-verify` pass;
- a clean final audit (zero stale inodes, orphans, link-count mismatches, summary mismatches, or
  walk errors), plus final path/type, metadata, small-file content, large-file sample, CLI
  preview/export, and image-timestamp checks against the source image.

File-level migration allocates new inode numbers, so final comparisons resolve files by path
rather than requiring inode equality. After the PC-side validation, the user subsequently
reported that this Toshiba disk booted successfully in the PS3 without errors, successfully
launched games, and retained working save data. Account behavior was not separately validated.
These results do not imply validation of every drive or console configuration.

Build the canonical self-contained Windows x64 WPF app with the .NET 10 LTS SDK:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File wpf\Build-Release.ps1
```

The complete UI/backend staging directory is then `wpf\release\PS3DriveMigratorToolkit`. Self-contained refers to .NET only:
Python 3.10+ and `cryptography` remain required for backend operations.

---

## Credits & License

Full attribution inventory: [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md). Highlights:

- **AI coding assistance:** the maintainer confirms that DeepSeek Pro and Kimi K3.1 Pro assisted with coding and that PS3HDDTool covered work was supplied to those tools as implementation input. This disclosure identifies AI-generated/assisted content; it does not imply provider endorsement or replace third-party license obligations.
- **Derivative project code:** the affected maintained implementation, test, build, launch, and UI files carry **`BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0`** SPDX headers. Under Winter clause 0, using PS3HDDTool as AI input makes the affected output derivative, not independent clean-room MIT code. The full upstream copyright, conditions, and disclaimers are retained in [`licenses/PS3HDDTool/`](licenses/PS3HDDTool/), and this source repository provides the corresponding source and build/install helpers. Unrelated documentation remains MIT where stated — see [`LICENSE`](LICENSE).
- **Artwork:** the console/drive logo was generated with Google Gemini Nano Banana and is procedurally recreated by `wpf/Assets/generate_logo.py`; it contains no Sony/PlayStation marks. No human authorship or exclusive generated-artwork rights are claimed. See the asset notice and applicable Google service terms.
- **PS3HDDTool migration engine** (bundled offline, SHA-256-verified before extraction): Onur Büyükçağlar (`Buyukcaglar/PS3HDDTool`), derived from Pheeeeenom/PS3HDDTool (Mena/PhenomMod/Pheeeeenom) — **BSD-3-Clause AND Winter's Weak Copyleft Addendum v1.3.0**. The exact v1.4.0 CLI and corresponding source archives are under [`vendor/PS3HDDTool/`](vendor/PS3HDDTool/). Complete upstream legal files are retained in [`licenses/PS3HDDTool/`](licenses/PS3HDDTool/), and dependency licenses ship inside the CLI ZIP; retain all of them with any redistribution.
- **`cryptography`** (Apache-2.0 OR BSD-3-Clause) and **Python/Tkinter** (PSF): user-installed. **.NET/WPF** (MIT, Microsoft): bundled only in self-contained builds and inside the self-contained PS3HDDTool CLI, with their respective notices.
- Public PS3 key-derivation lineage: einsteinx2 *PS3-Reclaim-HDD-Space* (Unlicense), Berion’s keygen script, psdevwiki. These references and compatibility testing do not replace the PS3HDDTool combined-license obligations for the derivative implementation.
- **Not affiliated with, endorsed by, or certified by Sony Interactive Entertainment.** “PS3” / “PlayStation” are trademarks of their respective owners, used nominatively only.

**Use at your own risk.** Keep independent backups of your original HDD and `eid_root_key` / `xRegistry.sys`; always verify the drive boots before deleting anything. See [`SECURITY.md`](SECURITY.md) for reporting issues and key-handling guidance.
