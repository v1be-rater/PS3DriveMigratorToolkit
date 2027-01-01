# Public release checklist

## 1. Keep private data out of the repository

Start with a **private** GitHub repository. First create a clean allowlisted export, never a workspace ZIP:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Export-Source.ps1 -OutputDir C:\release-export\PS3DriveMigrator
```

Review every exported file and its `SHA256SUMS.txt`, then initialize the repository only in that clean export. Review `git status --short` and `git ls-files` before every commit. The repository `.gitignore` excludes console inputs, sessions, journals, disk images, extracted CLI files, build outputs, screenshots, and local diagnostic probes; it explicitly includes only the two reviewed upstream archives under `vendor/PS3HDDTool/`. Only the maintained synthetic tests under `dev/` are included by default.

Never publish `eid_root_key`, derived keys, `xRegistry.sys`, IDPS/PSID, ATRAC data, raw images, unreviewed sessions/journals, or user exports. Review source and documentation for personal paths, disk serials, account names, IP addresses, and secrets. Enable GitHub secret scanning and push protection before the first public push.

## 2. Verify source and legal files

- [ ] `LICENSE`, `THIRD_PARTY_NOTICES.md`, `SECURITY.md`, `PRIVACY.md`, and `SIGNING.md` are present.
- [ ] The exact PS3HDDTool v1.4.0 CLI and Corresponding Covered Source Material/build helpers are bundled under `vendor/PS3HDDTool/` at no additional charge. Verify both pinned SHA-256 hashes and retain the complete third-party legal tree to satisfy both BSD-3-Clause and Winter Weak Copyleft obligations.
- [ ] The verbatim upstream legal bundle is present under `licenses/PS3HDDTool/` in source and binary packages. PS3HDDTool was supplied to DeepSeek Pro and Kimi K3.1 Pro as implementation input; all affected maintained implementation, test, build, launch, and UI files carry the combined SPDX identifier. The public source repository must contain their complete Corresponding Covered Source Material and build/install helpers, available simultaneously, at no extra charge and without unreasonable barriers.
- [ ] A self-contained WPF binary package includes the exact resolved .NET runtime-pack licence/third-party notices, the complete PS3HDDTool legal bundle, and this project's notices. Never distribute raw `wpf/publish/` output; use only the reviewed staging directory produced by `wpf/Build-Release.ps1`.
- [ ] No Sony firmware, console keys, game/save data, registry dumps, or unlicensed artwork is included.
- [ ] Sony/PlayStation naming remains nominative and the unofficial/no-endorsement notice is visible.
- [x] On 2026-12-31, the maintainer confirmed that they are the sole human contributor and have authority to publish all maintained source, tests, build files, documentation, and AI-generated artwork in the reviewed export. The logo is recorded as Google Gemini Nano Banana output; retain the AI attribution, follow the applicable Google service terms, and do not claim exclusive rights or human authorship.
- [x] Coding assistance is disclosed as DeepSeek Pro and Kimi K3.1 Pro, including the confirmed PS3HDDTool input and resulting derivative-work classification. Maintain the public AI disclosure, verify generated output, and comply with the applicable provider terms. Do not describe the affected code as independent clean-room or MIT-only.
- [ ] Retain the generic-shape logo generator as asset-provenance evidence; do not imply Sony endorsement.

## 3. Build and test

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
# Requires the .NET 10 LTS SDK selected by global.json.
powershell -NoProfile -ExecutionPolicy Bypass -File wpf\Build-Release.ps1
dotnet list wpf\PS3DriveMigratorWpf.csproj package --vulnerable --include-transitive
```

The five editor/Live Browser suites generate their own disposable key and use only synthetic images. Do not run physical-disk experiments on a mounted, system, or boot disk. Record the tested commit and runtime versions in the release notes.

## 4. Maintainer release decisions

Before public upload, the maintainer must explicitly approve the final file list, tested runtime versions, and release notes. Contributor authority, AI/upstream provenance, and the source legal package are resolved and recorded, but that review is not publication approval. Do not authenticate GitHub, commit, push, make a repository public, purchase signing, or create a release on the maintainer's behalf without permission.

## 5. Publish source first

Use a private repository for the initial review. Do not upload local build directories or private inputs. The source export includes the derivative source, tests, and build/install helpers needed to satisfy corresponding-source access; publish that complete allowlisted tree rather than selected files. After reviewing the actual tracked file list and rendered README, make the repository public and enable the Security tab's vulnerability reporting, secret scanning/push protection, and dependency alerts. Binary releases must link to the exact matching public source revision at no charge and without unreasonable barriers.

GitHub's release workflow is documented at <https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository>. Keep binary releases as drafts until every asset, notice, signature, and checksum has been checked.

## 6. Sign and release binaries

Follow `SIGNING.md`. Sign the exact tested publish output, verify Authenticode, include all required notices, create full-payload SHA-256 hashes, and scan the package with current Microsoft Defender. Attach the signed ZIP and its checksum to a draft GitHub release. Test the downloaded ZIP on a clean Windows VM with supported Python/cryptography versions before publishing.

Do not claim that a signature guarantees SmartScreen acceptance. Document supported Windows/Python versions, the raw-backup requirement, destructive-write risk, and known limitations in the release notes. Never attach private keys, console images, session folders, or signing credentials as release assets.
