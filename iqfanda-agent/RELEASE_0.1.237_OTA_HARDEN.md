# Agent 0.1.237 — zpevnění OTA (Supervisor wait)

`0.1.236.1` není možné: `VERSION_PATTERN` a `check_agent_version.py` berou jen `X.Y.Z`.

Tento tip je **0.1.237**. Worker na ventil (regule) ať použije **0.1.238** a merguje až po tomto PR.

Pořadí OTA na 00013 (live 0.1.236): 236 → **237** (toto) → 238 (ventil).
