"""Only fixture HA calls. No physical writes, no network, no commissioning."""
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import timedelta
import unittest
from unittest.mock import patch
import sys, types, os
from test_f114_aku_local_r63 import FakeHA, fixture, NOW
from f114_aku_pair_executor_r64 import Commission
from f114_aku_settings import IDENTITY, revision, KEY
import f114_aku_runtime_r67 as r
from f114_aku_local_r63 import HEAT,DHW,SENSOR

# Standalone simulation also works without the rest of the Agent checkout.
try:import f114_heating_circuit_local as top
except ImportError:
    if os.environ.get('F114_R67_REQUIRE_REAL_TOP')=='1':raise
    import hashlib,json
    top=types.ModuleType('f114_heating_circuit_local')
    top.config_parts=lambda i,c:None
    top.revision=lambda x:hashlib.sha256(json.dumps(x,sort_keys=True).encode()).hexdigest()
    sys.modules[top.__name__]=top

class Sim(FakeHA):
    def __init__(self):
        super().__init__();old=self.devices.pop('sensor_reg');rid,ieee,model=r.SENSOR_PIN
        self.devices[rid]={**old,'device_reg_id':rid,'ieee':ieee,'model':model};self.reg[-1]['device_id']=rid
        self.events=[];self.automations=[];self.fail=False;self.partial=False
    def get_home_assistant_states(self):return deepcopy(self.automations)
    def write(self,entities,want):
        self.events.append(('write',entities,want));self.entities[entities[0]]['state']='on' if want else 'off'
        if self.fail:raise OSError('simulated transport failure')
        if not self.partial:self.entities[entities[1]]['state']='on' if want else 'off'

class Cases(unittest.TestCase):
    def setUp(self):
        self.h=Sim();self.cloud=fixture();self.cloud.update(timezone='Europe/Prague',settings={})
        self.cfg=self.cloud['module_runtime_configurations'][0]['configuration'];self.cfg['client_visibility']=True
        self.top={'season_mode':'winter'};self.ts=dict(identity=deepcopy(IDENTITY),phase='armed',status='active',owns_relay=True,readback_verified=True,locked=False,draft_sha256=top.revision(self.top),updated_utc=NOW.isoformat())
        self.c=Commission(deepcopy(IDENTITY),'a'*32,HEAT,HEAT,0,0,180,180,900,5,50,True,True,True,True,True)
        self.owner={'phase':'armed','commission':asdict(self.c)}
        for k in ('on_order','off_order'):self.owner['commission'][k]=list(self.owner['commission'][k])
        self.j={'identity':deepcopy(IDENTITY),'commission_id':self.c.commission_id,'phase':'confirmed','locked':False,'confirmed_on':False,'last_transition_utc':(NOW-timedelta(seconds=600)).isoformat()}
        self.t=NOW;self.persisted=[];self.read_cloud=lambda:self.cloud;self.read_owner=lambda:self.owner;self.read_top=lambda:self.ts
        self.p=patch.object(top,'config_parts',side_effect=lambda i,c:({'phase':'armed'},self.top));self.p.start();self.addCleanup(self.p.stop)
    def go(self,arm=True,identity=IDENTITY):
        return r.integrate(identity,self.cloud,self.h,top_status=self.ts,owner=self.owner,journal=self.j,persist=self.persist,read_cloud=self.read_cloud,read_owner=self.read_owner,read_top=self.read_top,now=lambda:self.t,wait=lambda x:setattr(self,'t',self.t+timedelta(seconds=x)),write_group=self.h.write,allow_arm=arm)
    def persist(self,j):self.persisted.append(deepcopy(j));self.h.events.append(('journal',j['phase']))
    def zero(self,x):self.assertEqual(x['writes'],0);self.assertFalse(any(e[0]=='write' for e in self.h.events))
    def test_review_disabled(self):
        x=self.go(False);self.zero(x);self.assertEqual(x['status'],'shadow');self.assertEqual(x['executor']['writes'],0);self.assertFalse(r.RELEASE_ARM_ENABLED)
    def test_foreign(self):self.assertIsNone(self.go(identity={}));self.assertFalse(self.h.reads)
    def test_start(self):
        x=self.go();self.assertEqual(x['status'],'confirmed');self.assertEqual(self.h.events,[('journal','transition'),('write',HEAT,True),('journal','confirmed')])
    def test_noop_running(self):
        self.j['confirmed_on']=True
        for e in HEAT:self.h.entities[e]['state']='on'
        x=self.go();self.zero(x);self.assertEqual(x['status'],'confirmed_noop')
    def test_stop(self):
        self.j['confirmed_on']=True;self.h.entities[SENSOR]['state']='50'
        for e in HEAT:self.h.entities[e]['state']='on'
        self.assertEqual(self.go()['status'],'confirmed');self.assertIn(('write',HEAT,False),self.h.events)
    def test_missing_owner(self):self.owner={};self.zero(self.go())
    def test_missing_journal(self):self.j={};self.zero(self.go())
    def test_missing_interlock(self):self.owner['commission']['physical_interlock_verified']=False;self.zero(self.go())
    def test_no_limits(self):self.owner['commission']['equipment_limits_verified']=False;self.zero(self.go())
    def test_no_recovery(self):self.owner['commission']['recovery_verified']=False;self.zero(self.go())
    def test_wrong_sensor(self):self.h.reg[-1]['device_id']='other';self.zero(self.go())
    def test_wrong_module(self):self.cloud['module_runtime_configurations'][0]['module_id']='foreign';self.zero(self.go())
    def test_wrong_timezone(self):self.cloud['timezone']='UTC';self.zero(self.go())
    def test_other_owner(self):self.cloud['settings']['conflicting']={'entity_id':HEAT[0]};self.zero(self.go())
    def test_local_automation(self):self.h.automations=[{'entity_id':'automation.some','state':'on'}];self.zero(self.go())
    def test_local_script(self):self.h.automations=[{'entity_id':'script.some','state':'on'}];self.zero(self.go())
    def test_top_stale(self):self.ts['updated_utc']=(NOW-timedelta(seconds=181)).isoformat();self.zero(self.go())
    def test_top_revision_changed(self):self.ts['draft_sha256']='x';self.zero(self.go())
    def test_owner_changed(self):self.read_owner=lambda:{};self.zero(self.go())
    def test_config_changed(self):
        new=deepcopy(self.cloud);new['module_runtime_configurations'][0]['configuration'][KEY]['draft']['static_c']=40;self.read_cloud=lambda:new;self.zero(self.go())
    def test_dhw_active(self):
        for e in DHW:self.h.entities[e]['state']='on'
        x=self.go();self.zero(x);self.assertEqual(x['status'],'confirmed_noop')
    def test_dhw_changes(self):
        def read():
            for e in DHW:self.h.entities[e]['state']='on'
            return self.cloud
        self.read_cloud=read;self.zero(self.go())
    def test_mixed(self):self.h.entities[HEAT[0]]['state']='on';self.zero(self.go())
    def test_partial_latched(self):self.h.partial=True;x=self.go();self.assertEqual(x['status'],'locked');self.assertEqual(self.persisted[-1]['phase'],'locked');self.assertEqual(x['writes'],1)
    def test_transport_latched(self):self.h.fail=True;x=self.go();self.assertEqual(x['status'],'locked');self.assertEqual(self.persisted[-1]['phase'],'locked')
    def test_restart_no_replay(self):self.j['phase']='transition';self.zero(self.go())
    def test_minimum_cycle(self):self.j['last_transition_utc']=NOW.isoformat();self.zero(self.go())
    def test_block_disk(self):
        def nope(j):raise OSError('disk')
        self.persist=nope;self.zero(self.go())
    def test_reauthorize_after_intent(self):
        original=self.persist
        def change(j):original(j);self.owner={}
        self.persist=change;x=self.go();self.assertEqual(x['status'],'locked');self.assertFalse(any(e[0]=='write' for e in self.h.events))

if __name__=='__main__':unittest.main(verbosity=2)
