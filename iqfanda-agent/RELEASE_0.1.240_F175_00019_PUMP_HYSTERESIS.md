# Agent 0.1.240 — F175 00019 pump hysteresis

Exact FANDA **00019** only.

## Behaviour

- Portal/cloud settings: `regulation_sensor` (`kitchen`|`hallway`), `hysteresis_c` (0.2–2.0, default 0.5), `automation_enabled`.
- Local decide: ON at `target − hyst/2`, OFF at `target + hyst/2`.
- Min on/off dwell: 120 s.
- Sensor loss: antifreeze fail-safe at 5 °C (ON when unknown/cold; hold when last known warm).
- Manual/external relay change still latches ownership (manual priority).
- Legacy dual OR configs without the new fields keep previous behaviour.

## Entities

- Pump: `switch.sonoff_zbminir2`
- Kitchen: `sensor.ewelink_snzb_02p_teplota`
- Hallway: `sensor.tze284_9ern5sfh_ts0601_teplota`

## Tests

- `tests/test_f175_00019_pump_hysteresis.py`
- Existing `tests/test_f171_midea_00019_thermostat.py` (legacy dual)

## Deploy

Git/PR only. No VPS/unit deploy or merge without Fanda approval.
