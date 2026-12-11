"""Generic Agent-local three-point mixing valve (kind: three_point_mixing_valve).

Modulating open/close relay mixer: mixes buffer/AKU supply toward a target
circuit temperature. Control loop is local HA only — never import or call cloud.

Distinct from gen2 spring-return diverter (`three_way_spring_return_diverter`).
Instance 00013 is the first profile; see f47_local_mixer_00013.py.
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence, Tuple

from mixing_valve_position import PositionPaths, ValvePositionStore


KIND = "three_point_mixing_valve"
CONTROL_LOCUS = "agent_local_only"
ACTUATION_MODE = "open_close_relays"
CURVE_POINTS = tuple(range(-20, 21, 5))
TEMP_MODES = ("constant", "equithermal")
OUTDOOR_CACHE_MAX_AGE_S = 35 * 60
# Cloud bridge may carry metadata beyond the 4 core setpoint keys.
# Timing fields are config transport only — regulation loop never calls cloud.
CLOUD_SETPOINT_OPTIONAL = {
    "control_locus",
    "cloud_target_supply_c",
    "temperature_mode",
    "curve",
    "constant_target_c",
    "outdoor_c",
    "outdoor_utc",
    "pulse_seconds",
    "pause_seconds",
    "pulse_seconds_min",
    "pulse_seconds_max",
    "pulse_error_ref_c",
}
# Safe bands for locally persisted step/pause (cloud stores; agent owns runtime).
PAUSE_SECONDS_MIN = 15.0
PAUSE_SECONDS_MAX = 300.0
PULSE_BASE_MIN = 1.0
PULSE_BASE_MAX = 6.0
PULSE_LIMIT_MIN = 0.5
PULSE_LIMIT_MAX = 8.0
PULSE_REF_MIN_C = 0.5
PULSE_REF_MAX_C = 5.0
TIMING_CONFIG_KEYS = (
    "pulse_seconds",
    "pause_seconds",
    "pulse_seconds_min",
    "pulse_seconds_max",
    "pulse_error_ref_c",
)


def _finite_temp(value, lo, hi):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n) or not lo <= n <= hi:
        return None
    return n


def interpolate_curve(curve: Mapping, outdoor_c: float) -> float | None:
    """Linear interpolate floor target from outdoor °C on fixed -20..+20 / 5 °C knots."""
    if not isinstance(curve, Mapping):
        return None
    x = min(20.0, max(-20.0, float(outdoor_c)))
    lows = [t for t in CURVE_POINTS if t <= x]
    highs = [t for t in CURVE_POINTS if t >= x]
    if not lows or not highs:
        return None
    low = max(lows)
    high = min(highs)
    y0 = _finite_temp(curve.get(str(low)), 5, 50)
    y1 = _finite_temp(curve.get(str(high)), 5, 50)
    if y0 is None or y1 is None:
        return None
    if low == high:
        return float(y0)
    return round(y0 + (y1 - y0) * (x - low) / (high - low), 1)


def valid_curve(curve) -> bool:
    if not isinstance(curve, Mapping):
        return False
    if set(str(p) for p in CURVE_POINTS) != set(curve.keys()):
        return False
    for point in CURVE_POINTS:
        if _finite_temp(curve.get(str(point)), 20, 45) is None:
            return False
    return True


@dataclass(frozen=True)
class MixingValvePaths:
    config: Path
    status: Path
    last_pulse: Path
    position: Path
    calibration: Path


@dataclass(frozen=True)
class MixingValveProfile:
    """Install-schema / Agent profile for one three_point_mixing_valve instance."""

    kind: str = KIND
    label_cs: str = "Třícestný směšovací ventil"
    generation_supported: Tuple[int, ...] = (1, 2)
    device_uuid: str = ""
    serial: str = ""
    ieee: str = ""
    registry: str = ""
    open_entity: str = ""
    close_entity: str = ""
    pump_entity: str = ""
    supply_sensor: str = ""
    outdoor_entities: Tuple[str, ...] = (
        "weather.home",
        "weather.forecast_home",
        "sensor.outdoor_temperature",
    )
    source_component_id: str = "buffer"
    # Step length: proportional to |ΔT|; near/mid/far are min/base/max defaults.
    pulse_seconds_near: float = 1.5
    pulse_seconds_mid: float = 2.5
    pulse_seconds_far: float = 4.0
    # |ΔT| (°C) at which base pulse_seconds applies (linear below/above, clamped).
    pulse_error_ref_c: float = 1.5
    # Post-step settle wait for local Zigbee supply sensor (slow underfloor).
    pause_seconds: float = 60.0
    default_target_c: float = 30.0
    deadband_c: float = 0.5
    max_age_seconds: float = 300.0
    max_pulses_per_reading: int = 3
    max_sample_age_for_pulse_seconds: float = 180.0
    max_supply_c: float = 43.0
    stroke_seconds: float = 120.0
    calibration_seconds: float = 150.0
    auto_calibrate_interval_s: float = 7 * 24 * 3600
    auto_calibrate_min_hold_s: float = 600.0
    auto_calibrate_near_closed_pct: float = 25.0
    target_min_c: float = 15.0
    target_max_c: float = 42.0
    enable_mode: str = "local_ha_only_v1"
    setpoint_mode: str = "local_setpoint_only"
    calibrate_mode: str = "local_calibrate_close_v1"
    config_source: str = "local_agent_ha_only_v1"
    legacy_pulse_pause: Tuple[Tuple[float, float], ...] = (
        (3.0, 15.0),
        (5.0, 15.0),
        (2.5, 30.0),
    )
    thread_name: str = "three-point-mixing-valve-off-guard"
    control_locus: str = CONTROL_LOCUS
    actuation_mode: str = ACTUATION_MODE
    bindings_roles: Tuple[str, ...] = (
        "servo_open",
        "servo_close",
        "supply_temperature",
        "circuit_pump",
    )

    @property
    def pulse_seconds(self) -> float:
        return self.pulse_seconds_mid


@dataclass
class MixingValve:
    """Parameterized local mixer. All I/O is injected; no cloud imports."""

    profile: MixingValveProfile
    paths: MixingValvePaths
    lock: threading.Lock = field(default_factory=threading.Lock)

    def position_store(self) -> ValvePositionStore:
        p = self.profile
        return ValvePositionStore(
            PositionPaths(
                position=self.paths.position, calibration=self.paths.calibration
            ),
            stroke_seconds=p.stroke_seconds,
            calibration_seconds=p.calibration_seconds,
            auto_interval_s=p.auto_calibrate_interval_s,
            auto_min_hold_s=p.auto_calibrate_min_hold_s,
            auto_near_closed_pct=p.auto_calibrate_near_closed_pct,
            atomic_writer=self._atomic,
            loader=self._load,
        )

    def _finite_seconds(self, raw, lo: float, hi: float) -> float | None:
        try:
            n = float(raw)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(n) or not lo <= n <= hi:
            return None
        return float(n)

    def timing_from_config(self, config: dict | None = None) -> dict:
        """Local persisted step/pause (cloud may deliver once; loop never fetches)."""
        p = self.profile
        cfg = config if isinstance(config, dict) else self._load(self.paths.config)
        base = self._finite_seconds(
            cfg.get("pulse_seconds"), PULSE_BASE_MIN, PULSE_BASE_MAX
        )
        if base is None:
            base = float(p.pulse_seconds)
        pause = self._finite_seconds(
            cfg.get("pause_seconds"), PAUSE_SECONDS_MIN, PAUSE_SECONDS_MAX
        )
        if pause is None:
            pause = float(p.pause_seconds)
        pmin = self._finite_seconds(
            cfg.get("pulse_seconds_min"), PULSE_LIMIT_MIN, PULSE_LIMIT_MAX
        )
        if pmin is None:
            pmin = float(p.pulse_seconds_near)
        pmax = self._finite_seconds(
            cfg.get("pulse_seconds_max"), PULSE_LIMIT_MIN, PULSE_LIMIT_MAX
        )
        if pmax is None:
            pmax = float(p.pulse_seconds_far)
        if pmax < pmin:
            pmax = pmin
        # Keep base inside [min, max] so proportional clamp is consistent.
        base = min(pmax, max(pmin, base))
        ref = self._finite_seconds(
            cfg.get("pulse_error_ref_c"), PULSE_REF_MIN_C, PULSE_REF_MAX_C
        )
        if ref is None:
            ref = float(p.pulse_error_ref_c)
        return {
            "pulse_seconds": round(base, 2),
            "pause_seconds": round(pause, 1),
            "pulse_seconds_min": round(pmin, 2),
            "pulse_seconds_max": round(pmax, 2),
            "pulse_error_ref_c": round(ref, 2),
        }

    def pulse_seconds_for_error(
        self, abs_delta_c: float, timing: dict | None = None
    ) -> float:
        """Proportional step: clamp(min, base * |ΔT| / ref, max)."""
        t = timing if isinstance(timing, dict) else self.timing_from_config()
        try:
            err = abs(float(abs_delta_c))
        except (TypeError, ValueError):
            err = 0.0
        if not math.isfinite(err):
            err = 0.0
        ref = max(0.1, float(t["pulse_error_ref_c"]))
        raw = float(t["pulse_seconds"]) * (err / ref)
        lo = float(t["pulse_seconds_min"])
        hi = float(t["pulse_seconds_max"])
        return round(min(hi, max(lo, raw)), 2)

    def pause_seconds_runtime(self, config: dict | None = None) -> float:
        return float(self.timing_from_config(config)["pause_seconds"])

    def require(self, ok: bool, reason: str) -> None:
        if not ok:
            raise LocalSafetyStop(reason)

    def _atomic(self, path: Path, value: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as out:
            json.dump(value, out, ensure_ascii=False, sort_keys=True)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def _load(self, path: Path) -> dict:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _valid_target(self, raw) -> bool:
        p = self.profile
        return (
            type(raw) in (float, int)
            and math.isfinite(raw)
            and p.target_min_c <= raw <= p.target_max_c
        )

    def _canonical_armed_config(self, target_c: float | None = None) -> dict:
        p = self.profile
        return {
            "serial": p.serial,
            "device_uuid": p.device_uuid,
            "enabled": True,
            "target_c": p.default_target_c if target_c is None else float(target_c),
            "pulse_seconds": p.pulse_seconds,
            "pause_seconds": p.pause_seconds,
            "pulse_seconds_min": p.pulse_seconds_near,
            "pulse_seconds_max": p.pulse_seconds_far,
            "pulse_error_ref_c": p.pulse_error_ref_c,
            "source": p.config_source,
            "kind": KIND,
        }

    def _timing_fields_ok(self, data: dict) -> bool:
        """Validate optional timing keys; missing keys use profile defaults later."""
        if not isinstance(data, dict):
            return False
        present = {k: data[k] for k in TIMING_CONFIG_KEYS if k in data}
        if not present:
            return True
        # Reject non-finite / out of band when present.
        try:
            timing = self.timing_from_config({**self._canonical_armed_config(), **present})
        except Exception:
            return False
        # Re-check declared values round-trip into the same band.
        if "pulse_seconds" in present and self._finite_seconds(
            present["pulse_seconds"], PULSE_BASE_MIN, PULSE_BASE_MAX
        ) is None:
            return False
        if "pause_seconds" in present and self._finite_seconds(
            present["pause_seconds"], PAUSE_SECONDS_MIN, PAUSE_SECONDS_MAX
        ) is None:
            return False
        if "pulse_seconds_min" in present and self._finite_seconds(
            present["pulse_seconds_min"], PULSE_LIMIT_MIN, PULSE_LIMIT_MAX
        ) is None:
            return False
        if "pulse_seconds_max" in present and self._finite_seconds(
            present["pulse_seconds_max"], PULSE_LIMIT_MIN, PULSE_LIMIT_MAX
        ) is None:
            return False
        if "pulse_error_ref_c" in present and self._finite_seconds(
            present["pulse_error_ref_c"], PULSE_REF_MIN_C, PULSE_REF_MAX_C
        ) is None:
            return False
        if timing["pulse_seconds_max"] < timing["pulse_seconds_min"]:
            return False
        return True

    def _valid_config(self, data: dict, identity: dict) -> bool:
        p = self.profile
        if identity.get("device_uuid") != p.device_uuid or not isinstance(data, dict):
            return False
        if not self._valid_target(data.get("target_c")):
            return False
        if not self._timing_fields_ok(data):
            return False
        copy = dict(data)
        # kind is optional for legacy 00013 configs written before this module.
        copy.pop("kind", None)
        mode = copy.pop("temperature_mode", "constant")
        curve = copy.pop("curve", None)
        copy.pop("outdoor_cache_c", None)
        copy.pop("outdoor_cache_utc", None)
        # Timing is configurable within safe bands (not identity equality).
        for key in TIMING_CONFIG_KEYS:
            copy.pop(key, None)
        if mode not in TEMP_MODES:
            return False
        if mode == "equithermal" and not valid_curve(curve):
            return False
        if mode == "constant" and curve is not None and not valid_curve(curve):
            return False
        copy["target_c"] = p.default_target_c
        expected = self._canonical_armed_config()
        expected.pop("kind", None)
        for key in TIMING_CONFIG_KEYS:
            expected.pop(key, None)
        return copy == expected

    def is_armed(self, identity: dict) -> bool:
        return self._valid_config(self._load(self.paths.config), identity)

    def _read_outdoor_entity(self, read, entity_id: str):
        try:
            obj = read(entity_id)
        except Exception:
            return None
        if not isinstance(obj, dict):
            return None
        if str(entity_id).startswith("weather."):
            attrs = obj.get("attributes") if isinstance(obj.get("attributes"), dict) else {}
            raw = attrs.get("temperature")
        else:
            raw = obj.get("state")
        value = _finite_temp(raw, -60, 60)
        if value is None:
            return None
        stamp_raw = obj.get("last_reported") or obj.get("last_updated")
        age = None
        if stamp_raw:
            try:
                stamp = datetime.fromisoformat(str(stamp_raw).replace("Z", "+00:00"))
                if stamp.tzinfo is not None:
                    age = (datetime.now(timezone.utc) - stamp).total_seconds()
            except (TypeError, ValueError, OverflowError):
                age = None
        if age is not None and (age < -30 or age > OUTDOOR_CACHE_MAX_AGE_S):
            return None
        return value

    def _outdoor(self, config: dict, read) -> tuple[float | None, str | None]:
        if read is not None:
            for entity in self.profile.outdoor_entities:
                value = self._read_outdoor_entity(read, entity)
                if value is not None:
                    return value, "ha_entity:" + entity
        cache = _finite_temp(config.get("outdoor_cache_c"), -60, 60)
        stamp_raw = config.get("outdoor_cache_utc")
        if cache is None or not isinstance(stamp_raw, str):
            return None, "outdoor_unavailable"
        try:
            stamp = datetime.fromisoformat(stamp_raw.replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - stamp).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None, "outdoor_cache_invalid"
        if stamp.tzinfo is None or age < -30 or age > OUTDOOR_CACHE_MAX_AGE_S:
            return None, "outdoor_cache_stale"
        return cache, "cloud_cache"

    def _effective_target(
        self, identity: dict, read=None
    ) -> tuple[float | None, dict]:
        """Resolve constant or equithermal target; None → cycle must hold."""
        p = self.profile
        config = self._load(self.paths.config)
        self.require(self._valid_config(config, identity), "not_armed")
        mode = config.get("temperature_mode") or "constant"
        constant = float(config["target_c"])
        meta = {
            "temperature_mode": mode,
            "constant_target_c": constant,
            "outdoor_c": None,
            "outdoor_source": None,
            "target_source": "constant",
        }
        if mode != "equithermal":
            return constant, meta
        outdoor, source = self._outdoor(config, read)
        meta["outdoor_c"] = outdoor
        meta["outdoor_source"] = source
        if outdoor is None:
            return None, meta
        raw = interpolate_curve(config.get("curve") or {}, outdoor)
        if raw is None:
            meta["target_source"] = "curve_incomplete"
            return None, meta
        clamped = max(p.target_min_c, min(p.target_max_c, float(raw)))
        # Soft agent band used by cloud bridge (20–42).
        clamped = max(20.0, min(42.0, clamped))
        meta["target_source"] = "equithermal_curve"
        meta["curve_raw_c"] = raw
        return round(clamped, 1), meta

    def _local_target(self, identity: dict, read=None) -> float:
        target, meta = self._effective_target(identity, read=read)
        if target is None:
            raise LocalSafetyStop("outdoor_unavailable_or_curve_incomplete")
        return float(target)

    def _regulation_state(self, kind: str, **data) -> str:
        """Stable UI/heartbeat label for Speciální + dashboard consumers.

        Prefer actual relay readback (ch2 OPEN / ch1 CLOSE) over plan/intent.
        """
        if kind in ("calibrating",) or data.get("calibration_active"):
            return "calibrating"
        if kind == "locked":
            return "locked"
        # Relay truth first (video: UI said Otevírá while CLOSE still ON).
        has_relays = "relay_open" in data or "relay_close" in data
        if has_relays:
            if data.get("relays_both_on") or (
                data.get("relay_open") == "on" and data.get("relay_close") == "on"
            ):
                return "fault_both_on"
            if data.get("relay_close") == "on":
                return "closing"
            if data.get("relay_open") == "on":
                return "opening"
            # both OFF → fall through (Stojí / holding / regulating)
        else:
            if data.get("motion") == "closing":
                return "closing"
            if data.get("motion") == "opening":
                return "opening"
        action = str(data.get("action") or "")
        if action.startswith("hold") or kind in ("hold", "calibrated", "armed"):
            if action in ("hold_in_band",):
                return "holding_target"
            return "holding"
        if kind in ("local_running", "pulse_active"):
            return "regulating"
        return "idle"

    def _status(self, kind: str, **data) -> None:
        p = self.profile
        config = self._load(self.paths.config)
        armed = self._valid_config(config, {"device_uuid": p.device_uuid})
        target = float(config["target_c"]) if armed else p.default_target_c
        mode = (config.get("temperature_mode") if armed else None) or "constant"
        timing = self.timing_from_config(config if armed else None)
        pos = self.position_store().telemetry()
        merged = {**pos, **data}
        if "regulation_state" not in merged:
            merged["regulation_state"] = self._regulation_state(kind, **merged)
        payload = {
            "mode": "local_ha_only",
            "status": kind,
            "kind": KIND,
            "updated_utc": datetime.now(timezone.utc).isoformat(),
            "pulse_seconds": timing["pulse_seconds"],
            "pause_seconds": timing["pause_seconds"],
            "pulse_seconds_min": timing["pulse_seconds_min"],
            "pulse_seconds_max": timing["pulse_seconds_max"],
            "pulse_error_ref_c": timing["pulse_error_ref_c"],
            "target_c": target,
            "temperature_mode": mode,
            "regulation_enabled": bool(armed and kind != "locked"),
            **merged,
        }
        self._atomic(self.paths.status, payload)

    def _ha(self):
        from zigbee_manager import (
            get_entity_state,
            get_entity_device_id,
            get_zha_devices,
            call_binary_power_output_service,
        )
        return (
            get_entity_state,
            get_entity_device_id,
            get_zha_devices,
            call_binary_power_output_service,
        )

    def _read_entity(self, read, entity) -> dict:
        obj = read(entity)
        self.require(isinstance(obj, dict), "ha_state_not_object")
        return obj

    def _relay(self, read, entity) -> str:
        val = str(self._read_entity(read, entity).get("state") or "").lower()
        self.require(val in ("on", "off"), "relay_state_unknown")
        return val

    def _relay_snapshot(self, read) -> dict:
        """Actual Zigbee/HA relay states for UI + interlock (never plan/intent)."""
        p = self.profile
        try:
            open_s = self._relay(read, p.open_entity)
            close_s = self._relay(read, p.close_entity)
        except Exception:
            return {
                "relay_open": "unknown",
                "relay_close": "unknown",
                "relays_both_off": False,
                "relays_both_on": False,
                "motion": "unavailable",
            }
        if close_s == "on" and open_s != "on":
            motion = "closing"
        elif open_s == "on" and close_s != "on":
            motion = "opening"
        elif open_s == "on" and close_s == "on":
            motion = "fault_both_on"
        else:
            motion = "hold"
        return {
            "relay_open": open_s,
            "relay_close": close_s,
            "relays_both_off": open_s == "off" and close_s == "off",
            "relays_both_on": open_s == "on" and close_s == "on",
            "motion": motion,
        }

    def _off_verified(self, read) -> bool:
        snap = self._relay_snapshot(read)
        return bool(snap.get("relays_both_off"))

    def _supply(self, read):
        p = self.profile
        obj = self._read_entity(read, p.supply_sensor)
        try:
            value = float(obj.get("state"))
            stamp = datetime.fromisoformat(
                str(obj.get("last_reported") or "").replace("Z", "+00:00")
            )
            age = (datetime.now(timezone.utc) - stamp).total_seconds()
        except (TypeError, ValueError, OverflowError):
            raise LocalSafetyStop("floor_invalid")
        self.require(
            stamp.tzinfo is not None and 0 <= age <= p.max_age_seconds, "floor_stale"
        )
        self.require(
            math.isfinite(value) and 0 <= value < p.max_supply_c,
            "floor_overheat_or_invalid",
        )
        return value, round(age, 1), stamp.timestamp()

    def _confirm_hardware(self, registry, devices):
        p = self.profile
        left = registry(p.open_entity)
        right = registry(p.close_entity)
        self.require(left == p.registry and right == p.registry, "servo_registry_drift")
        matches = [
            d
            for d in devices()
            if isinstance(d, dict) and str(d.get("ieee") or "").lower() == p.ieee
        ]
        self.require(len(matches) == 1, "servo_ieee_not_unique")
        d = matches[0]
        sig = d.get("signature") or {}
        self.require(isinstance(sig, dict), "servo_signature_missing")
        self.require(
            str(sig.get("model") or d.get("model") or "") == "MINI-ZB2GS"
            and str(sig.get("manufacturer") or d.get("manufacturer") or "").upper()
            == "SONOFF",
            "servo_device_not_sonoff",
        )
        eps = sig.get("endpoints") or {}
        self.require(isinstance(eps, dict), "servo_endpoints_missing")
        for index in (1, 2):
            ep = eps.get(index, eps.get(str(index)))
            self.require(isinstance(ep, dict), "servo_endpoint_missing")
            clusters = set()
            for raw in ep.get("input_clusters") or []:
                try:
                    clusters.add(
                        int(raw, 0)
                        if isinstance(raw, str) and raw.startswith("0x")
                        else int(raw)
                    )
                except (TypeError, ValueError):
                    continue
            self.require(6 in clusters, "servo_onoff_cluster_missing")

    def enable(
        self,
        *,
        identity: dict,
        payload: dict,
        read=None,
        registry=None,
        devices=None,
    ) -> dict:
        """One-time commissioning only: NO motor ON and no cloud periodic control."""
        p = self.profile
        self.require(identity.get("device_uuid") == p.device_uuid, "wrong_device")
        expected = {
            "serial": p.serial,
            "mode": p.enable_mode,
            "target_c": p.default_target_c,
            "pulse_seconds": p.pulse_seconds,
            "pause_seconds": p.pause_seconds,
        }
        self.require(type(payload) == dict and payload == expected, "enable_payload_invalid")
        self.require(not self.paths.config.exists(), "local_configuration_already_exists")
        if read is None or registry is None or devices is None:
            read, registry, devices, _ = self._ha()
        self._confirm_hardware(registry, devices)
        self.require(self._off_verified(read), "relays_not_both_off")
        temp, age, _ = self._supply(read)
        self.require(self._relay(read, p.pump_entity) == "on", "floor_pump_not_running")
        self._status(
            "armed",
            floor_c=temp,
            sensor_age_seconds=age,
            note="read_only_preflight_complete_no_relay_command",
        )
        self._atomic(self.paths.config, self._canonical_armed_config())
        return {
            "status": "armed",
            "actuation": False,
            "runtime": "local_ha_only",
            "kind": KIND,
            "pulse_seconds": p.pulse_seconds,
            "pause_seconds": p.pause_seconds,
            "target_c": p.default_target_c,
        }

    def _off_both(self, switch, errors: list) -> None:
        """Fire-and-forget OFF both channels (order: open then close, twice)."""
        p = self.profile
        for _ in range(2):
            for entity in (p.open_entity, p.close_entity):
                try:
                    switch(entity_id=entity, desired_on=False)
                except Exception as exc:
                    errors.append(type(exc).__name__)

    def _force_both_off(
        self,
        read,
        switch,
        *,
        deadline_s: float = 2.5,
        confirm_reads: int = 2,
        gap_s: float = 0.15,
    ) -> dict:
        """Retry OFF until both channels are proven OFF (consecutive reads).

        HA can optimistically report OFF after turn_off while Zigbee stays ON —
        consecutive re-reads + repeated OFF reduce dual-channel stuck-ON races
        seen after calibration → immediate OPEN.
        """
        errors: list = []
        deadline = time.monotonic() + float(deadline_s)
        last_snap = self._relay_snapshot(read)
        # Fast path: already both OFF — still require confirm_reads, no OFF spam.
        if last_snap.get("relays_both_off"):
            ok = True
            for _ in range(max(1, int(confirm_reads))):
                try:
                    last_snap = self._relay_snapshot(read)
                    if not last_snap.get("relays_both_off"):
                        ok = False
                        break
                except Exception:
                    ok = False
                    break
                time.sleep(min(0.05, gap_s))
            if ok:
                return last_snap
        while time.monotonic() < deadline:
            if last_snap.get("relays_both_on"):
                # Hard interlock: never leave both energized.
                self._off_both(switch, errors)
            self._off_both(switch, errors)
            time.sleep(gap_s)
            ok = True
            for _ in range(max(1, int(confirm_reads))):
                try:
                    last_snap = self._relay_snapshot(read)
                    if not last_snap.get("relays_both_off"):
                        ok = False
                        break
                except Exception:
                    ok = False
                    break
                time.sleep(0.15)
            if ok and not errors:
                return last_snap
            # OFF raised (optimistic HA) or readback not yet both OFF — keep retrying.
        if errors:
            raise LocalSafetyStop("off_command_failed")
        raise LocalSafetyStop("off_readback_unproven")

    def _pulse(
        self,
        read,
        switch,
        entity,
        seconds,
        wait=time.sleep,
        monotonic=time.monotonic,
    ) -> None:
        p = self.profile
        self.require(entity in (p.open_entity, p.close_entity), "wrong_direction")
        self.require(
            type(seconds) in (float, int) and math.isfinite(seconds),
            "pulse_seconds_invalid",
        )
        timing = self.timing_from_config()
        self.require(
            float(timing["pulse_seconds_min"])
            <= float(seconds)
            <= float(timing["pulse_seconds_max"]),
            "pulse_seconds_out_of_band",
        )
        # Dead-time / interlock: force both OFF before any ON (never dual-ON).
        pre = self._force_both_off(read, switch)
        opposite = (
            p.close_entity if entity == p.open_entity else p.open_entity
        )
        stopped = threading.Event()
        watchdog_used = threading.Event()
        interlock_trip = threading.Event()
        off_errors: list = []
        on_seconds = float(seconds)
        direction = "open" if entity == p.open_entity else "close"

        def watchdog():
            # Hard max ON: pulse length + small margin; always OFF both.
            if not stopped.wait(on_seconds + 1.5):
                watchdog_used.set()
                self._off_both(switch, off_errors)

        def interlock_watch():
            # During ON, opposite channel must stay OFF.
            while not stopped.is_set():
                try:
                    snap = self._relay_snapshot(read)
                    if snap.get("relays_both_on") or snap.get(
                        "relay_open" if opposite == p.open_entity else "relay_close"
                    ) == "on":
                        interlock_trip.set()
                        self._off_both(switch, off_errors)
                        stopped.set()
                        return
                except Exception:
                    pass
                if stopped.wait(0.25):
                    return

        guard = threading.Thread(
            target=watchdog, name=p.thread_name, daemon=True
        )
        lock_guard = threading.Thread(
            target=interlock_watch, name=p.thread_name + "-interlock", daemon=True
        )
        pre_ui = {k: v for k, v in pre.items() if k != "motion"}
        self._status(
            "pulse_active",
            direction=direction,
            seconds=on_seconds,
            regulation_state="opening" if direction == "open" else "closing",
            motion=("opening" if direction == "open" else "closing"),
            **pre_ui,
        )
        guard.start()
        lock_guard.start()
        problem = None
        try:
            switch(entity_id=entity, desired_on=True)
            # Full pulse wait (tests assert on_seconds). Interlock thread can OFF early.
            wait(on_seconds)
        except BaseException as exc:
            problem = exc
        finally:
            stopped.set()
            # Catch dual-ON even if interlock thread lost the race with instant wait().
            try:
                mid = self._relay_snapshot(read)
                opp_key = "relay_open" if opposite == p.open_entity else "relay_close"
                if mid.get("relays_both_on") or mid.get(opp_key) == "on":
                    interlock_trip.set()
            except Exception:
                pass
            off_problem = None
            try:
                post = self._force_both_off(read, switch, deadline_s=3.0)
                proven = True
            except LocalSafetyStop as off_exc:
                proven = False
                post = self._relay_snapshot(read)
                off_problem = off_exc
                self._off_both(switch, off_errors)
            guard.join(timeout=2.0)
            lock_guard.join(timeout=1.0)
        self.require(problem is None, "pulse_on_or_wait_failed")
        self.require(not interlock_trip.is_set(), "relay_interlock_opposite_on")
        if off_problem is not None:
            raise off_problem
        self.require(proven, "off_readback_unproven")
        self.require(not off_errors, "off_command_failed")
        self.require(not watchdog_used.is_set(), "off_watchdog_required")
        self.position_store().apply_pulse(direction, on_seconds)
        # Publish post-pulse relay truth (both OFF → Stojí).
        post_ui = {k: v for k, v in post.items() if k != "motion"}
        self._status(
            "local_running",
            action=direction,
            seconds=on_seconds,
            motion=post.get("motion") or "hold",
            **post_ui,
        )

    def _cycle_unlocked(
        self, *, identity: dict, read, registry, devices, switch, wait=time.sleep
    ) -> dict:
        p = self.profile
        target, target_meta = self._effective_target(identity, read=read)
        if target is None:
            store = self.position_store()
            store.note_hold_in_band(False)
            self._status(
                "hold",
                reason="outdoor_unavailable_or_curve_incomplete",
                **{k: v for k, v in target_meta.items() if v is not None},
            )
            return {
                "action": "hold_outdoor_unavailable",
                **target_meta,
                **store.telemetry(),
            }
        self._confirm_hardware(registry, devices)
        # Soft gate: refuse cycle while energized. Pulse path still force-OFFs.
        if not self._off_verified(read):
            self._force_both_off(read, switch)
        temp, age, reported_epoch = self._supply(read)
        store = self.position_store()
        if self._relay(read, p.pump_entity) != "on":
            store.note_hold_in_band(False)
            return {
                "action": "hold_pump_off",
                "temperature_c": temp,
                "sensor_age_seconds": age,
                "target_c": target,
                **target_meta,
                **store.telemetry(),
            }
        delta = temp - target
        if abs(delta) <= p.deadband_c:
            store.note_hold_in_band(True)
            return {
                "action": "hold_in_band",
                "temperature_c": temp,
                "sensor_age_seconds": age,
                "target_c": target,
                **target_meta,
                **store.telemetry(),
            }
        store.note_hold_in_band(False)
        if age > p.max_sample_age_for_pulse_seconds:
            return {
                "action": "hold_sensor_too_old_for_pulse",
                "temperature_c": temp,
                "sensor_age_seconds": age,
                "target_c": target,
                "max_pulse_sample_age_s": p.max_sample_age_for_pulse_seconds,
                **target_meta,
            }
        direction = "close" if delta > 0 else "open"
        timing = self.timing_from_config()
        on_seconds = self.pulse_seconds_for_error(abs(delta), timing)
        last = self._load(self.paths.last_pulse)
        if self.paths.last_pulse.exists():
            previous = last.get("last_report_epoch")
            self.require(
                type(previous) in (float, int) and math.isfinite(previous),
                "pulse_ledger_corrupt",
            )
            if reported_epoch < previous:
                return {
                    "action": "hold_owon_report_regressed",
                    "temperature_c": temp,
                    "sensor_age_seconds": age,
                }
            if reported_epoch == previous:
                count = last.get("pulse_count", 1)
                self.require(
                    type(count) is int and 0 <= count <= p.max_pulses_per_reading,
                    "pulse_ledger_count_invalid",
                )
                if last.get("direction") != direction:
                    return {
                        "action": "hold_direction_changed_wait_new_owon",
                        "temperature_c": temp,
                        "sensor_age_seconds": age,
                    }
            else:
                count = 0
        else:
            count = 0
        if count >= p.max_pulses_per_reading:
            return {
                "action": "hold_sample_motion_budget",
                "temperature_c": temp,
                "sensor_age_seconds": age,
                "completed_pulses_on_sample": count,
                "max_pulses_per_report": p.max_pulses_per_reading,
            }
        entity = p.close_entity if delta > 0 else p.open_entity
        self._pulse(read, switch, entity, on_seconds, wait=wait)
        new_count = count + 1
        self._atomic(
            self.paths.last_pulse,
            {
                "last_report_epoch": reported_epoch,
                "direction": direction,
                "pulse_count": new_count,
                "last_target_c": target,
                "last_pulse_seconds": on_seconds,
            },
        )
        return {
            "action": direction,
            "temperature_c": temp,
            "sensor_age_seconds": age,
            "seconds": on_seconds,
            "pulse_seconds": timing["pulse_seconds"],
            "pause_seconds": timing["pause_seconds"],
            "pulse_seconds_min": timing["pulse_seconds_min"],
            "pulse_seconds_max": timing["pulse_seconds_max"],
            "pulse_error_ref_c": timing["pulse_error_ref_c"],
            "completed_pulses_on_sample": new_count,
            "max_pulses_per_report": p.max_pulses_per_reading,
            "target_c": target,
            **target_meta,
            **self.position_store().telemetry(),
        }

    def cycle(
        self, *, identity: dict, read, registry, devices, switch, wait=time.sleep
    ) -> dict:
        with self.lock:
            return self._cycle_unlocked(
                identity=identity,
                read=read,
                registry=registry,
                devices=devices,
                switch=switch,
                wait=wait,
            )

    def set_local_target(self, *, identity: dict, payload: dict, read=None) -> dict:
        """One-off configuration transport. NO relay command, NO cloud control loop.

        Accepts either:
        - legacy CAS: {serial, old_target_c, target_c, mode}
        - cloud bridge: {serial, target_c, mode, source=cloud_floor_mixing_v1, …}
          optional temperature_mode/curve/outdoor cache; ignores known metadata keys
          (uses current disk target as old; still requires armed + both OFF)
        """
        p = self.profile
        self.require(identity.get("device_uuid") == p.device_uuid, "wrong_device")
        self.require(isinstance(payload, dict), "target_payload_invalid")
        keys = set(payload)
        cloud_bridge = (
            {"serial", "target_c", "mode", "source"} <= keys
            and keys <= ({"serial", "target_c", "mode", "source"} | CLOUD_SETPOINT_OPTIONAL)
            and payload.get("source") == "cloud_floor_mixing_v1"
        )
        legacy = keys == {"serial", "old_target_c", "target_c", "mode"}
        self.require(cloud_bridge or legacy, "target_payload_invalid")
        self.require(
            payload["serial"] == p.serial and payload["mode"] == p.setpoint_mode,
            "target_scope_invalid",
        )
        self.require(self._valid_target(payload["target_c"]), "target_value_invalid")
        temp_mode = payload.get("temperature_mode", "constant")
        if temp_mode is None:
            temp_mode = "constant"
        self.require(temp_mode in TEMP_MODES, "temperature_mode_invalid")
        curve = payload.get("curve")
        if temp_mode == "equithermal":
            self.require(valid_curve(curve), "curve_invalid")
        elif curve is not None:
            self.require(valid_curve(curve), "curve_invalid")
        outdoor_cache = _finite_temp(payload.get("outdoor_c"), -60, 60)
        outdoor_utc = payload.get("outdoor_utc")
        if outdoor_cache is not None:
            self.require(isinstance(outdoor_utc, str) and outdoor_utc.strip(), "outdoor_utc_required")
        timing_patch = {k: payload[k] for k in TIMING_CONFIG_KEYS if k in payload}
        if timing_patch:
            self.require(self._timing_fields_ok(timing_patch), "timing_config_invalid")
        if read is None:
            read, *_ = self._ha()
        with self.lock:
            config = self._load(self.paths.config)
            self.require(self._valid_config(config, identity), "not_armed")
            current = float(config["target_c"])
            if legacy:
                self.require(
                    self._valid_target(payload["old_target_c"]), "previous_target_invalid"
                )
                self.require(
                    current == float(payload["old_target_c"]), "target_revision_mismatch"
                )
            self.require(self._off_verified(read), "setpoint_relays_not_both_off")
            new_target = float(payload["target_c"])
            changed = (
                current != new_target
                or config.get("temperature_mode", "constant") != temp_mode
                or (curve is not None and config.get("curve") != curve)
                or outdoor_cache is not None
                or bool(timing_patch)
            )
            if changed:
                config["target_c"] = new_target
                config["temperature_mode"] = temp_mode
                if curve is not None:
                    config["curve"] = {str(k): int(curve[str(k)]) for k in CURVE_POINTS}
                elif temp_mode == "constant":
                    config.pop("curve", None)
                if outdoor_cache is not None:
                    config["outdoor_cache_c"] = float(outdoor_cache)
                    config["outdoor_cache_utc"] = str(outdoor_utc)
                if timing_patch:
                    # Persist locally — survives restart without cloud.
                    normalized = self.timing_from_config({**config, **timing_patch})
                    config.update(normalized)
                # Preserve legacy shape: add kind only if already present / new installs.
                if "kind" not in config:
                    config["kind"] = KIND
                self.require(self._valid_config(config, identity), "setpoint_config_invalid")
                self._atomic(self.paths.config, config)
            effective, meta = self._effective_target(identity, read=read)
            previous = self._load(self.paths.status)
            status_extra = {
                "target_c": effective if effective is not None else new_target,
                "temperature_mode": temp_mode,
                "updated_utc": datetime.now(timezone.utc).isoformat(),
            }
            if meta.get("outdoor_c") is not None:
                status_extra["outdoor_c"] = meta["outdoor_c"]
            if previous.get("status") == "locked":
                previous.update(status_extra)
                self._atomic(self.paths.status, previous)
            else:
                self._status(
                    "hold",
                    reason="local_setpoint_updated_wait_owon",
                    **{k: v for k, v in status_extra.items() if k != "updated_utc"},
                )
            return {
                "action": "local_setpoint_saved",
                "target_c": new_target,
                "effective_target_c": effective,
                "old_target_c": current,
                "temperature_mode": temp_mode,
                "source": "cloud_floor_mixing_v1" if cloud_bridge else "local_cas",
                "actuation": False,
                "runtime": "local_ha_only",
                "kind": KIND,
                "motor_commands_sent": 0,
            }

    def request_calibration(self, *, identity: dict, payload: dict) -> dict:
        """Queue Agent-local CLOSE calibration (transport only; loop executes)."""
        p = self.profile
        self.require(identity.get("device_uuid") == p.device_uuid, "wrong_device")
        self.require(
            isinstance(payload, dict)
            and payload.get("serial") == p.serial
            and payload.get("mode") == p.calibrate_mode,
            "calibrate_payload_invalid",
        )
        self.require(self.is_armed(identity), "not_armed")
        mode = str(payload.get("trigger") or "manual")
        if mode not in ("manual", "auto"):
            mode = "manual"
        with self.lock:
            store = self.position_store()
            cal = store.request_calibration(mode=mode)
            self._status(
                "calibrate_requested",
                calibration_mode=mode,
                calibration_seconds=p.calibration_seconds,
            )
            return {
                "action": "calibration_queued",
                "mode": mode,
                "duration_s": cal.get("duration_s"),
                "runtime": "local_ha_only",
                "kind": KIND,
                "actuation": False,
            }

    def _run_calibration_close(
        self, *, read, registry, devices, switch, wait=time.sleep, monotonic=time.monotonic
    ) -> dict:
        """CLOSE for calibration_seconds (stroke+margin), snap 0 %. Endstops safe."""
        p = self.profile
        store = self.position_store()
        cal = store.read_calibration()
        self.require(cal.get("active"), "calibration_not_active")
        self._confirm_hardware(registry, devices)
        # Safety: refuse calibration when floor already at/over software limit.
        temp, age, _ = self._supply(read)
        self.require(temp < p.max_supply_c, "floor_overheat_or_invalid")
        remaining = store.remaining_calibration_s()
        if remaining is None:
            remaining = p.calibration_seconds
        if remaining <= 0:
            snap = self._force_both_off(read, switch)
            pos = store.finish_calibration()
            tele = {**store.telemetry(), **snap}
            return {
                "action": "calibrated_close",
                **tele,
                "position": pos,
                "motion": snap.get("motion") or "hold",
            }
        # Dead-time before CLOSE ON.
        self._force_both_off(read, switch)
        store.mark_calibration_running()
        self._status(
            "calibrating",
            direction="close",
            seconds=remaining,
            floor_c=temp,
            sensor_age_seconds=age,
            relay_open="off",
            relay_close="on",
            motion="closing",
            regulation_state="calibrating",
        )
        stopped = threading.Event()
        watchdog_used = threading.Event()
        interlock_trip = threading.Event()
        off_errors: list = []

        def watchdog():
            # Hard max ON for calibration stroke (+ margin).
            if not stopped.wait(float(remaining) + 2.0):
                watchdog_used.set()
                self._off_both(switch, off_errors)

        def interlock_watch():
            # OPEN must never be ON while CLOSE calibrates.
            while not stopped.is_set():
                try:
                    snap = self._relay_snapshot(read)
                    if snap.get("relay_open") == "on" or snap.get("relays_both_on"):
                        interlock_trip.set()
                        self._off_both(switch, off_errors)
                        stopped.set()
                        return
                except Exception:
                    pass
                if stopped.wait(0.5):
                    return

        guard = threading.Thread(
            target=watchdog, name=p.thread_name + "-calibrate", daemon=True
        )
        lock_guard = threading.Thread(
            target=interlock_watch,
            name=p.thread_name + "-calibrate-interlock",
            daemon=True,
        )
        guard.start()
        lock_guard.start()
        problem = None
        try:
            switch(entity_id=p.close_entity, desired_on=True)
            wait(float(remaining))
        except BaseException as exc:
            problem = exc
        finally:
            stopped.set()
            try:
                snap = self._force_both_off(read, switch, deadline_s=5.0)
                proven = True
            except LocalSafetyStop as off_exc:
                proven = False
                snap = self._relay_snapshot(read)
                if problem is None:
                    problem = off_exc
                self._off_both(switch, off_errors)
            guard.join(timeout=2.0)
            lock_guard.join(timeout=1.0)
        if problem is not None:
            store.abort_calibration("pulse_on_or_wait_failed")
            raise LocalSafetyStop(
                "pulse_on_or_wait_failed"
                if not isinstance(problem, LocalSafetyStop)
                else str(problem)
            )
        if interlock_trip.is_set():
            store.abort_calibration("relay_interlock_opposite_on")
            raise LocalSafetyStop("relay_interlock_opposite_on")
        if not proven or off_errors or watchdog_used.is_set():
            store.abort_calibration("off_unproven_during_calibrate")
            raise LocalSafetyStop(
                "off_watchdog_required" if watchdog_used.is_set() else "off_readback_unproven"
            )
        pos = store.finish_calibration()
        tele = {**store.telemetry(), **snap}
        motion = tele.pop("motion", None) or "hold"
        self._status(
            "calibrated",
            reason="calibration_complete_resume_regulation",
            regulation_state="holding",
            motion=motion,
            **tele,
        )
        return {
            "action": "calibrated_close",
            "seconds": remaining,
            "regulation_state": "holding",
            "reason": "calibration_complete_resume_regulation",
            "motion": motion,
            **tele,
            "position_percent": pos.get("position_percent"),
        }

    def run_forever(
        self,
        *,
        read=None,
        registry=None,
        devices=None,
        switch=None,
        sleep=time.sleep,
        load_identity=None,
        pulse_wait=time.sleep,
    ) -> None:
        """Always-on local thread. No cloud import/call anywhere in this loop."""
        p = self.profile
        if load_identity is None:
            from device_config import load_device_identity

            load_identity = load_device_identity
        if read is None or registry is None or devices is None or switch is None:
            read, registry, devices, switch = self._ha()
        active = False
        while True:
            try:
                identity = load_identity()
                store = self.position_store()
                cal = store.read_calibration()
                pause_s = self.pause_seconds_runtime()
                # Stale/expired calibration must never leave the portal button stuck.
                if cal.get("active") and not self.is_armed(identity):
                    store.abort_calibration("not_armed_abort_calibration")
                    self._status(
                        "hold",
                        reason="not_armed_abort_calibration",
                        **store.telemetry(),
                    )
                    active = False
                    sleep(2.0)
                    continue
                if not self.is_armed(identity):
                    active = False
                    sleep(2.0)
                    continue
                # Idle watchdog: any stuck ON outside an active pulse/cal → force OFF.
                try:
                    idle_snap = self._relay_snapshot(read)
                    if idle_snap.get("relays_both_on") or (
                        not cal.get("active")
                        and (
                            idle_snap.get("relay_open") == "on"
                            or idle_snap.get("relay_close") == "on"
                        )
                        and str(self._load(self.paths.status).get("status") or "")
                        != "pulse_active"
                    ):
                        try:
                            idle_snap = self._force_both_off(read, switch)
                        except LocalSafetyStop as off_exc:
                            self._status(
                                "locked",
                                reason="idle_" + str(off_exc),
                                off_commands_ok=False,
                                **self._relay_snapshot(read),
                            )
                            active = False
                            sleep(pause_s)
                            continue
                except Exception:
                    pass
                if cal.get("active"):
                    rem = store.remaining_calibration_s()
                    phase = str(cal.get("phase") or "")
                    if rem is not None and rem <= 0 and phase in ("requested", ""):
                        store.abort_calibration("calibration_expired_not_started")
                        try:
                            snap = self._force_both_off(read, switch)
                        except LocalSafetyStop:
                            snap = self._relay_snapshot(read)
                        expired = {**store.telemetry(), **snap}
                        self._status(
                            "hold",
                            reason="calibration_expired_not_started",
                            **expired,
                        )
                        sleep(pause_s)
                        continue
                    try:
                        with self.lock:
                            detail = self._run_calibration_close(
                                read=read,
                                registry=registry,
                                devices=devices,
                                switch=switch,
                                wait=pulse_wait,
                            )
                        # Post-cal: both OFF proven inside _run_calibration_close.
                        # Re-verify before advertising regulate (dead-time).
                        snap = self._force_both_off(read, switch)
                        resume = {
                            **detail,
                            **snap,
                            "reason": "post_calibrate_regulate",
                            "regulation_state": "regulating",
                            "motion": snap.get("motion") or "hold",
                        }
                        self._status("local_running", **resume)
                        active = True
                    except LocalSafetyStop as exc:
                        try:
                            snap = self._force_both_off(read, switch)
                            off_ok = True
                        except LocalSafetyStop:
                            snap = self._relay_snapshot(read)
                            off_ok = False
                        self._status(
                            "locked",
                            reason="calibrate_" + str(exc),
                            off_commands_ok=off_ok,
                            **snap,
                        )
                        active = False
                    sleep(pause_s)
                    continue
                state = self._load(self.paths.status)
                if state.get("status") == "pulse_active":
                    try:
                        snap = self._force_both_off(read, switch)
                        off_ok = True
                    except LocalSafetyStop:
                        snap = self._relay_snapshot(read)
                        off_ok = False
                    self.position_store().abort_calibration(
                        "previous_pulse_interrupted"
                    )
                    self._status(
                        "locked",
                        reason="previous_pulse_interrupted",
                        off_commands_ok=off_ok,
                        **snap,
                    )
                    active = False
                    sleep(pause_s)
                    continue
                if state.get("status") == "locked":
                    # Recoverable lock: once both OFF proven, resume local loop.
                    reason = str(state.get("reason") or "")
                    recoverable = reason.startswith(
                        ("calibrate_", "previous_pulse", "unclassified_", "relay_off", "idle_")
                    ) or reason in (
                        "off_readback_unproven",
                        "pulse_on_or_wait_failed",
                        "previous_pulse_interrupted",
                        "relay_interlock_opposite_on",
                        "off_watchdog_required",
                        "relays_both_on_interlock",
                    )
                    if recoverable:
                        try:
                            snap = self._force_both_off(read, switch)
                            recovered = {**store.telemetry(), **snap}
                            motion = recovered.pop("motion", None) or "hold"
                            self._status(
                                "local_running",
                                reason="locked_recovered_" + reason,
                                regulation_state="regulating",
                                motion=motion,
                                **recovered,
                            )
                            active = True
                        except Exception:
                            sleep(pause_s)
                            continue
                    else:
                        sleep(pause_s)
                        continue
                if not active:
                    snap = self._relay_snapshot(read)
                    boot = {**store.telemetry(), **snap}
                    self._status(
                        "local_running",
                        reason="regulation_loop_active",
                        regulation_state="regulating",
                        **boot,
                    )
                    active = True
                try:
                    detail = self.cycle(
                        identity=identity,
                        read=read,
                        registry=registry,
                        devices=devices,
                        switch=switch,
                        wait=pulse_wait,
                    )
                    if store.should_auto_calibrate(
                        action=detail.get("action"),
                        floor_c=detail.get("temperature_c"),
                        max_floor_c=p.max_supply_c,
                    ):
                        store.request_calibration(mode="auto")
                        detail = {**detail, **store.telemetry(), "auto_calibrate": True}
                    # Prefer actual relay motion over plan when present.
                    snap = self._relay_snapshot(read)
                    detail = {**detail, **snap}
                    if "regulation_state" not in detail:
                        detail = {
                            **detail,
                            "regulation_state": self._regulation_state(
                                "local_running", **detail
                            ),
                        }
                    self._status("local_running", **detail)
                except LocalSafetyStop as exc:
                    reason = str(exc)
                    try:
                        snap = self._force_both_off(read, switch)
                        off_ok = True
                    except LocalSafetyStop:
                        snap = self._relay_snapshot(read)
                        off_ok = False
                    if reason in (
                        "floor_stale",
                        "floor_invalid",
                        "floor_overheat_or_invalid",
                        "floor_pump_not_running",
                    ):
                        if off_ok:
                            self._status("hold", reason=reason, **snap)
                        else:
                            self._status(
                                "locked",
                                reason="relay_off_unconfirmed_sensor_hold",
                                off_commands_ok=False,
                                **snap,
                            )
                    else:
                        self._status(
                            "locked",
                            reason=reason,
                            off_commands_ok=off_ok,
                            **snap,
                        )
                except Exception as exc:
                    try:
                        snap = self._force_both_off(read, switch)
                        off_ok = True
                    except LocalSafetyStop:
                        snap = self._relay_snapshot(read)
                        off_ok = False
                    self._status(
                        "locked",
                        reason="unclassified_" + type(exc).__name__,
                        off_commands_ok=off_ok,
                        **snap,
                    )
                sleep(self.pause_seconds_runtime())
            except Exception:
                logging.exception(
                    "three_point_mixing_valve supervisor failure; no blind motion"
                )
                sleep(self.pause_seconds_runtime())


class LocalSafetyStop(RuntimeError):
    pass


def profile_from_bindings(
    *,
    device_uuid: str,
    serial: str,
    ieee: str,
    registry: str,
    bindings: Mapping[str, str],
    generation: int = 1,
    **overrides,
) -> MixingValveProfile:
    """Build a profile from schema/device binding map (gen1 or gen2)."""
    if generation not in (1, 2):
        raise ValueError("generation_must_be_1_or_2")
    required = ("servo_open", "servo_close", "supply_temperature", "circuit_pump")
    for role in required:
        if role not in bindings or not bindings[role]:
            raise ValueError(f"missing_binding_{role}")
    base = MixingValveProfile(
        device_uuid=device_uuid,
        serial=serial,
        ieee=ieee,
        registry=registry,
        open_entity=str(bindings["servo_open"]),
        close_entity=str(bindings["servo_close"]),
        pump_entity=str(bindings["circuit_pump"]),
        supply_sensor=str(bindings["supply_temperature"]),
        generation_supported=(1, 2),
    )
    return replace(base, **overrides) if overrides else base


# Canonical 00013 migration profile (entities / IEEE unchanged).
PROFILE_00013 = MixingValveProfile(
    device_uuid="014a0d23-d440-4131-abb4-28a860595043",
    serial="F800711-TNG-00013",
    ieee="08:fd:52:ff:fe:07:87:d9",
    registry="ac89cb802d360fa4d08b89ea31673f76",
    open_entity="switch.sonoff_mini_zb2gs_spinac_3",
    close_entity="switch.sonoff_mini_zb2gs_spinac_4",
    pump_entity="switch.sonoff_mini_zb2gs_spinac_5",
    supply_sensor="sensor.owon_ths317_et_4",
    source_component_id="buffer",
    thread_name="00013-local-servo-off-guard",
    generation_supported=(1, 2),
)

PATHS_00013 = MixingValvePaths(
    config=Path("/config/f47_00013_local_mixing_3s15s.json"),
    status=Path("/config/f47_00013_local_mixing_status.json"),
    last_pulse=Path("/config/f47_00013_local_mixing_last_pulse.json"),
    position=Path("/config/f47_00013_local_mixing_position.json"),
    calibration=Path("/config/f47_00013_local_mixing_calibration.json"),
)


def schema_component_contract() -> dict:
    """Install-schema component declaration (documentation / future registry)."""
    return {
        "id": "floor_mixer",
        "kind": KIND,
        "label_cs": "Třícestný směšovací ventil",
        "generation_supported": [1, 2],
        "distinct_from": "three_way_spring_return_diverter",
        "control_locus": CONTROL_LOCUS,
        "actuation": {
            "mode": ACTUATION_MODE,
            "stroke_seconds_default": 120,
            "requires_mutual_exclusion": True,
            "position_feedback": "estimated_after_calibration",
        },
        "bindings_roles": list(MixingValveProfile().bindings_roles),
        "parameters": [
            "source_component_id",
            "target_supply_c",
            "supply_temperature",
            "servo_open",
            "servo_close",
            "circuit_pump",
            "stroke_seconds",
            "pulse_profile",
            "pulse_seconds",
            "pulse_seconds_min",
            "pulse_seconds_max",
            "pulse_error_ref_c",
            "pause_seconds",
            "deadband_c",
            "max_pulses_per_reading",
            "max_sample_age_s",
            "max_supply_c",
        ],
        "topology": {
            "typical": "buffer -> three_point_mixing_valve -> heating_circuit",
            "heat_sources_into_buffer": ["heat_pump", "fireplace", "solid_fuel_boiler"],
        },
    }
