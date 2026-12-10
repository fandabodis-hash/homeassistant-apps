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
        self.store._atomic(
            self.store.paths.calibration,
            {
                "schema": 1,
                "active": True,
                "mode": "manual",
                "phase": "requested",
                "duration_s": 150.0,
                "started_utc": (past - timedelta(seconds=150)).isoformat(),
                "ends_utc": past.isoformat(),
                "requested_utc": (past - timedelta(seconds=150)).isoformat(),
            },
        )
        self.assertEqual(self.store.remaining_calibration_s(), 0.0)
        self.store.abort_calibration("calibration_expired_not_started")
        tele = self.store.telemetry()
        self.assertFalse(tele["calibration_active"])
        self.assertIsNone(tele["calibration_remaining_s"])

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


if __name__ == "__main__":
    unittest.main()
