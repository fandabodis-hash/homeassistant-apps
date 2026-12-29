"""00011-only local SOC start/stop path for the Rotek cogeneration unit.

Identity is F800711-TNG-00011 only. Other units, including 00019, never enter.
Start/stop uses the assigned Zigbee dry contact. Modbus start, register 200
and cloud zigbee_switch_set are not used.

Live control stays off after installation and upgrade. Only an explicit,
confirmed commissioning command enables it. Saving the switch, SOC thresholds,
max manual run time or a manual-start request never enables control by itself.
Those saves preserve an existing commissioning for the same switch.

Automatic mode follows battery SOC. Manual start ignores SOC, still uses
the assigned Zigbee dry contact, and stops when the configurable maximum
run time expires, then keeps the existing cooldown.
"""
from __future__ import annotations

import functools
import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SERIAL = "F800711-TNG-00011"
DEVICE_UUID = "1a882c71-aaf3-4f50-95fc-22cb6962af88"
SITE_ID = "1ebc9f57-15e3-42e6-a418-cfdf6fd598e2"
CAPABILITY = "generator_soc_runtime_v1"
COMMAND = "generator_soc_config"
COMMISSION_COMMAND = "generator_soc_commission_00011"
COMMISSION_CAPABILITY = "generator_soc_commissioning_v1"
COMMISSION_PROTOCOL = "00011-explicit-commissioning-v1"
_LOCK = threading.RLock()
CONFIG_PATH = Path(
    os.getenv("IQF_GENERATOR_SOC_00011_PATH", "/config/generator_soc_00011.json")
)
STATE_PATH = Path(
    os.getenv("IQF_GENERATOR_SOC_00011_STATE_PATH", "/config/generator_soc_00011_state.json")
)
PROBE_CACHE_PATH = Path(
    os.getenv("IQF_ROTEK_00011_LAST_PROBE_PATH", "/config/rotek_00011_last_probe.json")
)
LOOP_SECONDS = 5
SOC_MAX_AGE_S = 180
IEEE_LEN = 23
FORBIDDEN_ENTITY = "switch.sonoff_mini_zbd"
ASSIGNED_ENTITY = "switch.tz3000_2iiimqs9_ts011f_5"
ASSIGNED_IEEE = "40:30:59:ff:fe:bc:d4:a8"
MAX_RUN_MINUTES_DEFAULT = 60
MAX_RUN_MINUTES_MIN = 10
MAX_RUN_MINUTES_MAX = 240

DEFAULT_CONFIG: dict[str, Any] = {
    "runtime_armed": False,
    "automatic_control_enabled": False,
    "control_enabled": False,
    "requested_enabled": False,
    "wiring_verified": False,
    "fail_safe_verified": False,
    "declared_dry_contact": False,
    "start_soc_percent": None,
    "stop_soc_percent": None,
    "confirmation_seconds": 120,
    "min_run_minutes": 15,
    "min_stop_minutes": 5,
    "max_run_minutes": MAX_RUN_MINUTES_DEFAULT,
    "manual_start_requested": False,
    "manual_stop_requested": False,
    "ieee": "",
    "entity_id": "",
}


class GeneratorSocError(RuntimeError):
    pass


def _str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def identity_is_00011(identity: dict[str, Any] | None) -> bool:
    if not isinstance(identity, dict):
        return False
    uuid = _str(identity.get("device_uuid")).lower()
    site = _str(identity.get("site_id")).lower()
    serial = _str(
        identity.get("serial_number") or identity.get("device_serial_number")
    )
    if uuid != DEVICE_UUID or site != SITE_ID:
        return False
    if serial and serial != SERIAL:
        return False
    return True


def attach_capability(
    communication_state: dict[str, Any],
    config: dict[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(communication_state, dict):
        communication_state = {}
    if not identity_is_00011(config):
        return communication_state
    capabilities = communication_state.get("agent_capabilities")
    if not isinstance(capabilities, dict):
        capabilities = {}
    else:
        capabilities = dict(capabilities)
    capabilities[CAPABILITY] = True
    capabilities[COMMISSION_CAPABILITY] = True
    communication_state["agent_capabilities"] = capabilities
    communication_state["generator_soc_runtime"] = public_status()
    return communication_state


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _locked(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _LOCK:
            return fn(*args, **kwargs)
    return wrapper


def _agent_version() -> str:
    try:
        return Path(__file__).with_name("VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def explicitly_commissioned(config: dict[str, Any]) -> bool:
    return (
        config.get("commissioning_protocol") == COMMISSION_PROTOCOL
        and bool(_str(config.get("commissioning_id")))
    )


def load_config(path: Path | None = None) -> dict[str, Any]:
    stored = _read_json(path or CONFIG_PATH)
    merged = dict(DEFAULT_CONFIG)
    merged.update(stored)
    if not explicitly_commissioned(merged):
        for key in (
            "runtime_armed", "automatic_control_enabled", "control_enabled",
            "wiring_verified", "fail_safe_verified",
        ):
            merged[key] = False
    return force_disarmed_unless_commissioned(merged)


def force_disarmed_unless_commissioned(config: dict[str, Any]) -> dict[str, Any]:
    """Keep live control off unless every commissioning flag is already true."""
    out = dict(config)
    commissioned = (
        out.get("runtime_armed") is True
        and out.get("control_enabled") is True
        and out.get("wiring_verified") is True
        and out.get("fail_safe_verified") is True
        and out.get("declared_dry_contact") is True
    )
    if not commissioned:
        out["runtime_armed"] = False
        out["automatic_control_enabled"] = False
        out["control_enabled"] = False
    return out


def _clamp_max_run_minutes(value: Any, fallback: int = MAX_RUN_MINUTES_DEFAULT) -> int:
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        minutes = fallback
    return max(MAX_RUN_MINUTES_MIN, min(MAX_RUN_MINUTES_MAX, minutes))


def assigned_dry_contact_ok(config: dict[str, Any]) -> bool:
    entity_id = _str(config.get("entity_id")).lower()
    ieee = _str(config.get("ieee")).lower()
    if entity_id != ASSIGNED_ENTITY or ieee != ASSIGNED_IEEE:
        return False
    if entity_id == FORBIDDEN_ENTITY or FORBIDDEN_ENTITY in entity_id:
        return False
    return True


def live_armed(config: dict[str, Any]) -> bool:
    cfg = force_disarmed_unless_commissioned(config)
    return (
        cfg.get("runtime_armed") is True
        and cfg.get("automatic_control_enabled") is True
        and cfg.get("control_enabled") is True
        and cfg.get("wiring_verified") is True
        and cfg.get("fail_safe_verified") is True
        and cfg.get("declared_dry_contact") is True
        and cfg.get("requested_enabled") is True
        and assigned_dry_contact_ok(cfg)
    )


def manual_live_armed(config: dict[str, Any]) -> bool:
    """Manual start uses the same commissioning gates, without requiring SOC auto."""
    cfg = force_disarmed_unless_commissioned(config)
    return (
        cfg.get("runtime_armed") is True
        and cfg.get("control_enabled") is True
        and cfg.get("wiring_verified") is True
        and cfg.get("fail_safe_verified") is True
        and cfg.get("declared_dry_contact") is True
        and assigned_dry_contact_ok(cfg)
    )


@_locked
def save_disarmed_config(payload: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    """Store settings. A settings save never enables live control."""
    target = path or CONFIG_PATH
    _disarm_previous_version(target)
    current = load_config(target)
    if manual_live_armed(current):
        incoming = dict(payload) if isinstance(payload, dict) else {}
        dry = incoming.get("dry_contact") if isinstance(incoming.get("dry_contact"), dict) else {}
        entity = _str(dry.get("entity_id") or incoming.get("entity_id") or current.get("entity_id")).lower()
        ieee = _str(dry.get("ieee") or incoming.get("ieee") or current.get("ieee")).lower()
        if entity != current.get("entity_id") or ieee != current.get("ieee"):
            _disable(target)
            incoming["manual_control"] = {}
            incoming.pop("manual_start_requested", None)
            incoming.pop("manual_stop_requested", None)
            return _save_disarmed_config(incoming, target)
        return _sync_commissioned(current, incoming, target)
    return _save_disarmed_config(payload, target)


def _save_disarmed_config(payload: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    """Store installer/customer settings. Never arms live control."""
    current = load_config(path)
    incoming = dict(payload) if isinstance(payload, dict) else {}
    dry = incoming.get("dry_contact") if isinstance(incoming.get("dry_contact"), dict) else {}
    settings = incoming.get("soc_settings") if isinstance(incoming.get("soc_settings"), dict) else incoming
    entity_id = _str(dry.get("entity_id") or incoming.get("entity_id") or current.get("entity_id")).lower()
    ieee = _str(dry.get("ieee") or incoming.get("ieee") or current.get("ieee")).lower()
    manual = incoming.get("manual_control") if isinstance(incoming.get("manual_control"), dict) else {}
    saved = dict(DEFAULT_CONFIG)
    saved.update(
        {
            "entity_id": entity_id,
            "ieee": ieee,
            "declared_dry_contact": dry.get("declared_dry_contact") is True
            or incoming.get("declared_dry_contact") is True
            or current.get("declared_dry_contact") is True,
            "start_soc_percent": settings.get("start_soc_percent", current.get("start_soc_percent")),
            "stop_soc_percent": settings.get("stop_soc_percent", current.get("stop_soc_percent")),
            "confirmation_seconds": int(settings.get("confirmation_seconds") or current.get("confirmation_seconds") or 120),
            "min_run_minutes": int(settings.get("min_run_minutes") or current.get("min_run_minutes") or 15),
            "min_stop_minutes": int(settings.get("min_stop_minutes") or current.get("min_stop_minutes") or 5),
            "max_run_minutes": _clamp_max_run_minutes(
                manual.get("max_run_minutes", settings.get("max_run_minutes", current.get("max_run_minutes"))),
                _clamp_max_run_minutes(current.get("max_run_minutes")),
            ),
            "requested_enabled": settings.get("requested_enabled") is True,
            "manual_start_requested": manual.get("start_requested") is True
            or incoming.get("manual_start_requested") is True,
            "manual_stop_requested": manual.get("stop_requested") is True
            or incoming.get("manual_stop_requested") is True,
            "saved_at": _now().isoformat(),
            "source": "generator_soc_config",
        }
    )
    if saved["entity_id"] == FORBIDDEN_ENTITY or (
        saved["entity_id"] and (saved["entity_id"] != ASSIGNED_ENTITY or saved["ieee"] != ASSIGNED_IEEE)
    ):
        saved["entity_id"] = _str(current.get("entity_id")).lower()
        saved["ieee"] = _str(current.get("ieee")).lower()
        if saved["entity_id"] != ASSIGNED_ENTITY or saved["ieee"] != ASSIGNED_IEEE:
            saved["entity_id"] = ""
            saved["ieee"] = ""
    # Cloud and installer saves cannot arm this version.
    saved["runtime_armed"] = False
    saved["automatic_control_enabled"] = False
    saved["control_enabled"] = False
    saved["wiring_verified"] = False
    saved["fail_safe_verified"] = False
    if current.get("pending_safe_stop") is True:
        saved["pending_safe_stop"] = True
    if current.get("retired_commissioning_ids"):
        saved["retired_commissioning_ids"] = list(current["retired_commissioning_ids"])
    _write_json(path or CONFIG_PATH, saved)
    return saved


def cache_probe_result(result: dict[str, Any], path: Path | None = None) -> None:
    if not isinstance(result, dict):
        return
    telemetry = result.get("telemetry") if isinstance(result.get("telemetry"), dict) else {}
    _write_json(
        path or PROBE_CACHE_PATH,
        {
            "cached_at": _now().isoformat(),
            "engine_running": telemetry.get("engine_running"),
            "rpm": telemetry.get("rpm"),
            "read_only": True,
            "write_performed": False,
        },
    )


def last_engine_running(path: Path | None = None) -> bool | None:
    cached = _read_json(path or PROBE_CACHE_PATH)
    value = cached.get("engine_running")
    return value if isinstance(value, bool) else None


def _stamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _decide_manual(
    *,
    cfg: dict[str, Any],
    engine_running: bool | None,
    switch_on: bool | None,
    now: datetime,
    runtime: dict[str, Any],
    intent: dict[str, Any],
) -> dict[str, Any]:
    """Manual start ignores SOC. Stop at max run time, then keep cooldown."""
    intent["mode"] = "manual"
    intent["runtime_armed"] = True
    max_run = _clamp_max_run_minutes(cfg.get("max_run_minutes")) * 60
    min_stop = int(cfg.get("min_stop_minutes") or 5) * 60
    running = engine_running is True or switch_on is True
    started_at = _stamp(runtime.get("manual_started_at") or runtime.get("last_start_at"))
    stopped_at = _stamp(runtime.get("last_stop_at"))
    stop_requested = cfg.get("manual_stop_requested") is True

    if running:
        if stop_requested:
            intent.update(
                {
                    "action": "stop",
                    "reason": "MANUAL_STOP",
                    "actuate": True,
                    "target_state": "off",
                }
            )
            return intent
        if started_at is not None and (now - started_at).total_seconds() >= max_run:
            intent.update(
                {
                    "action": "stop",
                    "reason": "MANUAL_MAX_RUN",
                    "actuate": True,
                    "target_state": "off",
                }
            )
            return intent
        if (
            explicitly_commissioned(cfg)
            and cfg.get("manual_start_requested") is True
            and runtime.get("manual_active") is not True
        ):
            intent["reason"] = "MANUAL_ADOPTED"
            intent["manual_adopted"] = True
            return intent
        intent["reason"] = "MANUAL_RUN"
        return intent

    if stop_requested:
        intent["reason"] = "MANUAL_IDLE"
        return intent
    if stopped_at is not None and (now - stopped_at).total_seconds() < min_stop:
        intent["reason"] = "MIN_STOP"
        return intent
    intent.update(
        {
            "action": "start",
            "reason": "MANUAL_START",
            "actuate": True,
            "target_state": "on",
        }
    )
    return intent


def decide(
    *,
    config: dict[str, Any],
    soc_percent: float | None,
    soc_fresh: bool,
    engine_running: bool | None,
    switch_on: bool | None,
    now: datetime,
    runtime: dict[str, Any],
) -> dict[str, Any]:
    """Return the next start/stop intent. Does not touch hardware."""
    cfg = force_disarmed_unless_commissioned(config)
    start = cfg.get("start_soc_percent")
    stop = cfg.get("stop_soc_percent")
    confirmation = int(cfg.get("confirmation_seconds") or 120)
    min_run = int(cfg.get("min_run_minutes") or 15) * 60
    min_stop = int(cfg.get("min_stop_minutes") or 5) * 60
    below_since = runtime.get("below_since")
    above_since = runtime.get("above_since")
    last_start = runtime.get("last_start_at")
    last_stop = runtime.get("last_stop_at")

    stamp = _stamp

    intent = {
        "action": "hold",
        "reason": "DISARMED",
        "actuate": False,
        "target_state": None,
        "runtime_armed": live_armed(cfg) or manual_live_armed(cfg),
        "soc_percent": soc_percent,
        "engine_running": engine_running,
        "switch_on": switch_on,
        "mode": "automatic",
    }
    if not assigned_dry_contact_ok(cfg):
        intent["reason"] = "DRY_CONTACT_NOT_ASSIGNED"
        return intent
    manual_requested = cfg.get("manual_start_requested") is True
    manual_stop = cfg.get("manual_stop_requested") is True
    manual_active = runtime.get("manual_active") is True
    if (manual_requested or manual_stop or manual_active) and not manual_live_armed(cfg):
        intent["reason"] = "AWAITING_PHYSICAL_COMMISSIONING"
        intent["mode"] = "manual"
        return intent
    if manual_requested or manual_stop or manual_active:
        return _decide_manual(
            cfg=cfg,
            engine_running=engine_running,
            switch_on=switch_on,
            now=now,
            runtime=runtime,
            intent=intent,
        )
    if (
        explicitly_commissioned(cfg)
        and manual_live_armed(cfg)
        and not live_armed(cfg)
        and switch_on is True
    ):
        intent.update(
            {
                "action": "stop",
                "reason": "AUTOMATIC_MODE_DISABLED",
                "actuate": True,
                "target_state": "off",
            }
        )
        return intent
    if not live_armed(cfg):
        intent["reason"] = "AWAITING_PHYSICAL_COMMISSIONING"
        return intent
    if cfg.get("declared_dry_contact") is not True:
        intent["reason"] = "DRY_CONTACT_NOT_DECLARED"
        return intent
    if not soc_fresh or not isinstance(soc_percent, (int, float)):
        intent["reason"] = "SOC_STALE"
        if engine_running is True or switch_on is True:
            intent["action"] = "stop"
            intent["target_state"] = "off"
            intent["actuate"] = True
            intent["reason"] = "FAIL_SAFE_SOC_STALE"
        return intent
    if not isinstance(start, (int, float)) or not isinstance(stop, (int, float)):
        intent["reason"] = "THRESHOLDS_MISSING"
        return intent
    if float(stop) - float(start) < 5:
        intent["reason"] = "THRESHOLDS_INVALID"
        return intent

    running = engine_running is True or switch_on is True
    below = float(soc_percent) <= float(start)
    above = float(soc_percent) >= float(stop)
    below_at = stamp(below_since)
    above_at = stamp(above_since)
    started_at = stamp(last_start)
    stopped_at = stamp(last_stop)

    if not running and below:
        if below_at is None:
            intent["reason"] = "CONFIRMING_START"
            intent["below_since"] = now.isoformat()
            return intent
        if (now - below_at).total_seconds() < confirmation:
            intent["reason"] = "CONFIRMING_START"
            intent["below_since"] = below_since
            return intent
        if stopped_at is not None and (now - stopped_at).total_seconds() < min_stop:
            intent["reason"] = "MIN_STOP"
            intent["below_since"] = below_since
            return intent
        intent.update(
            {
                "action": "start",
                "reason": "SOC_START",
                "actuate": True,
                "target_state": "on",
                "below_since": below_since,
            }
        )
        return intent

    if running and above:
        if above_at is None:
            intent["reason"] = "CONFIRMING_STOP"
            intent["above_since"] = now.isoformat()
            return intent
        if (now - above_at).total_seconds() < confirmation:
            intent["reason"] = "CONFIRMING_STOP"
            intent["above_since"] = above_since
            return intent
        if started_at is not None and (now - started_at).total_seconds() < min_run:
            intent["reason"] = "MIN_RUN"
            intent["above_since"] = above_since
            return intent
        intent.update(
            {
                "action": "stop",
                "reason": "SOC_STOP",
                "actuate": True,
                "target_state": "off",
                "above_since": above_since,
            }
        )
        return intent

    intent["reason"] = "HOLD"
    if below:
        intent["below_since"] = below_since or now.isoformat()
    if above:
        intent["above_since"] = above_since or now.isoformat()
    return intent


def apply_decision(
    decision: dict[str, Any],
    *,
    config: dict[str, Any],
    switch: Callable[[str, bool], Any] | None = None,
) -> dict[str, Any]:
    """Actuate the dry contact only when the decision is armed and verified."""
    result = dict(decision)
    result["zigbee_switched"] = False
    result["generator_started"] = False
    result["register_200_written"] = False
    result["modbus_start"] = False
    if decision.get("actuate") is not True:
        return result
    manual_mode = decision.get("mode") == "manual"
    armed = manual_live_armed(config) if manual_mode else live_armed(config)
    if (
        decision.get("reason") == "AUTOMATIC_MODE_DISABLED"
        and decision.get("target_state") == "off"
        and explicitly_commissioned(config)
    ):
        armed = manual_live_armed(config)
    if (
        explicitly_commissioned(config)
        and decision.get("target_state") == "on"
        and decision.get("switch_on") is not False
    ):
        result["actuate"] = False
        result["action"] = "hold"
        result["target_state"] = None
        result["reason"] = "DRY_CONTACT_UNAVAILABLE"
        return result
    if not armed:
        result["actuate"] = False
        result["reason"] = "AWAITING_PHYSICAL_COMMISSIONING"
        return result
    entity_id = _str(config.get("entity_id")).lower()
    if not assigned_dry_contact_ok(config):
        result["actuate"] = False
        result["reason"] = "DRY_CONTACT_NOT_ASSIGNED"
        return result
    target_on = decision.get("target_state") == "on"
    if switch is None:
        from zigbee_manager import call_binary_power_output_service

        switch = lambda entity, desired: call_binary_power_output_service(
            entity_id=entity, desired_on=desired
        )
    switch(entity_id, target_on)
    result["zigbee_switched"] = True
    result["generator_started"] = target_on
    return result


def public_status(path: Path | None = None) -> dict[str, Any]:
    cfg = load_config(path)
    state = _read_json(STATE_PATH)
    previous_version = (
        manual_live_armed(cfg)
        and cfg.get("commissioned_agent_version") != _agent_version()
    )
    if previous_version:
        cfg = {
            **cfg,
            "runtime_armed": False,
            "automatic_control_enabled": False,
            "control_enabled": False,
            "pending_safe_stop": True,
        }
    armed = manual_live_armed(cfg)
    pending = cfg.get("pending_safe_stop") is True
    return {
        "capability": CAPABILITY,
        "commissioning_capability": COMMISSION_CAPABILITY,
        "commissioning_id": cfg.get("commissioning_id") if armed else None,
        "runtime_armed": armed,
        "automatic_control_enabled": live_armed(cfg),
        "control_enabled": armed,
        "wiring_verified": armed and cfg.get("wiring_verified") is True,
        "fail_safe_verified": armed and cfg.get("fail_safe_verified") is True,
        "requested_enabled": cfg.get("requested_enabled") is True,
        "entity_id": cfg.get("entity_id") or None,
        "ieee": cfg.get("ieee") or None,
        "state": (
            "SAFE_STOP_PENDING" if pending
            else "COMMISSIONED" if armed
            else "DISABLED" if cfg.get("disabled_at")
            else "AWAITING_PHYSICAL_COMMISSIONING"
        ),
        "pending_safe_stop": pending,
        "last_decision": state.get("reason"),
        "start_soc_percent": cfg.get("start_soc_percent"),
        "stop_soc_percent": cfg.get("stop_soc_percent"),
        "max_run_minutes": _clamp_max_run_minutes(cfg.get("max_run_minutes")),
        "manual_start_requested": cfg.get("manual_start_requested") is True,
        "manual_active": state.get("manual_active") is True,
        "zigbee_switched": state.get("zigbee_switched") is True,
        "register_200_written": False,
    }


def _valid_thresholds(start: Any, stop: Any) -> bool:
    for value in (start, stop):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if not math.isfinite(float(value)):
            return False
    return 5 <= float(start) <= 90 and 10 <= float(stop) <= 100 and float(stop) - float(start) >= 5


def _settings_from(payload: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    settings = payload.get("soc_settings") if isinstance(payload.get("soc_settings"), dict) else payload
    out = {}
    for key in (
        "start_soc_percent", "stop_soc_percent", "confirmation_seconds",
        "min_run_minutes", "min_stop_minutes",
    ):
        out[key] = settings.get(key, current.get(key))
    if not _valid_thresholds(out["start_soc_percent"], out["stop_soc_percent"]):
        raise GeneratorSocError("THRESHOLDS_INVALID")
    for key, low, high in (
        ("confirmation_seconds", 30, 600),
        ("min_run_minutes", 10, 240),
        ("min_stop_minutes", 5, 240),
    ):
        value = out[key]
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise GeneratorSocError("TIMING_INVALID")
    manual = payload.get("manual_control") if isinstance(payload.get("manual_control"), dict) else {}
    out["max_run_minutes"] = _clamp_max_run_minutes(
        payload.get("max_run_minutes", manual.get("max_run_minutes", settings.get("max_run_minutes", current.get("max_run_minutes")))),
        _clamp_max_run_minutes(current.get("max_run_minutes")),
    )
    out["requested_enabled"] = settings.get("requested_enabled", current.get("requested_enabled")) is True
    return out


def _check_expiry(value: Any) -> None:
    expiry = _stamp(value)
    if expiry is None or _now() >= expiry:
        raise GeneratorSocError("COMMAND_EXPIRED")


def _switch_output(entity_id: str, desired: bool, switch: Callable[[str, bool], Any] | None = None) -> None:
    if entity_id != ASSIGNED_ENTITY:
        raise GeneratorSocError("DRY_CONTACT_NOT_ASSIGNED")
    if switch is None:
        from zigbee_manager import call_binary_power_output_service

        call_binary_power_output_service(entity_id=entity_id, desired_on=desired)
    else:
        switch(entity_id, desired)


def _finish_safe_stop(
    path: Path,
    *,
    switch: Callable[[str, bool], Any] | None = None,
    switch_reader: Callable[[str], bool | None] | None = None,
) -> tuple[bool, bool]:
    """Open the assigned contact. Keep a persistent retry until it is off."""
    cfg = load_config(path)
    if cfg.get("pending_safe_stop") is not True:
        return True, False
    reader = switch_reader or _switch_state
    switched = False
    try:
        state = reader(ASSIGNED_ENTITY)
        if state is not False:
            _switch_output(ASSIGNED_ENTITY, False, switch)
            switched = True
            state = reader(ASSIGNED_ENTITY)
    except Exception as exc:
        logging.warning("00011 generator safe stop: %s", type(exc).__name__)
        state = None
    now = _now().isoformat()
    runtime = _read_json(STATE_PATH)
    if switched and runtime.get("safe_stop_recorded") is not True:
        runtime["last_stop_at"] = now
        runtime["safe_stop_recorded"] = True
    runtime["manual_active"] = False
    runtime.pop("manual_started_at", None)
    runtime["below_since"] = None
    runtime["above_since"] = None
    runtime["updated_at"] = now
    runtime["zigbee_switched"] = switched
    if state is False:
        cfg["pending_safe_stop"] = False
        runtime["reason"] = "CONTROL_DISABLED"
        runtime["action"] = "stop" if switched else "hold"
        runtime.pop("safe_stop_recorded", None)
    else:
        cfg["pending_safe_stop"] = True
        runtime["reason"] = "SAFE_STOP_PENDING"
        runtime["action"] = "stop"
    _write_json(path, cfg)
    _write_json(STATE_PATH, runtime)
    return state is False, switched


def _disable(
    path: Path,
    *,
    switch: Callable[[str, bool], Any] | None = None,
    switch_reader: Callable[[str], bool | None] | None = None,
) -> tuple[bool, bool]:
    cfg = load_config(path)
    retired = list(cfg.get("retired_commissioning_ids") or [])
    cid = _str(cfg.get("commissioning_id"))
    if cid and cid not in retired:
        retired.append(cid)
    for key in (
        "runtime_armed", "automatic_control_enabled", "control_enabled",
        "wiring_verified", "fail_safe_verified",
        "manual_start_requested", "manual_stop_requested",
    ):
        cfg[key] = False
    cfg.pop("commissioning_id", None)
    cfg.pop("commissioning_protocol", None)
    cfg.pop("commissioned_agent_version", None)
    cfg["retired_commissioning_ids"] = retired[-20:]
    cfg["disabled_at"] = _now().isoformat()
    cfg["pending_safe_stop"] = True
    cfg["manual_requests_seen"] = []
    # Persist disarming before touching hardware so a restart cannot restart it.
    _write_json(path, cfg)
    return _finish_safe_stop(path, switch=switch, switch_reader=switch_reader)


def _sync_commissioned(current: dict[str, Any], payload: dict[str, Any], path: Path) -> dict[str, Any]:
    saved = dict(current)
    saved.update(_settings_from(payload, current))
    saved["automatic_control_enabled"] = saved["requested_enabled"] is True
    request = payload.get("manual_request")
    if isinstance(request, dict):
        request_id = _str(request.get("id"))
        action = request.get("action")
        if not request_id or action not in ("start", "stop"):
            raise GeneratorSocError("MANUAL_REQUEST_INVALID")
        _check_expiry(request.get("expires_at"))
        seen = list(saved.get("manual_requests_seen") or [])
        if request_id not in seen:
            saved["manual_start_requested"] = action == "start"
            saved["manual_stop_requested"] = action == "stop"
            seen.append(request_id)
            saved["manual_requests_seen"] = seen[-20:]
    saved["saved_at"] = _now().isoformat()
    _write_json(path, saved)
    return saved


@_locked
def initialize_after_upgrade(path: Path | None = None) -> None:
    """Installation and upgrades leave control off until a new explicit enable."""
    target = path or CONFIG_PATH
    if not target.is_file():
        return
    stored = _read_json(target)
    cfg = load_config(target)
    version = _agent_version()
    if manual_live_armed(cfg):
        if cfg.get("commissioned_agent_version") == version:
            return
        _disable(target)
        return
    if not explicitly_commissioned(stored):
        changed = False
        for key in (
            "runtime_armed", "automatic_control_enabled", "control_enabled",
            "wiring_verified", "fail_safe_verified",
        ):
            if stored.get(key) is True:
                stored[key] = False
                changed = True
        if stored.get("commissioning_upgrade_version") != version:
            # Requests saved before this upgrade must never start the motor later.
            if not cfg.get("disabled_at"):
                stored["manual_start_requested"] = False
                stored["manual_stop_requested"] = False
            stored["commissioning_upgrade_version"] = version
            changed = True
        if changed:
            _write_json(target, stored)
            runtime = _read_json(STATE_PATH)
            if runtime:
                runtime["manual_active"] = False
                runtime.pop("manual_started_at", None)
                runtime["below_since"] = None
                runtime["above_since"] = None
                _write_json(STATE_PATH, runtime)


def _disarm_previous_version(
    path: Path,
    *,
    switch: Callable[[str, bool], Any] | None = None,
    switch_reader: Callable[[str], bool | None] | None = None,
) -> None:
    """Commands may arrive before the control loop initializes after an upgrade."""
    cfg = load_config(path)
    if manual_live_armed(cfg) and cfg.get("commissioned_agent_version") != _agent_version():
        _disable(path, switch=switch, switch_reader=switch_reader)


@_locked
def execute_generator_soc_commission(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
    submit_result: Callable[..., Any],
    config_path: Path | None = None,
    switch: Callable[[str, bool], Any] | None = None,
    switch_reader: Callable[[str], bool | None] | None = None,
) -> None:
    target = config_path or CONFIG_PATH
    switched = False
    try:
        if not identity_is_00011(identity):
            raise GeneratorSocError("IDENTITY_MISMATCH")
        _disarm_previous_version(target, switch=switch, switch_reader=switch_reader)
        payload = command_payload if isinstance(command_payload, dict) else {}
        if (
            payload.get("serial_number") != SERIAL
            or _str(payload.get("device_uuid")).lower() != DEVICE_UUID
            or _str(payload.get("site_id")).lower() != SITE_ID
        ):
            raise GeneratorSocError("IDENTITY_MISMATCH")
        action = payload.get("action")
        current = load_config(target)
        if action == "disable":
            cid = _str(current.get("commissioning_id"))
            expected = _str(payload.get("commissioning_id"))
            # A delayed disable for an older session must not affect a newer one.
            if cid and expected and cid != expected:
                raise GeneratorSocError("COMMISSIONING_MISMATCH")
            if manual_live_armed(current) or current.get("pending_safe_stop") is True:
                safe, switched = _disable(target, switch=switch, switch_reader=switch_reader)
            else:
                # Already disarmed. Clear requests without actuating an uncontrolled contact.
                current["manual_start_requested"] = False
                current["manual_stop_requested"] = False
                if expected:
                    retired = list(current.get("retired_commissioning_ids") or [])
                    if expected not in retired:
                        retired.append(expected)
                    current["retired_commissioning_ids"] = retired[-20:]
                _write_json(target, current)
                safe = True
            if not safe and load_config(target).get("pending_safe_stop") is True:
                raise GeneratorSocError("SAFE_STOP_PENDING")
            phase = "disabled"
        elif action == "enable":
            _check_expiry(payload.get("expires_at"))
            cid = _str(payload.get("commissioning_id"))
            if not cid:
                raise GeneratorSocError("COMMISSIONING_ID_MISSING")
            if cid in list(current.get("retired_commissioning_ids") or []):
                raise GeneratorSocError("COMMISSIONING_RETIRED")
            if (
                payload.get("confirmed") is not True
                or payload.get("wiring_verified") is not True
                or payload.get("fail_safe_verified") is not True
            ):
                raise GeneratorSocError("CONFIRMATION_REQUIRED")
            dry = payload.get("dry_contact") if isinstance(payload.get("dry_contact"), dict) else {}
            if not assigned_dry_contact_ok(dry) or dry.get("declared_dry_contact") is not True:
                raise GeneratorSocError("DRY_CONTACT_NOT_ASSIGNED")
            if current.get("pending_safe_stop") is True:
                raise GeneratorSocError("SAFE_STOP_PENDING")
            settings = _settings_from(payload, current)
            if manual_live_armed(current):
                if current.get("commissioning_id") != cid:
                    raise GeneratorSocError("ALREADY_COMMISSIONED")
            else:
                state = (switch_reader or _switch_state)(ASSIGNED_ENTITY)
                if state is not False:
                    raise GeneratorSocError(
                        "DRY_CONTACT_UNAVAILABLE" if state is None else "DRY_CONTACT_NOT_OFF"
                    )
                saved = dict(DEFAULT_CONFIG)
                saved.update(settings)
                saved.update(
                    {
                        "entity_id": ASSIGNED_ENTITY,
                        "ieee": ASSIGNED_IEEE,
                        "declared_dry_contact": True,
                        "wiring_verified": True,
                        "fail_safe_verified": True,
                        "runtime_armed": True,
                        "control_enabled": True,
                        "automatic_control_enabled": settings["requested_enabled"] is True,
                        "manual_start_requested": False,
                        "manual_stop_requested": False,
                        "manual_requests_seen": [],
                        "commissioning_protocol": COMMISSION_PROTOCOL,
                        "commissioning_id": cid,
                        "commissioned_agent_version": _agent_version(),
                        "retired_commissioning_ids": list(current.get("retired_commissioning_ids") or []),
                        "commissioning_upgrade_version": _agent_version(),
                        "saved_at": _now().isoformat(),
                        "source": COMMISSION_COMMAND,
                    }
                )
                runtime = _read_json(STATE_PATH)
                runtime.update(
                    {
                        "manual_active": False,
                        "below_since": None,
                        "above_since": None,
                        "reason": "COMMISSIONED",
                        "action": "hold",
                        "zigbee_switched": False,
                    }
                )
                runtime.pop("manual_started_at", None)
                _write_json(STATE_PATH, runtime)
                _write_json(target, saved)
            phase = "enabled"
        elif action == "sync":
            _check_expiry(payload.get("expires_at"))
            if (
                not manual_live_armed(current)
                or _str(payload.get("commissioning_id")) != _str(current.get("commissioning_id"))
            ):
                raise GeneratorSocError("COMMISSIONING_MISMATCH")
            dry = payload.get("dry_contact") if isinstance(payload.get("dry_contact"), dict) else {}
            if not assigned_dry_contact_ok(dry) or dry.get("declared_dry_contact") is not True:
                safe, switched = _disable(target, switch=switch, switch_reader=switch_reader)
                if not safe:
                    raise GeneratorSocError("SAFE_STOP_PENDING")
                phase = "disabled_switch_changed"
            else:
                _sync_commissioned(current, payload, target)
                phase = "synced"
        else:
            raise GeneratorSocError("ACTION_INVALID")
    except Exception as exc:
        reason = str(exc) if isinstance(exc, GeneratorSocError) else type(exc).__name__
        status = public_status(target) if identity_is_00011(identity) else {}
        submit_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                **status,
                "phase": "commissioning_rejected",
                "reason": reason,
                "zigbee_switched": switched,
                "generator_started": False,
                "register_200_written": False,
            },
            error_message=reason,
        )
        return
    submit_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result={
            **public_status(target),
            "phase": phase,
            "zigbee_switched": switched,
            "generator_started": False,
            "register_200_written": False,
        },
        error_message=None,
    )


@_locked
def execute_generator_soc_config(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
    submit_result: Callable[..., Any],
    config_path: Path | None = None,
) -> None:
    if not identity_is_00011(identity):
        submit_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "phase": "rejected",
                "reason": "IDENTITY_MISMATCH",
                "runtime_armed": False,
                "zigbee_switched": False,
                "generator_started": False,
                "register_200_written": False,
            },
            error_message="IDENTITY_MISMATCH",
        )
        return
    try:
        saved = save_disarmed_config(command_payload, path=config_path)
    except Exception as exc:
        submit_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "phase": "config_rejected",
                "runtime_armed": False,
                "zigbee_switched": False,
                "generator_started": False,
                "error_type": type(exc).__name__,
            },
            error_message="SOC konfigurace generatoru nebyla ulozena.",
        )
        return
    submit_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result={
            "phase": "saved_commissioned" if manual_live_armed(saved) else "saved_disarmed",
            "runtime_armed": manual_live_armed(saved),
            "automatic_control_enabled": live_armed(saved),
            "control_enabled": manual_live_armed(saved),
            "zigbee_switched": False,
            "generator_started": False,
            "register_200_written": False,
            "entity_id": saved.get("entity_id"),
            "ieee": saved.get("ieee"),
            "requested_enabled": saved.get("requested_enabled") is True,
            "max_run_minutes": saved.get("max_run_minutes"),
            "manual_start_requested": saved.get("manual_start_requested") is True,
        },
        error_message=None,
    )


def _read_soc() -> tuple[float | None, bool]:
    try:
        from device_config import load_cached_cloud_config
        from telemetrie_modulu import najdi_baterie_runtime
        from communication.pylontech_us5000 import read_pylontech_snapshot

        cloud = load_cached_cloud_config()
        runtime = najdi_baterie_runtime(cloud if isinstance(cloud, dict) else {})
        if not isinstance(runtime, dict):
            return None, False
        snapshot = read_pylontech_snapshot(runtime)
        entities = snapshot.get("entities") if isinstance(snapshot, dict) else None
        if not isinstance(entities, list):
            return None, False
        for item in entities:
            if isinstance(item, dict) and item.get("entity_key") == "baterie.soc":
                value = item.get("value")
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return float(value), item.get("quality") == "good"
    except Exception:
        return None, False
    return None, False


def _switch_state(entity_id: str) -> bool | None:
    if not entity_id:
        return None
    try:
        from zigbee_manager import get_entity_state

        state = get_entity_state(entity_id)
        raw = _str(state.get("state")).lower()
        if raw == "on":
            return True
        if raw == "off":
            return False
    except Exception:
        return None
    return None


@_locked
def run_once(
    *,
    identity: dict[str, Any] | None = None,
    soc_reader: Callable[[], tuple[float | None, bool]] | None = None,
    engine_reader: Callable[[], bool | None] | None = None,
    switch_reader: Callable[[str], bool | None] | None = None,
    switch: Callable[[str, bool], Any] | None = None,
    now: datetime | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    if identity is not None and not identity_is_00011(identity):
        return {"reason": "IDENTITY_MISMATCH", "actuate": False, "zigbee_switched": False}
    _disarm_previous_version(config_path or CONFIG_PATH, switch=switch, switch_reader=switch_reader)
    cfg = load_config(config_path)
    if cfg.get("pending_safe_stop") is True:
        safe, switched = _finish_safe_stop(
            config_path or CONFIG_PATH, switch=switch, switch_reader=switch_reader
        )
        return {
            "action": "stop" if switched else "hold",
            "reason": "CONTROL_DISABLED" if safe else "SAFE_STOP_PENDING",
            "actuate": switched,
            "target_state": "off" if switched else None,
            "runtime_armed": False,
            "zigbee_switched": switched,
            "generator_started": False,
            "register_200_written": False,
            "modbus_start": False,
        }
    runtime = _read_json(STATE_PATH)
    soc, fresh = (soc_reader or _read_soc)()
    engine = (engine_reader or last_engine_running)()
    entity_id = _str(cfg.get("entity_id")).lower()
    switch_on = (switch_reader or _switch_state)(entity_id) if entity_id else None
    decision = decide(
        config=cfg,
        soc_percent=soc,
        soc_fresh=fresh,
        engine_running=engine,
        switch_on=switch_on,
        now=now or _now(),
        runtime=runtime,
    )
    applied = apply_decision(decision, config=cfg, switch=switch)
    stored = dict(runtime)
    stored.update(
        {
            "reason": applied.get("reason"),
            "action": applied.get("action"),
            "updated_at": (now or _now()).isoformat(),
            "below_since": applied.get("below_since", runtime.get("below_since")),
            "above_since": applied.get("above_since", runtime.get("above_since")),
        }
    )
    stored["zigbee_switched"] = applied.get("zigbee_switched") is True
    if applied.get("manual_adopted") is True:
        stored["manual_active"] = True
        stored["manual_started_at"] = stored["updated_at"]
        cfg["manual_start_requested"] = False
        _write_json(config_path or CONFIG_PATH, cfg)
    if applied.get("zigbee_switched") is True and applied.get("target_state") == "on":
        stored["last_start_at"] = stored["updated_at"]
        if applied.get("reason") == "MANUAL_START":
            stored["manual_active"] = True
            stored["manual_started_at"] = stored["updated_at"]
            cfg["manual_start_requested"] = False
            _write_json(config_path or CONFIG_PATH, cfg)
    if applied.get("zigbee_switched") is True and applied.get("target_state") == "off":
        stored["last_stop_at"] = stored["updated_at"]
        stored["manual_active"] = False
        stored.pop("manual_started_at", None)
        if cfg.get("manual_start_requested") is True or cfg.get("manual_stop_requested") is True:
            cfg["manual_start_requested"] = False
            cfg["manual_stop_requested"] = False
            _write_json(config_path or CONFIG_PATH, cfg)
    elif applied.get("reason") == "MANUAL_IDLE":
        stored["manual_active"] = False
        cfg["manual_stop_requested"] = False
        cfg["manual_start_requested"] = False
        _write_json(config_path or CONFIG_PATH, cfg)
    _write_json(STATE_PATH, stored)
    return applied


def run_forever() -> None:
    from device_config import load_device_identity

    initialized = False
    while True:
        try:
            identity = load_device_identity()
            if identity_is_00011(identity):
                if not initialized:
                    initialize_after_upgrade()
                    initialized = True
                run_once(identity=identity)
        except Exception as exc:
            logging.warning("00011 generator SOC loop: %s", type(exc).__name__)
        time.sleep(LOOP_SECONDS)
