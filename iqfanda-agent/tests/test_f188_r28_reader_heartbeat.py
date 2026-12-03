"""F188 R28 observation-only tests: no hardware, WAN, or actual credentials."""
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch
from communication import solareast_00016_live as live
from communication import solareast_00016_heartbeat as hb


def registered():
    # Provisioning can persist UUID/site/token without optional serial fields.
    return {'device_uuid': live.IDENTITY['device_uuid'], 'site_id': live.IDENTITY['site_id'],
            'device_token': 'fixture-not-a-credential'}


def merged():
    return {**registered(), 'device_serial_number': ''}


class Observation(unittest.TestCase):
    def go(self, runtime=None, identity=None, snap=None):
        runtime = merged() if runtime is None else runtime
        identity = registered() if identity is None else identity
        snap = live.inactive('LOCAL_EXCLUSIVE_OWNER_APPROVAL_REQUIRED') if snap is None else snap
        state = {'other': {'value': 12}, hb.STATUS: {'old': True}}
        loader = Mock(return_value=identity)
        reader = Mock(return_value=snap)
        hb.attach(state, runtime, identity_loader=loader, status_reader=reader)
        return state, loader, reader

    def assert_rejected(self, reason, **kw):
        s,_,r = self.go(**kw)
        self.assertNotIn(hb.STATUS,s)
        self.assertEqual(s[hb.DIAGNOSTIC]['reason'],reason)
        self.assertFalse(s[hb.DIAGNOSTIC]['status_published'])
        r.assert_not_called()

    def test_exact_old_failure_blank_options(self):
        self.assertTrue(live.matches(registered()))
        self.assertFalse(live.matches(merged()))
        self.assertIsNone(live.heartbeat_status(merged()))
        s,_,r=self.go()
        r.assert_called_once_with(registered())
        self.assertEqual(s[hb.STATUS]['reason'],'LOCAL_EXCLUSIVE_OWNER_APPROVAL_REQUIRED')
        self.assertTrue(s[hb.DIAGNOSTIC]['runtime_optional_serial_blank'])
        self.assertTrue(s[hb.DIAGNOSTIC]['status_published'])

    def test_registered_serial_exact(self):
        i={**registered(),'serial_number':live.SERIAL}
        s,_,r=self.go(runtime={**i,'device_serial_number':live.SERIAL},identity=i)
        r.assert_called_once_with(i);self.assertIn(hb.STATUS,s)

    def test_registered_serial_missing_is_original_behavior(self):
        s,_,r=self.go(runtime=registered())
        r.assert_called_once_with(registered());self.assertIn(hb.STATUS,s)

    def test_blank_registered_serial_not_accepted(self):
        self.assert_rejected('REGISTERED_IDENTITY_MISMATCH',identity={**registered(),'serial_number':''})

    def test_wrong_registered_serial(self):
        self.assert_rejected('REGISTERED_IDENTITY_MISMATCH',identity={**registered(),'serial_number':'other'})

    def test_wrong_registered_site(self):
        self.assert_rejected('REGISTERED_IDENTITY_MISMATCH',identity={**registered(),'site_id':'other'})

    def test_wrong_registered_uuid(self):
        self.assert_rejected('REGISTERED_IDENTITY_MISMATCH',identity={**registered(),'device_uuid':'other'})

    def test_runtime_serial_conflict(self):
        self.assert_rejected('RUNTIME_SERIAL_CONFLICT',runtime={**registered(),'device_serial_number':'other'})

    def test_runtime_site_conflict(self):
        self.assert_rejected('RUNTIME_SITE_MISMATCH',runtime={**registered(),'site_id':'other'})

    def test_wrong_token(self):
        self.assert_rejected('REGISTERED_TOKEN_MISMATCH',runtime={**merged(),'device_token':'other'})

    def test_other_installation_no_change(self):
        state={'other':12};before=deepcopy(state);loader=Mock();reader=Mock()
        hb.attach(state,{**merged(),'device_uuid':'other'},identity_loader=loader,status_reader=reader)
        self.assertEqual(state,before);loader.assert_not_called();reader.assert_not_called()

    def test_missing_identity(self):
        self.assert_rejected('REGISTERED_IDENTITY_MISMATCH',identity={})

    def test_loader_exception(self):
        s={hb.STATUS:{'old':True}}
        hb.attach(s,merged(),identity_loader=Mock(side_effect=OSError('private path')),status_reader=Mock())
        self.assertNotIn(hb.STATUS,s);self.assertEqual(s[hb.DIAGNOSTIC]['reason'],'REGISTERED_IDENTITY_UNAVAILABLE')
        self.assertNotIn('private path',repr(s))

    def test_status_exception(self):
        s={hb.STATUS:{'old':True}}
        hb.attach(s,merged(),identity_loader=registered,status_reader=Mock(side_effect=ValueError('secret')))
        self.assertNotIn(hb.STATUS,s);self.assertEqual(s[hb.DIAGNOSTIC]['reason'],'READER_STATUS_EXCEPTION');self.assertNotIn('secret',repr(s))

    def test_none_status(self):
        s={};hb.attach(s,merged(),identity_loader=registered,status_reader=Mock(return_value=None))
        self.assertNotIn(hb.STATUS,s);self.assertEqual(s[hb.DIAGNOSTIC]['reason'],'READER_STATUS_INVALID_OR_MISSING')

    def test_invalid_snapshot_no_publish(self):
        snap=live.inactive('LOCAL_READER_NOT_READY');snap['writes_performed']=True
        s,_,_=self.go(snap=snap);self.assertNotIn(hb.STATUS,s)
        self.assertEqual(s[hb.DIAGNOSTIC]['reason'],'READER_STATUS_INVALID_OR_MISSING')

    def test_preserve_other_state_and_no_token(self):
        s,_,_=self.go();self.assertEqual(s['other'],{'value':12});self.assertNotIn(registered()['device_token'],repr(s))

    def test_actual_status_copy_no_hardware(self):
        s={};snap=live.inactive('LOCAL_EXCLUSIVE_OWNER_APPROVAL_REQUIRED')
        with patch.object(live,'_STATE',snap),patch.object(live,'_STATE_MONO',live.time.monotonic()),patch.object(live,'read_local_snapshot',side_effect=AssertionError('no I/O')) as read:
            hb.attach(s,merged(),identity_loader=registered)
            self.assertIn(hb.STATUS,s);self.assertEqual(s[hb.STATUS]['reason'],snap['reason']);read.assert_not_called()

    def test_actual_status_not_ready(self):
        s={}
        with patch.object(live,'_STATE',None),patch.object(live,'_STATE_MONO',None):
            hb.attach(s,merged(),identity_loader=registered)
        self.assertEqual(s[hb.STATUS]['reason'],'LOCAL_READER_NOT_READY')

    def test_copy_fresh_state_not_modify(self):
        snap=live.inactive('fixture');snap.update(valid=True,physical_read=True,reason=None,raw_records=[{'address':0,'raw_u16':123}])
        s={};before=deepcopy(snap)
        with patch.object(live,'_STATE',snap),patch.object(live,'_STATE_MONO',live.time.monotonic()):
            hb.attach(s,merged(),identity_loader=registered)
        self.assertEqual(s[hb.STATUS]['raw_records'],before['raw_records']);self.assertEqual(snap,before)


class RealSourceHook(unittest.TestCase):
    def test_actual_merged_config_and_hook(self):
        import textwrap, logging
        from pathlib import Path
        from runtime_config import build_runtime_configuration
        config=build_runtime_configuration(addon_options={'device_serial_number':''},device_identity=registered())
        self.assertFalse(live.matches(config))
        self.assertTrue(live.matches(registered()))
        src=(Path(__file__).resolve().parents[1]/'rootfs/app/heartbeat.py').read_text(encoding='utf-8-sig')
        start=src.index('    # F188 R28:')
        end=src.index('    # F114 R107:',start)
        state={'unrelated':True}
        with patch.object(hb,'load_registered_identity',return_value=registered()),patch.object(live,'_STATE',None),patch.object(live,'_STATE_MONO',None):
            exec(compile(textwrap.dedent(src[start:end]),'actual_heartbeat_hook','exec'),{'config':config,'communication_state':state,'logging':logging})
        self.assertEqual(state[hb.STATUS]['reason'],'LOCAL_READER_NOT_READY')
        self.assertTrue(state[hb.DIAGNOSTIC]['status_published'])
        self.assertTrue(state['unrelated'])

if __name__=='__main__':unittest.main(verbosity=2)
