# Agent 0.1.221 — 00013 mixing valve `off_command_failed` unlock

## Problem

After fireplace heating, portal showed „Regulace zamčená (off_command_failed…)“ with valve motion Stojí. Root cause: `_force_both_off` treated any transient HA/Zigbee `turn_off` exception as fatal even when both relays already read OFF (common at end of pump-off safe-close). That reason was also **missing** from the supervisor recoverable list, so the lock never auto-cleared.

## Change

1. Proven both-OFF wins over transient OFF command exceptions in `_force_both_off` (pulse / pump-off / calibrate paths no longer sticky-fail after prove).
2. Add `off_command_failed` to recoverable lock reasons — resume only after both OFF are proven again. Stuck ON stays locked.

## Immediate unlock without deploy

Portal Speciální → Kalibrace ventilu (queues `zigbee_servo_local_calibrate_v1`). Setpoint does **not** unlock. Optional VPS script queues the same calibrate command (no SSH to the unit).

## Preserve

All prior mixer / R87 / battery / Midea / 00015 behaviour. No cloud deploy required for the unlock path above.
