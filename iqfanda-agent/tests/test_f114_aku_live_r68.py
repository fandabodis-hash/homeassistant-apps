"""R68 tests: temporary local files, mocked HA transport, no live network."""
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json, sys, types, threading, unittest
import test_f114_aku_runtime_r67 as fixtures
from test_f114_aku_runtime_r67 import NOW, top
from f114_aku_pair_executor_r64 import Stop
from f114_aku_local_r63 import HEAT, DHW, SENSOR, PUMP
from f114_aku_settings import IDENTITY
import f114_aku_runtime_r67 as runtime
import f114_aku_live_r68 as r

# Real R67 fixture already tests the full integration via fake HA.
# Reuse its setup without inheriting (and double-counting) test methods.
class Live(unittest.TestCase):
    def setUp(self):
        fixtures.Cases.setUp(self)
        t=TemporaryDirectory(); self.addCleanup(t.cleanup); self.path=Path(t.name)
        self.enter(patch.object(r,'OWNER_PATH',self.path/'owner.json'))
        self.enter(patch.object(r,'JOURNAL_PATH',self.path/'journal.json'))
        self.enter(patch.object(runtime,'STATUS_PATH',self.path/'runtime.json'))
        self.enter(patch.object(runtime.shadow,'STATE_PATH',self.path/'shadow.json'))
        self.enter(patch.object(r,'device_identity',lambda:IDENTITY))
        self.enter(patch.object(r,'RELEASE_ARM_ENABLED',True))
        self.enter(patch.object(top,'_LOCK',threading.RLock(),create=True))
        self.enter(patch.object(top,'load_json',self.load_json,create=True))
        self.enter(patch.object(top,'get_local_status',lambda i:self.ts,create=True))
        self.enter(patch.object(runtime,'clock',lambda:NOW))
        # integrate's default clock was bound before the patch; inject test clock
        # into the real function, not replace the integration with a fake.
        orig=runtime.integrate
        self.enter(patch.object(runtime,'integrate',lambda *a,**k:orig(*a,**k,now=lambda:NOW,wait=lambda _:None)))
        self.enter(patch.dict(sys.modules,{'device_config':types.SimpleNamespace(load_cached_cloud_config=lambda:self.cloud)}))
        self.events=[];self.h.home_assistant_request=r.guarded_ha_request(self.raw)
        self.h.entities[PUMP]={'entity_id':PUMP,'state':'off'}
    def enter(self,p):
        p.start();self.addCleanup(p.stop)
    def load_json(self,p):
        try:return json.loads(Path(p).read_text(encoding='utf-8'))
        except (OSError,ValueError):return {}
    def raw(self,*,path,method='GET',payload=None):
        if method=='GET':return self.h.get_entity_state(path.rsplit('/',1)[1])
        self.events.append((path,deepcopy(payload)))
        if path.endswith(('turn_on','turn_off')) and isinstance(payload,dict):
            e=payload.get('entity_id',[]); e=[e] if isinstance(e,str) else e
            for i in e:
                if i in self.h.entities:self.h.entities[i]['state']='on' if path.endswith('turn_on') else 'off'
        return []
    def seed(self,on=False,phase='confirmed'):
        j={**self.j,'confirmed_on':on,'phase':phase,'locked':phase!='confirmed'}
        r.durable(r.OWNER_PATH,self.owner);r.durable(r.JOURNAL_PATH,j)
        for e in HEAT:self.h.entities[e]['state']='on' if on else 'off'
    def request(self,e,service='turn_on'):
        return self.h.home_assistant_request(path='/services/switch/'+service,method='POST',payload={'entity_id':e})
    def test_unclaimed_preserves_manual(self):self.request(HEAT[0]);self.assertEqual(len(self.events),1)
    def test_foreign_even_with_files(self):
        self.seed()
        with patch.object(r,'device_identity',lambda:{'device_uuid':'other'}):self.request(HEAT[0])
        self.assertEqual(len(self.events),1)
    def test_owned_blocks_external_heat(self):
        self.seed()
        with self.assertRaises(Stop):self.request(HEAT[0])
        self.assertFalse(self.events)
    def test_owned_blocks_group_external(self):
        self.seed()
        with self.assertRaises(Stop):self.request(list(HEAT))
        self.assertFalse(self.events)
    def test_owned_preserves_secondary_pump(self):
        self.seed();self.request(PUMP);self.assertEqual(self.h.entities[PUMP]['state'],'on')
    def test_owned_blocks_indirect(self):
        self.seed()
        with self.assertRaises(Stop):self.h.home_assistant_request(path='/services/switch/turn_on',method='POST',payload={'device_id':'all'})
    def test_owned_blocks_unknown_mutation(self):
        self.seed()
        with self.assertRaises(Stop):self.h.home_assistant_request(path='/states/'+HEAT[0],method='POST',payload={'state':'on'})
    def test_tuv_on_only_heat_confirmed_off(self):
        self.seed();self.request(DHW[0]);self.assertEqual(self.h.entities[DHW[0]]['state'],'on')
    def test_tuv_on_refused_heat_on(self):
        self.seed(True)
        with self.assertRaises(Stop):self.request(DHW[0])
    def test_tuv_on_refused_partial(self):
        self.seed();self.h.entities[HEAT[1]]['state']='on'
        with self.assertRaises(Stop):self.request(DHW[0])
    def test_tuv_off_preserved(self):
        self.seed(True);self.request(DHW[0],'turn_off');self.assertEqual(len(self.events),1)
    def test_tuv_toggle_blocked(self):
        self.seed()
        with self.assertRaises(Stop):self.request(DHW[0],'toggle')
    def test_corrupt_journal_keeps_guard(self):
        self.seed();r.JOURNAL_PATH.write_text('broken')
        with self.assertRaises(Stop):self.request(HEAT[0])
    def test_websocket_inventory_and_block_raw_write(self):
        self.seed();f=r.guarded_websocket(lambda **k:k)
        self.assertEqual(f(command_type='zha/devices')['command_type'],'zha/devices')
        with self.assertRaises(Stop):f(command_type='call_service',payload={'entity_id':HEAT[0]})
        with self.assertRaises(Stop):f(command_type='zha/devices',payload={'type':'call_service'})
    def test_reconfigure_guard(self):
        self.seed();f=r.guarded_reconfigure(lambda:True)
        with self.assertRaises(Stop):f()
    def test_write_without_intent(self):
        self.seed()
        with self.assertRaises(Stop):r.dispatch(self.h,HEAT,True)
    def test_wrong_pair(self):
        self.seed()
        with self.assertRaises(Stop):r.dispatch(self.h,DHW,True)
    def test_release_switch_off(self):
        self.seed()
        with patch.object(r,'RELEASE_ARM_ENABLED',False),patch.object(runtime,'cycle',return_value={'status':'shadow'}) as s:
            self.assertEqual(r.cycle(IDENTITY,self.cloud,self.h)['status'],'shadow');s.assert_called_once()
            with self.assertRaises(Stop):r.dispatch(self.h,HEAT,True)
        self.assertFalse(self.events)
    def test_commission_does_not_switch(self):
        self.assertEqual(r.commission_local(IDENTITY,self.cloud,self.h,self.owner['commission'])['status'],'commissioned_no_relay_write')
        self.assertFalse(self.events);self.assertTrue(r.claimed());self.assertEqual(r.load(r.JOURNAL_PATH)['last_transition_utc'],NOW.isoformat())
    def test_commission_existing_claim_no_reset(self):
        self.seed()
        with self.assertRaises(Stop):r.commission_local(IDENTITY,self.cloud,self.h,self.owner['commission'])
    def test_commission_no_false_approval(self):
        self.owner['commission']['equipment_limits_verified']=False
        with self.assertRaises(Stop):r.commission_local(IDENTITY,self.cloud,self.h,self.owner['commission'])
        self.assertFalse(r.local_claim());self.assertFalse(self.events)
    def test_commission_tuv_active(self):
        for e in DHW:self.h.entities[e]['state']='on'
        with self.assertRaises(Stop):r.commission_local(IDENTITY,self.cloud,self.h,self.owner['commission'])
    def test_live_start_single_group(self):
        self.seed();x=r.cycle(IDENTITY,self.cloud,self.h)
        self.assertEqual(x['status'],'confirmed');self.assertEqual(self.events,[('/services/switch/turn_on',{'entity_id':list(HEAT)})]);self.assertTrue(r.load(r.JOURNAL_PATH)['confirmed_on'])
    def test_live_stop_single_group(self):
        self.seed(True);self.h.entities[SENSOR]['state']='50';x=r.cycle(IDENTITY,self.cloud,self.h)
        self.assertEqual(x['status'],'confirmed');self.assertEqual(self.events,[('/services/switch/turn_off',{'entity_id':list(HEAT)})]);self.assertFalse(r.load(r.JOURNAL_PATH)['confirmed_on'])
    def test_live_noop_when_running(self):
        self.seed(True);self.assertEqual(r.cycle(IDENTITY,self.cloud,self.h)['status'],'confirmed_noop');self.assertFalse(self.events)
    def test_live_no_replay_after_crash(self):
        self.seed(phase='transition');self.assertEqual(r.cycle(IDENTITY,self.cloud,self.h)['status'],'hold');self.assertFalse(self.events)
    def test_live_partial_latched(self):
        self.seed();raw=self.raw
        def partial(**kw):
            if kw.get('method')=='POST':
                self.events.append((kw['path'],kw['payload']));self.h.entities[HEAT[0]]['state']='on';return []
            return raw(**kw)
        self.h.home_assistant_request=r.guarded_ha_request(partial)
        x=r.cycle(IDENTITY,self.cloud,self.h);self.assertEqual(x['status'],'locked');self.assertEqual(r.load(r.JOURNAL_PATH)['phase'],'locked');self.assertEqual(len(self.events),1)
    def test_guard_missing_refused(self):
        self.seed();self.h.home_assistant_request=self.raw
        x=r.cycle(IDENTITY,self.cloud,self.h);self.assertEqual(x['status'],'locked');self.assertFalse(self.events)
    def test_durable_intent_before_transport(self):
        self.seed();orig=self.raw
        def raw(**kw):
            if kw.get('method')=='POST':self.assertEqual(r.load(r.JOURNAL_PATH)['phase'],'transition')
            return orig(**kw)
        self.h.home_assistant_request=r.guarded_ha_request(raw)
        self.assertEqual(r.cycle(IDENTITY,self.cloud,self.h)['status'],'confirmed')
    def test_foreign_cycle_no_reads(self):self.assertIsNone(r.cycle({},self.cloud,self.h));self.assertFalse(self.h.reads)
    def test_lock_is_existing_heating_lock(self):self.assertIs(r.shared_lock(),top._LOCK)

if __name__=='__main__':unittest.main(verbosity=2)
