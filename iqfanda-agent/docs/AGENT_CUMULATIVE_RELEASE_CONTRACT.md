# Závazný kumulativní kontrakt TNG IQ FANDA Agent

Potvrzeno uživatelem 28. 11. 2026. Platí pro všechny instalace, všechny budoucí verze a všechny technologie, nikoli pouze pro SolarEast 00016.

## Povinná invarianta
Nová verze musí zachovat všechny funkční a schválené schopnosti předchozích verzí, včetně funkcí starších ověřených verzí, které případně nebyly korektně převzaty. Nový hardware je doplněk společného Agenta, nikoli důvod k vytvoření samostatného produktu, odstranění nebo regresi jiné technologie. Žádná existující funkce se nesmí změnit či odstranit bez výslovného schválení uživatele.

## Architektura
- Jeden společný distribuovaný Agent, modulární ovladače a jednotná lokální regulační logika.
- Katalog hardware, mapa registrů a hydraulická šablona jsou oddělené. Aktivace driveru pouze podle ověřené konfigurace konkrétního zařízení, identity, kompatibility a portu; nikdy pouze podle čísla verze.
- Jediný vlastník konkrétní sériové sběrnice. Neaktivní ovladače neotevírají porty, neposílají povely ani nespouštějí vlastní regulační smyčky. Více technologií může být současně aktivních v jedné instalaci, pokud mají kompatibilní konfiguraci a bezpečně řešené vlastnictví sběrnic.
- Regulace běží lokálně i při nedostupném VPS a internetu. Zachovat lokální konfiguraci a bezpečnostní ochrany výrobce.
- Zachovat všechny dříve schválené funkce FVE (GoodWe, FoxESS, SolaX, DEYE), baterií/BMS (včetně manuálního nabíjení, vybíjení a STOP/AUTO), generátorů, tepelných čerpadel a topných okruhů, Zigbee, Wi-Fi, RS485/RS232, fyzických čidel a kontaktů, síťových/instalačních funkcí, aktualizací, telemetrie a dalších skutečně zavedených modulů. Seznam je neuzavřený; není tvrzením, že každý uvedený ovladač je v aktuálním release fyzicky ověřen.

## Vydávací brána
1. Identifikovat skutečně ověřený kumulativní základ a všechny dříve schválené funkce; nejvyšší číslo verze samo o sobě není důkazem kompletnosti.
2. Evidovat manifest schopností, driverů, příkazů, konfigurací a testů; porovnat se všemi relevantními dříve ověřenými základy. Zachovat staré formáty nebo provést bezpečnou zpětně kompatibilní migraci. Chybějící funkce je release blocker.
3. Dodat izolovaný přídavek. Přesný zdrojový diff, ochrana nesouvisejících souborů, regresní testy všech existujících funkcí a nového ovladače. Bez výslovného schválení neměnit chování stávajících modulů.
4. Ověřit neaktivní driver, chybnou identitu, souběžný hardware, výpadek internetu, ztrátu telemetrie, restart, bezpečný STOP a rollback. Statické/mock testy nejsou důkazem fyzické funkčnosti.
5. Pilotní canary pouze na určeném zařízení s fyzickými odečty a potvrzením nezměněných stávajících funkcí; žádná automatická plošná aktualizace. Nové funkce slučovat do společného vývojového kandidáta, nezvyšovat verzi při každém dílčím kroku.
6. Publikovat až po schválení a ověření příslušných regresí, kompatibility a rollbacku. Zálohy mimo VPS na PC1 E:; žádné archivy záloh na VPS, žádné prune ani přímé DB zápisy do Agenta.

## Pilot SolarEast 00016
SolarEast 12 kW, 230 V, 1 fáze; rozšíření společného Agenta o kompatibilní Modbus RTU driver a lokální regulaci HPT-02. Agent 0.1.126 na 00016 je historická instalovaná verze, nikoli základ pro nový společný release. Přesný výrobní typ, aktuální podpis regulátoru a kompatibilita mapy zatím nejsou ověřené. F178 je pouze lokální čtecí diagnostika; nejedná se o Agent release. Zdroj main má při kontrole VERSION 0.1.184; úplnost této verze ani její plošné nasazení nejsou tímto dokumentem potvrzeny.

## Stav
Dokumentační kontrakt, ne implementovaná vydávací brána. Navazuje na F133 (additive-only 0.1.177) a rozšiřuje jeho princip na všechny budoucí verze. Žádné změny běžícího software, čísla verze, ochranných manifestů, konfigurace zařízení ani distribuce.
