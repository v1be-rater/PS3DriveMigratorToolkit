# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Synthetic atomic batch/recursive-folder upload tests; never touches disks."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import ps3_drive_migrator as M
import ufs2
import ufs2_edit

WORK = HERE / "dev" / "tree-upload-test-work"
IMG = WORK / "synthetic.img"
CLI = HERE / "live_browser.py"
KEY = WORK / "test-key.bin"
BSIZE = 16384


def source_args():
    return ["--image", str(IMG), "--key", str(KEY)]


def edit_args(journal):
    return ["--confirm", "EDIT", "--backup-confirmed", "--journal-dir", str(journal)]


def run(command, expect=0):
    global LAST_RUN
    proc = subprocess.run([sys.executable, "-u", str(CLI)] + command,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    LAST_RUN = proc.stdout
    if proc.returncode != expect:
        raise AssertionError((proc.returncode, proc.stdout[-10000:], proc.stderr[-10000:]))
    lines = [line for line in proc.stdout.splitlines() if line.lstrip().startswith("{")]
    return json.loads(lines[-1]) if lines else proc.stdout


def payload(path, size):
    path.write_bytes(b"".join(hashlib.shake_256(b"tree" + off.to_bytes(8, "big")).digest(min(65536, size - off))
                              for off in range(0, size, 65536)))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def audit(label):
    out = WORK / (label + "-audit.txt")
    proc = subprocess.run([sys.executable, str(HERE / "preboot_audit.py"),
                           "--image", str(IMG), "--key", str(KEY), "--out", str(out)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert proc.returncode == 0, (proc.stdout[-5000:], proc.stderr[-5000:], out.read_text(encoding="utf-8"))
    print("PASS audit", label, flush=True)


def main():
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    KEY.write_bytes(bytes(range(48)))
    with open(IMG, "wb") as fh:
        fh.truncate(8_053_063_680)
    keys = M.load_key_material(str(KEY))["keys"]
    drive = M.FileDrive(str(IMG))
    try:
        M.format_ps3_target(drive, IMG.stat().st_size, M.ps3_layout(IMG.stat().st_size // 512),
                            "nand", keys, None, None, copy_vflash=False, copy_cache=False, progress=None)
    finally:
        drive.close()
    print("PASS synthetic image formatted", flush=True)

    # Mixed zero/direct/single/double files share one parent-tail rewrite.
    sources = WORK / "batch-sources"
    sources.mkdir()
    specs = []
    manifest = {"files": []}
    for name, size in [("zero", 0), ("direct", 12345), ("single", 13 * BSIZE + 17),
                       ("double", 2061 * BSIZE + 23)]:
        path = sources / name
        payload(path, size)
        specs.append((name, path))
        manifest["files"].append({"input": str(path), "expect_input_size": size,
                                  "new_name_b64": base64.b64encode(name.encode()).decode()})
    manifest_path = WORK / "batch.json"
    # Windows GUI clients may persist JSON with a UTF-8 BOM; it must be accepted.
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8-sig")
    duplicate_path = WORK / "duplicate.json"
    duplicate_path.write_text(json.dumps({"files": [manifest["files"][0], manifest["files"][0]]}), encoding="utf-8")
    before = IMG.stat().st_mtime_ns
    run(["upload-batch"] + source_args() + edit_args(WORK / "duplicate-journal") +
        ["--dir-ino", "2", "--manifest", str(duplicate_path)], expect=2)
    assert IMG.stat().st_mtime_ns == before
    result = run(["upload-batch"] + source_args() + edit_args(WORK / "batch-journal") +
                 ["--dir-ino", "2", "--manifest", str(manifest_path)])
    assert result["ok"] and result["uploaded"] and len(result["files"]) == 4
    total_size = sum(path.stat().st_size for _, path in specs)
    assert f"PROGRESS hash 1.000000 {total_size} {total_size}" in LAST_RUN
    assert f"PROGRESS write 1.000000 {total_size} {total_size}" in LAST_RUN
    assert f"PROGRESS verify 1.000000 {total_size} {total_size}" in LAST_RUN
    before = IMG.stat().st_mtime_ns
    run(["upload-batch"] + source_args() + edit_args(WORK / "collision-journal") +
        ["--dir-ino", "2", "--manifest", str(manifest_path)], expect=2)
    assert IMG.stat().st_mtime_ns == before
    for name, path in specs:
        detail = next(row for row in result["files"] if row["path"] == name)
        exported = WORK / (name + ".out")
        got = run(["export"] + source_args() + ["--ino", str(detail["ino"]), "--out", str(exported)])
        assert got["sha256"] == sha(path) == sha(exported)
    audit("batch-post")
    run(["rollback"] + source_args() + ["--confirm", "EDIT", "--backup-confirmed",
         "--journal", result["journal"]])
    assert not run(["list"] + source_args() + ["--dir-ino", "2"])["entries"]
    audit("batch-rollback")
    print("PASS mixed atomic batch/export/manual rollback", flush=True)

    # Links/reparse points are rejected before any target mutation when the
    # host permits creating a test symlink (some Windows configurations do not).
    link_tree = WORK / "link-tree"
    link_tree.mkdir()
    (link_tree / "real").write_bytes(b"real")
    try:
        (link_tree / "link").symlink_to(link_tree / "real")
    except OSError:
        print("SKIP host symlink creation privilege unavailable", flush=True)
    else:
        before = IMG.stat().st_mtime_ns
        run(["upload-folder"] + source_args() + edit_args(WORK / "link-journal") +
            ["--dir-ino", "2", "--input-dir", str(link_tree),
             "--new-name-b64", base64.b64encode(b"links").decode()], expect=2)
        assert IMG.stat().st_mtime_ns == before

    # Empty, nested and deep directories plus enough entries to grow new dirs.
    host = WORK / "host-tree"
    (host / "empty").mkdir(parents=True)
    (host / "many").mkdir()
    (host / "deep" / "a" / "b" / "c").mkdir(parents=True)
    payload(host / "deep" / "a" / "b" / "c" / "leaf.bin", 13 * BSIZE + 9)
    for i in range(90):
        (host / "many" / (f"{i:03d}-" + "n" * 40)).write_bytes(bytes([i]) * (i % 11))
    tree_result = run(["upload-folder"] + source_args() + edit_args(WORK / "folder-journal") +
                      ["--dir-ino", "2", "--input-dir", str(host),
                       "--new-name-b64", base64.b64encode(b"imported").decode()])
    assert tree_result["ok"] and tree_result["directories"] == 7
    root_ino = tree_result["directory_details"][0]["ino"]
    root_list = run(["list"] + source_args() + ["--dir-ino", str(root_ino)])
    assert {e["name"] for e in root_list["entries"]} == {"empty", "many", "deep"}
    for index, detail in enumerate(tree_result["files"]):
        relative = detail["path"][len("imported/"):]
        exported = WORK / "tree-exports" / f"{index:03d}.out"
        got = run(["export"] + source_args() + ["--ino", str(detail["ino"]), "--out", str(exported)])
        assert got["sha256"] == sha(host / relative) == sha(exported)
    audit("folder-post")
    run(["rollback"] + source_args() + ["--confirm", "EDIT", "--backup-confirmed",
         "--journal", tree_result["journal"]])
    assert not run(["list"] + source_args() + ["--dir-ino", "2"])["entries"]
    audit("folder-rollback")
    print("PASS recursive empty/nested/deep tree/export/manual rollback", flush=True)

    def automatic_case(folder=False):
        journal = WORK / ("auto-folder-journal" if folder else "auto-batch-journal")
        fs = ufs2.open_ufs_image(str(IMG), keys, "nand", writable=True)
        try:
            editor = ufs2_edit.UfsEditor(fs, journal)
            first = b"first atomic payload" * 100
            common = {"size": len(first), "sha256": hashlib.sha256(first).hexdigest(),
                      "source": io.BytesIO(first)}
            expected_later = b"later payload"
            later = {"size": len(expected_later), "sha256": hashlib.sha256(expected_later).hexdigest(),
                     "source": io.BytesIO(b"X" * len(expected_later))}
            try:
                if folder:
                    tree = {"files": [{"name": b"first", **common}],
                            "dirs": [{"name": b"nested", "files": [{"name": b"later", **later}], "dirs": []}]}
                    editor.upload_folder(2, b"auto-tree", tree)
                else:
                    editor.upload_batch(2, [{"name": b"first", **common}, {"name": b"later", **later}])
            except ufs2_edit.EditError as exc:
                assert "rolled back" in str(exc), str(exc)
            else:
                raise AssertionError("later-file fault injection did not fail")
        finally:
            fs.drive.close()
        records = [json.loads(line) for path in journal.glob("*.jsonl")
                   for line in path.read_text(encoding="utf-8").splitlines() if line]
        assert any(rec.get("op") == "rollback" and rec.get("automatic") is True for rec in records)
        assert not run(["list"] + source_args() + ["--dir-ino", "2"])["entries"]
        audit("auto-folder-rollback" if folder else "auto-batch-rollback")

    automatic_case(False)
    automatic_case(True)
    print("PASS later batch/nested source failures roll back earlier writes", flush=True)

    # Fill every existing-parent direct block, then prove unsupported indirect
    # growth is a preflight refusal and the entire large insertion rolls back.
    growth_journal = WORK / "growth-journal"
    fs = ufs2.open_ufs_image(str(IMG), keys, "nand", writable=True)
    try:
        editor = ufs2_edit.UfsEditor(fs, growth_journal)
        many = [{"name": (f"row-{i:04d}-" + "x" * 210).encode(), "size": 0,
                 "sha256": hashlib.sha256(b"").hexdigest(), "source": io.BytesIO(b"")}
                for i in range(760)]
        grown = editor.upload_batch(2, many)
        root = fs.get_inode(2)
        assert len(list(fs.block_pointers(root))) == 12
        before = IMG.stat().st_mtime_ns
        try:
            editor.upload_batch(2, [{"name": f"needs-indirect-{i}-" .encode() + b"z" * 220, "size": 0,
                                     "sha256": hashlib.sha256(b"").hexdigest(), "source": io.BytesIO(b"")}
                                    for i in range(100)])
        except ufs2_edit.EditError as exc:
            assert "indirect" in str(exc) or "noncontiguous" in str(exc), str(exc)
        else:
            raise AssertionError("unsupported existing-parent growth was not refused")
        assert IMG.stat().st_mtime_ns == before
        journal_path = grown["journal"]
    finally:
        fs.drive.close()
    audit("direct-parent-growth")
    fs = ufs2.open_ufs_image(str(IMG), keys, "nand", writable=True)
    try:
        ufs2_edit.UfsEditor(fs, growth_journal, journal_path=journal_path).rollback_last()
    finally:
        fs.drive.close()
    assert not run(["list"] + source_args() + ["--dir-ino", "2"])["entries"]
    audit("direct-parent-growth-rollback")
    print("PASS direct parent growth, unsupported-growth refusal and rollback", flush=True)
    print("TREE UPLOAD TEST: ALL PASS", flush=True)


if __name__ == "__main__":
    try:
        main()
    finally:
        if WORK.exists():
            shutil.rmtree(WORK)
