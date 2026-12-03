"""F173 R13: union of reviewed 0195 SolarEast and Midea, no hardware."""
import hashlib,json,subprocess,unittest
from pathlib import Path
from unittest.mock import patch
from communication import solareast_00016_live as live
from communication import solareast_00016_permission as permission
from communication import midea_00019_power as midea
import f114_joint_release_r72 as joint
import test_f114_r117_pv_lifetime_0192 as old
ROOT=Path(__file__).resolve().parents[2]
SOLAR='d1e13e82a0fc7b37a635255ee875bbd5fc5af181'
MIDEA='7bad25c30877f08050231f558b067580372dd9f9'
ALLOWED=set([".github/workflows/f106-midea-00019-readonly.yml",".github/workflows/f114-r72-00015-candidate.yml",".github/workflows/f173-r5-00019-model-tests.yml",".github/workflows/f181-solareast-cumulative-0188.yml","iqfanda-agent/config.yaml","iqfanda-agent/contracts/manual_battery_release.json","iqfanda-agent/rootfs/app/VERSION","iqfanda-agent/rootfs/app/communication/midea_00019_power.py","iqfanda-agent/rootfs/app/f114_joint_release_r72.py","iqfanda-agent/rootfs/app/f171_midea_00019_thermostat.py","iqfanda-agent/rootfs/app/protection/manual_battery_manifest.json","iqfanda-agent/tests/test_f173_r13_unified_0196.py","iqfanda-agent/tests/test_f173_r4_power_recovery.py","iqfanda-agent/tests/test_f173_r5_kitchen_sensor.py","iqfanda-agent/tests/test_f173_r6_cumulative_0195.py"])
MIDEA_EXACT=["iqfanda-agent/rootfs/app/f171_midea_00019_thermostat.py","iqfanda-agent/tests/test_f173_r4_power_recovery.py","iqfanda-agent/tests/test_f173_r5_kitchen_sensor.py","iqfanda-agent/tests/test_f173_r6_cumulative_0195.py"]
CONTRACT='iqfanda-agent/contracts/manual_battery_release.json'
EVIDENCE='iqfanda-agent/contracts/manual_battery_physical_evidence.json'
APP='iqfanda-agent/rootfs/app/'
def git(*args):return subprocess.check_output(['git',*args],cwd=ROOT)
class Unified(unittest.TestCase):
    def test_exact_delta(self):
        delta=set(filter(None,git('diff',SOLAR,'--name-only','-z').decode().split('\0')))
        self.assertEqual(delta,ALLOWED)
        solar=json.loads(git('show',SOLAR+':'+CONTRACT));midea=json.loads(git('show',MIDEA+':'+CONTRACT));cur=json.loads((ROOT/CONTRACT).read_bytes())
        self.assertEqual(cur['agent_version'],'0.1.196')
        self.assertEqual(cur['profiles'],solar['profiles'])
        self.assertEqual(cur['profiles'],midea['profiles'])
        n=len(solar['change_history']);self.assertEqual(cur['change_history'][:n],solar['change_history'])
        self.assertTrue(cur['change_history'][n:])
        self.assertTrue(set(solar['files'])|set(midea['files']) <= set(cur['files']))
        self.assertEqual((ROOT/EVIDENCE).read_bytes(),git('show',SOLAR+':'+EVIDENCE))
        self.assertEqual((ROOT/EVIDENCE).read_bytes(),git('show',MIDEA+':'+EVIDENCE))
        for p,h in solar['files'].items():
            if p not in ALLOWED:self.assertEqual(hashlib.sha256((ROOT/p).read_bytes()).hexdigest(),h,p)
        for p in MIDEA_EXACT:
            self.assertEqual((ROOT/p).read_bytes(),git('show',MIDEA+':'+p),p)
        self.assertEqual((ROOT/(APP+'VERSION')).read_text().strip(),'0.1.196')
        for p in ('communication/solareast_00016_heartbeat.py','heartbeat.py','communication/solareast_00016_permission.py'):
            self.assertEqual((ROOT/(APP+p)).read_bytes(),git('show',SOLAR+':'+APP+p),p)
    def test_legacy_versions(self):
        for v in ('0.1.188','0.1.189','0.1.190','0.1.191','0.1.192','0.1.193','0.1.194','0.1.195','0.1.196'):
            self.assertIn(v,joint.SUPPORTED_RUNTIME_VERSIONS);self.assertIn(v,midea.SUPPORTED_VERSIONS)
        self.assertEqual(joint.VERSION,'0.1.187')
        self.assertEqual(len(live.ADDRESSES),66)
        self.assertEqual(permission.decision(live.IDENTITY,None),'local')
        self.assertFalse(permission.ALLOW['modbus_writes']);self.assertFalse(permission.ALLOW['control_enabled'])
class Timing196(old.Timing192):
    def setUp(self):
        super().setUp()
        self.enter(patch.object(joint,'installed_version',lambda:'0.1.196'))
if __name__=='__main__':unittest.main(verbosity=2)
