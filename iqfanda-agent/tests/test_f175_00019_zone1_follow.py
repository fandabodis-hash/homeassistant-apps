"""00019 zone 1 follows the radiator pump. Fake HA + fake Modbus only.

Replays live 2026-12-20 21:34 Europe/Prague armed state: kitchen 20.4 °C,
comfort 21.5, pump ON. Uses the existing F169 FC06 holding 0 bit 1 path
and OFF guards. Never opens a serial port.
"""
from __future__ import annotations

import copy
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import f171_midea_00019_thermostat as f171
from communication import midea_00019_power as f169
from test_f171_midea_00019_thermostat import HA, zone1_ok

NOW = datetime(2026, 12, 20, 20, 34, 10, tzinfo=timezone.utc)
IDENT = {"device_uuid": f171.UUID, "site_id": f171.SITE, "serial_number": f171.SERIAL}
PUMP_REG = "e48f96b94381a01a52f42fb85bb56706"
KITCHEN_REG = "669280e2d1876704094c26696fb19cf3"
COMMISSION = "3c8fa845a5a14b788e165ed24ffa380e"
C = {
    "schema": 1,
    "phase": "shadow",
    "commission_id": COMMISSION,
    "revision": 32,
    "mode": "comfort",
    "comfort_c": 21.5,
    "frost_c": 5.0,
    "pump_reg": PUMP_REG,
    "room_reg": KITCHEN_REG,
    "module_id": f171.MODULE,
    "regulation_sensor": "kitchen",
    "hysteresis_c": 0.5,
    "automation_enabled": True,
}


def cloud(c=C):
    return {
        "device_uuid": f171.UUID,
        "settings": {f171.KEY: copy.deepcopy(c)},
        "module_runtime_configurations": [
            {
                "module_key": "individual_project",
                "module_type": "custom_project",
                "module_id": f171.MODULE,
                "configuration": {
                    "schema_entity_bindings_v1": {
                        "midea19-radiator-pump-switch": {
                            "entity_id": f171.PUMP,
                            "transport": "zigbee",
                        },
                        "midea19-room-temperature": {
                            "entity_id": f171.KITCHEN,
                            "device_id": f171.KITCHEN_IEEE,
                            "source_device_uuid": f171.UUID,
                            "capability": "temperature",
                            "transport": "zigbee",
                        },
                    }
                },
            }
        ],
    }


class LiveHA(HA):
    def __init__(self):
        super().__init__()
        self.on = True
        self.kitchen = 20.4
        self.hallway = 10.7
        self.now = NOW
        self.order = []

    def get_zha_devices(self):
        devices = super().get_zha_devices()
        for device in devices:
            if device.get("ieee") == f171.PUMP_IEEE:
                device["device_reg_id"] = PUMP_REG
            elif device.get("ieee") == f171.KITCHEN_IEEE:
                device["device_reg_id"] = KITCHEN_REG
        return devices

    def get_entity_registry_entries(self):
        return [
            {"entity_id": e, "device_id": r, "platform": "zha", "disabled_by": None}
            for e, r in ((f171.PUMP, PUMP_REG), (f171.ROOM, "b" * 32), (f171.KITCHEN, KITCHEN_REG))
        ]

    def get_entity_state(self, entity):
        state = super().get_entity_state(entity)
        if entity in (f171.KITCHEN, f171.ROOM) and isinstance(state, dict):
            state["last_reported"] = (self.now - timedelta(seconds=1)).isoformat()
        return state

    def call_binary_power_output_service(self, *, entity_id, desired_on):
        self.order.append(("pump", desired_on))
        super().call_binary_power_output_service(entity_id=entity_id, desired_on=desired_on)


class Response:
    def __init__(self, regs, fc=3, address=0, error=False):
        self.registers = regs
        self.function_code = fc
        self.address = address
        self.error = error

    def isError(self):
        return self.error


class Fake:
    def __init__(self, word=0, mode=3, prot=0, loads=0, temps=(37, 35)):
        self.word = word
        self.mode = mode
        self.prot = prot
        self.loads = loads
        self.temps = temps
        self.writes = []
        self.closed = False
        self.order = None

    def connect(self):
        return True

    def close(self):
        self.closed = True

    def read_holding_registers(self, *, address, count, device_id):
        assert device_id == 1
        return Response({0: [self.word, self.mode], 128: [self.prot, self.loads], 104: list(self.temps)}[address])

    def write_register(self, *, address, value, device_id):
        assert device_id == 1 and address == 0
        self.writes.append((address, value))
        if self.order is not None:
            self.order.append(("zone1", value == 2))
        self.word = value
        return Response([value], fc=6)


class Zone1Follow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "f171.json"
        self.journal = Path(self.tmp.name) / "f169.json"
        self.lock = threading.Lock()
        self.clock = NOW
        self.patcher = patch.object(f169, "now", lambda: self.clock)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.ha = LiveHA()
        self.cfg = copy.deepcopy(C)
        self.modbus = Fake(word=0)
        self.modbus.order = self.ha.order
        self._seed_commissioned()

    def _seed_commissioned(self):
        f169.save_state(
            {
                "profile": f169.PROFILE,
                "off_verified": True,
                "on_verified": True,
                "last_attempt": {
                    "id": "11111111-1111-4111-8111-111111111111",
                    "at": (NOW - timedelta(seconds=120)).isoformat(),
                    "desired_on": True,
                    "phase": "confirmed",
                },
            },
            self.journal,
        )

    def follow(self, identity, desired_on):
        return f169.follow_local_zone1(
            identity,
            desired_on,
            path=self.journal,
            client_factory=lambda **k: self.modbus,
            identity_check=lambda i: f169.exact(i),
            port_check=lambda i: True,
            lock_factory=lambda p: self.lock,
            sleep=lambda t: None,
        )

    def cycle(self, now=None):
        return f171.cycle(
            IDENT,
            cloud(self.cfg),
            self.ha,
            now=now or self.ha.now,
            state_path=self.state,
            wait=lambda _: None,
            zone1_follow=self.follow,
        )

    def arm(self):
        self.assertTrue(self.cycle()["shadow_ready"])
        self.cfg["phase"] = "armed"
        return self.cycle()

    def test_live_armed_pump_on_turns_zone1_on_without_pump_write(self):
        # Inventory 21:34: armed, pump already ON, kitchen 20.4 < 21.25.
        s = self.arm()
        self.assertTrue(s["desired_on"], s)
        self.assertEqual(s["reason"], "thermostat_active")
        self.assertEqual(self.ha.calls, [])
        self.assertEqual(self.modbus.writes, [(0, 2)])
        self.assertEqual(self.modbus.word, 2)
        self.assertTrue(s["zone1_follow"]["ok"])

    def test_on_order_zone1_then_pump(self):
        self.ha.on = False
        self.ha.kitchen = 20.4
        s = self.arm()
        self.assertTrue(s["desired_on"])
        self.assertEqual(self.ha.order, [("zone1", True), ("pump", True)])
        self.assertEqual(self.modbus.writes, [(0, 2)])
        self.assertEqual(self.ha.calls, [True])

    def test_off_order_pump_then_zone1(self):
        self.arm()
        self.modbus.writes.clear()
        self.ha.order.clear()
        self.ha.kitchen = 21.8  # off_at = 21.5 + 0.25
        later = NOW + timedelta(seconds=f171.MIN_ON_SECONDS)
        self.ha.now = later
        self.clock = later
        s = self.cycle(now=later)
        self.assertFalse(s["desired_on"], s)
        self.assertEqual(self.ha.order, [("pump", False), ("zone1", False)])
        self.assertEqual(self.modbus.writes, [(0, 0)])
        self.assertEqual(self.ha.calls, [False])
        self.assertEqual(s["reason"], "thermostat_active")

    def test_off_guard_never_forces_zone1(self):
        self.arm()
        self.modbus.writes.clear()
        self.ha.order.clear()
        self.modbus.prot = 2  # defrost bit, same as test_f169_agent.test_defrost_and_cold
        self.ha.kitchen = 21.8
        later = NOW + timedelta(seconds=f171.MIN_ON_SECONDS)
        self.ha.now = later
        self.clock = later
        s = self.cycle(now=later)
        self.assertFalse(s["relay_on"])
        self.assertEqual(self.ha.calls, [False])
        self.assertEqual(self.modbus.writes, [])
        self.assertEqual(self.modbus.word, 2)
        self.assertEqual(s["reason"], "zone1_off_pending")
        self.assertEqual(s["zone1_follow"]["reason"], "PROTECTION_ACTIVE_OR_UNKNOWN")
        # Guard clears later: retry OFF, still no force path.
        self.modbus.prot = 0
        retry = later + timedelta(seconds=f169.COOLDOWN)
        self.ha.now = retry
        self.clock = retry
        s = self.cycle(now=retry)
        self.assertEqual(self.modbus.writes, [(0, 0)])
        self.assertEqual(s["reason"], "thermostat_active")

    def test_cold_water_guard_blocks_off(self):
        self.arm()
        self.modbus.writes.clear()
        self.modbus.temps = (9, 35)
        self.ha.kitchen = 21.8
        later = NOW + timedelta(seconds=f171.MIN_ON_SECONDS)
        self.ha.now = later
        self.clock = later
        s = self.cycle(now=later)
        self.assertEqual(self.ha.calls, [False])
        self.assertEqual(self.modbus.writes, [])
        self.assertEqual(s["zone1_follow"]["reason"], "WATER_TEMPERATURE_GUARD")

    def test_zone1_on_failure_does_not_start_pump(self):
        self.ha.on = False
        self.modbus.mode = 2
        s = self.arm()
        self.assertEqual(self.ha.calls, [])
        self.assertFalse(self.ha.on)
        self.assertEqual(s["reason"], "zone1_on_pending")
        self.assertEqual(self.modbus.writes, [])

    def test_shadow_and_disarm_do_not_follow_zone1(self):
        s = self.cycle()
        self.assertEqual(s["status"], "shadow")
        self.assertEqual(self.modbus.writes, [])
        self.cfg["phase"] = "armed"
        armed = self.cycle()
        self.assertEqual(armed["reason"], "thermostat_active")
        self.modbus.writes.clear()
        self.cfg["phase"] = "disarmed"
        s = self.cycle()
        self.assertEqual(s["reason"], "explicit_disarm_no_write")
        self.assertEqual(self.modbus.writes, [])

    def test_foreign_identity_never_follows(self):
        other = {"device_uuid": "28fb44c3-4f8d-4ea4-90ab-f7e6a3b509fc", "site_id": f171.SITE, "serial_number": "F800711-TNG-00012"}
        self.assertIsNone(f171.cycle(other, cloud(self.cfg), self.ha, now=NOW, state_path=self.state, zone1_follow=self.follow))
        rejected = f169.follow_local_zone1(
            other, True, path=self.journal, client_factory=lambda **k: self.modbus,
            identity_check=lambda i: True, port_check=lambda i: True,
            lock_factory=lambda p: self.lock, sleep=lambda t: None,
        )
        self.assertEqual(rejected["reason"], "IDENTITY_MISMATCH")
        self.assertEqual(self.modbus.writes, [])

    def test_not_commissioned_refuses_follow_write(self):
        f169.save_state(f169.empty(), self.journal)
        result = self.follow(IDENT, True)
        self.assertEqual(result["reason"], "NOT_COMMISSIONED")
        self.assertFalse(result["ok"])
        self.assertEqual(self.modbus.writes, [])

    def test_follow_uses_fc06_holding_zero_only(self):
        self.follow(IDENT, True)
        self.assertEqual(self.modbus.writes, [(0, 2)])
        self.clock += timedelta(seconds=31)
        self.follow(IDENT, False)
        self.assertEqual(self.modbus.writes, [(0, 2), (0, 0)])

    def test_supported_versions_include_0245_not_invented_register(self):
        self.assertIn("0.1.245", f169.SUPPORTED_VERSIONS)
        self.assertIn("0.1.244", f169.SUPPORTED_VERSIONS)
        src = Path(f169.__file__).read_text(encoding="utf-8")
        self.assertIn("write_register(address=0, value=desired, device_id=1)", src)
        self.assertNotIn("address=1, value=", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
