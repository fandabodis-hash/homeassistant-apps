# Agent 0.1.227 — 00013 strop ventilu a havarijní odvod z AKU

## Volba, když se zadání potkávají

Havárie AKU má odvést teplo do okruhu i když je dům na cíli termostatu.
Zároveň voda za třícestným ventilem nesmí překročit jeho cíl, a nesmí
překročit 45 °C. Kdyby havárie směla zvednout přívod až na 45 °C nad
běžný cíl ventilu, podlaha by jela teplejší, než ventil drží.

Bezpečnější varianta, která je v tomhle vydání: **cíl ventilu se nezvedá.**
S známým cílem je strop čerpadla okruhu tento cíl. 45 °C zůstává jen jako
tvrdý strop, kdyby byl cíl výš. Bez ventilu (nebo bez uloženého cíle, kdy
Agent cíl nezná) zůstává dnešní odvod z krbu do 45 °C.

## Co se mění proti 0.1.226

Když program přinese `buffer_emergency.valve_target_c`, `_5` se vypne,
jakmile je voda za ventilem nad tímto cílem. To platí i pro dosavadní
odvod z horkého krbu. Příklad 00013: cíl 42 °C, přívod 43 °C, krb nad
zapínací teplotou → `spinac_5` OFF, `spinac_6` dál podle vody krbu.

Bez ventilu přívod 43 °C a horký krb `_5` dál zapíná, dokud přívod není
45 °C.

## Havárie AKU

AKU nad prahem (celé číslo 70–90, výchozí 80) může přidat ZAP `spinac_5`,
i když je pokoj nad cílem. Hystereze 2 °C. S ventilem jen pokud je přívod
na cíli nebo pod ním. Po překročení cíle se čerpadlo vrátí až při
cíli−0,5 °C, aby šum kolem cíle nepřepínal relé každý 12s cyklus.

Směšovač tahle smyčka neovládá. Jeho vlastní smyčka při vypnutém čerpadle
jednou dojíždí zavřeno a pak čeká (`hold_pump_off_closed`), nepulzuje
pořád. Cíl ventilu se v rozhodnutí nemění.

`spinac_6` havárie nespíná. Chybějící čidlo přívodu ZAP nepřikáže.

## Nenasazovat

Bez schválení se obraz na jednotku neinstaluje. Agent 0.1.226 neznámý
klíč v payloadu ignoruje. Bez bloku s cílem ventilu 0.1.227 jede dnešní
strop 45 °C.
