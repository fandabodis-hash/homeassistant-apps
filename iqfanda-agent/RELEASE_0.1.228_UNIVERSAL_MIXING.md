# Agent 0.1.228 — univerzální třícestný ventil

## Problém

Ventil se snažil trefit jednu teplotu. Když aku nebo tepelné čerpadlo nemělo na cíl ani při plném otevření, regulace otevírala a zavírala.

## Zákon

`decide_three_point` v `three_point_mixing_valve.py`. Profil nese entity a parametry. 00013 dál používá své soubory v `/config` a stejné entity. Nový klíč v konfiguraci není potřeba.

1. Voda pod pásmem (cíl − 2 °C): otevírat až do 100 %, pak čekat. Žádný timeout a žádné zavírání jen proto, že cíl nepřichází.
2. Po dosažení cíle pomalé zavírání do pásma cíl−2 °C až cíl.
3. V pásmu krátké kroky tam a zpět, dokud virtuální termostat nevypne čerpadlo okruhu.
4. Čerpadlo vypnuto: zavřít na 0 % (stávající kalibrace) a čekat. Po sepnutí znovu od bodu 1.

Nad uložený cíl ventil neotevírá. Strop vody za ventilem je 45 °C (nad ním jen zavírá). Tvrdá chyba čidla od 48 °C zůstává. Vypnutí čerpadla, stale čidlo, zámky, lock recovery a settle pauza se neměnily. `decide_floor_pump` (0.1.227, havarijní odvod) se v téhle verzi needituje: ventil jen reaguje na to, jestli čerpadlo okruhu běží.

## Ověření

Replay na skutečném cyklu 00013: zdroj, který cíl nedá ani na 100 % (žádné zavření); zdroj, který cíl dá (otevření, pak pásmo); kolísání krátkými kroky; vypnutí a zapnutí čerpadla; staré čidlo. Jiný profil se stejným zákonem a jinou šířkou pásma.

## Nasazení

Obraz se na jednotku sám neinstaluje. Aktualizace jen portálem.
