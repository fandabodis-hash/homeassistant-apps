"""Cumulative 188 -> 189 source and local control contract. No physical I/O."""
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
BASE = "51046dc1d22b5f3abb57e1d486786a82249d221e"
APP = "iqfanda-agent/rootfs/app/"
CONTRACT = "iqfanda-agent/contracts/manual_battery_release.json"
EVIDENCE = "iqfanda-agent/contracts/manual_battery_physical_evidence.json"
ALLOWED = {
    "iqfanda-agent/config.yaml", APP+"VERSION",
    APP+"f114_joint_release_r72.py", APP+"communication/midea_00019_power.py",
    APP+"communication/deye_50_hybrid_hv.py", APP+"telemetrie_modulu.py", APP+"heartbeat.py",
    CONTRACT, APP+"protection/manual_battery_manifest.json",
    ".github/workflows/f106-midea-00019-readonly.yml",
    ".github/workflows/f114-r72-00015-candidate.yml",
    ".github/workflows/f181-solareast-cumulative-0188.yml",
}
ADDED = {
    APP+"f114_deye_telemetry_r107.py",
    "iqfanda-agent/tests/test_f114_deye_telemetry_r107.py",
    "iqfanda-agent/tests/test_f114_r108_cumulative_0189.py",
    "iqfanda-agent/docs/F114_R108_CUMULATIVE_0189_DEYE.md",
}

def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)

def before(path):
    return git("show", BASE+":"+path)

def after(path):
    return (ROOT/path).read_bytes()

class Cumulative(unittest.TestCase):
    def test_exact_188_to_189_delta(self):
        git("merge-base", "--is-ancestor", BASE, "HEAD")
        modified, added = set(), set()
        for row in git("diff", "--name-status", "--no-renames", BASE, "--").decode().splitlines():
            status, path = row.split("\t")
            self.assertIn(status, {"M", "A"})
            (modified if status == "M" else added).add(path)
        self.assertEqual(modified, ALLOWED)
        self.assertEqual(added, ADDED)
        self.assertEqual(after(APP+"VERSION"), b"0.1.189\n")
        cfg = after("iqfanda-agent/config.yaml").replace(b'\nversion: "0.1.189"\n',b'\nversion: "0.1.188"\n').replace(b'  software_version: "0.1.189"',b'  software_version: "0.1.188"').replace(b'  - "0.1.189"\n',b'')
        self.assertEqual(cfg, before("iqfanda-agent/config.yaml"))

    def test_existing_approvals_and_other_profiles_unchanged(self):
        self.assertEqual(joint.VERSION, "0.1.187")
        self.assertEqual(joint.SUPPORTED_RUNTIME_VERSIONS, ("0.1.187","0.1.188","0.1.189"))
        self.assertEqual(timing.VERSION, "0.1.187")
        path = APP+"f114_joint_release_r72.py"
        self.assertEqual(after(path).replace(b"(VERSION, '0.1.188', '0.1.189')",b"(VERSION, '0.1.188')"),before(path))
        path = APP+"communication/midea_00019_power.py"
        self.assertEqual(after(path).replace(b"'0.1.188', '0.1.189')",b"'0.1.188')",1),before(path))
        self.assertIn("0.1.189",midea.SUPPORTED_VERSIONS)
        for p in (APP+"f114_joint_timing_r94.py", APP+"f114_heating_circuit_local.py",
                  APP+"f114_tuv_local_r70.py", APP+"command_worker.py", APP+"startup.py",
                  APP+"communication/modbus_bus_lock.py", APP+"communication/solareast_readonly.py",
                  APP+"communication/solareast_cloud_probe.py", EVIDENCE):
            self.assertEqual(after(p),before(p),p)
        prev, cur = json.loads(before(CONTRACT)), json.loads(after(CONTRACT))
        self.assertEqual(cur["agent_version"],"0.1.189")
        self.assertEqual(cur["profiles"],prev["profiles"])
        self.assertEqual(cur["change_history"][:-1],prev["change_history"])
        self.assertTrue(set(prev["files"]) <= set(cur["files"]))
        for p,h in prev["files"].items():
            if p not in ALLOWED: self.assertEqual(cur["files"][p],h,p)

    def test_original_deye_decoder_preserved(self):
        p = APP+"communication/deye_50_hybrid_hv.py"
        src = after(p)
        marker = b"\n\ndef read_snapshot(\n"
        self.assertEqual(src.count(marker),1)
        self.assertEqual(src[:src.index(marker)].replace(b"def _read_snapshot_in_process(\n",b"def read_snapshot(\n",1).rstrip(), before(p).rstrip())

class Timing189(old.Timing):
    def setUp(self):
        super().setUp()
        self.enter(patch.object(joint,"installed_version",lambda:"0.1.189"))

    def test_existing_signed_correction_offline_upgrade(self):
        with patch.object(joint,"installed_version",lambda:"0.1.187"):
            self.accepted()
        record, owner, receipt = timing.path().read_bytes(),local.OWNER_PATH.read_bytes(),joint.RECEIPT_PATH.read_bytes()
        del self.cfg[timing.KEY]
        self.advance(15)
        result = self.go()
        self.assertEqual(result["action"],"tuv_priority_stop_aku")
        self.assertEqual(result["effective_min_on_s"],0)
        self.assertEqual(result["effective_min_off_s"],0)
        self.assertEqual(timing.path().read_bytes(),record)
        self.assertEqual(local.OWNER_PATH.read_bytes(),owner)
        self.assertEqual(joint.RECEIPT_PATH.read_bytes(),receipt)

    def test_future_unreviewed_runtime_holds(self):
        with patch.object(joint,"installed_version",lambda:"0.1.190"):
            self.assertEqual(self.go()["reason"],"installed_version_mismatch")
        self.assertFalse(self.events)

if __name__ == "__main__":
    unittest.main(verbosity=2)
