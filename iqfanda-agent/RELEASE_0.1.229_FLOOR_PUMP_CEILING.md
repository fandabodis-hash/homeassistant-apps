# Agent 0.1.229 — 00013 floor pump stays on at the valve target

## Příčina

Portál: místnost 22 °C, virtuální termostat 23 °C, hystereze 0,2 °C, krb 44 °C a jeho čerpadlo zapnuté, AKU 45,9 °C, cíl ventilu 45 °C. Oběhové čerpadlo `_5` vypnuté, ventil „Zavřeno (čeká na čerpadlo)“.

Hystereze to není. Zapnutí domu je při `≤ cíl − h`, tedy `≤ 22,8 °C`. 22 °C je poptávka, ne pásmo.

`decide_floor_pump` na 0.1.226 vypne `_5`, když je přívod `>= 45 °C`, i když dům nebo krb teplo chtějí. 45 °C je zároveň nejvyšší cíl ventilu. Směšovač má tvrdý strop 48 °C právě proto, aby cíl 45 °C šel držet. Po vypnutí čerpadla ventil dojíždí zavřeno a čeká. Bez průtoku se přívod nad 45 °C nemusí vrátit, takže čerpadlo zůstane vypnuté.

0.1.227 k tomu přidalo strop „přívod nad cíl ventilu“ i pro poptávku domu a odvod z krbu, s návratem až na cíli − 0,5 °C. Stejný obraz: čerpadlo vypnuté, ventil čeká, místnost pod cílem.

## Oprava

- Poptávka domu a odvod z krbu drží `_5`, dokud přívod nedosáhne 48 °C.
- Havárie AKU dál smí přidat zapnutí jen když je přívod na cíli ventilu nebo pod ním.
- Diskový klíč `floor_hot_limit_c` zůstává 45, aby se config z 0.1.226/0.1.227 neodbrojil.

## Replay

Místnost 22 / cíl 23 / h 0,2, krb 44 (zapnout 44), přívod 45,0 a 45,9, cíl ventilu 45, strop už jednou sražený: `_5` ON, `_6` ON. Přívod 48 °C: `_5` OFF, `_6` ON.

## Vůči 0.1.228

Rebase na main `42eb6fe`. Zákon ventilu nad 45 °C jen zavírá. Čerpadlo zůstává zapnuté do 48 °C, aby to zavření proběhlo.

**Nenasazovat bez schválení.**
