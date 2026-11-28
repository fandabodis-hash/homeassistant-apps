import unittest
from datetime import datetime, timezone
from copy import deepcopy
from f114_aku_settings import IDENTITY
import f114_tuv_settings_r69 as settings
import f114_tuv_decision_r69 as control

class Cases(unittest.TestCase):
    def setUp(self):
        self.d=settings.default();self.d.update(mode='static',static_c=50,hysteresis_c=3)
        self.now=datetime(2026,11,28,12,tzinfo=timezone.utc)
        self.kw=dict(identity=IDENTITY,generation=1,draft=self.d,now=self.now,sensor_entity=control.SENSOR,measured_c=46,sensor_age_s=10,sensor_max_age_s=900,actual_on=False,limits=(20,50),mapping_verified=True,equipment_safety_verified=True)
    def evaluate(self,**changes):return control.evaluate(**dict(self.kw,**changes))
    def plan(self,a=False,b=False,ad=True,bd=True,**kw):
        params=dict(identity=IDENTITY,generation=1,aku_demand=ad,tuv_demand=bd,aku_readbacks=dict.fromkeys(control.AKU,a),tuv_readbacks=dict.fromkeys(control.TUV,b),owners_verified=True,interlock_verified=True)
        return control.arbitrate(**dict(params,**kw))
    def week(self):
        d=deepcopy(self.d);d.update(mode='schedule',week={'weekday':[{'at':'06:00','target_c':50},{'at':'22:00','target_c':None}], 'weekend':[{'at':'07:00','target_c':45},{'at':'23:00','target_c':None}]});return d
    def test_default_off(self):self.assertEqual(settings.default()['mode'],'off');self.assertIs(self.evaluate(draft=settings.default()).desired_on,False)
    def test_foreign(self):self.assertIsNone(self.evaluate(identity={}).desired_on)
    def test_generation_bool(self):self.assertIsNone(self.evaluate(generation=True).desired_on)
    def test_mapping_required(self):self.assertIsNone(self.evaluate(mapping_verified=False).desired_on)
    def test_safety_required(self):self.assertIsNone(self.evaluate(equipment_safety_verified=False).desired_on)
    def test_start(self):self.assertIs(self.evaluate(measured_c=47).desired_on,True)
    def test_stop(self):self.assertIs(self.evaluate(measured_c=50,actual_on=True).desired_on,False)
    def test_deadband_on(self):self.assertIs(self.evaluate(measured_c=48,actual_on=True).desired_on,True)
    def test_deadband_off(self):self.assertIs(self.evaluate(measured_c=48).desired_on,False)
    def test_unknown_pair(self):self.assertIsNone(self.evaluate(actual_on=None).desired_on)
    def test_wrong_sensor(self):self.assertIsNone(self.evaluate(sensor_entity='sensor.sonoff_snzb_02ld').desired_on)
    def test_stale(self):self.assertIsNone(self.evaluate(sensor_age_s=901).desired_on)
    def test_future(self):self.assertIsNone(self.evaluate(sensor_age_s=-1).desired_on)
    def test_nan(self):self.assertIsNone(self.evaluate(measured_c=float('nan')).desired_on)
    def test_limits_missing(self):self.assertIsNone(self.evaluate(limits=None).desired_on)
    def test_limits_exceeded(self):self.assertIsNone(self.evaluate(limits=(20,49)).desired_on)
    def test_all_scheduled_targets_validated(self):
        d=self.week();d['week']['weekday'][0]['target_c']=65
        self.assertIsNone(self.evaluate(draft=d).desired_on)
    def test_schedule_weekend(self):self.assertEqual(settings.current_target(self.week(),self.now),45)
    def test_schedule_monday_carry(self):self.assertIsNone(settings.current_target(self.week(),datetime(2026,11,30,1,tzinfo=timezone.utc)))
    def test_schedule_friday_carry(self):
        d=self.week();d['week']['weekday'][-1]['target_c']=42
        self.assertEqual(settings.current_target(d,datetime(2026,11,28,1,tzinfo=timezone.utc)),42)
    def test_prague_timezone(self):self.assertEqual(settings.current_target(self.week(),datetime(2026,7,6,4,tzinfo=timezone.utc)),50)
    def test_schedule_off(self):self.assertIs(self.evaluate(draft=self.week(),now=datetime(2026,11,28,23,tzinfo=timezone.utc)).desired_on,False)
    def test_duplicate_time(self):
        d=self.week();d['week']['weekday'].append(d['week']['weekday'][0]);self.assertRaises(settings.Invalid,settings.normalize,d)
    def test_save_preserves_aku(self):
        cfg={'f114_aku_draft_v1':{'example':True}};d=settings.save(cfg,settings.revision(settings.default()),self.d)
        self.assertNotIn(settings.KEY,cfg);self.assertEqual(d['f114_aku_draft_v1'],cfg['f114_aku_draft_v1']);self.assertEqual(settings.extract(d),settings.normalize(self.d))
    def test_save_stale_revision(self):self.assertRaises(settings.Invalid,settings.save,{},'bad',self.d)
    def test_no_disinfection_authority(self):
        d=deepcopy(self.d);d['disinfection']=True;self.assertRaises(settings.Invalid,settings.normalize,d)
    def test_priority_stop_aku_first(self):self.assertEqual(self.plan(a=True).action,'stop_aku_before_tuv');self.assertEqual(self.plan(a=True).group,control.AKU)
    def test_priority_start_tuv_after_off(self):self.assertEqual(self.plan().action,'start_tuv');self.assertEqual(self.plan().group,control.TUV)
    def test_priority_hold(self):self.assertEqual(self.plan(b=True).action,'tuv_priority_hold')
    def test_stop_tuv_before_aku(self):self.assertEqual(self.plan(b=True,bd=False).action,'stop_tuv_before_aku')
    def test_return_aku(self):self.assertEqual(self.plan(bd=False).action,'start_aku')
    def test_both_on_fault(self):self.assertTrue(self.plan(a=True,b=True).fault)
    def test_mixed_fault(self):self.assertTrue(self.plan(aku_readbacks={control.AKU[0]:True,control.AKU[1]:False}).fault)
    def test_no_owner_no_action(self):self.assertFalse(self.plan(owners_verified=False).group)
    def test_no_interlock_no_action(self):self.assertFalse(self.plan(interlock_verified=False).group)
    def test_tuv_unknown_no_action(self):self.assertFalse(self.plan(bd=None).group)
    def test_foreign_plan(self):self.assertFalse(self.plan(identity={}).group)
    def test_never_writes_secondary(self):
        for a,b in [(False,False),(True,False),(False,True),(True,True)]:
            for ad in [True,False,None]:
                for bd in [True,False,None]:self.assertNotIn(control.SECONDARY,self.plan(a,b,ad,bd).group)
if __name__=='__main__':unittest.main(verbosity=2)
