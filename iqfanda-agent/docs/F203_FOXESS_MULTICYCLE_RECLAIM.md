# F203 — FoxESS multicycle idle reclaim (anti-relapse)

**Datum:** 2026-12-07 (Europe/Prague)  
**Agent:** 0.1.202  
**Scope:** FoxESS H3 protocol-115 ownership/reclaim lifecycle after F200/F201. Product fix for 00018 “works a few discharge cycles, then stays dead”.

## Root cause

F200 rate-limited idle reclaim at **12 events / rolling hour**. Each smart-discharge cycle that ends with owned AUTO (marker deleted) and a later firmware `44000=1` / `44002=0` rebound burns one reclaim. After ~12 cycles (or fewer when AUTO also reclaims), budget exhaustion raised `docasne omezen`, latched `stop_pending`, and blocked manual/Spot `discharge_grid` until the hour window slid — matching “worked this morning, then nothing on 500 W”.

F201 made reclaimable STOP retries immediate (≤10 s) but **kept the 12/hour ceiling**, so retries failed fast and stayed dead.

## Durable behavior

1. Verified owned AUTO records `last_owned_auto_at` in `/config/foxess_idle_remote_reclaim.json` (survives marker removal).
2. With prior owned AUTO, idle reclaim skips the hourly cap and AUTO min-interval so every post-cycle rebound self-heals.
3. `charge_grid` / `discharge_grid` never use the cold AUTO hourly ceiling (F201 already skipped the 30 s interval).
4. Cold AUTO (never owned on this install) keeps a raised safety ceiling (**120/hour**) + 30 s min-interval.
5. Active foreign power (`44002 ≠ 0`) remains refused.

## Regression coverage

- Driver: 15 discharge→AUTO→rebound→idle AUTO→rebound cycles, then START again
- Driver: 12 prior reclaim events + `last_owned_auto_at` still allows discharge; foreign power refused
- Driver: cold AUTO still rate-limited while discharge START bypasses the ceiling
- Runtime: ≥5 FoxESS cycles with reclaimable `stop_pending` between them

## Verify on 00018 (portal only)

1. Portal-update to **0.1.202** (`software_version=0.1.202`).
2. Run several manual/Spot discharge cycles with STOP between them; after each STOP, if probe shows `44000=1`/`44002=0`/no marker, the next discharge must start without waiting an hour.
3. Confirm `/config/foxess_idle_remote_reclaim.json` contains `last_owned_auto_at` after a successful owned STOP.
4. Confirm `44002 ≠ 0` without marker is still refused.
