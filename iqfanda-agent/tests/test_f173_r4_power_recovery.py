"""F173 R4: simulated host power loss / delayed Zigbee; no live I/O."""
import copy
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
import f171_midea_00019_thermostat as m
from test_f171_midea_00019_thermostat import HA, IDENT, C, NOW, cloud, zone1_ok

BOOT_A='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
BOOT_B='bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'

class RestartHA(HA):
    class HomeAssistantApiError(RuntimeError):pass
    def __init__(self):
        super().__init__()
        self.ready=True
        self.room_age=1
        self.now=NOW
        self.ha_error=False
        self.readback_error=False
    def get_zha_devices(self):
        if self.ha_error:raise self.HomeAssistantApiError('Core starting')
        ds=super().get_zha_devices()
        if not self.ready:
            for d in ds:
                if d.get('ieee') in (m.ROOM_IEEE,m.KITCHEN_IEEE):
                    d['available']=False
        return ds
    def get_entity_state(self,entity):
        if self.readback_error and entity==m.PUMP:raise self.HomeAssistantApiError('readback unavailable')
        s=super().get_entity_state(entity)
        if entity in (m.ROOM,m.KITCHEN) and isinstance(s,dict) and s.get('state') not in (None,'unknown','unavailable'):
            s['last_reported']=(self.now-timedelta(seconds=self.room_age)).isoformat()
        return s

class TestPowerRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'state.json'
        self.h=RestartHA()
        self.c=copy.deepcopy(C)
        self.boot=BOOT_A
        self.now=NOW
        self._zone=patch.object(m,'follow_zone1',side_effect=zone1_ok);self._zone.start();self.addCleanup(self._zone.stop)
    def tearDown(self):
        self.tmp.cleanup()
    def poll(self,seconds=15):
        self.now+=timedelta(seconds=seconds)
        self.h.now=self.now
        return m.cycle(IDENT,cloud(self.c),self.h,now=self.now,state_path=self.path,wait=lambda _:None,boot_id=self.boot)
    def arm(self):
        self.assertTrue(self.poll()['shadow_ready'])
        self.c['phase']='armed'
        self.assertTrue(self.poll()['physical_control_active'])
        self.assertEqual(self.h.calls,[True])
    def outage(self):
        self.boot=BOOT_B
        self.h.on=False
        self.h.ready=False
    def check_recovery(self):
        for _ in range(2):
            s=self.poll()
            self.assertEqual(s['status'],'recovering')
            self.assertFalse(s['physical_control_active'])
            self.assertEqual(self.h.calls,[True])
        self.assertTrue(self.poll()['physical_control_active'])
    def test_real_adapter_error_during_boot_preserves_recovery(self):
        self.arm();self.outage();self.h.ha_error=True
        for _ in range(4):
            s=self.poll()
            self.assertEqual(s['reason'],'zigbee_inventory_unavailable')
            self.assertFalse(s['locked'])
            self.assertEqual(s['restart_recheck']['cause'],'host_reboot')
        self.h.ha_error=False;self.h.ready=True
        self.check_recovery()
        self.assertEqual(self.h.calls,[True,True])
    def test_read_failure_after_service_keeps_hard_lock(self):
        self.arm()
        original=self.h.call_binary_power_output_service
        def call(**kwargs):
            original(**kwargs);self.h.readback_error=True
        self.h.call_binary_power_output_service=call
        self.h.room=25
        s=self.poll()
        self.assertTrue(s['locked'])
        self.assertEqual(s['latched_reason'],'relay_state_unknown')
        self.h.readback_error=False;self.boot=BOOT_B
        self.assertTrue(self.poll()['locked'])
        self.assertEqual(self.h.calls,[True,False])
    def test_long_power_outage_and_delayed_sensor(self):
        self.arm()
        self.outage()
        for _ in range(5):
            s=self.poll(120)
            self.assertFalse(s['locked'])
            self.assertEqual(s['status'],'recovering')
            self.assertEqual(self.h.calls,[True])
        self.h.ready=True
        self.check_recovery()
        self.assertEqual(self.h.calls,[True,True])
    def test_rejoin_same_boot_relay_unchanged(self):
        self.arm();self.h.ready=False
        self.assertEqual(self.poll()['status'],'recovering')
        self.h.ready=True
        self.check_recovery()
        self.assertEqual(self.h.calls,[True])
    def test_rejoin_same_boot_external_relay_change_locks(self):
        self.arm();self.h.ready=False;self.h.on=False
        self.poll();self.h.ready=True
        s=self.poll()
        self.assertTrue(s['locked'])
        self.assertEqual(s['reason'],'unexpected_external_relay_change')
        self.assertEqual(self.h.calls,[True])
    def test_real_latch_survives_reboot(self):
        self.arm();self.h.on=False
        self.assertTrue(self.poll()['locked'])
        self.boot=BOOT_B
        self.assertTrue(self.poll()['locked'])
        self.assertEqual(self.h.calls,[True])
    def test_interrupted_write_latch_survives_reboot(self):
        self.arm()
        prev=m.load_state(self.path)
        prev.update(locked=True,service_called=True,status='armed_checking')
        m.atomic(self.path,prev)
        self.boot=BOOT_B;self.h.on=False
        self.assertTrue(self.poll()['locked'])
        self.assertEqual(self.h.calls,[True])
    def test_wrong_identity_during_reboot_never_rearms_changed_relay(self):
        self.arm();self.outage();self.h.ready=True;self.h.wrong=True
        self.assertFalse(self.poll()['physical_control_active'])
        self.h.wrong=False
        self.assertTrue(self.poll()['locked'])
        self.assertEqual(self.h.calls,[True])
    def test_old_journal_no_reboot_evidence_does_not_override_relay(self):
        self.arm()
        p=m.load_state(self.path);p.pop('host_boot_id',None);p.pop('last_verified_relay_on',None)
        m.atomic(self.path,p)
        self.boot=BOOT_B;self.h.on=False
        self.assertTrue(self.poll()['locked'])
        self.assertEqual(self.h.calls,[True])
    def test_stale_recovery_measurement_no_write(self):
        self.arm();self.outage();self.poll();self.h.ready=True;self.h.room_age=181
        s=self.poll()
        self.assertEqual(s['reason'],'restart_room_not_fresh')
        self.assertEqual(self.h.calls,[True])
        self.h.room_age=1;self.check_recovery()
        self.assertEqual(self.h.calls,[True,True])
    def test_failed_poll_resets_stability(self):
        self.arm();self.outage();self.poll();self.h.ready=True
        self.assertEqual(self.poll()['status'],'recovering')
        self.h.ready=False;self.poll();self.h.ready=True
        self.check_recovery()
        self.assertEqual(self.h.calls,[True,True])
    def test_no_shadow_never_autocommissions(self):
        self.c['phase']='armed'
        self.assertFalse(self.poll()['physical_control_active'])
        self.boot=BOOT_B
        self.assertFalse(self.poll()['physical_control_active'])
        self.assertEqual(self.h.calls,[])
    def test_automation_conflict_no_write(self):
        self.arm();self.outage();self.poll()
        self.h.ready=True;self.h.automation=True
        self.assertFalse(self.poll()['physical_control_active'])
        self.assertEqual(self.h.calls,[True])
    def test_recovery_relay_changes_during_stability_latches(self):
        self.arm();self.outage();self.poll();self.h.ready=True
        self.assertEqual(self.poll()['status'],'recovering')
        self.h.on=True
        self.assertTrue(self.poll()['locked'])
        self.assertEqual(self.h.calls,[True])

if __name__=='__main__':
    unittest.main(verbosity=2)
