"""Pure TUV demand and mutual-exclusion planning for 00015, no hardware writes.
All authority, installation limits and freshness evidence must come from a later
commissioned local adapter. Disinfection is deliberately not scheduled yet.
"""
from dataclasses import dataclass
from f114_aku_settings import IDENTITY
from f114_tuv_settings_r69 import normalize, current_target, Invalid, number

SENSOR='sensor.sonoff_snzb_02ld_2'
TUV=('switch.sonoff_mini_zbd_2','switch.sonoff_mini_zb2gs_spinac_2')
AKU=('switch.sonoff_mini_zbd','switch.sonoff_mini_zb2gs_spinac')
SECONDARY='switch.sonoff_zbminir2'

@dataclass(frozen=True)
class Demand:
    desired_on: bool|None
    target_c: float|None
    start_c: float|None
    reason: str

@dataclass(frozen=True)
class Plan:
    action: str
    group: tuple = ()
    desired_on: bool|None = None
    fault: bool = False


def evaluate(*, identity, generation, draft, now, sensor_entity=None, measured_c=None,
             sensor_age_s=None, sensor_max_age_s=None, actual_on=None,
             limits=None, mapping_verified=False, equipment_safety_verified=False):
    if identity!=IDENTITY or type(generation) is not int or generation!=1:
        return Demand(None,None,None,'foreign_installation')
    if mapping_verified is not True or equipment_safety_verified is not True:
        return Demand(None,None,None,'unverified_mapping_or_safety')
    try:
        d=normalize(draft);target=current_target(d,now)
        if target is None:return Demand(False,None,None,'off_or_schedule_disabled')
        low,high=map(number,limits); t=number(target);h=number(d['hysteresis_c'])
        # Check the whole configured schedule, not merely the active period.
        configured=[r['target_c'] for rs in d['week'].values() for r in rs if r['target_c'] is not None] if d['mode']=='schedule' else [d['static_c']]
        if not 5<=low<=high<=90 or any(not low<=number(v)<=high for v in configured): raise Invalid('equipment_limits')
        start=t-h
        if sensor_entity!=SENSOR or type(actual_on) is not bool:raise Invalid('unknown_sensor_or_pair')
        age=number(sensor_age_s);maximum=number(sensor_max_age_s);measured=number(measured_c)
        if not 1<=maximum<=3600 or not 0<=age<=maximum or not -10<=measured<=100:raise Invalid('sample_invalid')
        if measured>=t:return Demand(False,float(t),float(start),'target_reached')
        if measured<=start:return Demand(True,float(t),float(start),'below_start')
        return Demand(actual_on,float(t),float(start),'deadband_hold')
    except (Invalid,ValueError,TypeError,ArithmeticError,KeyError):return Demand(None,None,None,'invalid_config_or_sample')


def group_state(readbacks,group):
    if type(readbacks) is not dict or set(readbacks)!=set(group):return None
    a,b=(readbacks[x] for x in group)
    return a if type(a) is bool and a is b else None


def arbitrate(*, identity, generation, aku_demand, tuv_demand, aku_readbacks,
              tuv_readbacks, owners_verified=False, interlock_verified=False):
    """One proposed transition. Reobserve after every transition. Never actuate.
    TUV has priority; stop AKU and confirm both OFF before proposing TUV ON.
    Do not disturb the secondary heating pump or another installation.
    """
    if identity!=IDENTITY or type(generation) is not int or generation!=1:return Plan('foreign_installation')
    if owners_verified is not True or interlock_verified is not True:return Plan('commissioning_required')
    a=group_state(aku_readbacks,AKU);b=group_state(tuv_readbacks,TUV)
    if a is None or b is None:return Plan('mixed_or_unknown_readback',fault=True)
    if a and b:return Plan('conflicting_groups',fault=True)
    if type(tuv_demand) is not bool:return Plan('tuv_demand_unknown')
    if tuv_demand:
        if a:return Plan('stop_aku_before_tuv',AKU,False)
        if not b:return Plan('start_tuv',TUV,True)
        return Plan('tuv_priority_hold')
    if b:return Plan('stop_tuv_before_aku',TUV,False)
    if type(aku_demand) is not bool:return Plan('aku_demand_unknown')
    if aku_demand!=a:return Plan('start_aku' if aku_demand else 'stop_aku',AKU,aku_demand)
    return Plan('confirmed_noop')
