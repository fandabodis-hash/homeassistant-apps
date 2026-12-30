"""0.1.236 recovery: OTA entity diagnostics, watchdog, self-restart, house hold.

Replay patterns from Lacina 00013 (entity missing / version drift) and
fail-safe heating when room Zigbee goes unavailable.
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "rootfs" / "app"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class OtaEntityDiagnostics00013(unittest.TestCase):
    """Replay 00013 find_agent_update_entity failure modes."""

    def setUp(self):
        self.updater = _load(
            "agent_updater_0236",
            APP / "agent_updater.py",
        )
        self._version = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", delete=False
        )
        self._version.write("0.1.229\n")
        self._version.flush()
        self.updater.VERSION_PATH = Path(self._version.name)

    def tearDown(self):
        Path(self._version.name).unlink(missing_ok=True)

    def _entity(self, *, title: str, installed: str, latest: str = "0.1.236"):
        return {
            "entity_id": "update.tng_iq_fanda_agent",
            "state": "on",
            "attributes": {
                "title": title,
                "installed_version": installed,
                "latest_version": latest,
                "supported_features": 8,
                "in_progress": False,
            },
        }

    def test_missing_entity_message(self):
        with mock.patch.object(self.updater, "_get_update_states", return_value=[]):
            with self.assertRaises(self.updater.AgentUpdateError) as ctx:
                self.updater.find_agent_update_entity(current_version="0.1.229")
        self.assertIn("nebyla nalezena", str(ctx.exception))
        self.assertNotIn("version_drift", str(ctx.exception))

    def test_version_drift_message_still_triggers_supervisor_fallback_phrase(self):
        states = [
            self._entity(
                title="TNG IQ FANDA Agent",
                installed="0.1.228",
            )
        ]
        with mock.patch.object(self.updater, "_get_update_states", return_value=states):
            with self.assertRaises(self.updater.AgentUpdateError) as ctx:
                self.updater.find_agent_update_entity(current_version="0.1.229")
        message = str(ctx.exception)
        self.assertIn("nebyla nalezena", message)
        self.assertIn("version_drift", message)
        self.assertIn("0.1.228", message)

    def test_validate_waits_for_core_entity_and_does_not_self_update(self):
        self.updater.UPDATE_ENTITY_WAIT_SECONDS = 3
        calls = {"store": 0, "update": 0}
        clock = {"t": 0.0}

        def supervisor_request(**kwargs):
            path = kwargs["path"]
            if path == "/store/reload":
                calls["store"] += 1
                return {"result": "ok", "data": {}}
            if path.endswith("/update"):
                calls["update"] += 1
                raise AssertionError(path)
            raise AssertionError(path)

        with mock.patch.object(
            self.updater, "supervisor_request", side_effect=supervisor_request
        ), mock.patch.object(
            self.updater, "_get_update_states", return_value=[]
        ), mock.patch.object(
            self.updater, "_supervisor_token", return_value="token"
        ), mock.patch.object(
            self.updater.time, "monotonic", side_effect=lambda: clock["t"]
        ), mock.patch.object(
            self.updater.time, "sleep", side_effect=lambda seconds: clock.__setitem__("t", clock["t"] + float(seconds))
        ):
            with self.assertRaises(self.updater.AgentUpdateError) as ctx:
                self.updater.validate_update_target("0.1.236")

        self.assertGreaterEqual(calls["store"], 1)
        self.assertEqual(calls["update"], 0)
        self.assertIn("nebyla nalezena", str(ctx.exception))
        self.assertIn("Supervisor self-update se nepouzije", str(ctx.exception))


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.watchdog = _load("agent_watchdog_0236", APP / "agent_watchdog.py")
        self.watchdog.BOOT_PATH = root / "boot.json"
        self.watchdog.GOOD_PATH = root / "good.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_crash_loop_after_three_boots(self):
        base = datetime(2026, 12, 13, 14, 0, tzinfo=timezone.utc)
        self.watchdog.record_boot(installed_version="0.1.236", now=base)
        self.watchdog.record_boot(
            installed_version="0.1.236", now=base + timedelta(minutes=2)
        )
        third = self.watchdog.record_boot(
            installed_version="0.1.236", now=base + timedelta(minutes=4)
        )
        self.assertTrue(third["crash_loop"])
        snap = self.watchdog.health_snapshot()
        self.assertTrue(snap["crash_loop"])
        self.assertTrue(snap["capabilities"]["agent_self_restart"])

    def test_last_known_good_and_ota_failure(self):
        self.watchdog.mark_last_known_good(
            version="0.1.235",
            reason="ota_version_confirmed_after_restart",
            source_version="0.1.229",
        )
        self.watchdog.mark_ota_failure(
            installed_version="0.1.229",
            target_version="0.1.236",
            source_version="0.1.229",
            phase="update_timeout",
        )
        snap = self.watchdog.health_snapshot()
        self.assertEqual(snap["last_known_good_version"], "0.1.235")
        self.assertTrue(snap["ota_failed"])
        self.assertIn("Zálohy", snap["rollback_hint_cs"])


class AgentSelfRestartContract(unittest.TestCase):
    def setUp(self):
        self.mod = _load("agent_self_restart_0236", APP / "agent_self_restart.py")

    def test_rejects_bad_confirmation(self):
        device = str(uuid.uuid4())
        payload = {
            "serial_number": "F800711-TNG-00013",
            "device_uuid": device,
            "confirmation": "WRONG",
            "nonce": str(uuid.uuid4()),
            "expires_at": (
                datetime.now(timezone.utc) + timedelta(seconds=60)
            ).isoformat(),
            "source": "admin_portal",
        }
        with self.assertRaises(self.mod.AgentSelfRestartRejected):
            self.mod.check_request(
                cloud_identity={"device_uuid": device},
                manufacturing_serial="F800711-TNG-00013",
                command_id=str(uuid.uuid4()),
                payload=payload,
            )

    def test_accepts_valid_payload(self):
        device = str(uuid.uuid4())
        command_id = str(uuid.uuid4())
        nonce = str(uuid.uuid4())
        payload = {
            "serial_number": "F800711-TNG-00013",
            "device_uuid": device,
            "confirmation": "AGENT_SELF_RESTART",
            "nonce": nonce,
            "expires_at": (
                datetime.now(timezone.utc) + timedelta(seconds=90)
            ).isoformat(),
            "source": "admin_portal",
        }
        checked = self.mod.check_request(
            cloud_identity={"device_uuid": device},
            manufacturing_serial="F800711-TNG-00013",
            command_id=command_id,
            payload=payload,
        )
        self.assertEqual(checked["serial_number"], "F800711-TNG-00013")


class HouseSensorFailSafe(unittest.TestCase):
    """00013 R87: unavailable room must not kill last heat demand."""

    def setUp(self):
        self.pumps = _load("f47_pumps_0236", APP / "f47_local_pumps_00013.py")

    def test_room_unavailable_holds_previous_demand(self):
        demand, reason = self.pumps.decide_house_demand(
            room_c=None,
            target_c=23.0,
            hysteresis_c=0.2,
            previous_demand=True,
            sensor_ok=False,
            configured=True,
        )
        self.assertTrue(demand)
        self.assertEqual(reason, "house_sensor_hold")

    def test_room_unavailable_without_history_stays_unknown(self):
        demand, reason = self.pumps.decide_house_demand(
            room_c=None,
            target_c=23.0,
            hysteresis_c=0.2,
            previous_demand=None,
            sensor_ok=False,
            configured=True,
        )
        self.assertIsNone(demand)
        self.assertEqual(reason, "house_sensor_unavailable")

    def test_decide_r87_keeps_floor_on_when_room_offline_after_heat(self):
        house = {
            "configured": True,
            "mode": "constant",
            "constant_target_c": 23.0,
            "comfort_target_c": 23.0,
            "setback_target_c": 18.0,
            "hysteresis_c": 0.2,
            "weekly_schedule": [["setback"] * 24 for _ in range(7)],
        }
        decision = self.pumps.decide_r87(
            room_c=None,
            room_ok=False,
            fire_c=20.0,
            fire_ok=True,
            floor_c=35.0,
            floor_ok=True,
            house=house,
            fireplace={"on_c": 40.0, "off_c": 35.0},
            heating_allowed=True,
            floor_hot_limit_c=45.0,
            previous_house_demand=True,
            previous_fire_on=False,
        )
        self.assertTrue(decision["house_demand"])
        self.assertEqual(decision["house_reason"], "house_sensor_hold")
        self.assertTrue(decision["floor_pump"])


if __name__ == "__main__":
    unittest.main()
