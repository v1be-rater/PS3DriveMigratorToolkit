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
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import shutil
import stat
import sys
import uuid
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ps3_drive_migrator as M
import ufs2
import ufs2_edit

MAX_PREVIEW = 64 * 1024
MAX_IMAGE_PREVIEW = 16 * 1024 * 1024
MAX_IMAGE_DIMENSION = 16_384
MAX_IMAGE_PIXELS = 64 * 1024 * 1024
EXPORT_CHUNK = 1024 * 1024
EXPORT_MANIFEST = "export-manifest.json"
MAX_HOST_COMPONENT = 120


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


def _inode_signature(inode: dict) -> str:
    return hashlib.sha256(bytes(inode["raw"])).hexdigest()


def _checked_inode(fs, ino: int, signature: str) -> dict:
    inode = fs.get_inode(ino)
    if _inode_signature(inode) != signature:
        raise BrowserError(f"inode {ino} changed after the export/preview preflight")
    return inode


def _complete_image(data: bytes, kind: str) -> bool:
    """Check container completeness in addition to the requested magic test."""
    if kind == "png":
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            return False
        offset = 8
        first = True
        has_data = False
        while offset < len(data):
            if len(data) - offset < 12:
                return False
            length = int.from_bytes(data[offset:offset + 4], "big")
            chunk_type = data[offset + 4:offset + 8]
            end = offset + 12 + length
            if end > len(data):
                return False
            if first and (chunk_type != b"IHDR" or length != 13):
                return False
            first = False
            has_data = has_data or chunk_type == b"IDAT"
            if chunk_type == b"IEND":
                return length == 0 and end == len(data) and has_data
            offset = end
        return False
    if kind == "jpeg":
        return len(data) >= 4 and data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")
    if kind == "gif":
        return len(data) >= 14 and data[:6] in (b"GIF87a", b"GIF89a") and data[-1] == 0x3B
    if kind == "bmp":
        if len(data) < 26 or not data.startswith(b"BM"):
            return False
        declared = int.from_bytes(data[2:6], "little")
        pixel_offset = int.from_bytes(data[10:14], "little")
        dib_size = int.from_bytes(data[14:18], "little")
        return (dib_size >= 12 and pixel_offset <= len(data)
                and (declared == 0 or declared == len(data)))
    return False


def _validate_image_dimensions(width: int, height: int) -> None:
    if width <= 0 or height <= 0:
        raise BrowserError("image has missing or invalid dimensions")
    if width > MAX_IMAGE_DIMENSION or height > MAX_IMAGE_DIMENSION:
        raise BrowserError(f"image dimensions exceed {MAX_IMAGE_DIMENSION} pixels per axis")
    if width * height > MAX_IMAGE_PIXELS:
        raise BrowserError(f"decoded image exceeds {MAX_IMAGE_PIXELS} pixels")


def _bounded_image_dimensions(data: bytes, kind: str) -> tuple[int, int]:
    """Read only container headers and reject unbounded decode dimensions."""
    width = height = 0
    if kind == "png" and len(data) >= 24:
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
    elif kind == "gif" and len(data) >= 10:
        width = int.from_bytes(data[6:8], "little")
        height = int.from_bytes(data[8:10], "little")
    elif kind == "bmp" and len(data) >= 26:
        dib_size = int.from_bytes(data[14:18], "little")
        if dib_size == 12:
            width = int.from_bytes(data[18:20], "little")
            height = int.from_bytes(data[20:22], "little")
        elif dib_size >= 40:
            width = int.from_bytes(data[18:22], "little", signed=True)
            raw_height = int.from_bytes(data[22:26], "little", signed=True)
            height = abs(raw_height) if raw_height != -2_147_483_648 else 0
    elif kind == "jpeg":
        offset = 2
        sof = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
               0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
        while offset < len(data):
            if data[offset] != 0xFF:
                raise BrowserError("JPEG has a malformed marker stream")
            while offset < len(data) and data[offset] == 0xFF:
                offset += 1
            if offset >= len(data):
                break
            marker = data[offset]
            offset += 1
            if marker == 0xD9 or marker == 0xDA:
                break
            if marker == 0x01 or 0xD0 <= marker <= 0xD7:
                continue
            if offset + 2 > len(data):
                raise BrowserError("JPEG has a truncated segment")
            length = int.from_bytes(data[offset:offset + 2], "big")
            end = offset + length
            if length < 2 or end > len(data):
                raise BrowserError("JPEG has a truncated segment")
            if marker in sof:
                if length < 7:
                    raise BrowserError("JPEG has an invalid frame header")
                height = int.from_bytes(data[offset + 3:offset + 5], "big")
                width = int.from_bytes(data[offset + 5:offset + 7], "big")
                break
            offset = end
    _validate_image_dimensions(width, height)
    return width, height


def _bounded_gif_frames(data: bytes) -> tuple[int, int]:
    """Validate every GIF frame and return the first decoded frame's dimensions."""
    def skip_subblocks(offset: int) -> int:
        while True:
            if offset >= len(data):
                raise BrowserError("GIF has truncated data sub-blocks")
            length = data[offset]
            offset += 1
            if length == 0:
                return offset
            if offset + length > len(data):
                raise BrowserError("GIF has truncated data sub-blocks")
            offset += length

    if len(data) < 14:
        raise BrowserError("GIF is truncated")
    offset = 13  # header and logical-screen descriptor
    if data[10] & 0x80:
        offset += 3 * (1 << ((data[10] & 0x07) + 1))
    frames = 0
    decode_width = decode_height = 0
    while offset < len(data):
        marker = data[offset]
        offset += 1
        if marker == 0x3B:
            if offset != len(data) or frames == 0:
                raise BrowserError("GIF has an invalid trailer or contains no image frames")
            return decode_width, decode_height
        if marker == 0x21:  # extension label followed by data sub-blocks
            if offset >= len(data):
                raise BrowserError("GIF has a truncated extension")
            offset = skip_subblocks(offset + 1)
            continue
        if marker != 0x2C:
            raise BrowserError("GIF has an invalid block marker")
        if offset + 9 > len(data):
            raise BrowserError("GIF has a truncated image descriptor")
        width = int.from_bytes(data[offset + 4:offset + 6], "little")
        height = int.from_bytes(data[offset + 6:offset + 8], "little")
        _validate_image_dimensions(width, height)
        if frames == 0:
            # BitmapImage renders the first frame; its real aspect ratio must
            # select the single WPF decode axis. Later frames are still bounded.
            decode_width, decode_height = width, height
        packed = data[offset + 8]
        offset += 9
        if packed & 0x80:
            offset += 3 * (1 << ((packed & 0x07) + 1))
        if offset >= len(data):
            raise BrowserError("GIF has truncated image data")
        offset = skip_subblocks(offset + 1)  # LZW minimum code size, then image data
        frames += 1
    raise BrowserError("GIF has no complete trailer")


def _preview_image(fs, args) -> None:
    inode = _regular(fs, args.ino)
    if inode["size"] > MAX_IMAGE_PREVIEW:
        raise BrowserError(f"image preview is limited to {MAX_IMAGE_PREVIEW} bytes")
    signature = _inode_signature(inode)
    _checked_inode(fs, args.ino, signature)
    data = fs.read_file_range(args.ino, 0, inode["size"])
    _checked_inode(fs, args.ino, signature)
    if len(data) != inode["size"]:
        raise BrowserError(f"truncated image: read {len(data)} of {inode['size']} bytes")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        kind, mime = "png", "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        kind, mime = "jpeg", "image/jpeg"
    elif data.startswith(b"BM"):
        kind, mime = "bmp", "image/bmp"
    elif data[:6] in (b"GIF87a", b"GIF89a"):
        kind, mime = "gif", "image/gif"
    else:
        raise BrowserError("image preview supports only PNG, JPEG, BMP and GIF data")
    if not _complete_image(data, kind):
        raise BrowserError("image is truncated or has an incomplete container")
    width, height = _bounded_image_dimensions(data, kind)
    if kind == "gif":
        width, height = _bounded_gif_frames(data)
    _emit({"ok": True, "ino": args.ino, "size": len(data), "mime_type": mime,
           "width": width, "height": height,
           "data_b64": base64.b64encode(data).decode("ascii")})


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


def _utf16_length(value: str) -> int:
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in value)


def _truncate_utf16(value: str, limit: int) -> str:
    used = 0
    out = []
    for ch in value:
        width = 2 if ord(ch) > 0xFFFF else 1
        if used + width > limit:
            break
        out.append(ch)
        used += width
    return "".join(out)


def _host_name(raw: bytes) -> str:
    """Return a readable, deterministic and Windows-safe source-name mapping."""
    try:
        name = raw.decode("utf-8")
    except UnicodeDecodeError:
        name = raw.decode("utf-8", "replace")
    original = name
    invalid = set('<>:"/\\|?*')
    name = "".join("_" if ord(ch) < 32 or ord(ch) == 127 or ch in invalid else ch
                   for ch in name)
    if name.endswith((" ", ".")):
        name = name.rstrip(" .") + "_"
    upper = name.upper()
    device = upper.split(".", 1)[0]
    if device in {"CON", "PRN", "AUX", "NUL"} or \
            (len(device) == 4 and device[:3] in {"COM", "LPT"} and device[3] in "123456789¹²³"):
        name = "_" + name
    if not name:
        name = "_"
    changed = name != original or not raw.decode("utf-8", "replace").isprintable()
    if changed or _utf16_length(name) > MAX_HOST_COMPONENT:
        suffix = "~" + hashlib.sha256(raw).hexdigest()[:16]
        name = _truncate_utf16(name, MAX_HOST_COMPONENT - len(suffix)) + suffix
    return name


def _source_path_b64(raw_parts) -> list:
    return [base64.b64encode(raw).decode("ascii") for raw in raw_parts]


def _manifest_path(host_parts) -> str:
    return "/".join(host_parts)


def _directory_export_plan(fs, dir_ino: int, out: Path, cancel_check=None) -> dict:
    """Read and validate the entire source tree before creating host output."""
    root_inode = fs.get_inode(dir_ino)
    if _kind(root_inode) != "directory":
        raise BrowserError(f"inode {dir_ino} is not a directory")
    seen = set()
    active = set()
    total = 0
    file_count = 0
    directory_count = 0

    def scan(ino: int, depth: int, host_parts: tuple, raw_parts: tuple) -> dict:
        nonlocal total, file_count, directory_count
        if cancel_check:
            cancel_check()
        if depth > 256:
            raise BrowserError("directory nesting exceeds the 256-directory export limit")
        if ino in active:
            raise BrowserError(f"directory cycle detected at inode {ino}")
        if ino in seen:
            raise BrowserError(f"duplicate directory reference detected at inode {ino}")
        inode = fs.get_inode(ino)
        if _kind(inode) != "directory":
            raise BrowserError(f"directory entry inode {ino} changed type")
        signature = _inode_signature(inode)
        _checked_inode(fs, ino, signature)
        entries, ok, bad = fs.read_dir(ino)
        _checked_inode(fs, ino, signature)
        if not ok:
            raise BrowserError(f"directory records are damaged: {bad}")
        seen.add(ino)
        active.add(ino)
        directory_count += 1
        node = {"ino": ino, "host_parts": host_parts, "raw_parts": raw_parts,
                "files": [], "dirs": []}
        raw_names = set()
        host_names = {}
        if depth == 0:
            host_names[EXPORT_MANIFEST.casefold()] = EXPORT_MANIFEST.encode("ascii")
        try:
            for entry in sorted(entries, key=lambda item: item["name_raw"]):
                if cancel_check:
                    cancel_check()
                raw = entry["name_raw"]
                if raw == b".":
                    if entry["ino"] != ino:
                        raise BrowserError(f"directory inode {ino} has an invalid self entry")
                    continue
                if raw == b"..":
                    continue
                if not raw or raw in raw_names:
                    raise BrowserError(f"directory inode {ino} has an empty or duplicate source name")
                raw_names.add(raw)
                child_ino = entry["ino"]
                child = fs.get_inode(child_ino)
                child_kind = _kind(child)
                child_host = _host_name(raw)
                collision_key = child_host.casefold()
                if collision_key in host_names:
                    raise BrowserError(
                        f"Windows sibling-name collision in inode {ino}: {raw!r} and "
                        f"{host_names[collision_key]!r} both map to {child_host!r}")
                host_names[collision_key] = raw
                child_parts = host_parts + (child_host,)
                child_raw_parts = raw_parts + (raw,)
                if len(str(out.joinpath(*child_parts))) > 32760:
                    raise BrowserError("exported host path exceeds the Windows extended-path limit")
                if child_kind == "directory":
                    node["dirs"].append(scan(child_ino, depth + 1, child_parts, child_raw_parts))
                elif child_kind == "file":
                    if child["size"] < 0:
                        raise BrowserError(f"negative file size at inode {child_ino}")
                    node["files"].append({
                        "ino": child_ino, "size": child["size"],
                        "signature": _inode_signature(child), "host_parts": child_parts,
                        "raw_parts": child_raw_parts,
                    })
                    total += child["size"]
                    file_count += 1
                else:
                    raise BrowserError(
                        f"directory export supports only directories and regular files; "
                        f"inode {child_ino} is {child_kind}")
        finally:
            active.remove(ino)
        return node

    root = scan(dir_ino, 0, (), ())
    return {"root": root, "total_bytes": total, "files": file_count,
            "directories": directory_count}


def _walk_directory_plan(node: dict):
    yield node
    for child in node["dirs"]:
        yield from _walk_directory_plan(child)


def _free_space_anchor(path: Path) -> Path:
    anchor = path
    while not anchor.exists() and anchor != anchor.parent:
        anchor = anchor.parent
    return anchor


def _write_directory_file(fs, spec: dict, path: Path, progress, cancel_check=None) -> str:
    inode = _checked_inode(fs, spec["ino"], spec["signature"])
    if _kind(inode) != "file" or inode["size"] != spec["size"]:
        raise BrowserError(f"file inode {spec['ino']} changed after export preflight")
    digest = hashlib.sha256()
    written = 0
    if cancel_check:
        cancel_check()
    with open(path, "xb") as fh:
        for _, frag in fs.block_pointers(inode):
            if cancel_check:
                cancel_check()
            block = fs.read_frags(frag, fs.bsize) if frag else bytes(fs.bsize)
            remaining = spec["size"] - written
            block = block[:min(len(block), remaining)]
            fh.write(block)
            digest.update(block)
            written += len(block)
            progress(len(block))
        fh.flush()
        os.fsync(fh.fileno())
    _checked_inode(fs, spec["ino"], spec["signature"])
    if written != spec["size"]:
        raise BrowserError(f"short export: {written} of {spec['size']} bytes for inode {spec['ino']}")
    return digest.hexdigest()


def _directory_manifest(plan: dict, hashes: dict) -> dict:
    files = []
    directories = []
    for node in _walk_directory_plan(plan["root"]):
        if node["host_parts"]:
            directories.append({"ino": node["ino"], "path": _manifest_path(node["host_parts"]),
                                "source_path_b64": _source_path_b64(node["raw_parts"])})
        for spec in node["files"]:
            files.append({"ino": spec["ino"], "path": _manifest_path(spec["host_parts"]),
                          "source_path_b64": _source_path_b64(spec["raw_parts"]),
                          "size": spec["size"], "sha256": hashes[spec["host_parts"]]})
    return {"format": "ps3-ufs-directory-export", "version": 1,
            "root_ino": plan["root"]["ino"], "total_logical_bytes": plan["total_bytes"],
            "files": files, "directories": directories}


class _WindowsFileInformation(ctypes.Structure):
    _fields_ = [("attributes", wintypes.DWORD),
                ("creation_time", wintypes.FILETIME),
                ("access_time", wintypes.FILETIME),
                ("write_time", wintypes.FILETIME),
                ("volume_serial", wintypes.DWORD),
                ("size_high", wintypes.DWORD),
                ("size_low", wintypes.DWORD),
                ("links", wintypes.DWORD),
                ("index_high", wintypes.DWORD),
                ("index_low", wintypes.DWORD)]


class _WindowsUnicodeString(ctypes.Structure):
    _fields_ = [("length", wintypes.USHORT), ("maximum_length", wintypes.USHORT),
                ("buffer", wintypes.LPWSTR)]


class _WindowsObjectAttributes(ctypes.Structure):
    _fields_ = [("length", wintypes.ULONG), ("root", wintypes.HANDLE),
                ("name", ctypes.POINTER(_WindowsUnicodeString)),
                ("attributes", wintypes.ULONG), ("security", ctypes.c_void_p),
                ("security_quality", ctypes.c_void_p)]


class _WindowsIoStatusBlock(ctypes.Structure):
    _fields_ = [("status", wintypes.LONG), ("information", ctypes.c_size_t)]


def _windows_file_information(kernel32, handle) -> _WindowsFileInformation:
    information = _WindowsFileInformation()
    if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(information)):
        raise ctypes.WinError(ctypes.get_last_error())
    return information


def _windows_directory_identity(kernel32, handle) -> tuple[int, int]:
    information = _windows_file_information(kernel32, handle)
    index = (information.index_high << 32) | information.index_low
    return information.volume_serial, index


def _windows_final_path(kernel32, handle) -> str:
    buffer = ctypes.create_unicode_buffer(32768)
    length = kernel32.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
    if length == 0 or length >= len(buffer):
        raise ctypes.WinError(ctypes.get_last_error())
    return buffer.value


def _windows_delete_on_close(kernel32, handle) -> None:
    disposition = ctypes.c_byte(1)
    if not kernel32.SetFileInformationByHandle(handle, 4, ctypes.byref(disposition), 1):
        raise ctypes.WinError(ctypes.get_last_error())


def _windows_delete_contents(kernel32, handle) -> None:
    """Delete descendants through locked handles; never follow child links."""
    for entry in os.scandir(_windows_final_path(kernel32, handle)):
        child = kernel32.CreateFileW(entry.path, 0x00010000 | 0x0001 | 0x0080,
                                     0x0001 | 0x0002, None, 3,
                                     0x02000000 | 0x00200000, None)
        invalid = ctypes.c_void_p(-1).value
        if not child or child == invalid:
            error = ctypes.get_last_error()
            if error in (2, 3):
                continue
            raise ctypes.WinError(error)
        try:
            information = _windows_file_information(kernel32, child)
            is_directory = bool(information.attributes & 0x00000010)
            is_reparse = bool(information.attributes & 0x00000400)
            if is_directory and not is_reparse:
                _windows_delete_contents(kernel32, child)
            # Handle-bound disposition deletes a link itself, not its target.
            _windows_delete_on_close(kernel32, child)
        finally:
            kernel32.CloseHandle(child)


def _create_owned_staging(staging: Path) -> tuple[int, int]:
    """Create staging and obtain its identity from the same atomic NT handle."""
    if os.name != "nt":
        try:
            staging.mkdir()
        except FileExistsError:
            raise BrowserError("export staging path appeared during creation")
        st = os.stat(staging)
        return st.st_dev, st.st_ino

    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    ntdll.NtCreateFile.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
                                   ctypes.POINTER(_WindowsObjectAttributes),
                                   ctypes.POINTER(_WindowsIoStatusBlock), wintypes.LPVOID,
                                   wintypes.ULONG, wintypes.ULONG, wintypes.ULONG,
                                   wintypes.ULONG, wintypes.LPVOID, wintypes.ULONG]
    ntdll.NtCreateFile.restype = wintypes.LONG
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    kernel32.GetFileInformationByHandle.restype = wintypes.BOOL

    nt_path = "\\??\\" + os.path.abspath(str(staging))
    path_buffer = ctypes.create_unicode_buffer(nt_path)
    name = _WindowsUnicodeString(len(nt_path) * 2, (len(nt_path) + 1) * 2,
                                 ctypes.cast(path_buffer, wintypes.LPWSTR))
    attributes = _WindowsObjectAttributes()
    attributes.length = ctypes.sizeof(attributes)
    attributes.name = ctypes.pointer(name)
    attributes.attributes = 0x00000040  # OBJ_CASE_INSENSITIVE
    io_status = _WindowsIoStatusBlock()
    handle = wintypes.HANDLE()
    status = ntdll.NtCreateFile(
        ctypes.byref(handle), 0x00010000 | 0x0001 | 0x0080,
        ctypes.byref(attributes), ctypes.byref(io_status), None,
        0x00000010, 0x0007, 2, 0x00000001 | 0x00200000, None, 0)
    if status < 0:
        if status == -1073741771:  # STATUS_OBJECT_NAME_COLLISION
            raise BrowserError("export staging path appeared during creation")
        raise OSError(status, "could not create export staging directory", str(staging))
    try:
        # FILE_CREATE|FILE_DIRECTORY_FILE and this handle refer to one object;
        # no pathname stat can record a post-creation replacement's identity.
        return _windows_directory_identity(kernel32, handle)
    finally:
        kernel32.CloseHandle(handle)


def _cleanup_owned_staging(staging: Path, identity: tuple[int, int] | None) -> None:
    """Remove only the directory identity created by this export, never a replacement."""
    if identity is None or os.name != "nt":
        # Without an owned NT directory handle there is no portable locked,
        # identity-checked recursive delete. Leave residue for manual review.
        return
    # Lock the root without FILE_SHARE_DELETE before checking its identity.
    # Every descendant is likewise opened and classified through its own locked
    # handle, so a child junction can never redirect recursive target deletion.
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                     wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR,
                                                   wintypes.DWORD, wintypes.DWORD]
    kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    kernel32.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                    ctypes.c_void_p, wintypes.DWORD]
    kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
    handle = kernel32.CreateFileW(str(staging), 0x00010000 | 0x0001 | 0x0080,
                                  0x0001 | 0x0002, None, 3,
                                  0x02000000 | 0x00200000, None)
    invalid = ctypes.c_void_p(-1).value
    if not handle or handle == invalid:
        return
    try:
        if _windows_directory_identity(kernel32, handle) != identity:
            return
        _windows_delete_contents(kernel32, handle)
        _windows_delete_on_close(kernel32, handle)
    except OSError:
        return
    finally:
        kernel32.CloseHandle(handle)


def _export_dir(fs, args) -> None:
    out = Path(args.out).resolve()
    cancel_file = getattr(args, "cancel_file", None)
    def cancel_check():
        if cancel_file and os.path.lexists(cancel_file):
            raise BrowserError("recursive export cancelled by marker")
    cancel_check()
    if os.path.lexists(str(out)):
        raise BrowserError("export output already exists; choose a new directory (no-clobber is enforced)")
    plan = _directory_export_plan(fs, args.dir_ino, out, cancel_check=cancel_check)
    anchor = _free_space_anchor(out.parent)
    if not anchor.is_dir():
        raise BrowserError("export output parent is not a directory")
    if shutil.disk_usage(anchor).free < plan["total_bytes"]:
        raise BrowserError(
            f"not enough free space for recursive export: {plan['total_bytes']} logical bytes required")
    if os.path.lexists(str(out)):
        raise BrowserError("export output appeared during preflight; no-clobber is enforced")

    out.parent.mkdir(parents=True, exist_ok=True)
    requested_staging = getattr(args, "staging_dir", None)
    if requested_staging:
        # WPF pre-registers this unique sibling before starting the process, so
        # its finally-cleanup covers even forced termination before any output.
        staging = Path(requested_staging).resolve()
        if (staging.parent != out.parent or not staging.name.startswith(".ps3-export-")
                or not staging.name.endswith(".part")):
            raise BrowserError("staging directory must be a uniquely named direct sibling of the output")
    else:
        while True:
            staging = out.parent / f".ps3-export-{uuid.uuid4().hex}.part"
            if not os.path.lexists(str(staging)):
                break
    done = 0
    next_report = 0
    published = False
    owns_staging = False
    staging_identity = None

    def progress(advance: int) -> None:
        nonlocal done, next_report
        done += advance
        if done >= next_report and done != plan["total_bytes"]:
            print(f"PROGRESS {done / max(1, plan['total_bytes']):.6f} {done} "
                  f"{plan['total_bytes']}", flush=True)
            next_report = done + EXPORT_CHUNK * 8

    try:
        if requested_staging:
            # The front-end created and owns this exact empty directory before
            # process launch. Never create or adopt a non-empty replacement.
            if not staging.is_dir() or any(staging.iterdir()):
                raise BrowserError("pre-registered staging directory is missing or not empty")
            owns_staging = True
        else:
            staging_identity = _create_owned_staging(staging)
            owns_staging = True
        print(f"STAGING {staging}", flush=True)
        for node in _walk_directory_plan(plan["root"]):
            cancel_check()
            if node["host_parts"]:
                staging.joinpath(*node["host_parts"]).mkdir()
        hashes = {}
        for node in _walk_directory_plan(plan["root"]):
            for spec in node["files"]:
                cancel_check()
                target = staging.joinpath(*spec["host_parts"])
                hashes[spec["host_parts"]] = _write_directory_file(
                    fs, spec, target, progress, cancel_check=cancel_check)
        cancel_check()
        print(f"PROGRESS 1.000000 {done} {plan['total_bytes']}", flush=True)
        manifest = staging / EXPORT_MANIFEST
        with open(manifest, "x", encoding="utf-8", newline="\n") as fh:
            json.dump(_directory_manifest(plan, hashes), fh, ensure_ascii=True,
                      sort_keys=True, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        cancel_check()
        if os.path.lexists(str(out)):
            raise BrowserError("export output appeared before publication; no-clobber is enforced")
        # On Windows, rename of a directory never replaces an existing destination.
        # The sibling staging directory guarantees a same-volume atomic publication.
        os.rename(staging, out)
        published = True
    except BaseException:
        # WPF owns pre-registered staging cleanup through its retained identity
        # handle. Direct CLI staging is removed only if its root ID still matches.
        if not published and owns_staging and not requested_staging:
            _cleanup_owned_staging(staging, staging_identity)
        raise
    _emit({"ok": True, "exported": True, "dir_ino": args.dir_ino, "out": str(out),
           "size": plan["total_bytes"], "files": plan["files"],
           "directories": plan["directories"], "manifest": EXPORT_MANIFEST})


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
    p = sub.add_parser("preview-image"); _add_source(p)
    p.add_argument("--ino", type=int, required=True)
    p = sub.add_parser("export"); _add_source(p)
    p.add_argument("--ino", type=int, required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("export-dir"); _add_source(p)
    p.add_argument("--dir-ino", type=int, required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--cancel-file", help="optional cancellation marker; staging is removed on cancellation")
    p.add_argument("--staging-dir", help="optional pre-registered unique sibling staging directory")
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
        elif args.command == "preview-image":
            _preview_image(fs, args)
        elif args.command == "export":
            _export(fs, args)
        elif args.command == "export-dir":
            _export_dir(fs, args)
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
