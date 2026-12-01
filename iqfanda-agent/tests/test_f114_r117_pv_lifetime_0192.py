"""F114 R117 optional counter and cumulative 191->192 contract. Offline only."""
import copy
import json
from pathlib import Path
import subprocess
import threading
import unittest
from unittest.mock import patch, Mock

import f114_deye_pv_lifetime_r117 as m
import f114_deye_telemetry_r107 as r
import f114_joint_release_r72 as joint
import f114_joint_timing_r94 as timing
import f114_tuv_local_r70 as local
from communication import midea_00019_power as midea
import test_f114_joint_timing_r94 as old

BASE = "ee2f4debe091d9f3eb34018e72cee236ce77c177"
ROOT = Path(__file__).resolve().parents[2]
APP = "iqfanda-agent/rootfs/app/"
IDENT = {"device_uuid":r.DEVICE,"site_id":r.SITE,"serial_number":r.SERIAL}
WORDS = [6,1280,261,12854,12338,12344,12853,12848,0,0,17,7696,0,11038,12547,4352,0,8193,49230,0,41248,7,1027]
SNAPSHOT = {"serial_path":m.PORT,"profile_id":"deye_50_hybrid_hv","telemetry_source":r.SOURCE,
    "identity":{"verified":True},"read_only":True,"complete":True,
    "inverters":[{"device_id":1,"registers":{str(i):v for i,v in enumerate(WORDS)}}],
    "entities":[{"entity_key":str(i),"value":i} for i in range(36)]}

class Response:
    def __init__(self,words): self.registers=list(words)
    def isError(self): return False

class Client:
    def __init__(self):
        self.calls=[]; self.before=WORDS; self.after=WORDS; self.words=[1892,0]; self.closed=False
    def connect(self): return True
    def read_holding_registers(self,*,address,count,device_id):
        self.calls.append((address,count,device_id))
        if address==0: return Response(self.before if len(self.calls)==1 else self.after)
        if address==534: return Response(self.words)
        raise AssertionError("unapproved address")
    def close(self): self.closed=True

class Native(unittest.TestCase):
    def test_exact_identity(self):
        self.assertTrue(m.exact_identity(WORDS))
        historic=list(WORDS);historic[1]=1
        self.assertTrue(m.exact_identity(historic))
        for i in range(23):
            bad=list(WORDS);bad[i]^=1
            self.assertFalse(m.exact_identity(bad),i)
        self.assertFalse(m.exact_identity(WORDS[:-1]))
    def test_measured_and_high_word(self):
        self.assertEqual(m.entity(m.decode_counter([1892,0]))["value"],189.2)
        self.assertEqual(m.entity(m.decode_counter([1,0]))["value"],0.1)
        self.assertEqual(m.decode_counter([1,2]),131073)
        self.assertEqual(m.entity(m.decode_counter([0,0]))["value"],0)
        for bad in ([65535,65535],[True,0],[-1,0],[0],None,[0,65536]):
            with self.assertRaises(ValueError): m.decode_counter(bad)
    def test_exact_three_reads(self):
        c=Client();f=Mock(return_value=c)
        self.assertEqual(m.read_native(identity=IDENT,client_factory=f),1892)
        self.assertEqual(c.calls,[(0,23,1),(534,2,1),(0,23,1)])
        self.assertTrue(c.closed)
        f.assert_called_once_with(port=m.PORT,baudrate=9600,bytesize=8,parity="N",stopbits=1,timeout=1.5,retries=0)
    def test_foreign_installation_never_opens_port(self):
        f=Mock()
        with self.assertRaises(ValueError):m.read_native(identity={},client_factory=f)
        f.assert_not_called()
    def test_bad_identity_and_counter_fail_closed(self):
        for what in ("before","after","words"):
            c=Client();setattr(c,what,[0]*23 if what!="words" else [65535,65535])
            with self.assertRaises(ValueError):m.read_native(identity=IDENT,client_factory=lambda **kw:c)
            self.assertTrue(c.closed)
    def test_optional_under_existing_lock(self):
        lock=threading.Lock();calls=[]
        def run(argv,**kw):
            self.assertTrue(lock.locked())
            calls.append(argv)
            if len(calls)==1:
                return subprocess.CompletedProcess(argv,0,stdout=json.dumps({"ok":True,"snapshot":SNAPSHOT}))
            self.assertEqual(argv[-1],"f114_deye_pv_lifetime_r117")
            self.assertEqual(kw["timeout"],m.TIMEOUT)
            self.assertNotIn("input",kw)
            return subprocess.CompletedProcess(argv,0,stdout='{"raw_u32":1892}')
        with patch("device_config.load_device_identity",return_value=IDENT),patch.object(r.subprocess,"run",side_effect=run):
            actual=r.read_isolated(runtime_configuration={"read_only":True},
                profile={"profile_id":"deye_50_hybrid_hv","protocol":{"function_code":3}},
                serial_path=m.PORT,bus_lock=lock)
        self.assertFalse(lock.locked());self.assertEqual(len(calls),2)
        self.assertEqual(actual["entities"][:36],SNAPSHOT["entities"])
        self.assertEqual(actual["entities"][-1],m.entity(1892))
        self.assertEqual(len(actual["entities"]),37)
    def test_optional_failure_retains_all_36(self):
        for reply in (subprocess.TimeoutExpired("optional",12),
                subprocess.CompletedProcess([],1,stdout=""),
                subprocess.CompletedProcess([],0,stdout='{"raw_u32":4294967295}'),
                subprocess.CompletedProcess([],0,stdout='{"raw_u32":true}')):
            s=copy.deepcopy(SNAPSHOT)
            with patch("device_config.load_device_identity",return_value=IDENT):
                with patch.object(m.subprocess,"run",side_effect=reply if isinstance(reply,Exception) else None,return_value=reply):
                    self.assertFalse(m.append_optional(s,serial_path=m.PORT))
            self.assertEqual(s,SNAPSHOT)
    def test_scope_and_duplicates(self):
        for s,port,identity in [(SNAPSHOT,"/dev/ttyUSB0",IDENT),(SNAPSHOT,m.PORT,{}),
                    ({**SNAPSHOT,"identity":{"verified":False}},m.PORT,IDENT),
                    ({**SNAPSHOT,"entities":[*SNAPSHOT["entities"],m.entity(1)]},m.PORT,IDENT)]:
            with patch("device_config.load_device_identity",return_value=identity),patch.object(m.subprocess,"run") as run:
                self.assertFalse(m.append_optional(copy.deepcopy(s),serial_path=port));run.assert_not_called()

class Cumulative(unittest.TestCase):
    def test_exact_delta(self):
        def before(p):return subprocess.check_output(["git","show",BASE+":"+p],cwd=ROOT)
        def after(p):return (ROOT/p).read_bytes()
        p="iqfanda-agent/contracts/manual_battery_release.json"
        prev,cur=json.loads(before(p)),json.loads(after(p))
        self.assertEqual(cur["agent_version"],"0.1.192")
        self.assertEqual(cur["profiles"],prev["profiles"])
        self.assertEqual(cur["change_history"][:-1],prev["change_history"])
        self.assertTrue(set(prev["files"])<=set(cur["files"]))
        permitted={"iqfanda-agent/config.yaml",APP+"VERSION",APP+"f114_joint_release_r72.py",
            APP+"communication/midea_00019_power.py",APP+"f114_deye_telemetry_r107.py",
            ".github/workflows/f106-midea-00019-readonly.yml",".github/workflows/f114-r72-00015-candidate.yml",
            ".github/workflows/f181-solareast-cumulative-0188.yml"}
        self.assertEqual({k for k in prev["files"] if prev["files"][k]!=cur["files"][k]},permitted)
        for p in (APP+"communication/deye_50_hybrid_hv.py",APP+"communication/solareast_inventory_readonly.py",
            APP+"communication/solareast_readonly.py",APP+"command_worker.py",APP+"telemetrie_modulu.py",
            APP+"f114_joint_timing_r94.py",APP+"f114_tuv_local_r70.py",
            "iqfanda-agent/contracts/manual_battery_physical_evidence.json"):
            self.assertEqual(after(p),before(p),p)
        self.assertIn("0.1.192",joint.SUPPORTED_RUNTIME_VERSIONS)
        self.assertIn("0.1.192",midea.SUPPORTED_VERSIONS)
        self.assertEqual(joint.VERSION,"0.1.187")
        self.assertEqual(timing.VERSION,"0.1.187")

class Timing192(old.Timing):
    def setUp(self):
        super().setUp()
        self.enter(patch.object(joint,"installed_version",lambda:"0.1.192"))
    def test_signed_187_offline_upgrade(self):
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

if __name__=="__main__":unittest.main(verbosity=2)
