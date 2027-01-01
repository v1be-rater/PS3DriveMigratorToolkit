# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Journaled PS3 UFS2 editor used by the Toolkit Live Browser.

The mount is read-only unless the caller explicitly opens it writable. Every
mutation snapshots all affected plaintext sectors before writing, flushes, and
verifies the result. Failures trigger a best-effort restore from that snapshot;
the journal remains available for a later manual rollback.

Deliberately narrow operations:
  * rename: same-directory rename without changing record offsets or lengths.
  * overwrite: replace a regular file using only its existing allocated blocks.
  * upload/upload-batch/upload-folder: create regular files and recursive
    directory trees through double indirection in one allocation plan and one
    journal/rollback unit. Large inputs and journals are streamed with bounded
    memory and every regular file is verified with SHA-256.
  * delete: remove one regular file or an entire directory tree in one shared
    inventory, journal, commit and rollback unit. Only validated direct,
    single- and double-indirect layouts are freed; unusual layouts are refused.

There is no symlink creation, triple-indirect allocation, directory relocation,
or indirect growth of an existing directory. Existing-directory growth is
limited to safe allocated tails, contiguous same-block fragments and new direct
blocks; unsupported layouts are refused before mutation.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import struct
import time
import uuid
from pathlib import Path

import ufs2

SECTOR = 512
MAX_UPLOAD_BYTES = (12 + ufs2.NINDIR + ufs2.NINDIR * ufs2.NINDIR) * 16384
MAX_OVERWRITE_BYTES = 64 * 1024 * 1024
_JOURNAL_CHUNK_SECTORS = 128  # 64 KiB of plaintext per journal/read-back step
_UPLOAD_FLUSH_SECTORS = 2048  # at most about 1 MiB of pending target writes
_MUTATIONS = {"rename", "overwrite", "upload", "upload-batch", "upload-folder", "delete"}


class EditError(Exception):
    pass


def _dirent_min_len(namelen: int) -> int:
    return (8 + namelen + 3) & ~3


def _valid_name(name: bytes) -> bool:
    return (bool(name) and len(name) <= 255 and name not in (b".", b"..")
            and b"\x00" not in name and b"/" not in name)


def _entry_file_frag(fs: ufs2.Ps3Ufs, dir_ino: int, file_off: int):
    """Map a directory file offset to (fragment, offset within fragment)."""
    inode = fs.get_inode(dir_ino)
    blk_idx, within_blk = divmod(file_off, fs.bsize)
    for bi, frag in fs.block_pointers(inode):
        if bi == blk_idx:
            if not frag:
                raise EditError(f"directory block {blk_idx} is a hole (ino {dir_ino})")
            return frag + within_blk // fs.fsize, within_blk % fs.fsize
    raise EditError(f"directory offset {file_off} is outside the block chain")


def _popcount(data) -> int:
    return sum(int(b).bit_count() for b in data)


def _source_id(fs: ufs2.Ps3Ufs, identity=None) -> str:
    """Stable digest used to prevent applying a journal to another source."""
    if identity is None:
        name = getattr(getattr(fs.drive, "f", None), "name", None)
        if not isinstance(name, str):
            raise EditError("physical editing requires an explicit source identity")
        path = str(Path(name).resolve())
        st = os.stat(path)
        identity = {"kind": "image", "path": path, "size": st.st_size,
                    "device": st.st_dev, "file_id": st.st_ino}
    geometry = {"userdata": fs.ud, "total_sectors": fs.total_sectors,
                "ncg": fs.ncg, "ipg": fs.ipg, "fpg": fs.fpg,
                "bsize": fs.bsize, "fsize": fs.fsize}
    payload = json.dumps({"source": identity, "geometry": geometry},
                         sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class UfsEditor:
    """Journaled editor on top of an explicitly writable :class:`Ps3Ufs`."""

    def __init__(self, fs: ufs2.Ps3Ufs, journal_dir, journal_path=None, source_identity=None):
        if not fs.writable:
            raise EditError("editor requires a writable mount; enable edit mode explicitly")
        if (fs.bsize, fs.fsize, fs.frag_per_block, fs.ipg) != (16384, 4096, 4, 36992):
            raise EditError("editor supports only the validated PS3 UFS2 geometry (16 KiB/4 KiB)")
        self.fs = fs
        self.source_id = _source_id(fs, source_identity)
        self.journal_dir = Path(journal_dir)
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = (Path(journal_path) if journal_path else
                         self.journal_dir / f"edit-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{uuid.uuid4().hex[:8]}.jsonl")
        if journal_path and not self.log_path.is_file():
            raise EditError(f"journal not found: {self.log_path}")
        if journal_path:
            for line in self.log_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get("op") in _MUTATIONS and rec.get("source_id") != self.source_id:
                    raise EditError("journal belongs to a different source or filesystem geometry")

    # ---------- journal and recovery ----------
    def _log(self, rec: dict) -> None:
        rec = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), **rec}
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def _backup_sectors(self, abs_sectors):
        return {sec: self.fs.read_sectors(sec, 1) for sec in sorted(set(int(s) for s in abs_sectors))}

    def _record_backup(self, op: str, blobs: dict, extra: dict):
        op_id = uuid.uuid4().hex
        blob_path = self.journal_dir / f"backup-{time.strftime('%Y%m%d-%H%M%S')}-{op_id[:12]}.bin"
        payload = b"".join(struct.pack(">Q", sec) + blobs[sec] for sec in sorted(blobs))
        tmp = blob_path.with_suffix(".tmp")
        with open(tmp, "xb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        if hashlib.sha256(tmp.read_bytes()).digest() != hashlib.sha256(payload).digest():
            raise EditError("journal backup verification failed before mutation")
        os.replace(tmp, blob_path)
        self._log({"op": op, "op_id": op_id, "source_id": self.source_id,
                   "backup_file": str(blob_path),
                   "backup_sha256": hashlib.sha256(payload).hexdigest(),
                   "sectors": sorted(blobs), **extra})
        return op_id, str(blob_path)

    @staticmethod
    def _normalise_sector_runs(runs):
        """Return sorted, disjoint, merged (start, count) sector runs."""
        ordered = sorted((int(start), int(count)) for start, count in runs)
        out = []
        for start, count in ordered:
            if start < 0 or count <= 0:
                raise EditError("invalid sector run in journal plan")
            if out and start <= out[-1][0] + out[-1][1]:
                end = max(out[-1][0] + out[-1][1], start + count)
                out[-1] = (out[-1][0], end - out[-1][0])
            else:
                out.append((start, count))
        return out

    @staticmethod
    def _file_sha256(path) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()

    def _record_backup_runs(self, op: str, runs, extra: dict, progress=None):
        """Stream a large snapshot without a whole-file sector dictionary."""
        runs = self._normalise_sector_runs(runs)
        sector_count = sum(count for _, count in runs)
        needed = sector_count * (8 + SECTOR) + 4096
        if shutil.disk_usage(self.journal_dir).free < needed:
            raise EditError(f"not enough journal free space: need about {needed} bytes")
        op_id = uuid.uuid4().hex
        blob_path = self.journal_dir / f"backup-{time.strftime('%Y%m%d-%H%M%S')}-{op_id[:12]}.bin"
        tmp = blob_path.with_suffix(".tmp")
        digest = hashlib.sha256()
        done = 0
        with open(tmp, "xb") as fh:
            for start, count in runs:
                for off in range(0, count, _JOURNAL_CHUNK_SECTORS):
                    sec = start + off
                    nsec = min(_JOURNAL_CHUNK_SECTORS, count - off)
                    plain = self.fs.read_sectors(sec, nsec)
                    if len(plain) != nsec * SECTOR:
                        raise EditError(f"short journal read at sector {sec}")
                    for i in range(nsec):
                        record = struct.pack(">Q", sec + i) + plain[i * SECTOR:(i + 1) * SECTOR]
                        fh.write(record)
                        digest.update(record)
                    done += nsec
                    if progress:
                        progress("backup", done, sector_count)
            fh.flush()
            os.fsync(fh.fileno())
        backup_sha256 = digest.hexdigest()
        if self._file_sha256(tmp) != backup_sha256:
            tmp.unlink(missing_ok=True)
            raise EditError("journal backup verification failed before mutation")
        os.replace(tmp, blob_path)
        self._log({"op": op, "op_id": op_id, "source_id": self.source_id,
                   "backup_file": str(blob_path), "backup_sha256": backup_sha256,
                   "sector_runs": runs, "sector_count": sector_count, **extra})
        return op_id, str(blob_path)

    def _restore_backup_runs(self, rec: dict) -> int:
        path = Path(rec["backup_file"])
        if self._file_sha256(path) != rec.get("backup_sha256"):
            raise EditError(f"journal backup hash mismatch: {path}")
        runs = self._normalise_sector_runs(rec.get("sector_runs", []))
        expected_count = sum(count for _, count in runs)
        if expected_count != rec.get("sector_count"):
            raise EditError("journal sector runs do not match its sector count")
        restored = 0
        with open(path, "rb") as fh:
            for start, count in runs:
                for sec in range(start, start + count):
                    header = fh.read(8)
                    plain = fh.read(SECTOR)
                    if len(header) != 8 or len(plain) != SECTOR or struct.unpack(">Q", header)[0] != sec:
                        raise EditError("journal sector list does not match its backup blob")
                    self.fs.queue_write(sec * SECTOR, plain)
                    restored += 1
                    if len(self.fs._writebuf) >= _JOURNAL_CHUNK_SECTORS:
                        self.fs.flush_writes()
            self.fs.flush_writes()
            if fh.read(1):
                raise EditError("journal backup contains trailing data")
        if restored != expected_count:
            raise EditError("journal backup ended before all sectors were restored")
        # Stream a complete read-back comparison; never materialize the snapshot.
        with open(path, "rb") as fh:
            for start, count in runs:
                for off in range(0, count, _JOURNAL_CHUNK_SECTORS):
                    sec = start + off
                    nsec = min(_JOURNAL_CHUNK_SECTORS, count - off)
                    expected = bytearray()
                    for i in range(nsec):
                        header = fh.read(8)
                        plain = fh.read(SECTOR)
                        if struct.unpack(">Q", header)[0] != sec + i:
                            raise EditError("journal backup order changed during rollback")
                        expected.extend(plain)
                    if self.fs.read_sectors(sec, nsec) != bytes(expected):
                        raise EditError(f"rollback verification failed at sector {sec}")
        self.fs._cg_cache.clear()
        self.fs._load_superblock()
        return restored

    def _restore_backup(self, rec: dict) -> int:
        if rec.get("source_id") != self.source_id:
            raise EditError("journal source identity mismatch; refusing to write")
        if "sector_runs" in rec:
            return self._restore_backup_runs(rec)
        path = Path(rec["backup_file"])
        payload = path.read_bytes()
        if hashlib.sha256(payload).hexdigest() != rec.get("backup_sha256"):
            raise EditError(f"journal backup hash mismatch: {path}")
        if len(payload) % (8 + SECTOR):
            raise EditError(f"invalid backup blob length: {path}")
        original = {}
        for off in range(0, len(payload), 8 + SECTOR):
            sec, = struct.unpack_from(">Q", payload, off)
            if sec in original:
                raise EditError("duplicate sector in journal backup")
            original[sec] = payload[off + 8:off + 8 + SECTOR]
        if sorted(original) != sorted(rec.get("sectors", [])):
            raise EditError("journal sector list does not match its backup blob")
        for sec, plain in original.items():
            self.fs.queue_write(sec * SECTOR, plain)
        self.fs.flush_writes()
        for sec, plain in original.items():
            if self.fs.read_sectors(sec, 1) != plain:
                raise EditError(f"rollback verification failed at sector {sec}")
        self.fs._cg_cache.clear()
        self.fs._load_superblock()
        return len(original)

    def _rollback_failed(self, op_id: str, backup_file: str):
        records = [json.loads(line) for line in self.log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        rec = next((r for r in reversed(records)
                    if r.get("op") in _MUTATIONS and r.get("op_id") == op_id), None)
        if rec is None:
            raise EditError("mutation record missing; automatic rollback cannot be validated")
        self.fs.discard_writes()
        restored = self._restore_backup(rec)
        self._log({"op": "rollback", "op_id": op_id, "source_id": self.source_id,
                   "backup_file": backup_file, "automatic": True, "sectors": restored})

    def rollback_last(self) -> int:
        """Restore the latest mutation in the selected journal, at most once."""
        if not self.log_path.is_file():
            raise EditError("no edit journal to roll back")
        records = [json.loads(line) for line in self.log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        rolled = {r.get("op_id") for r in records if r.get("op") == "rollback"}
        for rec in reversed(records):
            if rec.get("op") not in _MUTATIONS or rec.get("op_id") in rolled:
                continue
            backup = rec.get("backup_file")
            if not backup:
                continue
            restored = self._restore_backup(rec)
            self._log({"op": "rollback", "op_id": rec["op_id"], "source_id": self.source_id,
                       "backup_file": backup, "automatic": False, "sectors": restored})
            return restored
        raise EditError("no unrolled mutation remains in this journal")

    def _commit_or_restore(self, op_id: str, backup_file: str, verify, result: dict, mutate=None) -> dict:
        try:
            if mutate is not None:
                mutate()
            self.fs.flush_writes()
            self.fs._cg_cache.clear()
            self.fs._load_superblock()
            verify()
            self._log({"op": "commit", "op_id": op_id})
            return result
        except Exception as exc:
            try:
                self._rollback_failed(op_id, backup_file)
            except Exception as rollback_exc:
                raise EditError(f"edit failed ({exc}); automatic rollback ALSO failed ({rollback_exc}). "
                                f"Keep the target unchanged and use journal {self.log_path}") from exc
            raise EditError(f"edit failed and was rolled back: {exc}") from exc

    # ---------- rename ----------
    def rename(self, dir_ino: int, old_name: bytes, new_name: bytes, expected_ino=None) -> dict:
        fs = self.fs
        if (fs.get_inode(dir_ino)["mode"] & 0xF000) != 0x4000:
            raise EditError("rename parent is not a directory")
        if not _valid_name(old_name) or not _valid_name(new_name):
            raise EditError("invalid name (1-255 bytes; no slash, NUL, '.' or '..')")
        if old_name == new_name:
            return {"noop": True}
        entries, ok, bad = fs.read_dir(dir_ino)
        if not ok:
            raise EditError(f"directory is not structurally readable: {bad}")
        target = next((e for e in entries if e["name_raw"] == old_name), None)
        if target is None:
            raise EditError(f"entry not found: {old_name!r}")
        if expected_ino is not None and target["ino"] != expected_ino:
            raise EditError("directory entry changed since the listing; refusing to rename a different inode")
        if any(e["name_raw"] == new_name for e in entries):
            raise EditError(f"name already exists: {new_name!r}")
        if _dirent_min_len(len(new_name)) > target["reclen"]:
            raise EditError(f"new name needs {_dirent_min_len(len(new_name))} bytes but this entry has "
                            f"{target['reclen']}; choose a shorter name")
        frag, frag_off = _entry_file_frag(fs, dir_ino, target["block_off"])
        abs_byte = fs.frag_abs_byte(frag) + frag_off
        sec0 = fs.frag_abs_sector(frag)
        blobs = self._backup_sectors(range(sec0, sec0 + fs.fsize // SECTOR))
        op_id, backup_file = self._record_backup("rename", blobs, {"dir_ino": dir_ino,
                                                 "old": old_name.decode("latin1"), "new": new_name.decode("latin1")})
        entry = struct.pack(">IHBB", target["ino"], target["reclen"], target["dtype"], len(new_name)) + new_name
        fs.queue_write(abs_byte, entry.ljust(target["reclen"], b"\x00"))

        def verify():
            after, good, detail = fs.read_dir(dir_ino)
            hit = next((e for e in after if e["name_raw"] == new_name), None)
            if not good or hit is None or hit["ino"] != target["ino"] or any(e["name_raw"] == old_name for e in after):
                raise EditError(f"rename verification failed: {detail}")

        return self._commit_or_restore(op_id, backup_file, verify,
                                       {"renamed": True, "journal": str(self.log_path)})

    # ---------- overwrite contents in place ----------
    def overwrite_file(self, ino: int, data: bytes, expected_size=None, expected_ctime=None) -> dict:
        fs = self.fs
        if len(data) > MAX_OVERWRITE_BYTES:
            raise EditError(f"overwrite input is limited to {MAX_OVERWRITE_BYTES} bytes per operation")
        inode = fs.get_inode(ino)
        if (inode["mode"] & 0xF000) != 0x8000:
            raise EditError("overwrite supports regular files only")
        if inode["nlink"] != 1:
            raise EditError("refusing a hard-linked file (nlink must be exactly 1)")
        if expected_size is not None and inode["size"] != expected_size:
            raise EditError("file size changed since the listing; reopen the source before overwriting")
        if expected_ctime is not None and inode["ctime"] != expected_ctime:
            raise EditError("file metadata changed since the listing; reopen the source before overwriting")
        old_size = inode["size"]
        nblk_old = (old_size + fs.bsize - 1) // fs.bsize if old_size else 0
        nblk_new = (len(data) + fs.bsize - 1) // fs.bsize if data else 0
        if nblk_new > nblk_old:
            raise EditError(f"new data needs {nblk_new} blocks but the file has {nblk_old}; "
                            "the editor never grows an existing file")
        pointers = [(bi, frag) for bi, frag in fs.block_pointers(inode) if bi < nblk_new]
        if any(not frag for _, frag in pointers):
            raise EditError("existing file has sparse holes in the overwrite range; refusing to allocate")
        ino_rel = (ino // fs.ipg * fs.fpg + fs.iblkno) * fs.fsize + (ino % fs.ipg) * ufs2.INO_SIZE
        secs = {fs.ud + ino_rel // SECTOR}
        for _, frag in pointers:
            sec0 = fs.frag_abs_sector(frag)
            secs.update(range(sec0, sec0 + fs.bsize // SECTOR))
        blobs = self._backup_sectors(secs)
        op_id, backup_file = self._record_backup("overwrite", blobs,
                                                 {"ino": ino, "old_size": old_size, "new_size": len(data)})
        old_tail_frags = ((old_size % fs.bsize) + fs.fsize - 1) // fs.fsize if old_size % fs.bsize else fs.frag_per_block
        for block_index, (_, frag) in enumerate(pointers):
            start = block_index * fs.bsize
            # A short final logical block owns only its allocated fragments,
            # not the following fragments in the containing 16 KiB block.
            write_len = (old_tail_frags * fs.fsize if block_index == nblk_old - 1 else fs.bsize)
            chunk = data[start:start + write_len].ljust(write_len, b"\x00")
            fs.queue_write(fs.frag_abs_byte(frag), chunk)
        raw = bytearray(fs.read_inode_raw(ino))
        struct.pack_into(">q", raw, 0x10, len(data))
        now = int(time.time())
        struct.pack_into(">q", raw, 0x28, now)  # mtime
        struct.pack_into(">q", raw, 0x30, now)  # ctime
        fs.write_inode_raw(ino, bytes(raw))

        def verify():
            if fs.read_file(ino) != data:
                raise EditError("overwrite read-back differs from the input")

        return self._commit_or_restore(op_id, backup_file, verify,
                                       {"overwritten": True, "ino": ino, "old_size": old_size,
                                        "new_size": len(data), "journal": str(self.log_path)})

    # ---------- streamed upload ----------
    @staticmethod
    def _take_aligned_runs(fs, free_maps: dict, nblocks: int, tail_frags: int = 0):
        """Reserve full 16 KiB blocks plus an optional fragment tail globally."""
        runs = []
        remaining = nblocks
        for cg in range(fs.ncg):
            if not remaining and not tail_frags:
                return runs
            h = fs.cg_header(cg)
            if cg not in free_maps:
                free_maps[cg] = bytearray(h["raw"][h["freeoff"]:h["freeoff"] + (h["ndblk"] + 7) // 8])
            fbits = free_maps[cg]
            limit = h["ndblk"] - (h["ndblk"] % fs.frag_per_block)
            if remaining:
                for local in range(0, limit, fs.frag_per_block):
                    if not remaining:
                        break
                    if any(not ((fbits[(local + j) >> 3] >> ((local + j) & 7)) & 1)
                           for j in range(fs.frag_per_block)):
                        continue
                    for j in range(fs.frag_per_block):
                        fbits[(local + j) >> 3] &= ~(1 << ((local + j) & 7))
                    runs.append([cg * fs.fpg + local + j for j in range(fs.frag_per_block)])
                    remaining -= 1
            if not remaining and tail_frags:
                # Preserve the original small-uploader's ability to place a short
                # final block in free fragments within an aligned 16 KiB block.
                for local in range(0, limit - tail_frags + 1):
                    if all((fbits[(local + j) >> 3] >> ((local + j) & 7)) & 1
                           for j in range(tail_frags)):
                        for j in range(tail_frags):
                            fbits[(local + j) >> 3] &= ~(1 << ((local + j) & 7))
                        runs.append([cg * fs.fpg + local + j for j in range(tail_frags)])
                        tail_frags = 0
                        break
        if remaining or tail_frags:
            raise EditError("not enough aligned free blocks for the complete upload plan")
        return runs

    @staticmethod
    def _rebuild_cg_counts(fs, hdr: bytearray, h: dict):
        ndblk = h["ndblk"]
        iused = hdr[h["iusedoff"]:h["iusedoff"] + (fs.ipg + 7) // 8]
        fbits = hdr[h["freeoff"]:h["freeoff"] + (ndblk + 7) // 8]
        ni_free = fs.ipg - _popcount(iused)
        nb = nf = 0
        frsum = [0] * fs.frag_per_block
        for b0 in range(0, ndblk, fs.frag_per_block):
            count = min(fs.frag_per_block, ndblk - b0)
            free = [bool((fbits[(b0 + j) >> 3] >> ((b0 + j) & 7)) & 1) for j in range(count)]
            if count == fs.frag_per_block and all(free):
                nb += 1
                continue
            nf += sum(free)
            run = 0
            for value in free + [False]:
                if value:
                    run += 1
                else:
                    if 0 < run < fs.frag_per_block:
                        frsum[run] += 1
                    run = 0
        ndir = struct.unpack_from(">i", hdr, 0x18)[0]
        struct.pack_into(">iiii", hdr, 0x18, ndir, nb, ni_free, nf)
        for k in range(1, fs.frag_per_block):
            struct.pack_into(">i", hdr, 0x34 + k * 4, frsum[k])
        if h["clusteroff"] and h["nclusterblks"]:
            cloff, csumoff, ncl = h["clusteroff"], h["clustersumoff"], h["nclusterblks"]
            cbits = bytearray((ncl + 7) // 8)
            for b0 in range(ncl):
                lo = b0 * fs.frag_per_block
                if lo + fs.frag_per_block <= ndblk and all(
                        (fbits[(lo + j) >> 3] >> ((lo + j) & 7)) & 1 for j in range(fs.frag_per_block)):
                    cbits[b0 >> 3] |= 1 << (b0 & 7)
            hdr[cloff:cloff + len(cbits)] = cbits
            csum = [0] * (fs.contigsum + 1)
            run = 0
            for b0 in range(ncl + 1):
                value = b0 < ncl and bool((cbits[b0 >> 3] >> (b0 & 7)) & 1)
                if value:
                    run += 1
                elif run:
                    csum[min(run, fs.contigsum)] += 1
                    run = 0
            for k in range(1, fs.contigsum + 1):
                struct.pack_into(">i", hdr, csumoff + 4 * k, csum[k])
        return nb, ni_free, nf

    def upload(self, dir_ino: int, name: bytes, data: bytes, mode: int = 0o100644) -> dict:
        """Compatibility wrapper for existing callers with in-memory inputs."""
        return self.upload_stream(dir_ino, name, io.BytesIO(data), len(data),
                                  hashlib.sha256(data).hexdigest(), mode=mode)

    @staticmethod
    def _find_free_inodes(fs, count: int):
        found = []
        for cg in range(fs.ncg):
            h = fs.cg_header(cg)
            iused = h["raw"][h["iusedoff"]:h["iusedoff"] + (fs.ipg + 7) // 8]
            for idx in range(3 if cg == 0 else 0, min(fs.ipg, h["initediblk"])):
                if not ((iused[idx >> 3] >> (idx & 7)) & 1):
                    found.append((cg, idx))
                    if len(found) == count:
                        return found
        raise EditError(f"operation needs {count} initialized free inodes")

    @staticmethod
    def _layout_counts(fs, size: int):
        nfull, tail_bytes = divmod(size, fs.bsize)
        tail_frags = (tail_bytes + fs.fsize - 1) // fs.fsize if tail_bytes else 0
        nblocks = nfull + bool(tail_frags)
        if nblocks > 12 + ufs2.NINDIR + ufs2.NINDIR * ufs2.NINDIR:
            raise EditError("a new file or directory exceeds the double-indirect block layout")
        single_count = int(nblocks > 12)
        double_count = int(nblocks > 12 + ufs2.NINDIR)
        second_count = ((nblocks - 12 - ufs2.NINDIR + ufs2.NINDIR - 1) // ufs2.NINDIR
                        if double_count else 0)
        return nfull, tail_frags, nblocks, single_count + double_count + second_count

    @staticmethod
    def _pack_dir_records(records, logical_size: int, fragment_size: int):
        """Pack records into one fragment; the final record owns all slack."""
        if not records or logical_size > fragment_size:
            raise EditError("internal directory layout error")
        out = bytearray(fragment_size)
        off = 0
        for pos, (ino, dtype, name) in enumerate(records):
            minimum = _dirent_min_len(len(name))
            reclen = logical_size - off if pos == len(records) - 1 else minimum
            if reclen < minimum or off + reclen > logical_size:
                raise EditError("directory entries do not fit their planned fragment")
            struct.pack_into(">IHBB", out, off, ino, reclen, dtype, len(name))
            out[off + 8:off + 8 + len(name)] = name
            off += reclen
        if off != logical_size:
            raise EditError("internal directory record size mismatch")
        return bytes(out)

    def _new_directory_payload(self, node):
        records = [(node["ino"], 4, b"."), (node["parent_ino"], 4, b"..")]
        records.extend((child["ino"], 4 if child["kind"] == "directory" else 8,
                        child["name"]) for child in node["children"])
        units = []
        current = []
        used = 0
        for record in records:
            need = _dirent_min_len(len(record[2]))
            if used + need > self.fs.fsize:
                units.append(self._pack_dir_records(current, self.fs.fsize, self.fs.fsize))
                current, used = [], 0
            current.append(record)
            used += need
        units.append(self._pack_dir_records(current, self.fs.fsize, self.fs.fsize))
        return b"".join(units)

    @staticmethod
    def _source_context(source):
        """Return (file, close); callables let large trees avoid open-file limits."""
        return (source(), True) if callable(source) else (source, False)

    def _reserve_specific_frags(self, fs, free_maps, frags):
        runs = []
        for frag in frags:
            cg, local = divmod(frag, fs.fpg)
            h = fs.cg_header(cg)
            if local >= h["ndblk"]:
                raise EditError("directory growth points outside its cylinder group")
            if cg not in free_maps:
                free_maps[cg] = bytearray(h["raw"][h["freeoff"]:h["freeoff"] + (h["ndblk"] + 7) // 8])
            fbits = free_maps[cg]
            if not ((fbits[local >> 3] >> (local & 7)) & 1):
                raise EditError("directory growth requires noncontiguous or allocated fragments; relocation is unsupported")
            fbits[local >> 3] &= ~(1 << (local & 7))
            runs.append([frag])
        return runs

    def _plan_existing_parent(self, dir_ino: int, top_nodes, free_maps, entries):
        """Plan one shared parent insertion, with deliberately constrained growth."""
        fs = self.fs
        dinode = fs.get_inode(dir_ino)
        if (dinode["mode"] & 0xF000) != 0x4000:
            raise EditError("target is not a directory")
        if dinode["size"] <= 0 or dinode["ib"][0] or dinode["ib"][1] or dinode["ib"][2]:
            raise EditError("existing-parent growth supports direct, non-indirect directory blocks only")
        old_pointers = list(fs.block_pointers(dinode))
        old_nblocks = len(old_pointers)
        if not old_nblocks or old_nblocks > 12 or any(not frag for _, frag in old_pointers):
            raise EditError("existing parent has an unsupported sparse directory layout")
        last_start = (dinode["size"] - 1) // fs.fsize * fs.fsize
        lfrag, loff = _entry_file_frag(fs, dir_ino, last_start)
        if loff:
            raise EditError("internal directory fragment mapping error")
        old_records = [(e["ino"], e["dtype"], e["name_raw"]) for e in entries
                       if last_start <= e["block_off"] < last_start + fs.fsize]
        new_records = [(node["ino"], 4 if node["kind"] == "directory" else 8,
                        node["name"]) for node in top_nodes]
        old_logical = dinode["size"] - last_start
        needed = sum(_dirent_min_len(len(name)) for _, _, name in old_records + new_records)
        writes = []
        added_runs = []
        new_direct = []
        if needed <= fs.fsize:
            logical = max(old_logical, needed)
            writes.append((lfrag, self._pack_dir_records(old_records + new_records,
                                                         logical, fs.fsize)))
            new_size = last_start + logical
        else:
            # Finish the old fragment, then append complete new fragments. Never
            # relocate an old block or skip a noncontiguous same-block tail.
            writes.append((lfrag, self._pack_dir_records(old_records, fs.fsize, fs.fsize)))
            pending = list(new_records)
            units = []
            while pending:
                current = []
                used = 0
                while pending and used + _dirent_min_len(len(pending[0][2])) <= fs.fsize:
                    record = pending.pop(0)
                    current.append(record)
                    used += _dirent_min_len(len(record[2]))
                if not current:
                    raise EditError("a directory name does not fit a directory fragment")
                units.append(self._pack_dir_records(current, fs.fsize, fs.fsize))
            _, last_block_frag = old_pointers[-1]
            tail_offset = lfrag - last_block_frag
            same_block = min(len(units), fs.frag_per_block - tail_offset - 1)
            if same_block:
                added_runs.extend(self._reserve_specific_frags(
                    fs, free_maps, [lfrag + i for i in range(1, same_block + 1)]))
            if same_block < fs.frag_per_block - tail_offset - 1 and len(units) > same_block:
                raise EditError("existing directory tail is noncontiguous; safe growth requires relocation")
            remaining = len(units) - same_block
            if remaining:
                if tail_offset + same_block != fs.frag_per_block - 1:
                    raise EditError("existing directory has an unsupported noncontiguous tail")
                nfull, tail_frags, _, _ = self._layout_counts(fs, remaining * fs.fsize)
                added_runs.extend(self._take_aligned_runs(fs, free_maps, nfull, tail_frags))
            flat = [frag for run in added_runs for frag in run]
            if len(flat) != len(units):
                raise EditError("internal directory-growth allocation mismatch")
            for frag, payload in zip(flat, units):
                writes.append((frag, payload))
            new_size = last_start + fs.fsize + len(units) * fs.fsize
            # Runs after the contiguous old-block tail each start a new logical
            # block, including a short final block's fragment run.
            for run in added_runs[same_block:]:
                new_direct.append(run[0])
            if old_nblocks + len(new_direct) > 12:
                raise EditError("directory growth would require a new indirect block; refusing relocation/indirect growth")
        added_frags = sum(len(run) for run in added_runs)
        return {"dinode": dinode, "raw": bytearray(fs.read_inode_raw(dir_ino)),
                "old_pointers": old_pointers, "new_direct": new_direct,
                "writes": writes, "new_size": new_size, "added_frags": added_frags,
                "allocated_frags": [frag for run in added_runs for frag in run]}

    def _allocate_node(self, node, free_maps):
        fs = self.fs
        nfull, tail_frags, nblocks, indirect_count = self._layout_counts(fs, node["size"])
        node["data_runs"] = self._take_aligned_runs(fs, free_maps, nfull, tail_frags)
        node["indirect_runs"] = self._take_aligned_runs(fs, free_maps, indirect_count)
        if len(node["data_runs"]) != nblocks or len(node["indirect_runs"]) != indirect_count:
            raise EditError("internal allocation preflight did not satisfy the shared plan")
        node["data_frags"] = nfull * fs.frag_per_block + tail_frags
        node["required_frags"] = node["data_frags"] + indirect_count * fs.frag_per_block
        single = int(nblocks > 12)
        double = int(nblocks > 12 + ufs2.NINDIR)
        node["single_run"] = node["indirect_runs"][0] if single else None
        node["double_run"] = node["indirect_runs"][single] if double else None
        node["second_runs"] = node["indirect_runs"][single + double:]

    def _write_node_pointers(self, node):
        fs = self.fs
        data_runs = node["data_runs"]
        if node["single_run"] is not None:
            ptr_block = bytearray(fs.bsize)
            for i, run in enumerate(data_runs[12:12 + ufs2.NINDIR]):
                struct.pack_into(">Q", ptr_block, i * 8, run[0])
            fs.queue_write(fs.frag_abs_byte(node["single_run"][0]), bytes(ptr_block))
        if node["double_run"] is not None:
            root = bytearray(fs.bsize)
            double_data = data_runs[12 + ufs2.NINDIR:]
            for i, run in enumerate(node["second_runs"]):
                struct.pack_into(">Q", root, i * 8, run[0])
                ptr_block = bytearray(fs.bsize)
                for j, data_run in enumerate(double_data[i * ufs2.NINDIR:(i + 1) * ufs2.NINDIR]):
                    struct.pack_into(">Q", ptr_block, j * 8, data_run[0])
                fs.queue_write(fs.frag_abs_byte(run[0]), bytes(ptr_block))
            fs.queue_write(fs.frag_abs_byte(node["double_run"][0]), bytes(root))

    def _write_new_inode(self, node, now):
        fs = self.fs
        raw = bytearray(ufs2.INO_SIZE)
        struct.pack_into(">Hh", raw, 0, node["mode"], node["nlink"])
        struct.pack_into(">I", raw, 0x0C, fs.bsize)
        struct.pack_into(">q", raw, 0x10, node["size"])
        struct.pack_into(">q", raw, 0x18, node["required_frags"] * 8)
        for off in (0x20, 0x28, 0x30, 0x38):
            struct.pack_into(">q", raw, off, now)
        for i, run in enumerate(node["data_runs"][:12]):
            struct.pack_into(">Q", raw, 0x70 + i * 8, run[0])
        if node["single_run"] is not None:
            struct.pack_into(">Q", raw, 0xD0, node["single_run"][0])
        if node["double_run"] is not None:
            struct.pack_into(">Q", raw, 0xD8, node["double_run"][0])
        fs.write_inode_raw(node["ino"], bytes(raw))

    def _upload_nodes(self, dir_ino: int, top_nodes, all_nodes, operation: str, progress=None) -> dict:
        """Execute one allocation plan, journal, commit and rollback unit."""
        fs = self.fs
        if not top_nodes or len({node["name"] for node in top_nodes}) != len(top_nodes):
            raise EditError("upload requires nonempty, distinct new top-level names")
        files = [node for node in all_nodes if node["kind"] == "file"]
        directories = [node for node in all_nodes if node["kind"] == "directory"]
        total_bytes = sum(node["size"] for node in files)
        for node in all_nodes:
            if not _valid_name(node["name"]):
                raise EditError(f"invalid new name: {node['name']!r}")
            if node["size"] < 0 or node["size"] > MAX_UPLOAD_BYTES:
                raise EditError(f"upload size must be 0-{MAX_UPLOAD_BYTES} bytes per file/directory")
            if node["kind"] == "file":
                digest = node["sha256"]
                if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                    raise EditError("every uploaded file requires a full lowercase SHA-256")
                if ((operation != "upload" and node["mode"] != 0o100644)
                        or (node["mode"] & 0xF000) != 0x8000 or (node["mode"] & ~0o100777)):
                    raise EditError("upload files support regular-file permission bits only")
            elif node["mode"] != 0o40755:
                raise EditError("new directories use fixed safe mode 040755")
        entries, ok, bad = fs.read_dir(dir_ino)
        if not ok:
            raise EditError(f"directory is not structurally readable: {bad}")
        collisions = {e["name_raw"] for e in entries} & {node["name"] for node in top_nodes}
        if collisions:
            raise EditError(f"name already exists: {sorted(collisions)[0]!r}")

        required_frags = 0
        # Inodes are assigned before directory bytes and parent insertion are built.
        for (cg, idx), node in zip(self._find_free_inodes(fs, len(all_nodes)), all_nodes):
            node["inode_cg"], node["inode_idx"] = cg, idx
            node["ino"] = cg * fs.ipg + idx
        for node in all_nodes:
            if node["parent"] is None:
                node["parent_ino"] = dir_ino
            else:
                node["parent_ino"] = node["parent"]["ino"]
        for node in directories:
            node["payload"] = self._new_directory_payload(node)
            node["size"] = len(node["payload"])
            node["nlink"] = 2 + sum(child["kind"] == "directory" for child in node["children"])
        free_maps = {}
        for node in all_nodes:
            self._allocate_node(node, free_maps)
            required_frags += node["required_frags"]
        parent = self._plan_existing_parent(dir_ino, top_nodes, free_maps, entries)
        required_frags += parent["added_frags"]
        if fs.cstotal[2] < len(all_nodes):
            raise EditError(f"operation needs {len(all_nodes)} free inodes")
        free_by_cg = []
        for cg in range(fs.ncg):
            h = fs.cg_header(cg)
            free_by_cg.append(h["nbfree"] * fs.frag_per_block + h["nffree"])
        if sum(free_by_cg) < required_frags:
            raise EditError(f"operation needs {required_frags} free fragments plus {len(all_nodes)} inodes")
        if sum(free_by_cg) != fs.cstotal[1] * fs.frag_per_block + fs.cstotal[3]:
            raise EditError("filesystem free-space summaries are inconsistent; upload refused")

        sector_runs = [(fs.ud + 128, 16)]
        touched_cgs = set()
        parent_cg, parent_idx = divmod(dir_ino, fs.ipg)
        irel = (parent_cg * fs.fpg + fs.iblkno) * fs.fsize + parent_idx * ufs2.INO_SIZE
        sector_runs.append((fs.ud + irel // SECTOR, 1))
        for frag, _ in parent["writes"]:
            sector_runs.append((fs.frag_abs_sector(frag), fs.fsize // SECTOR))
        for node in all_nodes:
            cg, idx = node["inode_cg"], node["inode_idx"]
            touched_cgs.add(cg)
            irel = (cg * fs.fpg + fs.iblkno) * fs.fsize + idx * ufs2.INO_SIZE
            sector_runs.append((fs.ud + irel // SECTOR, 1))
            for run in node["data_runs"] + node["indirect_runs"]:
                touched_cgs.add(run[0] // fs.fpg)
                sector_runs.append((fs.frag_abs_sector(run[0]), len(run) * fs.fsize // SECTOR))
        for run_frag, _ in parent["writes"]:
            touched_cgs.add(run_frag // fs.fpg)
        touched_cgs.add(parent_cg)
        for cg in sorted(touched_cgs):
            sector_runs.append((fs.frag_abs_sector(cg * fs.fpg + fs.cblkno), fs.cgsize // SECTOR))
            cs_byte = fs.ud * SECTOR + fs.csaddr * fs.fsize + cg * 16
            sector_runs.append((cs_byte // SECTOR, 1))

        # The journal can take arbitrarily long. Snapshot every input to the
        # allocation plan so it can be revalidated before the first target write.
        old_totals = fs.cstotal
        geometry_signature = (fs.ncg, fs.ipg, fs.fpg, fs.bsize, fs.fsize,
                              fs.frag_per_block, fs.sblkno, fs.cblkno, fs.iblkno,
                              fs.dblkno, fs.cssize, fs.cgsize, fs.fs_size,
                              fs.fs_dsize, fs.csaddr)
        parent_signature = [(e["block_off"], e["ino"], e["dtype"], e["name_raw"])
                            for e in entries]
        target_names = {node["name"] for node in top_nodes}
        parent_frag_before = fs.read_frags(parent["writes"][0][0], fs.fsize)
        planned_inodes = [(node["inode_cg"], node["inode_idx"], node["path"])
                          for node in all_nodes]
        planned_frag_runs = [(run, node["path"]) for node in all_nodes
                             for run in node["data_runs"] + node["indirect_runs"]]
        planned_frag_runs.extend(([frag], "<parent directory growth>")
                                 for frag in parent["allocated_frags"])
        old_cg_hashes = {}
        old_cs_hashes = {}
        for cg in touched_cgs:
            old_cg_hashes[cg] = hashlib.sha256(fs.cg_header(cg)["raw"]).digest()
            cs_byte = fs.ud * SECTOR + fs.csaddr * fs.fsize + cg * 16
            old_cs_hashes[cg] = hashlib.sha256(fs.read_bytes_at(cs_byte, 16)).digest()

        file_journal = [{"path": node["path"], "ino": node["ino"], "size": node["size"],
                         "sha256": node["sha256"]} for node in files]
        extra = {"dir_ino": dir_ino, "files": file_journal, "directories": len(directories)}
        if operation == "upload" and len(files) == 1:
            node = files[0]
            extra.update({"name": node["name"].decode("latin1"), "ino": node["ino"],
                          "size": node["size"], "sha256": node["sha256"]})
        op_id, backup_file = self._record_backup_runs(
            operation, sector_runs, extra, progress=progress)

        def revalidate_before_mutation():
            # Never roll back a concurrent writer's newer state: this check is
            # deliberately outside _commit_or_restore and before mutate().
            fs._cg_cache.clear()
            fs._load_superblock()
            current_geometry = (fs.ncg, fs.ipg, fs.fpg, fs.bsize, fs.fsize,
                                fs.frag_per_block, fs.sblkno, fs.cblkno, fs.iblkno,
                                fs.dblkno, fs.cssize, fs.cgsize, fs.fs_size,
                                fs.fs_dsize, fs.csaddr)
            if current_geometry != geometry_signature or fs.cstotal != old_totals:
                raise EditError("filesystem geometry or allocation totals changed while journaling upload")
            if fs.read_inode_raw(dir_ino) != parent["raw"]:
                raise EditError("upload parent inode changed while journaling")
            current_entries, ok, bad = fs.read_dir(dir_ino)
            current_signature = [(e["block_off"], e["ino"], e["dtype"], e["name_raw"])
                                 for e in current_entries]
            if (not ok or current_signature != parent_signature
                    or any(e["name_raw"] in target_names for e in current_entries)):
                raise EditError(f"upload parent directory or raw target name changed while journaling: {bad}")
            if fs.read_frags(parent["writes"][0][0], fs.fsize) != parent_frag_before:
                raise EditError("upload parent directory bytes changed while journaling")
            for cg in touched_cgs:
                if hashlib.sha256(fs.cg_header(cg)["raw"]).digest() != old_cg_hashes[cg]:
                    raise EditError(f"cylinder-group {cg} changed while journaling upload")
                cs_byte = fs.ud * SECTOR + fs.csaddr * fs.fsize + cg * 16
                if hashlib.sha256(fs.read_bytes_at(cs_byte, 16)).digest() != old_cs_hashes[cg]:
                    raise EditError(f"cylinder-group summary {cg} changed while journaling upload")
            for cg, idx, path in planned_inodes:
                if fs.inode_used(cg, idx):
                    raise EditError(f"planned free inode was allocated while journaling: {path}")
            for run, path in planned_frag_runs:
                for frag in run:
                    if fs.frag_is_free(frag) is not True:
                        raise EditError(f"planned free data/indirect fragment {frag} was allocated "
                                        f"while journaling: {path}")

        cg_updates = {}
        cs_updates = {}
        new_totals = None
        write_done = 0
        verify_done = 0

        def flush_if_full():
            if len(fs._writebuf) >= _UPLOAD_FLUSH_SECTORS:
                fs.flush_writes()

        def mutate():
            nonlocal write_done, new_totals
            for node in all_nodes:
                if node["kind"] == "file":
                    source, close_source = self._source_context(node["source"])
                    source_digest = hashlib.sha256()
                    source_offset = 0
                    try:
                        for run in node["data_runs"]:
                            run_bytes = len(run) * fs.fsize
                            wanted = min(run_bytes, node["size"] - source_offset)
                            parts = bytearray()
                            while len(parts) < wanted:
                                chunk = source.read(wanted - len(parts))
                                if not chunk:
                                    break
                                parts.extend(chunk)
                            if len(parts) != wanted:
                                raise EditError(f"input ended before its expected size: {node['path']}")
                            chunk = bytes(parts)
                            source_digest.update(chunk)
                            source_offset += wanted
                            write_done += wanted
                            fs.queue_write(fs.frag_abs_byte(run[0]), chunk.ljust(run_bytes, b"\x00"))
                            flush_if_full()
                            if progress:
                                progress("write", write_done, total_bytes)
                        if source_offset != node["size"] or source.read(1):
                            raise EditError(f"input size changed while it was being read: {node['path']}")
                        if source_digest.hexdigest() != node["sha256"]:
                            raise EditError(f"input SHA-256 changed after preflight: {node['path']}")
                    finally:
                        if close_source:
                            source.close()
                else:
                    offset = 0
                    for run in node["data_runs"]:
                        run_bytes = len(run) * fs.fsize
                        fs.queue_write(fs.frag_abs_byte(run[0]), node["payload"][offset:offset + run_bytes])
                        offset += run_bytes
                        flush_if_full()
                self._write_node_pointers(node)
                self._write_new_inode(node, int(time.time()))
                flush_if_full()

            for frag, payload in parent["writes"]:
                fs.queue_write(fs.frag_abs_byte(frag), payload)
            raw = parent["raw"]
            struct.pack_into(">q", raw, 0x10, parent["new_size"])
            struct.pack_into(">q", raw, 0x18,
                             parent["dinode"]["blocks512"] + parent["added_frags"] * 8)
            if any(node["kind"] == "directory" for node in top_nodes):
                struct.pack_into(">h", raw, 0x02,
                                 parent["dinode"]["nlink"] + sum(node["kind"] == "directory" for node in top_nodes))
            now = int(time.time())
            struct.pack_into(">q", raw, 0x28, now)
            struct.pack_into(">q", raw, 0x30, now)
            for i, frag in enumerate(parent["new_direct"]):
                struct.pack_into(">Q", raw, 0x70 + (len(parent["old_pointers"]) + i) * 8, frag)
            fs.write_inode_raw(dir_ino, bytes(raw))

            totals = [old_totals[0] + len(directories), old_totals[1],
                      old_totals[2] - len(all_nodes), old_totals[3]]
            new_by_cg = {}
            for node in all_nodes:
                new_by_cg.setdefault(node["inode_cg"], []).append(node["inode_idx"])
            new_dirs_by_cg = {}
            for node in directories:
                new_dirs_by_cg[node["inode_cg"]] = new_dirs_by_cg.get(node["inode_cg"], 0) + 1
            for cg in sorted(touched_cgs):
                h = fs.cg_header(cg)
                hdr = bytearray(h["raw"])
                if cg in free_maps:
                    hdr[h["freeoff"]:h["freeoff"] + len(free_maps[cg])] = free_maps[cg]
                for idx in new_by_cg.get(cg, []):
                    hdr[h["iusedoff"] + (idx >> 3)] |= 1 << (idx & 7)
                new_ndir = h["ndir"] + new_dirs_by_cg.get(cg, 0)
                struct.pack_into(">i", hdr, 0x18, new_ndir)
                nb, ni_free, nf = self._rebuild_cg_counts(fs, hdr, h)
                totals[1] += nb - h["nbfree"]
                totals[3] += nf - h["nffree"]
                cg_updates[cg] = bytes(hdr)
                cs_updates[cg] = struct.pack(">iiii", new_ndir, nb, ni_free, nf)
                fs.queue_write(fs.frag_abs_byte(cg * fs.fpg + fs.cblkno), cg_updates[cg])
                cs_byte = fs.ud * SECTOR + fs.csaddr * fs.fsize + cg * 16
                fs.queue_write(cs_byte, cs_updates[cg])
            new_totals = tuple(totals)
            sb = bytearray(fs._sb_raw)
            struct.pack_into(">qqqq", sb, 0x3F0, *new_totals)
            fs.queue_write((fs.ud + 128) * SECTOR, bytes(sb[:8192]))

        def verify():
            nonlocal verify_done
            after, good, detail = fs.read_dir(dir_ino)
            if not good:
                raise EditError(f"uploaded parent directory did not verify: {detail}")
            for node in top_nodes:
                dtype = 4 if node["kind"] == "directory" else 8
                if not any(e["ino"] == node["ino"] and e["name_raw"] == node["name"]
                           and e["dtype"] == dtype for e in after):
                    raise EditError(f"uploaded directory entry did not verify: {node['path']}")
            parent_inode = fs.get_inode(dir_ino)
            expected_parent_ptrs = parent["old_pointers"] + [
                (len(parent["old_pointers"]) + i, frag)
                for i, frag in enumerate(parent["new_direct"])]
            if list(fs.block_pointers(parent_inode)) != expected_parent_ptrs:
                raise EditError("grown parent directory block map did not verify")
            if (parent_inode["size"] != parent["new_size"] or
                    parent_inode["blocks512"] != parent["dinode"]["blocks512"] + parent["added_frags"] * 8):
                raise EditError("grown parent directory metadata did not verify")
            for frag, expected in parent["writes"]:
                if fs.read_frags(frag, fs.fsize) != expected:
                    raise EditError("parent directory bytes did not verify")
            for node in all_nodes:
                inode = fs.get_inode(node["ino"])
                if (inode["mode"] != node["mode"] or inode["nlink"] != node["nlink"]
                        or inode["size"] != node["size"]
                        or inode["blocks512"] != node["required_frags"] * 8):
                    raise EditError(f"uploaded inode metadata did not verify: {node['path']}")
                expected_pointers = [(i, run[0]) for i, run in enumerate(node["data_runs"])]
                if list(fs.block_pointers(inode)) != expected_pointers:
                    raise EditError(f"uploaded direct/indirect block map did not verify: {node['path']}")
                expected_indirect = (([node["single_run"][0]] if node["single_run"] is not None else [])
                                     + ([node["double_run"][0]] if node["double_run"] is not None else [])
                                     + [run[0] for run in node["second_runs"]])
                if fs.indirect_blocks(inode) != expected_indirect or inode["ib"][2]:
                    raise EditError(f"uploaded indirect-block hierarchy did not verify: {node['path']}")
                if node["kind"] == "directory":
                    if fs.read_file(node["ino"]) != node["payload"]:
                        raise EditError(f"new directory bytes did not verify: {node['path']}")
                    dir_entries, dir_ok, dir_bad = fs.read_dir(node["ino"])
                    expected = {(child["name_raw"] if "name_raw" in child else child["name"],
                                 child["ino"]) for child in node["children"]}
                    actual = {(e["name_raw"], e["ino"]) for e in dir_entries
                              if e["name_raw"] not in (b".", b"..")}
                    dots = {(e["name_raw"], e["ino"], e["dtype"]) for e in dir_entries
                            if e["name_raw"] in (b".", b"..")}
                    if (not dir_ok or actual != expected or dots != {
                            (b".", node["ino"], 4), (b"..", node["parent_ino"], 4)}):
                        raise EditError(f"new directory links/entries did not verify: {dir_bad or node['path']}")
                else:
                    target_digest = hashlib.sha256()
                    verified = 0
                    for run in node["data_runs"]:
                        block = fs.read_frags(run[0], len(run) * fs.fsize)
                        wanted = min(len(block), node["size"] - verified)
                        target_digest.update(block[:wanted])
                        verified += wanted
                        verify_done += wanted
                        if progress:
                            progress("verify", verify_done, total_bytes)
                    if verified != node["size"] or target_digest.hexdigest() != node["sha256"]:
                        raise EditError(f"uploaded full-file SHA-256 did not verify: {node['path']}")
            for cg, expected in cg_updates.items():
                if fs.cg_header(cg)["raw"] != expected:
                    raise EditError(f"cylinder-group {cg} metadata did not verify")
                cs_byte = fs.ud * SECTOR + fs.csaddr * fs.fsize + cg * 16
                if fs.read_bytes_at(cs_byte, 16) != cs_updates[cg]:
                    raise EditError(f"cylinder-group {cg} summary did not verify")
            if fs.cstotal != new_totals:
                raise EditError("superblock allocation totals did not verify")

        file_results = [{"path": node["path"], "ino": node["ino"], "size": node["size"],
                         "frags": node["data_frags"],
                         "indirect_frags": len(node["indirect_runs"]) * fs.frag_per_block,
                         "sha256": node["sha256"]} for node in files]
        result = {"uploaded": True, "files": file_results, "journal": str(self.log_path)}
        if operation == "upload-folder":
            result["directories"] = len(directories)
            result["directory_details"] = [{"path": node["path"], "ino": node["ino"],
                                            "nlink": node["nlink"]} for node in directories]
        revalidate_before_mutation()
        committed = self._commit_or_restore(op_id, backup_file, verify, result, mutate=mutate)
        if operation == "upload":
            committed.update(file_results[0])
        return committed

    def upload_stream(self, dir_ino: int, name: bytes, source, size: int,
                      source_sha256: str, mode: int = 0o100644, progress=None) -> dict:
        """Create one file through the shared atomic multi-file engine."""
        node = {"kind": "file", "name": name, "path": name.decode("latin1"),
                "source": source, "size": int(size), "sha256": source_sha256,
                "mode": mode, "nlink": 1, "parent": None, "children": []}
        return self._upload_nodes(dir_ino, [node], [node], "upload", progress)

    def upload_batch(self, dir_ino: int, files, progress=None) -> dict:
        """Atomically upload regular-file dictionaries with name/source/size/sha256."""
        nodes = []
        seen_paths = set()
        for spec in files:
            name = spec["name"]
            path = name.decode("latin1")
            if path in seen_paths:
                raise EditError(f"duplicate new name: {name!r}")
            seen_paths.add(path)
            nodes.append({"kind": "file", "name": name, "path": path,
                          "source": spec["source"], "size": int(spec["size"]),
                          "sha256": spec["sha256"], "mode": 0o100644,
                          "nlink": 1, "parent": None, "children": []})
        return self._upload_nodes(dir_ino, nodes, nodes, "upload-batch", progress)

    def upload_folder(self, dir_ino: int, name: bytes, tree: dict, progress=None) -> dict:
        """Atomically import a pre-scanned host directory tree as one new directory."""
        all_nodes = []

        def make_dir(spec, node_name, parent, path):
            node = {"kind": "directory", "name": node_name, "path": path,
                    "mode": 0o40755, "nlink": 2, "parent": parent,
                    "children": [], "size": 0}
            all_nodes.append(node)
            for file_spec in spec.get("files", []):
                child_name = file_spec["name"]
                child_path = path + "/" + child_name.decode("latin1")
                child = {"kind": "file", "name": child_name, "path": child_path,
                         "source": file_spec["source"], "size": int(file_spec["size"]),
                         "sha256": file_spec["sha256"], "mode": 0o100644,
                         "nlink": 1, "parent": node, "children": []}
                node["children"].append(child)
                all_nodes.append(child)
            for dir_spec in spec.get("dirs", []):
                child_name = dir_spec["name"]
                child = make_dir(dir_spec, child_name, node,
                                 path + "/" + child_name.decode("latin1"))
                node["children"].append(child)
            if len({child["name"] for child in node["children"]}) != len(node["children"]):
                raise EditError(f"duplicate host entry in folder: {path}")
            return node

        root = make_dir(tree, name, None, name.decode("latin1"))
        return self._upload_nodes(dir_ino, [root], all_nodes, "upload-folder", progress)

    # ---------- atomic regular-file / recursive-directory deletion ----------
    @staticmethod
    def _delete_ptr_block(fs, frag):
        return struct.unpack(f">{ufs2.NINDIR}Q", fs.read_frags(frag, fs.bsize))

    @staticmethod
    def _delete_reserved_frag(fs, frag):
        """Metadata must never be mistaken for an allocated file fragment."""
        cg, local = divmod(frag, fs.fpg)
        cs_count = (fs.cssize + fs.fsize - 1) // fs.fsize
        return ((local < fs.dblkno and (cg == 0 or local >= fs.sblkno))
                or fs.csaddr <= frag < fs.csaddr + cs_count)

    def _delete_layout(self, inode: dict, path: str, directory: bool):
        """Validate and enumerate every owned data/indirect fragment.

        Sparse regular files are supported (holes own no fragments). Directory
        holes, triple indirection, trailing pointers, shared fragments and any
        block-count inconsistency are rejected rather than guessed at.
        """
        fs = self.fs
        size = inode["size"]
        if size < 0:
            raise EditError(f"negative file size in deletion tree: {path}")
        nblocks = (size + fs.bsize - 1) // fs.bsize if size else 0
        if nblocks > 12 + ufs2.NINDIR + ufs2.NINDIR * ufs2.NINDIR or inode["ib"][2]:
            raise EditError(f"triple-indirect deletion is unsupported: {path}")
        direct_used = min(nblocks, 12)
        if any(inode["db"][direct_used:]):
            raise EditError(f"unexpected direct pointers beyond file size: {path}")
        if nblocks <= 12 and any(inode["ib"]):
            raise EditError(f"unexpected indirect pointers for direct file: {path}")
        if nblocks <= 12 + ufs2.NINDIR and (inode["ib"][1] or inode["ib"][2]):
            raise EditError(f"unexpected double/triple pointers: {path}")

        pointers = list(fs.block_pointers(inode))
        if len(pointers) != nblocks or [bi for bi, _ in pointers] != list(range(nblocks)):
            raise EditError(f"inconsistent logical block map: {path}")
        indirect = []
        if nblocks > 12 and inode["ib"][0]:
            indirect.append(inode["ib"][0])
            single = self._delete_ptr_block(fs, inode["ib"][0])
            used = min(ufs2.NINDIR, nblocks - 12)
            if any(single[used:]):
                raise EditError(f"unexpected single-indirect tail pointers: {path}")
        double_base = 12 + ufs2.NINDIR
        if nblocks > double_base and inode["ib"][1]:
            indirect.append(inode["ib"][1])
            double = self._delete_ptr_block(fs, inode["ib"][1])
            used_l1 = (nblocks - double_base + ufs2.NINDIR - 1) // ufs2.NINDIR
            if any(double[used_l1:]):
                raise EditError(f"unexpected double-indirect tail pointers: {path}")
            for l1 in range(used_l1):
                if not double[l1]:
                    continue
                indirect.append(double[l1])
                second = self._delete_ptr_block(fs, double[l1])
                start = double_base + l1 * ufs2.NINDIR
                used_l2 = min(ufs2.NINDIR, nblocks - start)
                if any(second[used_l2:]):
                    raise EditError(f"unexpected second-level indirect tail pointers: {path}")
        if fs.indirect_blocks(inode) != indirect:
            raise EditError(f"unsupported or inconsistent indirect layout: {path}")

        data_runs = []
        data_frags = []
        for bi, frag in pointers:
            if not frag:
                if directory:
                    raise EditError(f"sparse directory layout is unsupported: {path}")
                continue
            count = (fs.frag_per_block if bi < nblocks - 1 or size % fs.bsize == 0
                     else ((size % fs.bsize) + fs.fsize - 1) // fs.fsize)
            if count <= 0 or frag // fs.fpg != (frag + count - 1) // fs.fpg:
                raise EditError(f"noncontiguous file fragment run: {path}")
            run = list(range(frag, frag + count))
            for item in run:
                if (fs.frag_is_free(item) is not False
                        or self._delete_reserved_frag(fs, item)):
                    raise EditError(f"file map does not own allocated data fragment {item}: {path}")
            data_runs.append(run)
            data_frags.extend(run)
        indirect_runs = []
        for frag in indirect:
            if frag % fs.frag_per_block:
                raise EditError(f"unaligned indirect metadata block: {path}")
            run = list(range(frag, frag + fs.frag_per_block))
            for item in run:
                if (fs.frag_is_free(item) is not False
                        or self._delete_reserved_frag(fs, item)):
                    raise EditError(f"indirect map does not own allocated fragment {item}: {path}")
            indirect_runs.append(run)
        allocated = len(data_frags) + len(indirect) * fs.frag_per_block
        if inode["blocks512"] != allocated * 8:
            raise EditError(f"inode block count does not match its owned layout: {path}")
        return {"data_runs": data_runs, "indirect_runs": indirect_runs,
                "data_frags": data_frags,
                "indirect_frags": [frag for run in indirect_runs for frag in run],
                "frags": data_frags + [frag for run in indirect_runs for frag in run]}

    @staticmethod
    def _delete_raw_dir_records(block: bytes, logical_size: int):
        """Parse live and free records, retaining offsets for in-place unlink."""
        records = []
        off = 0
        while off < logical_size:
            if off + 8 > logical_size:
                raise EditError("short directory record header")
            ino, reclen, dtype, namlen = struct.unpack_from(">IHBB", block, off)
            if reclen < 8 or reclen % 4 or off + reclen > logical_size:
                raise EditError("invalid directory record length")
            if ino and (namlen > reclen - 8 or not namlen):
                raise EditError("invalid live directory name length")
            records.append({"off": off, "ino": ino, "reclen": reclen,
                            "dtype": dtype, "namlen": namlen,
                            "name": bytes(block[off + 8:off + 8 + namlen]) if ino else b""})
            off += reclen
        if off != logical_size:
            raise EditError("directory records do not fill their fragment")
        return records

    def _delete_parent_rewrite(self, dir_ino: int, target: dict, dir_size: int):
        """Unlink without moving any surviving record or changing dir size."""
        fs = self.fs
        frag, frag_off = _entry_file_frag(fs, dir_ino, target["block_off"])
        unit_off = target["block_off"] - frag_off
        logical = min(fs.fsize, dir_size - unit_off)
        if logical <= 0:
            raise EditError("deleted entry lies outside its parent directory")
        before = fs.read_frags(frag, fs.fsize)
        records = self._delete_raw_dir_records(before, logical)
        hit_index = next((i for i, rec in enumerate(records) if rec["off"] == frag_off), None)
        if hit_index is None:
            raise EditError("deleted entry does not align with a directory record")
        hit = records[hit_index]
        if hit["ino"] != target["ino"] or hit["name"] != target["name_raw"]:
            raise EditError("deleted directory record changed during preflight")
        after = bytearray(before)
        if hit_index:
            previous = records[hit_index - 1]
            new_reclen = previous["reclen"] + hit["reclen"]
            if previous["off"] + new_reclen > logical:
                raise EditError("directory record coalescing overflow")
            struct.pack_into(">H", after, previous["off"] + 4, new_reclen)
        else:
            # A fragment's first record has no predecessor. Turn it into a free
            # record in place; all following records keep their exact offsets.
            struct.pack_into(">IHBB", after, 0, 0, hit["reclen"], 0, 0)
        reparsed = self._delete_raw_dir_records(bytes(after), logical)
        live_after = [(rec["off"], rec["ino"], rec["name"])
                      for rec in reparsed if rec["ino"]]
        live_expected = [(rec["off"], rec["ino"], rec["name"])
                         for i, rec in enumerate(records) if rec["ino"] and i != hit_index]
        if live_after != live_expected:
            raise EditError("internal directory unlink verification failed")
        return frag, before, bytes(after)

    def delete(self, dir_ino: int, name: bytes, expected_ino: int,
               expected_kind: str, progress=None) -> dict:
        """Delete one direct child, recursively for a directory, atomically."""
        fs = self.fs
        if expected_kind not in ("file", "directory"):
            raise EditError("delete expected kind must be file or directory")
        if not _valid_name(name):
            raise EditError("invalid delete name (no slash, NUL, '.' or '..')")
        if expected_ino == 2:
            raise EditError("the root inode cannot be deleted")
        if expected_ino < 3 or expected_ino >= fs.ncg * fs.ipg:
            raise EditError("delete inode is outside the usable inode range")
        parent = fs.get_inode(dir_ino)
        if (parent["mode"] & 0xF000) != 0x4000:
            raise EditError("delete parent is not a directory")
        parent_entries, parent_ok, parent_bad = fs.read_dir(dir_ino)
        if not parent_ok:
            raise EditError(f"delete parent is not structurally readable: {parent_bad}")
        parent_dots = [(e["name_raw"], e["ino"], e["dtype"]) for e in parent_entries
                       if e["name_raw"] in (b".", b"..")]
        if len(parent_dots) != 2 or (b".", dir_ino, 4) not in parent_dots:
            raise EditError("delete parent dot/dotdot links are inconsistent")
        dotdot = next((e for e in parent_entries if e["name_raw"] == b".."), None)
        if dotdot is None or dotdot["dtype"] != 4 or (dir_ino == 2 and dotdot["ino"] != 2):
            raise EditError("delete parent dot/dotdot links are inconsistent")
        if dir_ino != 2 and (dotdot["ino"] == dir_ino
                             or (fs.get_inode(dotdot["ino"])["mode"] & 0xF000) != 0x4000):
            raise EditError("delete parent has an invalid dotdot link")
        parent_names = set()
        parent_subdirs = 0
        for entry in parent_entries:
            raw_name = entry["name_raw"]
            if raw_name in (b".", b".."):
                continue
            if not _valid_name(raw_name) or raw_name in parent_names:
                raise EditError("delete parent has invalid or duplicate names")
            parent_names.add(raw_name)
            if (fs.get_inode(entry["ino"])["mode"] & 0xF000) == 0x4000:
                parent_subdirs += 1
        if parent["nlink"] != 2 + parent_subdirs:
            raise EditError("delete parent directory link count is inconsistent")
        target = next((entry for entry in parent_entries if entry["name_raw"] == name), None)
        if target is None:
            raise EditError(f"delete entry not found: {name!r}")
        if target["ino"] != expected_ino:
            raise EditError("delete entry inode changed since the listing")
        initial_inode = fs.get_inode(expected_ino)
        actual_kind = "directory" if initial_inode["mode"] & 0xF000 == 0x4000 else (
            "file" if initial_inode["mode"] & 0xF000 == 0x8000 else "other")
        if actual_kind != expected_kind:
            raise EditError(f"delete entry kind changed: expected {expected_kind}, got {actual_kind}")
        if target["dtype"] != (4 if expected_kind == "directory" else 8):
            raise EditError("delete directory-entry type does not match its inode")

        nodes = []
        seen = {}
        active = set()
        fragment_owners = {}

        def claim_frags(node):
            for frag in node["layout"]["frags"]:
                if frag in fragment_owners:
                    raise EditError(f"duplicate/shared fragment {frag}: "
                                    f"{fragment_owners[frag]} and {node['path']}")
                fragment_owners[frag] = node["path"]

        def walk(ino: int, path: str, parent_ino: int, depth: int):
            if depth > 256:
                raise EditError("directory deletion nesting exceeds 256 levels")
            if ino < 3 or ino >= fs.ncg * fs.ipg:
                raise EditError(f"invalid inode in deletion tree: {ino}")
            if ino in seen or ino in active:
                raise EditError(f"directory cycle or duplicate inode visit at {ino}: {path}")
            cg, idx = divmod(ino, fs.ipg)
            if not fs.inode_used(cg, idx):
                raise EditError(f"deletion tree references a free inode: {ino}")
            inode = fs.get_inode(ino)
            fmt = inode["mode"] & 0xF000
            if fmt not in (0x4000, 0x8000):
                raise EditError(f"unsupported entry kind in deletion tree: {path}")
            directory = fmt == 0x4000
            if not directory and inode["nlink"] != 1:
                raise EditError(f"hard-linked regular files are unsupported (nlink must be 1): {path}")
            node = {"ino": ino, "inode_cg": cg, "inode_idx": idx, "path": path,
                    "kind": "directory" if directory else "file",
                    "size": inode["size"], "raw": fs.read_inode_raw(ino)}
            seen[ino] = node
            nodes.append(node)
            if directory:
                active.add(ino)
                entries, ok, bad = fs.read_dir(ino)
                if not ok:
                    raise EditError(f"directory in deletion tree is unreadable: {bad}")
                dots = {(e["name_raw"], e["ino"], e["dtype"]) for e in entries
                        if e["name_raw"] in (b".", b"..")}
                if dots != {(b".", ino, 4), (b"..", parent_ino, 4)}:
                    raise EditError(f"directory dot/dotdot links are inconsistent: {path}")
                child_names = set()
                child_dirs = 0
                for entry in entries:
                    raw_name = entry["name_raw"]
                    if raw_name in (b".", b".."):
                        continue
                    if not _valid_name(raw_name) or raw_name in child_names:
                        raise EditError(f"invalid or duplicate child name in directory: {path}")
                    child_names.add(raw_name)
                    child_ino = entry["ino"]
                    child_inode = fs.get_inode(child_ino)
                    child_fmt = child_inode["mode"] & 0xF000
                    expected_dtype = 4 if child_fmt == 0x4000 else 8 if child_fmt == 0x8000 else None
                    if expected_dtype is None or entry["dtype"] != expected_dtype:
                        raise EditError(f"unsupported kind or dirent type in deletion tree: {path}")
                    child_dirs += child_fmt == 0x4000
                if inode["nlink"] != 2 + child_dirs:
                    raise EditError(f"directory link count is inconsistent: {path}")
                node["entries_signature"] = [(e["block_off"], e["ino"], e["dtype"], e["name_raw"])
                                             for e in entries]
                node["layout"] = self._delete_layout(inode, path, True)
                claim_frags(node)
                for entry in entries:
                    if entry["name_raw"] not in (b".", b".."):
                        walk(entry["ino"], path + "/" + entry["name_raw"].decode("latin1"),
                             ino, depth + 1)
                active.remove(ino)
            else:
                node["layout"] = self._delete_layout(inode, path, False)
                claim_frags(node)

        walk(expected_ino, name.decode("latin1"), dir_ino, 0)
        files = [node for node in nodes if node["kind"] == "file"]
        directories = [node for node in nodes if node["kind"] == "directory"]
        total_bytes = sum(node["size"] for node in files)

        # The selected tree must not share storage with its parent or surviving
        # direct siblings. Such corruption would otherwise free live data.
        parent_layout = self._delete_layout(parent, "<delete parent>", True)
        if any(frag in fragment_owners for frag in parent_layout["frags"]):
            raise EditError("deletion tree shares fragments with its parent directory")
        for entry in parent_entries:
            if entry is target or entry["name_raw"] in (b".", b".."):
                continue
            sibling = fs.get_inode(entry["ino"])
            sibling_fmt = sibling["mode"] & 0xF000
            if sibling_fmt in (0x4000, 0x8000):
                sibling_layout = self._delete_layout(sibling, "<surviving sibling>",
                                                     sibling_fmt == 0x4000)
                if any(frag in fragment_owners for frag in sibling_layout["frags"]):
                    raise EditError("deletion tree shares fragments with a surviving sibling")

        # Snapshot the parent and its direct siblings. No surviving inode or
        # directory record may be changed by the tree deletion.
        parent_raw = fs.read_inode_raw(dir_ino)
        parent_frag, parent_frag_before, parent_frag_after = self._delete_parent_rewrite(
            dir_ino, target, parent["size"])
        parent_signature = [(e["block_off"], e["ino"], e["dtype"], e["name_raw"])
                            for e in parent_entries]
        survivor_signature = [(e["block_off"], e["ino"], e["dtype"], e["name_raw"])
                              for e in parent_entries if e is not target]
        sibling_raw = [(e["block_off"], e["ino"], fs.read_inode_raw(e["ino"]))
                       for e in parent_entries
                       if e is not target and e["name_raw"] not in (b".", b"..")]

        # One allocation-state plan covers every inode and fragment in the tree.
        free_maps = {}
        deleted_inodes = {}
        deleted_dirs = {}
        touched_cgs = set()
        for node in nodes:
            deleted_inodes.setdefault(node["inode_cg"], []).append(node["inode_idx"])
            if node["kind"] == "directory":
                deleted_dirs[node["inode_cg"]] = deleted_dirs.get(node["inode_cg"], 0) + 1
            touched_cgs.add(node["inode_cg"])
            for frag in node["layout"]["frags"]:
                cg, local = divmod(frag, fs.fpg)
                touched_cgs.add(cg)
                if cg not in free_maps:
                    h = fs.cg_header(cg)
                    free_maps[cg] = bytearray(h["raw"][h["freeoff"]:h["freeoff"] + (h["ndblk"] + 7) // 8])
                fbits = free_maps[cg]
                if (fbits[local >> 3] >> (local & 7)) & 1:
                    raise EditError(f"duplicate free in deletion allocation plan: {frag}")
                fbits[local >> 3] |= 1 << (local & 7)

        old_totals = fs.cstotal
        totals = [old_totals[0] - len(directories), old_totals[1],
                  old_totals[2] + len(nodes), old_totals[3]]
        cg_updates = {}
        cs_updates = {}
        old_cg_hashes = {}
        old_cs_hashes = {}
        for cg in sorted(touched_cgs):
            h = fs.cg_header(cg)
            old_cg_hashes[cg] = hashlib.sha256(h["raw"]).digest()
            cs_byte = fs.ud * SECTOR + fs.csaddr * fs.fsize + cg * 16
            old_cs = fs.read_bytes_at(cs_byte, 16)
            old_cs_hashes[cg] = hashlib.sha256(old_cs).digest()
            if old_cs != struct.pack(">iiii", h["ndir"], h["nbfree"], h["nifree"], h["nffree"]):
                raise EditError(f"cylinder-group {cg} summary is inconsistent; delete refused")
            old_counts = self._rebuild_cg_counts(fs, bytearray(h["raw"]), h)
            if old_counts != (h["nbfree"], h["nifree"], h["nffree"]):
                raise EditError(f"cylinder-group {cg} allocation counts are inconsistent; delete refused")
            hdr = bytearray(h["raw"])
            if cg in free_maps:
                hdr[h["freeoff"]:h["freeoff"] + len(free_maps[cg])] = free_maps[cg]
            for idx in deleted_inodes.get(cg, []):
                hdr[h["iusedoff"] + (idx >> 3)] &= ~(1 << (idx & 7))
            new_ndir = h["ndir"] - deleted_dirs.get(cg, 0)
            if new_ndir < 0:
                raise EditError(f"cylinder-group {cg} directory count would become negative")
            struct.pack_into(">i", hdr, 0x18, new_ndir)
            nb, ni_free, nf = self._rebuild_cg_counts(fs, hdr, h)
            totals[1] += nb - h["nbfree"]
            totals[3] += nf - h["nffree"]
            cg_updates[cg] = bytes(hdr)
            cs_updates[cg] = struct.pack(">iiii", new_ndir, nb, ni_free, nf)
        new_totals = tuple(totals)
        if min(new_totals) < 0:
            raise EditError("deletion would produce negative filesystem allocation totals")
        # Snapshot all deleted content and metadata before the first mutation.
        sector_runs = [(fs.ud + 128, 16),
                       (fs.frag_abs_sector(parent_frag), fs.fsize // SECTOR)]
        parent_cg, parent_idx = divmod(dir_ino, fs.ipg)
        irel = (parent_cg * fs.fpg + fs.iblkno) * fs.fsize + parent_idx * ufs2.INO_SIZE
        sector_runs.append((fs.ud + irel // SECTOR, 1))
        for node in nodes:
            cg, idx = node["inode_cg"], node["inode_idx"]
            irel = (cg * fs.fpg + fs.iblkno) * fs.fsize + idx * ufs2.INO_SIZE
            sector_runs.append((fs.ud + irel // SECTOR, 1))
            for run in node["layout"]["data_runs"] + node["layout"]["indirect_runs"]:
                sector_runs.append((fs.frag_abs_sector(run[0]), len(run) * fs.fsize // SECTOR))
        for cg in sorted(touched_cgs):
            sector_runs.append((fs.frag_abs_sector(cg * fs.fpg + fs.cblkno), fs.cgsize // SECTOR))
            cs_byte = fs.ud * SECTOR + fs.csaddr * fs.fsize + cg * 16
            sector_runs.append((cs_byte // SECTOR, 1))
        extra = {"dir_ino": dir_ino, "name": name.decode("latin1"), "ino": expected_ino,
                 "kind": expected_kind, "files": len(files), "directories": len(directories),
                 "bytes": total_bytes}
        op_id, backup_file = self._record_backup_runs("delete", sector_runs, extra, progress=progress)

        parent_after_raw = bytearray(parent_raw)
        if expected_kind == "directory":
            struct.pack_into(">h", parent_after_raw, 0x02, parent["nlink"] - 1)
        now = int(time.time())
        struct.pack_into(">q", parent_after_raw, 0x28, now)
        struct.pack_into(">q", parent_after_raw, 0x30, now)
        verify_done = 0

        def revalidate_before_mutation():
            # Journaling a large tree can take time. Re-read every inode and the
            # selected raw name immediately before any target write is staged.
            fs._cg_cache.clear()
            fs._load_superblock()
            if fs.cstotal != old_totals or fs.read_inode_raw(dir_ino) != parent_raw:
                raise EditError("parent or filesystem totals changed while journaling delete")
            for node in nodes:
                if fs.read_inode_raw(node["ino"]) != node["raw"]:
                    raise EditError(f"deletion tree changed while journaling: {node['path']}")
                if node["kind"] == "directory":
                    current_entries, current_ok, current_bad = fs.read_dir(node["ino"])
                    current_signature = [(e["block_off"], e["ino"], e["dtype"], e["name_raw"])
                                         for e in current_entries]
                    if not current_ok or current_signature != node["entries_signature"]:
                        raise EditError(f"deletion directory entries changed while journaling: "
                                        f"{current_bad or node['path']}")
            for _, ino, raw in sibling_raw:
                if fs.read_inode_raw(ino) != raw:
                    raise EditError("a surviving sibling changed while journaling delete")
            current_entries, ok, bad = fs.read_dir(dir_ino)
            current_signature = [(e["block_off"], e["ino"], e["dtype"], e["name_raw"])
                                 for e in current_entries]
            current_target = next((e for e in current_entries if e["name_raw"] == name), None)
            if (not ok or current_signature != parent_signature
                    or current_target is None or current_target["ino"] != expected_ino
                    or current_target["dtype"] != target["dtype"]
                    or fs.read_frags(parent_frag, fs.fsize) != parent_frag_before):
                raise EditError(f"selected delete entry changed while journaling: {bad}")
            current_inode = fs.get_inode(expected_ino)
            current_kind = "directory" if current_inode["mode"] & 0xF000 == 0x4000 else (
                "file" if current_inode["mode"] & 0xF000 == 0x8000 else "other")
            if current_kind != expected_kind:
                raise EditError("selected delete entry kind changed while journaling")
            for cg in touched_cgs:
                if hashlib.sha256(fs.cg_header(cg)["raw"]).digest() != old_cg_hashes[cg]:
                    raise EditError(f"cylinder-group {cg} changed while journaling delete")
                cs_byte = fs.ud * SECTOR + fs.csaddr * fs.fsize + cg * 16
                if hashlib.sha256(fs.read_bytes_at(cs_byte, 16)).digest() != old_cs_hashes[cg]:
                    raise EditError(f"cylinder-group summary {cg} changed while journaling delete")

        def flush_if_full():
            if len(fs._writebuf) >= _UPLOAD_FLUSH_SECTORS:
                fs.flush_writes()

        def mutate():
            fs.queue_write(fs.frag_abs_byte(parent_frag), parent_frag_after)
            fs.write_inode_raw(dir_ino, bytes(parent_after_raw))
            flush_if_full()
            for node in nodes:
                fs.write_inode_raw(node["ino"], bytes(ufs2.INO_SIZE))
                flush_if_full()
            for cg in sorted(touched_cgs):
                fs.queue_write(fs.frag_abs_byte(cg * fs.fpg + fs.cblkno), cg_updates[cg])
                cs_byte = fs.ud * SECTOR + fs.csaddr * fs.fsize + cg * 16
                fs.queue_write(cs_byte, cs_updates[cg])
                flush_if_full()
            sb = bytearray(fs._sb_raw)
            struct.pack_into(">qqqq", sb, 0x3F0, *new_totals)
            fs.queue_write((fs.ud + 128) * SECTOR, bytes(sb[:8192]))

        def verify():
            nonlocal verify_done
            after_entries, ok, bad = fs.read_dir(dir_ino)
            after_signature = [(e["block_off"], e["ino"], e["dtype"], e["name_raw"])
                               for e in after_entries]
            if not ok or after_signature != survivor_signature or any(e["name_raw"] == name for e in after_entries):
                raise EditError(f"parent directory unlink did not verify: {bad}")
            if fs.read_frags(parent_frag, fs.fsize) != parent_frag_after:
                raise EditError("parent directory coalescing bytes did not verify")
            after_parent = fs.get_inode(dir_ino)
            if (after_parent["size"] != parent["size"]
                    or after_parent["blocks512"] != parent["blocks512"]
                    or after_parent["db"] != parent["db"] or after_parent["ib"] != parent["ib"]
                    or after_parent["nlink"] != parent["nlink"] - int(expected_kind == "directory")):
                raise EditError("parent inode size, links or block map did not verify")
            for _, ino, raw in sibling_raw:
                if fs.read_inode_raw(ino) != raw:
                    raise EditError("a surviving sibling inode changed during delete")
            for node in nodes:
                cg, idx = node["inode_cg"], node["inode_idx"]
                if fs.inode_used(cg, idx) or fs.read_inode_raw(node["ino"]) != bytes(ufs2.INO_SIZE):
                    raise EditError(f"deleted inode slot was not freed: {node['path']}")
                for frag in node["layout"]["frags"]:
                    if fs.frag_is_free(frag) is not True:
                        raise EditError(f"deleted fragment was not freed exactly once: {frag}")
                if node["kind"] == "file":
                    verify_done += node["size"]
                    if progress:
                        progress("verify", verify_done, total_bytes)
            for cg, expected in cg_updates.items():
                if fs.cg_header(cg)["raw"] != expected:
                    raise EditError(f"cylinder-group {cg} delete metadata did not verify")
                cs_byte = fs.ud * SECTOR + fs.csaddr * fs.fsize + cg * 16
                if fs.read_bytes_at(cs_byte, 16) != cs_updates[cg]:
                    raise EditError(f"cylinder-group {cg} delete summary did not verify")
            if fs.cstotal != new_totals:
                raise EditError("superblock delete allocation totals did not verify")

        result = {"deleted": True, "journal": str(self.log_path), "files": len(files),
                  "directories": len(directories), "bytes": total_bytes,
                  "ino": expected_ino, "path": name.decode("latin1")}
        revalidate_before_mutation()
        return self._commit_or_restore(op_id, backup_file, verify, result, mutate=mutate)
