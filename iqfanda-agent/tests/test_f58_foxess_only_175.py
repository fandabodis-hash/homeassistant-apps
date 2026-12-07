"""FoxESS-only 0.1.175 source acceptance, no Modbus/cloud writes.

Historical F58 seal tests remain meaningful on the dedicated 0.1.175 branch.
On later Agents they assert only the durable safety contracts that still apply,
and they document that F200 intentionally supersedes the Vaculik byte pin.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import unittest

APP = Path(__file__).resolve().parents[1] / "rootfs/app"
ADDON = APP.parent.parent
VERIFIED_VACULIK_FOXESS_BLOB = "680f9c89221dc9fc20d0408bf28c8637a367c7c5"
VERSION = (APP / "VERSION").read_text(encoding="utf-8").strip()


class FoxessOnly175Tests(unittest.TestCase):
    def test_vaculik_physically_working_168_driver_is_byte_identical(self):
        data = (APP / "communication/foxess_ems_controller.py").read_bytes()
        git_sha = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        if VERSION == "0.1.175":
            self.assertEqual(git_sha, VERIFIED_VACULIK_FOXESS_BLOB)
            return
        # F200 (0.1.199+) intentionally changes ownership reclaim while keeping
        # protocol-115 Vaculik write semantics. The sealed 175 blob remains the
        # historical baseline, not a forever fleet pin after F200.
        self.assertNotEqual(git_sha, VERIFIED_VACULIK_FOXESS_BLOB)
        source = data.decode("utf-8")
        self.assertIn("_reclaim_idle_unowned_remote", source)
        self.assertIn("IDLE_REMOTE_RECLAIM_PATH", source)

    def test_version_is_175_but_foxess_driver_is_not_a_new_protocol(self):
        if VERSION != "0.1.175":
            self.skipTest("F58 version pin applies only to the 0.1.175 seal branch")
        self.assertEqual((APP / "VERSION").read_text().strip(), "0.1.175")
        settings = (ADDON / "config.yaml").read_text()
        self.assertIn('version: "0.1.175"', settings)
        self.assertIn('software_version: "0.1.175"', settings)

    def test_no_new_ha_smartmeter_service_in_175_foxess_controls(self):
        # The installed FoxESS smart meter belongs to the inverter. This
        # release must not require new HA entities as an extra prerequisite.
        source = (APP / "manual_battery_runtime.py").read_text()
        self.assertNotIn("foxess_commissioning_grid_guard", source)
        self.assertNotIn("foxess_grid_commissioning_guard", source)

    def test_physical_pin_proof_is_never_auto_approved_or_deleted(self):
        source = (APP / "manual_battery_runtime.py").read_text()
        self.assertIn("O_EXCL", source)
        self.assertIn("prior_pins", source)
        self.assertIn("expected_previous_pin_sha256", source)
        self.assertIn("explicitly_approved", source)
        self.assertIn("foxess_control_fingerprint", source)

    def test_only_00007_can_be_commissioned_on_175(self):
        from communication.foxess_175_00007_commissioning import (
            require_foxess_175_pilot, PROTECTED_FOXESS_PILOT_UUID,
            ORIGINAL_00007_PIN_SHA256,
        )
        identity = {"device_uuid": PROTECTED_FOXESS_PILOT_UUID}
        payload = {
            "expected_device_uuid": PROTECTED_FOXESS_PILOT_UUID,
            "expected_previous_pin_sha256": ORIGINAL_00007_PIN_SHA256,
            "explicit_technician_approval": True,
        }
        require_foxess_175_pilot(
            identity=identity, payload=payload, installed_version="0.1.175"
        )
        with self.assertRaises(ValueError):
            require_foxess_175_pilot(
                identity={"device_uuid": "other"},
                payload=payload,
                installed_version="0.1.175",
            )
        with self.assertRaises(ValueError):
            require_foxess_175_pilot(
                identity=identity,
                payload={**payload, "explicit_technician_approval": False},
                installed_version="0.1.175",
            )
        with self.assertRaises(ValueError):
            require_foxess_175_pilot(
                identity=identity,
                payload={**payload, "expected_previous_pin_sha256": "0" * 64},
                installed_version="0.1.175",
            )
        # Universal runtime remains free of any literal installation UUID.
        self.assertNotIn(
            PROTECTED_FOXESS_PILOT_UUID,
            (APP / "command_worker.py").read_text(),
        )

    def test_original_foxess_169_evidence_remains_append_only(self):
        history = json.loads(
            (ADDON / "contracts/manual_battery_release.json").read_text()
        )
        revisions = history.get("change_history", [])
        self.assertTrue(any(
            r.get("agent_version") == "0.1.169"
            and r.get("runtime_fingerprint")
            == "4baabda610229bb7b0ac55f0990ef464b3db3deb86e7fed98fc3473929530f9c"
            for r in revisions
        ))
        if VERSION == "0.1.175":
            self.assertEqual(history["agent_version"], "0.1.175")
            self.assertTrue(revisions[-1]["reason"].startswith("F58 0.1.175"))
            return
        self.assertEqual(history["agent_version"], VERSION)
        self.assertTrue(any("F58 0.1.175" in str(r.get("reason", "")) for r in revisions))
        version_tuple = tuple(int(part) for part in VERSION.split("."))
        if version_tuple >= (0, 1, 199):
            self.assertTrue(
                any("F200" in str(r.get("reason", "")) for r in revisions)
            )
        if version_tuple >= (0, 1, 200):
            self.assertTrue(
                any("F201" in str(r.get("reason", "")) for r in revisions)
            )
            guard_source = (
                APP / "communication/battery_feature_guard.py"
            ).read_text(encoding="utf-8")
            runtime_source = (APP / "manual_battery_runtime.py").read_text(
                encoding="utf-8"
            )
            self.assertIn(
                "FOXESS_COMPATIBLE_PRIOR_CONTROL_FINGERPRINTS",
                guard_source,
            )
            self.assertIn("FOXESS_RECLAIMABLE_STOP_RETRY_SECONDS", runtime_source)
            self.assertIn("_should_force_stop_retry", runtime_source)
            if version_tuple >= (0, 1, 202):
                self.assertTrue(
                    any("F203" in str(r.get("reason", "")) for r in revisions)
                )
                driver_source = (
                    APP / "communication/foxess_ems_controller.py"
                ).read_text(encoding="utf-8")
                self.assertIn("last_owned_auto_at", driver_source)
                self.assertIn("_record_owned_auto_release", driver_source)
                self.assertIn("FOXESS_F201_200_CONTROL_FINGERPRINT", guard_source)
            if version_tuple >= (0, 1, 203):
                self.assertTrue(
                    any("F204" in str(r.get("reason", "")) for r in revisions)
                )
                self.assertIn("FOXESS_F203_202_CONTROL_FINGERPRINT", guard_source)
                self.assertTrue(
                    (APP / "foxess_start_diagnostics.py").is_file()
                )
                runtime_source = (APP / "manual_battery_runtime.py").read_text(
                    encoding="utf-8"
                )
                self.assertIn("last_start_error", runtime_source)
                self.assertIn("foxess_start_diagnostics", runtime_source)


if __name__ == "__main__":
    unittest.main()
