# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Offline bundled-CLI tests using synthetic archives only; no disk or network I/O."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ps3_drive_migrator as M


class BundledCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vendor = self.base / "vendor" / "PS3HDDTool"
        self.vendor.mkdir(parents=True)
        self.archive = self.vendor / M.CLI_ZIP_NAME
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("PS3HddTool.Migrate.exe", b"synthetic CLI placeholder")
            z.writestr("LICENSE.md", b"synthetic license placeholder")
        self.archive_hash = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.here = mock.patch.object(M, "HERE", self.base)
        self.here.start()
        self.addCleanup(self.here.stop)
        self.digest = mock.patch.object(M, "CLI_ZIP_SHA256", self.archive_hash)
        self.digest.start()
        self.addCleanup(self.digest.stop)

    def test_valid_bundle_extracts_offline_with_notices(self):
        with mock.patch.object(M.zipfile, "ZipFile", wraps=zipfile.ZipFile) as archive_open:
            exe = M.ensure_cli()
        self.assertEqual(exe, self.base / "cli" / "PS3HddTool.Migrate.exe")
        self.assertEqual(exe.read_bytes(), b"synthetic CLI placeholder")
        self.assertEqual((self.base / "cli" / "LICENSE.md").read_bytes(),
                         b"synthetic license placeholder")
        archive_open.assert_called_once_with(self.archive)

    def test_tampered_bundle_fails_closed_without_extraction(self):
        with self.archive.open("ab") as f:
            f.write(b"tampered")
        with self.assertRaisesRegex(SystemExit, "Bundled CLI SHA-256 mismatch"):
            M.ensure_cli()
        self.assertFalse((self.base / "cli").exists())
        self.assertTrue(self.archive.exists())

    def test_missing_bundle_fails_without_creating_cli_directory(self):
        self.archive.unlink()
        with self.assertRaisesRegex(SystemExit, "archive is missing"):
            M.ensure_cli()
        self.assertFalse((self.base / "cli").exists())

    def test_explicit_existing_cli_is_returned_without_reading_bundle(self):
        explicit = self.base / "explicit.exe"
        explicit.write_bytes(b"caller-selected executable")
        self.archive.unlink()
        self.assertEqual(M.ensure_cli(str(explicit)), explicit)


if __name__ == "__main__":
    unittest.main()
