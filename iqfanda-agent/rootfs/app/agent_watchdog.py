"""Watchdog: boot crash-loop detekce + last_known_good po uspesnem OTA.

Nepřepisuje Supervisor snapshoty. Pri crash-loop / OTA timeout zapisuje
stav pro heartbeat → cloud alerty. Automaticky Supervisor restore necha
Fandovi (backup=true pri OTA); zde jen detekce + marker.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BOOT_PATH = Path(
    os.getenv("IQF_AGENT_BOOT_WATCHDOG_PATH", "/config/agent_boot_watchdog.json")
)
GOOD_PATH = Path(
    os.getenv("IQF_AGENT_LAST_KNOWN_GOOD_PATH", "/config/agent_last_known_good.json")
)
CRASH_WINDOW = timedelta(minutes=15)
CRASH_BOOT_LIMIT = 3


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if value.tzinfo is None:
        return None
    return value.astimezone(timezone.utc)


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".agent-watchdog-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        Path(name).replace(path)
    except Exception:
        Path(name).unlink(missing_ok=True)
        raise


def _read(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def record_boot(*, installed_version: str, now: datetime | None = None) -> dict[str, Any]:
    """Zavolat pri startu command_worker / heartbeat. Detekuje crash-loop."""
    clock = now or _utc_now()
    state = _read(BOOT_PATH)
    boots = state.get("boots")
    if not isinstance(boots, list):
        boots = []
    cleaned: list[str] = []
    for item in boots:
        stamp = _parse(item)
        if stamp is None:
            continue
        if clock - stamp <= CRASH_WINDOW:
            cleaned.append(stamp.isoformat())
    cleaned.append(clock.isoformat())
    crash_loop = len(cleaned) >= CRASH_BOOT_LIMIT
    payload = {
        "schema_version": 1,
        "installed_version": str(installed_version or "").strip(),
        "last_boot_utc": clock.isoformat(),
        "boots": cleaned[-10:],
        "crash_loop": crash_loop,
        "crash_loop_window_s": int(CRASH_WINDOW.total_seconds()),
        "crash_boot_limit": CRASH_BOOT_LIMIT,
        "boot_count_in_window": len(cleaned),
    }
    _atomic_write(BOOT_PATH, payload)
    return payload


def mark_last_known_good(
    *,
    version: str,
    reason: str,
    source_version: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    clock = now or _utc_now()
    payload = {
        "schema_version": 1,
        "version": str(version or "").strip(),
        "source_version": (
            str(source_version).strip() if source_version else None
        ),
        "reason": str(reason or "").strip() or "unspecified",
        "marked_utc": clock.isoformat(),
        "health_ok": True,
    }
    _atomic_write(GOOD_PATH, payload)
    return payload


def mark_ota_failure(
    *,
    installed_version: str,
    target_version: str,
    source_version: str | None,
    phase: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Ulozi OTA fail do boot watchdog payloadu (heartbeat si to precte)."""
    clock = now or _utc_now()
    state = _read(BOOT_PATH)
    state.update(
        {
            "schema_version": 1,
            "ota_failed": True,
            "ota_failed_utc": clock.isoformat(),
            "ota_phase": str(phase or "").strip(),
            "ota_installed_version": str(installed_version or "").strip(),
            "ota_target_version": str(target_version or "").strip(),
            "ota_source_version": (
                str(source_version).strip() if source_version else None
            ),
            "rollback_hint_cs": (
                "OTA nedokončena. Při backup=true obnov ze Zálohy Supervisora "
                "poslední snapshot addonu, nebo portál Restart Agent / Reset OS."
            ),
        }
    )
    _atomic_write(BOOT_PATH, state)
    return state


def clear_ota_failure() -> None:
    state = _read(BOOT_PATH)
    if not state:
        return
    for key in (
        "ota_failed",
        "ota_failed_utc",
        "ota_phase",
        "ota_installed_version",
        "ota_target_version",
        "ota_source_version",
        "rollback_hint_cs",
    ):
        state.pop(key, None)
    _atomic_write(BOOT_PATH, state)


def health_snapshot() -> dict[str, Any]:
    boot = _read(BOOT_PATH)
    good = _read(GOOD_PATH)
    return {
        "schema": "agent_health_v1",
        "crash_loop": bool(boot.get("crash_loop")),
        "boot_count_in_window": boot.get("boot_count_in_window"),
        "last_boot_utc": boot.get("last_boot_utc"),
        "installed_version": boot.get("installed_version"),
        "last_known_good_version": good.get("version"),
        "last_known_good_utc": good.get("marked_utc"),
        "last_known_good_reason": good.get("reason"),
        "ota_failed": bool(boot.get("ota_failed")),
        "ota_phase": boot.get("ota_phase"),
        "ota_target_version": boot.get("ota_target_version"),
        "ota_source_version": boot.get("ota_source_version"),
        "rollback_hint_cs": boot.get("rollback_hint_cs"),
        "capabilities": {
            "supervisor_ota_fallback": True,
            "agent_self_restart": True,
            "reset_os": True,
            "store_reload_on_ota": True,
        },
    }
