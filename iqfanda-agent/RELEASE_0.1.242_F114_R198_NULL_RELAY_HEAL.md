# Agent 0.1.242 — F114 R198 null relay_on auto-heal

**Agent:** 0.1.242  
**Scope (FAN-26):** Universal Agent tip. Heal runs for **any Fanda with F114
heating module installed** (owner-relative identity match — not a hard-coded
00015 serial gate). Units without F114 (e.g. **00013 Lacina**) never enter the
R198 path → **no-op**. Joint/AKU, FoxESS, 00019 unchanged.

## Problem

R198 `original_top_claim` requires `type(relay_on) is bool`.
A hold journal with `relay_on: null` raises `original_top_claim_invalid` forever;
Agent/HA restart does not clear it, so `run_cycle('top')` never calls the
original F114 regulator.

## Fix

In `f114_startup_r198.plan` for scope `top`, before the claim check: if the
journal matches the commissioned F114 owner
(`journal.identity == owner.identity`, `owns_relay`, `phase=armed`, matching
`commission_id`, `locked=false`) and `relay_on is None`, reconcile once to:

- `relay_on=false`
- `status=armed_checking`
- `physical_control_active=false`, `readback_verified=true`
- `reason=r198_null_relay_on_autoheal`

`original_top_claim` is likewise owner-relative. `run_cycle` enters only when
`f114_heating_circuit_local.matches(identity)`.

No physical relay write in this step. The next original cycle decides ON/OFF.

## Non-goals

- No cloud re-arm / `draft.enabled`
- No joint/AKU journal changes
- **No OTA enqueue** for any unit without a separate Fando yes

## Verify

```sh
PYTHONPATH=iqfanda-agent/rootfs/app python -m unittest \
  iqfanda-agent.tests.test_f114_startup_r198 -v
```

## Rollout

1. Merge this tip to `main` (addon store) after CI green.
2. OTA only after explicit Fando yes, target unit(s) named by Fando.
3. Live diag: `relay_on` bool, `r198_top_reason` ≠ `original_top_claim_invalid`.
