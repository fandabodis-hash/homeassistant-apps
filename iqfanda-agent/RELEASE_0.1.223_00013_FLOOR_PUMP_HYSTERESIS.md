# Agent 0.1.223 — 00013 floor pump ± room hysteresis

## Change
- Local R87 `decide_house_demand`: ON at `target − h`, OFF at `target + h`, hold inside the ± band (default `h=0.2` from `house_thermostat_v1`, UI 0.1–1.0 °C). Aligns with portal floor shadow and user thermostat contract.
- Floor pump: proven idle (house+fire both False) still commands `_5` OFF even if the floor supply sensor is stale — prevents stuck ON. Never commands ON without a floor reading (floor-hot limit).
- `owns_outputs` / cloud refuse: only while locally **armed** (invalid residual config must not block both local and cloud).
- Mixer lock recovery / pump-off safe-close / fireplace heat-dump unchanged.

## Replay
- Screenshot 12.12: room 22.2 / target 21.5 / h 0.2 / fire cold → floor OFF.
- Upper band hold at target+0.1 with previous ON; OFF at target+h.
- Missing floor sensor + idle demands → OFF.

## Deploy
**Do not deploy without approval.**
