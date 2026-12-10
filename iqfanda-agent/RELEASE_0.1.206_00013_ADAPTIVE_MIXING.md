# TNG IQ FANDA Agent 0.1.206 – F47 R172, model 00013 adaptive mixing

## Problem
Customer report: underfloor mixing regulation on Lacina 00013 behaves poorly. Source review of `f47_local_mixer_00013.py` (cadence from Agent 0.1.164 / R171) showed fixed **5 s ON / 15 s OFF**, deadband **0.3 °C**, and up to **12 pulses on one OWON sample** (60 s of motor without fresh thermal feedback). Full stroke is ~120 s. That combination is too aggressive for mixing-loop lag.

## Change (00013 only)
- Adaptive ON: **1.5 s** near band, **2.5 s** mid, **4.0 s** when |ΔT| ≥ 3 °C.
- Minimum OFF / settle: **30 s**.
- Deadband: **0.5 °C**.
- Max pulses per unchanged OWON report: **3** (≤ 12 s cumulative ON).
- Legacy on-disk configs `3s/15s` and `5s/15s` remain armed; runtime applies new cadence without rewriting the file.
- Safety unchanged: exact UUID/IEEE/registry, both relays OFF proof, pump must be ON, 43 °C soft high limit, interrupted-pulse lockout, local-only loop, setpoint CAS.

## Tests
- Updated unit suite for adaptive pulses / 30 s pause / 3-pulse budget / legacy configs.
- First-order lag plant simulation (τ≈45 s, 120 s stroke, 40 s sensor period) shows lower motor-on time and lower or equal overshoot/reversals vs 5s/15s×12.

## Rollout
Publish via git; install **only** F800711-TNG-00013 through the TNGIQFANDA portal after guard checks (both relays OFF, no lockout, pump/sensor healthy). Do not auto-roll fleet. Model 00012 and unrelated runtimes unchanged.
