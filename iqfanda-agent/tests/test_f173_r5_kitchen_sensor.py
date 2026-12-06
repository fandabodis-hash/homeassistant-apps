"""F173 R5 - exact 00019 kitchen sensor replacement; no physical I/O."""
import copy
import unittest
from test_f171_midea_00019_thermostat import cloud
from test_f173_r4_power_recovery import TestPowerRecovery, RestartHA
import f171_midea_00019_thermostat as m

from test_f171_midea_00019_thermostat import KREG
BIND={'entity_id':m.KITCHEN,'device_id':m.KITCHEN_IEEE,'source_device_uuid':m.UUID,'capability':'temperature','transport':'zigbee'}

class KitchenHA(RestartHA):
    def __init__(self):
        super().__init__()
        self.kitchen=20
        self.hallway=20
        self.kitchen_ready=True
        self.hallway_ready=True
        self.kitchen_model='SNZB-02P'
    def get_entity_state(self,entity):
        # Keep RestartHA room_age behaviour for both residential sensors.
        if entity==m.PUMP:return super().get_entity_state(entity)
        if entity==m.KITCHEN and not self.kitchen_ready:
            return {'entity_id':entity,'state':'unavailable','attributes':{'device_class':'temperature','unit_of_measurement':'°C'},'last_reported':self.now.isoformat()}
        if entity==m.ROOM and not self.hallway_ready:
            return {'entity_id':entity,'state':'unavailable','attributes':{'device_class':'temperature','unit_of_measurement':'°C'},'last_reported':self.now.isoformat()}
        val=self.kitchen if entity==m.KITCHEN else self.hallway if entity==m.ROOM else None
        if val is None:return super().get_entity_state(entity)
        return {'entity_id':entity,'state':str(val),'attributes':{'device_class':'temperature','unit_of_measurement':'°C'},'last_reported':(self.now-__import__('datetime').timedelta(seconds=self.room_age)).isoformat()}

class TestKitchen(unittest.TestCase):
    def setUp(self):
        # reuse the simulated clock, journal and exact cloud fixture.
        self.t=TestPowerRecovery(methodName='test_long_power_outage_and_delayed_sensor')
        self.t.setUp()
        self.addCleanup(self.t.tearDown)
        self.t.h=KitchenHA()
        self.binding=None
    def poll(self):
        from datetime import timedelta
        t=self.t;t.now+=timedelta(seconds=15);t.h.now=t.now
        payload=cloud(t.c)
        if self.binding is not None:
            payload['module_runtime_configurations'][0]['configuration']['schema_entity_bindings_v1']['midea19-room-temperature']=copy.deepcopy(self.binding)
        return m.cycle({'device_uuid':m.UUID,'site_id':m.SITE,'serial_number':m.SERIAL},payload,t.h,now=t.now,state_path=t.path,wait=lambda _:None,boot_id=t.boot)
    def arm_original(self):
        self.assertTrue(self.poll()['shadow_ready'])
        self.t.c['phase']='armed'
        self.assertTrue(self.poll()['physical_control_active'])
    def shadow_kitchen(self):
        self.t.c.update(phase='shadow',room_reg=KREG,commission_id='e'*32,revision=self.t.c['revision']+1)
        self.binding=copy.deepcopy(BIND)
        return self.poll()
    def test_mapping_edit_not_automatic_authorization(self):
        self.arm_original()
        calls=list(self.t.h.calls)
        self.binding=copy.deepcopy(BIND)
        s=self.poll()
        self.assertFalse(s['physical_control_active'])
        self.assertEqual(self.t.h.calls,calls)
        self.assertEqual(s['reason'],'entity_registry_mismatch')
    def test_explicit_recommission_uses_kitchen_not_old_room(self):
        self.arm_original()
        self.binding=copy.deepcopy(BIND)
        self.t.c['phase']='disarmed'
        self.assertFalse(self.poll()['owns_relay'])
        self.t.h.room=30
        self.t.h.kitchen=19
        calls=list(self.t.h.calls)
        s=self.shadow_kitchen()
        self.assertTrue(s['shadow_ready'])
        self.assertEqual(s['room_entity'],m.KITCHEN)
        self.assertEqual(s['room_c'],19)
        self.assertEqual(self.t.h.calls,calls)
        self.t.c['phase']='armed'
        s=self.poll()
        self.assertTrue(s['physical_control_active'])
        self.assertEqual(s['room_c'],19)
        self.assertTrue(s['desired_on'])
        self.t.h.kitchen=24
        self.assertFalse(self.poll()['desired_on'])
        self.assertEqual(self.t.h.calls[-1],False)
    def test_kitchen_wrong_ieee_rejected(self):
        self.binding={**BIND,'device_id':'wrong'}
        self.t.c['room_reg']=KREG
        self.assertEqual(self.poll()['reason'],'room_binding_identity_invalid')
        self.assertEqual(self.t.h.calls,[])
    def test_kitchen_foreign_installation_rejected(self):
        self.binding={**BIND,'source_device_uuid':'wrong'}
        self.t.c['room_reg']=KREG
        self.assertEqual(self.poll()['reason'],'room_binding_identity_invalid')
        self.assertEqual(self.t.h.calls,[])
    def test_aku_cannot_be_room(self):
        self.binding={**BIND,'entity_id':'sensor.sonoff_snzb_02ld'}
        self.assertEqual(self.poll()['reason'],'room_binding_changed')
        self.assertEqual(self.t.h.calls,[])
    def test_battery_cannot_be_room(self):
        self.binding={**BIND,'entity_id':'sensor.sonoff_snzb_02ld_2'}
        self.assertEqual(self.poll()['reason'],'room_binding_changed')
        self.assertEqual(self.t.h.calls,[])
    def test_kitchen_wrong_model_no_write(self):
        self.t.h.kitchen_model='unknown'
        s=self.shadow_kitchen()
        self.assertFalse(s['shadow_ready'])
        self.assertEqual(s['reason'],'zigbee_model_mismatch')
        self.assertEqual(self.t.h.calls,[])
    def test_kitchen_recovery_after_reboot(self):
        self.assertTrue(self.shadow_kitchen()['shadow_ready'])
        self.t.c['phase']='armed'
        self.assertTrue(self.poll()['physical_control_active'])
        from test_f173_r4_power_recovery import BOOT_B
        self.t.boot=BOOT_B;self.t.h.on=False;self.t.h.kitchen_ready=False;self.t.h.hallway_ready=False
        for _ in range(3):
            s=self.poll()
            self.assertFalse(s['locked'])
            self.assertFalse(s['physical_control_active'])
        self.t.h.kitchen_ready=True;self.t.h.hallway_ready=True
        for _ in range(2):
            self.assertEqual(self.poll()['status'],'recovering')
        s=self.poll()
        self.assertTrue(s['physical_control_active'])
        self.assertEqual(s['room_entity'],m.KITCHEN)
        self.assertTrue(s['relay_on'])

if __name__=='__main__':unittest.main(verbosity=2)
