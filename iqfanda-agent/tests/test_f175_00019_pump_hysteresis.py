"""F175 / Agent 0.1.244: selectable sensor, ±hyst/2, min dwell, sensor fail-safe (00019 only)."""
import copy
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import f171_midea_00019_thermostat as m
from test_f171_midea_00019_thermostat import zone1_ok

NOW = datetime(2026, 12, 14, 21, 0, tzinfo=timezone.utc)
IDENT = {"device_uuid": m.UUID, "site_id": m.SITE, "serial_number": m.SERIAL}
PREG = "a" * 32
RREG = "b" * 32
KREG = "d" * 32
C = {
    "schema": 1,
    "phase": "shadow",
    "commission_id": "c" * 32,
    "revision": 1,
    "mode": "comfort",
    "comfort_c": 21,
    "frost_c": 8,
    "pump_reg": PREG,
    "room_reg": KREG,
    "module_id": m.MODULE,
    "regulation_sensor": "kitchen",
    "hysteresis_c": 0.6,
    "automation_enabled": True,
}


def cloud(c=C):
    return {
        "device_uuid": m.UUID,
        "settings": {m.KEY: copy.deepcopy(c)},
        "module_runtime_configurations": [
            {
                "module_key": "individual_project",
                "module_type": "custom_project",
                "module_id": m.MODULE,
                "configuration": {
                    "schema_entity_bindings_v1": {
                        "midea19-radiator-pump-switch": {"entity_id": m.PUMP, "transport": "zigbee"}
                    }
                },
            }
        ],
    }


class HA:
    def __init__(self):
        self.on = False
        self.kitchen = 20.0
        self.hallway = 20.0
        self.kitchen_ready = True
        self.hallway_ready = True
        self.calls = []
        self.automation = False
        self.wrong = False
        self.fail = False
        self.now = NOW

    def get_zha_devices(self):
        # ZHA inventory stays available on sleepy/stale entity reads; entity state is separate.
        return [
            {
                "ieee": m.PUMP_IEEE,
                "device_reg_id": PREG if not self.wrong else RREG,
                "available": True,
                "manufacturer": "SONOFF",
                "model": "ZBMINIR2",
                "signature": {"endpoints": {"1": {"input_clusters": [6]}}},
            },
            {
                "ieee": m.ROOM_IEEE,
                "device_reg_id": RREG,
                "available": True,
                "manufacturer": "_TZE284_9ern5sfh",
                "model": "TS0601",
            },
            {
                "ieee": m.KITCHEN_IEEE,
                "device_reg_id": KREG,
                "available": True,
                "manufacturer": "eWeLink",
                "model": "SNZB-02P",
            },
        ]

    def get_entity_registry_entries(self):
        return [
            {"entity_id": e, "device_id": r, "platform": "zha", "disabled_by": None}
            for e, r in [(m.PUMP, PREG), (m.ROOM, RREG), (m.KITCHEN, KREG)]
        ]

    def home_assistant_request(self, **k):
        return [{"entity_id": "automation.conflict", "state": "on" if self.automation else "off"}]

    def get_entity_state(self, e):
        if e == m.PUMP:
            return {"entity_id": e, "state": "on" if self.on else "off"}
        if e == m.KITCHEN:
            if not self.kitchen_ready:
                return {
                    "entity_id": e,
                    "state": "unavailable",
                    "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"},
                    "last_reported": self.now.isoformat(),
                }
            val = self.kitchen
        elif e == m.ROOM:
            if not self.hallway_ready:
                return {
                    "entity_id": e,
                    "state": "unavailable",
                    "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"},
                    "last_reported": self.now.isoformat(),
                }
            val = self.hallway
        else:
            raise AssertionError(e)
        return {
            "entity_id": e,
            "state": str(val),
            "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"},
            "last_reported": (self.now - timedelta(seconds=1)).isoformat(),
        }

    def call_binary_power_output_service(self, *, entity_id, desired_on):
        assert entity_id == m.PUMP
        self.calls.append(desired_on)
        if not self.fail:
            self.on = desired_on


class F175Decide(unittest.TestCase):
    def test_symmetric_hysteresis_bands(self):
        # target 21, hyst 0.6 → on ≤20.7, off ≥21.3
        self.assertTrue(m.decide_selected("comfort", 21, 8, 20.7, False, hysteresis_c=0.6)["desired_on"])
        self.assertFalse(m.decide_selected("comfort", 21, 8, 20.8, False, hysteresis_c=0.6)["desired_on"])
        self.assertTrue(m.decide_selected("comfort", 21, 8, 20.8, True, hysteresis_c=0.6)["desired_on"])
        self.assertFalse(m.decide_selected("comfort", 21, 8, 21.3, True, hysteresis_c=0.6)["desired_on"])
        self.assertTrue(m.decide_selected("comfort", 21, 8, 21.2, True, hysteresis_c=0.6)["desired_on"])
        d = m.decide_selected("comfort", 21, 8, 21.0, True, hysteresis_c=0.6)
        self.assertEqual(d["on_at_c"], 20.7)
        self.assertEqual(d["off_at_c"], 21.3)

    def test_hysteresis_limits(self):
        with self.assertRaises(m.Hold):
            m.decide_selected("comfort", 21, 8, 20, False, hysteresis_c=0.1)
        with self.assertRaises(m.Hold):
            m.decide_selected("comfort", 21, 8, 20, False, hysteresis_c=2.1)
        with self.assertRaises(m.Hold):
            m.decide_selected("comfort", 21, 8, 20, False, hysteresis_c=0.55)

    def test_sensor_fail_antifreeze(self):
        # No last known → pump ON (safe).
        d = m.decide_selected("comfort", 21, 8, None, False, sensor_ok=False, last_known_c=None)
        self.assertTrue(d["desired_on"])
        self.assertEqual(d["fail_safe_reason"], "sensor_fail_antifreeze")
        # Last known at/below 5 °C → ON.
        d = m.decide_selected("comfort", 21, 8, None, False, sensor_ok=False, last_known_c=4.9)
        self.assertTrue(d["desired_on"])
        # Last known warm → hold previous relay.
        d = m.decide_selected("comfort", 21, 8, None, True, sensor_ok=False, last_known_c=18.0)
        self.assertTrue(d["desired_on"])
        self.assertEqual(d["fail_safe_reason"], "sensor_fail_hold")
        d = m.decide_selected("comfort", 21, 8, None, False, sensor_ok=False, last_known_c=18.0)
        self.assertFalse(d["desired_on"])

    def test_min_dwell(self):
        t0 = NOW.isoformat()
        desired, reason = m.apply_min_dwell(False, True, t0, NOW + timedelta(seconds=30))
        self.assertTrue(desired)
        self.assertEqual(reason, "min_on_dwell")
        desired, reason = m.apply_min_dwell(False, True, t0, NOW + timedelta(seconds=120))
        self.assertFalse(desired)
        self.assertIsNone(reason)
        desired, reason = m.apply_min_dwell(True, False, t0, NOW + timedelta(seconds=30))
        self.assertFalse(desired)
        self.assertEqual(reason, "min_off_dwell")


class F175Cycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name) / "s.json"
        self.h = HA()
        self.c = copy.deepcopy(C)
        self.now = NOW
        self._zone = patch.object(m, "follow_zone1", side_effect=zone1_ok)
        self._zone.start()
        self.addCleanup(self._zone.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cycle(self, now=None):
        return m.cycle(IDENT, cloud(self.c), self.h, now=now or self.now, state_path=self.p, wait=lambda _: None)

    def arm(self):
        self.assertTrue(self.run_cycle()["shadow_ready"])
        self.assertEqual(self.h.calls, [])
        self.c["phase"] = "armed"
        return self.run_cycle()

    def test_kitchen_regulation_ignores_hallway_demand(self):
        # Hallway cold must not force ON when kitchen is the selected sensor and warm.
        self.h.kitchen = 22.0
        self.h.hallway = 10.0
        s = self.arm()
        self.assertEqual(s["regulation"], "selected_sensor")
        self.assertEqual(s["room_entity"], m.KITCHEN)
        self.assertFalse(s["desired_on"])
        self.assertEqual(self.h.calls, [])

    def test_hallway_selected_ignores_admin_kitchen_mapping(self):
        # Live 00019: SEB maps kitchen, portal selects hallway — must not hold entity_registry_mismatch.
        self.c["regulation_sensor"] = "hallway"
        self.c["room_reg"] = RREG
        self.h.kitchen = 10.0
        self.h.hallway = 22.0
        kitchen_bind = {
            "entity_id": m.KITCHEN,
            "transport": "zigbee",
            "device_id": m.KITCHEN_IEEE,
            "source_device_uuid": m.UUID,
            "capability": "temperature",
        }
        payload = cloud(self.c)
        payload["module_runtime_configurations"][0]["configuration"]["schema_entity_bindings_v1"][
            "midea19-room-temperature"
        ] = kitchen_bind
        s = m.cycle(IDENT, payload, self.h, now=self.now, state_path=self.p, wait=lambda _: None)
        self.assertTrue(s["shadow_ready"])
        self.c["phase"] = "armed"
        payload = cloud(self.c)
        payload["module_runtime_configurations"][0]["configuration"]["schema_entity_bindings_v1"][
            "midea19-room-temperature"
        ] = kitchen_bind
        s = m.cycle(IDENT, payload, self.h, now=self.now, state_path=self.p, wait=lambda _: None)
        self.assertTrue(s["physical_control_active"], s.get("reason"))
        self.assertEqual(s["reason"], "thermostat_active")
        self.assertEqual(s["room_entity"], m.ROOM)
        self.assertFalse(s["desired_on"])

    def test_hallway_sensor_selection(self):
        self.c["regulation_sensor"] = "hallway"
        self.c["room_reg"] = RREG
        self.h.kitchen = 10.0
        self.h.hallway = 22.0
        s = self.arm()
        self.assertEqual(s["room_entity"], m.ROOM)
        self.assertFalse(s["desired_on"])
        self.assertEqual(self.h.calls, [])

    def test_active_hysteresis_transitions(self):
        # on_at=20.7 off_at=21.3 with hyst 0.6; advance past min dwell between flips.
        s = self.arm()
        self.assertTrue(s["desired_on"])
        self.assertEqual(self.h.calls, [True])
        t = NOW + timedelta(seconds=m.MIN_ON_SECONDS)
        self.h.kitchen = 21.0
        self.run_cycle(now=t)
        self.assertEqual(self.h.calls, [True])  # hold in band
        self.h.kitchen = 21.3
        self.run_cycle(now=t)
        self.assertEqual(self.h.calls, [True, False])
        t = t + timedelta(seconds=m.MIN_OFF_SECONDS)
        self.h.kitchen = 20.7
        self.run_cycle(now=t)
        self.assertEqual(self.h.calls, [True, False, True])

    def test_automation_disabled_no_write(self):
        self.arm()
        self.assertEqual(self.h.calls, [True])
        self.c.update(automation_enabled=False, revision=2)
        s = self.run_cycle()
        self.assertEqual(s["status"], "automation_disabled")
        self.assertEqual(self.h.calls, [True])
        self.assertTrue(s["owns_relay"])

    def test_sensor_fail_uses_antifreeze(self):
        self.arm()
        self.h.kitchen_ready = False
        self.h.kitchen = 20.0
        # After arm, last room_c was 20 (warm) → hold ON without new write.
        s = self.run_cycle()
        self.assertFalse(s["sensor_ok"])
        self.assertEqual(s["fail_safe_reason"], "sensor_fail_hold")
        self.assertTrue(s["desired_on"])
        self.assertEqual(self.h.calls, [True])

    def test_sensor_fail_cold_last_known_keeps_heat(self):
        self.h.kitchen = 4.5
        self.arm()
        self.assertEqual(self.h.calls, [True])
        self.h.kitchen_ready = False
        s = self.run_cycle()
        self.assertEqual(s["fail_safe_reason"], "sensor_fail_antifreeze")
        self.assertTrue(s["desired_on"])
        self.assertEqual(self.h.calls, [True])

    def test_min_on_dwell_blocks_quick_off(self):
        self.arm()
        self.assertEqual(self.h.calls, [True])
        # Immediately demand OFF; dwell must hold ON.
        self.h.kitchen = 25.0
        s = self.run_cycle(now=NOW + timedelta(seconds=30))
        self.assertEqual(s.get("dwell_reason"), "min_on_dwell")
        self.assertTrue(s["desired_on"])
        self.assertEqual(self.h.calls, [True])
        s = self.run_cycle(now=NOW + timedelta(seconds=m.MIN_ON_SECONDS))
        self.assertIsNone(s.get("dwell_reason"))
        self.assertEqual(self.h.calls, [True, False])

    def test_manual_external_change_still_locks(self):
        self.arm()
        self.h.on = False
        s = self.run_cycle()
        self.assertTrue(s["locked"])
        self.assertEqual(self.h.calls, [True])

    def test_legacy_dual_config_still_accepted(self):
        legacy = {k: C[k] for k in m.LEGACY_CONFIG_FIELDS}
        legacy["room_reg"] = RREG
        self.c = legacy
        self.h.kitchen = 20.0
        self.h.hallway = 20.0
        s = self.arm()
        self.assertEqual(s["regulation"], "dual_kitchen_or_hallway_on_kitchen_off")
        self.assertTrue(s["desired_on"])

    def test_armed_room_reg_change_still_holds_identity(self):
        # Identity hold remains while Cloud is still armed.
        self.c["regulation_sensor"] = "hallway"
        self.c["room_reg"] = RREG
        s = self.arm()
        self.assertTrue(s["owns_relay"])
        self.c.update(regulation_sensor="kitchen", room_reg=KREG, revision=2)
        held = self.run_cycle()
        self.assertEqual(held.get("reason"), "owned_identity_changed")
        self.assertTrue(held.get("owns_relay"))
        self.assertEqual(held.get("status"), "hold")

    def test_disarm_releases_owned_identity_when_room_reg_diverged(self):
        # Arm hallway, then Cloud switches kitchen identity while owning, then disarm.
        self.c["regulation_sensor"] = "hallway"
        self.c["room_reg"] = RREG
        self.h.kitchen = 22.0
        self.h.hallway = 10.0
        s = self.arm()
        self.assertTrue(s["owns_relay"])
        self.c.update(regulation_sensor="kitchen", room_reg=KREG, revision=2)
        held = self.run_cycle()
        self.assertEqual(held.get("reason"), "owned_identity_changed")
        self.assertTrue(held.get("owns_relay"))
        self.c.update(phase="disarmed", automation_enabled=False, revision=3)
        released = self.run_cycle()
        self.assertFalse(released["owns_relay"], released)
        self.assertEqual(released["status"], "disarmed")
        self.assertEqual(released["reason"], "explicit_disarm_no_write")
        self.assertEqual(released["room_reg"], KREG)
        self.assertEqual(released["phase"], "disarmed")
        self.assertEqual(self.h.calls, [True])


if __name__ == "__main__":
    unittest.main(verbosity=2)
