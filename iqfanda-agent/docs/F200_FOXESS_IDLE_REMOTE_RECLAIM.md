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
- Rate limit: minimum 30 s between reclaims, maximum 12 per rolling hour.
- AUTO and charge/discharge both use the same reclaim gate before ownership claim.
- F99 one-shot recovery remains available as a separate service tool; product control no longer depends on consuming it.

## Non-goals

- No silent takeover of nonzero foreign power.
- No change to GoodWe/SolaX/Deye paths.
- No cloud planner change required for this latch; Spot/manual still share the same driver.
- Physical re-verification of FoxESS control fingerprint is required on installations that already pin `foxess_control_fingerprint` (certified source hash changes with this driver).

## Expected delay after portal upgrade (not a reclaim bug)

Observed on 00018 after portal update to **0.1.199**: smart discharge returned after about **~10 minutes**, then worked.

This is **not** caused by the F200 reclaim min-interval (30 s) or the hourly reclaim budget.

It comes from `manual_battery_runtime` **`stop_pending` retry backoff**:

- On each failed AUTO/STOP: wait `min(300, 10 × 2^min(attempts,5))` seconds (cap **5 minutes**).
- Tick retries about every 10 s once the backoff expires.
- A long-lived pre-upgrade latch (thousands of `stop_attempts`) therefore waits the full 300 s after each failed post-update attempt (for example Modbus not ready at addon start). **Two failed attempts ≈ ~10 minutes** before the first successful idle reclaim clears `stop_pending` and START can proceed.

That backoff is intentional and safe (avoids hammering Modbus while STOP is unverified). No faster reclaim / new Agent version is required for this delay alone. After `stop_pending` clears once, later idle `44000` rebounds should heal on the next intent within the 30 s reclaim spacing, not minutes.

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
