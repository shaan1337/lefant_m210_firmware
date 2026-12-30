# Lefant M210 (K2) W800 — charging / CC-CV analysis

All addresses are **app virtual addresses** (`app.bin` is loaded at `0x080D0400`).
To convert to an `app.bin` file offset: `offset = VA - 0x080D0400`.

## TL;DR

- The charge controller is a **software state machine** in `0x080F5AD4` (`app.bin+0x256D4`).
- Charge current is controlled by **PWM channel 3** via `0x080D5F4C(channel, duty)`
  (register block `0x40011E00`, duty 0–255). State lives at `0x20002D9C`.
- It uses **two nested loops**:
  - **CC**: proportional current loop; target current raw `1042`.
  - **CV**: voltage foldback around raw `2103` with a current cap.
- Nominal setpoints (from the firmware's own scale factors):
  - **CC target ≈ 0.80 A** (`1042 × 0.7673 mA/count`)
  - **CV setpoint ≈ 14.40 V** (`2103 × 6.8481 mV/count`)
  - **Over-voltage foldback ≈ 14.85 V** (raw 2168)
  - **Hard over-voltage/error ≈ 15.0 V** (raw 2191)
  - **Over-current threshold ≈ 1.10 A** (raw 1434)
  - **CV termination current ≈ 80 mA above baseline** (`104.26 × 0.7673`)
- The pack is a **4S1P LiFePO4** pack (4 × 3.2 V nominal = **12.8 V nominal**),
  charged by this firmware to **3.60 V/cell (14.40 V pack)** — confirmed by the
  device owner. At 6.8481 mV/LSB the raw threshold `1870` lands on
  `12.81 V`, i.e. exactly 4 × 3.20 V, which independently corroborates the scale.
- A **4S1P Li-Ion repack** (CV 16.60 V, 2700 mAh usable gauge, OTA disabled) is
  produced by `liion_repack/patch_liion.py`; see **Li-Ion adaptation** below.
- Voltage/current are **local W800 DMA ADC measurements**, not BMS data; see
  **Measurement origin** below.

## Where the code is

| Item | Address |
|---|---|
| Battery/charger task (calls FSM each cycle) | `0x080F7044` (`app.bin+0x26C44`) |
| **Charge state machine** | `0x080F5AD4`–`0x080F7044` (`app.bin+0x256D4`) |
| 16-entry state jump table | `0x08143210` (`app.bin+0x72E10`) |
| State variable | `0x20002D9C` |
| Charge entry / dock handler | `0x080F57F4`–`0x080F58F6` (`app.bin+0x253F4`) |
| PWM setter | `0x080D5F4C` (`app.bin+0x5B4C`) |
| "Adapter present" flag (queue receive) | `0x080EF914` (queue `0x20002994`) |
| Battery-percent/status (queue receive) | `0x080F80F0` (queue `0x20002DD8`) |
| Measurement struct used by FSM | `0x2001EFE0` (+4 current, +8 battery V, +0xE adapter V) |
| Gauge/display copy | `0x2001F048` (+4 current, +8 battery V, +0xE adapter V) |
| ADC collector task | `vTaskDrivAdcDataCollec`; producer `0x0813A7FC` (called from `0x081343AE`) |
| ADC data queue | `xHandleQueueDMAAdc`, handle `0x2001E910`, created at `0x0813A4F8` |
| Gauge percent setter | `0x080F7F30` (`set_battery_percent`) |
| Gauge capacity table | RAM `0x2000039C`, flash source `0x0814DE0C` (13 floats) |
| Debug strings | `0x081432E0`–`0x081435EC` |
| "charge full" path | `0x080F6D64` → `0x080F6D80` |
| "CHARGE_SUSPEND" state | `0x080F6410` |

The battery task `0x080F7044` computes the display/telemetry values and calls the
charge FSM at `0x80F72EC` / `0x80F72F2`.

## Measurement scaling (confirmed)

From the telemetry/battery code (`0x80F7150` onward, `0x80F86DA` onward):

| Field | Raw | Scale | Meaning |
|---|---|---|---|
| current | s16 `+0x4` | `× 0.7673` | mA (0.7673 mA/LSB) |
| battery voltage | s16 `+0x8` | `× 6.8481` | mV (6.8481 mV/LSB) |
| adapter voltage | s16 `+0xE` | `× 32.2266` | mV (32.2266 mV/LSB) |

These scales produce exact round values for the charge thresholds, which is strong
evidence they are the real conversions:

- `1042 × 0.7673 = 799.5 mA` → CC target 0.8 A
- `1434 × 0.7673 = 1100.3 mA` → over-current 1.1 A
- `65.16 × 0.7673 = 50.0 mA` → CV current band
- `104.26 × 0.7673 = 80.0 mA` → CV termination
- `2103 × 6.8481 = 14.40 V` → CV setpoint
- `2168 × 6.8481 = 14.85 V` → foldback
- `2191 × 6.8481 = 15.00 V` → hard over-voltage
- `1563 × 6.8481 = 10.70 V` → low battery
- `1242 × 6.8481 = 8.51 V` → cutoff
- `730 × 6.8481 = 5.00 V` → no battery / short

## Measurement origin (confirmed)

The voltage/current/adapter values are **local W800 ADC measurements**, not BMS or mainboard data.

```
W800 ADC/DMA
  -> raw channel buffer 0x2001F0C0
  -> vTaskDrivAdcDataCollec (task name at 0x14C8AC)
       producer 0x0813A7FC, called from 0x081343AE
  -> 66-byte ADC message on queue "xHandleQueueDMAAdc" (handle 0x2001E910)
       queue created at 0x0813A4F8; failure string at 0x814D360
  -> consumers via 0x0813A51C:
       0x2001EFE0 (charge FSM copy)
       0x2001F048 (gauge/display copy)
  -> +4 current, +8 battery voltage, +0xE adapter voltage
```

- The raw ADC fields are read from `0x2001F0C0` by getters at `0x8127C44`–`0x8127D70`.
- The BMS is a protection board. The single BMS-to-mainboard pair is power and/or
  NTC, not SOC data.
- SOC is therefore estimated locally. `batCap` is at `0x2001F08C`; it is set by
  `0x080F7F30` (`set_battery_percent`) and distributed on queue `0x20002DD8`
  (2-byte percentage/status messages). The gauge/charge task is `0x080F8564`;
  the low-voltage task is around `0x080F90xx`.
- The gauge capacity table is 13 IEEE-754 floats at RAM `0x2000039C`, copied from
  flash `0x0814DE0C`:

```
130, 160, 220, 390, 450, 500, 700, 900, 1100, 1250, 1400, 1550, 1700
```

It maps percentage to usable capacity, with 5% steps below 20% and 10% steps above.

## State machine

The thresholds below are the **stock LiFePO4** profile; the Li-Ion build
replaces them (see **Li-Ion adaptation**).

State is `u32` at `0x20002D9C`, dispatched through the table at `0x08143210`.

| State | Entry | Meaning / evidence |
|---|---|---|
| 0 | `0x080F5AE6` | idle / return |
| 1 | `0x080F62C0` | start/restart: reset counters, PWM 0, target 1042 if adapter present; power-on-no-battery check (`CHG powerOnNoBat trig on volt fall`) |
| 2 | `0x080F620E` | **dock detect / detect-switch**: ramp PWM +3, watch current; after 3 good samples go to 3; logs `charge detsw`, `befdetCur` |
| 3 | `0x080F6142` | **pre-start voltage classification**: logs `prestar-vol:%d,pwm:%d` and selects:
  `<730` → state 14 short; `<1563` → state 4 trickle; `<2088` → state 5 CC; `2088..2108` → state 6 CV; `>=2108` → retry/over path |
| 4 | `0x080F60DA` | **trickle**: current loop on target 1042; move to CC when voltage enters `1563..2176` for 11 ticks; logs `charge trickle` |
| 5 | `0x080F619A` | **CC (constant current)**: proportional current loop; move to CV when voltage in `2103..2176` for 11 ticks; logs `charge cc` |
| 6 | `0x080F6022` | **CV (constant voltage / taper)**: combined voltage+current loop around 2103; termination timer; logs `charge cv`, `CV charge over time` |
| 7 | `0x080F5BF4` | **supervisor/re-evaluate**: reads battery %, checks OV/OC, dispatch back to 1/2/4/5/6/9/12/14; 60 s retry |
| 9 | `0x080F5FEC` | **charge over / stopped**: PWM forced 0, retry timer (60 s) then state 7; logs `charge over` |
| 12 | `0x080F5D2C` | **voltage fault handler**: logs `CHG err volt %d at %u`, `bs:%d,vs:%d,bc:%d` |
| 14 | `0x080F6410` | **suspend/error latch**: PWM 0, logs `CHARGE_SUSPEND go full`, `over charge to full`; retry/full decisions |
| 15 | `0x080F5E94` | **full-check / status-2**: logs `CHARGE check status 2 full`; can return to state 7 after 60 s |

States 0/8/10/11/13 are no-ops (`0x080F5AE6`).

### Typical sequence

```
plug in
  state 1 (adapter present, start)
  state 2 (dock/detect switch, ramp PWM until current flows)
  state 3 (classify battery voltage)
      ├─ v < 10.7 V  -> state 4 trickle
      ├─ v < 14.30 V -> state 5 CC
      └─ v ≥ 14.30 V -> state 6 CV
  state 4 trickle -> state 5 CC when v > ~10.7 V
  state 5 CC      -> state 6 CV when v ≥ 14.40 V for 11 ticks
  state 6 CV      -> full when current < baseline+80 mA for 31 ticks
       (or state 9 "CV charge over time" on timeout)
  full path sets battery 100 %, PWM 0, logs "charge full"
```

## PWM / current control

Globals:

| Address | Meaning |
|---|---|
| `0x20002D9A` | PWM duty request (s16, 0–255) |
| `0x20002D4A` | last applied PWM duty |
| `0x20002DA2` | current target (raw), normally **1042** |
| `0x20002D58` | current baseline/offset (raw) |
| `0x20002D5A` | 11-tick band timer |
| `0x20002D2C` | CV main tick counter |
| `0x20002D30`, `0x20002D32`, `0x20002D31` | CV/voltage state flags |
| `0x20002D2A`, `0x20002D3A`, `0x20002D4C` | fault/OV counters |
| `0x20002D80`, `0x20002DBC`, `0x20002D56` | retry/scan counters |

Duty is applied by `0x080D5F4C(3, duty)`, which writes the PWM controller at
`0x40011E00`.

### CC loop (states 4 and 5)

```
err = target - measured_current
if (measured < target) {
    if (err in small band)        duty += 1
    else                          duty += max(10, err / 65.16)   // 40 for some paths
    duty = min(duty, 255)
} else {
    duty -= max(10, (measured - target) / 65.16)                // proportional decrease
}
apply PWM
```

- Trickle uses a tighter increment band (`err-11 < 31`), CC uses `err-27 < 39`.
- Both states also run band timers and mode transitions on voltage.

### CV loop (state 6)

The combined law is at `0x080F64D2` and `0x080F6714`/`0x080F6A00`:

```
if (I > target + 50mA)                 // raw 1042+65
    duty -= (I - target) / 65.16
else if (V < 14.40V)                   // raw < 2103
    duty += min(10, (2103 - V) / 5)
else if (V > 14.40V)
    duty -= min(10, (V - 2103) / 5)    // also clamped by current duty
apply PWM
```

So CV is implemented as a **voltage foldback** (reduce current when V rises),
with a 50 mA current headroom, not a true analog CV loop. The dock/charger
supplies the voltage; the MCU limits current to keep V near 14.40 V.

### Termination

State 6 (`0x080F6022`):

```
tick++
if (tick <= 300) return
if (I < baseline + 80mA)  taper_timer++
else                      taper_timer = 0
if (taper_timer >= 31)     -> full path (0x080F6D64/0x080F6D80)
if (tick > 90000)          -> state 9 "CV charge over time", PWM = 0
```

Full path (`0x080F6D80`):

```
battery_percent = 100
PWM = 0
log "5--adjustingFlag TRUE", "charge full"
```

## Protection / fault behavior

The table below is the **stock LiFePO4** profile; the Li-Ion build has higher
voltage limits (see **Li-Ion adaptation**).

| Condition | Threshold | Action / log |
|---|---|---|
| battery short / no battery | V raw < 730 (≈5.0 V) | state 14, `charg err bat short` |
| low battery / restart | V raw < 1242 (≈8.5 V) | state 1, `force charge again` / `charge again` |
| low-voltage restart | V raw < 1870 (≈12.8 V) after retries | state 1 |
| high current foldback | I raw ≥ 1434 (≈1.1 A) | decrement PWM by 5 each cycle; persisted OV/OC leads to `charg err OC` / error |
| CV over-voltage foldback | V raw ≥ 2168 (≈14.85 V) | PWM −10 |
| hard over-voltage | V raw ≥ 2191 (≈15.0 V) | error/retry, `charge err OC` |
| PWM too low | PWM < 100 | `charg err PWM<100` |
| open circuit / no current | PWM max and no current | `CHG ERR offPWM`, `CHG ERR start PWM` |
| CV timeout | 90000 ticks | `CV charge over time`, state 9 |
| adapter drop | queue flag absent | state 1/7 restart |

Other strings in this subsystem:
`charge over`, `over charge to full`, `CHG un full restart`,
`cv charge again`, `cv no bat`, `cv recover`, `charge again`,
`CHG err volt %d at %u`, `CHARGE_SUSPEND go full`,
`CHARGE check status 2 full`, `charg open 3.3v`.

## Dock/charge entry

`0x080F57F4` (called when docking / charge input appears):

- resets the FSM state to 1 and clears counters;
- if battery voltage is already below ~8.0 V at power-on, sets the
  "power-on no battery" flag and logs `CHG powerOnNoBat`;
- prints `enter charge %d`;
- reads battery percent; if `< 70 %` and status is 3, logs `charg open 3.3v`
  and drives GPIO helpers `0x080D8894(2,18)`, `0x080D87E8(0,18)` and
  `0x080D8894(2,5)` (likely charge-enable / 3.3 V rail / dock switch).

## Physical interpretation

The pack is a **4S1P LiFePO4** pack: 4 × 3.2 V nominal = **12.8 V nominal**
(owner-confirmed). Using the firmware's own scales, the charge profile is:

```
CC    = 0.80 A   until 14.40 V
CV    = 14.40 V  (current taper, terminate at ~80 mA)
OV    = 14.85 V foldback / 15.00 V fault
LOW   = 10.70 V
CUT   = 8.51 V
NOBAT = 5.00 V
```

Per cell (÷ 4):

| Threshold | Pack | Per cell | Note |
|---|---|---|---|
| CC→CV | 14.40 V | **3.600 V** | CV setpoint (LiFePO4 ~3.65 V max) |
| OV foldback | 14.85 V | 3.713 V | current foldback starts |
| hard OV | 15.00 V | 3.750 V | fault / retry |
| low battery | 10.70 V | 2.675 V | restart charge |
| nominal check | 12.81 V | **3.200 V** | exactly nominal; raw 1870 |
| cutoff | 8.51 V | 2.128 V | deep cutoff |
| no battery | 5.00 V | 1.250 V | short / absent |

The 14.40 V CV is a sensible LiFePO4 charge target (~98–99 % of a 3.65 V/cell
full charge) and leaves margin to the 15.0 V/3.75 V fault limit. No charger-IC
model string is present; current is MCU-controlled through PWM ch. 3, so the
charge FET/charger part itself still cannot be identified from firmware alone.

## Li-Ion adaptation (`liion_repack`)

The stock profile above is LiFePO4. A 4S1P Li-Ion build is produced by
`liion_repack/patch_liion.py`. It changes the charge FSM, the gauge capacity
table, and the checked-in build disables OTA.

| Function | LiFePO4 stock | 4S Li-Ion build |
|---|---|---|
| CV target | 14.40 V | **16.60 V** (4.15 V/cell) |
| CV band | 14.30–14.44 V | 16.50–16.70 V |
| CC→CV band | 14.40–14.90 V | 16.60–16.85 V |
| Trickle split | 10.70 V | **12.00 V** (3.0 V/cell) |
| Low / force charge | 8.51 V | **11.00 V** (2.75 V/cell) |
| Retry | 12.81 V | 12.80 V (keep) |
| OV foldback | 14.85 V | **16.80 V** (4.20 V/cell) |
| OV hard | 15.00 V | **16.90 V** (4.225 V/cell) |
| OV error | 15.10 V | **17.00 V** (4.25 V/cell) |
| battery-task backstop | 15.81 V | **16.90 V** |
| CC target | 0.80 A | 0.80 A (keep) |
| over-current | 1.10 A | 1.10 A (keep) |
| gauge capacity | 1700 mAh usable | **2700 mAh usable** (checked-in) |
| OTA | enabled | **disabled** (`0x08127398` stubbed) |

`--capacity-mah` is the **usable** pack capacity at the selected CV/cutoff, not
the nominal cell capacity. For a 4S1P pack, series cells do not add mAh:
4 × 3000 mAh = 3000 mAh nominal, and roughly 2700 mAh usable at 16.6 V CV and
~3.0 V/cell cutoff. The script default is a conservative 2000 mAh; the checked-in
build uses 2700 mAh. The 13-entry table is scaled by `capacity_mah / 1700`; its
shape remains LiFePO4-like, so a measured Li-Ion curve is more accurate.

Li-Ion caveats:

- OV hard/error are 16.9/17.0 V = 4.225/4.25 V/cell. The BMS must be the primary
  OV protection at ≤4.25 V/cell. The CV target is safer at 4.15 V/cell.
- CV 16.6 V may be below some BMS balancing thresholds; verify balancing, or
  consider a 4.20 V CV build.
- The charge FSM does not monitor pack temperature. Use a BMS with NTC/temperature
  cutoff.
- Full charge is 16.8 V vs the old LiFePO4 ~14.4 V; verify the 3.3 V buck, input
  capacitors, motor driver, charge FET/inductor, and motors for 16.8 V.
- The checked-in build stubs the Tuya OTA start handler at `0x08127398`, so new
  OTA sessions cannot start. A stock OTA would revert the Li-Ion profile.
- The Li-Ion build is based on the stock app, not the UART0 logging build; normal
  UART0 logging remains disabled.

## Confidence / open items

- **High confidence**: FSM address/state table, PWM channel 3, target 1042,
  voltage thresholds 2103/2168/2191/1563/1242/730, CV taper/termination, faults.
- **High confidence**: current scale 0.7673 mA/LSB (setpoints become exact round
  values), voltage scale 6.8481 mV/LSB (setpoints become 14.40/14.85/15.00 V).
- **Medium**: exact tick period of the FSM (timers are in ticks; the task period
  was not measured). Assume 100 ms–1 s.
- **Confirmed**: voltage/current are local DMA ADC measurements (`0x2001F0C0` →
  `vTaskDrivAdcDataCollec` → queue `0x2001E910` → `0x2001EFE0`/`0x2001F048`).
- **Confirmed**: `batCap` is local; the gauge table is at `0x2000039C` / flash
  `0x0814DE0C`, and the BMS does not report SOC.
- **Li-Ion build**: verified; CV 16.60 V, 2700 mAh usable, OTA disabled.
- **Not determined**: charger/FET part number, whether the dock supply is
  current-limited in hardware, the exact Li-Ion gauge curve, and whether the
  BMS balances/protects temperature. Stock chemistry is 4S1P LiFePO4; the
  Li-Ion build is for a 4S1P 3000 mAh pack.

## Useful search terms in `app.disasm.txt`

```
80f5ad4    charge state machine
20002d9c   charge state
20002da2   CC current target
80d5f4c    PWM setter
81433ec    "charge trickle"
81433fc    "charge cc"
8143408    "charge cv"
814346c    "charge full"
8143478    "CV charge over time"
8143508    "CHG err volt"
814359c    "CHARGE_SUSPEND go full"
813a7fc    ADC collector producer
2001e910   ADC data queue
80f7f30    set battery percent
2001f08c   batCap percentage/status
814de0c    gauge capacity table
8127398    OTA start handler
```
