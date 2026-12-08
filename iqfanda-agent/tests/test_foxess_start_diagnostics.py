"""F204: START-failure heartbeat telemetry; control behavior unchanged vs 0.1.202."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

APP = Path(__file__).resolve().parents[1] / "rootfs" / "app"
sys.path.insert(0, str(APP))

from foxess_start_diagnostics import (  # noqa: E402
    CODE_BLOCKED_SIGNATURE,
    CODE_FEATURE_PIN,
    CODE_FOREIGN_POWER,
    CODE_RECLAIM_RATE_LIMIT,
    classify_start_failure,
)
from manual_battery_runtime import LocalBatteryRuntime  # noqa: E402


@dataclass
class Result:
    action: str
    applied_power_w: int
    requested_power_w: int = 500
    verified: bool = True
    write_performed: bool = True


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 7, 22, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class Inverter:
    def __init__(self):
        self.calls = []
        self.start_error = None
        self.stop_error = None

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        action = kwargs["action"]
        if action == "auto" and self.stop_error:
            raise self.stop_error
        if action != "auto" and self.start_error:
            raise self.start_error
        power = (
            kwargs["allowed_charge_power_w"]
            if action == "charge_grid"
            else kwargs["allowed_discharge_power_w"]
        )
        return Result(action, 0 if action == "auto" else power)


class StartDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.path = root / "runtime.json"
        self.marker = root / "owner.json"
        self.reclaim = root / "reclaim.json"
        self.pin = root / "pin.json"
        self.clock = Clock()
        self.inverter = Inverter()
        self.config = {
            "module_runtime_configurations": [
                {
                    "module_key": "photovoltaic",
                    "manufacturer": "foxess",
                    "model": "H3-10.0-E",
                    "communicator_id": "usb-one",
                    "modbus_device_id": 247,
                    "communication_type": "rs485",
                }
            ]
        }
        self.registers = {
            "remote_enable_44000": 1,
            "remote_timeout_44001": 20804,
            "remote_active_power_w_44002": 0,
        }
        self.runtime = LocalBatteryRuntime(
            path=self.path,
            clock=self.clock,
            execute=self.inverter,
            config_loader=lambda: self.config,
            feature_guard=lambda: "feature-1",
            marker_path=self.marker,
            reclaim_path=self.reclaim,
            pin_path=self.pin,
            register_reader=lambda: dict(self.registers),
        )
        self.reclaim.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "owner": "tng_iq_fanda",
                    "profile_id": "foxess_h3_10_0_e",
                    "last_owned_auto_at": "2026-12-07T20:00:00+00:00",
                    "events": [],
                }
            ),
            encoding="utf-8",
        )
        self.pin.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "profiles": {
                        "foxess_h3_10_0_e": {
                            "status": "physically_verified",
                            "agent_version": "0.1.202",
                            "foxess_control_fingerprint": "a" * 64,
                            "evidence_id": "SYNTH",
                            "report_sha256": "b" * 64,
                            "runtime_fingerprint": "c" * 64,
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

    def payload(self, action="discharge_grid", manual=True, **extra):
        return {
            "action": action,
            "reason": "test",
            "manual_immediate_charge": manual,
            "control_source": "manual_immediate_charge" if manual else "spot",
            "requested_charge_power_w": 0,
            "allowed_charge_power_w": 0,
            "requested_discharge_power_w": 500 if action == "discharge_grid" else 0,
            "allowed_discharge_power_w": 500 if action == "discharge_grid" else 0,
            "target_soc_percent": 40,
            "minimum_discharge_soc_percent": 40,
            "current_soc_percent": 88,
            "battery_capacity_kwh": 20,
            "valid_until": (self.clock() + timedelta(seconds=180)).isoformat(),
            **extra,
        }

    def submit(self, **extra):
        return self.runtime.submit(
            payload=self.payload(**extra),
            command_id="cmd-1",
            cloud_config=self.config,
        )

    def test_classify_codes(self):
        self.assertEqual(
            classify_start_failure(
                "This battery request already ended locally; explicit STOP/new session is required."
            ),
            CODE_BLOCKED_SIGNATURE,
        )
        self.assertEqual(
            classify_start_failure(
                "Battery feature integrity: runtime differs from the physically verified pin"
            ),
            CODE_FEATURE_PIN,
        )
        self.assertEqual(
            classify_start_failure(
                "FoxESS remote control je aktivni mimo TNG IQ FANDA; driver jej neprevezme."
            ),
            CODE_FOREIGN_POWER,
        )
        self.assertEqual(
            classify_start_failure(
                "FoxESS idle remote reclaim je docasne omezen (prilis mnoho uvolneni za hodinu)."
            ),
            CODE_RECLAIM_RATE_LIMIT,
        )

    def _assert_diag(self, status: dict, code: str):
        self.assertEqual(status.get("last_start_rejection_reason"), code)
        err = status.get("last_start_error") or {}
        self.assertEqual(err.get("code"), code)
        self.assertTrue(err.get("message"))
        self.assertTrue(err.get("at"))
        diag = status.get("foxess_start_diagnostics") or {}
        self.assertEqual(diag.get("last_owned_auto_at"), "2026-12-07T20:00:00+00:00")
        self.assertEqual(diag.get("owner_marker", {}).get("present"), False)
        self.assertEqual(diag.get("pin", {}).get("pin_agent_version"), "0.1.202")
        self.assertTrue(diag.get("pin", {}).get("has_foxess_control_fingerprint"))
        self.assertEqual(diag.get("registers_status"), "ok")
        self.assertEqual(diag.get("registers", {}).get("remote_enable_44000"), 1)
        self.assertEqual(diag.get("registers", {}).get("remote_active_power_w_44002"), 0)
        # No secret material.
        blob = json.dumps(status)
        self.assertNotIn("a" * 64, blob)

    def test_feature_pin_failure_records_heartbeat_reason(self):
        self.runtime.feature_guard = lambda: (_ for _ in ()).throw(
            RuntimeError(
                "Battery feature integrity: runtime differs from the physically verified pin"
            )
        )
        with self.assertRaisesRegex(RuntimeError, "feature integrity"):
            self.submit()
        status = self.runtime.status()
        self._assert_diag(status, CODE_FEATURE_PIN)
        self.assertEqual([c["action"] for c in self.inverter.calls], [])

    def test_foreign_power_failure_records_heartbeat_reason(self):
        self.registers["remote_active_power_w_44002"] = 600
        self.inverter.start_error = RuntimeError(
            "FoxESS remote control je aktivni mimo TNG IQ FANDA; driver jej neprevezme."
        )
        with self.assertRaisesRegex(RuntimeError, "neprevezme"):
            self.submit()
        status = self.runtime.status()
        self.assertEqual(status.get("last_start_rejection_reason"), CODE_FOREIGN_POWER)
        diag = status.get("foxess_start_diagnostics") or {}
        self.assertEqual(diag.get("registers", {}).get("remote_active_power_w_44002"), 600)
        self.assertEqual(diag.get("pin", {}).get("pin_agent_version"), "0.1.202")
        # Control path still attempted AUTO cleanup after failed START.
        self.assertEqual(self.inverter.calls[-1]["action"], "auto")

    def test_rate_limit_failure_records_heartbeat_reason(self):
        self.inverter.start_error = RuntimeError(
            "FoxESS idle remote reclaim je docasne omezen (prilis mnoho uvolneni za hodinu)."
        )
        with self.assertRaisesRegex(RuntimeError, "docasne omezen"):
            self.submit()
        self._assert_diag(self.runtime.status(), CODE_RECLAIM_RATE_LIMIT)

    def test_blocked_signature_failure_records_heartbeat_reason(self):
        self.inverter.start_error = RuntimeError("mode write rejected")
        with self.assertRaisesRegex(RuntimeError, "mode write rejected"):
            self.submit()
        self.inverter.start_error = None
        with self.assertRaisesRegex(RuntimeError, "already ended locally"):
            self.submit()
        status = self.runtime.status()
        self._assert_diag(status, CODE_BLOCKED_SIGNATURE)
        self.assertTrue(status.get("blocked_signature_present"))

    def test_control_success_path_unchanged_and_has_diagnostics(self):
        result = self.submit()
        self.assertEqual(result["phase"], "local_battery_active")
        self.assertEqual(self.runtime.status()["state"], "active")
        self.assertEqual(self.inverter.calls[-1]["action"], "discharge_grid")
        status = self.runtime.status()
        diag = status["foxess_start_diagnostics"]
        self.assertEqual(diag["registers"]["remote_enable_44000"], 1)
        self.assertIsNone(status.get("last_start_error"))

    def test_f204_does_not_change_stop_or_reclaimable_backoff_semantics(self):
        self.submit()
        foreign = RuntimeError(
            "FoxESS AUTO neni potvrzeno: remote control je aktivni "
            "bez vlastnictvi TNG IQ FANDA; cizi rizeni nebude zmeneno."
        )
        self.inverter.stop_error = foreign
        with self.assertRaisesRegex(RuntimeError, "STOP is unverified"):
            self.runtime.submit(
                payload=self.payload("auto"),
                command_id="stop-1",
                cloud_config=self.config,
            )
        status = self.runtime.status()
        self.assertEqual(status["state"], "stop_pending")
        retry_at = datetime.fromisoformat(status["next_stop_retry_at"])
        self.assertEqual((retry_at - self.clock()).total_seconds(), 0)

    def test_regression_control_call_sequences_match_0_1_202(self):
        """Golden inverter action sequences: 0.1.202–0.1.204 share the F203 control path."""
        # Happy path: exactly one discharge_grid write, no AUTO.
        self.submit()
        self.assertEqual([c["action"] for c in self.inverter.calls], ["discharge_grid"])

        # Feature pin on a cold start: refuse before any inverter write (unchanged).
        self.setUp()
        self.runtime.feature_guard = lambda: (_ for _ in ()).throw(
            RuntimeError(
                "Battery feature integrity: runtime differs from the physically verified pin"
            )
        )
        with self.assertRaises(RuntimeError):
            self.submit()
        self.assertEqual([c["action"] for c in self.inverter.calls], [])

        # Driver START failure on a cold start: discharge then cleanup AUTO (unchanged).
        self.setUp()
        self.inverter.start_error = RuntimeError(
            "FoxESS remote control je aktivni mimo TNG IQ FANDA; driver jej neprevezme."
        )
        with self.assertRaises(RuntimeError):
            self.submit()
        self.assertEqual(
            [c["action"] for c in self.inverter.calls],
            ["discharge_grid", "auto"],
        )


if __name__ == "__main__":
    unittest.main()
