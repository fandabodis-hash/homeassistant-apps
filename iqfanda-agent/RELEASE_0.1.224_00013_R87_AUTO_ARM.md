# Agent 0.1.224 — 00013 R87 auto-arm + exhausted pump-off close

## Proč 0.1.223 „nenaběhl“

Lokální R87 se **nearmuje instalací Agenta**. Armuje ho jen:
1. jednorázový Cloud příkaz `zigbee_pumps_local_enable_v1` (`handoff=vps_r87_stopped`), nebo
2. (nově) platný `zigbee_pumps_local_program_v1`.

Cloud #90 po uložení termostatu poslal jen **program sync**. Na disku jednotky nebyl `f47_00013_local_pumps_r87.json` → `update_program` → `not_armed` (06:40 UTC, id `2891e6d9`). Relé `_5` zůstalo ON od 11.12. (cloud/manuál), smyčka R87 neběžela (`PUMPS_HEARTBEAT_PRESENT no`).

## Změny

### R87 pumps
- `update_program`: pokud není armed, **auto-arm** z payloadu (stejný config/handoff jako enable), hardware preflight, **bez** zápisu na relé.
- `enable`: idempotentní při už armed; neplatný zbytek configu lze přepsat (dřív `local_configuration_already_exists` i při invalidním souboru).
- Krbové prahy a `heating_allowed` zůstávají v programu; AKU/Cloud switch se po arm odmítá jen na `_5`/`_6` (záměr ownership).

### Mixer (součást 0.1.224)
- Po `lock_recovery_exhausted` + pumpa OFF → pump-off CLOSE na **0 %** (ochrana podlahy). Stuck-ON beze změny.

## Cyklus (po arm)
1. `room ≥ target+h` → R87 `_5` OFF → mixer zavře na 0 % → čeká.
2. `room ≤ target−h` → `_5` ON → mixer OPEN/CLOSE na floor target.
3. Krb dump drží pumpu dle `on_c`/`off_c`.

## Replay
- Diagnóza 08:06 UTC: room 22.0 / 21.5±0.2 / `_5` on / fire cold → auto-arm + `_5` OFF.
- room 21.3 → `_5` ON.
- Exhausted + pump OFF z 88 % → 0 %.

## Deploy
**Nenasazovat bez schválení.** Po instalaci Cloud znovu zařadí program (heartbeat retry / enable+program); uživatel nemusí nic mačkat.
