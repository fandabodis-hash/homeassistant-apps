"""F114 R110: current physical survey replay in offline fake transport only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import f114_deye_telemetry_r107 as r
from communication import deye_50_hybrid_hv as d
import f114_joint_release_r72 as joint
import f114_joint_timing_r94 as timing
import f114_tuv_local_r70 as local
from communication import midea_00019_power as midea
import test_f114_joint_timing_r94 as old

ROOT = Path(__file__).resolve().parents[2]
BASE = "19c18f13a3c95379290773062df107393e4a44b2"
APP = "iqfanda-agent/rootfs/app/"
CONTRACT = "iqfanda-agent/contracts/manual_battery_release.json"
EVIDENCE = "iqfanda-agent/contracts/manual_battery_physical_evidence.json"
ALLOWED = {
    "iqfanda-agent/config.yaml", APP+"VERSION",
    APP+"f114_joint_release_r72.py", APP+"communication/midea_00019_power.py",
    APP+"communication/deye_50_hybrid_hv.py",
    CONTRACT, APP+"protection/manual_battery_manifest.json",
    ".github/workflows/f106-midea-00019-readonly.yml",
    ".github/workflows/f114-r72-00015-candidate.yml",
    ".github/workflows/f181-solareast-cumulative-0188.yml",
}
ADDED = {"iqfanda-agent/tests/test_f114_r110_cumulative_0190.py",
         "iqfanda-agent/docs/F114_R110_DEYE_IDENTITY_0190.md"}

# Measured F114_R109R1 2026-12-01; serial words 3-7 were suppressed in that
# report but explicitly matched the original 2026-10-05 physical survey.
BLOCKS = {
    0: [6,1280,261,12854,12338,12344,12853,12848,0,0,17,7696,0,11038,12547,4352,0,8193,49230,0,41248,7,1027],
    580: [758,378,15000,2,0,0,1230,5168,15,15],
    590: [65533,65530,100,5286,4,2,230,0,2363,2366],
    600: [2355,65523,23,0,64336,222,64107,63129,0,5000],
    610: [513,127,624,6542,6635,6742,15972,15965,15979,47916],
    620: [0,65535,15972,15965,15979,47916,0,2360,2365,2359],
    630: [530,65466,620,1239,65329,1438,2470,2470,5000,64536],
    640: [39,0,0,63,2374,2391,2361,0,0,0],
    650: [17211,15758,17417,50386,50386,5000,0,0,0,0],
    670: [0,0,111,65,64,61,7055,15,5197,12],
    680: [5273,12,2819,21,0,0,0,0,0,0],
    690: [0,0,65535,0,0],
}
ID = {"device_uuid":r.DEVICE,"site_id":r.SITE}
PORT = d._R110_PORT

def git(*args):
    return subprocess.check_output(["git",*args],cwd=ROOT)

def before(p): return git("show",BASE+":"+p)
def after(p): return (ROOT/p).read_bytes()

class Cumulative(unittest.TestCase):
    def test_exact_delta(self):
        git("merge-base","--is-ancestor",BASE,"HEAD")
        modified, added = set(),set()
        for row in git("diff","--name-status","--no-renames",BASE,"--").decode().splitlines():
            status,p=row.split("\t")
            self.assertIn(status,{"M","A"})
            (modified if status=="M" else added).add(p)
        self.assertEqual(modified,ALLOWED)
        self.assertEqual(added,ADDED)
        self.assertEqual(after(APP+"VERSION"),b"0.1.190\n")
        cfg=after("iqfanda-agent/config.yaml").replace(b'\nversion: "0.1.190"\n',b'\nversion: "0.1.189"\n').replace(b'  software_version: "0.1.190"',b'  software_version: "0.1.189"').replace(b'  - "0.1.190"\n',b'')
        self.assertEqual(cfg,before("iqfanda-agent/config.yaml"))

    def test_other_functions_and_evidence_preserved(self):
        self.assertEqual(joint.VERSION,"0.1.187")
        self.assertEqual(timing.VERSION,"0.1.187")
        self.assertEqual(joint.SUPPORTED_RUNTIME_VERSIONS,("0.1.187","0.1.188","0.1.189","0.1.190"))
        for p in (APP+"f114_joint_release_r72.py",APP+"communication/midea_00019_power.py"):
            self.assertEqual(after(p).replace(b"'0.1.189', '0.1.190')",b"'0.1.189')",1),before(p))
        self.assertIn("0.1.190",midea.SUPPORTED_VERSIONS)
        for p in (APP+"telemetrie_modulu.py",APP+"heartbeat.py",APP+"f114_deye_telemetry_r107.py",
                  APP+"command_worker.py",APP+"startup.py",APP+"f114_joint_timing_r94.py",
                  APP+"f114_tuv_local_r70.py",APP+"communication/solareast_readonly.py",
                  APP+"communication/solareast_cloud_probe.py",APP+"communication/modbus_bus_lock.py",EVIDENCE):
            self.assertEqual(after(p),before(p),p)
        prev,cur=json.loads(before(CONTRACT)),json.loads(after(CONTRACT))
        self.assertEqual(cur["agent_version"],"0.1.190")
        self.assertEqual(cur["profiles"],prev["profiles"])
        self.assertEqual(cur["change_history"][:-1],prev["change_history"])
        self.assertTrue(set(prev["files"])<=set(cur["files"]))
        for p,h in prev["files"].items():
            if p not in ALLOWED: self.assertEqual(cur["files"][p],h,p)

    def test_original_decoder_and_read_blocks_unchanged(self):
        p=APP+"communication/deye_50_hybrid_hv.py"
        a,b=before(p),after(p)
        start=b"# F114 R110: measured"
        end=b"def _read_snapshot_in_process("
        self.assertEqual(b[:b.index(start)],a[:a.index(end)])
        old_live=a[a.index(b"def _live_entities("):a.index(end)]
        self.assertTrue(b[:b.index(start)].endswith(old_live))
        self.assertEqual(b[b.index(b"    entities = (\n        _live_entities("):],a[a.index(b"    entities = (\n        _live_entities("):])

class Identity(unittest.TestCase):
    def test_only_exact_signature_and_local_identity(self):
        raw=dict(enumerate(BLOCKS[0]))
        with patch("device_config.load_device_identity",return_value=ID):
            self.assertFalse(d._identity_from_registers(raw,device_id=1)["verified"])
            self.assertTrue(d._r110_verified_identity_variant(raw,device_id=1,serial_path=PORT))
            for i in range(23):
                altered={**raw,i:raw[i]^1}
                self.assertFalse(d._r110_verified_identity_variant(altered,device_id=1,serial_path=PORT),i)
            for i in range(23):
                altered=dict(raw);del altered[i]
                self.assertFalse(d._r110_verified_identity_variant(altered,device_id=1,serial_path=PORT),i)
            self.assertFalse(d._r110_verified_identity_variant(raw,device_id=2,serial_path=PORT))
            self.assertFalse(d._r110_verified_identity_variant(raw,device_id=1,serial_path=PORT+"x"))
        for bad in ({}, {**ID,"site_id":"foreign"}, {**ID,"device_uuid":"foreign"},
                    {**ID,"device_serial_number":"foreign"}):
            with patch("device_config.load_device_identity",return_value=bad):
                self.assertFalse(d._r110_verified_identity_variant(raw,device_id=1,serial_path=PORT))
        with patch("device_config.load_device_identity",side_effect=FileNotFoundError):
            self.assertFalse(d._r110_verified_identity_variant(raw,device_id=1,serial_path=PORT))

class ActualChildReplay(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        for file in ("f114_deye_telemetry_r107.py","communication/deye_50_hybrid_hv.py"):
            dst=self.root/file;dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(ROOT/APP/file,dst)
        (self.root/"communication/__init__.py").write_text("")
        (self.root/"pymodbus").mkdir()
        (self.root/"pymodbus/__init__.py").write_text("")
        (self.root/"device_config.py").write_text("import json,os\ndef load_device_identity(): return json.loads(os.environ['R110_TEST_IDENTITY'])\n")
        (self.root/"pymodbus/client.py").write_text('''
import json,os
class Response:
    def __init__(self,values): self.registers=values
    def isError(self): return False
class ModbusSerialClient:
    def __init__(self, **kw):
        assert kw['baudrate']==9600 and kw['parity']=='N'
    def connect(self): return True
    def read_holding_registers(self,*,address,count,device_id):
        assert device_id==1
        values=json.loads(os.environ['R110_TEST_BLOCKS'])[str(address)]
        assert len(values)==count
        return Response(values)
    def close(self): pass
''')
        self.profile=json.loads((ROOT/APP/"communication/inverter_profiles/deye_50_hybrid_hv.json").read_text())
        self.lock=threading.Lock()

    def replay(self,blocks=BLOCKS,identity=ID,port=PORT):
        with patch.object(r,"__file__",str(self.root/"f114_deye_telemetry_r107.py")), \
             patch.dict(os.environ,{"R110_TEST_IDENTITY":json.dumps(identity),"R110_TEST_BLOCKS":json.dumps(blocks)}):
            return r.read_isolated(runtime_configuration={"read_only":True},profile=self.profile,
                                   serial_path=port,bus_lock=self.lock)

    def test_measured_36_entities_and_no_change_to_original_mapping(self):
        snap=self.replay()
        vals={e["entity_key"]:e["value"] for e in snap["entities"]}
        self.assertEqual(len(vals),36)
        self.assertEqual(vals["spotreba.vykon_celkem"],50386)
        self.assertEqual(vals["smartmeter.vykon_celkem"],-47916)
        self.assertEqual(vals["pv.vykon_celkem"],3010)
        self.assertEqual(vals["baterie.soc"],15)
        self.assertEqual(vals["baterie.vykon"],-30)
        self.assertEqual(vals["stridac.jmenovity_vykon"],50000.0)
        self.assertEqual(snap["identity"]["reported_modbus_id"],1280)
        self.assertEqual(snap["identity"]["transport_unit_id"],1)
        self.assertEqual(snap["identity"]["identity_verification_method"],"f114_r110_exact_00015_register1_variant")
        self.assertTrue(snap["complete"])
        self.assertTrue(snap["read_only"])
        original={**BLOCKS,0:list(BLOCKS[0])};original[0][1]=1
        self.assertEqual(self.replay(original,identity={})["entities"],snap["entities"])
        self.assertFalse(self.lock.locked())

    def test_fail_closed_with_wrong_identity_serial_port_or_word(self):
        bad={**BLOCKS,0:list(BLOCKS[0])};bad[0][3]^=1
        wrong={**BLOCKS,0:list(BLOCKS[0])};wrong[0][1]=2
        for blocks,identity,port in ((bad,ID,PORT),(wrong,ID,PORT),(BLOCKS,{},PORT),(BLOCKS,ID,PORT+"x")):
            with self.assertRaisesRegex(r.DeyeReadError,"identity_unverified"):
                self.replay(blocks,identity,port)
            self.assertFalse(self.lock.locked())

class Timing190(old.Timing):
    def setUp(self):
        super().setUp()
        self.enter(patch.object(joint,"installed_version",lambda:"0.1.190"))

    def test_existing_signed_187_correction_offline(self):
        with patch.object(joint,"installed_version",lambda:"0.1.187"):
            self.accepted()
        record,owner,receipt=timing.path().read_bytes(),local.OWNER_PATH.read_bytes(),joint.RECEIPT_PATH.read_bytes()
        del self.cfg[timing.KEY]
        self.advance(15)
        result=self.go()
        self.assertEqual(result["action"],"tuv_priority_stop_aku")
        self.assertEqual(result["effective_min_on_s"],0)
        self.assertEqual(result["effective_min_off_s"],0)
        self.assertEqual(timing.path().read_bytes(),record)
        self.assertEqual(local.OWNER_PATH.read_bytes(),owner)
        self.assertEqual(joint.RECEIPT_PATH.read_bytes(),receipt)

    def test_future_version_holds(self):
        with patch.object(joint,"installed_version",lambda:"0.1.191"):
            self.assertEqual(self.go()["reason"],"installed_version_mismatch")
        self.assertFalse(self.events)

if __name__=="__main__": unittest.main(verbosity=2)
