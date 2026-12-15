"""Simulation only. Never access a real device, /config, network or HA."""
import sys, types, unittest
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import f114_startup_r198 as m
import f114_power_recovery_r197 as old

NOW = datetime(2026, 12, 5, 14, 5, tzinfo=timezone.utc)
START = datetime(2026, 12, 5, 12, 18, 53, tzinfo=timezone.utc)
BOOT = '11111111-2222-3333-4444-555555555555'
PREV = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
I = dict(m.IDENTITY, device_token='simulation-only')
O = {'commission_id': 'f'*32, 'phase': 'armed', 'identity': deepcopy(m.IDENTITY)}
C = {'commission_id': old.JOINT_COMMISSION, 'sensor_max_age_s': 3600}
# Alternate F114 site identity — heal must be owner-relative, not hard-coded 00015.
OTHER = {'serial_number': 'F800711-TNG-00999', 'device_uuid': 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee',
         'site_id': '11111111-2222-3333-4444-555555555555', 'module_id': '99999999-aaaa-bbbb-cccc-dddddddddddd'}
O_OTHER = {'commission_id': 'a'*32, 'phase': 'armed', 'identity': deepcopy(OTHER)}

def top(on=True, stamp=START-timedelta(seconds=60)):
    return dict(identity=deepcopy(m.IDENTITY), commission_id=O['commission_id'], phase='armed',
                status='active', owns_relay=True, locked=False, physical_control_active=True,
                readback_verified=True, relay_on=on, updated_utc=stamp.isoformat())

def pairs(aku=False, tuv=False):
    return {**dict.fromkeys(m.PAIR[:2], aku), **dict.fromkeys(m.PAIR[2:], tuv)}

def joint(aku=True, tuv=False, stamp=START-timedelta(seconds=60)):
    return dict(identity=deepcopy(m.IDENTITY), commission_id=C['commission_id'], phase='confirmed',
                locked=False, pairs=pairs(aku,tuv), aku_demand=True, tuv_demand=False,
                last_transition_utc=stamp.isoformat(), updated_utc=stamp.isoformat())

def incident():
    return dict(joint(stamp=START+timedelta(seconds=30)), phase='locked', locked=True,
                reason='unexpected_or_mixed_feedback')

class FakeHA:
    def __init__(self):
        self.calls = []
        self.states = {**pairs(), m.PUMP: True}
        self.endpoints = dict(zip((*m.PAIR, m.PUMP), (1, 1, 1, 2, 1)))
        self.missing = set()
        self.raw = {}
    def get_entity_registry_entries(self):
        return [{'entity_id': e, 'device_id': m.PINS[e][0], 'platform':'zha',
                 'unique_id': m.PINS[e][1]+'-'+str(ep)+'-6', 'disabled_by':None}
                for e,ep in self.endpoints.items()]
    def get_zha_devices(self):
        out = {}
        for e,ep in self.endpoints.items():
            rid,ieee,model = m.PINS[e]
            d = out.setdefault(ieee, {'device_reg_id':rid, 'ieee':ieee,'model':model,
                      'manufacturer':'SONOFF','available':e not in self.missing,
                      'signature':{'endpoints':{}}})
            d['signature']['endpoints'][str(ep)]={'input_clusters':['0x0006']}
        return list(out.values())
    def get_entity_state(self, e):
        # Deliberately outdated cache timestamp; unchanged ON/OFF is still valid
        # only when a direct attribute read returns an agreeing value.
        return {'entity_id':e,'state':'on' if self.states[e] else 'off',
                'last_updated':(NOW-timedelta(days=5)).isoformat()}
    def home_assistant_websocket_request(self, *, command_type, payload):
        assert m.allowed_read(command_type,payload)
        self.calls.append((command_type,dict(payload)))
        e = next(e for e,ep in self.endpoints.items()
                 if (m.PINS[e][1],ep)==(payload['ieee'],payload['endpoint_id']))
        if e in self.missing: raise OSError('simulated unavailable')
        return self.raw.get(e,'Bool.true' if self.states[e] else 'Bool.false')

class DirectRead(unittest.TestCase):
    def test_exact_read_only(self):
        p={'ieee':m.PINS[m.PUMP][1],'endpoint_id':1,'cluster_id':6,'cluster_type':'in','attribute':0}
        self.assertTrue(m.allowed_read(m.READ_COMMAND,p))
        for q in (dict(p,attribute=1),dict(p,cluster_id=8),dict(p,endpoint_id=True),dict(p,type='call_service'),dict(p,ieee='foreign'),dict(p,cluster_type='out')):
            self.assertFalse(m.allowed_read(m.READ_COMMAND,q))
        for cmd in ('call_service','zha/devices/clusters/attributes/set','zha/devices/clusters/commands/issue'):
            self.assertFalse(m.allowed_read(cmd,p))
        with patch.object(m,'installed',lambda:m.VERSION):
            self.assertTrue(m.allow_transport(m.READ_COMMAND,p,I))
            self.assertFalse(m.allow_transport(m.READ_COMMAND,p,dict(I,site_id='foreign')))
    def test_unchanged_old_timestamp(self):
        ha=FakeHA();self.assertEqual(m.fresh_read(ha,(m.PUMP,)),{m.PUMP:True})
        self.assertEqual(len(ha.calls),1)
    def test_duo_distinct_channels(self):
        ha=FakeHA();self.assertEqual(m.fresh_read(ha,m.PAIR),pairs())
        self.assertEqual(len(ha.calls),4)
        dual=[p['endpoint_id'] for _,p in ha.calls if p['ieee']==m.PINS[m.PAIR[1]][1]]
        self.assertEqual(len(set(dual)),2)
    def test_duplicate_duo(self):
        ha=FakeHA();ha.endpoints[m.PAIR[3]]=1
        with self.assertRaises(m.Hold):m.fresh_read(ha,m.PAIR)
        self.assertEqual(ha.calls,[])
    def test_cache_disagrees(self):
        ha=FakeHA();ha.raw[m.PUMP]='0'
        with self.assertRaisesRegex(m.Hold,'feedback_disagree'):m.fresh_read(ha,(m.PUMP,))
    def test_unknown_reply(self):
        ha=FakeHA();ha.raw[m.PUMP]='None'
        with self.assertRaises(m.Hold):m.fresh_read(ha,(m.PUMP,))
    def test_wrong_unique_id(self):
        ha=FakeHA();original=ha.get_entity_registry_entries
        def get():
            rows=original();rows[-1]['unique_id']+='-config';return rows
        ha.get_entity_registry_entries=get
        with self.assertRaises(m.Hold):m.fresh_read(ha,(m.PUMP,))
        self.assertEqual(ha.calls,[])
    def test_both_groups_on(self):
        ha=FakeHA();ha.states.update(pairs(True,True))
        with self.assertRaisesRegex(m.Hold,'mixed_or_both'):m.fresh_read(ha,m.PAIR)
    def test_mixed_group(self):
        ha=FakeHA();ha.states[m.PAIR[0]]=True
        with self.assertRaises(m.Hold):m.fresh_read(ha,m.PAIR)

class Plans(unittest.TestCase):
    def test_current_incident_automatically_reconciles(self):
        out=m.plan('joint',incident(),C,pairs(),NOW,START,False)
        self.assertTrue(old.joint_healthy(out,C));self.assertFalse(any(out['pairs'].values()))
        self.assertTrue(out['aku_demand']);self.assertEqual(out['last_transition_utc'],NOW.isoformat())
    def test_incident_not_unexpected_on(self):
        with self.assertRaises(m.Hold):m.plan('joint',incident(),C,pairs(True),NOW,START,False)
    def test_incident_not_pending(self):
        with self.assertRaises(m.Hold):m.plan('joint',dict(incident(),pending_group=list(m.PAIR[:2])),C,pairs(),NOW,START,False)
    def test_ordinary_fault_remains_locked(self):
        with self.assertRaises(m.Hold):m.plan('joint',dict(incident(),reason='pair_readback_timeout'),C,pairs(),NOW,START,True)
    def test_top_boot_lost_on(self):
        out=m.plan('top',top(),O,{m.PUMP:False},NOW,START,True)
        self.assertEqual(out['status'],'recovered_pending_cycle');self.assertFalse(out['physical_control_active'])
        self.assertFalse(out['relay_on']);self.assertFalse(out['locked'])
    def test_null_relay_on_autoheal(self):
        j=top();j.update(relay_on=None,status='hold',physical_control_active=False,
                         reason='zigbee_device_not_available',readback_verified=False)
        out=m.plan('top',j,O,{m.PUMP:False},NOW,START,False)
        self.assertIs(out['relay_on'],False);self.assertEqual(out['status'],'armed_checking')
        self.assertEqual(out['reason'],'r198_null_relay_on_autoheal');self.assertFalse(out['locked'])
        self.assertTrue(m.original_top_claim(out,O))
    def test_null_relay_on_autoheal_any_f114_owner(self):
        # Identity-agnostic: any commissioned F114 owner, not hard-gated to 00015.
        j=dict(identity=deepcopy(OTHER),commission_id=O_OTHER['commission_id'],phase='armed',
               status='hold',owns_relay=True,locked=False,physical_control_active=False,
               readback_verified=False,relay_on=None,updated_utc=NOW.isoformat(),
               reason='zigbee_device_not_available')
        out=m.plan('top',j,O_OTHER,{m.PUMP:False},NOW,START,False)
        self.assertIs(out['relay_on'],False);self.assertEqual(out['reason'],'r198_null_relay_on_autoheal')
        self.assertEqual(out['identity'],OTHER);self.assertTrue(m.original_top_claim(out,O_OTHER))
    def test_null_relay_on_foreign_owner_not_healed(self):
        j=top();j.update(relay_on=None,status='hold')
        with self.assertRaises(m.Hold):m.plan('top',j,O_OTHER,{m.PUMP:False},NOW,START,False)
    def test_null_relay_on_locked_not_healed(self):
        j=top();j.update(relay_on=None,status='hold',locked=True)
        with self.assertRaises(m.Hold):m.plan('top',j,O,{m.PUMP:False},NOW,START,False)
    def test_top_off_unexpected_on(self):
        with self.assertRaises(m.Hold):m.plan('top',top(False),O,{m.PUMP:True},NOW,START,True)
    def test_same_boot_off_not_reset(self):
        with self.assertRaises(m.Hold):m.plan('top',top(stamp=START+timedelta(minutes=1)),O,{m.PUMP:False},NOW,START,True)
    def test_joint_boot_lost_on(self):
        out=m.plan('joint',joint(),C,pairs(),NOW,START,True);self.assertTrue(old.joint_healthy(out,C))
    def test_same_boot_joint_not_reset(self):
        with self.assertRaises(m.Hold):m.plan('joint',joint(stamp=NOW),C,pairs(),NOW,START,True)
    def test_interrupted_prior_boot_not_replayed(self):
        j=joint();j.update(phase='transition',locked=True,pending_group=list(m.PAIR[:2]),desired_on=False,expected_before=j['pairs'])
        out=m.plan('joint',j,C,pairs(),NOW,START,True)
        self.assertTrue(old.joint_healthy(out,C));self.assertNotIn('pending_group',out)
    def test_interrupted_same_boot_held(self):
        j=joint(stamp=NOW);j.update(phase='transition',locked=True,pending_group=list(m.PAIR[:2]),desired_on=False,expected_before=j['pairs'])
        with self.assertRaises(m.Hold):m.plan('joint',j,C,pairs(),NOW,START,True)
    def test_wrong_owner(self):
        with self.assertRaises(m.Hold):m.plan('joint',joint(),dict(C,commission_id='other'),pairs(),NOW,START,True)

class Integration(unittest.TestCase):
    def setUp(self):
        self.disk={};self.tm=0;self.acts=[];self.ha=FakeHA();self.cloud={'config_version':44};self.boot=BOOT
        self.top=types.SimpleNamespace(STATE_PATH=Path('top'),load_json=self.read,
                                       get_local_status=lambda _:self.read(Path('top')),
                                       matches=lambda i: True)
        self.r=types.SimpleNamespace(JOURNAL_PATH=Path('joint'),load=self.read,
                   legacy=types.SimpleNamespace(durable=self.write),shared_lock=self.lock,
                   get_local_status=lambda _:{'physical_control_active':True,'status':'confirmed_noop','updated_utc':NOW.isoformat()})
        self.release=types.SimpleNamespace()
        self.disk.update({Path('top'):top(stamp=START+timedelta(hours=1)),Path('joint'):incident()})
        self.dc=types.SimpleNamespace(load_cached_cloud_config=lambda:self.cloud,load_device_identity=lambda:I)
        patches=[patch.object(m,'installed',lambda:m.VERSION),patch.object(old,'utc',lambda:NOW),
                 patch.object(old,'boot_info',lambda n:(self.boot,START)),patch.object(old,'read_private',lambda p:deepcopy(self.disk.get(p))),
                 patch.object(m,'adapters',lambda scope,*a:(O,Path('top')) if scope=='top' else (C,Path('joint'))),
                 patch.object(m,'check_local',lambda *a:None),patch.object(m,'SAMPLES',{k:old.Recovery() for k in m.SCOPES}),
                 patch.object(m.time,'monotonic',lambda:self.tm),patch.dict(sys.modules,{'device_config':self.dc,
                     'f114_heating_circuit_local':self.top,'f114_tuv_local_r70':self.r,'f114_joint_release_r72':self.release})]
        for p in patches:p.start();self.addCleanup(p.stop)
    @contextmanager
    def lock(self):yield
    def read(self,p):return deepcopy(self.disk.get(p,{}))
    def write(self,p,v):self.disk[p]=deepcopy(v)
    def original(self,scope):
        def go(*a):
            self.acts.append(scope)
            if scope=='top':self.disk[Path('top')]=top(stamp=NOW)
        return go
    def run_scope(self,scope):return m.run_cycle(scope,self.original(scope),I,self.cloud,self.ha)
    def test_joint_unavailable_top_independent(self):
        self.ha.missing.add(m.PAIR[0])
        self.run_scope('joint');self.run_scope('top');self.assertEqual(self.acts,[])
        self.tm=15;self.run_scope('joint');self.run_scope('top')
        self.assertEqual(self.acts,['top']);self.assertTrue(self.disk[m.STATUSES['top']]['physical_control_resumed'])
        self.assertFalse(self.disk[m.STATUSES['joint']]['physical_control_resumed'])
    def test_two_reads_before_any_actuation(self):
        self.run_scope('joint');self.assertEqual(self.acts,[]);self.assertTrue(self.disk[Path('joint')]['locked'])
        self.tm=15;self.run_scope('joint');self.assertEqual(self.acts,['joint'])
        self.assertTrue(old.joint_healthy(self.disk[Path('joint')],C));self.assertEqual(self.disk[m.LEDGERS['joint']]['phase'],'ready')
        self.assertIn(m.BACKUPS['joint'],self.disk)
    def test_configuration_change_resets_diagnostic(self):
        self.run_scope('joint');self.tm=15;self.cloud['config_version']=45;self.run_scope('joint')
        self.assertEqual(self.acts,[]);self.assertTrue(self.disk[Path('joint')]['locked'])
        self.tm=30;self.run_scope('joint');self.assertEqual(self.acts,['joint'])
    def test_crash_after_durable_intent_resumes(self):
        self.run_scope('joint');self.tm=15;write=self.r.legacy.durable
        def fail(p,v):
            if p==Path('joint'):raise OSError('simulated crash')
            write(p,v)
        self.r.legacy.durable=fail;self.run_scope('joint');self.assertEqual(self.acts,[])
        self.assertEqual(self.disk[m.LEDGERS['joint']]['phase'],'intent')
        self.r.legacy.durable=write;self.tm=30;self.run_scope('joint');self.tm=45;self.run_scope('joint')
        self.assertEqual(self.acts,['joint']);self.assertTrue(old.joint_healthy(self.disk[Path('joint')],C))
    def test_future_boot_top_only_recovery(self):
        self.disk[Path('top')]=top();self.disk[m.LEDGERS['top']]=m.ready('top',PREV,O)
        self.ha.states[m.PUMP]=False;self.ha.missing.add(m.PAIR[0])
        self.run_scope('joint');self.run_scope('top');self.tm=15;self.run_scope('top')
        self.assertEqual(self.acts,['top']);self.assertEqual(self.disk[m.LEDGERS['top']]['boot_id'],BOOT)
    def test_unknown_legacy_intent_never_discarded(self):
        self.disk[old.LEDGER]=dict(old.ready(BOOT,O,C,[]),phase='intent')
        self.run_scope('top');self.assertEqual(self.acts,[]);self.assertIn('legacy_r197_intent',self.disk[m.STATUSES['top']]['reason'])

if __name__=='__main__':unittest.main(verbosity=2)
