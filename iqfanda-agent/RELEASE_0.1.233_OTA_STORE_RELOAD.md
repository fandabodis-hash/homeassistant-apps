# Agent 0.1.233 — OTA store/reload před portálovým update

## Proč
Na `F800711-TNG-00013` (Lacina) portál nabízel schválenou **0.1.232**, live zůstalo **0.1.229**, sloupec Aktualizace: „Předchozí pokus selhal – lze opakovat.“ Publish `main/iqfanda-agent/config.yaml` = 0.1.232 byl v pořádku. Agent do 0.1.232 záměrně nevolal Supervisor `POST /store/reload`, jen Core `update_entity` — HA často nevidělo nový tip a validace padala na „nevidi verzi …“.

## Změna
1. `reload_addon_store()` → `POST http://supervisor/store/reload`
2. Pak stávající `update_entity` + wait na **přesný** `target_version`
3. Žádná instalace meziverze (staged) přes remote OTA

## Ověření (simulace)
`python3 -m unittest iqfanda-agent.tests.test_agent_updater_store_reload`

## Nasazení
Fanda přes portál. Jednotky bez store refresh jednou: HA → Obchod → ⋮ → Zkontrolovat aktualizace, pak retry.
