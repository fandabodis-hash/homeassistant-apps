"""Simulated HA only. No production I/O; original receipt and journal retained."""
import unittest,hashlib,hmac
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch
import f114_joint_release_r72 as m
import f114_tuv_local_r70 as r
import f114_joint_timing_r94 as c
import test_f114_joint_cloud_r91 as old
class Timing(unittest.TestCase):
    def setUp(self):
        old.CloudTests.setUp(self)
        self.approval.update(commission_id=c.COMMISSION,min_on_s=36000,min_off_s=18000,sensor_max_age_s=3600,tuv_min_c=5)
        self.pair(a=True);self.temp(a=42.1,b=41.3)
        old.CloudTests.arm(self)
        # Model the actual already-commissioned 186 installation.
        receipt=r.load(m.RECEIPT_PATH);receipt['agent_version']='0.1.186';r.legacy.durable(m.RECEIPT_PATH,receipt)
        self.owner=r.load(r.OWNER_PATH);self.receipt=r.load(m.RECEIPT_PATH);self.journal0=r.load(r.JOURNAL_PATH)
    enter=old.CloudTests.enter;load_json=staticmethod(old.CloudTests.load_json);pair=old.CloudTests.pair;temp=old.CloudTests.temp;advance=old.CloudTests.advance;seed=old.CloudTests.seed;journal=old.CloudTests.journal;raw=old.CloudTests.raw;signed=old.CloudTests.signed;go=old.CloudTests.go
    def correction(self,**kw):
        self.cloud['config_version']=37
        b={'identity':deepcopy(c.IDENTITY),'agent_version':c.VERSION,'commission_id':c.COMMISSION,'owner_sha256':c.digest(self.owner),'old':deepcopy(c.OLD),'new':deepcopy(c.NEW),'scope':c.SCOPE,'config_version':37,'configuration_sha256':c.digest({k:v for k,v in self.cfg.items() if k!=c.KEY}),'approved_utc':self.t.isoformat(),'correction_id':'c'*32};b.update(kw)
        self.cfg[c.KEY]={'body':b,'signature':hmac.new(self.identity['device_token'].encode(),c.DOMAIN+c.canonical(b),hashlib.sha256).hexdigest()}
    def accepted(self):
        self.correction();self.assertEqual(self.go()['status'],'timing_corrected');self.assertFalse(self.events);self.assertTrue(c.path().is_file());self.assertEqual(r.load(r.OWNER_PATH),self.owner);self.assertEqual(r.load(m.RECEIPT_PATH),self.receipt);self.assertEqual(r.load(r.JOURNAL_PATH),self.journal0)
    def test_no_correction_keeps_old_limits(self):self.assertEqual(self.go()['reason'],'equipment_minimum_cycle');self.assertFalse(self.events)
    def test_full_cycle_no_extra_delay(self):
        self.accepted();self.advance(15);self.assertEqual(self.go()['action'],'tuv_priority_stop_aku');self.advance(15);self.assertEqual(self.go()['action'],'tuv_priority_start');self.temp(b=50);self.advance(15);self.assertEqual(self.go()['action'],'tuv_satisfied_stop_tuv');self.advance(15);self.assertEqual(self.go()['action'],'aku_resume_or_start');self.assertEqual(self.events,[(r.AKU,False),(r.TUV,True),(r.TUV,False),(r.AKU,True)])
    def test_restart_offline_cached_settings(self):
        self.accepted();del self.cfg[c.KEY];self.advance(15);x=self.go();self.assertEqual(x['action'],'tuv_priority_stop_aku');self.assertEqual(x['effective_min_on_s'],0);self.assertEqual(x['effective_min_off_s'],0)
    def test_wrong_signature(self):self.correction();self.cfg[c.KEY]['signature']='0'*64;self.assertEqual(self.go()['reason'],'r94_signature_invalid');self.assertFalse(self.events)
    def test_wrong_owner(self):self.correction(owner_sha256='0'*64);self.assertEqual(self.go()['reason'],'r94_owner_mismatch');self.assertFalse(self.events)
    def test_wrong_new_value(self):self.correction(new={'min_on_s':1,'min_off_s':0});self.assertEqual(self.go()['reason'],'r94_timing_scope');self.assertFalse(self.events)
    def test_expired(self):self.correction(approved_utc=(self.t-timedelta(seconds=1801)).isoformat());self.assertEqual(self.go()['reason'],'r94_approval_expired');self.assertFalse(self.events)
    def test_changed_config(self):self.correction();self.cfg['other']=True;self.assertEqual(self.go()['reason'],'r94_config_changed');self.assertFalse(self.events)
    def test_mixed_contacts_no_accept(self):self.correction();self.h.entities[r.AKU[0]]['state']='off';self.assertNotEqual(self.go()['status'],'timing_corrected');self.assertFalse(c.path().exists());self.assertFalse(self.events)
    def test_locked_journal_no_accept(self):self.correction();j=self.journal();j['locked']=True;r.legacy.durable(r.JOURNAL_PATH,j);self.assertNotEqual(self.go()['status'],'timing_corrected');self.assertFalse(c.path().exists());self.assertFalse(self.events)
    def test_missing_receipt_no_accept(self):self.correction();m.RECEIPT_PATH.unlink();self.assertIn('receipt',self.go()['reason']);self.assertFalse(self.events)
    def test_corrupt_record_no_write(self):self.accepted();c.path().write_text('bad');self.assertEqual(self.go()['status'],'hold');self.assertFalse(self.events)
    def test_foreign_identity(self):self.correction();self.assertIsNone(m.tick({'device_uuid':'foreign'},self.cloud,self.h));self.assertFalse(self.events)
    def test_prior_186_receipt_kept(self):self.assertTrue(m.receipt_ok());self.accepted();self.assertTrue(m.receipt_ok())
if __name__=='__main__':unittest.main(verbosity=2)
