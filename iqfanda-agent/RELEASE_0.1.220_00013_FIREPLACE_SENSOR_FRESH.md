# Agent 0.1.220 — 00013 fireplace sensor freshness (R87)

## Problem

Local UI on F800711-TNG-00013 showed fireplace probe reporting (1-wire / HA state ~25.6 °C and hotter burns), but R87 held `_6` with `fire_sensor_hold` whenever HA omitted a fresh `last_reported`. Speciální cloud shadow separately required ZHA `available==True`, yielding „Čidlo je nedostupné“ while the numeric state was present.

## Change

`f47_local_pumps_00013._sensor` accepts the freshest of `last_reported` / `last_updated` within the existing 300 s budget. No threshold, entity, pump, or ownership change. Cloud companion: TNG-IQ-FANDA fireplace-pump-v1 shadow freshness (same sleepy-Zigbee rule).

## Preserve

All prior R87 / mixer / 00012 / battery / SolarEast / Midea behaviour. 00015 PRED shell is cloud-only and untouched.
