"""Dead-reckoning valve position (%) for three_point_mixing_valve.

0 % = fully closed, 100 % = fully open. Stroke seconds map motor ON time to
percent. Endstops exist on the actuator — over-travel is electrically safe.
Calibration drives CLOSE for stroke+margin (~150 s) then snaps to 0 %.

0.1.219: when the estimate claims mostly-open but floor stays far below
target for a sustained window, invalidate the estimate (thermal heal). Cloud
never writes position_percent — drift is local dead-reckoning only.

0.1.238 additive: thermal heal never invents a seed % (10) and never wraps
100→0. Dead-reckon saturates in [0, 100]: further OPEN at 100 stays 100;
further CLOSE at 0 stays 0. Decrease only on real CLOSE pulses. Cumulative
OPEN >= stroke (+ reserve = calibration_seconds) hard-syncs known 100 %
(endstop_open_snap, calibrated=True) — second calibration without CLOSE.
Symmetric CLOSE full-travel → known 0 %. During active CLOSE calibration
telemetry reports unknown until that stroke finishes.

Local disk only; no cloud imports.
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Requested calibration may sit in the mixer loop queue (pause sleep).
# Stroke timer (ends_utc) starts only at motor_on — not at queue time.
CALIBRATION_START_GRACE_S = 600.0

# Thermal inconsistency heal (estimate vs floor temperature).
# High % + large below-target ΔT for THERMAL_HEAL_HOLD_S → mark uncalibrated
# / heal flag so open-limit waiting can be bypassed. Never invent a closed %
# and never wrap a saturated 100 % back to 0 without a CLOSE pulse.
THERMAL_HEAL_HIGH_PCT = 70.0
THERMAL_HEAL_DELTA_C = 8.0
THERMAL_HEAL_HOLD_S = 90.0
# Legacy constant kept for callers; heal no longer seeds a fake %.
THERMAL_HEAL_SEED_PCT = 10.0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_iso(raw: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


@dataclass
class PositionPaths:
    position: Path
    calibration: Path


class ValvePositionStore:
    """Persist estimated opening and durable calibration progress."""

    def __init__(
        self,
        paths: PositionPaths,
        *,
        stroke_seconds: float = 120.0,
        calibration_seconds: float = 150.0,
        auto_interval_s: float = 7 * 24 * 3600,
        auto_min_hold_s: float = 600.0,
        auto_near_closed_pct: float = 25.0,
        atomic_writer=None,
        loader=None,
    ):
        self.paths = paths
        self.stroke_seconds = float(stroke_seconds)
        self.calibration_seconds = float(calibration_seconds)
        self.auto_interval_s = float(auto_interval_s)
        self.auto_min_hold_s = float(auto_min_hold_s)
        self.auto_near_closed_pct = float(auto_near_closed_pct)
        self._atomic = atomic_writer or self._default_atomic
        self._load = loader or self._default_load

    def _default_atomic(self, path: Path, value: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as out:
            json.dump(value, out, ensure_ascii=False, sort_keys=True)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def _default_load(self, path: Path) -> dict:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def blank(self) -> dict:
        return {
            "schema": 1,
            "position_percent": None,
            "calibrated": False,
            "stroke_seconds": self.stroke_seconds,
            "updated_utc": _iso(_now()),
            "source": "unknown",
            "motion": "hold",
            "last_calibrated_utc": None,
            "hold_in_band_since_utc": None,
            "thermal_mismatch_since_utc": None,
            "last_thermal_heal_utc": None,
            "last_thermal_heal_reason": None,
            # Cumulative motor ON in the current direction (reset on reverse).
            "open_travel_s": 0.0,
            "close_travel_s": 0.0,
            # True after supply has reached the current setpoint. Cleared when
            # the supply falls below target-2 °C, the setpoint changes, the
            # pump-off close finishes, or the 48 °C safety close finishes.
            "supply_reached_target": False,
            "supply_reached_for_target_c": None,
        }

    def read(self) -> dict:
        data = self._load(self.paths.position)
        if not data:
            return self.blank()
        out = self.blank()
        out.update(data)
        out["stroke_seconds"] = self.stroke_seconds
        pct = out.get("position_percent")
        if pct is not None:
            try:
                pct = float(pct)
            except (TypeError, ValueError):
                pct = None
            if pct is not None and math.isfinite(pct):
                out["position_percent"] = round(max(0.0, min(100.0, pct)), 1)
            else:
                out["position_percent"] = None
        return out

    def write(self, data: dict) -> dict:
        payload = dict(data)
        payload["schema"] = 1
        payload["stroke_seconds"] = self.stroke_seconds
        payload["updated_utc"] = _iso(_now())
        pct = payload.get("position_percent")
        if pct is not None:
            payload["position_percent"] = round(
                max(0.0, min(100.0, float(pct))), 1
            )
        self._atomic(self.paths.position, payload)
        return payload

    def set_motion(self, motion: str) -> dict:
        data = self.read()
        data["motion"] = motion
        return self.write(data)

    def note_source_exceeded(self, exceeded: bool) -> dict:
        """Remember that supply has already run above the valve band."""
        data = self.read()
        data["source_has_exceeded"] = bool(exceeded)
        return self.write(data)

    def note_hold_in_band(self, active: bool) -> dict:
        data = self.read()
        if active:
            if not data.get("hold_in_band_since_utc"):
                data["hold_in_band_since_utc"] = _iso(_now())
        else:
            data["hold_in_band_since_utc"] = None
        data["motion"] = "hold"
        return self.write(data)

    def _travel_s(self, data: dict, key: str) -> float:
        try:
            v = float(data.get(key) or 0.0)
        except (TypeError, ValueError):
            v = 0.0
        if not math.isfinite(v) or v < 0.0:
            v = 0.0
        return v

    def _snap_known_open(self, data: dict) -> None:
        """Second calibration: physical OPEN endstop → known 100 %."""
        data["position_percent"] = 100.0
        data["calibrated"] = True
        data["last_calibrated_utc"] = _iso(_now())
        data["source"] = "endstop_open_snap"
        data["thermal_mismatch_since_utc"] = None

    def _snap_known_closed(self, data: dict, *, source: str = "endstop_close_snap") -> None:
        """CLOSE full-travel → known 0 % (must not be overwritten by heal wrap)."""
        data["position_percent"] = 0.0
        data["calibrated"] = True
        data["last_calibrated_utc"] = _iso(_now())
        data["source"] = source
        data["thermal_mismatch_since_utc"] = None
        data["supply_reached_target"] = False
        data["supply_reached_for_target_c"] = None

    def note_supply_target(
        self, *, supply_c: float, target_c: float, band_below_c: float
    ) -> bool:
        """Remember that this setpoint was reached; clear if it falls out of band."""
        data = self.read()
        try:
            supply = float(supply_c)
            target = float(target_c)
            band = float(band_below_c)
        except (TypeError, ValueError):
            return False
        if not all(math.isfinite(v) for v in (supply, target, band)) or band <= 0:
            return False
        stored = data.get("supply_reached_for_target_c")
        try:
            same_target = stored is not None and abs(float(stored) - target) < 1e-6
        except (TypeError, ValueError):
            same_target = False
        reached = bool(data.get("supply_reached_target")) and same_target
        if supply + 1e-9 >= target:
            reached = True
        elif supply < target - band - 1e-9:
            reached = False
        data["supply_reached_target"] = reached
        data["supply_reached_for_target_c"] = target if reached else None
        self.write(data)
        return reached

    def apply_pulse(self, direction: str, seconds: float) -> dict:
        """Dead-reckon opening. direction is 'open' or 'close'.

        Saturates in [0, 100]: OPEN past full travel stays at 100 % (overrun
        / doběh does not wrap or restart from 0). CLOSE past full travel
        stays at 0 %. Percent only decreases on real CLOSE pulses.

        Known-position sync (second calibration): cumulative OPEN in one
        direction >= stroke, or >= calibration_seconds (stroke+reserve),
        hard-sets calibrated 100 %. Symmetric CLOSE full travel → 0 %.
        """
        if direction not in ("open", "close"):
            raise ValueError("direction_invalid")
        if not (type(seconds) in (float, int) and math.isfinite(seconds) and seconds > 0):
            raise ValueError("seconds_invalid")
        data = self.read()
        stroke = max(1.0, self.stroke_seconds)
        open_sync_s = max(stroke, float(self.calibration_seconds))
        delta = (float(seconds) / stroke) * 100.0
        current = data.get("position_percent")
        if current is None:
            # True unknown only: bootstrap from the endstop opposite the motion.
            # Never use this path to wrap a prior 100 % back to 0 while OPEN.
            current = 0.0 if direction == "open" else 100.0
            data["source"] = "dead_reckoning_uncalibrated"
            data["calibrated"] = False
        else:
            current = float(current)
            if not math.isfinite(current):
                current = 0.0 if direction == "open" else 100.0
                data["calibrated"] = False
            # Hard saturate before integrating so overrun cannot accumulate
            # into a value that a later buggy path could mis-wrap.
            current = max(0.0, min(100.0, current))
            if data.get("calibrated"):
                data["source"] = "dead_reckoning"
            else:
                data["source"] = "dead_reckoning_uncalibrated"
        if direction == "open":
            open_travel = self._travel_s(data, "open_travel_s") + float(seconds)
            data["open_travel_s"] = open_travel
            data["close_travel_s"] = 0.0
            was_below = current + 1e-9 < 100.0
            if not was_below:
                # Already saturated open: further OPEN pulses keep 100 %.
                current = 100.0
            else:
                current = min(100.0, current + delta)
            reached_full = current + 1e-9 >= 100.0
            travel_proof = (
                float(seconds) + 1e-9 >= stroke
                or open_travel + 1e-9 >= stroke
                or open_travel + 1e-9 >= open_sync_s
            )
            crossed_to_full = was_below and reached_full
            if reached_full:
                current = 100.0
                # Known-position sync only when we actually drove to the
                # endstop (crossed into 100) or cumulative OPEN proves doraz.
                # A false 100 % after thermal heal must stay uncalibrated
                # until travel_proof — otherwise open-limit wait returns too soon.
                if crossed_to_full or travel_proof:
                    self._snap_known_open(data)
                else:
                    data["position_percent"] = 100.0
            data["motion"] = "opening"
        else:
            close_travel = self._travel_s(data, "close_travel_s") + float(seconds)
            data["close_travel_s"] = close_travel
            data["open_travel_s"] = 0.0
            if current <= 1e-9:
                current = 0.0
            else:
                current = max(0.0, current - delta)
            if (
                current <= 1e-9
                or float(seconds) + 1e-9 >= stroke
                or close_travel + 1e-9 >= stroke
                or close_travel + 1e-9 >= open_sync_s
            ):
                self._snap_known_closed(data)
                current = 0.0
            data["motion"] = "closing"
        data["position_percent"] = current
        data["hold_in_band_since_utc"] = None
        return self.write(data)

    def snap_closed(self, *, source: str = "calibrated_close") -> dict:
        data = self.read()
        self._snap_known_closed(data, source=source)
        data["motion"] = "hold"
        data["hold_in_band_since_utc"] = None
        data["open_travel_s"] = 0.0
        data["close_travel_s"] = 0.0
        return self.write(data)

    def invalidate_estimate(
        self,
        *,
        reason: str = "thermal_inconsistency_reset",
        seed_percent: float | None = None,
    ) -> dict:
        """Mark estimate untrusted without wrapping 100→0 or inventing a %.

        Keeps the saturated dead-reckon percent (so further OPEN stays at 100
        until a real CLOSE). seed_percent is accepted for API compat and ignored.
        """
        data = self.read()
        _ = seed_percent
        pct = data.get("position_percent")
        try:
            pct_f = float(pct) if pct is not None else None
        except (TypeError, ValueError):
            pct_f = None
        if pct_f is not None and math.isfinite(pct_f):
            data["position_percent"] = round(max(0.0, min(100.0, pct_f)), 1)
        # Do not set None / seed 10 — that caused UI wrap 100→0 while OPEN.
        data["calibrated"] = False
        data["source"] = reason
        data["motion"] = "hold"
        data["hold_in_band_since_utc"] = None
        data["thermal_mismatch_since_utc"] = None
        data["last_thermal_heal_utc"] = _iso(_now())
        data["last_thermal_heal_reason"] = reason
        return self.write(data)

    def note_thermal_consistency(
        self,
        *,
        floor_c: float | None,
        target_c: float | None,
        hold_seconds: float = THERMAL_HEAL_HOLD_S,
        high_pct: float = THERMAL_HEAL_HIGH_PCT,
        delta_c: float = THERMAL_HEAL_DELTA_C,
    ) -> dict:
        """Track estimate vs floor; heal when mostly-open claim contradicts cold floor.

        Does not drive the motor — marks estimate uncalibrated (keeps saturated
        %) so the mixer can bypass open-limit waiting without wrapping 100→0.

        Skips heal when OPEN endstop is already known (cumulative full-travel
        sync): cold floor then means unreachable target / cold AKU, not a fake
        %, and must not trigger a pointless full CLOSE calibration.
        """
        data = self.read()
        pct = data.get("position_percent")
        try:
            pct_f = float(pct) if pct is not None else None
        except (TypeError, ValueError):
            pct_f = None
        # Known OPEN doraz: cumulative full-travel (2nd calibration) proved 100 %.
        # Mere calibrated/endstop labels without travel proof can still be false.
        if (
            pct_f is not None
            and pct_f + 1e-9 >= 100.0
            and self._travel_s(data, "open_travel_s") + 1e-9
            >= max(1.0, self.stroke_seconds)
        ):
            if data.get("thermal_mismatch_since_utc"):
                data["thermal_mismatch_since_utc"] = None
                return self.write(data)
            return data
        floor_ok = (
            floor_c is not None
            and type(floor_c) in (float, int)
            and math.isfinite(float(floor_c))
        )
        target_ok = (
            target_c is not None
            and type(target_c) in (float, int)
            and math.isfinite(float(target_c))
        )
        inconsistent = (
            pct_f is not None
            and pct_f >= float(high_pct)
            and floor_ok
            and target_ok
            and (float(target_c) - float(floor_c)) >= float(delta_c)
        )
        if not inconsistent:
            if data.get("thermal_mismatch_since_utc"):
                data["thermal_mismatch_since_utc"] = None
                return self.write(data)
            return data
        since = _parse_iso(data.get("thermal_mismatch_since_utc"))
        if since is None:
            data["thermal_mismatch_since_utc"] = _iso(_now())
            return self.write(data)
        try:
            hold_s = float(hold_seconds)
        except (TypeError, ValueError):
            hold_s = THERMAL_HEAL_HOLD_S
        if not math.isfinite(hold_s) or hold_s < 0:
            hold_s = THERMAL_HEAL_HOLD_S
        if (_now() - since).total_seconds() + 1e-6 < hold_s:
            return data
        return self.invalidate_estimate(reason="thermal_inconsistency_reset")

    def read_calibration(self) -> dict:
        return self._load(self.paths.calibration)

    def clear_calibration(self) -> None:
        try:
            if self.paths.calibration.exists():
                self.paths.calibration.unlink()
        except OSError:
            pass

    def request_calibration(self, *, mode: str = "manual") -> dict:
        if mode not in ("manual", "auto"):
            raise ValueError("calibration_mode_invalid")
        existing = self.read_calibration()
        if existing.get("active"):
            return existing
        started = _now()
        payload = {
            "schema": 1,
            "active": True,
            "mode": mode,
            "phase": "requested",
            "duration_s": self.calibration_seconds,
            "started_utc": _iso(started),
            # Stroke countdown starts at mark_calibration_running (motor_on).
            "ends_utc": None,
            "must_start_by_utc": _iso(
                started + timedelta(seconds=CALIBRATION_START_GRACE_S)
            ),
            "requested_utc": _iso(started),
        }
        self._atomic(self.paths.calibration, payload)
        data = self.read()
        data["motion"] = "calibrating"
        self.write(data)
        return payload

    def mark_calibration_running(self) -> dict:
        cal = self.read_calibration()
        if not cal.get("active"):
            raise RuntimeError("calibration_not_active")
        now = _now()
        try:
            duration = float(cal.get("duration_s") or self.calibration_seconds)
        except (TypeError, ValueError):
            duration = self.calibration_seconds
        if not math.isfinite(duration) or duration <= 0:
            duration = self.calibration_seconds
        cal["phase"] = "motor_on"
        cal["motor_started_utc"] = _iso(now)
        cal["ends_utc"] = _iso(now + timedelta(seconds=duration))
        self._atomic(self.paths.calibration, cal)
        data = self.read()
        data["motion"] = "calibrating"
        self.write(data)
        return cal

    def finish_calibration(self) -> dict:
        """Snap 0 %, mark calibrated, persist stroke + last CLOSE run duration."""
        cal = self.read_calibration()
        duration = cal.get("duration_s")
        try:
            duration = float(duration) if duration is not None else self.calibration_seconds
        except (TypeError, ValueError):
            duration = self.calibration_seconds
        if not math.isfinite(duration) or duration <= 0:
            duration = self.calibration_seconds
        motor_started = _parse_iso(cal.get("motor_started_utc"))
        measured = None
        if motor_started is not None:
            measured = max(0.0, (_now() - motor_started).total_seconds())
        self.clear_calibration()
        data = self.snap_closed(source="calibrated_close_timed")
        data["stroke_seconds"] = self.stroke_seconds
        data["last_calibrate_duration_s"] = round(float(duration), 1)
        if measured is not None and math.isfinite(measured):
            data["last_calibrate_motor_on_s"] = round(measured, 1)
        return self.write(data)

    def abort_calibration(self, reason: str) -> dict:
        self.clear_calibration()
        data = self.read()
        data["motion"] = "hold"
        data["calibration_abort_reason"] = reason
        return self.write(data)

    def remaining_calibration_s(self) -> float | None:
        """Motor CLOSE time left. Queued (requested) keeps full duration_s."""
        cal = self.read_calibration()
        if not cal.get("active"):
            return None
        phase = str(cal.get("phase") or "")
        try:
            duration = float(cal.get("duration_s") or self.calibration_seconds)
        except (TypeError, ValueError):
            duration = self.calibration_seconds
        if not math.isfinite(duration) or duration <= 0:
            duration = self.calibration_seconds
        if phase in ("requested", ""):
            # Do not burn the ~150 s stroke while waiting for the mixer loop.
            return float(duration)
        ends = _parse_iso(cal.get("ends_utc"))
        if ends is None:
            return float(duration)
        return max(0.0, (ends - _now()).total_seconds())

    def start_grace_remaining_s(self) -> float | None:
        """Seconds left to start motor_on before queued calibrate expires."""
        cal = self.read_calibration()
        if not cal.get("active"):
            return None
        phase = str(cal.get("phase") or "")
        if phase not in ("requested", ""):
            return None
        deadline = _parse_iso(cal.get("must_start_by_utc"))
        if deadline is None:
            # Legacy payloads used ends_utc as a request-time deadline.
            ends = _parse_iso(cal.get("ends_utc"))
            if ends is None:
                return float(CALIBRATION_START_GRACE_S)
            return max(0.0, (ends - _now()).total_seconds())
        return max(0.0, (deadline - _now()).total_seconds())

    def should_auto_calibrate(self, *, action: str, floor_c: float | None,
                              max_floor_c: float) -> bool:
        """Auto CLOSE reference: weekly, only near-closed hold, below safety margin."""
        if action != "hold_in_band":
            return False
        if floor_c is None or not math.isfinite(floor_c):
            return False
        if floor_c >= (max_floor_c - 3.0):
            return False
        if self.read_calibration().get("active"):
            return False
        data = self.read()
        pct = data.get("position_percent")
        if pct is None or float(pct) > self.auto_near_closed_pct:
            return False
        hold_since = _parse_iso(data.get("hold_in_band_since_utc"))
        if hold_since is None:
            return False
        if (_now() - hold_since).total_seconds() < self.auto_min_hold_s:
            return False
        last = _parse_iso(data.get("last_calibrated_utc"))
        if last is not None and (_now() - last).total_seconds() < self.auto_interval_s:
            return False
        # Never calibrated: allow auto once hold conditions met.
        return True

    def telemetry(self) -> dict:
        data = self.read()
        cal = self.read_calibration()
        cal_active = bool(cal.get("active"))
        pct = data.get("position_percent")
        # While CLOSE calibration runs, published % is unknown until the
        # physical stroke finishes and finish_calibration snaps to 0.
        if cal_active:
            pct = None
        out = {
            "position_percent": pct,
            "position_calibrated": bool(data.get("calibrated")) and not cal_active,
            "position_source": (
                "calibration_unknown" if cal_active else data.get("source")
            ),
            "position_unknown": pct is None,
            "motion": data.get("motion") or "hold",
            "stroke_seconds": self.stroke_seconds,
            "last_calibrate_duration_s": data.get("last_calibrate_duration_s"),
            "last_calibrate_motor_on_s": data.get("last_calibrate_motor_on_s"),
            "calibration_active": cal_active,
            "calibration_mode": cal.get("mode"),
            "calibration_phase": cal.get("phase"),
            "calibration_remaining_s": self.remaining_calibration_s(),
            "last_calibrated_utc": data.get("last_calibrated_utc"),
            "thermal_mismatch_since_utc": data.get("thermal_mismatch_since_utc"),
            "last_thermal_heal_utc": data.get("last_thermal_heal_utc"),
            "last_thermal_heal_reason": data.get("last_thermal_heal_reason"),
            "position_thermal_heal": (
                data.get("source") == "thermal_inconsistency_reset"
            ),
        }
        return out
