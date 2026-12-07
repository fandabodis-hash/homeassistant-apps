# F204 — FoxESS START-failure diagnostics in heartbeat

**Datum:** 2026-12-07 (Europe/Prague)  
**Agent:** 0.1.203  
**Scope:** telemetry only for `F800711-TNG-00018` triage after cloud shows “Manuální vybíjení” while inverter power stays 0 W.

## Behavior

`communication_state.local_battery_runtime` (via `get_local_battery_status`) may include:

- `last_start_error`: `{code, message, at}`
- `last_start_rejection_reason`: stable code (`blocked_signature`, `feature_pin`, `foreign_power`, `reclaim_rate_limit`, …)
- `blocked_signature_present`: boolean (no signature hash)
- `foxess_start_diagnostics`:
  - `owner_marker.present/status`
  - `last_owned_auto_at`
  - `pin.pin_agent_version`, `pin.has_foxess_control_fingerprint`, `pin.status`
  - `registers.remote_enable_44000`, `remote_timeout_44001`, `remote_active_power_w_44002` (best-effort, rate-limited read-only)

No Modbus writes, no ownership/reclaim policy change, no secret fingerprints/hashes in heartbeat.

## Verify on 00018

1. Portal-update to **0.1.203**
2. Reproduce failed manual 500 W
3. Copy `local_battery_runtime.last_start_rejection_reason` + `foxess_start_diagnostics` from admin/heartbeat
