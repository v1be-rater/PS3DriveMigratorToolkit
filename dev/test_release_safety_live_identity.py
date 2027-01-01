# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Mocked physical-identity checks; never opens a physical disk."""
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import live_browser as L
import ps3_drive_migrator as M


class PhysicalIdentityTests(unittest.TestCase):
    def args(self):
        return SimpleNamespace(
            image=None, disk=4, crypto="nand", expect_size=1000,
            expect_serial="SERIAL1", expect_model="Acme HDD",
        )

    def test_read_only_mismatch_prevents_disk_open(self):
        changed = {"vendor": "Acme", "product": "HDD", "serial": "OTHER", "bytes": 1000}
        with mock.patch.object(L.M, "is_admin", return_value=True), \
                mock.patch.object(L.M, "drive_info", return_value=changed), \
                mock.patch.object(L.ufs2, "open_ufs_disk") as open_disk:
            with self.assertRaisesRegex(L.BrowserError, "identity changed"):
                L._open(self.args(), {"cbc": b"x" * 24}, writable=False)
        open_disk.assert_not_called()

    def test_read_only_exact_identity_is_bound_before_open(self):
        same = {"vendor": "Acme", "product": "HDD", "serial": "SERIAL1", "bytes": 1000}
        with mock.patch.object(L.M, "is_admin", return_value=True), \
                mock.patch.object(L.M, "drive_info", return_value=same), \
                mock.patch.object(L.ufs2, "open_ufs_disk", return_value="fs") as open_disk:
            self.assertEqual(L._open(self.args(), {"cbc": b"x" * 24}, writable=False), "fs")
        open_disk.assert_called_once()

    def test_prepare_dest_parser_accepts_confirmed_snapshot(self):
        args = M.build_parser().parse_args([
            "prepare-dest", "--dest", "4", "--source", "3",
            "--expect-dest-model", "Acme SSD", "--expect-dest-serial", "SERIAL1",
            "--expect-dest-size", "1000", "--expect-source-model", "Acme HDD",
            "--expect-source-serial", "SOURCE1", "--expect-source-size", "2000",
        ])
        self.assertEqual(args.expect_dest_size, 1000)
        self.assertEqual(args.expect_dest_serial, "SERIAL1")
        self.assertEqual(args.expect_source_size, 2000)
        self.assertEqual(args.expect_source_serial, "SOURCE1")


if __name__ == "__main__":
    unittest.main()
