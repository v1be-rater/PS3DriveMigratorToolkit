# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Synthetic streamed-upload tests; never opens or writes a physical disk."""
import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import ps3_drive_migrator as M
import ufs2
import ufs2_edit

WORK = HERE / "dev" / "large-upload-test-work"
IMG = WORK / "synthetic.img"
CLI = HERE / "live_browser.py"
KEY = WORK / "test-key.bin"
BSIZE = 16384
SINGLE_SIZE = 13 * BSIZE + 123
SINGLE_MAX_SIZE = 2060 * BSIZE
DOUBLE_SIZE = 2061 * BSIZE + 321
DOUBLE_WIDE_SIZE = 4109 * BSIZE + 654
CROSS_CG_SIZE = 19000 * BSIZE


def source_args():
    return ["--image", str(IMG), "--key", str(KEY)]


def edit_args(journal):
    return ["--confirm", "EDIT", "--backup-confirmed", "--journal-dir", str(journal)]


def run(command, expect=0):
    proc = subprocess.run([sys.executable, "-u", str(CLI)] + command,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != expect:
        raise AssertionError((proc.returncode, proc.stdout[-8000:], proc.stderr[-8000:]))
    lines = [line for line in proc.stdout.splitlines() if line.lstrip().startswith("{")]
    return json.loads(lines[-1]) if lines else proc.stdout


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def make_payload(path, size):
    # Deterministic position-dependent content, generated in bounded chunks.
    with open(path, "wb") as fh:
        for offset in range(0, size, 1024 * 1024):
            count = min(1024 * 1024, size - offset)
            fh.write(hashlib.shake_256(b"large-upload-pattern" + offset.to_bytes(8, "big")).digest(count))
    assert path.stat().st_size == size


def host_range(path, offset, length):
    with open(path, "rb") as fh:
        fh.seek(offset)
        return fh.read(length)


def audit(label):
    out = WORK / (label + "-audit.txt")
    proc = subprocess.run([sys.executable, str(HERE / "preboot_audit.py"),
                           "--image", str(IMG), "--key", str(KEY), "--out", str(out)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert proc.returncode == 0, (proc.stdout[-5000:], proc.stderr[-5000:], out.read_text(encoding="utf-8"))
    print("PASS audit", label, flush=True)


def check_ranges(ino, payload, boundaries):
    for boundary in boundaries:
        offset = max(0, boundary - 37)
        length = min(32789, payload.stat().st_size - offset)
        preview = run(["preview"] + source_args() + ["--ino", str(ino),
                       "--offset", str(offset), "--length", str(length)])
        assert base64.b64decode(preview["data_b64"]) == host_range(payload, offset, length)
    tail = payload.stat().st_size - 97
    preview = run(["preview"] + source_args() + ["--ino", str(ino),
                   "--offset", str(tail), "--length", "97"])
    assert base64.b64decode(preview["data_b64"]) == host_range(payload, tail, 97)


def assert_absent(name):
    listed = run(["list"] + source_args() + ["--dir-ino", "2"])
    assert all(entry["name"] != name for entry in listed["entries"])


def upload_roundtrip(label, payload, boundaries, require_multiple_cgs=False):
    result = run(["upload"] + source_args() + edit_args(WORK / (label + "-journal")) +
                 ["--dir-ino", "2", "--new-name-b64", base64.b64encode(label.encode()).decode(),
                  "--expect-input-size", str(payload.stat().st_size), "--input", str(payload)])
    assert result["sha256"] == file_sha256(payload)
    ino = result["ino"]
    if require_multiple_cgs:
        fs = ufs2.open_ufs_image(str(IMG), KEYS, "nand", writable=False)
        try:
            allocated_cgs = {frag // fs.fpg for _, frag in fs.block_pointers(fs.get_inode(ino))}
            assert len(allocated_cgs) > 1, allocated_cgs
        finally:
            fs.drive.close()
    listed = run(["list"] + source_args() + ["--dir-ino", "2"])
    entry = next(entry for entry in listed["entries"] if entry["ino"] == ino)
    nblocks = (payload.stat().st_size + BSIZE - 1) // BSIZE
    expected_indirect_blocks = (int(nblocks > 12) + int(nblocks > 2060)
                                + (max(0, nblocks - 2060) + 2047) // 2048)
    assert result["indirect_frags"] == expected_indirect_blocks * 4
    expected_blocks512 = ((payload.stat().st_size + 4095) // 4096 + expected_indirect_blocks * 4) * 8
    assert entry["blocks512"] == expected_blocks512
    records = [json.loads(line) for line in Path(result["journal"]).read_text(encoding="utf-8").splitlines() if line]
    mutation = next(rec for rec in records if rec.get("op") == "upload")
    assert mutation["sector_runs"] and "sectors" not in mutation
    check_ranges(ino, payload, boundaries)
    exported = WORK / (label + "-export.bin")
    export = run(["export"] + source_args() + ["--ino", str(ino), "--out", str(exported)])
    assert export["size"] == payload.stat().st_size
    assert export["sha256"] == result["sha256"] == file_sha256(exported)
    audit(label + "-post-upload")
    run(["rollback"] + source_args() + ["--confirm", "EDIT", "--backup-confirmed",
         "--journal", result["journal"]])
    assert_absent(label)
    audit(label + "-post-rollback")
    print("PASS", label, "upload/range/export/manual-rollback", flush=True)


def automatic_rollback(payload):
    fs = ufs2.open_ufs_image(str(IMG), KEYS, "nand", writable=True)
    journal = WORK / "automatic-journal"
    try:
        editor = ufs2_edit.UfsEditor(fs, journal)
        original_read_dir = fs.read_dir
        calls = 0

        def fail_at_verification(ino):
            nonlocal calls
            calls += 1
            # Call 1 is pre-journal planning; call 2 is the post-journal race
            # guard. Inject into call 3, the post-mutation verification pass.
            if calls == 3:
                raise ufs2.UfsError("injected verification failure")
            return original_read_dir(ino)

        fs.read_dir = fail_at_verification
        with open(payload, "rb") as source:
            try:
                editor.upload_stream(2, b"automatic.bin", source, payload.stat().st_size,
                                     file_sha256(payload))
            except ufs2_edit.EditError as exc:
                assert "rolled back" in str(exc), str(exc)
            else:
                raise AssertionError("fault injection did not fail the upload")
    finally:
        fs.drive.close()
    records = [json.loads(line) for path in journal.glob("*.jsonl")
               for line in path.read_text(encoding="utf-8").splitlines() if line]
    assert any(rec.get("op") == "rollback" and rec.get("automatic") is True for rec in records)
    assert_absent("automatic.bin")
    audit("automatic-post-rollback")
    print("PASS streamed automatic rollback", flush=True)


def main():
    global KEYS
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    KEY.write_bytes(bytes(range(48)))
    with open(IMG, "wb") as fh:
        fh.truncate(8_053_063_680)
    KEYS = M.load_key_material(str(KEY))["keys"]
    layout = M.ps3_layout(IMG.stat().st_size // 512)
    drive = M.FileDrive(str(IMG))
    try:
        M.format_ps3_target(drive, IMG.stat().st_size, layout, "nand", KEYS, None, None,
                            copy_vflash=False, copy_cache=False, progress=None)
    finally:
        drive.close()
    print("PASS synthetic image formatted", flush=True)

    single = WORK / "single.bin"
    single_max = WORK / "single-max.bin"
    double = WORK / "double.bin"
    double_wide = WORK / "double-wide.bin"
    make_payload(single, SINGLE_SIZE)
    make_payload(single_max, SINGLE_MAX_SIZE)
    make_payload(double, DOUBLE_SIZE)
    make_payload(double_wide, DOUBLE_WIDE_SIZE)
    upload_roundtrip("single.bin", single, [12 * BSIZE])
    upload_roundtrip("single-max.bin", single_max, [12 * BSIZE, 2060 * BSIZE])
    upload_roundtrip("double.bin", double, [12 * BSIZE, 2060 * BSIZE, 2061 * BSIZE])
    upload_roundtrip("double-wide.bin", double_wide,
                     [12 * BSIZE, 2060 * BSIZE, 4108 * BSIZE, 4109 * BSIZE])
    automatic_rollback(single)

    # A smaller synthetic layout makes one upload span cylinder groups without
    # requiring a multi-gigabyte test payload.
    IMG.unlink()
    with open(IMG, "wb") as fh:
        fh.truncate(800_000_000)
    layout = M.ps3_layout(IMG.stat().st_size // 512, cache_len=8)
    drive = M.FileDrive(str(IMG))
    try:
        M.format_ps3_target(drive, IMG.stat().st_size, layout, "nand", KEYS, None, None,
                            copy_vflash=False, copy_cache=False, progress=None)
    finally:
        drive.close()
    cross_cg = WORK / "cross-cg.bin"
    make_payload(cross_cg, CROSS_CG_SIZE)
    upload_roundtrip("cross-cg.bin", cross_cg, [12 * BSIZE, 2060 * BSIZE],
                     require_multiple_cgs=True)
    print("PASS cross-cylinder-group allocation and metadata", flush=True)
    print("LARGE STREAMED UPLOAD TEST: ALL PASS", flush=True)


if __name__ == "__main__":
    try:
        main()
    finally:
        if WORK.exists():
            shutil.rmtree(WORK)
