# Agent 0.1.246 — three-way mixer opens until the setpoint

**Agent:** 0.1.246  
**Scope:** every installation that has a `three_point_mixing_valve`.
00013 uses the existing facade. Other units use the config-driven instance.
A box with no mixer instance stays idle. Midea 00019 zone/pump behavior is unchanged.
Keeps **0.1.245** 00019 zone 1 follow and **0.1.242** F114 R198 null `relay_on` heal.

## Behavior

1. Circuit pump off → the close to 0 % starts on that cycle. The actuator still needs the close stroke before the stored position is 0 %. An unknown pump state holds and does not start the close.
2. Pump on → open gradually with the valve pulse/pause settings until the supply after the valve reaches the set three-way temperature.
3. After the setpoint is reached, close slowly and hold 0 to 2 °C below that setpoint by mixing with the return.
4. If 100 % open still does not reach the setpoint, hold 100 % until the supply reaches or exceeds it. Then close and hold the same tolerance.
5. Supply `>= 48 °C` → safety calibration to 0 %, then open again toward the requested temperature. The existing stop already treats 48 °C as the limit. A configured target above 45 °C is refused. For a legal target up to 45 °C, the 45 °C ceiling does not block reaching that setpoint.

The previous law held position anywhere inside `[target−2, target]` even before the setpoint was reached. That hold is now allowed only after the setpoint has been reached for the current target. Falling below `target−2`, or a new setpoint, opens again until the setpoint is reached.

Prior safeties kept: 45 °C ceiling close, thermal heal that does not drive the motor, pump-off close, overheat calibrate.

## Non-goals

- No merge / OTA / VPS / live valve command
- 0.1.243 remains reserved by open Agent PR #113
- Cloud admit of 0.1.246 is a separate repository change

## Verify

```sh
PYTHONPATH=iqfanda-agent/rootfs/app:iqfanda-agent/tests python3 -m unittest \
  test_mixing_valve_reach_target_replay test_mixing_valve_band_plant \
  test_mixing_valve_cloud_offline_replay test_mixing_valve_runtime_0239 \
  test_f47_local_mixer_00013 test_mixing_valve_position \
  test_three_point_mixing_valve
```

`test_mixing_valve_reach_target_replay` drives the real cycle on a first-order mixer:
pump off holds 0 %; pump on opens toward the target; a cold source holds 100 %;
after the setpoint the valve closes and holds 0–2 °C below; supply above 48 °C
calibrates to 0 % and then opens again.
