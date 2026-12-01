import threading
import unittest
from unittest.mock import Mock
from communication.solareast_readonly import (ADDRESSES, PILOT, PORT, PROFILE, SIGNATURE,
                               ProbeError, probe_once, words)


class Response:
    def __init__(self, values, error=False):
        self.registers = values
        self.error = error
    def isError(self):
        return self.error


class Client:
    def __init__(self, signature=SIGNATURE, fail_address=None, end_signature=None,
                 connect=True, close_error=False):
        self.signature = signature
        self.end_signature = end_signature
        self.fail_address = fail_address
        self.connect_ok = connect
        self.close_error = close_error
        self.calls = []
        self.closed = False
    def connect(self):
        return self.connect_ok
    def read_holding_registers(self, *, address, count, device_id):
        self.calls.append((address, count, device_id))
        if address == self.fail_address:
            return Response([], True)
        if address == 0x0360:
            value = self.signature if len(self.calls) == 1 or self.end_signature is None else self.end_signature
            return Response(list(value))
        return Response([0])
    def close(self):
        self.closed = True
        if self.close_error:
            raise OSError()


class TestProbe(unittest.TestCase):
    def setUp(self):
        self.client = Client()
        self.lock = threading.Lock()
        self.factory = Mock(return_value=self.client)
        self.args = dict(identity=dict(PILOT), profile_key=PROFILE, port_path=PORT,
                         exclusive_owner_confirmed=True, client_factory=self.factory,
                         lock_factory=lambda p: self.lock, port_check=lambda p: None,
                         sleep=lambda seconds: None)
    def run_probe(self, **kw):
        return probe_once(**{**self.args, **kw})
    def test_exact_requests(self):
        r = self.run_probe()
        self.assertTrue(r['probe_success'])
        self.assertEqual(self.client.calls, [(0x0360,4,1)] + [(a,1,1) for a in ADDRESSES]*2 + [(0x0360,4,1)])
        self.assertEqual(self.factory.call_args.kwargs, dict(port=PORT, baudrate=9600,bytesize=8,parity='N',stopbits=1,timeout=1.2,retries=0))
        self.assertTrue(self.client.closed)
        self.assertFalse(self.lock.locked())
    def test_zero_not_missing(self):
        r = self.run_probe()
        self.assertEqual(len(r['registers']),14)
        self.assertTrue(all(x['raw_u16']==0 and x['unit_verified'] is False for x in r['registers']))
        self.assertFalse(r['scaling_verified'])
        self.assertFalse(r['manufacturer_model_code_verified'])
        self.assertFalse(r['control_enabled'])
        self.assertFalse(r['writes_performed'])
    def test_wrong_serial(self):
        with self.assertRaises(ProbeError): self.run_probe(identity={**PILOT,'serial_number':'F800711-TNG-00015'})
        self.factory.assert_not_called()
    def test_wrong_uuid(self):
        with self.assertRaises(ProbeError): self.run_probe(identity={**PILOT,'device_uuid':'other'})
        self.factory.assert_not_called()
    def test_wrong_site(self):
        with self.assertRaises(ProbeError): self.run_probe(identity={**PILOT,'site_id':'other'})
        self.factory.assert_not_called()
    def test_wrong_profile(self):
        with self.assertRaises(ProbeError): self.run_probe(profile_key='other')
        self.factory.assert_not_called()
    def test_wrong_port(self):
        with self.assertRaises(ProbeError): self.run_probe(port_path='/dev/ttyUSB0')
        self.factory.assert_not_called()
    def test_no_owner(self):
        for v in (False, None, 1, 'true'):
            with self.assertRaises(ProbeError): self.run_probe(exclusive_owner_confirmed=v)
        self.factory.assert_not_called()
    def test_port_check_failure(self):
        with self.assertRaises(ProbeError): self.run_probe(port_check=Mock(side_effect=ProbeError('missing')))
        self.factory.assert_not_called()
    def test_signature_mismatch(self):
        self.client.signature=(1,2,3,4)
        r=self.run_probe()
        self.assertFalse(r['probe_success'])
        self.assertTrue(r['physical_modbus_read'])
        self.assertEqual(len(self.client.calls),1)
        self.assertEqual(r['registers'],[])
        self.assertFalse(self.lock.locked())
    def test_signature_changes(self):
        self.client.end_signature=(1,2,3,4)
        r=self.run_probe()
        self.assertFalse(r['probe_success'])
        self.assertFalse(r['signature_match'])
    def test_partial_not_pass(self):
        self.client.fail_address=ADDRESSES[1]
        r=self.run_probe()
        self.assertFalse(r['probe_success'])
        self.assertEqual(len(r['registers']),1)
        self.assertTrue(self.client.closed)
        self.assertFalse(self.lock.locked())
    def test_connect_failed(self):
        self.client.connect_ok=False
        r=self.run_probe()
        self.assertFalse(r['physical_modbus_read'])
        self.assertFalse(r['probe_success'])
        self.assertEqual(self.client.calls,[])
    def test_close_failed(self):
        self.client.close_error=True
        r=self.run_probe()
        self.assertFalse(r['probe_success'])
        self.assertFalse(self.lock.locked())
    def test_busy(self):
        lock=Mock(); lock.acquire.return_value=False
        with self.assertRaises(ProbeError): self.run_probe(lock_factory=lambda p:lock)
        self.factory.assert_not_called()
        lock.release.assert_not_called()
    def test_raw_validation(self):
        for v in (None, [], [True], [-1], [65536], [1.0], ['1']):
            with self.assertRaises(ProbeError): words(Response(v),1)
        self.assertEqual(words(Response([0,65535]),2),(0,65535))
    def test_fc_error(self):
        with self.assertRaises(ProbeError): words(Response([1],True),1)

if __name__ == '__main__':
    unittest.main()
