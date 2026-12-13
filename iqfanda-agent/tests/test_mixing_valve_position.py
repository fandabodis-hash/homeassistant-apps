"""Dead-reckoning position %, clamp, restart, cadence pulses, calibration."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import f47_local_mixer_00013 as m
import mixing_valve_position as pos
from mixing_valve_position import PositionPaths, ValvePositionStore


class PositionStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.store = ValvePositionStore(
            PositionPaths(base / "pos.json", base / "cal.json"),
            stroke_seconds=120.0,
            calibration_seconds=150.0,
        )

    def test_dead_reckon_open_close_and_clamp(self):
        self.store.snap_closed()
        self.assertEqual(self.store.read()["position_percent"], 0.0)
        # 12 s open ≈ 10 %
        self.store.apply_pulse("open", 12.0)
        self.assertAlmostEqual(self.store.read()["position_percent"], 10.0, places=1)
        self.store.apply_pulse("close", 6.0)
        self.assertAlmostEqual(self.store.read()["position_percent"], 5.0, places=1)
        # Overshoot clamp
        self.store.apply_pulse("close", 120.0)
        data = self.store.read()
        self.assertEqual(data["position_percent"], 0.0)
        self.assertTrue(data["calibrated"])
        self.store.apply_pulse("open", 200.0)
        self.assertEqual(self.store.read()["position_percent"], 100.0)


    def test_expired_requested_clears_active(self):
        past = datetime.now(timezone.utc) - timedelta(seconds=5)
        requested = past - timedelta(seconds=150)
        self.store._atomic(
            self.store.paths.calibration,
            {
                "schema": 1,
                "active": True,
                "mode": "manual",
                "phase": "requested",
                "duration_s": 150.0,
                "started_utc": requested.isoformat(),
                "ends_utc": None,
                "must_start_by_utc": past.isoformat(),
                "requested_utc": requested.isoformat(),
            },
        )
        # Queued calibrate keeps full stroke remaining; grace clock expires separately.
        self.assertEqual(self.store.remaining_calibration_s(), 150.0)
        self.assertEqual(self.store.start_grace_remaining_s(), 0.0)
        self.store.abort_calibration("calibration_expired_not_started")
        tele = self.store.telemetry()
        self.assertFalse(tele["calibration_active"])
        self.assertIsNone(tele["calibration_remaining_s"])

    def test_request_does_not_start_stroke_timer(self):
        cal = self.store.request_calibration(mode="manual")
        self.assertIsNone(cal.get("ends_utc"))
        self.assertEqual(self.store.remaining_calibration_s(), 150.0)
        self.assertGreater(self.store.start_grace_remaining_s(), 500.0)
        self.store.mark_calibration_running()
        rem = self.store.remaining_calibration_s()
        self.assertGreater(rem, 149.0)
        self.assertLessEqual(rem, 150.0)
        self.assertIsNone(self.store.start_grace_remaining_s())

    def test_restart_persists_position(self):
        self.store.apply_pulse("open", 24.0)  # 20 % from uncalibrated mid→ wait
        # From None starts at 50 then +20 = 70
        first = self.store.read()["position_percent"]
        store2 = ValvePositionStore(
            PositionPaths(
                Path(self.tmp.name) / "pos.json", Path(self.tmp.name) / "cal.json"
            ),
            stroke_seconds=120.0,
        )
        self.assertEqual(store2.read()["position_percent"], first)

    def test_thermal_heal_resets_false_open_estimate(self):
        """0.1.219: 100 % + cold floor vs high target → invalidate after hold."""
        self.store.write(
            {
                **self.store.blank(),
                "position_percent": 100.0,
                "calibrated": True,
                "source": "endstop_open_snap",
            }
        )
        # First note only arms the mismatch clock.
        armed = self.store.note_thermal_consistency(
            floor_c=24.5, target_c=42.0, hold_seconds=90.0
        )
        self.assertEqual(armed["position_percent"], 100.0)
        self.assertIsNotNone(armed.get("thermal_mismatch_since_utc"))
        past = datetime.now(timezone.utc) - timedelta(seconds=95)
        data = self.store.read()
        data["thermal_mismatch_since_utc"] = past.isoformat()
        self.store.write(data)
        healed = self.store.note_thermal_consistency(
            floor_c=24.5, target_c=42.0, hold_seconds=90.0
        )
        self.assertEqual(healed["source"], "thermal_inconsistency_reset")
        self.assertFalse(healed["calibrated"])
        # Keep saturated 100 % — never invent 10 % and never wrap to 0.
        self.assertAlmostEqual(healed["position_percent"], 100.0, places=1)
        self.assertIsNone(healed.get("thermal_mismatch_since_utc"))
        tel = self.store.telemetry()
        self.assertTrue(tel["position_thermal_heal"])
        self.assertFalse(tel["position_unknown"])
        self.assertEqual(tel["last_thermal_heal_reason"], "thermal_inconsistency_reset")

    def test_thermal_heal_ignores_plausible_open(self):
        """Near target or mid-% must not wipe a believable estimate."""
        self.store.snap_closed()
        self.store.apply_pulse("open", 60.0)  # 50 %
        before = self.store.read()["position_percent"]
        out = self.store.note_thermal_consistency(
            floor_c=41.0, target_c=42.0, hold_seconds=0.0
        )
        self.assertAlmostEqual(out["position_percent"], before, places=1)
        self.assertNotEqual(out.get("source"), "thermal_inconsistency_reset")

    def test_thermal_heal_keeps_saturated_100_on_further_open(self):
        """Heal must not wrap 100→0 while OPEN continues (Fanda observation)."""
        self.store.write(
            {
                **self.store.blank(),
                "position_percent": 100.0,
                "calibrated": True,
                "source": "endstop_open_snap",
            }
        )
        past = datetime.now(timezone.utc) - timedelta(seconds=95)
        data = self.store.read()
        data["thermal_mismatch_since_utc"] = past.isoformat()
        self.store.write(data)
        # Without open_travel proof this is a *false* 100 % → heal keeps %
        # but clears calibrated so OPEN can continue past open-limit.
        healed = self.store.note_thermal_consistency(
            floor_c=35.0, target_c=44.0, hold_seconds=90.0
        )
        self.assertAlmostEqual(healed["position_percent"], 100.0, places=1)
        self.assertEqual(healed["source"], "thermal_inconsistency_reset")
        after = self.store.apply_pulse("open", 5.0)
        # Short overrun keeps saturated 100 % but does not yet claim known doraz.
        self.assertAlmostEqual(after["position_percent"], 100.0, places=1)
        self.assertFalse(after["calibrated"])
        # Cumulative OPEN to stroke → second calibration known 100 %.
        for _ in range(4):
            after = self.store.apply_pulse("open", 30.0)
            self.assertAlmostEqual(after["position_percent"], 100.0, places=1)
        self.assertTrue(after["calibrated"])
        self.assertEqual(after["source"], "endstop_open_snap")

    def test_open_saturates_at_100_then_close_decreases(self):
        """Long OPEN > full travel stays 100; only CLOSE lowers the estimate."""
        self.store.snap_closed()
        # One full-stroke OPEN → known 100 % (second calibration / doraz).
        opened = self.store.apply_pulse("open", 120.0)
        self.assertAlmostEqual(opened["position_percent"], 100.0, places=1)
        self.assertTrue(opened["calibrated"])
        self.assertEqual(opened["source"], "endstop_open_snap")
        # Overrun OPEN pulses (doběh) must not wrap/restart from 0.
        for _ in range(5):
            out = self.store.apply_pulse("open", 30.0)
            self.assertAlmostEqual(out["position_percent"], 100.0, places=1)
            self.assertTrue(out["calibrated"])
            self.assertEqual(out["source"], "endstop_open_snap")
        # Real CLOSE finally decreases.
        closed = self.store.apply_pulse("close", 12.0)  # 10 %
        self.assertAlmostEqual(closed["position_percent"], 90.0, places=1)
        more = self.store.apply_pulse("close", 120.0)
        self.assertAlmostEqual(more["position_percent"], 0.0, places=1)
        self.assertTrue(more["calibrated"])
        self.assertEqual(more["source"], "endstop_close_snap")

    def test_cumulative_open_travel_syncs_known_100(self):
        """Cumulative OPEN while already at 100 % → known sync (2nd calibration)."""
        self.store.write(
            {
                **self.store.blank(),
                "position_percent": 100.0,
                "calibrated": False,
                "source": "dead_reckoning_uncalibrated",
                "open_travel_s": 0.0,
            }
        )
        # 5 × 30 s = 150 s (= calibration_seconds stroke+reserve).
        for _ in range(4):
            out = self.store.apply_pulse("open", 30.0)
            self.assertAlmostEqual(out["position_percent"], 100.0, places=1)
        # After stroke (120 s) already known; reserve path also covered.
        self.assertTrue(self.store.read()["calibrated"])
        self.assertEqual(self.store.read()["source"], "endstop_open_snap")
        # Known open + cold floor must not heal-wrap or invent unknown.
        past = datetime.now(timezone.utc) - timedelta(seconds=95)
        data = self.store.read()
        data["thermal_mismatch_since_utc"] = past.isoformat()
        self.store.write(data)
        held = self.store.note_thermal_consistency(
            floor_c=24.0, target_c=42.0, hold_seconds=90.0
        )
        self.assertAlmostEqual(held["position_percent"], 100.0, places=1)
        self.assertEqual(held["source"], "endstop_open_snap")
        self.assertTrue(held["calibrated"])

    def test_calibration_telemetry_reports_unknown_until_finish(self):
        cal = self.store.request_calibration(mode="manual")
        self.assertTrue(cal.get("active"))
        self.store.write(
            {**self.store.read(), "position_percent": 79.0, "calibrated": True}
        )
        tel = self.store.telemetry()
        self.assertTrue(tel["calibration_active"])
        self.assertIsNone(tel["position_percent"])
        self.assertTrue(tel["position_unknown"])
        self.assertEqual(tel["position_source"], "calibration_unknown")
        self.store.mark_calibration_running()
        finished = self.store.finish_calibration()
        self.assertEqual(finished["position_percent"], 0.0)
        tel2 = self.store.telemetry()
        self.assertFalse(tel2["calibration_active"])
        self.assertEqual(tel2["position_percent"], 0.0)
        self.assertFalse(tel2["position_unknown"])

    def test_adaptive_cadence_pulse_sum(self):
        self.store.snap_closed()
        for seconds in (4.0, 2.5, 1.5):  # far/mid/near
            self.store.apply_pulse("open", seconds)
        # 8/120 * 100 ≈ 6.7
        self.assertAlmostEqual(self.store.read()["position_percent"], 6.7, places=1)

    def test_calibration_request_survives_restart_and_finishes(self):
        cal = self.store.request_calibration(mode="manual")
        self.assertTrue(cal["active"])
        self.assertEqual(cal["duration_s"], 150.0)
        store2 = ValvePositionStore(
            PositionPaths(
                Path(self.tmp.name) / "pos.json", Path(self.tmp.name) / "cal.json"
            ),
            stroke_seconds=120.0,
            calibration_seconds=150.0,
        )
        self.assertTrue(store2.read_calibration()["active"])
        store2.mark_calibration_running()
        finished = store2.finish_calibration()
        data = store2.read()
        self.assertEqual(data["position_percent"], 0.0)
        self.assertTrue(data["calibrated"])
        self.assertEqual(finished.get("last_calibrate_duration_s"), 150.0)
        self.assertEqual(data.get("stroke_seconds"), 120.0)
        self.assertFalse(store2.read_calibration().get("active"))
        tel = store2.telemetry()
        self.assertEqual(tel.get("last_calibrate_duration_s"), 150.0)

    def test_auto_calibrate_gate(self):
        self.store.snap_closed()
        data = self.store.read()
        data["position_percent"] = 10.0
        data["hold_in_band_since_utc"] = (
            datetime.now(timezone.utc) - timedelta(seconds=700)
        ).isoformat()
        # Pretend last cal was long ago
        data["last_calibrated_utc"] = (
            datetime.now(timezone.utc) - timedelta(days=8)
        ).isoformat()
        self.store.write(data)
        self.assertTrue(
            self.store.should_auto_calibrate(
                action="hold_in_band", floor_c=35.0, max_floor_c=43.0
            )
        )
        self.assertFalse(
            self.store.should_auto_calibrate(
                action="open", floor_c=35.0, max_floor_c=43.0
            )
        )
        self.assertFalse(
            self.store.should_auto_calibrate(
                action="hold_in_band", floor_c=41.0, max_floor_c=43.0
            )
        )


class MixerPositionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, file in (
            ("CONFIG_PATH", "cfg.json"),
            ("STATUS_PATH", "state.json"),
            ("LAST_PULSE_PATH", "last.json"),
            ("POSITION_PATH", "pos.json"),
            ("CALIBRATION_PATH", "cal.json"),
        ):
            p = patch.object(m, name, Path(self.tmp.name) / file)
            p.start()
            self.addCleanup(p.stop)

    def activate(self, temp=36.8):
        class Rig:
            def __init__(self):
                self.temp = temp
                self.reported_at = datetime.now(timezone.utc) - timedelta(seconds=2)
                self.pump = "on"
                self.states = {m.OPEN: "off", m.CLOSE: "off"}
                self.writes = []
                self.sleeps = []

            def read(self, e):
                if e == m.FLOOR:
                    return {
                        "state": str(self.temp),
                        "last_reported": self.reported_at.isoformat(),
                    }
                if e == m.PUMP:
                    return {"state": self.pump}
                return {"state": self.states[e]}

            def registry(self, e):
                return m.REGISTRY

            def devices(self):
                return [
                    {
                        "ieee": m.IEEE,
                        "model": "MINI-ZB2GS",
                        "manufacturer": "SONOFF",
                        "signature": {
                            "endpoints": {
                                "1": {"input_clusters": [6]},
                                "2": {"input_clusters": [6]},
                            }
                        },
                    }
                ]

            def switch(self, *, entity_id, desired_on):
                self.writes.append((entity_id, desired_on))
                self.states[entity_id] = "on" if desired_on else "off"

            def sleep(self, s):
                self.sleeps.append(s)

            def kwargs(self):
                return {
                    "identity": {"device_uuid": m.UUID},
                    "read": self.read,
                    "registry": self.registry,
                    "devices": self.devices,
                    "switch": self.switch,
                    "wait": self.sleep,
                }

        rig = Rig()
        m.enable(
            identity={"device_uuid": m.UUID},
            payload={
                "serial": m.SERIAL,
                "mode": "local_ha_only_v1",
                "target_c": 30.0,
                "pulse_seconds": m.PULSE_SECONDS,
                "pause_seconds": m.PAUSE_SECONDS,
            },
            read=rig.read,
            registry=rig.registry,
            devices=rig.devices,
        )
        # 0.1.217+: enable alone does not authorize regulation target.
        cfg = m._load(m.CONFIG_PATH)
        cfg["setpoint_accepted"] = True
        cfg["setpoint_source"] = "local_saved"
        cfg["setpoint_accepted_utc"] = datetime.now(timezone.utc).isoformat()
        m._atomic(m.CONFIG_PATH, cfg)
        return rig

    def test_cycle_updates_position_percent(self):
        rig = self.activate(temp=36.8)
        before = pos.ValvePositionStore(
            PositionPaths(m.POSITION_PATH, m.CALIBRATION_PATH), stroke_seconds=120
        )
        before.snap_closed()
        result = m.cycle(**rig.kwargs())
        self.assertEqual(result["action"], "close")
        # Far pulse 4 s → ~3.3 % down from 0 stays 0 (clamp)
        self.assertEqual(result["position_percent"], 0.0)
        # Open from cold with target 38 — new OWON stamp required after close pulse.
        rig.temp = 29.0
        rig.reported_at = datetime.now(timezone.utc)
        m.set_local_target(
            identity={"device_uuid": m.UUID},
            payload={
                "serial": m.SERIAL,
                "mode": "local_setpoint_only",
                "old_target_c": 30.0,
                "target_c": 38.0,
            },
            read=rig.read,
        )
        opened = m.cycle(**rig.kwargs())
        self.assertEqual(opened["action"], "open")
        self.assertGreater(opened["position_percent"], 0.0)
        self.assertLessEqual(opened["position_percent"], 100.0)

    def test_manual_calibration_queue_and_run(self):
        rig = self.activate(temp=34.0)
        queued = m.request_calibration(
            identity={"device_uuid": m.UUID},
            payload={
                "serial": m.SERIAL,
                "mode": "local_calibrate_close_v1",
                "trigger": "manual",
            },
        )
        self.assertEqual(queued["action"], "calibration_queued")
        self.assertTrue(m.CALIBRATION_PATH.exists())
        # Run one forever iteration via calibration path
        seen = []

        def wait(seconds):
            seen.append(seconds)
            # Force immediate finish by not sleeping full 150 in test — shorten file
            cal = pos.ValvePositionStore(
                PositionPaths(m.POSITION_PATH, m.CALIBRATION_PATH),
                stroke_seconds=120,
                calibration_seconds=150,
            ).read_calibration()
            # Rewrite ends_utc to now so remaining≈0 after first mark
            return None

        # Directly execute calibration with short duration via store rewrite
        store = pos.ValvePositionStore(
            PositionPaths(m.POSITION_PATH, m.CALIBRATION_PATH),
            stroke_seconds=120,
            calibration_seconds=2.0,
        )
        # Re-request with short duration by writing calibration file
        started = datetime.now(timezone.utc)
        store._atomic(
            m.CALIBRATION_PATH,
            {
                "schema": 1,
                "active": True,
                "mode": "manual",
                "phase": "requested",
                "duration_s": 2.0,
                "started_utc": started.isoformat(),
                "ends_utc": (started + timedelta(seconds=2)).isoformat(),
                "requested_utc": started.isoformat(),
            },
        )
        valve = m._valve()
        # Use short wait
        detail = valve._run_calibration_close(
            read=rig.read,
            registry=rig.registry,
            devices=rig.devices,
            switch=rig.switch,
            wait=rig.sleep,
        )
        self.assertEqual(detail["action"], "calibrated_close")
        self.assertEqual(detail["position_percent"], 0.0)
        self.assertTrue(detail["position_calibrated"])
        self.assertIn((m.CLOSE, True), rig.writes)
        self.assertEqual(rig.states[m.OPEN], "off")
        self.assertEqual(rig.states[m.CLOSE], "off")
        self.assertEqual(detail.get("reason"), "calibration_complete_resume_regulation")

    def test_post_calibrate_loop_opens_toward_target(self):
        """After CLOSE calibrate → 0 %, cold floor must OPEN (not stay Kalibrace)."""
        rig = self.activate(temp=34.0)
        started = datetime.now(timezone.utc)
        store = pos.ValvePositionStore(
            PositionPaths(m.POSITION_PATH, m.CALIBRATION_PATH),
            stroke_seconds=120,
            calibration_seconds=1.0,
        )
        store._atomic(
            m.CALIBRATION_PATH,
            {
                "schema": 1,
                "active": True,
                "mode": "manual",
                "phase": "requested",
                "duration_s": 1.0,
                "started_utc": started.isoformat(),
                "ends_utc": (started + timedelta(seconds=1)).isoformat(),
                "requested_utc": started.isoformat(),
            },
        )
        m.set_local_target(
            identity={"device_uuid": m.UUID},
            payload={
                "serial": m.SERIAL,
                "mode": "local_setpoint_only",
                "old_target_c": 30.0,
                "target_c": 38.0,
            },
            read=rig.read,
        )
        steps = {"n": 0}

        def sleep(seconds):
            steps["n"] += 1
            # Advance OWON so open is allowed after cal close pulse stamp.
            if steps["n"] == 1:
                rig.temp = 28.0
                rig.reported_at = datetime.now(timezone.utc)
            # Interruptible settle uses 1 s chunks — stop once OPEN pulsed.
            if (m.OPEN, True) in rig.writes or steps["n"] > 500:
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            m.run_forever(
                read=rig.read,
                registry=rig.registry,
                devices=rig.devices,
                switch=rig.switch,
                sleep=sleep,
                pulse_wait=rig.sleep,
                load_identity=lambda: {"device_uuid": m.UUID},
            )
        state = m._load(m.STATUS_PATH)
        self.assertEqual(state["status"], "local_running")
        self.assertNotEqual(state.get("regulation_state"), "calibrating")
        self.assertFalse(state.get("calibration_active"))
        self.assertIn((m.OPEN, True), rig.writes)
        self.assertGreater(float(state.get("position_percent") or 0), 0.0)

    def test_locked_calibrate_recovers_and_regulates(self):
        rig = self.activate(temp=28.0)
        m.set_local_target(
            identity={"device_uuid": m.UUID},
            payload={
                "serial": m.SERIAL,
                "mode": "local_setpoint_only",
                "old_target_c": 30.0,
                "target_c": 38.0,
            },
            read=rig.read,
        )
        m._status("locked", reason="calibrate_off_readback_unproven")
        steps = {"n": 0}

        def sleep(seconds):
            steps["n"] += 1
            # Lock recover → CLOSE calibrate → settle pause chunks → regulate.
            # Stop once OPEN has pulsed; keep a high ceiling so post-cal
            # regulation is reached (two sleeps used to interrupt too early).
            rig.reported_at = datetime.now(timezone.utc)
            if (m.OPEN, True) in rig.writes or steps["n"] > 500:
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            m.run_forever(
                read=rig.read,
                registry=rig.registry,
                devices=rig.devices,
                switch=rig.switch,
                sleep=sleep,
                pulse_wait=rig.sleep,
                load_identity=lambda: {"device_uuid": m.UUID},
            )
        state = m._load(m.STATUS_PATH)
        self.assertEqual(state["status"], "local_running")
        self.assertNotEqual(state.get("regulation_state"), "locked")
        self.assertIn((m.OPEN, True), rig.writes)

    def test_sticky_close_after_calibrate_blocks_open(self):
        """Video regression: CLOSE stays ON after cal → must not turn OPEN ON."""
        rig = self.activate(temp=28.0)
        started = datetime.now(timezone.utc)
        store = pos.ValvePositionStore(
            PositionPaths(m.POSITION_PATH, m.CALIBRATION_PATH),
            stroke_seconds=120,
            calibration_seconds=0.4,
        )
        store._atomic(
            m.CALIBRATION_PATH,
            {
                "schema": 1,
                "active": True,
                "mode": "manual",
                "phase": "requested",
                "duration_s": 0.4,
                "started_utc": started.isoformat(),
                "ends_utc": (started + timedelta(seconds=0.4)).isoformat(),
                "requested_utc": started.isoformat(),
            },
        )
        m.set_local_target(
            identity={"device_uuid": m.UUID},
            payload={
                "serial": m.SERIAL,
                "mode": "local_setpoint_only",
                "old_target_c": 30.0,
                "target_c": 38.0,
            },
            read=rig.read,
        )

        def sticky_close(*, entity_id, desired_on):
            rig.writes.append((entity_id, desired_on))
            if desired_on:
                rig.states[entity_id] = "on"
                return
            # OPEN OFF works; CLOSE ignores OFF (Zigbee stuck ON).
            if entity_id == m.CLOSE:
                return
            rig.states[entity_id] = "off"

        valve = m._valve()
        with self.assertRaisesRegex(m.LocalSafetyStop, "off_"):
            valve._run_calibration_close(
                read=rig.read,
                registry=rig.registry,
                devices=rig.devices,
                switch=sticky_close,
                wait=rig.sleep,
            )
        self.assertEqual(rig.states[m.CLOSE], "on")
        self.assertNotIn((m.OPEN, True), rig.writes)

    def test_interlock_trips_when_opposite_on_during_pulse(self):
        rig = self.activate(temp=28.0)
        m.set_local_target(
            identity={"device_uuid": m.UUID},
            payload={
                "serial": m.SERIAL,
                "mode": "local_setpoint_only",
                "old_target_c": 30.0,
                "target_c": 38.0,
            },
            read=rig.read,
        )
        armed = {"n": 0}

        def sneaky(*, entity_id, desired_on):
            rig.writes.append((entity_id, desired_on))
            if desired_on and entity_id == m.OPEN:
                # Simulate CLOSE also latched ON while OPEN pulse starts.
                rig.states[m.OPEN] = "on"
                rig.states[m.CLOSE] = "on"
                armed["n"] += 1
                return
            if not desired_on:
                rig.states[entity_id] = "off"
                return
            rig.states[entity_id] = "on"

        valve = m._valve()
        with self.assertRaises(m.LocalSafetyStop):
            valve._pulse(
                rig.read,
                sneaky,
                m.OPEN,
                m.PULSE_SECONDS_NEAR,
                wait=rig.sleep,
            )
        self.assertEqual(rig.states[m.OPEN], "off")
        self.assertEqual(rig.states[m.CLOSE], "off")

    def test_thermal_inertia_replay_holds_near_target(self):
        """First-order floor lag: open below target, close above; no wild overshoot."""
        rig = self.activate(temp=29.0)
        store = pos.ValvePositionStore(
            PositionPaths(m.POSITION_PATH, m.CALIBRATION_PATH), stroke_seconds=120
        )
        store.snap_closed()
        m.set_local_target(
            identity={"device_uuid": m.UUID},
            payload={
                "serial": m.SERIAL,
                "mode": "local_setpoint_only",
                "old_target_c": 30.0,
                "target_c": 36.0,
            },
            read=rig.read,
        )
        temp = 29.0
        valve = 0.0
        stroke = 120.0
        tau = 90.0
        t_hot, t_ret = 50.0, 27.0
        target = 36.0
        temps = []
        for step in range(80):
            rig.temp = temp
            rig.reported_at = datetime.now(timezone.utc) - timedelta(seconds=2)
            # Clear pulse budget each step (new OWON stamp).
            event = m.cycle(**rig.kwargs())
            action = event["action"]
            if action == "open":
                dt = float(event["seconds"])
                valve = min(100.0, valve + (dt / stroke) * 100.0)
            elif action == "close":
                dt = float(event["seconds"])
                valve = max(0.0, valve - (dt / stroke) * 100.0)
            # Mixing + lag: supply approaches blend of hot/return by valve %.
            blend = t_ret + (t_hot - t_ret) * (valve / 100.0)
            # Discrete first-order update over pause window.
            alpha = 1.0 - pow(2.718281828, -m.PAUSE_SECONDS / tau)
            temp = temp + alpha * (blend - temp)
            temps.append(temp)
            if abs(temp - target) <= m.DEADBAND_C and action == "hold_in_band":
                break
        self.assertLess(max(temps) - target, 4.0, "overshoot too large")
        self.assertGreater(valve, 0.0)
        self.assertLess(abs(temps[-1] - target), 2.5)


if __name__ == "__main__":
    unittest.main()
