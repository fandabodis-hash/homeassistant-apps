"""SolaX X3 Hybrid G4 meter watts must come from Feedin_Power, not reactive power.

The 18:12 Prague diagnostic on 00014 is replayed from the published entities.
Register 70 was not stored by that diagnostic, so this replay does not invent
a live Feedin_Power sample. It proves the old map published register 96 as
0 W while the meter import counter rose, and that the corrected map reads
the official meter registers and keeps the previous kWh counters.
"""
from __future__ import annotations

import json
import subprocess
import unittest
from datetime import datetime
from pathlib import Path

from communication.inverter_adapter import (
    decode_profile_entities,
    validate_inverter_profile,
)

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "iqfanda-agent/rootfs/app"
PROFILE_PATH = APP / "communication/inverter_profiles/solax_x3_hybrid_g4.json"
FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures/diag-00014-grid-meter-watts-20261222-181253.json"
OTHER_PROFILES = (
    "goodwe_et.json",
    "goodwe_et_15_30kw.json",
    "foxess_h3_10_0_e.json",
    "deye_3x_lv_off_grid.json",
    "deye_50_hybrid_hv.json",
    "catalog.json",
)


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def old_profile() -> dict:
    raw = subprocess.check_output(
        ["git", "show", "origin/main:iqfanda-agent/rootfs/app/communication/inverter_profiles/solax_x3_hybrid_g4.json"],
        cwd=ROOT,
    )
    return json.loads(raw)


def covered_addresses(profile: dict) -> set[int]:
    covered: set[int] = set()
    for block in profile["read_blocks"]:
        start = int(block["address"])
        covered.update(range(start, start + int(block["count"])))
    return covered


def entity_map(profile: dict) -> dict[str, dict]:
    return {item["entity_key"]: item for item in profile["entities"]}


def values_by_key(entities: list[dict]) -> dict[str, object]:
    return {item["entity_key"]: item["value"] for item in entities}


def encode_u32_little(raw: int) -> tuple[int, int]:
    raw = int(raw) & 0xFFFFFFFF
    return raw & 0xFFFF, (raw >> 16) & 0xFFFF


def encode_s32_little(value: int) -> tuple[int, int]:
    raw = int(value) & 0xFFFFFFFF
    return raw & 0xFFFF, (raw >> 16) & 0xFFFF


def put_published(registers: dict[int, int], definition: dict, value) -> None:
    if "derived" in definition or value is None:
        return
    register_type = definition["register_type"]
    if "divisor" in definition:
        raw = int(round(float(value) * float(definition["divisor"])))
    else:
        raw = int(round(float(value) / float(definition.get("scale", 1))))
    addresses = definition.get("addresses") or [definition["address"]]
    if register_type in {"uint16", "int16"}:
        registers[int(addresses[0])] = raw & 0xFFFF
        return
    if definition.get("word_order") != "little":
        raise AssertionError("fixture reconstruction expects little word order")
    low, high = encode_u32_little(raw)
    registers[int(addresses[0])] = low
    registers[int(addresses[1])] = high


def registers_from_1812(profile: dict, diag: dict) -> dict[int, int]:
    registers = {address: 0 for address in covered_addresses(profile)}
    definitions = entity_map(profile)
    for key, item in diag["entities"].items():
        definition = definitions.get(key)
        if definition is None:
            continue
        put_published(registers, definition, item.get("value"))
    return registers


class SolaxMeterFeedinMapTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.diag = load_json(FIXTURE_PATH)
        cls.old = old_profile()
        cls.new = load_json(PROFILE_PATH)
        validate_inverter_profile(cls.old)
        validate_inverter_profile(cls.new)

    def test_only_solax_profile_bytes_changed_among_inverter_maps(self):
        for name in OTHER_PROFILES:
            current = (APP / "communication/inverter_profiles" / name).read_bytes()
            previous = subprocess.check_output(
                ["git", "show", "origin/main:iqfanda-agent/rootfs/app/communication/inverter_profiles/" + name],
                cwd=ROOT,
            )
            self.assertEqual(current, previous, name)

    def test_new_map_reads_official_meter_power_and_keeps_kwh_counters(self):
        entities = entity_map(self.new)
        total = entities["smartmeter.vykon_celkem"]
        self.assertEqual(total["addresses"], [70, 71])
        self.assertEqual(total["register_type"], "int32")
        self.assertEqual(total["word_order"], "little")
        self.assertEqual(total["sign_convention"], "negative_import_positive_export")
        self.assertEqual(entities["smartmeter.vykon_l1"]["addresses"], [130, 131])
        self.assertEqual(entities["smartmeter.vykon_l2"]["addresses"], [132, 133])
        self.assertEqual(entities["smartmeter.vykon_l3"]["addresses"], [134, 135])
        self.assertEqual(entities["spotreba.sitova_slozka_l1"]["addresses"], [130, 131])
        self.assertEqual(entities["spotreba.sitova_slozka_l1"]["scale"], -1)
        self.assertEqual(entities["smartmeter.dodavka_celkem"]["addresses"], [72, 73])
        self.assertEqual(entities["smartmeter.odber_celkem"]["addresses"], [74, 75])
        self.assertEqual(entities["smartmeter.dodavka_dnes"]["addresses"], [152, 153])
        self.assertEqual(entities["smartmeter.odber_dnes"]["addresses"], [154, 155])
        covered = covered_addresses(self.new)
        for address in (70, 71, 72, 74, 130, 131, 132, 133, 134, 135, 152, 154):
            self.assertIn(address, covered)
        old_covered = covered_addresses(self.old)
        self.assertNotIn(70, old_covered)
        self.assertNotIn(130, old_covered)
        self.assertEqual(entity_map(self.old)["smartmeter.vykon_celkem"]["address"], 96)

    def test_prior_solax_entities_and_battery_control_remain(self):
        old_keys = [item["entity_key"] for item in self.old["entities"]]
        new_keys = [item["entity_key"] for item in self.new["entities"]]
        self.assertEqual(new_keys, old_keys)
        self.assertEqual(
            self.new["control_capabilities"]["battery_charge_control"],
            self.old["control_capabilities"]["battery_charge_control"],
        )
        self.assertEqual(self.new["protocol"], self.old["protocol"])
        unchanged = (
            "pv1.vykon",
            "pv2.vykon",
            "stridac.vykon_celkem",
            "baterie.vykon",
            "baterie.soc",
            "smartmeter.odber_celkem",
            "smartmeter.dodavka_celkem",
            "smartmeter.odber_dnes",
            "smartmeter.dodavka_dnes",
        )
        old_entities = entity_map(self.old)
        new_entities = entity_map(self.new)
        for key in unchanged:
            self.assertEqual(new_entities[key], old_entities[key], key)

    def test_replay_1812_old_map_publishes_register_96_zero_while_import_rises(self):
        self.assertEqual(self.diag["identity"]["serial"], "F800711-TNG-00014")
        self.assertEqual(self.diag["identity"]["software_version"], "0.1.169")
        self.assertEqual(self.diag["classification"], "PUBLISHED_SOURCE_IS_REGISTER_96_METER_WATTS_ABSENT")
        self.assertIsNone(self.diag["card"]["meter_active_w"])
        self.assertEqual(self.diag["entities"]["smartmeter.vykon_celkem"]["source_address"], 96)
        self.assertEqual(self.diag["entities"]["smartmeter.vykon_celkem"]["value"], 0)
        samples = [
            item for item in self.diag["recent_samples_30min"]
            if item["entity_key"] in {"smartmeter.vykon_celkem", "smartmeter.odber_dnes"}
        ]
        power = [item["value"] for item in samples if item["entity_key"] == "smartmeter.vykon_celkem"]
        imported = [item["value"] for item in samples if item["entity_key"] == "smartmeter.odber_dnes"]
        self.assertTrue(power)
        self.assertTrue(all(value == 0 for value in power))
        self.assertEqual(imported[0], 41.7)
        self.assertEqual(imported[-1], 42.74)
        start = datetime.fromisoformat(samples[0]["captured_at"])
        end = datetime.fromisoformat(
            [item for item in samples if item["entity_key"] == "smartmeter.odber_dnes"][-1]["captured_at"]
        )
        self.assertGreater((end - start).total_seconds(), 600)
        self.assertGreater(imported[-1] - imported[0], 1.0)

        registers = registers_from_1812(self.old, self.diag)
        self.assertNotIn(70, registers)
        decoded = values_by_key(decode_profile_entities(profile=self.old, registers=registers))
        self.assertEqual(decoded["smartmeter.vykon_celkem"], 0)
        self.assertEqual(decoded["smartmeter.vykon_l1"], 0)
        self.assertEqual(decoded["smartmeter.vykon_l2"], 0)
        self.assertEqual(decoded["smartmeter.vykon_l3"], 0)
        self.assertEqual(decoded["smartmeter.odber_dnes"], 42.74)
        self.assertEqual(decoded["smartmeter.dodavka_dnes"], 0.0)
        self.assertEqual(decoded["smartmeter.odber_celkem"], 3491.89)
        self.assertEqual(decoded["smartmeter.dodavka_celkem"], 7.4)
        self.assertEqual(decoded["stridac.vykon_celkem"], 0)
        self.assertEqual(decoded["pv1.vykon"], 0)
        self.assertEqual(decoded["baterie.soc"], 10)
        self.assertEqual(registers[96], 0)

    def test_replay_corrected_map_keeps_1812_kwh_and_publishes_meter_watts(self):
        old_registers = registers_from_1812(self.old, self.diag)
        with self.assertRaises(KeyError):
            decode_profile_entities(profile=self.new, registers=old_registers)

        registers = dict(old_registers)
        for address in covered_addresses(self.new):
            registers.setdefault(address, 0)
        # Protocol check only. The 18:12 diagnostic did not store register 70.
        # These words show the corrected decoder publishes signed meter watts
        # while the reconstructed 18:12 kWh counters stay unchanged.
        registers[70], registers[71] = encode_s32_little(-1840)
        registers[130], registers[131] = encode_s32_little(-600)
        registers[132], registers[133] = encode_s32_little(-640)
        registers[134], registers[135] = encode_s32_little(-600)
        decoded = values_by_key(decode_profile_entities(profile=self.new, registers=registers))
        self.assertEqual(decoded["smartmeter.vykon_celkem"], -1840)
        self.assertEqual(decoded["smartmeter.vykon_l1"], -600)
        self.assertEqual(decoded["smartmeter.vykon_l2"], -640)
        self.assertEqual(decoded["smartmeter.vykon_l3"], -600)
        self.assertEqual(decoded["spotreba.sitova_slozka_l1"], 600)
        self.assertEqual(decoded["spotreba.vykon_celkem"], 1840)
        self.assertEqual(decoded["smartmeter.odber_dnes"], 42.74)
        self.assertEqual(decoded["smartmeter.dodavka_dnes"], 0.0)
        self.assertEqual(decoded["smartmeter.odber_celkem"], 3491.89)
        self.assertEqual(decoded["smartmeter.dodavka_celkem"], 7.4)
        self.assertEqual(decoded["stridac.vykon_celkem"], 0)
        self.assertEqual(decoded["baterie.vykon"], 0)
        self.assertEqual(decoded["pv1.vykon"], 0)

        registers[70], registers[71] = encode_s32_little(920)
        registers[130], registers[131] = encode_s32_little(300)
        registers[132], registers[133] = encode_s32_little(310)
        registers[134], registers[135] = encode_s32_little(310)
        exported = values_by_key(decode_profile_entities(profile=self.new, registers=registers))
        self.assertEqual(exported["smartmeter.vykon_celkem"], 920)
        self.assertEqual(exported["smartmeter.vykon_l1"], 300)
        self.assertEqual(exported["spotreba.sitova_slozka_l1"], -300)

        # Reactive register 96 stays readable for the inverter block, and it
        # no longer becomes the published grid-card watts.
        registers[96] = 0
        registers[70], registers[71] = encode_s32_little(-2500)
        again = values_by_key(decode_profile_entities(profile=self.new, registers=registers))
        self.assertEqual(again["smartmeter.vykon_celkem"], -2500)
        self.assertNotEqual(again["smartmeter.vykon_celkem"], registers[96])


if __name__ == "__main__":
    unittest.main()
