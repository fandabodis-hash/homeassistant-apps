"""00011 3xDEYE LV: daily house consumption is Modbus 526 summed across inverters."""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "rootfs" / "app"
sys.path.insert(0, str(APP))

from communication.deye_3x_lv_off_grid import read_snapshot


PROFILE = {
    "profile_id": "deye_3x_lv_off_grid",
    "protocol": {
        "baudrate": 9600,
        "bytesize": 8,
        "parity": "N",
        "stopbits": 1,
        "timeout_seconds": 1.2,
        "retries": 0,
    },
}

# Real 00011 dump 2026-12-22 19:22 Prague: load 224 W, PV today 15.2 kWh,
# PV total 14868.2 kWh. Daily load registers were not published then; the
# replay uses distinct per-inverter 526 counters so the house sum is visible.
INVERTERS = {
    1: {
        526: 54,   # 5.4 kWh
        529: 41,   # part of 15.2 kWh PV today across three units
        534: 50000,
        535: 0,
        636: 34,
        653: 34,
        672: 0,
        673: 0,
        676: 36,
        677: 0,
        678: 119,
        679: 0,
    },
    2: {
        526: 87,   # 8.7 kWh
        529: 62,
        534: 48682,
        535: 0,
        636: 132,
        653: 132,
        672: 0,
        673: 0,
        676: 154,
        677: 0,
        678: 0,
        679: 0,
    },
    3: {
        526: 41,   # 4.1 kWh
        529: 49,
        534: 50000,
        535: 0,
        636: 58,
        653: 58,
        672: 0,
        673: 0,
        676: 0,
        677: 0,
        678: 0,
        679: 0,
    },
}


class FakeResponse:
    def __init__(self, registers):
        self.registers = registers

    def isError(self):
        return False


ONLINE = {1, 2, 3}


class FakeClient:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def connect(self):
        return True

    def close(self):
        return None

    def read_holding_registers(self, address, count, device_id):
        device_id = int(device_id)
        if device_id not in ONLINE:
            response = FakeResponse([])
            response.isError = lambda: True
            return response
        block = INVERTERS[device_id]
        values = []
        for offset in range(count):
            values.append(int(block.get(address + offset, 0)))
        return FakeResponse(values)


class FakeLock:
    def acquire(self):
        return True

    def release(self):
        return None


def install_fake_modbus():
    module = types.ModuleType("pymodbus")
    client_mod = types.ModuleType("pymodbus.client")
    client_mod.ModbusSerialClient = FakeClient
    module.client = client_mod
    sys.modules["pymodbus"] = module
    sys.modules["pymodbus.client"] = client_mod


class Deye3xLvDailyLoadTests(unittest.TestCase):
    def snapshot(self, online=(1, 2, 3)):
        install_fake_modbus()
        previous = set(ONLINE)
        ONLINE.clear()
        ONLINE.update(online)
        try:
            with patch(
                "communication.deye_3x_lv_off_grid.time.sleep",
                return_value=None,
            ):
                return read_snapshot(
                    runtime_configuration={"read_only": True},
                    profile=PROFILE,
                    serial_path="/dev/null",
                    bus_lock=FakeLock(),
                )
        finally:
            ONLINE.clear()
            ONLINE.update(previous)

    def entity(self, snapshot, key):
        matches = [item for item in snapshot["entities"] if item["entity_key"] == key]
        self.assertEqual(len(matches), 1, key)
        return matches[0]

    def test_daily_consumption_is_sum_of_register_526(self):
        snapshot = self.snapshot()
        load = self.entity(snapshot, "spotreba.energie_dnes")
        self.assertEqual(load["unit"], "kWh")
        self.assertEqual(load["source_address"], 526)
        self.assertEqual(load["quality"], "good")
        self.assertAlmostEqual(load["value"], 5.4 + 8.7 + 4.1)
        pv = self.entity(snapshot, "vyroba.energie_dnes")
        self.assertAlmostEqual(pv["value"], 4.1 + 6.2 + 4.9)
        power = self.entity(snapshot, "spotreba.vykon_celkem")
        self.assertEqual(power["value"], 34 + 132 + 58)
        self.assertEqual(snapshot["model"], "3xDEYE LV off grid")
        self.assertEqual(snapshot["profile_id"], "deye_3x_lv_off_grid")

    def test_missing_inverter_marks_partial_and_still_sums_available(self):
        snapshot = self.snapshot(online=(1, 3))
        load = self.entity(snapshot, "spotreba.energie_dnes")
        self.assertEqual(load["quality"], "partial")
        self.assertAlmostEqual(load["value"], 5.4 + 4.1)

    def test_existing_pv_and_load_power_mapping_stays(self):
        snapshot = self.snapshot()
        keys = {item["entity_key"] for item in snapshot["entities"]}
        for key in (
            "vyroba.energie_dnes",
            "vyroba.energie_celkem",
            "spotreba.vykon_celkem",
            "spotreba.okruh1.vykon",
            "spotreba.okruh2.vykon",
            "sit.pripojeno",
        ):
            self.assertIn(key, keys)


if __name__ == "__main__":
    unittest.main()
