#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""JSON command-line backend for the native PS3 UFS2 Live Browser.

Read commands never open an image or physical disk writable. Edit commands
require explicit confirmation, a backup acknowledgement and a host-side journal;
physical edits additionally re-check identity and require an offline,
non-system, non-boot, unmounted disk.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import stat
import sys
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ps3_drive_migrator as M
import ufs2
import ufs2_edit

MAX_PREVIEW = 64 * 1024
EXPORT_CHUNK = 1024 * 1024


class BrowserError(Exception):
    pass


def _emit(value) -> None:
    print(json.dumps(value, ensure_ascii=True, separators=(",", ":")), flush=True)


def _display_name(raw: bytes) -> str:
    return raw.decode("utf-8", "replace")


def _kind(inode: dict) -> str:
    fmt = inode["mode"] & 0xF000
    return {0x4000: "directory", 0x8000: "file", 0xA000: "symlink"}.get(fmt, "other")


def _entry(fs, entry: dict) -> dict:
    inode = fs.get_inode(entry["ino"])
    raw = entry["name_raw"]
    return {
        "ino": entry["ino"], "name": _display_name(raw),
        "name_b64": base64.b64encode(raw).decode("ascii"),
        "kind": _kind(inode), "mode": inode["mode"], "nlink": inode["nlink"],
        "size": inode["size"], "mtime": inode["mtime"], "ctime": inode["ctime"],
        "blocks512": inode["blocks512"],
    }


def _open(args, keys: dict, writable: bool = False):
    if args.image:
        path = Path(args.image)
        if not path.is_file() or path.stat().st_size == 0 or path.stat().st_size % 512:
            raise BrowserError("source image must be an existing, nonempty, 512-byte-aligned raw image")
        modes = [args.crypto] if args.crypto != "auto" else ["nand", "nor"]
        errors = []
        for mode in modes:
            if mode == "nand" and not keys.get("cbc"):
                continue
            if mode == "nor" and not keys.get("xts_data"):
                continue
            try:
                return ufs2.open_ufs_image(str(path), keys, mode, writable=writable)
            except Exception as exc:
                errors.append(f"{mode}: {exc}")
        raise BrowserError("could not open PS3 filesystem (" + "; ".join(errors) + ")")
    if args.disk is None:
        raise BrowserError("choose --image or --disk")
    if writable:
        _check_physical_edit(args)
    else:
        _check_physical_identity(args)
    return ufs2.open_ufs_disk(args.disk, keys, mode=args.crypto, writable=writable)


def _check_physical_identity(args) -> None:
    if not M.is_admin():
        raise BrowserError("physical-disk access requires Administrator")
    if args.expect_size is None or not (args.expect_serial or "").strip() or not (args.expect_model or "").strip():
        raise BrowserError("physical access requires nonempty model, serial and capacity identity checks")
    info = M.drive_info(args.disk)
    if info["bytes"] != args.expect_size:
        raise BrowserError(f"disk identity changed: size is {info['bytes']}, expected {args.expect_size}")
    actual_serial = (info.get("serial") or "").strip()
    expected_serial = args.expect_serial.strip()
    if not actual_serial or actual_serial.casefold() != expected_serial.casefold():
        raise BrowserError("disk identity changed or serial is unavailable")
    model = ((info.get("vendor") or "") + " " + (info.get("product") or "")).strip()
    if not model or model != args.expect_model.strip():
        raise BrowserError("disk identity changed or model is unavailable")


def _check_physical_edit(args) -> None:
    _check_physical_identity(args)
    safety = M.disk_safety_info().get(args.disk)
    if not safety:
        raise BrowserError("could not re-verify Windows disk safety; refusing to edit")
    if safety.get("system") or safety.get("boot"):
        raise BrowserError("refusing to edit the Windows system/boot disk")
    if safety.get("letters") or safety.get("partitions"):
        raise BrowserError("disk has Windows letters/partitions; take the PS3 disk offline and unmounted first")
    if safety.get("offline") is not True:
        raise BrowserError("physical edit requires the selected PS3 disk to be OFFLINE in Windows")


def _require_edit_confirmation(args) -> None:
    if args.confirm != "EDIT":
        raise BrowserError("edit commands require --confirm EDIT")
    if not args.backup_confirmed:
        raise BrowserError("edit commands require --backup-confirmed and a current raw backup")
    if args.command == "rollback":
        if not args.journal:
            raise BrowserError("rollback requires --journal")
    elif not args.journal_dir:
        raise BrowserError("edit commands require --journal-dir")


def _list(fs, args) -> None:
    inode = fs.get_inode(args.dir_ino)
    if _kind(inode) != "directory":
        raise BrowserError(f"inode {args.dir_ino} is not a directory")
    entries, ok, bad = fs.read_dir(args.dir_ino)
    if not ok:
        raise BrowserError(f"directory records are damaged: {bad}")
    rows = [_entry(fs, e) for e in entries if e["name_raw"] not in (b".", b"..")]
    rows.sort(key=lambda r: (r["kind"] != "directory", r["name"].casefold(), r["ino"]))
    _emit({"ok": True, "dir_ino": args.dir_ino, "entries": rows})


def _regular(fs, ino: int) -> dict:
    inode = fs.get_inode(ino)
    if _kind(inode) != "file":
        raise BrowserError(f"inode {ino} is not a regular file ({_kind(inode)})")
    if inode["size"] < 0:
        raise BrowserError("negative file size")
    return inode


def _preview(fs, args) -> None:
    inode = _regular(fs, args.ino)
    if args.offset < 0 or args.length < 0 or args.length > MAX_PREVIEW:
        raise BrowserError(f"preview length must be 0-{MAX_PREVIEW} bytes and offset nonnegative")
    data = fs.read_file_range(args.ino, args.offset, min(args.length, inode["size"] - args.offset)) \
        if args.offset < inode["size"] else b""
    text = None
    if data and b"\x00" not in data:
        try:
            candidate = data.decode("utf-8")
            if all(ch.isprintable() or ch in "\r\n\t" for ch in candidate):
                text = candidate
        except UnicodeDecodeError:
            pass
    _emit({"ok": True, "ino": args.ino, "offset": args.offset, "size": inode["size"],
           "data_b64": base64.b64encode(data).decode("ascii"), "text": text})


def _export(fs, args) -> None:
    inode = _regular(fs, args.ino)
    out = Path(args.out).resolve()
    if args.image and out == Path(args.image).resolve():
        raise BrowserError("export output must not overwrite the source image")
    out.parent.mkdir(parents=True, exist_ok=True)
    part = Path(str(out) + ".part")
    if out.exists() or part.exists():
        raise BrowserError("export output already exists; choose a new filename (no-clobber is enforced)")
    if shutil.disk_usage(out.parent).free < inode["size"]:
        raise BrowserError("not enough free space for export")
    digest = hashlib.sha256()
    written = 0
    next_report = 0
    try:
        with open(part, "xb") as fh:
            for _, frag in fs.block_pointers(inode):
                block = fs.read_frags(frag, fs.bsize) if frag else bytes(fs.bsize)
                remaining = inode["size"] - written
                block = block[:min(len(block), remaining)]
                fh.write(block)
                digest.update(block)
                written += len(block)
                if written >= next_report or written == inode["size"]:
                    print(f"PROGRESS {written / max(1, inode['size']):.6f} {written} {inode['size']}", flush=True)
                    next_report = written + EXPORT_CHUNK * 8
            fh.flush()
            os.fsync(fh.fileno())
        if written != inode["size"]:
            raise BrowserError(f"short export: {written} of {inode['size']} bytes")
        # Atomic no-clobber finalization: os.replace could overwrite a file
        # created after the initial existence check.
        os.link(part, out)
        part.unlink()
    except Exception:
        try:
            part.unlink()
        except OSError:
            pass
        raise
    _emit({"ok": True, "exported": True, "ino": args.ino, "out": str(out),
           "size": written, "sha256": digest.hexdigest()})


def _source_identity(args, fs) -> dict:
    partition_sha256 = hashlib.sha256(fs.drive.read(0, 512)).hexdigest()
    if args.image:
        path = str(Path(args.image).resolve())
        st = os.stat(path)
        return {"kind": "image", "path": path, "size": st.st_size,
                "device": st.st_dev, "file_id": st.st_ino,
                "partition_sha256": partition_sha256}
    info = M.drive_info(args.disk)
    return {"kind": "disk", "model": ((info.get("vendor") or "") + " " + (info.get("product") or "")).strip(),
            "serial": (info.get("serial") or "").strip(), "size": info["bytes"],
            "partition_sha256": partition_sha256}


def _open_input(path: str, limit: int, expected_size: int):
    fh = open(path, "rb")
    try:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise BrowserError("edit input must be a regular file")
        if st.st_size != expected_size or st.st_size > limit:
            raise BrowserError(f"edit input changed or exceeds the {limit}-byte limit")
        return fh
    except Exception:
        fh.close()
        raise


def _read_input(path: str, limit: int, expected_size: int) -> bytes:
    with _open_input(path, limit, expected_size) as fh:
        data = fh.read(limit + 1)
    if len(data) != expected_size:
        raise BrowserError("edit input changed while it was being read")
    return data


def _hash_input(path: str, limit: int, expected_size: int):
    digest = hashlib.sha256()
    total = 0
    next_report = 0
    with _open_input(path, limit, expected_size) as fh:
        while True:
            chunk = fh.read(EXPORT_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
            if total >= next_report and total != expected_size:
                print(f"PROGRESS hash {total / max(1, expected_size):.6f} {total} {expected_size}", flush=True)
                next_report = total + EXPORT_CHUNK * 8
    if total != expected_size:
        raise BrowserError("edit input changed while it was being hashed")
    print(f"PROGRESS hash 1.000000 {total} {expected_size}", flush=True)
    return digest.hexdigest()


def _input_signature(st) -> dict:
    # Windows fstat reports ctime differently from lstat; device/file-id/size/
    # mtime are the stable cross-API identity and content-change checks.
    return {"device": st.st_dev, "file_id": st.st_ino, "size": st.st_size,
            "mtime_ns": st.st_mtime_ns}


def _open_stable_input(path: str, expected_size: int, signature: dict):
    fh = _open_input(path, ufs2_edit.MAX_UPLOAD_BYTES, expected_size)
    try:
        if _input_signature(os.fstat(fh.fileno())) != signature:
            raise BrowserError(f"edit input changed since its source scan: {path}")
        return fh
    except Exception:
        fh.close()
        raise


def _hash_upload_specs(specs) -> None:
    """Hash every file in deterministic order and retain stability identities."""
    total_bytes = sum(spec["size"] for spec in specs)
    done = 0
    next_report = 0
    for spec in specs:
        path = spec["input"]
        digest = hashlib.sha256()
        with _open_input(path, ufs2_edit.MAX_UPLOAD_BYTES, spec["size"]) as fh:
            signature = _input_signature(os.fstat(fh.fileno()))
            while True:
                chunk = fh.read(EXPORT_CHUNK)
                if not chunk:
                    break
                digest.update(chunk)
                done += len(chunk)
                if done >= next_report and done != total_bytes:
                    print(f"PROGRESS hash {done / max(1, total_bytes):.6f} {done} {total_bytes}", flush=True)
                    next_report = done + EXPORT_CHUNK * 8
            if _input_signature(os.fstat(fh.fileno())) != signature:
                raise BrowserError(f"edit input changed while it was being hashed: {path}")
        spec["sha256"] = digest.hexdigest()
        spec["signature"] = signature
    print(f"PROGRESS hash 1.000000 {done} {total_bytes}", flush=True)


def _reject_reparse(st, path: str) -> None:
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if getattr(st, "st_file_attributes", 0) & reparse:
        raise BrowserError(f"folder import rejects symlinks/junctions/reparse points: {path}")


def _scan_host_folder(root: Path) -> dict:
    """Complete deterministic lstat scan; no links or special files are followed."""
    root = root.absolute()
    root_st = os.lstat(root)
    _reject_reparse(root_st, str(root))
    if not stat.S_ISDIR(root_st.st_mode):
        raise BrowserError("folder input must be a real directory, not a link or special file")

    def scan(path: Path, depth: int) -> dict:
        if depth > 256:
            raise BrowserError("folder nesting exceeds the safe 256-directory scan limit")
        st = os.lstat(path)
        _reject_reparse(st, str(path))
        if not stat.S_ISDIR(st.st_mode):
            raise BrowserError(f"folder entry changed type during scan: {path}")
        node = {"files": [], "dirs": [], "_path": str(path),
                "_signature": _input_signature(st)}
        with os.scandir(path) as iterator:
            entries = sorted(iterator, key=lambda entry: os.fsencode(entry.name))
        for entry in entries:
            child = Path(entry.path)
            child_st = entry.stat(follow_symlinks=False)
            _reject_reparse(child_st, str(child))
            name = os.fsencode(entry.name)
            if entry.is_symlink() or not (stat.S_ISREG(child_st.st_mode) or stat.S_ISDIR(child_st.st_mode)):
                raise BrowserError(f"folder import supports only real directories and regular files: {child}")
            if stat.S_ISDIR(child_st.st_mode):
                child_node = scan(child, depth + 1)
                child_node["name"] = name
                node["dirs"].append(child_node)
            else:
                if child_st.st_size > ufs2_edit.MAX_UPLOAD_BYTES:
                    raise BrowserError(f"folder file exceeds the double-indirect size limit: {child}")
                node["files"].append({"name": name, "input": str(child),
                                      "size": child_st.st_size})
        return node

    return scan(root, 0)


def _folder_files(tree: dict):
    for spec in tree["files"]:
        yield spec
    for child in tree["dirs"]:
        yield from _folder_files(child)


def _revalidate_host_folder(tree: dict) -> None:
    st = os.lstat(tree["_path"])
    _reject_reparse(st, tree["_path"])
    if not stat.S_ISDIR(st.st_mode) or _input_signature(st) != tree["_signature"]:
        raise BrowserError(f"folder changed since its deterministic source scan: {tree['_path']}")
    for spec in tree["files"]:
        st = os.lstat(spec["input"])
        _reject_reparse(st, spec["input"])
        if not stat.S_ISREG(st.st_mode) or _input_signature(st) != spec["signature"]:
            raise BrowserError(f"folder file changed since hashing: {spec['input']}")
    for child in tree["dirs"]:
        _revalidate_host_folder(child)


def _upload_progress():
    last = {}

    def report(stage: str, done: int, total: int) -> None:
        # Backend byte counts are used for write/verify and sector counts for backup.
        threshold = 16384 if stage == "backup" else EXPORT_CHUNK * 8
        if done == total or done - last.get(stage, -threshold) >= threshold:
            print(f"PROGRESS {stage} {done / max(1, total):.6f} {done} {total}", flush=True)
            last[stage] = done

    return report


def _editor(fs, args):
    return ufs2_edit.UfsEditor(fs, args.journal_dir, source_identity=_source_identity(args, fs))


def _edit(fs, args) -> None:
    _require_edit_confirmation(args)
    if args.disk is not None:
        # Re-query identity and Windows safety after all parsing/journaling,
        # immediately before the first actual physical-sector flush.
        fs.write_guard = lambda: _check_physical_edit(args)
    if args.command == "rollback":
        editor = ufs2_edit.UfsEditor(fs, Path(args.journal).parent, journal_path=args.journal,
                                    source_identity=_source_identity(args, fs))
        count = editor.rollback_last()
        _emit({"ok": True, "rolled_back_sectors": count, "journal": args.journal})
        return
    editor = _editor(fs, args)
    if args.command == "rename":
        result = editor.rename(args.dir_ino, base64.b64decode(args.old_name_b64, validate=True),
                               base64.b64decode(args.new_name_b64, validate=True),
                               expected_ino=args.expect_ino)
    elif args.command == "overwrite":
        data = _read_input(args.input, ufs2_edit.MAX_OVERWRITE_BYTES, args.expect_input_size)
        result = editor.overwrite_file(args.ino, data, expected_size=args.expect_file_size,
                                      expected_ctime=args.expect_file_ctime)
    elif args.command == "upload":
        source_sha256 = _hash_input(args.input, ufs2_edit.MAX_UPLOAD_BYTES, args.expect_input_size)
        with _open_input(args.input, ufs2_edit.MAX_UPLOAD_BYTES, args.expect_input_size) as source:
            result = editor.upload_stream(
                args.dir_ino, base64.b64decode(args.new_name_b64, validate=True),
                source, args.expect_input_size, source_sha256, progress=_upload_progress())
    elif args.command == "upload-batch":
        try:
            manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8-sig"))
        except Exception as exc:
            raise BrowserError(f"could not read upload manifest: {exc}") from exc
        if (not isinstance(manifest, dict) or set(manifest) != {"files"}
                or not isinstance(manifest.get("files"), list) or not manifest["files"]):
            raise BrowserError("upload manifest must contain a nonempty files array")
        specs = []
        names = set()
        for index, item in enumerate(manifest["files"]):
            if not isinstance(item, dict) or set(item) != {"input", "expect_input_size", "new_name_b64"}:
                raise BrowserError(f"manifest file {index} must contain exactly input, expect_input_size and new_name_b64")
            if not isinstance(item["input"], str) or not isinstance(item["new_name_b64"], str):
                raise BrowserError(f"manifest file {index} has invalid path/name types")
            if type(item["expect_input_size"]) is not int or item["expect_input_size"] < 0:
                raise BrowserError(f"manifest file {index} has an invalid expected size")
            try:
                size = item["expect_input_size"]
                name = base64.b64decode(item["new_name_b64"], validate=True)
            except Exception as exc:
                raise BrowserError(f"manifest file {index} has an invalid size or raw name") from exc
            if name in names:
                raise BrowserError(f"duplicate raw new name in manifest at file {index}")
            names.add(name)
            specs.append({"name": name, "input": item["input"], "size": size})
        _hash_upload_specs(specs)
        for spec in specs:
            # Open one file at a time during mutation so large batches do not
            # exhaust host file handles; identity is rechecked at every open.
            spec["source"] = lambda path=spec["input"], size=spec["size"], sig=spec["signature"]: \
                _open_stable_input(path, size, sig)
        result = editor.upload_batch(args.dir_ino, specs, progress=_upload_progress())
    elif args.command == "delete":
        result = editor.delete(args.dir_ino, base64.b64decode(args.name_b64, validate=True),
                               args.expect_ino, args.expect_kind, progress=_upload_progress())
    elif args.command == "upload-folder":
        tree = _scan_host_folder(Path(args.input_dir))
        specs = list(_folder_files(tree))
        _hash_upload_specs(specs)
        _revalidate_host_folder(tree)
        for spec in specs:
            # Re-open and re-check each file immediately before it is streamed.
            spec["source"] = lambda path=spec["input"], size=spec["size"], sig=spec["signature"]: \
                _open_stable_input(path, size, sig)
        result = editor.upload_folder(
            args.dir_ino, base64.b64decode(args.new_name_b64, validate=True),
            tree, progress=_upload_progress())
    else:
        raise BrowserError("unknown edit command")
    result["ok"] = True
    _emit(result)


def _add_source(p) -> None:
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--image")
    src.add_argument("--disk", type=int)
    p.add_argument("--key", required=True)
    p.add_argument("--crypto", choices=["auto", "nand", "nor"], default="auto")
    p.add_argument("--expect-size", type=int)
    p.add_argument("--expect-serial")
    p.add_argument("--expect-model")


def _add_edit_confirmation(p) -> None:
    p.add_argument("--confirm")
    p.add_argument("--backup-confirmed", action="store_true")
    p.add_argument("--journal-dir")


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("list"); _add_source(p)
    p.add_argument("--dir-ino", type=int, default=2)
    p = sub.add_parser("preview"); _add_source(p)
    p.add_argument("--ino", type=int, required=True)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--length", type=int, default=MAX_PREVIEW)
    p = sub.add_parser("export"); _add_source(p)
    p.add_argument("--ino", type=int, required=True)
    p.add_argument("--out", required=True)
    for name in ("rename", "overwrite", "upload", "upload-batch", "upload-folder", "delete", "rollback"):
        p = sub.add_parser(name); _add_source(p); _add_edit_confirmation(p)
        if name == "rename":
            p.add_argument("--dir-ino", type=int, required=True)
            p.add_argument("--expect-ino", type=int, required=True)
            p.add_argument("--old-name-b64", required=True)
            p.add_argument("--new-name-b64", required=True)
        elif name == "overwrite":
            p.add_argument("--ino", type=int, required=True)
            p.add_argument("--expect-file-size", type=int, required=True)
            p.add_argument("--expect-file-ctime", type=int, required=True)
            p.add_argument("--expect-input-size", type=int, required=True)
            p.add_argument("--input", required=True)
        elif name == "upload":
            p.add_argument("--dir-ino", type=int, required=True)
            p.add_argument("--expect-input-size", type=int, required=True)
            p.add_argument("--new-name-b64", required=True)
            p.add_argument("--input", required=True)
        elif name == "upload-batch":
            p.add_argument("--dir-ino", type=int, required=True)
            p.add_argument("--manifest", required=True)
        elif name == "upload-folder":
            p.add_argument("--dir-ino", type=int, required=True)
            p.add_argument("--input-dir", required=True)
            p.add_argument("--new-name-b64", required=True)
        elif name == "delete":
            p.add_argument("--dir-ino", type=int, required=True)
            p.add_argument("--name-b64", required=True)
            p.add_argument("--expect-ino", type=int, required=True)
            p.add_argument("--expect-kind", choices=["file", "directory"], required=True)
        else:
            p.add_argument("--journal", required=True)
    return ap


def main() -> int:
    args = build_parser().parse_args()
    fs = None
    try:
        keys = M.load_key_material(args.key)["keys"]
        writable = args.command in {"rename", "overwrite", "upload", "upload-batch", "upload-folder", "delete", "rollback"}
        fs = _open(args, keys, writable=writable)
        if args.command == "list":
            _list(fs, args)
        elif args.command == "preview":
            _preview(fs, args)
        elif args.command == "export":
            _export(fs, args)
        else:
            _edit(fs, args)
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 2
    finally:
        if fs is not None:
            try:
                fs.drive.close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
