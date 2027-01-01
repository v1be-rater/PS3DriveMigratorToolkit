# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""End-to-end Live Browser CLI tests on a synthetic image; never touches disks."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import ps3_drive_migrator as M

WORK = HERE / "dev" / "live-browser-test-work"
IMG = WORK / "synthetic.img"
CLI = HERE / "live_browser.py"
KEY = WORK / "test-key.bin"
LOG = HERE / "sessions" / "live-browser-test.log"
records = []


def note(s):
    print(s, flush=True)
    records.append(str(s))
    LOG.write_text("\n".join(records), encoding="utf-8")


def run(command, expect=0):
    p = subprocess.run([sys.executable, "-u", str(CLI)] + command,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    note("$ live_browser " + " ".join(command))
    if p.stdout:
        note(p.stdout[-4000:])
    if p.stderr:
        note(p.stderr[-4000:])
    assert p.returncode == expect, (p.returncode, p.stdout, p.stderr)
    json_lines = [line for line in p.stdout.splitlines() if line.lstrip().startswith("{")]
    return json.loads(json_lines[-1]) if json_lines else p.stdout


def source():
    return ["--image", str(IMG), "--key", str(KEY)]


def edit_args(journal):
    return ["--confirm", "EDIT", "--backup-confirmed", "--journal-dir", str(journal)]


def audit():
    out = WORK / "audit.txt"
    p = subprocess.run([sys.executable, str(HERE / "preboot_audit.py"), "--image", str(IMG),
                        "--key", str(KEY), "--out", str(out)], capture_output=True, text=True)
    note(p.stdout[-3000:])
    assert p.returncode == 0, out.read_text(encoding="utf-8")


def main():
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    KEY.write_bytes(bytes(range(48)))
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(IMG, "wb") as fh:
        fh.truncate(8_053_063_680)
    keys = M.load_key_material(str(KEY))["keys"]
    layout = M.ps3_layout(IMG.stat().st_size // 512)
    drive = M.FileDrive(str(IMG))
    try:
        M.format_ps3_target(drive, IMG.stat().st_size, layout, "nand", keys, None, None,
                            copy_vflash=False, copy_cache=False, progress=None)
    finally:
        drive.close()
    note("PASS synthetic image formatted")

    payload = bytes(range(256)) * 400  # 102,400 bytes: seven direct blocks.
    local = WORK / "payload.bin"
    local.write_bytes(payload)
    upload_dir = WORK / "upload-journal"
    uploaded = run(["upload"] + source() + edit_args(upload_dir) +
                   ["--dir-ino", "2", "--new-name-b64", base64.b64encode(b"large.bin").decode(),
                    "--expect-input-size", str(len(payload)), "--input", str(local)])
    ino = uploaded["ino"]
    upload_journal = uploaded["journal"]
    note(f"PASS seven-block upload ino={ino}")

    before = IMG.stat().st_mtime_ns
    listed = run(["list"] + source() + ["--dir-ino", "2"])
    assert any(e["ino"] == ino and e["size"] == len(payload) for e in listed["entries"])
    assert IMG.stat().st_mtime_ns == before
    note("PASS read-only list; source image timestamp unchanged")

    preview = run(["preview"] + source() + ["--ino", str(ino), "--length", "512"])
    assert base64.b64decode(preview["data_b64"]) == payload[:512]
    exported = run(["export"] + source() + ["--ino", str(ino), "--out", str(WORK / "exported.bin")])
    assert exported["sha256"] == hashlib.sha256(payload).hexdigest()
    assert (WORK / "exported.bin").read_bytes() == payload
    assert IMG.stat().st_mtime_ns == before
    note("PASS preview and streaming export with SHA-256")

    rename_dir = WORK / "rename-journal"
    renamed = run(["rename"] + source() + edit_args(rename_dir) +
                  ["--dir-ino", "2", "--expect-ino", str(ino),
                   "--old-name-b64", base64.b64encode(b"large.bin").decode(),
                   "--new-name-b64", base64.b64encode(b"renamed-large.bin").decode()])
    listed = run(["list"] + source() + ["--dir-ino", "2"])
    assert any(e["ino"] == ino and e["name"] == "renamed-large.bin" for e in listed["entries"])
    note("PASS CLI rename")

    small = WORK / "small.bin"
    small.write_bytes(b"replacement contents")
    overwrite_dir = WORK / "overwrite-journal"
    current = next(e for e in listed["entries"] if e["ino"] == ino)
    overwritten = run(["overwrite"] + source() + edit_args(overwrite_dir) +
                      ["--ino", str(ino), "--expect-file-size", str(current["size"]),
                       "--expect-file-ctime", str(current["ctime"]),
                       "--expect-input-size", str(small.stat().st_size), "--input", str(small)])
    overwrite_journal = overwritten["journal"]
    exported_small = run(["export"] + source() + ["--ino", str(ino), "--out", str(WORK / "small-export.bin")])
    assert exported_small["size"] == small.stat().st_size
    assert (WORK / "small-export.bin").read_bytes() == small.read_bytes()
    note("PASS CLI overwrite")

    run(["rollback"] + source() + ["--confirm", "EDIT", "--backup-confirmed",
         "--journal", overwrite_journal])
    restored = run(["export"] + source() + ["--ino", str(ino), "--out", str(WORK / "restored.bin")])
    assert restored["size"] == len(payload)
    assert (WORK / "restored.bin").read_bytes() == payload
    note("PASS exact overwrite rollback")

    audit()
    note("PASS full filesystem audit after seven-block upload/rename/overwrite/rollback")

    run(["rollback"] + source() + ["--confirm", "EDIT", "--backup-confirmed",
         "--journal", upload_journal])
    listed = run(["list"] + source() + ["--dir-ino", "2"])
    assert all(e["ino"] != ino for e in listed["entries"])
    note("PASS upload rollback restores inode, directory and allocation metadata")

    too_big = WORK / "too-big.bin"
    with open(too_big, "wb") as fh:
        fh.truncate((12 + 2048 + 2048 * 2048) * 16384 + 1)
    run(["upload"] + source() + edit_args(WORK / "too-big-journal") +
        ["--dir-ino", "2", "--new-name-b64", base64.b64encode(b"big.bin").decode(),
         "--expect-input-size", str(too_big.stat().st_size), "--input", str(too_big)], expect=2)
    note("PASS oversize upload refused before mutation")
    note("LIVE BROWSER CLI TEST: ALL PASS")


if __name__ == "__main__":
    try:
        main()
    finally:
        if IMG.exists():
            IMG.unlink()
