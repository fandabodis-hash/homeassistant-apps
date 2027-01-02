"""00011-only space-heating runtime. Other units never enter.

Identity is F800711-TNG-00011 only. This loop reads the 00011 mapping and
00011 heating settings from the cached cloud config. Three blocks stay
separate: top circuit, AKU, and TUV. TUV settings are stored and stay
inactive until asked. Heating is off by default, so installation and
upgrade do not start live heating.
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

SERIAL = "F800711-TNG-00011"
DEVICE_UUID = "1a882c71-aaf3-4f50-95fc-22cb6962af88"
SITE_ID = "1ebc9f57-15e3-42e6-a418-cfdf6fd598e2"
SETTINGS_KEY = "f57_00011_heating_settings_v1"
MAPPING_KEY = "f57_00011_universal_mapping_v1"
STATUS_KEY = "heating_runtime_00011"
CAPABILITY = "heating_runtime_00011"
CYCLE_SECONDS = 12.0
HOUSE_HYSTERESIS_C = 0.2
MIN_OFF_SECONDS = 180.0
FLOOR_HARD_STOP_C = 48.0
FLOOR_TARGET_MIN_C = 20.0
FLOOR_TARGET_MAX_C = 45.0
SERVO_STROKE_SECONDS = 120.0
SERVO_CALIBRATION_SECONDS = 150.0
AKU_TARGET_MIN_C = 5.0
AKU_TARGET_MAX_C = 50.0
CURVE_POINTS = tuple(range(-20, 21, 5))
LEVELS = ("frost", "setback", "comfort", "boost")
GROUPS = ("workdays", "weekend")
ZONE = ZoneInfo("Europe/Prague")
STATE_PATH = Path(
    os.getenv("IQF_HEATING_00011_STATE_PATH", "/config/heating_runtime_00011_state.json")
)
VALVE_DIR = Path(os.getenv("IQF_HEATING_00011_VALVE_DIR", "/config"))

_LOCK = threading.Lock()
_STATUS: dict[str, Any] = {}
_MIXER_THREAD: threading.Thread | None = None
_MIXER_LOCK = threading.Lock()
_MIXER_ACTIVE = False
_MIXER_PUMP_OFF_SINCE: float | None = None


def _str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def identity_is_00011(identity: dict[str, Any] | None) -> bool:
    if not isinstance(identity, dict):
        return False
    uuid = _str(identity.get("device_uuid")).lower()
    site = _str(identity.get("site_id")).lower()
    serial = _str(identity.get("serial_number") or identity.get("device_serial_number"))
    if uuid != DEVICE_UUID or site != SITE_ID:
        return False
    if serial and serial != SERIAL:
        return False
    return True


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _finite(value: Any, low: float, high: float) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < low or number > high:
        return None
    return number


def _empty_week() -> dict[str, list]:
    return {group: [] for group in GROUPS}


def default_settings() -> dict[str, Any]:
    return {
        "schema": 2,
        "heating_enabled": False,
        "pump_mode": None,
        "thermostat_mode": None,
        "levels_c": {level: None for level in LEVELS},
        "season_mode": None,
        "outdoor_threshold_c": None,
        "week": _empty_week(),
        "aku_mode": "constant",
        "aku_constant_target_c": None,
        "aku_curve": {str(point): None for point in CURVE_POINTS},
        "aku_hysteresis_c": 1.0,
        "floor_max_c": None,
        "house_target_c": 21.5,
        "house_hysteresis_c": HOUSE_HYSTERESIS_C,
        "dhw_enabled": False,
        "dhw_mode": "off",
        "dhw_target_c": None,
        "dhw_setback_c": None,
        "dhw_hysteresis_c": None,
        "dhw_week": _empty_week(),
        "outdoor_cache_c": None,
        "outdoor_cache_utc": None,
    }


def _week(raw: Any) -> dict[str, list]:
    week = _empty_week()
    source = raw if isinstance(raw, dict) else {}
    for group in GROUPS:
        rows = source.get(group)
        if not isinstance(rows, list):
            continue
        cleaned = []
        for row in rows[:5]:
            if not isinstance(row, dict):
                continue
            at = _str(row.get("at"))
            temperature = _finite(row.get("temperature_c", row.get("target_c")), -50.0, 80.0)
            if at and temperature is not None:
                cleaned.append({"at": at, "temperature_c": temperature})
        week[group] = cleaned
    return week


def normalize_settings(raw: Any) -> dict[str, Any]:
    base = default_settings()
    if not isinstance(raw, dict):
        return base
    mode = raw.get("aku_mode")
    if mode in ("constant", "static"):
        base["aku_mode"] = "constant"
    elif mode in ("equitherm", "curve"):
        base["aku_mode"] = "equitherm"
    if raw.get("heating_enabled") is True:
        base["heating_enabled"] = True
    pump = _str(raw.get("pump_mode"))
    if pump in ("manual", "auto", "off"):
        base["pump_mode"] = pump
    thermostat = _str(raw.get("thermostat_mode"))
    if thermostat in (*LEVELS, "schedule"):
        base["thermostat_mode"] = thermostat
    season = _str(raw.get("season_mode"))
    if season in ("auto", "winter", "summer"):
        base["season_mode"] = season
    dhw_mode = _str(raw.get("dhw_mode"))
    if dhw_mode in ("off", "comfort", "setback", "schedule"):
        base["dhw_mode"] = dhw_mode
    levels_in = raw.get("levels_c") if isinstance(raw.get("levels_c"), dict) else {}
    levels = {}
    for level in LEVELS:
        levels[level] = _finite(levels_in.get(level), 5.0, 35.0)
    house = _finite(raw.get("house_target_c"), 10.0, 30.0)
    if house is not None:
        base["house_target_c"] = house
        if levels["comfort"] is None:
            levels["comfort"] = house
    base["levels_c"] = levels
    if base["thermostat_mode"] is None and levels["comfort"] is not None:
        base["thermostat_mode"] = "comfort"
    if base["pump_mode"] is None and base["heating_enabled"]:
        base["pump_mode"] = "auto"
    threshold = _finite(raw.get("outdoor_threshold_c"), 5.0, 30.0)
    if threshold is not None:
        base["outdoor_threshold_c"] = threshold
    base["week"] = _week(raw.get("week"))
    base["dhw_week"] = _week(raw.get("dhw_week"))
    constant = raw.get("aku_constant_target_c")
    if constant is None:
        constant = raw.get("aku_static_c")
    if constant is not None:
        value = _finite(constant, AKU_TARGET_MIN_C, AKU_TARGET_MAX_C)
        if value is not None:
            base["aku_constant_target_c"] = value
    curve_in = raw.get("aku_curve") if isinstance(raw.get("aku_curve"), dict) else {}
    curve = {}
    for point in CURVE_POINTS:
        item = curve_in.get(str(point))
        curve[str(point)] = (
            None if item is None else _finite(item, AKU_TARGET_MIN_C, AKU_TARGET_MAX_C)
        )
    base["aku_curve"] = curve
    hyst = _finite(raw.get("aku_hysteresis_c"), 1.0, 10.0)
    if hyst is not None:
        base["aku_hysteresis_c"] = hyst
    floor = raw.get("floor_max_c")
    if floor is not None:
        value = _finite(floor, FLOOR_TARGET_MIN_C, FLOOR_TARGET_MAX_C)
        if value is not None:
            base["floor_max_c"] = value
    house_hyst = _finite(raw.get("house_hysteresis_c"), 0.1, 1.0)
    if house_hyst is not None:
        base["house_hysteresis_c"] = house_hyst
    # TUV stays stored and inactive until asked. A stored target is kept.
    base["dhw_enabled"] = False
    for key, low, high in (
        ("dhw_target_c", 20.0, 60.0),
        ("dhw_setback_c", 20.0, 60.0),
        ("dhw_hysteresis_c", 1.0, 10.0),
    ):
        value = _finite(raw.get(key), low, high)
        if value is not None:
            base[key] = value
    outdoor = _finite(raw.get("outdoor_cache_c"), -60.0, 60.0)
    if outdoor is not None and isinstance(raw.get("outdoor_cache_utc"), str):
        base["outdoor_cache_c"] = outdoor
        base["outdoor_cache_utc"] = raw.get("outdoor_cache_utc")
    return base


def interpolate_aku_curve(curve: dict[str, Any], outdoor_c: float) -> float | None:
    x = min(20.0, max(-20.0, float(outdoor_c)))
    low = max(point for point in CURVE_POINTS if point <= x)
    high = min(point for point in CURVE_POINTS if point >= x)
    y0 = _finite(curve.get(str(low)), AKU_TARGET_MIN_C, AKU_TARGET_MAX_C)
    y1 = _finite(curve.get(str(high)), AKU_TARGET_MIN_C, AKU_TARGET_MAX_C)
    if y0 is None or y1 is None:
        return None
    if low == high:
        return float(y0)
    return round(y0 + (y1 - y0) * (x - low) / (high - low), 1)


def aku_target(settings: dict[str, Any], outdoor_c: float | None) -> tuple[float | None, str | None]:
    if settings.get("aku_mode") == "equitherm":
        if outdoor_c is None:
            fallback = _finite(settings.get("aku_constant_target_c"), AKU_TARGET_MIN_C, AKU_TARGET_MAX_C)
            if fallback is not None:
                return fallback, "static_fallback"
            return None, "outdoor_unavailable"
        target = interpolate_aku_curve(settings.get("aku_curve") or {}, outdoor_c)
        if target is None:
            return None, "curve_incomplete"
        return target, None
    target = _finite(settings.get("aku_constant_target_c"), AKU_TARGET_MIN_C, AKU_TARGET_MAX_C)
    if target is None:
        return None, "aku_target_missing"
    return target, None


def season_allows(settings: dict[str, Any], outdoor_c: float | None) -> bool | None:
    mode = settings.get("season_mode")
    if mode == "summer":
        return False
    if mode == "winter":
        return True
    if mode == "auto":
        threshold = _finite(settings.get("outdoor_threshold_c"), 5.0, 30.0)
        if outdoor_c is not None and threshold is not None:
            return outdoor_c < threshold
        return None
    return None


def decide_aku(
    aku_c: float | None,
    target_c: float | None,
    hysteresis_c: float,
    observed: str | None,
    season_ok: bool | None,
) -> tuple[str | None, str]:
    if season_ok is False:
        return "off", "season_block"
    if season_ok is not True:
        return None, "season_unknown"
    if target_c is None or aku_c is None:
        return "off", "input_unavailable_fail_safe"
    start = target_c - float(hysteresis_c)
    if aku_c >= target_c:
        return "off", "target_reached"
    if aku_c <= start:
        return "on", "at_or_below_start"
    if observed in ("on", "off"):
        return observed, "deadband_keep_confirmed_pair"
    return None, "deadband_without_confirmed_previous_state"


def _minutes(value: str) -> int | None:
    if len(value) != 5 or value[2] != ":":
        return None
    try:
        hour = int(value[:2])
        minute = int(value[3:])
    except ValueError:
        return None
    if not (0 <= hour < 24 and 0 <= minute < 60):
        return None
    return hour * 60 + minute


def scheduled_target(week: dict[str, Any], now: datetime) -> float | None:
    local = now.astimezone(ZONE)
    group = "workdays" if local.weekday() < 5 else "weekend"
    rows = week.get(group) if isinstance(week, dict) else None
    if not isinstance(rows, list) or not rows:
        return None
    parsed = []
    for row in rows:
        if not isinstance(row, dict):
            return None
        at = _minutes(_str(row.get("at")))
        temperature = _finite(row.get("temperature_c"), 5.0, 35.0)
        if at is None or temperature is None:
            return None
        parsed.append((at, temperature))
    if any(a[0] >= b[0] for a, b in zip(parsed, parsed[1:])):
        return None
    minute = local.hour * 60 + local.minute
    current = [temperature for at, temperature in parsed if at <= minute]
    if current:
        return current[-1]
    yesterday = local.date() - timedelta(days=1)
    previous_group = "workdays" if yesterday.weekday() < 5 else "weekend"
    previous_rows = week.get(previous_group) if isinstance(week, dict) else None
    if not isinstance(previous_rows, list) or not previous_rows:
        return parsed[-1][1]
    last = previous_rows[-1]
    return _finite(last.get("temperature_c") if isinstance(last, dict) else None, 5.0, 35.0)


def decide_pump(
    settings: dict[str, Any],
    *,
    now: datetime,
    room_c: float | None,
    outdoor_c: float | None,
    pump_on: bool | None,
) -> tuple[str | None, str, float | None]:
    mode = settings.get("pump_mode")
    if mode == "off":
        return "off", "manual_off", None
    if mode == "manual":
        return "on", "manual_on", None
    if mode != "auto":
        return "off", "invalid_pump_mode", None
    season = settings.get("season_mode")
    if season == "summer":
        return "off", "summer_auto_block", None
    if season == "auto":
        threshold = _finite(settings.get("outdoor_threshold_c"), 5.0, 30.0)
        if outdoor_c is None or threshold is None:
            return "off", "outdoor_temperature_unavailable", None
        if outdoor_c >= threshold:
            return "off", "outdoor_threshold_auto_block", None
    elif season != "winter":
        return "off", "season_unknown", None
    level = settings.get("thermostat_mode")
    levels = settings.get("levels_c") if isinstance(settings.get("levels_c"), dict) else {}
    target = None
    if level == "schedule":
        target = scheduled_target(settings.get("week") or {}, now)
        if target is None:
            return "off", "invalid_auto_configuration_or_measurement", None
    elif level in LEVELS:
        values = {name: _finite(levels.get(name), 5.0, 35.0) for name in LEVELS}
        if any(value is None for value in values.values()):
            return "off", "invalid_auto_configuration_or_measurement", None
        if not (values["frost"] <= values["setback"] <= values["comfort"] <= values["boost"]):
            return "off", "invalid_auto_configuration_or_measurement", None
        target = values[level]
    else:
        return "off", "invalid_auto_configuration_or_measurement", None
    if room_c is None:
        return "off", "room_temperature_unavailable", target
    hyst = _finite(settings.get("house_hysteresis_c"), 0.1, 1.0) or HOUSE_HYSTERESIS_C
    if room_c <= target - hyst:
        return "on", "below_target_minus_hysteresis", target
    if room_c >= target:
        return "off", "target_reached", target
    if pump_on is True:
        return "on", "inside_hysteresis_keep_confirmed_state", target
    if pump_on is False:
        return "off", "inside_hysteresis_keep_confirmed_state", target
    return None, "relay_readback_unknown", target


def _binding_entity(bindings: dict[str, Any], slot: str) -> str:
    item = bindings.get(slot)
    if isinstance(item, dict):
        return _str(item.get("entity_id") or item.get("id"))
    if isinstance(item, str):
        return item.strip()
    return ""


def extract_mapping(configuration: dict[str, Any] | None) -> dict[str, Any]:
    cfg = configuration if isinstance(configuration, dict) else {}
    bindings = cfg.get("schema_entity_bindings_v1")
    bindings = bindings if isinstance(bindings, dict) else {}
    universal = cfg.get(MAPPING_KEY) if isinstance(cfg.get(MAPPING_KEY), dict) else {}

    def assigned(field: str, slot: str) -> str:
        stored = universal.get(field)
        if isinstance(stored, dict):
            value = _str(stored.get("entity_id") or stored.get("id"))
            if value:
                return value
        if isinstance(stored, str) and stored.strip():
            return stored.strip()
        return _binding_entity(bindings, slot)

    return {
        "three_way_valve": universal.get("three_way_valve") is True,
        "servo_open": assigned("servo_open", "hp-servo-open"),
        "servo_close": assigned("servo_close", "hp-servo-close"),
        "heating_temperature": assigned("heating_temperature", "heating-circuit-temperature"),
        "aku_temperature": _binding_entity(bindings, "aku-temperature"),
        "indoor_temperature": _binding_entity(bindings, "indoor-temperature"),
        "boiler_temperature": _binding_entity(bindings, "boiler-temperature"),
        "heating_switch": _binding_entity(bindings, "hp-heating-switch"),
        "dhw_switch": _binding_entity(bindings, "hp-dhw-switch"),
        "pump_switch": _binding_entity(bindings, "heating-circulation-pump-state"),
    }


def heat_pump_configuration(cloud: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(cloud, dict):
        return {}
    modules = cloud.get("module_runtime_configurations")
    if not isinstance(modules, list):
        return {}
    for module in modules:
        if isinstance(module, dict) and module.get("module_key") == "heat_pump":
            cfg = module.get("configuration")
            return cfg if isinstance(cfg, dict) else {}
    return {}


def _read_state(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_state(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=True, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _entity_number(read: Callable[[str], Any], entity_id: str, low: float, high: float) -> float | None:
    if not entity_id:
        return None
    try:
        obj = read(entity_id)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    state = obj.get("state")
    if str(state).strip().lower() in ("unavailable", "unknown", "", "none"):
        return None
    return _finite(state, low, high)


def _entity_switch(read: Callable[[str], Any], entity_id: str) -> str | None:
    if not entity_id:
        return None
    try:
        obj = read(entity_id)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    state = str(obj.get("state") or "").strip().lower()
    if state in ("on", "off"):
        return state
    return None


def _outdoor(
    settings: dict[str, Any],
    read: Callable[[str], Any] | None,
    now: datetime | None = None,
) -> float | None:
    if read is not None:
        for entity in ("weather.home", "weather.forecast_home", "sensor.outdoor_temperature"):
            try:
                obj = read(entity)
            except Exception:
                obj = None
            if isinstance(obj, dict):
                if str(entity).startswith("weather."):
                    attrs = obj.get("attributes") if isinstance(obj.get("attributes"), dict) else {}
                    value = _finite(attrs.get("temperature"), -60.0, 60.0)
                else:
                    value = _finite(obj.get("state"), -60.0, 60.0)
                if value is not None:
                    return value
    cached = _finite(settings.get("outdoor_cache_c"), -60.0, 60.0)
    stamp = settings.get("outdoor_cache_utc")
    if cached is None or not isinstance(stamp, str):
        return None
    try:
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        return None
    age = ((now or _now()) - when.astimezone(timezone.utc)).total_seconds()
    if age < -30 or age > 35 * 60:
        return None
    return cached


def public_status() -> dict[str, Any]:
    with _LOCK:
        return dict(_STATUS)


def _publish(status: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        _STATUS.clear()
        _STATUS.update(status)
    return status


def attach_capability(communication_state: dict[str, Any], config: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(communication_state, dict):
        communication_state = {}
    if not identity_is_00011(config):
        return communication_state
    capabilities = communication_state.get("agent_capabilities")
    capabilities = dict(capabilities) if isinstance(capabilities, dict) else {}
    capabilities[CAPABILITY] = True
    communication_state["agent_capabilities"] = capabilities
    communication_state[STATUS_KEY] = public_status()
    return communication_state


def _command_switch(switch: Callable[..., Any] | None, entity_id: str, desired: str, commands: list[dict[str, str]]) -> None:
    if switch is None or not entity_id or desired not in ("on", "off"):
        return
    switch(entity_id=entity_id, desired_on=(desired == "on"))
    commands.append({"entity_id": entity_id, "target_state": desired})


def _valve_paths():
    from three_point_mixing_valve import MixingValvePaths

    base = VALVE_DIR
    return MixingValvePaths(
        config=base / "heating_00011_mixing_config.json",
        status=base / "heating_00011_mixing_status.json",
        last_pulse=base / "heating_00011_mixing_last_pulse.json",
        position=base / "heating_00011_mixing_position.json",
        calibration=base / "heating_00011_mixing_calibration.json",
    )


def _arm_valve(mapping: dict[str, Any], floor_max_c: float) -> Any:
    from three_point_mixing_valve import MixingValve, profile_from_bindings

    profile = profile_from_bindings(
        device_uuid=DEVICE_UUID,
        serial=SERIAL,
        ieee="",
        registry="",
        bindings={
            "servo_open": mapping["servo_open"],
            "servo_close": mapping["servo_close"],
            "supply_temperature": mapping["heating_temperature"],
            "circuit_pump": mapping["pump_switch"],
        },
        default_target_c=float(floor_max_c),
        stroke_seconds=SERVO_STROKE_SECONDS,
        calibration_seconds=SERVO_CALIBRATION_SECONDS,
        thread_name="00011-local-servo-off-guard",
    )
    valve = MixingValve(profile=profile, paths=_valve_paths())
    config = valve._canonical_armed_config(target_c=float(floor_max_c))
    config["setpoint_accepted"] = True
    config["setpoint_source"] = "local_saved"
    config["temperature_mode"] = "constant"
    if not valve.paths.config.exists():
        valve._atomic(valve.paths.config, config)
    else:
        current = valve._load(valve.paths.config)
        if isinstance(current, dict):
            current["target_c"] = float(floor_max_c)
            current["setpoint_accepted"] = True
            current["setpoint_source"] = "local_saved"
            current["temperature_mode"] = "constant"
            valve._atomic(valve.paths.config, current)
    return valve


def _valve_mapping_ready(mapping: dict[str, Any]) -> bool:
    if not mapping.get("three_way_valve"):
        return False
    return all(mapping.get(name) for name in ("servo_open", "servo_close", "heating_temperature", "pump_switch"))


def read_valve_telemetry(mapping: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read 00011 mixer files. Never switches relays."""
    from three_point_mixing_valve import MixingValve, MixingValveProfile

    mapping = mapping if isinstance(mapping, dict) else {}
    blank = {
        "position_percent": None,
        "position_calibrated": False,
        "position_unknown": True,
        "position_source": "unknown",
        "motion": "hold",
        "stroke_seconds": SERVO_STROKE_SECONDS,
        "calibration_seconds": SERVO_CALIBRATION_SECONDS,
        "calibration_active": False,
        "calibration_mode": None,
        "calibration_phase": None,
        "calibration_remaining_s": None,
        "last_calibrated_utc": None,
    }
    if not _valve_mapping_ready(mapping) and not (_valve_paths().position.exists() or _valve_paths().calibration.exists()):
        return blank
    try:
        profile = MixingValveProfile(
            device_uuid=DEVICE_UUID,
            serial=SERIAL,
            stroke_seconds=SERVO_STROKE_SECONDS,
            calibration_seconds=SERVO_CALIBRATION_SECONDS,
        )
        valve = MixingValve(profile=profile, paths=_valve_paths())
        tele = valve.position_store().telemetry()
        status = valve._load(valve.paths.status)
        out = dict(blank)
        out.update({key: tele.get(key) for key in blank if key in tele})
        out["stroke_seconds"] = SERVO_STROKE_SECONDS
        out["calibration_seconds"] = SERVO_CALIBRATION_SECONDS
        if isinstance(status, dict):
            out["status"] = status.get("status")
            out["reason"] = status.get("reason")
            out["action"] = status.get("action")
        return out
    except Exception:
        return blank


def _attach_heating_schema(status: dict[str, Any], settings: dict[str, Any], mapping: dict[str, Any]) -> None:
    status["aku_hysteresis_c"] = settings.get("aku_hysteresis_c")
    status["dhw_hysteresis_c"] = settings.get("dhw_hysteresis_c")
    status["house_hysteresis_c"] = settings.get("house_hysteresis_c")
    status["floor_requested_c"] = settings.get("floor_max_c")
    status["aku_requested_c"] = settings.get("aku_constant_target_c")
    outdoor = settings.get("outdoor_cache_c")
    target, _reason = aku_target(settings, outdoor if isinstance(outdoor, (int, float)) else None)
    if target is not None:
        status["aku_requested_c"] = target
    status["valve"] = read_valve_telemetry(mapping)


def mixer_tick(
    *,
    identity: dict[str, Any] | None,
    cloud: dict[str, Any] | None,
    read: Callable[[str], Any] | None = None,
    switch: Callable[..., Any] | None = None,
    registry: Callable[[str], Any] | None = None,
    devices: Callable[[], Any] | None = None,
    wait: Callable[[float], Any] | None = None,
    sleep: Callable[[float], Any] | None = None,
) -> dict[str, Any]:
    """One 00013-style mixer iteration for 00011. Heating off never moves servos."""
    global _MIXER_ACTIVE, _MIXER_PUMP_OFF_SINCE
    from three_point_mixing_valve import LocalSafetyStop

    wait = wait or time.sleep
    sleep = sleep or time.sleep
    result: dict[str, Any] = {
        "serial": SERIAL,
        "heating_enabled": False,
        "actuated": False,
        "reason": "not_00011",
    }
    if not identity_is_00011(identity):
        return result
    configuration = heat_pump_configuration(cloud)
    settings = normalize_settings(configuration.get(SETTINGS_KEY))
    mapping = extract_mapping(configuration)
    result["heating_enabled"] = settings["heating_enabled"] is True
    result["valve"] = read_valve_telemetry(mapping)
    result["floor_requested_c"] = settings.get("floor_max_c")
    if not settings["heating_enabled"]:
        result["reason"] = "heating_disabled"
        _MIXER_ACTIVE = False
        return result
    if not _valve_mapping_ready(mapping):
        result["reason"] = "valve_mapping_incomplete"
        return result
    floor_max = settings.get("floor_max_c")
    if floor_max is None:
        result["reason"] = "floor_max_missing"
        return result
    if read is None or registry is None or devices is None or switch is None:
        result["reason"] = "ha_bridge_unavailable"
        return result

    valve = _arm_valve(mapping, float(floor_max))
    ident = {"device_uuid": DEVICE_UUID, "serial_number": SERIAL}
    store = valve.position_store()
    cal = store.read_calibration()
    pause_s = valve.pause_seconds_runtime()
    if cal.get("active") and not valve.is_armed(ident):
        store.abort_calibration("not_armed_abort_calibration")
        result["reason"] = "not_armed_abort_calibration"
        result["valve"] = read_valve_telemetry(mapping)
        return result
    if not valve.is_armed(ident):
        result["reason"] = "not_armed"
        return result

    if cal.get("active"):
        phase = str(cal.get("phase") or "")
        grace = store.start_grace_remaining_s()
        if phase in ("requested", "") and grace is not None and grace <= 0:
            store.abort_calibration("calibration_expired_not_started")
            try:
                valve._force_both_off(read, switch)
            except LocalSafetyStop:
                pass
            result["reason"] = "calibration_expired_not_started"
            result["actuated"] = True
            result["valve"] = read_valve_telemetry(mapping)
            return result
        try:
            with valve.lock:
                detail = valve._run_calibration_close(
                    read=read,
                    registry=registry,
                    devices=devices,
                    switch=switch,
                    wait=wait,
                )
            snap = valve._force_both_off(read, switch)
            valve._lock_recovery_reset()
            resume = {
                **detail,
                **snap,
                "reason": "post_calibrate_regulate",
                "regulation_state": "regulating",
                "motion": snap.get("motion") or "hold",
            }
            valve._status("local_running", **resume)
            result["reason"] = "calibration_close"
            result["actuated"] = True
            result["calibration_seconds"] = SERVO_CALIBRATION_SECONDS
        except LocalSafetyStop as exc:
            try:
                snap = valve._force_both_off(read, switch)
                off_ok = True
            except LocalSafetyStop:
                snap = valve._relay_snapshot(read)
                off_ok = False
            valve._status("locked", reason="calibrate_" + str(exc), off_commands_ok=off_ok, **snap)
            result["reason"] = "calibrate_" + str(exc)
            result["actuated"] = True
        result["valve"] = read_valve_telemetry(mapping)
        return result

    state = valve._load(valve.paths.status)
    if state.get("status") == "locked":
        valve._handle_locked_recovery(
            state=state,
            read=read,
            registry=registry,
            devices=devices,
            switch=switch,
            store=store,
            sleep=sleep,
            pause_s=pause_s,
        )
        result["reason"] = "lock_recovery"
        result["actuated"] = True
        result["valve"] = read_valve_telemetry(mapping)
        return result

    if not _MIXER_ACTIVE:
        snap = valve._relay_snapshot(read)
        valve._status(
            "local_running",
            reason="regulation_loop_active",
            regulation_state="regulating",
            **store.telemetry(),
            **snap,
        )
        _MIXER_ACTIVE = True

    pump_state = "unknown"
    try:
        pump_state = valve._read_pump(read)
    except LocalSafetyStop:
        pump_state = "unknown"
    if pump_state == "off":
        if _MIXER_PUMP_OFF_SINCE is None:
            _MIXER_PUMP_OFF_SINCE = time.monotonic()
        off_for = time.monotonic() - _MIXER_PUMP_OFF_SINCE
    elif pump_state == "on":
        _MIXER_PUMP_OFF_SINCE = None
        off_for = None
    else:
        _MIXER_PUMP_OFF_SINCE = None
        off_for = 0.0
    try:
        detail = valve.cycle(
            identity=ident,
            read=read,
            registry=registry,
            devices=devices,
            switch=switch,
            wait=wait,
            pump_off_for_s=off_for,
        )
        if store.should_auto_calibrate(
            action=detail.get("action"),
            floor_c=detail.get("temperature_c"),
            max_floor_c=valve.profile.max_supply_c,
        ):
            store.request_calibration(mode="auto")
            detail = {**detail, **store.telemetry(), "auto_calibrate": True}
        snap = valve._relay_snapshot(read)
        valve._status("local_running", **{**detail, **snap})
        result["reason"] = detail.get("reason") or "mixing_cycle"
        result["action"] = detail.get("action")
        result["actuated"] = detail.get("action") in ("open", "close")
        result["auto_calibrate"] = detail.get("auto_calibrate") is True
    except LocalSafetyStop as exc:
        try:
            snap = valve._force_both_off(read, switch)
            off_ok = True
        except LocalSafetyStop:
            snap = valve._relay_snapshot(read)
            off_ok = False
        valve._status("hold" if off_ok else "locked", reason=str(exc), off_commands_ok=off_ok, **snap)
        result["reason"] = str(exc)
        _MIXER_ACTIVE = False
    result["valve"] = read_valve_telemetry(mapping)
    return result


def mixer_run_forever() -> None:
    from device_config import load_cached_cloud_config, load_device_identity

    while True:
        try:
            identity = load_device_identity()
            if not identity_is_00011(identity):
                time.sleep(30.0)
                continue
            cloud = load_cached_cloud_config()
            read = registry = devices = switch = None
            try:
                from zigbee_manager import (
                    call_binary_power_output_service,
                    get_entity_device_id,
                    get_entity_state,
                    get_zha_devices,
                )

                read = get_entity_state
                registry = get_entity_device_id
                devices = get_zha_devices
                switch = call_binary_power_output_service
            except Exception:
                logging.warning("00011 mixer HA bridge unavailable")
            tick = mixer_tick(
                identity=identity,
                cloud=cloud,
                read=read,
                switch=switch,
                registry=registry,
                devices=devices,
            )
            if tick.get("reason") == "heating_disabled":
                time.sleep(2.0)
            elif tick.get("reason") == "calibration_close":
                time.sleep(1.0)
            else:
                time.sleep(1.0)
        except Exception:
            logging.exception("00011 mixer loop")
            time.sleep(2.0)


def ensure_mixer_thread() -> None:
    global _MIXER_THREAD
    with _MIXER_LOCK:
        if _MIXER_THREAD is not None and _MIXER_THREAD.is_alive():
            return
        _MIXER_THREAD = threading.Thread(
            target=mixer_run_forever,
            name="00011-mixing-valve",
            daemon=True,
        )
        _MIXER_THREAD.start()


def cycle_once(
    *,
    identity: dict[str, Any] | None,
    cloud: dict[str, Any] | None,
    read: Callable[[str], Any] | None = None,
    switch: Callable[..., Any] | None = None,
    registry: Callable[[str], Any] | None = None,
    devices: Callable[[], Any] | None = None,
    apply: bool = False,
    now: datetime | None = None,
    state_path: Path | None = None,
) -> dict[str, Any]:
    """One heating decision. Writes relays only when apply is true and heating is enabled."""
    stamp = now or _now()
    path = state_path or STATE_PATH
    previous = _read_state(path)
    status: dict[str, Any] = {
        "serial": SERIAL,
        "heating_enabled": False,
        "dhw_active": False,
        "dhw_blocks_heating": False,
        "commands": [],
        "updated_utc": stamp.isoformat(),
        "blocks": {
            "top_circuit": "inactive",
            "aku": "inactive",
            "tuv": "stored_inactive",
        },
    }
    if not identity_is_00011(identity):
        status["reason"] = "not_00011"
        return _publish(status)

    configuration = heat_pump_configuration(cloud)
    settings = normalize_settings(configuration.get(SETTINGS_KEY))
    mapping = extract_mapping(configuration)
    status["heating_enabled"] = settings["heating_enabled"] is True
    status["dhw_target_c"] = settings.get("dhw_target_c")
    status["dhw_mode"] = settings.get("dhw_mode")
    status["boiler_temperature_c"] = None
    status["mapping"] = {
        "three_way_valve": mapping["three_way_valve"],
        "dhw_switch_present": bool(mapping["dhw_switch"]),
        "heating_switch": mapping["heating_switch"],
        "pump_switch": mapping["pump_switch"],
        "aku_temperature": mapping["aku_temperature"],
        "indoor_temperature": mapping["indoor_temperature"],
        "boiler_temperature": mapping["boiler_temperature"],
    }

    reader = read or (lambda _entity: None)
    boiler_c = _entity_number(reader, mapping["boiler_temperature"], -20.0, 110.0)
    status["boiler_temperature_c"] = boiler_c
    _attach_heating_schema(status, settings, mapping)

    if not settings["heating_enabled"]:
        status["reason"] = "heating_disabled"
        status["aku_action"] = "hold"
        status["pump_action"] = "hold"
        status["valve_action"] = "hold"
        status["blocks"] = {
            "top_circuit": "off",
            "aku": "off",
            "tuv": "stored_inactive",
        }
        _write_state(path, {"identity": DEVICE_UUID, "last": status, "house_demand": previous.get("house_demand")})
        return _publish(status)

    outdoor = _outdoor(settings, reader, stamp)
    season_ok = season_allows(settings, outdoor)
    target, target_reason = aku_target(settings, outdoor)
    aku_c = _entity_number(reader, mapping["aku_temperature"], -20.0, 110.0)
    observed = _entity_switch(reader, mapping["heating_switch"])
    desired, aku_reason = decide_aku(
        aku_c,
        target,
        float(settings["aku_hysteresis_c"]),
        observed,
        season_ok,
    )
    status.update(
        {
            "aku_temperature_c": aku_c,
            "aku_target_c": target,
            "aku_target_reason": target_reason,
            "outdoor_c": outdoor,
            "season_allowed": season_ok,
            "aku_observed": observed,
            "aku_desired": desired,
            "aku_reason": aku_reason,
            "aku_hysteresis_c": settings["aku_hysteresis_c"],
        }
    )

    commands: list[dict[str, str]] = []
    last_off = previous.get("heating_off_utc")
    if (
        apply
        and desired in ("on", "off")
        and observed in ("on", "off")
        and desired != observed
        and mapping["heating_switch"]
    ):
        blocked = False
        if desired == "on" and isinstance(last_off, str):
            try:
                off_at = datetime.fromisoformat(last_off.replace("Z", "+00:00"))
                age = (stamp - off_at.astimezone(timezone.utc)).total_seconds()
                if age < MIN_OFF_SECONDS:
                    blocked = True
                    status["aku_reason"] = "minimum_off_time"
            except ValueError:
                blocked = False
        if not blocked and not (desired == "on" and (aku_c is None or target is None)):
            _command_switch(switch, mapping["heating_switch"], desired, commands)
            if desired == "off":
                previous["heating_off_utc"] = stamp.isoformat()

    room_c = _entity_number(reader, mapping["indoor_temperature"], -20.0, 60.0)
    pump_observed = _entity_switch(reader, mapping["pump_switch"])
    pump_on = True if pump_observed == "on" else False if pump_observed == "off" else None
    pump_desired, pump_reason, room_target = decide_pump(
        settings,
        now=stamp,
        room_c=room_c,
        outdoor_c=outdoor,
        pump_on=pump_on,
    )
    floor_c = _entity_number(reader, mapping["heating_temperature"], 0.0, 110.0)
    floor_max = settings.get("floor_max_c")
    if mapping["pump_switch"] and pump_observed is None:
        pump_desired = None
        pump_reason = "pump_unavailable"
    elif mapping["three_way_valve"] and floor_c is not None and floor_c >= FLOOR_HARD_STOP_C:
        pump_desired = "off"
        pump_reason = "floor_hard_stop"
    status.update(
        {
            "room_c": room_c,
            "room_target_c": room_target,
            "house_demand": True if pump_desired == "on" else False if pump_desired == "off" else None,
            "house_reason": pump_reason,
            "floor_c": floor_c,
            "floor_max_c": floor_max,
            "pump_observed": pump_observed,
            "pump_desired": pump_desired,
            "pump_reason": pump_reason,
        }
    )
    if apply and pump_desired in ("on", "off") and pump_observed in ("on", "off") and pump_desired != pump_observed:
        _command_switch(switch, mapping["pump_switch"], pump_desired, commands)

    valve_action = "hold"
    valve_reason = "valve_not_installed"
    if mapping["three_way_valve"]:
        missing = [
            name
            for name in ("servo_open", "servo_close", "heating_temperature", "pump_switch")
            if not mapping[name]
        ]
        if missing:
            valve_reason = "valve_mapping_incomplete"
        elif floor_max is None:
            valve_reason = "floor_max_missing"
        elif pump_observed is None:
            valve_reason = "pump_unavailable"
        else:
            from three_point_mixing_valve import decide_three_point

            decision = decide_three_point(
                supply_c=floor_c,
                target_c=float(floor_max),
                position_percent=previous.get("valve_position_percent"),
                pump_on=pump_observed == "on" or pump_desired == "on",
                supply_ok=floor_c is not None,
            )
            valve_action = decision.get("action") or "hold"
            valve_reason = decision.get("reason") or "hold"
            status["valve_decision"] = decision
            status["valve_loop"] = "mixing_loop"
            status["valve"] = read_valve_telemetry(mapping)
    status["valve_action"] = valve_action
    status["valve_reason"] = valve_reason
    status["commands"] = commands
    status["reason"] = "cycle"
    # TUV is stored and not commanded. Missing DHW entity is not a heating hold.
    status["dhw_active"] = False
    status["dhw_blocks_heating"] = False
    status["blocks"] = {
        "top_circuit": "cycle",
        "aku": "cycle",
        "tuv": "stored_inactive",
    }
    _write_state(
        path,
        {
            "identity": DEVICE_UUID,
            "house_demand": status.get("house_demand"),
            "heating_off_utc": previous.get("heating_off_utc"),
            "valve_position_percent": previous.get("valve_position_percent"),
            "last": status,
        },
    )
    return _publish(status)


def run_forever() -> None:
    from device_config import load_cached_cloud_config, load_device_identity

    while True:
        try:
            identity = load_device_identity()
            if not identity_is_00011(identity):
                time.sleep(30.0)
                continue
            ensure_mixer_thread()
            cloud = load_cached_cloud_config()
            read = registry = devices = switch = None
            try:
                from zigbee_manager import (
                    call_binary_power_output_service,
                    get_entity_device_id,
                    get_entity_state,
                    get_zha_devices,
                )

                read = get_entity_state
                registry = get_entity_device_id
                devices = get_zha_devices
                switch = call_binary_power_output_service
            except Exception:
                logging.warning("00011 heating HA bridge unavailable")
            cycle_once(
                identity=identity,
                cloud=cloud,
                read=read,
                switch=switch,
                registry=registry,
                devices=devices,
                apply=True,
            )
        except Exception:
            logging.exception("00011 heating loop")
        time.sleep(CYCLE_SECONDS)
