"""0.1.227 AKU emergency and valve ceiling.

With a known valve target, floor ON (house, fireplace dump, emergency)
stops above that target. Deadband is 0.5 °C. Without a valve the old
45 °C fireplace dump stays. Emergency does not raise the valve target
toward 45 °C. Hard cap remains 45 °C.

Replay uses 00013 entities: buffer sensor.sonoff_snzb_02ld, floor/supply
sensor.owon_ths317_et_4, fireplace sensor.sonoff_snzb_02ld_3, pumps _5/_6.
House target 21 °C ±0.2, fireplace on 43 / off 38, valve target 42 °C.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import f47_local_pumps_00013 as p
from test_f47_local_pumps_00013 import Rig, fire_cfg, house_cfg


def emergency_block(*, valve=True, target=42, threshold=80):
    return {
        "threshold_c": threshold,
        "hysteresis_c": 2,
        "buffer_entity": p.BUFFER_SENSOR,
        "valve_present": valve,
        "valve_target_c": target if valve else None,
        "valve_deadband_c": 0.5,
    }


def decide(**kw):
    defaults = dict(
        room_c=22.0, room_ok=True, fire_c=30.0, fire_ok=True,
        floor_c=30.0, floor_ok=True, house=house_cfg(),
        fireplace=fire_cfg(on_c=43.0, off_c=38.0), heating_allowed=True,
        floor_hot_limit_c=45.0, previous_house_demand=False,
        previous_fire_on=False,
        buffer_c=70.0, buffer_ok=True, buffer_threshold_c=80,
        previous_buffer_emergency=False,
        valve_present=True, valve_target_c=42, valve_deadband_c=0.5,
        previous_supply_allows=True,
    )
    defaults.update(kw)
    return p.decide_r87(**defaults)


class BufferEmergencyDecision(unittest.TestCase):
    def test_at_threshold_does_not_start(self):
        d = decide(buffer_c=80.0, previous_buffer_emergency=None)
        self.assertFalse(d["buffer_emergency"])
        self.assertFalse(d["floor_pump"])
        self.assertFalse(d["fire_pump"])

    def test_above_threshold_no_valve_turns_floor_on_and_ignores_room(self):
        d = decide(
            buffer_c=80.1, valve_present=False, valve_target_c=None,
            previous_buffer_emergency=None,
        )
        self.assertTrue(d["buffer_emergency"])
        self.assertFalse(d["house_demand"])
        self.assertTrue(d["floor_pump"])
        self.assertEqual(d["floor_reason"], "buffer_emergency_dump")
        self.assertFalse(d["fire_pump"])

    def test_clears_at_threshold_minus_2(self):
        held = decide(buffer_c=79.0, previous_buffer_emergency=True, valve_present=False, valve_target_c=None)
        self.assertTrue(held["buffer_emergency"])
        self.assertTrue(held["floor_pump"])
        cleared = decide(buffer_c=78.0, previous_buffer_emergency=True, valve_present=False, valve_target_c=None)
        self.assertFalse(cleared["buffer_emergency"])
        self.assertFalse(cleared["floor_pump"])

    def test_unknown_band_does_not_start(self):
        d = decide(buffer_c=79.0, previous_buffer_emergency=None, valve_present=False, valve_target_c=None)
        self.assertFalse(d["buffer_emergency"])
        self.assertFalse(d["floor_pump"])

    def test_valve_supply_at_or_below_target_adds_floor(self):
        d = decide(buffer_c=88.0, floor_c=41.0, valve_target_c=42)
        self.assertTrue(d["supply_allows_emergency"])
        self.assertTrue(d["floor_pump"])
        self.assertFalse(d["fire_pump"])
        self.assertEqual(d["floor_reason"], "buffer_emergency_dump")

    def test_valve_supply_above_target_does_not_add_floor(self):
        d = decide(buffer_c=88.0, floor_c=43.0, valve_target_c=42, previous_supply_allows=True)
        self.assertFalse(d["supply_allows_emergency"])
        self.assertFalse(d["floor_pump"])
        self.assertEqual(d["supply_allows_reason"], "supply_above_target")

    def test_deadband_holds_block_until_supply_drops(self):
        blocked = decide(
            buffer_c=88.0, floor_c=41.8, valve_target_c=42, previous_supply_allows=False,
        )
        self.assertFalse(blocked["supply_allows_emergency"])
        self.assertFalse(blocked["floor_pump"])
        released = decide(
            buffer_c=88.0, floor_c=41.5, valve_target_c=42, previous_supply_allows=False,
        )
        self.assertTrue(released["supply_allows_emergency"])
        self.assertTrue(released["floor_pump"])

    def test_fireplace_dump_above_valve_target_turns_floor_off(self):
        """00013: supply 43 °C must not keep _5 on above a 42 °C valve target."""
        d = decide(buffer_c=70.0, fire_c=44.8, floor_c=43.0, valve_target_c=42, previous_fire_on=True)
        self.assertTrue(d["fire_pump"])
        self.assertTrue(d["fire_demand"])
        self.assertEqual(d["valve_target_c"], 42)
        self.assertTrue(d["valve_ceiling"])
        self.assertFalse(d["floor_pump"])
        self.assertEqual(d["floor_reason"], "floor_above_valve_target")

    def test_fireplace_dump_at_or_below_valve_target_stays_on(self):
        d = decide(buffer_c=70.0, fire_c=44.8, floor_c=41.0, valve_target_c=42, previous_fire_on=True)
        self.assertTrue(d["floor_pump"])
        self.assertEqual(d["floor_reason"], "floor_demand")
        self.assertTrue(d["fire_pump"])

    def test_no_valve_fireplace_dump_still_runs_under_45(self):
        d = decide(
            buffer_c=70.0, fire_c=44.8, floor_c=43.0, previous_fire_on=True,
            valve_present=False, valve_target_c=None,
        )
        self.assertFalse(d["valve_ceiling"])
        self.assertTrue(d["floor_pump"])
        self.assertEqual(d["floor_reason"], "floor_demand")

    def test_house_demand_also_stops_above_valve_target(self):
        hot_supply = decide(room_c=19.0, floor_c=43.0, valve_target_c=42, previous_house_demand=True)
        self.assertTrue(hot_supply["house_demand"])
        self.assertFalse(hot_supply["floor_pump"])
        cool_supply = decide(room_c=19.0, floor_c=41.0, valve_target_c=42, previous_house_demand=True)
        self.assertTrue(cool_supply["floor_pump"])

    def test_emergency_does_not_raise_valve_target_to_45(self):
        d = decide(buffer_c=88.0, floor_c=43.0, valve_target_c=42, room_c=22.0)
        self.assertTrue(d["buffer_emergency"])
        self.assertFalse(d["house_demand"])
        self.assertEqual(d["valve_target_c"], 42)
        self.assertFalse(d["floor_pump"])
        self.assertEqual(d["floor_reason"], "floor_above_valve_target")

    def test_emergency_without_valve_runs_under_45_even_if_house_satisfied(self):
        d = decide(
            buffer_c=88.0, floor_c=43.0, room_c=22.0,
            valve_present=False, valve_target_c=None,
        )
        self.assertTrue(d["floor_pump"])
        self.assertEqual(d["floor_reason"], "buffer_emergency_dump")
        capped = decide(
            buffer_c=88.0, floor_c=45.0, room_c=22.0,
            valve_present=False, valve_target_c=None,
        )
        self.assertFalse(capped["floor_pump"])
        self.assertEqual(capped["floor_reason"], "floor_hot_limit")

    def test_supply_noise_around_target_does_not_chatter(self):
        """Edges only when crossing the target and the 0.5 °C return band.

        The mixer is not commanded here. Its own loop closes once when the
        pump stays off and then holds, so these edges are not a 12 s pulse.
        """
        samples = [43.0, 42.2, 41.8, 41.5, 41.7, 42.0, 42.1]
        previous = True
        pumps = []
        for supply in samples:
            d = decide(
                buffer_c=70.0, fire_c=44.8, floor_c=supply, valve_target_c=42,
                previous_fire_on=True, previous_supply_allows=previous,
            )
            self.assertEqual(d["valve_target_c"], 42)
            pumps.append(d["floor_pump"])
            previous = d["supply_allows_emergency"]
        self.assertEqual(pumps, [False, False, False, True, True, True, False])
        edges = sum(1 for a, b in zip(pumps, pumps[1:]) if a != b)
        self.assertEqual(edges, 2)

    def test_floor_45_still_blocks_fire_dump_and_emergency(self):
        d = decide(buffer_c=90.0, fire_c=50.0, floor_c=45.0, previous_fire_on=True)
        self.assertTrue(d["floor_hot_limit"])
        self.assertFalse(d["floor_pump"])
        self.assertTrue(d["fire_pump"])

    def test_missing_floor_sensor_emergency_does_not_force_on(self):
        d = decide(buffer_c=90.0, floor_c=None, floor_ok=False)
        self.assertIsNone(d["floor_pump"])
        self.assertTrue(d["buffer_emergency"])

    def test_no_block_matches_old_satisfied_room(self):
        d = p.decide_r87(
            room_c=22.0, room_ok=True, fire_c=30.0, fire_ok=True,
            floor_c=30.0, floor_ok=True, house=house_cfg(),
            fireplace=fire_cfg(on_c=43.0, off_c=38.0), heating_allowed=True,
            floor_hot_limit_c=45.0, previous_house_demand=False, previous_fire_on=False,
        )
        self.assertFalse(d["floor_pump"])
        self.assertFalse(d["buffer_emergency"])


class BufferEmergencyCycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for name, path in (
            ("CONFIG_PATH", root / "cfg.json"),
            ("STATUS_PATH", root / "status.json"),
            ("STATE_PATH", root / "state.json"),
        ):
            patcher = patch.object(p, name, path)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_replay_hot_buffer_with_valve_turns_only_floor_on(self):
        rig = Rig(room=22.0, fire=30.0, floor=36.0)
        rig.values[p.BUFFER_SENSOR] = 84.0
        payload = {
            "serial": p.SERIAL,
            "mode": "local_r87_program_sync",
            "heating_allowed": True,
            "house": house_cfg(),
            "fireplace": fire_cfg(on_c=43.0, off_c=38.0),
            "buffer_emergency": emergency_block(target=42),
        }
        saved = p.update_program(
            identity={"device_uuid": p.UUID},
            payload=payload,
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )
        self.assertTrue(saved["auto_armed"])
        self.assertEqual(rig.writes, [])
        report = p.cycle(
            identity={"device_uuid": p.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices, switch=rig.switch,
        )
        self.assertIn((p.FLOOR_PUMP, True), rig.writes)
        self.assertNotIn((p.FIRE_PUMP, True), rig.writes)
        self.assertEqual(report["decision"]["floor_reason"], "buffer_emergency_dump")
        self.assertFalse(report["decision"]["fire_pump"])
        self.assertTrue(all(entity in (p.FLOOR_PUMP, p.FIRE_PUMP) for entity, _on in rig.writes))

    def test_replay_supply_above_valve_target_releases_floor(self):
        """Hot fireplace, supply 43 °C, valve target 42 °C → _5 off, _6 on."""
        rig = Rig(room=22.0, fire=44.8, floor=43.0)
        rig.values[p.BUFFER_SENSOR] = 30.0
        rig.states[p.FLOOR_PUMP] = "on"
        payload = {
            "serial": p.SERIAL,
            "mode": "local_r87_program_sync",
            "heating_allowed": True,
            "house": house_cfg(),
            "fireplace": fire_cfg(on_c=43.0, off_c=38.0),
            "buffer_emergency": emergency_block(target=42),
        }
        p.update_program(
            identity={"device_uuid": p.UUID},
            payload=payload,
            read=rig.read, registry=rig.registry, devices=rig.devices,
        )
        report = p.cycle(
            identity={"device_uuid": p.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices, switch=rig.switch,
        )
        self.assertIn((p.FLOOR_PUMP, False), rig.writes)
        self.assertIn((p.FIRE_PUMP, True), rig.writes)
        self.assertEqual(report["decision"]["floor_reason"], "floor_above_valve_target")
        self.assertEqual(report["decision"]["valve_target_c"], 42)
        rig.writes.clear()
        again = p.cycle(
            identity={"device_uuid": p.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices, switch=rig.switch,
        )
        self.assertEqual(rig.writes, [])
        self.assertFalse(again["decision"]["floor_pump"])
        self.assertTrue(again["decision"]["fire_pump"])


if __name__ == "__main__":
    unittest.main()
