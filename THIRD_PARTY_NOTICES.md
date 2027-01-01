# SPDX-License-Identifier: MIT
# Third-party notices for PS3 Drive Migrator Toolkit

This file documents third-party projects and dependencies used by this toolkit,
their verified licences, and attribution requirements. **No console keys,
xRegistry dumps, Sony firmware, game content, or disk images are distributed
in this repository.** The exact PS3HDDTool CLI and corresponding source archives
are redistributed under `vendor/PS3HDDTool/` with their required notices.

> **Unofficial community tool. Not affiliated with, endorsed by, or certified
> by Sony Interactive Entertainment.** “PS3”, “PlayStation” and related names
> are trademarks of their respective owners and are used here only nominatively
> to describe compatibility. The Toolkit logo depicts a generic home console
> and hard drive; it contains no Sony/PlayStation marks or imported third-party artwork.

## 1. Project code — combined derivative terms; documentation under MIT

The maintainer confirms that **PS3HDDTool covered work was supplied to DeepSeek
Pro and Kimi K3.1 Pro as implementation input**. Under Winter clause 0, the
affected AI-assisted output is a Derivative Work, not independent clean-room MIT
code. The maintained implementation, synthetic/mocked tests, build and launch
scripts, and WPF/Tkinter UI files therefore carry per-file
`BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0` SPDX identifiers. The complete
upstream copyright, BSD/WNT conditions, attribution, and disclaimers are retained
under `licenses/PS3HDDTool/`; see also `LICENSE`. The public source repository,
including its tests and build/install helpers, provides the Corresponding Covered
Source Material at no additional charge and without unreasonable barriers.
Unrelated documentation and the procedural asset-recreation script remain under
the MIT License where stated; the addendum does not relicense unrelated material.

The logo assets (`wpf/Assets/app.ico`, `wpf/Assets/app.png`) were generated with
**Google Gemini Nano Banana**, as confirmed by the maintainer, and are recreated
procedurally by `wpf/Assets/generate_logo.py`. They contain no Sony/PlayStation
marks. Google's [consumer terms](https://policies.google.com/terms) and
[Gemini API terms](https://ai.google.dev/gemini-api/terms) state that Google does
not claim ownership of generated content. The API terms also warn that similar
output may be generated for others and make users responsible for lawful use and
any required attribution. The applicable terms depend on the generation route.
No exclusive artwork rights or human authorship are claimed.

The maintainer confirms coding assistance from **DeepSeek Pro** and **Kimi K3.1
Pro**. This disclosure identifies AI-generated/assisted content; no endorsement
by either provider is claimed. The
[DeepSeek Terms of Use](https://cdn.deepseek.com/policies/en-US/deepseek-terms-of-use.html)
require verification and clear AI identification when publishing outputs, while
the [Kimi Terms of Service](https://www.kimi.ai/user/agreement/modeluse?version=v2)
require authority to submit inputs and address output ownership. These provider
terms do not grant rights to third-party material supplied as input or remove the
confirmed PS3HDDTool derivative-work obligations.

The PS3 UFS2 layout implementation (`ps3_layout`, `_build_superblock`,
`_build_cg`, `format_ps3_target`), shared UFS2 transport, bounded journaled Live
Browser editor, and PS3 crypto/partition-table code are implemented in Python and
were validated against console-formatted dumps, synthetic edit/rollback images,
and the PS3HDDTool XTS-128 test vector. No third-party UFS2 library is bundled.
Those compatibility checks validate behavior; they do not alter the confirmed
derivative classification or its combined-license requirements.

## 2. PS3HDDTool migration engine — bundled with corresponding source

- Project: <https://github.com/Buyukcaglar/PS3HDDTool> (fork maintaining the
  migration CLI), derived from <https://github.com/Pheeeeenom/PS3HDDTool>.
- Maintainer of the migration fork: Onur Büyükçağlar (Buyukcaglar).
- Original upstream copyright: Copyright (c) 2026 Mena/PhenomMod/Pheeeeenom
  and upstream contributors (Pheeeeenom, sagemono, ForestedDev).
- **Verified licence** (from upstream `LICENSE.md` and `NOTICE.md`):
  `BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0`
  — BSD 3-Clause License **plus** Winter's Weak Copyleft Addendum v1.3.0
  (WinterSys / WinterizedFire, <https://codeberg.org/WinterSys/WNT-CPYLFT>).
  It is *not* BSD-only or MIT relicensed.
- Bundled behaviour: `ps3_drive_migrator.py ensure_cli()` verifies the exact
  `vendor/PS3HDDTool/PS3HDDTool-CLI-v1.4.0-win-x64.zip` against SHA-256
  (`f99c2ae51e3664ecd7e7d5b3350a766748e7d61bae83a67db2577dc83f8d4666`) before
  offline extraction to `cli/`. The extracted directory is git-ignored.
- Corresponding source: the unmodified upstream
  `PS3HDDTool-v1.4.0-source.zip` (SHA-256
  `bdf78ccabf50840c08149ad925d0601b31601e5be859e476572dd6e6d4c803df`) is distributed
  alongside the CLI at no additional charge and without an access barrier. Both
  archives and their hashes are documented in `vendor/PS3HDDTool/README.md`.
- Redistribution compliance: the upstream copyright and combined licence remain
  visible under `licenses/PS3HDDTool/`; the CLI ZIP retains its own legal files,
  dependency inventory, runtime notices, and third-party licence texts. Binary
  staging copies the same CLI/source archives and legal bundle. No upstream or
  Sony endorsement is claimed.
- The confirmed derivative Toolkit components retain the complete BSD-3-Clause
  and Winter addendum notices and provide their Corresponding Covered Source
  Material through the complete public source repository at no additional charge
  and without unreasonable barriers. Their per-file combined SPDX headers prevent
  the MIT documentation license from erasing those terms.
- If you redistribute the CLI binary or a bundle containing it, you must comply
  with **both** the BSD-3-Clause notice requirements and the Winter's Weak
  Copyleft Addendum (including access to Corresponding Covered Source Material
  at no additional charge and visible copyright notice for Covered Binaries).
  Keep the upstream dependency inventory and third-party notices as well.
- Upstream notices: `licenses/PS3HDDTool/LICENSE.md`, `NOTICE.md`,
  `THIRD-PARTY-NOTICES.md`, and `DISCLAIMER.md` (copied unchanged from the
  bundled CLI ZIP / upstream repository).

## 3. Runtimes and libraries (user-installed except documented self-contained bundles)

| Component | Licence | Notes |
|---|---|---|
| Python 3.10+ (runtime) | Python Software Foundation License | <https://docs.python.org/3/license.html> |
| Tkinter / ttk (legacy GUI, stdlib) | PSF License; bundled Tcl/Tk is BSD-like | No third-party GUI toolkit dependency |
| `cryptography` (`requirements.txt`, release-tested pin `51.0.1`) | **Apache-2.0 OR BSD-3-Clause** (dual-licensed) | <https://github.com/pyca/cryptography/blob/main/LICENSE> (`LICENSE.APACHE2` / `LICENSE.BSD`); OpenSSL dependency has its own Apache-2.0 licence |
| .NET 10 LTS / WPF (Toolkit GUI) | MIT (Microsoft) | <https://github.com/dotnet/wpf> |

The bundled PS3HDDTool CLI is self-contained and includes its .NET runtime plus
exact runtime/dependency notices under its `third-party-licenses/` directory.
Self-contained WPF builds (`dotnet publish -r win-x64 --self-contained`) also
include the .NET runtime. Exact licence and third-party notices from the resolved
WPF runtime packs are copied into binary packages by `wpf/Build-Release.ps1`;
maintained copies under `wpf/licenses/` are retained for source review. Raw
`wpf/publish/` output is not a release package. Users install Python +
`cryptography` themselves (`python -m pip install -r requirements.txt`, or run `setup.bat`).

### WPF build & run (for contributors)

```powershell
# Build the native Toolkit app (requires the .NET 10 LTS SDK)
powershell -NoProfile -ExecutionPolicy Bypass -File wpf\Build-Release.ps1
# After trusted signing, run the staged app:
wpf\release\PS3DriveMigratorToolkit\PS3DriveMigratorToolkit.exe
```

The WPF front-end is a launcher: it shells out to the Python entry points
(`ps3_drive_migrator.py`, `preboot_audit.py`, and `live_browser.py`) for disk
work. Live Browser in turn uses the shared `ufs2.py` reader and `ufs2_edit.py`
bounded editor, so the validated formatter/crypto/browser code paths stay in Python.

## 4. PS3 crypto / key-derivation constants and scene lineage

- The two 32-byte ATA key-derivation seeds used by `derive_keys()`
  (`SEED_ATA_DATA`, `SEED_ATA_TWEAK`) are public PS3 scene constants
  (originating from the `ps3hdd_keygen.sh` script lineage).
- Inspiration / technical lineage:
  - einsteinx2, *PS3-Reclaim-HDD-Space* (<https://github.com/einsteinx2/PS3-Reclaim-HDD-Space>) — **Unlicense** (public domain dedication; <https://unlicense.org>).
  - Berion (PSX-Place), HDD key generation script cited in that project.
  - psdevwiki *HDD_Encryption* and *Mounting_HDD_on_PC* documentation.
- The Python implementation of AES-CBC-192 / AES-XTS-128, `bswap16`, PS3
  partition-table parsing, UFS2 generation, NDJSON progress tracking, audit
  and GUIs uses the `cryptography` library and is not distributed as upstream
  C# or shell source. Credit is given to the scene researchers who published
  the constants and method. As recorded in Section 1, PS3HDDTool was supplied to
  the coding tools, so the affected implementation is maintained under the
  combined BSD/WNT derivative terms rather than claiming clean-room independence.

## 5. Research and diagnostic artifacts (private workspace only — never commit)

`ps3re/`, `dev_flash_493/`, `PS3UPDAT.PUP`, backup folders outside the repo,
and any `inputs/` key or registry files are private research/console
artifacts, are git-ignored, and are **not** part of any public release. Any
libtiff / libexif or Sony PRX modules examined there retain their own
upstream licences (e.g. libtiff is BSD-like) and are not bundled here.
`dev/` contains developer diagnostic scripts that may reference local machine
paths; they are not part of the supported runtime path.

### Pre-push checklist (GitHub)

Before pushing, verify none of the following are staged (the secret/key patterns are
ignored in any directory, not only `inputs/`): `eid_root_key`, `*derived*key*.bin`,
`xRegistry*.sys`, `idps.bin`, `psid.bin`, `atrac.bin`, `*.jsonl`, `*.ndjson`,
`backup-*.bin`, `gui_settings.json`, `sessions/`, `cli/`, `*.img`, `*.zip`, `wpf/bin/`,
`wpf/obj/`, `wpf/publish*/`, `dev/gui_preview*/`, `dev/*.png`, `dev/*.txt`,
`dev/editor_journal/`, `dev/live-browser-test-work/`, `dev/large-upload-test-work/`, `dev/tree-upload-test-work/`, `dev/delete-test-work/`, and `dev/physical-*/`. The only committed ZIPs are the two reviewed upstream artifacts under `vendor/PS3HDDTool/`.
The committed `.gitignore` covers these;
run `git status` and confirm only source/docs are staged. Review screenshots and
any exported files separately for local paths, disk serials, account data, and
console secrets. Your console keys can never be recovered elsewhere — keep local backups.

## 6. Disclaimer and trademarks

**Not affiliated with, endorsed by, or certified by Sony Interactive
Entertainment.** “PS3”, “PlayStation” and related names are trademarks of
their respective owners.

**Use at your own risk.** Raw disk writes, PC formatting and migration can
destroy data, accounts, saves, trophies and licences. Keep independent backups
of the original HDD and `eid_root_key` / `xRegistry.sys` before use, and do not
disconnect or reboot until verification succeeds. See the PS3HDDTool
`DISCLAIMER.md` for the migration engine's non-liability terms and
`SECURITY.md` for reporting guidance.
