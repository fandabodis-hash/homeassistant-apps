"""F47 R172: 00013 local mixing — thin profile over three_point_mixing_valve.

Cadence targets underfloor mixing dynamics (120 s full stroke, slow thermal
feedback, default 60 s settle). NO cloud call in the control loop — cloud may
only deliver timing/setpoint config once; Agent keeps it locally. The one-time
installer enable action is distinct from regulation. HA REST/WebSocket calls
address the local HA core. Never rely on Zigbee/HA software OFF as an
independent electrical cutout.

Universal kind: three_point_mixing_valve (Agent-local). This module keeps the
exact 00013 identity, paths, and public API so existing callers and tests
regressions stay green during migration.
"""
from __future__ import annotations

import threading
from pathlib import Path

from three_point_mixing_valve import (
    KIND,
    LocalSafetyStop,
    MixingValve,
    MixingValvePaths,
    MixingValveProfile,
    PROFILE_00013,
)

UUID = PROFILE_00013.device_uuid
SERIAL = PROFILE_00013.serial
IEEE = PROFILE_00013.ieee
REGISTRY = PROFILE_00013.registry
OPEN = PROFILE_00013.open_entity
CLOSE = PROFILE_00013.close_entity
PUMP = PROFILE_00013.pump_entity
FLOOR = PROFILE_00013.supply_sensor
CONFIG_PATH = Path("/config/f47_00013_local_mixing_3s15s.json")
STATUS_PATH = Path("/config/f47_00013_local_mixing_status.json")
LAST_PULSE_PATH = Path("/config/f47_00013_local_mixing_last_pulse.json")
POSITION_PATH = Path("/config/f47_00013_local_mixing_position.json")
CALIBRATION_PATH = Path("/config/f47_00013_local_mixing_calibration.json")
PULSE_SECONDS_NEAR = PROFILE_00013.pulse_seconds_near
PULSE_SECONDS_MID = PROFILE_00013.pulse_seconds_mid
PULSE_SECONDS_FAR = PROFILE_00013.pulse_seconds_far
PULSE_SECONDS = PULSE_SECONDS_MID
PAUSE_SECONDS = PROFILE_00013.pause_seconds
TARGET_C = PROFILE_00013.default_target_c
DEADBAND_C = PROFILE_00013.deadband_c
MAX_AGE_SECONDS = PROFILE_00013.max_age_seconds
MAX_PULSES_PER_READING = PROFILE_00013.max_pulses_per_reading
MAX_SAMPLE_AGE_FOR_PULSE_SECONDS = PROFILE_00013.max_sample_age_for_pulse_seconds
MAX_FLOOR_C = PROFILE_00013.max_supply_c
STROKE_SECONDS = PROFILE_00013.stroke_seconds
CALIBRATION_SECONDS = PROFILE_00013.calibration_seconds
LEGACY_PULSE_PAUSE = (
    (3.0, 15.0),
    (5.0, 15.0),
    (PULSE_SECONDS, PAUSE_SECONDS),
)
MODEL_LOCK = threading.Lock()


def _profile() -> MixingValveProfile:
    """Build profile from module globals so tests can patch entities/constants."""
    return MixingValveProfile(
        device_uuid=UUID,
        serial=SERIAL,
        ieee=IEEE,
        registry=REGISTRY,
        open_entity=OPEN,
        close_entity=CLOSE,
        pump_entity=PUMP,
        supply_sensor=FLOOR,
        source_component_id="buffer",
        pulse_seconds_near=PULSE_SECONDS_NEAR,
        pulse_seconds_mid=PULSE_SECONDS_MID,
        pulse_seconds_far=PULSE_SECONDS_FAR,
        pulse_error_ref_c=PROFILE_00013.pulse_error_ref_c,
        pause_seconds=PAUSE_SECONDS,
        pause_seconds_near=getattr(
            PROFILE_00013, "pause_seconds_near", 60.0
        ),
        default_target_c=TARGET_C,
        deadband_c=DEADBAND_C,
        hold_band_below_c=PROFILE_00013.hold_band_below_c,
        band_edge_c=PROFILE_00013.band_edge_c,
        supply_ceiling_c=PROFILE_00013.supply_ceiling_c,
        open_limit_percent=PROFILE_00013.open_limit_percent,
        max_age_seconds=MAX_AGE_SECONDS,
        max_pulses_per_reading=MAX_PULSES_PER_READING,
        max_sample_age_for_pulse_seconds=MAX_SAMPLE_AGE_FOR_PULSE_SECONDS,
        max_supply_c=MAX_FLOOR_C,
        stroke_seconds=STROKE_SECONDS,
        calibration_seconds=CALIBRATION_SECONDS,
        legacy_pulse_pause=LEGACY_PULSE_PAUSE,
        thread_name="00013-local-servo-off-guard",
    )


def _valve() -> MixingValve:
    return MixingValve(
        profile=_profile(),
        paths=MixingValvePaths(
            config=CONFIG_PATH,
            status=STATUS_PATH,
            last_pulse=LAST_PULSE_PATH,
            position=POSITION_PATH,
            calibration=CALIBRATION_PATH,
        ),
        lock=MODEL_LOCK,
    )


def pulse_seconds_for_error(abs_delta_c: float) -> float:
    return _valve().pulse_seconds_for_error(abs_delta_c)


def pause_seconds_for_error(abs_delta_c: float) -> float:
    return _valve().pause_seconds_for_error(abs_delta_c)


def pulses_budget_for_step(on_seconds: float) -> int:
    return _valve().pulses_budget_for_step(on_seconds)


def require(ok: bool, reason: str) -> None:
    _valve().require(ok, reason)


def _atomic(path: Path, value: dict) -> None:
    _valve()._atomic(path, value)


def _load(path: Path) -> dict:
    return _valve()._load(path)


def _valid_target(raw) -> bool:
    return _valve()._valid_target(raw)


def _local_target(identity: dict) -> float:
    return _valve()._local_target(identity)


def _status(kind: str, **data) -> None:
    _valve()._status(kind, **data)


def _valid_config(data: dict, identity: dict) -> bool:
    return _valve()._valid_config(data, identity)


def is_armed(identity: dict) -> bool:
    return _valve().is_armed(identity)


def _ha():
    return _valve()._ha()


def _read_entity(read, entity) -> dict:
    return _valve()._read_entity(read, entity)


def _relay(read, entity) -> str:
    return _valve()._relay(read, entity)


def _off_verified(read) -> bool:
    return _valve()._off_verified(read)


def _floor(read):
    return _valve()._supply(read)


def _confirm_hardware(registry, devices):
    return _valve()._confirm_hardware(registry, devices)


def enable(*, identity: dict, payload: dict, read=None, registry=None, devices=None) -> dict:
    return _valve().enable(
        identity=identity,
        payload=payload,
        read=read,
        registry=registry,
        devices=devices,
    )


def disarm(*, identity: dict, payload: dict | None = None) -> dict:
    """Cloud emergency: drop local mixer ownership so cloud may drive open/close.

    Deletes the armed config file (command_worker gate uses is_armed OR
    CONFIG_PATH.exists). Sibling pulse/position files stay for diagnostics.
    Idempotent when already disarmed. Does not pulse the motor.
    """
    from datetime import datetime, timezone

    require(identity.get("device_uuid") == UUID, "wrong_device")
    body = payload if isinstance(payload, dict) else {}
    require(body.get("serial") == SERIAL, "disarm_serial_invalid")
    require(body.get("mode") == "local_mixer_disarm_v1", "disarm_mode_invalid")
    require(body.get("handoff") == "cloud_emergency_manual", "disarm_handoff_invalid")
    was_armed = is_armed(identity)
    had_config = CONFIG_PATH.exists()
    with MODEL_LOCK:
        try:
            CONFIG_PATH.unlink(missing_ok=True)
        except TypeError:
            if CONFIG_PATH.exists():
                CONFIG_PATH.unlink()
        _atomic(
            STATUS_PATH,
            {
                "status": "disarmed",
                "cloud_commands_refused": False,
                "note": "cloud_emergency_manual_disarm",
                "was_armed": was_armed,
                "updated_utc": datetime.now(timezone.utc).isoformat(),
            },
        )
    return {
        "status": "disarmed" if (was_armed or had_config) else "already_disarmed",
        "actuation": False,
        "runtime": "cloud_manual_allowed",
        "cloud_commands_refused": False,
        "was_armed": was_armed,
        "had_config": had_config,
    }


def _off_both(switch, errors: list) -> None:
    _valve()._off_both(switch, errors)


def _pulse(read, switch, entity, seconds, wait=None, monotonic=None) -> None:
    import time as _time

    v = _valve()
    return v._pulse(
        read,
        switch,
        entity,
        seconds,
        wait=_time.sleep if wait is None else wait,
        monotonic=_time.monotonic if monotonic is None else monotonic,
    )


def _cycle_unlocked(*, identity: dict, read, registry, devices, switch, wait=None, pump_off_for_s=None) -> dict:
    import time as _time

    return _valve()._cycle_unlocked(
        identity=identity,
        read=read,
        registry=registry,
        devices=devices,
        switch=switch,
        wait=_time.sleep if wait is None else wait,
        pump_off_for_s=pump_off_for_s,
    )


def cycle(*, identity: dict, read, registry, devices, switch, wait=None, pump_off_for_s=None) -> dict:
    import time as _time

    return _valve().cycle(
        identity=identity,
        read=read,
        registry=registry,
        devices=devices,
        switch=switch,
        wait=_time.sleep if wait is None else wait,
        pump_off_for_s=pump_off_for_s,
    )


def set_local_target(*, identity: dict, payload: dict, read=None) -> dict:
    return _valve().set_local_target(identity=identity, payload=payload, read=read)


def request_calibration(*, identity: dict, payload: dict) -> dict:
    return _valve().request_calibration(identity=identity, payload=payload)


def set_channel1_role(*, identity: dict, payload: dict) -> dict:
    return _valve().set_channel1_role(identity=identity, payload=payload)


def enter_manual_mode(*, identity: dict, payload: dict) -> dict:
    return _valve().enter_manual_mode(identity=identity, payload=payload)


def exit_manual_mode(*, identity: dict, payload: dict | None = None, reason: str = "manual_exit") -> dict:
    return _valve().exit_manual_mode(identity=identity, payload=payload, reason=reason)


def manual_stop(*, identity: dict, payload: dict, read=None, switch=None) -> dict:
    return _valve().manual_stop(identity=identity, payload=payload, read=read, switch=switch)


def manual_pulse(
    *,
    identity: dict,
    payload: dict,
    read=None,
    registry=None,
    devices=None,
    switch=None,
    wait=None,
) -> dict:
    import time as _time

    return _valve().manual_pulse(
        identity=identity,
        payload=payload,
        read=read,
        registry=registry,
        devices=devices,
        switch=switch,
        wait=_time.sleep if wait is None else wait,
    )


def run_forever(
    *,
    read=None,
    registry=None,
    devices=None,
    switch=None,
    sleep=None,
    load_identity=None,
    pulse_wait=None,
) -> None:
    import time as _time

    return _valve().run_forever(
        read=read,
        registry=registry,
        devices=devices,
        switch=switch,
        sleep=_time.sleep if sleep is None else sleep,
        load_identity=load_identity,
        pulse_wait=_time.sleep if pulse_wait is None else pulse_wait,
    )


# Re-export kind for schema / heartbeat consumers.
COMPONENT_KIND = KIND
