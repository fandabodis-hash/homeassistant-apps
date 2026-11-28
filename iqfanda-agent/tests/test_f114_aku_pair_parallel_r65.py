"""R65 tests use only fake local IO; no HA/network or physical operations."""
from dataclasses import replace
from copy import deepcopy
import unittest
from test_f114_aku_pair_executor_r64 import Fake as R64Fake, NOW
from f114_aku_pair_parallel_r65 import ParallelIO, execute_parallel, local_ha_group_request
from f114_aku_local_r63 import HEAT,DHW,PUMP,IDENTITY

class Fake(R64Fake):
    def __init__(self,on=False,want=True):
        super().__init__(on,want)
        self.c=replace(self.c,on_delay_s=0,off_delay_s=0)
        self.partial=False; self.settle=False; self.fail=False; self.dhw_change=False
    def auth_group(self,c,rev,entities,wanted,before):
        self.events.append(('auth',entities,wanted))
        return self.deny_at is None
    def write_group(self,entities,wanted):
        self.write_count+=1;self.events.append(('write',entities,wanted))
        self.pair[entities[0]]=wanted
        if self.fail:raise OSError('mock partial transport failure')
        if not (self.partial or self.settle):self.pair[entities[1]]=wanted
        if self.dhw_change:self.pair[DHW[0]]=True
    def wait(self,s):
        super().wait(s)
        if self.settle:self.pair[HEAT[1]]=self.s['desired_on']
    def io(self):return ParallelIO(self.auth_group,self.read,self.write_group,self.persist,self.wait,lambda:self.t)
    def go(self,identity=IDENTITY):return execute_parallel(identity,self.s,self.c,self.j,self.io())

class Tests(unittest.TestCase):
    def block(self,f):
        x=f.go();self.assertEqual((x['status'],x['writes'],f.write_count),('hold',0,0));return x
    def test_single_on(self):
        f=Fake();x=f.go();self.assertEqual((x['status'],x['writes'],x['actual_pair_on']),('confirmed',1,[True,True]));self.assertEqual([a for a in f.events if a[0]=='write'],[('write',HEAT,True)])
    def test_single_off(self):
        f=Fake(True,False);x=f.go();self.assertEqual((x['status'],x['writes'],x['actual_pair_on']),('confirmed',1,[False,False]));self.assertEqual([a for a in f.events if a[0]=='write'],[('write',HEAT,False)])
    def test_no_lead_lag_wait(self):
        for on,want in ((False,True),(True,False)):
            f=Fake(on,want);f.go();self.assertFalse(any(a[0]=='wait' for a in f.events))
    def test_delayed_readback_is_not_second_write(self):
        f=Fake();f.settle=True;x=f.go();self.assertEqual((x['status'],x['writes']),('confirmed',1));self.assertIn(('wait',.5),f.events)
    def test_partial_latches(self):
        f=Fake();f.partial=True;x=f.go();self.assertEqual((x['status'],x['writes'],x['actual_pair_on'],f.journal['phase']),('locked',1,[True,False],'locked'))
    def test_partial_transport_error_latches(self):
        f=Fake();f.fail=True;x=f.go();self.assertEqual((x['status'],x['writes'],f.journal['phase']),('locked',1,'locked'))
    def test_no_replay(self):
        f=Fake();f.partial=True;f.go();f.j=f.journal;f.write_count=0;self.block(f)
    def test_dhw_change_latches(self):
        f=Fake();f.dhw_change=True;x=f.go();self.assertEqual((x['status'],x['writes']),('locked',1))
    def test_journal_before_request(self):
        f=Fake();f.go();i=next(i for i,a in enumerate(f.events) if a[0]=='write');self.assertEqual(f.events[i-1],('journal','transition'))
    def test_disk_failure_no_write(self):
        f=Fake();f.persist_fails=True;self.block(f)
    def test_no_approval_no_write(self):
        for key in ('exclusive_owner_verified','physical_interlock_verified','equipment_limits_verified','registry_verified','recovery_verified'):
            f=Fake();f.c=replace(f.c,**{key:False});self.block(f)
    def test_no_commission(self):
        f=Fake();f.c=None;self.block(f)
    def test_nonzero_lead_or_lag_refused(self):
        for k in ('on_delay_s','off_delay_s'):
            f=Fake();f.c=replace(f.c,**{k:2});self.assertEqual(self.block(f)['reason'],'parallel_no_lead_or_lag_required')
    def test_min_on(self):
        f=Fake(True,False);f.j['last_transition_utc']=NOW.isoformat();self.assertEqual(self.block(f)['reason'],'minimum_cycle_time')
    def test_min_off(self):
        f=Fake();f.j['last_transition_utc']=NOW.isoformat();self.assertEqual(self.block(f)['reason'],'minimum_cycle_time')
    def test_wrong_sensor_age(self):
        f=Fake();f.s['buffer_age_s']=901;self.block(f)
    def test_unknown_output(self):
        f=Fake();f.pair[HEAT[0]]=None;self.block(f)
    def test_mixed_initial_pair(self):
        f=Fake();f.pair[HEAT[0]]=True;self.block(f)
    def test_denied(self):
        f=Fake();f.deny_at=1;self.block(f)
    def test_noop(self):
        f=Fake(True,True);self.assertEqual(f.go()['status'],'confirmed_noop');self.assertEqual(f.write_count,0)
    def test_foreign(self):
        f=Fake();self.assertEqual(f.go({})['status'],'foreign_installation');self.assertEqual(f.events,[])
    def test_missing_journal(self):
        f=Fake();f.j=None;self.block(f)
    def test_group_service_exact_scope(self):
        class HA:
            def __init__(self):self.calls=[]
            def home_assistant_request(self,**kw):self.calls.append(kw)
        h=HA()
        for wanted in (True,False):local_ha_group_request(h,HEAT,wanted)
        self.assertEqual(h.calls,[{'path':'/services/switch/turn_on','method':'POST','payload':{'entity_id':list(HEAT)}},{'path':'/services/switch/turn_off','method':'POST','payload':{'entity_id':list(HEAT)}}])
        for entities,v in ((HEAT[::-1],True),((HEAT[0],DHW[0]),True),((HEAT[0],PUMP),True),(HEAT,1)):
            with self.assertRaises(Exception):local_ha_group_request(h,entities,v)
        self.assertEqual(len(h.calls),2)

if __name__=='__main__':unittest.main(verbosity=2)
