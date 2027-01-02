"""Replay 00011 heating decisions from the 29 Dec 2026 unit inventory.

No live relay is switched. The fake Home Assistant starts from the recorded
states. Deye inverter values from 22 Dec 2026 are checked only to prove this
loop does not write inverter registers.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "rootfs" / "app"
sys.path.insert(0, str(APP))

import heating_runtime_00011 as heat  # noqa: E402
from three_point_mixing_valve import decide_three_point  # noqa: E402

FIXTURE = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "00011-heating-replay-20261229.json").read_text(
        encoding="utf-8"
    )
)
IDENTITY = {
    "device_uuid": heat.DEVICE_UUID,
    "site_id": heat.SITE_ID,
    "serial_number": heat.SERIAL,
}
OTHER = {
    "device_uuid": "648d4229-7c17-400f-bbed-ffe5ab04b844",
    "site_id": "980e5e5e-76b4-4cac-9b6c-1f31fa5fd6e1",
    "serial_number": "F800711-TNG-00019",
}
NOW = datetime(2026, 12, 29, 9, 25, tzinfo=timezone.utc)


def _cloud(*, enabled: bool, settings: dict | None = None, valve: bool = False) -> dict:
    mapping = FIXTURE["mapping"]
    bindings = {
        slot: {"entity_id": entity}
        for slot, entity in mapping.items()
        if entity
    }
    saved = heat.default_settings()
    saved["heating_enabled"] = enabled
    saved["aku_mode"] = "constant"
    saved["aku_constant_target_c"] = 40
    saved["aku_hysteresis_c"] = 1
    saved["floor_max_c"] = 35
    saved["house_target_c"] = 21.5
    saved["pump_mode"] = "auto"
    saved["thermostat_mode"] = "comfort"
    saved["levels_c"] = {"frost": 12, "setback": 18, "comfort": 21.5, "boost": 23}
    saved["season_mode"] = "winter"
    saved["dhw_target_c"] = 50
    saved["dhw_mode"] = "comfort"
    saved["dhw_enabled"] = True
    if settings:
        saved.update(settings)
    return {
        "device_uuid": heat.DEVICE_UUID,
        "module_runtime_configurations": [
            {
                "module_key": "heat_pump",
                "configuration": {
                    "schema_entity_bindings_v1": bindings,
                    "f57_00011_universal_mapping_v1": {
                        "three_way_valve": valve,
                        "servo_open": None,
                        "servo_close": None,
                        "heating_temperature": None,
                    },
                    heat.SETTINGS_KEY: saved,
                },
            }
        ],
    }


class FakeHA:
    def __init__(self, states: dict[str, str]):
        self.states = dict(states)
        self.commands: list[tuple[str, bool]] = []

    def read(self, entity_id: str) -> dict:
        return {"entity_id": entity_id, "state": self.states.get(entity_id, "unavailable")}

    def switch(self, *, entity_id: str, desired_on: bool) -> dict:
        self.commands.append((entity_id, desired_on))
        self.states[entity_id] = "on" if desired_on else "off"
        return {"ok": True}


class HeatingReplay00011(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state.json"
        self.ha = FakeHA({key: row["state"] for key, row in FIXTURE["entities"].items()})
        self._valve_dir = heat.VALVE_DIR
        heat.VALVE_DIR = Path(self.tmp.name)

    def tearDown(self):
        heat.VALVE_DIR = self._valve_dir
        self.tmp.cleanup()

    def cycle(self, cloud, apply=True):
        return heat.cycle_once(
            identity=IDENTITY,
            cloud=cloud,
            read=self.ha.read,
            switch=self.ha.switch,
            apply=apply,
            now=NOW,
            state_path=self.state,
        )

    def test_recorded_states_match_inventory(self):
        self.assertEqual(FIXTURE["entities"]["sensor.owon_ths317_et_4"]["state"], "35.9")
        self.assertEqual(FIXTURE["entities"]["sensor.teplota_domu_teplota"]["state"], "22.8")
        self.assertEqual(FIXTURE["entities"]["switch.sonoff_mini_zbd"]["state"], "on")
        self.assertEqual(FIXTURE["entities"]["switch.tz3000_2iiimqs9_ts011f_4"]["state"], "unavailable")
        self.assertEqual(FIXTURE["inverter"]["stridac1.vykon_w"], 34)

    def test_disabled_heating_does_not_switch_recorded_relays(self):
        status = self.cycle(_cloud(enabled=False))
        self.assertEqual(status["reason"], "heating_disabled")
        self.assertEqual(self.ha.commands, [])
        self.assertEqual(self.ha.states["switch.sonoff_mini_zbd"], "on")

    def test_aku_below_constant_target_keeps_recorded_heating_on(self):
        status = self.cycle(_cloud(enabled=True))
        self.assertEqual(status["aku_temperature_c"], 35.9)
        self.assertEqual(status["aku_target_c"], 40.0)
        self.assertEqual(status["aku_desired"], "on")
        self.assertEqual(status["aku_reason"], "at_or_below_start")
        self.assertFalse(status["dhw_blocks_heating"])
        self.assertFalse(status["dhw_active"])
        self.assertEqual(status["blocks"]["tuv"], "stored_inactive")
        self.assertEqual(status["boiler_temperature_c"], 75.8)
        self.assertEqual(status["pump_reason"], "pump_unavailable")
        self.assertEqual(self.ha.commands, [])

    def test_aku_at_target_turns_recorded_heating_switch_off(self):
        self.ha.states["sensor.owon_ths317_et_4"] = "40.0"
        status = self.cycle(_cloud(enabled=True, settings={"aku_constant_target_c": 40}))
        self.assertEqual(status["aku_desired"], "off")
        self.assertEqual(status["aku_reason"], "target_reached")
        self.assertEqual(self.ha.commands, [("switch.sonoff_mini_zbd", False)])

    def test_equitherm_uses_outdoor_and_missing_dhw_does_not_block(self):
        curve = {str(point): 45 if point <= 0 else 35 for point in heat.CURVE_POINTS}
        cloud = _cloud(
            enabled=True,
            settings={
                "aku_mode": "equitherm",
                "aku_curve": curve,
                "outdoor_cache_c": -5,
                "outdoor_cache_utc": NOW.isoformat(),
            },
        )
        status = self.cycle(cloud)
        self.assertEqual(status["aku_target_c"], 45.0)
        self.assertEqual(status["aku_desired"], "on")
        self.assertFalse(status["mapping"]["dhw_switch_present"])
        self.assertFalse(status["dhw_blocks_heating"])

    def test_other_unit_is_ignored(self):
        status = heat.cycle_once(
            identity=OTHER,
            cloud=_cloud(enabled=True),
            read=self.ha.read,
            switch=self.ha.switch,
            apply=True,
            now=NOW,
            state_path=self.state,
        )
        self.assertEqual(status["reason"], "not_00011")
        self.assertEqual(self.ha.commands, [])

    def test_lacina_valve_law_opens_until_floor_max(self):
        cold = decide_three_point(
            supply_c=22.3,
            target_c=35.0,
            position_percent=16.8,
            pump_on=True,
        )
        self.assertEqual(cold["action"], "open")
        reached = decide_three_point(
            supply_c=35.2,
            target_c=35.0,
            position_percent=70.0,
            pump_on=True,
            target_reached=True,
        )
        self.assertEqual(reached["action"], "close")
        stopped = decide_three_point(
            supply_c=22.3,
            target_c=35.0,
            position_percent=16.8,
            pump_on=False,
        )
        self.assertEqual(stopped["action"], "hold")
        self.assertEqual(stopped["reason"], "pump_off")

    def test_recorded_pump_unavailable_does_not_move_valve_or_pump(self):
        cloud = _cloud(enabled=True, valve=True)
        status = self.cycle(cloud)
        self.assertEqual(status["pump_reason"], "pump_unavailable")
        self.assertEqual(status["valve_reason"], "valve_mapping_incomplete")
        self.assertEqual(self.ha.commands, [])
        self.assertEqual(FIXTURE["inverter"]["pv1.napeti_v"], 3.6)
        self.assertEqual(FIXTURE["entities"]["sensor.owon_ths317_et_3"]["state"], "75.8")

    def test_lacina_valve_opens_when_floor_is_below_max_and_pump_is_on(self):
        self.ha.states["switch.tz3000_2iiimqs9_ts011f_4"] = "on"
        self.ha.states["sensor.teplota_domu_teplota"] = "21.0"
        self.ha.states["sensor.floor_replay_only"] = "22.3"
        self.ha.states["switch.servo_open_replay_only"] = "off"
        self.ha.states["switch.servo_close_replay_only"] = "off"
        cloud = _cloud(enabled=True, valve=True)
        universal = cloud["module_runtime_configurations"][0]["configuration"][
            "f57_00011_universal_mapping_v1"
        ]
        universal["servo_open"] = "switch.servo_open_replay_only"
        universal["servo_close"] = "switch.servo_close_replay_only"
        universal["heating_temperature"] = "sensor.floor_replay_only"
        status = self.cycle(cloud)
        self.assertEqual(status["floor_c"], 22.3)
        self.assertEqual(status["valve_action"], "open")
        self.assertEqual(status["pump_desired"], "on")
        self.assertFalse(status["dhw_blocks_heating"])

    def test_heating_loop_does_not_name_inverter_registers(self):
        source = (APP / "heating_runtime_00011.py").read_text(encoding="utf-8")
        self.assertNotIn("write_register", source)
        self.assertNotIn("deye", source.lower())
        self.assertNotIn("00019", source)
        self.assertNotIn("00015", source)
        self.assertNotIn("f47_local_mixer_00013", source)
        self.assertNotIn("f114_", source)

    def test_deadband_keeps_recorded_heating_switch(self):
        self.ha.states["sensor.owon_ths317_et_4"] = "39.4"
        status = self.cycle(_cloud(enabled=True, settings={"aku_constant_target_c": 40, "aku_hysteresis_c": 1}))
        self.assertEqual(status["aku_reason"], "deadband_keep_confirmed_pair")
        self.assertEqual(status["aku_desired"], "on")
        self.assertEqual(self.ha.commands, [])

    def test_tuv_stays_stored_and_does_not_switch_boiler(self):
        status = self.cycle(_cloud(enabled=True))
        self.assertEqual(status["dhw_mode"], "comfort")
        self.assertEqual(status["dhw_target_c"], 50.0)
        self.assertFalse(status["dhw_active"])
        self.assertEqual(status["boiler_temperature_c"], 75.8)
        self.assertNotIn("switch.tz3000", "".join(cmd[0] for cmd in self.ha.commands))

    def test_disabled_heating_publishes_unknown_servo_without_switching(self):
        cloud = _cloud(enabled=False, valve=True, settings={"floor_max_c": 40})
        universal = cloud["module_runtime_configurations"][0]["configuration"][
            "f57_00011_universal_mapping_v1"
        ]
        universal["servo_open"] = "switch.sonoff_mini_zb2gs_spinac_2"
        universal["servo_close"] = "switch.sonoff_mini_zb2gs_spinac"
        universal["heating_temperature"] = "sensor.owon_ths317_et_7"
        status = self.cycle(cloud)
        self.assertEqual(status["reason"], "heating_disabled")
        self.assertEqual(status["floor_requested_c"], 40)
        self.assertEqual(status["aku_requested_c"], 40.0)
        self.assertEqual(status["aku_hysteresis_c"], 1.0)
        self.assertEqual(status["valve"]["stroke_seconds"], 120.0)
        self.assertEqual(status["valve"]["calibration_seconds"], 150.0)
        self.assertTrue(status["valve"]["position_unknown"])
        self.assertEqual(self.ha.commands, [])

    def test_00013_close_calibration_runs_only_when_heating_enabled(self):
        stamp = datetime.now(timezone.utc).isoformat()
        states = {
            "sensor.floor_replay_only": "22.3",
            "switch.servo_open_replay_only": "off",
            "switch.servo_close_replay_only": "off",
            "switch.tz3000_2iiimqs9_ts011f_4": "on",
        }
        writes = []

        def read(entity_id):
            return {
                "entity_id": entity_id,
                "state": states.get(entity_id, "unavailable"),
                "last_reported": stamp,
                "last_updated": stamp,
            }

        def switch(*, entity_id, desired_on):
            writes.append((entity_id, desired_on))
            states[entity_id] = "on" if desired_on else "off"
            return {"ok": True}

        def registry(entity_id):
            return "ha-" + entity_id

        def devices():
            return []

        sleeps = []

        def wait(seconds):
            sleeps.append(seconds)

        cloud = _cloud(enabled=True, valve=True, settings={"floor_max_c": 40})
        universal = cloud["module_runtime_configurations"][0]["configuration"][
            "f57_00011_universal_mapping_v1"
        ]
        universal["servo_open"] = "switch.servo_open_replay_only"
        universal["servo_close"] = "switch.servo_close_replay_only"
        universal["heating_temperature"] = "sensor.floor_replay_only"
        valve = heat._arm_valve(
            {
                "servo_open": "switch.servo_open_replay_only",
                "servo_close": "switch.servo_close_replay_only",
                "heating_temperature": "sensor.floor_replay_only",
                "pump_switch": "switch.tz3000_2iiimqs9_ts011f_4",
            },
            40.0,
        )
        self.assertEqual(valve.profile.stroke_seconds, 120.0)
        self.assertEqual(valve.profile.calibration_seconds, 150.0)
        queued = valve.request_calibration(
            identity={"device_uuid": heat.DEVICE_UUID},
            payload={
                "serial": heat.SERIAL,
                "mode": "local_calibrate_close_v1",
                "trigger": "manual",
            },
        )
        self.assertEqual(queued["action"], "calibration_queued")
        self.assertEqual(queued["duration_s"], 150.0)
        disabled = heat.mixer_tick(
            identity=IDENTITY,
            cloud=_cloud(enabled=False, valve=True, settings={"floor_max_c": 40}),
            read=read,
            switch=switch,
            registry=registry,
            devices=devices,
            wait=wait,
            sleep=wait,
        )
        self.assertEqual(disabled["reason"], "heating_disabled")
        self.assertEqual(writes, [])
        tick = heat.mixer_tick(
            identity=IDENTITY,
            cloud=cloud,
            read=read,
            switch=switch,
            registry=registry,
            devices=devices,
            wait=wait,
            sleep=wait,
        )
        self.assertEqual(tick["reason"], "calibration_close")
        self.assertTrue(any(abs(item - 150.0) < 1.0 or item >= 149.0 for item in sleeps))
        self.assertIn(("switch.servo_close_replay_only", True), writes)
        self.assertEqual(states["switch.servo_open_replay_only"], "off")
        self.assertEqual(states["switch.servo_close_replay_only"], "off")
        tele = heat.read_valve_telemetry(
            {
                "three_way_valve": True,
                "servo_open": "switch.servo_open_replay_only",
                "servo_close": "switch.servo_close_replay_only",
                "heating_temperature": "sensor.floor_replay_only",
                "pump_switch": "switch.tz3000_2iiimqs9_ts011f_4",
            }
        )
        self.assertTrue(tele["position_calibrated"])
        self.assertEqual(tele["position_percent"], 0.0)
        self.assertFalse(tele["calibration_active"])
        other = heat.mixer_tick(
            identity=OTHER,
            cloud=cloud,
            read=read,
            switch=switch,
            registry=registry,
            devices=devices,
            wait=wait,
        )
        self.assertEqual(other["reason"], "not_00011")


if __name__ == "__main__":
    unittest.main()
