# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Non-GUI helpers for the PS3 Drive Migrator launcher (gui.pyw).

Everything in this module is plain Python (no tkinter) so it can be unit tested
without a display: settings/paths, disk inventory, key/registry inspection,
command builders, the NDJSON progress model, text-progress parsers for the
non-engine tools, and session history scanning.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

APP_NAME = "PS3 Drive Migrator"
APP_VERSION = "1.0.0"
HERE = Path(__file__).resolve().parent
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
IS_WIN = os.name == "nt"

CRYPTO_CHOICES = ("auto", "nand", "nor")
SOURCE_MODES = ("image", "disk")


# ───────────────────────────── small formatting helpers ─────────────────────────────

def human_bytes(n, digits: int = 1) -> str:
    """Decimal (SI) size, matching ps3_drive_migrator.human_gb (1 GB = 10^9)."""
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "?"
    if n < 0:
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if n < 1000.0 or unit == "PB":
            if unit in ("B", "KB"):
                return f"{n:.0f} {unit}"
            return f"{n:.{digits}f} {unit}"
        n /= 1000.0
    return f"{n:.{digits}f} PB"


def fmt_seconds(sec) -> str:
    if sec is None:
        return ""
    try:
        sec = float(sec)
    except (TypeError, ValueError):
        return ""
    if sec < 0 or sec != sec:
        return ""
    sec = int(round(sec))
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m {sec % 60:02d}s"
    return f"{sec // 3600}h {(sec % 3600) // 60:02d}m"


def fmt_rate(per_second, unit: str = "") -> str:
    if not isinstance(per_second, (int, float)) or per_second <= 0:
        return ""
    if unit in ("bytes", ""):
        return human_bytes(per_second) + "/s"
    return f"{per_second:,.0f} {unit}/s"


# ───────────────────────────── settings / paths ─────────────────────────────

def default_paths(here: Path = HERE) -> dict:
    """Portable defaults. Override with environment variables:
    PS3_SOURCE_IMAGE (default source image), PS3_SESSION_BASE (sessions root),
    PS3_KEY_FILE, PS3_REGISTRY_FILE."""
    here = Path(here)
    src = os.environ.get("PS3_SOURCE_IMAGE", "")
    if not src:
        # Auto-detect only inside this repo — no machine-specific paths.
        cand = here / "inputs" / "source.img"
        try:
            if cand.is_file():
                src = str(cand)
        except OSError:
            pass
    base = os.environ.get("PS3_SESSION_BASE", "") or str(here / "sessions")
    key = os.environ.get("PS3_KEY_FILE", "") or str(here / "inputs" / "eid_root_key")
    reg = os.environ.get("PS3_REGISTRY_FILE", "") or str(here / "inputs" / "xRegistry.sys")
    defaults = {"src": src, "base": base, "key": key, "reg": reg}
    try:
        Path(base).mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return defaults


def load_settings(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_settings(path: Path, data: dict) -> bool:
    try:
        Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def normalize_settings(raw: dict, defaults: dict) -> dict:
    """Merge persisted settings over defaults with light type coercion."""
    raw = dict(raw or {})
    out = {
        "src": str(raw.get("src") or defaults["src"]),
        "key": str(raw.get("key") or defaults["key"]),
        "reg": str(raw.get("reg") or defaults["reg"]),
        "base": str(raw.get("base") or defaults["base"]),
        "crypto": raw.get("crypto") if raw.get("crypto") in CRYPTO_CHOICES else "auto",
        "source_mode": raw.get("source_mode") if raw.get("source_mode") in SOURCE_MODES else "image",
        "target_serial": str(raw.get("target_serial") or ""),
        "source_serial": str(raw.get("source_serial") or ""),
        "backup_serial": str(raw.get("backup_serial") or ""),
        "verify": bool(raw.get("verify", True)),
        "audit": bool(raw.get("audit", True)),
        "force": bool(raw.get("force", True)),
        "backup_decrypt": bool(raw.get("backup_decrypt", False)),
        "theme": raw.get("theme") if raw.get("theme") in ("light", "dark") else "light",
    }
    return out


# ───────────────────────────── key / registry / image inspection ─────────────────────────────

def key_info(path) -> dict:
    """Inspect a key file without exposing key bytes."""
    info = {"path": str(path or ""), "exists": False, "bytes": 0, "kind": None,
            "modes": [], "ok": False, "error": ""}
    p = Path(str(path or "").strip())
    if not str(path or "").strip():
        info["error"] = "No key file selected."
        return info
    try:
        if not p.is_file():
            info["error"] = "File not found."
            return info
        size = p.stat().st_size
    except OSError as exc:
        info["error"] = str(exc)
        return info
    info["exists"] = True
    info["bytes"] = size
    try:
        import ps3_drive_migrator as M
        km = M.load_key_material(str(p))
    except SystemExit as exc:
        info["error"] = str(exc)
        return info
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
        return info
    info.update({"kind": km.get("kind"), "modes": list(km.get("modes") or []), "ok": True})
    if size == 48:
        info["description"] = "48-byte EID root key (ERK) — derives NAND and NOR HDD keys in memory"
    elif size == 24:
        info["description"] = "24-byte derived NAND ATA key (CBC-192)"
    elif size == 32:
        info["description"] = "32-byte derived NOR key (XTS-128 data + tweak)"
    else:
        info["description"] = f"{size}-byte key file"
    return info


def registry_info(path) -> dict:
    info = {"path": str(path or ""), "exists": False, "bytes": 0, "ok": False, "error": ""}
    p = Path(str(path or "").strip())
    try:
        if not str(path or "").strip() or not p.is_file():
            info["error"] = "File not found."
            return info
        info["bytes"] = p.stat().st_size
        info["exists"] = True
    except OSError as exc:
        info["error"] = str(exc)
        return info
    if info["bytes"] != 262144:
        info["error"] = f"must be exactly 262,144 bytes (256 KiB), found {info['bytes']:,}"
        return info
    info["ok"] = True
    return info


def image_info(path) -> dict:
    info = {"path": str(path or ""), "exists": False, "bytes": 0, "ok": False, "error": ""}
    p = Path(str(path or "").strip())
    try:
        if not str(path or "").strip() or not p.is_file():
            info["error"] = "File not found."
            return info
        info["bytes"] = p.stat().st_size
        info["exists"] = True
        info["ok"] = info["bytes"] > 0 and info["bytes"] % 512 == 0
        if not info["ok"]:
            info["error"] = "not a sector-aligned (512 B) raw disk image"
    except OSError as exc:
        info["error"] = str(exc)
    return info


def free_bytes_for(path) -> int | None:
    """Free bytes on the volume that will hold `path` (walks up to an existing parent)."""
    p = Path(str(path or "").strip() or ".")
    try:
        p = p.resolve()
    except OSError:
        pass
    for cand in [p] + list(p.parents):
        try:
            if cand.is_dir():
                return shutil.disk_usage(str(cand)).free
        except OSError:
            continue
    return None


def classify_image_safe(path, key_path=None, crypto: str = "auto") -> dict:
    """Detect a raw PS3 image's model/crypto. Never raises."""
    out = {"ok": False, "error": "", "model": "", "crypto": "", "userdata_start": None,
           "userdata_sectors": None, "bytes": 0, "modes_tried": []}
    ki = key_info(key_path)
    if not ki["ok"]:
        out["error"] = "load a valid key file to inspect the image"
        return out
    try:
        import ps3_drive_migrator as M
        km = M.load_key_material(str(Path(str(key_path).strip())))
        keys = km["keys"]
        modes = list(km["modes"]) if crypto == "auto" else ([crypto] if crypto in km["modes"] else [])
        total = Path(str(path).strip()).stat().st_size
        out["bytes"] = total
    except Exception as exc:
        out["error"] = str(exc)
        return out
    last_err = ""
    for mode in modes:
        out["modes_tried"].append(mode)
        try:
            r = M.classify_image(str(path).strip(), keys, mode)
        except SystemExit as exc:
            last_err = str(exc)
            continue
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            continue
        out.update({"ok": True, "model": r.get("model", ""), "crypto": r.get("crypto", ""),
                    "userdata_start": r.get("userdata_start"),
                    "userdata_sectors": r.get("userdata_sectors"),
                    "prepared": bool(r.get("prepared"))})
        return out
    if not modes:
        last_err = f"key file supports {km.get('modes')} but crypto is {crypto}"
    out["error"] = last_err or "not a PS3 disk image (partition table invalid for this key/crypto)"
    return out


# ───────────────────────────── disk inventory ─────────────────────────────

def system_disk_flags(timeout: float = 20.0) -> dict:
    """{disk_number: {system, boot, offline}} from Get-Disk. {} if unavailable."""
    if not IS_WIN:
        return {}
    ps = "Get-Disk | Select-Object Number,IsSystem,IsBoot,IsOffline | ConvertTo-Json -Compress"
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
    except Exception:
        return {}
    if r.returncode != 0 or not r.stdout.strip():
        return {}
    try:
        data = json.loads(r.stdout)
    except Exception:
        return {}
    if isinstance(data, dict):
        data = [data]
    out = {}
    for d in data:
        try:
            out[int(d.get("Number"))] = {"system": bool(d.get("IsSystem")),
                                         "boot": bool(d.get("IsBoot")),
                                         "offline": d.get("IsOffline")}
        except Exception:
            continue
    return out


def is_system_disk(flags: dict, num) -> bool:
    try:
        f = flags.get(int(num)) or {}
    except Exception:
        return False
    return bool(f.get("system") or f.get("boot"))


def _classify_rows(rows: list, key_path) -> list:
    try:
        import ps3_drive_migrator as M
    except Exception as exc:  # pragma: no cover - import failure is reported by env report
        for r in rows:
            r.setdefault("kind", None)
            r["classify_error"] = str(exc)
        return rows
    keys = None
    ki = key_info(key_path)
    if ki["ok"]:
        try:
            keys = M.load_key_material(str(Path(str(key_path).strip())))["keys"]
        except Exception:
            keys = None
    for r in rows:
        r.setdefault("kind", None)
        if keys is None:
            continue
        try:
            r.update(M.classify_disk(int(r["disk"]), keys))
        except Exception as exc:
            r["kind"] = "error"
            r["error"] = str(exc)
    return rows


def _simple_disk_inventory() -> list:
    """Non-admin physical disk inventory via Get-Disk (read-only, fast).
    Used only when raw device handles cannot be opened (un-elevated preview).
    Rows carry exact size, serial, bus and system/offline flags but no PS3 classification."""
    if not IS_WIN:
        return []
    ps = (
        "Get-Disk | Where-Object { $_.Size -gt 0 } | ForEach-Object {"
        " [pscustomobject]@{"
        " Number=$_.Number; Size=[int64]$_.Size; Serial=($_.SerialNumber -as [string]).Trim();"
        " Bus=([string]$_.BusType); Model=($_.FriendlyName -as [string]).Trim();"
        " IsSystem=[bool]$_.IsSystem; IsBoot=[bool]$_.IsBoot; IsOffline=[bool]$_.IsOffline }"
        " } | ConvertTo-Json -Compress"
    )
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW)
        data = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else []
    except Exception:
        return []
    if isinstance(data, dict):
        data = [data]
    out = []
    for d in data:
        try:
            n = int(d.get("Number"))
            size = int(d.get("Size", 0))
        except (TypeError, ValueError):
            continue
        out.append({"disk": n, "vendor": "", "product": str(d.get("Model") or ""),
                    "serial": str(d.get("Serial") or ""), "bus": str(d.get("Bus") or ""),
                    "bytes": size, "system": bool(d.get("IsSystem") or d.get("IsBoot")),
                    "boot": bool(d.get("IsBoot")), "offline": bool(d.get("IsOffline")),
                    "limited": True})
    return out


def enriched_disks(key_path=None, flags: dict | None = None) -> list:
    """All physical disks, classified (when a key is available) and flagged system/boot."""
    import ps3_drive_migrator as M
    flags = flags if flags is not None else system_disk_flags()
    # Skip M.all_disks()'s 3x retry loop on each of 32 numbers (~40s)
    # when we don't have raw-disk privilege.
    if not M.is_admin():
        rows = _simple_disk_inventory()
        for r in rows:
            if not r.get("system"):
                f = flags.get(r["disk"]) or {}
                r["system"] = bool(f.get("system") or f.get("boot"))
                r["boot"] = bool(f.get("boot"))
                r["offline"] = f.get("offline")
        return rows
    rows = []
    for d in M.all_disks():
        r = dict(d)
        r["system"] = is_system_disk(flags, r.get("disk"))
        f = flags.get(int(r.get("disk", -1))) or {}
        r["boot"] = bool(f.get("boot"))
        r["offline"] = f.get("offline")
        rows.append(r)
    return _classify_rows(rows, key_path)


def disk_label(r: dict) -> str:
    name = ((r.get("vendor") or "") + " " + (r.get("product") or "")).strip() or "disk"
    s = f"Disk {r.get('disk')} · {name} · {human_bytes(r.get('bytes', 0))} · {r.get('bus', '')}"
    serial = (r.get("serial") or "").strip()
    if serial:
        s += f" · S/N {serial}"
    if r.get("kind") == "ps3":
        s += f" · PS3 {r.get('model', '')}" + ("" if r.get("prepared") else " (no UFS2)")
    elif r.get("kind") == "blank":
        s += " · blank"
    if r.get("system"):
        s += " · SYSTEM DISK"
    return s


def disk_detail(r: dict | None) -> str:
    if not r:
        return "Select a disk to see its details."
    name = ((r.get("vendor") or "") + " " + (r.get("product") or "")).strip()
    s = (f"Disk {r.get('disk')} — {name} — {human_bytes(r.get('bytes', 0))} — {r.get('bus', '')}"
         f" — serial {r.get('serial', '') or '?'}")
    kind = r.get("kind")
    if kind == "ps3":
        s += f"\nPS3 layout: {r.get('model')} ({r.get('crypto')}), USERDATA at sector {r.get('userdata_start')}"
        s += ", UFS2 OK" if r.get("prepared") else ", UFS2 superblock not found (not formatted for this console)"
    elif kind == "blank":
        s += "\nBlank / not PS3-formatted."
    elif kind == "unknown":
        s += "\nNot a PS3 drive (no PS3 partition table for this key) — fine as a blank destination."
    elif kind == "error":
        s += f"\nCould not analyse: {r.get('error', '')}"
    elif kind is None:
        s += "\n(Load a valid key file to identify PS3 layout.)"
    if r.get("system"):
        s += "\n⚠ This is the Windows system/boot disk — it cannot be used as a destination or source."
    return s


def target_blockers(target: dict | None, source_bytes: int | None = None,
                    source_disk=None) -> list:
    """Reasons the chosen destination cannot be used (empty list = OK)."""
    out = []
    if not target:
        return ["Select a target disk."]
    if target.get("system"):
        out.append(f"Disk {target.get('disk')} is the Windows system/boot disk.")
    if source_disk is not None and str(source_disk) != "" and int(target.get("disk", -1)) == int(source_disk):
        out.append(f"Source and target are the same disk (Disk {target.get('disk')}).")
    if source_bytes and target.get("bytes", 0) and target.get("bytes", 0) < source_bytes:
        out.append(f"Target ({human_bytes(target.get('bytes', 0))}) is smaller than the source "
                   f"({human_bytes(source_bytes)}).")
    return out


def backup_blockers(disk: dict | None, out_path, resume_size: int = 0) -> list:
    out = []
    if not disk:
        return ["Select the source disk to back up."]
    if disk.get("bytes", 0) <= 0:
        out.append("The source disk reports a size of 0 bytes (not ready?).")
    out_s = str(out_path or "").strip()
    if not out_s:
        out.append("Choose an output image file.")
        return out
    p = Path(out_s)
    try:
        if p.exists() and p.is_dir():
            out.append("The output path is a directory.")
            return out
    except OSError:
        pass
    need = max(0, int(disk.get("bytes", 0)) - int(resume_size or 0))
    free = free_bytes_for(p if p.parent.exists() else p.parent)
    if free is not None and need > free:
        out.append(f"Not enough free space on the output volume: need {human_bytes(need)}, "
                   f"free {human_bytes(free)}.")
    return out


# ───────────────────────────── command builders ─────────────────────────────

def prepare_dest_cmd(py, tool, dest: int, source_kind: str, source_value, key, crypto: str,
                     force: bool = True) -> list:
    cmd = [str(py), "-u", str(tool), "prepare-dest", "--dest", str(int(dest)),
           "--key", str(key), "--crypto", str(crypto)]
    if source_kind == "image":
        cmd += ["--source-image", str(source_value)]
    elif source_kind == "disk":
        cmd += ["--source", str(int(source_value))]
    if force:
        cmd.append("--force")
    return cmd


def migrate_cmd(py, tool, dest: int, source_kind: str, source_value, key, registry,
                session, verify: bool = True) -> list:
    cmd = [str(py), "-u", str(tool), "migrate", "--dest", str(int(dest)), "--key", str(key),
           "--registry", str(registry), "--session", str(session), "--yes"]
    if source_kind == "image":
        cmd += ["--source-image", str(source_value)]
    elif source_kind == "disk":
        cmd += ["--source", str(int(source_value))]
    if verify:
        cmd.append("--verify")
    return cmd


def audit_cmd(py, audit_script, disk: int, out, key) -> list:
    cmd = [str(py), "-u", str(audit_script), "--disk", str(int(disk)), "--out", str(out),
           "--key", str(key)]
    return cmd


def capture_cmd(py, tool, disk: int, out, decrypt: bool = False, key=None, crypto: str = "auto") -> list:
    cmd = [str(py), "-u", str(tool), "capture", "--disk", str(int(disk)), "--out", str(out)]
    if decrypt:
        cmd += ["--decrypt", "--key", str(key), "--crypto", str(crypto)]
    return cmd


def decrypt_image_cmd(py, tool, image, out, key, crypto: str = "auto", force: bool = False) -> list:
    cmd = [str(py), "-u", str(tool), "decrypt-image", "--image", str(image), "--out", str(out),
           "--key", str(key), "--crypto", str(crypto)]
    if force:
        cmd.append("--force")
    return cmd


def resume_verification_cmd(py, tool, journal, cli=None, event_log=None,
                            cancel_file=None, echo_events: bool = False) -> list:
    cmd = [str(py), "-u", str(tool), "resume-verification", "--journal", str(journal)]
    if cli:
        cmd += ["--cli", str(cli)]
    if event_log:
        cmd += ["--event-log", str(event_log)]
    if cancel_file:
        cmd += ["--cancel-file", str(cancel_file)]
    if echo_events:
        cmd.append("--echo-events")
    return cmd


def recover_cmd(py, tool, journal) -> list:
    return [str(py), "-u", str(tool), "recover", "--journal", str(journal)]


def status_cmd(py, tool, journal) -> list:
    return [str(py), "-u", str(tool), "status", "--journal", str(journal)]


def push_registry_cmd(py, tool, ip: str, registry, atrac=None) -> list:
    cmd = [str(py), "-u", str(tool), "push-registry", "--ip", str(ip), "--file", str(registry)]
    if atrac:
        cmd += ["--atrac", str(atrac)]
    return cmd


def resolve_journal(path) -> Path | None:
    """Accept a journal dir, a migrate session dir (containing journal/) or a GUI session dir."""
    p = Path(str(path or "").strip())
    if not str(path or "").strip():
        return None
    cands = [p, p / "journal", p / "migrate" / "journal"]
    for c in cands:
        try:
            if c.is_dir() and ((c / "state.json").is_file() or any(c.iterdir())):
                if c.name == "journal" or (c / "state.json").is_file():
                    return c
        except OSError:
            continue
    return None


# ───────────────────────────── NDJSON progress model ─────────────────────────────
# The migration engine (PS3HDDTool CLI v1.4.0) writes NDJSON events with
#   {type: started|progress|heartbeat|result|error|cancel-requested, command,
#    elapsedSeconds, data: {progress: {Phase, Stage, Completed, Total, Unit, Inode,
#    Path, NodesCompleted, NodesTotal}, phasePercent, unitsPerSecond, phaseEtaSeconds,
#    secondsSinceProgress, cancellationRequested}}
# Percent/ETA are phase-local; there is no whole-session percentage from the engine.
# The flows below assign relative weights to the phases (from a measured real run,
# 80 GB image -> 1 TB SSD) so the GUI can show an approximate overall bar.

PHASE_LABELS = {
    "Preflight direct migration": "Preflight checks",
    "source": "Reading source filesystem",
    "source-hash": "Hashing source files",
    "source-maps": "Auditing source allocation",
    "destination": "Reading destination filesystem",
    "destination-maps": "Auditing destination allocation",
    "protect-old-data": "Protecting target metadata",
    "protect-outside": "Protecting target data outside USERDATA",
    "Snapshot destination metadata": "Snapshotting target metadata",
    "journal-snapshot": "Writing metadata undo journal",
    "validate-undo": "Validating undo journal",
    "validate-protected-data": "Validating protected target metadata",
    "validate-outside": "Validating protected target data",
    "Mark destination filesystem dirty": "Marking target filesystem in-progress",
    "Destination dirty marker durable": "Flushing dirty marker",
    "copy-tree": "Copying files",
    "Direct data copy durable": "Flushing copied data",
    "Rebuild allocation summaries": "Rebuilding allocation summaries",
    "Verify direct destination": "Starting destination verification",
    "verify-destination": "Scanning destination",
    "verify-destination-hash": "Verifying copied files",
    "verify-destination-maps": "Verifying destination allocation maps",
    "verify-old-data": "Verifying protected metadata",
    "verify-outside": "Verifying protected data",
    "Commit verified direct destination": "Committing migration",
    "Direct commit durable": "Flushing commit",
    "verify-source": "Scanning source",
    "verify-source-hash": "Hashing source files (verify)",
    "verify-source-maps": "Auditing source allocation (verify)",
    "source-recovery-qualified": "Qualifying source recovery view",
    "source-recovery-view": "Building source recovery view",
    "resume-verification": "Resuming saved verification",
    "verification-paused": "Verification paused — resume or recovery required",
    "paused": "Verification paused — resume or recovery required",
    "complete": "Complete",
}

# (phase, relative weight) in the order a normal direct-run emits them.
RUN_FLOW = [
    ("Preflight direct migration", 1),
    ("source", 3),
    ("source-hash", 100),
    ("source-maps", 1),
    ("destination", 1),
    ("destination-maps", 3),
    ("destination", 1),
    ("destination-maps", 5),
    ("protect-old-data", 1),
    ("protect-outside", 12),
    ("Snapshot destination metadata", 1),
    ("journal-snapshot", 6),
    ("validate-undo", 1),
    ("validate-protected-data", 1),
    ("validate-outside", 15),
    ("destination", 1),
    ("destination-maps", 2),
    ("Mark destination filesystem dirty", 6),
    ("Destination dirty marker durable", 1),
    ("copy-tree", 600),
    ("Direct data copy durable", 2),
    ("Rebuild allocation summaries", 12),
    ("Verify direct destination", 2),
    ("verify-destination", 10),
    ("verify-destination-hash", 205),
    ("verify-destination-maps", 18),
    ("verify-old-data", 1),
    ("verify-outside", 6),
    ("Commit verified direct destination", 4),
    ("Direct commit durable", 1),
]

VERIFY_FLOW = [
    ("verify-source", 5),
    ("verify-source-hash", 330),
    ("verify-source-maps", 5),
    ("verify-destination", 35),
    ("verify-destination-hash", 550),
    ("verify-destination-maps", 50),
    ("verify-outside", 15),
    ("verify-old-data", 2),
]

# Resume reuses pinned source hashes, then performs full destination verification
# and the journal-backed clean-marker commit. Source payload hashing is absent.
RESUME_VERIFY_FLOW = [
    ("verify-source", 5),
    ("verify-source-maps", 5),
    ("verify-destination", 35),
    ("verify-destination-hash", 550),
    ("verify-destination-maps", 50),
    ("verify-outside", 15),
    ("verify-old-data", 2),
    ("Commit verified direct destination", 4),
    ("Direct commit durable", 1),
]

PLAN_FLOW = [
    ("source", 30),
    ("source-maps", 5),
    ("destination", 15),
    ("destination-maps", 50),
]

UNKNOWN_PHASE_WEIGHT = 0.005


def _flow_weights(flow) -> dict:
    total = float(sum(w for _, w in flow)) or 1.0
    return {p: w / total for p, w in flow}


def overall_estimate_at(cmd: str, phase: str, phase_fraction, nodes_completed=None,
                        nodes_total=None, finished_ok: bool = False) -> float:
    """Estimated overall fraction of one engine command given a phase and its local fraction.
    Pure helper shared by the live tracker and the session history reader."""
    flow = {"direct-plan": PLAN_FLOW, "direct-run": RUN_FLOW, "direct-verify": VERIFY_FLOW,
            "direct-resume-verification": RESUME_VERIFY_FLOW}.get(cmd)
    if not flow:
        return None
    if finished_ok:
        return 1.0
    total = float(sum(w for _, w in flow)) or 1.0
    pref = 0.0
    for p, w in flow:
        wn = w / total
        if p == phase:
            frac = phase_fraction
            if phase == "copy-tree" and isinstance(nodes_completed, (int, float)) and isinstance(nodes_total, (int, float)) and nodes_total > 0:
                frac = nodes_completed / nodes_total
            if frac is None:
                frac = 0.0
            return max(0.0, min(1.0, pref + wn * max(0.0, min(1.0, float(frac)))))
        pref += wn
    return None


class ProgressTracker:
    """Consumes NDJSON events of one engine command and exposes a monotone overall fraction."""

    def __init__(self, flow):
        total = float(sum(w for _, w in flow)) or 1.0
        pref = 0.0
        self.flow = []
        self.weights = {}
        for p, w in flow:
            wn = w / total
            self.flow.append((p, wn, pref))
            self.weights[p] = wn
            pref += wn
        self.reset()

    def reset(self):
        self.phase = None
        self.stage = ""
        self.phase_fraction = None
        self.overall = 0.0
        self.last_end = 0.0
        self.extra = 0.0
        self.completed = None
        self.total = None
        self.unit = None
        self.nodes_completed = None
        self.nodes_total = None
        self.rate = None
        self.eta = None
        self.elapsed = 0.0
        self.current_base = 0.0
        self.current_weight = 0.0
        self.current_pos = 0.0
        self.since_progress = None
        self.cancellation_requested = False
        self.cancelled = False
        self.paused = False
        self.finished = False
        self.exit_code = None
        self.failed = False
        self.error_text = ""
        self.events = 0
        self.result = None

    def _enter(self, phase: str):
        if phase == self.phase:
            return
        w = self.weights.get(phase)
        if w is None:
            # Phase not in the flow (e.g. detached-directory recovery views):
            # give it a tiny slice at the current position so the bar keeps moving.
            start = self.overall
            self.extra += 0.005
            self.current_base = start
            self.current_weight = 0.005
            self.current_pos = min(0.99, start + self.extra)
            self.phase = phase
            self.phase_fraction = None
            return
        # The first flow entry of this phase whose prefix is not already behind the
        # current position (handles phases that appear more than once in the flow).
        for p, wn, pref in self.flow:
            if p == phase and pref + wn > self.overall + 1e-9:
                self.current_base = pref
                self.current_weight = wn
                self.current_pos = pref
                break
        else:
            # repeat of an already-finished phase: small slice at the current position
            start = self.overall
            self.extra += 0.005
            self.current_base = start
            self.current_weight = 0.005
            self.current_pos = min(0.99, start + self.extra)
        self.phase = phase
        self.phase_fraction = None

    @property
    def label(self) -> str:
        if self.paused:
            return PHASE_LABELS["verification-paused"]
        if self.failed:
            return "Failed"
        if self.exit_code == 0 and self.finished:
            return "Complete"
        if self.phase is None:
            return "Waiting for the engine..."
        return PHASE_LABELS.get(self.phase, self.phase)

    def _recompute(self):
        if self.finished and self.exit_code == 0:
            self.overall = 1.0
            return
        if self.finished and self.failed:
            return
        val = self.current_pos
        if self.phase_fraction is not None and self.current_weight > 0:
            val = self.current_base + self.current_weight * self.phase_fraction
        self.overall = min(0.995, max(self.overall, val))

    def snapshot(self) -> dict:
        return {
            "fraction": self.overall,
            "label": self.label,
            "phase": self.phase,
            "phase_fraction": self.phase_fraction,
            "completed": self.completed,
            "total": self.total,
            "unit": self.unit,
            "rate": self.rate,
            "eta": self.eta,
            "nodes_completed": self.nodes_completed,
            "nodes_total": self.nodes_total,
            "since_progress": self.since_progress,
            "failed": self.failed,
            "finished": self.finished,
            "exit_code": self.exit_code,
            "error": self.error_text,
            "cancellation_requested": self.cancellation_requested,
            "cancelled": self.cancelled,
            "paused": self.paused,
        }

    # -- public --------------------------------------------------------------
    def on_event(self, ev: dict):
        if not isinstance(ev, dict):
            return
        self.events += 1
        typ = ev.get("type")
        d = ev.get("data") or {}
        if isinstance(ev.get("elapsedSeconds"), (int, float)):
            self.elapsed = float(ev["elapsedSeconds"])
        if typ in ("progress", "heartbeat"):
            pr = d.get("progress") or {}
            phase = pr.get("Phase")
            if phase:
                self._enter(phase)
            if pr.get("Stage"):
                self.stage = str(pr.get("Stage"))
            pct = d.get("phasePercent")
            comp, total = pr.get("Completed"), pr.get("Total")
            frac = None
            if isinstance(pct, (int, float)):
                frac = pct / 100.0
            elif isinstance(comp, (int, float)) and isinstance(total, (int, float)) and total > 0:
                frac = comp / total
            nc, nt = pr.get("NodesCompleted"), pr.get("NodesTotal")
            if self.phase == "copy-tree" and isinstance(nc, (int, float)) and isinstance(nt, (int, float)) and nt > 0:
                # Node completion marks the end of tree copying even if the byte estimate lags.
                frac = nc / nt
            if frac is not None:
                self.phase_fraction = max(0.0, min(1.0, float(frac)))
            self.completed, self.total = comp, total
            self.unit = pr.get("Unit")
            self.nodes_completed, self.nodes_total = nc, nt
            self.rate = d.get("unitsPerSecond")
            self.eta = d.get("phaseEtaSeconds")
            sp = d.get("secondsSinceProgress")
            self.since_progress = sp if isinstance(sp, (int, float)) else None
            if d.get("cancellationRequested"):
                self.cancellation_requested = True
            self._recompute()
        elif typ == "cancel-requested":
            self.cancelled = True
            self.cancellation_requested = True
        elif typ == "paused":
            self.exit_code = d.get("exitCode") or 131
            self.result = d.get("result")
            self.finished = True
            self.failed = False
            self.paused = True
            self.cancelled = False
            self._recompute()
        elif typ == "result":
            self.exit_code = d.get("exitCode")
            self.result = d.get("result")
            self.finished = True
            self.paused = self.exit_code == 131
            if self.exit_code == 0:
                self.phase = "complete"
                self.phase_fraction = 1.0
                self.overall = 1.0
            elif self.paused:
                self.failed = False
                self.cancelled = False
            else:
                self.failed = True
            self._recompute()
        elif typ == "error":
            self.failed = True
            self.finished = True
            self.paused = False
            err = d.get("error") or d
            if isinstance(err, dict):
                self.error_text = str(err.get("message") or err.get("type") or "")[:400]
            else:
                self.error_text = str(err)[:400]
            self.phase_fraction = None


class MigrateStepTracker:
    """Tracks the three engine commands that `ps3_drive_migrator.py migrate` runs
    (direct-plan, then direct-run, then optional direct-verify) as one fraction."""

    def __init__(self, expect_verify: bool = True):
        self.expect_verify = bool(expect_verify)
        weights = {"direct-plan": 12, "direct-run": 720}
        if self.expect_verify:
            weights["direct-verify"] = 260
        tot = float(sum(weights.values()))
        self.weights = {k: v / tot for k, v in weights.items()}
        self.trackers = {
            "direct-plan": ProgressTracker(PLAN_FLOW),
            "direct-run": ProgressTracker(RUN_FLOW),
            "direct-verify": ProgressTracker(VERIFY_FLOW),
            "direct-resume-verification": ProgressTracker(RESUME_VERIFY_FLOW),
        }
        self.weights["direct-resume-verification"] = 0.0
        self.current = "direct-plan"

    def on_event(self, ev: dict):
        data = ev.get("data") or {}
        cmd = ev.get("command") or data.get("command")
        if not cmd and (ev.get("type") == "paused"
                        or (ev.get("type") == "result" and data.get("exitCode") == 131)):
            # Native resume terminal events can omit command entirely.
            cmd = "direct-resume-verification"
        cmd = cmd or self.current
        if cmd not in self.trackers:
            return
        self.current = cmd
        self.trackers[cmd].on_event(ev)

    @property
    def fraction(self) -> float:
        return self.snapshot()["fraction"]

    def snapshot(self) -> dict:
        t = self.trackers.get(self.current) or self.trackers["direct-run"]
        s = t.snapshot()
        cmd_label = {"direct-plan": "Plan", "direct-run": "Migrate", "direct-verify": "Verify",
                     "direct-resume-verification": "Resume verification"}.get(self.current, "")
        s["fraction"] = (max(0.0, min(1.0, t.overall)) if self.current == "direct-resume-verification"
                         else max(0.0, min(1.0, sum(
                             self.weights[k] * self.trackers[k].overall
                             for k in ("direct-plan", "direct-run", "direct-verify") if k in self.weights))))
        s["command"] = self.current
        s["command_label"] = cmd_label
        if cmd_label and s.get("label"):
            s["label"] = f"{cmd_label}: {s['label']}"
        s["cancellation_requested"] = any(x.cancellation_requested for x in self.trackers.values())
        s["elapsed"] = t.elapsed
        return s


def describe_progress(snap: dict, include_label: bool = True) -> str:
    """One-line human description of the current phase (for the phase label)."""
    if not snap:
        return ""
    parts = []
    if include_label:
        parts.append(snap.get("label") or "")
    comp, total, unit = snap.get("completed"), snap.get("total"), snap.get("unit") or ""
    if isinstance(comp, (int, float)) and isinstance(total, (int, float)) and total > 0:
        if unit == "bytes":
            parts.append(f"{human_bytes(comp)} / {human_bytes(total)}")
        elif unit in ("fragments", "directories", ""):
            parts.append(f"{comp:,.0f} / {total:,.0f} {unit}".rstrip())
        else:
            parts.append(f"{comp:,.0f} / {total:,.0f} {unit}")
    nc, nt = snap.get("nodes_completed"), snap.get("nodes_total")
    if isinstance(nc, (int, float)) and isinstance(nt, (int, float)) and nt > 0:
        parts.append(f"nodes {nc:,.0f}/{nt:,.0f}")
    rate = fmt_rate(snap.get("rate"), unit)
    if rate:
        parts.append(rate)
    eta = fmt_seconds(snap.get("eta"))
    if eta:
        parts.append(f"ETA {eta}")
    pf = snap.get("phase_fraction")
    if isinstance(pf, (int, float)):
        parts.append(f"{pf * 100:.0f}% of phase")
    return " · ".join(p for p in parts if p)


# ───────────────────────────── text progress (capture / decrypt / format / audit) ─────────────────────────────

_GB_LINE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*GB\s*/\s*([0-9]+(?:\.[0-9]+)?)\s*GB\s+\(([0-9]+(?:\.[0-9]+)?)\s*MB/s avg\)")
_SIZE_IN_PARENS_RE = re.compile(r"\(([0-9]+(?:\.[0-9]+)?) GB\)")
_RESUME_RE = re.compile(r"\[resume at ([0-9]+(?:\.[0-9]+)?) GB\]")


class TransferTextProgress:
    """Progress for `capture`, `capture --decrypt` and `decrypt-image` (GB lines from the CLI)."""

    def __init__(self, kind: str):
        self.kind = kind  # capture-raw | capture-decrypt | decrypt-image
        self.fraction = None
        self.label = {"capture-raw": "Capturing disk to a raw image",
                      "capture-decrypt": "Capturing and decrypting disk",
                      "decrypt-image": "Decrypting image"}.get(kind, "Transferring")
        self.detail = ""
        self.rate_mbs = None
        self.done_gb = None
        self.total_gb = None

    def feed(self, line: str):
        line = line.rstrip("\r\n")
        head = line.strip()
        if self.kind.startswith("capture") and head.startswith("Capturing disk"):
            m = _SIZE_IN_PARENS_RE.search(head)
            if m:
                self.total_gb = float(m.group(1))
            r = _RESUME_RE.search(head)
            if r and self.total_gb:
                self.done_gb = float(r.group(1))
                self.fraction = max(0.0, min(1.0, self.done_gb / self.total_gb))
                self.detail = f"resuming at {self.done_gb:.2f} GB of {self.total_gb:.2f} GB"
        elif self.kind == "decrypt-image" and head.startswith("Decrypting"):
            m = _SIZE_IN_PARENS_RE.search(head)
            if m:
                self.total_gb = float(m.group(1))
                self.fraction = 0.0
        m = _GB_LINE_RE.match(line)
        if m:
            done, total, rate = float(m.group(1)), float(m.group(2)), float(m.group(3))
            self.done_gb, self.total_gb, self.rate_mbs = done, total, rate
            self.fraction = max(0.0, min(1.0, done / total)) if total > 0 else None
            self.detail = f"{done:.2f} GB / {total:.2f} GB · {rate:.1f} MB/s"
        elif head.startswith("Capture complete") or head.startswith("Decrypt complete"):
            self.fraction = 1.0
            self.label = "Complete"
            self.detail = ""
        elif head.startswith("decrypt:"):
            self.detail = head
        return self.snapshot()

    def snapshot(self) -> dict:
        return self._as_dict(self.fraction or 0.0)

    def _as_dict(self, overall: float) -> dict:
        return {"fraction": overall, "label": self.label, "detail": self.detail,
                "phase_fraction": self.fraction, "phase": None, "completed": None,
                "total": None, "unit": None, "rate": None, "eta": None,
                "nodes_completed": None, "nodes_total": None, "since_progress": None,
                "failed": False, "finished": False, "exit_code": None, "error": "",
                "cancellation_requested": False, "cancelled": False, "paused": False}


class PrepareTextProgress:
    """Step progress for `prepare-dest` from its printed stage lines."""

    STAGES = [
        ("building cylinder groups", 0.03, "Building cylinder-group templates"),
        ("writing partition table", 0.08, "Writing PS3 partition table"),
        ("writing superblock", 0.12, "Writing superblock, summary table and root directory"),
        ("cylinder-group headers", 0.70, "Writing cylinder groups, backup superblocks and inode tables"),
        ("copying VFLASH", 0.78, "Copying VFLASH (256 MB)"),
        ("copying CACHE", 0.98, "Copying CACHE (~2 GB)"),
        ("target flushed", 0.99, "Flushing target"),
        ("Verify: kind=", 0.995, "Verifying formatted destination"),
        ("Format complete", 1.0, "Format complete"),
        ("Destination is now PS3-formatted", 1.0, "Format complete"),
    ]

    def __init__(self):
        self.fraction = 0.0
        self.label = "Preparing format..."
        self.detail = ""
        self._stage = -1

    def feed(self, line: str):
        s = line.strip()
        for i, (needle, frac, label) in enumerate(self.STAGES):
            if needle in s and i >= self._stage:
                self._stage = i
                self.fraction = max(self.fraction, frac)
                self.label = label
                if needle == "cylinder-group headers":
                    m = re.search(r"writing (\d+) cylinder-group headers", s)
                    if m:
                        self.detail = f"{m.group(1)} cylinder groups"
                elif needle == "copying CACHE":
                    self.detail = "~2 GB from the source (raw for NAND, re-encrypted for NOR)"
                break
        if s.startswith("Formatting "):
            self.label = "Formatting target as PS3"
        return self.snapshot()

    def snapshot(self) -> dict:
        return _simple_snapshot(self.fraction, self.label, self.detail)


class AuditTextProgress:
    """Step progress for preboot_audit.py from its printed progress lines."""

    def __init__(self):
        self.fraction = 0.0
        self.label = "Reading superblock..."
        self.detail = ""
        self._ncg = None

    def feed(self, line: str):
        s = line.strip()
        m = re.search(r"SB: magic\b.*?\bncg (\d+)", s)
        if m:
            try:
                self._ncg = int(m.group(1))
            except ValueError:
                self._ncg = None
            self.fraction = max(self.fraction, 0.02)
            self.label = "Scanning cylinder-group headers, bitmaps and cluster maps"
            return self.snapshot()
        m = re.match(r"cg scan (\d+) elapsed ([0-9.]+)", s)
        if m and self._ncg:
            i = int(m.group(1))
            self.fraction = max(self.fraction, min(0.75, 0.75 * min(1.0, (i + 1) / float(self._ncg))))
            self.detail = f"{i:,} / {self._ncg:,} groups · {m.group(2)}s elapsed"
            return self.snapshot()
        if s.startswith("CG scan done"):
            self.soft(0.78, "Loading allocated inodes...")
        elif s.startswith("inodes loaded"):
            self.soft(0.82, "Walking directory tree (orphans, link counts)...")
        elif s.startswith("dirs walked"):
            self.soft(0.96, "Checking link counts")
        elif s.startswith("link-count mismatches"):
            self.soft(0.99, "Finishing audit report")
        elif s.startswith("PREBOOT AUDIT:"):
            verdict = s.split(":", 1)[1].strip() or "?"
            self.fraction = 1.0
            self.label = f"Pre-boot audit: {verdict}"
            self.detail = ""
        return self.snapshot()

    def soft(self, frac: float, label: str):
        self.fraction = max(self.fraction, frac)
        self.label = label
        self.detail = ""

    def snapshot(self) -> dict:
        return _simple_snapshot(self.fraction, self.label, self.detail)


def _simple_snapshot(overall: float, label: str, detail: str = "") -> dict:
    return {"fraction": overall, "label": label, "detail": detail,
            "phase_fraction": overall, "phase": None, "completed": None,
            "total": None, "unit": None, "rate": None, "eta": None,
            "nodes_completed": None, "nodes_total": None, "since_progress": None,
            "failed": False, "finished": False, "exit_code": None, "error": "",
            "cancellation_requested": False, "cancelled": False, "paused": False}


def _flow_weights(flow) -> dict:
    total = float(sum(w for _, w in flow)) or 1.0
    return {p: w / total for p, w in flow}


def overall_estimate_at(cmd: str, phase: str, phase_fraction, nodes_completed=None,
                        nodes_total=None, finished_ok: bool = False) -> float:
    """Estimated overall fraction of one engine command given a phase and its local fraction.
    Pure helper shared by the live tracker and the session history reader."""
    flow = {"direct-plan": PLAN_FLOW, "direct-run": RUN_FLOW, "direct-verify": VERIFY_FLOW,
            "direct-resume-verification": RESUME_VERIFY_FLOW}.get(cmd)
    if not flow:
        return 0.0
    if finished_ok:
        return 1.0
    weights = _flow_weights(flow)
    # Flow entries may repeat a phase (e.g. `destination`): weight the first unused one
    # conservatively by summing the weights of all entries with this phase and using the
    # first entry's prefix.
    pref = 0.0
    w = 0.0
    for p, wn in flow:
        wn_n = weights[p]
        if p == phase and w == 0.0:
            w = wn_n
            break
        pref += wn_n
    if w == 0.0:
        return None
    frac = phase_fraction
    if phase == "copy-tree" and isinstance(nodes_completed, (int, float)) and isinstance(nodes_total, (int, float)) and nodes_total > 0:
        frac = nodes_completed / nodes_total
    if frac is None:
        frac = 0.0
    return max(0.0, min(1.0, pref + w * max(0.0, min(1.0, float(frac)))))


def session_progress_from_ndjson(paths: dict) -> dict:
    """Best-effort progress estimate for an existing session from its NDJSON logs.
    paths: {'copy': Path|None, 'verify': Path|None, 'resume': Path|None}.
    Returns {'fraction', 'label', 'detail'}."""
    out = {"fraction": 0.0, "label": "Waiting for the engine...", "detail": ""}
    copy_p = paths.get("copy")
    verify_p = paths.get("verify")
    resume_p = paths.get("resume")
    if resume_p and Path(resume_p).is_file():
        rt = ProgressTracker(RESUME_VERIFY_FLOW)
        try:
            with open(resume_p, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        try:
                            rt.on_event(json.loads(line))
                        except Exception:
                            pass
        except OSError:
            pass
        rs = rt.snapshot()
        out["fraction"] = rs["fraction"]
        out["label"] = "Resume verification: " + rs["label"]
        out["detail"] = describe_progress(rs)
        return out
    if verify_p and Path(verify_p).is_file():
        # `migrate --verify` runs direct-verify after a completed copy.
        vt = ProgressTracker(VERIFY_FLOW)
        try:
            with open(verify_p, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        try:
                            vt.on_event(json.loads(line))
                        except Exception:
                            pass
        except OSError:
            pass
        vs = vt.snapshot()
        out["fraction"] = 0.75 + 0.25 * vs["fraction"]
        out["label"] = "Verify: " + vs["label"]
        out["detail"] = describe_progress(vs)
        if vs["exit_code"] == 0:
            return out
    if copy_p and Path(copy_p).is_file():
        tr = ProgressTracker(RUN_FLOW)
        last_progress = None
        try:
            with open(copy_p, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        continue
                    tr.on_event(ev)
                    if ev.get("type") in ("progress", "heartbeat"):
                        last_progress = ev
        except OSError:
            pass
        snap = tr.snapshot()
        out["fraction"] = snap["fraction"]
        out["label"] = snap["label"]
        out["detail"] = describe_progress(snap)
        if tr.finished and tr.exit_code == 0 and (verify_p and Path(verify_p).is_file()):
            vt = ProgressTracker(VERIFY_FLOW)
            try:
                with open(verify_p, "r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        line = line.strip()
                        if line:
                            try:
                                vt.on_event(json.loads(line))
                            except Exception:
                                pass
            except OSError:
                pass
            vs = vt.snapshot()
            out["fraction"] = 0.75 + 0.25 * vs["fraction"]
            out["label"] = "Verify: " + vs["label"]
            out["detail"] = describe_progress(vs)
        return out
    return out


def text_progress_for(kind: str):
    if kind in ("capture-raw", "capture-decrypt", "decrypt-image"):
        return TransferTextProgress(kind)
    if kind == "prepare":
        return PrepareTextProgress()
    if kind == "audit":
        return AuditTextProgress()
    return None


# ───────────────────────────── session naming / history ─────────────────────────────

def unique_session_dir(base, prefix: str = "gui-", now: datetime | None = None) -> Path:
    """Return a new, not-yet-created session folder path under base."""
    base = Path(base)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    cand = base / f"{prefix}{stamp}"
    k = 1
    while cand.exists():
        cand = base / f"{prefix}{stamp}-{k}"
        k += 1
    return cand


def write_session_file(sess: Path, data: dict) -> bool:
    try:
        sess = Path(sess)
        tmp = sess / "session.json.tmp"
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, sess / "session.json")
        return True
    except Exception:
        return False


KIND_LABELS = {
    "all": "Format + Migrate",
    "format": "Format only",
    "migrate": "Migrate only",
    "audit": "Audit FS",
    "backup-raw": "Backup (raw)",
    "backup-decrypt": "Backup (decrypted)",
    "decrypt": "Decrypt image",
    "recover": "Recover journal",
    "resume-verification": "Resume verification",
    "status": "Journal status",
    "push-registry": "Push xRegistry",
    "selftest": "Selftest",
    "info": "List disks",
}


def _legacy_session_info(sess: Path) -> dict:
    name = sess.name
    kind = "unknown"
    if (sess / "migrate" / "copy.ndjson").exists() or (sess / "migrate").is_dir():
        kind = "all" if (sess / "prepare.log").exists() else "migrate"
    elif (sess / "preboot_audit.txt").exists():
        kind = "audit"
    else:
        for k, pref in (("backup-raw", "gui-backup"), ("format", "gui-format"), ("audit", "gui-audit")):
            if name.startswith(pref):
                kind = k
    status = "unknown"
    detail = ""
    try:
        if kind in ("all", "migrate"):
            cp = sess / "migrate" / "copy.ndjson"
            if cp.is_file():
                last = None
                with open(cp, "r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            ev = json.loads(line)
                        except Exception:
                            continue
                        if ev.get("type") == "result":
                            last = ev
                if last is not None:
                    ok = (last.get("data") or {}).get("exitCode") == 0
                    status = "ok" if ok else "failed"
                    detail = "copy result exitCode " + str((last.get("data") or {}).get("exitCode"))
            elif (sess / "migrate" / "journal").is_dir():
                status = "interrupted?"
                detail = "journal present, no copy.ndjson"
        elif kind == "audit":
            p = sess / "preboot_audit.txt"
            if p.is_file():
                txt = p.read_text(encoding="utf-8", errors="replace")
                if "PREBOOT AUDIT: PASS" in txt:
                    status = "ok"
                elif "PREBOOT AUDIT: FAIL" in txt:
                    status = "failed"
                detail = "preboot audit"
    except Exception as exc:  # pragma: no cover
        detail = str(exc)
    return {"name": name, "path": str(sess), "kind": kind, "status": status, "detail": detail,
            "started": "", "finished": "", "legacy": True}


def scan_sessions(base, limit: int = 200) -> list:
    """List GUI sessions under base, newest first. Reads session.json when present."""
    base = Path(base)
    out = []
    try:
        if not base.is_dir():
            return out
        dirs = [d for d in base.iterdir() if d.is_dir()]
    except OSError:
        return out
    for d in dirs:
        sj = d / "session.json"
        rec = None
        if sj.is_file():
            try:
                raw = json.loads(sj.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    rec = {"name": d.name, "path": str(d),
                           "kind": str(raw.get("kind") or "unknown"),
                           "status": str(raw.get("status") or "unknown"),
                           "detail": str(raw.get("summary") or raw.get("detail") or ""),
                           "started": str(raw.get("started") or ""),
                           "finished": str(raw.get("finished") or ""),
                           "title": str(raw.get("title") or ""),
                           "legacy": False,
                           "target": raw.get("target", ""), "source": raw.get("source", ""),
                           "exit_code": raw.get("exit_code")}
            except Exception:
                rec = None
        if rec is None:
            rec = _legacy_session_info(d)
        try:
            rec["mtime"] = d.stat().st_mtime
        except OSError:
            rec["mtime"] = 0.0
        out.append(rec)
    out.sort(key=lambda r: (r.get("started") or "", r.get("mtime") or 0.0), reverse=True)
    return out[:limit]


# ───────────────────────────── environment report ─────────────────────────────

def environment_report(here: Path = HERE) -> dict:
    rep = {"app_version": APP_VERSION, "python": sys.version.split()[0], "python_ok": sys.version_info >= (3, 10),
           "admin": False, "cryptography": None, "cryptography_ok": False,
           "tool_ok": False, "audit_ok": False, "cli_path": None}
    try:
        if IS_WIN:
            import ctypes
            rep["admin"] = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        rep["admin"] = False
    try:
        import cryptography
        rep["cryptography"] = getattr(cryptography, "__version__", "?")
        rep["cryptography_ok"] = True
    except Exception:
        pass
    here = Path(here)
    rep["tool_ok"] = (here / "ps3_drive_migrator.py").is_file()
    rep["audit_ok"] = (here / "preboot_audit.py").is_file()
    try:
        import ps3_drive_migrator as M
        p = M.find_cli()
        rep["cli_path"] = str(p) if p else None
    except Exception:
        rep["cli_path"] = None
    return rep
