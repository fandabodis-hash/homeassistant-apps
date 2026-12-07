# F200 — FoxESS idle unowned remote reclaim (durable anti-deadlock)

**Datum:** 2026-12-06 (Europe/Prague)  
**Agent:** 0.1.199  
**Scope:** FoxESS H3 protocol-115 ownership lifecycle in `communication/foxess_ems_controller.py`. Product fix for the recurring 00018 “chytré vybíjení do sítě” deadlock; not a replacement for F99 one-shot service recovery.

## Problem

After a successful owned AUTO the driver correctly removes `/config/foxess_remote_control_owner.json`. On installation 00018 the remote-enable bit (`44000`) can later reappear while `44002=0` and Self Use is active. Fail-closed policy then refused charge/discharge/AUTO (“unowned remote”), local runtime latched `stop_pending`, and F99 one-shot recovery could not re-arm. Prior “fixes” cleared the stuck enable once and therefore looked successful until the next rebound.

## Durable behavior

When the owner marker is **missing** and Modbus shows:

- `44000 == 1`
- `44002 == 0`
- `41000` in `{Self Use, Feed-in First, Back-Up}`

the driver may write **only** `44000=0`, verify enable and power, and append an audited event to `/config/foxess_idle_remote_reclaim.json`.

Guards:

- Never reclaim when `44002 != 0` (active foreign/other setpoint remains refused).
- Rate limit (cold AUTO): minimum 30 s between reclaims; F203 raises the hourly ceiling and exempts post-owned / START paths (see `F203_FOXESS_MULTICYCLE_RECLAIM.md`). The original F200 maximum of 12/hour caused multicycle relapse on 00018.
- AUTO and charge/discharge both use the same reclaim gate before ownership claim.
- F99 one-shot recovery remains available as a separate service tool; product control no longer depends on consuming it.

## Non-goals

- No silent takeover of nonzero foreign power.
- No change to GoodWe/SolaX/Deye paths.
- No cloud planner change required for this latch; Spot/manual still share the same driver.
- Physical re-verification of FoxESS control fingerprint is required on installations that already pin `foxess_control_fingerprint` (certified source hash changes with this driver).
- **Timing follow-up:** after portal upgrade, multi-minute `stop_pending` backoff before reclaim was observed on 00018 (~10 minutes). That is fixed in **F201 / Agent 0.1.200** (`F201_FOXESS_RECLAIM_DISCHARGE_10S.md`): reclaim → discharge must complete within **≤10 seconds**.

## Regression coverage

`tests/test_foxess_battery_control.py`:

- owned AUTO → marker gone → idle `44000` rebound → `discharge_grid` succeeds
- idle unowned enable reclaimed on AUTO
- active foreign power (`44002 != 0`) still refused
- reclaim rate limit / interval recovery

## Verify on 00018 (on-site)

1. Deploy Agent **0.1.199** to `F800711-TNG-00018` only after offline CI/guard PASS.
2. If a physical pin blocks START, run the existing FoxESS canary/commissioning path for the new fingerprint, then STOP.
3. Confirm idle rebound recovery: after a normal STOP/AUTO, if probe shows `44000=1`, `44002=0`, marker absent, the next manual or Spot `discharge_grid` must reclaim then export (or AUTO must clear enable) without a new F99 service command.
4. Confirm active foreign power is still refused (`44002 != 0` without marker).
5. Confirm `/config/foxess_idle_remote_reclaim.json` records reclaim events and does not grow unbounded under rate limits.
