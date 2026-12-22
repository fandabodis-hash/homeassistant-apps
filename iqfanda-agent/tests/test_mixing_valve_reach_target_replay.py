"""0.1.246 plant replay of Fanda's three-way mixing law.

Drives the real 00013 cycle against a first-order mixer. The same cycle is
the universal three_point_mixing_valve path used by any install that has
this valve. Covers pump-off 0 %, opening toward the setpoint, holding 100 %
while the source is cold, closing back into 0–2 °C below the setpoint, and
the 48 °C safety calibration followed by opening again.
"""
import math
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import f47_local_mixer_00013 as m


class _Rig:
    def __init__(self, temp=30.0):
        self.temp = temp
        self.reported_at = datetime.now(timezone.utc)
        self.pump = "on"
        self.states = {m.OPEN: "off", m.CLOSE: "off"}
        self.writes = []

    def read(self, entity):
        if entity == m.FLOOR:
            return {
                "state": str(self.temp),
                "last_reported": self.reported_at.isoformat(),
            }
        if entity == m.PUMP:
            return {"state": self.pump}
        return {"state": self.states[entity]}

    def registry(self, _entity):
        return m.REGISTRY

    def devices(self):
        return [{
            "ieee": m.IEEE,
            "model": "MINI-ZB2GS",
            "manufacturer": "SONOFF",
            "signature": {"endpoints": {
                "1": {"input_clusters": [6]},
                "2": {"input_clusters": [6]},
            }},
        }]

    def switch(self, *, entity_id, desired_on):
        self.writes.append((entity_id, desired_on))
        self.states[entity_id] = "on" if desired_on else "off"

    def sleep(self, _seconds):
        return None

    def kwargs(self):
        return {
            "identity": {"device_uuid": m.UUID},
            "read": self.read,
            "registry": self.registry,
            "devices": self.devices,
            "switch": self.switch,
            "wait": self.sleep,
        }


class ReachTargetPlantReplay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for name, attr in (
            ("cfg.json", "CONFIG_PATH"),
            ("state.json", "STATUS_PATH"),
            ("last.json", "LAST_PULSE_PATH"),
            ("pos.json", "POSITION_PATH"),
            ("cal.json", "CALIBRATION_PATH"),
        ):
            patcher = patch.object(m, attr, root / name)
            patcher.start()
            self.addCleanup(patcher.stop)

    def arm(self, rig, target_c):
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
        cfg = m._load(m.CONFIG_PATH)
        cfg["target_c"] = float(target_c)
        cfg["setpoint_accepted"] = True
        cfg["setpoint_source"] = "local_saved"
        cfg["setpoint_accepted_utc"] = datetime.now(timezone.utc).isoformat()
        m._atomic(m.CONFIG_PATH, cfg)

    def _seed(self, percent):
        m._atomic(m.POSITION_PATH, {
            "schema": 1,
            "position_percent": percent,
            "calibrated": True,
            "source": "replay",
            "motion": "hold",
            "hold_in_band_since_utc": None,
            "last_calibrated_utc": None,
            "supply_reached_target": False,
            "supply_reached_for_target_c": None,
        })

    def _position(self):
        raw = m._load(m.POSITION_PATH).get("position_percent")
        return 0.0 if raw is None else float(raw)

    def _blend(self, temp, t_hot, t_ret, tau, dt):
        opening = max(0.0, min(1.0, self._position() / 100.0))
        teq = t_ret + (t_hot - t_ret) * opening
        return temp + (teq - temp) * (1.0 - math.exp(-max(dt, 0.1) / tau))

    def test_pump_off_holds_zero_then_pump_on_opens_toward_target(self):
        rig = _Rig(temp=28.0)
        self.arm(rig, 42.0)
        self._seed(40.0)
        rig.pump = "off"
        closed = m.cycle(
            identity={"device_uuid": m.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch, wait=rig.sleep, pump_off_for_s=60.0,
        )
        self.assertEqual(closed["action"], "closing_pump_off_done")
        self.assertEqual(self._position(), 0.0)
        held = m.cycle(
            identity={"device_uuid": m.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch, wait=rig.sleep, pump_off_for_s=90.0,
        )
        self.assertEqual(held["action"], "hold_pump_off_closed")
        self.assertEqual(self._position(), 0.0)
        self.assertNotIn((m.OPEN, True), rig.writes)

        rig.pump = "on"
        rig.writes.clear()
        opened = 0
        for _ in range(8):
            rig.temp = 28.0
            rig.reported_at = datetime.now(timezone.utc)
            out = m.cycle(**rig.kwargs())
            self.assertEqual(out["action"], "open")
            self.assertNotEqual(out["action"], "close")
            opened += 1
        self.assertEqual(opened, 8)
        self.assertGreater(self._position(), 0.0)
        self.assertIn((m.OPEN, True), rig.writes)
        self.assertNotIn((m.CLOSE, True), rig.writes)

    def test_cold_source_holds_full_open_until_setpoint(self):
        """Source equilibrium stays under 42 °C even at 100 %. Hold 100 %."""
        rig = _Rig(temp=30.0)
        self.arm(rig, 42.0)
        self._seed(8.0)
        temp = 30.0
        waited = False
        for _ in range(24):
            rig.temp = temp
            rig.reported_at = datetime.now(timezone.utc)
            out = m.cycle(**rig.kwargs())
            self.assertNotEqual(out["action"], "close")
            if out["action"] == "hold_waiting_for_target":
                waited = True
                self.assertGreaterEqual(self._position(), 99.0)
                dt = 2.0
            elif out["action"] == "open":
                dt = float(out["seconds"]) + float(out.get("settle_pause_s") or 0)
            else:
                self.fail(out["action"])
                dt = 1.0
            temp = self._blend(temp, t_hot=36.0, t_ret=28.0, tau=40.0, dt=dt)
            self.assertLess(temp, 42.0)
        self.assertTrue(waited)
        self.assertGreaterEqual(self._position(), 99.0)
        self.assertEqual(rig.writes.count((m.CLOSE, True)), 0)

    def test_after_setpoint_closes_and_holds_two_degree_tolerance(self):
        rig = _Rig(temp=30.0)
        self.arm(rig, 42.0)
        self._seed(10.0)
        temp = 30.0
        reached = False
        closed_after = False
        held_in_band = False
        for _ in range(70):
            rig.temp = temp
            rig.reported_at = datetime.now(timezone.utc)
            out = m.cycle(**rig.kwargs())
            if temp + 1e-9 >= 42.0:
                reached = True
            if not reached:
                self.assertNotEqual(out["action"], "close", temp)
                self.assertNotEqual(out["action"], "hold_in_band", temp)
            if reached and out["action"] == "close":
                closed_after = True
            if reached and 40.0 <= temp <= 42.0 and out["action"] == "hold_in_band":
                held_in_band = True
            if out["action"] in ("open", "close"):
                dt = float(out["seconds"]) + float(out.get("settle_pause_s") or 0)
            else:
                dt = 2.0
            temp = self._blend(temp, t_hot=52.0, t_ret=28.0, tau=22.0, dt=dt)
        self.assertTrue(reached)
        self.assertTrue(closed_after)
        self.assertTrue(held_in_band)
        self.assertGreaterEqual(temp, 39.5)
        self.assertLessEqual(temp, 42.6)
        self.assertGreater(self._position(), 5.0)
        self.assertLess(self._position(), 100.0)

    def test_supply_above_48_calibrates_to_zero_then_opens_again(self):
        rig = _Rig(temp=49.2)
        self.arm(rig, 42.0)
        self._seed(80.0)
        rig.pump = "on"
        calibrated = m.cycle(**rig.kwargs())
        self.assertEqual(calibrated["action"], "closing_overheat_done")
        self.assertEqual(float(calibrated["position_percent"]), 0.0)
        self.assertTrue(calibrated.get("overheat_calibrated"))
        self.assertIn((m.CLOSE, True), rig.writes)
        held = m.cycle(**rig.kwargs())
        self.assertEqual(held["action"], "hold_overheat_closed")
        self.assertEqual(self._position(), 0.0)

        rig.writes.clear()
        opened = 0
        temp = 40.0
        for _ in range(12):
            rig.temp = temp
            rig.reported_at = datetime.now(timezone.utc)
            out = m.cycle(**rig.kwargs())
            self.assertNotEqual(out["action"], "close")
            self.assertNotEqual(out["action"], "closing_overheat_done")
            if out["action"] == "open":
                opened += 1
                dt = float(out["seconds"]) + float(out.get("settle_pause_s") or 0)
            else:
                dt = 2.0
            temp = self._blend(temp, t_hot=36.0, t_ret=28.0, tau=20.0, dt=dt)
            self.assertLess(temp, 48.0)
        self.assertGreaterEqual(opened, 4)
        self.assertGreater(self._position(), 0.0)
        self.assertIn((m.OPEN, True), rig.writes)


if __name__ == "__main__":
    unittest.main()
