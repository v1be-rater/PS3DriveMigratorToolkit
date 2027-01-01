# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Focused synthetic UFS2 geometry and upload-race regression tests.

No physical disks are opened. The upload test uses one throwaway encrypted image.
"""
import hashlib
import io
import json
from pathlib import Path
import shutil
import struct
import sys
import unittest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import ps3_drive_migrator as M
import ufs2
import ufs2_edit

WORK = HERE / "dev" / "ufs2-security-test-work"
IMG = WORK / "synthetic.img"
KEY = WORK / "test-key.bin"


def valid_superblock():
    raw = bytearray(8192)
    fields = {
        0x08: 20, 0x0C: 24, 0x10: 28, 0x14: 32,
        0x2C: 1, 0x30: 16384, 0x34: 4096, 0x38: 4,
        0x9C: 4096, 0xA0: 16384, 0xB8: 64, 0xBC: 4096,
        0x520: 2, 0x524: 8,
    }
    for offset, value in fields.items():
        struct.pack_into(">i", raw, offset, value)
    struct.pack_into(">q", raw, 0x438, 4096)
    struct.pack_into(">q", raw, 0x440, 4000)
    struct.pack_into(">q", raw, 0x448, 32)
    struct.pack_into(">I", raw, 0x55C, ufs2.UFS_MAGIC)
    return raw


class SuperblockDrive:
    """Only the decrypted superblock is backed; all other sectors are zero."""

    def __init__(self, raw):
        self.raw = bytes(raw)
        self.read_calls = 0

    def read(self, offset, length):
        self.read_calls += 1
        sb_start = (8 + 128) * ufs2.SECTOR
        if sb_start <= offset and offset + length <= sb_start + len(self.raw):
            start = offset - sb_start
            return self.raw[start:start + length]
        return bytes(length)


class PlainUfs(ufs2.Ps3Ufs):
    def _dec(self, raw, abs_sector):
        return raw


class GeometryTests(unittest.TestCase):
    total_sectors = 8 + 4096 * 8 + 144

    def mount(self, raw):
        drive = SuperblockDrive(raw)
        fs = PlainUfs(drive, {}, "nand", 8, self.total_sectors)
        return fs, drive

    def test_valid_geometry_is_bounded_to_superblock_read(self):
        fs, drive = self.mount(valid_superblock())
        self.assertEqual((fs.ncg, fs.ipg, fs.fpg), (1, 64, 4096))
        self.assertEqual(drive.read_calls, 16)

    def test_malformed_geometry_is_rejected_before_cg_loops(self):
        cases = []

        def case(label, offset, value, expected, fmt=">i", fs_size=None, ncg=None):
            def change(raw):
                struct.pack_into(fmt, raw, offset, value)
                if fs_size is not None:
                    struct.pack_into(">q", raw, 0x438, fs_size)
                if ncg is not None:
                    struct.pack_into(">i", raw, 0x2C, ncg)
            cases.append((label, change, expected))

        case("zero-ncg", 0x2C, 0, "ncg")
        case("excessive-ncg", 0x2C, 1_000_001, "ncg")
        case("negative-ipg", 0xB8, -1, "ipg")
        case("excessive-ipg", 0xB8, 1_048_577, "ipg")
        case("zero-fpg", 0xBC, 0, "fpg")
        case("excessive-fpg", 0xBC, (1 << 30) + 1, "fpg")
        case("non-power-of-two-block", 0x30, 12000, "powers of two")
        case("non-power-of-two-fragment", 0x34, 3000, "powers of two")
        case("block-smaller-than-fragment", 0x34, 32768, "ordered")
        case("fragment-ratio-mismatch", 0x38, 3, "frag_per_block")
        case("oversized-cg-header", 0xA0, 32768, "cgsize")
        case("zero-summary-size", 0x9C, 0, "cssize")
        case("negative-file-size", 0x438, -1, "fs_size/fs_dsize", fmt=">q")
        case("negative-data-size", 0x440, -1, "fs_size/fs_dsize", fmt=">q")
        case("device-overflow", 0x438, 8192, "device region", fmt=">q")
        case("signed-qword-overflow", 0x438, (1 << 63) - 1, "device region", fmt=">q")
        case("group-count-mismatch", 0x2C, 2, "does not match")
        case("metadata-overlap", 0x14, 31, "offsets overlap")
        case("summary-before-data", 0x448, 31, "summary region", fmt=">q")
        case("summary-past-group", 0x448, 4096, "summary region", fmt=">q")
        case("summary-table-too-small", 0x9C, 4096, "cannot hold",
             fs_size=4096 * 1000, ncg=1000)

        def tiny_last_group(raw):
            struct.pack_into(">q", raw, 0x438, 16)
            struct.pack_into(">q", raw, 0x440, 0)
        cases.append(("metadata-larger-than-last-group", tiny_last_group,
                      "final cylinder group"))

        for label, change, expected in cases:
            with self.subTest(label=label):
                raw = valid_superblock()
                change(raw)
                drive = SuperblockDrive(raw)
                total = (8 + 4096 * 1000 * 8 + 144
                         if label == "summary-table-too-small" else self.total_sectors)
                with self.assertRaisesRegex(ufs2.UfsError, expected):
                    PlainUfs(drive, {}, "nand", 8, total)
                self.assertEqual(drive.read_calls, 16,
                                 "mount proceeded beyond its bounded superblock read")


class UploadRaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if WORK.exists():
            shutil.rmtree(WORK)
        WORK.mkdir(parents=True)
        KEY.write_bytes(bytes(range(48)))
        with open(IMG, "wb") as fh:
            fh.truncate(400_000_000)
        cls.keys = M.load_key_material(str(KEY))["keys"]
        drive = M.FileDrive(str(IMG))
        try:
            M.format_ps3_target(
                drive, IMG.stat().st_size,
                M.ps3_layout(IMG.stat().st_size // ufs2.SECTOR, cache_len=8),
                "nand", cls.keys, None, None,
                copy_vflash=False, copy_cache=False, progress=None)
        finally:
            drive.close()

    @classmethod
    def tearDownClass(cls):
        if WORK.exists():
            shutil.rmtree(WORK)

    def open_fs(self, writable=False):
        return ufs2.open_ufs_image(str(IMG), self.keys, "nand", writable=writable)

    @staticmethod
    def file_spec(name, payload):
        return {"name": name, "source": io.BytesIO(payload), "size": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest()}

    def test_shared_upload_path_refuses_post_journal_sibling_without_rollback(self):
        for operation in ("upload", "upload-batch", "upload-folder"):
            with self.subTest(operation=operation):
                target = ("target-" + operation).encode()
                sibling = ("sibling-" + operation).encode()
                payload = ("new concurrent sibling: " + operation).encode() * 20
                journal = WORK / (operation + "-journal")
                sibling_journal = WORK / (operation + "-sibling-journal")
                fs = self.open_fs(writable=True)
                raced = {}
                try:
                    editor = ufs2_edit.UfsEditor(fs, journal)
                    original_record = editor._record_backup_runs

                    def record_then_upload_sibling(op, runs, extra, progress=None):
                        recorded = original_record(op, runs, extra, progress=progress)
                        other = self.open_fs(writable=True)
                        try:
                            other_editor = ufs2_edit.UfsEditor(other, sibling_journal)
                            result = other_editor.upload(2, sibling, payload)
                            raced["ino"] = result["ino"]
                        finally:
                            other.drive.close()
                        raced["mtime_ns"] = IMG.stat().st_mtime_ns
                        return recorded

                    editor._record_backup_runs = record_then_upload_sibling
                    with self.assertRaises(ufs2_edit.EditError) as caught:
                        if operation == "upload":
                            editor.upload(2, target, b"single upload")
                        elif operation == "upload-batch":
                            editor.upload_batch(2, [self.file_spec(target, b"batch upload")])
                        else:
                            tree = {"files": [self.file_spec(b"leaf", b"folder upload")],
                                    "dirs": []}
                            editor.upload_folder(2, target, tree)
                    self.assertIn("journaling upload", str(caught.exception))
                    self.assertNotIn("rolled back", str(caught.exception))
                    self.assertFalse(fs._writebuf, "refusal staged target writes")
                    self.assertEqual(IMG.stat().st_mtime_ns, raced["mtime_ns"],
                                     "stale journal rollback overwrote concurrent state")
                finally:
                    fs.drive.close()

                records = [json.loads(line) for path in journal.glob("*.jsonl")
                           for line in path.read_text(encoding="utf-8").splitlines() if line]
                self.assertFalse(any(rec.get("op") in ("commit", "rollback") for rec in records))

                check = self.open_fs()
                try:
                    entries, ok, bad = check.read_dir(2)
                    self.assertTrue(ok, bad)
                    self.assertIn(sibling, {entry["name_raw"] for entry in entries})
                    self.assertNotIn(target, {entry["name_raw"] for entry in entries})
                    self.assertEqual(check.read_file(raced["ino"]), payload)
                finally:
                    check.drive.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
