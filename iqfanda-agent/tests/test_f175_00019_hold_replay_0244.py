"""Realistic replay of live 00019 hold (inventory 2026-12-20 11:27 Europe/Prague).

Cloud F171 is already disarmed with kitchen room_reg; Agent journal still owns
the relay with hallway room_reg and hold owned_identity_changed. Agent 0.1.242
cannot leave that hold. 0.1.244 must release owns_relay with no pump write.
"""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import f171_midea_00019_thermostat as m
from test_f171_midea_00019_thermostat import zone1_ok

NOW = datetime(2026, 12, 20, 10, 26, 56, 764775, tzinfo=timezone.utc)
IDENT = {"device_uuid": m.UUID, "site_id": m.SITE, "serial_number": m.SERIAL}

# Live inventory inventura-00019-f171-pump-20261220-112719.json
PUMP_REG = "e48f96b94381a01a52f42fb85bb56706"
KITCHEN_REG = "669280e2d1876704094c26696fb19cf3"
HALLWAY_REG = "2c609e9ac20b81fa87f78648fe3b8c42"
COMMISSION = "380f20828bba483ba4f3c543b4042149"

CLOUD = {
    "schema": 1,
    "phase": "disarmed",
    "commission_id": COMMISSION,
    "revision": 29,
    "mode": "comfort",
    "comfort_c": 7.0,
    "frost_c": 5.0,
    "pump_reg": PUMP_REG,
    "room_reg": KITCHEN_REG,
    "module_id": m.MODULE,
    "regulation_sensor": "kitchen",
    "hysteresis_c": 0.5,
    "automation_enabled": False,
}

LOCAL = {
    "schema": 1,
    "device_uuid": m.UUID,
    "site_id": m.SITE,
    "serial_number": m.SERIAL,
    "updated_utc": NOW.isoformat(),
    "phase": "uncommissioned",
    "status": "hold",
    "reason": "owned_identity_changed",
    "revision": 25,
    "commission_id": COMMISSION,
    "regulation_sensor": "hallway",
    "owns_relay": True,
    "shadow_ready": False,
    "physical_control_active": False,
    "readback_verified": False,
    "locked": False,
    "relay_on": True,
    "room_reg": HALLWAY_REG,
    "pump_reg": PUMP_REG,
    "automation_enabled": True,
    "hysteresis_c": 0.5,
    "mode": "frost",
    "comfort_c": 15.0,
    "frost_c": 5.0,
}


def cloud_payload(settings):
    return {
        "device_uuid": m.UUID,
        "settings": {m.KEY: copy.deepcopy(settings)},
        "module_runtime_configurations": [
            {
                "module_key": "individual_project",
                "module_type": "custom_project",
                "module_id": m.MODULE,
                "configuration": {
                    "schema_entity_bindings_v1": {
                        "midea19-radiator-pump-switch": {
                            "entity_id": m.PUMP,
                            "transport": "zigbee",
                        },
                        "midea19-room-temperature": {
                            "entity_id": m.KITCHEN,
                            "device_id": m.KITCHEN_IEEE,
                            "source_device_uuid": m.UUID,
                            "capability": "temperature",
                            "transport": "zigbee",
                        },
                    }
                },
            }
        ],
    }


class LiveHA:
    """ZHA inventory matching the 00019 pump / kitchen / hallway pins."""

    def __init__(self):
        self.on = True
        self.calls = []
        self.now = NOW

    def get_zha_devices(self):
        return [
            {
                "ieee": m.PUMP_IEEE,
                "device_reg_id": PUMP_REG,
                "available": True,
                "manufacturer": "SONOFF",
                "model": "ZBMINIR2",
                "signature": {"endpoints": {"1": {"input_clusters": [6]}}},
            },
            {
                "ieee": m.ROOM_IEEE,
                "device_reg_id": HALLWAY_REG,
                "available": True,
                "manufacturer": "_TZE284_9ern5sfh",
                "model": "TS0601",
            },
            {
                "ieee": m.KITCHEN_IEEE,
                "device_reg_id": KITCHEN_REG,
                "available": True,
                "manufacturer": "eWeLink",
                "model": "SNZB-02P",
            },
        ]

    def get_entity_registry_entries(self):
        return [
            {"entity_id": e, "device_id": r, "platform": "zha", "disabled_by": None}
            for e, r in ((m.PUMP, PUMP_REG), (m.ROOM, HALLWAY_REG), (m.KITCHEN, KITCHEN_REG))
        ]

    def home_assistant_request(self, **k):
        return [{"entity_id": "automation.conflict", "state": "off"}]

    def get_entity_state(self, entity):
        if entity == m.PUMP:
            return {"entity_id": entity, "state": "on" if self.on else "off"}
        value = "22.4" if entity == m.KITCHEN else "11.3" if entity == m.ROOM else None
        if value is None:
            raise AssertionError(entity)
        stamp = (self.now - timedelta(seconds=1)).isoformat()
        return {
            "entity_id": entity,
            "state": value,
            "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"},
            "last_reported": stamp,
        }

    def call_binary_power_output_service(self, *, entity_id, desired_on):
        assert entity_id == m.PUMP
        self.calls.append(desired_on)
        self.on = desired_on


class Replay00019Hold(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "s.json"
        self.path.write_text(json.dumps(LOCAL), encoding="utf-8")
        self.ha = LiveHA()
        self._zone = patch.object(m, "follow_zone1", side_effect=zone1_ok)
        self._zone.start()
        self.addCleanup(self._zone.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def cycle(self, settings=None, now=None):
        return m.cycle(
            IDENT,
            cloud_payload(settings or CLOUD),
            self.ha,
            now=now or NOW,
            state_path=self.path,
            wait=lambda _: None,
        )

    def test_disarm_releases_live_00019_owned_identity_hold(self):
        released = self.cycle()
        self.assertEqual(released["status"], "disarmed", released)
        self.assertEqual(released["reason"], "explicit_disarm_no_write")
        self.assertFalse(released["owns_relay"])
        self.assertFalse(released["physical_control_active"])
        self.assertEqual(released["phase"], "disarmed")
        self.assertEqual(released["room_reg"], KITCHEN_REG)
        self.assertEqual(released["regulation_sensor"], "kitchen")
        self.assertEqual(released["revision"], 29)
        self.assertIs(released.get("automation_enabled"), False)
        # Disarm must not command the pump; live relay stays ON.
        self.assertEqual(self.ha.calls, [])
        self.assertTrue(self.ha.on)
        stored = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertFalse(stored["owns_relay"])
        self.assertEqual(stored["status"], "disarmed")

        again = self.cycle(now=NOW + timedelta(seconds=15))
        self.assertEqual(again["status"], "disarmed")
        self.assertFalse(again["owns_relay"])
        self.assertEqual(self.ha.calls, [])

    def test_armed_kitchen_identity_still_holds_without_disarm(self):
        armed = dict(CLOUD, phase="armed", automation_enabled=True)
        held = self.cycle(armed)
        self.assertEqual(held["status"], "hold")
        self.assertEqual(held["reason"], "owned_identity_changed")
        self.assertTrue(held["owns_relay"])
        self.assertEqual(self.ha.calls, [])
        self.assertTrue(self.ha.on)


if __name__ == "__main__":
    unittest.main(verbosity=2)
