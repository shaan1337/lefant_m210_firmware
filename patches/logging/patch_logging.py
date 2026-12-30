#!/usr/bin/env python3
"""
Repack the original Lefant M210 W800 app so UART0 boot logging is enabled.

This is based on the STOCK firmware (LiFePO4), not the Li-Ion repack.
It reads ../unpacked/ read-only and writes all outputs here.

Patch strategy:
  - append a small stub at VA 0x0814E400 (end of the original app code)
  - patch the vTaskStart call at 0x080D35BC (was bsr 0x813A380) to bsr stub
  - stub: call original 0x813A380 init, init UART0 at 115200, force the
    global log-enable bit (0x2001FF54 bit 1) and direct-output mode, return
  - grow run_img_len by the stub size and rebuild both CRCs

Set CSKY_BIN if the vendor C-SKY toolchain is not in csky-elfabiv2/bin.
"""
import os, struct, subprocess, hashlib, sys

HERE = os.path.dirname(os.path.abspath(__file__))
UNPACK = os.path.normpath(os.path.join(HERE, '..', 'unpacked'))
ORIG_IMAGE = os.path.join(UNPACK, 'app_image.bin')
ORIG_CODE  = os.path.join(UNPACK, 'app.bin')
ORIG_FLASH = os.path.join(UNPACK, '..', 'flashdump_2026-12-27_12-40-03.bin')
WORK = os.path.join(HERE, 'work')

CODE_VA  = 0x080D0400
CODE_OFF = 0x400
CODE_LEN = 0x7E000
STUB_VA  = 0x0814E400          # immediately after original code
CALL_VA  = 0x080D35BC          # vTaskStart -> 0x813A380
ORIG_INIT = 0x0813A380
UART0_INIT = 0x0813A3B4

CSKY_BIN = os.environ.get('CSKY_BIN', 'csky-elfabiv2/bin')
AS      = os.path.join(CSKY_BIN, 'as')
LD      = os.path.join(CSKY_BIN, 'ld')
OBJCOPY = os.path.join(CSKY_BIN, 'objcopy')
OBJDUMP = os.path.join(CSKY_BIN, 'objdump')

STUB_ASM = """.text
.globl _start
_start:
  push r15
  bsr __orig_init
  lrw r0, 0x1c200
  bsr __uart0_init
  lrw r3, 0x2001ff54
  ld.w r2, (r3, 0)
  bseti r2, 1
  st.w r2, (r3, 0)
  lrw r3, 0x2001dda8
  movi r2, 1
  st.b r2, (r3, 0)
  pop r15
"""

CALL_ASM = """.text
.globl _start
_start:
  bsr __target
"""

def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode:
        raise SystemExit('command failed: %s\n%s' % (' '.join(cmd), r.stderr))
    return r.stdout

def assemble_at(asm_text, vma, defs, name):
    """Assemble+linking at an absolute VMA, return raw .text bytes."""
    s = os.path.join(WORK, name + '.s')
    o = os.path.join(WORK, name + '.o')
    e = os.path.join(WORK, name + '.elf')
    b = os.path.join(WORK, name + '.bin')
    ld = os.path.join(WORK, name + '.ld')
    open(s, 'w').write(asm_text)
    with open(ld, 'w') as f:
        f.write('SECTIONS {\n  . = 0x%x;\n  .text : { *(.text) }\n' % vma)
        for k, v in defs.items():
            f.write('  %s = 0x%x;\n' % (k, v))
        f.write('}\n')
    run([AS, '-o', o, s])
    run([LD, '-T', ld, '-e', '_start', '-o', e, o])
    run([OBJCOPY, '-O', 'binary', '-j', '.text', e, b])
    return open(b, 'rb').read()

def crc_raw(buf, crc=0xFFFFFFFF):
    for x in buf:
        crc ^= x
        for _ in range(8):
            crc = (crc >> 1) ^ (0xEDB88320 if (crc & 1) else 0)
    return crc & 0xFFFFFFFF

def main():
    os.makedirs(WORK, exist_ok=True)
    image = bytearray(open(ORIG_IMAGE, 'rb').read())
    code = open(ORIG_CODE, 'rb').read()
    flash = bytearray(open(ORIG_FLASH, 'rb').read())
    assert len(image) == CODE_OFF + CODE_LEN
    assert len(code) == CODE_LEN

    stub = assemble_at(STUB_ASM, STUB_VA,
                       {'__orig_init': ORIG_INIT, '__uart0_init': UART0_INIT}, 'stub')
    old_call = assemble_at(CALL_ASM, CALL_VA, {'__target': ORIG_INIT}, 'call_old')
    new_call = assemble_at(CALL_ASM, CALL_VA, {'__target': STUB_VA}, 'call_new')

    call_off = CALL_VA - CODE_VA
    if code[call_off:call_off+len(old_call)] != old_call:
        raise SystemExit('original call bytes mismatch @0x%08x: file=%s asm=%s' %
                         (CALL_VA, code[call_off:call_off+len(old_call)].hex(), old_call.hex()))
    if len(new_call) != len(old_call):
        raise SystemExit('call instruction size changed')

    new_code = bytearray(code)
    new_code[call_off:call_off+len(new_call)] = new_call
    new_code += stub
    if len(new_code) % 4:
        new_code += b'\xff' * (4 - (len(new_code) % 4))
    new_len = len(new_code)

    new_image = bytearray(image[:CODE_OFF]) + new_code
    struct.pack_into('<I', new_image, 0x0C, new_len)          # run_img_len
    struct.pack_into('<I', new_image, 0x18, crc_raw(bytes(new_code)))  # payload CRC
    struct.pack_into('<I', new_image, 0x3C, crc_raw(bytes(new_image[:0x3C])))  # header CRC

    open(os.path.join(HERE, 'app_log.bin'), 'wb').write(new_code)
    open(os.path.join(HERE, 'app_log_image.bin'), 'wb').write(new_image)

    flash[0xD0000:0xD0000+len(new_image)] = new_image
    open(os.path.join(HERE, 'flash_log_full.bin'), 'wb').write(flash)

    # verify
    assert crc_raw(bytes(new_image[CODE_OFF:])) == struct.unpack('<I', new_image[0x18:0x1C])[0]
    assert crc_raw(bytes(new_image[:0x3C])) == struct.unpack('<I', new_image[0x3C:0x40])[0]

    with open(os.path.join(WORK, 'app_log.disasm.txt'), 'w') as f:
        subprocess.run([OBJDUMP, '-D', '-b', 'binary', '-m', 'csky',
                        '--adjust-vma=0x%08x' % CODE_VA,
                        os.path.join(HERE, 'app_log.bin')], stdout=f, stderr=subprocess.DEVNULL)

    diffs = [i for i, (a, b) in enumerate(zip(open(ORIG_FLASH, 'rb').read(), flash)) if a != b]
    lines = []
    lines.append('run_img_len old: 0x%X' % CODE_LEN)
    lines.append('run_img_len new: 0x%X' % new_len)
    lines.append('stub VA:          0x%08X (file offset in app: 0x%X)' % (STUB_VA, CODE_LEN))
    lines.append('stub size:        %d bytes' % len(stub))
    lines.append('call patch:       0x%08X  %s -> %s' % (CALL_VA, old_call.hex(), new_call.hex()))
    lines.append('payload CRC old:  0x%08X' % struct.unpack('<I', image[0x18:0x1C])[0])
    lines.append('payload CRC new:  0x%08X' % struct.unpack('<I', new_image[0x18:0x1C])[0])
    lines.append('header  CRC old:  0x%08X' % struct.unpack('<I', image[0x3C:0x40])[0])
    lines.append('header  CRC new:  0x%08X' % struct.unpack('<I', new_image[0x3C:0x40])[0])
    lines.append('app md5:          %s' % hashlib.md5(bytes(new_code)).hexdigest())
    lines.append('image md5:        %s' % hashlib.md5(bytes(new_image)).hexdigest())
    lines.append('flash md5:        %s' % hashlib.md5(bytes(flash)).hexdigest())
    lines.append('diff bytes:       %d  range 0x%x..0x%x' % (len(diffs), min(diffs), max(diffs)))
    lines.append('outside app:      %d' % sum(1 for i in diffs if not (0xD0000 <= i < 0xD0000+len(new_image))))
    open(os.path.join(HERE, 'patches.txt'), 'w').write('\n'.join(lines) + '\n')
    print('\n'.join(lines))

if __name__ == '__main__':
    main()
