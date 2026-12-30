#!/usr/bin/env python3
"""Read-only W800 flash dump using the open-source stub divadiow/w800_stub.

Only sends: sync (0x00), flash ID (0x90), CRC32 (0x8F), XMODEM read (0x92).
It never sends an erase or write command.
"""
import binascii, gzip, struct, sys, time
from datetime import datetime
import serial
from xmodem import XMODEM

PORT = sys.argv[1] if len(sys.argv) > 1 else '/dev/serial0'
STUB = 'W800_Stub.bin'
SOH, STX, EOT, ACK, NAK, CAN = 0x01, 0x02, 0x04, 0x06, 0x15, 0x18


def read_exact(ser, n, timeout=5):
    out, end = b'', time.time() + timeout
    while len(out) < n:
        out += ser.read(n - len(out))
        if time.time() > end:
            raise RuntimeError(f'timeout: got {len(out)}/{n} bytes: {out[:32].hex()}')
    return out


def command(ser, cmd, payload=b'', timeout=5):
    frame = struct.pack('<BBH', 0xA5, cmd, len(payload)) + payload
    ser.reset_input_buffer()
    ser.write(frame + bytes([sum(frame) & 0xFF]))
    end = time.time() + timeout
    while read_exact(ser, 1, timeout) != b'\x5a':      # skip idle 'C' bytes
        if time.time() > end:
            raise RuntimeError(f'no reply to command 0x{cmd:02x}')
    head = b'\x5a' + read_exact(ser, 3, timeout)
    n = head[2] | head[3] << 8
    tail = read_exact(ser, n + 2, timeout)
    if head[1] != cmd or sum(head + tail[:-1]) & 0xFF != tail[-1]:
        raise RuntimeError(f'bad reply to command 0x{cmd:02x}: {(head + tail).hex()}')
    if tail[-2]:
        raise RuntimeError(f'command 0x{cmd:02x} failed, status 0x{tail[-2]:02x}')
    return tail[:n]


def enter_rom(ser):
    input('Switch the robot OFF, then press Enter...')
    ser.reset_input_buffer()
    print('Now switch it ON (waiting 30s for CCCC)...')
    count, end = 0, time.time() + 30
    ser.timeout = 0.01
    while time.time() < end:
        ser.write(b'\x1b\x1b\x1b')
        b = ser.read(1)
        if b:
            count = count + 1 if b == b'C' else 0
            if count >= 4:
                ser.timeout = 0.5
                time.sleep(0.3)
                ser.reset_input_buffer()
                return
    raise RuntimeError('no bootloader prompt')


def upload_stub(ser):
    with open(STUB, 'rb') as f:
        img = f.read()
    if img[:2] == b'\x1f\x8b':
        img = gzip.decompress(img)
    magic, _, addr, _ = struct.unpack_from('<IIII', img, 0)
    if magic != 0xA0FFFF9F or not 0x20000000 <= addr < 0x20048000:
        raise RuntimeError('stub is not a RAM-loaded W800 image, not uploading')
    print(f'Uploading {len(img)}-byte stub to RAM at 0x{addr:08x}...')

    def getc(size, timeout=1):
        ser.timeout = timeout
        return ser.read(size) or None

    def putc(data, timeout=1):
        return ser.write(data)

    import io
    if not XMODEM(getc, putc, mode='xmodem1k').send(io.BytesIO(img)):
        raise RuntimeError('stub upload failed')
    ser.timeout = 0.5
    time.sleep(0.7)


def xmodem_receive(ser, size):
    data, block = bytearray(), 1
    ser.write(b'C')
    errors = 0
    while True:
        marker = read_exact(ser, 1, 10)[0]
        if marker == EOT:
            ser.write(bytes([ACK]))
            break
        if marker not in (SOH, STX):
            raise RuntimeError(f'unexpected byte 0x{marker:02x} at offset {len(data)}')
        n = 128 if marker == SOH else 1024
        pkt = read_exact(ser, n + 4, 10)
        body = pkt[2:-2]
        good = pkt[0] + pkt[1] == 255 and binascii.crc_hqx(body, 0) == struct.unpack('>H', pkt[-2:])[0]
        if not good:
            errors += 1
            if errors > 20:
                raise RuntimeError('too many corrupted blocks')
            ser.reset_input_buffer()
            ser.write(bytes([NAK]))
            continue
        if pkt[0] == block:
            data += body
            block = (block + 1) & 0xFF
            print(f'\r{min(len(data), size) * 100 // size}%  ({len(data) // 1024} KB)', end='', flush=True)
        ser.write(bytes([ACK]))
    print()
    if len(data) < size:
        raise RuntimeError(f'short read: {len(data)} of {size}')
    return bytes(data[:size])


def main():
    ser = serial.Serial(PORT, 115200, timeout=0.5)
    enter_rom(ser)
    upload_stub(ser)
    command(ser, 0x00)
    fid = command(ser, 0x90)
    size = 1 << fid[2]
    if not 0x80000 <= size <= 0x1000000:
        raise RuntimeError(f'implausible flash ID {fid.hex()}')
    print(f'Flash ID {fid[:3].hex()}, {size // 1024} KB. Reading (about 4 minutes per 2 MB)...')
    command(ser, 0x92, struct.pack('<II', 0, size))
    data = xmodem_receive(ser, size)

    name = f'flashdump_{datetime.now():%Y-%m-%d_%H-%M-%S}.bin'
    with open(name, 'wb') as f:
        f.write(data)
    print('Saved', name)
    time.sleep(0.5)
    device = struct.unpack('<I', command(ser, 0x8F, struct.pack('<II', 0, size), 60))[0]
    ok = device == binascii.crc32(data)
    print('CRC32 MATCHES the chip' if ok else 'CRC32 MISMATCH - do not trust this file')

    magic = b'\x9f\xff\xff\xa0'
    print(f'Image header at 0x2000 (secondary bootloader): {"present" if data[0x2000:0x2004] == magic else "MISSING"}')
    print(f'Erased (0xFF) bytes: {data.count(0xFF) * 100 // size}%')


if __name__ == '__main__':
    main()
