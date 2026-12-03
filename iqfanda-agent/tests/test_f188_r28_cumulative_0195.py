"""Exact cumulative 195 source and legacy timing compatibility gate."""
import hashlib,json,subprocess,unittest
from pathlib import Path
from unittest.mock import patch
from communication import solareast_00016_live as live
from communication import solareast_00016_permission as permission
from communication import midea_00019_power as midea
import f114_joint_release_r72 as joint
import test_f114_r117_pv_lifetime_0192 as old
ROOT=Path(__file__).resolve().parents[2]
BASE='e4208928b587d5e3d74042c28713b416263bfc52'
ALLOWED=set(['.github/workflows/f106-midea-00019-readonly.yml', '.github/workflows/f114-r72-00015-candidate.yml', '.github/workflows/f181-solareast-cumulative-0188.yml', 'iqfanda-agent/config.yaml', 'iqfanda-agent/contracts/manual_battery_release.json', 'iqfanda-agent/rootfs/app/VERSION', 'iqfanda-agent/rootfs/app/communication/midea_00019_power.py', 'iqfanda-agent/rootfs/app/communication/solareast_00016_heartbeat.py', 'iqfanda-agent/rootfs/app/f114_joint_release_r72.py', 'iqfanda-agent/rootfs/app/heartbeat.py', 'iqfanda-agent/rootfs/app/protection/manual_battery_manifest.json', 'iqfanda-agent/tests/test_f188_r28_cumulative_0195.py', 'iqfanda-agent/tests/test_f188_r28_reader_heartbeat.py'])
CONTRACT='iqfanda-agent/contracts/manual_battery_release.json'
EVIDENCE='iqfanda-agent/contracts/manual_battery_physical_evidence.json'
APP='iqfanda-agent/rootfs/app/'
LIVE='iqfanda-agent/rootfs/app/communication/solareast_00016_live.py'
PERM='iqfanda-agent/rootfs/app/communication/solareast_00016_permission.py'

def git(*args):return subprocess.check_output(['git',*args],cwd=ROOT)
class Cumulative(unittest.TestCase):
    def test_exact_delta(self):
        delta=set(filter(None,git('diff',BASE,'--name-only','-z').decode().split('\0')))
        self.assertEqual(delta,ALLOWED)
        old=json.loads(git('show',BASE+':'+CONTRACT));cur=json.loads((ROOT/CONTRACT).read_bytes())
        self.assertEqual(cur['agent_version'],'0.1.195')
        self.assertEqual(cur['profiles'],old['profiles'])
        self.assertEqual(cur['change_history'][:-1],old['change_history'])
        self.assertTrue(set(old['files']) <= set(cur['files']))
        self.assertEqual((ROOT/EVIDENCE).read_bytes(),git('show',BASE+':'+EVIDENCE))
        self.assertIn(PERM,cur['files']);self.assertIn(LIVE,cur['files'])
        self.assertIn(APP+'communication/solareast_00016_heartbeat.py',cur['files'])
        for path in (LIVE,PERM,APP+'startup.py',APP+'runtime_config.py',APP+'device_config.py'):
            self.assertEqual((ROOT/path).read_bytes(),git('show',BASE+':'+path))
        self.assertEqual((ROOT/(APP+'VERSION')).read_text().strip(),'0.1.195')
    def test_legacy_versions(self):
        for v in ('0.1.188','0.1.189','0.1.190','0.1.191','0.1.192','0.1.193','0.1.194','0.1.195'):
            self.assertIn(v,joint.SUPPORTED_RUNTIME_VERSIONS);self.assertIn(v,midea.SUPPORTED_VERSIONS)
        self.assertEqual(joint.VERSION,'0.1.187')
        self.assertEqual(len(live.ADDRESSES),66)
        self.assertEqual(permission.decision(live.IDENTITY,None),'local')
        self.assertFalse(permission.ALLOW['modbus_writes']);self.assertFalse(permission.ALLOW['control_enabled'])
class Timing195(old.Timing192):
    def setUp(self):
        super().setUp()
        self.enter(patch.object(joint,'installed_version',lambda:'0.1.195'))
if __name__=='__main__':unittest.main(verbosity=2)
