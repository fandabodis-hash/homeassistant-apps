"""Signed config transport and exact original R70/R72 simulation. No hardware."""
import hashlib,hmac,unittest
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch
import f114_joint_release_r72 as m
import f114_tuv_local_r70 as r
from f114_aku_settings import IDENTITY
import test_f114_joint_release_r72 as old

class CloudTests(unittest.TestCase):
    def setUp(self):
        old.Cases.setUp(self)
        self.identity={**IDENTITY,'device_token':'fixture-only-credential-not-a-real-token-123456789'}
        self.enter(patch.object(r,'device_identity',lambda:self.identity))
        self.cloud['config_version']=36
    enter=old.Cases.enter;load_json=staticmethod(old.Cases.load_json);pair=old.Cases.pair;temp=old.Cases.temp;advance=old.Cases.advance;seed=old.Cases.seed;journal=old.Cases.journal;raw=old.Cases.raw
    def go(self):return m.tick(self.identity,self.cloud,self.h)
    def signed(self,**kw):
        req=dict(identity=deepcopy(IDENTITY),agent_version=m.VERSION,approved_by='Fixture installer',approved_utc=self.t.isoformat(),physical_evidence_reference='Fixture only; never physical evidence',approval=deepcopy(self.approval));req.update(kw)
        body={'request':req,'config_version':self.cloud['config_version'],'configuration_sha256':m.digest({k:v for k,v in self.cfg.items() if k!=m.CLOUD_KEY})}
        self.cfg[m.CLOUD_KEY]={**body,'signature':hmac.new(self.identity['device_token'].encode(),m.signed_bytes(body),hashlib.sha256).hexdigest()}
    def arm(self):
        self.go();self.signed();self.assertEqual(self.go()['status'],'commissioned');self.assertEqual(self.events,[]);self.assertTrue(m.receipt_ok());self.assertTrue(m.USED_REQUEST_PATH.is_file())
    def test_full_priority(self):
        self.pair(a=True);self.temp(a=43.3,b=45.5);self.arm();self.advance();self.assertEqual(self.go()['action'],'tuv_priority_stop_aku');self.advance();self.temp(b=48);self.assertEqual(self.go()['action'],'tuv_priority_start');self.advance();self.temp(b=50);self.assertEqual(self.go()['action'],'tuv_satisfied_stop_tuv');self.advance();self.assertEqual(self.go()['action'],'aku_resume_or_start');self.assertEqual(self.events,[(r.AKU,False),(r.TUV,True),(r.TUV,False),(r.AKU,True)])
    def test_no_approval(self):self.assertEqual(self.go()['status'],'shadow');self.assertFalse(self.events)
    def test_first_cycle_shadow(self):self.signed();self.assertEqual(self.go()['status'],'shadow');self.assertFalse(r.local_claim());self.assertFalse(self.events)
    def test_wrong_signature(self):self.go();self.signed();self.cfg[m.CLOUD_KEY]['signature']='a'*64;self.assertEqual(self.go()['reason'],'r91_signature_invalid');self.assertFalse(r.local_claim())
    def test_changed_config(self):self.go();self.signed();self.cfg['unrelated_changed_setting']=1;self.assertEqual(self.go()['reason'],'r91_configuration_changed');self.assertFalse(r.local_claim())
    def test_changed_revision(self):self.go();self.signed();self.cloud['config_version']+=1;self.assertEqual(self.go()['reason'],'r91_config_revision');self.assertFalse(r.local_claim())
    def test_expired(self):self.go();self.signed(approved_utc=(self.t-timedelta(seconds=1801)).isoformat());self.assertEqual(self.go()['reason'],'r91_approval_expired');self.assertFalse(r.local_claim())
    def test_invalid_approval(self):self.go();a=deepcopy(self.approval);a['physical_interlock_verified']=False;self.signed(approval=a);self.assertEqual(self.go()['reason'],'commission_approval_missing');self.assertFalse(r.local_claim())
    def test_bad_limit(self):self.go();a=deepcopy(self.approval);a['min_on_s']=0;self.signed(approval=a);self.assertEqual(self.go()['reason'],'equipment_timing');self.assertFalse(r.local_claim())
    def test_wrong_installation(self):self.go();self.signed();self.assertIsNone(m.tick({'device_uuid':'other'},self.cloud,self.h));self.assertFalse(r.local_claim())
    def test_wrong_version(self):self.go();self.signed(agent_version='0.1.185');self.assertEqual(self.go()['reason'],'request_identity_or_version');self.assertFalse(r.local_claim())
    def test_wrong_token(self):self.go();self.signed();self.identity['device_token']='different-credential-1234567890123456789012345';self.assertEqual(self.go()['reason'],'r91_signature_invalid');self.assertFalse(r.local_claim())
    def test_no_replay(self):self.arm();r.OWNER_PATH.unlink();r.JOURNAL_PATH.unlink();m.RECEIPT_PATH.unlink();self.assertIn('receipt',self.go()['reason']);self.assertFalse(self.events)
    def test_removal_after_acceptance(self):self.arm();del self.cfg[m.CLOUD_KEY];self.advance();self.assertEqual(self.go()['action'],'tuv_priority_start');self.assertTrue(m.receipt_ok())
    def test_185_receipt_preserved(self):self.arm();receipt=r.load(m.RECEIPT_PATH);receipt['agent_version']='0.1.185';r.legacy.durable(m.RECEIPT_PATH,receipt);self.assertTrue(m.receipt_ok());self.advance();self.assertEqual(self.go()['action'],'tuv_priority_start')
    def test_old_file_mechanism(self):self.go();old.Cases.request(self);self.assertEqual(self.go()['status'],'commissioned');self.assertFalse(self.events)
    def test_changed_cache_at_acceptance(self):
        self.go();self.signed();other=deepcopy(self.cloud);other['config_version']+=1
        with patch('device_config.load_cached_cloud_config',return_value=other):self.assertEqual(self.go()['reason'],'r91_config_revision')
        self.assertFalse(r.local_claim());self.assertFalse(self.events)
    def test_unsigned_client_draft(self):self.go();self.cfg[m.CLOUD_KEY]={'approval':deepcopy(self.approval)};self.assertEqual(self.go()['reason'],'r91_envelope_fields');self.assertFalse(r.local_claim())
if __name__=='__main__':unittest.main(verbosity=2)
