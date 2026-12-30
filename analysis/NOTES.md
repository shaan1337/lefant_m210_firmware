# Lefant M210 (K2) — W800 flash dump analysis

## Source
- Dump: `flashdump_2026-12-27_12-40-03.bin` (2,097,152 bytes)
- MD5: `d880c3843affd204c142ba360d3ba259`
- Second dump (`flashdump_2026-12-27_12-46-33.bin`) is byte-for-byte identical.

## Chips / platform
- Winner Micro **W800/W806** (Wi-Fi/BLE SoC), C-SKY **ABI v2** core (`arch/xt804`, `gcc_csky.ld` in the vendor SDK).
- 2 MB flash, cached/mapped at `0x08000000` (flash offset `X` -> `0x08000000 + X`).
- D-SRAM / image RAM around `0x20000000` (288 KB).
- Firmware is **not encrypted or compressed** (`zip_type = 0`); only CRC32 integrity, no signature block present.

## Firmware identity
- Product: **Lefant M210 (K2)** robot vacuum.
- App version: **6.2.2** (string immediately preceding `M210(K2) Version:%s`).
- Compile timestamp: **Mar 29 2022 15:49:06**.
- Bootloader string: `SecbootYS V0.7`.
- Map engine: `MAP_InitMap_V1.0`.
- Cloud OTA: Tuya adaptation (`tuya_os_adapt_ota_start_inform`, Tuya OTA JSON fragments `","v":"`, `","m":`).
- Vendor debug strings are pinyin (`zhaoqiangchenggong`, `xianglin...`), confirming Chinese OEM development.

## Flash layout
| Flash offset | Virtual addr | Size | Contents |
|---|---|---|---|
| 0x000000–0x001FFF | — | 8 KB | empty (0xFF) |
| 0x002000 | 0x08002000 | 0x7C00 | boot/secboot image header + code (`0x08002400`, `next_boot=0x080D0000`) |
| 0x00A000–0x0CFFFF | — | — | empty (0xFF) |
| 0x0D0000 | 0x080D0000 | 0x7E000 | main app header + code (`0x080D0400`) |
| 0x14E400–0x1DDFFF | — | — | empty (0xFF) |
| 0x1DE000 | — | 101 B | config record A, magic `0x5A37` (device-specific fields redacted) |
| 0x1DF000 | — | 101 B | config record B, magic `0x5A38`, identical payload |
| 0x1E0000–0x1FFFFF | — | 128 KB | empty (0xFF); WM SDK sys-param sectors unused |

The two 101-byte records are almost certainly A/B copies of a per-unit parameter block; the only difference is the first byte (`0x37` vs `0x38`). Byte at `+0x53` looks like a MAC address. Purpose not confirmed.

## Image format (WM firmware header, 64 bytes)
```
struct wm_fw_header {
    u32 magic;            // 0xA0FFFF9F
    u16 img_type;         // 0 = boot/secboot, 1 = app
    u16 zip_type;         // 0 = uncompressed
    u32 run_img_addr;     // code entry/base VA
    u32 run_img_len;      // code length
    u32 img_header_addr;  // header VA
    u32 upgrade_img_addr; // OTA staging address (0x08010000 here)
    u32 run_org_checksum; // CRC32 of code
    u32 upd_no;
    u8  ver[16];          // zeroed in this dump (SDK secboot has "1.0.01")
    u32 reserved0;
    u32 reserved1;
    u32 next_boot;        // VA of next image (0 for app)
    u32 hd_checksum;      // CRC32 of first 0x3C header bytes
};
```
- Code begins at `run_img_addr`; the header sits `0x400` bytes earlier (0x40 header + 0x3C0 reserved).
- CRC is the standard reflected CRC32 (poly `0xEDB88320`), init `0xFFFFFFFF`, **no final XOR** (i.e. `raw = zlib.crc32(data) ^ 0xFFFFFFFF`).
- **Both payload CRCs and both header CRCs verified.**

| Image | run addr | len | payload CRC | header CRC |
|---|---|---|---|---|
| boot | 0x08002400 | 0x7C00 | 0x33E8E017 (ok) | 0xCBD7F987 (ok) |
| app | 0x080D0400 | 0x7E000 | 0xE3FA7333 (ok) | 0xB4D9C550 (ok) |

Boot reset handler (`0x08002506`):
- sets VTOR/CR<0,0> = `0xE0000200`, SP = `0x2001167C`
- copies `.data` to `0x20010000..0x2001067C`, zeroes BSS to `0x20015474`
- calls `0x8009200`, `0x8009178`, `0x800935C`, then loops.

App reset handler (`0x080D0500`):
- sets VTOR = `0x80000200`, SP = `0x200017D0`
- copies `.vdata` `0x080D0400..0x100` -> `0x20000000`
- copies `.data` `0x0814DB70` -> `0x20000100..0x200007D0`, zeroes BSS to `0x20021E18`
- calls `0x8129DEC`, `0x8129B94`, `0x080D3700` (RTOS/main), then loops.

## App functionality (from strings / code)
- FreeRTOS + WM SDK; tasks include `vTaskStart`, `vTaskDormancy`, `vTaskMachCoordCalc`, `vTaskLedKeyAct`, `vTaskMachinCtrl`, `vTaskRoadFun`.
- Robot logic is in the W800 itself: A* path planning, wall-follow, gyro/odometry (`GYRO_RESET`), cliff/bump/IR sensors, docking/recharge, cleaning modes (AUTOMATIC, RANDOM, WALL, FIXED, RECHARGE).
- Wi-Fi / OTA state machines, sleep/wifisleep, low-battery handling.
- Serial (UART) ASCII command protocol:
  - Input: `@T<0~13>#` (tests/actions), `@S<0~6>-<0~1000>#` (settings).
  - Error prompts: `PLS @T<0~13>#`, `PLS @S<0~6>#`, `Invalid 'T' cmd`, `Invalid 'S' cmd`.
  - Telemetry: `@T01..@T10...`, `@M210000`, `@O0:...W0:...`, `@DBOX:%d_%d`, `@IR:...`, `@KEY:%d`, `@WIFI:%d`, `@VER:%s`, `@RECEIVE_OK`, `@STARTGO/@ENDBACK`, etc.
  - Mode set logs: `Serial port set run-SWEEP_{AUTOMATIC,RANDOM,WALL,FIXED,RECHARGE}`, `into sleep`, `into wifisleep`, `trun off`.
  - Additional outputs: `@S24-%d%d#`, `@S25-%d`, `@S41-%d`.

## Tooling
`binutils-multiarch` from Ubuntu does **not** include C-SKY. Working toolchain used:
- `csky-elfabiv2-tools-x86_64-minilibc-20210423.tar.gz`
  (https://github.com/crosstyan/Xuantie-800-gcc-elf-newlib-prebuilt/releases/download/v0.00/csky-elfabiv2-tools-x86_64-minilibc-20210423.tar.gz)
- Disassembly:
  - `objdump -D -b binary -m csky --adjust-vma=0x08002400 boot.bin`
  - `objdump -D -b binary -m csky --adjust-vma=0x080d0400 app.bin`
- ELF files use `e_machine = 252 (CSKY)`, `e_flags = 0x21006009` (ABI v2, matching the SDK `.a` objects).

## Artifacts (`analysis/unpacked/`)
- `boot.bin`, `app.bin` — code payloads only
- `boot_image.bin`, `app_image.bin` — header + 0x400 lead-in + code (as laid out in flash)
- `boot.elf`, `app.elf` — ELF32/C-SKY at correct base addresses (for Ghidra/IDA)
- `boot.disasm.txt`, `app.disasm.txt` — full C-SKY disassembly
- `strings_all.txt` — all ASCII strings with file offsets
- `layout.json` — structured layout/header/metadata, toolchain info, protocol summary

## Charging
Detailed CC/CV charger analysis is in **`CHARGING.md`** (state machine `0x080F5AD4`,
PWM ch.3, CC 0.8 A, CV 14.40 V, OV 15.0 V; pack is **4S1P LiFePO4, 12.8 V nominal**).

## Possible next steps
- Reverse the `@T` / `@S` command handlers at `0x8120400+` to document the full serial protocol.
- Identify the 0x1DE000/0x1DF000 config struct by tracing flash read/write calls (candidate MAC at +0x53).
- Inspect boot `0x80073E8` header-validation routine for OTA rollback/`next_boot` logic.
- Dump the `0x1FF000` OTA-flag / WM sys-param sectors if a runtime dump ever shows them populated.
