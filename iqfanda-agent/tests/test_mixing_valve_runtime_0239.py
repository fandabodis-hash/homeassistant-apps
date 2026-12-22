"""0.1.239: universal mixing valve runtime — 00013 facade + other units."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mixing_valve_runtime as rt
import three_point_mixing_valve as tp


UUID_00013 = "014a0d23-d440-4131-abb4-28a860595043"
UUID_OTHER = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


class MixingValveRuntimeTests(unittest.TestCase):
    def test_resolve_00013_uses_facade(self):
        valve = rt.resolve_valve(identity={"device_uuid": UUID_00013})
        self.assertIsNotNone(valve)
        self.assertEqual(valve.profile.device_uuid, UUID_00013)
        self.assertEqual(valve.profile.serial, "F800711-TNG-00013")

    def test_resolve_other_without_instance_is_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "instance.json"
            with mock.patch.object(rt, "INSTANCE_PATH", path):
                valve = rt.resolve_valve(
                    identity={"device_uuid": UUID_OTHER, "serial_number": "F800711-TNG-00018"}
                )
                self.assertIsNone(valve)

    def test_save_and_resolve_other_unit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "instance.json"
            with mock.patch.object(rt, "INSTANCE_PATH", path):
                with mock.patch.object(
                    rt,
                    "_paths_for_serial",
                    return_value=tp.MixingValvePaths(
                        config=Path(tmp) / "cfg.json",
                        status=Path(tmp) / "st.json",
                        last_pulse=Path(tmp) / "lp.json",
                        position=Path(tmp) / "pos.json",
                        calibration=Path(tmp) / "cal.json",
                    ),
                ):
                    ieee = "08:fd:52:ff:fe:07:87:d9"
                    payload = {
                        "serial": "F800711-TNG-00018",
                        "device_uuid": UUID_OTHER,
                        "stroke_seconds": 120,
                        "calibration_seconds": 150,
                        "max_supply_c": 48,
                        "target_c": 33,
                        "bindings": {
                            "servo_open": {"entity_id": "switch.open", "ieee": ieee},
                            "servo_close": {"entity_id": "switch.close", "ieee": ieee},
                            "supply_temperature": {"entity_id": "sensor.floor", "ieee": None},
                            "circuit_pump": {"entity_id": "switch.pump", "ieee": ieee},
                        },
                    }
                    saved = rt.save_instance_from_enable(
                        payload,
                        {"device_uuid": UUID_OTHER, "serial_number": "F800711-TNG-00018"},
                    )
                    self.assertTrue(saved["enabled"])
                    self.assertTrue(path.is_file())
                    valve = rt.resolve_valve(
                        identity={
                            "device_uuid": UUID_OTHER,
                            "serial_number": "F800711-TNG-00018",
                        }
                    )
                    self.assertIsNotNone(valve)
                    self.assertEqual(valve.profile.open_entity, "switch.open")
                    self.assertEqual(valve.profile.max_supply_c, 48.0)

    def test_decide_offline_replay_parity(self):
        """Cloud offline: decision still opens below band (0.1.238 law)."""
        d = tp.decide_three_point(
            supply_c=28.0,
            target_c=35.0,
            position_percent=40.0,
            pump_on=True,
        )
        self.assertEqual(d["action"], "open")
        d2 = tp.decide_three_point(
            supply_c=34.0,
            target_c=35.0,
            position_percent=80.0,
            pump_on=True,
        )
        self.assertEqual(d2["action"], "open")
        d3 = tp.decide_three_point(
            supply_c=34.0,
            target_c=35.0,
            position_percent=80.0,
            pump_on=True,
            target_reached=True,
        )
        self.assertEqual(d3["action"], "hold")


if __name__ == "__main__":
    unittest.main()
