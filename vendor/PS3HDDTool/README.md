# Bundled PS3HDDTool v1.4.0

This directory contains the unmodified upstream release artifacts:

- `PS3HDDTool-CLI-v1.4.0-win-x64.zip` — self-contained Windows x64 migration CLI,
  including its license, attribution, disclaimer, dependency inventory, and
  third-party license notices.
- `PS3HDDTool-v1.4.0-source.zip` — the corresponding covered source material and
  build/install documentation supplied by the upstream v1.4.0 release.

Source and attribution: <https://github.com/Buyukcaglar/PS3HDDTool/releases/tag/v1.4.0>
Original project: <https://github.com/Pheeeeenom/PS3HDDTool>

The applicable combined terms are `BSD-3-Clause AND
LicenseRef-WNT-CPYLFT-1.3.0`; verbatim copies are retained under
`licenses/PS3HDDTool/`. These terms and the bundled third-party notices must
travel with redistributions. No upstream or Sony endorsement is claimed.

SHA-256 (verified against the upstream release metadata):

```text
f99c2ae51e3664ecd7e7d5b3350a766748e7d61bae83a67db2577dc83f8d4666  PS3HDDTool-CLI-v1.4.0-win-x64.zip
bdf78ccabf50840c08149ad925d0601b31601e5be859e476572dd6e6d4c803df  PS3HDDTool-v1.4.0-source.zip
```

`ensure_cli()` verifies the CLI archive against the first hash before extracting
it to the local `cli/` directory. It performs no network download. The source
archive is distributed unmodified so recipients have offline access to the
corresponding covered source without an additional charge or access barrier.
