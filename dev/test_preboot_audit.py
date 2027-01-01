# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Focused preboot-audit regressions on throwaway images; never touches disks."""
import contextlib
import io
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import ps3_drive_migrator as M
import preboot_audit
import ufs2
import ufs2_edit

WORK = HERE / "dev" / "preboot-audit-test-work"
IMG = WORK / "synthetic.img"
KEY = WORK / "test-key.bin"
AUDIT = HERE / "preboot_audit.py"
BSIZE = 16384
NINDIR = 2048


def identity_mismatch_mock():
    current = {"vendor": "Acme", "product": "SSD", "serial": "SERIAL1",
               "bytes": 1_000_000}
    for option, value in (("--expect-model", "Other SSD"),
                          ("--expect-serial", "OTHER-SERIAL"),
                          ("--expect-size", "1000001")):
        argv = ["preboot_audit.py", "--disk", "7", option, value]
        output = io.StringIO()
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(preboot_audit.M, "load_key_material",
                               return_value={"keys": {}, "modes": ["nand"]}), \
             mock.patch.object(preboot_audit.M, "_require_admin"), \
             mock.patch.object(preboot_audit.M, "drive_info", return_value=current), \
             mock.patch.object(preboot_audit.ufs2, "open_ufs_disk") as open_disk, \
             contextlib.redirect_stdout(output):
            rc = preboot_audit.main()
        assert rc == 2, (option, rc, output.getvalue())
        assert "disk identity mismatch" in output.getvalue(), (option, output.getvalue())
        open_disk.assert_not_called()
    print("PASS mocked physical identity mismatches refuse to open", flush=True)


def fresh():
    if IMG.exists():
        IMG.unlink()
    with IMG.open("wb") as fh:
        fh.truncate(800_000_000)
    layout = M.ps3_layout(IMG.stat().st_size // 512, cache_len=8)
    drive = M.FileDrive(str(IMG))
    try:
        M.format_ps3_target(drive, IMG.stat().st_size, layout, "nand", KEYS,
                            None, None, copy_vflash=False, copy_cache=False,
                            progress=None)
    finally:
        drive.close()


def upload(name, payload):
    fs = ufs2.open_ufs_image(str(IMG), KEYS, "nand", writable=True)
    try:
        editor = ufs2_edit.UfsEditor(fs, str(WORK / "journals"))
        return editor.upload(2, name, payload)["ino"]
    finally:
        fs.drive.close()


def audit(label, expected, needles=()):
    out = WORK / (label + ".txt")
    proc = subprocess.run([sys.executable, str(AUDIT), "--image", str(IMG),
                           "--key", str(KEY), "--crypto", "nand", "--out", str(out)],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace")
    final = "PREBOOT AUDIT: " + ("PASS" if expected == 0 else "FAIL")
    assert proc.returncode == expected, (label, proc.returncode,
                                         proc.stdout[-6000:], proc.stderr[-3000:])
    assert final in proc.stdout, (label, proc.stdout[-6000:])
    for needle in needles:
        assert needle in proc.stdout, (label, needle, proc.stdout[-6000:])
    print("PASS", label, "exit", proc.returncode, flush=True)


def dirty_superblock(offset, value):
    fs = ufs2.open_ufs_image(str(IMG), KEYS, "nand", writable=True)
    try:
        fs.queue_write((fs.ud + 128) * 512 + offset, value)
        fs.flush_writes()
    finally:
        fs.drive.close()


def corrupt_direct(ino):
    fs = ufs2.open_ufs_image(str(IMG), KEYS, "nand", writable=True)
    try:
        raw = bytearray(fs.get_inode(ino)["raw"])
        struct.pack_into(">Q", raw, 0x70, fs.fs_size + 123)
        fs.write_inode_raw(ino, raw)
        fs.flush_writes()
    finally:
        fs.drive.close()


def corrupt_indirect(ino, double=False):
    fs = ufs2.open_ufs_image(str(IMG), KEYS, "nand", writable=True)
    try:
        inode = fs.get_inode(ino)
        indirect = inode["ib"][1 if double else 0]
        assert indirect
        fs.queue_write(fs.frag_abs_byte(indirect),
                       struct.pack(">Q", fs.fs_size + 456))
        fs.flush_writes()
    finally:
        fs.drive.close()


def point_direct_at_metadata(ino):
    fs = ufs2.open_ufs_image(str(IMG), KEYS, "nand", writable=True)
    try:
        raw = bytearray(fs.get_inode(ino)["raw"])
        struct.pack_into(">Q", raw, 0x70, fs.cblkno)
        fs.write_inode_raw(ino, raw)
        fs.flush_writes()
    finally:
        fs.drive.close()


def corrupt_triple_data(ino):
    fs = ufs2.open_ufs_image(str(IMG), KEYS, "nand", writable=True)
    try:
        inode = fs.get_inode(ino)
        middle = struct.unpack(">Q", fs.read_frags(inode["ib"][2], 8))[0]
        leaf = struct.unpack(">Q", fs.read_frags(middle, 8))[0]
        fs.queue_write(fs.frag_abs_byte(leaf), struct.pack(">Q", fs.fs_size + 789))
        fs.flush_writes()
    finally:
        fs.drive.close()


def make_sparse_triple(ino):
    """Reuse four allocated direct blocks as a triple chain and one data block."""
    fs = ufs2.open_ufs_image(str(IMG), KEYS, "nand", writable=True)
    try:
        inode = fs.get_inode(ino)
        raw = bytearray(inode["raw"])
        triple, middle, leaf, data = inode["db"][8:12]
        for i in range(8, 12):
            struct.pack_into(">Q", raw, 0x70 + i * 8, 0)
        struct.pack_into(">Q", raw, 0xE0, triple)
        fs.queue_write(fs.frag_abs_byte(triple), struct.pack(">Q", middle) + bytes(BSIZE - 8))
        fs.queue_write(fs.frag_abs_byte(middle), struct.pack(">Q", leaf) + bytes(BSIZE - 8))
        fs.queue_write(fs.frag_abs_byte(leaf), struct.pack(">Q", data) + bytes(BSIZE - 8))
        triple_base = 12 + NINDIR + NINDIR * NINDIR
        struct.pack_into(">q", raw, 0x10, (triple_base + 1) * BSIZE)
        # The inode loses three data blocks and gains three indirect blocks,
        # so its existing blocks512 remains exactly correct.
        fs.write_inode_raw(ino, raw)
        fs.flush_writes()
    finally:
        fs.drive.close()


def main():
    global KEYS
    identity_mismatch_mock()
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    KEY.write_bytes(bytes(range(48)))
    KEYS = M.load_key_material(str(KEY))["keys"]

    fresh()
    audit("clean", 0, ("SB CLEAN: PASS", "SB FLAGS: PASS",
                       "BLOCK OWNERSHIP: PASS"))
    for label, offset, value, needle in (
            ("dirty-clean", 0xD1, b"\x00", "SB CLEAN: FAIL"),
            ("dirty-old-flags", 0xD3, b"\x00", "SB FLAGS: FAIL"),
            ("dirty-flags", 0x520, struct.pack(">i", 3), "SB FLAGS: FAIL")):
        fresh()
        dirty_superblock(offset, value)
        audit(label, 1, (needle,))

    fresh()
    direct = upload(b"direct.bin", b"direct block ownership\n")
    audit("direct-valid", 0, ("BLOCK OWNERSHIP: PASS",))
    corrupt_direct(direct)
    audit("direct-out-of-range", 1, ("'out_of_range'", "BLOCK OWNERSHIP: FAIL"))

    fresh()
    metadata_file = upload(b"metadata.bin", b"metadata overlap\n")
    point_direct_at_metadata(metadata_file)
    audit("direct-metadata-overlap", 1,
          ("'metadata_overlap'", "BLOCK OWNERSHIP: FAIL"))

    fresh()
    single = upload(b"single.bin", bytes(BSIZE * 13 + 123))
    audit("single-valid", 0, ("BLOCK OWNERSHIP: PASS",))
    corrupt_indirect(single)
    audit("single-indirect-out-of-range", 1,
          ("'out_of_range'", "BLOCK OWNERSHIP: FAIL"))

    fresh()
    double = upload(b"double.bin", bytes(BSIZE * (12 + NINDIR + 1) + 321))
    audit("double-valid", 0, ("BLOCK OWNERSHIP: PASS",))
    corrupt_indirect(double, double=True)
    audit("double-indirect-out-of-range", 1,
          ("'data_scan_error'", "'out_of_range'", "BLOCK OWNERSHIP: FAIL"))

    fresh()
    triple = upload(b"triple.bin", bytes(BSIZE * (12 + NINDIR + 1)))
    make_sparse_triple(triple)
    audit("triple-sparse-valid", 0, ("BLOCK OWNERSHIP: PASS",))
    corrupt_triple_data(triple)
    audit("triple-indirect-out-of-range", 1,
          ("'out_of_range'", "BLOCK OWNERSHIP: FAIL"))

    fresh()
    first = upload(b"first.bin", b"first\n")
    second = upload(b"second.bin", b"second\n")
    fs = ufs2.open_ufs_image(str(IMG), KEYS, "nand", writable=True)
    try:
        shared = fs.get_inode(first)["db"][0]
        raw = bytearray(fs.get_inode(second)["raw"])
        struct.pack_into(">Q", raw, 0x70, shared)
        fs.write_inode_raw(second, raw)
        fs.flush_writes()
    finally:
        fs.drive.close()
    audit("duplicate-and-unowned", 1,
          ("'duplicate_ownership'", "'unowned_allocated_fragments'",
           "BLOCK OWNERSHIP: FAIL"))

    fresh()
    counted = upload(b"counted.bin", b"blocks512\n")
    fs = ufs2.open_ufs_image(str(IMG), KEYS, "nand", writable=True)
    try:
        raw = bytearray(fs.get_inode(counted)["raw"])
        struct.pack_into(">q", raw, 0x18, 16)
        fs.write_inode_raw(counted, raw)
        fs.flush_writes()
    finally:
        fs.drive.close()
    audit("blocks512-mismatch", 1, ("'blocks512'", "BLOCK OWNERSHIP: FAIL"))

    fresh()
    bitmap_ino = upload(b"bitmap.bin", b"bitmap\n")
    fs = ufs2.open_ufs_image(str(IMG), KEYS, "nand", writable=True)
    try:
        frag = fs.get_inode(bitmap_ino)["db"][0]
        cg, off = divmod(frag, fs.fpg)
        h = fs.cg_header(cg)
        byte_off = h["freeoff"] + (off >> 3)
        cg_byte = fs.frag_abs_byte(cg * fs.fpg + fs.cblkno) + byte_off
        old = fs.read_bytes_at(cg_byte, 1)[0]
        fs.queue_write(cg_byte, bytes([old | (1 << (off & 7))]))
        fs.flush_writes()
    finally:
        fs.drive.close()
    audit("bitmap-disagreement", 1, ("'bitmap_free'", "BLOCK OWNERSHIP: FAIL"))

    print("PREBOOT AUDIT SYNTHETIC TESTS: ALL PASS", flush=True)


if __name__ == "__main__":
    try:
        main()
    finally:
        if WORK.exists():
            shutil.rmtree(WORK)
