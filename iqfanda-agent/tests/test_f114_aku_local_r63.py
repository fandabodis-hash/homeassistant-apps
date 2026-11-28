"""Offline R63 candidate tests: no real Home Assistant or network."""
from copy import deepcopy
from datetime import datetime,timezone,timedelta
import unittest
from f114_aku_settings import default, normalize, IDENTITY, KEY
import f114_aku_local_r63 as r
NOW=datetime(2026,11,28,5,15,tzinfo=timezone.utc)

def draft(mode='static',static=50,hyst=3):
    d=default();d.update(mode=mode,static_c=static,hysteresis_c=hyst)
    if mode=='curve':d['curve_c']={str(x):int(40-x/2.5) for x in range(-20,21,5)}
    return normalize(d)

def fixture(d=None):
    cfg={'generation':1,'f49_r28_optional_points_v1':{},'schema_entity_bindings_v1':{}}
    roles=[('buffer_temperature','aku-temperature',r.SENSOR),('heating_switch','hp-heating-switch',r.HEAT[0]),('heating_switch_3','hp-heating-switch-3',r.HEAT[1]),('dhw_switch','hp-dhw-switch',r.DHW[0]),('dhw_switch_2','hp-dhw-switch-2',r.DHW[1]),('heating_pump_switch','heating-circulation-pump-state',r.PUMP)]
    for role,element,entity in roles:
        cfg['f49_r28_optional_points_v1'][role]={'mode':'entity','entity_id':entity}
        cfg['schema_entity_bindings_v1'][element]={'entity_id':entity,'transport':'zigbee'}
    cfg['f49_r28_optional_points_v1']['heating_switch_2']={'mode':'none','entity_id':None}
    cfg['schema_entity_bindings_v1']['hp-heating-switch-2']={'entity_id':r.PUMP,'transport':'zigbee'}
    cfg[KEY]={'identity':deepcopy(IDENTITY),'draft':d or draft()}
    return {'device_uuid':IDENTITY['device_uuid'],'module_runtime_configurations':[{'module_key':'heat_pump','module_type':'heat_pump','status':'verified','configuration':cfg}]}
class FakeHA:
    def __init__(self):
        self.entities={e:{'entity_id':e,'state':'off'} for e in (*r.HEAT,*r.DHW)}
        self.entities[r.SENSOR]={'entity_id':r.SENSOR,'state':'44.7','attributes':{'device_class':'temperature','unit_of_measurement':'°C'},'last_reported':NOW.isoformat()}
        self.reg=[];self.devices={};self.reads=[]
        for e,(rid,ieee,model) in {**r.PAIR_HW,r.SENSOR:('sensor_reg','sensor_ieee','SNZB-02LD')}.items():
            self.reg.append({'entity_id':e,'device_id':rid,'platform':'zha','disabled_by':None})
            self.devices[rid]={'device_reg_id':rid,'ieee':ieee,'model':model,'manufacturer':'SONOFF','available':True}
    def get_entity_registry_entries(self):return self.reg
    def get_zha_devices(self):return list(self.devices.values())
    def get_entity_state(self,e):self.reads.append(e);return deepcopy(self.entities[e])
    def call_binary_power_output_service(self,**kwargs):raise AssertionError('NO PHYSICAL CALL ALLOWED')
    def home_assistant_request(self,**kwargs):raise AssertionError('NO SERVICE REQUEST ALLOWED')
    def home_assistant_websocket_request(self,**kwargs):raise AssertionError('NO WEBSOCKET WRITES ALLOWED')

class Tests(unittest.TestCase):
    def calc(self,temp,**kw):
        args={'buffer_c':temp,'outdoor':None,'season_allowed':True,'heat':[False,False],'dhw':[False,False]};args.update(kw)
        return r.decide(draft(),**args)
    def test_screen(self):
        x=self.calc(44.7);self.assertEqual((x['target_c'],x['start_c'],x['desired_on']),(50,47,True))
    def test_at_start(self):self.assertIs(self.calc(47)['desired_on'],True)
    def test_at_target(self):self.assertIs(self.calc(50,heat=[True,True])['desired_on'],False)
    def test_above(self):self.assertIs(self.calc(55,heat=[True,True])['desired_on'],False)
    def test_deadband_on(self):self.assertIs(self.calc(48,heat=[True,True])['desired_on'],True)
    def test_deadband_off(self):self.assertIs(self.calc(48)['desired_on'],False)
    def test_pair_mixed(self):self.assertEqual(self.calc(44,heat=[True,False])['reason'],'mixed_heating_pair')
    def test_dhw_mixed(self):self.assertIsNone(self.calc(44,dhw=[False,True])['desired_on'])
    def test_dhw_priority(self):self.assertIs(self.calc(44,dhw=[True,True])['desired_on'],False)
    def test_both_groups_on(self):self.assertIs(self.calc(44,heat=[True,True],dhw=[True,True])['desired_on'],False)
    def test_unknown_relay(self):self.assertIsNone(self.calc(44,heat=[None,True])['desired_on'])
    def test_summer(self):self.assertIs(self.calc(44,season_allowed=False)['desired_on'],False)
    def test_season_unknown(self):self.assertIsNone(self.calc(44,season_allowed=None)['desired_on'])
    def test_nan(self):self.assertIsNone(self.calc(float('nan'))['desired_on'])
    def test_bool(self):self.assertIsNone(self.calc(True)['desired_on'])
    def test_curve(self):self.assertEqual(r.target(draft('curve'),-2.5),(41,38,'curve'))
    def test_low_clamp(self):self.assertEqual(r.target(draft('curve'),-30),(48,45,'curve'))
    def test_high_clamp(self):self.assertEqual(r.target(draft('curve'),30),(32,29,'curve'))
    def test_fallback(self):self.assertEqual(r.target(draft('curve'),None),(50,47,'static_fallback'))
    def test_no_fallback(self):self.assertEqual(r.target(draft('curve',None),None),(None,None,'weather_unavailable'))
    def test_static_no_weather(self):self.assertEqual(r.target(draft(),None),(50,47,'static'))
    def test_unconfigured(self):self.assertEqual(r.target(default(),None),(None,None,'not_configured'))
    def test_age_stale(self):
        a=FakeHA().entities[r.SENSOR];a['last_reported']=(NOW-timedelta(seconds=3601)).isoformat()
        with self.assertRaisesRegex(r.Hold,'buffer_stale'):r.read_temperature(a,NOW)
    def test_age_future(self):
        a=FakeHA().entities[r.SENSOR];a['last_reported']=(NOW+timedelta(seconds=11)).isoformat()
        with self.assertRaisesRegex(r.Hold,'timestamp_future'):r.read_temperature(a,NOW)
    def test_wrong_sensor(self):
        a=FakeHA().entities[r.SENSOR];a['entity_id']='sensor.other'
        with self.assertRaisesRegex(r.Hold,'buffer_identity'):r.read_temperature(a,NOW)
    def test_unit(self):
        a=FakeHA().entities[r.SENSOR];a['attributes']['unit_of_measurement']='°F'
        with self.assertRaisesRegex(r.Hold,'buffer_unit'):r.read_temperature(a,NOW)
    def test_weather_stale(self):
        st={'identity':IDENTITY,'updated_utc':NOW.isoformat(),'outdoor_c':-5,'outdoor_age_s':7201}
        self.assertEqual(r.season_and_weather({'season_mode':'auto','outdoor_threshold_c':17},st,NOW),(None,None))
    def test_weather_fresh(self):
        st={'identity':IDENTITY,'updated_utc':NOW.isoformat(),'outdoor_c':-5,'outdoor_age_s':60}
        self.assertEqual(r.season_and_weather({'season_mode':'auto','outdoor_threshold_c':17},st,NOW),(True,-5))
    def test_weather_age_accumulates(self):
        st={'identity':IDENTITY,'updated_utc':(NOW-timedelta(seconds=100)).isoformat(),'outdoor_c':-5,'outdoor_age_s':7150}
        self.assertEqual(r.season_and_weather({'season_mode':'auto','outdoor_threshold_c':17},st,NOW),(None,None))
    def test_explicit_top_fallback(self):
        st={'identity':IDENTITY,'updated_utc':NOW.isoformat(),'outdoor_fallback_active':True,'room_error':False}
        self.assertEqual(r.season_and_weather({'season_mode':'auto'},st,NOW),(True,None))
    def test_no_double_fallback(self):
        st={'identity':IDENTITY,'updated_utc':NOW.isoformat(),'outdoor_fallback_active':True,'room_error':True}
        self.assertEqual(r.season_and_weather({'season_mode':'auto'},st,NOW),(None,None))
    def obs(self,ha=None,cloud=None,identity=IDENTITY):
        return r.observation(identity,cloud or fixture(),ha or FakeHA(),now=NOW,top_status={},top_draft={'season_mode':'winter'})
    def test_real_mapping_shadow(self):
        ha=FakeHA();c=fixture();old=deepcopy(c);s=self.obs(ha,c)
        self.assertEqual((s['status'],s['desired_on'],s['proposed_pair']),('shadow',True,[True,True]));self.assertFalse(s['physical_control_active']);self.assertFalse(s['service_called']);self.assertEqual(c,old);self.assertNotIn(r.PUMP,ha.reads)
    def test_foreign_no_read(self):
        ha=FakeHA();self.assertIsNone(self.obs(ha,identity={**IDENTITY,'device_uuid':'foreign'}));self.assertEqual(ha.reads,[])
    def test_wrong_map(self):
        c=fixture();c['module_runtime_configurations'][0]['configuration']['f49_r28_optional_points_v1']['heating_switch_3']['entity_id']=r.DHW[1]
        self.assertEqual(self.obs(cloud=c)['reason'],'mapping_changed:heating_switch_3')
    def test_disabled_alias(self):
        c=fixture();c['module_runtime_configurations'][0]['configuration']['f49_r28_optional_points_v1']['heating_switch_2']['mode']='entity'
        self.assertEqual(self.obs(cloud=c)['reason'],'disabled_heating_2_changed')
    def test_registry_changed(self):
        h=FakeHA();h.reg[0]['device_id']='different';self.assertEqual(self.obs(h)['status'],'hold')
    def test_unavailable(self):
        h=FakeHA();h.devices[r.PAIR_HW[r.HEAT[0]][0]]['available']=False;self.assertEqual(self.obs(h)['status'],'hold')
    def test_mixed_pair_observation(self):
        h=FakeHA();h.entities[r.HEAT[0]]['state']='on';s=self.obs(h);self.assertEqual(s['reason'],'mixed_heating_pair');self.assertFalse(s['shadow_ready'])
    def test_readback_stop(self):
        h=FakeHA();h.entities[r.SENSOR]['state']='50';h.entities[r.HEAT[0]]['state']=h.entities[r.HEAT[1]]['state']='on';s=self.obs(h);self.assertEqual(s['proposed_pair'],[False,False]);self.assertFalse(s['service_called'])
    def test_dhw_no_other_output(self):
        h=FakeHA();h.entities[r.DHW[0]]['state']=h.entities[r.DHW[1]]['state']='on';s=self.obs(h);self.assertEqual(s['reason'],'dhw_priority');self.assertEqual(s['proposed_pair'],[False,False]);self.assertFalse(s['service_called'])
if __name__=='__main__':unittest.main(verbosity=2)
