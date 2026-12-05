"""Exact 197 to 198 delta; no hardware."""
import ast, hashlib, json, subprocess, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
BASE='087198bbabfbcefb648d075702c518e667eb7946'
ALLOWED=set(['.github/workflows/f106-midea-00019-readonly.yml', '.github/workflows/f114-r72-00015-candidate.yml', '.github/workflows/f173-r5-00019-model-tests.yml', '.github/workflows/f181-solareast-cumulative-0188.yml', 'iqfanda-agent/config.yaml', 'iqfanda-agent/contracts/manual_battery_release.json', 'iqfanda-agent/rootfs/app/VERSION', 'iqfanda-agent/rootfs/app/communication/midea_00019_power.py', 'iqfanda-agent/rootfs/app/f114_aku_live_r68.py', 'iqfanda-agent/rootfs/app/f114_heating_circuit_local.py', 'iqfanda-agent/rootfs/app/f114_joint_release_r72.py', 'iqfanda-agent/rootfs/app/f114_startup_r198.py', 'iqfanda-agent/rootfs/app/f114_tuv_local_r70.py', 'iqfanda-agent/rootfs/app/heartbeat.py', 'iqfanda-agent/rootfs/app/protection/manual_battery_manifest.json', 'iqfanda-agent/tests/test_f114_r198_cumulative.py', 'iqfanda-agent/tests/test_f114_startup_r198.py'])
APP='iqfanda-agent/rootfs/app/'
CONTRACT='iqfanda-agent/contracts/manual_battery_release.json'
EVIDENCE='iqfanda-agent/contracts/manual_battery_physical_evidence.json'
NEW='iqfanda-agent/rootfs/app/f114_startup_r198.py'
HEAT='iqfanda-agent/rootfs/app/f114_heating_circuit_local.py'
JOINT='iqfanda-agent/rootfs/app/f114_joint_release_r72.py'
MIDEA='iqfanda-agent/rootfs/app/communication/midea_00019_power.py'
GUARDS=('iqfanda-agent/rootfs/app/f114_aku_live_r68.py', 'iqfanda-agent/rootfs/app/f114_tuv_local_r70.py')

def git(*args):return subprocess.check_output(['git',*args],cwd=ROOT)
class Cumulative(unittest.TestCase):
    def test_exact_delta(self):
        self.assertEqual(set(filter(None,git('diff',BASE,'--name-only','-z').decode().split('\0'))),ALLOWED)
        old=json.loads(git('show',BASE+':'+CONTRACT));cur=json.loads((ROOT/CONTRACT).read_bytes())
        self.assertEqual(cur['agent_version'],'0.1.198');self.assertEqual(old['profiles'],cur['profiles'])
        self.assertEqual(old['change_history'],cur['change_history'][:-1]);self.assertTrue(set(old['files'])<=set(cur['files']))
        self.assertEqual((ROOT/EVIDENCE).read_bytes(),git('show',BASE+':'+EVIDENCE));self.assertIn(NEW,cur['files'])
        for p,h in old['files'].items():
            if p not in ALLOWED:self.assertEqual(hashlib.sha256((ROOT/p).read_bytes()).hexdigest(),h,p)
    def test_original_regulation_functions_unchanged(self):
        for p in (HEAT,JOINT):
            old=ast.parse(git('show',BASE+':'+p));new=ast.parse((ROOT/p).read_bytes())
            a={f.name:ast.dump(f) for f in old.body if isinstance(f,ast.FunctionDef) and f.name!='run_forever'}
            b={f.name:ast.dump(f) for f in new.body if isinstance(f,ast.FunctionDef) and f.name!='run_forever'}
            self.assertEqual(a,b);self.assertIn('f114_startup_r198', (ROOT/p).read_text())
        for p in ('f114_power_recovery_r197.py','f114_tuv_priority_r70.py','f114_joint_timing_r94.py','zigbee_manager.py','startup.py','command_worker.py','f171_midea_00019_thermostat.py','communication/solareast_00016_live.py','communication/solareast_00016_permission.py','communication/solareast_00016_heartbeat.py'):
            self.assertEqual((ROOT/(APP+p)).read_bytes(),git('show',BASE+':'+APP+p),p)
    def test_recovery_has_no_actuator_writer(self):
        tree=ast.parse((ROOT/NEW).read_bytes());names={n.attr for n in ast.walk(tree) if isinstance(n,ast.Attribute)}
        self.assertFalse({'dispatch','call_binary_power_output_service','write_register','write_coil','turn_on','turn_off','trigger_agent_update'} & names)
    def test_version_gate(self):
        self.assertEqual((ROOT/(APP+'VERSION')).read_text().strip(),'0.1.198')
        self.assertIn("'0.1.198'",(ROOT/JOINT).read_text());self.assertIn("'0.1.198'",(ROOT/MIDEA).read_text())
        self.assertIn('  - "0.1.198"',(ROOT/'iqfanda-agent/config.yaml').read_text())
    def test_only_exact_ws_read_added(self):
        for p in GUARDS:
            a=git('show',BASE+':'+p).decode();b=(ROOT/p).read_text()
            added="        if command_type == 'zha/devices/clusters/attributes/value':\n            from f114_startup_r198 import allow_transport\n            if allow_transport(command_type, payload, device_identity()):\n                return fn(command_type=command_type, payload=payload)\n"
            self.assertEqual(b.count(added),1);self.assertEqual(b.replace(added,''),a)
if __name__=='__main__':unittest.main(verbosity=2)
