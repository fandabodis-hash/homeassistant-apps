# Agent 0.1.235 — Zigbee stáří + portálový manual override

## Problem

00013 Lacina (2026-12-13): OWON THS317-ET / SNZB teplotní čidla při stabilní
teplotě nic neodesílají (úspora baterie). HA drží poslední číslo, zařízení je
online (LQI/baterie OK), ale Agent 0.1.229–0.1.234 odmítal měření starší než
**300 s** (`MAX_SENSOR_AGE_S` / mixer `max_age_seconds` / `servo_floor_fresh`).
R87 ztratil požadavek na topení, `_5` vypnul, směšovač zavřel (`pump_off_close`).
Přímé ZHA čtení končilo `zha_zigbee_timeout`.

## Change

- **R87** (`f47_local_pumps_00013`): platná numerická hodnota + HA entita online;
  stáří jen telemetrie + pojistka **6 h**.
- **Směšovač** (`three_point_mixing_valve._supply`): totéž; přijímá
  `last_reported` nebo `last_updated`; `unavailable` → `floor_offline`.
- **`servo_floor_fresh`**: trust HA last value v rámci pojistky; ZHA force-read
  jen při `require_direct` / bez použitelné HA hodnoty (timeout už neshazuje
  regulaci).
- **F114 / F171**: emergency fuse 6 h; F114 ER po 60 min zůstává informativní.
- Ochrana **48 °C** / limity teplot beze změny — stále z poslední známé hodnoty.
- **Manual override:** `zigbee_pumps_local_manual_override_v1` (enter/exit) —
  R87 armed zůstává, cloud `zigbee_switch_set` na `_5`/`_6` po confirm+timeout;
  safety latch 48 °C běží dál; audit na disku. Servo = stávající local_manual.
- Cloud (samostatný PR): shadow stáří + admin API `/manual-override/*`.

## Preserve

Vše z **0.1.234** (R87/mixer disarm, Supervisor OTA fallback) a starší
řetězec 230–233 (latch 48 °C, pump-off close, wait at 100 %).

## Verify

Replay: 23+ min ticho při room 20.2 / target 23 / floor 21.3 → `_5` ON.
Offline `unavailable` stále hold. 7 h → emergency reject.
