"""Exact 196 to 197 additive delta; simulations only."""
import ast, hashlib, json, subprocess, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
BASE='16639290d6bfcee5e081d14aa895a3796d96cc79'
ALLOWED=set(['.github/workflows/f106-midea-00019-readonly.yml', '.github/workflows/f114-r72-00015-candidate.yml', '.github/workflows/f173-r5-00019-model-tests.yml', '.github/workflows/f181-solareast-cumulative-0188.yml', 'iqfanda-agent/config.yaml', 'iqfanda-agent/contracts/manual_battery_release.json', 'iqfanda-agent/rootfs/app/VERSION', 'iqfanda-agent/rootfs/app/communication/midea_00019_power.py', 'iqfanda-agent/rootfs/app/f114_heating_circuit_local.py', 'iqfanda-agent/rootfs/app/f114_joint_release_r72.py', 'iqfanda-agent/rootfs/app/f114_power_recovery_r197.py', 'iqfanda-agent/rootfs/app/heartbeat.py', 'iqfanda-agent/rootfs/app/protection/manual_battery_manifest.json', 'iqfanda-agent/tests/test_f114_power_recovery_197.py', 'iqfanda-agent/tests/test_f114_r197_cumulative.py'])
APP='iqfanda-agent/rootfs/app/'
CONTRACT='iqfanda-agent/contracts/manual_battery_release.json'
EVIDENCE='iqfanda-agent/contracts/manual_battery_physical_evidence.json'
def git(*args):return subprocess.check_output(['git',*args],cwd=ROOT)
class Cumulative(unittest.TestCase):
    def test_exact_delta(self):
        d=set(filter(None,git('diff',BASE,'--name-only','-z').decode().split('\0')));self.assertEqual(d,ALLOWED)
        old=json.loads(git('show',BASE+':'+CONTRACT));cur=json.loads((ROOT/CONTRACT).read_bytes());self.assertEqual(cur['agent_version'],'0.1.197');self.assertEqual(old['profiles'],cur['profiles']);self.assertEqual(old['change_history'],cur['change_history'][:-1]);self.assertTrue(set(old['files'])<=set(cur['files']));self.assertEqual((ROOT/EVIDENCE).read_bytes(),git('show',BASE+':'+EVIDENCE));self.assertIn(APP+'f114_power_recovery_r197.py',cur['files']);self.assertEqual((ROOT/(APP+'VERSION')).read_text().strip(),'0.1.197')
        for p,h in old['files'].items():
            if p not in ALLOWED:self.assertEqual(hashlib.sha256((ROOT/p).read_bytes()).hexdigest(),h,p)
    def test_original_controllers_and_guards_unchanged(self):
        for p in ('f114_tuv_local_r70.py','f114_tuv_priority_r70.py','f114_joint_timing_r94.py','zigbee_manager.py','startup.py','command_worker.py','f171_midea_00019_thermostat.py','communication/solareast_00016_live.py','communication/solareast_00016_permission.py','communication/solareast_00016_heartbeat.py'):
            self.assertEqual((ROOT/(APP+p)).read_bytes(),git('show',BASE+':'+APP+p),p)
        for p in ('f114_heating_circuit_local.py','f114_joint_release_r72.py'):
            old=ast.parse(git('show',BASE+':'+APP+p));new=ast.parse((ROOT/(APP+p)).read_bytes());a={f.name:ast.dump(f) for f in old.body if isinstance(f,ast.FunctionDef) and f.name!='run_forever'};b={f.name:ast.dump(f) for f in new.body if isinstance(f,ast.FunctionDef) and f.name!='run_forever'};self.assertEqual(a,b);self.assertIn('run_cycle(', (ROOT/(APP+p)).read_text())
    def test_version_compatibility(self):
        import f114_joint_release_r72 as j
        import communication.midea_00019_power as m
        self.assertIn('0.1.197',j.SUPPORTED_RUNTIME_VERSIONS);self.assertIn('0.1.197',m.SUPPORTED_VERSIONS);self.assertEqual(j.VERSION,'0.1.187')
    def test_no_service_writer_in_recovery(self):
        t=ast.parse((ROOT/(APP+'f114_power_recovery_r197.py')).read_bytes());names={n.attr for n in ast.walk(t) if isinstance(n,ast.Attribute)};self.assertFalse({'dispatch','call_binary_power_output_service','write_register','write_coil'} & names)
if __name__=='__main__':unittest.main(verbosity=2)
