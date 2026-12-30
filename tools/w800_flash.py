#!/usr/bin/env python3
from __future__ import annotations

import argparse
import binascii
import hashlib
import json
import struct
import time
from pathlib import Path

MAGIC = 0xA0FFFF9F
FLASH_VA = 0x08000000
APP_OFF = 0x0D0000
APP_HDR_VA = 0x080D0000
APP_CODE_VA = 0x080D0400
SECTOR = 0x1000
CONFIG_OFF = 0x1DE000
CONFIG_LEN = 0x2000


def wm_crc(data: bytes) -> int:
    return (binascii.crc32(data) & 0xFFFFFFFF) ^ 0xFFFFFFFF


def align_up(n: int, a: int) -> int:
    return (n + a - 1) & ~(a - 1)


def parse_header(buf: bytes, file_off: int, label: str) -> dict:
    if file_off + 0x40 > len(buf):
        raise SystemExit(f"{label}: file too short")
    w = struct.unpack_from("<16I", buf, file_off)
    magic, attr, run_addr, run_len, hdr_addr, upgrade_addr, payload_crc, upd_no = w[:8]
    next_boot, hdr_crc = w[14], w[15]
    if magic != MAGIC:
        raise SystemExit(f"{label}: bad magic")
    if hdr_crc != wm_crc(buf[file_off:file_off + 0x3C]):
        raise SystemExit(f"{label}: header CRC mismatch")
    code_off = file_off + 0x400
    if code_off + run_len > len(buf):
        raise SystemExit(f"{label}: code past EOF")
    if payload_crc != wm_crc(buf[code_off:code_off + run_len]):
        raise SystemExit(f"{label}: payload CRC mismatch")
    return {
        "img_type": attr & 0xFFFF,
        "zip_type": (attr >> 16) & 0xFFFF,
        "run_addr": run_addr,
        "run_len": run_len,
        "hdr_addr": hdr_addr,
        "payload_crc": payload_crc,
        "hdr_crc": hdr_crc,
        "code_off": code_off,
        "file_off": file_off,
    }


def load_image(path: Path) -> dict:
    data = path.read_bytes()
    if len(data) < 0x40:
        raise SystemExit("image too small")
    if struct.unpack_from("<I", data, 0)[0] == MAGIC:
        h = parse_header(data, 0, "app image")
        image = data[0:h["code_off"] + h["run_len"]]
    elif len(data) >= APP_OFF + 0x40 and struct.unpack_from("<I", data, APP_OFF)[0] == MAGIC:
        if len(data) >= 0x2040 and struct.unpack_from("<I", data, 0x2000)[0] == MAGIC:
            parse_header(data, 0x2000, "boot image")
        h = parse_header(data, APP_OFF, "app image")
        image = data[APP_OFF:h["code_off"] + h["run_len"]]
    else:
        raise SystemExit("no image header at 0 or 0xD0000")
    if h["img_type"] != 1 or h["zip_type"] != 0:
        raise SystemExit("not an uncompressed application image")
    if h["hdr_addr"] != APP_HDR_VA or h["run_addr"] != APP_CODE_VA:
        raise SystemExit("unexpected load addresses")
    if h["code_off"] - h["file_off"] != 0x400:
        raise SystemExit("unexpected header lead-in")
    off = h["hdr_addr"] - FLASH_VA
    if off != APP_OFF or off % SECTOR:
        raise SystemExit("unsafe application offset")
    if off + len(image) > CONFIG_OFF:
        raise SystemExit("image overlaps config records")
    return {"header": h, "image": image, "off": off}


def wait_for(ser, wanted, timeout):
    end = time.time() + timeout
    old = ser.timeout
    ser.timeout = 0.1
    try:
        while time.time() < end:
            b = ser.read(1)
            if b and b[0] in wanted:
                return b[0]
    finally:
        ser.timeout = old
    raise RuntimeError("timeout waiting for target")


def xmodem_send(d, ser, data: bytes) -> None:
    start = wait_for(ser, (0x43, d.NAK), 60)
    use_crc = start == 0x43
    block_no = 1
    for pos in range(0, len(data), 1024):
        block = data[pos:pos + 1024]
        block += bytes([0x1A]) * (1024 - len(block))
        packet = bytes([d.STX, block_no & 0xFF, 0xFF - (block_no & 0xFF)]) + block
        if use_crc:
            packet += struct.pack(">H", binascii.crc_hqx(block, 0))
        else:
            packet += bytes([sum(block) & 0xFF])
        for _ in range(20):
            ser.write(packet)
            ser.flush()
            reply = wait_for(ser, (d.ACK, d.NAK, d.CAN), 15)
            if reply == d.ACK:
                break
            if reply == d.CAN:
                raise RuntimeError("target cancelled write")
        else:
            raise RuntimeError(f"no ACK for block {block_no}")
        if pos == 0 or (pos + 1024) % (64 * 1024) == 0:
            print(f"\rwrite {min(pos + 1024, len(data)) * 100 // len(data)}%", end="", flush=True)
        block_no = (block_no + 1) & 0xFF
    for _ in range(20):
        ser.write(bytes([d.EOT]))
        ser.flush()
        reply = wait_for(ser, (d.ACK, d.NAK, d.CAN), 5)
        if reply == d.ACK:
            print()
            return
        if reply == d.CAN:
            raise RuntimeError("target cancelled write")
    raise RuntimeError("no EOT ACK")


def stub_read(d, ser, off: int, length: int) -> bytes:
    d.command(ser, 0x92, struct.pack("<II", off, length))
    return d.xmodem_receive(ser, length)


def stub_crc(d, ser, off: int, length: int) -> int:
    return struct.unpack("<I", d.command(ser, 0x8F, struct.pack("<II", off, length), 60))[0]


def crc_ok(crc: int, payload_wm: int) -> bool:
    return crc in (payload_wm, payload_wm ^ 0xFFFFFFFF)


def stub_write(d, ser, off: int, data: bytes) -> None:
    d.command(ser, 0x91, struct.pack("<II", off, len(data)))
    xmodem_send(d, ser, data)


def main() -> int:
    ap = argparse.ArgumentParser(description="Flash a W800 app image through W800_Stub.bin")
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--port", default="/dev/serial0")
    ap.add_argument("--validate-only", action="store_true")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args()

    fw = load_image(args.image)
    h = fw["header"]
    image = fw["image"]
    off = fw["off"]
    write_len = align_up(off + len(image), SECTOR) - off

    if args.validate_only:
        print(f"offset  0x{off:06x}")
        print(f"run     0x{h['run_addr']:08x} len 0x{h['run_len']:x}")
        print(f"payload 0x{h['payload_crc']:08x} (WM)  0x{h['payload_crc'] ^ 0xFFFFFFFF:08x} (stub/standard)")
        print(f"header  0x{h['hdr_crc']:08x}")
        print(f"bytes   {len(image)} sha256 {hashlib.sha256(image).hexdigest()}")
        return 0

    import w800_dump as d

    d.STUB = str(Path(__file__).resolve().with_name("W800_Stub.bin"))
    ser = d.serial.Serial(args.port, 115200, timeout=0.5)
    try:
        d.enter_rom(ser)
        d.upload_stub(ser)
        d.command(ser, 0x00)
        fid = d.command(ser, 0x90)
        size = 1 << fid[2]
        print(f"flash ID {fid.hex(' ')} size {size}")
        if size < 0x200000:
            raise SystemExit("flash smaller than 2 MiB")

        print(f"target 0x{off:06x}..0x{off+write_len:06x} ({write_len} bytes)")
        if args.verify_only:
            current = stub_read(d, ser, off, write_len)
            ok = current[:len(image)] == image
            crc = stub_crc(d, ser, off + 0x400, h["run_len"]) if ok else 0
            ok = ok and crc_ok(crc, h["payload_crc"])
            print("verify " + ("PASS" if ok else "FAIL"))
            return 0 if ok else 2

        backup = stub_read(d, ser, off, write_len)
        boot_before = stub_read(d, ser, 0x2000, 0x40)
        config_before = stub_read(d, ser, CONFIG_OFF, CONFIG_LEN)

        outdir = Path(__file__).resolve().parent / "flash_backups"
        outdir.mkdir(exist_ok=True)
        backup_path = outdir / f"app_before_{time.strftime('%Y%m%d_%H%M%S')}.bin"
        backup_path.write_bytes(backup)
        (outdir / f"{backup_path.stem}.json").write_text(json.dumps({
            "offset": f"0x{off:06x}",
            "length": write_len,
            "sha256": hashlib.sha256(backup).hexdigest(),
        }, indent=2), encoding="utf-8")
        print(f"backup {backup_path} sha256 {hashlib.sha256(backup).hexdigest()}")

        write_data = image + backup[len(image):]
        if not args.yes:
            print("Type FLASH to write:")
            if input().strip() != "FLASH":
                print("aborted")
                return 1

        try:
            stub_write(d, ser, off, write_data)
            if stub_read(d, ser, off, write_len) != write_data:
                raise RuntimeError("readback mismatch")
            crc = stub_crc(d, ser, off + 0x400, h["run_len"])
            if not crc_ok(crc, h["payload_crc"]):
                raise RuntimeError(f"code CRC 0x{crc:08x} != 0x{h['payload_crc']:08x}/0x{h['payload_crc'] ^ 0xFFFFFFFF:08x}")
            if stub_read(d, ser, 0x2000, 0x40) != boot_before:
                raise RuntimeError("boot header changed")
            if stub_read(d, ser, CONFIG_OFF, CONFIG_LEN) != config_before:
                raise RuntimeError("config region changed")
            print(f"verify PASS code CRC 0x{crc:08x}")
        except Exception as e:
            print(f"failed: {e}")
            print(f"restoring {backup_path} ...")
            try:
                stub_write(d, ser, off, backup)
                if stub_read(d, ser, off, write_len) != backup:
                    raise RuntimeError("restore readback mismatch")
                print("restore PASS")
            except Exception as re:
                print(f"restore FAILED: {re}")
                print(f"recovery backup: {backup_path}")
            raise
        print("done; power-cycle the device")
        return 0
    finally:
        ser.close()


if __name__ == "__main__":
    raise SystemExit(main())
