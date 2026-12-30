# Lefant M210 W800 firmware tools and analysis

Reverse-engineering tools, notes, and patch scripts for the Lefant M210 (K2)
W800 firmware. Vendor firmware dumps and extracted images are not included.

## Requirements

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r tools/requirements.txt
```

Patch scripts also need the vendor C-SKY toolchain; set `CSKY_BIN` to its bin
directory. They expect the original `../unpacked/` artifacts and 2 MB dump.

## Usage

```bash
python3 tools/w800_dump.py /dev/serial0
python3 tools/w800_flash.py --validate-only --image app_liion_image.bin
python3 tools/w800_flash.py --image app_liion_image.bin
python3 patches/liion/patch_liion.py --capacity-mah 2700 --no-ota
```

`--capacity-mah` is the usable pack capacity at the chosen CV/cutoff, not the
nominal cell capacity. For 4S1P packs, series cells do not add mAh.

## Notes

- The Li-Ion patch is experimental and safety-critical. Verify BMS OV cutoff,
  balancing, temperature protection, and hardware ratings for 16.8 V. No warranty.
- Only modify hardware you own. Vendor firmware is copyrighted; do not publish it.
- OTA is disabled in the checked-in Li-Ion build because a stock update would
  revert the Li-Ion profile.

## Credits

`tools/W800_Stub.bin` is the W800 RAM stub from
https://github.com/divadiow/w800_stub/, shipped via
https://github.com/openshwprojects/BK7231GUIFlashTool/tree/main/BK7231Flasher/Floaders.
