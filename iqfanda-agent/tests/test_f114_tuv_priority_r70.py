"""R70 offline tests using simulated HA and temporary files only."""
import unittest, tempfile, json, threading, sys, types
from datetime import timedelta
from pathlib import Path
from copy import deepcopy
from unittest.mock import patch
import f114_tuv_priority_r70 as p
import f114_tuv_local_r70 as r
import f114_tuv_settings_r69 as settings
import f114_aku_live_r68 as legacy
from f114_aku_settings import IDENTITY, KEY
from f114_aku_local_r63 import SENSOR, PUMP
from f114_aku_pair_executor_r64 import Stop
import test_f114_aku_runtime_r67 as fixtures
from test_f114_aku_runtime_r67 import NOW, top

AKU,TUV=p.AKU,p.TUV

class Cases(unittest.TestCase):
    def setUp(self):
        fixtures.Cases.setUp(self)
        self.dir=tempfile.TemporaryDirectory();self.addCleanup(self.dir.cleanup);path=Path(self.dir.name)
        for mod,name,value in [(r,'OWNER_PATH',path/'owner.json'),(r,'JOURNAL_PATH',path/'journal.json'),(r,'STATUS_PATH',path/'status.json'),(legacy,'OWNER_PATH',path/'old-owner.json'),(legacy,'JOURNAL_PATH',path/'old-journal.json'),(r,'RELEASE_ARM_ENABLED',True),(r,'device_identity',lambda:IDENTITY),(r,'clock',lambda:self.t),(top,'_LOCK',threading.RLock()),(top,'load_json',self.load_json),(top,'get_local_status',lambda i:self.ts)]:self.enter(patch.object(mod,name,value,create=True))
        self.enter(patch.dict(sys.modules,{'device_config':types.SimpleNamespace(load_cached_cloud_config=lambda:self.cloud)}))
        self.enter(patch.object(r.time,'sleep',lambda _:None))
        rid,ieee,model=r.TUV_PIN
        self.h.reg.append({'entity_id':r.TUV_SENSOR,'device_id':rid,'platform':'zha','disabled_by':None});self.h.devices[rid]={'device_reg_id':rid,'ieee':ieee,'model':model,'manufacturer':'SONOFF','available':True}
        self.h.entities[r.TUV_SENSOR]={'entity_id':r.TUV_SENSOR,'state':'44','attributes':{'device_class':'temperature','unit_of_measurement':'°C'},'last_reported':NOW.isoformat()}
        self.h.entities[PUMP]={'entity_id':PUMP,'state':'off'}
        self.cfg['f49_r28_optional_points_v1']['dhw_temperature']={'mode':'entity','entity_id':r.TUV_SENSOR}
        self.cfg['schema_entity_bindings_v1']['boiler-temperature']={'entity_id':r.TUV_SENSOR,'transport':'zigbee'}
        self.cfg[settings.KEY]={'identity':deepcopy(IDENTITY),'draft':dict(settings.default(),mode='static',static_c=50,hysteresis_c=3)}
        self.approval=dict(identity=deepcopy(IDENTITY),commission_id='b'*32,parallel_confirmed=True,physical_interlock_verified=True,exclusive_owner_verified=True,equipment_limits_verified=True,fault_recovery_verified=True,independent_safety_verified=True,registry_verified=True,aku_min_c=5,aku_max_c=50,tuv_min_c=20,tuv_max_c=50,sensor_max_age_s=900,min_on_s=180,min_off_s=180)
        self.events=[];self.h.home_assistant_request=r.guarded_rest(self.raw)
        self.t=NOW;self.partial=False;self.fail=False;self.flip=False
    def enter(self,m):m.start();self.addCleanup(m.stop)
    @staticmethod
    def load_json(path):
        try:return json.loads(Path(path).read_text(encoding='utf-8'))
        except (OSError,ValueError):return {}
    def raw(self,*,path,method='GET',payload=None):
        if method=='GET':return self.h.get_entity_state(path.rsplit('/',1)[-1])
        es=payload.get('entity_id');es=[es] if isinstance(es,str) else es
        wanted=path.endswith('/turn_on');self.events.append((tuple(es),wanted))
        if tuple(es) in (AKU,TUV):
            self.assertEqual(self.load_json(r.JOURNAL_PATH)['phase'],'transition')
            if wanted:self.assertTrue(all(self.h.entities[e]['state']=='off' for e in (TUV if tuple(es)==AKU else AKU)))
        for index,e in enumerate(es):
            if index and self.partial:break
            self.h.entities[e]['state']='on' if wanted else 'off'
        if self.flip:self.h.entities[(TUV if tuple(es)==AKU else AKU)[0]]['state']='on'
        if self.fail:raise OSError('fake transport')
        return []
    def pair(self,a=False,b=False):
        for e in AKU:self.h.entities[e]['state']='on' if a else 'off'
        for e in TUV:self.h.entities[e]['state']='on' if b else 'off'
    def temp(self,a=None,b=None):
        for e,v in ((SENSOR,a),(r.TUV_SENSOR,b)):
            if v is not None:self.h.entities[e].update(state=str(v),last_reported=self.t.isoformat())
    def advance(self,s=181):
        self.t+=timedelta(seconds=s);self.ts['updated_utc']=self.t.isoformat()
        for e in (SENSOR,r.TUV_SENSOR):self.h.entities[e]['last_reported']=self.t.isoformat()
    def seed(self,a=False,b=False,ad=None,bd=None):
        self.pair(a,b);legacy.durable(r.OWNER_PATH,self.approval)
        j=p.seed(self.approval,r.aku_runtime.read_pairs(self.h),self.t-timedelta(seconds=600));j.update(aku_demand=a if ad is None else ad,tuv_demand=b if bd is None else bd);legacy.durable(r.JOURNAL_PATH,j)
    def go(self):return r.cycle(IDENTITY,self.cloud,self.h)
    def obs(self,prior=None,c=None):return r.observed(IDENTITY,self.cloud,self.h,self.ts,prior or {},c or self.approval,self.t)[0]
    def journal(self):return self.load_json(r.JOURNAL_PATH)
    def test_full_priority_resume_deadband(self):
        self.seed(a=True);self.temp(a=48,b=47)
        x=self.go();self.assertEqual(x['action'],'tuv_priority_stop_aku');self.assertEqual(self.events,[(AKU,False)]);self.assertFalse(any(x['pairs'].values()))
        self.assertTrue(self.journal()['aku_demand']);self.assertTrue(self.journal()['tuv_demand'])
        self.advance();self.temp(b=48);self.assertEqual(self.go()['action'],'tuv_priority_start');self.assertEqual(self.events[-1],(TUV,True))
        self.advance();self.temp(b=49);self.assertEqual(self.go()['action'],'tuv_priority_heating');self.assertEqual(len(self.events),2)
        self.advance();self.temp(b=50);self.assertEqual(self.go()['action'],'tuv_satisfied_stop_tuv');self.assertEqual(self.events[-1],(TUV,False))
        self.advance();self.assertEqual(self.go()['action'],'aku_resume_or_start');self.assertEqual(self.events,[(AKU,False),(TUV,True),(TUV,False),(AKU,True)])
    def test_both_need_tuv_first(self):self.seed();self.assertEqual(self.go()['action'],'tuv_priority_start');self.assertEqual(self.events,[(TUV,True)])
    def test_tuv_summer(self):self.seed();self.top['season_mode']='summer';self.ts['draft_sha256']=top.revision(self.top);self.assertEqual(self.go()['action'],'tuv_priority_start')
    def test_aku_satisfied_after_tuv(self):self.seed(b=True,ad=True);self.temp(a=50,b=50);self.go();self.advance();self.assertEqual(self.go()['action'],'both_satisfied');self.assertEqual(self.events,[(TUV,False)])
    def test_aku_only(self):self.seed();self.temp(b=50);self.assertEqual(self.go()['action'],'aku_resume_or_start');self.assertEqual(self.events,[(AKU,True)])
    def test_tuv_off_explicit(self):self.seed(b=True);self.cfg[settings.KEY]['draft']['mode']='off';self.assertEqual(self.go()['action'],'tuv_satisfied_stop_tuv');self.assertEqual(self.events,[(TUV,False)])
    def test_missing_tuv_draft(self):self.seed();del self.cfg[settings.KEY];self.assertEqual(self.go()['status'],'hold');self.assertFalse(self.events)
    def test_missing_approval(self):self.seed();self.approval['physical_interlock_verified']=False;legacy.durable(r.OWNER_PATH,self.approval);self.assertEqual(self.go()['status'],'hold');self.assertFalse(self.events)
    def test_missing_journal(self):self.seed();r.JOURNAL_PATH.unlink();self.assertEqual(self.go()['status'],'hold');self.assertFalse(self.events)
    def test_registry_changed(self):self.seed();self.h.reg[-1]['device_id']='other';self.assertEqual(self.go()['status'],'hold');self.assertFalse(self.events)
    def test_tuv_mapping_changed(self):self.seed();self.cfg['schema_entity_bindings_v1']['boiler-temperature']['entity_id']=SENSOR;self.assertEqual(self.go()['status'],'hold');self.assertFalse(self.events)
    def test_stale_tuv_no_start(self):self.seed();self.h.entities[r.TUV_SENSOR]['last_reported']=(NOW-timedelta(seconds=901)).isoformat();self.assertEqual(self.go()['action'],'tuv_unknown_hold');self.assertFalse(self.events)
    def test_stale_tuv_stops_known_running(self):self.seed(a=True);self.h.entities[r.TUV_SENSOR]['last_reported']=(NOW-timedelta(seconds=901)).isoformat();self.assertEqual(self.go()['action'],'tuv_unknown_stop_active');self.assertEqual(self.events,[(AKU,False)])
    def test_stale_aku_does_not_block_valid_tuv(self):self.seed();self.h.entities[SENSOR]['last_reported']=(NOW-timedelta(seconds=901)).isoformat();self.assertEqual(self.go()['action'],'tuv_priority_start')
    def test_future_tuv_no_start(self):self.seed();self.h.entities[r.TUV_SENSOR]['last_reported']=(NOW+timedelta(seconds=1)).isoformat();self.assertEqual(self.go()['action'],'tuv_unknown_hold');self.assertFalse(self.events)
    def test_unknown_relay_no_writes(self):self.seed();self.h.entities[AKU[0]]['state']='unavailable';self.assertEqual(self.go()['status'],'hold');self.assertFalse(self.events)
    def test_mixed_latch(self):self.seed();self.h.entities[AKU[0]]['state']='on';self.assertEqual(self.go()['status'],'locked');self.assertFalse(self.events)
    def test_both_on_latch(self):self.seed();self.pair(True,True);self.assertEqual(self.go()['status'],'locked');self.assertFalse(self.events)
    def test_other_owner(self):self.seed();self.h.automations=[{'entity_id':'automation.else','state':'on'}];self.assertEqual(self.go()['status'],'hold');self.assertFalse(self.events)
    def test_minimum_off(self):self.seed(a=True);self.go();self.assertEqual(self.go()['reason'],'equipment_minimum_cycle');self.assertEqual(self.events,[(AKU,False)])
    def test_minimum_on(self):self.seed(a=True);j=self.journal();j['last_transition_utc']=NOW.isoformat();legacy.durable(r.JOURNAL_PATH,j);self.assertEqual(self.go()['reason'],'equipment_minimum_cycle');self.assertFalse(self.events)
    def test_partial_latched_no_retry(self):self.seed();self.partial=True;self.assertEqual(self.go()['status'],'locked');self.assertEqual(self.journal()['phase'],'locked');self.go();self.assertEqual(self.events,[(TUV,True)])
    def test_transport_error_latched(self):self.seed();self.fail=True;self.assertEqual(self.go()['status'],'locked');self.go();self.assertEqual(len(self.events),1)
    def test_opposite_group_change_latches(self):self.seed();self.flip=True;self.assertEqual(self.go()['status'],'locked');self.assertEqual(len(self.events),1)
    def test_inflight_restart(self):self.seed();j=self.journal();j.update(phase='transition',locked=True);legacy.durable(r.JOURNAL_PATH,j);self.assertEqual(self.go()['status'],'hold');self.assertFalse(self.events)
    def test_release_disabled(self):self.seed();self.enter(patch.object(r,'RELEASE_ARM_ENABLED',False));self.enter(patch.object(legacy,'cycle',return_value={}));self.assertEqual(self.go()['status'],'shadow');self.assertFalse(self.events)
    def test_commission_no_write(self):self.assertEqual(r.commission_local(IDENTITY,self.cloud,self.h,self.approval)['status'],'commissioned_no_relay_write');self.assertFalse(self.events)
    def test_commission_no_recreate(self):self.seed();self.assertRaises(Stop,r.commission_local,IDENTITY,self.cloud,self.h,self.approval)
    def test_commission_refuse_legacy(self):legacy.durable(legacy.OWNER_PATH,{'dummy':True});self.assertRaises(Stop,r.commission_local,IDENTITY,self.cloud,self.h,self.approval)
    def request(self,entities):return self.h.home_assistant_request(path='/services/switch/turn_on',method='POST',payload={'entity_id':entities})
    def test_guard_blocks_aku(self):self.seed();self.assertRaises(Stop,self.request,list(AKU));self.assertFalse(self.events)
    def test_guard_blocks_tuv(self):self.seed();self.assertRaises(Stop,self.request,list(TUV));self.assertFalse(self.events)
    def test_guard_preserves_secondary(self):self.seed();self.request(PUMP);self.assertEqual(self.events,[((PUMP,),True)])
    def test_guard_blocks_indirect(self):self.seed();self.assertRaises(Stop,self.h.home_assistant_request,path='/services/switch/turn_on',method='POST',payload={'area_id':'all'})
    def test_guard_refuses_without_intent(self):self.seed();self.assertRaises(Stop,r.dispatch,self.h,TUV,True)
    def test_guard_corrupt_marker(self):self.seed();r.OWNER_PATH.write_text('broken');self.assertRaises(Stop,self.request,list(TUV))
    def test_guard_foreign_unmodified(self):self.seed();self.enter(patch.object(r,'device_identity',lambda:{'device_uuid':'foreign'}));self.request(PUMP);self.assertEqual(len(self.events),1)
    def test_ws_guard(self):self.seed();f=r.guarded_websocket(lambda **kw:kw);self.assertEqual(f(command_type='zha/devices')['command_type'],'zha/devices');self.assertRaises(Stop,f,command_type='call_service',payload={'entity_id':TUV[0]})
    def test_foreign_cycle(self):self.assertIsNone(r.cycle({},self.cloud,self.h));self.assertFalse(self.h.reads)
    def test_same_shared_lock(self):self.assertIs(r.shared_lock(),top._LOCK)
    def test_foreign_plan(self):self.assertFalse(p.plan({},True,True,{}).group)
    def test_durable_journal_failure(self):
        self.seed();orig=legacy.durable
        def broken(path,obj):
            if path==r.JOURNAL_PATH:raise OSError('disk full')
            return orig(path,obj)
        with patch.object(legacy,'durable',broken):self.assertEqual(self.go()['status'],'hold')
        self.assertFalse(self.events)
    def test_tuv_demand_changed_before_write(self):
        self.seed();orig=legacy.durable
        def changed(path,obj):
            orig(path,obj)
            if path==r.JOURNAL_PATH and obj.get('phase')=='transition':self.temp(b=50)
        with patch.object(legacy,'durable',changed):self.assertEqual(self.go()['status'],'locked')
        self.assertFalse(self.events)

if __name__=='__main__':unittest.main(verbosity=2)
