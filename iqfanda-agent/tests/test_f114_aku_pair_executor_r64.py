"""Mocked I/O only: no HA connection, no real equipment, no network."""
import unittest
from datetime import datetime, timezone, timedelta
from dataclasses import replace
from copy import deepcopy
from f114_aku_local_r63 import HEAT,DHW,IDENTITY
from f114_aku_pair_executor_r64 import Commission,IO,execute
NOW=datetime(2026,11,28,16,10,tzinfo=timezone.utc)
CID='a'*32
REV='b'*64
class Fake:
    def __init__(self,on=False,want=True):
        self.t=NOW;self.pair={e:on for e in HEAT}|{e:False for e in DHW};self.events=[];self.journal=None;self.deny_at=None;self.ignore_at=None;self.fail_at=None;self.dhw_after=None;self.persist_fails=False;self.write_count=0
        self.c=Commission(deepcopy(IDENTITY),CID,HEAT,HEAT[::-1],2,3,180,180,900,5,50,True,True,True,True,True)
        self.s=dict(identity=deepcopy(IDENTITY),phase='shadow',status='shadow',shadow_ready=True,readback_verified=True,physical_control_active=False,service_called=False,updated_utc=NOW.isoformat(),draft_sha256=REV,desired_on=want,heat_pair_on=[on]*2,dhw_pair_on=[False]*2,season_allowed=True,target_c=50,start_c=47,buffer_c=44.7 if want else 50,buffer_age_s=1,proposed_pair=[want]*2)
        self.j=dict(identity=deepcopy(IDENTITY),commission_id=CID,phase='confirmed',locked=False,confirmed_on=on,last_transition_utc=(NOW-timedelta(seconds=600)).isoformat())
    def io(self):return IO(self.auth,self.read,self.write,self.persist,self.wait,lambda:self.t)
    def auth(self,c,rev,e,v,pair):self.events.append(('auth',e,v));return self.deny_at!=self.write_count+1
    def read(self):return dict(self.pair)
    def write(self,e,v):
        self.write_count+=1;self.events.append(('write',e,v));
        if self.fail_at==self.write_count:raise OSError('mock write failure')
        if self.ignore_at!=self.write_count:self.pair[e]=v
        if self.dhw_after==self.write_count:
            self.pair[DHW[0]]=self.pair[DHW[1]]=True
    def persist(self,j):
        if self.persist_fails:raise OSError('mock disk failure')
        self.journal=deepcopy(j);self.events.append(('journal',j['phase']))
    def wait(self,s):self.events.append(('wait',s));self.t+=timedelta(seconds=s)
    def go(self,identity=IDENTITY):return execute(identity,self.s,self.c,self.j,self.io())
class Tests(unittest.TestCase):
    def block(self,f):
        result=f.go();self.assertEqual(result['writes'],0);self.assertEqual(f.write_count,0);self.assertEqual(result['status'],'hold');return result
    def test_on_pair(self):
        f=Fake();x=f.go();self.assertEqual((x['status'],x['actual_pair_on']),('confirmed',[True,True]));self.assertEqual([a[1] for a in f.events if a[0]=='write'],list(HEAT))
    def test_off_pair(self):
        f=Fake(True,False);x=f.go();self.assertEqual(x['actual_pair_on'],[False,False]);self.assertEqual([a[1] for a in f.events if a[0]=='write'],list(HEAT[::-1]))
    def test_noop(self):
        f=Fake(True,True);self.assertEqual(f.go()['status'],'confirmed_noop');self.assertEqual(f.write_count,0)
    def test_foreign(self):
        f=Fake();self.assertEqual(f.go({})['status'],'foreign_installation');self.assertEqual(f.events,[])
    def test_no_commission(self):
        f=Fake();f.c=None;self.block(f)
    def test_owner_missing(self):
        f=Fake();f.c=replace(f.c,exclusive_owner_verified=False);self.block(f)
    def test_interlock_missing(self):
        f=Fake();f.c=replace(f.c,physical_interlock_verified=False);self.block(f)
    def test_recovery_missing(self):
        f=Fake();f.c=replace(f.c,recovery_verified=False);self.block(f)
    def test_registry_missing(self):
        f=Fake();f.c=replace(f.c,registry_verified=False);self.block(f)
    def test_no_limits(self):
        f=Fake();f.c=replace(f.c,equipment_limits_verified=False);self.block(f)
    def test_wrong_order(self):
        f=Fake();f.c=replace(f.c,on_order=(HEAT[0],DHW[0]));self.block(f)
    def test_duplicate_order(self):
        f=Fake();f.c=replace(f.c,on_order=(HEAT[0],HEAT[0]));self.block(f)
    def test_delay(self):
        f=Fake();f.go();self.assertIn(('wait',2),f.events)
    def test_min_off(self):
        f=Fake();f.j['last_transition_utc']=NOW.isoformat();self.assertEqual(self.block(f)['reason'],'minimum_cycle_time')
    def test_min_on(self):
        f=Fake(True,False);f.j['last_transition_utc']=NOW.isoformat();self.assertEqual(self.block(f)['reason'],'minimum_cycle_time')
    def test_missing_journal(self):
        f=Fake();f.j=None;self.block(f)
    def test_inflight_journal(self):
        f=Fake();f.j['phase']='transition';self.block(f)
    def test_locked_journal(self):
        f=Fake();f.j['locked']=True;self.block(f)
    def test_foreign_journal(self):
        f=Fake();f.j['commission_id']='c'*32;self.block(f)
    def test_stale_observation(self):
        f=Fake();f.s['updated_utc']=(NOW-timedelta(seconds=31)).isoformat();self.block(f)
    def test_stale_sensor(self):
        f=Fake();f.s['buffer_age_s']=901;self.block(f)
    def test_limit(self):
        f=Fake();f.c=replace(f.c,max_target_c=45);self.block(f)
    def test_season(self):
        f=Fake();f.s['season_allowed']=False;self.block(f)
    def test_unknown_relay(self):
        f=Fake();f.pair[HEAT[1]]=None;self.block(f)
    def test_dhw_already_on(self):
        f=Fake();f.pair[DHW[0]]=f.pair[DHW[1]]=True;f.s['dhw_pair_on']=[True,True];self.block(f)
    def test_external_relay_change(self):
        f=Fake();f.pair[HEAT[1]]=True;self.block(f)
    def test_first_authorize_refused(self):
        f=Fake();f.deny_at=1;self.block(f)
    def test_disk_intent_failure(self):
        f=Fake();f.persist_fails=True;self.block(f)
    def test_intent_precedes_each_write(self):
        f=Fake();f.go();self.assertTrue(all(f.events[i-1]==('journal','transition') for i,x in enumerate(f.events) if x[0]=='write'));self.assertEqual(f.journal['phase'],'confirmed')
    def test_first_readback_failure(self):
        f=Fake();f.ignore_at=1;x=f.go();self.assertEqual((x['status'],x['writes'],f.journal['phase']),('locked',1,'locked'));self.assertFalse(f.pair[HEAT[1]])
    def test_second_failure_no_compensation(self):
        f=Fake();f.fail_at=2;x=f.go();self.assertEqual((x['status'],x['writes'],f.journal['phase']),('locked',2,'locked'));self.assertEqual([f.pair[e] for e in HEAT],[True,False])
    def test_second_authorization_refused(self):
        f=Fake();f.deny_at=2;x=f.go();self.assertEqual((x['status'],x['writes']),('locked',1))
    def test_dhw_changes_mid_transition(self):
        f=Fake();f.dhw_after=1;x=f.go();self.assertEqual((x['status'],x['writes']),('locked',1))
    def test_no_replay_after_partial(self):
        f=Fake();f.fail_at=2;f.go();f.j=f.journal;f.write_count=0;self.block(f)
    def test_never_writes_dhw_or_pump(self):
        for on,want in [(False,True),(True,False)]:
            f=Fake(on,want);f.go();self.assertEqual({a[1] for a in f.events if a[0]=='write'},set(HEAT))
    def test_draft_revision_required(self):
        f=Fake();f.s['draft_sha256']=None;self.block(f)
    def test_demand_inconsistent(self):
        f=Fake();f.s['buffer_c']=50;self.assertEqual(self.block(f)['reason'],'demand_does_not_match_observation')
    def test_pair_plan_required(self):
        f=Fake();f.s['proposed_pair']=[False,True];self.block(f)
    def test_no_physical_control_flag_in_shadow(self):
        f=Fake();f.s['physical_control_active']=True;self.block(f)
if __name__=='__main__':unittest.main(verbosity=2)
