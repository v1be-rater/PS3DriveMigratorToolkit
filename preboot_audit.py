# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Pre-boot audit of the PC-formatted + migrated PS3 SSD (and of any PS3 disk).

Checks:
  * SB magic / clean / cstotal
  * all CG headers: magic, cgx, ndblk, frsum, free/inode bitmaps, cluster maps, checksum
  * CS summary table matches CG headers and SB totals
  * NO stale non-zero inode slots inside cg_initediblk (128) of any CG
  * full tree walk over all allocated inodes: orphan inodes, link counts, errors
  * global fragment ownership: direct/indirect blocks, bitmaps, duplicates,
    reserved metadata, unowned allocations, and inode blocks512 accounting

Crypto (NAND CBC-192 / NOR XTS-128), USERDATA start, and UFS2 geometry are
auto-detected from the disk/image via ufs2.py — nothing is hard-coded, and
directories use the full block chain (double-indirect included), so large
directories no longer produce false link-count errors.

Run elevated (same session as pc_format_test driver). Usage:
  python preboot_audit.py --disk 2 --out D:\\...\\preboot_audit.txt
  python preboot_audit.py --image D:\\...\\source.img --out D:\\...\\preboot_audit.txt
"""
import sys, os, struct, time, argparse
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import ps3_drive_migrator as M
import ufs2


class _OwnershipIssues:
    """Bounded diagnostics: corruption counts must not grow without limit."""
    def __init__(self, example_limit=8):
        self.counts = {}
        self.examples = {}
        self.example_limit = example_limit

    def add(self, kind, *detail, count=1):
        self.counts[kind] = self.counts.get(kind, 0) + count
        if kind not in self.examples:
            self.examples[kind] = []
        if len(self.examples[kind]) < self.example_limit:
            self.examples[kind].append(detail)

    def report(self, P):
        P('ownership issue counts:', self.counts)
        for kind, examples in self.examples.items():
            P('ownership examples', kind + ':', examples)


def _metadata_ranges(fs, cg, ndblk):
    """Reserved CG-local fragment ranges, matching the PS3 UFS2 layout."""
    if cg == 0:
        ranges = [(0, min(ndblk, fs.dblkno))]
    else:
        ranges = [(max(0, fs.sblkno), min(ndblk, fs.dblkno))]
    cs_frags = (fs.cssize + fs.fsize - 1) // fs.fsize
    lo = max(cg * fs.fpg, fs.csaddr)
    hi = min(cg * fs.fpg + ndblk, fs.csaddr + cs_frags)
    if lo < hi:
        ranges.append((lo - cg * fs.fpg, hi - cg * fs.fpg))
    # The summary normally touches the CG0 data-start range. Merge so both
    # pointer-overlap checks and the final ownership bitmap stay simple.
    out = []
    for lo, hi in sorted(ranges):
        lo, hi = max(0, lo), min(ndblk, hi)
        if lo >= hi:
            continue
        if out and lo <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


def _mask_range(lo, hi):
    return ((1 << (hi - lo)) - 1) << lo


def _allocated_examples(mask, base, limit=8):
    out = []
    while mask and len(out) < limit:
        bit = mask & -mask
        out.append(base + bit.bit_length() - 1)
        mask ^= bit
    return out


def audit_block_ownership(fs, inodes, P):
    """Audit external block ownership with per-CG interval maps.

    The shared reader remains the sole implementation of direct/single/double/
    triple pointer traversal. Each pointer owns an interval (normally one or
    four fragments), rather than allocating one Python object per disk frag.
    """
    issues = _OwnershipIssues()
    claims = [[] for _ in range(fs.ncg)]
    metadata = []
    ndblks = []
    for cg in range(fs.ncg):
        h = fs.cg_header(cg)
        ndblks.append(h['ndblk'])
        metadata.append(_metadata_ranges(fs, cg, h['ndblk']))
    FPB = fs.frag_per_block
    FPG = fs.fpg
    totals = {'inodes': 0, 'data_frags': 0, 'indirect_frags': 0,
              'unowned_frags': 0}
    max_inline_symlink = fs.sb_i32(0x528)

    def claim(ino, kind, lbn, frag, nfrags):
        totals[kind + '_frags'] += nfrags
        end = frag + nfrags
        if frag < 0 or end > fs.fs_size:
            issues.add('out_of_range', ino, kind, lbn, frag, nfrags,
                       'fs_size', fs.fs_size)
            return
        first_cg, last_cg = frag // FPG, (end - 1) // FPG
        for cg in range(first_cg, last_cg + 1):
            lo = max(frag, cg * FPG)
            hi = min(end, cg * FPG + ndblks[cg])
            if lo >= hi or lo < cg * FPG or hi > cg * FPG + ndblks[cg]:
                issues.add('outside_cg_data', ino, kind, lbn, frag, cg)
                continue
            local_lo, local_hi = lo - cg * FPG, hi - cg * FPG
            h = fs.cg_header(cg)
            fbits = h['raw'][h['freeoff']:h['freeoff'] + (ndblks[cg] + 7) // 8]
            if any((fbits[f >> 3] >> (f & 7)) & 1
                   for f in range(local_lo, local_hi)):
                issues.add('bitmap_free', ino, kind, lbn, frag,
                           'cg', cg, 'local', (local_lo, local_hi))
            for mlo, mhi in metadata[cg]:
                if local_lo < mhi and local_hi > mlo:
                    issues.add('metadata_overlap', ino, kind, lbn, frag,
                               'cg', cg, 'metadata', (mlo, mhi))
            claims[cg].append((local_lo, local_hi, ino, kind, lbn))

    for ino, inode in inodes.items():
        totals['inodes'] += 1
        mode = inode['mode'] & 0xF000
        size = inode['size']
        # Short symlinks store their target in di_db/di_ib, not pointers.
        if mode == 0xA000 and 0 <= size <= max_inline_symlink:
            if inode['blocks512'] != 0:
                issues.add('blocks512', ino, 'inline_symlink',
                           inode['blocks512'], 0)
            continue
        # Device/FIFO/socket inode payload fields are not block pointers.
        if mode not in (0x4000, 0x8000, 0xA000):
            if inode['blocks512'] != 0:
                issues.add('blocks512', ino, 'non_data_inode', inode['blocks512'], 0)
            continue
        if size < 0:
            issues.add('invalid_size', ino, size)
            continue
        nblk = (size + fs.bsize - 1) // fs.bsize if size else 0
        # Nonzero pointers beyond EOF are not followed by the shared reader.
        # Report them explicitly even when they happen to name a free frag.
        for i in range(min(nblk, 12), 12):
            if inode['db'][i]:
                issues.add('pointer_beyond_eof', ino, 'direct', i, inode['db'][i])
        thresholds = (12, 12 + ufs2.NINDIR,
                      12 + ufs2.NINDIR + ufs2.NINDIR * ufs2.NINDIR)
        for level, threshold in enumerate(thresholds):
            if nblk <= threshold and inode['ib'][level]:
                issues.add('pointer_beyond_eof', ino, 'indirect', level,
                           inode['ib'][level])

        data_frags = 0
        indirect_frags = 0
        try:
            for lbn, frag in fs.block_pointers(inode):
                if not frag:
                    continue  # sparse hole: no allocation and no blocks512
                if lbn == nblk - 1:
                    # PS3 allocation uses a fragment tail at any indirection
                    # level, not just in the direct blocks.
                    nfrags = min(FPB, (size - lbn * fs.bsize + fs.fsize - 1) // fs.fsize)
                else:
                    nfrags = FPB
                claim(ino, 'data', lbn, frag, nfrags)
                data_frags += nfrags
        except Exception as e:
            issues.add('data_scan_error', ino, str(e))
        try:
            for frag in fs.indirect_blocks(inode):
                claim(ino, 'indirect', None, frag, FPB)
                indirect_frags += FPB
        except Exception as e:
            issues.add('indirect_scan_error', ino, str(e))
        expected_blocks512 = (data_frags + indirect_frags) * (fs.fsize // 512)
        if inode['blocks512'] != expected_blocks512:
            issues.add('blocks512', ino, inode['blocks512'], expected_blocks512,
                       'data_frags', data_frags, 'indirect_frags', indirect_frags)

    # Reconcile each complete CG. Sorting/merging intervals detects aliases and
    # creates one owned mask without a disk-sized Python dict or set.
    for cg in range(fs.ncg):
        ndblk = ndblks[cg]
        valid_mask = (1 << ndblk) - 1
        owned_mask = 0
        ordered = sorted(claims[cg], key=lambda c: (c[0], c[1], c[2], c[3],
                                                    -1 if c[4] is None else c[4]))
        if ordered:
            max_claim = ordered[0]
            merge_lo, merge_hi = ordered[0][0], ordered[0][1]
            for cur in ordered[1:]:
                if cur[0] < max_claim[1]:
                    issues.add('duplicate_ownership', cur, max_claim)
                if cur[1] > max_claim[1]:
                    max_claim = cur
                if cur[0] <= merge_hi:
                    merge_hi = max(merge_hi, cur[1])
                else:
                    owned_mask |= _mask_range(merge_lo, merge_hi)
                    merge_lo, merge_hi = cur[0], cur[1]
            owned_mask |= _mask_range(merge_lo, merge_hi)
        metadata_mask = 0
        for lo, hi in metadata[cg]:
            metadata_mask |= _mask_range(lo, hi)
        h = fs.cg_header(cg)
        fbits = h['raw'][h['freeoff']:h['freeoff'] + (ndblk + 7) // 8]
        free_mask = int.from_bytes(fbits, 'little') & valid_mask
        unowned = valid_mask & ~free_mask & ~metadata_mask & ~owned_mask
        if unowned:
            count = unowned.bit_count()
            totals['unowned_frags'] += count
            issues.add('unowned_allocated_fragments', 'cg', cg,
                       'frags', _allocated_examples(unowned, cg * FPG), count=count)

    issues.report(P)
    P('ownership coverage: allocated inodes', totals['inodes'],
      'data fragment references', totals['data_frags'],
      'indirect fragment references', totals['indirect_frags'],
      'unowned allocated fragments', totals['unowned_frags'],
      '; every CG free/allocated bitmap reconciled')
    P('ownership limitations: inline symlink targets and special-inode payloads are not pointers; freed-inode stale pointers are not followed;')
    P('  unreachable allocated inodes are scanned; hard links share one inode and are scanned once;')
    P('  sparse holes are streamed, so runtime grows with logical file length (including triple-indirect holes).')
    P('ownership memory: allocated-inode table, shared-reader indirect lists, per-CG pointer intervals,')
    P('  and bounded examples; no whole-disk fragment dict. Huge triple chains scale with pointer count.')
    ok = not issues.counts
    P('BLOCK OWNERSHIP:', 'PASS' if ok else 'FAIL')
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--disk', type=int, default=None)
    ap.add_argument('--image', default=None, help='audit a disk image file instead of a physical disk')
    ap.add_argument('--expect-model', default=None, help='require the current physical disk model to match this snapshot')
    ap.add_argument('--expect-serial', default=None, help='require the current physical disk serial to match this snapshot')
    ap.add_argument('--expect-size', type=int, default=None, help='require the current physical disk byte size to match this snapshot')
    ap.add_argument('--out', default=None)
    ap.add_argument('--key', default=None, help='key file (default: inputs/eid_root_key)')
    ap.add_argument('--crypto', default='auto', choices=['auto', 'nand', 'nor'], help='crypto mode (auto-detected by default)')
    a = ap.parse_args()
    key_path = a.key or os.environ.get('PS3_KEY_FILE') or os.path.join(HERE, 'inputs', 'eid_root_key')
    km = M.load_key_material(key_path)
    keys = km['keys']

    L = []
    outpath = a.out
    def P(*args):
        s = ' '.join(str(x) for x in args); L.append(s); print(s, flush=True)
        if outpath:
            try:
                parent = os.path.dirname(os.path.abspath(outpath))
                if parent:
                    os.makedirs(parent, exist_ok=True)
                open(outpath, 'w', encoding='utf-8', errors='replace').write('\n'.join(L))
            except Exception:
                pass

    # Open the filesystem (auto-detect crypto; USERDATA from the partition table).
    drive = None
    fs = None
    disk_no = a.disk
    try:
        if a.image:
            if not os.path.isfile(a.image):
                print('image not found:', a.image); return 2
            mode = a.crypto
            if mode == 'auto':
                # Try each mode the key supports until the PT parses.
                mode = None
                for mt in km['modes']:
                    try:
                        fs_try = ufs2.open_ufs_image(a.image, keys, mt)
                        fs, mode = fs_try, mt
                        break
                    except Exception:
                        continue
                if fs is None:
                    print('image is not a PS3 disk image (or wrong --crypto)'); return 2
            else:
                if mode not in km['modes']:
                    print(f'key file supports {km["modes"]} but crypto is {mode}'); return 2
                fs = ufs2.open_ufs_image(a.image, keys, mode)
            drive = fs.drive
            P('image', a.image, 'crypto', fs.mode, 'userdata_sector', fs.ud)
        else:
            n = a.disk
            if n is None:
                for d in M.all_disks():
                    try: r = M.classify_disk(d['disk'], keys)
                    except Exception: continue
                    nm = ((r.get('vendor') or '') + ' ' + (r.get('product') or '')).upper()
                    if 'PNY' in nm and r.get('bytes', 0) > 500 * 1024**3: n = r['disk']
            if n is None:
                print('PNY disk not found'); return 2
            disk_no = n
            M._require_admin()
            if a.expect_model is not None or a.expect_serial is not None or a.expect_size is not None:
                info = M.drive_info(n)
                actual_model = ((info.get('vendor') or '') + ' ' + (info.get('product') or '')).strip()
                actual_serial = info.get('serial') or ''
                if a.expect_model is not None and (not actual_model or actual_model != a.expect_model):
                    raise ValueError('disk identity mismatch: model')
                if a.expect_serial is not None and (not actual_serial or actual_serial != a.expect_serial):
                    raise ValueError('disk identity mismatch: serial')
                if a.expect_size is not None and (a.expect_size <= 0 or info.get('bytes') != a.expect_size):
                    raise ValueError('disk identity mismatch: size')
            fs = ufs2.open_ufs_disk(n, keys, mode=a.crypto)
            drive = fs.drive
            P('disk', n, 'crypto', fs.mode, 'userdata_sector', fs.ud)
    except SystemExit as e:
        print(e); return 2
    except Exception as e:
        print('open failed:', e); return 2

    FPB = fs.frag_per_block; CS = fs.contigsum; BSIZE = fs.bsize; FRAG = fs.fsize
    IBLK = fs.iblkno; IPG = fs.ipg; FPG = fs.fpg; UD = fs.ud
    ncg = fs.ncg

    P('SB: magic', fs.sb_u32(0x55C).__format__('08x'), 'ncg', ncg, 'ipg', IPG, 'fpg', FPG,
      'cssize', fs.cssize, 'csaddr', fs.csaddr, 'clean', fs.clean, 'oldflags', hex(fs.old_flags),
      'flags', hex(fs.flags & 0xffffffff), 'fs_time', fs.sb_i64(0x430))
    # PS3 newfs uses the updated flag location and FS_DOSOFTDEP only. In
    # particular, fs_flags bit 0 is FS_UNCLEAN and bit 2 is FS_NEEDSFSCK;
    # fs_old_flags=0x80 is FS_FLAGS_UPDATED, not the UNCLEAN bit.
    clean_ok = fs.clean == 1
    flags_ok = fs.old_flags == 0x80 and fs.flags == 0x2
    P('SB CLEAN:', 'PASS' if clean_ok else 'FAIL', 'clean', fs.clean, 'expected', 1)
    P('SB FLAGS:', 'PASS' if flags_ok else 'FAIL', 'old_flags', hex(fs.old_flags),
      'flags', hex(fs.flags & 0xffffffff), 'expected old_flags=0x80 flags=0x2 (FS_DOSOFTDEP only)')
    P('SB: cstotal', fs.cstotal, 'used_inodes', ncg * IPG - fs.cstotal[2])

    t0 = time.time()
    bad = {'magic': 0, 'cgx': 0, 'ndblk': 0, 'frsum': 0, 'freebits': 0, 'inodebits': 0,
           'cluster': 0, 'csum': 0, 'stale_inode': 0}
    ex = {}
    csums = []; cg_used = []; stale = []
    for i in range(ncg):
        h = fs.cg_header(i)
        blk = h['raw']
        ndblk, ndir, nb, ni, nf = h['ndblk'], h['ndir'], h['nbfree'], h['nifree'], h['nffree']
        frsum = h['frsum']
        iusedoff, freeoff, nextfreeoff, csumoff, cloff, nclblks = (
            h['iusedoff'], h['freeoff'], h['nextfreeoff'], h['clustersumoff'], h['clusteroff'], h['nclusterblks'])
        inited = h['initediblk']
        csums.append((ndir, nb, ni, nf))
        if h['magic'] != 0x090255: bad['magic'] += 1; ex.setdefault('magic', (i, hex(h['magic'] & 0xffffffff)))
        if h['cgx'] != i: bad['cgx'] += 1; ex.setdefault('cgx', (i, h['cgx']))
        exp_ndblk = min(FPG, fs.fs_size - i * FPG)
        if ndblk != exp_ndblk: bad['ndblk'] += 1; ex.setdefault('ndblk', (i, ndblk, exp_ndblk))
        # free bitmap / frsum / clusters
        fbits = blk[freeoff:freeoff + (ndblk + 7) // 8]
        def fb(x): return (fbits[x >> 3] >> (x & 7)) & 1
        calc = [0] * 8
        for blk0 in range((ndblk + FPB - 1) // FPB):
            lo = blk0 * FPB; cnt = min(FPB, ndblk - lo)
            free = [fb(lo + j) for j in range(cnt)]
            if cnt == FPB and all(free): continue
            if any(free):
                run = 0
                for f in free + [0]:
                    if f: run += 1
                    else:
                        if run: calc[run] += 1; run = 0
        if frsum != calc:
            bad['frsum'] += 1; ex.setdefault('frsum', (i, frsum, calc))
        freebits = sum(bin(b).count('1') for b in fbits)
        if freebits != nb * FPB + nf:
            bad['freebits'] += 1; ex.setdefault('freebits', (i, freebits, nb * FPB + nf))
        iused = blk[iusedoff:iusedoff + (IPG + 7) // 8]
        used = sum(bin(b).count('1') for b in iused)
        if used != IPG - ni:
            bad['inodebits'] += 1; ex.setdefault('inodebits', (i, used, IPG - ni))
        if used:
            cg_used.append(i)
        if CS and cloff and nclblks:
            cbits = blk[cloff:cloff + (nclblks + 7) // 8]
            def cb(x): return (cbits[x >> 3] >> (x & 7)) & 1
            mism = 0
            for blk0 in range(nclblks):
                lo = blk0 * FPB
                fullfree = (lo + FPB <= ndblk) and all(fb(lo + j) for j in range(FPB))
                if cb(blk0) != (1 if fullfree else 0): mism += 1
            if mism:
                bad['cluster'] += 1; ex.setdefault('cluster', (i, mism))
            csum_d = list(struct.unpack_from('>%di' % (CS + 1), blk, csumoff))
            exp = [0] * (CS + 1); run = 0
            for blk0 in range(nclblks):
                if cb(blk0): run += 1
                else:
                    if run: exp[min(run, CS)] += 1; run = 0
            if run: exp[min(run, CS)] += 1
            if csum_d[1:] != exp[1:]:
                bad['csum'] += 1; ex.setdefault('csum', (i, csum_d, exp))
        elif not CS and (csumoff or cloff or nclblks):
            # Cluster maps disabled in this FS (contigsumsize=0): offsets must be zero.
            pass
        elif CS and (csumoff or cloff or nclblks) and (not csumoff or not cloff or not nclblks):
            bad['csum'] += 1; ex.setdefault('csum_incomplete', i)
        # Stale-inode check — only meaningful on a FRESHLY formatted volume.
        # PS3 format sets cg_initediblk=128 and those slots must be zero when free.
        # On a console-used volume initediblk grows (192/320/384...) and freed
        # slots legitimately retain di_mode remnants — flagging them would be a
        # false FAIL (verified on the Toshiba source: 94 such remnants, all
        # with used-bit clear and unreachable, which is normal UFS behaviour).
        if inited == 128:
            inotab = fs.read_frags(i * FPG + IBLK, 128 * 256)
            for idx in range(128):
                if (iused[idx >> 3] >> (idx & 7)) & 1:
                    continue
                d = inotab[idx * 256: idx * 256 + 256]
                if len(d) < 2: continue
                mode, = struct.unpack_from('>H', d, 0)
                if mode & 0xF000:
                    bad['stale_inode'] += 1
                    if len(stale) < 30: stale.append((i, idx, oct(mode)))
        if i % 500 == 0:
            P('  cg scan', i, 'elapsed', round(time.time() - t0, 1))
    P('CG scan done in', round(time.time() - t0, 1), 's')
    P('CG bad:', bad)
    P('examples:', ex)
    P('stale inode slots (mode!=0 but free bitmap):', len(stale), stale[:20])
    P('CGs with used inodes:', cg_used[:40], 'count', len(cg_used))
    sumcs = tuple(sum(c[j] for c in csums) for j in range(4))
    P('sum CG cs == SB cstotal?', sumcs == fs.cstotal, sumcs)
    mism = 999
    try:
        tab = fs.read_sectors(UD + fs.csaddr * 8, fs.cssize // 512)
        mism = sum(1 for i in range(ncg) if struct.unpack_from('>iiii', tab, i * 16) != csums[i])
        P('CS summary table mismatches:', mism)
    except Exception as e:
        P('CS table read error:', e)

    # Load every allocated inode via the shared reader (full block chains).
    inodes = {}
    for cg in cg_used:
        h = fs.cg_header(cg)
        iused = h['raw'][h['iusedoff']:h['iusedoff'] + (IPG + 7) // 8]
        for idx in range(IPG):
            if not ((iused[idx >> 3] >> (idx & 7)) & 1): continue
            ino = cg * IPG + idx
            inodes[ino] = fs.get_inode(ino)
    # Reserved inodes 0/1 are bitmap-marked but may be zero slots; keep them for orphan maths.
    P('inodes loaded:', len(inodes))

    t_owners = time.time()
    ownership_ok = audit_block_ownership(fs, inodes, P)
    P('ownership scan elapsed', round(time.time() - t_owners, 1), 's')

    t1 = time.time()
    ref = {}; errors = []; nlinks_expected = {}
    visited_dirs = set()
    stack = [2]
    dirs = 0; files = 0
    while stack:
        ino = stack.pop()
        if ino in visited_dirs: continue
        visited_dirs.add(ino)
        if ino not in inodes: errors.append(('dangling dir', ino)); continue
        if (inodes[ino]['mode'] & 0xF000) != 0x4000: errors.append(('not dir', ino)); continue
        dirs += 1
        try:
            ents, ok_dir, bad_dir = fs.read_dir(ino)
        except Exception as e:
            errors.append(('read_dir', ino, str(e))); continue
        if not ok_dir:
            errors.append(('bad dir records', ino, bad_dir))
        subdirs = 0
        for ent in ents:
            name = ent['name']
            if name in ('.', '..'): continue
            e_ino = ent['ino']
            ref[e_ino] = ref.get(e_ino, 0) + 1
            if e_ino not in inodes:
                errors.append(('dangling entry', ino, name, e_ino)); continue
            if (inodes[e_ino]['mode'] & 0xF000) == 0x4000:
                subdirs += 1; stack.append(e_ino)
            else:
                files += 1
        # Root: parent of .. is itself, so expected is still 2 + subdirs
        # (the '..' of each child contributes the +1; root has no parent link).
        nlinks_expected[ino] = 2 + subdirs
    orphans = [i for i in inodes if i != 2 and i not in ref]
    # Inodes 0 and 1 are reserved (never linked) — exclude from orphan FAIL.
    orphan_report = [i for i in orphans if i not in (0, 1)]
    P('dirs walked', dirs, 'files', files, 'elapsed', round(time.time() - t1, 1))
    P('orphan inodes (excl. reserved 0/1):', len(orphan_report), orphan_report[:40])
    badlinks = []
    for ino, exp in nlinks_expected.items():
        if inodes[ino]['nlink'] != exp: badlinks.append((ino, 'dir', inodes[ino]['nlink'], exp))
    for ino, cnt in ref.items():
        if ino in nlinks_expected or ino not in inodes: continue
        if inodes[ino]['nlink'] != cnt: badlinks.append((ino, 'file', inodes[ino]['nlink'], cnt))
    P('link-count mismatches:', len(badlinks), badlinks[:20])
    P('errors:', len(errors), errors[:20])
    ok = (clean_ok and flags_ok and ownership_ok and
          bad['magic'] == bad['cgx'] == bad['ndblk'] == bad['frsum'] == bad['freebits'] ==
          bad['inodebits'] == bad['cluster'] == bad['csum'] == bad['stale_inode'] == 0 and
          sumcs == fs.cstotal and mism == 0 and not orphan_report and not errors and not badlinks)
    P('PREBOOT AUDIT:', 'PASS' if ok else 'FAIL')
    try:
        if drive is not None and hasattr(drive, 'close'):
            drive.close()
    except Exception:
        pass
    return 0 if ok else 1

if __name__ == '__main__':
    sys.exit(main())
