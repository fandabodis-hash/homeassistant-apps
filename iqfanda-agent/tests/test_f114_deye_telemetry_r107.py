"""Offline tests; no serial, HA, network or real device access."""
import json
import subprocess
import sys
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
        for foreign in [{}, {**IDENTITY, 'device_uuid': 'foreign'}, {**IDENTITY, 'site_id': 'foreign'}, {**IDENTITY, 'serial_number': 'foreign'}]:
            self.assertIsNone(r.status(foreign)); self.assertFalse(r.matches(foreign))
            before = r.status(IDENTITY)['phase']; r.stage_for(foreign)('foreign')
            self.assertEqual(r.status(IDENTITY)['phase'], before)
        r.stage_for(IDENTITY)('cloud_accepted', entity_count=36)
        self.assertIn('last_cloud_ok_utc', r.status(IDENTITY))

    def test_classification(self):
        self.assertEqual(r.classify(RuntimeError("Deye 50 HV live read nebyl uplny: [{'address': 620, 'error': 'bad'}]")), ('live_blocks_failed', [620]))
        self.assertEqual(r.classify(RuntimeError('Stabilni seriova cesta neexistuje.')), ('serial_path_missing', []))

if __name__ == '__main__': unittest.main()
