"""Read-only START-failure diagnostics for FoxESS heartbeat telemetry.

Never writes Modbus registers, never mutates ownership/reclaim policy, and never
embeds secret material (tokens, full pin hashes, absolute host paths).
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


OWNER_MARKER_PATH = Path(
    os.getenv("IQF_FOXESS_REMOTE_OWNER_PATH", "/config/foxess_remote_control_owner.json")
)
IDLE_REMOTE_RECLAIM_PATH = Path(
    os.getenv(
        "IQF_FOXESS_IDLE_REMOTE_RECLAIM_PATH",
        "/config/foxess_idle_remote_reclaim.json",
    )
)
PIN_PATH = Path(
    os.getenv(
        "IQF_MANUAL_BATTERY_PIN_PATH",
        "/config/manual_battery_verified_fingerprint.json",
    )
)

# Stable machine codes for portal/admin triage.
CODE_BLOCKED_SIGNATURE = "blocked_signature"
CODE_FEATURE_PIN = "feature_pin"
CODE_FOREIGN_POWER = "foreign_power"
CODE_FOREIGN_REMOTE = "foreign_remote"
CODE_RECLAIM_RATE_LIMIT = "reclaim_rate_limit"
CODE_STOP_PENDING_BACKOFF = "stop_pending_backoff"
CODE_SAFETY_STOP = "safety_stop"
CODE_UNSUPPORTED_ACTION = "unsupported_action"
CODE_DRIVER_ERROR = "driver_error"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def classify_start_failure(message: str | None) -> str:
    text = str(message or "")
    lowered = text.lower()
    if "already ended locally" in lowered:
        return CODE_BLOCKED_SIGNATURE
    if "before the last explicit stop" in lowered:
        return CODE_BLOCKED_SIGNATURE
    if "feature integrity" in lowered or "physically verified pin" in lowered:
        return CODE_FEATURE_PIN
    if "foxess control source differs" in lowered:
        return CODE_FEATURE_PIN
    if "docasne omezen" in lowered or "příliš mnoho uvolneni" in lowered or "prilis mnoho uvolneni" in lowered:
        return CODE_RECLAIM_RATE_LIMIT
    if "minimalni interval" in lowered:
        return CODE_RECLAIM_RATE_LIMIT
    if "neprevezme" in lowered:
        # Driver refusal to take over idle/nonzero foreign remote setpoint.
        return CODE_FOREIGN_POWER
    if "mimo TNG IQ FANDA" in text or "bez vlastnictvi TNG" in text:
        return CODE_FOREIGN_REMOTE
    if "cizi rizeni" in lowered:
        return CODE_FOREIGN_REMOTE
    if "STOP is pending" in text or "automatic retries are in backoff" in lowered:
        return CODE_STOP_PENDING_BACKOFF
    if "BatteryControlSafetyStop" in text or "minimum_soc" in lowered or "target_soc" in lowered:
        return CODE_SAFETY_STOP
    if "unsupported" in lowered:
        return CODE_UNSUPPORTED_ACTION
    return CODE_DRIVER_ERROR


def short_error_text(message: str | None, *, limit: int = 180) -> str:
    text = " ".join(str(message or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def build_start_failure(
    message: str | None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    checked = now or utc_now()
    return {
        "code": classify_start_failure(message),
        "message": short_error_text(message),
        "at": checked.isoformat(),
    }


def _owner_marker_diag(marker_path: Path = OWNER_MARKER_PATH) -> dict[str, Any]:
    if marker_path.is_symlink():
        return {"present": None, "status": "symlink_rejected"}
    if not marker_path.exists():
        return {"present": False, "status": "missing"}
    try:
        payload = json.loads(marker_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {"present": True, "status": "unreadable"}
    if not isinstance(payload, dict):
        return {"present": True, "status": "invalid"}
    owner = payload.get("owner")
    if owner == "tng_iq_fanda":
        return {"present": True, "status": "owned"}
    if owner:
        return {"present": True, "status": "foreign"}
    return {"present": True, "status": "invalid"}


def _reclaim_diag(reclaim_path: Path = IDLE_REMOTE_RECLAIM_PATH) -> dict[str, Any]:
    if reclaim_path.is_symlink():
        return {"last_owned_auto_at": None, "status": "symlink_rejected"}
    if not reclaim_path.exists():
        return {"last_owned_auto_at": None, "status": "missing"}
    try:
        payload = json.loads(reclaim_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {"last_owned_auto_at": None, "status": "unreadable"}
    if not isinstance(payload, dict):
        return {"last_owned_auto_at": None, "status": "invalid"}
    stamp = payload.get("last_owned_auto_at")
    if stamp is not None and not isinstance(stamp, str):
        stamp = None
    return {
        "last_owned_auto_at": stamp,
        "status": "ok",
        "event_count": len(payload.get("events") or [])
        if isinstance(payload.get("events"), list)
        else None,
    }


def _pin_diag(pin_path: Path = PIN_PATH) -> dict[str, Any]:
    """Pin version metadata only — never emit fingerprint hashes."""
    if pin_path.is_symlink():
        return {"status": "symlink_rejected"}
    if not pin_path.exists():
        return {"status": "missing", "pin_agent_version": None}
    try:
        payload = json.loads(pin_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {"status": "unreadable", "pin_agent_version": None}
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        return {"status": "invalid", "pin_agent_version": None}
    profiles = payload.get("profiles")
    if not isinstance(profiles, dict):
        return {"status": "invalid", "pin_agent_version": None}
    pin = profiles.get("foxess_h3_10_0_e")
    if not isinstance(pin, dict):
        return {"status": "absent_profile", "pin_agent_version": None}
    version = pin.get("agent_version")
    if version is not None and not isinstance(version, str):
        version = None
    return {
        "status": str(pin.get("status") or "unknown"),
        "pin_agent_version": version,
        "has_foxess_control_fingerprint": isinstance(
            pin.get("foxess_control_fingerprint"), str
        )
        and len(str(pin.get("foxess_control_fingerprint"))) == 64,
    }


def build_foxess_file_diagnostics(
    *,
    marker_path: Path = OWNER_MARKER_PATH,
    reclaim_path: Path = IDLE_REMOTE_RECLAIM_PATH,
    pin_path: Path = PIN_PATH,
) -> dict[str, Any]:
    reclaim = _reclaim_diag(reclaim_path)
    return {
        "owner_marker": _owner_marker_diag(marker_path),
        "last_owned_auto_at": reclaim.get("last_owned_auto_at"),
        "reclaim_audit": {
            "status": reclaim.get("status"),
            "event_count": reclaim.get("event_count"),
        },
        "pin": _pin_diag(pin_path),
    }


def attach_register_snapshot(
    diagnostics: dict[str, Any],
    reader: Callable[[], dict[str, Any]] | None,
) -> dict[str, Any]:
    """Best-effort 44000/44001/44002 read; never raises into heartbeat."""
    payload = dict(diagnostics)
    if reader is None:
        payload.setdefault("registers", None)
        payload.setdefault("registers_status", "not_configured")
        return payload
    try:
        registers = reader()
    except Exception as exc:
        payload["registers"] = None
        payload["registers_status"] = "read_failed"
        payload["registers_error"] = short_error_text(str(exc), limit=80)
        return payload
    if not isinstance(registers, dict):
        payload["registers"] = None
        payload["registers_status"] = "invalid"
        return payload
    # Only the three remote-control words requested for triage.
    slim = {
        "remote_enable_44000": registers.get("remote_enable_44000", registers.get(44000)),
        "remote_timeout_44001": registers.get("remote_timeout_44001", registers.get(44001)),
        "remote_active_power_w_44002": registers.get(
            "remote_active_power_w_44002", registers.get(44002)
        ),
    }
    payload["registers"] = slim
    payload["registers_status"] = "ok"
    return payload
