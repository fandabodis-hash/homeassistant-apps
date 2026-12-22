"""0.1.247: heat-pump install persists Zigbee or Modbus RTU valve bindings.

A configured instance still follows the 0.1.246 law. A box without an
instance stays idle. 00013 keeps the historic Sonoff hardware check.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mixing_valve_runtime as rt
import three_point_mixing_valve as tp


UUID_OTHER = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
UUID_00019 = "648d4229-7c17-400f-bbed-ffe5ab04b844"


def _bindings(prefix: str) -> dict:
    return {
        "servo_open": {"entity_id": f"switch.{prefix}_open", "ieee": None},
        "servo_close": {"entity_id": f"switch.{prefix}_close", "ieee": None},
        "circuit_pump": {"entity_id": f"switch.{prefix}_pump", "ieee": None},
        "supply_temperature": {"entity_id": f"sensor.{prefix}_water", "ieee": None},
    }


class MixingValveInstallTests(unittest.TestCase):
    def _save(self, transport: str, prefix: str, tmp: str):
        path = Path(tmp) / "instance.json"
        paths = tp.MixingValvePaths(
            config=Path(tmp) / "cfg.json",
            status=Path(tmp) / "st.json",
            last_pulse=Path(tmp) / "lp.json",
            position=Path(tmp) / "pos.json",
            calibration=Path(tmp) / "cal.json",
        )
        payload = {
            "serial": "F800711-TNG-00021",
            "device_uuid": UUID_OTHER,
            "transport": transport,
            "stroke_seconds": 120,
            "calibration_seconds": 150,
            "max_supply_c": 48,
            "target_c": 35,
            "bindings": _bindings(prefix),
        }
        with mock.patch.object(rt, "INSTANCE_PATH", path):
            with mock.patch.object(rt, "_paths_for_serial", return_value=paths):
                saved = rt.save_instance_from_enable(
                    payload,
                    {"device_uuid": UUID_OTHER, "serial_number": "F800711-TNG-00021"},
                )
                valve = rt.resolve_valve(
                    identity={
                        "device_uuid": UUID_OTHER,
                        "serial_number": "F800711-TNG-00021",
                    }
                )
        return saved, valve, paths

    def test_zigbee_and_modbus_install_persist_four_roles(self):
        for transport, prefix in (("zigbee", "zb"), ("modbus_rtu", "rtu")):
            with self.subTest(transport=transport):
                with tempfile.TemporaryDirectory() as tmp:
                    saved, valve, _paths = self._save(transport, prefix, tmp)
                    self.assertTrue(saved["enabled"])
                    self.assertEqual(saved["transport"], transport)
                    self.assertIsNotNone(valve)
                    self.assertEqual(valve.profile.transport, transport)
                    self.assertEqual(valve.profile.pump_entity, f"switch.{prefix}_pump")
                    self.assertEqual(valve.profile.open_entity, f"switch.{prefix}_open")
                    self.assertEqual(valve.profile.close_entity, f"switch.{prefix}_close")
                    self.assertEqual(
                        valve.profile.supply_sensor, f"sensor.{prefix}_water"
                    )

    def test_install_arm_then_law_still_opens_until_setpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            _saved, valve, paths = self._save("modbus_rtu", "rtu", tmp)
            registry = lambda entity: "dev-" + entity
            devices = lambda: []
            armed = valve.arm_installed_instance(
                {"device_uuid": UUID_OTHER},
                registry=registry,
                devices=devices,
            )
            self.assertEqual(armed["status"], "armed")
            self.assertEqual(armed["law"], "0.1.246")
            self.assertTrue(paths.config.is_file())
            self.assertTrue(valve.is_armed({"device_uuid": UUID_OTHER}))
            opening = tp.decide_three_point(
                supply_c=28.0,
                target_c=35.0,
                position_percent=20.0,
                pump_on=True,
            )
            self.assertEqual(opening["action"], "open")
            reached = tp.decide_three_point(
                supply_c=34.5,
                target_c=35.0,
                position_percent=70.0,
                pump_on=True,
                target_reached=True,
            )
            self.assertEqual(reached["action"], "hold")
            pump_off = tp.decide_three_point(
                supply_c=30.0,
                target_c=35.0,
                position_percent=40.0,
                pump_on=False,
            )
            self.assertEqual(pump_off["action"], "hold")
            self.assertEqual(pump_off["state"], "closed_waiting_pump")

    def test_zigbee_install_arm_accepts_non_sonoff_entities(self):
        with tempfile.TemporaryDirectory() as tmp:
            _saved, valve, _paths = self._save("zigbee", "zb", tmp)
            armed = valve.arm_installed_instance(
                {"device_uuid": UUID_OTHER},
                registry=lambda entity: "ha-" + entity,
                devices=lambda: [],
            )
            self.assertEqual(armed["transport"], "zigbee")

    def test_missing_entity_blocks_arm(self):
        with tempfile.TemporaryDirectory() as tmp:
            _saved, valve, paths = self._save("zigbee", "zb", tmp)
            with self.assertRaises(tp.LocalSafetyStop):
                valve.arm_installed_instance(
                    {"device_uuid": UUID_OTHER},
                    registry=lambda _entity: None,
                    devices=lambda: [],
                )
            self.assertFalse(paths.config.exists())

    def test_unit_without_instance_stays_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing.json"
            with mock.patch.object(rt, "INSTANCE_PATH", path):
                valve = rt.resolve_valve(
                    identity={
                        "device_uuid": UUID_00019,
                        "serial_number": "F800711-TNG-00019",
                    }
                )
                self.assertIsNone(valve)

    def test_00013_still_requires_sonoff_hardware(self):
        from f47_local_mixer_00013 import _valve

        valve = _valve()
        self.assertTrue(valve._legacy_00013())
        with self.assertRaises(tp.LocalSafetyStop):
            valve._confirm_hardware(lambda _e: "other-registry", lambda: [])


if __name__ == "__main__":
    unittest.main()
