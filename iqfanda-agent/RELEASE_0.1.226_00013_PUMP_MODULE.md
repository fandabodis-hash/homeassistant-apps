# Agent 0.1.226 — 00013 R87 čerpadla na vlastním SONOFF

## Příčina (diagnóza 17:35 Praha / Agent 0.1.225)

PR #94 (0.1.225) přijme `_5`/`_6` jen když patří k IEEE směšovače
`08:fd:52:ff:fe:07:87:d9` (pin `REGISTRY=ac89cb802d360fa4d08b89ea31673f76`,
nebo live `device_reg_id` toho uzlu, nebo jeho ZHA `entities`).

V 16:35 UTC směšovač pořád reguluje (`opening`). Jeho cyklus volá
`_confirm_hardware`, které vyžaduje `device_id(spinac_3) == device_id(spinac_4) == REGISTRY`.
Pin se tedy u směšovače neobnovil. Podlaha `spinac_5` a krb `spinac_6` na tom
uzlu nejsou (2kanálový MINI-ZB2GS už obsadily `spinac_3`/`_4`). 0.1.225 proto
dál vyhodí `pump_registry_drift`.

Enable a program z 16:11:01 UTC vznikly najednou (Cloud `queue_local_r87_program`,
krb 43/38, ne ranní 44/39). Merge #94 byl 16:02:56 UTC. V logu není čas
`agent_update`, takže nejde na vteřinu říct, jestli 16:11 ještě jelo 0.1.224.
Na tom nezáleží: 0.1.225 na tomhle zapojení drift vyhodí znovu. Znovu uložit
termostat nestačí.

Obraz: `Dockerfile` je `COPY rootfs /`. `config.yaml` `version` / `software_version`
a soubor `VERSION` jsou ve stejném rootfs jako `f47_local_pumps_00013.py`.
Jednotka, která hlásí 0.1.225, ten kód má.

`pump_registry_drift` emituje jen `_confirm_hardware` (enable, auto-arm
programu i 12s cyklus). `command_worker` jen přepíše výjimku do resultu.

## Oprava

Preflight najde SONOFF MINI-ZB2GS, který:

1. má `device_reg_id` shodné s oběma `device_id(_5)` a `device_id(_6)`, nebo
2. v raw ZHA `entities` (`{entity_id, name}`, HA 2025.12) má obě entity,
3. nebo pořád sedí na historickém pinu (záloha 0.1.224).

Split `left != right` zůstává reject. Cizí model taky.

## Replay (16:11 payload + telemetrie 17:35)

Druhý MINI-ZB2GS drží `_5`/`_6`. Směšovač drží `_3`/`_4` na pinu.
0.1.225 → `pump_registry_drift`. 0.1.226 → arm bez sepnutí relé, program
uloží on 43 / off 38. Cyklus: místnost 21.7 ≥ 21.7 → dům spokojený;
voda 44.8 ≥ 43 → `_6` ON. `_5` zůstane ON, protože odvod tepla z krbu
podlahu drží, dokud voda neklesne na 38 °C a podlaha není ≥ 45 °C.

## Deploy

**Nenasazovat bez schválení.** Po instalaci 0.1.226 Cloud znovu zařadí
enable/program. Uživatel nemusí přemapovat entity.
