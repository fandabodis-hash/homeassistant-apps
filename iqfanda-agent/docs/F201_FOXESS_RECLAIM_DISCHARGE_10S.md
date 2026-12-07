# F201 — FoxESS reclaim → discharge within 10 seconds

**Datum:** 2026-12-06 (Europe/Prague)  
**Agent:** 0.1.200  
**Supersedes:** docs-only note in PR #65 about accepting a ~10 minute delay.

## Requirement

After portal upgrade / whenever idle reclaim is needed on `F800711-TNG-00018`, smart `discharge_grid` must become available within **≤10 seconds**, not multi-minute `stop_pending` backoff.

## Changes

1. `manual_battery_runtime.py` — FoxESS reclaimable unowned-idle STOP errors use **0 s** retry delay; submit/tick force retry despite a stale future backoff. Process restart resets inflated `stop_attempts` for that latch.
2. `foxess_ems_controller.py` — `charge_grid`/`discharge_grid` idle reclaim skips the 30 s min-interval. Idle-only; `44002≠0` still refused. **Follow-up:** F200’s 12/hour ceiling still bricked multicycle discharge; fixed in **F203 / Agent 0.1.202**.
3. `battery_feature_guard.py` — reviewed prior FoxESS control fingerprints (F99/Vaculík, F200/0.1.199) remain valid after this portal upgrade.

## Tests

- Runtime: reclaimable latch with 300 s backoff still clears and starts discharge with **0 s** clock advance
- Runtime: reclaimable STOP delay is 0; non-reclaimable keeps exponential backoff
- Driver: AUTO reclaim then immediate discharge rebound
- Guard: Vaculík prior pin accepted; unknown prior refused

## Verify on 00018

1. Portal-update to **0.1.200** (git publish only from agents).
2. Confirm heartbeat `software_version=0.1.200`.
3. If `stop_pending` was latched, the next Spot/manual discharge intent must reclaim and start within 10 seconds.
4. Confirm active foreign power still refused.
