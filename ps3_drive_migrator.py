#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""
PS3 Drive Migrator - Windows 11 tool for migrating PlayStation 3 internal HDD -> larger SSD.

What it does
------------
  * auto-detects PS3 drives (NAND CBC-192/bswap16 and NOR/Slim XTS-128/bswap16)
  * decrypts the PS3 partition table with your eid_root_key to find the USERDATA partition
  * verifies the source's UFS2 filesystem and that the destination is PS3-prepared
  * takes both drives offline, builds a migration request and runs the verified
    PS3HDDTool migration engine (filesystem-level copy that grows into the full
    capacity of the new SSD and preserves saves, trophies, licences, installed games...)
  * pushes xRegistry.sys to a PS3 over FTP (needed on NOR consoles to keep accounts)
  * streams progress, supports verified rollback/recovery and keeps an audit log

This tool wraps PS3HDDTool CLI v1.4.0 (c) Buyukcaglar / Pheeeeenom (see README credit).
The Python crypto / partition-table implementation was verified against the
PS3HDDTool XTS test vector. Validation is not a provenance determination; see
THIRD_PARTY_NOTICES.md and licenses/PS3HDDTool/ for attribution and licence terms.

Run from an Administrator terminal (or let it self-elevate).
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import ftplib
import hashlib
import io
import json
import mmap
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

try:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
except ImportError:  # pragma: no cover
    print("Missing dependency: cryptography. Install with:  python -m pip install cryptography")
    sys.exit(1)

APP_NAME = "PS3 Drive Migrator"
VERSION = "1.0.0"
HERE = Path(__file__).resolve().parent
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

CLI_TAG = "v1.4.0"
CLI_ZIP_URL = (
    "https://github.com/Buyukcaglar/PS3HDDTool/releases/download/v1.4.0/"
    "PS3HDDTool-CLI-v1.4.0-win-x64.zip"
)
CLI_ZIP_SHA256 = "f99c2ae51e3664ecd7e7d5b3350a766748e7d61bae83a67db2577dc83f8d4666"

SEED_ATA_DATA = bytes.fromhex("D92D65DB057D49E1A66F2274B8BAC50883844ED756CA79516362EA8ADAC60326")
SEED_ATA_TWEAK = bytes.fromhex("C3B3B5AACC74CD6A48EFABF44DCDF16E379F55F5777D09FBEEDE07058E94BE08")

UFS2_MAGIC = b"\x19\x54\x01\x19"  # big-endian 0x19540119, at superblock offset 0x55C

# ───────────────────────────── Win32 helpers ─────────────────────────────

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.restype = wt.HANDLE
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.HANDLE]
k32.DeviceIoControl.restype = wt.BOOL
k32.DeviceIoControl.argtypes = [wt.HANDLE, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
k32.ReadFile.restype = wt.BOOL
k32.ReadFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
k32.WriteFile.restype = wt.BOOL
k32.WriteFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
k32.FlushFileBuffers.restype = wt.BOOL
k32.FlushFileBuffers.argtypes = [wt.HANDLE]
k32.SetFilePointerEx.restype = wt.BOOL
k32.SetFilePointerEx.argtypes = [wt.HANDLE, ctypes.c_longlong, ctypes.POINTER(ctypes.c_longlong), wt.DWORD]
k32.CloseHandle.restype = wt.BOOL
k32.CloseHandle.argtypes = [wt.HANDLE]

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x1
FILE_SHARE_RWD = 0x7
OPEN_EXISTING = 3
IOCTL_STORAGE_QUERY_PROPERTY = 0x2D1400
IOCTL_DISK_GET_LENGTH_INFO = 0x7405C

BUS_NAMES = {0: "unknown", 1: "SCSI", 2: "ATAPI", 3: "ATA", 4: "1394", 5: "SSA", 6: "Fibre",
             7: "USB", 8: "RAID", 9: "iSCSI", 10: "SAS", 11: "SATA", 12: "SD", 13: "MMC",
             14: "Virtual", 15: "FileBackedVirtual", 16: "StorageSpaces", 17: "NVMe"}


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_elevated() -> bool:
    """Re-run this script with UAC elevation. Returns True if the elevated process was started."""
    params = subprocess.list2cmdline([str(Path(__file__).resolve())] + sys.argv[1:])
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, str(Path.cwd()), 1)
        return rc > 32
    except Exception:
        return False


def _require_admin():
    if is_admin():
        return
    print("\nAdministrator rights are required for raw disk access.")
    if relaunch_elevated():
        print("Re-launched in an elevated window. Continue there.")
        sys.exit(0)
    raise SystemExit("Elevation failed / cancelled. Run this tool from an Administrator terminal.")


def dev_path(n: int) -> str:
    return r"\\.\PhysicalDrive%d" % int(n)


def open_drive(n: int, write: bool = False) -> int:
    access = GENERIC_READ | (GENERIC_WRITE if write else 0)
    h = k32.CreateFileW(dev_path(n), access, FILE_SHARE_RWD, None, OPEN_EXISTING, 0, None)
    bad = wt.HANDLE(-1).value
    if h is None or h == bad:
        raise OSError(ctypes.get_last_error(), f"Cannot open {dev_path(n)} (Administrator required?)")
    return h


class _SPQ(ctypes.Structure):
    _fields_ = [("PropertyId", ctypes.c_uint32), ("QueryType", ctypes.c_uint32), ("AdditionalParameters", ctypes.c_ubyte)]


def drive_info(n: int) -> dict:
    """Model / storage-descriptor serial / size of PhysicalDriveN."""
    last = None
    for attempt in range(3):
        try:
            return _drive_info_once(n)
        except OSError as exc:
            last = exc
            time.sleep(0.4)
    raise last


def _drive_info_once(n: int) -> dict:
    h = open_drive(n)
    try:
        buf = ctypes.create_string_buffer(1024)
        returned = wt.DWORD()
        q = _SPQ(0, 0, 0)  # StorageDeviceProperty, PropertyStandardQuery
        ok = k32.DeviceIoControl(h, IOCTL_STORAGE_QUERY_PROPERTY, ctypes.byref(q), ctypes.sizeof(q),
                                 buf, 1024, ctypes.byref(returned), None)
        vendor = product = serial = ""
        bus = 0
        if ok:
            raw = buf.raw
            (ver, size, dtype, dmod, rem, cq, vid, pid, prev, ser, bus_t, rawlen) = struct.unpack_from("<IIBBBBIIIIII", raw, 0)

            def s_at(off):
                if not off or off >= len(raw):
                    return ""
                end = raw.find(b"\x00", off)
                if end < 0:
                    end = len(raw)
                return raw[off:end].decode("ascii", "replace").strip()

            vendor, product, serial = s_at(vid), s_at(pid), s_at(ser)
            bus = bus_t
        length = 0
        lbuf = ctypes.create_string_buffer(8)
        r2 = wt.DWORD()
        if k32.DeviceIoControl(h, IOCTL_DISK_GET_LENGTH_INFO, None, 0, lbuf, 8, ctypes.byref(r2), None):
            length = struct.unpack("<Q", lbuf.raw)[0]
        return {"disk": int(n), "vendor": vendor, "product": product, "serial": serial,
                "bus": BUS_NAMES.get(bus, str(bus)), "bytes": length}
    finally:
        k32.CloseHandle(h)


def read_sectors(n: int, start: int, count: int) -> bytes:
    last = None
    for attempt in range(3):
        try:
            h = open_drive(n)
            try:
                pos = ctypes.c_longlong(start * 512)
                if not k32.SetFilePointerEx(h, pos.value, ctypes.byref(pos), 0):
                    raise OSError(ctypes.get_last_error(), "SetFilePointerEx failed")
                buf = ctypes.create_string_buffer(512 * count)
                got = wt.DWORD()
                if not k32.ReadFile(h, buf, 512 * count, ctypes.byref(got), None) or got.value != 512 * count:
                    raise OSError(ctypes.get_last_error(), "ReadFile failed")
                return buf.raw
            finally:
                k32.CloseHandle(h)
        except OSError as exc:
            last = exc
            time.sleep(0.4)
    raise last


def all_disks() -> list:
    out = []
    for n in range(0, 32):
        try:
            out.append(drive_info(n))
        except OSError:
            continue
    return out


def _powershell_json(command: str, *, allow_empty: bool = False) -> list:
    """Run one bounded, read-only PowerShell JSON query without failing open."""
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                       capture_output=True, text=True, timeout=20, creationflags=_NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(f"PowerShell query failed ({r.returncode}): {r.stderr.strip() or r.stdout.strip()}")
    text = r.stdout.strip()
    if not text:
        if allow_empty:
            return []
        raise RuntimeError("PowerShell returned no disk-safety JSON")
    data = json.loads(text)
    if isinstance(data, dict):
        return [data]
    if not isinstance(data, list):
        raise RuntimeError("unexpected PowerShell JSON shape")
    return data


def disk_safety_info() -> dict:
    """Return complete disk safety records, or {} if any required query fails.

    Get-Partition is queried independently of drive letters and all three
    queries are bounded. Callers performing writes must treat a missing record
    as unsafe rather than inferring safety from another inventory source."""
    out = {}
    if os.name != "nt":
        return out
    try:
        disks = _powershell_json(
            "Get-Disk | Select-Object Number,IsSystem,IsBoot,IsOffline | ConvertTo-Json -Compress")
        if not disks:
            raise RuntimeError("Get-Disk returned no records")
        for d in disks:
            if not isinstance(d, dict) or any(k not in d for k in ("Number", "IsSystem", "IsBoot", "IsOffline")):
                raise RuntimeError("incomplete Get-Disk record")
            if any(type(d.get(k)) is not bool for k in ("IsSystem", "IsBoot", "IsOffline")):
                raise RuntimeError("non-boolean Get-Disk safety state")
            n = int(d["Number"])
            out[n] = {"system": d["IsSystem"], "boot": d["IsBoot"], "offline": d["IsOffline"],
                      "letters": [], "partitions": "", "partition_count": 0, "complete": True}

        # CIM remains useful for mounted-letter attribution, but is not the
        # partition detector: unlettered partitions are enumerated below.
        rows = _powershell_json(
            "Get-CimInstance Win32_LogicalDiskToPartition | Select-Object Antecedent,Dependent | ConvertTo-Json -Compress",
            allow_empty=True)
        for row in rows:
            if not isinstance(row, dict):
                raise RuntimeError("invalid CIM disk association")
            ante = str((row.get("Antecedent") or {}).get("CimInstanceProperties") or "")
            dep = str((row.get("Dependent") or {}).get("CimInstanceProperties") or "")
            m_disk = re.search(r'Disk #(\d+)', ante)
            m_let = re.search(r'DeviceID = "([A-Za-z]):"', dep)
            if not m_disk or not m_let:
                raise RuntimeError("unparseable CIM disk association")
            n = int(m_disk.group(1))
            if n not in out:
                raise RuntimeError("CIM association references an unknown disk")
            letter = m_let.group(1).upper()
            if letter not in out[n]["letters"]:
                out[n]["letters"].append(letter)

        parts = _powershell_json(
            "@(Get-Partition | Select-Object DiskNumber,PartitionNumber,DriveLetter,Type,Size) | ConvertTo-Json -Compress",
            allow_empty=True)
        descriptions = {n: [] for n in out}
        for p in parts:
            if not isinstance(p, dict) or any(k not in p for k in ("DiskNumber", "PartitionNumber", "DriveLetter", "Type", "Size")):
                raise RuntimeError("incomplete Get-Partition record")
            n = int(p["DiskNumber"])
            if n not in out:
                raise RuntimeError("partition references an unknown disk")
            number = int(p["PartitionNumber"])
            size = int(p["Size"] or 0)
            kind = str(p["Type"] or "unknown")
            letter = str(p["DriveLetter"] or "").strip().upper().rstrip(":")
            if letter:
                if len(letter) != 1 or not letter.isalpha():
                    raise RuntimeError("invalid partition drive letter")
                if letter not in out[n]["letters"]:
                    out[n]["letters"].append(letter)
                kind += f" ({letter}:)"
            descriptions[n].append(f"partition {number}: {kind}, {size} bytes")
            out[n]["partition_count"] += 1
        for n, s in out.items():
            s["letters"].sort()
            s["partitions"] = "; ".join(descriptions[n])
    except Exception:
        # A missing/empty result is deliberately indistinguishable from a query
        # failure to callers: assert_disk_safe_to_format fails closed either way.
        return {}
    return out


def _physical_identity(info: dict) -> dict:
    """Require a stable, nonempty model/serial/capacity identity for writes/capture."""
    model = " ".join(x for x in (str(info.get("vendor") or "").strip(),
                                str(info.get("product") or "").strip()) if x)
    serial = str(info.get("serial") or "").strip()
    capacity = int(info.get("bytes") or 0)
    if not model or not serial or capacity <= 0:
        raise SystemExit("Physical disk model, serial and nonzero capacity are required; refusing to continue without them.")
    return {"model": model, "serial": serial, "capacity": capacity}


def assert_disk_safe_to_format(n: int, safety: dict | None = None, *, require_offline: bool = True) -> None:
    """Fail closed unless the selected disk has a complete, safe Windows record."""
    if safety is None:
        safety = disk_safety_info()
    s = safety.get(int(n))
    if not isinstance(s, dict) or s.get("complete") is not True:
        raise SystemExit(f"REFUSING to format Disk {n}: complete Windows disk-safety data is unavailable.")
    if type(s.get("system")) is not bool or type(s.get("boot")) is not bool or type(s.get("offline")) is not bool:
        raise SystemExit(f"REFUSING to format Disk {n}: Windows returned an incomplete safety state.")
    if not isinstance(s.get("letters"), list) or not isinstance(s.get("partitions"), str) \
            or type(s.get("partition_count")) is not int:
        raise SystemExit(f"REFUSING to format Disk {n}: partition safety data is incomplete.")
    if s["system"] or s["boot"]:
        raise SystemExit(
            f"REFUSING to format Disk {n}: it is the Windows system/boot disk. "
            "Select the blank PS3 target SSD instead (check capacity + serial in `info`).")
    if s["letters"]:
        raise SystemExit(
            f"REFUSING to format Disk {n}: it is mounted in Windows as [{', '.join(s['letters'])}]. "
            "Take the disk offline (Set-Disk -IsOffline $true) and remove its drive letters, then retry.")
    if s["partition_count"] or s["partitions"].strip():
        raise SystemExit(
            f"REFUSING to format Disk {n}: it contains partitions ({s['partitions']}). "
            "Use only a confirmed blank target with no mounted or unlettered partitions.")
    if require_offline and s["offline"] is not True:
        raise SystemExit(f"REFUSING to format Disk {n}: the disk is not confirmed OFFLINE in Windows.")


def _expected_identity(model: str | None, serial: str | None, capacity: int | None, role: str) -> dict | None:
    """Parse an optional GUI snapshot; all three fields are required together."""
    supplied = (model, serial, capacity)
    if not any(value is not None for value in supplied):
        return None
    if model is None or serial is None or capacity is None:
        raise SystemExit(f"{role} expected model, serial and capacity must be supplied together.")
    expected = {"model": model.strip(), "serial": serial.strip(), "capacity": capacity}
    if not expected["model"] or not expected["serial"] or type(capacity) is not int or capacity <= 0:
        raise SystemExit(f"{role} expected identity requires nonempty model/serial and positive capacity.")
    return expected


def _bind_physical_identity(info: dict, expected: dict | None, role: str) -> dict:
    """Bind the first selected occupant to an independent snapshot when supplied."""
    actual = _physical_identity(info)
    if expected is not None and actual != expected:
        raise SystemExit(f"{role} does not match the selected identity snapshot: expected {expected}, got {actual}.")
    return actual


def _revalidate_physical_identity(n: int, expected: dict, role: str) -> None:
    """Re-enumerate a disk number without ever replacing the original snapshot."""
    actual = _physical_identity(drive_info(n))
    if actual != expected:
        raise SystemExit(f"{role} disk {n} identity changed: expected {expected}, got {actual}; refusing disk access.")


def _revalidate_format_destination(n: int, expected: dict) -> None:
    """Re-bind the disk number immediately before opening it for raw writes."""
    _revalidate_physical_identity(n, expected, "Destination")
    assert_disk_safe_to_format(n)


def set_offline(n: int, offline: bool = True):
    flag = "$true" if offline else "$false"
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        f"Set-Disk -Number {int(n)} -IsOffline {flag}"],
                       capture_output=True, text=True, timeout=20, creationflags=_NO_WINDOW)
    if r.returncode == 0:
        return
    chk = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                          f"try {{ (Get-Disk -Number {int(n)}).IsOffline }} catch {{ 'missing' }}"],
                         capture_output=True, text=True, timeout=20, creationflags=_NO_WINDOW)
    state = chk.stdout.strip()
    if chk.returncode == 0 and offline and state == "True":
        return
    if chk.returncode == 0 and not offline and state == "False":
        return
    raise RuntimeError(f"Set-Disk failed for disk {n}: {r.stderr.strip() or r.stdout.strip()} (state={state})")


# ───────────────────────────── Crypto ─────────────────────────────

def derive_keys(erk: bytes) -> dict:
    if len(erk) != 48:
        raise ValueError("eid_root_key must be exactly 48 bytes")

    def enc(seed: bytes) -> bytes:
        c = Cipher(algorithms.AES(erk[:32]), modes.CBC(erk[32:48])).encryptor()
        return c.update(seed) + c.finalize()

    return {"xts_data": enc(SEED_ATA_DATA)[:16],
            "xts_tweak": enc(SEED_ATA_TWEAK)[:16],
            "cbc": enc(SEED_ATA_DATA)[:24]}


def load_key_material(path: str) -> dict:
    """Load a key file: 48-byte eid_root_key (ERK) or a pre-derived HDD key
    (24-byte ATA key for NAND CBC-192, 32-byte data+tweak key for NOR XTS-128; qCFW dumps)."""
    data = Path(path).read_bytes()
    if len(data) == 48:
        return {"kind": "eid-root", "keys": derive_keys(data), "modes": ["nand", "nor"]}
    if len(data) == 24:
        return {"kind": "derived", "keys": {"xts_data": b"", "xts_tweak": b"", "cbc": data}, "modes": ["nand"]}
    if len(data) == 32:
        return {"kind": "derived", "keys": {"xts_data": data[:16], "xts_tweak": data[16:], "cbc": b""}, "modes": ["nor"]}
    raise SystemExit("Key file must be 48 bytes (eid_root_key), 24 bytes (NAND ATA key) or 32 bytes (NOR XTS key)")


def bswap16(b: bytes) -> bytes:
    o = bytearray(b)
    o[0::2], o[1::2] = b[1::2], b[0::2]
    return bytes(o)


def _aes_ecb(k: bytes, blk: bytes, encrypt: bool) -> bytes:
    c = Cipher(algorithms.AES(k), modes.ECB()).encryptor() if encrypt else Cipher(algorithms.AES(k), modes.ECB()).decryptor()
    return c.update(blk) + c.finalize()


def _mul_alpha(t: bytes) -> bytes:
    lo, hi = struct.unpack("<QQ", t)
    carry = hi >> 63
    hi = ((hi << 1) | (lo >> 63)) & 0xFFFFFFFFFFFFFFFF
    lo = (lo << 1) & 0xFFFFFFFFFFFFFFFF
    if carry:
        lo ^= 0x87
    return struct.pack("<QQ", lo, hi)


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b))


def xts_decrypt_sector(ct: bytes, sector: int, data_key: bytes, tweak_key: bytes) -> bytes:
    t = _aes_ecb(tweak_key, struct.pack("<Q", sector) + b"\x00" * 8, True)
    out = bytearray()
    for i in range(0, len(ct), 16):
        cc = _aes_ecb(data_key, _xor(ct[i:i + 16], t), False)
        out += _xor(cc, t)
        t = _mul_alpha(t)
    return bytes(out)


def xts_encrypt_sector(pt: bytes, sector: int, data_key: bytes, tweak_key: bytes) -> bytes:
    t = _aes_ecb(tweak_key, struct.pack("<Q", sector) + b"\x00" * 8, True)
    out = bytearray()
    for i in range(0, len(pt), 16):
        cc = _aes_ecb(data_key, _xor(pt[i:i + 16], t), True)
        out += _xor(cc, t)
        t = _mul_alpha(t)
    return bytes(out)


def cbc_decrypt_sector(ct: bytes, key: bytes) -> bytes:
    c = Cipher(algorithms.AES(key), modes.CBC(bytes(16))).decryptor()
    return c.update(ct) + c.finalize()


def decrypt_blocks(data: bytes, start_sector: int, mode: str, keys: dict) -> bytes:
    """Decrypt raw encrypted disk bytes. mode = 'nand' (CBC-192) or 'nor' (XTS-128)."""
    data = bswap16(data)
    out = bytearray()
    for i in range(0, len(data), 512):
        sec = start_sector + i // 512
        if mode == "nand":
            out += cbc_decrypt_sector(data[i:i + 512], keys["cbc"])
        else:
            out += xts_decrypt_sector(data[i:i + 512], sec, keys["xts_data"], keys["xts_tweak"])
    return bytes(out)


# ───────────────────────────── PS3 partition table ─────────────────────────────

def parse_ps3pt(pt: bytes, total_sectors: int):
    """Parse decrypted sector 0. Returns [(start,len)x3] or None.

    PS3 partition entries are at 0x30 (VFLASH), 0xC0 (USERDATA), 0x150 (CACHE):
    16 bytes each: start LBA (BE u64), sector count (BE u64), followed by ACL list.
    """
    if len(pt) < 0x180:
        return None
    entries = [struct.unpack_from(">QQ", pt, off) for off in (0x30, 0xC0, 0x150)]
    (s1, l1), (s2, l2), (s3, l3) = entries
    ok = (0 < l1 <= total_sectors and s1 <= 0x10000 and s1 + l1 <= total_sectors
          and l2 > 0 and s2 >= s1 + l1 and s2 + l2 <= total_sectors
          and l3 > 0 and s3 >= s2 + l2 and s3 + l3 <= total_sectors)
    return entries if ok else None


def classify_disk(n: int, keys: dict) -> dict:
    """Identify a disk: blank / PS3 formatted (NAND or NOR) + USERDATA sector."""
    info = drive_info(n)
    total = info["bytes"] // 512
    try:
        raw0 = read_sectors(n, 0, 1)
    except OSError as exc:
        return {**info, "kind": "error", "prepared": False, "error": str(exc)}
    if all(b == 0 for b in raw0):
        return {**info, "kind": "blank", "prepared": False, "model": None, "crypto": None,
                "userdata_start": None, "userdata_sectors": None, "entries": None}
    for mode in ("nand", "nor"):
        if mode == "nand" and not keys.get("cbc"):
            continue
        if mode == "nor" and not keys.get("xts_data"):
            continue
        dec = decrypt_blocks(raw0, 0, mode, keys)
        entries = parse_ps3pt(dec, total)
        if entries:
            start = entries[1][0]
            magic = False
            try:
                probe = read_sectors(n, start + 128, 4)
                pdec = decrypt_blocks(probe, start + 128, mode, keys)
                magic = pdec[0x55C:0x560] == UFS2_MAGIC
            except Exception:
                pass
            return {**info, "kind": "ps3",
                    "model": "NAND" if mode == "nand" else "NOR/Slim",
                    "crypto": "cbc192-bswap16" if mode == "nand" else "xts128",
                    "userdata_start": start,
                    "userdata_sectors": entries[1][1],
                    "entries": [{"start": e[0], "sectors": e[1]} for e in entries],
                    "ufs2_magic": bool(magic),
                    "prepared": bool(magic)}
    return {**info, "kind": "unknown", "prepared": False, "model": None, "crypto": None,
            "userdata_start": None, "userdata_sectors": None, "entries": None}


# ───────────────────────────── UI / formatting helpers ─────────────────────────────

def classify_image(path, keys, mode):
    """Classify a raw PS3 disk image (full disk image)."""
    p = Path(path)
    total = p.stat().st_size
    with open(p, "rb") as f:
        f.seek(0); raw0 = f.read(512)
        if len(raw0) != 512:
            raise SystemExit("image too small")
        dec = decrypt_blocks(raw0, 0, mode, keys)
        entries = parse_ps3pt(dec, total // 512)
        if not entries:
            raise SystemExit("image is not a PS3 disk image (partition table invalid)")
        start = entries[1][0]
        f.seek((start + 128) * 512); probe = f.read(4 * 512)
        pdec = decrypt_blocks(probe, start + 128, mode, keys)
        magic = pdec[0x55C:0x560] == UFS2_MAGIC
    return {"kind": "ps3", "model": "NAND" if mode == "nand" else "NOR/Slim",
            "crypto": "cbc192-bswap16" if mode == "nand" else "xts128",
            "userdata_start": start, "userdata_sectors": entries[1][1],
            "ufs2_magic": bool(magic), "prepared": bool(magic), "bytes": total}


def human_gb(n: int) -> str:
    return f"{n / (1000 ** 3):.2f} GB"


def print_disk_table(rows: list, keys=None):
    print(f"{'Disk':>4}  {'Bus':<4} {'Size':>12}  {'Model':<28} {'Serial':<20} Status")
    print("-" * 100)
    for r in rows:
        r = dict(r)
        if keys is not None and r.get("kind") is None:
            try:
                r.update(classify_disk(r["disk"], keys))
            except Exception as exc:
                r["kind"] = "error"; r["error"] = str(exc)
        kind = r.get("kind", "?")
        if kind == "ps3":
            status = f"PS3 {r.get('model')} ({r.get('crypto')}) USERDATA@sec {r.get('userdata_start')}" + ("" if r.get("prepared") else " [!] not clean UFS2")
        elif kind == "blank":
            status = "blank / not PS3-formatted"
        elif kind == "unknown":
            status = "unknown layout"
        else:
            status = kind + (f" ({r.get('error', '')})" if r.get("error") else "")
        print(f"{r['disk']:>4}  {r['bus']:<4} {human_gb(r['bytes']):>12}  {(r['vendor'] + ' ' + r['product']).strip()[:28]:<28} {r['serial'][:20]:<20} {status}")


# ───────────────────────────── PS3HDDTool CLI wrapper ─────────────────────────────

def find_cli(explicit=None) -> Path | None:
    cands = []
    if explicit:
        cands.append(Path(explicit))
    cands += [HERE / "cli" / "PS3HddTool.Migrate.exe",
              HERE / "ps3hddtool" / "cli" / "PS3HddTool.Migrate.exe"]
    if os.environ.get("PS3BACKUP_DIR"):
        cands.append(Path(os.environ["PS3BACKUP_DIR"]) / "ps3hddtool" / "cli" / "PS3HddTool.Migrate.exe")
    cands += [Path(os.environ.get("LOCALAPPDATA", "")) / "PS3DriveMigrator" / "cli" / "PS3HddTool.Migrate.exe"]
    for c in cands:
        if c.is_file():
            return c
    return None


def ensure_cli(explicit=None) -> Path:
    p = find_cli(explicit)
    if p:
        return p
    dest = HERE / "cli"
    dest.mkdir(parents=True, exist_ok=True)
    zpath = dest / "PS3HDDTool-CLI-v1.4.0-win-x64.zip"
    print(f"Downloading PS3HDDTool CLI {CLI_TAG} ...")
    urllib.request.urlretrieve(CLI_ZIP_URL, zpath)
    h = hashlib.sha256(zpath.read_bytes()).hexdigest()
    if h.lower() != CLI_ZIP_SHA256:
        zpath.unlink(missing_ok=True)
        raise SystemExit(f"Downloaded CLI SHA-256 mismatch: {h}")
    with zipfile.ZipFile(zpath) as z:
        z.extractall(dest)
    exe = dest / "PS3HddTool.Migrate.exe"
    if not exe.is_file():
        raise SystemExit("CLI extraction failed: PS3HddTool.Migrate.exe not found")
    print(f"PS3HDDTool CLI ready at {exe}")
    return exe


def _run_cli_capture(cli: Path, args: list) -> tuple[int, str, str]:
    r = subprocess.run([str(cli)] + args, capture_output=True, text=True, creationflags=_NO_WINDOW)
    return r.returncode, r.stdout, r.stderr


def _stream_cli(cli: Path, args: list, log_path: Path | None = None,
                echo_events: bool = False) -> tuple[int, dict | None, list]:
    """Run CLI with --json and pretty-print NDJSON events. Returns (exit, final_result_event, raw_lines).

    Set echo_events only for front-ends that consume the native NDJSON stdout.
    """
    proc = subprocess.Popen([str(cli)] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, bufsize=1, errors="replace", creationflags=_NO_WINDOW)
    events = []
    final = None
    last_print = 0.0
    logf = open(log_path, "a", encoding="utf-8") if log_path else None
    try:
        if proc.stdout:
            for line in proc.stdout:
                line = line.rstrip("\r\n")
                if not line:
                    continue
                events.append(line)
                if logf:
                    logf.write(line + "\n"); logf.flush()
                if echo_events:
                    print(line, flush=True)
                try:
                    ev = json.loads(line)
                except Exception:
                    print("  " + line)
                    continue
                et = ev.get("type")
                d = ev.get("data") or {}
                if et == "progress":
                    now = time.time()
                    if now - last_print >= 2.0:
                        last_print = now
                        pr = d.get("progress") or {}
                        if pr:
                            pct = d.get("phasePercent")
                            pct_s = f"{pct:5.1f}%" if isinstance(pct, (int, float)) else "  ?  "
                            print(f"  [{pr.get('Phase','?')}] {pct_s}  nodes {pr.get('NodesCompleted', '?')}/{pr.get('NodesTotal', '?')}"
                                  f"  {pr.get('Completed', '?')}/{pr.get('Total', '?')} {pr.get('Unit', '')}")
                elif et == "heartbeat":
                    pass
                elif et == "result":
                    final = ev
                elif et == "error":
                    print("  ERROR:", json.dumps(d)[:600])
        err = proc.stderr.read() if proc.stderr else ""
        if err.strip():
            print("STDERR:", err.strip()[:1500])
        rc = proc.wait()
        return rc, final, events
    finally:
        if logf:
            logf.close()


# ───────────────────────────── PC-side PS3 destination formatter ─────────────────────────────
# Builds a PS3-compatible destination from scratch on Windows: PS3 partition table +
# fresh big-endian UFS2 (block 16384 / frag 4096, 36992 inodes/group, 73900 frags/group)
# + copy of the old drive's VFLASH (256 MB, same LBA) and CACHE (2 GB).
# Geometry matches Sony's sys_fs_newfs layout and passes PS3HDDTool's validation.

BLOCK = 16384
FRAG = 4096
FPB = BLOCK // FRAG
IPG = 36992
FPG = 73900
SBLK = 20
CBLK = 24
IBLK = 28
IBLK_FRAGS = (IPG * 256 + FRAG - 1) // FRAG   # 2312
DBLK = IBLK + IBLK_FRAGS                       # 2340
CGSIZE = BLOCK
IUSED_OFF = 168
FREE_OFF = IUSED_OFF + (IPG + 7) // 8          # 4792
CLUSTERSUM_OFF = 14028                          # roundup(FREE_OFF + free map, 4) - 4 (entry 0 overlaps map tail)
CLUSTEROFF = 14064                              # cluster bitmap (1 bit per full block)
CONTIGSUM = 8                                   # fs_contigsumsize
NEXTFREE_OFF = CLUSTEROFF + ((FPG // FPB + 7) // 8)   # 16374 (constant for all CGs in PS3 format)
INITEDIBLK = 128                                # PS3 format: cg_initediblk = 2 * inopb (grows when used)
VFLASH_LEN = 0x80000                           # 256 MB in sectors
CACHE_LEN_DEFAULT = 4194296                    # sectors (~2 GB)


def ps3_layout(total_sectors: int, cache_len: int = CACHE_LEN_DEFAULT) -> dict:
    vstart, vlen = 8, VFLASH_LEN
    ustart = vstart + vlen + 24
    cstart = total_sectors - 8 - cache_len
    ulen = cstart - ustart
    if ulen <= 0:
        raise ValueError("disk too small for this cache length")
    avail_frags = (ulen * 512) // FRAG
    # PS3's sys_fs_newfs covers the WHOLE USERDATA partition: ncg = ceil(size/fpg)
    # and the last CG is partial (ndblk = size - (ncg-1)*fpg).
    ncg = (avail_frags + FPG - 1) // FPG
    if ncg < 1:
        raise ValueError("disk too small for a PS3 UFS2 filesystem")
    size_frags = avail_frags
    cssize = ((ncg * 16 + FRAG - 1) // FRAG) * FRAG
    root_frag = DBLK + cssize // FRAG
    root_frag += (FPB - root_frag % FPB) % FPB
    if root_frag >= FPG:
        raise ValueError("summary table does not fit in CG0")
    return {"total_sectors": total_sectors, "vflash_start": vstart, "vflash_len": vlen,
            "userdata_start": ustart, "userdata_len": ulen,
            "userdata_frags": size_frags, "ncg": ncg, "cssize": cssize, "csaddr": DBLK,
            "cache_start": cstart, "cache_len": cache_len, "root_frag": root_frag}


def ps3pt_bytes(layout: dict) -> bytes:
    t = bytearray(512)
    t[0x14:0x18] = bytes.fromhex("0face0ff")
    t[0x1C:0x20] = bytes.fromhex("deadface")
    struct.pack_into(">I", t, 0x24, 3)
    struct.pack_into(">I", t, 0x2C, 2)
    t[0x40:0x50] = bytes.fromhex("1070000001000001000000000000000b")
    t[0x50:0x60] = bytes.fromhex("10700000020000010000000000000003")
    t[0xD0:0xE0] = bytes.fromhex("10700000010000010000000000000003")
    t[0xE0:0xF0] = bytes.fromhex("10700000020000010000000000000003")
    t[0xF0:0x100] = bytes.fromhex("10200000030000010000000000000003")
    t[0x160:0x170] = bytes.fromhex("10700000010000010000000000000003")
    t[0x170:0x180] = bytes.fromhex("10700000020000010000000000000003")
    struct.pack_into(">QQ", t, 0x30, layout["vflash_start"], layout["vflash_len"])
    struct.pack_into(">QQ", t, 0xC0, layout["userdata_start"], layout["userdata_len"])
    struct.pack_into(">QQ", t, 0x150, layout["cache_start"], layout["cache_len"])
    return bytes(t)


def _build_superblock(layout: dict, totals: tuple) -> bytearray:
    """Build an 8192-byte PS3-format UFS2 superblock.

    Field values match a real console-formatted PS3 filesystem (power-on format,
    1 TB reference in sb_dest.bin) — notably fs_flags=2 (FS_DOSOFTDEP),
    fs_contigsumsize=8 with cluster maps, fs_old_flags=0x80 (FS_FLAGS_UPDATED),
    fs_fsmnt="/cell_mw_cfs" and the PS3 tail fields.
    """
    sb = bytearray(8192)

    def w32(o, v):
        struct.pack_into(">I", sb, o, v & 0xFFFFFFFF)

    def w64(o, v):
        struct.pack_into(">Q", sb, o, v)

    def wi(o, v):
        struct.pack_into(">i", sb, o, v)

    wi(0x08, SBLK); wi(0x0C, CBLK); wi(0x10, IBLK); wi(0x14, DBLK)
    wi(0x28, 0x7810)                       # fs_old_dsize leftover (PS3 writes it)
    wi(0x2C, layout["ncg"])
    wi(0x30, BLOCK); wi(0x34, FRAG); wi(0x38, FPB)
    wi(0x3C, 8)
    w32(0x48, (~(BLOCK - 1)) & 0xFFFFFFFF)
    w32(0x4C, (~(FRAG - 1)) & 0xFFFFFFFF)
    wi(0x50, 14); wi(0x54, 12)
    wi(0x58, 8)                            # fs_maxcontig
    wi(0x5C, 2048)                         # fs_maxbpg
    wi(0x60, 2); wi(0x64, 3)
    wi(0x68, 4096)                         # fs_sbsize (PS3: 4096)
    wi(0x74, BLOCK // 8)                   # fs_nindir 2048
    wi(0x78, BLOCK // 256)                 # fs_inopb 64
    w32(0x94, 0xF535BD07)                  # constant (same in 80 GB PS3 FS)
    wi(0x9C, layout["cssize"]); wi(0xA0, CGSIZE)
    wi(0xB8, IPG); wi(0xBC, FPG)
    sb[0xD1] = 1                           # fs_clean
    sb[0xD3] = 0x80                        # fs_old_flags = FS_FLAGS_UPDATED
    fsmnt = b"/cell_mw_cfs"
    sb[0xD4:0xD4 + len(fsmnt)] = fsmnt     # fs_fsmnt
    wi(0x35C, 0x4000)
    w64(0x3E8, 65536)                      # fs_sblockloc (SBLOCK_UFS2)
    w64(0x430, int(time.time()))
    w64(0x438, layout["userdata_frags"])
    reserved = DBLK + (layout["ncg"] - 1) * (DBLK - SBLK) + layout["cssize"] // FRAG
    w64(0x440, layout["userdata_frags"] - reserved)
    w64(0x448, layout["csaddr"])
    wi(0x4AC, 16384); wi(0x4B0, 64)
    wi(0x520, 2)                           # fs_flags = FS_DOSOFTDEP
    wi(0x524, CONTIGSUM)                   # fs_contigsumsize = 8 (cluster maps enabled)
    wi(0x528, 120)                         # fs_maxsymlinklen
    wi(0x52C, 0)                           # fs_old_inodefmt (PS3: 0)
    w32(0x530, 0x00008010)
    w32(0x534, 0x0202FFFF)
    w32(0x538, 0)
    w32(0x53C, 0x00003FFF)
    w32(0x540, 0)
    w32(0x544, 0x00000FFF)
    w32(0x548, 0)
    ndir, nbfree, nifree, nffree = totals
    struct.pack_into(">qqqqq", sb, 0x3F0, ndir, nbfree, nifree, nffree, 0)
    wi(0x55C, 0x19540119)
    return sb


def _build_cg(cg_index: int, layout: dict) -> tuple:
    """Build one PS3-format cylinder-group header (16 KB).

    Handles the partial last CG (fragments = userdata_frags - cg_index*FPG),
    and maintains the cluster bitmap + cluster summary like the PS3 format
    (fs_contigsumsize=8).
    """
    size = layout["userdata_frags"]
    fragments = min(FPG, size - cg_index * FPG)
    raw = bytearray(CGSIZE)
    inode_used = bytearray((IPG + 7) // 8)
    used = 3 if cg_index == 0 else 0   # inodes 0,1 reserved; 2 = root
    for i in range(used):
        inode_used[i // 8] |= 1 << (i % 8)
    raw[IUSED_OFF:IUSED_OFF + len(inode_used)] = inode_used
    fmap = bytearray((fragments + 7) // 8)
    cs_end = layout["csaddr"] + layout["cssize"] // FRAG
    for f in range(fragments):
        g = cg_index * FPG + f
        reserved = (f < DBLK and (cg_index == 0 or f >= SBLK)) or (layout["csaddr"] <= g < cs_end)
        if not reserved and g != layout["root_frag"]:
            fmap[f // 8] |= 1 << (f % 8)
    raw[FREE_OFF:FREE_OFF + len(fmap)] = fmap

    # cluster bitmap: 1 bit per block (4 frags), set iff the whole block is free
    nclblks = fragments // FPB
    cbits = bytearray((nclblks + 7) // 8)
    for b in range(nclblks):
        lo = b * FPB
        if all(fmap[(lo + j) // 8] & (1 << ((lo + j) % 8)) for j in range(FPB)):
            cbits[b // 8] |= 1 << (b % 8)
    # cluster summary: counts of runs in cluster bitmap, clamped to contigsumsize
    csum = [0] * (CONTIGSUM + 1)
    run = 0
    for b in range(nclblks):
        if cbits[b // 8] & (1 << (b % 8)):
            run += 1
        else:
            if run:
                csum[min(run, CONTIGSUM)] += 1
                run = 0
    if run:
        csum[min(run, CONTIGSUM)] += 1
    raw[CLUSTEROFF:CLUSTEROFF + len(cbits)] = cbits
    # entry 0 at CLUSTERSUM_OFF is unused (overlaps free-map tail) - write only 1..8
    for k in range(1, CONTIGSUM + 1):
        struct.pack_into(">i", raw, CLUSTERSUM_OFF + 4 * k, csum[k])

    nb = 0; nf = 0; frsum = [0] * FPB
    for b in range(0, fragments, FPB):
        free = 0; run = 0
        for j in range(min(FPB, fragments - b)):
            if fmap[(b + j) // 8] & (1 << ((b + j) % 8)):
                free += 1; run += 1
            else:
                if 0 < run < FPB:
                    frsum[run] += 1
                run = 0
        if 0 < run < FPB:
            frsum[run] += 1
        if free == FPB:
            nb += 1
        else:
            nf += free
    nifree = IPG - used
    ndir = 1 if cg_index == 0 else 0
    struct.pack_into(">i", raw, 4, 0x90255)
    struct.pack_into(">i", raw, 12, cg_index)
    struct.pack_into(">i", raw, 0x14, fragments)
    struct.pack_into(">iiii", raw, 0x18, ndir, nb, nifree, nf)
    for k in range(1, FPB):
        struct.pack_into(">i", raw, 0x34 + k * 4, frsum[k])
    struct.pack_into(">i", raw, 0x5C, IUSED_OFF)
    struct.pack_into(">i", raw, 0x60, FREE_OFF)
    struct.pack_into(">i", raw, 0x64, NEXTFREE_OFF)
    struct.pack_into(">i", raw, 0x68, CLUSTERSUM_OFF)
    struct.pack_into(">i", raw, 0x6C, CLUSTEROFF)
    struct.pack_into(">i", raw, 0x70, nclblks)
    struct.pack_into(">i", raw, 0x74, IPG)
    struct.pack_into(">i", raw, 0x78, min(IPG, INITEDIBLK))
    return raw, (ndir, nb, nifree, nf)


def _root_inode(root_frag: int) -> bytes:
    ino = bytearray(256)
    struct.pack_into(">H", ino, 0x00, 0x41FF)
    struct.pack_into(">h", ino, 0x02, 2)
    struct.pack_into(">I", ino, 0x0C, BLOCK)
    struct.pack_into(">q", ino, 0x10, 512)
    struct.pack_into(">q", ino, 0x18, 8)
    now = int(time.time())
    for off in (0x20, 0x28, 0x30, 0x38):
        struct.pack_into(">q", ino, off, now)
    struct.pack_into(">Q", ino, 0x70, root_frag)
    return bytes(ino)


def _root_dir() -> bytes:
    d = bytearray(FRAG)
    struct.pack_into(">I", d, 0, 2)
    struct.pack_into(">H", d, 4, 12)
    d[6] = 4; d[7] = 1; d[8] = ord(".")
    struct.pack_into(">I", d, 12, 2)
    struct.pack_into(">H", d, 16, 500)
    d[18] = 4; d[19] = 2; d[20:22] = b".."
    return bytes(d)


def encrypt_plain(data: bytes, abs_sector: int, mode: str, keys: dict) -> bytes:
    """Encrypt plaintext sectors the way a PS3 drive stores them."""
    if len(data) % 512:
        raise ValueError("sector-aligned data required")
    out = bytearray()
    if mode == "nand":
        for i in range(0, len(data), 512):
            c = Cipher(algorithms.AES(keys["cbc"]), modes.CBC(bytes(16))).encryptor()
            out += c.update(data[i:i + 512]) + c.finalize()
    else:
        xkey = keys["xts_data"] + keys["xts_tweak"]
        for i in range(0, len(data), 512):
            sec = abs_sector + i // 512
            c = Cipher(algorithms.AES(xkey), modes.XTS(struct.pack("<Q", sec) + b"\x00" * 8)).encryptor()
            out += c.update(data[i:i + 512]) + c.finalize()
    return bswap16(bytes(out))


FSCTL_SET_SPARSE = 0x000900C4


def mark_file_sparse(f) -> bool:
    """Mark an open Windows file as sparse so high-offset writes don't zero-fill."""
    if os.name != "nt":
        return False
    try:
        import msvcrt
        h = msvcrt.get_osfhandle(f.fileno())
        returned = wt.DWORD()
        ok = k32.DeviceIoControl(wt.HANDLE(h), FSCTL_SET_SPARSE, None, 0, None, 0,
                                 ctypes.byref(returned), None)
        return bool(ok)
    except Exception:
        return False


class RawDrive:
    """Persistent raw physical-drive handle."""

    def __init__(self, n: int, write: bool = False):
        flags = 0x80000000 if write else 0  # FILE_FLAG_WRITE_THROUGH
        access = GENERIC_READ | (GENERIC_WRITE if write else 0)
        # Share reads so identity/safety revalidation can use the same device, but
        # do not share write access: a second physical writer then fails to open.
        share = FILE_SHARE_READ if write else FILE_SHARE_RWD
        h = k32.CreateFileW(dev_path(n), access, share, None, OPEN_EXISTING, flags, None)
        if h is None or h == wt.HANDLE(-1).value:
            raise OSError(ctypes.get_last_error(), f"cannot open {dev_path(n)}")
        self.h = h
        self.n = int(n)

    def read(self, offset: int, length: int) -> bytes:
        out = bytearray(); pos = offset
        while length > 0:
            n = min(length, 4 * 1024 * 1024)
            li = ctypes.c_longlong(pos)
            if not k32.SetFilePointerEx(self.h, li.value, ctypes.byref(li), 0):
                raise OSError(ctypes.get_last_error(),
                              f"SetFilePointerEx failed for read at byte {pos} on {dev_path(getattr(self, 'n', '?'))}")
            buf = ctypes.create_string_buffer(n); got = wt.DWORD()
            if not k32.ReadFile(self.h, buf, n, ctypes.byref(got), None):
                raise OSError(ctypes.get_last_error(), f"ReadFile failed at byte {pos} ({n} bytes requested)")
            if got.value != n:
                raise OSError(0, f"short raw-disk read at byte {pos}: got {got.value} of {n} bytes")
            out += buf.raw; pos += n; length -= n
        return bytes(out)

    def write(self, offset: int, data: bytes):
        mv = memoryview(data); pos = offset; done = 0
        while done < len(mv):
            n = min(len(mv) - done, 4 * 1024 * 1024)
            chunk = bytes(mv[done:done + n])
            li = ctypes.c_longlong(pos)
            if not k32.SetFilePointerEx(self.h, li.value, ctypes.byref(li), 0):
                raise OSError(ctypes.get_last_error(),
                              f"SetFilePointerEx failed for write at byte {pos} on {dev_path(getattr(self, 'n', '?'))}")
            buf = ctypes.create_string_buffer(chunk, n); written = wt.DWORD()
            if not k32.WriteFile(self.h, buf, n, ctypes.byref(written), None):
                raise OSError(ctypes.get_last_error(), f"WriteFile failed at byte {pos} ({n} bytes requested)")
            if written.value != n:
                raise OSError(0, f"short raw-disk write at byte {pos}: wrote {written.value} of {n} bytes")
            pos += n; done += n

    def flush(self):
        if not k32.FlushFileBuffers(self.h):
            raise OSError(ctypes.get_last_error(), "FlushFileBuffers failed for raw physical drive")

    def close(self):
        k32.CloseHandle(self.h)


class FileDrive:
    def __init__(self, path):
        self.f = open(path, "r+b")

    def read(self, offset, length):
        self.f.seek(offset); return self.f.read(length)

    def write(self, offset, data):
        self.f.seek(offset); self.f.write(data)

    def flush(self):
        self.f.flush(); os.fsync(self.f.fileno())

    def close(self):
        self.f.close()


def format_ps3_target(target, total_bytes: int, layout: dict, mode: str, keys: dict,
                      src_drive=None, src_layout: dict | None = None,
                      copy_vflash: bool = True, copy_cache: bool = True, progress=print) -> None:
    """Write PS3 partition table + fresh UFS2 + copied VFLASH/CACHE to target."""
    part_off = layout["userdata_start"] * 512

    def p(msg):
        if progress:
            progress(msg)

    def write_plain(off: int, plain: bytes):
        if off % 512 or len(plain) % 512:
            raise ValueError("unaligned write")
        target.write(off, encrypt_plain(plain, off // 512, mode, keys))

    # 1) build cylinder groups + totals. PS3 format covers the WHOLE USERDATA partition:
    #    ncg = ceil(userdata_frags/FPG) and the last CG may be partial. Full CGs share one
    #    template ("cgx"); CG0 and the optional partial last CG are built separately.
    p("  building cylinder groups ...")
    ncg = layout["ncg"]
    last_idx = ncg - 1
    last_frags = layout["userdata_frags"] - last_idx * FPG
    partial_last = last_frags < FPG
    cg0, cnt0 = _build_cg(0, layout)
    cgx, cntx = None, (0, 0, 0, 0)
    cgl, cntl = None, (0, 0, 0, 0)
    if ncg > 1:
        cgx, cntx = _build_cg(1, layout)
        if partial_last and ncg > 2:
            cgl, cntl = _build_cg(last_idx, layout)
    totals = [0, 0, 0, 0]
    for c in range(ncg):
        if c == 0:
            cnt = cnt0
        elif cgl is not None and c == last_idx:
            cnt = cntl
        else:
            cnt = cntx
        for i in range(4):
            totals[i] += cnt[i]
    sb = _build_superblock(layout, tuple(totals))
    summary = bytearray(layout["cssize"])
    struct.pack_into(">iiii", summary, 0, *cnt0)
    for c in range(1, ncg):
        cnt = cntl if (cgl is not None and c == last_idx) else cntx
        struct.pack_into(">iiii", summary, c * 16, *cnt)

    # 2) write metadata (encrypted)
    p("  writing partition table ...")
    write_plain(0, ps3pt_bytes(layout))
    p("  writing superblock / summary / root ...")
    write_plain(part_off + 65536, bytes(sb))
    write_plain(part_off + layout["csaddr"] * FRAG, bytes(summary))
    write_plain(part_off + layout["root_frag"] * FRAG, _root_dir())
    # Every CG advertises cg_initediblk = 128 (the first 128 inode slots are
    # "initialized" per UFS2).  The PS3 fsck walks those slots and treats any
    # non-zero di_mode as an allocated inode, so stale inode data left in them
    # (e.g. from a previously used SSD) must not survive our format.
    # Clear the first INITEDIBLK inodes of every CG, then write the root inode.
    zero_inodes_plain = bytes(INITEDIBLK * 256)          # 32 KiB = 8 frags
    zero_inodes_ct = encrypt_plain(zero_inodes_plain, 0, "nand", keys) if mode == "nand" else None
    root_inode_plain = _root_inode(layout["root_frag"]) + bytes(256)
    p(f"  writing {layout['ncg']} cylinder-group headers + backup superblocks + inode tables ...")
    for c in range(ncg):
        if c == 0:
            raw = cg0
        elif cgl is not None and c == last_idx:
            raw = cgl
        else:
            raw = bytearray(cgx)
            struct.pack_into(">i", raw, 12, c)
        cg_off = part_off + (c * FPG + CBLK) * FRAG
        sb_off = part_off + (c * FPG + SBLK) * FRAG
        ino_off = part_off + (c * FPG + IBLK) * FRAG
        write_plain(cg_off, bytes(raw))
        write_plain(sb_off, bytes(sb))
        if zero_inodes_ct is not None:
            # NAND CBC uses a zero IV per 512-byte sector and has no sector
            # tweak, so one pre-encrypted zero image is valid at every offset.
            target.write(ino_off, zero_inodes_ct)
        else:
            write_plain(ino_off, zero_inodes_plain)
        if c == 0:
            write_plain(ino_off + 512, root_inode_plain)   # inode 2 (offset 2*256)

    # 3) copy VFLASH (raw, same LBA -> same ciphertext for both NAND and NOR)
    if copy_vflash and src_drive is not None and src_layout is not None:
        p("  copying VFLASH (256 MB) ...")
        total = min(layout["vflash_len"], src_layout["vflash_len"]) * 512
        done = 0
        while done < total:
            n = min(4 * 1024 * 1024, total - done)
            data = src_drive.read(src_layout["vflash_start"] * 512 + done, n)
            target.write(layout["vflash_start"] * 512 + done, data)
            done += n

    # 4) copy CACHE (raw for NAND; decrypt+re-encrypt for NOR because tweak uses LBA)
    if copy_cache and src_drive is not None and src_layout is not None:
        p("  copying CACHE (~2 GB) ...")
        total = min(layout["cache_len"], src_layout["cache_len"]) * 512
        src_lba = src_layout["cache_start"]; dst_lba = layout["cache_start"]
        done = 0
        while done < total:
            n = min(4 * 1024 * 1024, total - done)
            data = src_drive.read(src_lba * 512 + done, n)
            if mode == "nor":
                plain = decrypt_blocks(data, src_lba + done // 512, "nor", keys)
                data = encrypt_plain(plain, dst_lba + done // 512, "nor", keys)
            target.write(dst_lba * 512 + done, data)
            done += n

    target.flush()
    p("  target flushed.")


def cmd_prepare_dest(args) -> int:
    need_admin = args.dest is not None
    if need_admin:
        _require_admin()
    kp = resolve_key(args)
    if not kp:
        raise SystemExit("Missing key file (--key PATH): 48-byte eid_root_key or 24/32-byte derived HDD key "
                         "(PS3HEN cannot dump an ERK - you need full CFW or qCFW keys).")
    km = load_key_material(kp)
    keys = km["keys"]

    src = None; src_layout = None; crypto = args.crypto
    if args.source is not None:
        _require_admin()
        source_identity = _bind_physical_identity(
            drive_info(args.source),
            _expected_identity(getattr(args, "expect_source_model", None),
                               getattr(args, "expect_source_serial", None),
                               getattr(args, "expect_source_size", None), "Format source"),
            "Format source")
        src = classify_disk(args.source, keys)
        print(f"Source disk {args.source}: {src.get('model')} ({src.get('crypto')})")
        if src.get("kind") != "ps3":
            raise SystemExit("Source is not a valid PS3 drive.")
        if crypto == "auto":
            crypto = "nand" if src["crypto"].startswith("cbc") else "nor"
        src_entries = src["entries"]
        src_layout = {"vflash_start": src_entries[0]["start"], "vflash_len": src_entries[0]["sectors"],
                      "userdata_start": src_entries[1]["start"], "userdata_len": src_entries[1]["sectors"],
                      "cache_start": src_entries[2]["start"], "cache_len": src_entries[2]["sectors"]}
    src_img = getattr(args, "source_image", None)
    if src_img:
        imgp = Path(src_img).resolve()
        if not imgp.is_file():
            raise SystemExit("source image not found: " + str(imgp))
        total_src = imgp.stat().st_size // 512
        with open(imgp, "rb") as f:
            raw0s = f.read(512)
        ent = None
        if crypto == "auto":
            for mt in ("nand", "nor"):
                if mt not in km["modes"]:
                    continue
                try:
                    dec = decrypt_blocks(raw0s, 0, mt, keys)
                    ent = parse_ps3pt(dec, total_src)
                except Exception:
                    ent = None
                if ent:
                    crypto = mt
                    break
        else:
            mt = "nand" if crypto in ("nand", "cbc192-bswap16") else "nor"
            dec = decrypt_blocks(raw0s, 0, mt, keys)
            ent = parse_ps3pt(dec, total_src)
        if not ent:
            raise SystemExit("Source image is not a valid PS3 drive image (or wrong --crypto).")
        print(f"Source image {imgp.name}: VFLASH@{ent[0][0]}+{ent[0][1]} "
              f"CACHE@{ent[2][0]}+{ent[2][1]} USERDATA@{ent[1][0]}+{ent[1][1]}")
        src_layout = {"vflash_start": ent[0][0], "vflash_len": ent[0][1],
                      "userdata_start": ent[1][0], "userdata_len": ent[1][1],
                      "cache_start": ent[2][0], "cache_len": ent[2][1]}
    if crypto == "auto":
        if len(km["modes"]) == 1:
            crypto = km["modes"][0]
        else:
            raise SystemExit("Pass --source N (auto crypto) or --crypto nand|nor.")
    mode = "nand" if crypto in ("nand", "cbc192-bswap16") else "nor"
    if mode not in km["modes"]:
        raise SystemExit(f"Key file supports {km['modes']} but crypto is {mode}.")

    if args.image:
        img = Path(args.image).resolve()
        if args.size_bytes:
            total_bytes = args.size_bytes
            with open(img, "wb") as f:
                mark_file_sparse(f)
                f.truncate(total_bytes)
        else:
            total_bytes = img.stat().st_size
        target = FileDrive(img)
        out_desc = str(img)
        being_blank = True
    else:
        if args.dest is None:
            raise SystemExit("Pass --dest N or --image FILE.")
        info = drive_info(args.dest)
        expected_identity = _bind_physical_identity(
            info,
            _expected_identity(getattr(args, "expect_dest_model", None),
                               getattr(args, "expect_dest_serial", None),
                               getattr(args, "expect_dest_size", None), "Format destination"),
            "Format destination")
        total_bytes = info["bytes"]
        pre = classify_disk(args.dest, keys)
        if pre.get("kind") != "blank" and not args.force:
            raise SystemExit(f"Destination disk {args.dest} is not blank ({pre.get('kind')}); pass --force to overwrite.")
        # Check identity/system/boot/mount state before changing offline state;
        # the final guard below separately requires a fresh OFFLINE confirmation.
        assert_disk_safe_to_format(args.dest, require_offline=False)
        if args.source is not None and int(args.source) == int(args.dest):
            raise SystemExit("Source and destination are the same disk.")
        print("Taking disks offline ...")
        set_offline(args.dest, True)
        if args.source is not None:
            set_offline(args.source, True)
        # Disk numbers are only locators. Re-query the exact physical identity
        # and all safety state immediately before opening the write handle.
        _revalidate_format_destination(args.dest, expected_identity)
        target = RawDrive(args.dest, write=True)
        out_desc = f"disk {args.dest} ({info['vendor']} {info['product']})"

    cache_len = src_layout["cache_len"] if src_layout else args.cache_len
    if args.image and args.cache_len:
        cache_len = args.cache_len
    layout = ps3_layout(total_bytes // 512, cache_len)
    print(f"Formatting {out_desc} as PS3 ({'NAND CBC-192' if mode == 'nand' else 'NOR XTS-128'})")
    print(f"  USERDATA: sector {layout['userdata_start']} .. {layout['userdata_start'] + layout['userdata_len']} "
          f"({layout['userdata_frags'] * FRAG / 1e9:.1f} GB, {layout['ncg']} cylinder groups)")
    print(f"  CACHE   : sector {layout['cache_start']} len {layout['cache_len']}")

    if args.source is not None:
        _revalidate_physical_identity(args.source, source_identity, "Format source")
        src_drive = RawDrive(args.source)
    elif getattr(args, "source_image", None):
        src_drive = FileDrive(str(Path(args.source_image).resolve()))
    else:
        src_drive = None
    try:
        format_ps3_target(target, total_bytes, layout, mode, keys, src_drive=src_drive,
                          src_layout=src_layout, copy_vflash=not args.no_vflash,
                          copy_cache=not args.no_cache)
    finally:
        target.close()
        if src_drive:
            src_drive.close()

    # verify by re-classifying (physical) or reading back image
    if args.image:
        print("Format complete:", out_desc)
    else:
        chk = classify_disk(args.dest, keys)
        print(f"Verify: kind={chk.get('kind')} model={chk.get('model')} crypto={chk.get('crypto')} "
              f"userdata_start={chk.get('userdata_start')} prepared={chk.get('prepared')}")
        if not (chk.get("kind") == "ps3" and chk.get("prepared")):
            print("ERROR: formatted destination did not verify!")
            return 1
    print("""
Destination is now PS3-formatted on the PC (partition table + fresh full-capacity UFS2,
plus VFLASH/CACHE copied from the source). Nothing was put into USERDATA yet.
Next: run `ps3_drive_migrator.py migrate --key ... --registry inputs\\xRegistry.sys --verify`
""")
    return 0


# ───────────────────────────── Commands ─────────────────────────────

def cmd_selftest(_args) -> int:
    ok = True
    # 1) XTS IEEE 1619 vector #1 (zero keys, zero plaintext, sector 0) - same as PS3HDDTool self-test
    ct = xts_encrypt_sector(bytes(512), 0, bytes(16), bytes(16))
    exp = bytes.fromhex("917cf69ebd68b2ec9b9fe9a3eadda692")
    r1 = ct[:16] == exp and xts_decrypt_sector(ct, 0, bytes(16), bytes(16)) == bytes(512)
    print("XTS-128 test vector:", "PASS" if r1 else "FAIL")
    # 2) CBC-192 round trip
    key = bytes(range(24))
    pt = os.urandom(512)
    c = Cipher(algorithms.AES(key), modes.CBC(bytes(16))).encryptor()
    r2 = cbc_decrypt_sector(c.update(pt) + c.finalize(), key) == pt
    print("CBC-192 roundtrip:  ", "PASS" if r2 else "FAIL")
    # 3) partition table parser
    buf = bytearray(512)
    for off, (s, l) in zip((0x30, 0xC0, 0x150), ((8, 0x80000), (524320, 151582864), (152107184, 4194296))):
        struct.pack_into(">QQ", buf, off, s, l)
    r3 = parse_ps3pt(bytes(buf), 156301488) is not None
    print("PS3PT parse:        ", "PASS" if r3 else "FAIL")
    ok = r1 and r2 and r3
    print("ALL PASS" if ok else "SELFTEST FAILED")
    return 0 if ok else 1


def cmd_list(args) -> int:
    _require_admin()
    keys = None
    kp = resolve_key(args)
    if kp:
        keys = load_key_material(kp)["keys"]
    rows = all_disks()
    print_disk_table(rows, keys)
    if keys is None:
        print("\n(Pass --key eid_root_key to also detect PS3 layout / model.)")
    return 0


def resolve_key(args) -> str | None:
    cands = []
    if getattr(args, "key", None):
        cands.append(args.key)
    cands += [str(HERE / "inputs" / "eid_root_key"), str(HERE / "eid_root_key"),
              str(Path.cwd() / "eid_root_key"),
              str(HERE.parent / "inputs" / "eid_root_key")]
    for c in cands:
        if Path(c).is_file():
            return str(Path(c).resolve())
    return None


def resolve_reg(args, which: str) -> str | None:
    """which: 'source' or 'target'."""
    cands = []
    for attr in (("registry_src", "registry_dst") if which == "source" else ("registry_dst", "registry")):
        v = getattr(args, attr, None)
        if v:
            cands.append(v)
    name = "xRegistry_source.sys" if which == "source" else "xRegistry_target.sys"
    cands += [str(HERE / "inputs" / name), str(HERE / name),
              str(Path.cwd() / name), str(HERE.parent / "inputs" / name)]
    for c in cands:
        if Path(c).is_file():
            return str(Path(c).resolve())
    return None


SMALL_FILES = {"xRegistry.sys", "xRegistry_backup.sys", "atrac.bin"}


def cmd_push_registry(args) -> int:
    """Push xRegistry (and optionally atrac) to a PS3 over webMAN MOD FTP (for NOR consoles)."""
    src = args.file or resolve_reg(args, "source")
    if not src:
        print("No xRegistry file. Use --file xRegistry.sys")
        return 2
    data = Path(src).read_bytes()
    if len(data) != 262144:
        print(f"WARNING: {src} is {len(data)} bytes (expected 262144).")
    atrac = None
    if args.atrac:
        atrac = Path(args.atrac).read_bytes()

    ftp = ftplib.FTP(args.ip, timeout=30)
    ftp.login(args.user, args.password or "")
    ftp.set_pasv(True)
    targets = [("/dev_flash2/etc/xRegistry.sys", data),
               ("/dev_flash2/etc/backup/xRegistry.sys", data)]
    if atrac is not None:
        targets.append(("/dev_flash2/etc/activation/atrac", atrac))
    for remote, payload in targets:
        try:
            ftp.storbinary("STOR " + remote, io.BytesIO(payload))
            print("OK  ->", remote)
        except Exception as exc:
            print("FAIL->", remote, exc)
            ftp.close()
            return 1
    # verify by reading back xRegistry.sys
    buf = io.BytesIO()
    ftp.retrbinary("RETR /dev_flash2/etc/xRegistry.sys", buf.write)
    ok = buf.getvalue() == data
    print("Readback verify:", "PASS" if ok else "FAIL")
    ftp.quit()
    print("Registry restored. Reboot the PS3, then power it off before connecting the SSD to the PC.")
    return 0 if ok else 1


def _pick_disks(args, keys, rows_cls=None):
    """Classify all disks and (if needed) pick source/destination. Returns (src, dst, all_rows)."""
    rows = []
    for d in all_disks():
        try:
            c = classify_disk(d["disk"], keys)
        except Exception as exc:
            c = {**d, "kind": "error", "prepared": False, "error": str(exc)}
        rows.append(c)

    def find(num):
        for r in rows:
            if r["disk"] == int(num):
                return r
        raise SystemExit(f"Disk {num} not found")

    src = find(args.source) if args.source is not None else None
    dst = find(args.dest) if args.dest is not None else None
    if src is None:
        ps3 = [r for r in rows if r.get("kind") == "ps3" and r.get("prepared")]
        if len(ps3) == 1:
            src = ps3[0]
        elif len(ps3) > 1:
            raise SystemExit("Multiple PS3-formatted disks found; pass --source N --dest M (see `list`).")
    if dst is None:
        others = [r for r in rows if r.get("kind") != "ps3" and r.get("bytes", 0) > 0 and r.get("bus") in ("USB", "SATA", "ATA", "SCSI", "SAS", "NVMe")]
        # exclude system/boot isn't known here; caller verifies by passing explicit numbers if needed
        if src is not None:
            cand = [r for r in others if r["disk"] != src["disk"]]
            if args.dest is None and len(cand) == 0:
                raise SystemExit("No destination disk found. Pass --dest N (see `list`).")
            if len(cand) == 1:
                dst = cand[0]
    if src is None:
        raise SystemExit("Could not auto-detect the source PS3 disk. Run `list` and pass --source N --dest M.")
    if dst is None:
        raise SystemExit("Could not auto-detect the destination disk. Run `list` and pass --source N --dest M.")
    if src["disk"] == dst["disk"]:
        raise SystemExit("Source and destination are the same disk.")
    return src, dst, rows


def cmd_info(args) -> int:
    _require_admin()
    kp = resolve_key(args)
    if not kp:
        print("No eid_root_key found (use --key PATH). Showing disks only.")
    keys = load_key_material(kp)["keys"] if kp else None
    rows = []
    for d in all_disks():
        if keys:
            try:
                rows.append(classify_disk(d["disk"], keys))
            except Exception as exc:
                rows.append({**d, "kind": "error", "error": str(exc), "prepared": False})
        else:
            rows.append({**d, "kind": None})
    print_disk_table(rows, None)
    if keys:
        # print details for PS3 disks
        for r in rows:
            if r.get("kind") == "ps3":
                print(f"\nDisk {r['disk']}: {r['model']} ({r['crypto']})  USERDATA start sector {r['userdata_start']}  "
                      f"size {human_gb(r['userdata_sectors']*512)}  UFS2={'OK' if r['ufs2_magic'] else 'MISSING'}  prepared={r['prepared']}")
    return 0


def cmd_migrate(args) -> int:
    _require_admin()
    kp = resolve_key(args)
    if not kp:
        raise SystemExit("Missing eid_root_key (use --key PATH, or place it in inputs/eid_root_key). "
                         "Note: PS3HEN cannot dump an ERK - you need full CFW (Dump Tools -> Dump ERK) for that.")
    km = load_key_material(kp)
    keys = km["keys"]
    keykind = km["kind"]
    expected_src = _expected_identity(getattr(args, "expect_source_model", None),
                                      getattr(args, "expect_source_serial", None),
                                      getattr(args, "expect_source_size", None), "Migration source")
    expected_dst = _expected_identity(getattr(args, "expect_dest_model", None),
                                      getattr(args, "expect_dest_serial", None),
                                      getattr(args, "expect_dest_size", None), "Migration destination")

    src_img = getattr(args, "source_image", None)
    if src_img and expected_src is not None:
        raise SystemExit("Physical source identity snapshots cannot be used with --source-image.")
    if src_img:
        img = Path(src_img).resolve()
        if not img.is_file():
            raise SystemExit("source image not found: " + str(img))
        rows = []
        for d in all_disks():
            try:
                rows.append(classify_disk(d["disk"], keys))
            except Exception as exc:
                rows.append({**d, "kind": "error", "prepared": False, "error": str(exc)})
        print("Disks:")
        print_disk_table(rows, None)
        print()
        if args.dest is not None:
            dst = next((r for r in rows if r["disk"] == int(args.dest)), None)
            if dst is None:
                raise SystemExit(f"Destination disk {args.dest} not found.")
        else:
            cand = [r for r in rows if r.get("kind") == "ps3" and r.get("prepared") and r.get("bus") != "NVMe"]
            if len(cand) != 1:
                raise SystemExit("Pass --dest N (see table above).")
            dst = cand[0]
        if dst.get("kind") != "ps3" or not dst.get("prepared"):
            raise SystemExit(f"Destination disk {dst['disk']} is not a valid PS3 destination.")
        src_identity = None
        dst_identity = _bind_physical_identity(dst, expected_dst, "Migration destination")
        crypto = dst["crypto"]
        src = classify_image(img, keys, "nand" if crypto.startswith("cbc") else "nor")
        if not src.get("prepared"):
            raise SystemExit("Source image is not a valid PS3 filesystem.")
        src["model"] = dst.get("model")
        if dst["bytes"] < src["bytes"]:
            raise SystemExit("Destination is smaller than source.")
    else:
        src, dst, rows = _pick_disks(args, keys)
        src_identity = _bind_physical_identity(src, expected_src, "Migration source")
        dst_identity = _bind_physical_identity(dst, expected_dst, "Migration destination")
        print("Disks:")
        print_disk_table(rows, None)
        print()

        if src.get("kind") != "ps3" or not src.get("prepared"):
            raise SystemExit(f"Source disk {src['disk']} is not a valid PS3 filesystem ({src.get('kind')}).")
        if dst.get("kind") != "ps3" or not dst.get("prepared"):
            print(f"Destination disk {dst['disk']} is not PS3-prepared ({dst.get('kind')}).")
            print("""
To prepare the new drive:
  1. Put the NEW drive in the PS3 (keep the old drive safe).
  2. USB (FAT32/MBR) root: PS3\\UPDATE\\PS3UPDAT.PUP - the Evilnat CFW PUP for your firmware.
  3. Boot the PS3 -> accept format -> it formats the drive (full capacity) and installs the CFW.
     Finish setup (language, date/time, network).
  4. Install webMAN MOD on the PS3 (e.g. webMAN_MOD_1.47.50_Installer.pkg from USB) so FTP works.
  5. NOR/Slim consoles: restore the old xRegistry on the new drive (see README / push-registry),
     reboot, then power off and reconnect the drive to the PC.
  6. Run this tool again.
""")
            return 2
        if src["crypto"] != dst["crypto"]:
            raise SystemExit(f"Crypto mismatch: source {src['crypto']} vs destination {dst['crypto']} (same console expected).")
        if dst["bytes"] < src["bytes"]:
            raise SystemExit("Destination is smaller than source.")
        crypto = src["crypto"]

    def revalidate_migration_identities():
        # The expected dictionaries above come from the original GUI/CLI
        # selection, never from the occupant discovered by these later queries.
        if not src_img:
            _revalidate_physical_identity(src["disk"], src_identity, "Migration source")
        _revalidate_physical_identity(dst["disk"], dst_identity, "Migration destination")

    reg_src = args.registry_src or args.registry or resolve_reg(args, "source")
    reg_dst = args.registry_dst or args.registry or resolve_reg(args, "target")
    if args.registry and not args.registry_src:
        reg_src = args.registry
    if args.registry and not args.registry_dst:
        reg_dst = args.registry
    if not reg_src or not reg_dst:
        raise SystemExit("Missing xRegistry snapshots. Use --registry-src/--registry-dst or --registry FILE (see README).")
    if Path(reg_src).stat().st_size != 262144 or Path(reg_dst).stat().st_size != 262144:
        raise SystemExit("xRegistry snapshot must be exactly 262144 bytes (256 KiB).")
    same_reg = Path(reg_src).read_bytes() == Path(reg_dst).read_bytes()
    if not same_reg:
        print("WARNING: source/target xRegistry snapshots differ -> ConsoleStateRestoreRequired will be true.")
        if src["model"] == "NOR/Slim":
            print("  NOR/Slim: restore the old xRegistry on the new drive first (push-registry), then use the same snapshot for both.")
        if not args.allow_console_state:
            raise SystemExit("Resolve console state first, or pass --allow-console-state to continue anyway.")

    cli = ensure_cli(args.cli)
    session = Path(args.session) if args.session else (HERE / "sessions" / datetime.now().strftime("%Y%m%d-%H%M%S"))
    session = session.resolve()
    session.mkdir(parents=True, exist_ok=True)
    journal = session / "journal"
    if journal.exists():
        raise SystemExit(f"Journal already exists: {journal} (use a new --session dir)")
    request_path = session / "request.json"

    if src_img:
        src_endpoint = {"Kind": "image", "Path": str(img), "PartitionSector": int(src["userdata_start"]),
                        "Crypto": crypto, "KeyFile": kp, "KeyKind": keykind}
    else:
        src_endpoint = {"Kind": "windows-device", "Path": dev_path(src["disk"]), "ExpectedSerial": src_identity["serial"],
                        "PartitionSector": int(src["userdata_start"]), "Crypto": crypto,
                        "KeyFile": kp, "KeyKind": keykind}
    req = {
        "Source": src_endpoint,
        "Destination": {"Kind": "windows-device", "Path": dev_path(dst["disk"]), "ExpectedSerial": dst_identity["serial"],
                        "PartitionSector": int(dst["userdata_start"]), "Crypto": crypto,
                        "KeyFile": kp, "KeyKind": keykind},
        "JournalDirectory": str(journal),
        "SourceRegistry": str(Path(reg_src).resolve()),
        "TargetRegistry": str(Path(reg_dst).resolve()),
        "MaxJournalBytes": 1073741824,
    }
    if args.source_recovery:
        req["SourceRecovery"] = args.source_recovery
    if args.target_recovery:
        req["TargetRecovery"] = args.target_recovery
    if args.target_preservation:
        req["TargetPreservation"] = str(Path(args.target_preservation).resolve())
    request_path.write_text(json.dumps(req, indent=2), encoding="utf-8")

    if src_img:
        print(f"Source     : image {img}  ({src['model']}, {crypto})")
    else:
        print(f"Source     : disk {src['disk']}  {src['vendor']} {src['product']}  {src['model']} ({crypto})")
    print(f"Destination: disk {dst['disk']}  {dst['vendor']} {dst['product']}")
    print(f"Key        : {kp}")
    print(f"Registries : {reg_src}\n             {reg_dst}")
    print(f"Session    : {session}")
    print(f"Request    : {request_path}")

    if not args.no_offline:
        print("\nTaking disk(s) offline in Windows ...")
        if not src_img:
            _revalidate_physical_identity(src["disk"], src_identity, "Migration source")
            set_offline(src["disk"], True)
        _revalidate_physical_identity(dst["disk"], dst_identity, "Migration destination")
        set_offline(dst["disk"], True)
        print("  offline.")

    # Re-enumerate after offline transitions and immediately before the engine
    # opens the paths in request.json for its read-only plan.
    revalidate_migration_identities()

    # ── plan ──
    plan_log = session / "plan.ndjson"
    print("\nRunning read-only plan (direct-plan) ...")
    rc, out, err = _run_cli_capture(cli, ["direct-plan", "--request", str(request_path), "--json",
                                          "--event-log", str(plan_log), "--heartbeat-seconds", "5",
                                          "--progress-interval-ms", "1000"])
    final = None
    for line in out.splitlines():
        try:
            ev = json.loads(line)
            if ev.get("type") == "result":
                final = ev
        except Exception:
            pass
    if rc != 0 or not final or final.get("data", {}).get("exitCode") != 0:
        print("PLAN FAILED, exit", rc)
        print(err.strip()[:2000])
        # show error event if present
        for line in out.splitlines():
            try:
                ev = json.loads(line)
                if ev.get("type") == "error":
                    print("ERROR:", json.dumps(ev.get("data"), indent=2)[:3000])
            except Exception:
                pass
        print("Logs:", plan_log)
        return 1
    plan = final["data"].get("result", {})
    print("PLAN OK:")
    for k in ("SourceIdentity", "DestinationIdentity", "JournalBytes", "RequiredFragments", "FreeFragments",
              "Nodes", "ConsoleStateRestoreRequired", "SourceRecovery", "TargetPreservation"):
        if k in plan:
            print(f"  {k}: {plan[k]}")
    if plan.get("ConsoleStateRestoreRequired"):
        print("\nConsoleStateRestoreRequired = TRUE - accounts/console state would not be preserved as-is.")
        if src["model"] == "NOR/Slim":
            print("  Restore old xRegistry onto the new drive (push-registry), reboot the PS3, shut it down, then retry.")
        else:
            print("  Supply matching source/target xRegistry snapshots (NAND: the same snapshot is normally correct).")
        if not args.allow_console_state:
            return 3
    if args.plan_only:
        print("\nPlan-only mode: stopping before copy.")
        return 0

    if not args.yes:
        ans = input("\nProceed with COPY into the destination drive? Type YES to continue: ").strip()
        if ans != "YES":
            print("Aborted before copy.")
            return 0

    # Planning and confirmation can take arbitrarily long. Bind both physical
    # endpoints again immediately before handing them to the writing engine.
    revalidate_migration_identities()

    # ── run ──
    run_log = session / "copy.ndjson"
    print("\nRunning migration (direct-run). Source is read-only; destination writes are journaled.")
    rc, final, _events = _stream_cli(cli, ["direct-run", "--request", str(request_path), "--json",
                                           "--event-log", str(run_log), "--cancel-file", str(session / "cancel.flag"),
                                           "--heartbeat-seconds", "5", "--progress-interval-ms", "1000"],
                                     log_path=None)
    (session / "copy.process-exit.txt").write_text(str(rc), encoding="utf-8")
    if rc == 0 and final and final.get("data", {}).get("exitCode") == 0:
        ph = (final["data"].get("result") or {}).get("Phase")
        print(f"\nCOPY SUCCESS  (Phase={ph}). Log: {run_log}")
        print("Copy the journal/session folder somewhere safe as evidence before reusing the SSD.")
    else:
        print(f"\nCOPY DID NOT SUCCEED (exit {rc}). Log: {run_log}")
        print("  exit 4 : unfinished journal -> keep destination offline, run: direct-recover --journal ...")
        print("  exit 130: cancelled cleanly (auto-rolled back)")
        print("  exit 5 : integrity failure -> do not use destination; inspect log")
        return rc

    if args.verify:
        _revalidate_physical_identity(dst["disk"], dst_identity, "Migration destination")
        vlog = session / "verify.ndjson"
        print("\nRunning read-only verification (direct-verify) ...")
        rc2, final2, _ = _stream_cli(cli, ["direct-verify", "--journal", str(journal), "--json",
                                           "--event-log", str(vlog), "--heartbeat-seconds", "5",
                                           "--progress-interval-ms", "1000"])
        (session / "verify.process-exit.txt").write_text(str(rc2), encoding="utf-8")
        if rc2 != 0 or not final2 or final2.get("data", {}).get("exitCode") != 0:
            print("VERIFY FAILED (exit", rc2, ") log:", vlog)
            return rc2
        print("VERIFY OK")

    print(f"""
DONE. Next steps:
  1. Shut the PC down / safely disconnect the drives.
  2. Put the NEW drive in the PS3 and boot.
  3. Check accounts, saves, trophies, installed games/homebrew and free space.
  4. Optional (reclaim ~7% reserved space): on the PS3 browser open
        http://127.0.0.1/unlockhdd.ps3?enable
  5. Keep the old drive untouched until you are happy with the result.
""")
    return 0


def cmd_resume_verification(args) -> int:
    _require_admin()
    cli = ensure_cli(args.cli)
    journal = Path(args.journal).resolve()
    args_list = ["direct-resume-verification", "--journal", str(journal), "--json"]
    if args.event_log:
        args_list += ["--event-log", str(Path(args.event_log).resolve())]
    if args.cancel_file:
        args_list += ["--cancel-file", str(Path(args.cancel_file).resolve())]
    args_list += ["--heartbeat-seconds", "5", "--progress-interval-ms", "1000"]
    print("Running resumed verification (direct-resume-verification) ...")
    rc, final, _ = _stream_cli(cli, args_list, echo_events=args.echo_events)
    if rc == 0 and final and final.get("data", {}).get("exitCode") == 0:
        print("VERIFICATION RESUME OK")
        return 0
    if rc == 131:
        print("VERIFICATION PAUSED (exit 131) - incomplete; resume again or recover the journal.")
    else:
        print("VERIFICATION RESUME FAILED / incomplete, exit", rc)
    # A zero process exit without a successful terminal result is a reporting
    # failure, never proof that verification committed successfully.
    return rc if rc != 0 else 6


def cmd_recover(args) -> int:
    _require_admin()
    cli = ensure_cli(args.cli)
    journal = Path(args.journal).resolve()
    args_list = ["direct-recover", "--journal", str(journal), "--json", "--heartbeat-seconds", "5",
                 "--progress-interval-ms", "1000"]
    print("Running recovery (direct-recover) ...")
    rc, final, _ = _stream_cli(cli, args_list)
    if rc == 0:
        print("RECOVERY OK - destination restored to its pre-copy state.")
    else:
        print("RECOVERY FAILED / incomplete, exit", rc)
    return rc


def cmd_status(args) -> int:
    cli = ensure_cli(args.cli)
    rc, out, err = _run_cli_capture(cli, ["direct-status", "--journal", str(Path(args.journal).resolve()), "--json"])
    print(out.strip())
    if err.strip():
        print("STDERR:", err.strip())
    return rc


_CAPTURE_MANIFEST_VERSION = 1


def _capture_manifest_path(out: Path) -> Path:
    return out.with_name(out.name + ".capture.json")


def _capture_key_fingerprint(keys: dict | None) -> str | None:
    if keys is None:
        return None
    h = hashlib.sha256()
    for name in sorted(keys):
        h.update(name.encode("utf-8") + b"\x00" + bytes(keys[name]) + b"\x00")
    return h.hexdigest()


def _write_capture_manifest(path: Path, manifest: dict) -> None:
    """Atomically commit the verified prefix length and its rolling SHA-256."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(manifest, f, sort_keys=True, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _capture_manifest(settings: dict, done: int, prefix_sha256: str) -> dict:
    return dict(settings, bytes=done, prefix_sha256=prefix_sha256)


def _prepare_capture_resume(out: Path, settings: dict) -> tuple[int, object]:
    """Validate/bind an existing output and return its verified prefix hash.

    Only bytes beyond the last committed manifest position are discarded, after
    the committed prefix itself has matched its SHA-256. A resume hashes that
    prefix once; normal progress updates continue the same rolling hash.
    """
    size = out.stat().st_size if out.exists() else 0
    if size == 0:
        hasher = hashlib.sha256()
        _write_capture_manifest(_capture_manifest_path(out),
                                _capture_manifest(settings, 0, hasher.hexdigest()))
        return 0, hasher

    manifest_path = _capture_manifest_path(out)
    try:
        saved = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"existing capture has no readable resume manifest: {manifest_path}; refusing to append") from exc
    if not isinstance(saved, dict) or any(saved.get(k) != v for k, v in settings.items()):
        raise SystemExit("existing output/resume manifest does not match this source, output path, or capture options")
    done = saved.get("bytes")
    expected_hash = saved.get("prefix_sha256")
    total = settings["total"]
    if type(done) is not int or not (0 <= done <= total) or size < done:
        raise SystemExit("resume manifest length is invalid or exceeds the existing output")
    if not isinstance(expected_hash, str) or len(expected_hash) != 64:
        raise SystemExit("resume manifest has no valid prefix SHA-256")

    hasher = hashlib.sha256()
    remaining = done
    with open(out, "rb") as f:
        while remaining:
            block = f.read(min(4 * 1024 * 1024, remaining))
            if not block:
                raise SystemExit("existing output ended while verifying its resume prefix")
            hasher.update(block)
            remaining -= len(block)
    if hasher.hexdigest() != expected_hash:
        raise SystemExit("existing capture prefix failed SHA-256 verification; refusing to append")
    if size > done:
        print(f"  discarding uncommitted partial tail: {size - done} bytes", flush=True)
        with open(out, "r+b") as f:
            f.truncate(done)
            f.flush()
            os.fsync(f.fileno())
    return done, hasher


def cmd_capture(args) -> int:
    """Capture a raw physical disk to an image file (fault-tolerant; supports resume)."""
    _require_admin()
    n = int(args.disk)
    expected = _expected_identity(getattr(args, "expect_model", None),
                                  getattr(args, "expect_serial", None),
                                  getattr(args, "expect_size", None), "Capture source")
    info = drive_info(n)
    source_identity = _bind_physical_identity(info, expected, "Capture source")
    total = info["bytes"]
    if total <= 0:
        raise SystemExit("Could not read disk size (drive not ready?)")
    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    chunk = 4 * 1024 * 1024
    do_dec = bool(getattr(args, "decrypt", False))
    mode = None
    keys = None
    if do_dec:
        if not getattr(args, "key", None):
            raise SystemExit("capture --decrypt requires --key (key file: eid_root_key or derived HDD key)")
        km = load_key_material(args.key)
        keys = km["keys"]
        crypto = (getattr(args, "crypto", None) or "auto").lower()
        if crypto == "auto":
            probe = read_sectors(n, 0, 1)
            for mt in ("nand", "nor"):
                if mt == "nand" and not keys.get("cbc"):
                    continue
                if mt == "nor" and not keys.get("xts_data"):
                    continue
                dec = decrypt_blocks(probe, 0, mt, keys)
                if parse_ps3pt(dec, total // 512):
                    mode = mt
                    break
            if not mode:
                raise SystemExit("Could not detect PS3 crypto mode from disk; pass --crypto nand|nor")
        else:
            mode = "nand" if crypto in ("nand", "cbc192", "cbc192-bswap16") else "nor"
        if mode == "nand" and not keys.get("cbc"):
            raise SystemExit("NAND CBC-192 key required (eid_root_key or 24-byte NAND key)")
        if mode == "nor" and not keys.get("xts_data"):
            raise SystemExit("NOR XTS-128 key required (eid_root_key or 32-byte NOR key)")
        print(f"  decrypt: {'NAND CBC-192' if mode == 'nand' else 'NOR XTS-128'}", flush=True)
    settings = {"version": _CAPTURE_MANIFEST_VERSION, "source": source_identity,
                "output": os.path.normcase(str(out)), "total": total, "chunk": chunk,
                "decrypt": do_dec, "crypto": mode,
                "key_sha256": _capture_key_fingerprint(keys)}
    done, hasher = _prepare_capture_resume(out, settings)
    print(f"Capturing disk {n} ({info['vendor']} {info['product']}, {human_gb(total)}) -> {out}"
          + (f"  [verified resume at {human_gb(done)}]" if done else ""), flush=True)
    _revalidate_physical_identity(n, source_identity, "Capture source")
    drive = RawDrive(n)
    f = open(out, "r+b" if out.exists() else "w+b")
    f.seek(done)
    fails = 0
    t0 = time.time()
    last_report = t0
    try:
        while done < total:
            want = min(chunk, total - done)
            try:
                data = drive.read(done, want)
                if len(data) != want:
                    raise OSError(f"short capture read at byte {done}: got {len(data)} of {want} bytes")
                fails = 0
            except OSError as exc:
                fails += 1
                print(f"  read error at {human_gb(done)}: {exc} (retry {fails}/6)", flush=True)
                try:
                    drive.close()
                except Exception:
                    pass
                if fails >= 6:
                    raise SystemExit("Too many read errors - is the drive disconnected? Partial image kept; rerun to resume.")
                time.sleep(3)
                try:
                    _revalidate_physical_identity(n, source_identity, "Capture source")
                    drive = RawDrive(n)
                except OSError as exc2:
                    print("  reopen failed:", exc2, flush=True)
                    time.sleep(5)
                continue
            if do_dec:
                data = decrypt_blocks(data, done // 512, mode, keys)
            written = f.write(data)
            if written != len(data):
                raise OSError(f"short capture write at byte {done}: wrote {written} of {len(data)} bytes")
            hasher.update(data)
            done += len(data)
            now = time.time()
            if now - last_report >= 15 or done >= total:
                last_report = now
                rate = (done / max(0.001, now - t0)) / 1e6 if done else 0
                print(f"  {human_gb(done)} / {human_gb(total)}  ({rate:.1f} MB/s avg)", flush=True)
                f.flush()
                os.fsync(f.fileno())
                _write_capture_manifest(_capture_manifest_path(out),
                                        _capture_manifest(settings, done, hasher.hexdigest()))
        f.flush()
        os.fsync(f.fileno())
        if done != total:
            raise OSError(f"capture ended at {done} of {total} bytes")
        _write_capture_manifest(_capture_manifest_path(out),
                                _capture_manifest(settings, done, hasher.hexdigest()))
    finally:
        f.close()
        try:
            drive.close()
        except Exception:
            pass
    print("Capture complete:", out, out.stat().st_size, flush=True)
    return 0


def cmd_decrypt_image(args) -> int:
    """Decrypt a raw PS3 disk image (made by capture without --decrypt) to a plaintext image.

    Works offline (no admin/disk needed). Key may be an eid_root_key or a derived HDD key.
    """
    src = Path(args.image).resolve()
    if not src.is_file():
        raise SystemExit("image not found: " + str(src))
    out = Path(args.out).resolve()
    if src == out:
        raise SystemExit("input and output resolve to the same path; choose a separate output image")
    if out.exists() and not args.force:
        raise SystemExit(f"output already exists: {out} (pass --force to overwrite)")
    km = load_key_material(args.key)
    keys = km["keys"]
    total = src.stat().st_size
    if total == 0 or total % 512:
        raise SystemExit("image size is not sector aligned")
    crypto = (args.crypto or "auto").lower()
    mode = None
    if crypto == "auto":
        with open(src, "rb") as f:
            probe = f.read(512)
        for mt in ("nand", "nor"):
            if mt == "nand" and not keys.get("cbc"):
                continue
            if mt == "nor" and not keys.get("xts_data"):
                continue
            dec = decrypt_blocks(probe, 0, mt, keys)
            if parse_ps3pt(dec, total // 512):
                mode = mt
                break
        if not mode:
            raise SystemExit("Could not detect PS3 crypto mode from image; pass --crypto nand|nor")
    else:
        mode = "nand" if crypto in ("nand", "cbc192", "cbc192-bswap16") else "nor"
    if mode == "nand" and not keys.get("cbc"):
        raise SystemExit("NAND CBC-192 key required (eid_root_key or 24-byte NAND key)")
    if mode == "nor" and not keys.get("xts_data"):
        raise SystemExit("NOR XTS-128 key required (eid_root_key or 32-byte NOR key)")

    out.parent.mkdir(parents=True, exist_ok=True)
    chunk = 4 * 1024 * 1024
    print(f"Decrypting {src.name} ({human_gb(total)}) -> {out}  [{ 'NAND CBC-192' if mode == 'nand' else 'NOR XTS-128' }]",
          flush=True)
    t0 = time.time()
    last_report = t0
    done = 0
    fd, part_name = tempfile.mkstemp(prefix=out.name + ".", suffix=".part", dir=str(out.parent))
    part = Path(part_name)
    finalized = False
    try:
        with open(src, "rb") as fi, os.fdopen(fd, "wb") as fo:
            while done < total:
                want = min(chunk, total - done)
                raw = fi.read(want)
                if len(raw) != want:
                    raise OSError(f"short image read at byte {done}: got {len(raw)} of {want} bytes")
                plain = decrypt_blocks(raw, done // 512, mode, keys)
                if len(plain) != len(raw):
                    raise OSError(f"decryptor returned {len(plain)} bytes for a {len(raw)}-byte block")
                written = fo.write(plain)
                if written != len(plain):
                    raise OSError(f"short decrypt write at byte {done}: wrote {written} of {len(plain)} bytes")
                done += len(raw)
                now = time.time()
                if now - last_report >= 10 or done >= total:
                    last_report = now
                    rate = (done / max(0.001, now - t0)) / 1e6
                    print(f"  {human_gb(done)} / {human_gb(total)}  ({rate:.1f} MB/s avg)", flush=True)
            fo.flush()
            os.fsync(fo.fileno())
        if done != total or part.stat().st_size != total:
            raise OSError(f"decryption produced {done} of {total} required bytes")
        if args.force:
            os.replace(part, out)
        else:
            # Atomic no-overwrite finalization: a destination created by another
            # process during decryption must never be replaced without --force.
            os.link(part, out)
            part.unlink()
        finalized = True
    finally:
        if not finalized:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                part.unlink()
            except FileNotFoundError:
                pass
    print("Decrypt complete:", out, out.stat().st_size, flush=True)
    return 0


# ─────────────────────────── Derived-key finder (HEN / LV1 dumps) ───────────────────────────
# PS3HEN + Frameshift can dump RAM / SPE local stores / LV1. If the console's derived HDD
# key survives in any of those dumps it can be recognised without an ERK: decrypt disk
# sector 0 with the candidate and look for the PS3 partition-table magic
# (0x0face0ff @ 0x14, 0xdeadface @ 0x1c).
PT_MAGIC_A = b"\x0f\xac\xe0\xff"
PT_MAGIC_B = b"\xde\xad\xfa\xce"


def _candidate_ok(ct32: bytes, cand: bytes, mode: str) -> bool:
    """True if cand decrypts the first 32 bytes of sector 0 to the PS3PT magic.
    mode 'nand': cand = 24-byte CBC-192 key; mode 'nor': cand = 16B data key + 16B tweak key."""
    try:
        if mode == "nand":
            if len(cand) < 24:
                return False
            d = Cipher(algorithms.AES(bytes(cand[:24])), modes.CBC(bytes(16))).decryptor()
        else:
            if len(cand) < 32:
                return False
            d = Cipher(algorithms.AES(bytes(cand[:32])), modes.XTS(bytes(16))).decryptor()
        pt = d.update(bswap16(ct32)) + d.finalize()
    except Exception:
        return False
    return pt[0x14:0x18] == PT_MAGIC_A and pt[0x1c:0x20] == PT_MAGIC_B


def _find_key_worker(job):
    path, start, end, step, modes_, ct32 = job
    with open(path, "rb") as f:
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            for off in range(start, end, step):
                for mode in modes_:
                    need = 24 if mode == "nand" else 32
                    if off + need > end:
                        continue
                    if _candidate_ok(ct32, mm[off:off + need], mode):
                        return (mode, off, bytes(mm[off:off + need]))
    return None


def _validate_found_key(ct512: bytes, total_sectors: int | None, mode: str, cand: bytes) -> bool:
    if mode == "nand":
        keys = {"cbc": bytes(cand[:24]), "xts_data": b"", "xts_tweak": b""}
    else:
        keys = {"cbc": b"", "xts_data": bytes(cand[:16]), "xts_tweak": bytes(cand[16:32])}
    try:
        dec = decrypt_blocks(ct512, 0, mode, keys)
    except Exception:
        return False
    if total_sectors:
        return parse_ps3pt(dec, total_sectors) is not None
    return dec[0x14:0x18] == PT_MAGIC_A and dec[0x1c:0x20] == PT_MAGIC_B


def cmd_find_key(args) -> int:
    dumps = []
    for d in args.dump:
        p = Path(d)
        if p.is_dir():
            dumps.extend(sorted(q for q in p.rglob("*") if q.is_file() and q.stat().st_size >= 24))
        elif p.is_file():
            dumps.append(p)
        else:
            raise SystemExit(f"dump not found: {d}")
    if not dumps:
        raise SystemExit("no dump files found")

    total_sectors = None
    if args.ct_file:
        ct512 = Path(args.ct_file).read_bytes()[:512]
    elif args.image:
        img = Path(args.image)
        with open(img, "rb") as f:
            ct512 = f.read(512)
        total_sectors = img.stat().st_size // 512
    elif args.disk is not None:
        _require_admin()
        ct512 = read_sectors(args.disk, 0, 1)
        total_sectors = drive_info(args.disk)["bytes"] // 512
    else:
        raise SystemExit("Pass --image FILE or --disk N (or --ct-file with the encrypted sector 0).")
    if len(ct512) != 512:
        raise SystemExit("could not read 512 bytes of encrypted sector 0")
    ct32 = ct512[:32]
    modes_ = ["nand", "nor"] if args.mode == "auto" else [args.mode]

    found = None  # (mode, offset, keybytes)
    # 1) optional ERK: verify + exact-match its derived keys in the dumps (fast)
    if args.erk:
        km = load_key_material(args.erk)
        if km["kind"] != "eid-root":
            raise SystemExit("--erk expects the 48-byte eid_root_key")
        keys = km["keys"]
        for m in ("nand", "nor"):
            kmode = keys["cbc"] if m == "nand" else keys["xts_data"] + keys["xts_tweak"]
            if not kmode:
                continue
            if _validate_found_key(ct512, total_sectors, m, kmode):
                print(f"ERK matches this drive: mode={m}")
                if args.mode == "auto":
                    modes_ = [m]
        targets = []
        if "nand" in modes_:
            targets.append(("nand", keys["cbc"], 24))
        if "nor" in modes_:
            targets.append(("nor-data", keys["xts_data"], 16))
            targets.append(("nor-tweak", keys["xts_tweak"], 16))
        found16 = {}
        for dp in dumps:
            data = dp.read_bytes()
            for tname, tkey, tlen in targets:
                pos = data.find(tkey)
                while pos != -1:
                    print(f"ERK-derived {tname} key found in {dp.name} @ 0x{pos:X}")
                    if tname == "nand" and found is None:
                        found = ("nand", pos, keys["cbc"])
                    elif tname in ("nor-data", "nor-tweak") and tname not in found16:
                        found16[tname] = (dp, pos)
                    pos = data.find(tkey, pos + 1)
        if found is None and "nor-data" in found16 and "nor-tweak" in found16:
            dp, pos = found16["nor-data"]
            found = ("nor", pos, keys["xts_data"] + keys["xts_tweak"])
            print(f"ERK-derived NOR data+tweak keys both present ({dp.name})")
        if found is not None:
            mode, off, keyb = found
            if not _validate_found_key(ct512, total_sectors, mode, keyb):
                print("WARNING: derived key found in dump but it does not decrypt sector 0 of this image/disk.")

    # 2) brute-force scan (trial-decrypt sector 0 with every candidate window)
    if found is None:
        print(f"Scanning {len(dumps)} dump(s), step={args.step}, modes={modes_} ...", flush=True)
        ncpu = os.cpu_count() or 1
        for dp in dumps:
            size = dp.stat().st_size
            start = max(0, args.start or 0)
            end = min(size, args.end) if args.end else size
            if start % args.step:
                start += args.step - (start % args.step)
            if end - start < 32:
                continue
            print(f"  {dp.name}: {size/1e6:.1f} MB, range 0x{start:X}..0x{end:X}", flush=True)
            hit = None
            if size >= 32 * 1024 * 1024 and ncpu > 1:
                import concurrent.futures as cf
                span = end - start
                nchunks = max(1, min(ncpu * 2, 64, span // (4 * 1024 * 1024)))
                chunk = (span + nchunks - 1) // nchunks
                chunk -= chunk % args.step
                if chunk <= 0:
                    chunk = span
                jobs = []
                o = start
                while o < end:
                    e = min(end, o + chunk)
                    jobs.append((str(dp), o, e, args.step, modes_, ct32))
                    o = e
                with cf.ProcessPoolExecutor(max_workers=ncpu) as ex:
                    futs = [ex.submit(_find_key_worker, j) for j in jobs]
                    for fut in cf.as_completed(futs):
                        r = fut.result()
                        if r:
                            hit = r
                            for x in futs:
                                x.cancel()
                            break
            else:
                hit = _find_key_worker((str(dp), start, end, args.step, modes_, ct32))
            if hit:
                mode, off, keyb = hit
                if _validate_found_key(ct512, total_sectors, mode, keyb):
                    found = hit
                    break
                print(f"  candidate at 0x{off:X} passed magic but failed full validation; continuing", flush=True)

    if found is None:
        print("No derived key found in these dumps.")
        return 1
    mode, off, keyb = found
    keyb = keyb[:24] if mode == "nand" else keyb[:32]
    label = ("NAND ATA key (CBC-192, 24 bytes)" if mode == "nand"
             else "NOR ATA/ENCDEC key (XTS-128 data+tweak, 32 bytes)")
    print(f"\nFOUND {label}:")
    print(f"  key    : {keyb.hex()}")
    print(f"  at     : offset 0x{off:X}")
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(keyb)
        print(f"  saved  : {out}")
        print(f"  use it : python ps3_drive_migrator.py migrate ... --key {out}")
    else:
        print("  (re-run with --out inputs\\derived_key.bin to save it)")
    return 0


def cmd_menu(args) -> int:
    print(f"{APP_NAME} v{VERSION}")
    print("""
Commands:
  info     show drives + PS3 layout detection (admin)
  migrate  migrate source PS3 HDD -> larger destination SSD (admin)
  find-key scan HEN/LV1/RAM dumps for a derived ATA/ENCDEC key (NAND or NOR)
  push-registry  push xRegistry.sys to a PS3 via FTP (NOR consoles)
  selftest self-test crypto code
  list     list disks (admin)

Run `python ps3_drive_migrator.py <command> --help` for options.
""")
    return 0


def build_parser():
    ap = argparse.ArgumentParser(prog="ps3_drive_migrator.py", description=f"{APP_NAME} v{VERSION}: PS3 disk migration on Windows 11")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("selftest"); p.set_defaults(func=cmd_selftest)

    p = sub.add_parser("list"); p.add_argument("--key", help="eid_root_key file (48 bytes) to also detect PS3 layout"); p.set_defaults(func=cmd_list)

    p = sub.add_parser("info"); p.add_argument("--key"); p.set_defaults(func=cmd_info)

    p = sub.add_parser("migrate")
    p.add_argument("--source", type=int, help="source disk number (see `info`)")
    p.add_argument("--source-image", help="use a raw disk image file as the source instead of a physical disk")
    p.add_argument("--dest", type=int, help="destination disk number")
    p.add_argument("--expect-source-model", help="selected physical source model snapshot (GUI safety check)")
    p.add_argument("--expect-source-serial", help="selected physical source serial snapshot (GUI safety check)")
    p.add_argument("--expect-source-size", type=int, help="selected physical source capacity snapshot in bytes (GUI safety check)")
    p.add_argument("--expect-dest-model", help="selected destination model snapshot (GUI safety check)")
    p.add_argument("--expect-dest-serial", help="selected destination serial snapshot (GUI safety check)")
    p.add_argument("--expect-dest-size", type=int, help="selected destination capacity snapshot in bytes (GUI safety check)")
    p.add_argument("--key", help="eid_root_key file (48 bytes)")
    p.add_argument("--registry", help="use the same xRegistry.sys snapshot for source and target")
    p.add_argument("--registry-src", help="source xRegistry.sys snapshot (256 KiB)")
    p.add_argument("--registry-dst", help="target xRegistry.sys snapshot (256 KiB)")
    p.add_argument("--session", help="session folder (default: sessions/<timestamp>)")
    p.add_argument("--cli", help="path to PS3HddTool.Migrate.exe (auto-downloaded if absent)")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation before copy")
    p.add_argument("--plan-only", action="store_true", help="stop after read-only plan")
    p.add_argument("--verify", action="store_true", help="run direct-verify after successful copy")
    p.add_argument("--no-offline", action="store_true", help="do not run Set-Disk -IsOffline (you did it manually)")
    p.add_argument("--allow-console-state", action="store_true", help="continue even if ConsoleStateRestoreRequired")
    p.add_argument("--source-recovery", help="e.g. detached-directory (advanced)")
    p.add_argument("--target-recovery", help="e.g. detached-directory (advanced; requires --target-preservation)")
    p.add_argument("--target-preservation", help="verified target preservation archive directory")
    p.set_defaults(func=cmd_migrate)

    p = sub.add_parser("push-registry")
    p.add_argument("--ip", required=True, help="PS3 IP address")
    p.add_argument("--file", help="xRegistry.sys file (256 KiB) to upload")
    p.add_argument("--atrac", help="optional atrac file to upload")
    p.add_argument("--user", default="anonymous"); p.add_argument("--password", default="")
    p.add_argument("--registry-src"); p.add_argument("--registry-dst"); p.add_argument("--registry")
    p.set_defaults(func=cmd_push_registry)

    p = sub.add_parser("resume-verification")
    p.add_argument("--journal", required=True)
    p.add_argument("--cli")
    p.add_argument("--event-log", help="fresh native NDJSON event log (outside the journal)")
    p.add_argument("--cancel-file", help="fresh, unused cancellation marker")
    p.add_argument("--echo-events", action="store_true",
                   help="echo raw native NDJSON stdout for GUI progress consumers")
    p.set_defaults(func=cmd_resume_verification)

    p = sub.add_parser("recover")
    p.add_argument("--journal", required=True); p.add_argument("--cli")
    p.set_defaults(func=cmd_recover)

    p = sub.add_parser("status")
    p.add_argument("--journal", required=True); p.add_argument("--cli")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("capture")
    p.add_argument("--disk", required=True, type=int); p.add_argument("--out", required=True)
    p.add_argument("--expect-model", help="selected source model snapshot (GUI safety check)")
    p.add_argument("--expect-serial", help="selected source serial snapshot (GUI safety check)")
    p.add_argument("--expect-size", type=int, help="selected source capacity snapshot in bytes (GUI safety check)")
    p.add_argument("--decrypt", action="store_true", help="decrypt while capturing (requires --key)")
    p.add_argument("--key", help="key file for --decrypt (eid_root_key or derived HDD key)")
    p.add_argument("--crypto", default="auto", help="auto | nand | nor (for --decrypt)")
    p.set_defaults(func=cmd_capture)

    p = sub.add_parser("decrypt-image")
    p.add_argument("--image", required=True, help="raw PS3 disk image (encrypted capture)")
    p.add_argument("--out", required=True, help="output plaintext image")
    p.add_argument("--key", required=True, help="key file (eid_root_key or derived HDD key)")
    p.add_argument("--crypto", default="auto", help="auto | nand | nor")
    p.add_argument("--force", action="store_true", help="overwrite output if it exists")
    p.set_defaults(func=cmd_decrypt_image)

    p = sub.add_parser("prepare-dest")
    p.add_argument("--dest", type=int, help="destination physical disk (blank) to format on the PC")
    p.add_argument("--expect-dest-model", help="selected destination model snapshot (GUI safety check)")
    p.add_argument("--expect-dest-serial", help="selected destination serial snapshot (GUI safety check)")
    p.add_argument("--expect-dest-size", type=int, help="selected destination capacity snapshot in bytes (GUI safety check)")
    p.add_argument("--expect-source-model", help="selected physical source model snapshot (GUI safety check)")
    p.add_argument("--expect-source-serial", help="selected physical source serial snapshot (GUI safety check)")
    p.add_argument("--expect-source-size", type=int, help="selected physical source capacity snapshot in bytes (GUI safety check)")
    p.add_argument("--source", type=int, help="old PS3 disk (used to detect crypto and copy VFLASH + CACHE)")
    p.add_argument("--source-image", help="raw full-disk image used instead of --source for VFLASH + CACHE copy")
    p.add_argument("--image", help="format a disk image file instead of a physical disk (testing)")
    p.add_argument("--size-bytes", type=int, help="size for --image when creating a new image")
    p.add_argument("--key", help="eid_root_key file")
    p.add_argument("--crypto", default="auto", help="auto | nand | nor")
    p.add_argument("--cache-len", type=int, default=CACHE_LEN_DEFAULT, help="cache partition length in sectors (only for --image)")
    p.add_argument("--force", action="store_true", help="overwrite destination even if not blank")
    p.add_argument("--no-vflash", action="store_true")
    p.add_argument("--no-cache", action="store_true")
    p.set_defaults(func=cmd_prepare_dest)

    p = sub.add_parser("find-key")
    p.add_argument("--dump", action="append", required=True,
                   help="LV1/RAM/SPE dump file (repeatable; a directory is scanned recursively)")
    p.add_argument("--image", help="PS3 disk image (its encrypted sector 0 is the test vector)")
    p.add_argument("--disk", type=int, help="physical PS3 disk number (admin; uses its sector 0)")
    p.add_argument("--ct-file", help="raw 512-byte encrypted sector 0 instead of --image/--disk")
    p.add_argument("--mode", choices=["auto", "nand", "nor"], default="auto")
    p.add_argument("--step", type=int, default=8, help="candidate offset alignment in bytes (default 8)")
    p.add_argument("--erk", help="also try your 48-byte eid_root_key: exact-search its derived keys in the dumps")
    p.add_argument("--out", help="write the found derived key file here (24 B NAND / 32 B NOR)")
    p.add_argument("--start", type=int, default=0, help="start byte offset in each dump")
    p.add_argument("--end", type=int, default=0, help="end byte offset in each dump (0 = EOF)")
    p.set_defaults(func=cmd_find_key)

    p = sub.add_parser("menu"); p.set_defaults(func=cmd_menu)

    return ap


def cmd_disks_json(args) -> int:
    """Fast read-only disk inventory for GUI front-ends (WPF/Tkinter).
    Admin: full classification via classify_disk, unless args.basic requests only
    identity and safety metadata. Non-admin: Get-Disk limited preview (exact
    size/serial/bus/system flags, no PS3 layout). Emits one JSON array."""
    import json as _json
    basic = bool(getattr(args, "basic", False))
    admin = is_admin()
    if basic and admin:
        # One lightweight Windows query for immediate GUI population. The full
        # pass below supplies partition/letter details before writes are allowed.
        try:
            import subprocess as _sp
            ps = ("Get-Disk | Where-Object { $_.Size -gt 0 } | ForEach-Object {"
                  " [pscustomobject]@{"
                  " Number=$_.Number; Size=[int64]$_.Size; Serial=($_.SerialNumber -as [string]).Trim();"
                  " Bus=([string]$_.BusType); Model=($_.FriendlyName -as [string]).Trim();"
                  " IsSystem=[bool]$_.IsSystem; IsBoot=[bool]$_.IsBoot; IsOffline=[bool]$_.IsOffline }"
                  " } | ConvertTo-Json -Compress")
            r = _sp.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                        capture_output=True, text=True, timeout=20, creationflags=_NO_WINDOW)
            data = _json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else []
        except Exception:
            data = []
        if isinstance(data, dict):
            data = [data]
        rows = []
        for d in data:
            try:
                n = int(d.get("Number"))
                size = int(d.get("Size", 0))
            except Exception:
                continue
            rows.append({
                "disk": n, "vendor": "", "product": str(d.get("Model") or ""),
                "serial": str(d.get("Serial") or ""), "bus": str(d.get("Bus") or ""),
                "bytes": size, "system": bool(d.get("IsSystem") or d.get("IsBoot")),
                "boot": bool(d.get("IsBoot")), "offline": bool(d.get("IsOffline")),
                "letters": [], "partitions": "", "kind": "scanning", "model": None,
                "crypto": None, "userdata_start": None, "userdata_sectors": None,
                "prepared": False, "limited": False, "error": "",
            })
        print(_json.dumps(rows))
        return 0

    flags = {}
    if os.name == "nt":
        try:
            import subprocess as _sp
            ps = "Get-Disk | Select-Object Number,IsSystem,IsBoot,IsOffline | ConvertTo-Json -Compress"
            r = _sp.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                        capture_output=True, text=True, timeout=20, creationflags=_NO_WINDOW)
            if r.returncode == 0 and r.stdout.strip():
                data = _json.loads(r.stdout)
                if isinstance(data, dict):
                    data = [data]
                for d in data:
                    try:
                        flags[int(d.get("Number"))] = {"system": bool(d.get("IsSystem")),
                                                       "boot": bool(d.get("IsBoot")),
                                                       "offline": d.get("IsOffline")}
                    except Exception:
                        continue
        except Exception:
            flags = {}

    def _sys(n):
        f = flags.get(int(n)) or {}
        return bool(f.get("system") or f.get("boot"))

    _safety = disk_safety_info()
    def _safe(n):
        s = _safety.get(int(n)) or {}
        return {"system": bool(s.get("system") or s.get("boot")), "boot": bool(s.get("boot")),
                "offline": s.get("offline"), "letters": s.get("letters") or [],
                "partitions": s.get("partitions") or ""}
    rows = []
    if admin:
        keys = None
        kp = resolve_key(args) if hasattr(args, "key") else None
        if kp:
            try:
                keys = load_key_material(kp)["keys"]
            except Exception:
                keys = None
        for d in all_disks():
            try:
                if keys is not None:
                    r = classify_disk(d["disk"], keys)
                else:
                    r = dict(d)
                    r.setdefault("kind", None)
            except Exception as exc:
                r = dict(d)
                r["kind"] = "error"
                r["error"] = str(exc)
            r["system"] = _sys(r["disk"])
            f = flags.get(int(r["disk"])) or {}
            r["boot"] = bool(f.get("boot"))
            r["offline"] = f.get("offline")
            _sv = _safe(r["disk"])
            rows.append({
                "disk": r.get("disk"), "vendor": r.get("vendor", ""), "product": r.get("product", ""),
                "serial": r.get("serial", ""), "bus": r.get("bus", ""), "bytes": r.get("bytes", 0),
                "system": _sv["system"], "boot": _sv["boot"], "offline": _sv["offline"],
                "letters": _sv["letters"], "partitions": _sv["partitions"],
                "kind": r.get("kind"), "model": r.get("model"), "crypto": r.get("crypto"),
                "userdata_start": r.get("userdata_start"), "userdata_sectors": r.get("userdata_sectors"),
                "prepared": bool(r.get("prepared")), "limited": False, "error": r.get("error", ""),
            })
    else:
        # Initial/non-admin preview via Get-Disk. This avoids raw-device opens,
        # so the GUI can populate before the slower PS3 classification pass.
        try:
            import subprocess as _sp
            ps = ("Get-Disk | Where-Object { $_.Size -gt 0 } | ForEach-Object {"
                  " [pscustomobject]@{"
                  " Number=$_.Number; Size=[int64]$_.Size; Serial=($_.SerialNumber -as [string]).Trim();"
                  " Bus=([string]$_.BusType); Model=($_.FriendlyName -as [string]).Trim();"
                  " IsSystem=[bool]$_.IsSystem; IsBoot=[bool]$_.IsBoot; IsOffline=[bool]$_.IsOffline }"
                  " } | ConvertTo-Json -Compress")
            r = _sp.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                        capture_output=True, text=True, timeout=20, creationflags=_NO_WINDOW)
            data = _json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else []
        except Exception:
            data = []
        if isinstance(data, dict):
            data = [data]
        for d in data:
            try:
                n = int(d.get("Number"))
                size = int(d.get("Size", 0))
            except Exception:
                continue
            _sv = _safe(n)
            rows.append({
                "disk": n, "vendor": "", "product": str(d.get("Model") or ""),
                "serial": str(d.get("Serial") or ""), "bus": str(d.get("Bus") or ""),
                "bytes": size, "system": _sv["system"], "boot": _sv["boot"],
                "offline": _sv["offline"] if _sv["offline"] is not None else bool(d.get("IsOffline")),
                "letters": _sv["letters"], "partitions": _sv["partitions"],
                "kind": "limited", "model": None, "crypto": None,
                "userdata_start": None, "userdata_sectors": None,
                "prepared": False, "limited": True, "error": "",
            })
    print(_json.dumps(rows))
    return 0


def main():
    ap = build_parser()
    if len(sys.argv) <= 1:
        cmd_menu(None)
        return 0
    # Fast-path for GUI disk scans (no subcommand argparse needed).
    if len(sys.argv) >= 2 and sys.argv[1] == "--disks-json":
        import argparse as _ap
        a = _ap.Namespace(key=None, basic="--basic" in sys.argv[2:])
        rest = sys.argv[2:]
        if "--key" in rest:
            i = rest.index("--key")
            if i + 1 < len(rest):
                a.key = rest[i + 1]
        return cmd_disks_json(a)
    args = ap.parse_args()
    if not hasattr(args, "func"):
        ap.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
