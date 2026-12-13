# Agent 0.1.234 — 00013 R87/mixer disarm + OTA bez update entity

## Proč
Live 00013 (Lacina) na **0.1.229** short-cycluje `_5` a ventil kmitá; portál OTA padá na chybějící HA `update.*` entitu; cloud nemůže force-on `_5` dokud R87 owns_outputs.

## Změna
1. `zigbee_pumps_local_disarm_v1` + `zigbee_servo_local_disarm_v1` (handoff `cloud_emergency_manual`)
2. `agent_updater`: fallback Supervisor `/addons/self/update` když Core update entita chybí
3. Replay test Lacina AKU~46 + disarm ownership

## Ověření
`PYTHONPATH=rootfs/app python3 -m unittest tests.test_f47_r87_disarm_and_lacina_replay tests.test_agent_updater_store_reload`

## Nasazení
Bez auto-deploy. Fanda/klient: HA → Doplňky → TNG IQ FANDA Agent → Aktualizovat na tip, pak cloud emergency API / portál.
