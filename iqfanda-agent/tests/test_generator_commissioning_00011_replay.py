"""Replay 00011 commissioning with recorded unit data and a simulated generator.

The initial switch state comes from the read-only 00011 check on 27 Dec 2026
at 21:08 Prague. SOC 81% and thresholds 82/87% are from the 23:52 portal view.
Subsequent charging, cooling and communication failures are simulated.
"""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import types
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
APP = TESTS.parent / "rootfs" / "app"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(TESTS))

import generator_soc_runtime_00011 as soc  # noqa: E402
from communication import rotek_ecu_rtg3_readonly as rotek  # noqa: E402
from rotek_ecu_rtu_replay import RUNNING_REGISTERS, replay_probe  # noqa: E402
from test_rotek_00011_readonly import BASE, COMM, HUB  # noqa: E402

LOG = json.loads(
    (TESTS / "fixtures" / "00011-generator-readonly-20261227.json").read_text(encoding="utf-8")
)
PROBE_1251 = {
    0: 1365, 1: 0, 9: 0, 10: 0, 14: 2048, 15: 0, 16: 0, 17: 0, 18: 0,
    19: 0, 20: 0, 21: 15, 22: 0, 23: 22, 24: 125, 25: 0, 26: 0,
}
IDENTITY = {
    "device_uuid": LOG["unit_uuid"],
    "site_id": LOG["site_id"],
    "serial_number": LOG["unit_serial"],
}
OTHER = {
    "device_uuid": "648d4229-7c17-400f-bbed-ffe5ab04b844",
    "site_id": "980e5e5e-76b4-4cac-9b6c-1f31fa5fd6e1",
    "serial_number": "F800711-TNG-00019",
}


class GeneratorCommissioningReplay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.now = datetime(2026, 12, 27, 22, 52, tzinfo=timezone.utc)
        self.version = (APP / "VERSION").read_text().strip()
        observation = LOG["later_portal_observation"]
        self.soc = observation["soc_percent"]
        self.quality = "good"
        self.switch = LOG["live"]["option_switch_state"]
        self.available = LOG["live"]["option_available"]
        self.engine = False
        self.cooling_until = None
        self.writes = []
        self.modbus_frames = []

        zigbee = types.ModuleType("zigbee_manager")
        zigbee.get_entity_state = self.get_entity_state
        zigbee.call_binary_power_output_service = self.set_output
        device_config = types.ModuleType("device_config")
        device_config.load_cached_cloud_config = lambda: {"modules": ["battery"]}
        telemetry = types.ModuleType("telemetrie_modulu")
        telemetry.najdi_baterie_runtime = lambda cloud: {"module": "battery"}
        pylontech = types.ModuleType("communication.pylontech_us5000")
        pylontech.read_pylontech_snapshot = lambda runtime: {
            "entities": [{
                "entity_key": "baterie.soc",
                "category": "baterie",
                "name": "SOC baterie",
                "value": self.soc,
                "unit": "%",
                "value_type": "number",
                "quality": self.quality,
                "source_address": None,
                "attributes": {"aggregation": "minimum"},
            }]
        }
        import communication

        patches = [
            mock.patch.object(soc, "CONFIG_PATH", root / "config.json"),
            mock.patch.object(soc, "STATE_PATH", root / "state.json"),
            mock.patch.object(soc, "PROBE_CACHE_PATH", root / "probe.json"),
            mock.patch.object(soc, "_now", side_effect=lambda: self.now),
            mock.patch.object(soc, "_agent_version", side_effect=lambda: self.version),
            mock.patch.dict(sys.modules, {
                "zigbee_manager": zigbee,
                "device_config": device_config,
                "telemetrie_modulu": telemetry,
                "communication.pylontech_us5000": pylontech,
            }),
            mock.patch.object(communication, "pylontech_us5000", pylontech, create=True),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

        self.dry = {
            "ieee": LOG["live"]["selected_ieee"],
            "entity_id": LOG["live"]["selected_entity"],
            "declared_dry_contact": LOG["live"]["declared_dry_contact"],
        }
        self.settings = {
            "start_soc_percent": observation["start_soc_percent"],
            "stop_soc_percent": observation["stop_soc_percent"],
            "confirmation_seconds": 240,
            "min_run_minutes": 10,
            "min_stop_minutes": 5,
            "requested_enabled": True,
        }
        self.cid = str(uuid.uuid4())
        # Agent 0.1.257 persisted settings with a stale manual request.
        legacy = dict(soc.DEFAULT_CONFIG)
        legacy.update(self.settings)
        legacy.update(
            entity_id=self.dry["entity_id"], ieee=self.dry["ieee"],
            declared_dry_contact=True, max_run_minutes=30,
            manual_start_requested=True,
        )
        soc._write_json(soc.CONFIG_PATH, legacy)
        self.probe()

    def get_entity_state(self, entity_id):
        self.assertEqual(entity_id, LOG["entity_id"])
        return {"entity_id": entity_id, "state": self.switch if self.available else "unavailable"}

    def set_output(self, *, entity_id, desired_on):
        self.assertEqual(entity_id, LOG["entity_id"])
        self.assertNotEqual(entity_id, LOG["forbidden_entity"])
        if not self.available:
            raise RuntimeError("Zigbee unavailable")
        self.writes.append(bool(desired_on))
        self.switch = "on" if desired_on else "off"
        if desired_on:
            self.engine = True
            self.cooling_until = None
        elif self.engine:
            # The recorded 21:14 observation: opening the contact stops the
            # motor after its cooldown.
            self.cooling_until = self.now + timedelta(seconds=60)
        return {"ok": True}

    def probe(self):
        registers = RUNNING_REGISTERS if self.engine else PROBE_1251
        result, ecu = replay_probe(rotek, BASE, [COMM, HUB], registers)
        try:
            self.modbus_frames.extend(ecu.requests)
        finally:
            ecu.close()
        self.assertTrue(result["read_only"])
        self.assertFalse(result["write_performed"])
        soc.cache_probe_result(result)
        return result

    def tearDown(self):
        for frame in self.modbus_frames:
            self.assertEqual(frame[1], 3)
            start = (frame[2] << 8) | frame[3]
            count = (frame[4] << 8) | frame[5]
            self.assertFalse(start <= 200 < start + count)

    def payload(self, action, **extra):
        data = {
            "action": action,
            "serial_number": IDENTITY["serial_number"],
            "device_uuid": IDENTITY["device_uuid"],
            "site_id": IDENTITY["site_id"],
            "commissioning_id": self.cid,
        }
        if action != "disable":
            data.update(
                expires_at=(self.now + timedelta(seconds=120)).isoformat(),
                dry_contact=copy.deepcopy(self.dry),
                soc_settings=copy.deepcopy(self.settings),
                max_run_minutes=30,
            )
        if action == "enable":
            data.update(confirmed=True, wiring_verified=True, fail_safe_verified=True)
        data.update(extra)
        return data

    def deliver(self, payload, *, identity=IDENTITY, success=True):
        results = []
        soc.execute_generator_soc_commission(
            identity=identity,
            command_id=str(uuid.uuid4()),
            command_payload=json.loads(json.dumps(payload)),
            submit_result=lambda **kwargs: results.append(kwargs),
        )
        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertEqual(result["status"], "succeeded" if success else "failed", result)
        self.assertFalse(result["result"].get("register_200_written", False))
        return result

    def enable(self, automatic=True):
        self.settings["requested_enabled"] = automatic
        return self.deliver(self.payload("enable"))

    def manual(self, action, **extra):
        request = {
            "id": str(uuid.uuid4()),
            "action": action,
            "expires_at": (self.now + timedelta(seconds=120)).isoformat(),
        }
        payload = self.payload("sync", manual_request=request, **extra)
        self.deliver(payload)
        return payload

    def tick(self, seconds=0, *, probe=True):
        self.now += timedelta(seconds=seconds)
        if self.cooling_until is not None and self.now >= self.cooling_until:
            self.engine = False
            self.cooling_until = None
        if probe:
            soc.cache_probe_result({"telemetry": rotek.decode_readings(
                RUNNING_REGISTERS if self.engine else PROBE_1251
            )})
        return soc.run_once(identity=IDENTITY)

    def start_automatic(self):
        self.enable()
        self.assertEqual(self.tick()["reason"], "CONFIRMING_START")
        self.assertEqual(self.tick(239)["reason"], "CONFIRMING_START")
        self.assertEqual(self.writes, [])
        self.assertEqual(self.tick(1)["reason"], "SOC_START")
        self.assertEqual(self.writes, [True])

    def test_entity_key_soc_at_or_below_start_reaches_soc_start(self):
        snapshot = {
            "entity_key": "baterie.soc",
            "value": self.soc,
            "quality": self.quality,
        }
        self.assertNotIn("key", snapshot)
        self.soc = 73
        self.settings["start_soc_percent"] = 81
        self.settings["stop_soc_percent"] = 86
        self.enable()
        self.assertEqual(self.tick()["reason"], "CONFIRMING_START")
        self.assertEqual(self.tick(239)["reason"], "CONFIRMING_START")
        self.assertEqual(self.writes, [])
        self.assertEqual(self.tick(1)["reason"], "SOC_START")
        self.assertEqual(self.writes, [True])
        self.assertFalse(soc.public_status()["register_200_written"])

    def test_upgrade_and_enable_clear_stale_requests(self):
        soc.initialize_after_upgrade()
        self.assertFalse(soc.load_config()["manual_start_requested"])
        self.assertFalse(soc.public_status()["runtime_armed"])
        for _ in range(3):
            self.tick(300)
        self.assertEqual(self.writes, [])

        # Even a request saved after the upgrade is cleared by explicit enabling.
        soc.save_disarmed_config({
            "dry_contact": self.dry,
            "soc_settings": self.settings,
            "manual_control": {"start_requested": True, "max_run_minutes": 30},
        })
        self.assertTrue(soc.load_config()["manual_start_requested"])
        self.enable(automatic=False)
        cfg = soc.load_config()
        self.assertTrue(soc.manual_live_armed(cfg))
        self.assertFalse(cfg["manual_start_requested"])
        self.assertFalse(cfg["manual_stop_requested"])
        self.tick()
        self.tick(600)
        self.assertEqual(self.writes, [])
        self.probe()

    def test_fresh_install_and_legacy_flags_remain_off(self):
        soc.CONFIG_PATH.unlink()
        soc.initialize_after_upgrade()
        self.tick()
        self.assertFalse(soc.public_status()["runtime_armed"])
        legacy = dict(soc.DEFAULT_CONFIG)
        legacy.update(self.settings)
        legacy.update(
            entity_id=self.dry["entity_id"], ieee=self.dry["ieee"],
            declared_dry_contact=True, runtime_armed=True, control_enabled=True,
            automatic_control_enabled=True, wiring_verified=True, fail_safe_verified=True,
        )
        soc._write_json(soc.CONFIG_PATH, legacy)
        self.assertFalse(soc.public_status()["runtime_armed"])
        soc.initialize_after_upgrade()
        self.tick()
        self.tick(600)
        self.assertEqual(self.writes, [])

    def test_automatic_cycle_and_stale_battery_reading(self):
        soc.initialize_after_upgrade()
        self.start_automatic()
        self.assertTrue(self.probe()["telemetry"]["engine_running"])
        self.soc = 85
        self.assertEqual(self.tick(300)["reason"], "HOLD")
        self.soc = 87
        self.assertEqual(self.tick(300)["reason"], "CONFIRMING_STOP")
        self.assertEqual(self.tick(240)["reason"], "SOC_STOP")
        self.assertEqual(self.writes, [True, False])
        self.assertTrue(self.engine)
        self.tick(60)
        self.assertFalse(self.probe()["telemetry"]["engine_running"])

        self.soc = 82
        first = self.tick(300)
        if first["reason"] == "CONFIRMING_START":
            self.assertEqual(self.tick(240)["reason"], "SOC_START")
        else:
            self.assertEqual(first["reason"], "SOC_START")
        self.assertEqual(self.switch, "on")
        self.quality = "stale"
        self.assertEqual(self.tick(5)["reason"], "FAIL_SAFE_SOC_STALE")
        self.assertEqual(self.writes, [True, False, True, False])
        self.tick(600)
        self.assertEqual(self.writes, [True, False, True, False])
        self.assertTrue(soc.public_status()["automatic_control_enabled"])

    def test_manual_run_ignores_soc_and_stops_after_configured_time(self):
        self.soc = 96
        self.enable(automatic=False)
        self.quality = "stale"
        request = self.manual("start", max_run_minutes=20)
        self.assertEqual(self.tick()["reason"], "MANUAL_START")
        self.assertEqual(self.tick(19 * 60)["reason"], "MANUAL_RUN")
        # Re-saving settings preserves commissioning and the running timer.
        self.deliver(self.payload("sync", max_run_minutes=20))
        self.assertEqual(soc.public_status()["commissioning_id"], self.cid)
        self.assertEqual(self.tick(60)["reason"], "MANUAL_MAX_RUN")
        self.assertEqual(self.writes, [True, False])
        self.tick(600)
        self.assertEqual(self.writes, [True, False])
        self.deliver(request, success=False)  # expired duplicate

        self.manual("start")
        self.assertEqual(self.tick()["reason"], "MANUAL_START")
        self.manual("stop")
        self.assertEqual(self.tick(5)["reason"], "MANUAL_STOP")
        self.assertEqual(self.writes, [True, False, True, False])
        self.assertTrue(soc.public_status()["runtime_armed"])

    def test_manual_start_during_automatic_run_is_time_limited(self):
        self.start_automatic()
        self.manual("start")
        self.assertEqual(self.tick(5)["reason"], "MANUAL_ADOPTED")
        self.soc = 90
        self.assertEqual(self.tick(29 * 60)["reason"], "MANUAL_RUN")
        self.assertEqual(self.tick(60)["reason"], "MANUAL_MAX_RUN")
        self.assertEqual(self.writes, [True, False])

    def test_disable_retries_until_contact_is_confirmed_off(self):
        self.start_automatic()
        self.available = False
        failed = self.deliver(self.payload("disable"), success=False)
        self.assertEqual(failed["error_message"], "SAFE_STOP_PENDING")
        status = soc.public_status()
        self.assertFalse(status["runtime_armed"])
        self.assertTrue(status["pending_safe_stop"])
        self.assertEqual(self.tick(5)["reason"], "SAFE_STOP_PENDING")
        self.cid = str(uuid.uuid4())
        self.deliver(self.payload("enable"), success=False)
        self.available = True
        self.assertEqual(self.tick(5)["reason"], "CONTROL_DISABLED")
        self.assertEqual(self.switch, "off")
        self.assertFalse(soc.public_status()["pending_safe_stop"])
        self.tick(1200)
        self.assertEqual(self.writes, [True, False])

    def test_switch_changes_disarm_and_same_switch_preserves_control(self):
        self.start_automatic()
        self.settings["start_soc_percent"] = 80
        self.deliver(self.payload("sync", max_run_minutes=45))
        cfg = soc.load_config()
        self.assertTrue(soc.live_armed(cfg))
        self.assertEqual(cfg["start_soc_percent"], 80)
        self.assertEqual(cfg["max_run_minutes"], 45)
        changed = {
            "ieee": "00:00:00:00:00:00:00:01",
            "entity_id": LOG["forbidden_entity"],
            "declared_dry_contact": True,
        }
        result = self.deliver(self.payload("sync", dry_contact=changed))
        self.assertEqual(result["result"]["phase"], "disabled_switch_changed")
        self.assertEqual(self.writes, [True, False])
        self.assertFalse(soc.public_status()["runtime_armed"])
        self.deliver(self.payload("enable"), success=False)

    def test_next_upgrade_stops_generator_and_requires_new_enable(self):
        self.start_automatic()
        soc.initialize_after_upgrade()  # restart of the same version
        self.assertTrue(soc.public_status()["runtime_armed"])
        self.assertEqual(self.writes, [True])
        self.version = "0.1.999"
        self.assertFalse(soc.public_status()["runtime_armed"])
        self.deliver(self.payload("sync"), success=False)
        self.assertEqual(self.writes, [True, False])
        soc.initialize_after_upgrade()
        self.tick(1200)
        self.assertEqual(self.writes, [True, False])
        self.cid = str(uuid.uuid4())
        self.enable()
        self.assertTrue(soc.public_status()["runtime_armed"])

    def test_rejected_commands_never_switch(self):
        soc.initialize_after_upgrade()
        cases = [
            self.payload("enable", confirmed=False),
            self.payload("enable", wiring_verified=False),
            self.payload("enable", fail_safe_verified=False),
            self.payload("enable", expires_at=(self.now - timedelta(seconds=1)).isoformat()),
            self.payload("enable", dry_contact={
                **self.dry, "entity_id": LOG["forbidden_entity"],
            }),
            self.payload("enable", soc_settings={
                **self.settings, "start_soc_percent": 86, "stop_soc_percent": 87,
            }),
            self.payload("sync"),
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                self.deliver(payload, success=False)
        before = soc.CONFIG_PATH.read_bytes()
        self.deliver(self.payload("enable"), identity=OTHER, success=False)
        self.assertEqual(soc.CONFIG_PATH.read_bytes(), before)
        self.assertEqual(soc.run_once(identity=OTHER)["reason"], "IDENTITY_MISMATCH")
        self.assertNotIn("agent_capabilities", soc.attach_capability({}, OTHER))
        self.available = False
        self.deliver(self.payload("enable"), success=False)
        self.available = True
        self.assertEqual(self.writes, [])

        self.enable()
        self.available = False
        self.tick()
        self.assertEqual(self.tick(240)["reason"], "DRY_CONTACT_UNAVAILABLE")
        self.assertEqual(self.writes, [])
        self.probe()
        for change in ({"read_only": False}, {"control_enabled": True}):
            with self.assertRaises(rotek.RotekProbeError):
                rotek.validate_probe_input({**BASE, **change}, [COMM])
        self.assertNotIn(200, rotek.ALLOWED_ADDRESSES)


if __name__ == "__main__":
    unittest.main()
