"""F181: exact cumulative 187 -> 188 compatibility, simulation only."""
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import f114_joint_release_r72 as joint
import f114_joint_timing_r94 as timing
import f114_tuv_local_r70 as local
from communication import midea_00019_power as midea
import test_f114_joint_timing_r94 as old

ROOT = Path(__file__).resolve().parents[2]
BASE = "7d0dfbcfccbea0dbe307f008481e7e3977822427"
APP = "iqfanda-agent/rootfs/app/"


def before(path):
    return subprocess.check_output(["git", "show", BASE + ":" + path], cwd=ROOT)


def after(path):
    return (ROOT / path).read_bytes()


class CumulativeContract(unittest.TestCase):
    def test_release_and_exact_legacy_runtime(self):
        self.assertEqual(after(APP + "VERSION"), b"0.1.188\n")
        cfg = after("iqfanda-agent/config.yaml")
        cfg = cfg.replace(b'\nversion: "0.1.188"\n', b'\nversion: "0.1.187"\n')
        cfg = cfg.replace(b'  software_version: "0.1.188"\n', b'  software_version: "0.1.187"\n')
        cfg = cfg.replace(b'  - "0.1.188"\n', b"")
        self.assertEqual(cfg, before("iqfanda-agent/config.yaml"))
        worker = after(APP + "command_worker.py")
        start = b"    # F180_SOLAREAST_00016_READONLY_START\n"
        end = b"    # F180_SOLAREAST_00016_READONLY_END\n\n"
        self.assertEqual(worker.count(start), 1)
        self.assertEqual(worker.count(end), 1)
        i = worker.index(start)
        j = worker.index(end, i) + len(end)
        self.assertEqual(worker[:i] + worker[j:], before(APP + "command_worker.py"))
        self.assertIn(b'solareast_00016_modbus_readonly_v1', worker[i:j])
        self.assertIn(b'e08b4744-4154-4ef5-b0fe-6ddaedaf6116', worker[i:j])
        self.assertIn(b'5def8d5d-23d6-4f6f-8ee1-89c872ae8229', worker[i:j])
        self.assertEqual(after(APP + "f114_joint_timing_r94.py"),
                         before(APP + "f114_joint_timing_r94.py"))

    def test_compatibility_changes_only(self):
        p = APP + "f114_joint_release_r72.py"
        source = after(p).replace(
            b"VERSION = '0.1.187'  # immutable R91/R94 approval/receipt protocol version\nSUPPORTED_RUNTIME_VERSIONS = (VERSION, '0.1.188')\n",
            b"VERSION = '0.1.187'\n").replace(
            b"check(installed_version() in SUPPORTED_RUNTIME_VERSIONS, 'installed_version_mismatch')",
            b"check(installed_version() == VERSION, 'installed_version_mismatch')")
        self.assertEqual(source, before(p))
        self.assertEqual(joint.VERSION, "0.1.187")
        self.assertEqual(joint.SUPPORTED_RUNTIME_VERSIONS, ("0.1.187", "0.1.188"))
        self.assertEqual(timing.VERSION, "0.1.187")
        p = APP + "communication/midea_00019_power.py"
        self.assertEqual(after(p).replace(b"'0.1.187', '0.1.188')", b"'0.1.187')", 1), before(p))
        self.assertEqual(midea.SUPPORTED_VERSIONS,
                         ("0.1.181", "0.1.183", "0.1.184", "0.1.185", "0.1.186", "0.1.187", "0.1.188"))

    def test_no_legacy_deletions_or_unreviewed_changes(self):
        allowed = {
            "iqfanda-agent/config.yaml", APP + "VERSION", APP + "command_worker.py",
            APP + "f114_joint_release_r72.py", APP + "communication/midea_00019_power.py",
            "iqfanda-agent/contracts/manual_battery_release.json",
            APP + "protection/manual_battery_manifest.json",
            ".github/workflows/f106-midea-00019-readonly.yml",
            ".github/workflows/f114-r72-00015-candidate.yml",
        }
        added = {
            APP + "communication/solareast_readonly.py",
            APP + "communication/solareast_cloud_probe.py",
            "iqfanda-agent/tests/test_f179_solareast_readonly.py",
            "iqfanda-agent/tests/test_f180_solareast_cloud_probe.py",
            "iqfanda-agent/tests/test_f181_cumulative_0188.py",
            "iqfanda-agent/docs/F179_SOLAREAST_00016_READONLY_ON_0187.md",
            "iqfanda-agent/docs/F180_SOLAREAST_00016_REMOTE_PATH.md",
            "iqfanda-agent/docs/F181_CUMULATIVE_0188_CANDIDATE.md",
            ".github/workflows/f181-solareast-cumulative-0188.yml",
        }
        entries = subprocess.check_output(
            ["git", "diff", "--name-status", "--no-renames", BASE, "--"], cwd=ROOT,
            text=True).splitlines()
        seen = {"M": set(), "A": set()}
        for entry in entries:
            status, path = entry.split("\t")
            self.assertIn(status, seen, entry)
            seen[status].add(path)
        self.assertEqual(seen["M"], allowed)
        self.assertEqual(seen["A"], added)
        contract_path = "iqfanda-agent/contracts/manual_battery_release.json"
        previous = json.loads(before(contract_path))
        current = json.loads(after(contract_path))
        self.assertEqual(current["agent_version"], "0.1.188")
        self.assertEqual(current["profiles"], previous["profiles"])
        self.assertEqual(current["change_history"][:-1], previous["change_history"])
        self.assertTrue(set(previous["files"]) <= set(current["files"]))
        for p, h in previous["files"].items():
            if p not in allowed:
                self.assertEqual(current["files"][p], h, p)
        evidence = "iqfanda-agent/contracts/manual_battery_physical_evidence.json"
        self.assertEqual(after(evidence), before(evidence))


class Timing188(old.Timing):
    """Run every original R94 scenario on the new runtime version."""
    def setUp(self):
        super().setUp()
        self.enter(patch.object(joint, "installed_version", lambda: "0.1.188"))

    def test_existing_187_signed_record_survives_upgrade(self):
        receipt = local.load(joint.RECEIPT_PATH)
        receipt["agent_version"] = "0.1.187"
        local.legacy.durable(joint.RECEIPT_PATH, receipt)
        self.receipt = receipt
        with patch.object(joint, "installed_version", lambda: "0.1.187"):
            self.accepted()
        record_bytes = timing.path().read_bytes()
        owner_bytes = local.OWNER_PATH.read_bytes()
        receipt_bytes = joint.RECEIPT_PATH.read_bytes()
        del self.cfg[timing.KEY]
        self.advance(15)
        result = self.go()
        self.assertEqual(result["action"], "tuv_priority_stop_aku")
        self.assertEqual(result["effective_min_on_s"], 0)
        self.assertEqual(result["effective_min_off_s"], 0)
        self.assertEqual(timing.path().read_bytes(), record_bytes)
        self.assertEqual(local.OWNER_PATH.read_bytes(), owner_bytes)
        self.assertEqual(joint.RECEIPT_PATH.read_bytes(), receipt_bytes)

    def test_future_unreviewed_runtime_holds(self):
        with patch.object(joint, "installed_version", lambda: "0.1.189"):
            self.assertEqual(self.go()["reason"], "installed_version_mismatch")
        self.assertFalse(self.events)


if __name__ == "__main__":
    unittest.main(verbosity=2)
