# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Synthetic atomic file/recursive-delete tests; never touches physical disks."""
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import struct
import subprocess
import sys

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import ps3_drive_migrator as M
import ufs2
import ufs2_edit

WORK = Path(os.environ.get("PS3_DELETE_TEST_WORK", str(HERE / "dev" / "delete-test-work")))
IMG = WORK / "synthetic.img"
CLI = HERE / "live_browser.py"
KEY = WORK / "test-key.bin"
BSIZE = 16384
KEYS = None


def source_args():
    return ["--image", str(IMG), "--key", str(KEY)]


def edit_args(journal):
    return ["--confirm", "EDIT", "--backup-confirmed", "--journal-dir", str(journal)]


def run(command, expect=0):
    proc = subprocess.run([sys.executable, "-u", str(CLI)] + command,
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=120)
    if proc.returncode != expect:
        raise AssertionError((proc.returncode, proc.stdout[-12000:], proc.stderr[-12000:]))
    lines = [line for line in proc.stdout.splitlines() if line.lstrip().startswith("{")]
    return json.loads(lines[-1]) if lines else proc.stdout


def b64(name):
    return base64.b64encode(name).decode("ascii")


def delete_cli(parent, name, ino, kind, journal, expect=0):
    return run(["delete"] + source_args() + edit_args(journal) +
               ["--dir-ino", str(parent), "--name-b64", b64(name),
                "--expect-ino", str(ino), "--expect-kind", kind], expect=expect)


def rollback(journal):
    return run(["rollback"] + source_args() + ["--confirm", "EDIT", "--backup-confirmed",
                                               "--journal", str(journal)])


def payload(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(hashlib.shake_256(b"delete-tree" + str(path).encode()).digest(size))


def file_sha(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def image_sha():
    return file_sha(IMG)


def open_fs(writable=False):
    return ufs2.open_ufs_image(str(IMG), KEYS, "nand", writable=writable)


def allocation_signature():
    fs = open_fs()
    try:
        rows = []
        for cg in range(fs.ncg):
            h = fs.cg_header(cg)
            rows.append((cg, h["ndir"], h["nbfree"], h["nifree"], h["nffree"],
                         hashlib.sha256(h["raw"]).hexdigest()))
        return fs.cstotal, rows
    finally:
        fs.drive.close()


def assert_tree_freed(details):
    fs = open_fs()
    try:
        for ino in details:
            cg, idx = divmod(ino, fs.ipg)
            assert not fs.inode_used(cg, idx), ino
            assert fs.read_inode_raw(ino) == bytes(256), ino
    finally:
        fs.drive.close()


def audit(label):
    out = WORK / (label + "-audit.txt")
    proc = subprocess.run([sys.executable, str(HERE / "preboot_audit.py"),
                           "--image", str(IMG), "--key", str(KEY), "--out", str(out)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert proc.returncode == 0, (proc.stdout[-6000:], proc.stderr[-6000:], out.read_text(encoding="utf-8"))
    print("PASS audit", label, flush=True)


def export_compare(ino, source, label):
    out = WORK / (label + ".out")
    if out.exists():
        out.unlink()
    got = run(["export"] + source_args() + ["--ino", str(ino), "--out", str(out)])
    assert got["sha256"] == file_sha(source) == file_sha(out)


def main():
    global KEYS
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    KEY.write_bytes(bytes(range(48)))
    with open(IMG, "wb") as fh:
        fh.truncate(800_000_000)
    KEYS = M.load_key_material(str(KEY))["keys"]
    drive = M.FileDrive(str(IMG))
    try:
        M.format_ps3_target(drive, IMG.stat().st_size,
                            M.ps3_layout(IMG.stat().st_size // 512, cache_len=8),
                            "nand", KEYS, None, None, copy_vflash=False, copy_cache=False, progress=None)
    finally:
        drive.close()
    print("PASS synthetic image formatted", flush=True)

    # Surviving siblings on either side of the selected root directory.
    for sibling in (b"before.bin", b"after.bin"):
        source = WORK / (sibling.decode() + ".source")
        payload(source, 119)
        run(["upload"] + source_args() + edit_args(WORK / (sibling.decode() + "-journal")) +
            ["--dir-ino", "2", "--new-name-b64", b64(sibling),
             "--expect-input-size", str(source.stat().st_size), "--input", str(source)])

    host = WORK / "host-tree"
    (host / "empty").mkdir(parents=True)
    (host / "many").mkdir()
    (host / "deep" / "a" / "b" / "c").mkdir(parents=True)
    sizes = {"zero": 0, "tiny": 17, "direct": 12345,
             "single": 13 * BSIZE + 17, "double": 2061 * BSIZE + 23}
    for name, size in sizes.items():
        payload(host / name, size)
    payload(host / "deep" / "a" / "b" / "c" / "leaf.bin", 331)
    for i in range(80):
        (host / "many" / (f"{i:03d}-" + "n" * 180)).write_bytes(bytes([i % 256]) * (i % 7))

    tree = run(["upload-folder"] + source_args() + edit_args(WORK / "tree-upload-journal") +
               ["--dir-ino", "2", "--input-dir", str(host), "--new-name-b64", b64(b"imported")])
    assert tree["directories"] == 7
    dir_inos = {detail["path"]: detail["ino"] for detail in tree["directory_details"]}
    file_inos = {detail["path"]: detail["ino"] for detail in tree["files"]}
    assert len(file_inos) == 86
    root_list = run(["list"] + source_args() + ["--dir-ino", "2"])["entries"]
    assert [e["name"] for e in root_list] == ["imported", "after.bin", "before.bin"] or {
        e["name"] for e in root_list} == {"imported", "after.bin", "before.bin"}
    print("PASS mixed recursive fixture uploaded", flush=True)

    # Exercise the file interface for zero/tiny/direct/single/double layouts,
    # including exact manual restoration before testing whole-tree deletion.
    for name in sizes:
        path = "imported/" + name
        parent_path = str(PurePosixPath(path).parent)
        ino = file_inos[path]
        parent = dir_inos[parent_path]
        before_alloc = allocation_signature()
        result = delete_cli(parent, name.encode(), ino, "file", WORK / ("single-" + name + "-journal"))
        assert result["ok"] and result["deleted"] and result["files"] == 1
        assert result["directories"] == 0 and result["bytes"] == sizes[name]
        assert result["ino"] == ino and result["path"] == path.split("/")[-1]
        assert_tree_freed([ino])
        listed = run(["list"] + source_args() + ["--dir-ino", str(parent)])["entries"]
        assert all(e["ino"] != ino for e in listed)
        rollback(result["journal"])
        assert allocation_signature() == before_alloc
        export_compare(ino, host / name, "single-rollback-" + name)
        print("PASS single", name, "delete/manual rollback", flush=True)

    # One selected folder is one journal/commit unit covering every descendant.
    all_inos = list(file_inos.values()) + list(dir_inos.values())
    before_alloc = allocation_signature()
    before_image = image_sha()
    recursive = delete_cli(2, b"imported", dir_inos["imported"], "directory",
                           WORK / "recursive-journal")
    assert recursive["ok"] and recursive["deleted"]
    assert recursive["files"] == 86 and recursive["directories"] == 7
    assert recursive["bytes"] == sum(sizes.values()) + 331 + sum(i % 7 for i in range(80))
    assert_tree_freed(all_inos)
    root_after = run(["list"] + source_args() + ["--dir-ino", "2"])["entries"]
    assert {e["name"] for e in root_after} == {"before.bin", "after.bin"}
    for sibling in (b"before.bin", b"after.bin"):
        export_compare(next(e["ino"] for e in root_after if e["name"] == sibling.decode()),
                       WORK / (sibling.decode() + ".source"), "surviving-" + sibling.decode())
    audit("recursive-post-delete")
    rollback(recursive["journal"])
    assert allocation_signature() == before_alloc
    assert image_sha() == before_image, "manual rollback did not restore the exact encrypted image"
    for path, ino in file_inos.items():
        export_compare(ino, host / path[len("imported/"):], "tree-rollback-" + hashlib.sha256(path.encode()).hexdigest()[:12])
    audit("recursive-manual-rollback")
    print("PASS recursive tree/post-audit/exact manual rollback/full exports", flush=True)

    # Sparse regular files own no fragments for holes and must still roll back.
    sparse_source = WORK / "sparse.source"
    payload(sparse_source, 2 * BSIZE + 29)
    sparse_upload = run(["upload"] + source_args() + edit_args(WORK / "sparse-upload-journal") +
                        ["--dir-ino", "2", "--new-name-b64", b64(b"sparse.bin"),
                         "--expect-input-size", str(sparse_source.stat().st_size), "--input", str(sparse_source)])
    sparse_ino = sparse_upload["ino"]
    fs = open_fs(True)
    try:
        sparse_inode = fs.get_inode(sparse_ino)
        hole_frag = sparse_inode["db"][0]
        raw = bytearray(fs.read_inode_raw(sparse_ino))
        struct.pack_into(">Q", raw, 0x70, 0)
        struct.pack_into(">q", raw, 0x18, sparse_inode["blocks512"] - 32)
        fs.write_inode_raw(sparse_ino, bytes(raw))
        # Turn the first data block into a genuine sparse hole, not an allocated
        # orphan: free its fragments and reconcile all allocation metadata.
        cg, local = divmod(hole_frag, fs.fpg)
        h = fs.cg_header(cg)
        hdr = bytearray(h["raw"])
        old_totals = fs.cstotal
        for frag_local in range(local, local + fs.frag_per_block):
            hdr[h["freeoff"] + (frag_local >> 3)] |= 1 << (frag_local & 7)
        nb, ni_free, nf = ufs2_edit.UfsEditor._rebuild_cg_counts(fs, hdr, h)
        fs.queue_write(fs.frag_abs_byte(cg * fs.fpg + fs.cblkno), bytes(hdr))
        cs_byte = fs.ud * 512 + fs.csaddr * fs.fsize + cg * 16
        fs.queue_write(cs_byte, struct.pack(">iiii", h["ndir"], nb, ni_free, nf))
        totals = (old_totals[0], old_totals[1] + nb - h["nbfree"],
                  old_totals[2], old_totals[3] + nf - h["nffree"])
        sb = bytearray(fs._sb_raw)
        struct.pack_into(">qqqq", sb, 0x3F0, *totals)
        fs.queue_write((fs.ud + 128) * 512, bytes(sb[:8192]))
        fs.flush_writes()
        sparse_expected = fs.read_file(sparse_ino)
        assert sparse_expected[:BSIZE] == bytes(BSIZE)
    finally:
        fs.drive.close()
    audit("sparse-valid-before-delete")
    sparse_alloc = allocation_signature()
    sparse = delete_cli(2, b"sparse.bin", sparse_ino, "file", WORK / "sparse-delete-journal")
    assert_tree_freed([sparse_ino])
    audit("sparse-post-delete")
    rollback(sparse["journal"])
    assert allocation_signature() == sparse_alloc
    fs = open_fs()
    try:
        assert fs.read_file(sparse_ino) == sparse_expected
    finally:
        fs.drive.close()
    audit("sparse-manual-rollback")
    print("PASS sparse delete and exact rollback", flush=True)

    # First/middle/last records, long names and a fragment-first record are
    # unlinked in place and then restored without moving surviving entries.
    boundary_host = WORK / "boundary-host"
    boundary_host.mkdir()
    for i in range(90):
        (boundary_host / (f"row-{i:03d}-" + "x" * 180)).write_bytes(b"")
    boundary_tree = run(["upload-folder"] + source_args() + edit_args(WORK / "boundary-upload-journal") +
                        ["--dir-ino", "2", "--input-dir", str(boundary_host),
                         "--new-name-b64", b64(b"boundaries")])
    boundary_ino = boundary_tree["directory_details"][0]["ino"]
    fs = open_fs()
    try:
        entries, ok, bad = fs.read_dir(boundary_ino)
        assert ok, bad
        live = [e for e in entries if e["name_raw"] not in (b".", b"..")]
        choices = [live[0], live[len(live) // 2], live[-1]]
        fragment_first = [e for e in live if e["block_off"] % 4096 == 0]
        assert fragment_first, "fixture did not create a fragment-first record"
        choices.append(fragment_first[0])
    finally:
        fs.drive.close()
    seen = set()
    for index, entry in enumerate(choices):
        if entry["block_off"] in seen:
            continue
        seen.add(entry["block_off"])
        before_alloc = allocation_signature()
        deleted = delete_cli(boundary_ino, entry["name_raw"], entry["ino"], "file",
                             WORK / f"boundary-delete-{index}-journal")
        fs = open_fs()
        try:
            _, ok, bad = fs.read_dir(boundary_ino)
            assert ok, bad
        finally:
            fs.drive.close()
        rollback(deleted["journal"])
        assert allocation_signature() == before_alloc
    audit("directory-record-boundaries")
    print("PASS first/middle/last/fragment-first/long-name record coalescing", flush=True)

    # Failure after the mutation flush must restore the whole selected tree.
    auto_host = WORK / "auto-host"
    (auto_host / "nested" / "empty").mkdir(parents=True)
    payload(auto_host / "nested" / "leaf", 5000)
    auto_tree = run(["upload-folder"] + source_args() + edit_args(WORK / "auto-upload-journal") +
                    ["--dir-ino", "2", "--input-dir", str(auto_host), "--new-name-b64", b64(b"auto-tree")])
    auto_root = auto_tree["directory_details"][0]["ino"]
    auto_alloc = allocation_signature()
    auto_journal = WORK / "automatic-delete-journal"
    fs = open_fs(True)
    try:
        editor = ufs2_edit.UfsEditor(fs, auto_journal)
        original_flush = fs.flush_writes
        armed = [True]

        def fail_after_flush():
            original_flush()
            if armed[0]:
                armed[0] = False
                raise ufs2.UfsError("injected post-mutation flush failure")

        fs.flush_writes = fail_after_flush
        try:
            editor.delete(2, b"auto-tree", auto_root, "directory")
        except ufs2_edit.EditError as exc:
            assert "rolled back" in str(exc), str(exc)
        else:
            raise AssertionError("automatic delete fault injection did not fail")
    finally:
        fs.drive.close()
    assert allocation_signature() == auto_alloc
    records = [json.loads(line) for path in auto_journal.glob("*.jsonl")
               for line in path.read_text(encoding="utf-8").splitlines() if line]
    assert any(rec.get("op") == "rollback" and rec.get("automatic") is True for rec in records)
    audit("recursive-automatic-rollback")
    print("PASS post-mutation failure automatic whole-tree rollback", flush=True)

    # Invalid identity/kind/root and corrupt hardlink/triple/cycle layouts are
    # all preflight refusals with byte-identical source images.
    preflight_source = WORK / "preflight.source"
    payload(preflight_source, 100)
    preflight_file = run(["upload"] + source_args() + edit_args(WORK / "preflight-upload-journal") +
                         ["--dir-ino", "2", "--new-name-b64", b64(b"preflight.bin"),
                          "--expect-input-size", "100", "--input", str(preflight_source)])["ino"]
    simple_cases = [(2, b".", preflight_file, "file"),
                    (2, b"preflight.bin", preflight_file + 1, "file"),
                    (2, b"preflight.bin", preflight_file, "directory"),
                    (2, b"preflight.bin", 2, "file")]
    for index, (parent, name, ino, kind) in enumerate(simple_cases):
        before = image_sha()
        delete_cli(parent, name, ino, kind, WORK / f"invalid-{index}-journal", expect=2)
        assert image_sha() == before
    print("PASS invalid name/inode/kind/root preflights are byte-identical", flush=True)

    def corrupt_preflight(label, corrupt, name, ino, kind):
        fs = open_fs(True)
        try:
            restore = corrupt(fs)
            fs.flush_writes()
        finally:
            fs.drive.close()
        before = image_sha()
        fs = open_fs(True)
        try:
            try:
                ufs2_edit.UfsEditor(fs, WORK / (label + "-journal")).delete(2, name, ino, kind)
            except ufs2_edit.EditError:
                pass
            else:
                raise AssertionError(label + " was not refused")
        finally:
            fs.drive.close()
        assert image_sha() == before, label + " mutated during preflight"
        fs = open_fs(True)
        try:
            restore(fs)
            fs.flush_writes()
        finally:
            fs.drive.close()

    def hardlink(fs):
        raw = bytearray(fs.read_inode_raw(preflight_file))
        original = bytes(raw)
        struct.pack_into(">h", raw, 2, 2)
        fs.write_inode_raw(preflight_file, bytes(raw))
        return lambda later: later.write_inode_raw(preflight_file, original)

    def triple(fs):
        raw = bytearray(fs.read_inode_raw(preflight_file))
        original = bytes(raw)
        struct.pack_into(">Q", raw, 0xE0, 1)
        fs.write_inode_raw(preflight_file, bytes(raw))
        return lambda later: later.write_inode_raw(preflight_file, original)

    corrupt_preflight("hardlink", hardlink, b"preflight.bin", preflight_file, "file")
    corrupt_preflight("triple", triple, b"preflight.bin", preflight_file, "file")
    print("PASS hardlink/triple preflights are byte-identical", flush=True)

    cycle_host = WORK / "cycle-host"
    cycle_host.mkdir()
    (cycle_host / "child").write_bytes(b"child")
    cycle_tree = run(["upload-folder"] + source_args() + edit_args(WORK / "cycle-upload-journal") +
                     ["--dir-ino", "2", "--input-dir", str(cycle_host), "--new-name-b64", b64(b"cycle")])
    cycle_ino = cycle_tree["directory_details"][0]["ino"]

    def cycle(fs):
        entries, ok, bad = fs.read_dir(cycle_ino)
        assert ok, bad
        entry = next(e for e in entries if e["name_raw"] == b"child")
        original_entry = bytes(entry["ino"].to_bytes(4, "big")) + bytes([entry["dtype"]])
        original_inode = fs.read_inode_raw(cycle_ino)
        frag, frag_off = ufs2_edit._entry_file_frag(fs, cycle_ino, entry["block_off"])
        absolute = fs.frag_abs_byte(frag) + frag_off
        fs.queue_write(absolute, cycle_ino.to_bytes(4, "big"))
        fs.queue_write(absolute + 6, b"\x04")
        raw = bytearray(original_inode)
        struct.pack_into(">h", raw, 2, 3)
        fs.write_inode_raw(cycle_ino, bytes(raw))

        def restore(later):
            later.queue_write(absolute, original_entry[:4])
            later.queue_write(absolute + 6, original_entry[4:])
            later.write_inode_raw(cycle_ino, original_inode)

        return restore

    corrupt_preflight("cycle", cycle, b"cycle", cycle_ino, "directory")
    audit("cycle-preflight-restored")
    print("PASS cycle preflight is byte-identical", flush=True)
    print("LIVE BROWSER DELETE TEST: ALL PASS", flush=True)


if __name__ == "__main__":
    try:
        main()
    finally:
        if WORK.exists():
            shutil.rmtree(WORK)
