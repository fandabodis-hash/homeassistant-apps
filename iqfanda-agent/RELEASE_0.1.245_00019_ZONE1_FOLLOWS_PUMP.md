# Agent 0.1.245 — 00019 zone 1 follows radiator pump

**Agent:** 0.1.245  
**Scope:** exact FANDA 00019 only. Other units unchanged.
Keeps **0.1.244** disarm-before-identity and **0.1.242** F114 R198 null `relay_on` heal.

## Behavior

When F171 is armed and automation is enabled:

- Pump ON → zone 1 ON, using existing F169 FC06 holding register 0 bit 1.
- Pump OFF → zone 1 OFF only if existing F169 OFF guards allow it. Never force OFF.
- Order: ON zone 1 first, then pump. OFF pump first, then zone 1.
- Shadow, disarm, automation disabled, and foreign identity do not write zone 1.

No outlet setpoint writes. No weekday schedule. Comfort/frost unchanged.

## Non-goals

- No merge / OTA / VPS / production DB write / live F169 command
- 0.1.243 remains reserved by open Agent PR #113

## Verify

```sh
PYTHONPATH=iqfanda-agent/rootfs/app:iqfanda-agent/tests python3 -m unittest \
  test_f171_midea_00019_thermostat test_f171_offline \
  test_f175_00019_pump_hysteresis test_f175_00019_hold_replay_0244 \
  test_f175_00019_zone1_follow test_f169_agent -v
```

Realistic replay uses inventory
`inventura-00019-f171-pump-20261220-213457.json` (armed, pump ON, kitchen 20.4 °C)
plus F169 fake transport guards from `test_f169_agent.py`.
