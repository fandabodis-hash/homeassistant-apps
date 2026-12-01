"""Offline tests; no serial, HA, network or real device access."""
import json
import subprocess
import sys
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / 'rootfs' / 'app'
if APP.is_dir(): sys.path.insert(0, str(APP))
import f114_deye_telemetry_r107 as r

IDENTITY = {'device_uuid': r.DEVICE, 'site_id': r.SITE, 'serial_number': r.SERIAL}
SNAPSHOT = {'complete': True, 'read_only': True, 'profile_id': 'deye_50_hybrid_hv',
            'telemetry_source': r.SOURCE, 'entities': [{'entity_key': str(i), 'value': i} for i in range(36)]}

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.lock = Mock()
        self.lock.acquire.return_value = True
        self.args = dict(runtime_configuration={'read_only': True},
                         profile={'profile_id': 'deye_50_hybrid_hv', 'protocol': {'function_code': 3}},
                         serial_path='/dev/serial/by-id/test', bus_lock=self.lock)

    def reply(self, body):
        return subprocess.CompletedProcess([], 0, stdout=json.dumps(body))

    @patch.object(r.subprocess, 'run')
    def test_exact_snapshot(self, run):
        run.return_value = self.reply({'ok': True, 'snapshot': SNAPSHOT})
        self.assertEqual(r.read_isolated(**self.args), SNAPSHOT)
        self.lock.acquire.assert_called_once_with(timeout=r.LOCK_TIMEOUT)
        self.lock.release.assert_called_once()
        self.assertEqual(r.status(IDENTITY)['entity_count'], 36)
        self.assertEqual(r.status(IDENTITY)['phase'], 'read_ok')
        self.assertEqual(run.call_args.kwargs['timeout'], r.READ_TIMEOUT)
        self.assertTrue(run.call_args.kwargs['close_fds'])
        self.assertNotIn('device_token', run.call_args.kwargs['input'])

    @patch.object(r.subprocess, 'run')
    def test_busy_bus_not_released(self, run):
        self.lock.acquire.return_value = False
        with self.assertRaisesRegex(r.DeyeReadError, 'bus_lock_timeout'):
            r.read_isolated(**self.args)
        run.assert_not_called(); self.lock.release.assert_not_called()

    @patch.object(r.subprocess, 'run')
    def test_timeout_and_next_cycle(self, run):
        run.side_effect = [subprocess.TimeoutExpired('worker', r.READ_TIMEOUT), self.reply({'ok': True, 'snapshot': SNAPSHOT})]
        with self.assertRaisesRegex(r.DeyeReadError, 'snapshot_timeout'):
            r.read_isolated(**self.args)
        self.lock.release.assert_called_once()
        self.assertEqual(r.read_isolated(**self.args), SNAPSHOT)
        self.assertEqual(self.lock.release.call_count, 2)

    @patch.object(r.subprocess, 'run')
    def test_partial_read_remains_error(self, run):
        run.return_value = self.reply({'ok': False, 'code': 'live_blocks_failed', 'blocks': [620]})
        with self.assertRaisesRegex(r.DeyeReadError, 'live_blocks_failed'):
            r.read_isolated(**self.args)
        self.assertEqual(r.status(IDENTITY)['failed_blocks'], [620])
        self.lock.release.assert_called_once()

    @patch.object(r.subprocess, 'run')
    def test_wrong_profile_and_writable_rejected(self, run):
        for changes in [{'runtime_configuration': {'read_only': False}}, {'profile': {'profile_id': 'midea'}}, {'serial_path': '/dev/ttyUSB0'}]:
            with self.assertRaises(r.DeyeReadError): r.read_isolated(**{**self.args, **changes})
        run.assert_not_called(); self.lock.acquire.assert_not_called()

    @patch.object(r.subprocess, 'run')
    def test_invalid_result(self, run):
        run.return_value = self.reply({'ok': True, 'snapshot': {**SNAPSHOT, 'complete': False}})
        with self.assertRaisesRegex(r.DeyeReadError, 'incomplete_snapshot'): r.read_isolated(**self.args)
        self.lock.release.assert_called_once()

    def test_identity_and_status(self):
        self.assertTrue(r.matches(IDENTITY))
        self.assertTrue(r.matches({'device_uuid': r.DEVICE, 'site_id': r.SITE}))
        self.assertFalse(r.matches({**IDENTITY, 'device_serial_number': 'foreign'}))
        for foreign in [{}, {**IDENTITY, 'device_uuid': 'foreign'}, {**IDENTITY, 'site_id': 'foreign'}, {**IDENTITY, 'serial_number': 'foreign'}]:
            self.assertIsNone(r.status(foreign)); self.assertFalse(r.matches(foreign))
            before = r.status(IDENTITY)['phase']; r.stage_for(foreign)('foreign')
            self.assertEqual(r.status(IDENTITY)['phase'], before)
        r.stage_for(IDENTITY)('cloud_accepted', entity_count=36)
        self.assertIn('last_cloud_ok_utc', r.status(IDENTITY))

    def test_classification(self):
        self.assertEqual(r.classify(RuntimeError("Deye 50 HV live read nebyl uplny: [{'address': 620, 'error': 'bad'}]")), ('live_blocks_failed', [620]))
        self.assertEqual(r.classify(RuntimeError('Stabilni seriova cesta neexistuje.')), ('serial_path_missing', []))


class RealWorkerTests(unittest.TestCase):
    """Actual child and original decoder; only a fake transport, no hardware."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copyfile(APP / 'f114_deye_telemetry_r107.py',
                        self.root / 'f114_deye_telemetry_r107.py')
        (self.root / 'communication').mkdir()
        (self.root / 'communication' / '__init__.py').write_text('')
        shutil.copyfile(APP / 'communication' / 'deye_50_hybrid_hv.py',
                        self.root / 'communication' / 'deye_50_hybrid_hv.py')
        (self.root / 'pymodbus').mkdir()
        (self.root / 'pymodbus' / '__init__.py').write_text('')
        (self.root / 'pymodbus' / 'client.py').write_text('''
import os
import time
class Response:
    def __init__(self, values): self.registers = values
    def isError(self): return False
class ModbusSerialClient:
    def __init__(self, **kw):
        assert kw['port'] == '/dev/serial/by-id/fake-r107'
        assert kw['baudrate'] == 9600
    def connect(self):
        if os.environ.get('F114_TEST_R107_HANG') == '1': time.sleep(30)
        return True
    def read_holding_registers(self, *, address, count, device_id):
        assert device_id == 1
        raw = {0: 6, 1: 1, 16: 41248, 17: 7, 22: 0x403,
               586: 1220, 587: 5160, 588: 45, 590: 65533, 591: 65530,
               598: 2392, 599: 2389, 600: 2390, 609: 5000,
               622: 15032, 623: 15034, 624: 15041, 625: 45107,
               644: 2407, 645: 2411, 646: 2384, 650: 15230,
               651: 13790, 652: 15733, 653: 44753, 672: 123, 673: 10}
        return Response([raw.get(a, 0) for a in range(address, address + count)])
    def close(self): pass
''', encoding='utf-8')
        self.profile = json.loads((APP / 'communication' / 'inverter_profiles' /
                                   'deye_50_hybrid_hv.json').read_text(encoding='utf-8-sig'))
        self.lock = threading.Lock()
        self.args = dict(runtime_configuration={'read_only': True}, profile=self.profile,
                         serial_path='/dev/serial/by-id/fake-r107', bus_lock=self.lock)

    def test_child_decodes_all_original_entities(self):
        with patch.object(r, '__file__', str(self.root / 'f114_deye_telemetry_r107.py')), \
             patch.dict(os.environ, {'F114_TEST_R107_HANG': '0'}):
            snapshot = r.read_isolated(**self.args)
        values = {e['entity_key']: e['value'] for e in snapshot['entities']}
        self.assertEqual(len(values), 36)
        self.assertEqual(values['smartmeter.vykon_celkem'], -45107)
        self.assertEqual(values['spotreba.vykon_celkem'], 44753)
        self.assertEqual(values['pv.vykon_celkem'], 1330)
        self.assertEqual(values['stridac.jmenovity_vykon'], 50000.0)
        self.assertTrue(snapshot['complete'])
        self.assertFalse(self.lock.locked())

    def test_real_child_timeout_and_recovery(self):
        with patch.object(r, '__file__', str(self.root / 'f114_deye_telemetry_r107.py')):
            start = time.monotonic()
            with patch.object(r, 'READ_TIMEOUT', 1.0), \
                 patch.dict(os.environ, {'F114_TEST_R107_HANG': '1'}):
                with self.assertRaisesRegex(r.DeyeReadError, 'snapshot_timeout'):
                    r.read_isolated(**self.args)
            self.assertLess(time.monotonic() - start, 8)
            self.assertFalse(self.lock.locked())
            with patch.dict(os.environ, {'F114_TEST_R107_HANG': '0'}):
                self.assertEqual(len(r.read_isolated(**self.args)['entities']), 36)
        self.assertFalse(self.lock.locked())
        self.assertEqual(r.status(IDENTITY)['last_error']['code'], 'snapshot_timeout')


if __name__ == '__main__': unittest.main()
