"""F188 R21 permission simulations; no device or WAN access."""
import json, os, sys, tempfile, types, unittest
from pathlib import Path
from unittest.mock import patch
from communication import solareast_00016_live as live
from communication import solareast_00016_permission as p

I = live.IDENTITY

def conf(record=p.ALLOW):
    return {'device_uuid': I['device_uuid'], 'cloud_enabled': True,
            'remote_commands_enabled': True, p.KEY: dict(record)}

class Contract(unittest.TestCase):
    def test_absent_legacy(self):
        self.assertEqual(p.decision(I,None),'local')
        self.assertEqual(p.decision(I,{'device_uuid':I['device_uuid']}),'local')
    def test_explicit_allow(self): self.assertEqual(p.decision(I,conf()),'allow')
    def test_explicit_deny(self): self.assertEqual(p.decision(I,conf(p.DENY)),'deny')
    def test_settings_is_not_authorization(self):
        c=conf();c['settings']={p.KEY:c.pop(p.KEY)}
        self.assertEqual(p.decision(I,c),'local')
    def test_wrong_device(self):
        self.assertEqual(p.decision({**I,'device_uuid':'other'},conf()),'deny')
        self.assertEqual(p.decision(I,{**conf(),'device_uuid':'other'}),'deny')
    def test_wrong_site_serial_profile_port(self):
        for k in ('site_id','serial_number','profile_key','port_path','device_uuid'):
            with self.subTest(k=k):
                c=conf();c[p.KEY][k]='other';self.assertEqual(p.decision(I,c),'deny')
    def test_missing_extra_and_type(self):
        for k in p.ALLOW:
            c=conf();del c[p.KEY][k];self.assertEqual(p.decision(I,c),'deny')
        c=conf();c[p.KEY]['extra']=False;self.assertEqual(p.decision(I,c),'deny')
        c=conf();c[p.KEY]['read_only']=1;self.assertEqual(p.decision(I,c),'deny')
    def test_unsafe_control(self):
        for k in ('control_enabled','modbus_writes'):
            c=conf();c[p.KEY][k]=True;self.assertEqual(p.decision(I,c),'deny')
        c=conf();c[p.KEY]['exclusive_owner_confirmed']=False;self.assertEqual(p.decision(I,c),'deny')
    def test_cloud_flags(self):
        for k in ('cloud_enabled','remote_commands_enabled'):
            c=conf();c[k]=False;self.assertEqual(p.decision(I,c),'deny')
    def test_other_api_origin(self):
        for origin in ("http://api.tngiqfanda.cz","https://other.invalid"):
            self.assertEqual(p.decision({**I,"api_base_url":origin},conf()),"deny")
    def test_bad_record(self):
        for value in (True, [], 'yes', 1):
            self.assertEqual(p.decision(I,{**conf(),p.KEY:value}),'deny')
    def test_duplicate_keys(self):
        with self.assertRaises(ValueError):json.loads('{"a":1,"a":2}',object_pairs_hook=p.unique_pairs)
    def test_existing_read_plan(self):
        self.assertEqual(len(live.ADDRESSES),66)
        self.assertFalse(p.ALLOW['control_enabled']);self.assertFalse(p.ALLOW['modbus_writes'])
    def test_scheduler_no_io_when_not_allowed(self):
        def fail(**kw):self.fail('reader called while denied')
        for config in (None,conf(p.DENY),{**conf(),'device_uuid':'wrong'}):
            with patch.object(p,'read_private_cache',return_value=config),patch.object(p.os,'lstat',side_effect=FileNotFoundError):
                s=live.run_cycle(I,enabled=lambda:p.enabled(I,local_check=lambda:False),reader=fail,publish=lambda _:None,persist=lambda _:None)
                self.assertFalse(s['valid']);self.assertFalse(s['physical_read'])
    def test_revocation_after_read(self):
        flags=iter([conf(),conf(p.DENY)])
        with patch.object(p,'read_private_cache',side_effect=lambda _:next(flags)),patch.object(p.os,'lstat',side_effect=FileNotFoundError):
            s=live.run_cycle(I,enabled=lambda:p.enabled(I,local_check=lambda:False),reader=lambda **kw:{**live.inactive('fixture'),'valid':True},publish=lambda _:None,persist=lambda _:None)
        self.assertEqual(s['reason'],'LOCAL_APPROVAL_REVOKED');self.assertFalse(s['valid'])
    def test_actual_scheduler_permission_hook(self):
        class EndCycle(BaseException):pass
        fake_device_config=types.SimpleNamespace(load_device_identity=lambda:I)
        called=[]
        def cycle(identity,*,enabled):
            self.assertEqual(identity,I);called.append(enabled());return live.inactive('fixture')
        with patch.dict(sys.modules,{'device_config':fake_device_config}),patch.object(p,'enabled',return_value=True) as gate,patch.object(live,'run_cycle',side_effect=cycle),patch.object(live.time,'sleep',side_effect=EndCycle):
            with self.assertRaises(EndCycle):live.run_forever()
            gate.assert_called_once_with(I)
        self.assertEqual(called,[True])
    def test_inhibit_dominates(self):
        with patch.object(p.os,'lstat',return_value=object()),patch.object(p,'read_private_cache',side_effect=AssertionError):
            self.assertFalse(p.enabled(I,local_check=lambda:True))

@unittest.skipUnless(os.name=='posix' and hasattr(os,'O_NOFOLLOW'),'Linux private cache')
class Cache(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'cache';self.stop=Path(self.tmp.name)/'stop'
    def write(self,c):self.path.write_text(json.dumps(c));self.path.chmod(0o600)
    def enabled(self,local=False):return p.enabled(I,cache_path=self.path,inhibit_path=self.stop,local_check=lambda:local)
    def test_absent_and_local(self):self.assertFalse(self.enabled());self.assertTrue(self.enabled(True))
    def test_cached_permission_without_wan(self):
        self.write(conf());self.assertTrue(self.enabled());self.assertTrue(self.enabled())
    def test_remote_denial_overrides_local(self):self.write(conf(p.DENY));self.assertFalse(self.enabled(True))
    def test_stop_file(self):self.write(conf());self.stop.touch();self.assertFalse(self.enabled(True))
    def test_insecure_file(self):self.write(conf());self.path.chmod(0o644);self.assertFalse(self.enabled(True))
    def test_symlink(self):
        self.write(conf());target=self.path.with_name('real');self.path.rename(target);self.path.symlink_to(target);self.assertFalse(self.enabled(True))
    def test_corruption(self):self.path.write_text('{');self.path.chmod(0o600);self.assertFalse(self.enabled(True))
    def test_hardlink(self):self.write(conf());os.link(self.path,self.path.with_name('alias'));self.assertFalse(self.enabled(True))

if __name__=='__main__':unittest.main(verbosity=2)
