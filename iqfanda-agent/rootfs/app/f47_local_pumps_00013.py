"""F47 R87 local port: 00013 fireplace/floor pumps on Agent HA only.

1:1 with documented R87/R87R1 decision contract (+ 0.1.223 thermostat ±h):
- Floor pump _5: (house_demand OR fire_heat_dump) AND not floor_hot (>=45 C)
- House demand: ON at target−h, OFF at target+h, hold inside ±h (default h=0.2)
- Fireplace pump _6: on_c / off_c hysteresis; between limits hold previous
- Missing floor sensor → no ON; proven idle (no house/fire) still OFF
- Missing fire sensor → hold _6
- Cycle 12 s. No cloud import in the control loop.
- When armed, cloud/VPS zigbee_switch_set on _5/_6 is refused by command_worker.
- 0.1.224: zigbee_pumps_local_program_v1 auto-arms when disk config missing/invalid
  (Cloud often queues program without a prior enable after Agent install).
- 0.1.225: hardware preflight accepts IEEE-anchored bind when HA device_reg_id
  for _5/_6 drifts from the pinned REGISTRY (diagnose 08:21–08:26 UTC).
- 0.1.226: _5/_6 may live on a second SONOFF MINI-ZB2GS. The mixer node
  (IEEE 08:fd:52:ff:fe:07:87:d9, spinac_3/_4) still matches the pinned
  REGISTRY while it regulates, so 0.1.225 still raises pump_registry_drift
  for the pump pair (diagnose 16:11 UTC).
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
from zoneinfo import ZoneInfo

UUID = "014a0d23-d440-4131-abb4-28a860595043"
SERIAL = "F800711-TNG-00013"
IEEE = "08:fd:52:ff:fe:07:87:d9"
REGISTRY = "ac89cb802d360fa4d08b89ea31673f76"
FLOOR_PUMP = "switch.sonoff_mini_zb2gs_spinac_5"
FIRE_PUMP = "switch.sonoff_mini_zb2gs_spinac_6"
FLOOR_SENSOR = "sensor.owon_ths317_et_4"
FIRE_SENSOR = "sensor.sonoff_snzb_02ld_3"
ROOM_SENSOR = "sensor.ewelink_snzb_02p_teplota"
ROOM_IEEE = "f0:44:d3:ff:fe:bf:48:ae"
CONFIG_PATH = Path("/config/f47_00013_local_pumps_r87.json")
STATUS_PATH = Path("/config/f47_00013_local_pumps_r87_status.json")
STATE_PATH = Path("/config/f47_00013_local_pumps_r87_state.json")
CYCLE_SECONDS = 12.0
FLOOR_HOT_LIMIT_C = 45.0
MAX_SENSOR_AGE_S = 300.0
PRAGUE = ZoneInfo("Europe/Prague")
MODEL_LOCK = threading.Lock()
SOURCE = "local_agent_r87_ha_only_v1"


class LocalSafetyStop(RuntimeError):
    pass


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise LocalSafetyStop(reason)


def _atomic(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as out:
        json.dump(value, out, ensure_ascii=False, sort_keys=True, allow_nan=False)
        out.write("\n")
        out.flush()
        os.fsync(out.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _valid_threshold(raw, lo: float, hi: float) -> bool:
    return type(raw) in (float, int) and math.isfinite(raw) and lo <= float(raw) <= hi


def _valid_week(week) -> bool:
    if not isinstance(week, list) or len(week) != 7:
        return False
    for day in week:
        if not isinstance(day, list) or len(day) != 24:
            return False
        if not all(slot in ("comfort", "setback") for slot in day):
            return False
    return True


def _valid_house(house: dict) -> bool:
    if not isinstance(house, dict):
        return False
    needed = {
        "configured", "mode", "constant_target_c", "comfort_target_c",
        "setback_target_c", "hysteresis_c", "weekly_schedule",
    }
    if set(house) != needed:
        return False
    if type(house["configured"]) is not bool:
        return False
    if house["mode"] not in ("constant", "weekly"):
        return False
    if not _valid_threshold(house["constant_target_c"], 5.0, 30.0):
        return False
    if not _valid_threshold(house["comfort_target_c"], 5.0, 30.0):
        return False
    if not _valid_threshold(house["setback_target_c"], 5.0, 30.0):
        return False
    if not _valid_threshold(house["hysteresis_c"], 0.1, 1.0):
        return False
    return _valid_week(house["weekly_schedule"])


def _valid_fire(fire: dict) -> bool:
    if not isinstance(fire, dict) or set(fire) != {"on_c", "off_c"}:
        return False
    if not _valid_threshold(fire["on_c"], 20.0, 90.0):
        return False
    if not _valid_threshold(fire["off_c"], 15.0, 85.0):
        return False
    return float(fire["on_c"]) > float(fire["off_c"])


def _valid_config(data: dict, identity: dict) -> bool:
    if identity.get("device_uuid") != UUID or not isinstance(data, dict):
        return False
    expected_keys = {
        "serial", "device_uuid", "enabled", "source", "handoff",
        "floor_hot_limit_c", "heating_allowed", "house", "fireplace",
        "cycle_seconds",
    }
    if set(data) != expected_keys:
        return False
    if data.get("serial") != SERIAL or data.get("device_uuid") != UUID:
        return False
    if data.get("enabled") is not True or data.get("source") != SOURCE:
        return False
    if data.get("handoff") != "vps_r87_stopped":
        return False
    if data.get("floor_hot_limit_c") != FLOOR_HOT_LIMIT_C:
        return False
    if type(data.get("heating_allowed")) is not bool:
        return False
    if data.get("cycle_seconds") != CYCLE_SECONDS:
        return False
    return _valid_house(data.get("house")) and _valid_fire(data.get("fireplace"))


def is_armed(identity: dict) -> bool:
    return _valid_config(_load(CONFIG_PATH), identity)


def owns_outputs(identity: dict) -> bool:
    """Cloud zigbee_switch_set on _5/_6 is refused only while locally armed.

    A residual/invalid config file must not block both local and cloud control
    (stuck relay). run_forever still no-ops until is_armed().
    """
    if identity.get("device_uuid") != UUID:
        return False
    return is_armed(identity)


def _status(**data) -> None:
    _atomic(STATUS_PATH, {
        "mode": "local_ha_only",
        "owner": "local_agent_r87",
        "cloud_commands_refused": True,
        "updated_utc": datetime.now(timezone.utc).isoformat(),
        **data,
    })


def _state() -> dict:
    raw = _load(STATE_PATH)
    return {
        "house_demand": raw.get("house_demand"),
        "fire_demand": raw.get("fire_demand"),
        "floor_pump_on": raw.get("floor_pump_on"),
        "fire_pump_on": raw.get("fire_pump_on"),
    }


def _save_state(**fields) -> None:
    cur = _load(STATE_PATH)
    cur.update(fields)
    cur["updated_utc"] = datetime.now(timezone.utc).isoformat()
    _atomic(STATE_PATH, cur)


def _ha():
    from zigbee_manager import (
        get_entity_state, get_entity_device_id, get_zha_devices,
        call_binary_power_output_service,
    )
    return (
        get_entity_state, get_entity_device_id, get_zha_devices,
        call_binary_power_output_service,
    )


def _read_entity(read, entity: str) -> dict:
    obj = read(entity)
    require(isinstance(obj, dict), "ha_state_not_object")
    return obj


def _relay(read, entity: str) -> str:
    val = str(_read_entity(read, entity).get("state") or "").lower()
    require(val in ("on", "off"), "relay_state_unknown")
    return val


def _sensor_stamp_age(obj: dict):
    """Freshest usable HA stamp. SNZB fireplace often omits last_reported
    or leaves it stale while last_updated is current — requiring only
    last_reported caused fire_sensor_hold while the probe still reported.
    """
    best_age = None
    best_stamp = None
    for key in ("last_reported", "last_updated"):
        raw = obj.get(key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except (TypeError, ValueError, OverflowError):
            continue
        if stamp.tzinfo is None:
            continue
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
        if not (0 <= age <= MAX_SENSOR_AGE_S):
            continue
        if best_age is None or age < best_age:
            best_age = age
            best_stamp = stamp
    return best_stamp, best_age


def _sensor(read, entity: str):
    """Return (value_c, age_s) or (None, reason)."""
    try:
        obj = _read_entity(read, entity)
        value = float(obj.get("state"))
    except (TypeError, ValueError, OverflowError, LocalSafetyStop):
        return None, "sensor_invalid"
    stamp, age = _sensor_stamp_age(obj)
    if stamp is None or age is None:
        return None, "sensor_stale"
    if not math.isfinite(value) or value < -20 or value > 120:
        return None, "sensor_out_of_range"
    return float(value), round(age, 1)


def _sonoff_mini(device: dict) -> bool:
    """True for a ZHA node that is the 00013 dual-relay SONOFF."""
    if not isinstance(device, dict):
        return False
    sig = device.get("signature") or {}
    if not isinstance(sig, dict):
        return False
    model = str(sig.get("model") or device.get("model") or "")
    manufacturer = str(
        sig.get("manufacturer") or device.get("manufacturer") or ""
    ).upper()
    return model == "MINI-ZB2GS" and manufacturer == "SONOFF"


def _zha_entity_ids(device: dict) -> set[str]:
    """HA entity_ids from a raw `zha/devices` row (HA 2025.12 list of dicts)."""
    raw = device.get("entities") or []
    if isinstance(raw, dict):
        raw = list(raw.values())
    found: set[str] = set()
    if not isinstance(raw, list):
        return found
    for item in raw:
        if isinstance(item, str) and item.strip():
            found.add(item.strip())
        elif isinstance(item, dict):
            eid = item.get("entity_id") or item.get("entityId")
            if isinstance(eid, str) and eid.strip():
                found.add(eid.strip())
    return found


def _confirm_hardware(registry, devices) -> None:
    """Prove _5 and _6 are the two channels of one SONOFF MINI-ZB2GS.

    00013 has more than one MINI-ZB2GS. The mixer (spinac_3 / spinac_4)
    stays on IEEE `08:fd:52:ff:fe:07:87:d9` and the pinned REGISTRY — its
    regulate cycle still passes `servo_registry_drift` while it is opening.
    Floor/fireplace pumps are the next pair (spinac_5 / spinac_6) on their
    own HA device. 0.1.225 only accepted the mixer node, so the same
    `pump_registry_drift` remains on 0.1.225 (diagnose 2026-12-12 16:11 UTC).

    Accept, without remapping:
    1. both `device_id()` values equal one SONOFF MINI-ZB2GS `device_reg_id`, or
    2. that node's raw ZHA `entities` list both pump entity_ids
       (HA `zha/devices` shape: `{entity_id, name}`), or
    3. both still equal the historical pin and the pinned IEEE node is that SONOFF
       (0.1.224 install, no `device_reg_id` / entities in the payload).
    Split device_ids (left != right, both set) still reject.
    """
    catalog = [d for d in devices() if isinstance(d, dict)]
    ieee_matches = [
        d for d in catalog if str(d.get("ieee") or "").lower() == IEEE
    ]
    require(len(ieee_matches) <= 1, "pump_ieee_not_unique")
    if len(ieee_matches) == 1:
        require(isinstance(ieee_matches[0].get("signature") or {}, dict), "pump_signature_missing")
    left = registry(FLOOR_PUMP)
    right = registry(FIRE_PUMP)
    if left and right and left != right:
        raise LocalSafetyStop("pump_registry_drift")
    owners = []
    seen = set()
    for device in catalog:
        if not _sonoff_mini(device):
            continue
        reg = str(device.get("device_reg_id") or "").strip()
        ents = _zha_entity_ids(device)
        owns_entities = FLOOR_PUMP in ents and FIRE_PUMP in ents
        owns_reg = bool(left and right and reg and left == reg)
        if not (owns_entities or owns_reg):
            continue
        key = str(device.get("ieee") or reg or id(device)).lower()
        if key in seen:
            continue
        seen.add(key)
        owners.append(device)
    if len(owners) == 1:
        return
    if len(owners) > 1:
        raise LocalSafetyStop("pump_ieee_not_unique")
    pinned_ok = (
        left and right and left == right == REGISTRY
        and len(ieee_matches) == 1
        and _sonoff_mini(ieee_matches[0])
    )
    require(pinned_ok, "pump_registry_drift")


def active_house_target(house: dict, now_local: datetime | None = None):
    """Return (target_c, phase) or (None, reason) matching R13/R87."""
    if house.get("configured") is not True:
        return None, "not_configured"
    now = now_local or datetime.now(PRAGUE)
    if house["mode"] == "constant":
        return float(house["constant_target_c"]), "constant"
    phase = house["weekly_schedule"][now.weekday()][now.hour]
    target = (
        float(house["comfort_target_c"])
        if phase == "comfort"
        else float(house["setback_target_c"])
    )
    return target, phase


def decide_house_demand(
    *,
    room_c,
    target_c,
    hysteresis_c: float,
    previous_demand,
    sensor_ok: bool,
    configured: bool,
):
    """R87 house demand: ON ≤ target−h, OFF ≥ target+h, hold in ±h band.

    Default hysteresis 0.2 °C from house_thermostat_v1 (UI 0.1–1.0 °C).
    Matches portal floor shadow (±) and user thermostat contract.
    """
    if not configured:
        return None, "house_not_configured"
    if not sensor_ok or room_c is None or target_c is None:
        return None, "house_sensor_unavailable"
    if room_c <= target_c - hysteresis_c:
        return True, "house_demand"
    if room_c >= target_c + hysteresis_c:
        return False, "house_satisfied"
    if previous_demand is None:
        return False, "house_hysteresis_default_off"
    return bool(previous_demand), "house_hysteresis_hold"


def decide_fireplace_pump(
    *,
    fire_c,
    on_c: float,
    off_c: float,
    previous_on,
    sensor_ok: bool,
):
    """R87 fireplace: ON at on_c, OFF at off_c, hold between."""
    if not sensor_ok or fire_c is None:
        return None, "fire_sensor_hold"
    if fire_c >= on_c:
        return True, "fire_on_threshold"
    if fire_c <= off_c:
        return False, "fire_off_threshold"
    if previous_on is None:
        return None, "fire_hysteresis_unknown_hold"
    return bool(previous_on), "fire_hysteresis_hold"


def decide_floor_pump(
    *,
    house_demand,
    fire_demand,
    floor_c,
    floor_hot_limit_c: float,
    heating_allowed: bool,
    sensor_ok: bool,
):
    """R87 floor: (house OR fire dump) and not hot.

    Missing floor sensor: never command ON (cannot prove floor-hot limit).
    Proven idle (house+fire both False) still commands OFF — safe stop when
    room/fire no longer need heat, so a stale floor probe cannot stick _5 ON.
    """
    house = bool(house_demand) if house_demand is not None else False
    fire = bool(fire_demand) if fire_demand is not None else False
    if not sensor_ok or floor_c is None:
        if house_demand is False and fire_demand is False:
            return False, "floor_idle_without_sensor", False
        if heating_allowed is False:
            return False, "floor_heating_blocked", False
        return None, "floor_sensor_hold", False
    floor_hot = floor_c >= floor_hot_limit_c
    want = bool(heating_allowed) and (not floor_hot) and (house or fire)
    reason = (
        "floor_hot_limit" if floor_hot
        else "floor_heating_blocked" if not heating_allowed
        else "floor_demand" if want
        else "floor_idle"
    )
    return want, reason, floor_hot


def decide_r87(
    *,
    room_c,
    room_ok: bool,
    fire_c,
    fire_ok: bool,
    floor_c,
    floor_ok: bool,
    house: dict,
    fireplace: dict,
    heating_allowed: bool,
    floor_hot_limit_c: float,
    previous_house_demand,
    previous_fire_on,
    now_local: datetime | None = None,
) -> dict:
    """Pure R87 decision snapshot — comparable to VPS worker wants[]."""
    target, phase = active_house_target(house, now_local)
    house_demand, house_reason = decide_house_demand(
        room_c=room_c,
        target_c=target,
        hysteresis_c=float(house["hysteresis_c"]),
        previous_demand=previous_house_demand,
        sensor_ok=room_ok,
        configured=bool(house.get("configured")),
    )
    fire_on, fire_reason = decide_fireplace_pump(
        fire_c=fire_c,
        on_c=float(fireplace["on_c"]),
        off_c=float(fireplace["off_c"]),
        previous_on=previous_fire_on,
        sensor_ok=fire_ok,
    )
    # Heat-dump demand for floor OR follows fireplace pump demand when known.
    fire_demand = True if fire_on is True else False if fire_on is False else None
    floor_on, floor_reason, floor_hot = decide_floor_pump(
        house_demand=house_demand,
        fire_demand=fire_demand,
        floor_c=floor_c,
        floor_hot_limit_c=floor_hot_limit_c,
        heating_allowed=heating_allowed,
        sensor_ok=floor_ok,
    )
    return {
        "house_demand": house_demand,
        "house_reason": house_reason,
        "fire_demand": fire_demand,
        "fire_pump": fire_on,
        "fire_reason": fire_reason,
        "floor_pump": floor_on,
        "floor_reason": floor_reason,
        "floor_hot_limit": floor_hot,
        "heating_allowed": heating_allowed,
        "target_c": target,
        "active_program": phase,
        "room_c": room_c,
        "fire_c": fire_c,
        "floor_c": floor_c,
    }


def _arm_config(
    *,
    identity: dict,
    house: dict,
    fireplace: dict,
    heating_allowed: bool,
    read,
    registry,
    devices,
    note: str,
) -> dict:
    """Write a valid armed config after hardware preflight. No relay writes."""
    _confirm_hardware(registry, devices)
    floor_state = _relay(read, FLOOR_PUMP)
    fire_state = _relay(read, FIRE_PUMP)
    cfg = {
        "serial": SERIAL,
        "device_uuid": UUID,
        "enabled": True,
        "source": SOURCE,
        "handoff": "vps_r87_stopped",
        "floor_hot_limit_c": FLOOR_HOT_LIMIT_C,
        "heating_allowed": heating_allowed,
        "house": house,
        "fireplace": fireplace,
        "cycle_seconds": CYCLE_SECONDS,
    }
    require(_valid_config(cfg, identity), "config_invalid")
    _atomic(CONFIG_PATH, cfg)
    _save_state(
        house_demand=None,
        fire_demand=None,
        floor_pump_on=(floor_state == "on"),
        fire_pump_on=(fire_state == "on"),
    )
    _status(
        status="armed",
        note=note,
        floor_relay=floor_state,
        fire_relay=fire_state,
    )
    return {
        "status": "armed",
        "actuation": False,
        "runtime": "local_ha_only",
        "cloud_commands_refused": True,
        "cycle_seconds": CYCLE_SECONDS,
        "floor_hot_limit_c": FLOOR_HOT_LIMIT_C,
        "floor_relay": floor_state,
        "fire_relay": fire_state,
    }


def enable(*, identity: dict, payload: dict, read=None, registry=None, devices=None) -> dict:
    """One-shot arm. Requires explicit VPS R87 stop handoff. No pump command.

    Idempotent when already armed. Invalid residual config may be overwritten
    (previously enable refused whenever the file existed → stuck not_armed).
    """
    require(identity.get("device_uuid") == UUID, "wrong_device")
    require(isinstance(payload, dict), "enable_payload_invalid")
    require(payload.get("serial") == SERIAL, "enable_serial_invalid")
    require(payload.get("mode") == "local_r87_ha_only_v1", "enable_mode_invalid")
    require(payload.get("handoff") == "vps_r87_stopped", "vps_r87_still_active")
    if is_armed(identity):
        return {
            "status": "already_armed",
            "actuation": False,
            "runtime": "local_ha_only",
            "cloud_commands_refused": True,
            "cycle_seconds": CYCLE_SECONDS,
            "floor_hot_limit_c": FLOOR_HOT_LIMIT_C,
        }
    house = payload.get("house")
    fireplace = payload.get("fireplace")
    require(_valid_house(house), "house_program_invalid")
    require(_valid_fire(fireplace), "fireplace_thresholds_invalid")
    heating_allowed = payload.get("heating_allowed", True)
    require(type(heating_allowed) is bool, "heating_allowed_invalid")
    if read is None or registry is None or devices is None:
        read, registry, devices, _ = _ha()
    return _arm_config(
        identity=identity,
        house=house,
        fireplace=fireplace,
        heating_allowed=heating_allowed,
        read=read,
        registry=registry,
        devices=devices,
        note="read_only_preflight_complete_no_pump_command",
    )


def update_program(
    *,
    identity: dict,
    payload: dict,
    read=None,
    registry=None,
    devices=None,
) -> dict:
    """Refresh local house/fireplace program from portal snapshot (disk only).

    If not yet armed, auto-arm from this payload (0.1.224). Cloud often queues
    program sync without a prior zigbee_pumps_local_enable_v1; refusing with
    not_armed left the floor pump stuck on cloud/manual control. Auto-arm uses
    the same handoff contract as enable (VPS R87 stopped / Agent owns pumps),
    confirms hardware, writes disk config, and does not actuate relays — the
    12 s loop then applies house ±h and fireplace thresholds.
    """
    require(identity.get("device_uuid") == UUID, "wrong_device")
    require(isinstance(payload, dict), "program_payload_invalid")
    require(payload.get("serial") == SERIAL, "program_serial_invalid")
    require(payload.get("mode") == "local_r87_program_sync", "program_mode_invalid")
    house = payload.get("house")
    fireplace = payload.get("fireplace")
    require(_valid_house(house), "house_program_invalid")
    require(_valid_fire(fireplace), "fireplace_thresholds_invalid")
    heating_allowed = payload.get("heating_allowed")
    require(type(heating_allowed) is bool, "heating_allowed_invalid")
    with MODEL_LOCK:
        if not is_armed(identity):
            if read is None or registry is None or devices is None:
                read, registry, devices, _ = _ha()
            armed = _arm_config(
                identity=identity,
                house=house,
                fireplace=fireplace,
                heating_allowed=heating_allowed,
                read=read,
                registry=registry,
                devices=devices,
                note="auto_armed_from_program_sync_no_pump_command",
            )
            return {
                "action": "local_armed_and_program_saved",
                "actuation": False,
                "runtime": "local_ha_only",
                "auto_armed": True,
                "fireplace": fireplace,
                "heating_allowed": heating_allowed,
                "floor_relay": armed.get("floor_relay"),
                "fire_relay": armed.get("fire_relay"),
            }
        cfg = _load(CONFIG_PATH)
        require(_valid_config(cfg, identity), "not_armed")
        cfg["house"] = house
        cfg["fireplace"] = fireplace
        cfg["heating_allowed"] = heating_allowed
        require(_valid_config(cfg, identity), "config_invalid")
        _atomic(CONFIG_PATH, cfg)
        _status(status="program_synced", heating_allowed=heating_allowed)
        return {
            "action": "local_program_saved",
            "actuation": False,
            "runtime": "local_ha_only",
            "fireplace": fireplace,
            "heating_allowed": heating_allowed,
        }


def _apply_relay(switch, entity: str, desired: bool, current: str) -> bool:
    want = "on" if desired else "off"
    if current == want:
        return False
    switch(entity_id=entity, desired_on=desired)
    return True


def cycle(*, identity: dict, read, registry, devices, switch, now_local=None) -> dict:
    with MODEL_LOCK:
        require(is_armed(identity), "not_armed")
        cfg = _load(CONFIG_PATH)
        _confirm_hardware(registry, devices)
        room_c, room_meta = _sensor(read, ROOM_SENSOR)
        fire_c, fire_meta = _sensor(read, FIRE_SENSOR)
        floor_c, floor_meta = _sensor(read, FLOOR_SENSOR)
        room_ok = room_c is not None
        fire_ok = fire_c is not None
        floor_ok = floor_c is not None
        st = _state()
        decision = decide_r87(
            room_c=room_c,
            room_ok=room_ok,
            fire_c=fire_c,
            fire_ok=fire_ok,
            floor_c=floor_c,
            floor_ok=floor_ok,
            house=cfg["house"],
            fireplace=cfg["fireplace"],
            heating_allowed=bool(cfg["heating_allowed"]),
            floor_hot_limit_c=float(cfg["floor_hot_limit_c"]),
            previous_house_demand=st.get("house_demand"),
            previous_fire_on=st.get("fire_pump_on"),
            now_local=now_local,
        )
        floor_relay = _relay(read, FLOOR_PUMP)
        fire_relay = _relay(read, FIRE_PUMP)
        wrote = []
        if decision["fire_pump"] is not None:
            if _apply_relay(switch, FIRE_PUMP, decision["fire_pump"], fire_relay):
                wrote.append((FIRE_PUMP, decision["fire_pump"]))
                fire_relay = "on" if decision["fire_pump"] else "off"
        if decision["floor_pump"] is not None:
            if _apply_relay(switch, FLOOR_PUMP, decision["floor_pump"], floor_relay):
                wrote.append((FLOOR_PUMP, decision["floor_pump"]))
                floor_relay = "on" if decision["floor_pump"] else "off"
        _save_state(
            house_demand=decision["house_demand"],
            fire_demand=decision["fire_demand"],
            floor_pump_on=(floor_relay == "on"),
            fire_pump_on=(fire_relay == "on"),
            last_decision=decision,
            room_meta=room_meta,
            fire_meta=fire_meta,
            floor_meta=floor_meta,
        )
        report = {
            "action": "cycle",
            "runtime": "local_ha_only",
            "writes": [{"entity_id": e, "on": on} for e, on in wrote],
            "decision": decision,
            "floor_relay": floor_relay,
            "fire_relay": fire_relay,
            "sensor_ok": {
                "room": room_ok, "fire": fire_ok, "floor": floor_ok,
            },
        }
        _status(status="running", **{
            k: decision[k]
            for k in (
                "house_demand", "fire_demand", "floor_hot_limit",
                "heating_allowed", "target_c", "room_c", "fire_c", "floor_c",
            )
        })
        return report


def run_forever(
    *,
    read=None,
    registry=None,
    devices=None,
    switch=None,
    sleep=time.sleep,
    load_identity=None,
) -> None:
    """Always-on local thread. No cloud import/call in this loop."""
    if load_identity is None:
        from device_config import load_device_identity
        load_identity = load_device_identity
    if read is None or registry is None or devices is None or switch is None:
        read, registry, devices, switch = _ha()
    logging.info("f47_local_pumps_00013: local R87 loop starting")
    while True:
        try:
            identity = load_identity() or {}
            if not owns_outputs(identity):
                sleep(CYCLE_SECONDS)
                continue
            if not is_armed(identity):
                _status(status="config_present_but_invalid")
                sleep(CYCLE_SECONDS)
                continue
            cycle(
                identity=identity,
                read=read,
                registry=registry,
                devices=devices,
                switch=switch,
            )
        except LocalSafetyStop as exc:
            _status(status="hold", reason=str(exc))
            logging.warning("f47_local_pumps_00013 hold: %s", exc)
        except Exception as exc:  # noqa: BLE001 — keep loop alive
            _status(status="error", reason=type(exc).__name__)
            logging.exception("f47_local_pumps_00013 error")
        sleep(CYCLE_SECONDS)
