# Agent 0.1.244 — F175 disarm releases owned_identity_changed (00019)

**Agent:** 0.1.244  
**Scope:** exact FANDA 00019 F171/F175 radiator pump. Other units unchanged.
Keeps **0.1.242** F114 R198 null `relay_on` heal.

## Problem

Live 00019 (inventory 2026-12-20 11:27 Europe/Prague): Cloud F171
`phase=disarmed`, `regulation_sensor=kitchen`, `room_reg=669280e2…`; Agent
hold `owned_identity_changed`, `regulation_sensor=hallway`,
`room_reg=2c609e9a…`, `owns_relay=true`, `physical_control_active=false`.

`cycle()` checked owned identity **before** `phase==disarmed`, so Cloud
disarm never released the hold. OTA to main 0.1.242 does not fix this.

## Fix

On Cloud `phase=disarmed`, release relay ownership and adopt Cloud identity
fields **before** the owned-identity hold. No HA pump write
(`explicit_disarm_no_write`). Identity hold still applies while Cloud is
`armed` or `shadow`.

R198 `VERSION` is `0.1.244` so the 0.1.242 F114 heal stays active
(`installed() == VERSION`).

## Non-goals

- No merge / OTA / VPS / production DB write
- No reuse of Agent PR #111 (version 0.1.242 collision)
- 0.1.243 remains reserved by open Agent PR #113

## Verify

```sh
PYTHONPATH=iqfanda-agent/rootfs/app python -m unittest \
  iqfanda-agent.tests.test_f171_midea_00019_thermostat \
  iqfanda-agent.tests.test_f175_00019_pump_hysteresis -v
```

Realistic replay uses inventory
`inventura-00019-f171-pump-20261220-112719.json`.
