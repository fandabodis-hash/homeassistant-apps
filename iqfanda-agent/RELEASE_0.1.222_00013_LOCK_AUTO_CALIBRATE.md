# Agent 0.1.222 — 00013 mixer lock auto-calibrate recovery

## Problem

A locked mixing valve (`status=locked`, any reason) previously either stuck forever or only force-OFF-resumed for some reasons. Leaving regulation locked with pumps still running is worse than a bounded CLOSE recalibration.

## Change

On any lock the supervisor:

1. Honours settle + exponential cooldown.
2. Proves both relays OFF.
3. Queues Agent-local CLOSE calibration (`mode=auto`).
4. After successful calibrate, resumes local regulation and resets the attempt counter.

Limits: **max 10 attempts**. After exhaustion: `lock_recovery_exhausted` alarm in status (Czech text), no further motor ON; floor/fireplace pumps (R87) are never touched by this path.

## Preserve

0.1.221 proven-OFF / `off_command_failed` recoverable semantics remain as part of OFF prove. Manual Speciální calibrate still works. No cloud deploy required for this Agent change.
