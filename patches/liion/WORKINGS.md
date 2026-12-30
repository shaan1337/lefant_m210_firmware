# 4S Li-Ion repack — workings

This directory is self-contained: it reads the original artifacts from
`../unpacked/` **read-only** and writes everything here. The original
`app.bin`, `app.elf`, `app.disasm.txt`, `strings_all.txt`, and the flash dump
are not modified.

## Assumption

This repack targets a **4S Li-Ion** pack (4 × 3.7 V nominal = **14.8 V nominal**,
**16.8 V full**, 4.2 V/cell).

If you actually meant a **single 3.7 V cell (1S)**, stop: the robot is a ~12 V
system, the ADC divider/scale is wrong for 1S, and the power path would need a
boost converter and a different charger. Firmware alone cannot do that.

The original pack is 4S1P LiFePO4 (12.8 V nominal, 14.4 V charge). A 4S Li-Ion
pack needs a **Li-Ion BMS** (4.2 V/cell OV, ~2.5–3.0 V/cell UV, over-current,
short-circuit, temperature/NTC cutoff); the original LiFePO4 BMS is not suitable.

## Firmware profile

The firmware's own scales are used: **6.8481 mV/LSB** for battery voltage and
**0.7673 mA/LSB** for current.

| Function | Original (LiFePO4) | New (4S Li-Ion) | Raw old → new |
|---|---|---|---|
| CV target | 14.40 V | **16.60 V** (4.15 V/cell) | 2103 → 2424 |
| CV band low | 14.30 V | 16.50 V | 2088 → 2409 |
| CV band high | 14.44 V | 16.70 V | 2108 → 2439 |
| CC→CV band upper | 14.90 V | 16.85 V | effective 2176 → 2461 (delta 73 → 37) |
| trickle band lower | 10.70 V | **12.00 V** (3.0 V/cell) | 1563 → 1752 |
| trickle band upper | 14.90 V | 16.85 V | effective 2176 → 2461 (delta 613 → 709) |
| low / force charge | 8.51 V | **11.00 V** (2.75 V/cell) | 1242 → 1606 |
| retry threshold | 12.81 V | 12.81 V (keep) | 1870 |
| OV foldback | 14.85 V | **16.80 V** (4.20 V/cell) | 2168 → 2453 |
| OV hard (2176) | 14.90 V | **16.90 V** | 2176 → 2468 |
| high-voltage detect (2191) | 15.00 V | **16.90 V** | 2191 → 2468 |
| OV error (2205) | 15.10 V | **17.00 V** (4.25 V/cell) | 2205 → 2482 |
| battery-task backstop | 15.81 V | **16.90 V** | 2308 → 2468 |
| no battery | 5.00 V | 5.00 V (keep) | 730 |
| power-on no-batt | 8.00 V | 8.00 V (keep) | 1168 |
| CC target | 0.80 A | 0.80 A (keep) | 1042 |
| over-current | 1.10 A | 1.10 A (keep) | 1434 |
| adapter-present | ~16.02 V | keep | 497 |
| gauge capacity | 1700 mAh usable | scaled to 2700 mAh usable (current build; script default 2000) | 13 floats x 1.5882 |

The `2308` value was found in the battery task outside the charge FSM
(`0x80F757E`, `0x80F75B4`, `0x80F77F8`). At 15.81 V it would trip during normal
Li-Ion charging under high current, so it is patched as a backstop.

`CV = 16.60 V` is deliberately conservative (4.15 V/cell, ~95 % capacity, more
margin to 4.2 V). Set `cv_mv = 16800` in `patch_liion.py` for a full 4.20 V/cell
charge, but then also raise the OV thresholds and confirm the BMS/hardware.

The gauge capacity table is scaled by `--capacity-mah`; see **Gauge capacity**
below. The checked-in build uses **2700 mAh usable**; the script default remains
2000 mAh (conservative, reports empty early).

## What the script patches

- **23 integer instructions** in the charge FSM + battery task.
- **3 IEEE-754 literals** in the state-machine literal pools
  (`0x080F63CC`, `0x080F67F8`, `0x080F6C00`).
- **13 IEEE-754 gauge-capacity entries** at `0x0814DE0C`, scaled by
  `--capacity-mah / 1700` (current build 2700 mAh; script default 2000 mAh).
- **One 4-byte OTA-start stub** at `0x08127398` when `--no-ota` is set
  (the checked-in build has OTA disabled).
- Full list with old/new text: **`patches.txt`**.

Not patched (verified not battery voltage):
- `730` in the wall-sensor test (`0x812F6CA` etc.)
- `497` in sensor/adapter paths
- `1168` in a bit-mask switch (`0x8124AAC`)
- `2056` (bitmask), `5761` (counter)
- `1870`, `1434`, `1042`, `730`, `1168` charge values intentionally kept.

## Repack format

The app image is the normal WM format:

```
0xD0000  64-byte header (magic A0FFFF9F, run addr 0x080D0400, len 0x7E000, ...)
0xD0040  0x3C0 reserved (0xFF)
0xD0400  code (0x7E000 bytes)
```

After patching:

- payload CRC32 (over `0xD0400..0x14E400`) is recomputed into header `+0x18`
- header CRC32 (over the first `0x3C` bytes) is recomputed into header `+0x3C`
- CRC is the vendor's reflected CRC32 (poly `0xEDB88320`, init `0xFFFFFFFF`, no
  final XOR)

Result for the checked-in build (CV 16.60 V, capacity 2700 mAh usable, OTA disabled):

```
old payload CRC 0xE3FA7333  ->  new 0xAD5B32E5
old header  CRC 0xB4D9C550  ->  new 0x715D96D3
new app   md5 569e3f5494c65282704f97963550accc
new image md5 e0462132c4e725f6f28c37ae3196f291
new flash md5 3c0bc9991786cff1aded0ad049db8e44
```

The boot image and the `0x1DE000/0x1DF000` config records are unchanged. The
bootloader only checks magic + CRCs (no signature), so it will accept the
repacked app.

## Outputs

- `app_liion.bin` — patched code only (`0x7E000`)
- `app_liion_image.bin` — header + 0x400 lead-in + code (`0x7E400`)
- `flash_liion_full.bin` — full 2 MB flash with boot unchanged and app replaced
- `patches.txt` — patch table with VAs/offsets
- `work/app_liion.disasm.txt` — disassembly of the patched code
- `patch_liion.py` — regenerates everything

## Flashing

- **Programmer:** write `flash_liion_full.bin` to the 2 MB SPI flash, or write
  `app_liion_image.bin` at flash offset `0x0D0000`.
- **OTA:** the checked-in build uses `--no-ota`, so OTA starts are stubbed.
  If you deliberately want OTA, omit `--no-ota`; note that the dump is a full
  flash image, not the vendor OTA package, so you would also need to wrap it
  in the vendor/Tuya OTA container separately.
- After flashing, read back and verify the payload/header CRCs.

## Hardware prerequisites (critical)

1. **Dock voltage.** Confirmed 19 V DC. That is sufficient for a 16.6–16.8 V
   CV target and gives the buck stage enough headroom. (The firmware's
   adapter-present threshold is ~16.0 V; it only detects "adapter plugged".)
2. **BMS.** Use a 4S Li-Ion BMS with per-cell 4.2 V OV, ~2.5–3.0 V UV,
   over-current/short protection, and NTC/temperature cutoff. The charge FSM
   does not appear to monitor pack temperature.
3. **Component ratings.** Full charge is 16.8 V vs 12.8 V nominal (+31 %). Check
   input capacitors (prefer 25 V), the 3.3 V buck, motor driver, charge
   FET/inductor, and the motors themselves (they will run faster/hotter at
   16.8 V).
4. **Charge current.** Default is 0.8 A. Verify against the new pack's capacity
   (e.g. 0.3–0.5 C) and cell rating. To change it, set `cc_target_ma` /
   `oc_ma` and `PATCH_CURRENT = True` in `patch_liion.py`.
5. **Fuse / protection.** Add a fuse and use a protected pack. Li-Ion charging
   is safety-critical; bench-test with a current-limited supply and an
   electronic load/dummy pack before connecting the real battery.

## Bench test plan

1. Confirm ADC scaling: apply known voltages and compare the reported battery
   voltage/current with a DMM (the 6.8481 mV/LSB and 0.7673 mA/LSB scales).
2. With a current-limited supply set near 17 V / 1 A and a dummy load, verify:
   - CC ~0.8 A
   - CV ~16.6 V
   - taper/termination near 80 mA
   - OV foldback ~16.8 V, hard OV ~16.9–17.0 V
   - no-battery (~5 V) and low-battery (~11–12 V) behavior
3. Log FET/inductor/capacitor and pack temperatures.
4. Then test with the real Li-Ion BMS/pack.

## Gauge capacity (`--capacity-mah`)

`--capacity-mah` is the **usable** pack capacity at the selected CV/cutoff,
not the nominal cell capacity.

- For a 4S1P pack, series cells do not add mAh: 4 x 3000 mAh cells = a
  **3000 mAh nominal** pack.
- Usable capacity is lower than nominal. For a 3000 mAh pack at a 16.6 V CV
  and ~3.0 V/cell cutoff, expect roughly **2700 mAh** usable; measure it.
- The script default **2000 mAh** is intentionally conservative: the gauge
  reports empty early, leaving capacity unused, but it will not overestimate
  the pack.
- The checked-in build uses **2700 mAh usable**, matching the 4 x 3000 mAh pack
  at the current CV/cutoff. Re-run with a different value if you measure a
  different usable capacity.
- For a 3000 mAh nominal / ~2700 mAh usable pack:

```bash
python3 patch_liion.py --capacity-mah 2700
```

The patch scales the 13-entry float table at flash `0x0814DE0C`:

```
130, 160, 220, 390, 450, 500, 700, 900, 1100, 1250, 1400, 1550, 1700
```

by `capacity_mah / 1700`. This is a first-order approximation: it preserves
the original curve shape, which is LiFePO4-like. A measured Li-Ion 0-100%
capacity curve is more accurate, especially in the low-SOC region, and is not
yet implemented.

## OTA blocking (`--no-ota`)

The `--no-ota` option stubs the Tuya OTA start handler at `0x08127398` with:

```
movi r0, 1
jmp r15
```

The only caller (`0x08126FDA`) checks for a nonzero return and exits the OTA
path, so no OTA session can start. The checked-in build has OTA disabled.

OTA is a Tuya cloud state machine; do not assume it is manual-only. A stock OTA
would overwrite the Li-Ion charge thresholds and gauge table, so keep OTA
disabled for this build. This blocks new OTA starts; it does not remove an
OTA image that was already staged before the patch (none is expected).

Omit `--no-ota` if you explicitly want OTA behavior.

## Gauge / UI caveat

Battery percentage is coulomb-counted from current, so the gauge may need a
full charge/discharge cycle after the pack swap. Low-battery UI checks are
percentage-based (e.g. `AppBatCap < 70`, `< 15`), not raw LiFePO4 voltage. The
capacity table is scaled by `--capacity-mah`, but its shape is still the
original LiFePO4 curve. If the gauge reads badly, supply a measured usable
capacity, or implement a measured curve.

## Regenerate / customize

```bash
export CSKY_BIN=/path/to/csky-elfabiv2/bin
python3 patch_liion.py --capacity-mah 2700 --no-ota
```

Edit `PROFILE` at the top of `patch_liion.py`:

- `cv_mv` — CV target (16600 = 4.15 V/cell, 16800 = 4.20 V/cell)
- `cv_low_mv` / `cv_high_mv` — CV band
- `cc_band_high_mv` — CC→CV detection band upper
- `trickle_mv`, `low_force_mv`, `retry_mv`
- `ov_foldback_mv`, `ov_hard_mv`, `ov_error_mv`
- `cc_target_ma`, `oc_ma` (with `PATCH_CURRENT = True`)
- `--capacity-mah` — **usable** pack capacity in mAh at the chosen CV/cutoff;
  not nominal cell capacity. Default 2000 (conservative). For a 4S1P pack,
  series cells do not add mAh. Example: 4 x 3000 mAh = 3000 mAh nominal,
  ~2700 mAh usable.
- `--no-ota` — stub the Tuya OTA start handler; recommended for the Li-Ion
  build. The checked-in build uses it.

The script reassembles every changed instruction with the vendor C-SKY
assembler, verifies the old bytes match the original dump before patching, and
recomputes both CRCs.
