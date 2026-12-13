# Agent 0.1.236 — vzdálený recovery + fail-safe topení

## Proč
Lacina 00013 (live 0.1.229): OTA bez update entity, žádný restart Agentu z
portálu, při výpadku čidla/R87 hrozil výjezd. 0.1.234+ umí Supervisor OTA;
0.1.235 sensor age + manual override. 0.1.236 doplňuje recovery kanály.

## Co je nového
1. OTA diagnostika (missing / version_drift) + Supervisor fallback beze změny.
2. Příkaz `agent_self_restart` (Supervisor `/addons/self/restart`).
3. Watchdog: crash-loop, `last_known_good`, OTA timeout → `agent_health_v1`.
4. R87: `house_sensor_hold` při offline pokojovém čidle.
5. Addon `watchdog:` na ingress — Supervisor znovu startuje padlý proces.

## Bootstrap starších Agentů (< 0.1.234)
Chicken-egg: Supervisor OTA z portálu na 0.1.229 **neexistuje**. Cesty:
telefon HA Doplňky→Aktualizovat; spekulativní Reset OS; teprve potom portál.

## Testy
`test_agent_recovery_0236` (00013 entity missing/drift + supervisor fallback
replay, watchdog, self-restart contract, house hold). Regression 0235 +
store reload.

## Nasazení
Jen git. Fanda OTA přes portál po schválení. Cloud recovery API v souběžném PR.
