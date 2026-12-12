# Agent 0.1.225 — 00013 R87 `pump_registry_drift` IEEE bind

## Příčina (diagnóza 08:28 UTC / Agent 0.1.224)

`_confirm_hardware` v `f47_local_pumps_00013.py` vyžadovalo, aby
`device_id(switch.sonoff_mini_zb2gs_spinac_5)` **a**
`device_id(switch.sonoff_mini_zb2gs_spinac_6)` oba přesně rovnaly pinu
`REGISTRY=ac89cb802d360fa4d08b89ea31673f76` (HA device_registry id
SONOFF MINI-ZB2GS IEEE `08:fd:52:ff:fe:07:87:d9`).

Cloud #91 poslal `enable_v1` i `program_v1` (08:21, 08:26:28, 08:26:41 UTC) —
oba failed: `pump_registry_drift`. R87 zůstalo nearmed, `_5` ON od 11.12.,
room 21.9 (≥ 21.7 → house_satisfied) by po arm vypnul podlahu.

`floor_stale` u mixeru je **jiné** čidlo (`sensor.owon_ths317_et_4` supply) —
nezastavuje R87 vypnutí podle vnitřní teploty (`sensor.ewelink_snzb_02p_teplota`).

## Oprava

Preflight přijme bind, když:
1. obě entity mapují na pin `REGISTRY`, nebo
2. obě na live ZHA `device_reg_id` stejného IEEE, nebo
3. ZHA inventory obsahuje obě entity_id `_5`/`_6` na unikátním IEEE zařízení
   (i když `device_id()` chybí / se obnovilo).

Split `left != right` zůstává reject. Bez ručního zásahu uživatele.

## Replay

- Driftnutý `device_reg_id` → enable armed.
- Log 08:28: room 21.9 / 21.5±0.2 / `_5` on / fire cold / floor sensor stale
  → auto-arm + `_5` OFF (`floor_idle_without_sensor`).

## Deploy

**Nenasazovat bez schválení.** Po instalaci 0.1.225 Cloud znovu zařadí
enable/program (heartbeat); uživatel nemusí nic mačkat.
