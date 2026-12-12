# Agent 0.1.224 — exhausted lock + pump OFF → valve 0 %

See combined release notes: `RELEASE_0.1.224_00013_R87_AUTO_ARM.md`.

Mixer: after `lock_recovery_exhausted`, if floor pump is OFF and servo relays prove OFF, run pump-off CLOSE → **0 %**. Stuck-ON unchanged.
