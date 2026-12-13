# Agent 0.1.238 — mixer band + 48 °C calibrate-to-0

Základ: **0.1.237** OTA harden (`cursor/ota-harden-0237-d759` / Agent **#105**),
ne přímo `main` 0.1.236. Jen git/PR, bez merge a bez deploye na jednotky.

Pořadí 00013: **0.1.236 → 0.1.237 (OTA) → 0.1.238 (ventil)**.

## OTA z 0.1.237 zůstává

- Supervisor fallback čeká na `version_latest` (180 s), `store/reload` max 1× / 30 s
- Hláška „nevidi verzi“ / „nevidi cilovou verzi“
- Heartbeat `addon_store_v1` bez reload/install a bez `agent_update_probe`

## Ventil (nové v 0.1.238)

- V `[target−2, target]` hold. Pod pásmem open → wait na 100 % (studená AKU OK).
- ≥48 °C: plná CLOSE kalibrace na 0 %, snap polohy, hold, pak krátké OPEN
  pulsy zpět do pásma. R87 latch `_5` beze změny.

Testy: `test_falling_aku_does_not_close_valve_in_band`,
`test_fireplace_on_spike_48_calibrates_zero_then_opens_to_band`,
plus `test_agent_ota_harden_0237` (nezměněno).
