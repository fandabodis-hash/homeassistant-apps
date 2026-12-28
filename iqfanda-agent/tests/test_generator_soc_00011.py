"""00011 SOC start/stop path. Replay uses the 12:51 Prague Rotek probe."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "rootfs" / "app"
sys.path.insert(0, str(APP))

import generator_soc_runtime_00011 as soc  # noqa: E402
from communication.rotek_ecu_rtg3_readonly import decode_readings  # noqa: E402


IDENTITY = {
    "device_uuid": soc.DEVICE_UUID,
    "site_id": soc.SITE_ID,
    "serial_number": soc.SERIAL,
}
OTHER = {
    "device_uuid": "648d4229-7c17-400f-bbed-ffe5ab04b844",
    "site_id": "980e5e5e-76b4-4cac-9b6c-1f31fa5fd6e1",
    "serial_number": "F800711-TNG-00019",
}
PROBE_1251 = {
    0: 1365,
    1: 0,
    9: 0,
    10: 0,
    14: 2048,
    15: 0,
    16: 0,
    17: 0,
    18: 0,
    19: 0,
    20: 0,
    21: 15,
    22: 0,
    23: 22,
    24: 125,
    25: 0,
    26: 0,
}


class GeneratorSoc00011Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        soc.CONFIG_PATH = root / "config.json"
        soc.STATE_PATH = root / "state.json"
        soc.PROBE_CACHE_PATH = root / "probe.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_capability_only_on_00011(self):
        state = soc.attach_capability({}, IDENTITY)
        self.assertTrue(state["agent_capabilities"][soc.CAPABILITY])
        other = soc.attach_capability({}, OTHER)
        self.assertNotIn("agent_capabilities", other)

    def test_saving_switch_and_thresholds_stays_disarmed(self):
        saved = soc.save_disarmed_config(
            {
                "dry_contact": {
                    "ieee": "40:30:59:ff:fe:bc:d4:a8",
                    "entity_id": "switch.tz3000_2iiimqs9_ts011f_5",
                    "declared_dry_contact": True,
                },
                "soc_settings": {
                    "start_soc_percent": 20,
                    "stop_soc_percent": 80,
                    "requested_enabled": True,
                },
                "runtime_armed": True,
                "control_enabled": True,
            }
        )
        self.assertFalse(saved["runtime_armed"])
        self.assertFalse(saved["control_enabled"])
        self.assertFalse(saved["automatic_control_enabled"])
        self.assertFalse(soc.live_armed(saved))
        self.assertEqual(saved["entity_id"], "switch.tz3000_2iiimqs9_ts011f_5")

    def test_config_command_does_not_switch_or_start(self):
        results = []

        def submit(**kwargs):
            results.append(kwargs)

        soc.execute_generator_soc_config(
            identity=IDENTITY,
            command_id="cmd-1",
            command_payload={
                "entity_id": "switch.tz3000_2iiimqs9_ts011f_5",
                "ieee": "40:30:59:ff:fe:bc:d4:a8",
                "declared_dry_contact": True,
                "requested_enabled": True,
                "runtime_armed": True,
            },
            submit_result=submit,
            config_path=soc.CONFIG_PATH,
        )
        self.assertEqual(results[0]["status"], "succeeded")
        self.assertFalse(results[0]["result"]["zigbee_switched"])
        self.assertFalse(results[0]["result"]["generator_started"])
        self.assertFalse(results[0]["result"]["runtime_armed"])
        self.assertFalse(results[0]["result"]["register_200_written"])

    def test_other_identity_is_rejected(self):
        results = []
        soc.execute_generator_soc_config(
            identity=OTHER,
            command_id="cmd-2",
            command_payload={"entity_id": "switch.x"},
            submit_result=lambda **kwargs: results.append(kwargs),
        )
        self.assertEqual(results[0]["status"], "failed")
        self.assertEqual(results[0]["result"]["reason"], "IDENTITY_MISMATCH")

    def test_1251_replay_disarmed_does_not_start_on_low_soc(self):
        telemetry = decode_readings(PROBE_1251)
        self.assertEqual(telemetry["coolant_temperature_c"], 15)
        self.assertEqual(telemetry["oil_pressure_bar"], 0.0)
        self.assertEqual(telemetry["fuel_level_percent"], 22)
        self.assertEqual(telemetry["rpm"], 0)
        self.assertEqual(telemetry["total_electric_energy_kwh"], 136.5)
        self.assertFalse(telemetry["engine_running"])
        soc.cache_probe_result({"telemetry": telemetry})
        soc.save_disarmed_config(
            {
                "entity_id": "switch.tz3000_2iiimqs9_ts011f_5",
                "ieee": "40:30:59:ff:fe:bc:d4:a8",
                "declared_dry_contact": True,
                "start_soc_percent": 30,
                "stop_soc_percent": 80,
                "requested_enabled": True,
            }
        )
        switched = []
        applied = soc.run_once(
            identity=IDENTITY,
            soc_reader=lambda: (18.0, True),
            engine_reader=soc.last_engine_running,
            switch_reader=lambda _entity: False,
            switch=lambda entity, on: switched.append((entity, on)),
        )
        self.assertEqual(applied["reason"], "AWAITING_PHYSICAL_COMMISSIONING")
        self.assertFalse(applied["zigbee_switched"])
        self.assertFalse(applied["generator_started"])
        self.assertEqual(switched, [])

    def test_armed_path_starts_and_stops_only_when_commissioned(self):
        armed = {
            "runtime_armed": True,
            "automatic_control_enabled": True,
            "control_enabled": True,
            "wiring_verified": True,
            "fail_safe_verified": True,
            "declared_dry_contact": True,
            "requested_enabled": True,
            "start_soc_percent": 30,
            "stop_soc_percent": 80,
            "confirmation_seconds": 30,
            "min_run_minutes": 10,
            "min_stop_minutes": 5,
            "ieee": "40:30:59:ff:fe:bc:d4:a8",
            "entity_id": "switch.tz3000_2iiimqs9_ts011f_5",
        }
        now = datetime(2026, 12, 26, 12, 51, tzinfo=timezone.utc)
        start = soc.decide(
            config=armed,
            soc_percent=18.0,
            soc_fresh=True,
            engine_running=False,
            switch_on=False,
            now=now + timedelta(seconds=40),
            runtime={"below_since": now.isoformat()},
        )
        self.assertEqual(start["action"], "start")
        switched = []
        applied = soc.apply_decision(
            start,
            config=armed,
            switch=lambda entity, on: switched.append((entity, on)),
        )
        self.assertTrue(applied["zigbee_switched"])
        self.assertEqual(switched, [("switch.tz3000_2iiimqs9_ts011f_5", True)])
        stop = soc.decide(
            config=armed,
            soc_percent=85.0,
            soc_fresh=True,
            engine_running=True,
            switch_on=True,
            now=now + timedelta(minutes=20),
            runtime={
                "above_since": (now + timedelta(minutes=19)).isoformat(),
                "last_start_at": now.isoformat(),
            },
        )
        self.assertEqual(stop["action"], "stop")
        stale = soc.decide(
            config=armed,
            soc_percent=None,
            soc_fresh=False,
            engine_running=True,
            switch_on=True,
            now=now,
            runtime={},
        )
        self.assertEqual(stale["reason"], "FAIL_SAFE_SOC_STALE")
        self.assertEqual(stale["target_state"], "off")

    def test_unverified_wiring_cannot_actuate_even_if_armed_flags_are_partial(self):
        partial = {
            "runtime_armed": True,
            "automatic_control_enabled": True,
            "control_enabled": True,
            "wiring_verified": False,
            "fail_safe_verified": False,
            "declared_dry_contact": True,
            "requested_enabled": True,
            "entity_id": "switch.tz3000_2iiimqs9_ts011f_5",
            "ieee": "40:30:59:ff:fe:bc:d4:a8",
            "start_soc_percent": 20,
            "stop_soc_percent": 80,
        }
        decision = soc.decide(
            config=partial,
            soc_percent=10.0,
            soc_fresh=True,
            engine_running=False,
            switch_on=False,
            now=datetime.now(timezone.utc),
            runtime={},
        )
        self.assertFalse(decision["actuate"])
        applied = soc.apply_decision(
            {"actuate": True, "target_state": "on"},
            config=partial,
            switch=lambda *_args: (_ for _ in ()).throw(RuntimeError("must not switch")),
        )
        self.assertFalse(applied["zigbee_switched"])

    def test_version_is_0_1_258(self):
        self.assertEqual((APP / "VERSION").read_text().strip(), "0.1.258")
        source = (APP / "command_worker.py").read_text(encoding="utf-8")
        self.assertIn("generator_soc_config", source)
        self.assertIn("generator_modbus_probe", source)

    def _armed(self, **extra):
        cfg = {
            "runtime_armed": True,
            "automatic_control_enabled": True,
            "control_enabled": True,
            "wiring_verified": True,
            "fail_safe_verified": True,
            "declared_dry_contact": True,
            "requested_enabled": True,
            "start_soc_percent": 90,
            "stop_soc_percent": 95,
            "confirmation_seconds": 240,
            "min_run_minutes": 10,
            "min_stop_minutes": 5,
            "max_run_minutes": 30,
            "ieee": "40:30:59:ff:fe:bc:d4:a8",
            "entity_id": "switch.tz3000_2iiimqs9_ts011f_5",
        }
        cfg.update(extra)
        return cfg

    def test_manual_start_ignores_soc_and_stops_at_max_run(self):
        now = datetime(2026, 12, 27, 20, 14, tzinfo=timezone.utc)
        armed = self._armed(manual_start_requested=True, requested_enabled=False)
        start = soc.decide(
            config=armed,
            soc_percent=96.0,
            soc_fresh=True,
            engine_running=False,
            switch_on=False,
            now=now,
            runtime={},
        )
        self.assertEqual(start["reason"], "MANUAL_START")
        self.assertEqual(start["mode"], "manual")
        self.assertTrue(start["actuate"])
        switched = []
        applied = soc.apply_decision(
            start,
            config=armed,
            switch=lambda entity, on: switched.append((entity, on)),
        )
        self.assertTrue(applied["zigbee_switched"])
        self.assertEqual(switched, [("switch.tz3000_2iiimqs9_ts011f_5", True)])
        hold = soc.decide(
            config=self._armed(requested_enabled=False),
            soc_percent=96.0,
            soc_fresh=True,
            engine_running=True,
            switch_on=True,
            now=now + timedelta(minutes=10),
            runtime={"manual_active": True, "manual_started_at": now.isoformat()},
        )
        self.assertEqual(hold["reason"], "MANUAL_RUN")
        self.assertFalse(hold["actuate"])
        stop = soc.decide(
            config=self._armed(requested_enabled=False),
            soc_percent=96.0,
            soc_fresh=True,
            engine_running=True,
            switch_on=True,
            now=now + timedelta(minutes=30),
            runtime={"manual_active": True, "manual_started_at": now.isoformat()},
        )
        self.assertEqual(stop["reason"], "MANUAL_MAX_RUN")
        self.assertEqual(stop["target_state"], "off")

    def test_manual_start_keeps_cooldown_after_stop(self):
        now = datetime(2026, 12, 27, 20, 14, tzinfo=timezone.utc)
        blocked = soc.decide(
            config=self._armed(manual_start_requested=True),
            soc_percent=40.0,
            soc_fresh=True,
            engine_running=False,
            switch_on=False,
            now=now + timedelta(minutes=2),
            runtime={"last_stop_at": now.isoformat()},
        )
        self.assertEqual(blocked["reason"], "MIN_STOP")
        self.assertFalse(blocked["actuate"])

    def test_sonoff_is_never_used(self):
        decision = soc.decide(
            config=self._armed(entity_id="switch.sonoff_mini_zbd", manual_start_requested=True),
            soc_percent=10.0,
            soc_fresh=True,
            engine_running=False,
            switch_on=False,
            now=datetime.now(timezone.utc),
            runtime={},
        )
        self.assertFalse(decision["actuate"])
        self.assertEqual(decision["reason"], "DRY_CONTACT_NOT_ASSIGNED")
        foreign = soc.decide(
            config=self._armed(entity_id="switch.other_relay", manual_start_requested=True),
            soc_percent=10.0,
            soc_fresh=True,
            engine_running=False,
            switch_on=False,
            now=datetime.now(timezone.utc),
            runtime={},
        )
        self.assertFalse(foreign["actuate"])
        self.assertEqual(foreign["reason"], "DRY_CONTACT_NOT_ASSIGNED")

    def test_disarmed_manual_request_does_not_switch(self):
        soc.save_disarmed_config(
            {
                "entity_id": "switch.tz3000_2iiimqs9_ts011f_5",
                "ieee": "40:30:59:ff:fe:bc:d4:a8",
                "declared_dry_contact": True,
                "start_soc_percent": 90,
                "stop_soc_percent": 95,
                "manual_control": {
                    "max_run_minutes": 30,
                    "start_requested": True,
                },
                "runtime_armed": True,
                "control_enabled": True,
            }
        )
        switched = []
        applied = soc.run_once(
            identity=IDENTITY,
            soc_reader=lambda: (96.0, True),
            engine_reader=lambda: False,
            switch_reader=lambda _entity: False,
            switch=lambda entity, on: switched.append((entity, on)),
        )
        self.assertEqual(applied["reason"], "AWAITING_PHYSICAL_COMMISSIONING")
        self.assertFalse(applied["zigbee_switched"])
        self.assertEqual(switched, [])
        saved = soc.load_config()
        self.assertEqual(saved["max_run_minutes"], 30)
        self.assertTrue(saved["manual_start_requested"])
        self.assertFalse(saved["runtime_armed"])

    def test_2114_switch_motor_replay_manual_and_automatic(self):
        """Replay Fando 21:14: switch on starts the motor, switch off stops after cooldown."""
        telemetry = decode_readings(PROBE_1251)
        self.assertFalse(telemetry["engine_running"])
        motor = {
            "switch_on": False,
            "rpm": 0,
            "engine_running": False,
            "cooldown_until": None,
        }
        switched = []

        def set_switch(entity, on):
            self.assertEqual(entity, "switch.tz3000_2iiimqs9_ts011f_5")
            switched.append(on)
            motor["switch_on"] = on
            if on:
                motor["rpm"] = 1500
                motor["engine_running"] = True
                motor["cooldown_until"] = None
            else:
                motor["cooldown_until"] = "cooling"

        def tick_cooldown():
            if motor["cooldown_until"] == "cooling" and not motor["switch_on"]:
                motor["rpm"] = 0
                motor["engine_running"] = False
                motor["cooldown_until"] = None

        now = datetime(2026, 12, 27, 20, 14, tzinfo=timezone.utc)
        armed = self._armed(manual_start_requested=True)
        start = soc.decide(
            config=armed,
            soc_percent=96.0,
            soc_fresh=False,
            engine_running=motor["engine_running"],
            switch_on=motor["switch_on"],
            now=now,
            runtime={},
        )
        applied = soc.apply_decision(start, config=armed, switch=set_switch)
        self.assertTrue(applied["zigbee_switched"])
        self.assertTrue(motor["engine_running"])
        self.assertEqual(motor["rpm"], 1500)
        stop = soc.decide(
            config=self._armed(),
            soc_percent=96.0,
            soc_fresh=True,
            engine_running=motor["engine_running"],
            switch_on=motor["switch_on"],
            now=now + timedelta(minutes=30),
            runtime={"manual_active": True, "manual_started_at": now.isoformat()},
        )
        applied = soc.apply_decision(stop, config=self._armed(), switch=set_switch)
        self.assertTrue(applied["zigbee_switched"])
        self.assertFalse(motor["switch_on"])
        self.assertTrue(motor["engine_running"])
        tick_cooldown()
        self.assertFalse(motor["engine_running"])
        self.assertEqual(motor["rpm"], 0)
        auto = soc.decide(
            config=self._armed(),
            soc_percent=89.0,
            soc_fresh=True,
            engine_running=False,
            switch_on=False,
            now=now + timedelta(minutes=40),
            runtime={
                "below_since": (now + timedelta(minutes=35)).isoformat(),
                "last_stop_at": (now + timedelta(minutes=30)).isoformat(),
            },
        )
        self.assertEqual(auto["reason"], "SOC_START")
        self.assertEqual(switched, [True, False])


if __name__ == "__main__":
    unittest.main()
