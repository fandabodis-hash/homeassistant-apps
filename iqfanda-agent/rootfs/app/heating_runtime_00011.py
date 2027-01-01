"""00011-only space-heating runtime. Other units never enter.

Identity is F800711-TNG-00011 only. The Lacina 00013 modules stay on their
own paths. This loop reads the 00011 mapping and heating settings from the
cached cloud config and, only after heating is explicitly enabled, commands
the mapped heating switch, floor pump, and three-way valve.

DHW settings are stored and ignored. A missing DHW switch does not block
heating. Installation and upgrade leave heating disabled, so the live loop
does not start by itself.
"""
from __future__ import annotations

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
SETTINGS_KEY = "f57_00011_heating_settings_v1"
MAPPING_KEY = "f57_00011_universal_mapping_v1"
STATUS_KEY = "heating_runtime_00011"
CAPABILITY = "heating_runtime_00011"
CYCLE_SECONDS = 12.0
AKU_HYSTERESIS_C = 1.0
MIN_OFF_SECONDS = 180.0
FLOOR_HARD_STOP_C = 48.0
FLOOR_TARGET_MIN_C = 20.0
FLOOR_TARGET_MAX_C = 45.0
AKU_TARGET_MIN_C = 5.0
AKU_TARGET_MAX_C = 50.0
CURVE_POINTS = tuple(range(-20, 21, 5))
STATE_PATH = Path(
    os.getenv("IQF_HEATING_00011_STATE_PATH", "/config/heating_runtime_00011_state.json")
)
VALVE_DIR = Path(os.getenv("IQF_HEATING_00011_VALVE_DIR", "/config"))

_LOCK = threading.Lock()
_STATUS: dict[str, Any] = {}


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


def default_settings() -> dict[str, Any]:
    return {
        "schema": 1,
        "heating_enabled": False,
        "aku_mode": "constant",
        "aku_constant_target_c": None,
        "aku_curve": {str(point): None for point in CURVE_POINTS},
        "floor_max_c": None,
        "house_target_c": 21.5,
        "house_hysteresis_c": 0.2,
        "dhw_enabled": False,
        "dhw_target_c": None,
        "outdoor_cache_c": None,
        "outdoor_cache_utc": None,
    }


def normalize_settings(raw: Any) -> dict[str, Any]:
    base = default_settings()
    if not isinstance(raw, dict):
        return base
    mode = raw.get("aku_mode")
    if mode in ("constant", "equitherm"):
        base["aku_mode"] = mode
    if raw.get("heating_enabled") is True:
        base["heating_enabled"] = True
    constant = raw.get("aku_constant_target_c")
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
    floor = raw.get("floor_max_c")
    if floor is not None:
        value = _finite(floor, FLOOR_TARGET_MIN_C, FLOOR_TARGET_MAX_C)
        if value is not None:
            base["floor_max_c"] = value
    house = _finite(raw.get("house_target_c"), 10.0, 30.0)
    if house is not None:
        base["house_target_c"] = house
    hyst = _finite(raw.get("house_hysteresis_c"), 0.1, 1.0)
    if hyst is not None:
        base["house_hysteresis_c"] = hyst
    # DHW stays configurable and inactive. A stored target is kept for later.
    base["dhw_enabled"] = False
    dhw = raw.get("dhw_target_c")
    if dhw is not None:
        value = _finite(dhw, 30.0, 60.0)
        if value is not None:
            base["dhw_target_c"] = value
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
            return None, "outdoor_unavailable"
        target = interpolate_aku_curve(settings.get("aku_curve") or {}, outdoor_c)
        if target is None:
            return None, "curve_incomplete"
        return target, None
    target = _finite(settings.get("aku_constant_target_c"), AKU_TARGET_MIN_C, AKU_TARGET_MAX_C)
    if target is None:
        return None, "aku_target_missing"
    return target, None


def decide_aku(aku_c: float | None, target_c: float | None, observed: str | None) -> tuple[str | None, str]:
    """Lacina AKU law: OFF at or above target, ON at or below target-1, hold inside."""
    if target_c is None or aku_c is None:
        return "off", "input_unavailable_fail_safe"
    if aku_c >= target_c:
        return "off", "aku_target_reached"
    if aku_c <= target_c - AKU_HYSTERESIS_C:
        return "on", "aku_below_restart_threshold"
    if observed in ("on", "off"):
        return observed, "hysteresis_hold_observed_state"
    return None, "hysteresis_without_confirmed_previous_state"


def decide_house(room_c: float | None, target_c: float, hysteresis_c: float, previous: bool | None) -> tuple[bool | None, str]:
    if room_c is None:
        if previous is None:
            return None, "room_unavailable"
        return previous, "room_unavailable_hold"
    if room_c <= target_c - hysteresis_c:
        return True, "house_below_setpoint"
    if room_c >= target_c + hysteresis_c:
        return False, "house_satisfied"
    if previous is None:
        return False, "house_inside_band"
    return previous, "house_hysteresis_hold"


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
    }
    if not identity_is_00011(identity):
        status["reason"] = "not_00011"
        return _publish(status)

    configuration = heat_pump_configuration(cloud)
    settings = normalize_settings(configuration.get(SETTINGS_KEY))
    mapping = extract_mapping(configuration)
    status["heating_enabled"] = settings["heating_enabled"] is True
    status["dhw_target_c"] = settings.get("dhw_target_c")
    status["mapping"] = {
        "three_way_valve": mapping["three_way_valve"],
        "dhw_switch_present": bool(mapping["dhw_switch"]),
    }

    if not settings["heating_enabled"]:
        status["reason"] = "heating_disabled"
        status["aku_action"] = "hold"
        status["pump_action"] = "hold"
        status["valve_action"] = "hold"
        _write_state(path, {"identity": DEVICE_UUID, "last": status, "house_demand": previous.get("house_demand")})
        return _publish(status)

    reader = read or (lambda _entity: None)
    outdoor = _outdoor(settings, reader, stamp)
    target, target_reason = aku_target(settings, outdoor)
    aku_c = _entity_number(reader, mapping["aku_temperature"], -20.0, 110.0)
    observed = _entity_switch(reader, mapping["heating_switch"])
    desired, aku_reason = decide_aku(aku_c, target, observed)
    status.update(
        {
            "aku_temperature_c": aku_c,
            "aku_target_c": target,
            "aku_target_reason": target_reason,
            "outdoor_c": outdoor,
            "aku_observed": observed,
            "aku_desired": desired,
            "aku_reason": aku_reason,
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
    house_prev = previous.get("house_demand")
    house_prev = house_prev if isinstance(house_prev, bool) else None
    demand, house_reason = decide_house(
        room_c,
        float(settings["house_target_c"]),
        float(settings["house_hysteresis_c"]),
        house_prev,
    )
    floor_c = _entity_number(reader, mapping["heating_temperature"], 0.0, 110.0)
    pump_observed = _entity_switch(reader, mapping["pump_switch"])
    floor_max = settings.get("floor_max_c")
    pump_desired = None
    pump_reason = "pump_unmapped"
    if mapping["pump_switch"]:
        if pump_observed is None:
            pump_reason = "pump_unavailable"
        elif demand is True and (floor_c is None or floor_c < FLOOR_HARD_STOP_C) and floor_max is not None:
            pump_desired = "on"
            pump_reason = house_reason
        elif demand is False or (floor_c is not None and floor_c >= FLOOR_HARD_STOP_C):
            pump_desired = "off"
            pump_reason = "floor_hard_stop" if floor_c is not None and floor_c >= FLOOR_HARD_STOP_C else house_reason
        else:
            pump_reason = house_reason if demand is None else "floor_or_target_missing"
    status.update(
        {
            "room_c": room_c,
            "house_demand": demand,
            "house_reason": house_reason,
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
            if apply and switch is not None and registry is not None and devices is not None and read is not None:
                try:
                    valve = _arm_valve(mapping, float(floor_max))
                    valve.cycle(
                        identity={"device_uuid": DEVICE_UUID},
                        read=read,
                        registry=registry,
                        devices=devices,
                        switch=switch,
                        wait=time.sleep,
                    )
                    valve_reason = "mixing_cycle"
                except Exception as exc:
                    valve_action = "hold"
                    valve_reason = "mixing_hold:" + type(exc).__name__
    status["valve_action"] = valve_action
    status["valve_reason"] = valve_reason
    status["commands"] = commands
    status["reason"] = "cycle"
    # DHW is intentionally not commanded. Missing DHW entity is not a heating hold.
    status["dhw_active"] = False
    status["dhw_blocks_heating"] = False
    _write_state(
        path,
        {
            "identity": DEVICE_UUID,
            "house_demand": demand,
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
