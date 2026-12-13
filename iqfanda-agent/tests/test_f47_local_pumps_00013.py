"""F47 R87 local: 1:1 decision parity + offline ownership tests for 00013 pumps."""
from __future__ import annotations

import ast
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import f47_local_pumps_00013 as p

PRAGUE = ZoneInfo("Europe/Prague")


def week_all_comfort():
    return [["comfort"] * 24 for _ in range(7)]


def house_cfg(**kw):
    base = {
        "configured": True,
        "mode": "constant",
        "constant_target_c": 21.0,
        "comfort_target_c": 21.0,
        "setback_target_c": 18.0,
        "hysteresis_c": 0.2,
        "weekly_schedule": week_all_comfort(),
    }
    base.update(kw)
    return base


def fire_cfg(on_c=55.0, off_c=45.0):
    return {"on_c": on_c, "off_c": off_c}


class Rig:
    def __init__(self, room=20.0, fire=40.0, floor=30.0, age=3):
        self.age = age
        self.reported = datetime.now(timezone.utc) - timedelta(seconds=age)
        self.values = {
            p.ROOM_SENSOR: room,
            p.FIRE_SENSOR: fire,
            p.FLOOR_SENSOR: floor,
        }
        self.states = {p.FLOOR_PUMP: "off", p.FIRE_PUMP: "off"}
        self.writes = []

    def read(self, e):
        if e in self.values:
            return {
                "state": str(self.values[e]),
                "last_reported": self.reported.isoformat(),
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

    def switch(self, *, entity_id, desired_on):
        self.writes.append((entity_id, desired_on))
        self.states[entity_id] = "on" if desired_on else "off"


class R87DecisionParity(unittest.TestCase):
    """11 documented-style scenarios matching VPS R87 wants[] contract."""

    def decide(self, **kw):
        defaults = dict(
            room_c=20.0, room_ok=True, fire_c=40.0, fire_ok=True,
            floor_c=30.0, floor_ok=True, house=house_cfg(),
            fireplace=fire_cfg(), heating_allowed=True,
            floor_hot_limit_c=45.0, previous_house_demand=None,
            previous_fire_on=None,
        )
        defaults.update(kw)
        return p.decide_r87(**defaults)

    def test_01_cold_room_demands_floor_only(self):
        d = self.decide(room_c=18.0, fire_c=30.0)
        self.assertTrue(d["house_demand"])
        self.assertFalse(d["fire_demand"])
        self.assertTrue(d["floor_pump"])
        self.assertFalse(d["fire_pump"])

    def test_02_warm_room_idle(self):
        d = self.decide(room_c=22.0, fire_c=30.0)
        self.assertFalse(d["house_demand"])
        self.assertFalse(d["floor_pump"])
        self.assertFalse(d["fire_pump"])

    def test_03_house_hysteresis_holds_previous_on(self):
        # target 21, h 0.2 → band (20.8, 21.2); below target still in ± band
        d = self.decide(room_c=20.9, previous_house_demand=True)
        self.assertTrue(d["house_demand"])
        self.assertEqual(d["house_reason"], "house_hysteresis_hold")

    def test_04_house_hysteresis_holds_previous_off(self):
        d = self.decide(room_c=20.9, previous_house_demand=False)
        self.assertFalse(d["house_demand"])

    def test_04b_house_hysteresis_holds_above_target_until_plus_h(self):
        # 21.1 is above target but below target+h → keep previous ON
        d = self.decide(room_c=21.1, previous_house_demand=True)
        self.assertTrue(d["house_demand"])
        self.assertEqual(d["house_reason"], "house_hysteresis_hold")
        self.assertTrue(d["floor_pump"])

    def test_04c_house_satisfied_at_target_plus_hysteresis(self):
        d = self.decide(room_c=21.2, previous_house_demand=True)
        self.assertFalse(d["house_demand"])
        self.assertEqual(d["house_reason"], "house_satisfied")
        self.assertFalse(d["floor_pump"])

    def test_04d_screenshot_22_2_vs_21_5_floor_off(self):
        """Live 12.12 portal: indoor 22.2 / target 21.5 / h 0.2 / fire cold → _5 OFF."""
        d = self.decide(
            room_c=22.2, fire_c=24.9, floor_c=25.6,
            house=house_cfg(constant_target_c=21.5, hysteresis_c=0.2),
            previous_house_demand=True, previous_fire_on=False,
        )
        self.assertFalse(d["house_demand"])
        self.assertFalse(d["fire_demand"])
        self.assertFalse(d["floor_pump"])
        self.assertEqual(d["floor_reason"], "floor_idle")

    def test_04e_missing_floor_sensor_still_offs_when_idle(self):
        d = self.decide(
            room_c=22.2, fire_c=24.9, floor_c=None, floor_ok=False,
            house=house_cfg(constant_target_c=21.5),
            previous_house_demand=False, previous_fire_on=False,
        )
        self.assertFalse(d["floor_pump"])
        self.assertEqual(d["floor_reason"], "floor_idle_without_sensor")

    def test_05_fireplace_on_at_threshold_dumps_to_floor(self):
        d = self.decide(room_c=22.0, fire_c=55.0)
        self.assertTrue(d["fire_pump"])
        self.assertTrue(d["fire_demand"])
        self.assertTrue(d["floor_pump"])  # OR heat dump even if house satisfied

    def test_06_fireplace_off_at_off_threshold(self):
        d = self.decide(room_c=22.0, fire_c=45.0, previous_fire_on=True)
        self.assertFalse(d["fire_pump"])
        self.assertFalse(d["fire_demand"])
        self.assertFalse(d["floor_pump"])

    def test_07_fireplace_hysteresis_hold_between(self):
        d = self.decide(room_c=22.0, fire_c=50.0, previous_fire_on=True)
        self.assertTrue(d["fire_pump"])
        self.assertEqual(d["fire_reason"], "fire_hysteresis_hold")
        self.assertTrue(d["floor_pump"])

    def test_08_floor_hot_blocks_even_with_fire_dump(self):
        # 45 °C is a legal valve target. The pump stops at the mixer hard limit.
        at_valve_max = self.decide(room_c=18.0, fire_c=60.0, floor_c=45.0)
        self.assertFalse(at_valve_max["floor_hot_limit"])
        self.assertTrue(at_valve_max["floor_pump"])
        self.assertTrue(at_valve_max["fire_pump"])
        spike = self.decide(room_c=18.0, fire_c=60.0, floor_c=48.0)
        self.assertFalse(spike["floor_hot_limit"])
        self.assertTrue(spike["floor_pump"])
        self.assertEqual(spike["floor_overheat_reason"], "floor_hot_confirming")
        sustained_at = datetime.now(timezone.utc)
        d = self.decide(
            room_c=18.0, fire_c=60.0, floor_c=48.0,
            now_utc=sustained_at,
            floor_hot_since=sustained_at - timedelta(seconds=61),
        )
        self.assertTrue(d["floor_hot_limit"])
        self.assertFalse(d["floor_pump"])
        self.assertEqual(d["floor_overheat_reason"], "floor_hot_sustained")
        self.assertTrue(d["fire_pump"])  # fireplace still protected

    def test_09_missing_floor_sensor_no_floor_command(self):
        d = self.decide(floor_c=None, floor_ok=False, room_c=18.0, fire_c=60.0)
        self.assertIsNone(d["floor_pump"])
        self.assertTrue(d["fire_pump"])

    def test_10_missing_fire_sensor_holds_fire_pump(self):
        d = self.decide(fire_c=None, fire_ok=False, room_c=18.0)
        self.assertIsNone(d["fire_pump"])
        self.assertIsNone(d["fire_demand"])
        self.assertTrue(d["floor_pump"])  # house demand alone

    def test_11_r95_snapshot_no_demand(self):
        # Live R95: room 18.9 / target 17 / hyst 0.2 → house_demand false
        d = self.decide(
            room_c=18.9, fire_c=19.8, floor_c=30.0,
            house=house_cfg(constant_target_c=17.0),
            previous_house_demand=False, previous_fire_on=False,
        )
        self.assertFalse(d["house_demand"])
        self.assertFalse(d["fire_demand"])
        self.assertFalse(d["floor_pump"])
        self.assertFalse(d["fire_pump"])
        self.assertFalse(d["floor_hot_limit"])
        self.assertTrue(d["heating_allowed"])

    def test_heating_allowed_false_blocks_floor(self):
        d = self.decide(room_c=18.0, fire_c=60.0, heating_allowed=False)
        self.assertFalse(d["floor_pump"])
        self.assertTrue(d["fire_pump"])


class FireplaceSensorStampFreshness(unittest.TestCase):
    """0.1.220: SNZB fireplace may only refresh last_updated."""

    def test_last_updated_only_is_accepted(self):
        now = datetime.now(timezone.utc)
        obj = {
            "state": "56.0",
            "last_updated": (now - timedelta(seconds=20)).isoformat(),
        }
        stamp, age = p._sensor_stamp_age(obj)
        self.assertIsNotNone(stamp)
        self.assertLessEqual(age, 30)

    def test_stale_last_reported_prefers_fresh_last_updated(self):
        now = datetime.now(timezone.utc)
        obj = {
            "state": "56.0",
            "last_reported": (now - timedelta(seconds=900)).isoformat(),
            "last_updated": (now - timedelta(seconds=15)).isoformat(),
        }
        stamp, age = p._sensor_stamp_age(obj)
        self.assertIsNotNone(stamp)
        self.assertLessEqual(age, 20)

    def test_both_beyond_soft_window_still_accepted(self):
        # 0.1.235: 800–900 s silence is normal for sleepy Zigbee; soft 300 s
        # is telemetry only. Emergency fuse is 6 h.
        now = datetime.now(timezone.utc)
        obj = {
            "state": "56.0",
            "last_reported": (now - timedelta(seconds=900)).isoformat(),
            "last_updated": (now - timedelta(seconds=800)).isoformat(),
        }
        stamp, age = p._sensor_stamp_age(obj)
        self.assertIsNotNone(stamp)
        self.assertLessEqual(age, 900)

    def test_emergency_fuse_rejects_abandoned_stamp(self):
        now = datetime.now(timezone.utc)
        obj = {
            "state": "56.0",
            "last_reported": (now - timedelta(hours=7)).isoformat(),
            "last_updated": (now - timedelta(hours=7)).isoformat(),
        }
        stamp, age = p._sensor_stamp_age(obj)
        self.assertIsNone(stamp)
        self.assertIsNone(age)


class LocalPumpsRuntime(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.patches = [
            patch.object(p, "CONFIG_PATH", root / "cfg.json"),
            patch.object(p, "STATUS_PATH", root / "status.json"),
            patch.object(p, "STATE_PATH", root / "state.json"),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def payload(self, **kw):
        body = {
            "serial": p.SERIAL,
            "mode": "local_r87_ha_only_v1",
            "handoff": "vps_r87_stopped",
            "heating_allowed": True,
            "house": house_cfg(),
            "fireplace": fire_cfg(),
        }
        body.update(kw)
        return body

    def arm(self, rig=None):
        rig = rig or Rig()
        return p.enable(
            identity={"device_uuid": p.UUID},
            payload=self.payload(),
            read=rig.read, registry=rig.registry, devices=rig.devices,
        ), rig

    def test_enable_requires_vps_stopped_handoff(self):
        rig = Rig()
        with self.assertRaises(p.LocalSafetyStop) as caught:
            p.enable(
                identity={"device_uuid": p.UUID},
                payload=self.payload(handoff="still_running"),
                read=rig.read, registry=rig.registry, devices=rig.devices,
            )
        self.assertEqual(str(caught.exception), "vps_r87_still_active")
        self.assertFalse(p.CONFIG_PATH.exists())

    def test_enable_is_read_only(self):
        result, rig = self.arm()
        self.assertEqual(result["actuation"], False)
        self.assertEqual(rig.writes, [])
        self.assertTrue(p.is_armed({"device_uuid": p.UUID}))
        self.assertTrue(p.owns_outputs({"device_uuid": p.UUID}))

    def test_cycle_turns_on_fire_and_floor_for_hot_fireplace(self):
        _, rig = self.arm(Rig(room=22.0, fire=56.0, floor=30.0))
        report = p.cycle(
            identity={"device_uuid": p.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch,
        )
        self.assertIn((p.FIRE_PUMP, True), rig.writes)
        self.assertIn((p.FLOOR_PUMP, True), rig.writes)
        self.assertTrue(report["decision"]["fire_pump"])
        self.assertTrue(report["decision"]["floor_pump"])

    def test_cycle_hot_fireplace_with_only_last_updated(self):
        """Replay: fire probe reports via last_updated only → _6 ON."""
        _, rig = self.arm(Rig(room=22.0, fire=56.0, floor=30.0))

        def read_last_updated_only(entity):
            if entity == p.FIRE_SENSOR:
                return {
                    "state": "56.0",
                    "last_updated": datetime.now(timezone.utc).isoformat(),
                }
            return rig.read(entity)

        report = p.cycle(
            identity={"device_uuid": p.UUID},
            read=read_last_updated_only,
            registry=rig.registry,
            devices=rig.devices,
            switch=rig.switch,
        )
        self.assertIn((p.FIRE_PUMP, True), rig.writes)
        self.assertTrue(report["decision"]["fire_pump"])
        self.assertEqual(report["decision"]["fire_reason"], "fire_on_threshold")

    def test_floor_hot_turns_floor_off_keeps_fire(self):
        _, rig = self.arm(Rig(room=18.0, fire=60.0, floor=48.0))
        rig.states[p.FLOOR_PUMP] = "on"
        rig.states[p.FIRE_PUMP] = "off"
        first = p.cycle(
            identity={"device_uuid": p.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch,
        )
        self.assertNotIn((p.FLOOR_PUMP, False), rig.writes)
        self.assertIn((p.FIRE_PUMP, True), rig.writes)
        self.assertTrue(first["decision"]["floor_pump"])
        self.assertEqual(first["decision"]["floor_overheat_reason"], "floor_hot_confirming")
        started = datetime.now(timezone.utc) - timedelta(seconds=61)
        p._save_state(floor_hot_since=started.isoformat(), floor_overheat_latched=False)
        rig.writes.clear()
        report = p.cycle(
            identity={"device_uuid": p.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch,
        )
        self.assertIn((p.FLOOR_PUMP, False), rig.writes)
        self.assertTrue(report["decision"]["fire_pump"])
        self.assertFalse(report["decision"]["floor_pump"])

    def test_portal_22_vs_23_keeps_floor_on_at_45(self):
        """12.12 evening: room 22, target 23, h 0.2, fire 44, supply 45.9.

        ON is at <= 22.8, so this is not the hysteresis band. The old
        >=45 stop turned _5 off and the mixer then waited closed.
        """
        rig = Rig(room=22.0, fire=44.0, floor=45.9)
        rig.states[p.FLOOR_PUMP] = "off"
        rig.states[p.FIRE_PUMP] = "on"
        self.arm(rig)
        p.update_program(
            identity={"device_uuid": p.UUID},
            payload={
                "serial": p.SERIAL,
                "mode": "local_r87_program_sync",
                "heating_allowed": True,
                "house": house_cfg(constant_target_c=23.0, hysteresis_c=0.2),
                "fireplace": fire_cfg(on_c=44.0, off_c=39.0),
            },
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )
        rig.writes.clear()
        report = p.cycle(
            identity={"device_uuid": p.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch,
        )
        decision = report["decision"]
        self.assertTrue(decision["house_demand"])
        self.assertEqual(decision["house_reason"], "house_demand")
        self.assertTrue(decision["fire_pump"])
        self.assertFalse(decision["floor_hot_limit"])
        self.assertTrue(decision["floor_pump"])
        self.assertEqual(decision["floor_reason"], "floor_demand")
        self.assertIn((p.FLOOR_PUMP, True), rig.writes)

    def test_program_sync_updates_thresholds_on_disk(self):
        self.arm()
        p.update_program(
            identity={"device_uuid": p.UUID},
            payload={
                "serial": p.SERIAL,
                "mode": "local_r87_program_sync",
                "heating_allowed": True,
                "house": house_cfg(constant_target_c=19.0),
                "fireplace": fire_cfg(on_c=58.0, off_c=48.0),
            },
        )
        cfg = p._load(p.CONFIG_PATH)
        self.assertEqual(cfg["fireplace"]["on_c"], 58.0)
        self.assertEqual(cfg["house"]["constant_target_c"], 19.0)


class OfflineAndOwnership(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for path_name, attr in (
            (root / "cfg.json", "CONFIG_PATH"),
            (root / "status.json", "STATUS_PATH"),
            (root / "state.json", "STATE_PATH"),
        ):
            patcher = patch.object(p, attr, path_name)
            patcher.start()
            self.addCleanup(patcher.stop)

    def arm(self, rig):
        p.enable(
            identity={"device_uuid": p.UUID},
            payload={
                "serial": p.SERIAL,
                "mode": "local_r87_ha_only_v1",
                "handoff": "vps_r87_stopped",
                "heating_allowed": True,
                "house": house_cfg(constant_target_c=21.0),
                "fireplace": fire_cfg(55.0, 45.0),
            },
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )

    def test_source_has_no_cloud_imports(self):
        src = Path(p.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        found = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module.split(".")[0])
                found.add(node.module)
        banned = {
            "requests", "urllib", "http.client", "aiohttp",
            "cloud_client", "host.cloud_client",
        }
        self.assertFalse(banned & found)
        self.assertNotIn("cloud_client", src)
        self.assertNotIn("load_cached_cloud_config", src)

    def test_restart_offline_uses_disk_state(self):
        rig = Rig(room=18.0, fire=56.0, floor=28.0)
        self.arm(rig)
        # Simulate Agent restart: only disk remains; cycle without cloud.
        self.assertTrue(p.is_armed({"device_uuid": p.UUID}))
        report = p.cycle(
            identity={"device_uuid": p.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch,
        )
        self.assertTrue(report["decision"]["fire_pump"])
        self.assertTrue(report["decision"]["floor_pump"])

    def test_internet_outage_while_fireplace_hot_keeps_protecting(self):
        rig = Rig(room=22.0, fire=58.0, floor=32.0)
        self.arm(rig)
        # Rising fire during "offline" — local loop must keep dumping heat.
        for temp in (58.0, 62.0, 70.0):
            rig.values[p.FIRE_SENSOR] = temp
            rig.writes.clear()
            report = p.cycle(
                identity={"device_uuid": p.UUID},
                read=rig.read, registry=rig.registry, devices=rig.devices,
                switch=rig.switch,
            )
            self.assertTrue(report["decision"]["fire_pump"])
            self.assertTrue(report["decision"]["floor_pump"])

    def test_return_internet_program_sync_no_dual_actuation(self):
        rig = Rig(room=22.0, fire=40.0, floor=30.0)
        self.arm(rig)
        # Internet returns: only program sync (disk), no relay from sync.
        before = list(rig.writes)
        p.update_program(
            identity={"device_uuid": p.UUID},
            payload={
                "serial": p.SERIAL,
                "mode": "local_r87_program_sync",
                "heating_allowed": True,
                "house": house_cfg(constant_target_c=20.0),
                "fireplace": fire_cfg(54.0, 44.0),
            },
        )
        self.assertEqual(rig.writes, before)
        self.assertTrue(p.owns_outputs({"device_uuid": p.UUID}))

    def test_vps_commands_refused_marker_in_status(self):
        self.arm(Rig())
        status = p._load(p.STATUS_PATH)
        self.assertTrue(status.get("cloud_commands_refused"))
        self.assertEqual(status.get("owner"), "local_agent_r87")


class OfflineReplayFireplaceBurn(unittest.TestCase):
    """Replay: fireplace heats → dump → cool; compare local vs VPS decide()."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for path_name, attr in (
            (root / "cfg.json", "CONFIG_PATH"),
            (root / "status.json", "STATUS_PATH"),
            (root / "state.json", "STATE_PATH"),
        ):
            patcher = patch.object(p, attr, path_name)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_replay_matches_pure_vps_decisions(self):
        rig = Rig(room=22.0, fire=40.0, floor=28.0)
        p.enable(
            identity={"device_uuid": p.UUID},
            payload={
                "serial": p.SERIAL,
                "mode": "local_r87_ha_only_v1",
                "handoff": "vps_r87_stopped",
                "heating_allowed": True,
                "house": house_cfg(constant_target_c=21.0),
                "fireplace": fire_cfg(55.0, 45.0),
            },
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )
        timeline = [
            # t, fire, floor, room
            (0, 40.0, 28.0, 22.0),
            (1, 50.0, 29.0, 22.0),  # hysteresis unknown → hold fire
            (2, 55.0, 30.0, 22.0),  # ON fire + floor dump
            (3, 60.0, 34.0, 22.0),
            (4, 58.0, 48.0, 22.0),  # one sample at 48 °C confirms, floor stays ON
            (5, 50.0, 40.0, 22.0),  # fire hold ON, floor dump resumes
            (6, 45.0, 36.0, 22.0),  # fire OFF
            (7, 44.0, 34.0, 22.0),
        ]
        prev_house = None
        prev_fire = None
        for _, fire, floor, room in timeline:
            rig.values[p.FIRE_SENSOR] = fire
            rig.values[p.FLOOR_SENSOR] = floor
            rig.values[p.ROOM_SENSOR] = room
            expected = p.decide_r87(
                room_c=room, room_ok=True, fire_c=fire, fire_ok=True,
                floor_c=floor, floor_ok=True, house=house_cfg(),
                fireplace=fire_cfg(), heating_allowed=True,
                floor_hot_limit_c=45.0, previous_house_demand=prev_house,
                previous_fire_on=prev_fire,
            )
            report = p.cycle(
                identity={"device_uuid": p.UUID},
                read=rig.read, registry=rig.registry, devices=rig.devices,
                switch=rig.switch,
            )
            got = report["decision"]
            self.assertEqual(got["fire_pump"], expected["fire_pump"])
            self.assertEqual(got["floor_pump"], expected["floor_pump"])
            self.assertEqual(got["house_demand"], expected["house_demand"])
            self.assertEqual(got["fire_demand"], expected["fire_demand"])
            prev_house = got["house_demand"]
            # Physical relay becomes the previous fire state for next step.
            prev_fire = report["fire_relay"] == "on"


class RealisticPortalHysteresisReplay(unittest.TestCase):
    """Live 12.12 portal path: 22.2/21.5/h=0.2 + up/down ±h + dump + stale floor."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for path_name, attr in (
            (root / "cfg.json", "CONFIG_PATH"),
            (root / "status.json", "STATUS_PATH"),
            (root / "state.json", "STATE_PATH"),
        ):
            patcher = patch.object(p, attr, path_name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.house = house_cfg(constant_target_c=21.5, hysteresis_c=0.2)

    def arm(self, rig):
        p.enable(
            identity={"device_uuid": p.UUID},
            payload={
                "serial": p.SERIAL,
                "mode": "local_r87_ha_only_v1",
                "handoff": "vps_r87_stopped",
                "heating_allowed": True,
                "house": self.house,
                "fireplace": fire_cfg(55.0, 45.0),
            },
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )

    def cycle(self, rig):
        return p.cycle(
            identity={"device_uuid": p.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch,
        )

    def test_screenshot_22_2_target_21_5_turns_floor_off(self):
        rig = Rig(room=22.2, fire=24.9, floor=25.6)
        rig.states[p.FLOOR_PUMP] = "on"
        self.arm(rig)
        report = self.cycle(rig)
        self.assertFalse(report["decision"]["house_demand"])
        self.assertFalse(report["decision"]["floor_pump"])
        self.assertIn((p.FLOOR_PUMP, False), rig.writes)

    def test_room_path_up_and_down_through_hysteresis(self):
        # target 21.5 / h 0.2 → ON ≤ 21.3, OFF ≥ 21.7, hold (21.3, 21.7)
        rig = Rig(room=21.0, fire=30.0, floor=28.0)
        self.arm(rig)
        path = [
            (21.0, True),   # cold → ON
            (21.4, True),   # in band, hold ON
            (21.6, True),   # still below target+h, hold ON
            (21.7, False),  # ≥ target+h → OFF
            (21.5, False),  # in band, hold OFF
            (21.4, False),  # still above target−h, hold OFF
            (21.3, True),   # ≤ target−h → ON
        ]
        for room, want_floor in path:
            rig.values[p.ROOM_SENSOR] = room
            rig.writes.clear()
            report = self.cycle(rig)
            self.assertEqual(
                report["decision"]["floor_pump"], want_floor,
                msg=f"room={room}",
            )
            self.assertEqual(report["decision"]["house_demand"], want_floor)

    def test_fire_dump_overrides_satisfied_house(self):
        rig = Rig(room=22.2, fire=56.0, floor=30.0)
        self.arm(rig)
        report = self.cycle(rig)
        self.assertFalse(report["decision"]["house_demand"])
        self.assertTrue(report["decision"]["fire_demand"])
        self.assertTrue(report["decision"]["floor_pump"])

    def test_silent_floor_still_offs_when_house_and_fire_idle(self):
        """900 s silent floor stays valid (0.1.235); idle house/fire still offs _5."""
        rig = Rig(room=22.2, fire=24.0, floor=30.0, age=3)
        rig.states[p.FLOOR_PUMP] = "on"
        self.arm(rig)
        silent = (datetime.now(timezone.utc) - timedelta(seconds=900)).isoformat()

        def read_silent_floor(entity):
            if entity == p.FLOOR_SENSOR:
                return {"state": "30.0", "last_reported": silent}
            return rig.read(entity)

        report = p.cycle(
            identity={"device_uuid": p.UUID},
            read=read_silent_floor, registry=rig.registry, devices=rig.devices,
            switch=rig.switch,
        )
        self.assertFalse(report["decision"]["house_demand"])
        self.assertFalse(report["decision"]["fire_demand"])
        self.assertTrue(report["sensor_ok"]["floor"])
        self.assertFalse(report["decision"]["floor_pump"])
        self.assertEqual(report["decision"]["floor_reason"], "floor_idle")
        self.assertIn((p.FLOOR_PUMP, False), rig.writes)

    def test_offline_floor_still_offs_when_house_and_fire_idle(self):
        """Truly offline floor: proven idle still OFF via floor_idle_without_sensor."""
        rig = Rig(room=22.2, fire=24.0, floor=30.0, age=3)
        rig.states[p.FLOOR_PUMP] = "on"
        self.arm(rig)

        def read_offline_floor(entity):
            if entity == p.FLOOR_SENSOR:
                return {"state": "unavailable", "last_reported": datetime.now(timezone.utc).isoformat()}
            return rig.read(entity)

        report = p.cycle(
            identity={"device_uuid": p.UUID},
            read=read_offline_floor, registry=rig.registry, devices=rig.devices,
            switch=rig.switch,
        )
        self.assertFalse(report["decision"]["house_demand"])
        self.assertFalse(report["decision"]["fire_demand"])
        self.assertFalse(report["sensor_ok"]["floor"])
        self.assertFalse(report["decision"]["floor_pump"])
        self.assertEqual(
            report["decision"]["floor_reason"], "floor_idle_without_sensor",
        )
        self.assertIn((p.FLOOR_PUMP, False), rig.writes)


class AutoArmFromProgramSync224(unittest.TestCase):
    """0.1.224: program sync arms when Cloud never sent enable (diagnose 08:06 UTC)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for path_name, attr in (
            (root / "cfg.json", "CONFIG_PATH"),
            (root / "status.json", "STATUS_PATH"),
            (root / "state.json", "STATE_PATH"),
        ):
            patcher = patch.object(p, attr, path_name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.house = house_cfg(constant_target_c=21.5, hysteresis_c=0.2)
        self.fire = fire_cfg(44.0, 39.0)

    def program_payload(self, **kw):
        body = {
            "serial": p.SERIAL,
            "mode": "local_r87_program_sync",
            "heating_allowed": True,
            "house": self.house,
            "fireplace": self.fire,
        }
        body.update(kw)
        return body

    def test_program_sync_auto_arms_when_not_armed(self):
        rig = Rig(room=22.0, fire=30.0, floor=28.0)
        rig.states[p.FLOOR_PUMP] = "on"
        self.assertFalse(p.is_armed({"device_uuid": p.UUID}))
        result = p.update_program(
            identity={"device_uuid": p.UUID},
            payload=self.program_payload(),
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )
        self.assertEqual(result["action"], "local_armed_and_program_saved")
        self.assertTrue(result["auto_armed"])
        self.assertEqual(result["actuation"], False)
        self.assertEqual(rig.writes, [])
        self.assertTrue(p.is_armed({"device_uuid": p.UUID}))
        self.assertTrue(p.owns_outputs({"device_uuid": p.UUID}))
        cfg = p._load(p.CONFIG_PATH)
        self.assertEqual(cfg["house"]["constant_target_c"], 21.5)
        self.assertEqual(cfg["fireplace"]["on_c"], 44.0)
        self.assertEqual(cfg["handoff"], "vps_r87_stopped")

    def test_diagnose_log_replay_room_22_relay_on_turns_floor_off(self):
        """VPS 08:06 UTC: room 22.0 / 21.5±0.2 / _5 on / fire cold → _5 OFF."""
        rig = Rig(room=22.0, fire=30.0, floor=28.0)
        rig.states[p.FLOOR_PUMP] = "on"
        rig.states[p.FIRE_PUMP] = "off"
        p.update_program(
            identity={"device_uuid": p.UUID},
            payload=self.program_payload(),
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )
        report = p.cycle(
            identity={"device_uuid": p.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch,
        )
        self.assertFalse(report["decision"]["house_demand"])
        self.assertEqual(report["decision"]["house_reason"], "house_satisfied")
        self.assertFalse(report["decision"]["fire_demand"])
        self.assertFalse(report["decision"]["floor_pump"])
        self.assertIn((p.FLOOR_PUMP, False), rig.writes)
        self.assertNotIn((p.FIRE_PUMP, True), rig.writes)

    def test_diagnose_log_cold_room_turns_floor_on(self):
        """Same program: room ≤ 21.3 → floor ON (user cycle demand side)."""
        rig = Rig(room=21.3, fire=30.0, floor=28.0)
        rig.states[p.FLOOR_PUMP] = "off"
        p.update_program(
            identity={"device_uuid": p.UUID},
            payload=self.program_payload(),
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )
        report = p.cycle(
            identity={"device_uuid": p.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch,
        )
        self.assertTrue(report["decision"]["house_demand"])
        self.assertTrue(report["decision"]["floor_pump"])
        self.assertIn((p.FLOOR_PUMP, True), rig.writes)

    def test_invalid_residual_config_overwritten_by_program_sync(self):
        p.CONFIG_PATH.write_text('{"enabled": false}\n', encoding="utf-8")
        self.assertFalse(p.is_armed({"device_uuid": p.UUID}))
        rig = Rig()
        p.update_program(
            identity={"device_uuid": p.UUID},
            payload=self.program_payload(),
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )
        self.assertTrue(p.is_armed({"device_uuid": p.UUID}))

    def test_enable_idempotent_when_already_armed(self):
        rig = Rig()
        first = p.enable(
            identity={"device_uuid": p.UUID},
            payload={
                "serial": p.SERIAL,
                "mode": "local_r87_ha_only_v1",
                "handoff": "vps_r87_stopped",
                "heating_allowed": True,
                "house": self.house,
                "fireplace": self.fire,
            },
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )
        self.assertEqual(first["status"], "armed")
        second = p.enable(
            identity={"device_uuid": p.UUID},
            payload={
                "serial": p.SERIAL,
                "mode": "local_r87_ha_only_v1",
                "handoff": "vps_r87_stopped",
                "heating_allowed": True,
                "house": self.house,
                "fireplace": self.fire,
            },
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )
        self.assertEqual(second["status"], "already_armed")
        self.assertEqual(rig.writes, [])


class RegistryDrift225(unittest.TestCase):
    """0.1.225: diagnose 08:21–08:26 UTC pump_registry_drift on Agent 0.1.224."""

    LIVE_REG = "f1a2b3c4d5e6f7080910111213141516"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for path_name, attr in (
            (root / "cfg.json", "CONFIG_PATH"),
            (root / "status.json", "STATUS_PATH"),
            (root / "state.json", "STATE_PATH"),
        ):
            patcher = patch.object(p, attr, path_name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.house = house_cfg(constant_target_c=21.5, hysteresis_c=0.2)
        self.fire = fire_cfg(44.0, 39.0)

    def enable_payload(self):
        return {
            "serial": p.SERIAL,
            "mode": "local_r87_ha_only_v1",
            "handoff": "vps_r87_stopped",
            "heating_allowed": True,
            "house": self.house,
            "fireplace": self.fire,
        }

    def program_payload(self):
        return {
            "serial": p.SERIAL,
            "mode": "local_r87_program_sync",
            "heating_allowed": True,
            "house": self.house,
            "fireplace": self.fire,
        }

    def drifted_rig(self, *, room=21.9, map_reg=..., include_entities=True):
        """HA rebuilt device_reg_id; entity_ids _5/_6 unchanged (log 08:28)."""
        rig = Rig(room=room, fire=30.0, floor=28.0, age=3)
        rig.states[p.FLOOR_PUMP] = "on"
        rig.states[p.FIRE_PUMP] = "off"
        mapped = self.LIVE_REG if map_reg is ... else map_reg

        def registry(entity):
            if entity in (p.FLOOR_PUMP, p.FIRE_PUMP):
                return mapped
            return p.REGISTRY

        def devices():
            entities = []
            if include_entities:
                entities = [
                    {"entity_id": p.FLOOR_PUMP},
                    {"entity_id": p.FIRE_PUMP},
                    {"entity_id": "switch.sonoff_mini_zb2gs_spinac_3"},
                    {"entity_id": "switch.sonoff_mini_zb2gs_spinac_4"},
                ]
            return [{
                "ieee": p.IEEE,
                "model": "MINI-ZB2GS",
                "manufacturer": "SONOFF",
                "device_reg_id": self.LIVE_REG,
                "entities": entities,
                "signature": {
                    "endpoints": {
                        "1": {"input_clusters": [6]},
                        "2": {"input_clusters": [6]},
                    }
                },
            }]

        rig.registry = registry
        rig.devices = devices
        return rig

    def test_confirm_accepts_live_zha_device_reg_id(self):
        # Path 2 only: no ZHA entity inventory, so live device_reg_id must win.
        rig = self.drifted_rig(include_entities=False)
        p._confirm_hardware(rig.registry, rig.devices)

    def test_diagnose_enable_arms_via_live_reg_without_entity_inventory(self):
        rig = self.drifted_rig(room=21.9, include_entities=False)
        result = p.enable(
            identity={"device_uuid": p.UUID},
            payload=self.enable_payload(),
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )
        self.assertEqual(result["status"], "armed")
        self.assertTrue(p.is_armed({"device_uuid": p.UUID}))

    def test_confirm_accepts_ieee_entity_inventory_when_device_id_missing(self):
        rig = self.drifted_rig(map_reg=None)

        def registry(_entity):
            return None

        p._confirm_hardware(registry, rig.devices)

    def test_confirm_rejects_split_entity_device_ids(self):
        rig = self.drifted_rig()

        def registry(entity):
            if entity == p.FLOOR_PUMP:
                return self.LIVE_REG
            if entity == p.FIRE_PUMP:
                return "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
            return p.REGISTRY

        with self.assertRaises(p.LocalSafetyStop) as ctx:
            p._confirm_hardware(registry, rig.devices)
        self.assertEqual(str(ctx.exception), "pump_registry_drift")

    def test_confirm_rejects_foreign_device_without_ieee_entities(self):
        rig = self.drifted_rig(map_reg="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                               include_entities=False)
        with self.assertRaises(p.LocalSafetyStop) as ctx:
            p._confirm_hardware(rig.registry, rig.devices)
        self.assertEqual(str(ctx.exception), "pump_registry_drift")

    def test_diagnose_0828_enable_arms_despite_registry_refresh(self):
        """Cloud #91 enable failed pump_registry_drift on 0.1.224; 225 arms."""
        rig = self.drifted_rig(room=21.9)
        result = p.enable(
            identity={"device_uuid": p.UUID},
            payload=self.enable_payload(),
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )
        self.assertEqual(result["status"], "armed")
        self.assertEqual(rig.writes, [])
        self.assertTrue(p.is_armed({"device_uuid": p.UUID}))

    def test_diagnose_0828_program_auto_arms_and_floor_offs(self):
        """08:28 UTC: room 21.9 / 21.5±0.2 / _5 on / fire cold → _5 OFF.

        Silent or offline floor must not block R87 room hysteresis OFF —
        decide_floor_pump already offs on proven idle without floor.
        """
        rig = self.drifted_rig(room=21.9)
        # Offline floor (unavailable): R87 must still OFF when house satisfied.
        def read(entity):
            if entity == p.FLOOR_SENSOR:
                return {
                    "state": "unavailable",
                    "last_reported": datetime.now(timezone.utc).isoformat(),
                }
            return rig.read(entity)

        result = p.update_program(
            identity={"device_uuid": p.UUID},
            payload=self.program_payload(),
            read=read, registry=rig.registry, devices=rig.devices,
        )
        self.assertEqual(result["action"], "local_armed_and_program_saved")
        self.assertTrue(result["auto_armed"])
        report = p.cycle(
            identity={"device_uuid": p.UUID},
            read=read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch,
        )
        self.assertFalse(report["decision"]["house_demand"])
        self.assertEqual(report["decision"]["house_reason"], "house_satisfied")
        self.assertFalse(report["decision"]["fire_demand"])
        self.assertFalse(report["decision"]["floor_pump"])
        self.assertEqual(
            report["decision"]["floor_reason"], "floor_idle_without_sensor",
        )
        self.assertIn((p.FLOOR_PUMP, False), rig.writes)
        self.assertNotIn((p.FIRE_PUMP, True), rig.writes)


def _confirm_hardware_0_1_225(registry, devices) -> None:
    """0.1.225 predicate, copied so the 16:11 layout is shown to still drift."""
    matches = [
        d for d in devices()
        if isinstance(d, dict) and str(d.get("ieee") or "").lower() == p.IEEE
    ]
    p.require(len(matches) == 1, "pump_ieee_not_unique")
    device = matches[0]
    sig = device.get("signature") or {}
    p.require(isinstance(sig, dict), "pump_signature_missing")
    p.require(
        str(sig.get("model") or device.get("model") or "") == "MINI-ZB2GS"
        and str(sig.get("manufacturer") or device.get("manufacturer") or "").upper()
        == "SONOFF",
        "pump_device_not_sonoff",
    )
    live_reg = str(device.get("device_reg_id") or "").strip() or None
    allowed = {p.REGISTRY}
    if live_reg:
        allowed.add(live_reg)
    left = registry(p.FLOOR_PUMP)
    right = registry(p.FIRE_PUMP)
    if left and right and left == right and left in allowed:
        return
    if left and right and left != right:
        raise p.LocalSafetyStop("pump_registry_drift")
    entity_ids = {
        str(item.get("entity_id") or "").strip()
        for item in (device.get("entities") or [])
        if isinstance(item, dict)
    }
    p.require(
        p.FLOOR_PUMP in entity_ids and p.FIRE_PUMP in entity_ids,
        "pump_registry_drift",
    )


def _ha_zha_node(*, ieee, device_reg_id, entity_ids, name):
    """Raw HA 2025.12 `zha/devices` row (helpers.ZHADeviceProxy.zha_device_info)."""
    return {
        "ieee": ieee,
        "nwk": 6699,
        "manufacturer": "SONOFF",
        "model": "MINI-ZB2GS",
        "name": name,
        "quirk_applied": True,
        "manufacturer_code": 4742,
        "power_source": "Mains",
        "lqi": 180,
        "rssi": -48,
        "last_seen": "2026-12-12T16:35:35",
        "available": True,
        "device_type": "Router",
        "active_coordinator": False,
        "signature": {
            "manufacturer": "SONOFF",
            "model": "MINI-ZB2GS",
            "endpoints": {
                "1": {
                    "profile_id": 260,
                    "device_type": "0x0100",
                    "input_clusters": [0, 3, 4, 5, 6],
                    "output_clusters": [],
                },
                "2": {
                    "profile_id": 260,
                    "device_type": "0x0100",
                    "input_clusters": [0, 3, 4, 5, 6],
                    "output_clusters": [],
                },
            },
        },
        "entities": [
            {"entity_id": entity_id, "name": name} for entity_id in entity_ids
        ],
        "neighbors": [],
        "routes": [],
        "endpoint_names": [{"name": "ON_OFF_LIGHT"}, {"name": "ON_OFF_LIGHT"}],
        "user_given_name": None,
        "device_reg_id": device_reg_id,
        "area_id": None,
    }


class PumpModuleNotMixerIeee226(unittest.TestCase):
    """16:11 UTC on Agent 0.1.225: pumps are not the mixer SONOFF.

    Diagnose 16:35 Prague-day: software 0.1.225, mixer still opening, so
    device_id(spinac_3)==device_id(spinac_4)==pinned REGISTRY. Enable and
    program created together at 16:11:01 UTC (Cloud queue_local_r87_program,
    fireplace 43/38) failed pump_registry_drift. 0.1.225 only searched IEEE
    08:fd:52:ff:fe:07:87:d9, whose entities are spinac_3/_4.
    """

    # Stand-in. The cloud diagnose does not print the pump node's IEEE.
    # Bind is by entity_id + device_reg_id, not by this address.
    PUMP_IEEE = "28:6d:97:ff:fe:11:22:33"
    PUMP_REG = "c0ffee01c0ffee01c0ffee01c0ffee01"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for path_name, attr in (
            (root / "cfg.json", "CONFIG_PATH"),
            (root / "status.json", "STATUS_PATH"),
            (root / "state.json", "STATE_PATH"),
        ):
            patcher = patch.object(p, attr, path_name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.house = house_cfg(constant_target_c=21.5, hysteresis_c=0.2)
        self.fire = fire_cfg(43.0, 38.0)

    def catalog(self):
        mixer = _ha_zha_node(
            ieee=p.IEEE,
            device_reg_id=p.REGISTRY,
            entity_ids=(
                "switch.sonoff_mini_zb2gs_spinac_3",
                "switch.sonoff_mini_zb2gs_spinac_4",
            ),
            name="SONOFF MINI-ZB2GS",
        )
        pumps = _ha_zha_node(
            ieee=self.PUMP_IEEE,
            device_reg_id=self.PUMP_REG,
            entity_ids=(p.FLOOR_PUMP, p.FIRE_PUMP),
            name="SONOFF MINI-ZB2GS",
        )
        return [mixer, pumps]

    def registry(self, entity):
        if entity in ("switch.sonoff_mini_zb2gs_spinac_3",
                      "switch.sonoff_mini_zb2gs_spinac_4"):
            return p.REGISTRY
        if entity in (p.FLOOR_PUMP, p.FIRE_PUMP):
            return self.PUMP_REG
        return None

    def enable_payload(self):
        return {
            "serial": p.SERIAL,
            "mode": "local_r87_ha_only_v1",
            "handoff": "vps_r87_stopped",
            "heating_allowed": True,
            "house": self.house,
            "fireplace": self.fire,
        }

    def program_payload(self):
        return {
            "serial": p.SERIAL,
            "mode": "local_r87_program_sync",
            "heating_allowed": True,
            "house": self.house,
            "fireplace": self.fire,
        }

    def test_0_1_225_still_raises_on_second_sonoff(self):
        with self.assertRaises(p.LocalSafetyStop) as ctx:
            _confirm_hardware_0_1_225(self.registry, self.catalog)
        self.assertEqual(str(ctx.exception), "pump_registry_drift")

    def test_0_1_226_confirm_accepts_pump_module(self):
        p._confirm_hardware(self.registry, self.catalog)

    def test_16_11_enable_program_then_fireplace_on(self):
        """Replay 16:11 payload + 17:35 telemetry through enable, program, cycle.

        Room 21.7 / target 21.5 / h 0.2 → house satisfied.
        Water 44.8 ≥ on 43 → fireplace pump _6 ON.
        Floor _5 stays ON: fire heat-dump OR, floor 30 °C < 45 °C.
        """
        rig = Rig(room=21.7, fire=44.8, floor=30.0, age=12)
        rig.states[p.FLOOR_PUMP] = "on"
        rig.states[p.FIRE_PUMP] = "off"
        armed = p.enable(
            identity={"device_uuid": p.UUID},
            payload=self.enable_payload(),
            read=rig.read, registry=self.registry, devices=self.catalog,
        )
        self.assertEqual(armed["status"], "armed")
        self.assertFalse(armed["actuation"])
        self.assertEqual(rig.writes, [])
        saved = p.update_program(
            identity={"device_uuid": p.UUID},
            payload=self.program_payload(),
            read=rig.read, registry=self.registry, devices=self.catalog,
        )
        self.assertEqual(saved["action"], "local_program_saved")
        self.assertEqual(saved["fireplace"], {"on_c": 43.0, "off_c": 38.0})
        report = p.cycle(
            identity={"device_uuid": p.UUID},
            read=rig.read, registry=self.registry, devices=self.catalog,
            switch=rig.switch,
        )
        decision = report["decision"]
        self.assertFalse(decision["house_demand"])
        self.assertEqual(decision["house_reason"], "house_satisfied")
        self.assertEqual(decision["room_c"], 21.7)
        self.assertEqual(decision["target_c"], 21.5)
        self.assertTrue(decision["fire_demand"])
        self.assertTrue(decision["fire_pump"])
        self.assertEqual(decision["fire_reason"], "fire_on_threshold")
        self.assertEqual(decision["fire_c"], 44.8)
        self.assertTrue(decision["floor_pump"])
        self.assertEqual(decision["floor_reason"], "floor_demand")
        self.assertIn((p.FIRE_PUMP, True), rig.writes)
        self.assertNotIn((p.FLOOR_PUMP, False), rig.writes)
        self.assertEqual(rig.states[p.FIRE_PUMP], "on")
        self.assertEqual(rig.states[p.FLOOR_PUMP], "on")

    def test_program_auto_arms_when_device_id_template_is_empty(self):
        """device_id() missing: ZHA entities on the pump node are enough."""
        def registry(_entity):
            return None

        rig = Rig(room=21.7, fire=44.8, floor=30.0)
        rig.states[p.FLOOR_PUMP] = "on"
        rig.states[p.FIRE_PUMP] = "off"
        result = p.update_program(
            identity={"device_uuid": p.UUID},
            payload=self.program_payload(),
            read=rig.read, registry=registry, devices=self.catalog,
        )
        self.assertTrue(result["auto_armed"])
        self.assertTrue(p.is_armed({"device_uuid": p.UUID}))

    def test_wrong_model_on_pump_node_still_drifts(self):
        nodes = self.catalog()
        nodes[1]["model"] = "ZBMINIR2"
        nodes[1]["signature"]["model"] = "ZBMINIR2"
        with self.assertRaises(p.LocalSafetyStop) as ctx:
            p._confirm_hardware(self.registry, lambda: nodes)
        self.assertEqual(str(ctx.exception), "pump_registry_drift")

    def test_two_sonoffs_listing_both_pumps_not_unique(self):
        extra = _ha_zha_node(
            ieee="aa:bb:cc:dd:ee:ff:00:11",
            device_reg_id="dddddddddddddddddddddddddddddddd",
            entity_ids=(p.FLOOR_PUMP, p.FIRE_PUMP),
            name="SONOFF MINI-ZB2GS",
        )
        nodes = self.catalog() + [extra]
        with self.assertRaises(p.LocalSafetyStop) as ctx:
            p._confirm_hardware(self.registry, lambda: nodes)
        self.assertEqual(str(ctx.exception), "pump_ieee_not_unique")


if __name__ == "__main__":
    unittest.main()
