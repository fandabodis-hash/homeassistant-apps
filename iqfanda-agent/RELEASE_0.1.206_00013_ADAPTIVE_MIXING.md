# TNG IQ FANDA Agent 0.1.206 – F47 R172 + local R87, model 00013

## Problem
1. Underfloor mixing on Lacina 00013 behaved poorly (R171 cadence 5 s/15 s × 12 pulses).
2. Fireplace/floor pumps (R87) ran only as VPS worker → internet outage risks fireplace overheat.

## Change (00013 only)
### Mixing
- Adaptive ON: **1.5 / 2.5 / 4.0 s**; settle **30 s**; deadband **0.5 °C**; max **3** pulses/OWON sample.
- Legacy on-disk 3s/15s and 5s/15s remain armed; runtime applies new cadence.

### Local R87 pumps
- New Agent loop `f47_local_pumps_00013` (thread `f47-00013-local-pumps-r87`):
  - `_6` fireplace: user `on_c`/`off_c` hysteresis (default 55/45).
  - `_5` floor: `(house_demand OR fire_heat_dump) AND floor < 45 °C`.
  - Missing floor sensor → no floor command; missing fire sensor → hold fireplace pump.
  - Config/state on `/config/f47_00013_local_pumps_r87*.json`; 12 s cycle; no cloud in loop.
- Arm via `zigbee_pumps_local_enable_v1` with mandatory `handoff=vps_r87_stopped`.
- Program sync via `zigbee_pumps_local_program_v1` (disk only).
- When armed, cloud/VPS `zigbee_switch_set` on `_5`/`_6` is refused (`local_pumps_own_outputs`).

## Tests
- Mixer: 42 unit + plant sim (old vs new).
- Pumps: 23 unit — 11 R87 parity scenarios, offline restart, outage-while-hot, return-internet program sync, replay vs pure decide().

## Rollout
Publish via git; install **only** F800711-TNG-00013 through the TNGIQFANDA portal after:
1. Stop VPS `tng-f47-r87-00013-pumps.service`.
2. Arm local pumps (`handoff=vps_r87_stopped`) + mixer as needed.
Do not auto-roll fleet. Model 00012 and unrelated runtimes unchanged.
