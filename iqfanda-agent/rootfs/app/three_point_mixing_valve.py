"""Generic Agent-local three-point mixing valve (kind: three_point_mixing_valve).

Modulating open/close relay mixer: mixes buffer/AKU supply toward a target
circuit temperature. Control loop is local HA only — never import or call cloud.

0.1.246 law (`decide_three_point`): while the circuit pump is on, open
gradually (valve pulse/pause settings) until the supply after the valve
reaches the set temperature. If 100 % open still cannot reach that
temperature, hold 100 % with no timeout and no close. After the supply
reaches or exceeds the setpoint, close slowly and hold in
[target-2 °C, target] by mixing with the return. Inside that band the valve
does not chase the edges and does not close because the source cooled.
At/above max_supply_c (48 °C) the cycle runs a safety CLOSE calibration to
0 %, then opens again to find the requested temperature. Never wait on AKU
temperature. Pump off starts the close to 0 % on that cycle.
Installations differ only by MixingValveProfile. 00013 keeps its on-disk
config unchanged.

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
from datetime import datetime, timedelta, timezone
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
# 0.1.214: far pause (large |ΔT|) is the configurable pause_seconds; near auto-lengthens.
PAUSE_NEAR_DEFAULT_S = 60.0
PAUSE_FAR_ERROR_C = 5.0
PAUSE_NEAR_ERROR_C = 1.5
# Start shrinking the far pulse ceiling once |ΔT| drops below this (anti-overshoot).
APPROACH_PULSE_TAPER_C = 8.0
# Hold opening when below target but within this band (residual heat).
# Legacy name kept for telemetry/docs; 0.1.215 never holds below-target outside deadband.
APPROACH_HOLD_BAND_C = 3.0
PULSE_BASE_MIN = 1.0
PULSE_BASE_MAX = 6.0
PULSE_LIMIT_MIN = 0.5
# 0.1.213: large |ΔT| may use 10–15 s OPEN/CLOSE pulses (stroke 120 s).
PULSE_LIMIT_MAX = 15.0
PULSE_REF_MIN_C = 0.5
PULSE_REF_MAX_C = 5.0
# Hard max-ON = pulse length + margin (scales with configurable pulse_seconds_max).
PULSE_WATCHDOG_MARGIN_S = 1.5
# Pre-0.1.213 shipped far ceiling; lift to profile far so large error can move faster.
LEGACY_DEFAULT_PULSE_MAX_S = 4.0
# 0.1.214: any persisted max below this is treated as pre-adaptive (e.g. 1 s) and lifted.
LEGACY_SHORT_PULSE_MAX_S = 8.0
# Legacy single settle pause (~60 s) → migrate to short far pause so large ΔT moves.
LEGACY_LONG_PAUSE_S = 45.0
TIMING_CONFIG_KEYS = (
    "pulse_seconds",
    "pause_seconds",
    "pulse_seconds_min",
    "pulse_seconds_max",
    "pulse_error_ref_c",
)
# Manual jog (Speciální): short pulses only — never latch ON.
MANUAL_PULSE_MIN_S = 1.0
MANUAL_PULSE_MAX_S = 15.0
MANUAL_PULSE_CHOICES_S = (2.0, 5.0, 10.0)
MANUAL_MODE_TIMEOUT_S = 300.0
MANUAL_MODE_TIMEOUT_MIN_S = 60.0
MANUAL_MODE_TIMEOUT_MAX_S = 900.0
CHANNEL1_ROLES = ("open", "close")
MANUAL_MODE = "local_manual_v1"
# 0.1.222: any mixer lock → settle → prove OFF → CLOSE calibrate → resume.
# 0.1.224: exhausted + floor pump OFF → pump-off CLOSE to 0 % (no OPEN).
# Cap attempts so a stuck Zigbee channel cannot loop motor forever.
LOCK_RECOVERY_MAX_ATTEMPTS = 10
LOCK_RECOVERY_SETTLE_S = 5.0
LOCK_RECOVERY_COOLDOWN_BASE_S = 20.0
LOCK_RECOVERY_COOLDOWN_CAP_S = 300.0
LOCK_RECOVERY_ALARM_CS = (
    "Regulace zamčená — vyčerpány pokusy o automatickou kalibraci. "
    "Čerpadla a vytápění běží dál. Zkontrolujte Zigbee ventil / Speciální → Kalibrace."
)
# Confirmed pump off closes the valve to 0 %. A short off is not held open.
# Unknown pump state still holds and does not start the close.
PUMP_OFF_CLOSE_DELAY_S = 0.0
# Readings at the 48 °C control stop are real water, so the valve can close
# them. Only an absurd sensor value is a fault that freezes motion.
SENSOR_FAULT_C = 70.0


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


def decide_three_point(
    *,
    supply_c: float | None,
    target_c: float,
    position_percent: float | None,
    pump_on: bool,
    supply_ok: bool = True,
    band_below_c: float = 2.0,
    supply_ceiling_c: float = 45.0,
    open_limit_percent: float = 99.0,
    band_edge_c: float = 0.4,
    target_reached: bool = False,
) -> dict:
    """Universal three-point decision. No relays, no disk, no cloud.

    States: opening, waiting_for_target, closing_to_band, holding,
    closed_waiting_pump.

    Until the supply has reached the setpoint, the valve only opens, up to
    open_limit_percent, then waits — forever if needed. Sitting at 100 %
    without reaching the target is normal (cold AKU / heat pump), not a
    fault: do not close, calibrate, or stop the pump for that alone. After
    the supply has reached or exceeded the setpoint, close back into
    [target − band, min(target, ceiling)] and hold there. `target_reached`
    stays true while the supply remains inside that band, so a later dip
    that is still within 2 °C below the setpoint does not reopen. Motion
    never waits on AKU temperature. Above the setpoint, or above
    supply_ceiling_c, it only closes. A ≥48 °C sample is handled by the
    cycle as a full calibrate-to-0, not by this function.
    """
    try:
        band = float(band_below_c)
        edge = float(band_edge_c)
        ceiling = float(supply_ceiling_c)
        limit = float(open_limit_percent)
        target = float(target_c)
    except (TypeError, ValueError):
        band, edge, ceiling, limit, target = 2.0, 0.4, 45.0, 99.0, 30.0
    if not math.isfinite(band) or band <= 0:
        band = 2.0
    if not math.isfinite(edge) or edge < 0:
        edge = 0.4
    if not math.isfinite(ceiling):
        ceiling = 45.0
    if not math.isfinite(limit):
        limit = 99.0
    if not math.isfinite(target):
        target = 30.0
    try:
        pct = None if position_percent is None else float(position_percent)
    except (TypeError, ValueError):
        pct = None
    if pct is not None and not math.isfinite(pct):
        pct = None
    at_open_limit = pct is not None and pct + 1e-9 >= limit
    high = min(target, ceiling)
    low = target - band

    def pack(state: str, action: str, reason: str) -> dict:
        return {
            "state": state,
            "action": action,
            "reason": reason,
            "band_low_c": low,
            "band_high_c": high,
            "supply_ceiling_c": ceiling,
            "at_open_limit": at_open_limit,
        }

    if not pump_on:
        return pack("closed_waiting_pump", "hold", "pump_off")
    if not supply_ok or supply_c is None:
        return pack("holding", "hold", "supply_unavailable")
    try:
        supply = float(supply_c)
    except (TypeError, ValueError):
        return pack("holding", "hold", "supply_unavailable")
    if not math.isfinite(supply):
        return pack("holding", "hold", "supply_unavailable")
    # Never sit above the valve setpoint, and never above the 45 °C ceiling.
    if supply > high + 1e-9:
        reason = "supply_ceiling" if supply > ceiling + 1e-9 else "above_target"
        return pack("closing_to_band", "close", reason)
    reached = bool(target_reached) or supply + 1e-9 >= target
    # Hold the mix only after the supply has reached the setpoint, and only
    # while it stays within the 0–2 °C tolerance below that setpoint.
    if reached and supply + 1e-9 >= low:
        _ = edge  # kept on the signature for profile/telemetry compatibility
        return pack("holding", "hold", "in_band")
    # Short of the setpoint: open to the stop, then wait. No close, no timeout,
    # no "short of heat" fault — Fanda: 100 % without the target is OK.
    if at_open_limit:
        return pack("waiting_for_target", "hold", "open_limit_waiting")
    reason = "below_band" if supply < low - 1e-9 else "below_target"
    return pack("opening", "open", reason)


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
    # Far ceiling ~12 s @ large |ΔT| (e.g. 18 °C); configurable up to PULSE_LIMIT_MAX.
    pulse_seconds_far: float = 12.0
    # |ΔT| (°C) at which base pulse_seconds applies (linear below/above, clamped).
    pulse_error_ref_c: float = 1.5
    # Far settle pause when |ΔT| is large (configurable; near target auto-lengthens).
    pause_seconds: float = 15.0
    pause_seconds_near: float = PAUSE_NEAR_DEFAULT_S
    default_target_c: float = 30.0
    deadband_c: float = 0.5
    # 0.1.228 hold band is [target - this, target], not a symmetric ±deadband.
    hold_band_below_c: float = 2.0
    band_edge_c: float = 0.4
    # Control ceiling behind the valve. Hard sensor fault stays max_supply_c.
    supply_ceiling_c: float = 45.0
    open_limit_percent: float = 99.0
    # 0.1.235: emergency fuse only. Zigbee supply probes keep a stable last
    # value for many minutes; 300 s previously raised floor_stale and froze
    # the mixer while HA still showed an online numeric reading.
    max_age_seconds: float = 6 * 3600.0
    max_pulses_per_reading: int = 3
    # Soft telemetry only in 0.1.214 — never blocks the next timed step.
    max_sample_age_for_pulse_seconds: float = 180.0
    # Hard overheat stop must sit above target_max_c (UI allows up to 45 °C).
    # Regulation may still read up to sensor_fault_c so a real 48 °C sample
    # closes the valve instead of freezing it.
    max_supply_c: float = 48.0
    sensor_fault_c: float = SENSOR_FAULT_C
    stroke_seconds: float = 120.0
    calibration_seconds: float = 150.0
    auto_calibrate_interval_s: float = 7 * 24 * 3600
    auto_calibrate_min_hold_s: float = 600.0
    auto_calibrate_near_closed_pct: float = 25.0
    target_min_c: float = 15.0
    target_max_c: float = 45.0
    enable_mode: str = "local_ha_only_v1"
    setpoint_mode: str = "local_setpoint_only"
    calibrate_mode: str = "local_calibrate_close_v1"
    manual_mode: str = MANUAL_MODE
    config_source: str = "local_agent_ha_only_v1"
    legacy_pulse_pause: Tuple[Tuple[float, float], ...] = (
        (3.0, 15.0),
        (5.0, 15.0),
        (2.5, 30.0),
    )
    thread_name: str = "three-point-mixing-valve-off-guard"
    control_locus: str = CONTROL_LOCUS
    actuation_mode: str = ACTUATION_MODE
    # Install transport. 00013 stays zigbee. Other units: zigbee or modbus_rtu.
    transport: str = "zigbee"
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
        elif abs(pmax - LEGACY_DEFAULT_PULSE_MAX_S) < 1e-6 and float(p.pulse_seconds_far) > pmax:
            # Upgrade path: old default far=4 s → new profile far (12 s).
            pmax = float(p.pulse_seconds_far)
        elif pmax + 1e-9 <= 2.0 and float(p.pulse_seconds_far) > pmax:
            # 0.1.214: lift broken 1–2 s ceilings (video/screenshot stall); keep
            # intentional mid values like 3.5 s from Speciální Save.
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

    def ensure_persisted_timing(self) -> dict:
        """Rewrite on-disk timing when legacy short max / long pause would stall far ΔT."""
        cfg = self._load(self.paths.config)
        if not isinstance(cfg, dict) or not cfg:
            return self.timing_from_config()
        before_max = cfg.get("pulse_seconds_max")
        before_pause = cfg.get("pause_seconds")
        timing = self.timing_from_config(cfg)
        need = False
        raw_max = self._finite_seconds(
            before_max, PULSE_LIMIT_MIN, PULSE_LIMIT_MAX
        )
        if raw_max is not None and raw_max + 1e-9 < float(timing["pulse_seconds_max"]):
            need = True
        if before_max is not None and raw_max is None:
            need = True
        raw_pause = None
        if before_pause is not None:
            raw_pause = self._finite_seconds(
                before_pause, PAUSE_SECONDS_MIN, PAUSE_SECONDS_MAX
            )
            if raw_pause is None:
                need = True
            elif raw_pause + 1e-9 >= LEGACY_LONG_PAUSE_S and float(
                self.profile.pause_seconds
            ) < LEGACY_LONG_PAUSE_S:
                # 0.1.214: legacy 60 s settle → short far pause (near pause stays adaptive).
                timing = dict(timing)
                timing["pause_seconds"] = round(float(self.profile.pause_seconds), 1)
                need = True
        if need:
            updated = dict(cfg)
            for key in TIMING_CONFIG_KEYS:
                updated[key] = timing[key]
            self._atomic(self.paths.config, updated)
            logging.info(
                "mixing timing migrated: max %s→%s pause %s→%s",
                before_max,
                timing["pulse_seconds_max"],
                before_pause,
                timing["pause_seconds"],
            )
        return timing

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
        # Approach cap only when far ceiling is aggressive (≥8 s): shrink max toward
        # min below 8 °C so underfloor inertia cannot keep taking 12 s near-target bites.
        if err < APPROACH_PULSE_TAPER_C and hi + 1e-9 >= LEGACY_SHORT_PULSE_MAX_S:
            hi = lo + (hi - lo) * (err / APPROACH_PULSE_TAPER_C)
        return round(min(hi, max(lo, raw)), 2)

    def pause_seconds_for_error(
        self, abs_delta_c: float, timing: dict | None = None
    ) -> float:
        """Short pause when far from target; lengthen as |ΔT| shrinks (underfloor inertia)."""
        t = timing if isinstance(timing, dict) else self.timing_from_config()
        try:
            err = abs(float(abs_delta_c))
        except (TypeError, ValueError):
            err = 0.0
        if not math.isfinite(err):
            err = 0.0
        pause_far = float(t["pause_seconds"])
        pause_near = max(pause_far, float(self.profile.pause_seconds_near))
        if err >= PAUSE_FAR_ERROR_C:
            return round(pause_far, 1)
        if err <= PAUSE_NEAR_ERROR_C:
            return round(pause_near, 1)
        # Linear blend between near and far error bands.
        span = max(0.1, PAUSE_FAR_ERROR_C - PAUSE_NEAR_ERROR_C)
        frac = (err - PAUSE_NEAR_ERROR_C) / span
        return round(pause_near + (pause_far - pause_near) * frac, 1)

    def pulses_budget_for_step(self, on_seconds: float) -> int:
        """Telemetry budget hint — 0.1.214 never blocks the timed step on this."""
        try:
            sec = float(on_seconds)
        except (TypeError, ValueError):
            sec = 0.0
        if not math.isfinite(sec):
            sec = 0.0
        base = int(self.profile.max_pulses_per_reading)
        if sec >= 10.0:
            return 1
        if sec >= 6.0:
            return min(2, base)
        return max(1, base)

    def pause_seconds_runtime(self, config: dict | None = None) -> float:
        """Configured far pause (adaptive pause uses pause_seconds_for_error)."""
        return float(self.timing_from_config(config)["pause_seconds"])

    def channel1_entity(self) -> str:
        """Physical SONOFF channel 1 (spinac_3 on 00013)."""
        return self.profile.open_entity

    def channel2_entity(self) -> str:
        """Physical SONOFF channel 2 (spinac_4 on 00013)."""
        return self.profile.close_entity

    def channel1_role(self, config: dict | None = None) -> str:
        """What channel 1 does: open (default) or close. Local persist only."""
        cfg = config if isinstance(config, dict) else self._load(self.paths.config)
        role = str(cfg.get("channel1_role") or "open").strip().lower()
        return role if role in CHANNEL1_ROLES else "open"

    def open_close_entities(self, config: dict | None = None) -> tuple[str, str]:
        """Resolved (open_entity, close_entity) honoring channel1_role."""
        ch1 = self.channel1_entity()
        ch2 = self.channel2_entity()
        if self.channel1_role(config) == "close":
            return ch2, ch1
        return ch1, ch2

    def channel_map_telemetry(self, config: dict | None = None) -> dict:
        open_e, close_e = self.open_close_entities(config)
        role = self.channel1_role(config)
        return {
            "channel1_entity": self.channel1_entity(),
            "channel2_entity": self.channel2_entity(),
            "channel1_role": role,
            "channel1_label_cs": ("zavírá" if role == "close" else "otevírá"),
            "channel2_label_cs": ("otevírá" if role == "close" else "zavírá"),
            "open_entity": open_e,
            "close_entity": close_e,
        }

    def manual_state(self, status: dict | None = None) -> dict:
        st = status if isinstance(status, dict) else self._load(self.paths.status)
        raw = st.get("manual_mode") if isinstance(st.get("manual_mode"), dict) else {}
        active = bool(raw.get("active"))
        entered = raw.get("entered_utc")
        timeout_s = raw.get("timeout_s")
        try:
            timeout_s = float(timeout_s)
        except (TypeError, ValueError):
            timeout_s = MANUAL_MODE_TIMEOUT_S
        if not math.isfinite(timeout_s):
            timeout_s = MANUAL_MODE_TIMEOUT_S
        timeout_s = min(
            MANUAL_MODE_TIMEOUT_MAX_S, max(MANUAL_MODE_TIMEOUT_MIN_S, timeout_s)
        )
        remaining = None
        if active and entered:
            from datetime import datetime, timezone
            try:
                started = datetime.fromisoformat(str(entered).replace("Z", "+00:00"))
                age = (datetime.now(timezone.utc) - started).total_seconds()
                remaining = max(0.0, timeout_s - age)
                if remaining <= 0:
                    active = False
                    remaining = 0.0
            except (TypeError, ValueError, OverflowError):
                remaining = None
        return {
            "manual_mode_active": active,
            "manual_entered_utc": entered if active else None,
            "manual_timeout_s": round(timeout_s, 1),
            "manual_remaining_s": (
                round(remaining, 1) if active and remaining is not None else None
            ),
            "manual_pulse_seconds": raw.get("pulse_seconds"),
            "manual_last_action": raw.get("last_action"),
        }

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
            # Placeholder only — regulation waits for cloud/CAS setpoint (0.1.217).
            "target_c": p.default_target_c if target_c is None else float(target_c),
            "setpoint_accepted": False,
            "setpoint_source": None,
            "pulse_seconds": p.pulse_seconds,
            "pause_seconds": p.pause_seconds,
            "pulse_seconds_min": p.pulse_seconds_near,
            "pulse_seconds_max": p.pulse_seconds_far,
            "pulse_error_ref_c": p.pulse_error_ref_c,
            "source": p.config_source,
            "kind": KIND,
        }

    def _setpoint_accepted(self, config: dict | None = None) -> bool:
        cfg = config if isinstance(config, dict) else self._load(self.paths.config)
        return bool(isinstance(cfg, dict) and cfg.get("setpoint_accepted") is True)

    def _target_source_label(self, config: dict | None = None) -> str:
        """Telemetry: cloud | local_saved | none (never invent a silent default)."""
        cfg = config if isinstance(config, dict) else self._load(self.paths.config)
        if not self._setpoint_accepted(cfg):
            return "none"
        src = str(cfg.get("setpoint_source") or "").strip().lower()
        if src == "cloud":
            return "cloud"
        return "local_saved"

    def ensure_setpoint_metadata(self) -> dict:
        """Migrate legacy configs; demote cloud→local_saved across process restart.

        Orphan disk targets (preflight/CAS leftovers without acceptance stamp) must NOT
        keep regulating — that was the silent „cíl 25“ after 0.1.217 upgrade. Only
        setpoints accepted via set_local_target (cloud/CAS) carry setpoint_accepted_utc
        and may persist as local_saved across restart.
        """
        cfg = self._load(self.paths.config)
        if not isinstance(cfg, dict) or not cfg:
            return cfg if isinstance(cfg, dict) else {}
        updated = dict(cfg)
        changed = False
        if "setpoint_accepted" not in updated:
            # Pre-0.1.217 disk: wait for a real cloud/CAS accept (no silent local_saved).
            updated["setpoint_accepted"] = False
            updated["setpoint_source"] = None
            changed = True
        elif (
            updated.get("setpoint_accepted") is True
            and str(updated.get("setpoint_source") or "").strip().lower()
            in {"local_saved", ""}
            and not updated.get("setpoint_accepted_utc")
        ):
            # 0.1.217 auto-promoted orphan targets without acceptance stamp — revoke.
            updated["setpoint_accepted"] = False
            updated["setpoint_source"] = None
            changed = True
        elif updated.get("setpoint_accepted") and updated.get("setpoint_source") == "cloud":
            # After agent restart, last cloud value is persisted local_saved until next PUT.
            # Detect restart via missing in-process mark on status.
            prior = self._load(self.paths.status)
            if not prior.get("setpoint_session_live"):
                updated["setpoint_source"] = "local_saved"
                changed = True
        if changed:
            self._atomic(self.paths.config, updated)
            logging.info(
                "mixing setpoint metadata: accepted=%s source=%s target=%s",
                updated.get("setpoint_accepted"),
                updated.get("setpoint_source"),
                updated.get("target_c"),
            )
        return updated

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
        copy.pop("setpoint_accepted", None)
        copy.pop("setpoint_source", None)
        copy.pop("setpoint_accepted_utc", None)
        role = copy.pop("channel1_role", None)
        if role is not None and str(role).strip().lower() not in CHANNEL1_ROLES:
            return False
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
        expected.pop("setpoint_accepted", None)
        expected.pop("setpoint_source", None)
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
        constant = float(config["target_c"]) if self._valid_target(config.get("target_c")) else None
        meta = {
            "temperature_mode": mode,
            "constant_target_c": constant,
            "outdoor_c": None,
            "outdoor_source": None,
            "target_source": self._target_source_label(config),
            "setpoint_accepted": self._setpoint_accepted(config),
            "setpoint_status_cs": None,
        }
        if not self._setpoint_accepted(config):
            meta["setpoint_status_cs"] = "chybí cíl"
            meta["target_source"] = "none"
            return None, meta
        if mode != "equithermal":
            return float(constant), meta
        outdoor, source = self._outdoor(config, read)
        meta["outdoor_c"] = outdoor
        meta["outdoor_source"] = source
        if outdoor is None:
            return None, meta
        raw = interpolate_curve(config.get("curve") or {}, outdoor)
        if raw is None:
            meta["target_source"] = "none"
            meta["setpoint_status_cs"] = "chybí cíl"
            return None, meta
        clamped = max(p.target_min_c, min(p.target_max_c, float(raw)))
        # Soft agent band used by cloud bridge (20–45, Agent 0.1.213+).
        clamped = max(20.0, min(45.0, clamped))
        # Keep cloud|local_saved (not equithermal_curve) for portal target_source contract.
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
        phase = str(data.get("regulation_phase") or "")
        if phase == "closing_pump_off" or action == "closing_pump_off":
            return "closing_pump_off"
        if (
            phase == "closed_waiting_pump"
            or action == "hold_pump_off_closed"
            or action == "hold_pump_off"
        ):
            return "closed_waiting_pump"
        if phase == "pause" or action == "hold_settle_pause":
            return "pausing"
        if phase == "waiting_for_target" or action == "hold_waiting_for_target":
            return "waiting_for_target"
        if phase == "closing_to_band":
            return "closing_to_band"
        if phase == "opening":
            return "opening"
        if phase in ("target_reached", "holding") or action == "hold_in_band":
            return "holding_target"
        if action == "hold_pump_off_pending" or phase == "pump_off_settling":
            return "holding"
        if action == "hold_pump_state_unknown" or phase == "pump_state_unknown":
            return "holding"
        if action.startswith("hold") or kind in ("hold", "calibrated", "armed"):
            return "holding"
        if kind in ("local_running", "pulse_active") or phase == "pulse":
            return "regulating"
        return "idle"

    def _status(self, kind: str, **data) -> None:
        p = self.profile
        config = self._load(self.paths.config)
        armed = self._valid_config(config, {"device_uuid": p.device_uuid})
        accepted = armed and self._setpoint_accepted(config)
        # Actual regulation target only when accepted — never invent silent default.
        if accepted and self._valid_target(config.get("target_c")):
            target = float(config["target_c"])
        else:
            target = None
        mode = (config.get("temperature_mode") if armed else None) or "constant"
        timing = self.timing_from_config(config if armed else None)
        target_source = self._target_source_label(config) if armed else "none"
        pos = self.position_store().telemetry()
        cmap = self.channel_map_telemetry(config)
        # Preserve caller manual_mode blob; derive UI flags from status+data.
        prior = self._load(self.paths.status)
        if "manual_mode" not in data and isinstance(prior.get("manual_mode"), dict):
            data = {**data, "manual_mode": prior["manual_mode"]}
        for key in ("overheat_calibrated", "overheat_resume"):
            if key not in data and key in prior:
                data = {**data, key: prior[key]}
        merged = {**pos, **cmap, **data}
        man = self.manual_state({**prior, **merged})
        for key, val in man.items():
            merged.setdefault(key, val)
        if man.get("manual_mode_active") and kind not in ("pulse_active", "locked", "calibrating"):
            merged["regulation_enabled"] = False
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
            "temperature_mode": mode,
            **merged,
        }
        # Force setpoint truth after merge (caller may pass target_c=None).
        payload["target_c"] = data["target_c"] if "target_c" in data else target
        payload["target_source"] = (
            data["target_source"] if "target_source" in data else target_source
        )
        payload["setpoint_accepted"] = accepted
        payload["setpoint_status_cs"] = None if accepted else "chybí cíl"
        if "regulation_enabled" not in data:
            payload["regulation_enabled"] = bool(
                armed
                and accepted
                and kind != "locked"
                and not man.get("manual_mode_active")
            )
        if accepted:
            payload["setpoint_session_live"] = True
        elif prior.get("setpoint_session_live"):
            payload["setpoint_session_live"] = prior.get("setpoint_session_live")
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
        open_e, close_e = self.open_close_entities()
        try:
            open_s = self._relay(read, open_e)
            close_s = self._relay(read, close_e)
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
        state_raw = str(obj.get("state") or "").strip().lower()
        if state_raw in ("unavailable", "unknown", "", "none", "nan"):
            raise LocalSafetyStop("floor_offline")
        try:
            value = float(obj.get("state"))
        except (TypeError, ValueError, OverflowError):
            raise LocalSafetyStop("floor_invalid")
        # Prefer last_reported, fall back to last_updated (sleepy Zigbee).
        stamp = None
        age = None
        for key in ("last_reported", "last_updated"):
            raw = obj.get(key)
            if not isinstance(raw, str) or not raw.strip():
                continue
            try:
                candidate = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except (TypeError, ValueError, OverflowError):
                continue
            if candidate.tzinfo is None:
                continue
            candidate_age = (datetime.now(timezone.utc) - candidate).total_seconds()
            if candidate_age < -60:
                continue
            clamped = max(0.0, candidate_age)
            if age is None or clamped < age:
                stamp = candidate
                age = clamped
        if stamp is None or age is None:
            raise LocalSafetyStop("floor_invalid")
        self.require(age <= float(p.max_age_seconds), "floor_stale")
        fault_c = float(getattr(p, "sensor_fault_c", SENSOR_FAULT_C) or SENSOR_FAULT_C)
        self.require(
            math.isfinite(value) and 0 <= value < fault_c,
            "floor_overheat_or_invalid",
        )
        return value, round(age, 1), stamp.timestamp()

    def _legacy_00013(self) -> bool:
        p = self.profile
        return (
            str(p.serial or "") == PROFILE_00013.serial
            or str(p.device_uuid or "") == PROFILE_00013.device_uuid
        )

    def _confirm_installed_entities(self, registry) -> None:
        """Non-00013 install: selected HA entities must exist. No Sonoff lock."""
        p = self.profile
        transport = str(getattr(p, "transport", None) or "zigbee")
        self.require(transport in ("zigbee", "modbus_rtu"), "valve_transport_invalid")
        open_e, close_e = self.open_close_entities()
        for entity in (open_e, close_e, p.pump_entity):
            self.require(str(entity).startswith("switch."), "valve_switch_entity_invalid")
            device_id = registry(entity)
            self.require(device_id not in (None, ""), "valve_switch_missing")
        self.require(
            str(p.supply_sensor).startswith("sensor."), "valve_sensor_entity_invalid"
        )
        self.require(
            registry(p.supply_sensor) not in (None, ""), "valve_sensor_missing"
        )

    def _confirm_hardware(self, registry, devices):
        p = self.profile
        if not self._legacy_00013():
            self._confirm_installed_entities(registry)
            if str(getattr(p, "transport", None) or "zigbee") == "zigbee" and p.ieee:
                matches = [
                    d
                    for d in devices()
                    if isinstance(d, dict)
                    and str(d.get("ieee") or "").lower() == str(p.ieee).lower()
                ]
                self.require(len(matches) == 1, "servo_ieee_not_unique")
            return
        open_e, close_e = self.open_close_entities()
        left = registry(open_e)
        right = registry(close_e)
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

    def arm_installed_instance(self, identity: dict, *, registry=None, devices=None) -> dict:
        """Arm a config-driven valve after heat-pump install. 00013 stays on enable()."""
        self.require(not self._legacy_00013(), "use_00013_facade")
        p = self.profile
        self.require(identity.get("device_uuid") == p.device_uuid, "wrong_device")
        if registry is None or devices is None:
            _read, registry, devices, _switch = self._ha()
        self._confirm_hardware(registry, devices)
        if not self.paths.config.exists():
            self._atomic(self.paths.config, self._canonical_armed_config())
        self.require(self.is_armed(identity), "install_arm_failed")
        return {
            "status": "armed",
            "actuation": False,
            "runtime": "local_ha_only",
            "kind": KIND,
            "transport": str(getattr(p, "transport", None) or "zigbee"),
            "law": "0.1.246",
        }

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
            if ok:
                # Proven both-OFF is the safety invariant. Transient switch()
                # exceptions (Zigbee/HA flake) must not sticky-lock when relays
                # already read OFF — common after fireplace → pump-off close.
                return last_snap
            # Readback not yet both OFF — keep retrying (and re-issue OFF).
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
        *,
        allow_manual_band: bool = False,
    ) -> None:
        p = self.profile
        open_e, close_e = self.open_close_entities()
        self.require(entity in (open_e, close_e), "wrong_direction")
        self.require(
            type(seconds) in (float, int) and math.isfinite(seconds),
            "pulse_seconds_invalid",
        )
        if allow_manual_band:
            self.require(
                MANUAL_PULSE_MIN_S <= float(seconds) <= MANUAL_PULSE_MAX_S,
                "manual_pulse_seconds_out_of_band",
            )
        else:
            timing = self.timing_from_config()
            self.require(
                float(timing["pulse_seconds_min"])
                <= float(seconds)
                <= float(timing["pulse_seconds_max"]),
                "pulse_seconds_out_of_band",
            )
        # Dead-time / interlock: force both OFF before any ON (never dual-ON).
        pre = self._force_both_off(read, switch)
        opposite = close_e if entity == open_e else open_e
        stopped = threading.Event()
        watchdog_used = threading.Event()
        interlock_trip = threading.Event()
        off_errors: list = []
        on_seconds = float(seconds)
        direction = "open" if entity == open_e else "close"

        def watchdog():
            # Hard max ON: pulse length + margin (works for 1.5–15 s pulses).
            if not stopped.wait(on_seconds + PULSE_WATCHDOG_MARGIN_S):
                watchdog_used.set()
                self._off_both(switch, off_errors)

        def interlock_watch():
            # During ON, opposite channel must stay OFF.
            while not stopped.is_set():
                try:
                    snap = self._relay_snapshot(read)
                    if snap.get("relays_both_on") or snap.get(
                        "relay_open" if opposite == open_e else "relay_close"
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
        t0 = monotonic()
        try:
            switch(entity_id=entity, desired_on=True)
            # Full pulse wait (tests assert on_seconds). Interlock thread can OFF early.
            wait(on_seconds)
        except BaseException as exc:
            problem = exc
        finally:
            elapsed = max(0.0, float(monotonic() - t0))
            stopped.set()
            # Catch dual-ON even if interlock thread lost the race with instant wait().
            try:
                mid = self._relay_snapshot(read)
                opp_key = "relay_open" if opposite == open_e else "relay_close"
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
        # off_errors during watchdog/interlock are advisory once both OFF proven;
        # sticky off_command_failed after a proven OFF caused false fireplace locks.
        self.require(not watchdog_used.is_set(), "off_watchdog_required")
        # Position follows real ON time when the clock advanced; injected test waits
        # that do not move monotonic still credit the commanded pulse length.
        if elapsed + 1e-6 >= on_seconds * 0.5:
            applied_s = round(min(on_seconds, elapsed), 3)
        else:
            applied_s = on_seconds
        self.position_store().apply_pulse(direction, applied_s)
        # Publish post-pulse relay truth (both OFF → Stojí).
        post_ui = {k: v for k, v in post.items() if k != "motion"}
        self._status(
            "local_running",
            action=direction,
            seconds=on_seconds,
            applied_on_seconds=applied_s,
            motion=post.get("motion") or "hold",
            regulation_phase="pulse",
            phase_remaining_s=0.0,
            planned_pulse_s=on_seconds,
            **post_ui,
        )

    def _pump_off_already_closed(self, store=None) -> bool:
        """True when valve is known closed after a pump-off safe-close."""
        st = store or self.position_store()
        tele = st.telemetry()
        prior = self._load(self.paths.status)
        if prior.get("closed_waiting_pump") or prior.get("regulation_phase") == "closed_waiting_pump":
            pct = tele.get("position_percent")
            try:
                return pct is not None and float(pct) <= 1.0
            except (TypeError, ValueError):
                return False
        return False

    def _overheat_already_closed(self, store=None) -> bool:
        """True when valve is known at 0 % after a ≥48 °C calibrate-close."""
        st = store or self.position_store()
        tele = st.telemetry()
        prior = self._load(self.paths.status)
        if prior.get("overheat_calibrated") or prior.get("regulation_phase") in (
            "overheat_closed",
            "closing_overheat",
        ):
            pct = tele.get("position_percent")
            try:
                return pct is not None and float(pct) <= 1.0
            except (TypeError, ValueError):
                return False
        return False

    def _run_pump_off_close(
        self, *, read, registry, devices, switch, wait=time.sleep, monotonic=time.monotonic
    ) -> dict:
        """Full CLOSE stroke after circuit pump OFF → snap 0 %."""
        return self._run_full_close_stroke(
            read=read,
            registry=registry,
            devices=devices,
            switch=switch,
            wait=wait,
            monotonic=monotonic,
            kind="pump_off",
        )

    def _run_overheat_calibrate_close(
        self, *, read, registry, devices, switch, wait=time.sleep, monotonic=time.monotonic
    ) -> dict:
        """Full CLOSE calibration to 0 % while the circuit pump may still be ON.

        Fireplace dump can spike floor above 48 °C with _5 still running
        (R87 confirms 60 s before latch). Fanda: calibrate to 0, then open
        gradually into [target-2, target]. Position estimate is snapped to 0
        (lost/restored), not left mid-stroke.
        """
        return self._run_full_close_stroke(
            read=read,
            registry=registry,
            devices=devices,
            switch=switch,
            wait=wait,
            monotonic=monotonic,
            kind="overheat",
        )

    def _run_full_close_stroke(
        self,
        *,
        read,
        registry,
        devices,
        switch,
        wait=time.sleep,
        monotonic=time.monotonic,
        kind: str = "pump_off",
    ) -> dict:
        """Full CLOSE stroke (+ reserve) → snap 0 %. Pump-off or 48 °C overheat."""
        p = self.profile
        overheat = kind == "overheat"
        running = "closing_overheat" if overheat else "closing_pump_off"
        done = "closing_overheat_done" if overheat else "closing_pump_off_done"
        hold_action = "hold_overheat_closed" if overheat else "hold_pump_off_closed"
        reason = "floor_overheat_calibrate_zero" if overheat else "pump_off_valve_closed"
        phase = "overheat_closed" if overheat else "closed_waiting_pump"
        snap_source = "overheat_calibrate" if overheat else "pump_off_close"
        store = self.position_store()
        self._confirm_hardware(registry, devices)
        open_e, close_e = self.open_close_entities()
        remaining = float(p.calibration_seconds)
        self._force_both_off(read, switch)
        tele0 = {k: v for k, v in store.telemetry().items() if k != "motion"}
        self._status(
            "local_running",
            action=running,
            direction="close",
            seconds=remaining,
            planned_pulse_s=remaining,
            phase_remaining_s=remaining,
            regulation_phase=running,
            regulation_state=running,
            closed_waiting_pump=False,
            overheat_calibrated=False,
            overheat_resume=False,
            relay_open="off",
            relay_close="on",
            motion="closing",
            **tele0,
        )
        stopped = threading.Event()
        watchdog_used = threading.Event()
        interlock_trip = threading.Event()
        off_errors: list = []

        def watchdog():
            if not stopped.wait(float(remaining) + 2.0):
                watchdog_used.set()
                self._off_both(switch, off_errors)

        def interlock_watch():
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

        suffix = "overheat-close" if overheat else "pump-off-close"
        guard = threading.Thread(
            target=watchdog, name=p.thread_name + "-" + suffix, daemon=True
        )
        lock_guard = threading.Thread(
            target=interlock_watch,
            name=p.thread_name + "-" + suffix + "-interlock",
            daemon=True,
        )
        guard.start()
        lock_guard.start()
        problem = None
        t0 = monotonic()
        try:
            switch(entity_id=close_e, desired_on=True)
            wait(float(remaining))
        except BaseException as exc:
            problem = exc
        finally:
            elapsed = max(0.0, float(monotonic() - t0))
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
        self.require(problem is None, "pulse_on_or_wait_failed")
        self.require(not interlock_trip.is_set(), "relay_interlock_opposite_on")
        self.require(proven, "off_readback_unproven")
        self.require(not watchdog_used.is_set(), "off_watchdog_required")
        applied = (
            round(min(remaining, elapsed), 3)
            if elapsed + 1e-6 >= remaining * 0.5
            else remaining
        )
        pos = store.snap_closed(source=snap_source)
        tele = {
            **{k: v for k, v in store.telemetry().items() if k != "motion"},
            **{k: v for k, v in snap.items() if k != "motion"},
        }
        self._status(
            "hold",
            action=hold_action,
            reason=reason,
            regulation_phase=phase,
            regulation_state=phase,
            closed_waiting_pump=not overheat,
            overheat_calibrated=overheat,
            overheat_resume=False,
            seconds=remaining,
            applied_on_seconds=applied,
            phase_remaining_s=0.0,
            planned_pulse_s=remaining,
            motion="hold",
            **tele,
        )
        return {
            "action": done,
            "seconds": remaining,
            "applied_on_seconds": applied,
            "regulation_phase": phase,
            "regulation_state": phase,
            "closed_waiting_pump": not overheat,
            "overheat_calibrated": overheat,
            "overheat_resume": False,
            "position_percent": pos.get("position_percent"),
            **tele,
        }

    def _handle_pump_off_unlocked(
        self, *, read, registry, devices, switch, wait=time.sleep, target_meta=None
    ) -> dict:
        """Pump OFF → ensure valve at 0 %, then wait (no regulation pulses)."""
        store = self.position_store()
        store.note_hold_in_band(False)
        meta = target_meta if isinstance(target_meta, dict) else {}
        if self._pump_off_already_closed(store):
            tele = store.telemetry()
            self._status(
                "hold",
                action="hold_pump_off_closed",
                reason="pump_off_waiting",
                regulation_phase="closed_waiting_pump",
                regulation_state="closed_waiting_pump",
                closed_waiting_pump=True,
                phase_remaining_s=0.0,
                **meta,
                **tele,
            )
            return {
                "action": "hold_pump_off_closed",
                "regulation_phase": "closed_waiting_pump",
                "regulation_state": "closed_waiting_pump",
                "closed_waiting_pump": True,
                **meta,
                **tele,
            }
        return self._run_pump_off_close(
            read=read, registry=registry, devices=devices, switch=switch, wait=wait
        )

    def _handle_overheat_close(
        self,
        *,
        read,
        registry,
        devices,
        switch,
        wait=time.sleep,
        target_meta=None,
        temperature_c=None,
        sensor_age_seconds=None,
    ) -> dict:
        """≥48 °C with pump ON → calibrate to 0 %, then hold closed until cooler."""
        store = self.position_store()
        store.note_hold_in_band(False)
        meta = target_meta if isinstance(target_meta, dict) else {}
        extra = {}
        if temperature_c is not None:
            extra["temperature_c"] = temperature_c
        if sensor_age_seconds is not None:
            extra["sensor_age_seconds"] = sensor_age_seconds
        if self._overheat_already_closed(store):
            tele = store.telemetry()
            self._status(
                "hold",
                action="hold_overheat_closed",
                reason="floor_overheat_waiting_cool",
                regulation_phase="overheat_closed",
                regulation_state="overheat_closed",
                closed_waiting_pump=False,
                overheat_calibrated=True,
                overheat_resume=False,
                phase_remaining_s=0.0,
                **meta,
                **extra,
                **tele,
            )
            return {
                "action": "hold_overheat_closed",
                "regulation_phase": "overheat_closed",
                "regulation_state": "overheat_closed",
                "overheat_calibrated": True,
                "overheat_resume": False,
                **meta,
                **extra,
                **tele,
            }
        return self._run_overheat_calibrate_close(
            read=read, registry=registry, devices=devices, switch=switch, wait=wait
        )

    def _read_pump(self, read) -> str:
        """on, off, or unknown. Unknown must not be treated as off."""
        try:
            return self._relay(read, self.profile.pump_entity)
        except LocalSafetyStop as exc:
            if str(exc) == "relay_state_unknown":
                return "unknown"
            raise

    def _maybe_hold_for_pump(
        self, *, read, registry, devices, switch, wait, pump_off_for_s, target_meta=None,
    ):
        """None when the pump is on and regulation should continue.

        Unknown relay state holds. A confirmed off starts the close to 0 %
        on that cycle. pump_off_for_s stays on the signature for the loop,
        but it no longer delays the close.
        """
        state = self._read_pump(read)
        if state == "on":
            return None
        if state == "unknown":
            return self._hold_pump_not_closed(
                reason="pump_state_unknown",
                action="hold_pump_state_unknown",
                phase="pump_state_unknown",
                target_meta=target_meta,
            )
        _ = pump_off_for_s
        return self._handle_pump_off_unlocked(
            read=read,
            registry=registry,
            devices=devices,
            switch=switch,
            wait=wait,
            target_meta=target_meta,
        )

    def _hold_pump_not_closed(self, *, reason: str, action: str, phase: str, target_meta=None) -> dict:
        """Pump is off or unreadable, but not long enough to drive the valve to 0 %."""
        store = self.position_store()
        meta = target_meta if isinstance(target_meta, dict) else {}
        tele = store.telemetry()
        self._status(
            "hold",
            action=action,
            reason=reason,
            regulation_phase=phase,
            regulation_state="holding",
            closed_waiting_pump=False,
            phase_remaining_s=0.0,
            **meta,
            **tele,
        )
        return {
            "action": action,
            "reason": reason,
            "regulation_phase": phase,
            "regulation_state": "holding",
            "closed_waiting_pump": False,
            **meta,
            **tele,
        }

    def _cycle_unlocked(
        self, *, identity: dict, read, registry, devices, switch, wait=time.sleep,
        pump_off_for_s=None,
    ) -> dict:
        p = self.profile
        target, target_meta = self._effective_target(identity, read=read)
        if target is None:
            store = self.position_store()
            store.note_hold_in_band(False)
            # Still safe-close if pump is already off (no outdoor / curve / setpoint).
            try:
                held = self._maybe_hold_for_pump(
                    read=read,
                    registry=registry,
                    devices=devices,
                    switch=switch,
                    wait=wait,
                    pump_off_for_s=pump_off_for_s,
                    target_meta=target_meta,
                )
                if held is not None:
                    return held
            except Exception:
                pass
            missing = not bool(target_meta.get("setpoint_accepted"))
            reason = (
                "missing_setpoint"
                if missing
                else "outdoor_unavailable_or_curve_incomplete"
            )
            action = "hold_missing_setpoint" if missing else "hold_outdoor_unavailable"
            phase = "awaiting_setpoint" if missing else "hold"
            self._status(
                "hold",
                reason=reason,
                action=action,
                regulation_phase=phase,
                regulation_state="holding",
                target_c=None,
                **{k: v for k, v in target_meta.items() if v is not None},
            )
            return {
                "action": action,
                "reason": reason,
                "regulation_phase": phase,
                "target_c": None,
                **target_meta,
                **store.telemetry(),
            }
        self._confirm_hardware(registry, devices)
        # Soft gate: refuse cycle while energized. Pulse path still force-OFFs.
        if not self._off_verified(read):
            self._force_both_off(read, switch)
        store = self.position_store()
        # Pump off → close to 0 % and wait. Never open or regulate while
        # the circuit pump is off. The close starts on the cycle that sees
        # the pump off; 0 % is reached when that close stroke finishes.
        # Unknown pump state holds and does not start the close.
        held = self._maybe_hold_for_pump(
            read=read,
            registry=registry,
            devices=devices,
            switch=switch,
            wait=wait,
            pump_off_for_s=pump_off_for_s,
            target_meta={**target_meta, "target_c": target},
        )
        if held is not None:
            return held
        # Pump back ON → clear closed-waiting latch and regulate from ~0 %.
        prior = self._load(self.paths.status)
        if prior.get("closed_waiting_pump") or prior.get("regulation_phase") == "closed_waiting_pump":
            self._status(
                "local_running",
                reason="pump_on_resume_regulation",
                closed_waiting_pump=False,
                regulation_phase="pulse",
                regulation_state="regulating",
                **store.telemetry(),
            )
        temp, age, reported_epoch = self._supply(read)
        abs_err = abs(temp - target)
        # 0.1.238: ≥48 °C → full CLOSE calibration to 0 % while the pump may
        # still be ON (fireplace dump / R87 confirm window). Do not wait for
        # AKU. After snap-to-0, hold closed until supply is under the stop.
        if temp >= float(p.max_supply_c):
            return self._handle_overheat_close(
                read=read,
                registry=registry,
                devices=devices,
                switch=switch,
                wait=wait,
                target_meta={**target_meta, "target_c": target},
                temperature_c=temp,
                sensor_age_seconds=age,
            )
        overheat_resume = bool(prior.get("overheat_resume"))
        pos_hint = store.read()
        if (
            prior.get("overheat_calibrated")
            or prior.get("regulation_phase") == "overheat_closed"
            or pos_hint.get("source") == "overheat_calibrate"
        ):
            overheat_resume = True
        # 0.1.219/238: dead-reckon % ignores temperature. If estimate claims
        # mostly open while floor stays far below target, mark heal (keep
        # saturated %) — never invent a closed % / wrap 100→0.
        store.note_thermal_consistency(floor_c=temp, target_c=target)
        # 0.1.246: open until the supply reaches the setpoint (wait at 100 %).
        # After that, close slowly back into [target-2, target] and hold.
        # Motion still does not wait for a fresher sample or for AKU.
        pos_row = store.read()
        try:
            position_percent = (
                float(pos_row["position_percent"])
                if pos_row.get("position_percent") is not None
                else None
            )
        except (TypeError, ValueError):
            position_percent = None
        # After thermal heal, bypass open-limit hold so OPEN can continue
        # while the estimate stays saturated at 100 % (no wrap to 0).
        decide_pct = position_percent
        if pos_row.get("source") == "thermal_inconsistency_reset":
            decide_pct = None
        # Open until this setpoint is reached. Hold 0–2 °C below it only after
        # that. Falling under target-2 °C, or a new setpoint, opens again.
        target_reached = store.note_supply_target(
            supply_c=temp,
            target_c=target,
            band_below_c=p.hold_band_below_c,
        )
        decision = decide_three_point(
            supply_c=temp,
            target_c=target,
            position_percent=decide_pct,
            pump_on=True,
            band_below_c=p.hold_band_below_c,
            supply_ceiling_c=p.supply_ceiling_c,
            open_limit_percent=p.open_limit_percent,
            band_edge_c=p.band_edge_c,
            target_reached=target_reached,
        )
        if decision["action"] == "hold":
            waiting = decision["state"] == "waiting_for_target"
            store.note_hold_in_band(not waiting)
            action = "hold_waiting_for_target" if waiting else "hold_in_band"
            phase = decision["state"]
            resume_now = bool(overheat_resume) and not (
                waiting or decision["reason"] == "in_band"
            )
            self._status(
                "local_running",
                action=action,
                reason=decision["reason"],
                temperature_c=temp,
                sensor_age_seconds=age,
                target_c=target,
                regulation_phase=phase,
                regulation_state=phase,
                phase_remaining_s=0.0,
                planned_pulse_s=None,
                band_low_c=decision["band_low_c"],
                band_high_c=decision["band_high_c"],
                supply_ceiling_c=decision["supply_ceiling_c"],
                overheat_calibrated=False,
                overheat_resume=resume_now,
                **target_meta,
                **store.telemetry(),
            )
            return {
                "action": action,
                "reason": decision["reason"],
                "temperature_c": temp,
                "sensor_age_seconds": age,
                "target_c": target,
                "regulation_phase": phase,
                "regulation_state": phase,
                "phase_remaining_s": 0.0,
                "planned_pulse_s": None,
                "approach_band_c": float(p.hold_band_below_c),
                "band_low_c": decision["band_low_c"],
                "band_high_c": decision["band_high_c"],
                "supply_ceiling_c": decision["supply_ceiling_c"],
                "overheat_calibrated": False,
                "overheat_resume": resume_now,
                **target_meta,
                **store.telemetry(),
            }
        store.note_hold_in_band(False)
        direction = decision["action"]
        timing = self.timing_from_config()
        # After a 48 °C calibrate-to-0, open with the short pulse so the
        # mix cannot slam back over the band. Other opens/closes stay
        # proportional to |ΔT|.
        resume_now = bool(overheat_resume) and direction == "open"
        if resume_now:
            on_seconds = round(float(timing["pulse_seconds_min"]), 2)
        elif decision["state"] == "holding":
            on_seconds = round(float(timing["pulse_seconds_min"]), 2)
        else:
            on_seconds = self.pulse_seconds_for_error(abs_err, timing)
        settle_pause_s = self.pause_seconds_for_error(abs_err, timing)
        sample_budget = self.pulses_budget_for_step(on_seconds)
        sample_stale = age > p.max_sample_age_for_pulse_seconds
        # Never block on sample age / budget / direction flip — after the outer
        # settle pause always step from |ΔT|. Ledger is telemetry only.
        last = self._load(self.paths.last_pulse) if self.paths.last_pulse.exists() else {}
        count = 0
        time_based = bool(sample_stale)
        if last:
            previous = last.get("last_report_epoch")
            if type(previous) in (float, int) and math.isfinite(previous):
                if reported_epoch < previous:
                    # Clock regress: reset ledger, continue timed step.
                    count = 0
                    time_based = True
                elif reported_epoch == previous:
                    raw_count = last.get("pulse_count", 1)
                    if type(raw_count) is int and 0 <= raw_count <= p.max_pulses_per_reading:
                        count = raw_count
                    else:
                        count = 0
                    if count >= sample_budget or count >= p.max_pulses_per_reading:
                        # Soft limit exceeded → still pulse (time-based fallback).
                        time_based = True
                else:
                    count = 0
            else:
                # Corrupt epoch: do not hard-fail the loop — time-based step.
                time_based = True
                count = 0
        open_e, close_e = self.open_close_entities()
        entity = close_e if direction == "close" else open_e
        # Publish intent before motor so UI can show "puls N s".
        self._status(
            "local_running",
            action=direction,
            temperature_c=temp,
            sensor_age_seconds=age,
            target_c=target,
            seconds=on_seconds,
            planned_pulse_s=on_seconds,
            phase_remaining_s=on_seconds,
            regulation_phase=decision["state"],
            regulation_state=decision["state"],
            decision_reason=decision["reason"],
            band_low_c=decision["band_low_c"],
            band_high_c=decision["band_high_c"],
            supply_ceiling_c=decision["supply_ceiling_c"],
            settle_pause_s=settle_pause_s,
            time_based_step=time_based,
            sample_stale=sample_stale,
            completed_pulses_on_sample=count,
            max_pulses_per_report=sample_budget,
            overheat_calibrated=False,
            overheat_resume=resume_now,
            **target_meta,
            **store.telemetry(),
        )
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
                "time_based_step": time_based,
                "settle_pause_s": settle_pause_s,
            },
        )
        return {
            "action": direction,
            "temperature_c": temp,
            "sensor_age_seconds": age,
            "seconds": on_seconds,
            "pulse_seconds": timing["pulse_seconds"],
            "pause_seconds": timing["pause_seconds"],
            "settle_pause_s": settle_pause_s,
            "pulse_seconds_min": timing["pulse_seconds_min"],
            "pulse_seconds_max": timing["pulse_seconds_max"],
            "pulse_error_ref_c": timing["pulse_error_ref_c"],
            "completed_pulses_on_sample": new_count,
            "max_pulses_per_report": sample_budget,
            "time_based_step": time_based,
            "sample_stale": sample_stale,
            "target_c": target,
            "regulation_phase": decision["state"],
            "regulation_state": decision["state"],
            "decision_reason": decision["reason"],
            "band_low_c": decision["band_low_c"],
            "band_high_c": decision["band_high_c"],
            "supply_ceiling_c": decision["supply_ceiling_c"],
            "phase_remaining_s": 0.0,
            "planned_pulse_s": on_seconds,
            "overheat_calibrated": False,
            "overheat_resume": resume_now,
            **target_meta,
            **self.position_store().telemetry(),
        }

    def cycle(
        self, *, identity: dict, read, registry, devices, switch, wait=time.sleep,
        pump_off_for_s=None,
    ) -> dict:
        with self.lock:
            return self._cycle_unlocked(
                identity=identity,
                read=read,
                registry=registry,
                devices=devices,
                switch=switch,
                wait=wait,
                pump_off_for_s=pump_off_for_s,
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
                # Legacy CAS may race motor; cloud bridge is config-only and must
                # accept target/timing while OPEN/CLOSE pulse is active (0.1.216).
                self.require(self._off_verified(read), "setpoint_relays_not_both_off")
            new_target = float(payload["target_c"])
            origin = "cloud" if cloud_bridge else "local_cas"
            changed = (
                current != new_target
                or config.get("temperature_mode", "constant") != temp_mode
                or (curve is not None and config.get("curve") != curve)
                or outdoor_cache is not None
                or bool(timing_patch)
                or not config.get("setpoint_accepted")
                or config.get("setpoint_source") != origin
            )
            if changed:
                config["target_c"] = new_target
                config["temperature_mode"] = temp_mode
                config["setpoint_accepted"] = True
                config["setpoint_source"] = origin
                config["setpoint_accepted_utc"] = datetime.now(timezone.utc).isoformat()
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
                "target_source": meta.get("target_source") or (
                    "cloud" if cloud_bridge else "local_saved"
                ),
                "setpoint_accepted": True,
                "setpoint_status_cs": None,
                "setpoint_session_live": True,
                "temperature_mode": temp_mode,
                "updated_utc": datetime.now(timezone.utc).isoformat(),
            }
            if meta.get("outdoor_c") is not None:
                status_extra["outdoor_c"] = meta["outdoor_c"]
            if previous.get("status") == "locked":
                previous.update(status_extra)
                self._atomic(self.paths.status, previous)
            else:
                # Never stall on a new OWON sample after setpoint — loop steps from |ΔT|.
                # Applies immediately during pulse/pause (cloud bridge; 0.1.216+).
                self._status(
                    "local_running",
                    reason="local_setpoint_updated",
                    action="setpoint_applied",
                    regulation_phase="pulse",
                    regulation_state="regulating",
                    **{k: v for k, v in status_extra.items() if k != "updated_utc"},
                )
            return {
                "action": "local_setpoint_saved",
                "target_c": new_target,
                "effective_target_c": effective,
                "old_target_c": current,
                "temperature_mode": temp_mode,
                "target_source": status_extra["target_source"],
                "setpoint_accepted": True,
                "source": "cloud_floor_mixing_v1" if cloud_bridge else "local_cas",
                "actuation": False,
                "runtime": "local_ha_only",
                "kind": KIND,
                "motor_commands_sent": 0,
            }

    def set_channel1_role(self, *, identity: dict, payload: dict) -> dict:
        """Persist channel1 = open|close locally. Affects cal/regulate/UI labels."""
        p = self.profile
        self.require(identity.get("device_uuid") == p.device_uuid, "wrong_device")
        self.require(isinstance(payload, dict), "channel_map_payload_invalid")
        self.require(
            payload.get("serial") == p.serial
            and payload.get("mode") in (p.manual_mode, "local_channel_map_v1"),
            "channel_map_scope_invalid",
        )
        role = str(payload.get("channel1_role") or "").strip().lower()
        self.require(role in CHANNEL1_ROLES, "channel1_role_invalid")
        self.require(self.is_armed(identity), "not_armed")
        with self.lock:
            # Refuse remap while motor ON / calibrating / pulse.
            status = self._load(self.paths.status)
            self.require(
                str(status.get("status") or "") not in ("pulse_active", "calibrating"),
                "channel_map_busy",
            )
            store = self.position_store()
            self.require(not store.read_calibration().get("active"), "channel_map_busy")
            config = self._load(self.paths.config)
            self.require(self._valid_config(config, identity), "not_armed")
            config["channel1_role"] = role
            self._atomic(self.paths.config, config)
            snap = {}
            try:
                read, *_rest = self._ha()
                snap = self._relay_snapshot(read)
            except Exception:
                pass
            cmap = self.channel_map_telemetry(config)
            self._status(
                status.get("status") or "local_running",
                reason="channel1_role_updated",
                **cmap,
                **{k: v for k, v in snap.items() if k != "motion"},
                motion=snap.get("motion") or status.get("motion") or "hold",
            )
            return {
                "action": "channel1_role_set",
                "channel1_role": role,
                **cmap,
                "runtime": "local_ha_only",
                "actuation": False,
            }

    def enter_manual_mode(self, *, identity: dict, payload: dict) -> dict:
        """Pause auto regulation for short jog pulses (timeout or exit)."""
        p = self.profile
        self.require(identity.get("device_uuid") == p.device_uuid, "wrong_device")
        self.require(isinstance(payload, dict), "manual_payload_invalid")
        self.require(
            payload.get("serial") == p.serial and payload.get("mode") == p.manual_mode,
            "manual_scope_invalid",
        )
        self.require(self.is_armed(identity), "not_armed")
        timeout_s = payload.get("timeout_s", MANUAL_MODE_TIMEOUT_S)
        try:
            timeout_s = float(timeout_s)
        except (TypeError, ValueError):
            timeout_s = MANUAL_MODE_TIMEOUT_S
        self.require(
            math.isfinite(timeout_s)
            and MANUAL_MODE_TIMEOUT_MIN_S <= timeout_s <= MANUAL_MODE_TIMEOUT_MAX_S,
            "manual_timeout_invalid",
        )
        pulse_default = payload.get("pulse_seconds", 5.0)
        try:
            pulse_default = float(pulse_default)
        except (TypeError, ValueError):
            pulse_default = 5.0
        if not math.isfinite(pulse_default):
            pulse_default = 5.0
        pulse_default = min(MANUAL_PULSE_MAX_S, max(MANUAL_PULSE_MIN_S, pulse_default))
        with self.lock:
            store = self.position_store()
            if store.read_calibration().get("active"):
                store.abort_calibration("manual_mode_abort_calibration")
            blob = {
                "active": True,
                "entered_utc": datetime.now(timezone.utc).isoformat(),
                "timeout_s": round(timeout_s, 1),
                "pulse_seconds": round(pulse_default, 1),
                "last_action": "enter",
            }
            self._status(
                "manual_idle",
                manual_mode=blob,
                reason="manual_mode_entered",
                regulation_state="manual",
                regulation_enabled=False,
            )
            return {
                "action": "manual_entered",
                "timeout_s": blob["timeout_s"],
                "pulse_seconds": blob["pulse_seconds"],
                "manual_mode_active": True,
                "runtime": "local_ha_only",
                "actuation": False,
            }

    def exit_manual_mode(
        self, *, identity: dict, payload: dict | None = None, reason: str = "manual_exit"
    ) -> dict:
        p = self.profile
        self.require(identity.get("device_uuid") == p.device_uuid, "wrong_device")
        with self.lock:
            return self._exit_manual_unlocked(reason=reason)

    def _exit_manual_unlocked(self, *, reason: str) -> dict:
        prior = self._load(self.paths.status)
        blob = dict(prior.get("manual_mode") or {})
        blob["active"] = False
        blob["last_action"] = "exit"
        blob["exited_utc"] = datetime.now(timezone.utc).isoformat()
        self._status(
            "local_running",
            manual_mode=blob,
            reason=reason,
            regulation_state="regulating",
            regulation_enabled=True,
        )
        return {
            "action": "manual_exited",
            "reason": reason,
            "manual_mode_active": False,
            "runtime": "local_ha_only",
            "actuation": False,
        }

    def manual_stop(self, *, identity: dict, payload: dict, read=None, switch=None) -> dict:
        """Force both OFF; stay in manual mode."""
        p = self.profile
        self.require(identity.get("device_uuid") == p.device_uuid, "wrong_device")
        self.require(isinstance(payload, dict), "manual_payload_invalid")
        self.require(
            payload.get("serial") == p.serial and payload.get("mode") == p.manual_mode,
            "manual_scope_invalid",
        )
        if read is None or switch is None:
            r, _reg, _dev, sw = self._ha()
            read = read or r
            switch = switch or sw
        with self.lock:
            man = self.manual_state()
            self.require(man.get("manual_mode_active"), "manual_mode_inactive")
            snap = self._force_both_off(read, switch)
            prior = self._load(self.paths.status)
            blob = dict(prior.get("manual_mode") or {})
            blob["active"] = True
            blob["last_action"] = "stop"
            self._status(
                "manual_idle",
                manual_mode=blob,
                reason="manual_stop",
                regulation_state="manual",
                **{k: v for k, v in snap.items() if k != "motion"},
                motion=snap.get("motion") or "hold",
            )
            return {
                "action": "manual_stop",
                "manual_mode_active": True,
                **snap,
                "runtime": "local_ha_only",
                "actuation": True,
            }

    def manual_pulse(
        self,
        *,
        identity: dict,
        payload: dict,
        read=None,
        registry=None,
        devices=None,
        switch=None,
        wait=time.sleep,
    ) -> dict:
        """Short OPEN/CLOSE jog while regulation is paused."""
        p = self.profile
        self.require(identity.get("device_uuid") == p.device_uuid, "wrong_device")
        self.require(isinstance(payload, dict), "manual_payload_invalid")
        self.require(
            payload.get("serial") == p.serial and payload.get("mode") == p.manual_mode,
            "manual_scope_invalid",
        )
        direction = str(payload.get("direction") or payload.get("action") or "").lower()
        if direction in ("pulse_open", "open", "otevirat", "otevírat"):
            direction = "open"
        elif direction in ("pulse_close", "close", "zavirat", "zavírat"):
            direction = "close"
        else:
            raise LocalSafetyStop("manual_direction_invalid")
        seconds = payload.get("pulse_seconds", payload.get("seconds", 5.0))
        try:
            seconds = float(seconds)
        except (TypeError, ValueError):
            raise LocalSafetyStop("manual_pulse_seconds_invalid")
        self.require(
            math.isfinite(seconds)
            and MANUAL_PULSE_MIN_S <= seconds <= MANUAL_PULSE_MAX_S,
            "manual_pulse_seconds_out_of_band",
        )
        self.require(self.is_armed(identity), "not_armed")
        if read is None or registry is None or devices is None or switch is None:
            r, reg, dev, sw = self._ha()
            read = read or r
            registry = registry or reg
            devices = devices or dev
            switch = switch or sw
        with self.lock:
            man = self.manual_state()
            self.require(man.get("manual_mode_active"), "manual_mode_inactive")
            store = self.position_store()
            self.require(not store.read_calibration().get("active"), "manual_blocked_calibrating")
            # Soft floor gate — same as regulate.
            temp, age, _ = self._supply(read)
            self.require(temp < p.max_supply_c, "floor_overheat_or_invalid")
            self._confirm_hardware(registry, devices)
            open_e, close_e = self.open_close_entities()
            entity = open_e if direction == "open" else close_e
            prior = self._load(self.paths.status)
            blob = dict(prior.get("manual_mode") or {})
            blob["active"] = True
            blob["pulse_seconds"] = round(seconds, 1)
            blob["last_action"] = "pulse_" + direction
            # Keep entered_utc / timeout from prior enter.
            self._status(
                "pulse_active",
                manual_mode=blob,
                reason="manual_pulse_" + direction,
                regulation_state=("opening" if direction == "open" else "closing"),
            )
            self._pulse(
                read,
                switch,
                entity,
                seconds,
                wait=wait,
                allow_manual_band=True,
            )
            snap = self._relay_snapshot(read)
            blob = dict(self._load(self.paths.status).get("manual_mode") or blob)
            blob["active"] = True
            blob["last_action"] = "pulse_" + direction
            self._status(
                "manual_idle",
                manual_mode=blob,
                reason="manual_pulse_complete",
                regulation_state="manual",
                **{k: v for k, v in snap.items() if k != "motion"},
                motion=snap.get("motion") or "hold",
            )
            return {
                "action": "manual_pulse_" + direction,
                "direction": direction,
                "seconds": seconds,
                "manual_mode_active": True,
                **snap,
                **self.channel_map_telemetry(),
                "runtime": "local_ha_only",
                "actuation": True,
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
            # Calibrate preempts manual jog.
            prior = self._load(self.paths.status)
            if bool((prior.get("manual_mode") or {}).get("active")):
                blob = dict(prior.get("manual_mode") or {})
                blob["active"] = False
                blob["last_action"] = "exit_for_calibrate"
                self._status(
                    prior.get("status") or "local_running",
                    manual_mode=blob,
                    reason="calibrate_abort_manual",
                )
            store = self.position_store()
            cal = store.request_calibration(mode=mode)
            self._status(
                "calibrate_requested",
                calibration_mode=mode,
                calibration_seconds=p.calibration_seconds,
                calibration_phase="requested",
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
        open_e, close_e = self.open_close_entities()
        try:
            remaining = float(cal.get("duration_s") or p.calibration_seconds)
        except (TypeError, ValueError):
            remaining = float(p.calibration_seconds)
        if not math.isfinite(remaining) or remaining <= 0:
            remaining = float(p.calibration_seconds)
        # Dead-time before CLOSE ON. Stroke timer starts at motor_on.
        self._force_both_off(read, switch)
        store.mark_calibration_running()
        remaining = store.remaining_calibration_s() or remaining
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
            switch(entity_id=close_e, desired_on=True)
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
        if not proven or watchdog_used.is_set():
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

    def _lock_recovery_path(self) -> Path:
        """Durable attempt counter beside status (survives calibrate_requested paint)."""
        name = self.paths.status.name
        if name.endswith("_status.json"):
            return self.paths.status.with_name(
                name[: -len("_status.json")] + "_lock_recovery.json"
            )
        return self.paths.status.with_name(self.paths.status.stem + "_lock_recovery.json")

    def _lock_recovery_load(self) -> dict:
        raw = self._load(self._lock_recovery_path())
        return raw if isinstance(raw, dict) else {}

    def _lock_recovery_save(self, data: dict) -> None:
        blob = dict(data or {})
        blob["updated_utc"] = datetime.now(timezone.utc).isoformat()
        self._atomic(self._lock_recovery_path(), blob)

    def _lock_recovery_reset(self) -> None:
        self._lock_recovery_save(
            {
                "attempts": 0,
                "exhausted": False,
                "last_reason": None,
                "next_attempt_utc": None,
                "alarm_cs": None,
            }
        )

    def _lock_recovery_cooldown_s(self, attempts_after: int) -> float:
        """Exponential backoff after attempt N (1-based), capped."""
        n = max(1, int(attempts_after))
        delay = float(LOCK_RECOVERY_COOLDOWN_BASE_S) * (2.0 ** (n - 1))
        return min(float(LOCK_RECOVERY_COOLDOWN_CAP_S), delay)

    def _lock_recovery_telemetry(self, rec: dict | None = None) -> dict:
        data = rec if isinstance(rec, dict) else self._lock_recovery_load()
        attempts = int(data.get("attempts") or 0)
        exhausted = bool(data.get("exhausted"))
        return {
            "lock_recovery_attempts": attempts,
            "lock_recovery_max_attempts": int(LOCK_RECOVERY_MAX_ATTEMPTS),
            "lock_recovery_exhausted": exhausted,
            "lock_recovery_next_attempt_utc": data.get("next_attempt_utc"),
            "lock_recovery_alarm_cs": (
                LOCK_RECOVERY_ALARM_CS if exhausted else data.get("alarm_cs")
            ),
            "lock_recovery_last_reason": data.get("last_reason"),
        }

    def _handle_locked_recovery(
        self,
        *,
        state: dict,
        read,
        registry,
        devices,
        switch,
        store,
        sleep,
        pause_s: float,
    ) -> str:
        """Any mixer lock → settle/backoff → prove OFF → CLOSE calibrate → resume.

        Returns loop hint: 'continue'. Never touches floor/fireplace pumps (R87).
        After LOCK_RECOVERY_MAX_ATTEMPTS: fail-safe locked alarm — no OPEN
        regulation. If the circuit pump is already OFF and both servo relays
        can be proven OFF, still run pump-off CLOSE → 0 % (hot-floor safety);
        stuck-ON (OFF unproven) keeps the prior no-motor behavior.
        """
        reason = str(state.get("reason") or "") or "locked"
        rec = self._lock_recovery_load()
        tele = self._lock_recovery_telemetry(rec)
        now = datetime.now(timezone.utc)

        if bool(rec.get("exhausted")) or int(rec.get("attempts") or 0) >= int(
            LOCK_RECOVERY_MAX_ATTEMPTS
        ):
            if not rec.get("exhausted"):
                rec = {
                    **rec,
                    "exhausted": True,
                    "attempts": int(LOCK_RECOVERY_MAX_ATTEMPTS),
                    "last_reason": reason,
                    "alarm_cs": LOCK_RECOVERY_ALARM_CS,
                    "next_attempt_utc": None,
                }
                self._lock_recovery_save(rec)
            # 0.1.224: exhausted must not leave the valve mid-open while R87
            # already stopped the floor pump (house satisfied / fire cold).
            pump_off = False
            try:
                pump_off = self._relay(read, self.profile.pump_entity) != "on"
            except Exception:
                pump_off = False
            if pump_off and not self._pump_off_already_closed(store):
                try:
                    detail = self._run_pump_off_close(
                        read=read,
                        registry=registry,
                        devices=devices,
                        switch=switch,
                        wait=sleep,
                    )
                except Exception:
                    detail = None
                if isinstance(detail, dict):
                    try:
                        snap = self._relay_snapshot(read)
                    except Exception:
                        snap = {}
                    skip = {"motion", "position_percent"}
                    self._status(
                        "locked",
                        reason="lock_recovery_exhausted",
                        regulation_state="locked_alarm",
                        off_commands_ok=True,
                        closed_waiting_pump=True,
                        regulation_phase="closed_waiting_pump",
                        action="hold_pump_off_closed",
                        **self._lock_recovery_telemetry(rec),
                        **{
                            k: v
                            for k, v in store.telemetry().items()
                            if k not in skip
                        },
                        **{k: v for k, v in snap.items() if k not in skip},
                        motion=snap.get("motion") or "hold",
                        position_percent=detail.get("position_percent"),
                    )
                    self._pause_interruptible(sleep, pause_s, store=store)
                    return "continue"
            try:
                snap = self._relay_snapshot(read)
            except Exception:
                snap = {}
            self._status(
                "locked",
                reason="lock_recovery_exhausted",
                regulation_state="locked_alarm",
                off_commands_ok=False,
                **self._lock_recovery_telemetry(rec),
                **{k: v for k, v in store.telemetry().items() if k != "motion"},
                **{k: v for k, v in snap.items() if k != "motion"},
                motion=snap.get("motion") or "hold",
            )
            self._pause_interruptible(sleep, pause_s, store=store)
            return "continue"

        next_raw = rec.get("next_attempt_utc")
        next_at = None
        if next_raw:
            try:
                next_at = datetime.fromisoformat(str(next_raw).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                next_at = None
        if next_at is not None and next_at.tzinfo is None:
            next_at = next_at.replace(tzinfo=timezone.utc)
        if next_at is not None and now < next_at:
            wait_s = min(
                float(pause_s),
                max(1.0, (next_at - now).total_seconds()),
            )
            try:
                snap = self._relay_snapshot(read)
            except Exception:
                snap = {}
            self._status(
                "locked",
                reason=reason,
                regulation_state="locked_recovery_wait",
                **tele,
                **{k: v for k, v in snap.items() if k != "motion"},
                motion=snap.get("motion") or "hold",
            )
            self._pause_interruptible(sleep, wait_s, store=store)
            return "continue"

        # First attempt: short settle so Zigbee can settle after the fault.
        if int(rec.get("attempts") or 0) == 0 and float(LOCK_RECOVERY_SETTLE_S) > 0:
            sleep(float(LOCK_RECOVERY_SETTLE_S))

        attempts = int(rec.get("attempts") or 0) + 1
        cooldown = self._lock_recovery_cooldown_s(attempts)
        next_attempt = datetime.now(timezone.utc) + timedelta(seconds=cooldown)

        try:
            snap = self._force_both_off(read, switch)
            off_ok = True
        except LocalSafetyStop:
            snap = self._relay_snapshot(read)
            off_ok = False

        if not off_ok:
            exhausted = attempts >= int(LOCK_RECOVERY_MAX_ATTEMPTS)
            rec = {
                "attempts": attempts,
                "exhausted": exhausted,
                "last_reason": reason,
                "last_outcome": "off_unproven",
                "next_attempt_utc": None if exhausted else next_attempt.isoformat(),
                "alarm_cs": LOCK_RECOVERY_ALARM_CS if exhausted else None,
            }
            self._lock_recovery_save(rec)
            self._status(
                "locked",
                reason=reason if not exhausted else "lock_recovery_exhausted",
                regulation_state=(
                    "locked_alarm" if exhausted else "locked_recovery_off_failed"
                ),
                off_commands_ok=False,
                **self._lock_recovery_telemetry(rec),
                **{k: v for k, v in snap.items() if k != "motion"},
                motion=snap.get("motion") or "hold",
            )
            wait_s = min(float(pause_s), max(1.0, float(cooldown)))
            self._pause_interruptible(sleep, wait_s, store=store)
            return "continue"

        # Both OFF proven — queue CLOSE calibration; loop executes it next.
        # Still count this attempt; if calibrate later fails, cooldown applies.
        rec = {
            "attempts": attempts,
            "exhausted": False,
            "last_reason": reason,
            "last_outcome": "calibrate_queued",
            "next_attempt_utc": next_attempt.isoformat(),
            "alarm_cs": None,
        }
        self._lock_recovery_save(rec)
        store.request_calibration(mode="auto")
        tele_pos = {
            k: v
            for k, v in store.telemetry().items()
            if k not in ("motion", "calibration_mode", "calibration_phase")
        }
        self._status(
            "calibrate_requested",
            reason="lock_recovery_calibrate",
            calibration_mode="auto",
            calibration_seconds=self.profile.calibration_seconds,
            calibration_phase="requested",
            lock_recovery_trigger_reason=reason,
            regulation_state="calibrating",
            **self._lock_recovery_telemetry(rec),
            **tele_pos,
            **{k: v for k, v in snap.items() if k != "motion"},
            motion="calibrating",
        )
        return "continue"

    def _pause_interruptible(self, sleep, pause_s: float, *, store=None, reason="settle_pause") -> None:
        """Settle wait that wakes early for queued calibrate or manual enter.

        Decrements by requested chunk length (not wall clock) so injected
        test sleeps and real time.sleep both complete the settle window.
        Publishes regulation_phase=pause + phase_remaining_s each second for UI.
        """
        remaining = max(0.0, float(pause_s))
        while remaining > 0:
            try:
                prior = self._load(self.paths.status)
                snap = {}
                try:
                    # Prefer last known relays; avoid HA I/O if helpers unavailable.
                    for key in ("relay_open", "relay_close", "relays_both_on", "relays_both_off", "motion"):
                        if key in prior:
                            snap[key] = prior[key]
                except Exception:
                    snap = {}
                planned = prior.get("planned_pulse_s") or prior.get("last_pulse_seconds") or prior.get("seconds")
                # Never clobber hold/locked/calibrating with a "running" paint.
                prior_kind = str(prior.get("status") or "local_running")
                kind = (
                    prior_kind
                    if prior_kind in ("hold", "locked", "calibrating", "armed")
                    else "local_running"
                )
                preserved = {
                    k: prior[k]
                    for k in prior
                    if str(k).startswith("lock_recovery_")
                }
                # Keep pump-off / exhausted close markers across settle paints.
                for key in (
                    "closed_waiting_pump",
                    "off_commands_ok",
                    "action",
                ):
                    if key in prior and prior[key] is not None:
                        preserved[key] = prior[key]
                payload = {
                    "action": prior.get("action") or "hold_settle_pause",
                    "reason": prior.get("reason") or reason,
                    "phase_remaining_s": round(remaining, 1),
                    "planned_pulse_s": planned,
                    "temperature_c": prior.get("temperature_c"),
                    "target_c": prior.get("target_c"),
                    **preserved,
                    **snap,
                }
                if kind == "local_running":
                    # Only the post-pulse settle path may publish pause countdown.
                    payload["regulation_phase"] = "pause"
                    payload["regulation_state"] = "pausing"
                    payload["action"] = "hold_settle_pause"
                    payload["reason"] = reason
                else:
                    # hold/locked/calibrating: never keep a stale pause phase in UI.
                    prior_phase = str(prior.get("regulation_phase") or "")
                    if prior_phase in ("pause", "pulse", ""):
                        payload["regulation_phase"] = (
                            "hold_sensor" if kind == "hold" else prior_phase or kind
                        )
                    else:
                        payload["regulation_phase"] = prior.get("regulation_phase")
                self._status(kind, **{k: v for k, v in payload.items() if v is not None})
            except Exception:
                pass
            chunk = min(1.0, remaining)
            sleep(chunk)
            remaining -= chunk
            try:
                st = store or self.position_store()
                if st.read_calibration().get("active"):
                    return
                if self.manual_state().get("manual_mode_active"):
                    return
            except Exception:
                return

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
        migrated_timing = False
        pump_off_since = None
        while True:
            try:
                identity = load_identity()
                store = self.position_store()
                cal = store.read_calibration()
                if not migrated_timing:
                    self.ensure_persisted_timing()
                    self.ensure_setpoint_metadata()
                    migrated_timing = True
                # Default far pause for idle/safety paths; cycle uses adaptive settle.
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
                # Skip while locked / calibrate queued — 0.1.222 lock recovery owns that.
                status_now = self._load(self.paths.status)
                status_kind = str(status_now.get("status") or "")
                try:
                    idle_snap = self._relay_snapshot(read)
                    if status_kind not in (
                        "pulse_active",
                        "locked",
                        "calibrating",
                        "calibrate_requested",
                    ) and (
                        idle_snap.get("relays_both_on")
                        or (
                            not cal.get("active")
                            and (
                                idle_snap.get("relay_open") == "on"
                                or idle_snap.get("relay_close") == "on"
                            )
                        )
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
                            self._pause_interruptible(sleep, pause_s, store=store)
                            continue
                except Exception:
                    pass
                # Manual jog: pause auto regulation; timeout → resume.
                man = self.manual_state(status_now)
                if man.get("manual_mode_active"):
                    if man.get("manual_remaining_s") is not None and man["manual_remaining_s"] <= 0:
                        try:
                            with self.lock:
                                self._exit_manual_unlocked(reason="manual_timeout")
                                try:
                                    snap = self._force_both_off(read, switch)
                                except LocalSafetyStop:
                                    snap = self._relay_snapshot(read)
                                self._status(
                                    "local_running",
                                    reason="manual_timeout",
                                    **{k: v for k, v in snap.items() if k != "motion"},
                                    motion=snap.get("motion") or "hold",
                                )
                        except Exception:
                            pass
                        sleep(1.0)
                        continue
                    # Publish live relay truth while idle in manual.
                    try:
                        snap = self._relay_snapshot(read)
                        blob = dict(status_now.get("manual_mode") or {})
                        blob["active"] = True
                        self._status(
                            "manual_idle",
                            manual_mode=blob,
                            reason="manual_idle_refresh",
                            regulation_state="manual",
                            **{k: v for k, v in snap.items() if k != "motion"},
                            motion=snap.get("motion") or "hold",
                        )
                    except Exception:
                        pass
                    sleep(1.0)
                    continue
                if cal.get("active"):
                    phase = str(cal.get("phase") or "")
                    grace = store.start_grace_remaining_s()
                    if phase in ("requested", "") and grace is not None and grace <= 0:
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
                        sleep(min(5.0, pause_s))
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
                        self._lock_recovery_reset()
                        resume = {
                            **detail,
                            **snap,
                            "reason": "post_calibrate_regulate",
                            "regulation_state": "regulating",
                            "motion": snap.get("motion") or "hold",
                            **self._lock_recovery_telemetry(),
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
                    self._pause_interruptible(sleep, pause_s, store=store)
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
                    self._pause_interruptible(sleep, pause_s, store=store)
                    continue
                if state.get("status") == "locked":
                    # 0.1.222: any lock → OFF prove → CLOSE calibrate → resume
                    # (max LOCK_RECOVERY_MAX_ATTEMPTS). Pumps/R87 untouched.
                    # 0.1.224: exhausted + pump OFF → still CLOSE to 0 %.
                    self._handle_locked_recovery(
                        state=state,
                        read=read,
                        registry=registry,
                        devices=devices,
                        switch=switch,
                        store=store,
                        sleep=sleep,
                        pause_s=pause_s,
                    )
                    active = False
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
                    pump_state = "unknown"
                    try:
                        pump_state = self._read_pump(read)
                    except LocalSafetyStop:
                        pump_state = "unknown"
                    if pump_state == "off":
                        if pump_off_since is None:
                            pump_off_since = time.monotonic()
                        off_for = time.monotonic() - pump_off_since
                    elif pump_state == "on":
                        pump_off_since = None
                        off_for = None
                    else:
                        pump_off_since = None
                        off_for = 0.0
                    detail = self.cycle(
                        identity=identity,
                        read=read,
                        registry=registry,
                        devices=devices,
                        switch=switch,
                        wait=pulse_wait,
                        pump_off_for_s=off_for,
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
                    if detail.get("action") in (
                        "hold_in_band",
                        "hold_waiting_for_target",
                        "hold_pump_off_pending",
                        "hold_pump_state_unknown",
                    ):
                        # Quiet hold or waiting at 100 %: short poll only.
                        # Never run settle-pause UI without a pulse
                        # (video 043349: 25 °C target + 24.6 °C water looked
                        # like endless „pauza zbývá“). Waiting for an
                        # unreachable target has no timeout.
                        sleep(1.0)
                        continue
                    # Adaptive settle after a real OPEN/CLOSE pulse only.
                    settle = detail.get("settle_pause_s")
                    if isinstance(settle, (int, float)) and math.isfinite(settle):
                        pause_s = float(settle)
                    else:
                        try:
                            err = abs(
                                float(detail.get("temperature_c"))
                                - float(detail.get("target_c"))
                            )
                            pause_s = self.pause_seconds_for_error(err)
                        except (TypeError, ValueError):
                            pause_s = self.pause_seconds_runtime()
                except LocalSafetyStop as exc:
                    reason = str(exc)
                    try:
                        snap = self._force_both_off(read, switch)
                        off_ok = True
                    except LocalSafetyStop:
                        snap = self._relay_snapshot(read)
                        off_ok = False
                    sensor_hold = reason in (
                        "floor_stale",
                        "floor_invalid",
                        "floor_offline",
                        "floor_overheat_or_invalid",
                        "floor_pump_not_running",
                    )
                    if sensor_hold:
                        # 0.1.219: never reuse settle-pause paint after a real pulse.
                        # Leftover regulation_phase=pause + full pause_s sleep looked like
                        # endless „settle pauza N s zbývá“ while OPEN was blocked (cloud
                        # can still show floor °C from a different telemetry path).
                        hold_payload = {
                            **snap,
                            "reason": reason,
                            "action": "hold_" + reason,
                            "regulation_phase": "hold_sensor",
                            "phase_remaining_s": 0.0,
                            "regulation_state": "holding",
                            "settle_pause_s": None,
                        }
                        if off_ok:
                            self._status("hold", **hold_payload)
                        else:
                            self._status(
                                "locked",
                                reason="relay_off_unconfirmed_sensor_hold",
                                off_commands_ok=False,
                                action="hold_" + reason,
                                regulation_phase="hold_sensor",
                                phase_remaining_s=0.0,
                                **snap,
                            )
                        sleep(1.0)
                        continue
                    self._status(
                        "locked",
                        reason=reason,
                        off_commands_ok=off_ok,
                        **snap,
                    )
                    pause_s = self.pause_seconds_runtime()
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
                    pause_s = self.pause_seconds_runtime()
                self._pause_interruptible(sleep, pause_s, store=store)
            except Exception:
                logging.exception(
                    "three_point_mixing_valve supervisor failure; no blind motion"
                )
                self._pause_interruptible(sleep, self.pause_seconds_runtime(), store=store)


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
    transport = str(overrides.pop("transport", "zigbee") or "zigbee")
    if transport not in ("zigbee", "modbus_rtu"):
        raise ValueError("valve_transport_invalid")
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
        transport=transport,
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
            "hold_band_below_c",
            "supply_ceiling_c",
            "max_pulses_per_reading",
            "max_sample_age_s",
            "max_supply_c",
        ],
        "topology": {
            "typical": "buffer -> three_point_mixing_valve -> heating_circuit",
            "heat_sources_into_buffer": ["heat_pump", "fireplace", "solid_fuel_boiler"],
        },
    }
