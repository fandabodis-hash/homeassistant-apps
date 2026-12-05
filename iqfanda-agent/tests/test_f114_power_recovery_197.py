"""Simulation only. Never import hardware, call HA or touch real /config."""
import json, os, sys, tempfile, types, unittest
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
import f114_power_recovery_r197 as m

NOW=datetime(2026,12,5,12,55,tzinfo=timezone.utc)
START=datetime(2026,12,5,12,18,53,tzinfo=timezone.utc)
BOOT='11111111-2222-3333-4444-555555555555'
OLD_BOOT='aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
I=dict(m.IDENTITY,device_token='test-only-credential')
O={'commission_id':'0'*32,'phase':'armed'}
C={'commission_id':m.JOINT_COMMISSION,'sensor_max_age_s':3600}
D={'pump_mode':'auto','thermostat_mode':'comfort'}
def states(pump=True,aku=False,tuv=False):return {m.PUMP:pump,**dict.fromkeys(m.PAIR[:2],aku),**dict.fromkeys(m.PAIR[2:],tuv)}
def top(pump=True):return dict(identity=dict(m.IDENTITY),commission_id=O['commission_id'],phase='armed',status='active',owns_relay=True,locked=False,physical_control_active=True,readback_verified=True,relay_on=pump,updated_utc=NOW.isoformat())
def journal(aku=True,tuv=False):return dict(identity=dict(m.IDENTITY),commission_id=m.JOINT_COMMISSION,phase='confirmed',locked=False,pairs={**dict.fromkeys(m.PAIR[:2],aku),**dict.fromkeys(m.PAIR[2:],tuv)},aku_demand=True,tuv_demand=False,last_transition_utc=NOW.isoformat(),updated_utc=NOW.isoformat())
def locked():return dict(journal(),phase='locked',locked=True,reason='unexpected_or_mixed_feedback',updated_utc=(START+timedelta(seconds=30)).isoformat())
class Pure(unittest.TestCase):
    def test_exact(self):self.assertTrue(m.exact(I));self.assertFalse(m.exact(dict(I,device_uuid='bad')));self.assertFalse(m.exact(dict(I,site_id='bad')))
    def test_foreign_serial(self):self.assertFalse(m.exact(dict(I,serial_number='00016')))
    def test_incident(self):self.assertTrue(m.incident_eligible(NOW,START,top(),locked(),O,C))
    def test_old_incident_outside_window(self):self.assertFalse(m.incident_eligible(NOW,START-timedelta(hours=1),top(),locked(),O,C))
    def test_new_same_boot_fault_after_audit(self):self.assertFalse(m.incident_eligible(NOW,START,top(),dict(locked(),updated_utc=NOW.isoformat()),O,C))
    def test_expired_incident(self):self.assertFalse(m.incident_eligible(NOW+timedelta(days=1),START,top(),locked(),O,C))
    def test_incident_mixed_pending_not_allowed(self):self.assertFalse(m.incident_eligible(NOW,START,top(),dict(locked(),pending_group=list(m.PAIR[:2])),O,C))
    def test_incident_ordinary_fault_not_allowed(self):self.assertFalse(m.incident_eligible(NOW,START,top(),dict(locked(),reason='pair_readback_timeout'),O,C))
    def test_incident_requires_top_active(self):self.assertFalse(m.incident_eligible(NOW,START,dict(top(),locked=True),locked(),O,C))
    def test_incident_preserves_top(self):
        t,j=m.make_plan(top(),locked(),O,C,states(),True,NOW);self.assertEqual(t,top());self.assertTrue(m.joint_healthy(j,C));self.assertFalse(any(j['pairs'].values()));self.assertTrue(j['aku_demand'])
    def test_incident_rejects_changed_top(self):
        with self.assertRaises(m.Hold):m.make_plan(top(),locked(),O,C,states(False),True,NOW)
    def test_incident_rejects_on(self):
        with self.assertRaises(m.Hold):m.make_plan(top(),locked(),O,C,states(True,True),True,NOW)
    def test_future_reboot(self):
        t,j=m.make_plan(top(),journal(),O,C,states(False),False,NOW);self.assertFalse(t['locked']);self.assertFalse(t['physical_control_active']);self.assertFalse(t['relay_on']);self.assertEqual(t['status'],'recovered_pending_cycle');self.assertTrue(j['aku_demand']);self.assertTrue(m.joint_healthy(j,C))
    def test_restored_expected_on(self):
        t,j=m.make_plan(top(),journal(),O,C,states(True,True),False,NOW);self.assertEqual(t,top());self.assertEqual(j,journal())
    def test_future_old_fault(self):
        with self.assertRaises(m.Hold):m.make_plan(top(),locked(),O,C,states(False),False,NOW)
    def test_inflight(self):
        with self.assertRaises(m.Hold):m.make_plan(top(),dict(locked(),pending_group=list(m.PAIR[:2])),O,C,states(),True,NOW)
    def test_wrong_owner(self):
        with self.assertRaises(m.Hold):m.make_plan(top(),dict(journal(),commission_id='bad'),O,C,states(),False,NOW)
    def test_mixed_feedback(self):
        a=states();a[m.PAIR[0]]=True
        with self.assertRaises(m.Hold):m.make_plan(top(),locked(),O,C,a,True,NOW)
    def test_both_on(self):
        with self.assertRaises(m.Hold):m.make_plan(top(),journal(),O,C,states(True,True,True),False,NOW)
    def test_unexpected_on(self):
        with self.assertRaises(m.Hold):m.make_plan(top(False),journal(False),O,C,states(True),False,NOW)
    def test_bad_feedback_type(self):
        with self.assertRaises(m.Hold):m.make_plan(top(),journal(),O,C,dict(states(),**{m.PUMP:1}),False,NOW)
    def test_missing_feedback(self):
        a=states();a.pop(m.PAIR[0]);self.assertFalse(m.stable_pairs({k:v for k,v in a.items() if k!=m.PUMP}))
    def test_two_samples(self):
        r=m.Recovery();self.assertFalse(r.twice('a',states(),0));self.assertFalse(r.twice('a',states(),14));self.assertTrue(r.twice('a',states(),15))
    def test_change_resets_samples(self):
        r=m.Recovery();self.assertFalse(r.twice('a',states(),0));self.assertFalse(r.twice('a',states(False),15));self.assertFalse(r.twice('b',states(False),30));self.assertTrue(r.twice('b',states(False),45))
    def test_expired_samples(self):
        r=m.Recovery();self.assertFalse(r.twice('a',states(),0));self.assertFalse(r.twice('a',states(),121))
    def test_postboot_relay(self):self.assertFalse(m.verify_relay({'entity_id':m.PUMP,'state':'off','last_updated':START.isoformat()},m.PUMP,NOW,START))
    def test_preboot_relay(self):
        with self.assertRaises(m.Hold):m.verify_relay({'entity_id':m.PUMP,'state':'off','last_updated':(START-timedelta(minutes=1)).isoformat()},m.PUMP,NOW,START)
    def test_invalid_relay(self):
        with self.assertRaises(m.Hold):m.verify_relay({'entity_id':m.PUMP,'state':'unavailable','last_updated':NOW.isoformat()},m.PUMP,NOW,START)
    def sensor(self,v='43.3',time=NOW,unit='°C'):return {'entity_id':m.SENSORS[1],'state':v,'last_updated':time.isoformat(),'attributes':{'device_class':'temperature','unit_of_measurement':unit}}
    def test_sensor(self):self.assertEqual(m.verify_sensor(self.sensor(),m.SENSORS[1],NOW,START,3600),43.3)
    def test_sensor_stale(self):
        with self.assertRaises(m.Hold):m.verify_sensor(self.sensor(time=START-timedelta(seconds=5)),m.SENSORS[1],NOW,START,3600)
    def test_sensor_unit(self):
        with self.assertRaises(m.Hold):m.verify_sensor(self.sensor(unit='F'),m.SENSORS[1],NOW,START,3600)
    def test_sensor_nan(self):
        with self.assertRaises(m.Hold):m.verify_sensor(self.sensor(v='nan'),m.SENSORS[1],NOW,START,3600)
    def test_ledger(self):self.assertEqual(m.ledger_valid(m.ready(BOOT,O,C,[]))['boot_id'],BOOT)
    def test_duplicate_nonce(self):
        with self.assertRaises(m.Hold):m.ledger_valid(m.ready(BOOT,O,C,[m.INCIDENT_ID,m.INCIDENT_ID]))
    @unittest.skipUnless(os.name=='posix','Linux file permissions')
    def test_private_file(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'f';p.write_text('{"a":1}');p.chmod(0o600);self.assertEqual(m.read_private(p),{'a':1});p.chmod(0o644)
            with self.assertRaises(m.Hold):m.read_private(p)
    @unittest.skipUnless(os.name=='posix','Linux symlink permissions')
    def test_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'f';p.write_text('{}');p.chmod(0o600);q=Path(d)/'link';q.symlink_to(p)
            with self.assertRaises(OSError):m.read_private(q)
class Integrated(unittest.TestCase):
    """In-memory disk, mock original adapters; no physical access."""
    def setUp(self):
        self.disk={};self.writes=[];self.actual=states();self.tm=0;self.boot=BOOT;self.start=START;self.now=NOW;self.cloud={'config_version':43,'device_uuid':I['device_uuid']};self.coord=m.Recovery()
        self.top=types.SimpleNamespace(STATE_PATH=Path('top'),config_parts=lambda i,c:(O,D),load_json=self.read,revision=m.digest)
        self.r=types.SimpleNamespace(JOURNAL_PATH=Path('joint'),OWNER_PATH=Path('owner'),local_claim=lambda:True,coord=types.SimpleNamespace(commission=lambda x:x),load=self.read,legacy=types.SimpleNamespace(durable=self.write),get_local_status=lambda i:{'physical_control_active':True,'status':'confirmed_noop','updated_utc':self.now.isoformat()})
        self.release=types.SimpleNamespace(receipt_ok=lambda:True)
        self.disk.update({self.top.STATE_PATH:top(),self.r.JOURNAL_PATH:locked(),self.r.OWNER_PATH:C})
        self.dc=types.SimpleNamespace(load_cached_cloud_config=lambda:self.cloud,load_device_identity=lambda:I)
        self.patches=[patch.object(m,'installed',lambda:'0.1.197'),patch.object(m,'utc',lambda:self.now),patch.object(m,'boot_info',lambda n:(self.boot,self.start)),patch.object(m,'read_private',lambda p:deepcopy(self.disk.get(p))),patch.object(m,'snapshot',lambda *a:(O,C,deepcopy(self.actual))),patch.object(m,'COORDINATOR',self.coord),patch.object(m.time,'monotonic',lambda:self.tm),patch.dict(sys.modules,{'device_config':self.dc})]
        for p in self.patches:p.start();self.addCleanup(p.stop)
    def read(self,p):return deepcopy(self.disk.get(p,{}))
    def write(self,p,v):self.disk[p]=deepcopy(v);self.writes.append(p)
    def run_pre(self):return m.precycle(I,self.cloud,None,self.top,self.r,self.release)
    def migrate(self):
        self.assertFalse(self.run_pre());self.tm+=15;self.assertFalse(self.run_pre())
    def test_incident_full_transaction(self):
        self.migrate();self.assertTrue(m.joint_healthy(self.read(self.r.JOURNAL_PATH),C));self.assertEqual(self.read(self.top.STATE_PATH),top());self.assertEqual(self.read(m.LEDGER)['consumed'],[m.INCIDENT_ID]);self.assertTrue(self.run_pre());self.assertLess(self.writes.index(m.BACKUP),self.writes.index(self.r.JOURNAL_PATH))
    def test_same_boot_lock_never_recovered_twice(self):
        self.migrate();self.disk[self.r.JOURNAL_PATH]=locked();n=len(self.writes);self.assertTrue(self.run_pre());self.assertEqual(len(self.writes),n)
    def test_future_boot(self):
        self.disk[m.LEDGER]=m.ready(OLD_BOOT,O,C,[]);self.disk[self.r.JOURNAL_PATH]=journal();self.actual=states(False);self.start=NOW-timedelta(seconds=120);self.assertFalse(self.run_pre());self.tm=15;self.assertFalse(self.run_pre());self.assertFalse(self.read(self.top.STATE_PATH)['relay_on']);self.assertEqual(self.read(m.LEDGER)['boot_id'],BOOT)
    def test_future_boot_owner_changed(self):
        self.disk[m.LEDGER]=m.ready(OLD_BOOT,dict(O,commission_id='x'),C,[])
        with self.assertRaises(m.Hold):self.run_pre()
    def test_two_readbacks(self):
        self.assertFalse(self.run_pre());self.assertNotIn(self.r.JOURNAL_PATH,self.writes);self.tm=14;self.assertFalse(self.run_pre());self.assertNotIn(self.r.JOURNAL_PATH,self.writes);self.tm=15;self.assertFalse(self.run_pre());self.assertIn(self.r.JOURNAL_PATH,self.writes)
    def test_config_changed_between_cycles(self):
        self.assertFalse(self.run_pre());self.tm=15;self.cloud['config_version']+=1;self.assertFalse(self.run_pre());self.assertNotIn(self.r.JOURNAL_PATH,self.writes)
    def test_pending_intent_resume(self):
        self.assertFalse(self.run_pre());self.tm=15
        original=self.r.legacy.durable
        def fail(p,v):
            if p==self.r.JOURNAL_PATH:raise OSError('simulated crash')
            original(p,v)
        self.r.legacy.durable=fail
        with self.assertRaises(OSError):self.run_pre()
        self.assertEqual(self.read(m.LEDGER)['phase'],'intent');self.r.legacy.durable=original;self.coord.reset();self.tm=30;self.assertFalse(self.run_pre());self.tm=45;self.assertFalse(self.run_pre());self.assertTrue(m.joint_healthy(self.read(self.r.JOURNAL_PATH),C))
    def test_pending_intent_changed_feedback(self):
        self.assertFalse(self.run_pre());self.tm=15;original=self.r.legacy.durable
        def fail(p,v):
            if p==self.r.JOURNAL_PATH:raise OSError()
            original(p,v)
        self.r.legacy.durable=fail
        with self.assertRaises(OSError):self.run_pre()
        self.r.legacy.durable=original;self.actual=states(True,True)
        with self.assertRaises(m.Hold):self.run_pre()
    def test_normal_other_boot_no_migration(self):
        self.start=NOW-timedelta(days=1);self.assertTrue(self.run_pre());self.assertEqual(self.writes,[])
    def test_checkpoint_only_confirmed(self):
        self.disk[self.r.JOURNAL_PATH]=journal();m.checkpoint(I,self.cloud,self.top,self.r,self.release);self.assertEqual(self.read(m.LEDGER)['boot_id'],BOOT)
    def test_checkpoint_rejects_lock(self):
        m.checkpoint(I,self.cloud,self.top,self.r,self.release);self.assertNotIn(m.LEDGER,self.disk)
    def test_checkpoint_report_after_recovery(self):
        self.migrate();self.assertFalse(self.read(m.STATUS)['physical_control_resumed']);m.checkpoint(I,self.cloud,self.top,self.r,self.release);self.assertTrue(self.read(m.STATUS)['physical_control_resumed'])
if __name__=='__main__':unittest.main(verbosity=2)
