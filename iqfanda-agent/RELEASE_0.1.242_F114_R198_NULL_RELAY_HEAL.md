# Agent 0.1.242 — F114 R198 null relay_on auto-heal

**Agent:** 0.1.242  
**Scope (FAN-26):** F114 heat-pump / top circuit only; runs only when F114 pilot
matches exact 00015 identity (`startup` + `prior.exact`). No effect on 00013
Lacina (R87), 00019, FoxESS, joint/AKU, or other modules.

## Problem

On Agent 0.1.198, R198 `original_top_claim` requires `type(relay_on) is bool`.
A hold journal with `relay_on: null` raises `original_top_claim_invalid` forever;
Agent/HA restart does not clear it, so `run_cycle('top')` never calls the
original F114 regulator.

## Fix

In `f114_startup_r198.plan` for scope `top`, before the claim check: if the
journal is an armed owner claim (`owns_relay`, `phase=armed`, matching
`commission_id`, `locked=false`) and `relay_on is None`, reconcile once to:

- `relay_on=false`
- `status=armed_checking`
- `physical_control_active=false`, `readback_verified=true`
- `reason=r198_null_relay_on_autoheal`

No physical relay write in this step. The next original cycle decides ON/OFF.

## Non-goals

- No cloud re-arm / `draft.enabled`
- No joint/AKU journal changes
- No one-off 00015-only build; tip remains cumulative from 0.1.241

## Verify

```sh
PYTHONPATH=iqfanda-agent/rootfs/app python -m unittest \
  iqfanda-agent.tests.test_f114_startup_r198 -v
```

## Rollout

1. Merge this tip to `main` (addon store).
2. After CI green: portal or `docs/ota-00015-agent-0242.ps1` enqueue `agent_update`
   target `0.1.242` on units that need it (00015 first).
3. Live diag: `relay_on` bool, `r198_top_reason` ≠ `original_top_claim_invalid`.
