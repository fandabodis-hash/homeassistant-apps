"""F173: model 00019-only, simulated power-loss and ZHA-rejoin tests.

No network, real Zigbee, HA service, inverter or physical relay is accessed.
Hard actuator faults stay latched; no cloud re-commission is performed here.
"""
import copy
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import f171_midea_00019_thermostat as m
from test_f171_midea_00019_thermostat import C, HA, IDENT, cloud

BOOT_A='00000000-0000-0000-0000-000000000001'
BOOT_B='00000000-0000-0000-0000-000000000002'
NOW=datetime(2026,11,29,9,0,tzinfo=timezone.utc)


class RestartHA(HA):
    available=True

    def get_zha_devices(self):
        devices=super().get_zha_devices()
        for device in devices:
            device['available']=self.available
        return devices


class TestF173Recovery(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'state.json'
        self.h=RestartHA()
        self.c=copy.deepcopy(C)
        self.boot=BOOT_A

    def cycle(self,seconds=0):
        return m.cycle(IDENT,cloud(self.c),self.h,now=NOW+timedelta(seconds=seconds),
                       state_path=self.path,wait=lambda _:None,boot_id=self.boot)

    def arm(self):
        self.assertTrue(self.cycle()['shadow_ready'])
        self.c['phase']='armed'
        s=self.cycle(1)
        self.assertTrue(s['physical_control_active'])
        self.assertEqual(s['host_boot_id'],BOOT_A)
        self.assertEqual(self.h.calls,[True])

    def test_host_reboot_fails_closed_then_restores_existing_owner(self):
        self.arm()
        self.h.on=False              # Zigbee switch loses power and defaults OFF.
        self.boot=BOOT_B             # Real RPi reboot is independently proven.
        first=self.cycle(3)
        self.assertEqual(first['status'],'recovering')
        self.assertFalse(first['physical_control_active'])
        self.assertEqual(first['reason'],'revalidating_host_reboot')
        self.assertEqual(self.h.calls,[True])  # Do not switch during probation.
        second=self.cycle(18)
        self.assertEqual(second['status'],'recovering')
        self.assertEqual(self.h.calls,[True])
        third=self.cycle(34)
        self.assertTrue(third['physical_control_active'])
        self.assertFalse(third['locked'])
        self.assertEqual(third['status'],'active')
        self.assertEqual(self.h.calls,[True,True])
        self.assertNotIn('restart_recheck',third)

    def test_zigbee_loss_then_rejoin_stays_local_and_revalidates(self):
        self.arm()
        self.h.available=False
        lost=self.cycle(3)
        self.assertEqual(lost['status'],'hold')
        self.assertEqual(lost['reason'],'zigbee_device_unavailable_or_wrong_identity')
        self.assertFalse(lost['locked'])
        self.h.on=False;self.h.available=True
        a=self.cycle(6)
        self.assertEqual(a['status'],'recovering')
        self.assertEqual(a['reason'],'revalidating_zigbee_rejoin')
        self.assertEqual(self.h.calls,[True])
        self.cycle(22)
        resumed=self.cycle(37)
        self.assertTrue(resumed['physical_control_active'])
        self.assertEqual(self.h.calls,[True,True])

    def test_recovery_needs_three_distinct_confirmations(self):
        self.arm();self.boot=BOOT_B;self.h.on=False
        self.assertEqual(self.cycle(3)['status'],'recovering')
        self.assertEqual(self.cycle(3)['status'],'recovering')
        self.assertEqual(self.cycle(18)['status'],'recovering')
        self.assertEqual(self.cycle(32)['status'],'recovering')  # <30s since 3s
        self.assertEqual(self.h.calls,[True])
        self.assertTrue(self.cycle(34)['physical_control_active'])
        self.assertEqual(self.h.calls,[True,True])

    def test_recovery_resets_when_relay_changes_during_checks(self):
        self.arm();self.boot=BOOT_B;self.h.on=False
        self.cycle(3)
        self.h.on=True
        self.assertEqual(self.cycle(18)['status'],'recovering')
        self.assertEqual(self.cycle(34)['status'],'recovering')
        self.assertTrue(self.cycle(49)['physical_control_active'])
        self.assertEqual(self.h.calls,[True])  # Physical state already desired.

    def test_identity_mismatch_never_rearms_relay(self):
        self.arm();self.boot=BOOT_B;self.h.on=False;self.h.wrong=True
        state=self.cycle(3)
        self.assertEqual(state['status'],'hold')
        self.assertFalse(state['physical_control_active'])
        self.assertFalse(state['locked'])
        self.assertEqual(self.h.calls,[True])
        self.h.wrong=False
        self.assertEqual(self.cycle(18)['status'],'recovering')
        self.assertEqual(self.cycle(34)['status'],'recovering')
        self.assertTrue(self.cycle(49)['physical_control_active'])
        self.assertEqual(self.h.calls,[True,True])

    def test_in_flight_failed_write_never_recovers_automatically(self):
        self.h.fail=True
        self.cycle()
        self.c['phase']='armed'
        bad=self.cycle(1)
        self.assertTrue(bad['locked'])
        self.assertEqual(bad['latched_reason'],'relay_readback_mismatch')
        self.h.fail=False;self.boot=BOOT_B
        stopped=self.cycle(40)
        self.assertTrue(stopped['locked'])
        self.assertFalse(stopped['physical_control_active'])
        self.assertNotIn('restart_recheck',stopped)
        self.assertEqual(self.h.calls,[True])
        self.assertEqual(stopped['reason'],'latched_relay_readback_mismatch')

    def test_external_manual_change_same_boot_stays_hard_locked(self):
        self.arm()
        self.h.on=False
        first=self.cycle(3)
        self.assertTrue(first['locked'])
        self.assertEqual(first['latched_reason'],'unexpected_external_relay_change')
        self.assertEqual(self.h.calls,[True])
        self.boot=BOOT_B
        next_state=self.cycle(34)
        self.assertTrue(next_state['locked'])
        self.assertEqual(next_state['reason'],'latched_unexpected_external_relay_change')
        self.assertEqual(self.h.calls,[True])

    def test_no_reboot_proof_means_no_blind_actuation(self):
        self.arm()
        state=m.load_state(self.path)
        del state['host_boot_id']  # Legacy pre-F173 durable state.
        m.atomic(self.path,state)
        self.boot=BOOT_B;self.h.on=False
        blocked=self.cycle(3)
        self.assertTrue(blocked['locked'])
        self.assertEqual(self.h.calls,[True])

    def test_sensor_not_fresh_during_recovery_does_not_write(self):
        self.arm();self.boot=BOOT_B;self.h.on=False
        self.cycle(3)
        not_fresh=self.cycle(210)
        self.assertEqual(not_fresh['reason'],'restart_room_not_fresh')
        self.assertFalse(not_fresh['locked'])
        self.assertEqual(self.h.calls,[True])

    def test_disarm_releases_ownership_even_when_recovering(self):
        self.arm();self.boot=BOOT_B;self.h.on=False
        self.cycle(3)
        self.c['phase']='disarmed'
        state=self.cycle(4)
        self.assertFalse(state['owns_relay'])
        self.assertFalse(state['locked'])
        self.assertNotIn('restart_recheck',state)
        self.assertEqual(self.h.calls,[True])


if __name__=='__main__':
    unittest.main(verbosity=2)
