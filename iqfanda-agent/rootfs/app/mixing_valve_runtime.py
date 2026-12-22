"""Resolve active three_point_mixing_valve instance for this Agent box.

00013 keeps the historic facade paths and PROFILE_00013. Other units use
/config/mixing_valve_v1_instance.json written by zigbee_servo_local_enable_v1
when cloud property mixing_valve_v1.enabled is saved.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from three_point_mixing_valve import (
    KIND,
    MixingValve,
    MixingValvePaths,
    MixingValveProfile,
    PROFILE_00013,
    profile_from_bindings,
)

INSTANCE_PATH = Path("/config/mixing_valve_v1_instance.json")
STATUS_KEY = "three_point_mixing_valve"
LEGACY_UUID = PROFILE_00013.device_uuid


def _load_json(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _paths_for_serial(serial: str) -> MixingValvePaths:
    slug = "".join(c if c.isalnum() else "_" for c in str(serial).lower())[:48] or "unit"
    base = Path("/config")
    return MixingValvePaths(
        config=base / f"mixing_valve_{slug}_config.json",
        status=base / f"mixing_valve_{slug}_status.json",
        last_pulse=base / f"mixing_valve_{slug}_last_pulse.json",
        position=base / f"mixing_valve_{slug}_position.json",
        calibration=base / f"mixing_valve_{slug}_calibration.json",
    )


def load_instance_profile() -> tuple[MixingValveProfile, MixingValvePaths] | None:
    data = _load_json(INSTANCE_PATH)
    if not data or data.get("kind") not in (KIND, None):
        return None
    if data.get("enabled") is False:
        return None
    bindings_raw = data.get("bindings") if isinstance(data.get("bindings"), dict) else {}
    bindings = {}
    for role in ("servo_open", "servo_close", "supply_temperature", "circuit_pump"):
        item = bindings_raw.get(role)
        if isinstance(item, dict) and item.get("entity_id"):
            bindings[role] = str(item["entity_id"])
        elif isinstance(item, str) and item:
            bindings[role] = item
        else:
            return None
    try:
        profile = profile_from_bindings(
            device_uuid=str(data.get("device_uuid") or ""),
            serial=str(data.get("serial") or ""),
            ieee=str(
                (bindings_raw.get("servo_open") or {}).get("ieee")
                or data.get("ieee")
                or ""
            ),
            registry=str(data.get("registry") or ""),
            bindings=bindings,
            generation=int(data.get("generation") or 1),
            stroke_seconds=float(data.get("stroke_seconds") or 120),
            calibration_seconds=float(data.get("calibration_seconds") or 150),
            max_supply_c=float(data.get("max_supply_c") or 48),
            default_target_c=float(data.get("target_c") or 35),
            thread_name="mixing-valve-off-guard",
            transport=str(data.get("transport") or "zigbee"),
        )
    except (TypeError, ValueError):
        return None
    return profile, _paths_for_serial(profile.serial)


def resolve_valve(*, identity: dict | None = None) -> MixingValve | None:
    """Pick 00013 facade or config-driven instance. None = valve not for this box."""
    if identity is None:
        try:
            from device_config import load_device_identity

            identity = load_device_identity()
        except Exception:
            identity = {}
    uuid = str((identity or {}).get("device_uuid") or "")
    if uuid == LEGACY_UUID:
        from f47_local_mixer_00013 import _valve

        return _valve()
    loaded = load_instance_profile()
    if loaded is None:
        return None
    profile, paths = loaded
    if profile.device_uuid and uuid and profile.device_uuid != uuid:
        return None
    return MixingValve(profile=profile, paths=paths)


def save_instance_from_enable(payload: dict, identity: dict) -> dict:
    """Persist instance file from zigbee_servo_local_enable_v1 payload (non-00013)."""
    if str(identity.get("device_uuid") or "") == LEGACY_UUID:
        raise ValueError("use_00013_facade")
    bindings = payload.get("bindings") if isinstance(payload.get("bindings"), dict) else {}
    out = {
        "schema": 1,
        "kind": KIND,
        "enabled": True,
        "device_uuid": str(identity.get("device_uuid") or payload.get("device_uuid") or ""),
        "serial": str(identity.get("serial_number") or payload.get("serial") or ""),
        "ieee": str(payload.get("ieee") or ""),
        "registry": str(payload.get("registry") or ""),
        "generation": int(payload.get("generation") or 1),
        "stroke_seconds": float(payload.get("stroke_seconds") or 120),
        "calibration_seconds": float(payload.get("calibration_seconds") or 150),
        "max_supply_c": float(payload.get("max_supply_c") or 48),
        "target_c": float(payload.get("target_c") or 35),
        "bindings": bindings,
        "transport": str(payload.get("transport") or "zigbee"),
        "control_locus": "agent_local_only",
    }
    INSTANCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = INSTANCE_PATH.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(out, ensure_ascii=True, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp.replace(INSTANCE_PATH)
    return out


def status_snapshot() -> dict[str, Any]:
    valve = resolve_valve()
    if valve is None:
        return {}
    try:
        raw = valve._load(valve.paths.status)
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def run_forever(**kwargs) -> None:
    """Startup entry: 00013 facade or config-driven instance; idle if neither."""
    import time

    sleep = kwargs.get("sleep") or time.sleep
    while True:
        valve = resolve_valve()
        if valve is None:
            # No mixing valve on this unit — soft idle (property may appear later).
            sleep(30.0)
            continue
        try:
            valve.run_forever(**{k: v for k, v in kwargs.items() if k != "sleep"}, sleep=sleep)
        except Exception:
            logging.exception("mixing_valve_runtime loop crashed; restarting")
            sleep(5.0)
