## 0.1.264 – 00011 schéma: požadavky, hystereze, servo 120 s

- Jen `F800711-TNG-00011`. Smyčka `heating_runtime_00011` zveřejňuje požadavek AKU, hystereze, požadovanou teplotu podlahy a telemetrii serva. Zdvih serva je 120 s, kalibrace CLOSE 150 s.
- Kalibrace jde stejným programem jako na 00013: zařazená CLOSE kalibrace, obnova po zámku, týdenní auto při `hold_in_band` do 25 % po 600 s, a CLOSE na 0 % při 48 °C. Soubory 00013 se nemění.
- Při vypnutém vytápění se servo nehýbe. Poloha zůstane neznámá, dokud kalibrace neskončí. Během CLOSE kalibrace je poloha neznámá.
- 00013, 00015 a 00019 logika se nemění. 0.1.264 je jen v seznamu podporovaných verzí 00019.
- Zachovává 0.1.263 a předchozí schopnosti. **Nenasazovat bez schválení.** Jen git/PR. OTA ne.

## 0.1.263 – 00011 tři bloky vytápění, TUV neaktivní

- Jen `F800711-TNG-00011`. Smyčka `heating_runtime_00011` čte mapování a nastavení 00011. Výchozí stav zůstává vypnutý.
- Topný okruh: čerpadlo manuál / automat / vypnuto, termostat protizámrz / útlum / komfort / přetop / týdenní program, léto / zima, hystereze 0,2 °C.
- AKU: statická teplota nebo ekvitermní křivka, hystereze 1–10 °C. Start na cíli minus hystereze, stop na cíli.
- TUV se uloží a zůstane neaktivní, dokud se o něj nepožádá. Chybějící spínač TUV vytápění nezastaví.
- Třícestný ventil jen když je v mapování 00011 ANO.
- 00013, 00015 a 00019 logika se nemění. 0.1.263 je jen v seznamu podporovaných verzí 00019.
- Zachovává 0.1.262 a předchozí schopnosti. **Nenasazovat bez schválení.** Jen git/PR. OTA ne.

## 0.1.262 – 00011 vytápění prostoru, TUV neaktivní

- Jen `F800711-TNG-00011`. Nová smyčka `heating_runtime_00011` čte mapování a nastavení AKU. Výchozí stav je vypnutý, takže instalace sama nespustí živé vytápění.
- AKU drží konstantní cíl, nebo ekviterm z venkovní teploty. Zákon je stejný jako u Lacina 00013: vypnout na cíli, zapnout o 1 °C níž, jinak držet.
- Třícestný ventil používá existující zákon `decide_three_point`. Maximální teplota vody do podlahy je 20–45 °C, tvrdé zastavení 48 °C.
- TUV cíl se uloží. Ohřev TUV zůstává vypnutý a chybějící spínač TUV vytápění nezastaví.
- 00013, 00015 a 00019 logika se nemění. 0.1.262 je jen v seznamu podporovaných verzí 00019.
- Zachovává 0.1.260 a předchozí schopnosti. **Nenasazovat bez schválení.** Jen git/PR. OTA ne.

## 0.1.260 – F114 preserve bool relay_on on hold

- **F114 top:** při Hold před readbackem (např. `zigbee_device_not_available`)
  už se **nevymaže** dříve známé `relay_on` bool. R198 heal /
  `original_top_claim` tak nezůstane zaseknutý v `relay_on=null` smyčce.
- Staví se na **0.1.259**. Původně 0.1.243 / 0.1.249 (PR #113); main mezitím
  posunulo tip, proto tento successor. OTA jen po Fando ano (00015).
- Battery release history po restacku navazuje na main 0.1.259.
- Zachovává 0.1.259 a předchozí schopnosti. **Nenasazovat bez schválení.** Jen git/PR. OTA ne.

## 0.1.259 – 00011 čte SOC z Pylontech entity_key

- Jen `F800711-TNG-00011`. Místní čtečka SOC v `generator_soc_runtime_00011` bere `baterie.soc` z pole `entity_key`, které vrací Pylontech snapshot.
- Neaktuální SOC dál drží start. Quality musí být `good`. Registr 200 zůstává zakázaný. Ostatní modely se nemění.
- 00019 Midea logika se nemění; 0.1.259 je jen v seznamu podporovaných verzí, aby stávající 00019 cesta na nové verzi Agentu zůstala přijatá.
- **Nenasazovat bez schválení.** Jen git/PR. OTA ne.

## 0.1.258 – 00011 potvrzené zapnutí a vypnutí řízení generátoru

- Jen `F800711-TNG-00011`. Zachovává všechny funkce 0.1.257 včetně monitorování Rotek pouze pro čtení.
- Vlastník nebo administrátor může po potvrzení v portálu zapnout řízení přes přiřazený Zigbee suchý kontakt. Automatický režim řídí podle SOC; ruční start ignoruje SOC a skončí po nastavené maximální době.
- Instalace a aktualizace nechávají řízení vypnuté. Zapnutí zruší staré ruční požadavky. Uložení nastavení pro stejný spínač zachová zapnutí; změna spínače řízení vypne.
- Vypnutí rozpojí kontakt a při nedostupném spínači pokus opakuje. Zůstává bezpečné vypnutí při neaktuálním SOC. Zápisy Modbus a registr 200 jsou zakázané.
- 00019 Midea se nemění; 0.1.258 je jen v seznamu podporovaných verzí.
- **Nenasazovat bez schválení.** Jen git/PR. OTA ne.

## 0.1.257 – 00011 automatika Zigbee a ruční start s max. během

- Jen `F800711-TNG-00011`. Zachovává 0.1.256 včetně SOC start/stop cesty a Rotek FC03 probe.
- Automatický režim dál řídí start/stop podle SOC přes přiřazený suchý kontakt `switch.tz3000_2iiimqs9_ts011f_5`. `switch.sonoff_mini_zbd` se nepoužije.
- Ruční start ignoruje prahy SOC, sepne stejný suchý kontakt a vypne motor po nastavitelném maximálním čase běhu. Potom platí stávající doba odstávky.
- Uložení nastavení ani požadavek ručního startu živé řízení nezapnou. `runtime_armed`, ověření zapojení a fail-safe zůstávají vypnuté, dokud nepřijde samostatná přejímka.
- 00019 Midea se nemění; 0.1.257 je jen v seznamu podporovaných verzí.
- **Nenasazovat bez schválení.** Jen git/PR. OTA ne.

## 0.1.256 – 00011 SOC start/stop cesta, živé řízení vypnuté

- Jen `F800711-TNG-00011`. Zachovává 0.1.255 včetně Rotek FC03 probe.
- Příkaz `generator_soc_config` uloží suchý kontakt a SOC prahy. Uložení nespustí motor, nesepne Zigbee a nezapíše registr 200.
- Místní smyčka rozhoduje start/stop, ale `runtime_armed`, `control_enabled`, ověření zapojení a fail-safe zůstávají vypnuté, dokud nepřijde samostatná přejímka.
- Start/stop je jen ověřený Zigbee suchý kontakt. Modbus start se nepoužívá.
- 00019 Midea se nemění; 0.1.256 je jen v seznamu podporovaných verzí.
- **Nenasazovat bez schválení.** Jen git/PR. OTA ne.

## 0.1.255 – 00011 čte Rotek ECU-RTG3 jen FC03

- Jen `F800711-TNG-00011`, UUID `1a882c71-aaf3-4f50-95fc-22cb6962af88`. Převodník FTDI `A9T872DV`, slave 1, 9600 8N1.
- Příkaz `generator_modbus_probe` čte holding registry 0–1, 9–10, 14–26. Heartbeat na 00011 hlásí `generator_modbus_probe_v1`. Žádný zápis, žádný registr 200, žádný start/stop, žádný Zigbee spínač.
- 00019 Midea a ostatní modely se nemění; 0.1.255 je jen v seznamu podporovaných verzí.
- Zachovává 0.1.254 a předchozí schopnosti. **Nenasazovat bez schválení.** Jen git/PR. OTA ne.

## 0.1.254 – 00011 ukáže dnešní spotřebu ze součtu DEYE

- Jen profil `deye_3x_lv_off_grid` na 3×DEYE LV off grid. Denní spotřeba domu je holding registr 526 × 0,1 kWh, sečtený přes střídače 1, 2 a 3, a publikuje se jako `spotreba.energie_dnes`.
- Stejný blok 526–535 už četl denní výrobu z registru 529. Ostatní entity, 00015 DEYE 50 HV a Midea 00019 se nemění; 0.1.254 je jen v seznamu podporovaných verzí.
- Zachovává 0.1.253 a předchozí schopnosti. **Nenasazovat bez schválení.** Jen git/PR. OTA ne.

## 0.1.253 – monitor ovládá stejný dům jako portál

- Spárovaný display otevře zákaznický portál domu se stejnými akcemi jako přihlášený uživatel domu. Změna z monitoru jde stejnou cloudovou cestou jako portál a telefon.
- Display token už není jen ke čtení. Session má práva vlastníka domu a nemá admin práva. LAN schéma zůstává čitelné.
- Midea řízení 00019 se nemění; 0.1.253 je jen v seznamu podporovaných verzí. Ovládání z displaye pro 00019 zůstává vypnuté.
- Zachovává 0.1.252 a předchozí schopnosti. **Nenasazovat bez schválení.** Jen git/PR.

# TNG IQ FANDA Agent – poznámky k vydání

## 0.1.252 – kiosk bere stejné hodnoty jako portál domu

- Spárovaný display ukazuje stejné živé hodnoty jako přihlášený portál domu: výkon FV pole ze součtu `pvN.vykon`, chytré řízení z cílových entit a denního souhrnu, skutečné teploty cílů a počasí ze stejné předpovědi.
- Čtení zůstává jen pro čtení. Dům může zůstat na 0.1.250; kiosk dopočítá portálové hodnoty z LAN entit a z cloudového paired-portal.
- Midea řízení 00019 se nemění; 0.1.252 je jen v seznamu podporovaných verzí.
- Zachovává 0.1.251 a předchozí schopnosti. **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.251 – display ukazuje schéma portálu domu

- Spárovaný display na `http://<display>:8100/` ukáže stejné grafické schéma jako přihlášený portál domu: dům, čáry toku, počasí, baterii se SOC a SOH, chytré řízení, pás vytápění a kogenerační jednotku. Není to zjednodušená sada karet ani tabulka hodnot.
- Čtení zůstává jen pro čtení. Ovládací prvky jsou vypnuté. Display nedostane uživatelské heslo ani právo řízení.
- Nejdřív LAN domu, při selhání internet. Zachovává 0.1.250 a předchozí schopnosti.
- Midea řízení 00019 se nemění; 0.1.251 je jen v seznamu podporovaných verzí.
- Otevřený F114 kandidát drží 0.1.249. **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.250 – univerzální display, LAN a potom internet

- Spárovaná domácí jednotka servíruje na portu 8100 jen čtení živého schématu.
- Spárovaný display nejdřív čte dům na LAN, i když je jedna jednotka na Wi-Fi a druhá na kabelu. Když LAN selže, display čte dům přes internet.
- Párování není vázané jen na 00011 a 00021. Display dům neovládá.
- Běžný cloudový portál jedné jednotky se nemění. Midea řízení 00019 se nemění; 0.1.250 je jen v seznamu podporovaných verzí.
- Zachovává 0.1.248 a předchozí schopnosti. Otevřený F114 kandidát drží 0.1.249. **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.249 – F114 preserve bool relay_on on hold

- **F114 top:** při Hold před readbackem (např. `zigbee_device_not_available`)
  už se **nevymaže** dříve známé `relay_on` bool. R198 heal /
  `original_top_claim` tak nezůstane zaseknutý v `relay_on=null` smyčce.
- Staví se na **0.1.248**. Původně rezervované jako 0.1.243 (PR #113);
  main mezitím posunulo tip, proto tento successor. OTA jen po Fando ano (00015).
- Battery release history po restacku navazuje na main 0.1.248; neschválené
  záznamy 0.1.243 z větve se do main historie nevracejí.
- Zachovává 0.1.248 a předchozí schopnosti. **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.248 – watty smartmetru SolaX z Feedin_Power

- Profil `solax_x3_hybrid_g4` čte `smartmeter.vykon_celkem` z registrů 70–71
  a fázové watty z 130–135. kWh měřiče zůstávají na 72/74/152/154.
- Midea řízení 00019 se nemění; 0.1.248 je jen v seznamu podporovaných verzí.
- Zachovává 0.1.247 a předchozí schopnosti. **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.247 – instalace třícestného ventilu Zigbee nebo Modbus RTU

- Instalační vazby ventilu (čerpadlo, otevřít, zavřít, čidlo topné vody)
  se uloží s volbou Zigbee nebo Modbus RTU a naběhne stejný zákon 0.1.246.
- Jednotka bez instance ventilu zůstává idle, včetně 00019. Midea řízení
  00019 se nemění; 0.1.247 je jen v seznamu podporovaných verzí.
- 00013 dál používá historickou kontrolu Sonoff a facade. Ostatní jednotky
  po instalaci nečekají na model MINI-ZB2GS.
- Zachovává 0.1.246 a předchozí schopnosti. 0.1.243 zůstává rezervované
  PR #113. **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.246 – třícestný směšovač otevírá až na setpoint

- Univerzální zákon `three_point_mixing_valve` pro každou instalaci s tímto
  ventilem (00013 i config-driven instance). 00019 bez instance ventilu
  zůstává idle; Midea chování 00019 se nemění.
- Čerpadlo okruhu vypnuté: zavírání na 0 % začne hned v tom cyklu. Poloha
  0 % je až po doběhu CLOSE. Neznámý stav čerpadla ventil nedotkne.
- Čerpadlo zapnuté: ventil postupně otevírá podle pulsu/pauzy, dokud přívod
  za ventilem nedosáhne nastavené teploty. Uvnitř `[cíl−2, cíl]` už nedrží
  polohu dřív, než byl setpoint dosažen.
- Zdroj nestačí a 100 % nedosáhne setpointu: držet 100 %, dokud teplota
  nedosáhne nebo nepřekročí setpoint. Potom pomalu přivírat a držet
  0 až 2 °C pod setpointem mícháním se zpátečkou.
- Přívod `>= 48 °C`: bezpečnostní kalibrace na 0 %, potom znovu otevírat.
  Stávající stop už bere 48 °C jako mez; měnit na ostře nad 48 by tu mez
  oslabilo. Cíl nad 45 °C Agent odmítne (`target_max_c` 45). Při legálním
  cíli do 45 °C strop 45 °C dosažení setpointu neblokuje.
  Tepelný heal bez pohybu motoru a ostatní schopnosti zůstávají.
- Zachovává **0.1.245** zónu 1 na 00019 a **0.1.242** F114 R198 heal
  (R198 `VERSION` = 0.1.246). 0.1.243 zůstává rezervované PR #113.
  **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.245 – 00019 zóna 1 sleduje radiátorové čerpadlo

- **Jen exact 00019** (UUID `648d4229-…`, site `980e5e5e-…`, SN `F800711-TNG-00019`).
- Armed F171: čerpadlo ON → zóna 1 ON; čerpadlo OFF → zóna 1 OFF jen když
  existující F169 OFF guards dovolí. Nikdy force OFF.
- Pořadí: ON nejdřív zóna 1, pak čerpadlo. OFF nejdřív čerpadlo, pak zóna 1.
- Zápis jen existující F169 FC06 holding 0 bit 1. Žádný setpoint, žádný
  týdenní rozvrh, comfort/frost beze změny.
- Zachovává **0.1.244** disarm/identity a **0.1.242** F114 R198 heal
  (R198 `VERSION` = 0.1.245).
- 0.1.243 zůstává rezervované otevřeným PR #113.
  **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.244 – F175 disarm releases owned_identity_changed (00019)

- **Jen exact 00019:** Cloud `phase=disarmed` se zpracuje *před* identity
  checkem (`commission_id` / `pump_reg` / `room_reg`). Disarm uvolní
  `owns_relay` i když Agent drží jiný `room_reg` než Cloud (00019 hold
  chodba vs kuchyň, inventura 2026-12-20).
- Zachovává **0.1.242** F114 R198 null `relay_on` heal (R198 `VERSION`
  posunut na 0.1.244, aby heal zůstal aktivní).
- Replay: `test_disarm_releases_live_00019_owned_identity_hold`.
- Staví se na **0.1.242**. 0.1.243 je rezervované otevřeným PR #113.
  **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.242 – F114 R198 null relay_on auto-heal

- **Univerzální tip; heal pro každou Fandu s F114 modulem** (owner-relative,
  ne hard-gate serial 00015): R198 `plan('top')` při
  `journal.identity == owner.identity` + `owns_relay` + `phase=armed` +
  `locked=false` a `relay_on=null` jednou zapíše `relay_on=false`,
  `status=armed_checking`, `reason=r198_null_relay_on_autoheal` (žádný relay
  write). Odblokuje `original_top_claim_invalid`.
- Vstup: `f114_heating_circuit_local.matches(identity)` — **00013 bez F114 =
  no-op**; joint/AKU, 00019, FoxESS beze změny.
- R198 `VERSION` = `0.1.242` (zůstává aktivní na této verzi).

## 0.1.241 – F175 selected_sensor vs SEB room registry

- **Jen exact 00019:** při `regulation=selected_sensor` `check_hardware`
  ověřuje `room_reg` proti portálem vybranému čidlu (kuchyň|chodba), ne proti
  admin SEB `midea19-room-temperature` (display metadata).
- Odstraňuje `hold` / `entity_registry_mismatch`, když Fando zvolí Chodbu
  a SEB zůstane na kuchyni.
- Replay: `test_hallway_selected_ignores_admin_kitchen_mapping`.
- Staví se na **0.1.240**. **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.240 – F175 regulace čerpadla 00019 (výběr čidla + hystereze)

- **Jen exact 00019** (`F800711-TNG-00019`): výběr regulačního čidla
  kuchyň|chodba, konfigurovatelná hystereze (±hyst/2), zapnout/vypnout
  automatiku, min. doba zapnutí/vypnutí 120 s, fail-safe protizámraz 5 °C
  při výpadku čidla, ruční zásah má přednost (lock).
- Legacy dual OR konfigurace bez nových polí zůstává beze změny.
- 00012/00013/00015 a ostatní beze změny. Staví se na **0.1.239**.
- **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.239 – Univerzální třícestný ventil (vlastnost instalace)

- **mixing_valve_v1:** Agent umí běžet směšovač na **kterékoli** Fandě, když
  cloud uloží vlastnost + Zigbee vazby (`mixing_valve_runtime` + instance
  soubor). **00013** zůstává na facade `f47_local_mixer_00013` / stejné
  cesty `/config/f47_00013_*` — žádná regrese.
- Heartbeat: univerzální klíč `three_point_mixing_valve` + legacy
  `f47_local_mixing_00013` u Laciny.
- Commandy setpoint/calibrate/manual/enable routují přes runtime resolver.
- Staví se na **0.1.238**. Pořadí 00013: 237 → 238 → **239**.
- **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.238 – Ventil bez limitu AKU + kalibrace na 0 při 48 °C

- **Odhad saturuje 0…100 + 2. kalibrace OPEN:** OPEN za full travel / kumulovaný stroke(+rezerva) **natvrdo sync na známých 100 %** (`endstop_open_snap`, calibrated); doběh drží 100 % (žádný wrap/restart od 0). CLOSE snižuje až při skutečném zavírání; CLOSE full-travel → známých 0 %. Thermal heal **neseeduje ~10 %** / **newrapuje**; po prokázaném OPEN dorazu heal nespouští zbytečnou CLOSE kalibraci. UI drží **100 %** (ne „neznámá“`). OPEN/CLOSE timing beze změny.
- Admin Zigbee `zigbee_switch_set` na spinac_3/_4 už **neodmítá**: remap na local manual enter+pulse/stop (Fanda kanál 1 „servo otevřeno“).

- Staví se na **0.1.237** (OTA Supervisor wait + stale hláška). Pořadí 00013:
  236 → 237 → **238**.
- **Příčina zavírání u 0.1.236:** ventil **neměl** `min(target, AKU)`. Zavíral
  podle **podlahové** vody vs `min(target, 45 °C)` a podle **band_high**
  (nudge close už ~0,4 °C pod cílem). Při cíli 45 °C tedy 44,6–45 °C zavíralo,
  i když AKU klesla a „není odkud brát“. Pod pásmem už 0.1.228 čekalo na 100 %.
- **Zákon 0.1.238:** jediné pásmo `[target−2 °C, target]` na čidle podlahy.
  V pásmu **hold** (bez edge nudge). Pod pásmem otevřít na 100 % a čekat —
  **nečekat na AKU**. Nad cílem jen close. Čerpadlo OFF dál close na 0 %.
- **Krb + 48 °C:** 0.1.236 při skoku ≥48 °C s `_5` ještě ON (60 s confirm)
  jen krátce ubíralo; kalibrace na 0 běžela až po latch `_5` OFF
  (`pump_off_close`). Teď: **okamžitá kalibrace CLOSE na 0 %** (snap polohy),
  hold pod 48 °C, pak **postupné** otevírání (krátký puls) do pásma, bez
  překmitu dalekým pulsem a bez čekání na AKU.
- Zachováno: OTA 0.1.237, latch 48 °C na `_5`, anti-short-cycle, emergency
  AKU dump na čerpadlech (ne na poloze ventilu), 0.1.234–236.
- **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.237 – OTA: Supervisor wait + stale hláška + addon_store_v1

- Supervisor fallback **čeká** až `version_latest` = cíl (180 s), během čekání
  `store/reload` max jednou za 30 s. Neinstaluje dvakrát.
- Hláška obsahuje **„nevidi verzi“** i „nevidi cilovou verzi“ → portál
  klasifikuje stale store, ne obecný fail.
- Heartbeat `addon_store_v1` (verze / latest) — **bez** reload a bez
  `agent_update_probe` (probe by uměl omylem splést s instalací).
- 0.1.236.1 nejde: OTA/`check_agent_version` jen `X.Y.Z`. Ventil (původně
  plánované 0.1.237) → **0.1.238** po tomto tipu.
- Zachováno 0.1.236 recovery / fail-safe. **Nenasazovat bez Fandy.**

## 0.1.236 – Vzdálený recovery + OTA diagnostika + fail-safe topení

- **OTA:** přesnější chyby u `find_agent_update_entity` (missing vs
  `version_drift` vs jiné title); Supervisor fallback (`/addons/self/update`)
  zůstává při „nebyla nalezena“ (včetně driftu). Zachován store/reload.
- **`agent_self_restart`:** cloud může restartovat jen addon Agent
  (Supervisor `/addons/self/restart`, confirm + cooldown 10 min) — bez
  návštěvy a bez Reset OS (Core).
- **Watchdog:** boot crash-loop (3×/15 min) + `last_known_good` po
  potvrzeném OTA; při OTA timeout marker + rollback hint do heartbeatu
  (`agent_health_v1`). Automatický Supervisor restore snapshotu nechá
  Fandovi (backup=true).
- **Fail-safe R87:** nedostupné pokojové čidlo drží poslední
  `house_demand` (`house_sensor_hold`), nesbíhá do OFF.
- **Supervisor watchdog** na ingress `:8099` — při pádu procesu Supervisor
  doplněk znovu nastartuje.
- Zachováno 0.1.235 (sensor age + manual override) a 0.1.234 (disarm +
  Supervisor OTA).
- **Nenasazovat bez schválení.** Jen git/PR. Starší jednotky (0.1.229):
  bootstrap pořád přes HA Doplňky Aktualizovat / Reset OS spekulativně /
  telefon — teprve od 0.1.234+ funguje Supervisor OTA z portálu.

## 0.1.235 – Zigbee stáří + ruční override z portálu

- **Čidla:** OWON/SNZB při stabilní teplotě neodesílají reporty; HA drží poslední
  hodnotu a čidlo je online, ale R87/mixer/`servo_floor_fresh` odmítaly stáří >
  **300 s** → ztráta house demand, `_5` OFF, ventil `pump_off_close`. Regulace
  bere **poslední platnou hodnotu + online**; stáří jen telemetrie / pojistka
  **6 h**. ZHA force-read už soft-silence neshazuje.
- **Ruční režim:** `zigbee_pumps_local_manual_override_v1` — R87 zůstane armed,
  cloud smí spínat `_5`/`_6` po `confirm=true` + timeout (60–3600 s, default 15 min);
  po vypršení / exit návrat do automatiky. Ochrana 48 °C latch platí i v override.
  Audit actor/čas/switch na disku. Servo dál přes stávající `zigbee_servo_local_manual_v1`.
- Zachováno **0.1.234** (disarm + Supervisor OTA) a 230–233 (latch 48 °C, …).
- **Nenasazovat bez schválení.** Jen git/PR.

## 0.1.234 – 00013 emergency disarm + OTA bez update.* entity

- **`zigbee_pumps_local_disarm_v1` / `zigbee_servo_local_disarm_v1`:** cloud může odzbrojit lokální R87 i směšovač (smaže disk config) → znovu povolí `zigbee_switch_set` na `_5`/`_6` a open/close. Handoff `cloud_emergency_manual`.
- **OTA bez Core `update.*`:** když entita chybí (Lacina), po `store/reload` validuje Supervisor `/addons/self/info` a instaluje přes `POST /addons/self/update` (backup=true).
- Short-cycle/oscilace zůstává opravena z **0.1.230–233** (latch 48 °C/60 s, návrat 46,5 °C, pump-off close, wait at 100 %).
- **Nenasazovat bez schválení.** Na jednotkách ještě na 0.1.229: nejdřív HA Doplňky → Aktualizovat (nebo 0.1.234 tip), teprve pak cloud emergency / portál OTA.

## 0.1.233 – OTA: Supervisor store/reload před update (portál)

- **Příčina:** portálový `agent_update` na čerstvý tip (např. 0.1.229→0.1.232) selhával, protože Agent jen volal Core `update_entity` a HA často nechal stale `latest_version`. Publish na GitHub `main` přitom byl v pořádku.
- Před validací cíle volá `POST /store/reload`, pak teprve `update_entity` a čeká na přesnou cílovou verzi.
- Meziverzi (`current < latest < target`) už neinstaluje — dřív by pending marker čekal na final a po 15 min timeoutnul.
- Zachováno řízení 0.1.232 (ventil 100 % čeká, pump-off close, latch 48 °C).
- **Nenasazovat bez schválení.** Pro jednotky ještě na 0.1.229: jednou v HA Obchod → Zkontrolovat aktualizace, pak portál (nebo počkat na claim 0.1.233 po store refresh).

## 0.1.232 – F47 ventil na 100 % čeká (není chyba) (00013)

- **Spec (Fanda):** 100 % bez dosažení cíle není porucha — nezavírat, nekalibrovat, nevypínat `_5`. Po překročení cíle pomalu ubírat do pásma cíl−2…cíl.
- Zachováno z 0.1.230/231: latch 48 °C/60 s, návrat 46,5 °C, settle před kalibrací, žádné OPEN při pump off.
- Odstraněn `ease_after_hot`: pod pásmem vždy otevřít k 100 % a čekat.
- **Nenasazovat bez schválení.**

## 0.1.231 – F47 směšovač při vypnutém čerpadle vždy na 0 % (00013)

- **Příčina v 0.1.230:** při vypnutém `_5` a přívodu pod pásmem cíl−2 °C ventil otevíral a čekal. To pomáhalo u sticky off (snímek 26,9 °C), ale po legitímním vypnutí čerpadla (místnost na cíli) a ochlazení přívodu ventil znovu otevíral bez průtoku — proti zadání „čerpadlo off → servo na 0 %“.
- Zachováno z 0.1.230: latch stropu 48 °C / 60 s, návrat 46,5 °C, settle 60 s, ease po překročení pásma, porucha čidla od 70 °C.
- Vypnuté čerpadlo nikdy nespustí OPEN. Krátké off drží polohu; po 60 s kalibrace / zavření na 0 %. Sticky off při poptávce: R87 `_5` zapne zpět, ventil pokračuje z držené polohy.
- **Nenasazovat bez schválení.**

## 0.1.230 – F47 R87 čerpadlo a ventil nekmitají na AKU ~46 °C (00013)

- **Příčina po nasazení 0.1.229:** strop 48 °C čerpadlo shodí hned na prvním vzorku, bez hystereze a bez potvrzení. Směšovač 0.1.228 při vypnutém čerpadle jede 150 s zavírací kalibraci na 0 %. Přívod bez průtoku spadne, čerpadlo znovu naskočí a ventil z 0 % otevírá k 100 %, protože pod pásmem cíl−2 °C zákon jen otevírá. AKU ~46 °C při cíli 45 °C ten přeběh opakuje. Čtení ≥ 48 °C navíc směšovač zmrazilo (`floor_overheat_or_invalid`) místo zavření.
- Čerpadlo `_5` se vypne až když přívod vydrží ≥ 48 °C celých 60 s. Návrat při ≤ 46,5 °C. Jeden výstřel na 48 °C čerpadlo nechá zapnuté.
- Neznámý stav relé čerpadlo nezavírá ventil a nespouští lock recovery. Skutečné vypnutí čeká 60 s, teprve pak běží kalibrace na 0 %.
- Když zdroj už jednou pásmo překročil a přívod znovu spadne pod něj, ventil otevírá krátkým krokem, ne jízdou na 100 %. Čtení do 70 °C se bere jako teplota a zavírá; 70 °C a víc je pořád porucha čidla.
- Přívod pod pásmem (cíl−2 °C) nespouští 150 s kalibraci, ani když relé `_5` zrovna čte vypnuto. Ventil otevírá a čeká. Kalibrace na 0 % zůstává jen když je přívod v pásmu nebo nad ním a čerpadlo je opravdu vypnuté.
- **Nenasazovat bez schválení.**

## 0.1.229 – F47 R87 čerpadlo podlahy nezhasíná na cíli ventilu (00013)

- **Příčina:** `_5` padalo při přívodu `>= 45 °C`. Cíl ventilu smí být právě 45 °C a tvrdý strop směšovače je 48 °C. Jakmile přívod došel na cíl, R87 čerpadlo vypnulo a směšovač přešel do `closed_waiting_pump` („Zavřeno (čeká na čerpadlo)“). Místnost 22 °C při cíli 23 °C a hysterezi 0,2 °C už poptávku má (zapnutí při `≤ 22,8`). Krb přitom může dál běžet.
- 0.1.227 navíc zastavovalo poptávku domu i odvod z krbu, když byl přívod nad cílem ventilu. Ventil bez čerpadla nemůže přívod směšovat dolů, jen čeká zavřený.
- Čerpadlo domu a krbu běží dál, dokud přívod nedosáhne 48 °C. Zákon ventilu 0.1.228 nad 45 °C jen zavírá; čerpadlo musí zůstat zapnuté, aby to zavření proběhlo. Havárie AKU pořád přidává zapnutí jen na cíli ventilu nebo pod ním. Uložený klíč `floor_hot_limit_c` zůstává 45, aby se už ozbrojený config neodbrojil.
- **Nenasazovat bez schválení.**

## 0.1.228 – univerzální třícestný ventil (pásmo, bez kmitání na nedosažitelném cíli)

- Zákon `decide_three_point` není vázaný na 00013. Entity, šířka pásma a strop jsou parametry profilu. 00013 jede se stávající konfigurací na disku.
- Pod pásmem (cíl−2 °C) ventil jen otevírá, na 100 % čeká bez časového limitu a nezavírá jen proto, že aku nebo TČ cíl nedá.
- Po dosažení cíle zavírá pomalu do pásma cíl−2 až cíl a v pásmu se posouvá krátkými kroky. Nad cíl ani nad 45 °C neotevírá.
- Vypnuté čerpadlo okruhu dál zavře ventil na 0 % a čeká. Kalibrace, zámky, stale čidlo, lock recovery a settle pauzy zůstávají. `decide_floor_pump` se v 0.1.228 nemění.

## 0.1.227 – F47 R87 havarijní odvod z AKU a strop ventilu (00013)

- Volitelný blok `buffer_emergency` v programu R87. Bez známého cíle ventilu je rozhodování podlahy stejné jako v 0.1.226 (strop 45 °C).
- Když je cíl ventilu známý, strop čerpadla okruhu je tento cíl, ne 45 °C. Platí pro dům, odvod z krbu i havárii AKU. Přívod 43 °C při cíli 42 °C vypne `spinac_5`, i když krb hřeje. Bez ventilu odvod z krbu do 45 °C zůstává.
- Havárie AKU (práh 70–90, výchozí 80, hystereze 2 °C) může zapnout `spinac_5`, i když je dům nad cílem termostatu. Cíl ventilu se kvůli havárii nezvedá k 45 °C. Tvrdý strop 45 °C zůstává.
- Návrat čerpadla po překročení cíle až při cíli−0,5 °C, ať relé a směšovač nekmitají každý cyklus. Směšovač dál reguluje na svůj cíl; tahle změna mu nepíše pulzy.
- Chybějící čidlo podlahy nedovolí ZAP. Čerpadlo krbu `spinac_6` havárie nespíná.
- **Nenasazovat bez schválení.**

## 0.1.226 – F47 R87 čerpadla na vlastním SONOFF (00013)

- **Příčina po 0.1.225:** preflight hledal jen IEEE směšovače `08:fd:52:ff:fe:07:87:d9`. Ten uzel pořád sedí na pinu `REGISTRY` (směšovač v 16:35 reguluje, `spinac_3`/`_4`). Podlaha `_5` a krb `_6` jsou druhý MINI-ZB2GS, takže 0.1.225 na tom zapojení dál vyhodí `pump_registry_drift` (příkazy 16:11 UTC).
- Bind: obě entity na `device_reg_id` jednoho SONOFF MINI-ZB2GS, nebo je má jeho ZHA `entities`. Pin IEEE zůstává jako záloha. Split device_id dál reject.
- Obraz: `Dockerfile` dělá `COPY rootfs /`, takže hlášená VERSION a `f47_local_pumps_00013.py` jedou spolu. 0.1.225 v jednotce tenhle kód opravdu měla.
- Replay 16:11: room 21.7 / 21.5±0.2, voda 44.8, on 43 / off 38, `_6` off → po armu `_6` ON. `_5` zůstane ON, dokud krb odvádí teplo (ne kvůli místnosti).
- **Nenasazovat bez schválení.**

## 0.1.225 – F47 R87 pump_registry_drift IEEE bind (00013)

- **Příčina:** `_confirm_hardware` vyžadovalo `device_id(_5)` i `device_id(_6)` == pin `REGISTRY=ac89cb80…`. Po obnovení HA device_registry id Cloud #91 enable/program padaly na `pump_registry_drift` (08:21–08:26 UTC), R87 nearmed, `_5` stuck ON.
- Preflight: přijme pin **nebo** live ZHA `device_reg_id` pro IEEE `08:fd:52:ff:fe:07:87:d9` **nebo** ZHA inventory s oběma entity_id na stejném SONOFF MINI-ZB2GS. Split registry reject.
- `floor_stale` mixeru (supply owon) nebrání R87 OFF podle room ±h; stale floor + idle dál `floor_idle_without_sensor`.
- Replay: driftnutý reg → arm; 08:28 room 21.9 / 21.5±0.2 / `_5` on → OFF.
- **Nenasazovat bez schválení.**

## 0.1.224 – F47 R87 auto-arm z program sync + mixer exhausted close (00013)

- **Příčina stuck ON po 223:** Cloud poslal jen `zigbee_pumps_local_program_v1`; Agent odmítl `not_armed` (nikdy nepřišel `enable` / žádný disk config). Instalace 223 sama R87 nearmuje.
- `update_program`: při not_armed **auto-arm** z platného program payloadu (handoff jako enable, hardware preflight, bez zápisu na relé) → hned platí dům ±h a krb.
- `enable`: idempotentní když už armed; neplatný zbytek configu lze přepsat.
- Mixer: po `lock_recovery_exhausted` + pumpa OFF → pump-off CLOSE → **0 %**. Stuck-ON beze změny.
- Replay: diagnóza room 22.0 / 21.5±0.2 / `_5` on → OFF; room 21.3 → ON; exhausted 88 % → 0 %.
- **Nenasazovat bez schválení.**

## 0.1.223 – F47 R87 floor pump ± room hysteresis (00013)

- Domovní poptávka: **ON** při `target − h`, **OFF** při `target + h`, hold v pásmu ±h (default `h=0.2` z `house_thermostat_v1`).
- Podlahové `_5`: při prokazatelně nulové poptávce (dům+krb OFF) vypne i bez čerstvého podlahového čidla; ON bez podlahového čidla ne.
- Cloud `zigbee_switch_set` na `_5`/`_6` se odmítá jen když je lokální R87 **armed** (neplatný zbytek configu už neblokuje obě cesty).
- Replay: screenshot 22,2/21,5 → floor OFF; hold nad cílem do +h; chybějící floor sensor + idle → OFF. Krb dump, mixer lock-recovery a pump-off safe-close beze změny.
- **Nenasazovat bez schválení.**

## 0.1.222 – F47 mixer lock auto-calibrate recovery (00013)

- Jakýkoli `status=locked` → krátký settle → prove both-OFF → fronta CLOSE kalibrace → obnovení řízení dle programu/setpointu.
- Limit **10** pokusů, exponenciální backoff/cooldown (20–300 s). Po vyčerpání: fail-safe alarm, **bez** vypnutí čerpadel/vytápění (R87 nedotčen), bez dalšího motor ON.
- Replay: off_command_failed → calibrate; stuck ON → exhausted po 10; úspěšná cal resetuje počítadlo. 94 mixer/valve testů OK.
- **Nenasazovat bez schválení.**

## 0.1.221 – F47 mixing unlock off_command_failed (00013)

- `_force_both_off`: když jsou obě relé **prokazatelně OFF**, přechodná výjimka HA/Zigbee `turn_off` už nezpůsobí sticky `off_command_failed` (typicky po krbu → pump-off close).
- Supervisor: `off_command_failed` je **auto-recoverable** po opětovném prove both-OFF (stejně jako `off_readback_unproven`). Stuck ON zůstává zamčený.
- Replay: flake OFF při pump-off close; sticky lock → recover; stuck OPEN bez unlock. Ostatní funkce beze změny.
- **Nenasazovat bez schválení.** Okamžité odblokování bez nové verze: portál Speciální → Kalibrace (CLOSE).

## 0.1.220 – F47 R87 fireplace sensor freshness (00013)

- R87 `_sensor`: bere **nejčerstvější** z `last_reported` / `last_updated` (≤300 s). Samotné chybějící/stale `last_reported` u SNZB krbu už nezpůsobí `fire_sensor_hold`, když HA drží aktuální hodnotu.
- Replay: hot fireplace 56 °C s jen `last_updated` → čerpadlo `_6` ON. Staré/chybějící razítko dál drží hold. Ostatní funkce beze změny.
- **Nenasazovat bez schválení** (portál / TNGIQFANDA vyvoj).

## 0.1.219 – F47 thermal heal + no false settle-pause (00013)

- Odhad polohy je dead-reckoning impulzů (teplotu neověřuje). Při **≥70 % otevřeno** a podlaze **≥8 °C pod cílem** po **≥90 s** Agent odhad zruší (`thermal_inconsistency_reset`, seed ~10 %, uncalibrated) — žádný skip OPEN/CLOSE.
- Heartbeat: `thermal_mismatch_since_utc`, `last_thermal_heal_*`, `position_thermal_heal`. Cloud polohu nepřepisuje.
- **Fix:** po `floor_stale` / sensor hold už Agent **nepublikuje** settle-pauzu (`regulation_phase=pause`) ani 15 s countdown — `hold_sensor` + 1 s poll. Jinak UI ukazovalo „settle pauza N s zbývá“ a % stálo, zatímco cloud stále mohl ukazovat °C z jiné telemetrie.
- Replay: 100 % + cíl 42 / 24.5 → heal + OPEN dál. Ostatní funkce beze změny. **Nenasazovat bez schválení.**

## 0.1.206 – F47 R172 + R87 local, Lacina 00013 mixing + pumps

- Lokální směšování `f47_local_mixer_00013`: adaptivní impuls **1,5 / 2,5 / 4,0 s** dle |ΔT|, pauza **30 s**, deadband **0,5 °C**, max **3** impulsy na jedno OWON měření (≤12 s slepého chodu místo 60 s).
- **Nově:** lokální R87 smyčka `f47_local_pumps_00013` pro čerpadla krbu `_6` a podlahy `_5` (12 s cyklus, limity 55/45 uživatelské + floor hot 45 °C, hystereze termostatu). Běží z disku bez cloudu; po restartu offline zůstává armed.
- Koordinace VPS: enable vyžaduje `handoff=vps_r87_stopped`; `command_worker` odmítá cloud `zigbee_switch_set` na `_5`/`_6` když lokální owner platí.
- Zachovány všechny mixer safety: UUID/IEEE/registry, vzájemné OFF, pump interlock, 43 °C limit, lock po přerušeném pulzu, lokální setpoint.
- Legacy mixer config 3 s/15 s i 5 s/15 s zůstává accepted bez přepisu disku; runtime vždy použije nové konstanty.
- Additive (stejná verze): generický Agent modul `three_point_mixing_valve` (kind pro gen1+gen2); `f47_local_mixer_00013` je facade nad `PROFILE_00013` bez změny entity/cadence/safety.
- Additive: odhad polohy ventilu 0–100 % (dead-reckoning impulsů, disk), ruční/auto kalibrace CLOSE ~150 s → 0 %, telemetrie v heartbeat `f47_local_mixing_00013`.
- Nasazení jen přes portál (git publish) na FANDA **00013**; ostatní modely beze změny. **Nenasazovat automaticky.**

## 0.1.205 – F206, Midea 00019 F169 power through cumulative 0.1.204

- Rozšíření `midea_00019_power.SUPPORTED_VERSIONS` o **0.1.199–0.1.205**. Agenty 0.1.201–0.1.204 už nenesou `LOCAL_IDENTITY_OR_FTDI_MISMATCH` jen kvůli verzi při F169 zone1 ON/OFF.
- Žádná změna FC06 zápisu, ochranných teplotních/protimrazových bran, commission journalu ani cizích modelů.
- Nasazení jen přes portál (git publish) na FANDA 00019; cloud musí připustit 0.1.205 (viz TNG-IQ-FANDA F206 companion).

## 0.1.204 – republish F204 (Vaculík install retry)

- Funkčně **identické s 0.1.203** (F200–F204): START-failure heartbeat diagnostika + reclaim/STOP beze změny řízení.
- Čistý version bump pro ruční/portálový update jednotky 00018 po selhání instalace 0.1.203 (`I/O error` / process code 1).
- Nasazení jen přes portál (git publish).

## 0.1.203 – F204, FoxESS START-failure heartbeat diagnostics (00018)

- Čistě telemetrie: důvod posledního selhání START (`code` + krátký text + čas), rejection reason, read-only `44000/44001/44002`, owner marker, `last_owned_auto_at`, verze pinu — bez tajných hashů.
- Žádná změna řízení: F200/F201/F203 reclaim a STOP chování beze změny.
- Nasazení jen přes portál (git publish).

## 0.1.202 – F203, FoxESS multicycle idle-reclaim self-heal (00018)

- Zachovává F200/F201 idle reclaim + ≤10s STOP retry; aktivní cizí výkon (`44002≠0`) stále odmítnut.
- Po ověřeném owned AUTO se ukládá `last_owned_auto_at`; další idle rebound (`44000=1`/`44002=0`) se uvolní bez F200 stropu 12/h, který po několika cyklech zabil vybíjení.
- `discharge_grid`/`charge_grid` nepadají na cold AUTO hourly ceiling; cold AUTO strop zvýšen na 120/h.
- Reviewované FoxESS control fingerprinty F99/F200/F201 zůstávají platné po portálovém upgrade.
- Nasazení jen přes portál (git publish).

## 0.1.201 – F202, 00019 dual indoor heating sensors

- Vytápění/Protizámrz for FANDA 00019: pump **ON** if kitchen **or** hallway is below target−0,3 °C; pump **OFF** from the kitchen sensor only (kitchen at/above target wins over hallway demand).
- Both residential Zigbee sensors are always verified; a single Regulační čidlo selection is no longer required for dual regulation.
- Prior Midea/FoxESS/SolarEast/DEYE capability retained. Publish via git/portal only.

## 0.1.200 – F201, FoxESS reclaim → vybíjení ≤10 s

- Zachovává F200 idle reclaim (`44000=1`/`44002=0` bez markeru; aktivní cizí výkon stále odmítnut).
- FoxESS reclaimable `stop_pending` už nečeká minutový exponential backoff (0 s delay + forced retry), aby po portálovém update běželo chytré vybíjení do **10 s**.
- `discharge_grid`/`charge_grid` reclaim nepřeskakuje kvůli 30s AUTO intervalu; hodinový limit zůstává.
- Reviewované předchozí FoxESS control fingerprinty (F99/Vaculík, 0.1.199) zůstávají platné po upgrade bez povinného canary.
- Nasazení jen přes portál (git publish).

## 0.1.180 – F152, živé hodnoty Midea pouze 00019

- Samostatný lokální reader pro přesný UUID/site/FTDI, FC03 Slave 1, pouze šest bloků z fyzicky úspěšného F151; interval 30 sekund, nezávislý na cloudu a bez zápisu.
- Sdílený neblokující Modbus lock; výpadek hodnoty nevymýšlí, chybějící blok není nula. Heartbeat předává jen kopii snapshotu. Význam registrů zůstává kandidátní.
- Ruční aktualizace výhradně 00019, před zveřejněním vyžaduje cloudový F152 PASS. Ostatní regulace a zařízení beze změn.

## 0.1.179 – F148, pouze Midea 00019, výchozí BMS adresa 1

- Zachovává přesný dřívější příkaz Slave 16 a přidává samostatný explicitní příkaz Slave 1. Příkazy FC03/FC04 pouze čtení, bez skenování adres, bez změny parametrů Midea.
- Ostatní regulace a sdílený worker/heartbeat beze změn. Ruční aktualizace pouze 00019; před publikací vyžaduje cloudovou kompatibilitu a úspěšné CI.
- Skutečný BMS parametr na místě zatím neověřen; 0.1.178 na adrese 16 nezískal žádnou platnou odpověď. Knihovna registrů stále kandidátní.

## 0.1.178 – F144 R2, pouze Midea 00019

- Cílená jednorázová FC04/FC03 diagnostika slave 16, přímé čtení 104–105, nejvýše devět čtecích požadavků; oddělené raw registry podle FC a evidence chyb.
- Žádné zápisy do Midea, žádné Zigbee, automatické sondování nebo změny regulace. Zdroj ostatních modelů je shodný s 0.1.177.
- Fyzická odezva Midea zatím nepotvrzena. Ruční aktualizace pouze 00019; zachovat 0.1.177 i 0.1.178 jako breaking_versions. Nevydávat bez úspěšného CI a cloudové kompatibility.

## 0.1.177 – Midea 00019, pouze ruční aktualizace

**Základ:** fyzicky ověřený Agent 0.1.176 (F99, commit `6a722bac445cb571e26048a88df75a01f34f8c16`).

**Jediná přidaná schopnost:** jednorázová čtecí diagnostika Modbus RTU pro přesné zařízení `F800711-TNG-00019` (UUID `648d4229-7c17-400f-bbed-ffe5ab04b844`, lokalita `980e5e5e-76b4-4cac-9b6c-1f31fa5fd6e1`).

- Samostatné moduly `midea_00019_readonly.py`, `midea_00019_cloud_probe.py` a `midea_00019_ftdi_inventory.py`; původní regulační zdrojový kód 0.1.176 je beze změn.
- Pouze na 00019 se aktivuje kontrola fyzického FTDI BG02YF7T; žádné automatické Modbus sondování.
- Nový příkaz `midea_00019_modbus_readonly_v1` vyžaduje přesné UUID a site; jiný FANDA původní chování 0.1.176 neopouští.
- Sběr kandidátních RTU registrů: FC04 a volitelně FC03 **pouze čtení**; žádné zápisy FC06/FC16, změny setpointů, relé, spínání čerpadel nebo narušení autonomního řízení Midea.
- Dosavadní GoodWe, FoxESS, SolaX, DEYE, generátor, tepelné čerpadlo, Zigbee a bateriové řízení mají identické původní zdrojové soubory 0.1.176 (test F133: byte-exact po odebrání jednoznačně vymezených vložení pro 00019).
- **`breaking_versions: ["0.1.177"]` v `config.yaml`** – Home Assistant nikdy nepřekročí tuto verzi automatickou aktualizací. Instalaci musí člověk výslovně potvrdit. Mění se pouze publikace balíčku, žádné zařízení se samotným zveřejněním neaktualizuje.
- Zdrojový a bateriový ochranný manifest změněn pouze pro verzi a dvě izolovaná přidání. Historické fyzické důkazy 0.1.176 zůstávají nepřepsané; fyzický canary test Modbus na 00019 čeká na ruční instalaci.
- Produkční Midea-only cloudové čtecí API (F134 R2) je nasazeno, ale nebude číst RTU bez dalšího výslovného jednorázového admin příkazu.

**Pozor:** Uživatel plánuje ručně aktualizovat výhradně FANDU 00019. Ostatní zařízení na verzi 0.1.176 nepřepínat ani neaktualizovat. Po instalaci 00019 nejprve ověřit heartbeat a FTDI, potom jedno čtecí Modbus měření. 
