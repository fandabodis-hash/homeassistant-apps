"""R65: 00015 one logical group command, no lead/lag. Candidate only.

No startup wiring or physical authorization. A future coordinator must hold the
shared service lock, prove the physical commissioning and independently recheck
all permissions before passing the local IO callbacks. Zigbee is not atomic.
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Callable
from copy import deepcopy
from f114_aku_local_r63 import HEAT, DHW, IDENTITY
from f114_aku_pair_executor_r64 import (Commission, Stop, check, timestamp,
    valid_commission, validate_observation, validate_journal)

@dataclass(frozen=True)
class ParallelIO:
    authorize_group: Callable
    read_pairs: Callable
    write_group: Callable
    persist: Callable
    wait: Callable
    now: Callable


def validate_parallel_commission(c):
    valid_commission(c)
    check(c.on_delay_s == 0 and c.off_delay_s == 0, 'parallel_no_lead_or_lag_required')


def read_pairs(io):
    p=io.read_pairs()
    check(isinstance(p,dict) and set(p)==set((*HEAT,*DHW)), 'readback_identity')
    check(all(type(v) is bool for v in p.values()), 'readback_unknown')
    return dict(p)


def local_ha_group_request(ha, entities, wanted):
    """Exact local service adapter; call only through commissioned lock-held IO.

    A single service request is not proof of either contact having switched.
    No TUV or secondary pump writes, no arbitrary entity/device/area target.
    """
    check(type(entities) is tuple and entities == HEAT and type(wanted) is bool,
          'group_write_scope_violation')
    return ha.home_assistant_request(path='/services/switch/'+('turn_on' if wanted else 'turn_off'),
        method='POST',payload={'entity_id':list(HEAT)})


def execute_parallel(identity, observation, commission, journal, io):
    if identity != IDENTITY:
        return {'status':'foreign_installation','writes':0}
    attempted=0; intent=False; wanted=None; rev=None; actual=None
    def result(status,reason,locked=False):
        return {'status':status,'reason':reason,'writes':attempted,
                'desired_on':wanted,'actual_pair_on':actual,'locked':locked}
    def record(phase,**extra):
        io.persist({'identity':deepcopy(IDENTITY),'commission_id':commission.commission_id,
            'phase':phase,'locked':phase!='confirmed','desired_on':wanted,
            'draft_sha256':rev,'updated_utc':timestamp(io.now()),**extra})
    try:
        validate_parallel_commission(commission)
        now=io.now(); timestamp(now)
        validate_observation(observation,commission,now)
        elapsed=validate_journal(journal,commission,now)
        wanted=observation['desired_on']; rev=observation['draft_sha256']
        before=read_pairs(io)
        actual=[before[e] for e in HEAT]; dhw=[before[e] for e in DHW]
        check(actual==observation['heat_pair_on'] and dhw==observation['dhw_pair_on'], 'live_state_changed_since_observation')
        check(actual[0]==actual[1]==journal['confirmed_on'], 'unexpected_external_heat_change')
        if wanted:check(dhw==[False,False], 'dhw_blocks_heat')
        if actual[0]==wanted:return result('confirmed_noop','pair_already_confirmed')
        minimum=commission.min_on_s if actual[0] else commission.min_off_s
        if elapsed<minimum:return result('hold','minimum_cycle_time_requires_coordinator' if any(dhw) else 'minimum_cycle_time')
        check(io.authorize_group(commission,rev,HEAT,wanted,dict(before)) is True,'local_group_authorization_refused')
        validate_observation(observation,commission,io.now())
        check(read_pairs(io)==before,'state_changed_during_authorization')
        record('transition',pending_entities=list(HEAT),expected_before=before)
        intent=True
        # No deliberate delay or waiting for one contact before issuing the other.
        # One request only, and no automatic retry or compensation.
        actual=None; attempted=1
        io.write_group(HEAT,wanted)
        for attempt in range(12):
            p=read_pairs(io); actual=[p[e] for e in HEAT]
            check([p[e] for e in DHW]==dhw,'dhw_changed_during_transition')
            if actual==[wanted,wanted]:
                final=read_pairs(io); actual=[final[e] for e in HEAT]
                check(final==p,'final_pair_readback_failed')
                record('confirmed',confirmed_on=wanted,last_transition_utc=timestamp(io.now()))
                return result('confirmed','both_output_readbacks_verified')
            # Transient mixed feedback is possible in Zigbee. Both must settle
            # within the bounded readback window or latch an unresolved fault.
            if attempt==11:raise Stop('pair_readback_timeout')
            io.wait(.5)  # readback polling, never a pump lead/lag delay
    except Exception as exc:
        reason=str(exc) if isinstance(exc,Stop) else type(exc).__name__
        if intent:
            try:record('locked',reason=reason,attempted_writes=attempted,last_observed_pair=actual)
            except Exception:pass
            return result('locked',reason,True)
        return result('hold',reason)
