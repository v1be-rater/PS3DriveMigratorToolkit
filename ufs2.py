# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Shared read/write PS3 UFS2 reader+editor used by preboot_audit.py and the
Toolkit Live Browser. All disk access goes through here so the audit and the
live editor can never disagree about geometry, crypto, or block mapping.

Design:
  * Transport: a RawDrive (physical disk, read or read-write) or FileDrive
    (image file) holding ENCRYPTED bytes. This module decrypts/encrypts.
  * Geometry is read from the on-disk superblock (never hard-coded USERDATA).
  * Reads: direct + single + double (+ triple, for completeness) indirection,
    sparse holes (zero-filled), fragment-accurate file tails.
  * Writes (edit mode only): cached sector read-modify-write so partial
    fragments never clobber neighbours; caller journals before mutating.
"""
from __future__ import annotations

import struct
import time
from pathlib import Path

import ps3_drive_migrator as M

SECTOR = 512
UFS_MAGIC = 0x19540119
INO_SIZE = 256
NINDIR = 2048  # pointers per 16 KiB indirect block (16 KiB / 8)


class UfsError(Exception):
    pass


class Ps3Ufs:
    """One mounted (decrypted view of) PS3 USERDATA filesystem."""

    def __init__(self, drive, keys: dict, mode: str, userdata_start: int, total_sectors: int,
                 writable: bool = False):
        self.drive = drive
        self.keys = keys
        self.mode = mode  # "nand" | "nor"
        self.ud = int(userdata_start)
        self.total_sectors = int(total_sectors)
        self.writable = bool(writable)
        self._sb = None
        self._sb_raw = None
        self._cg_cache = {}
        self._writebuf = {}  # abs sector -> decrypted 512B (modified); flushed on commit
        # Optional last-moment identity/offline validation installed by the live editor.
        self.write_guard = None
        self._load_superblock()

    # ---------- transport ----------
    def _read_raw(self, abs_sector: int, count: int) -> bytes:
        if abs_sector < 0 or count < 0 or abs_sector + count > self.total_sectors:
            raise UfsError(f"sector read outside device: {abs_sector}+{count}")
        data = self.drive.read(abs_sector * SECTOR, count * SECTOR)
        if len(data) != count * SECTOR:
            raise UfsError(f"short sector read at {abs_sector}: got {len(data)} of {count * SECTOR} bytes")
        return data

    def _dec(self, raw: bytes, abs_sector: int) -> bytes:
        if not raw:
            return b""
        return M.decrypt_blocks(raw, abs_sector, self.mode, self.keys)

    def read_sectors(self, abs_start: int, count: int) -> bytes:
        if count <= 0:
            return b""
        # Serve dirty buffered sectors first (read-your-writes within a session).
        out = bytearray()
        run_start = None
        run = bytearray()

        def flush_run():
            nonlocal run_start, run
            if run:
                out.extend(self._dec(bytes(run), run_start))
                run = bytearray()
                run_start = None

        for i in range(count):
            sec = abs_start + i
            if sec in self._writebuf:
                flush_run()
                out += self._writebuf[sec]
            else:
                if run_start is None:
                    run_start = sec
                run += self._read_raw(sec, 1)
        flush_run()
        return bytes(out)

    def read_bytes_at(self, abs_byte_off: int, n: int) -> bytes:
        sec = abs_byte_off // SECTOR
        within = abs_byte_off % SECTOR
        cnt = (within + n + SECTOR - 1) // SECTOR
        return self.read_sectors(sec, cnt)[within:within + n]

    def queue_write(self, abs_byte_off: int, data: bytes) -> None:
        """Stage a write (sector-granular read-modify-write). Not flushed yet."""
        if not self.writable:
            raise UfsError("filesystem is mounted read-only; edit mode is off")
        if abs_byte_off % 1:
            raise ValueError("unaligned")
        if abs_byte_off < 0:
            raise UfsError("negative write offset")
        pos = 0
        while pos < len(data):
            off = abs_byte_off + pos
            sec = off // SECTOR
            if sec < 0 or sec >= self.total_sectors:
                raise UfsError(f"sector write outside device: {sec}")
            within = off % SECTOR
            take = min(SECTOR - within, len(data) - pos)
            if sec not in self._writebuf:
                cur = self._dec(self._read_raw(sec, 1), sec) if within or take < SECTOR else bytes(SECTOR)
                self._writebuf[sec] = bytearray(cur)
            self._writebuf[sec][within:within + take] = data[pos:pos + take]
            pos += take

    def flush_writes(self) -> None:
        if not self._writebuf:
            return
        if self.write_guard is not None:
            self.write_guard()
        for sec in sorted(self._writebuf):
            plain = bytes(self._writebuf[sec])
            enc = M.encrypt_plain(plain, sec, self.mode, self.keys)
            self.drive.write(sec * SECTOR, enc)
        self.drive.flush()
        self._writebuf.clear()
        self._cg_cache.clear()

    def discard_writes(self) -> None:
        self._writebuf.clear()

    # ---------- superblock / geometry ----------
    def _load_superblock(self):
        raw = self.read_sectors(self.ud + 128, 16)[:8192]
        if len(raw) < 0x560:
            raise UfsError("short superblock read")
        magic, = struct.unpack_from(">I", raw, 0x55C)
        if magic != UFS_MAGIC:
            raise UfsError(f"bad UFS2 magic {magic:#x} (expected {UFS_MAGIC:#x})")
        self._sb_raw = raw
        g = lambda off, fmt=">i": struct.unpack_from(fmt, raw, off)[0]
        self.sblkno = g(0x08); self.cblkno = g(0x0C); self.iblkno = g(0x10); self.dblkno = g(0x14)
        self.ncg = g(0x2C)
        self.bsize = g(0x30); self.fsize = g(0x34); self.frag_per_block = g(0x38)
        self.cssize = g(0x9C); self.cgsize = g(0xA0)
        self.ipg = g(0xB8); self.fpg = g(0xBC)
        self.fs_size, = struct.unpack_from(">q", raw, 0x438)
        self.fs_dsize, = struct.unpack_from(">q", raw, 0x440)
        self.csaddr, = struct.unpack_from(">q", raw, 0x448)
        self._validate_geometry()
        self.cstotal = struct.unpack_from(">qqqq", raw, 0x3F0)
        self.clean = raw[0xD1]
        self.old_flags = raw[0xD3]
        self.flags, = struct.unpack_from(">i", raw, 0x520)
        self.contigsum, = struct.unpack_from(">i", raw, 0x524)
        self._sb = raw

    def _validate_geometry(self):
        """Reject malformed geometry before any CG loop or large allocation.

        All on-disk values remain signed, so check signs before divisions and
        bound every derived region by both the filesystem and the device.  The
        practical limits also prevent a corrupt 32-bit count from turning into
        an effectively unbounded scan on an otherwise large image.
        """
        def fail(detail):
            raise UfsError(f"invalid UFS2 geometry: {detail}")

        def power_of_two(value):
            return value > 0 and not (value & (value - 1))

        limits = (("ncg", self.ncg, 1_000_000),
                  ("ipg", self.ipg, 1_048_576),
                  ("fpg", self.fpg, 1 << 30))
        for name, value, maximum in limits:
            if not 0 < value <= maximum:
                fail(f"{name} must be in 1..{maximum}, got {value}")
        if not SECTOR <= self.fsize <= self.bsize <= 65536:
            fail(f"fragment/block sizes must be in {SECTOR}..65536 and ordered, "
                 f"got {self.fsize}/{self.bsize}")
        if not power_of_two(self.fsize) or not power_of_two(self.bsize):
            fail(f"fragment and block sizes must be powers of two, got {self.fsize}/{self.bsize}")
        if self.bsize % self.fsize or self.frag_per_block != self.bsize // self.fsize:
            fail(f"frag_per_block {self.frag_per_block} does not match "
                 f"bsize/fsize {self.bsize}/{self.fsize}")
        if self.fsize % SECTOR or self.bsize % SECTOR:
            fail("fragment and block sizes must be sector aligned")
        if not self.fsize <= self.cgsize <= self.bsize or self.cgsize % self.fsize:
            fail(f"cgsize {self.cgsize} is outside fragment/block geometry")
        if self.cssize <= 0 or self.cssize % self.fsize:
            fail(f"cssize must be positive and fragment aligned, got {self.cssize}")
        if self.fs_size <= 0 or self.fs_dsize < 0 or self.fs_dsize > self.fs_size:
            fail(f"invalid fs_size/fs_dsize {self.fs_size}/{self.fs_dsize}")
        if self.ud < 0 or self.ud >= self.total_sectors:
            fail(f"USERDATA start {self.ud} is outside {self.total_sectors} sectors")

        frag_sectors = self.fsize // SECTOR
        device_frags = (self.total_sectors - self.ud) // frag_sectors
        if self.fs_size > device_frags:
            fail(f"fs_size {self.fs_size} exceeds USERDATA device region of {device_frags} fragments")
        expected_ncg = (self.fs_size + self.fpg - 1) // self.fpg
        if self.ncg != expected_ncg:
            fail(f"ncg {self.ncg} does not match fs_size/fpg requirement {expected_ncg}")
        last_ndblk = self.fs_size - (self.ncg - 1) * self.fpg
        if not 0 < last_ndblk <= self.fpg:
            fail(f"inconsistent final cylinder-group size {last_ndblk}")

        inode_frags = (self.ipg * INO_SIZE + self.fsize - 1) // self.fsize
        sb_frags = self.bsize // self.fsize
        cg_frags = self.cgsize // self.fsize
        if (self.sblkno < 0 or self.sblkno + sb_frags > self.cblkno
                or self.cblkno + cg_frags > self.iblkno
                or self.iblkno + inode_frags > self.dblkno
                or self.dblkno > self.fpg):
            fail("superblock/CG/inode/data offsets overlap or exceed fpg: "
                 f"{self.sblkno}/{self.cblkno}/{self.iblkno}/{self.dblkno}")
        if last_ndblk < self.dblkno:
            fail(f"final cylinder group has {last_ndblk} fragments but metadata needs {self.dblkno}")
        cs_frags = self.cssize // self.fsize
        if self.cssize < self.ncg * 16:
            fail(f"cssize {self.cssize} cannot hold {self.ncg} CG summaries")
        if (self.csaddr < self.dblkno or self.csaddr + cs_frags > self.fpg
                or self.csaddr + cs_frags > self.fs_size):
            fail(f"CG summary region {self.csaddr}+{cs_frags} is outside usable geometry")

    def sb_u32(self, off):
        return struct.unpack_from(">I", self._sb_raw, off)[0]

    def sb_i32(self, off):
        return struct.unpack_from(">i", self._sb_raw, off)[0]

    def sb_i64(self, off):
        return struct.unpack_from(">q", self._sb_raw, off)[0]

    # ---------- fragments / blocks ----------
    def frag_abs_sector(self, frag: int) -> int:
        return self.ud + frag * 8

    def read_frags(self, frag: int, nbytes: int) -> bytes:
        if nbytes <= 0:
            return b""
        sec = self.frag_abs_sector(frag)
        cnt = (nbytes + SECTOR - 1) // SECTOR
        return self.read_sectors(sec, cnt)[:nbytes]

    def frag_off(self, frag: int) -> int:
        """Absolute byte offset of a fragment (for journaling)."""
        return (self.ud + frag * 8) * SECTOR

    # ---------- cylinder groups ----------
    def cg_header(self, cg: int) -> dict:
        if cg in self._cg_cache:
            return self._cg_cache[cg]
        base_frag = cg * self.fpg + self.cblkno
        blk = self.read_frags(base_frag, self.cgsize)
        if len(blk) < 0x7C:
            raise UfsError(f"short CG header {cg}")
        magic, = struct.unpack_from(">i", blk, 4)
        cgx, = struct.unpack_from(">i", blk, 12)
        ndblk, ndir, nb, ni, nf = struct.unpack_from(">5i", blk, 0x14)
        frsum = list(struct.unpack_from(">8i", blk, 0x34))
        iusedoff, freeoff, nextfreeoff, csumoff, cloff, nclblks = struct.unpack_from(">6i", blk, 0x5C)
        niblk, inited = struct.unpack_from(">2i", blk, 0x74)
        info = {
            "cg": cg, "magic": magic, "cgx": cgx, "ndblk": ndblk,
            "ndir": ndir, "nbfree": nb, "nifree": ni, "nffree": nf,
            "frsum": frsum, "iusedoff": iusedoff, "freeoff": freeoff,
            "nextfreeoff": nextfreeoff, "clustersumoff": csumoff, "clusteroff": cloff,
            "nclusterblks": nclblks, "niblk": niblk, "initediblk": inited,
            "raw": blk,
            "ibase": iusedoff, "fbase": freeoff, "cbase": cloff,
        }
        self._cg_cache[cg] = info
        return info

    def _bit(self, buf: bytes, i: int) -> int:
        return (buf[i >> 3] >> (i & 7)) & 1

    def inode_used(self, cg: int, idx: int) -> bool:
        h = self.cg_header(cg)
        iused = h["raw"][h["iusedoff"]:h["iusedoff"] + (self.ipg + 7) // 8]
        return bool(self._bit(iused, idx))

    def frag_is_free(self, frag: int):
        """True/False, or None if outside this CG's ndblk."""
        cg, off = divmod(frag, self.fpg)
        if cg >= self.ncg:
            return None
        h = self.cg_header(cg)
        if off >= h["ndblk"]:
            return None
        fbits = h["raw"][h["freeoff"]:h["freeoff"] + (h["ndblk"] + 7) // 8]
        return bool(self._bit(fbits, off))

    def used_cgs(self):
        out = []
        for cg in range(self.ncg):
            h = self.cg_header(cg)
            iused = h["raw"][h["iusedoff"]:h["iusedoff"] + (self.ipg + 7) // 8]
            if sum(bin(b).count("1") for b in iused):
                out.append(cg)
        return out

    # ---------- inodes ----------
    def read_inode_raw(self, ino: int) -> bytes:
        cg, idx = divmod(int(ino), self.ipg)
        table_frag = cg * self.fpg + self.iblkno
        rel = table_frag * self.fsize + idx * INO_SIZE
        return self.read_bytes_at(self.ud * SECTOR + rel, INO_SIZE)

    def read_frags_abs(self, rel_byte_off: int, n: int) -> bytes:
        """Read n bytes at a USERDATA-relative byte offset."""
        return self.read_bytes_at(self.ud * SECTOR + rel_byte_off, n)

    def frag_abs_byte(self, frag: int) -> int:
        return (self.ud + frag * 8) * SECTOR

    def parse_inode(self, raw: bytes) -> dict:
        if len(raw) < INO_SIZE:
            raise UfsError("short inode")
        mode, nlink = struct.unpack_from(">Hh", raw, 0)
        size, blocks512 = struct.unpack_from(">qq", raw, 0x10)
        atime, mtime, ctime, btime = struct.unpack_from(">qqqq", raw, 0x20)
        db = list(struct.unpack_from(">12Q", raw, 0x70))
        ib = list(struct.unpack_from(">3Q", raw, 0xD0))
        return {"mode": mode, "nlink": nlink, "size": size, "blocks512": blocks512,
                "atime": atime, "mtime": mtime, "ctime": ctime, "btime": btime,
                "db": db, "ib": ib, "raw": bytearray(raw)}

    def get_inode(self, ino: int) -> dict:
        return self.parse_inode(self.read_inode_raw(ino))

    def inode_frag_offset(self, ino: int) -> int:
        cg, idx = divmod(int(ino), self.ipg)
        return cg * self.fpg + self.iblkno, idx * INO_SIZE

    def write_inode_raw(self, ino: int, raw256: bytes) -> None:
        if not self.writable:
            raise UfsError("read-only mount")
        cg, idx = divmod(int(ino), self.ipg)
        rel = (cg * self.fpg + self.iblkno) * self.fsize + idx * INO_SIZE
        self.queue_write(self.ud * SECTOR + rel, bytes(raw256[:INO_SIZE]).ljust(INO_SIZE, b"\x00"))

    # ---------- block mapping ----------
    def block_pointers(self, inode: dict):
        """Yield (logical_block_index, frag_or_0) for every block in the file."""
        size = inode["size"]
        nblk = (size + self.bsize - 1) // self.bsize if size else 0
        db, ib = inode["db"], inode["ib"]
        for i in range(min(nblk, 12)):
            yield i, db[i] or 0
        if nblk <= 12:
            return
        # single indirect
        if ib[0]:
            ptrs = struct.unpack(f">{NINDIR}Q", self.read_frags(ib[0], self.bsize))
        else:
            ptrs = (0,) * NINDIR
        for k in range(12, min(nblk, 12 + NINDIR)):
            yield k, ptrs[k - 12] or 0
        if nblk <= 12 + NINDIR:
            return
        # double indirect
        dbl_base = 12 + NINDIR
        idx = dbl_base
        if ib[1]:
            dp = struct.unpack(f">{NINDIR}Q", self.read_frags(ib[1], self.bsize))
        else:
            dp = (0,) * NINDIR
        for l1 in dp:
            if idx >= nblk:
                break
            if not l1:
                for _ in range(NINDIR):
                    if idx >= nblk:
                        break
                    yield idx, 0
                    idx += 1
                continue
            ptrs2 = struct.unpack(f">{NINDIR}Q", self.read_frags(l1, self.bsize))
            for p in ptrs2:
                if idx >= nblk:
                    break
                yield idx, p or 0
                idx += 1
        if nblk <= dbl_base + NINDIR * NINDIR:
            return
        # triple indirect (rare on PS3; implemented for completeness)
        tri_base = dbl_base + NINDIR * NINDIR
        idx = tri_base
        if ib[2]:
            tp = struct.unpack(f">{NINDIR}Q", self.read_frags(ib[2], self.bsize))
        else:
            tp = (0,) * NINDIR
        for l2 in tp:
            if idx >= nblk:
                break
            if not l2:
                for _ in range(NINDIR * NINDIR):
                    if idx >= nblk:
                        break
                    yield idx, 0
                    idx += 1
                continue
            mid = struct.unpack(f">{NINDIR}Q", self.read_frags(l2, self.bsize))
            for l1 in mid:
                if idx >= nblk:
                    break
                if not l1:
                    for _ in range(NINDIR):
                        if idx >= nblk:
                            break
                        yield idx, 0
                        idx += 1
                    continue
                ptrs3 = struct.unpack(f">{NINDIR}Q", self.read_frags(l1, self.bsize))
                for p in ptrs3:
                    if idx >= nblk:
                        break
                    yield idx, p or 0
                    idx += 1

    def indirect_blocks(self, inode: dict):
        """All indirect block fragment pointers referenced by this inode."""
        size = inode["size"]
        nblk = (size + self.bsize - 1) // self.bsize if size else 0
        ib = inode["ib"]
        out = []
        if nblk > 12 and ib[0]:
            out.append(ib[0])
        if nblk > 12 + NINDIR and ib[1]:
            out.append(ib[1])
            dp = struct.unpack(f">{NINDIR}Q", self.read_frags(ib[1], self.bsize))
            out.extend(p for p in dp if p)
        if nblk > 12 + NINDIR * NINDIR and ib[2]:
            out.append(ib[2])
            tp = struct.unpack(f">{NINDIR}Q", self.read_frags(ib[2], self.bsize))
            for l2 in tp:
                if not l2:
                    continue
                out.append(l2)
                mid = struct.unpack(f">{NINDIR}Q", self.read_frags(l2, self.bsize))
                out.extend(p for p in mid if p)
        return out

    def read_file(self, ino: int, limit: int | None = None, offset: int = 0) -> bytes:
        inode = self.get_inode(ino)
        size = inode["size"]
        if offset >= size:
            return b""
        want = size - offset if limit is None else min(limit, size - offset)
        start_blk = offset // self.bsize
        end_blk = (offset + want + self.bsize - 1) // self.bsize
        out = bytearray()
        for bi, frag in self.block_pointers(inode):
            if bi < start_blk:
                continue
            if bi >= end_blk:
                break
            if frag:
                out += self.read_frags(frag, self.bsize)
            else:
                out += bytes(self.bsize)
        skip = offset - start_blk * self.bsize
        return bytes(out[skip:skip + want])

    def read_file_range(self, ino: int, offset: int, length: int) -> bytes:
        return self.read_file(ino, limit=length, offset=offset)

    # ---------- directories ----------
    def parse_dir_block(self, block: bytes, unit_end_offset: int):
        """Parse one 4096-byte fragment of directory data.
        Returns (entries, ok). Entries never cross a fragment on PS3 UFS2."""
        entries = []
        off = 0
        n = len(block)
        while off + 8 <= n:
            e_ino, reclen, dtype, namlen = struct.unpack_from(">IHBB", block, off)
            if reclen < 8 or reclen % 4 or off + reclen > n:
                return entries, False
            if e_ino:
                name_raw = block[off + 8:off + 8 + namlen]
                entries.append({
                    "ino": e_ino,
                    "name_raw": bytes(name_raw),
                    "name": name_raw.decode("latin1"),
                    "name_b64": __import__("base64").b64encode(bytes(name_raw)).decode(),
                    "dtype": dtype,
                    "reclen": reclen,
                    "block_off": unit_end_offset + off,
                })
            off += reclen
        return entries, (off == n)

    def read_dir(self, ino: int):
        """Return (entries, ok, bad_detail). Entries include . and .. .

        Parses per-fragment (4096) so a corrupt entry cannot cascade, and
        reads the FULL file (double-indirect included) — the old audit
        truncated at single-indirect, producing false link-count errors."""
        inode = self.get_inode(ino)
        size = inode["size"]
        # Read fragment by fragment via block mapping (sparse = zeros).
        frags = {}
        for bi, frag in self.block_pointers(inode):
            frags[bi] = frag
        entries = []
        ok = True
        bad = ""
        nblk = (size + self.bsize - 1) // self.bsize if size else 0
        for bi in range(nblk):
            frag = frags.get(bi, 0)
            blk = self.read_frags(frag, self.bsize) if frag else bytes(self.bsize)
            # A directory block may hold entries that span the 512-byte
            # sector rounding but never cross a 4096 fragment on PS3 UFS2.
            # Parse per 4096-byte fragment.
            for foff in range(0, self.bsize, self.fsize):
                chunk = blk[foff:foff + self.fsize]
                # Trim to remaining file size for the last fragment.
                file_remain = size - (bi * self.bsize + foff)
                if file_remain <= 0:
                    break
                if file_remain < len(chunk):
                    chunk = chunk[:file_remain]
                ents, cok = self.parse_dir_block(chunk, bi * self.bsize + foff)
                entries.extend(ents)
                if not cok:
                    ok = False
                    bad = f"bad dir record in ino {ino} block {bi} frag-off {foff}"
        return entries, ok, bad

    def list_dir(self, ino: int):
        entries, ok, bad = self.read_dir(ino)
        return entries

    # ---------- allocation accounting (for editor) ----------
    def frag_alloc_state(self):
        """Load all CG free/inode bitmaps. Returns (cg_info list)."""
        return [self.cg_header(cg) for cg in range(self.ncg)]


def open_ufs_image(path, keys: dict, mode: str, writable: bool = False) -> Ps3Ufs:
    """Open a full-disk PS3 image file read-only view (writable only if requested)."""
    p = Path(path)
    total = p.stat().st_size
    # FileDrive opens r+b; for read-only browsing we still use it but never queue writes.
    drive = _ReadOnlyFileView(p) if not writable else M.FileDrive(str(p))
    return _open_with_drive(drive, p.stat().st_size // SECTOR, keys, mode, writable)


class _ReadOnlyFileView:
    """File-backed drive that refuses writes (defense in depth for read-only mounts)."""
    def __init__(self, path):
        self.f = open(path, "rb")

    def read(self, offset, length):
        self.f.seek(offset)
        data = self.f.read(length)
        if len(data) != length:
            raise UfsError(f"short image read at {offset}: got {len(data)} of {length} bytes")
        return data

    def write(self, offset, data):
        raise UfsError("read-only image mount: writes are disabled")

    def flush(self):
        pass

    def close(self):
        self.f.close()


def _open_with_drive(drive, total_sectors: int, keys: dict, mode: str, writable: bool) -> Ps3Ufs:
    try:
        # Probe partition table from sector 0 (decrypted).
        raw0_ct = drive.read(0, SECTOR)
        if len(raw0_ct) != SECTOR:
            raise UfsError("short partition-table read")
        pt = M.decrypt_blocks(raw0_ct, 0, mode, keys)
        entries = M.parse_ps3pt(pt, total_sectors)
        if not entries:
            raise UfsError("not a PS3 disk image (partition table invalid for this key/crypto)")
        ud = entries[1][0]
        return Ps3Ufs(drive, keys, mode, ud, total_sectors, writable=writable)
    except Exception:
        try:
            drive.close()
        except Exception:
            pass
        raise


def open_ufs_disk(disk_number: int, keys: dict, mode: str = "auto", writable: bool = False) -> Ps3Ufs:
    """Open a physical PS3 disk. Read-only unless writable=True (edit mode)."""
    if not M.is_admin():
        raise UfsError("raw disk access requires Administrator")
    info = M.drive_info(int(disk_number))
    total_sectors = info["bytes"] // SECTOR
    drive = M.RawDrive(int(disk_number), write=writable)
    # Auto-detect crypto from sector 0 like classify_disk.
    if mode == "auto":
        found = None
        for mt in ("nand", "nor"):
            if mt == "nand" and not keys.get("cbc"):
                continue
            if mt == "nor" and not keys.get("xts_data"):
                continue
            raw0 = drive.read(0, SECTOR)
            pt = M.decrypt_blocks(raw0, 0, mt, keys)
            ent = M.parse_ps3pt(pt, total_sectors)
            if ent:
                found = (mt, ent)
                break
        if not found:
            drive.close()
            raise UfsError("could not detect PS3 crypto mode from disk; pass nand|nor explicitly")
        mode, entries = found
    ud = None
    # Re-read PT with resolved mode (cheap, sector 0 only).
    raw0_ct = drive.read(0, SECTOR)
    pt = M.decrypt_blocks(raw0_ct, 0, mode, keys)
    entries = M.parse_ps3pt(pt, total_sectors)
    if not entries:
        drive.close()
        raise UfsError("PS3 partition table invalid with resolved crypto mode")
    ud = entries[1][0]
    return Ps3Ufs(drive, keys, mode, ud, total_sectors, writable=writable)
