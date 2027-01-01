# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Editor round-trip test on a THROWAWAY formatted image. Never touches real disks.
Run: python dev\\test_editor.py
"""
import sys, os, shutil, struct
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import ps3_drive_migrator as M
import ufs2, ufs2_edit

IMG = os.path.join(HERE, "dev", "editor_test.img")
KEY = os.path.join(HERE, "dev", "editor-test-key.bin")
with open(KEY, "wb") as key_file:
    key_file.write(bytes(range(48)))
KEYS = M.load_key_material(KEY)["keys"]

def fresh():
    if os.path.exists(IMG):
        os.remove(IMG)
    total = 8053063680
    with open(IMG, "wb") as fh:
        fh.truncate(total)
    lay = M.ps3_layout(total // 512)
    drv = M.FileDrive(IMG)
    try:
        M.format_ps3_target(drv, total, lay, "nand", KEYS, None, None,
                            copy_vflash=False, copy_cache=False, progress=None)
    finally:
        drv.close()
    print("formatted test image", lay["ncg"], "CGs, userdata_start", lay["userdata_start"])

def reopen(writable):
    return ufs2.open_ufs_image(IMG, KEYS, "nand", writable=writable)

def check(cond, name, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ((" :: " + str(detail)) if detail else ""))
    return cond

ok = True
fresh()

# 1) read-only mount refuses writes
fs = reopen(False)
root_ents, okd, _ = fs.read_dir(2)
ok &= check(len(root_ents) >= 2, "read-only root dir readable", len(root_ents))
try:
    fs.queue_write(0, b"\x00" * 512)
    ok &= check(False, "read-only refuses queue_write")
except Exception as e:
    ok &= check(True, "read-only refuses queue_write", e)

# 2) writable: upload a file into /tmp... use root for simplicity
fs2 = reopen(True)
ed = ufs2_edit.UfsEditor(fs2, os.path.join(HERE, "dev", "editor_journal"))
data = b"Hello Toolkit editor!\n" * 100
r = ed.upload(2, b"hello.txt", data)
print("upload:", r)
ok &= check(r.get("uploaded") is True, "upload succeeded", r)
ino = r["ino"]
# reopen read-only and verify content + dir entry
fs3 = reopen(False)
got = fs3.read_file(ino)
ok &= check(got == data, "uploaded content round-trips", (len(got), got[:30]))
ents, okd, _ = fs3.read_dir(2)
names = [e["name"] for e in ents]
ok &= check("hello.txt" in names, "hello.txt listed in root", names[:6])

# 3) rename
fs4 = reopen(True)
ed4 = ufs2_edit.UfsEditor(fs4, os.path.join(HERE, "dev", "editor_journal"))
r = ed4.rename(2, b"hello.txt", b"renamed.txt")
print("rename:", r)
fs5 = reopen(False)
ents, _, _ = fs5.read_dir(2)
names = [e["name"] for e in ents]
ok &= check("renamed.txt" in names and "hello.txt" not in names, "rename visible", names[:8])

# 4) overwrite (shrink) + rollback-last restores
fs6 = reopen(True)
ed6 = ufs2_edit.UfsEditor(fs6, os.path.join(HERE, "dev", "editor_journal"))
cur = fs6.read_file(ino)
r = ed6.overwrite_file(ino, b"short")
overwrite_journal = r["journal"]
print("overwrite:", r)
fs7 = reopen(False)
ok &= check(fs7.read_file(ino) == b"short", "overwrite applied")
fs8 = reopen(True)
ed8 = ufs2_edit.UfsEditor(fs8, os.path.join(HERE, "dev", "editor_journal"), journal_path=overwrite_journal)
n = ed8.rollback_last()
print("rollback sectors:", n)
fs9 = reopen(False)
ok &= check(fs9.read_file(ino) == cur, "rollback restored original bytes", fs9.read_file(ino)[:20])

# 5) a fragment-tail overwrite must not clobber the adjacent file
fsn = reopen(True)
edn = ufs2_edit.UfsEditor(fsn, os.path.join(HERE, "dev", "editor_journal"))
neighbor_data = bytes(range(256)) * 16
neighbor_ino = edn.upload(2, b"neighbor.bin", neighbor_data)["ino"]
tail_result = edn.overwrite_file(ino, b"tiny")
fsc = reopen(False)
ok &= check(fsc.read_file(neighbor_ino) == neighbor_data,
            "fragment-tail overwrite preserves neighboring file")
fsr = reopen(True)
edr = ufs2_edit.UfsEditor(fsr, os.path.join(HERE, "dev", "editor_journal"),
                         journal_path=tail_result["journal"])
edr.rollback_last()

# 6) overwrite-too-big refused
fs10 = reopen(True)
ed10 = ufs2_edit.UfsEditor(fs10, os.path.join(HERE, "dev", "editor_journal"))
try:
    ed10.overwrite_file(ino, b"x" * (10 * 1024 * 1024))
    ok &= check(False, "oversize overwrite refused")
except ufs2_edit.EditError as e:
    ok &= check(True, "oversize overwrite refused", str(e)[:100])

# 7) audit the edited image (fresh-format stale check must pass: inited==128 slots zero/free)
print("\n--- audit edited image ---")
import subprocess
r = subprocess.run([sys.executable, os.path.join(HERE, "preboot_audit.py"), "--image", IMG,
                    "--key", KEY,
                    "--out", os.path.join(HERE, "dev", "editor_audit.txt")],
                   capture_output=True, text=True)
print(r.stdout[-1500:])
print("audit exit:", r.returncode)
ok &= check(r.returncode == 0, "edited image passes preboot audit")

print("\nEDITOR TEST:", "ALL PASS" if ok else "FAILURES PRESENT")
# cleanup
for p in (IMG,):
    try: os.remove(p)
    except Exception: pass
sys.exit(0 if ok else 1)
