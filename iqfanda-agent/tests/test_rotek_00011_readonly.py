"""00011 Rotek FC03 read-only probe. Replay uses framed ECU RTU answers."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "rootfs" / "app"
TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))
sys.path.insert(0, str(TESTS))

from communication.rotek_ecu_rtg3_readonly import (  # noqa: E402
    CONVERTER_PATH,
    DEVICE_UUID,
    SITE_ID,
    attach_capability,
    execute_generator_modbus_probe,
    identity_is_00011,
    probe_rotek_ecu_rtg3_readonly,
    validate_probe_input,
    RotekProbeError,
)
from communication.modbus_bus_lock import ziskej_zamek_modbus_sbernice  # noqa: E402
from rotek_ecu_rtu_replay import (  # noqa: E402
    RUNNING_REGISTERS,
    STANDBY_REGISTERS,
    replay_probe,
)


PATH = CONVERTER_PATH
COMM_ID = "34317115b22507bd4a5cb557"
BASE = {
    "read_only": True,
    "control_enabled": False,
    "probe_profile_id": "rotek_ecu_rtg3_modbus_rtu_readonly_v1",
    "communication_type": "rs485",
    "manufacturer": "rotek",
    "slave_id": 1,
    "baudrate": 9600,
    "communicator_id": COMM_ID,
    "communicator_serial_number": "A9T872DV",
    "preferred_path": PATH,
}
COMM = {
    "communicator_id": COMM_ID,
    "serial_number": "A9T872DV",
    "preferred_path": PATH,
    "manufacturer": "FTDI",
    "product": "FT232R USB UART",
    "vid": "0403",
    "pid": "6001",
    "status": "ready",
    "connected": True,
    "stable_paths": [PATH],
    "capabilities": ["serial", "rs485_or_rs232"],
    "type": "usb_serial",
}
HUB = {
    "communicator_id": "28083ab436905638e9359787",
    "serial_number": "",
    "preferred_path": PATH,
    "manufacturer": "Generic",
    "product": "USB2.1 Hub",
    "vid": "0BDA",
    "pid": "5411",
    "status": "ready",
    "connected": True,
    "stable_paths": [PATH],
    "capabilities": ["serial", "rs485_or_rs232"],
    "type": "usb_serial",
}
IDENTITY_00011 = {
    "device_uuid": DEVICE_UUID,
    "site_id": SITE_ID,
    "serial_number": "F800711-TNG-00011",
}
IDENTITY_00019 = {
    "device_uuid": "648d4229-7c17-400f-bbed-ffe5ab04b844",
    "site_id": "980e5e5e-76b4-4cac-9b6c-1f31fa5fd6e1",
    "serial_number": "F800711-TNG-00019",
}


class TestRotek00011Readonly(unittest.TestCase):
    def test_identity_gate(self):
        self.assertTrue(identity_is_00011(IDENTITY_00011))
        self.assertFalse(identity_is_00011(IDENTITY_00019))
        self.assertFalse(identity_is_00011({"device_uuid": DEVICE_UUID}))

    def test_capability_only_on_00011(self):
        state = attach_capability({}, IDENTITY_00011)
        self.assertTrue(state["agent_capabilities"]["generator_modbus_probe_v1"])
        other = attach_capability({}, IDENTITY_00019)
        self.assertNotIn("agent_capabilities", other)

    def test_rejects_write_and_control(self):
        with self.assertRaises(RotekProbeError):
            validate_probe_input({**BASE, "control_enabled": True}, [COMM])
        with self.assertRaises(RotekProbeError):
            validate_probe_input({**BASE, "read_only": False}, [COMM])

    def test_rejects_other_converter_and_hub(self):
        with self.assertRaises(RotekProbeError):
            validate_probe_input({**BASE, "communicator_serial_number": "A9F177OW"}, [COMM])
        with self.assertRaises(RotekProbeError):
            validate_probe_input(
                {**BASE, "communicator_id": HUB["communicator_id"]},
                [COMM, HUB],
            )

    def test_rejects_other_slave_and_register_200_not_in_whitelist(self):
        with self.assertRaises(RotekProbeError):
            validate_probe_input({**BASE, "slave_id": 2}, [COMM])
        from communication.rotek_ecu_rtg3_readonly import ALLOWED_ADDRESSES
        self.assertNotIn(200, ALLOWED_ADDRESSES)
        self.assertNotIn(40, ALLOWED_ADDRESSES)
        self.assertIn(23, ALLOWED_ADDRESSES)
        self.assertIn(10, ALLOWED_ADDRESSES)
        self.assertIn(15, ALLOWED_ADDRESSES)

    def test_other_identity_cannot_probe(self):
        with self.assertRaises(RotekProbeError):
            probe_rotek_ecu_rtg3_readonly(
                BASE, inventory=[COMM, HUB], identity=IDENTITY_00019,
            )

    def test_bus_lock_prevents_parallel(self):
        lock = ziskej_zamek_modbus_sbernice(PATH)
        lock.acquire()
        try:
            with self.assertRaises(RotekProbeError):
                probe_rotek_ecu_rtg3_readonly(
                    BASE, inventory=[COMM, HUB], identity=IDENTITY_00011,
                    client_factory=lambda **kw: None,
                )
        finally:
            lock.release()

    def test_standby_ecu_rtu_replay(self):
        adapter = __import__("communication.rotek_ecu_rtg3_readonly", fromlist=["x"])
        result, ecu = replay_probe(adapter, BASE, [COMM, HUB], STANDBY_REGISTERS)
        try:
            self.assertTrue(result["profile_verified"])
            self.assertEqual(result["function_code"], 3)
            self.assertFalse(result["write_performed"])
            self.assertTrue(result["read_only"])
            telemetry = result["telemetry"]
            self.assertEqual(telemetry["fuel_level_percent"], 21)
            self.assertIs(type(telemetry["fuel_level_percent"]), int)
            self.assertEqual(telemetry["battery_voltage_v"], 12.6)
            self.assertEqual(telemetry["rpm"], 0)
            self.assertEqual(telemetry["frequency_hz"], 0.0)
            self.assertFalse(telemetry["engine_running"])
            self.assertEqual(telemetry["generator_active_power_kw"], 0.0)
            self.assertEqual(set(ecu.function_codes), {3})
            self.assertTrue(all(frame[1] == 3 for frame in ecu.requests))
            self.assertNotIn(200, [((f[2] << 8) | f[3]) for f in ecu.requests])
        finally:
            ecu.close()

    def test_running_ecu_rtu_replay(self):
        adapter = __import__("communication.rotek_ecu_rtg3_readonly", fromlist=["x"])
        result, ecu = replay_probe(adapter, BASE, [COMM, HUB], RUNNING_REGISTERS)
        try:
            telemetry = result["telemetry"]
            self.assertTrue(result["profile_verified"])
            self.assertEqual(telemetry["voltage_l1_v"], 231)
            self.assertEqual(telemetry["voltage_l2_v"], 230)
            self.assertEqual(telemetry["voltage_l3_v"], 229)
            self.assertEqual(telemetry["current_l1_a"], 12.0)
            self.assertEqual(telemetry["generator_active_power_kw"], 8.2)
            self.assertEqual(telemetry["oil_pressure_bar"], 3.5)
            self.assertEqual(telemetry["coolant_temperature_c"], 82)
            self.assertEqual(telemetry["rpm"], 1500)
            self.assertEqual(telemetry["frequency_hz"], 50.0)
            self.assertTrue(telemetry["engine_running"])
            self.assertEqual(result["raw_registers"]["23"], 21)
            self.assertEqual(set(ecu.function_codes), {3})
        finally:
            ecu.close()

    def test_command_handler_rejects_00019(self):
        submitted = []

        def submit(**kwargs):
            submitted.append(kwargs)

        execute_generator_modbus_probe(
            identity=IDENTITY_00019,
            command_id="cmd-1",
            command_payload=BASE,
            submit_result=submit,
        )
        self.assertEqual(submitted[0]["status"], "failed")
        self.assertEqual(submitted[0]["result"]["reason"], "IDENTITY_MISMATCH")

    def test_command_handler_standby_replay(self):
        submitted = []

        def submit(**kwargs):
            submitted.append(kwargs)

        def probe(payload, identity=None):
            result, ecu = replay_probe(
                __import__("communication.rotek_ecu_rtg3_readonly", fromlist=["x"]),
                payload,
                [COMM, HUB],
                STANDBY_REGISTERS,
            )
            ecu.close()
            return result

        execute_generator_modbus_probe(
            identity=IDENTITY_00011,
            command_id="cmd-2",
            command_payload=BASE,
            submit_result=submit,
            probe=probe,
        )
        self.assertEqual(submitted[0]["status"], "succeeded")
        self.assertEqual(submitted[0]["result"]["telemetry"]["fuel_level_percent"], 21)


if __name__ == "__main__":
    unittest.main()
