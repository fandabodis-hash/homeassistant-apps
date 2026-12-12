# Agent 0.1.232 — 00013 ventil na 100 % čeká, není to chyba

## Specifikace (Fanda)

Pokud ventil dojede na 100 % a cílová teplota ještě není, není to chyba:
nezavírat, nekalibrovat, nevypínat čerpadlo jen proto. Ventil zůstane na
100 %, i kdyby cíl nikdy nepřišel. Až přívod cíl dosáhne a přesáhne, ventil
pomalu ubírá do pásma cíl−2…cíl.

## Oprava

- Zachováno z 0.1.230/0.1.231: latch 48 °C / 60 s, návrat 46,5 °C, settle před
  kalibrací na 0 %, nikdy OPEN při vypnutém `_5`, porucha čidla od 70 °C.
- Odstraněn `ease_after_hot` / `source_has_exceeded`: pod pásmem vždy otevřít
  k 100 % a čekat (ne krátké kroky po dřívějším přeběhu).
- Nad cílem / stropem 45 °C dál jen zavírá do pásma.

## Replay

- Studený AKU 36 °C, cíl 42 °C: open → hold 100 %, bez close / slam / pump off.
- Po ohřátí zdroje přes cíl: plynulé close do pásma, bez 0 % a bez vypnutí `_5`.
- AKU ~46 / cíl 45: bez slam na 0 % (latch 48 °C).

**Nenasazovat bez schválení.**
