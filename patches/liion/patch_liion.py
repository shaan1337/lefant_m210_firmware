#!/usr/bin/env python3
"""
Repack the Lefant M210 (K2) W800 app image for a 4S Li-Ion pack.

Reads the original artifacts from ../unpacked/ (read-only) and writes all
outputs into this directory. The original disassembly/ELF/bins are not modified.

Usage:
    python3 patch_liion.py --capacity-mah 2700 --no-ota

--capacity-mah is the USABLE pack capacity in mAh at the selected CV/cutoff,
not the nominal cell capacity. For a 4S1P pack, series cells do NOT add mAh:
4 x 3000 mAh cells = a 3000 mAh nominal pack. Use a measured usable value
(e.g. ~2700 mAh at a 16.6 V CV and ~3.0 V/cell cutoff). The default 2000 mAh
is intentionally conservative and will make the gauge report empty early.

Assumes the vendor C-SKY toolchain is available; set CSKY_BIN if not:
    export CSKY_BIN=/path/to/csky-elfabiv2/bin
"""
import argparse
import os, re, struct, subprocess, tempfile, hashlib, sys

HERE = os.path.dirname(os.path.abspath(__file__))
UNPACK = os.path.normpath(os.path.join(HERE, '..', 'unpacked'))
ORIG_IMAGE = os.path.join(UNPACK, 'app_image.bin')
ORIG_CODE  = os.path.join(UNPACK, 'app.bin')
ORIG_FLASH = os.path.join(UNPACK, '..', 'flashdump_2026-12-27_12-40-03.bin')
CODE_VA    = 0x080D0400
CODE_OFF   = 0x400
CODE_LEN   = 0x7E000
IMG_LEN    = CODE_OFF + CODE_LEN
CAPACITY_TABLE_VA = 0x0814DE0C
OTA_START_VA = 0x08127398
OTA_START_OLD = bytes.fromhex('d114036d')
OTA_START_NEW = bytes.fromhex('01303c78')
CAPACITY_TABLE_OLD = (130.0, 160.0, 220.0, 390.0, 450.0, 500.0, 700.0,
                      900.0, 1100.0, 1250.0, 1400.0, 1550.0, 1700.0)
OLD_FULL_CAPACITY_MAH = 1700.0
WORK       = os.path.join(HERE, 'work')
CSKY_BIN   = os.environ.get('CSKY_BIN', 'csky-elfabiv2/bin')
AS         = os.path.join(CSKY_BIN, 'as')
OBJCOPY    = os.path.join(CSKY_BIN, 'objcopy')
OBJDUMP    = os.path.join(CSKY_BIN, 'objdump')

# ---------------------------------------------------------------------------
# Battery profile.  All voltages in mV, current in mA.
# Voltage scale measured in firmware: 6.8481 mV/LSB.  Current: 0.7673 mA/LSB.
# ---------------------------------------------------------------------------
V_SCALE = 6.8481
I_SCALE = 0.7673

PATCH_CURRENT = False   # set True to also patch CC target / OC thresholds

PROFILE = dict(
    cv_mv           = 16600,   # CV target, 4.15 V/cell (use 16800 for 4.20 V/cell)
    cv_low_mv       = 16500,   # CV band lower
    cv_high_mv      = 16700,   # CV band upper
    cc_band_high_mv = 16850,   # CC -> CV detection band upper (4.2125 V/cell)
    trickle_mv      = 12000,   # below this: trickle (3.0 V/cell)
    low_force_mv    = 11000,   # force-charge threshold (2.75 V/cell)
    retry_mv        = 12800,   # keep original 1870 (3.20 V/cell)
    ov_foldback_mv  = 16800,   # 4.20 V/cell
    ov_hard_mv      = 16900,   # 4.225 V/cell
    ov_error_mv     = 17000,   # 4.25 V/cell
    no_bat_mv       = 5000,    # keep original 730
    pon_no_bat_mv   = 8000,    # keep original 1168
    cc_target_ma    = 800,     # keep original 1042 (~0.80 A)
    oc_ma           = 1100,    # keep original 1434 (~1.10 A)
)

def raw(mv):
    return int(round(mv / V_SCALE))

def raw_i(ma):
    return int(round(ma / I_SCALE))

def f32(x):
    return struct.pack('<f', float(x))

def crc_raw(buf, crc=0xFFFFFFFF):
    for b in buf:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ (0xEDB88320 if (crc & 1) else 0)
    return crc & 0xFFFFFFFF

_cache = {}
def assemble(text):
    if text in _cache:
        return _cache[text]
    with tempfile.TemporaryDirectory() as td:
        s = os.path.join(td, 'a.s'); o = os.path.join(td, 'a.o'); b = os.path.join(td, 'a.bin')
        open(s, 'w').write('.text\n.globl _start\n_start:\n\t%s\n' % text)
        r = subprocess.run([AS, '-o', o, s], capture_output=True, text=True)
        if r.returncode:
            raise SystemExit('as failed for %r: %s' % (text, r.stderr))
        subprocess.run([OBJCOPY, '-O', 'binary', '-j', '.text', o, b], check=True)
        data = open(b, 'rb').read()
    _cache[text] = data
    return data

# old instruction text, new instruction text, description
V = {k: raw(v) for k, v in PROFILE.items() if k.endswith('_mv')}
I = {k: raw_i(v) for k, v in PROFILE.items() if k.endswith('_ma')}
del V['retry_mv'], V['no_bat_mv'], V['pon_no_bat_mv']   # kept unchanged

INT_PATCHES = [
    (0x080F5C36, 'cmplti r3, 1242', 'cmplti r3, %d' % V['low_force_mv'],  'low/force-charge threshold'),
    (0x080F5EDC, 'cmplti r0, 1242', 'cmplti r0, %d' % V['low_force_mv'],  'low/force-charge threshold (state 15)'),
    (0x080F6A2C, 'cmplti r0, 1242', 'cmplti r0, %d' % V['low_force_mv'],  'low/force-charge threshold (state 7/15)'),
    (0x080F6122, 'subi r3, r3, 1563', 'subi r3, r3, %d' % V['trickle_mv'], 'trickle band lower'),
    (0x080F6170, 'cmplti r3, 1563', 'cmplti r3, %d' % V['trickle_mv'],     'trickle/CC split'),
    (0x080F6128, 'cmphsi r3, 613', 'cmphsi r3, %d' % (raw(PROFILE['cc_band_high_mv']) - V['trickle_mv']), 'trickle band upper'),
    (0x080F6178, 'cmplti r3, 2088', 'cmplti r3, %d' % V['cv_low_mv'],      'CV band lower'),
    (0x080F6180, 'cmplti r3, 2108', 'cmplti r3, %d' % V['cv_high_mv'],     'CV band upper'),
    (0x080F61E4, 'subi r3, r3, 2103', 'subi r3, r3, %d' % V['cv_mv'],      'CC band lower / CV target'),
    (0x080F61EA, 'cmphsi r3, 73', 'cmphsi r3, %d' % (raw(PROFILE['cc_band_high_mv']) - V['cv_mv']), 'CC band upper'),
    (0x080F6718, 'cmplti r3, 2103', 'cmplti r3, %d' % V['cv_mv'],          'CV regulation target'),
    (0x080F5B4A, 'cmplti r3, 2168', 'cmplti r3, %d' % V['ov_foldback_mv'], 'OV foldback'),
    (0x080F5CB0, 'cmplti r2, 2168', 'cmplti r2, %d' % V['ov_foldback_mv'], 'OV foldback'),
    (0x080F64AE, 'cmplti r2, 2168', 'cmplti r2, %d' % V['ov_foldback_mv'], 'OV foldback'),
    (0x080F5CBE, 'cmplti r2, 2176', 'cmplti r2, %d' % V['ov_hard_mv'],     'OV hard'),
    (0x080F6842, 'cmplti r0, 2176', 'cmplti r0, %d' % V['ov_hard_mv'],     'OV hard'),
    (0x080F621E, 'cmplti r3, 2191', 'cmplti r3, %d' % V['ov_hard_mv'],     'high-voltage detect'),
    (0x080F6B24, 'cmplti r3, 2191', 'cmplti r3, %d' % V['ov_hard_mv'],     'high-voltage detect'),
    (0x080F6674, 'cmplti r3, 2205', 'cmplti r3, %d' % V['ov_error_mv'],    'OV error'),
    (0x080F6ED2, 'cmplti r3, 2205', 'cmplti r3, %d' % V['ov_error_mv'],    'OV error'),
    (0x080F757E, 'cmplti r3, 2308', 'cmplti r3, %d' % V['ov_hard_mv'],     'battery-task high-current OV backstop'),
    (0x080F75B4, 'cmplti r2, 2308', 'cmplti r2, %d' % V['ov_hard_mv'],     'battery-task high-current OV backstop'),
    (0x080F77F8, 'cmplti r2, 2308', 'cmplti r2, %d' % V['ov_hard_mv'],     'battery-task high-current OV backstop'),
]

if PATCH_CURRENT:
    ct = I['cc_target_ma']; oc = I['oc_ma']
    INT_PATCHES += [
        (0x080F630A, 'movi r2, 1042', 'movi r2, %d' % ct, 'CC target'),
        (0x080F69CA, 'movi r3, 1042', 'movi r3, %d' % ct, 'CC target'),
        (0x080F6CC2, 'movi r2, 1042', 'movi r2, %d' % ct, 'CC target'),
        (0x080F6E4E, 'movi r2, 1042', 'movi r2, %d' % ct, 'CC target'),
        (0x080F5AF0, 'cmplti r1, 1434', 'cmplti r1, %d' % oc, 'over-current foldback'),
        (0x080F7564, 'cmplti r3, 1434', 'cmplti r3, %d' % oc, 'over-current foldback'),
    ]

# literal-pool float patches: (VA, old word, new float, description)
FLOAT_PATCHES = [
    (0x080F63CC, 0x4508E637, V['ov_hard_mv'],  'state-2 high/near-full reference (was 15.0 V)'),
    (0x080F67F8, 0x45036C5E, V['cv_mv'],       'CV regulation target (was 14.40 V)'),
    (0x080F6C00, 0x4509CFDC, V['ov_error_mv'], 'high-voltage foldback reference (was 15.10 V)'),
]


def parse_args():
    ap = argparse.ArgumentParser(description='Patch the stock M210 W800 app for a 4S Li-Ion pack')
    ap.add_argument(
        '--no-ota',
        action='store_true',
        help='Stub the Tuya OTA start handler so OTA sessions cannot start. '
             'Recommended for the Li-Ion build.',
    )
    ap.add_argument(
        '--capacity-mah',
        type=int,
        default=2000,
        help='USABLE pack capacity in mAh at the selected CV/cutoff. This is NOT the '
             'nominal cell capacity: for a 4S1P pack, series cells do not add mAh '
             '(4 x 3000 mAh cells = 3000 mAh nominal). Use a measured usable value; '
             'default 2000 is conservative and will report empty early.',
    )
    return ap.parse_args()


def main():
    args = parse_args()
    if not 500 <= args.capacity_mah <= 20000:
        raise SystemExit('--capacity-mah must be a plausible usable capacity (500..20000 mAh)')
    os.makedirs(WORK, exist_ok=True)
    image = bytearray(open(ORIG_IMAGE, 'rb').read())
    code = open(ORIG_CODE, 'rb').read()
    assert len(image) == IMG_LEN, (len(image), IMG_LEN)
    assert len(code) == CODE_LEN

    report = []
    for va, old, new, desc in INT_PATCHES:
        off = va - CODE_VA
        old_b = assemble(old)
        new_b = assemble(new)
        cur = code[off:off+len(old_b)]
        if cur != old_b:
            raise SystemExit('old bytes mismatch @%08x: file=%s asm=%s' %
                             (va, cur.hex(), old_b.hex()))
        if len(new_b) != len(old_b):
            raise SystemExit('size change @%08x: %d -> %d' % (va, len(old_b), len(new_b)))
        image[CODE_OFF+off:CODE_OFF+off+len(new_b)] = new_b
        report.append((va, off, old, new, desc, cur.hex(), new_b.hex()))

    for va, oldw, newv, desc in FLOAT_PATCHES:
        off = va - CODE_VA
        cur = struct.unpack('<I', code[off:off+4])[0]
        if cur != oldw:
            raise SystemExit('float word mismatch @%08x: %08x != %08x' % (va, cur, oldw))
        nb = f32(newv)
        image[CODE_OFF+off:CODE_OFF+off+4] = nb
        report.append((va, off, 'float 0x%08x' % oldw, '%.2f' % newv, desc,
                       code[off:off+4].hex(), nb.hex()))

    capacity_scale = args.capacity_mah / OLD_FULL_CAPACITY_MAH
    table_off = CAPACITY_TABLE_VA - CODE_VA
    for i, oldval in enumerate(CAPACITY_TABLE_OLD):
        off = table_off + 4 * i
        cur = struct.unpack('<f', code[off:off+4])[0]
        if abs(cur - oldval) > 0.01:
            raise SystemExit('capacity table mismatch @%08x: %.4f != %.4f' %
                             (CAPACITY_TABLE_VA + 4 * i, cur, oldval))
        newval = oldval * capacity_scale
        nb = f32(newval)
        image[CODE_OFF+off:CODE_OFF+off+4] = nb
        report.append((CAPACITY_TABLE_VA + 4 * i, off, 'float %.1f' % oldval,
                       '%.1f' % newval,
                       'gauge capacity table (usable %d mAh)' % args.capacity_mah,
                       code[off:off+4].hex(), nb.hex()))

    if args.no_ota:
        off = OTA_START_VA - CODE_VA
        cur = code[off:off+4]
        if cur != OTA_START_OLD:
            raise SystemExit('OTA start bytes mismatch @%08x: %s != %s' %
                             (OTA_START_VA, cur.hex(), OTA_START_OLD.hex()))
        image[CODE_OFF+off:CODE_OFF+off+4] = OTA_START_NEW
        report.append((OTA_START_VA, off, 'bytes ' + OTA_START_OLD.hex(),
                       'bytes ' + OTA_START_NEW.hex(),
                       'disable OTA start (--no-ota)', cur.hex(), OTA_START_NEW.hex()))

    # Recompute payload CRC and header CRC.
    payload = bytes(image[CODE_OFF:CODE_OFF+CODE_LEN])
    old_payload_crc = struct.unpack('<I', image[0x18:0x1C])[0]
    new_payload_crc = crc_raw(payload)
    image[0x18:0x1C] = struct.pack('<I', new_payload_crc)
    old_hdr_crc = struct.unpack('<I', image[0x3C:0x40])[0]
    new_hdr_crc = crc_raw(bytes(image[0:0x3C]))
    image[0x3C:0x40] = struct.pack('<I', new_hdr_crc)

    code_out = payload
    open(os.path.join(HERE, 'app_liion.bin'), 'wb').write(code_out)
    open(os.path.join(HERE, 'app_liion_image.bin'), 'wb').write(image)

    # Full 2 MB flash image with only the app region replaced.
    flash = bytearray(open(ORIG_FLASH, 'rb').read())
    flash[0xD0000:0xD0000+IMG_LEN] = image
    open(os.path.join(HERE, 'flash_liion_full.bin'), 'wb').write(flash)

    # Verify CRCs by recomputing.
    assert crc_raw(bytes(image[CODE_OFF:CODE_OFF+CODE_LEN])) == new_payload_crc
    assert crc_raw(bytes(image[0:0x3C])) == new_hdr_crc

    # Patched disassembly (separate from the original).
    with open(os.path.join(WORK, 'app_liion.disasm.txt'), 'w') as f:
        subprocess.run([OBJDUMP, '-D', '-b', 'binary', '-m', 'csky',
                        '--adjust-vma=0x%08x' % CODE_VA,
                        os.path.join(HERE, 'app_liion.bin')], stdout=f, stderr=subprocess.DEVNULL)

    lines = []
    lines.append('capacity: %d mAh USABLE (scale %.4f from the 1700 mAh table)' %
                 (args.capacity_mah, capacity_scale))
    lines.append('OTA: %s' % ('disabled (--no-ota)' if args.no_ota else 'left enabled'))
    lines.append('capacity note: --capacity-mah is usable capacity at the chosen CV/cutoff;')
    lines.append('               4S1P series cells do not add mAh (4 x 3000 = 3000, not 12000)')
    lines.append('old payload CRC: 0x%08X' % old_payload_crc)
    lines.append('new payload CRC: 0x%08X' % new_payload_crc)
    lines.append('old header  CRC: 0x%08X' % old_hdr_crc)
    lines.append('new header  CRC: 0x%08X' % new_hdr_crc)
    lines.append('app md5:    %s' % hashlib.md5(code_out).hexdigest())
    lines.append('image md5:  %s' % hashlib.md5(bytes(image)).hexdigest())
    lines.append('flash md5:  %s' % hashlib.md5(bytes(flash)).hexdigest())
    lines.append('')
    lines.append('%-10s %-8s %-28s %-28s %s' % ('VA', 'codeoff', 'old', 'new', 'meaning'))
    for va, off, old, new, desc, ob, nb in report:
        lines.append('0x%08X 0x%06X %-28s %-28s %s' % (va, off, old, new, desc))
    open(os.path.join(HERE, 'patches.txt'), 'w').write('\n'.join(lines) + '\n')
    print('Gauge capacity: %d mAh usable (scaled from 1700 mAh table)' % args.capacity_mah)
    print('NOTE: --capacity-mah is USABLE capacity; series cells do not add mAh.')
    print('\n'.join(lines))

if __name__ == '__main__':
    main()
