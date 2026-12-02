"""Synthetic transport tests using recorded 00016 evidence; no physical I/O."""
import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
import tempfile
import threading
import unittest
from communication import solareast_00016_live as live

# The values below come from the R8 and R11D diagnostic evidence. Not verified engineering values.
BASE = {0: 4, 1: 0, 2: 0, 3: 0, 4: 0, 5: 0, 6: 0, 7: 0, 8: 0, 9: 0, 10: 0, 11: 0, 12: 0, 13: 0, 14: 0, 25: 32832, 26: 161, 27: 0, 28: 4, 29: 3327, 30: 7708, 31: 2144, 32: 0, 33: 65535, 43: 99, 44: 0, 45: 1, 64: 60, 65: 40, 66: 281, 67: 0, 68: 183, 69: 168, 70: 75, 71: 3, 72: 46, 73: 65517, 74: 65528, 75: 65524, 76: 43, 77: 65521, 78: 46, 79: 46, 80: 48, 81: 0, 82: 0, 83: 145, 84: 2, 85: 25, 86: 1, 87: 36, 88: 33, 89: 4, 90: 196, 91: 1638, 92: 320, 93: 515, 114: 65486, 115: 7, 116: 24, 117: 48, 769: 30, 770: 50, 771: 40, 772: 1, 773: 0}
NEW = {0: 4, 1: 0, 2: 0, 3: 0, 4: 0, 5: 0, 6: 0, 7: 0, 8: 0, 9: 0, 10: 0, 11: 0, 12: 0, 13: 0, 14: 0, 25: 32832, 26: 161, 27: 0, 28: 4, 29: 3327, 30: 7708, 31: 2144, 32: 0, 33: 65535, 43: 99, 44: 0, 45: 1, 64: 60, 65: 40, 66: 281, 67: 0, 68: 183, 69: 168, 70: 75, 71: 3, 72: 46, 73: 65517, 74: 65529, 75: 65524, 76: 43, 77: 65521, 78: 46, 79: 46, 80: 50, 81: 0, 82: 0, 83: 145, 84: 4, 85: 25, 86: 1, 87: 36, 88: 33, 89: 4, 90: 196, 91: 1638, 92: 320, 93: 515, 114: 65486, 115: 7, 116: 24, 117: 48, 769: 30, 770: 50, 771: 40, 772: 1, 773: 1}

class Response:
    def __init__(self, values, error=False): self.registers=list(values); self.error=error
    def isError(self): return self.error

class Client:
    def __init__(self, values, mode='ok'):
        self.values=values; self.mode=mode; self.calls=[]; self.closed=False
    def connect(self): return self.mode != 'connect'
    def read_holding_registers(self, *, address, count, device_id):
        assert device_id == 1
        self.calls.append((address,count))
        if self.mode == 'io' and len(self.calls)==3: raise OSError('synthetic')
        if address==0x0360:
            vals = (446,0,1,143) if (self.mode=='signature' or self.mode=='end_signature' and len(self.calls)>1) else live.SIGNATURE
        else: vals=[self.values[a] for a in range(address,address+count)]
        if self.mode=='count' and len(self.calls)==2: vals=vals[:-1]
        if self.mode=='type' and len(self.calls)==2: vals=[True]*count
        return Response(vals,self.mode=='error' and len(self.calls)==2)
    def close(self):
        self.closed=True
        if self.mode=='close': raise OSError('synthetic')

class Tests(unittest.TestCase):
    def setUp(self):
        with live._STATE_LOCK: live._STATE=live._STATE_MONO=None
    def sample(self, values=BASE, mode='ok', **extra):
        c=Client(values,mode); lock=threading.Lock()
        opts=dict(identity=dict(live.IDENTITY),exclusive_owner_confirmed=True,
                  client_factory=lambda **kw:c,lock_factory=lambda _:lock,
                  port_check=lambda _:None,sleep=lambda _:None)
        opts.update(extra)
        return live.read_local_snapshot(**opts),c,lock
    def test_exact_plan_readonly(self):
        s,c,l=self.sample()
        self.assertTrue(s['valid']);self.assertEqual(c.calls,[(0x0360,4),*live.BLOCKS,(0x0360,4)])
        self.assertEqual(len(s['raw_records']),len(live.ADDRESSES));self.assertTrue(c.closed);self.assertFalse(l.locked())
        self.assertFalse(s['control_enabled']);self.assertFalse(s['engineering_units_verified'])
    def test_real_evidence_changes(self):
        a,_,_=self.sample();b,_,_=self.sample(NEW)
        self.assertEqual(a['fields']['water_outlet_temperature']['raw_u16'],48)
        self.assertEqual(b['fields']['water_outlet_temperature']['raw_u16'],50)
        self.assertEqual(b['fields']['outside_temperature']['int16_view'],-7)
        self.assertEqual(b['fields']['requested_on_off']['raw_u16'],1)
    def test_component_roles(self):
        s,_,_=self.sample();self.assertIn('controller_enabled_indicated',s['indicators'])
        for k in ('fan_output_indicated','compressor_output_indicated','main_pump_output_indicated','unit_running_indicated'):
            self.assertIn(k,s['indicators']);self.assertFalse(s['indicators'][k]['physical_function_verified'])
    def test_mismatch_identity_no_read(self):
        with self.assertRaises(live.SnapshotError): self.sample(identity={**live.IDENTITY,'site_id':'other'})
    def test_wrong_serial(self):
        self.assertFalse(live.matches({**live.IDENTITY,'serial_number':'other'}))
    def test_wrong_port(self):
        with self.assertRaises(live.SnapshotError): self.sample(port_path='/dev/ttyUSB0')
    def test_no_owner_permission(self):
        with self.assertRaises(live.SnapshotError): self.sample(exclusive_owner_confirmed=False)
    def test_lock_busy(self):
        class Busy:
            def acquire(self,timeout): return False
            def release(self): raise AssertionError('not acquired')
        s,c,_=self.sample(lock_factory=lambda _:Busy());self.assertEqual(s['reason'],'BUS_LOCK_BUSY');self.assertEqual(c.calls,[])
    def test_all_transport_failures(self):
        for mode in ('connect','io','signature','end_signature','count','type','error','close'):
            with self.subTest(mode=mode):
                s,c,l=self.sample(mode=mode);self.assertFalse(s['valid']);self.assertEqual(s['fields'],{});self.assertEqual(s['indicators'],{});self.assertFalse(l.locked());self.assertTrue(c.closed)
    def test_deadline(self):
        times=iter([0,16]);s,_,_=self.sample(monotonic=lambda:next(times));self.assertEqual(s['reason'],'SNAPSHOT_DEADLINE')
    @unittest.skipUnless(os.name == "posix", "Linux-only filesystem permissions")
    def test_marker_default_disabled(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertFalse(live.local_enabled(Path(td)/'missing'))
    @unittest.skipUnless(os.name == "posix", "Linux-only filesystem permissions")
    def test_marker_exact_and_private(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'enable.json';p.write_text(json.dumps(live.ENABLE_RECORD));p.chmod(0o600)
            self.assertTrue(live.local_enabled(p));p.chmod(0o644);self.assertFalse(live.local_enabled(p))
            p.chmod(0o600);p.write_text(json.dumps({**live.ENABLE_RECORD,'modbus_writes':True}));self.assertFalse(live.local_enabled(p))
    def test_disabled_no_io(self):
        calls=[];s=live.run_cycle(live.IDENTITY,enabled=lambda:False,reader=lambda **kw:calls.append(kw),persist=lambda _:None)
        self.assertFalse(s['valid']);self.assertEqual(calls,[])
    def test_revoke_after_cycle(self):
        enabled=iter([True,False]);s=live.run_cycle(live.IDENTITY,enabled=lambda:next(enabled),reader=lambda **kw:self.sample()[0],persist=lambda _:None)
        self.assertFalse(s['valid']);self.assertEqual(s['reason'],'LOCAL_APPROVAL_REVOKED')
    def test_heartbeat_exact_owner_and_freshness(self):
        s,_,_=self.sample();live.record_state(s,monotonic=lambda:100)
        result=live.heartbeat_status(live.IDENTITY,monotonic=lambda:120)
        self.assertTrue(result['valid']);self.assertEqual(result['raw_records'],s['raw_records']);self.assertEqual(result['completed_at_utc'],s['completed_at_utc'])
        self.assertIsNone(live.heartbeat_status({**live.IDENTITY,'site_id':'other'}))
        self.assertEqual(live.heartbeat_status(live.IDENTITY,monotonic=lambda:131)['reason'],'LOCAL_SAMPLE_STALE')
        self.assertEqual(live.heartbeat_status(live.IDENTITY,monotonic=lambda:99)['reason'],'LOCAL_SAMPLE_STALE')
    def test_wall_clock_stale(self):
        s,_,_=self.sample();s['completed_at_utc']=(datetime.now(timezone.utc)-timedelta(seconds=90)).isoformat();live.record_state(s,monotonic=lambda:100)
        self.assertFalse(live.heartbeat_status(live.IDENTITY,monotonic=lambda:101)['valid'])
    def test_failure_removes_previous_data(self):
        s,_,_=self.sample();live.record_state(s);live.record_state(live.inactive('BUS_LOCK_BUSY'))
        a=live.heartbeat_status(live.IDENTITY);self.assertFalse(a['valid']);self.assertEqual(a['raw_records'],[])
    @unittest.skipUnless(os.name == "posix", "Linux-only atomic private runtime cache")
    def test_local_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            target=Path(td)/'runtime';s,_,_=self.sample();live.persist_runtime(s,target)
            p=target/'snapshot.json';self.assertTrue(json.loads(p.read_text())['valid'])
            live.persist_runtime(live.inactive('BUS_LOCK_BUSY'),target);self.assertFalse(json.loads(p.read_text())['valid'])

if __name__=='__main__': unittest.main()
