import unittest
from unittest.mock import Mock
from communication.solareast_cloud_probe import EXPECTED, execute_readonly_command
from communication.solareast_readonly import PILOT, PROFILE

CID='12345678-1234-1234-1234-123456789abc'
class TestBridge(unittest.TestCase):
    def setUp(self):
        self.identity=dict(PILOT, device_token='test-secret-never-returned')
        self.payload=dict(EXPECTED)
        self.result={**PILOT, 'profile_key':PROFILE, 'read_only':True,'writes_performed':False,
                     'control_enabled':False,'probe_success':True,'physical_modbus_read':True,
                     'signature_match':True,'registers':[{}]*14,'identity_reads':[{},{}]}
        self.probe=Mock(return_value=self.result)
        self.submit=Mock()
    def execute(self, **kwargs):
        execute_readonly_command(**{**dict(identity=self.identity,command_id=CID,command_payload=self.payload,
                       submit_result=self.submit,probe=self.probe),**kwargs})
        return self.submit.call_args.kwargs
    def reject(self, **kwargs):
        out=self.execute(**kwargs)
        self.assertEqual(out['status'],'failed')
        self.assertFalse(out['result']['control_enabled'])
        self.probe.assert_not_called()
    def test_success(self):
        out=self.execute()
        self.assertEqual(out['status'],'succeeded')
        self.assertFalse(out['result']['is_live_stream'])
        self.assertNotIn('device_token',out['result'])
        self.assertFalse(out['result']['scaling_verified'])
        self.probe.assert_called_once()
    def test_legacy_identity_without_serial(self):
        self.identity.pop('serial_number')
        self.assertEqual(self.execute()['status'],'succeeded')
    def test_uuid(self): self.reject(identity={**self.identity,'device_uuid':'other'})
    def test_site(self): self.reject(identity={**self.identity,'site_id':'other'})
    def test_serial(self): self.reject(identity={**self.identity,'serial_number':'other'})
    def test_id(self): self.reject(command_id='not-a-uuid')
    def test_fields(self): self.reject(command_payload={**self.payload,'address':1})
    def test_fc06(self): self.reject(command_payload={**self.payload,'function_code':6})
    def test_false_readonly(self): self.reject(command_payload={**self.payload,'read_only':False})
    def test_wrong_slave(self): self.reject(command_payload={**self.payload,'unit_id':2})
    def test_port(self): self.reject(command_payload={**self.payload,'port_path':'/dev/ttyUSB0'})
    def test_owner(self): self.reject(command_payload={**self.payload,'exclusive_owner_confirmed':False})
    def test_int_bool(self): self.reject(command_payload={**self.payload,'unit_id':True})
    def test_incomplete(self):
        self.result['registers']=[]
        self.assertEqual(self.execute()['status'],'failed')
    def test_false_physical(self):
        self.result['physical_modbus_read']=False
        self.assertEqual(self.execute()['status'],'failed')
    def test_bad_result(self):
        self.result['writes_performed']=True
        self.assertEqual(self.execute()['status'],'failed')
    def test_failed_probe(self):
        self.result.update(probe_success=False,reason='test_timeout')
        out=self.execute();self.assertEqual(out['status'],'failed');self.assertEqual(out['error_message'],'test_timeout')
    def test_submit_error_not_retried(self):
        self.submit.side_effect=RuntimeError('network')
        with self.assertRaises(RuntimeError): self.execute()
        self.probe.assert_called_once();self.submit.assert_called_once()
if __name__=='__main__': unittest.main()
