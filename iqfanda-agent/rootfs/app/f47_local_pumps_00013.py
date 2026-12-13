"""F47 R87 local port: 00013 fireplace/floor pumps on Agent HA only.

1:1 with documented R87/R87R1 decision contract (+ 0.1.223 thermostat ±h):
- Floor pump _5: (house_demand OR fire_heat_dump) AND not floor overheat (>=48 C)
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
- 0.1.227: optional buffer_emergency. AKU above the threshold can add floor
  ON even when the house is satisfied. Emergency does not raise the valve
  target. 0.1.227 also stopped house demand and the fireplace dump while
  supply sat above that target; 0.1.229 takes that gate off those two,
  because the mixer then closes and waits for the pump.
- 0.1.229: pump overheat stop is 48 °C, the mixer hard limit, above the UI
  valve maximum of 45 °C. The stored floor_hot_limit_c key stays 45 so an
  already-armed config does not disarm. A supply of 45 °C (the user's
  valve target, AKU 45.9) must not kill _5.
- 0.1.230: a single sample at 48 °C no longer drops _5. The stop latches
  only after 60 s continuously at or above 48 °C and releases at 46.5 °C.
  That keeps the pump on while the valve mixes an AKU of about 46 °C
  back under the 45 °C ceiling, instead of a 12 s off that makes the
  mixer run a 150 s close to 0 %.
- 0.1.231: pump logic unchanged from 0.1.230. The mixer no longer opens
  while _5 reads off under the band; it holds then closes to 0 %.
- 0.1.232: pump logic unchanged. Mixer again opens to 100 % and waits when
  short of the band (waiting at 100 % is not a fault / short_of_heat).
- 0.1.234: zigbee_pumps_local_disarm_v1 deletes disk config so cloud may
  drive _5/_6 again (emergency heat). Program sync must not re-arm while
  cloud holds the emergency flag.
- 0.1.235: Zigbee temp probes (OWON/SNZB) often keep a stable last value
  for many minutes without a new report. Regulation trusts last numeric
  value while the HA entity is online; age is telemetry + a long fuse.
- 0.1.235: portal manual override — temporary cloud drive of _5/_6 while
  R87 stays armed; confirm + timeout, then auto resume. 48 °C latch stays.
- 0.1.236: room sensor unavailable holds last house_demand (fail-safe),
  instead of dropping demand to OFF / cold house.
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
from zoneinfo import ZoneInfo

UUID = "014a0d23-d440-4131-abb4-28a860595043"
SERIAL = "F800711-TNG-00013"
IEEE = "08:fd:52:ff:fe:07:87:d9"
REGISTRY = "ac89cb802d360fa4d08b89ea31673f76"
FLOOR_PUMP = "switch.sonoff_mini_zb2gs_spinac_5"
FIRE_PUMP = "switch.sonoff_mini_zb2gs_spinac_6"
FLOOR_SENSOR = "sensor.owon_ths317_et_4"
FIRE_SENSOR = "sensor.sonoff_snzb_02ld_3"
BUFFER_SENSOR = "sensor.sonoff_snzb_02ld"
ROOM_SENSOR = "sensor.ewelink_snzb_02p_teplota"
EMERGENCY_HYSTERESIS_C = 2.0
VALVE_DEADBAND_C = 0.5
ROOM_IEEE = "f0:44:d3:ff:fe:bf:48:ae"
CONFIG_PATH = Path("/config/f47_00013_local_pumps_r87.json")
STATUS_PATH = Path("/config/f47_00013_local_pumps_r87_status.json")
STATE_PATH = Path("/config/f47_00013_local_pumps_r87_state.json")
OVERRIDE_PATH = Path("/config/f47_00013_local_pumps_r87_manual_override.json")
CYCLE_SECONDS = 12.0
MANUAL_OVERRIDE_MODE = "local_r87_manual_override_v1"
MANUAL_OVERRIDE_TIMEOUT_S = 900.0
MANUAL_OVERRIDE_TIMEOUT_MIN_S = 60.0
MANUAL_OVERRIDE_TIMEOUT_MAX_S = 3600.0
MANUAL_OVERRIDE_ENTITIES = frozenset({FLOOR_PUMP, FIRE_PUMP})
# Stored on disk. Must stay 45 so a config armed by 0.1.226/0.1.227
# still passes _valid_config. It is also the highest valve target.
FLOOR_HOT_LIMIT_C = 45.0
# Runtime pump stop. Matches three_point_mixing_valve max_supply_c.
# The mixer comment requires the hard stop to sit above target_max 45 °C.
# Cutting _5 at 45 made the valve close (closed_waiting_pump) the moment
# supply reached a legal target, so the room got no heat.
FLOOR_OVERHEAT_C = 48.0
# One sample at the hard stop must not drop _5. The mixer needs the pump
# running so it can close a hot mix. Cut only after the supply has stayed
# at or above the stop for this long, and come back only 1.5 °C lower,
# so a slug around 48 °C cannot toggle the relay every 12 s cycle.
FLOOR_OVERHEAT_CONFIRM_S = 60.0
FLOOR_OVERHEAT_HYSTERESIS_C = 1.5
# Soft age for UI/telemetry hints only (Lacina diagnose used 300 s).
SENSOR_AGE_SOFT_S = 300.0
# Absolute fuse: reject only after this long even if HA still shows a number.
# Pre-0.1.235 MAX_SENSOR_AGE_S=300 falsely dropped R87 when Zigbee stayed
# silent at a stable temperature (OWON ~23 min, LQI good, battery full).
SENSOR_AGE_EMERGENCY_S = 6 * 3600.0
# Back-compat alias — callers/tests that still import MAX_SENSOR_AGE_S.
MAX_SENSOR_AGE_S = SENSOR_AGE_EMERGENCY_S
PRAGUE = ZoneInfo("Europe/Prague")
MODEL_LOCK = threading.Lock()
SOURCE = "local_agent_r87_ha_only_v1"
_OFFLINE_STATES = frozenset({"unavailable", "unknown", "", "none", "nan"})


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


def _valid_emergency(block) -> bool:
    """Optional AKU dump. Absent block keeps the 0.1.226 floor rule."""
    if not isinstance(block, dict):
        return False
    needed = {
        "threshold_c", "hysteresis_c", "buffer_entity",
        "valve_present", "valve_target_c", "valve_deadband_c",
    }
    if set(block) != needed:
        return False
    if type(block["threshold_c"]) is not int or not 70 <= block["threshold_c"] <= 90:
        return False
    if float(block["hysteresis_c"]) != EMERGENCY_HYSTERESIS_C:
        return False
    if type(block["valve_present"]) is not bool:
        return False
    if float(block["valve_deadband_c"]) != VALVE_DEADBAND_C:
        return False
    entity = block["buffer_entity"]
    if not isinstance(entity, str) or not entity.startswith("sensor."):
        return False
    target = block["valve_target_c"]
    if block["valve_present"]:
        if target is not None and not _valid_threshold(target, 20.0, 45.0):
            return False
    elif target is not None:
        return False
    return True


def _valid_config(data: dict, identity: dict) -> bool:
    if identity.get("device_uuid") != UUID or not isinstance(data, dict):
        return False
    expected_keys = {
        "serial", "device_uuid", "enabled", "source", "handoff",
        "floor_hot_limit_c", "heating_allowed", "house", "fireplace",
        "cycle_seconds",
    }
    present = set(data)
    if not expected_keys <= present <= expected_keys | {"buffer_emergency"}:
        return False
    if "buffer_emergency" in data and not _valid_emergency(data.get("buffer_emergency")):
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


def _override_blob() -> dict:
    raw = _load(OVERRIDE_PATH)
    return raw if isinstance(raw, dict) else {}


def _audit_append(blob: dict, *, action: str, actor: str, detail: dict | None = None) -> dict:
    entry = {
        "at": datetime.now(timezone.utc).isoformat(),
        "action": action,
        "actor": str(actor or "unknown")[:120],
    }
    if isinstance(detail, dict):
        entry["detail"] = {
            k: detail[k]
            for k in list(detail.keys())[:12]
            if type(detail[k]) in (str, int, float, bool) or detail[k] is None
        }
    audit = list(blob.get("audit") or [])
    audit.append(entry)
    blob["audit"] = audit[-40:]
    return blob


def _normalize_timeout_s(raw) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = MANUAL_OVERRIDE_TIMEOUT_S
    if not math.isfinite(value):
        value = MANUAL_OVERRIDE_TIMEOUT_S
    return max(
        MANUAL_OVERRIDE_TIMEOUT_MIN_S,
        min(MANUAL_OVERRIDE_TIMEOUT_MAX_S, value),
    )


def refresh_manual_override(*, now: datetime | None = None) -> dict:
    """Return active override blob; auto-clear when expired. No relay writes."""
    blob = _override_blob()
    if blob.get("active") is not True:
        return {"active": False}
    clock = _as_utc(now) or datetime.now(timezone.utc)
    expires = _as_utc(blob.get("expires_utc"))
    if expires is None or clock >= expires:
        cleared = dict(blob)
        cleared["active"] = False
        cleared["expired_utc"] = clock.isoformat()
        cleared["cleared_reason"] = "timeout"
        _audit_append(cleared, action="auto_exit_timeout", actor="agent")
        _atomic(OVERRIDE_PATH, cleared)
        _status(
            status="manual_override_expired",
            manual_override_active=False,
            cloud_commands_refused=True,
            note="manual_override_timeout_resume_r87",
        )
        return {"active": False, "expired": True, "previous": cleared}
    remaining = max(0.0, (expires - clock).total_seconds())
    return {
        "active": True,
        "remaining_s": round(remaining, 1),
        "expires_utc": expires.isoformat(),
        "entered_utc": blob.get("entered_utc"),
        "timeout_s": blob.get("timeout_s"),
        "actor": blob.get("actor"),
        "note": blob.get("note"),
        "audit": list(blob.get("audit") or [])[-5:],
    }


def manual_override_active(identity: dict | None = None) -> bool:
    if identity is not None and identity.get("device_uuid") != UUID:
        return False
    return refresh_manual_override().get("active") is True


def enter_manual_override(*, identity: dict, payload: dict) -> dict:
    """Portal/cloud: pause R87 actuation, allow zigbee_switch_set on _5/_6.

    Keeps armed config on disk (unlike disarm). Requires explicit confirm=true.
    """
    require(identity.get("device_uuid") == UUID, "wrong_device")
    require(isinstance(payload, dict), "override_payload_invalid")
    require(payload.get("serial") == SERIAL, "override_serial_invalid")
    require(payload.get("mode") == MANUAL_OVERRIDE_MODE, "override_mode_invalid")
    require(payload.get("confirm") is True, "override_confirm_required")
    require(is_armed(identity), "not_armed")
    timeout_s = _normalize_timeout_s(payload.get("timeout_s", MANUAL_OVERRIDE_TIMEOUT_S))
    actor = str(payload.get("actor") or payload.get("requested_by") or "portal")[:120]
    note = str(payload.get("note") or "")[:240]
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=timeout_s)
    with MODEL_LOCK:
        blob = {
            "schema": 1,
            "active": True,
            "mode": MANUAL_OVERRIDE_MODE,
            "entered_utc": now.isoformat(),
            "expires_utc": expires.isoformat(),
            "timeout_s": timeout_s,
            "actor": actor,
            "note": note,
            "entities": sorted(MANUAL_OVERRIDE_ENTITIES),
            "audit": [],
        }
        _audit_append(blob, action="enter", actor=actor, detail={"timeout_s": timeout_s, "note": note})
        _atomic(OVERRIDE_PATH, blob)
        _status(
            status="manual_override",
            manual_override_active=True,
            manual_override_remaining_s=timeout_s,
            manual_override_expires_utc=expires.isoformat(),
            manual_override_actor=actor,
            cloud_commands_refused=False,
            note="portal_manual_override_entered",
        )
    return {
        "status": "manual_override_active",
        "actuation": False,
        "runtime": "manual_override",
        "cloud_commands_refused": False,
        "timeout_s": timeout_s,
        "expires_utc": expires.isoformat(),
        "actor": actor,
        "r87_armed": True,
    }


def exit_manual_override(*, identity: dict, payload: dict | None = None) -> dict:
    """End override early; R87 cycle resumes on next tick."""
    require(identity.get("device_uuid") == UUID, "wrong_device")
    body = payload if isinstance(payload, dict) else {}
    require(body.get("serial") == SERIAL, "override_serial_invalid")
    require(
        body.get("mode") in (MANUAL_OVERRIDE_MODE, "local_r87_manual_override_exit_v1"),
        "override_mode_invalid",
    )
    actor = str(body.get("actor") or body.get("requested_by") or "portal")[:120]
    with MODEL_LOCK:
        blob = _override_blob()
        was = blob.get("active") is True
        blob = dict(blob) if blob else {"schema": 1}
        blob["active"] = False
        blob["exited_utc"] = datetime.now(timezone.utc).isoformat()
        blob["cleared_reason"] = "explicit_exit"
        _audit_append(blob, action="exit", actor=actor)
        _atomic(OVERRIDE_PATH, blob)
        _status(
            status="manual_override_exited",
            manual_override_active=False,
            cloud_commands_refused=True,
            note="portal_manual_override_exit_resume_r87",
            actor=actor,
        )
    return {
        "status": "manual_override_exited" if was else "already_auto",
        "actuation": False,
        "runtime": "local_ha_only",
        "cloud_commands_refused": True,
        "r87_armed": is_armed(identity),
        "was_active": was,
    }


def record_manual_switch_audit(
    *,
    identity: dict,
    entity_id: str,
    desired_on: bool,
    actor: str = "cloud",
) -> None:
    """Append audit when cloud zigbee_switch_set lands during override."""
    if identity.get("device_uuid") != UUID:
        return
    if entity_id not in MANUAL_OVERRIDE_ENTITIES:
        return
    with MODEL_LOCK:
        blob = _override_blob()
        if blob.get("active") is not True:
            return
        _audit_append(
            blob,
            action="switch_set",
            actor=actor,
            detail={"entity_id": entity_id, "on": bool(desired_on)},
        )
        _atomic(OVERRIDE_PATH, blob)


def owns_outputs(identity: dict) -> bool:
    """Cloud zigbee_switch_set on _5/_6 refused while R87 armed *and* not overridden.

    Manual override keeps the armed config but releases cloud refuse so portal
    can drive pumps with a timeout. Disarm still deletes ownership entirely.
    """
    if identity.get("device_uuid") != UUID:
        return False
    if not is_armed(identity):
        return False
    if manual_override_active(identity):
        return False
    return True


def disarm(*, identity: dict, payload: dict | None = None) -> dict:
    """Cloud emergency: drop local R87 ownership. No relay writes.

    Deletes the armed config (+ status/state). After this returns,
    owns_outputs() is false so zigbee_switch_set on _5/_6 is allowed again.
    Idempotent when already disarmed. Also clears any manual override.
    """
    require(identity.get("device_uuid") == UUID, "wrong_device")
    body = payload if isinstance(payload, dict) else {}
    require(body.get("serial") == SERIAL, "disarm_serial_invalid")
    require(body.get("mode") == "local_r87_disarm_v1", "disarm_mode_invalid")
    require(body.get("handoff") == "cloud_emergency_manual", "disarm_handoff_invalid")
    was_armed = is_armed(identity)
    with MODEL_LOCK:
        for path in (CONFIG_PATH, STATE_PATH, OVERRIDE_PATH):
            try:
                path.unlink(missing_ok=True)
            except TypeError:
                if path.exists():
                    path.unlink()
        _status(
            status="disarmed",
            cloud_commands_refused=False,
            manual_override_active=False,
            note="cloud_emergency_manual_disarm",
            was_armed=was_armed,
        )
    return {
        "status": "disarmed" if was_armed else "already_disarmed",
        "actuation": False,
        "runtime": "cloud_manual_allowed",
        "cloud_commands_refused": False,
        "was_armed": was_armed,
    }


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
        "buffer_emergency": raw.get("buffer_emergency"),
        "supply_allows_emergency": raw.get("supply_allows_emergency"),
        "floor_overheat_latched": bool(raw.get("floor_overheat_latched")),
        "floor_hot_since": raw.get("floor_hot_since"),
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


def _entity_online(obj: dict) -> bool:
    """HA entity is available for regulation (not unavailable/unknown)."""
    raw = str(obj.get("state") or "").strip().lower()
    return raw not in _OFFLINE_STATES


def _sensor_stamp_age(obj: dict, *, max_age: float | None = None):
    """Freshest HA stamp within *max_age* (default: emergency fuse).

    SNZB fireplace often omits last_reported or leaves it stale while
    last_updated is current. Zigbee temp probes also keep a stable last
    value for many minutes without a new report — age alone must not
    discard an online numeric reading (0.1.235).
    """
    limit = SENSOR_AGE_EMERGENCY_S if max_age is None else float(max_age)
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
        if age < -60:
            continue
        if age > limit:
            continue
        clamped = max(0.0, age)
        if best_age is None or clamped < best_age:
            best_age = clamped
            best_stamp = stamp
    return best_stamp, best_age


def _raw_sensor_ages(obj: dict) -> list[float]:
    ages: list[float] = []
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
        ages.append((datetime.now(timezone.utc) - stamp).total_seconds())
    return ages


def _sensor(read, entity: str):
    """Return (value_c, age_s) or (None, reason).

    Primary gate: valid last numeric value + entity online in HA.
    Age is returned for telemetry; only the long emergency fuse rejects.
    """
    try:
        obj = _read_entity(read, entity)
    except LocalSafetyStop:
        return None, "sensor_invalid"
    if not _entity_online(obj):
        return None, "sensor_offline"
    try:
        value = float(obj.get("state"))
    except (TypeError, ValueError, OverflowError):
        return None, "sensor_invalid"
    if not math.isfinite(value) or value < -20 or value > 120:
        return None, "sensor_out_of_range"
    stamp, age = _sensor_stamp_age(obj)
    if stamp is not None and age is not None:
        return float(value), round(age, 1)
    raw_ages = [a for a in _raw_sensor_ages(obj) if a >= -60]
    if raw_ages and min(raw_ages) > SENSOR_AGE_EMERGENCY_S:
        return None, "sensor_stale"
    # Online numeric with no usable stamp: accept; age unknown for telemetry.
    if not raw_ages:
        return float(value), None
    return None, "sensor_stale"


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
        # 0.1.236 fail-safe: hold last demand (like fireplace), do not drop
        # to OFF when Zigbee room entity goes unavailable/unknown.
        if previous_demand is None:
            return None, "house_sensor_unavailable"
        return bool(previous_demand), "house_sensor_hold"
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


def decide_buffer_emergency(*, buffer_c, buffer_ok: bool, threshold_c, previous):
    """AKU dump. Starts only above the threshold. Clears at threshold−2 °C."""
    if threshold_c is None:
        return False, "buffer_emergency_off"
    if not buffer_ok or buffer_c is None:
        if previous is None:
            return False, "buffer_sensor_unknown"
        return bool(previous), "buffer_sensor_hold"
    limit = float(threshold_c)
    if float(buffer_c) > limit:
        return True, "buffer_emergency_on"
    if float(buffer_c) <= limit - EMERGENCY_HYSTERESIS_C:
        return False, "buffer_emergency_off"
    if previous is None:
        return False, "buffer_emergency_hysteresis_unknown"
    return bool(previous), "buffer_emergency_hysteresis_hold"


def pump_overheat_c(floor_hot_limit_c: float) -> float:
    """Effective _5 stop. Legacy stored 45 °C maps to the mixer hard limit."""
    configured = float(floor_hot_limit_c)
    if configured <= FLOOR_HOT_LIMIT_C:
        return FLOOR_OVERHEAT_C
    return configured


def _as_utc(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    return None


def resolve_floor_overheat(
    *,
    floor_c,
    sensor_ok: bool,
    floor_hot_limit_c: float,
    previous_latched: bool,
    hot_since,
    now: datetime,
):
    """Latch _5 off only after a sustained overheat, with a return gap.

    A single sample at the stop used to drop the relay. The mixer then
    treated that as pump-off and drove the valve to 0 % for 150 s. Supply
    fell, the pump came back, and the valve opened from closed. AKU near
    46 °C with a 45 °C valve target made that loop.
    """
    line = pump_overheat_c(floor_hot_limit_c)
    release = line - FLOOR_OVERHEAT_HYSTERESIS_C
    since = _as_utc(hot_since)
    now_utc = _as_utc(now) or datetime.now(timezone.utc)
    if not sensor_ok or floor_c is None:
        return bool(previous_latched), since, "floor_overheat_sensor_hold"
    supply = float(floor_c)
    if supply >= line:
        started = since or now_utc
        elapsed = (now_utc - started).total_seconds()
        if elapsed >= FLOOR_OVERHEAT_CONFIRM_S:
            return True, started, "floor_hot_sustained"
        return False, started, "floor_hot_confirming"
    if supply <= release:
        return False, None, "floor_overheat_released"
    if previous_latched:
        return True, since, "floor_overheat_hysteresis"
    return False, None, "floor_below_stop"


def supply_allows_emergency(
    *,
    valve_present: bool,
    supply_c,
    supply_ok: bool,
    valve_target_c,
    deadband_c: float,
    previous_allows,
):
    """Gate for the AKU emergency add only. No valve → allow.

    House demand and the fireplace dump do not use this. Stopping _5
    because supply is a little above the valve target makes the mixer
    close and wait, so the valve can no longer mix the water down.
    Emergency still returns only at target−deadband, so a jittering
    AKU dump does not toggle _5 on every 12 s cycle.
    """
    if not valve_present:
        return True, "no_valve"
    if not supply_ok or supply_c is None or valve_target_c is None:
        return False, "supply_unproven"
    target = float(valve_target_c)
    supply = float(supply_c)
    if supply > target:
        return False, "supply_above_target"
    if supply <= target - float(deadband_c):
        return True, "supply_below_deadband"
    if previous_allows is False:
        return False, "supply_deadband_hold"
    return True, "supply_at_or_below_target"


def decide_floor_pump(
    *,
    house_demand,
    fire_demand,
    floor_c,
    floor_hot_limit_c: float,
    heating_allowed: bool,
    sensor_ok: bool,
    emergency: bool = False,
    supply_allows: bool = True,
    valve_ceiling: bool = False,
    overheat_latched: bool | None = None,
):
    """R87 floor pump.

    House demand or fireplace dump, off only at the mixer hard limit
    (48 °C when the stored key is still 45). The valve target does not
    stop those two: the mixer regulates supply while _5 runs, and it
    closes to wait when _5 is off. Emergency may add ON only while
    supply is at or under the valve target. It does not lift that target.
    A missing floor sensor never commands ON.
    """
    house = bool(house_demand) if house_demand is not None else False
    fire = bool(fire_demand) if fire_demand is not None else False
    if not sensor_ok or floor_c is None:
        if house_demand is False and fire_demand is False and not emergency:
            return False, "floor_idle_without_sensor", False
        if heating_allowed is False:
            return False, "floor_heating_blocked", False
        return None, "floor_sensor_hold", False
    if overheat_latched is None:
        floor_hot = (
            sensor_ok
            and floor_c is not None
            and floor_c >= pump_overheat_c(floor_hot_limit_c)
        )
    else:
        floor_hot = bool(overheat_latched)
    above_valve = bool(valve_ceiling) and not bool(supply_allows)
    existing_want = (
        bool(heating_allowed) and (not floor_hot) and (house or fire)
    )
    emergency_add = (
        bool(emergency) and bool(supply_allows) and bool(heating_allowed) and (not floor_hot)
    )
    want = existing_want or emergency_add
    if floor_hot:
        reason = "floor_hot_limit"
    elif not heating_allowed:
        reason = "floor_heating_blocked"
    elif existing_want:
        reason = "floor_demand"
    elif emergency_add:
        reason = "buffer_emergency_dump"
    elif above_valve:
        reason = "floor_above_valve_target"
    else:
        reason = "floor_idle"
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
    buffer_c=None,
    buffer_ok: bool = False,
    buffer_threshold_c=None,
    previous_buffer_emergency=None,
    valve_present: bool = False,
    valve_target_c=None,
    valve_deadband_c: float = VALVE_DEADBAND_C,
    previous_supply_allows=None,
    now_utc: datetime | None = None,
    previous_overheat_latched: bool = False,
    floor_hot_since=None,
) -> dict:
    """Pure R87 decision snapshot — comparable to VPS worker wants[].

    A known valve target gates only the AKU emergency add (deadband
    0.5 °C). House demand and the fireplace dump stay on so the mixer
    can hold that target. The pump stops at 48 °C. Emergency does not
    raise the valve target.
    """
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
    emergency, emergency_reason = decide_buffer_emergency(
        buffer_c=buffer_c,
        buffer_ok=buffer_ok,
        threshold_c=buffer_threshold_c,
        previous=previous_buffer_emergency,
    )
    allows, allows_reason = supply_allows_emergency(
        valve_present=valve_present,
        supply_c=floor_c,
        supply_ok=floor_ok,
        valve_target_c=valve_target_c,
        deadband_c=valve_deadband_c,
        previous_allows=previous_supply_allows,
    )
    clock = _as_utc(now_utc) or datetime.now(timezone.utc)
    overheat_latched, hot_since, overheat_reason = resolve_floor_overheat(
        floor_c=floor_c,
        sensor_ok=floor_ok,
        floor_hot_limit_c=floor_hot_limit_c,
        previous_latched=bool(previous_overheat_latched),
        hot_since=floor_hot_since,
        now=clock,
    )
    valve_ceiling = bool(valve_present) and valve_target_c is not None
    floor_on, floor_reason, floor_hot = decide_floor_pump(
        house_demand=house_demand,
        fire_demand=fire_demand,
        floor_c=floor_c,
        floor_hot_limit_c=floor_hot_limit_c,
        heating_allowed=heating_allowed,
        sensor_ok=floor_ok,
        emergency=emergency,
        supply_allows=allows,
        valve_ceiling=valve_ceiling,
        overheat_latched=overheat_latched,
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
        "floor_overheat_reason": overheat_reason,
        "floor_overheat_latched": overheat_latched,
        "floor_hot_since": hot_since.isoformat() if hot_since is not None else None,
        "buffer_emergency": emergency,
        "buffer_emergency_reason": emergency_reason,
        "supply_allows_emergency": allows,
        "supply_allows_reason": allows_reason,
        "valve_ceiling": valve_ceiling,
        "valve_target_c": valve_target_c,
        "heating_allowed": heating_allowed,
        "target_c": target,
        "active_program": phase,
        "room_c": room_c,
        "fire_c": fire_c,
        "floor_c": floor_c,
        "buffer_c": buffer_c,
    }


def _emergency_from_payload(payload: dict):
    if "buffer_emergency" not in payload:
        return None
    block = payload.get("buffer_emergency")
    if block is None:
        return None
    require(_valid_emergency(block), "buffer_emergency_invalid")
    return block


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
    buffer_emergency=None,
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
    if buffer_emergency is not None:
        cfg["buffer_emergency"] = buffer_emergency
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
    emergency = _emergency_from_payload(payload)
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
        buffer_emergency=emergency,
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
    emergency = _emergency_from_payload(payload)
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
                buffer_emergency=emergency,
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
        if "buffer_emergency" in payload:
            if emergency is None:
                cfg.pop("buffer_emergency", None)
            else:
                cfg["buffer_emergency"] = emergency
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
        override = refresh_manual_override()
        room_c, room_meta = _sensor(read, ROOM_SENSOR)
        fire_c, fire_meta = _sensor(read, FIRE_SENSOR)
        floor_c, floor_meta = _sensor(read, FLOOR_SENSOR)
        room_ok = room_c is not None
        fire_ok = fire_c is not None
        floor_ok = floor_c is not None
        st = _state()
        if override.get("active") is True:
            # Manual override: cloud may drive relays. Keep 48 °C latch safety.
            floor_relay = _relay(read, FLOOR_PUMP)
            fire_relay = _relay(read, FIRE_PUMP)
            wrote = []
            overheat_latched, hot_since, overheat_reason = resolve_floor_overheat(
                floor_c=floor_c,
                sensor_ok=floor_ok,
                floor_hot_limit_c=float(cfg["floor_hot_limit_c"]),
                previous_latched=bool(st.get("floor_overheat_latched")),
                hot_since=st.get("floor_hot_since"),
                now=datetime.now(timezone.utc),
            )
            if overheat_latched and floor_relay == "on":
                if _apply_relay(switch, FLOOR_PUMP, False, floor_relay):
                    wrote.append((FLOOR_PUMP, False))
                    floor_relay = "off"
            _save_state(
                floor_pump_on=(floor_relay == "on"),
                fire_pump_on=(fire_relay == "on"),
                floor_overheat_latched=bool(overheat_latched),
                floor_hot_since=hot_since.isoformat() if hot_since is not None else None,
                room_meta=room_meta,
                fire_meta=fire_meta,
                floor_meta=floor_meta,
                manual_override=override,
            )
            _status(
                status="manual_override",
                manual_override_active=True,
                manual_override_remaining_s=override.get("remaining_s"),
                manual_override_expires_utc=override.get("expires_utc"),
                manual_override_actor=override.get("actor"),
                cloud_commands_refused=False,
                floor_relay=floor_relay,
                fire_relay=fire_relay,
                floor_c=floor_c,
                floor_overheat_latched=bool(overheat_latched),
                floor_overheat_reason=overheat_reason,
                room_c=room_c,
                fire_c=fire_c,
            )
            return {
                "action": "manual_override",
                "runtime": "manual_override",
                "writes": [{"entity_id": e, "on": on} for e, on in wrote],
                "override": override,
                "floor_relay": floor_relay,
                "fire_relay": fire_relay,
                "sensor_ok": {"room": room_ok, "fire": fire_ok, "floor": floor_ok},
                "floor_overheat_latched": bool(overheat_latched),
            }
        block = cfg.get("buffer_emergency")
        buffer_c = None
        buffer_ok = False
        threshold = None
        valve_present = False
        valve_target = None
        if isinstance(block, dict) and _valid_emergency(block):
            buffer_c, _buffer_meta = _sensor(read, str(block["buffer_entity"]))
            buffer_ok = buffer_c is not None
            threshold = block["threshold_c"]
            valve_present = bool(block["valve_present"])
            valve_target = block["valve_target_c"]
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
            buffer_c=buffer_c,
            buffer_ok=buffer_ok,
            buffer_threshold_c=threshold,
            previous_buffer_emergency=st.get("buffer_emergency"),
            valve_present=valve_present,
            valve_target_c=valve_target,
            valve_deadband_c=VALVE_DEADBAND_C,
            previous_supply_allows=st.get("supply_allows_emergency"),
            previous_overheat_latched=bool(st.get("floor_overheat_latched")),
            floor_hot_since=st.get("floor_hot_since"),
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
            buffer_emergency=decision.get("buffer_emergency"),
            supply_allows_emergency=decision.get("supply_allows_emergency"),
            floor_overheat_latched=bool(decision.get("floor_overheat_latched")),
            floor_hot_since=decision.get("floor_hot_since"),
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
            # Armed R87 always cycles (including manual override safety/expiry).
            # owns_outputs() only gates cloud zigbee_switch_set refuse.
            if not is_armed(identity):
                refresh_manual_override()
                if OVERRIDE_PATH.exists() or CONFIG_PATH.exists():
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
