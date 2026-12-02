"""F188 0193 cumulative source gate; no hardware access."""
import hashlib,json,subprocess,unittest
from pathlib import Path
from unittest.mock import patch
from communication import solareast_00016_live as live
from communication import midea_00019_power as midea
import f114_joint_release_r72 as joint
import test_f114_r117_pv_lifetime_0192 as old
ROOT=Path(__file__).resolve().parents[2]
BASE='4c9f0f2657ac9463b3fd9e77709721db2c273de8'
APP='iqfanda-agent/rootfs/app/'
CONTRACT='iqfanda-agent/contracts/manual_battery_release.json'
EVIDENCE='iqfanda-agent/contracts/manual_battery_physical_evidence.json'
ALLOWED=set(['.github/workflows/f106-midea-00019-readonly.yml', '.github/workflows/f114-r72-00015-candidate.yml', '.github/workflows/f181-solareast-cumulative-0188.yml', 'iqfanda-agent/config.yaml', 'iqfanda-agent/contracts/manual_battery_release.json', 'iqfanda-agent/rootfs/app/VERSION', 'iqfanda-agent/rootfs/app/communication/midea_00019_power.py', 'iqfanda-agent/rootfs/app/communication/solareast_00016_live.py', 'iqfanda-agent/rootfs/app/f114_joint_release_r72.py', 'iqfanda-agent/rootfs/app/heartbeat.py', 'iqfanda-agent/rootfs/app/protection/manual_battery_manifest.json', 'iqfanda-agent/rootfs/app/startup.py', 'iqfanda-agent/tests/test_f188_r12_local_live.py', 'iqfanda-agent/tests/test_f188_r16_cumulative_0193.py'])
R12={'iqfanda-agent/rootfs/app/communication/solareast_00016_live.py': '99dacd5c62c24f7b459caf11d5e542d9187e37b8ea9a0fc4c20ae900f8805cd9', 'iqfanda-agent/rootfs/app/heartbeat.py': '3904ce65fc5b4f4bec92273faa8286a1292b08e74bc78d0ce78279d56eb1f6d7', 'iqfanda-agent/rootfs/app/startup.py': 'c540f75687a59a0fee6b0b45970c2e7f3d6c30925fe80989314b10e943d1d588', 'iqfanda-agent/tests/test_f188_r12_local_live.py': 'd872e072ba92382c54f906178258ed352a9c36fd8b5da41a60cf65da4977de0b'}

def git(*args): return subprocess.check_output(['git',*args],cwd=ROOT)
class Cumulative(unittest.TestCase):
    def test_exact_delta(self):
        delta=set(filter(None,git('diff',BASE,'--name-only','-z').decode().split('\0')))
        self.assertEqual(delta,ALLOWED)
        old_contract=json.loads(git('show',BASE+':'+CONTRACT))
        cur=json.loads((ROOT/CONTRACT).read_bytes())
        self.assertEqual(cur['agent_version'],'0.1.193')
        self.assertEqual(cur['profiles'],old_contract['profiles'])
        self.assertEqual(cur['change_history'][:-1],old_contract['change_history'])
        self.assertTrue(set(old_contract['files']) <= set(cur['files']))
        self.assertEqual((ROOT/EVIDENCE).read_bytes(),git('show',BASE+':'+EVIDENCE))
        self.assertEqual({k:hashlib.sha256((ROOT/k).read_bytes()).hexdigest() for k in R12},R12)
        self.assertIn(APP+'communication/solareast_00016_live.py',cur['files'])
        self.assertEqual((ROOT/(APP+'VERSION')).read_text().strip(),'0.1.193')
    def test_legacy_versions_retained(self):
        self.assertEqual(joint.VERSION,'0.1.187')
        for v in ('0.1.188','0.1.189','0.1.190','0.1.191','0.1.192','0.1.193'):
            self.assertIn(v,joint.SUPPORTED_RUNTIME_VERSIONS)
            self.assertIn(v,midea.SUPPORTED_VERSIONS)
        self.assertEqual(len(live.ADDRESSES),66)
        self.assertFalse(live.ENABLE_RECORD['control_enabled'])
        self.assertFalse(live.ENABLE_RECORD['modbus_writes'])
        self.assertFalse(live.matches({**live.IDENTITY,'device_uuid':'other'}))

class Timing193(old.Timing192):
    def setUp(self):
        super().setUp()
        self.enter(patch.object(joint,'installed_version',lambda:'0.1.193'))

if __name__=='__main__': unittest.main(verbosity=2)
