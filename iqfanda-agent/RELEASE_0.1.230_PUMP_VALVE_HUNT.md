# Agent 0.1.230 — 00013 floor pump and valve stop hunting

## Příčina

Po nasazení 0.1.229 na 00013: ventil se točí tam a zpět, `_5` vypíná a zapíná. Místnost 22 °C, termostat 23 °C, krb běží, AKU ~46 °C, cíl ventilu 45 °C. Čerpadlo má zůstat zapnuté.

Čerstvý log z 0.1.229 v repu ani ve store není. Poslední nahraný diagnose je z 17:35 Praha a hlásí agenta 0.1.225. Příčina je v kódu, který na tom stavu jinak dopadnout nemůže.

1. `decide_floor_pump` v 0.1.229 shodí `_5` na prvním vzorku přívodu `>= 48 °C`. Žádná hystereze, žádné potvrzení. Havárie AKU čerpadlo nevypíná, když dům nebo krb teplo chtějí.
2. Zákon 0.1.228 pod pásmem cíl−2 °C (tady 43 °C) otevírá až k 100 % a nad 45 °C jen zavírá. AKU 46 °C ten cíl umí překročit, jakmile ventil dojede moc otevřený. Čidlo přívodu je za ventilem, takže regulace přeběhne a musí zavírat zpět.
3. Vypnuté čerpadlo spustí 150 s zavírací kalibraci na 0 % (`closed_waiting_pump`). Bez průtoku přívod spadne pod 48 °C, `_5` znovu naskočí a ventil z nuly otevírá k 100 %. Smyčka.
4. Čtení `>= 48 °C` směšovač navíc bral jako poruchu čidla a regulaci zmrazil, místo aby zavřel. Neznámý stav relé hodil `relay_state_unknown` mimo sensor hold a lock recovery ventil taky zavřel.

## Oprava

- Stop 48 °C se zapne až po 60 s souvislého přívodu na nebo nad 48 °C. Návrat při `<= 46,5 °C`. Jeden výstřel čerpadlo nechá zapnuté. Chybějící čidlo drží předchozí západku.
- Skutečné vypnutí čeká 60 s, teprve pak jede kalibrace na 0 %, a jen když přívod už je v pásmu nebo nad ním. Přívod pod pásmem (snímek 26,9 °C při cíli 40 °C) kalibraci nespustí: ventil otevírá a čeká. Neznámý stav relé ventil nedotkne.
- Když zdroj pásmo už překročil, další otevření pod pásmem je krátký krok, ne jízda na 100 %. Studený start (zdroj pásmo ještě nepřekročil) pořád dojede na doraz a čeká.
- Regulace bere přívod až do 70 °C a zavírá. 70 °C a výš je pořád `floor_overheat_or_invalid`. Ruční chod a kalibrace dál stojí na 48 °C.

## Replay

Místnost 22 / cíl 23 / h 0,2, krb 44, AKU 46, cíl ventilu 45, dopravní zpoždění přívodu 45 s: ventil otevře přes pásmo, pak zavře a zůstane v pásmu. `_5` se nevypne, poloha nespadne na 0 %. Jeden vzorek 48,2 °C čerpadlo nechá zapnuté a ventil jen přivře. Vzorek držený 61 s čerpadlo vypne; kalibrace na 0 % běží až po 60 s vypnutí.

**Nenasazovat bez schválení.**
