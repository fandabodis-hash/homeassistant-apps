"""No hardware or network access; reuse the exact R70 simulation."""
import unittest, json
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
import f114_joint_release_r72 as m
import f114_tuv_local_r70 as r
from f114_aku_settings import IDENTITY
import test_f114_tuv_priority_r70 as fixtures

class Cases(unittest.TestCase):
    def setUp(self):
        fixtures.Cases.setUp(self)
        del self.fail  # fixture uses a bool named fail; keep unittest.fail callable
        self.enter(patch.object(r.legacy,"cycle",return_value={"status":"shadow"}))
        p=Path(self.dir.name)
        for name,val in [('REQUEST_PATH',p/'request.json'),('RECEIPT_PATH',p/'receipt.json'),('USED_REQUEST_PATH',p/'used.json'),('installed_version',lambda:m.VERSION)]:self.enter(patch.object(m,name,val))
        self.enter(patch.object(r,"COMMISSION_RECEIPT_PATH",p/"receipt.json"))
    # Use fixture helpers without inheriting or rerunning its test cases.
    enter=fixtures.Cases.enter; load_json=staticmethod(fixtures.Cases.load_json); pair=fixtures.Cases.pair; temp=fixtures.Cases.temp; advance=fixtures.Cases.advance; seed=fixtures.Cases.seed; journal=fixtures.Cases.journal
    def raw(self,*,path,method='GET',payload=None):
        if method=='GET':return self.h.get_entity_state(path.rsplit('/',1)[-1])
        es=payload['entity_id'];es=[es] if isinstance(es,str) else es
        wanted=path.endswith('/turn_on');self.events.append((tuple(es),wanted))
        if tuple(es) in (r.AKU,r.TUV):
            self.assertEqual(self.load_json(r.JOURNAL_PATH)['phase'],'transition')
            if wanted:self.assertTrue(all(self.h.entities[e]['state']=='off' for e in (r.TUV if tuple(es)==r.AKU else r.AKU)))
        for e in es:self.h.entities[e]['state']='on' if wanted else 'off'
        return []
    def go(self):return m.tick(IDENTITY,self.cloud,self.h)
    def request(self,**kw):
        o=dict(identity=deepcopy(IDENTITY),agent_version=m.VERSION,approved_by='Installer fixture',approved_utc=self.t.isoformat(),physical_evidence_reference='Fixture only, no physical evidence',approval=deepcopy(self.approval));o.update(kw)
        m.REQUEST_PATH.write_text(json.dumps(o),encoding='utf-8')
    def arm(self):
        self.go();self.request();self.assertEqual(self.go()['status'],'commissioned');self.assertFalse(self.events);self.assertTrue(m.receipt_ok())
    def test_no_request_shadow(self):self.assertEqual(self.go()['status'],'shadow');self.assertFalse(self.events);self.assertFalse(r.local_claim())
    def test_first_cycle_never_commissions(self):self.request();self.go();self.assertFalse(r.local_claim());self.assertFalse(self.events)
    def test_explicit_commission_no_write(self):self.arm()
    def test_prior_claim_without_receipt(self):self.seed();self.assertIn('receipt',self.go()['reason']);self.assertFalse(self.events)
    def test_wrong_version(self):
        with patch.object(m,'installed_version',lambda:'0.1.184'):self.assertEqual(self.go()['reason'],'installed_version_mismatch')
        self.assertFalse(self.events)
    def test_foreign(self):self.assertIsNone(m.tick({},self.cloud,self.h));self.assertFalse(self.events)
    def test_no_evidence(self):self.go();self.request(physical_evidence_reference='');self.assertEqual(self.go()['reason'],'request_evidence_missing');self.assertFalse(r.local_claim())
    def test_no_physical_approval(self):
        self.go();a=deepcopy(self.approval);a['physical_interlock_verified']=False;self.request(approval=a);self.assertEqual(self.go()['reason'],'commission_approval_missing');self.assertFalse(r.local_claim())
    def test_expired(self):self.go();self.request(approved_utc=(self.t-timedelta(days=2)).isoformat());self.assertEqual(self.go()['reason'],'request_expired');self.assertFalse(r.local_claim())
    def test_wrong_request_version(self):self.go();self.request(agent_version='0.1.184');self.assertEqual(self.go()['reason'],'request_identity_or_version');self.assertFalse(r.local_claim())
    def test_receipt_loss_holds(self):self.arm();m.RECEIPT_PATH.unlink();self.assertIn('receipt',self.go()['reason']);self.assertFalse(self.events)
    def test_owner_changed_holds(self):
        self.arm();a=r.load(r.OWNER_PATH);a['min_off_s']+=1;r.legacy.durable(r.OWNER_PATH,a);self.assertIn('receipt',self.go()['reason']);self.assertFalse(self.events)
    def test_armed_priority_start_after_min_off(self):
        self.arm();self.assertEqual(self.go()['reason'],'equipment_minimum_cycle');self.advance();self.assertEqual(self.go()['action'],'tuv_priority_start');self.assertEqual(self.events,[(r.TUV,True)])
        self.assertFalse(r.RELEASE_ARM_ENABLED)
    def test_no_recommission_after_restart(self):self.arm();self.advance();self.go();self.assertEqual(len(self.events),1);self.assertTrue(m.receipt_ok())
    def test_full_live_priority_cycle(self):
        self.pair(a=True);self.temp(a=48,b=44);self.arm();self.advance();self.assertEqual(self.go()['action'],'tuv_priority_stop_aku');self.advance();self.temp(b=48);self.assertEqual(self.go()['action'],'tuv_priority_start');self.advance();self.temp(b=50);self.assertEqual(self.go()['action'],'tuv_satisfied_stop_tuv');self.advance();self.assertEqual(self.go()['action'],'aku_resume_or_start');self.assertEqual(self.events,[(r.AKU,False),(r.TUV,True),(r.TUV,False),(r.AKU,True)])
    def test_consumed_request_no_replay_after_files_lost(self):
        self.arm();self.assertFalse(m.REQUEST_PATH.exists());self.assertTrue(m.USED_REQUEST_PATH.exists());r.OWNER_PATH.unlink();r.JOURNAL_PATH.unlink();m.RECEIPT_PATH.unlink();self.assertIn('receipt',self.go()['reason']);self.assertFalse(self.events)
    def test_legacy_writer_refused(self):
        with patch.object(r.legacy,'RELEASE_ARM_ENABLED',True):self.assertEqual(self.go()['reason'],'legacy_writer_enabled')
        self.assertFalse(self.events)

if __name__=='__main__':unittest.main(verbosity=2)
