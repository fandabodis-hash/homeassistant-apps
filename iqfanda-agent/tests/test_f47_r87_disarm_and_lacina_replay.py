"""0.1.234: R87/mixer disarm + Lacina 00013 short-cycle replay."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import f47_local_mixer_00013 as mixer
import f47_local_pumps_00013 as p

PRAGUE = ZoneInfo("Europe/Prague")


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
    def __init__(self, room=22.0, fire=30.0, floor=28.0, age=3):
        self.reported = datetime.now(timezone.utc) - timedelta(seconds=age)
        self.values = {
            p.ROOM_SENSOR: room,
            p.FIRE_SENSOR: fire,
            p.FLOOR_SENSOR: floor,
        }
        self.states = {p.FLOOR_PUMP: "on", p.FIRE_PUMP: "off"}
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


class DisarmTests(unittest.TestCase):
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

    def _arm(self):
        rig = Rig()
        p.update_program(
            identity={"device_uuid": p.UUID},
            payload={
                "serial": p.SERIAL,
                "mode": "local_r87_program_sync",
                "heating_allowed": True,
                "house": house_cfg(),
                "fireplace": fire_cfg(),
            },
            read=rig.read,
            registry=rig.registry,
            devices=rig.devices,
        )
        self.assertTrue(p.is_armed({"device_uuid": p.UUID}))
        self.assertTrue(p.owns_outputs({"device_uuid": p.UUID}))

    def test_disarm_clears_ownership(self):
        self._arm()
        result = p.disarm(
            identity={"device_uuid": p.UUID},
            payload={
                "serial": p.SERIAL,
                "mode": "local_r87_disarm_v1",
                "handoff": "cloud_emergency_manual",
            },
        )
        self.assertEqual(result["status"], "disarmed")
        self.assertFalse(p.is_armed({"device_uuid": p.UUID}))
        self.assertFalse(p.owns_outputs({"device_uuid": p.UUID}))
        self.assertFalse(p.CONFIG_PATH.exists())

    def test_disarm_idempotent(self):
        result = p.disarm(
            identity={"device_uuid": p.UUID},
            payload={
                "serial": p.SERIAL,
                "mode": "local_r87_disarm_v1",
                "handoff": "cloud_emergency_manual",
            },
        )
        self.assertEqual(result["status"], "already_disarmed")
        self.assertFalse(p.owns_outputs({"device_uuid": p.UUID}))


class MixerDisarmTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for attr, name in (
            ("CONFIG_PATH", "m_cfg.json"),
            ("STATUS_PATH", "m_status.json"),
            ("LAST_PULSE_PATH", "m_pulse.json"),
            ("POSITION_PATH", "m_pos.json"),
            ("CALIBRATION_PATH", "m_cal.json"),
        ):
            patcher = patch.object(mixer, attr, root / name)
            patcher.start()
            self.addCleanup(patcher.stop)
        mixer.CONFIG_PATH.write_text("{}", encoding="utf-8")

    def test_mixer_disarm_removes_config(self):
        result = mixer.disarm(
            identity={"device_uuid": mixer.UUID},
            payload={
                "serial": mixer.SERIAL,
                "mode": "local_mixer_disarm_v1",
                "handoff": "cloud_emergency_manual",
            },
        )
        self.assertEqual(result["status"], "disarmed")
        self.assertFalse(mixer.CONFIG_PATH.exists())
        self.assertTrue(mixer.STATUS_PATH.exists())


class LacinaShortCycleReplay(unittest.TestCase):
    """Replay Fanda 00013@0.1.229 hunt: AKU~46 / valve 45 / room under target."""

    def test_single_48c_sample_does_not_latch(self):
        now = datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc)
        latched, since, reason = p.resolve_floor_overheat(
            floor_c=48.0,
            sensor_ok=True,
            floor_hot_limit_c=45.0,
            previous_latched=False,
            hot_since=None,
            now=now,
        )
        self.assertFalse(latched)
        self.assertEqual(reason, "floor_hot_confirming")
        self.assertIsNotNone(since)

    def test_60s_at_48_latches_and_46_5_releases(self):
        start = datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc)
        latched, since, reason = p.resolve_floor_overheat(
            floor_c=48.2,
            sensor_ok=True,
            floor_hot_limit_c=45.0,
            previous_latched=False,
            hot_since=start,
            now=start + timedelta(seconds=60),
        )
        self.assertTrue(latched)
        self.assertEqual(reason, "floor_hot_sustained")
        released, _, r2 = p.resolve_floor_overheat(
            floor_c=46.5,
            sensor_ok=True,
            floor_hot_limit_c=45.0,
            previous_latched=True,
            hot_since=since,
            now=start + timedelta(seconds=90),
        )
        self.assertFalse(released)
        self.assertEqual(r2, "floor_overheat_released")

    def test_lacina_aku46_room_demand_keeps_pump_on(self):
        house = house_cfg()
        fire = fire_cfg()
        latched = False
        hot_since = None
        now = datetime(2026, 12, 12, 19, 17, tzinfo=timezone.utc)
        pump_offs = 0
        for i, supply in enumerate([46.0, 47.0, 48.0, 47.5, 46.2, 45.8] * 3):
            tick = now + timedelta(seconds=12 * i)
            decision = p.decide_r87(
                room_c=22.0,
                room_ok=True,
                fire_c=44.0,
                fire_ok=True,
                floor_c=supply,
                floor_ok=True,
                house=house,
                fireplace=fire,
                heating_allowed=True,
                floor_hot_limit_c=45.0,
                previous_house_demand=True,
                previous_fire_on=False,
                previous_overheat_latched=latched,
                floor_hot_since=hot_since,
                now_utc=tick,
                now_local=tick.astimezone(PRAGUE),
            )
            latched = bool(decision["floor_overheat_latched"])
            hot_since = decision.get("floor_hot_since")
            if not decision["floor_pump"]:
                pump_offs += 1
        self.assertEqual(pump_offs, 0, "00013 AKU~46 replay must not short-cycle _5")


class SupervisorOtaWithoutEntity(unittest.TestCase):
    def setUp(self):
        import importlib.util
        import sys

        root = Path(__file__).resolve().parents[1]
        path = root / "rootfs" / "app" / "agent_updater.py"
        spec = importlib.util.spec_from_file_location(
            "agent_updater_disarm_ota_test", path
        )
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        self.updater = module
        self._version = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", delete=False
        )
        self._version.write("0.1.229\n")
        self._version.flush()
        self.updater.VERSION_PATH = Path(self._version.name)

    def tearDown(self):
        Path(self._version.name).unlink(missing_ok=True)

    def test_missing_entity_does_not_fall_back_to_supervisor_self(self):
        self.updater.UPDATE_ENTITY_WAIT_SECONDS = 3
        calls = {"store": 0, "update": 0}
        clock = {"t": 0.0}

        def supervisor_request(**kwargs):
            path = kwargs["path"]
            if path == "/store/reload":
                calls["store"] += 1
                return {"result": "ok", "data": {}}
            if str(path).endswith("/update"):
                calls["update"] += 1
                raise AssertionError(path)
            raise AssertionError(path)

        def home_assistant_request(**kwargs):
            if kwargs["method"] == "GET" and kwargs["path"] == "/states":
                return []  # no update.* entity
            raise AssertionError(kwargs)

        with patch.object(self.updater, "supervisor_request", side_effect=supervisor_request), \
             patch.object(self.updater, "home_assistant_request", side_effect=home_assistant_request), \
             patch.object(self.updater, "_supervisor_token", return_value="token"), \
             patch.object(self.updater.time, "monotonic", side_effect=lambda: clock["t"]), \
             patch.object(self.updater.time, "sleep", side_effect=lambda seconds: clock.__setitem__("t", clock["t"] + float(seconds))):
            with self.assertRaises(self.updater.AgentUpdateError) as ctx:
                self.updater.validate_update_target("0.1.234")

        self.assertGreaterEqual(calls["store"], 1)
        self.assertEqual(calls["update"], 0)
        self.assertIn("nebyla nalezena", str(ctx.exception))
        self.assertIn("Core update entitu", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
