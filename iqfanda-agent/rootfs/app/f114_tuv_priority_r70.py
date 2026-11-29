"""00015 common AKU/TUV coordinator. Pure decisions and journaled transitions.
One group per transition, readback before another group can start. Independent
physical interlock and equipment approval are mandatory; HA is not a safety PLC.
No production defaults, no Internet/cloud I/O, no release authorization here.
"""
from dataclasses import dataclass
from copy import deepcopy
from datetime import datetime, timezone
import math, re
from f114_aku_settings import IDENTITY
from f114_tuv_decision_r69 import AKU, TUV, group_state
from f114_aku_pair_executor_r64 import Stop, check, num, timestamp
from f114_aku_local_r63 import age

PAIR=AKU+TUV
@dataclass(frozen=True)
class Plan:
    action: str
    group: tuple=()
    on: bool|None=None
    aku: bool|None=None
    tuv: bool|None=None
    fault: bool=False

def latched_demand(measured, target, start, previous):
    """Logical demand is NOT the relay state during a priority interruption."""
    if not all(type(v) in (int,float) and math.isfinite(v) for v in (measured,target,start)) or start>=target:return None
    if measured>=target:return False
    if measured<=start:return True
    return previous if type(previous) is bool else None

def plan(identity, aku, tuv, pairs):
    if identity!=IDENTITY:return Plan('foreign_installation')
    if type(pairs) is not dict or set(pairs)!=set(PAIR):return Plan('unknown_readback',fault=True)
    a=group_state({e:pairs[e] for e in AKU},AKU); b=group_state({e:pairs[e] for e in TUV},TUV)
    if a is None or b is None:return Plan('mixed_or_unknown_readback',fault=True)
    if a and b:return Plan('both_groups_on_fault',fault=True)
    def p(reason,g=(),w=None,fault=False):return Plan(reason,g,w,aku,tuv,fault)
    # An unknown demand never grants a new ON. A verified active group can be
    # requested OFF through the same commissioned protective cycle limits.
    if type(tuv) is not bool:
        return p('tuv_unknown_stop_active',AKU if a else TUV,False) if a or b else p('tuv_unknown_hold')
    if tuv:
        if a:return p('tuv_priority_stop_aku',AKU,False)
        if b:return p('tuv_priority_heating')
        return p('tuv_priority_start',TUV,True)
    if b:return p('tuv_satisfied_stop_tuv',TUV,False)
    if type(aku) is not bool:
        return p('aku_unknown_stop_active',AKU,False) if a else p('aku_unknown_hold')
    if a!=aku:return p('aku_resume_or_start' if aku else 'aku_target_reached',AKU,aku)
    return p('aku_heating' if a else 'both_satisfied')


def commission(raw):
    fields={'identity','commission_id','parallel_confirmed','physical_interlock_verified','exclusive_owner_verified','equipment_limits_verified','fault_recovery_verified','independent_safety_verified','registry_verified','aku_min_c','aku_max_c','tuv_min_c','tuv_max_c','sensor_max_age_s','min_on_s','min_off_s'}
    check(type(raw) is dict and set(raw)==fields and raw['identity']==IDENTITY,'commission_identity_or_fields')
    check(type(raw['commission_id']) is str and re.fullmatch(r'[0-9a-f]{32}',raw['commission_id']),'commission_id')
    check(all(raw[k] is True for k in fields if k.endswith('_verified') or k=='parallel_confirmed'),'commission_approval_missing')
    for lo,hi,maximum in [('aku_min_c','aku_max_c',50),('tuv_min_c','tuv_max_c',90)]:
        check(num(raw[lo],5,maximum) and num(raw[hi],raw[lo],maximum),'equipment_limits')
    check(num(raw['sensor_max_age_s'],1,3600) and num(raw['min_on_s'],1,86400) and num(raw['min_off_s'],1,86400),'equipment_timing')
    return deepcopy(raw)

def read_pairs(read):
    p=read(); check(type(p) is dict and set(p)==set(PAIR) and all(type(x) is bool for x in p.values()),'relay_state_unknown')
    return dict(p)

def stable(p):return p[AKU[0]]==p[AKU[1]] and p[TUV[0]]==p[TUV[1]] and not(p[AKU[0]] and p[TUV[0]])

def journal_valid(j,c,now):
    check(type(j) is dict and j.get('identity')==IDENTITY and j.get('commission_id')==c['commission_id'],'journal_identity')
    check(j.get('phase')=='confirmed' and j.get('locked') is False,'journal_locked_or_inflight')
    pairs=read_pairs(lambda:j.get('pairs'));check(stable(pairs),'journal_pair_fault')
    for k in ('aku_demand','tuv_demand'):check(type(j.get(k)) is bool,'journal_demand_missing')
    return pairs,age(j.get('last_transition_utc'),now)

def seed(c,pairs,now):
    c=commission(c);pairs=read_pairs(lambda:pairs);check(stable(pairs),'initial_pair_fault')
    return {'identity':deepcopy(IDENTITY),'commission_id':c['commission_id'],'phase':'confirmed','locked':False,'pairs':pairs,'aku_demand':pairs[AKU[0]],'tuv_demand':pairs[TUV[0]],'last_transition_utc':timestamp(now),'updated_utc':timestamp(now)}

@dataclass(frozen=True)
class Observation:
    plan: Plan
    pairs: dict
    revision: str
    updated_utc: str

@dataclass(frozen=True)
class IO:
    observe: object  # obtains fresh config and actual HA state, uses given prior logical latch
    read: object
    write: object   # exact guarded single group request
    persist: object # atomic fsync local journal
    read_owner: object
    now: object
    wait: object


def execute(identity, raw_commission, journal, io, *, enabled=False, mode_delay_zero=False):
    if identity!=IDENTITY:return {'status':'foreign','writes':0}
    if enabled is not True:return {'status':'release_disabled','writes':0}
    intent=False; writes=0; record=None; p=None
    def result(status,reason):return {'status':status,'reason':reason,'writes':writes,'action':p.action if p else None,'physical_control_active':status in ('confirmed','confirmed_noop')}
    try:
        c=commission(raw_commission); now=io.now(); before,elapsed=journal_valid(journal,c,now)
        check(commission(io.read_owner())==c,'owner_changed')
        obs=io.observe(journal,c);p=obs.plan
        check(type(obs) is Observation and age(obs.updated_utc,io.now())<=30 and type(obs.revision) is str and re.fullmatch(r'[0-9a-f]{64}',obs.revision),'observation_invalid')
        actual=read_pairs(io.read)
        if p.fault or not stable(actual) or actual!=before or obs.pairs!=before:
            io.persist({**journal,'phase':'locked','locked':True,'reason':'unexpected_or_mixed_feedback','updated_utc':timestamp(io.now())})
            return result('locked','unexpected_or_mixed_feedback')
        check(p==plan(IDENTITY,p.aku,p.tuv,actual),'plan_inconsistent')
        # Persist both logical demands even while waiting or TUV owns the source.
        # Unknown sample retains prior latch for later fresh recovery, not ON permission.
        record={**journal,'aku_demand':p.aku if type(p.aku) is bool else journal['aku_demand'],'tuv_demand':p.tuv if type(p.tuv) is bool else journal['tuv_demand'],'updated_utc':timestamp(io.now()),'revision':obs.revision}
        if not p.group:
            io.persist(record)
            return result('hold' if p.action.endswith('_hold') else 'confirmed_noop',p.action)
        check(p.group in (AKU,TUV) and type(p.on) is bool,'group_scope')
        # R94 only changes the additional mode-request delay for the exact
        # existing R92R1 owner. No hardware limit, readback or journal gate removed.
        check(type(mode_delay_zero) is bool,'r94_delay_flag')
        if mode_delay_zero:
            check(c['commission_id']=='ac00678fc22a46dd8b5e86df83214cc6' and c['min_on_s']==36000 and c['min_off_s']==18000 and c['independent_safety_verified'] is True,'r94_delay_scope')
        if elapsed<(0 if mode_delay_zero else c['min_on_s' if any(before.values()) else 'min_off_s']):
            io.persist(record);return result('hold','equipment_minimum_cycle')
        expected={**before,**dict.fromkeys(p.group,p.on)};check(stable(expected),'interlock_plan_violation')
        def reauthorize():
            check(commission(io.read_owner())==c,'owner_changed')
            again=io.observe(record,c)
            check(again.plan==p and again.pairs==before and again.revision==obs.revision and age(again.updated_utc,io.now())<=30,'demand_or_config_changed')
            check(read_pairs(io.read)==before,'readback_changed')
        reauthorize()
        pending={**record,'phase':'transition','locked':True,'pending_group':list(p.group),'desired_on':p.on,'expected_before':before,'updated_utc':timestamp(io.now())}
        io.persist(pending);intent=True;record=pending
        reauthorize()  # check after durable intent, immediately before transport
        writes=1;io.write(p.group,p.on)
        other=TUV if p.group==AKU else AKU
        for i in range(12):
            actual=read_pairs(io.read)
            check(all(actual[e]==before[e] for e in other),'opposite_group_changed')
            if actual==expected:
                check(read_pairs(io.read)==actual,'final_readback_changed')
                # Preserve logical demand across stop -> later start, including restart.
                clean={k:v for k,v in record.items() if k not in ('pending_group','desired_on','expected_before')}
                io.persist({**clean,'phase':'confirmed','locked':False,'pairs':actual,'last_transition_utc':timestamp(io.now()),'updated_utc':timestamp(io.now())})
                return {**result('confirmed','both_contacts_confirmed'),'actual_pairs':actual}
            if i<11:io.wait(.5) # observation polling only, no lead/lag
        raise Stop('pair_readback_timeout')
    except Exception as e:
        reason=str(e) if isinstance(e,(Stop,ValueError)) else type(e).__name__
        if intent:
            try:io.persist({**record,'phase':'locked','locked':True,'reason':reason,'updated_utc':timestamp(io.now())})
            except Exception:pass
            return result('locked',reason)
        return result('hold',reason)
