# Agent 0.1.241 — F175 selected_sensor hardware check

Exact FANDA **00019** only.

## Behaviour

- When `regulation=selected_sensor`, `check_hardware` validates `room_reg`
  against the portal-selected kitchen|hallway entity, not admin SEB
  `midea19-room-temperature` (display binding).
- Clears false `entity_registry_mismatch` hold when Fando picks hallway while
  SEB still maps kitchen.

## Tests

- `tests/test_f175_00019_pump_hysteresis.py`
  (`test_hallway_selected_ignores_admin_kitchen_mapping`)

## Deploy

Git/PR only. No VPS/unit deploy or merge without Fanda approval.
