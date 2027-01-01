# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""PC-format test driver: format the PNY SSD on the PC (reshaped PS3 layout) and
re-run the migration from the 80GB backup image, in one elevated session.

Run through pc_format_test.cmd (as Administrator) so no further UAC prompts appear.
"""
import os, sys, time, subprocess
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ps3_drive_migrator as M

PY = sys.executable
TOOL = os.path.join(HERE, 'ps3_drive_migrator.py')
AUDIT = os.path.join(HERE, 'preboot_audit.py')
KEY = os.environ.get('PS3_KEY', os.path.join(HERE, 'inputs', 'eid_root_key'))
REG = os.environ.get('PS3_REGISTRY', os.path.join(HERE, 'inputs', 'xRegistry.sys'))
SRC_IMG = os.environ.get('PS3_SOURCE_IMAGE', os.path.join(HERE, 'inputs', 'source.img'))
BASE_SESS = os.environ.get('PS3_SESSION_BASE', os.path.join(HERE, 'sessions'))
WANT_SERIAL = os.environ.get('PS3_TARGET_SERIAL', '')


def log(msg):
    print(msg, flush=True)


def run_stream(args, logpath):
    log('')
    log('$ ' + ' '.join(args))
    with open(logpath, 'w', encoding='utf-8', errors='replace') as lf:
        lf.write('CMD: ' + ' '.join(args) + '\n\n'); lf.flush()
        env = dict(os.environ); env['PYTHONUNBUFFERED'] = '1'
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, errors='replace', cwd=HERE, env=env)
        for line in p.stdout:
            sys.stdout.write(line); sys.stdout.flush()
            lf.write(line); lf.flush()
        rc = p.wait()
        lf.write('\n[driver] exit code %d\n' % rc); lf.flush()
    return rc


def find_pny():
    keys = M.load_key_material(KEY)['keys']
    rows = []
    for d in M.all_disks():
        try:
            rows.append(M.classify_disk(d['disk'], keys))
        except Exception as exc:
            rows.append({**d, 'kind': 'error', 'prepared': False, 'error': str(exc)})
    log('Disks:')
    M.print_disk_table(rows, None)
    cands = []
    for r in rows:
        if WANT_SERIAL and (r.get('serial') or '') == WANT_SERIAL:
            if r.get('bytes', 0) > 500 * 1024**3:
                cands.append(r)
    if not cands:
        for r in rows:
            name = ((r.get('vendor') or '') + ' ' + (r.get('product') or '')).strip()
            if 'PNY' in name.upper() and r.get('bytes', 0) > 500 * 1024**3:
                cands.append(r)
    if len(cands) != 1:
        log('ERROR: expected exactly one PNY SSD, found %d: %s' % (len(cands), [c['disk'] for c in cands]))
        return None
    return cands[0]


def main():
    if not M.is_admin():
        log('ERROR: not running as Administrator. Right-click pc_format_test.cmd -> Run as administrator.')
        return 2
    log('=== PS3 PC-format + migration test  (%s) ===' % datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    if not os.path.isfile(SRC_IMG):
        log('ERROR: source image missing: ' + SRC_IMG); return 2
    for pth in (KEY, REG):
        if not os.path.isfile(pth):
            log('ERROR: missing ' + pth); return 2

    pny = find_pny()
    if not pny:
        return 2
    n = int(pny['disk'])
    log('')
    log('Target: disk %d  %s %s  serial=%s  size=%.2f GB  bus=%s' % (
        n, pny.get('vendor', ''), pny.get('product', ''), pny.get('serial', ''),
        pny.get('bytes', 0) / 1e9, pny.get('bus', '')))
    if pny.get('bus', '').upper() != 'USB':
        if os.environ.get('PS3_ALLOW_INTERNAL_TARGET') != '1':
            log('ERROR: target is not a USB disk - refusing to touch it. '
                'Set PS3_ALLOW_INTERNAL_TARGET=1 to allow an internal destination.'); return 2

    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    sess = os.path.join(BASE_SESS, 'pcformat-' + stamp)
    mig_sess = os.path.join(sess, 'migrate')
    os.makedirs(sess, exist_ok=True)
    log('Session: ' + sess)

    # ---- step 1: PC format (partition table + fresh UFS2 + VFLASH/CACHE from source image) ----
    log('')
    log('===== STEP 1/3: prepare-dest (PC format of the SSD) =====')
    rc = run_stream([PY, '-u', TOOL, 'prepare-dest', '--dest', str(n),
                     '--source-image', SRC_IMG, '--key', KEY, '--crypto', 'nand', '--force'],
                    os.path.join(sess, 'prepare.log'))
    if rc != 0:
        log('STEP 1 FAILED (exit %d). Stopping.' % rc); return 3

    # ---- step 2: migrate from the backup image into the freshly PC-formatted SSD ----
    log('')
    log('===== STEP 2/3: migrate (copy the 80GB backup onto the PC-formatted SSD) =====')
    rc = run_stream([PY, '-u', TOOL, 'migrate', '--source-image', SRC_IMG, '--dest', str(n),
                     '--key', KEY, '--registry', REG, '--session', mig_sess, '--yes', '--verify'],
                    os.path.join(sess, 'migrate.log'))
    if rc != 0:
        log('STEP 2 FAILED (exit %d). See %s' % (rc, os.path.join(sess, 'migrate.log'))); return 4

    # ---- step 3: pre-boot filesystem audit (no console boot yet) ----
    log('')
    log('===== STEP 3/3: pre-boot filesystem audit =====')
    audit_out = os.path.join(sess, 'preboot_audit.txt')
    rc = run_stream([PY, '-u', AUDIT, '--disk', str(n), '--out', audit_out],
                    os.path.join(sess, 'audit.log'))
    if rc != 0:
        log('STEP 3 FAILED (exit %d). See %s' % (rc, os.path.join(sess, 'audit.log'))); return 5

    log('')
    log('===== ALL DONE: PC format + migration + verify + pre-boot audit succeeded =====')
    log('Logs: ' + sess)
    log('Next: disconnect the SSD safely, put it into the PS3, boot and test.')
    return 0


if __name__ == '__main__':
    try:
        rc = main()
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else 2
    except Exception as exc:
        import traceback; traceback.print_exc()
        rc = 9
    print('\n[driver] final exit code:', rc)
    sys.exit(rc)
