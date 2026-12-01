"""F187 offline tests: no serial device or network access."""
import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4
from communication import solareast_readonly as d
from communication import solareast_inventory_readonly as m
from communication import midea_00019_power as midea
import f114_joint_release_r72 as joint
import f114_joint_timing_r94 as timing
import f114_tuv_local_r70 as local
import test_f114_joint_timing_r94 as old

BASE = "9aff65135aa34c7433a9f273b1255546fdab5ec4"
ROOT = Path(__file__).resolve().parents[2]
APP = "iqfanda-agent/rootfs/app/"

class Response:
    def __init__(self, value, fc=3):
        setattr(self, "registers" if fc==3 else "bits", list(value))
    def isError(self):
        return False

class Client:
    def __init__(self):
        self.calls=[]
        self.ident=(448,0,1,143)
        self.end=self.ident
        self.ident_count=0
        self.fail=None
        self.closed=False
        self.close_error=False
    def connect(self): return True
    def read_holding_registers(self,*,address,count,device_id):
        self.calls.append((3,address,count,device_id))
        if self.fail==(3,address): raise TimeoutError()
        if address==0x0360 and count==4:
            self.ident_count+=1
            return Response(self.ident if self.ident_count==1 else self.end)
        return Response([0]*count)
    def read_coils(self,*,address,count,device_id):
        self.calls.append((1,address,count,device_id))
        if self.fail==(1,address): raise TimeoutError()
        return Response([False]*(((count+7)//8)*8),1)
    def close(self):
        self.closed=True
        if self.close_error: raise OSError()

class TestInventory(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir=Path(self.tmp.name)/"receipts"
        self.client=Client()
        self.lock=threading.Lock()
        self.factory=Mock(return_value=self.client)
        self.payload={**m.EXPECTED,"scan_id":str(uuid4()),"page":0}
        self.args=dict(identity=dict(d.PILOT),payload=self.payload,command_id=str(uuid4()),
            receipt_dir=self.dir,client_factory=self.factory,lock_factory=lambda _:self.lock,
            port_check=lambda _:None,sleep=lambda _:None)
    def go(self,**kw): return m.inventory_page(**{**self.args,**kw})
    def test_exact_plan(self):
        pairs=[(fc,a+i) for fc,a,n in m.PLAN for i in range(n)]
        self.assertEqual(len(pairs),578)
        self.assertEqual(len(set(pairs)),578)
        self.assertEqual(sum(fc==3 for fc,a in pairs),521)
        self.assertEqual(sum(fc==1 for fc,a in pairs),57)
        self.assertEqual(m.PAGE_COUNT,18)
        self.assertTrue(all(fc in (1,3) and n<=16 for fc,a,n in m.PLAN))
    def probe(self):
        return d.probe_once(identity=dict(d.PILOT),profile_key=d.PROFILE,port_path=d.PORT,
            exclusive_owner_confirmed=True,client_factory=self.factory,
            lock_factory=lambda _:self.lock,port_check=lambda _:None,sleep=lambda _:None)
    def test_observed_probe(self):
        r=self.probe()
        self.assertTrue(r["probe_success"])
        self.assertEqual(r["identity_reads"][0]["raw_u16"],[448,0,1,143])
        self.assertEqual(len(r["registers"]),14)
        self.assertFalse(r["scaling_verified"])
        self.assertFalse(r["control_enabled"])
    def test_old_identity_remains_supported(self):
        self.client.ident=self.client.end=d.SIGNATURE
        self.assertTrue(self.probe()["probe_success"])
    def test_probe_rejects_identity_change_even_to_old(self):
        self.client.end=d.SIGNATURE
        r=self.probe()
        self.assertFalse(r["probe_success"])
        self.assertFalse(r["signature_match"])
    def test_all_pages(self):
        records=[]
        for p in range(m.PAGE_COUNT):
            c=Client()
            r=self.go(payload={**self.payload,"page":p},command_id=str(uuid4()),client_factory=lambda **kw:c)
            self.assertTrue(r["page_complete"],r)
            self.assertLessEqual(len(c.calls),6)
            self.assertTrue(c.closed)
            records.extend(r["records"])
        self.assertEqual(len(records),578)
        self.assertEqual(len({x["id"] for x in records}),578)
        self.assertTrue(all(not x["control_enabled"] and not x["unit_verified"] for x in records))
        self.assertEqual(sum(type(x["raw"]) is bool for x in records),57)
    def test_page_replay(self):
        self.assertTrue(self.go()["page_complete"])
        n=len(self.client.calls)
        with self.assertRaises(FileExistsError): self.go(command_id=str(uuid4()))
        self.assertEqual(len(self.client.calls),n)
    def test_command_replay(self):
        self.go()
        n=len(self.client.calls)
        with self.assertRaises(FileExistsError): self.go(payload={**self.payload,"page":1})
        self.assertEqual(len(self.client.calls),n)
    def test_invalid_identity(self):
        for k in ("device_uuid","site_id","serial_number"):
            with self.assertRaises(d.ProbeError): self.go(identity={**d.PILOT,k:"other"})
        self.factory.assert_not_called()
    def test_bad_payload(self):
        for p in ({**self.payload,"exclusive_owner_confirmed":False},
                  {**self.payload,"page":True},{**self.payload,"page":18},
                  {**self.payload,"port_path":"/dev/ttyUSB0"},{**self.payload,"unit_id":True},
                  {**self.payload,"address":0},{**self.payload,"scope":"write"},
                  {**self.payload,"scan_id":"../bad"}):
            with self.assertRaises(d.ProbeError): self.go(payload=p)
        self.factory.assert_not_called()
    def test_unknown_signature(self):
        self.client.ident=(449,0,1,143)
        r=self.go()
        self.assertFalse(r["page_complete"])
        self.assertEqual(len(self.client.calls),1)
        self.assertEqual(r["records"],[])
    def test_old_signature_not_inventory_approval(self):
        self.client.ident=d.SIGNATURE
        self.assertFalse(self.go()["page_complete"])
        self.assertEqual(len(self.client.calls),1)
    def test_signature_change(self):
        self.client.end=d.SIGNATURE
        r=self.go()
        self.assertFalse(r["page_complete"])
        self.assertTrue(all(x["quality"]=="partial_unverified" for x in r["records"]))
    def test_timeout_stops_page(self):
        self.client.fail=(3,m.PLAN[1][1])
        r=self.go()
        self.assertFalse(r["page_complete"])
        self.assertEqual(len(self.client.calls),3)
        self.assertTrue(self.client.closed)
        self.assertFalse(self.lock.locked())
    def test_close_failure(self):
        self.client.close_error=True
        self.assertFalse(self.go()["page_complete"])
        self.assertFalse(self.lock.locked())
    def test_raw_coil_contract(self):
        self.assertEqual(m.coil_values(Response([False,True]+[False]*6,1),2),(False,True))
        for bad in ([1,0],[True],[True]*9):
            with self.assertRaises(d.ProbeError): m.coil_values(Response(bad,1),2)
    def test_receipt_permissions(self):
        self.dir.mkdir(mode=0o755)
        with self.assertRaises(d.ProbeError): self.go()
        self.factory.assert_not_called()

class TestCumulative(unittest.TestCase):
    def test_manifest_and_unmodified_runtime(self):
        p="iqfanda-agent/contracts/manual_battery_release.json"
        previous=json.loads(subprocess.check_output(["git","show",BASE+":"+p],cwd=ROOT))
        current=json.loads((ROOT/p).read_bytes())
        self.assertEqual(current["agent_version"],"0.1.191")
        self.assertEqual(current["change_history"][:len(previous["change_history"])],previous["change_history"])
        self.assertTrue(all(x["agent_version"]=="0.1.191" for x in current["change_history"][len(previous["change_history"]):]))
        self.assertEqual(current["profiles"],previous["profiles"])
        self.assertTrue(set(previous["files"])<=set(current["files"]))
        permitted={"iqfanda-agent/config.yaml",APP+"VERSION",APP+"command_worker.py",
            APP+"communication/solareast_readonly.py",APP+"f114_joint_release_r72.py",
            APP+"communication/midea_00019_power.py",
            ".github/workflows/f181-solareast-cumulative-0188.yml",
            ".github/workflows/f106-midea-00019-readonly.yml",
            ".github/workflows/f114-r72-00015-candidate.yml"}
        self.assertEqual({k for k in previous["files"] if current["files"][k]!=previous["files"][k]},permitted)
        ev="iqfanda-agent/contracts/manual_battery_physical_evidence.json"
        self.assertEqual((ROOT/ev).read_bytes(),subprocess.check_output(["git","show",BASE+":"+ev],cwd=ROOT))
        self.assertIn("0.1.191",joint.SUPPORTED_RUNTIME_VERSIONS)
        self.assertIn("0.1.191",midea.SUPPORTED_VERSIONS)
        self.assertEqual(joint.VERSION,"0.1.187")
        self.assertEqual(timing.VERSION,"0.1.187")

class Timing191(old.Timing):
    def setUp(self):
        super().setUp()
        self.enter(patch.object(joint,"installed_version",lambda:"0.1.191"))
    def test_existing_signed_187_correction_offline(self):
        with patch.object(joint,"installed_version",lambda:"0.1.187"): self.accepted()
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

if __name__=="__main__": unittest.main(verbosity=2)
