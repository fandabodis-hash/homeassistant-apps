# Agent 0.1.231 — 00013 pump off always closes the valve to 0 %

## Příčina

0.1.230 opravilo kmitání po 0.1.229 (strop 48 °C 60 s, návrat 46,5 °C, settle
před kalibrací, ease po překročení pásma). Zároveň ale při vypnutém `_5` a
přívodu pod pásmem cíl−2 °C směšovač **otevíral a čekal**. To sedí na snímek
26,9 °C / cíl 40 °C, kde relé zbylo vypnuté ze smyčky a R87 čerpadlo znovu
zapne. Nehodí se ale na Fandovo pravidlo: po dosažení vnitřní teploty čerpadlo
vypne a servo kalibruje / zavře na **0 %** a čeká. Po ochlazení přívodu pod
pásmo by 0.1.230 ventil znovu otevřel bez průtoku — zmatečné chování.

Čerstvý provozní log 00013@0.1.230 ve store není (live pořád 0.1.229). Příčina
je v rozporu kódu 0.1.230 se zadáním, ne v odhadu z chybějícího logu.

## Oprava

- Zachováno vše z 0.1.230: latch 48 °C / 60 s, návrat 46,5 °C, settle 60 s před
  zavřením na 0 %, ease po překročení pásma, porucha čidla od 70 °C, neznámé
  relé ventil nedotkne.
- Při vypnutém čerpadle směšovač **nikdy** neotevírá. Krátké vypnutí drží
  polohu (`hold_pump_off_pending`); po 60 s jede zavření / kalibrace na 0 %.
- Sticky off při poptávce domu (snímek 26,9 °C): R87 `_5` zapne zpět v jednom
  cyklu, ventil z držené polohy otevírá. Sustained off i se studeným přívodem
  zavře na 0 %.

## Replay

- AKU 46 / cíl 45 / zpoždění 45 s: `_5` zůstane ON, ventil v pásmu, bez slam 0 %.
- Snímek 26,9 / cíl 40, pump off 5 s: hold, poloha 60 %; po ON → open.
- Room satisfied, přívod 26,9, pump off 60 s: `closing_pump_off_done` → 0 %.
- Vzorek 48,2 °C 5 s: `_5` ON; 61 s: `_5` OFF → settle → close 0 %.

**Nenasazovat bez schválení.** Fanda aktualizuje 00013 přes portál.
