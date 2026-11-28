"""00015 AKU transition executor candidate. NOT wired to HA/startup.

The integration must supply an exclusive shared output lock, independently
verified commissioning, live reauthorization, and a durable local journal.
Neither an R58 client draft nor an R63 observation can grant permission.
All errors after the journal intent are latched, with no blind rollback/replay.
No dependency on the VPS, cloud, weather API, or network in this module.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable
from copy import deepcopy
import math
import re
from f114_aku_local_r63 import HEAT, DHW, IDENTITY, SENSOR, age

@dataclass(frozen=True)
class Commission:
    identity: dict
    commission_id: str
    on_order: tuple
    off_order: tuple
    on_delay_s: float
    off_delay_s: float
    min_on_s: float
    min_off_s: float
    max_buffer_age_s: float
    min_target_c: float
    max_target_c: float
    registry_verified: bool = False
    exclusive_owner_verified: bool = False
    physical_interlock_verified: bool = False
    equipment_limits_verified: bool = False
    recovery_verified: bool = False

@dataclass(frozen=True)
class IO:
    # authorize must independently recheck local identity/registry, equipment
    # limits, current sensor, exclusive writer, TUV permission & planned step.
    # The caller MUST hold the same service-write lock for the entire execute.
    authorize: Callable
    read_pairs: Callable
    write: Callable
    persist: Callable
    wait: Callable
    now: Callable

class Stop(Exception): pass

def check(ok, why):
    if not ok: raise Stop(why)

def num(x, lo, hi):
    return type(x) in (int,float) and math.isfinite(x) and lo <= x <= hi

def valid_commission(c):
    check(isinstance(c,Commission) and c.identity==IDENTITY,'commission_identity')
    check(isinstance(c.commission_id,str) and re.fullmatch(r'[0-9a-f]{32}',c.commission_id),'commission_id')
    for x in (c.on_order,c.off_order):
        check(type(x) is tuple and len(x)==2 and set(x)==set(HEAT),'exact_heat_pair_order_required')
    for x in (c.on_delay_s,c.off_delay_s):check(num(x,0,300),'approved_step_delay_required')
    for x in (c.min_on_s,c.min_off_s):check(num(x,1,86400),'approved_min_cycle_required')
    check(num(c.max_buffer_age_s,1,3600),'approved_buffer_age_required')
    check(num(c.min_target_c,5,50) and num(c.max_target_c,c.min_target_c,50),'approved_equipment_range_required')
    check(all(x is True for x in (c.registry_verified,c.exclusive_owner_verified,c.physical_interlock_verified,c.equipment_limits_verified,c.recovery_verified)),'physical_commissioning_required')

def timestamp(now):
    check(isinstance(now,datetime) and now.tzinfo is not None,'local_clock_invalid')
    return now.astimezone(timezone.utc).isoformat()

def read(io):
    raw=io.read_pairs()
    check(isinstance(raw,dict) and set(raw)==set((*HEAT,*DHW)),'readback_identity')
    check(all(type(v) is bool for v in raw.values()),'readback_unknown')
    return raw

def validate_observation(s,c,now):
    check(isinstance(s,dict) and s.get('identity')==IDENTITY,'observation_identity')
    check(s.get('phase')=='shadow' and s.get('status')=='shadow' and s.get('shadow_ready') is True and s.get('readback_verified') is True and s.get('physical_control_active') is False and s.get('service_called') is False,'observation_not_verified')
    check(age(s.get('updated_utc'),now)<=30,'observation_stale')
    check(isinstance(s.get('draft_sha256'),str) and re.fullmatch(r'[0-9a-f]{64}',s['draft_sha256']),'draft_revision_invalid')
    check(type(s.get('desired_on')) is bool,'demand_unknown')
    check(num(s.get('target_c'),c.min_target_c,c.max_target_c),'target_not_commissioned')
    check(num(s.get('start_c'),s['target_c']-10,s['target_c']-1),'hysteresis_invalid')
    check(num(s.get('buffer_c'),-10,100) and num(s.get('buffer_age_s'),0,c.max_buffer_age_s),'buffer_unverified')
    check(s['buffer_age_s']+age(s['updated_utc'],now)<=c.max_buffer_age_s,'buffer_stale')
    for key in ('heat_pair_on','dhw_pair_on'):
        v=s.get(key);check(type(v) is list and len(v)==2 and all(type(x) is bool for x in v) and v[0]==v[1],'pair_unverified')
    if s['desired_on']:
        check(s.get('season_allowed') is True and s['dhw_pair_on']==[False,False],'heat_permission_denied')
    check(s.get('proposed_pair')==[s['desired_on']]*2,'pair_plan_mismatch')
    if s['dhw_pair_on'][0] or s.get('season_allowed') is False: expected=False
    elif s.get('season_allowed') is not True: expected=None
    elif s['buffer_c']>=s['target_c']: expected=False
    elif s['buffer_c']<=s['start_c']: expected=True
    else: expected=s['heat_pair_on'][0]
    check(expected is s['desired_on'],'demand_does_not_match_observation')

def validate_journal(j,c,now):
    check(isinstance(j,dict) and j.get('identity')==IDENTITY and j.get('commission_id')==c.commission_id,'matching_local_journal_required')
    check(j.get('phase')=='confirmed' and j.get('locked') is False and type(j.get('confirmed_on')) is bool,'journal_requires_recommission')
    return age(j.get('last_transition_utc'),now)

def execute(identity, observation, commission, journal, io):
    """Execute a verified group transition using injected, lock-held local I/O.

    No commissioning is synthesized here. A missing/partial journal requires
    independent recovery. No automatic compensation or retries of writes.
    Readback verifies HA switch state, not actual hydraulic operation.
    """
    if identity!=IDENTITY:return {'status':'foreign_installation','writes':0}
    writes=0;intent=False;last=None;wanted=None;rev=None
    def output(status,reason,actual=None,locked=False):
        return {'status':status,'reason':reason,'writes':writes,'actual_pair_on':actual,'locked':locked,'desired_on':wanted}
    def write_journal(phase,**fields):
        io.persist({'identity':deepcopy(IDENTITY),'commission_id':commission.commission_id,'phase':phase,'locked':phase!='confirmed','desired_on':wanted,'draft_sha256':rev,'updated_utc':timestamp(io.now()),**fields})
    try:
        valid_commission(commission)
        now=io.now();timestamp(now)
        validate_observation(observation,commission,now)
        elapsed=validate_journal(journal,commission,now)
        wanted=observation['desired_on'];rev=observation['draft_sha256']
        last=read(io)
        heat=[last[e] for e in HEAT];dhw=[last[e] for e in DHW]
        check(heat==observation['heat_pair_on'] and dhw==observation['dhw_pair_on'],'live_state_changed_since_observation')
        check(heat[0]==heat[1]==journal['confirmed_on'],'unexpected_external_heat_change')
        if wanted:check(dhw==[False,False],'dhw_blocks_heat')
        if heat[0]==wanted:return output('confirmed_noop','pair_already_confirmed',heat)
        minimum=commission.min_on_s if heat[0] else commission.min_off_s
        if elapsed<minimum:return output('hold','minimum_cycle_time_requires_coordinator' if any(dhw) else 'minimum_cycle_time',heat)
        order=commission.on_order if wanted else commission.off_order
        delay=commission.on_delay_s if wanted else commission.off_delay_s
        for idx,entity in enumerate(order):
            current=read(io)
            check(current==last,'unexpected_state_change')
            check(current[DHW[0]]==current[DHW[1]],'dhw_pair_mixed')
            if wanted:check(not any(current[e] for e in DHW),'dhw_blocks_heat')
            # Reauthorization is a mandatory independent live check, not a
            # cached portal flag. It must prove the approved transition still
            # applies even when the first output has already changed.
            check(io.authorize(commission,rev,entity,wanted,dict(current)) is True,'local_step_authorization_refused')
            if not intent:validate_observation(observation,commission,io.now())
            check(read(io)==current,'state_changed_during_authorization')
            # Durable intent MUST be recorded before every service call.
            write_journal('transition',step=idx+1,expected_before=dict(current),pending_entity=entity)
            intent=True
            writes+=1  # attempted writes, not proof of successful change
            io.write(entity,wanted)
            expected={**current,entity:wanted}
            for attempt in range(12):
                actual=read(io)
                # Any sibling/DHW change during a step invalidates this plan.
                check(all(actual[e]==current[e] for e in current if e!=entity),'other_output_changed_during_step')
                if actual==expected:break
                if attempt==11:raise Stop('individual_readback_timeout')
                io.wait(.5)
            last=actual
            write_journal('transition',step=idx+1,confirmed_step=dict(last))
            if idx==0 and delay:io.wait(delay)
        check(read(io)==last and all(last[e] is wanted for e in HEAT),'final_pair_readback_failed')
        write_journal('confirmed',confirmed_on=wanted,last_transition_utc=timestamp(io.now()))
        return output('confirmed','both_output_readbacks_verified',[wanted,wanted])
    except Exception as exc:
        reason=str(exc) if isinstance(exc,Stop) else type(exc).__name__
        # If no intent was stored, no write was attempted. Do not authorize
        # a new transaction from stale/unknown evidence. Once a write might
        # have happened, preserve or latch the in-flight journal; never replay.
        if intent:
            try:write_journal('locked',reason=reason,attempted_writes=writes)
            except Exception:pass  # prior durable transition still blocks replay
            return output('locked',reason,locked=True)
        return output('hold',reason)
