"""0.1.235: R87 manual override — cloud can drive _5 while armed, then resume."""
from __future__ import annotations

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
        "constant_target_c": 23.0,
        "comfort_target_c": 23.0,
        "setback_target_c": 18.0,
        "hysteresis_c": 0.2,
        "weekly_schedule": week_all_comfort(),
    }
    base.update(kw)
    return base


def fire_cfg():
    return {"on_c": 44.0, "off_c": 39.0}


class Rig:
    def __init__(self, room=20.2, fire=22.3, floor=21.3, age=30, pump="off"):
        self.reported = datetime.now(timezone.utc) - timedelta(seconds=age)
        self.values = {
            p.ROOM_SENSOR: room,
            p.FIRE_SENSOR: fire,
            p.FLOOR_SENSOR: floor,
        }
        self.states = {p.FLOOR_PUMP: pump, p.FIRE_PUMP: "off"}
        self.writes = []

    def read(self, e):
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


class ManualOverrideReplay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for name in ("CONFIG_PATH", "STATUS_PATH", "STATE_PATH", "OVERRIDE_PATH"):
            patcher = patch.object(p, name, root / (name.lower() + ".json"))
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

    def test_enter_releases_cloud_refuse_keeps_armed(self):
        rig = Rig()
        identity = self.arm(rig)
        self.assertTrue(p.owns_outputs(identity))
        out = p.enter_manual_override(
            identity=identity,
            payload={
                "serial": p.SERIAL,
                "mode": p.MANUAL_OVERRIDE_MODE,
                "confirm": True,
                "timeout_s": 600,
                "actor": "fanda@test",
                "note": "remote heat",
            },
        )
        self.assertEqual(out["status"], "manual_override_active")
        self.assertTrue(out["r87_armed"])
        self.assertFalse(out["cloud_commands_refused"])
        self.assertTrue(p.is_armed(identity))
        self.assertFalse(p.owns_outputs(identity))
        self.assertTrue(p.manual_override_active(identity))

    def test_confirm_required(self):
        rig = Rig()
        identity = self.arm(rig)
        with self.assertRaisesRegex(p.LocalSafetyStop, "override_confirm_required"):
            p.enter_manual_override(
                identity=identity,
                payload={
                    "serial": p.SERIAL,
                    "mode": p.MANUAL_OVERRIDE_MODE,
                    "confirm": False,
                    "timeout_s": 600,
                },
            )

    def test_cycle_during_override_does_not_apply_house_demand(self):
        rig = Rig(room=20.2, pump="off")
        identity = self.arm(rig)
        p.enter_manual_override(
            identity=identity,
            payload={
                "serial": p.SERIAL,
                "mode": p.MANUAL_OVERRIDE_MODE,
                "confirm": True,
                "timeout_s": 900,
                "actor": "fanda",
            },
        )
        # Simulate cloud ON during override.
        rig.states[p.FLOOR_PUMP] = "on"
        out = p.cycle(
            identity=identity,
            read=rig.read,
            registry=rig.registry,
            devices=rig.devices,
            switch=rig.switch,
            now_local=datetime(2026, 12, 13, 13, 0, tzinfo=PRAGUE),
        )
        self.assertEqual(out["action"], "manual_override")
        # No R87 ON write — pump already on from cloud.
        self.assertEqual(rig.writes, [])
        self.assertEqual(out["floor_relay"], "on")

    def test_overheat_still_forces_off_during_override(self):
        rig = Rig(room=20.2, floor=48.5, pump="on")
        identity = self.arm(rig)
        p.enter_manual_override(
            identity=identity,
            payload={
                "serial": p.SERIAL,
                "mode": p.MANUAL_OVERRIDE_MODE,
                "confirm": True,
                "timeout_s": 900,
                "actor": "fanda",
            },
        )
        p._save_state(
            floor_overheat_latched=False,
            floor_hot_since=(datetime.now(timezone.utc) - timedelta(seconds=61)).isoformat(),
            floor_pump_on=True,
            fire_pump_on=False,
        )
        out = p.cycle(
            identity=identity,
            read=rig.read,
            registry=rig.registry,
            devices=rig.devices,
            switch=rig.switch,
        )
        self.assertTrue(out["floor_overheat_latched"])
        self.assertIn((p.FLOOR_PUMP, False), rig.writes)

    def test_timeout_resumes_owns_outputs(self):
        rig = Rig()
        identity = self.arm(rig)
        p.enter_manual_override(
            identity=identity,
            payload={
                "serial": p.SERIAL,
                "mode": p.MANUAL_OVERRIDE_MODE,
                "confirm": True,
                "timeout_s": 60,
                "actor": "fanda",
            },
        )
        blob = p._load(p.OVERRIDE_PATH)
        blob["expires_utc"] = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        p._atomic(p.OVERRIDE_PATH, blob)
        self.assertFalse(p.manual_override_active(identity))
        self.assertTrue(p.owns_outputs(identity))
        self.assertTrue(p.is_armed(identity))

    def test_exit_and_audit_switch(self):
        rig = Rig()
        identity = self.arm(rig)
        p.enter_manual_override(
            identity=identity,
            payload={
                "serial": p.SERIAL,
                "mode": p.MANUAL_OVERRIDE_MODE,
                "confirm": True,
                "timeout_s": 300,
                "actor": "fanda",
            },
        )
        p.record_manual_switch_audit(
            identity=identity,
            entity_id=p.FLOOR_PUMP,
            desired_on=True,
            actor="portal_manual_override",
        )
        audit = p._load(p.OVERRIDE_PATH).get("audit") or []
        self.assertTrue(any(a.get("action") == "switch_set" for a in audit))
        out = p.exit_manual_override(
            identity=identity,
            payload={
                "serial": p.SERIAL,
                "mode": p.MANUAL_OVERRIDE_MODE,
                "actor": "fanda",
            },
        )
        self.assertEqual(out["status"], "manual_override_exited")
        self.assertTrue(p.owns_outputs(identity))

    def test_disarm_still_clears_override(self):
        rig = Rig()
        identity = self.arm(rig)
        p.enter_manual_override(
            identity=identity,
            payload={
                "serial": p.SERIAL,
                "mode": p.MANUAL_OVERRIDE_MODE,
                "confirm": True,
                "timeout_s": 300,
                "actor": "fanda",
            },
        )
        p.disarm(
            identity=identity,
            payload={
                "serial": p.SERIAL,
                "mode": "local_r87_disarm_v1",
                "handoff": "cloud_emergency_manual",
            },
        )
        self.assertFalse(p.is_armed(identity))
        self.assertFalse(p.OVERRIDE_PATH.exists())


if __name__ == "__main__":
    unittest.main()
