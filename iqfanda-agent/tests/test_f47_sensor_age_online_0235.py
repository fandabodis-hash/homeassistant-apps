"""0.1.235: Zigbee silent-but-online sensors stay valid for R87 + mixer.

Lacina 00013 evidence (2026-12-13 ~12:04–12:13 Europe/Prague):
- Room 20.2 °C, age ~23–27 min; OWON floor 21.3 °C ~24 min; fire 22.3 °C
- Devices online, LQI good, battery full; HA last_reported/last_updated frozen
- Pre-0.1.235 MAX_SENSOR_AGE_S=300 rejected readings → house_sensor_unavailable
  / floor_sensor_hold → _5 off → mixer pump_off_close to 0 %
- Direct ZHA refresh hit zha_zigbee_timeout on sleepy OWON

Replay: 20+ min silence at stable temps must keep house demand and floor pump.
Offline/unavailable still holds. 48 °C overheat latch still applies on last value.
Emergency fuse (6 h) still rejects abandoned stamps.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import f47_local_pumps_00013 as p
import servo_floor_fresh as floor_fresh
import three_point_mixing_valve as tp

PRAGUE = ZoneInfo("Europe/Prague")
SILENT_S = 23 * 60 + 58  # ~22 min 58 s from diagnose snapshot


def week_all_comfort():
    return [["comfort"] * 24 for _ in range(7)]


def house_cfg(**kw):
    base = {
        "configured": True,
        "mode": "constant",
        "constant_target_c": 23.0,
        "comfort_target_c": 23.0,
        "setback_target_c": 18.0,
        "hysteresis_c": 0.2,
        "weekly_schedule": week_all_comfort(),
    }
    base.update(kw)
    return base


def fire_cfg(on_c=44.0, off_c=39.0):
    return {"on_c": on_c, "off_c": off_c}


class Rig:
    def __init__(self, room=20.2, fire=22.3, floor=21.3, age=SILENT_S, pump="off"):
        self.reported = datetime.now(timezone.utc) - timedelta(seconds=age)
        self.values = {
            p.ROOM_SENSOR: room,
            p.FIRE_SENSOR: fire,
            p.FLOOR_SENSOR: floor,
        }
        self.states = {p.FLOOR_PUMP: pump, p.FIRE_PUMP: "off"}
        self.writes = []
        self.offline = set()

    def read(self, e):
        if e in self.offline:
            return {
                "state": "unavailable",
                "last_reported": self.reported.isoformat(),
            }
        if e in self.values:
            return {
                "state": str(self.values[e]),
                "last_reported": self.reported.isoformat(),
                "last_updated": self.reported.isoformat(),
            }
        return {"state": self.states[e]}

    def registry(self, e):
        return p.REGISTRY

    def devices(self):
        return [{
            "ieee": p.IEEE,
            "model": "MINI-ZB2GS",
            "manufacturer": "SONOFF",
            "device_reg_id": p.REGISTRY,
            "available": True,
            "lqi": 192,
            "entities": [
                {"entity_id": p.FLOOR_PUMP},
                {"entity_id": p.FIRE_PUMP},
                {"entity_id": "switch.sonoff_mini_zb2gs_spinac_3"},
                {"entity_id": "switch.sonoff_mini_zb2gs_spinac_4"},
            ],
            "signature": {
                "endpoints": {
                    "1": {"input_clusters": [6]},
                    "2": {"input_clusters": [6]},
                }
            },
        }]

    def switch(self, entity_id, desired_on):
        self.writes.append((entity_id, desired_on))
        self.states[entity_id] = "on" if desired_on else "off"


class SensorHelpers(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(p.SENSOR_AGE_SOFT_S, 300.0)
        self.assertEqual(p.SENSOR_AGE_EMERGENCY_S, 6 * 3600.0)
        self.assertEqual(p.MAX_SENSOR_AGE_S, p.SENSOR_AGE_EMERGENCY_S)
        self.assertEqual(tp.MixingValveProfile().max_age_seconds, 6 * 3600.0)
        self.assertEqual(floor_fresh.EMERGENCY_AGE_S, 6 * 3600)

    def test_twenty_minute_silence_accepted(self):
        now = datetime.now(timezone.utc)
        obj = {
            "state": "20.2",
            "last_reported": (now - timedelta(seconds=SILENT_S)).isoformat(),
            "last_updated": (now - timedelta(seconds=SILENT_S)).isoformat(),
        }
        stamp, age = p._sensor_stamp_age(obj)
        self.assertIsNotNone(stamp)
        self.assertGreater(age, 300)
        self.assertLess(age, p.SENSOR_AGE_EMERGENCY_S)

    def test_soft_window_no_longer_rejects(self):
        now = datetime.now(timezone.utc)
        obj = {
            "state": "56.0",
            "last_reported": (now - timedelta(seconds=900)).isoformat(),
            "last_updated": (now - timedelta(seconds=800)).isoformat(),
        }
        stamp, age = p._sensor_stamp_age(obj)
        self.assertIsNotNone(stamp)
        self.assertLessEqual(age, 900)

    def test_emergency_fuse_still_rejects(self):
        now = datetime.now(timezone.utc)
        obj = {
            "state": "20.2",
            "last_reported": (now - timedelta(hours=7)).isoformat(),
            "last_updated": (now - timedelta(hours=7)).isoformat(),
        }
        stamp, age = p._sensor_stamp_age(obj)
        self.assertIsNone(stamp)
        self.assertIsNone(age)

    def test_unavailable_is_offline(self):
        def read(_):
            return {"state": "unavailable", "last_reported": datetime.now(timezone.utc).isoformat()}
        value, reason = p._sensor(read, p.ROOM_SENSOR)
        self.assertIsNone(value)
        self.assertEqual(reason, "sensor_offline")


class LacinaSilentSensorReplay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for name, path in (
            ("CONFIG_PATH", root / "cfg.json"),
            ("STATUS_PATH", root / "status.json"),
            ("STATE_PATH", root / "state.json"),
        ):
            patcher = patch.object(p, name, path)
            patcher.start()
            self.addCleanup(patcher.stop)

    def arm(self, rig: Rig):
        identity = {"device_uuid": p.UUID}
        p.enable(
            identity=identity,
            payload={
                "serial": p.SERIAL,
                "mode": "local_r87_ha_only_v1",
                "handoff": "vps_r87_stopped",
                "heating_allowed": True,
                "house": house_cfg(),
                "fireplace": fire_cfg(),
            },
            read=rig.read,
            registry=rig.registry,
            devices=rig.devices,
        )
        return identity

    def test_lacina_23min_silence_turns_floor_pump_on(self):
        """Room 20.2 / target 23 / h=0.2 → demand; floor 21.3 silent 23 min → ON."""
        rig = Rig(room=20.2, fire=22.3, floor=21.3, age=SILENT_S, pump="off")
        identity = self.arm(rig)
        now = datetime(2026, 12, 13, 12, 4, 34, tzinfo=PRAGUE)
        out = p.cycle(
            identity=identity,
            read=rig.read,
            registry=rig.registry,
            devices=rig.devices,
            switch=rig.switch,
            now_local=now,
        )
        decision = out["decision"]
        self.assertTrue(out["sensor_ok"]["room"])
        self.assertTrue(out["sensor_ok"]["floor"])
        self.assertTrue(decision["house_demand"])
        self.assertTrue(decision["floor_pump"])
        self.assertEqual(decision["floor_reason"], "floor_demand")
        self.assertIn((p.FLOOR_PUMP, True), rig.writes)
        # Age stays informative in persisted state.
        self.assertGreater(p._load(p.STATE_PATH).get("room_meta"), 300)

    def test_offline_room_clears_house_demand(self):
        rig = Rig(room=20.2, floor=21.3, age=SILENT_S, pump="on")
        identity = self.arm(rig)
        p._save_state(house_demand=True, fire_demand=False, floor_pump_on=True, fire_pump_on=False)
        rig.offline.add(p.ROOM_SENSOR)
        out = p.cycle(
            identity=identity,
            read=rig.read,
            registry=rig.registry,
            devices=rig.devices,
            switch=rig.switch,
            now_local=datetime(2026, 12, 13, 12, 4, 34, tzinfo=PRAGUE),
        )
        self.assertFalse(out["sensor_ok"]["room"])
        self.assertIsNone(out["decision"]["house_demand"])
        self.assertEqual(out["decision"]["house_reason"], "house_sensor_unavailable")
        # Without fire dump, floor follows idle (house None → no demand).
        self.assertFalse(out["decision"]["floor_pump"])

    def test_overheat_latch_uses_last_value_despite_age(self):
        """48 °C protection still latches from last known supply after silence."""
        now = datetime(2026, 12, 13, 12, 10, tzinfo=timezone.utc)
        snap = p.decide_r87(
            room_c=20.2,
            room_ok=True,
            fire_c=22.3,
            fire_ok=True,
            floor_c=48.2,
            floor_ok=True,
            house=house_cfg(),
            fireplace=fire_cfg(),
            heating_allowed=True,
            floor_hot_limit_c=45.0,
            previous_house_demand=True,
            previous_fire_on=False,
            now_local=now.astimezone(PRAGUE),
            now_utc=now,
            previous_overheat_latched=False,
            floor_hot_since=(now - timedelta(seconds=61)).isoformat(),
        )
        self.assertTrue(snap["floor_overheat_latched"])
        self.assertFalse(snap["floor_pump"])
        self.assertEqual(snap["floor_reason"], "floor_hot_limit")


class MixerSilentSupply(unittest.TestCase):
    def _ctrl(self):
        root = Path(tempfile.mkdtemp())
        paths = tp.MixingValvePaths(
            config=root / "cfg.json",
            status=root / "status.json",
            last_pulse=root / "pulse.json",
            position=root / "pos.json",
            calibration=root / "cal.json",
        )
        return tp.MixingValve(tp.PROFILE_00013, paths)

    def test_supply_accepts_23min_silence(self):
        ctrl = self._ctrl()
        reported = datetime.now(timezone.utc) - timedelta(seconds=SILENT_S)

        def read(entity):
            if entity == tp.PROFILE_00013.supply_sensor:
                return {
                    "state": "21.3",
                    "last_reported": reported.isoformat(),
                    "last_updated": reported.isoformat(),
                }
            return {"state": "off"}

        value, measured_age, _ = ctrl._supply(read)
        self.assertEqual(value, 21.3)
        self.assertGreater(measured_age, 300)

    def test_supply_offline_raises(self):
        ctrl = self._ctrl()

        def read(_):
            return {"state": "unavailable", "last_reported": datetime.now(timezone.utc).isoformat()}

        with self.assertRaisesRegex(tp.LocalSafetyStop, "floor_offline"):
            ctrl._supply(read)

    def test_emergency_age_still_floor_stale(self):
        ctrl = self._ctrl()
        reported = datetime.now(timezone.utc) - timedelta(hours=7)

        def read(_):
            return {
                "state": "21.3",
                "last_reported": reported.isoformat(),
                "last_updated": reported.isoformat(),
            }

        with self.assertRaisesRegex(tp.LocalSafetyStop, "floor_stale"):
            ctrl._supply(read)


class ServoFloorFreshSilent(unittest.TestCase):
    def test_ha_last_value_trusted_without_zha_force_read(self):
        reported = datetime.now(timezone.utc) - timedelta(seconds=SILENT_S)
        record = {
            "state": "21.3",
            "last_reported": reported.isoformat(),
            "last_updated": reported.isoformat(),
        }
        called = {"zha": 0}

        def read_cluster(_):
            called["zha"] += 1
            raise TimeoutError("Zigbee delivery timed out")

        out = floor_fresh.read(
            identity={"device_uuid": floor_fresh.MODEL_UUID},
            get_state=lambda _: record,
            get_registry=lambda _: "dev",
            get_devices=lambda: [],
            read_cluster=read_cluster,
        )
        self.assertTrue(out["fresh"])
        self.assertEqual(out["temperature_c"], 21.3)
        self.assertFalse(out["direct_read"])
        self.assertGreater(out["reported_age_s"], 300)
        self.assertTrue(out.get("age_soft_exceeded"))
        self.assertEqual(called["zha"], 0)


if __name__ == "__main__":
    unittest.main()
