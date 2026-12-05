"""00015-only joint local AKU/TUV adapter, unreleased review candidate.
R68 files remain intact; R70 replaces its startup hook, never runs a second
actuator loop. Only HA local API and persisted local configuration are used.
A separate installer approval and independent hardware safety/interlock are
required before the release flag can be changed in a reviewed future release.
"""
import functools, hashlib, json, logging, threading, time
from datetime import datetime, timezone
from pathlib import Path
from copy import deepcopy
import f114_aku_live_r68 as legacy
import f114_aku_runtime_r67 as aku_runtime
import f114_aku_local_r63 as shadow
import f114_aku_settings as aku_settings
import f114_tuv_settings_r69 as tuv_settings
import f114_tuv_decision_r69 as tuv_control
import f114_tuv_priority_r70 as coord
from f114_aku_pair_executor_r64 import Stop, check, num
from f114_aku_settings import IDENTITY

RELEASE_ARM_ENABLED=False
OWNER_PATH=Path('/config/f114-aku-tuv-00015-owner.json')
JOURNAL_PATH=Path('/config/f114-aku-tuv-00015-journal.json')
STATUS_PATH=Path('/config/f114-aku-tuv-00015-status.json')
COMMISSION_RECEIPT_PATH=Path('/config/f114-00015-r72-commission-receipt.json')
STATUS_KEY='f114_aku_tuv_priority_v1'
AKU,TUV=coord.AKU,coord.TUV
TUV_SENSOR=tuv_control.SENSOR
TUV_PIN=('2566d9c9cd5130aebb5a386bcf4ce4e6','a4:c1:38:0d:07:63:ff:ff','SNZB-02LD')
_LOCAL=threading.local()


def matches(i):return legacy.matches(i)
def clock():return datetime.now(timezone.utc)
def load(p):return legacy.load(p)
def shared_lock():return legacy.shared_lock()
def device_identity():return legacy.device_identity()
def local_claim():return OWNER_PATH.exists() or JOURNAL_PATH.exists() or COMMISSION_RECEIPT_PATH.exists()
def claimed():
    if not local_claim():return False
    try:
        i=device_identity()
        if isinstance(i,dict) and i.get('device_uuid') and not matches(i):return False
    except Exception:pass
    # Missing identity or damaged marker is a HOLD, not implicit release.
    return True

def pilot():
    if claimed():return True
    if RELEASE_ARM_ENABLED is not True:return False
    try:return matches(device_identity())
    except Exception:return False

def get_local_status(i):
    if not matches(i):return None
    s=load(STATUS_PATH)
    if s.get('identity')!=IDENTITY:return None
    return s


def drafts(identity,cloud):
    top=aku_runtime.check_config(identity,cloud)
    cfg=next(x['configuration'] for x in cloud['module_runtime_configurations'] if x['module_key']=='heat_pump')
    # Absence of a TUV setting is NOT proof that TUV is intentionally disabled.
    check(tuv_settings.KEY in cfg and aku_settings.KEY in cfg,'both_explicit_drafts_required')
    a=aku_settings.extract(cfg); b=tuv_settings.extract(cfg)
    check(a['mode'] is not None,'aku_settings_missing')
    pts=cfg['f49_r28_optional_points_v1'];native=cfg['schema_entity_bindings_v1']
    p=pts.get('dhw_temperature') or {};n=native.get('boiler-temperature') or {}
    check(p.get('mode')=='entity' and p.get('entity_id')==TUV_SENSOR and n.get('entity_id')==TUV_SENSOR and n.get('transport')=='zigbee','tuv_temperature_mapping_changed')
    return top,a,b


def check_tuv_sensor(ha):
    rid,ieee,model=TUV_PIN
    rows=[r for r in ha.get_entity_registry_entries() if isinstance(r,dict) and r.get('entity_id')==TUV_SENSOR]
    check(len(rows)==1 and rows[0].get('device_id')==rid and rows[0].get('platform')=='zha' and not rows[0].get('disabled_by'),'tuv_sensor_registry_changed')
    rows=[d for d in ha.get_zha_devices() if isinstance(d,dict) and d.get('device_reg_id')==rid]
    check(len(rows)==1 and str(rows[0].get('ieee')).lower()==ieee and (rows[0].get('model') or (rows[0].get('signature') or {}).get('model'))==model and rows[0].get('available') is True,'tuv_sensor_device_changed')


def sample(ha,e,now,max_age):
    try:
        o=ha.get_entity_state(e);check(type(o) is dict and o.get('entity_id')==e,'sensor_identity')
        at=o.get('attributes') or {};check(at.get('device_class')=='temperature' and at.get('unit_of_measurement')=='°C','sensor_unit')
        check(type(o.get('state')) in (int,float,str),'sensor_value')
        t=float(o['state']);check(num(t,-10,100),'sensor_value')
        stamp=datetime.fromisoformat((o.get('last_reported') or o.get('last_updated')).replace('Z','+00:00'));check(stamp.tzinfo is not None,'sensor_timestamp')
        sec=(now-stamp).total_seconds();check(0<=sec<=max_age,'sensor_stale_or_future')
        return t,sec
    except (Stop,ValueError,TypeError,OverflowError,KeyError,AttributeError,OSError,RuntimeError):return None,None


def observed(identity,cloud,ha,top_status,prior,c,now):
    """Local observation. c=None is explicitly an uncommissioned preview only."""
    check(matches(identity),'foreign_installation')
    top,a,b=drafts(identity,cloud)
    shadow.check_inventory(ha);aku_runtime.check_sensor_pin(ha);check_tuv_sensor(ha);aku_runtime.check_no_ha_owners(ha)
    pairs=aku_runtime.read_pairs(ha)
    max_age=c['sensor_max_age_s'] if c else 900
    ac,aa=sample(ha,shadow.SENSOR,now,max_age);bc,ba=sample(ha,TUV_SENSOR,now,max_age)
    # TUV is not gated by the space-heating season or room thermostat.
    # AKU automatic summer/curve logic consumes only validated local weather.
    from f114_heating_circuit_local import revision as top_revision
    ts=top_status if isinstance(top_status,dict) and top_status.get('identity')==IDENTITY and top_status.get('draft_sha256')==top_revision(top) else None
    allowed,outside=shadow.season_and_weather(top,ts,now)
    at,ast,source=shadow.target(a,outside)
    # Validate all configured targets against actual approved equipment range.
    al,ah=(c['aku_min_c'],c['aku_max_c']) if c else (5,50)
    bl,bh=(c['tuv_min_c'],c['tuv_max_c']) if c else (5,90)
    av=[a['static_c']] if a['mode']=='static' else list(a['curve_c'].values())+([a['static_c']] if a['static_c'] is not None else [])
    check(all(num(v,al,ah) for v in av),'aku_target_not_approved')
    prev_a=prior.get('aku_demand');prev_b=prior.get('tuv_demand')
    if type(prev_a) is not bool:prev_a=coord.group_state({e:pairs[e] for e in AKU},AKU)
    if type(prev_b) is not bool:prev_b=coord.group_state({e:pairs[e] for e in TUV},TUV)
    ad=False if allowed is False else coord.latched_demand(ac,at,ast,prev_a) if allowed is True else None
    bd=tuv_control.evaluate(identity=IDENTITY,generation=1,draft=b,now=now,sensor_entity=TUV_SENSOR,measured_c=bc,sensor_age_s=ba,sensor_max_age_s=max_age,actual_on=prev_b,limits=(bl,bh),mapping_verified=True,equipment_safety_verified=True)
    # evaluate(... safety=True) here computes hypothetical demand only. The
    # coordinator's commissioning gate, not this observation, grants authority.
    p=coord.plan(IDENTITY,ad,bd.desired_on,pairs)
    rev=hashlib.sha256(json.dumps([aku_settings.revision(a),tuv_settings.revision(b),top_revision(top)],separators=(',',':')).encode()).hexdigest()
    return coord.Observation(p,pairs,rev,now.isoformat()), {'aku_c':ac,'aku_target_c':at,'aku_start_c':ast,'aku_reason':source,'aku_sample_age_s':aa,'tuv_c':bc,'tuv_target_c':bd.target_c,'tuv_start_c':bd.start_c,'tuv_reason':bd.reason,'tuv_sample_age_s':ba,'season_allowed':allowed,'aku_demand':p.aku,'tuv_demand':p.tuv,'pairs':pairs,'action':p.action,'fault':p.fault}


def journal_permits(group,wanted):
    try:
        c=coord.commission(load(OWNER_PATH));j=load(JOURNAL_PATH)
        return (not legacy.local_claim() and j.get('identity')==IDENTITY and j.get('commission_id')==c['commission_id'] and j.get('phase')=='transition' and j.get('locked') is True and j.get('pending_group')==list(group) and j.get('desired_on') is wanted)
    except Exception:return False


def guarded_rest(fn):
    @functools.wraps(fn)
    def wrapped(*,path,method='GET',payload=None):
        route='/'+str(path).lstrip('/');pending=getattr(_LOCAL,'permit',None)
        if pending is None and (method.upper()=='GET' or (route=='/template' and method.upper()=='POST') or not pilot()):return fn(path=path,method=method,payload=payload)
        with shared_lock():
            if not claimed():
                check(pending is None,'priority_claim_lost');return fn(path=path,method=method,payload=payload)
            if pending is not None:
                group,wanted=pending
                check(RELEASE_ARM_ENABLED is True and group in (AKU,TUV) and type(wanted) is bool and method.upper()=='POST' and route=='/services/switch/'+('turn_on' if wanted else 'turn_off') and payload=={'entity_id':list(group)} and journal_permits(group,wanted),'priority_write_not_authorized')
                j=load(JOURNAL_PATH);before=j.get('expected_before')
                check(type(before) is dict and set(before)==set(coord.PAIR) and coord.stable(coord.read_pairs(lambda:before)),'priority_intent_invalid')
                for e in coord.PAIR:
                    v=fn(path='/states/'+e,method='GET',payload=None)
                    check(isinstance(v,dict) and v.get('entity_id')==e and v.get('state')==('on' if before[e] else 'off'),'state_changed_at_transport_boundary')
                other=TUV if group==AKU else AKU
                if wanted:check(not any(before[e] for e in other),'opposite_group_not_off')
                _LOCAL.permit=None
                return fn(path=path,method=method,payload=payload)
            parts=route.split('/')
            check(method.upper()=='POST' and len(parts)==4 and parts[1]=='services' and parts[2] in ('switch','light','homeassistant') and parts[3] in ('turn_on','turn_off','toggle'),'priority_claim_blocks_ambiguous_mutation')
            entities=legacy.exact_entities(payload)
            check(entities is not None and not set(entities)&set(coord.PAIR),'priority_owner_refuses_external_pair_write')
            return fn(path=path,method=method,payload=payload)
    wrapped.__f114_r70_guard__=True
    return wrapped


def guarded_websocket(fn):
    @functools.wraps(fn)
    def wrapped(*,command_type,payload=None):
        if not pilot():return fn(command_type=command_type,payload=payload)
        if command_type in ('config/entity_registry/list','zha/devices') and not payload:return fn(command_type=command_type,payload=payload)
        if command_type == 'zha/devices/clusters/attributes/value':
            from f114_startup_r198 import allow_transport
            if allow_transport(command_type, payload, device_identity()):
                return fn(command_type=command_type, payload=payload)
        with shared_lock():
            check(not claimed(),'priority_owner_blocks_raw_ws_write');return fn(command_type=command_type,payload=payload)
    return wrapped


def guarded_reconfigure(fn):
    @functools.wraps(fn)
    def wrapped(*a,**k):
        if not pilot():return fn(*a,**k)
        with shared_lock():
            check(not claimed(),'priority_owner_blocks_reconfigure');return fn(*a,**k)
    return wrapped


def dispatch(ha,group,wanted):
    check(RELEASE_ARM_ENABLED is True and group in (AKU,TUV) and type(wanted) is bool,'priority_release_or_scope')
    check(getattr(ha.home_assistant_request,'__f114_r70_guard__',False) is True,'priority_guard_not_installed')
    with shared_lock():
        check(claimed() and journal_permits(group,wanted) and getattr(_LOCAL,'permit',None) is None,'priority_durable_intent_required')
        _LOCAL.permit=(group,wanted)
        try:
            result=ha.home_assistant_request(path='/services/switch/'+('turn_on' if wanted else 'turn_off'),method='POST',payload={'entity_id':list(group)})
            check(getattr(_LOCAL,'permit',None) is None,'priority_guard_not_executed');return result
        finally:_LOCAL.permit=None


def commission_local(identity,cloud,ha,approval):
    """No relay write. Never auto-called. An approved independent installer
    must validate equipment and exclusivity before issuing the approval record."""
    check(RELEASE_ARM_ENABLED is True and matches(identity),'priority_release_not_authorized')
    check(getattr(ha.home_assistant_request,'__f114_r70_guard__',False) is True,'priority_guard_not_installed')
    from f114_heating_circuit_local import get_local_status as top_status
    with shared_lock():
        check(not local_claim() and not legacy.local_claim(),'existing_claim_requires_recovery')
        c=coord.commission(approval);now=clock()
        obs,details=observed(identity,cloud,ha,top_status(identity),{},c,now)
        check(not obs.plan.fault and type(obs.plan.tuv) is bool and type(obs.plan.aku) is bool,'initial_observation_not_verified')
        check(aku_runtime.read_pairs(ha)==obs.pairs,'initial_state_changed')
        j=coord.seed(c,obs.pairs,clock());j.update(aku_demand=obs.plan.aku,tuv_demand=obs.plan.tuv)
        legacy.durable(JOURNAL_PATH,j);legacy.durable(OWNER_PATH,c)
        return {'status':'commissioned_no_relay_write','pairs':obs.pairs}


def cycle(identity,cloud,ha,*,mode_delay_zero=False):
    if not matches(identity):return None
    from f114_heating_circuit_local import get_local_status as top_status
    from device_config import load_cached_cloud_config
    status={'identity':dict(IDENTITY),'updated_utc':clock().isoformat(),'physical_control_active':False,'release_arm_enabled':RELEASE_ARM_ENABLED,'status':'hold','writes':0}
    try:
        if RELEASE_ARM_ENABLED is not True or not local_claim():
            # Preserve R68's original read-only AKU telemetry. R68 release is
            # separately disabled and never armed from the new coordinator.
            check(legacy.RELEASE_ARM_ENABLED is False,'legacy_writer_must_stay_disabled')
            legacy.cycle(identity,cloud,ha)
            obs,detail=observed(identity,cloud,ha,top_status(identity),{},None,clock())
            status.update(detail,status='shadow',reason='release_and_physical_commissioning_pending')
        else:
            with shared_lock():
                check(not legacy.local_claim() and legacy.RELEASE_ARM_ENABLED is False,'legacy_aku_claim_conflict')
                c=load(OWNER_PATH);j=load(JOURNAL_PATH)
                def observe(prior,owner):
                    obs,detail=observed(identity,load_cached_cloud_config(),ha,top_status(identity),prior,owner,clock())
                    status.update(detail);return obs
                io=coord.IO(observe,lambda:aku_runtime.read_pairs(ha),lambda g,w:dispatch(ha,g,w),lambda r:legacy.durable(JOURNAL_PATH,r),lambda:load(OWNER_PATH),clock,time.sleep)
                status.update(coord.execute(IDENTITY,c,j,io,enabled=RELEASE_ARM_ENABLED,mode_delay_zero=mode_delay_zero))
                if mode_delay_zero is True:
                    status.update(effective_min_on_s=0,effective_min_off_s=0,mode_delay_correction='r94')
                if status.get('status')=='confirmed' and type(status.get('actual_pairs')) is dict:status['pairs']=status['actual_pairs']
                # New status is authoritative for both groups; legacy AKU
                # observation remains advisory, not a second writer.
        status['updated_utc']=clock().isoformat()
    except Exception as e:status.update(reason=str(e) if isinstance(e,(Stop,ValueError)) else type(e).__name__,status='hold',physical_control_active=False)
    legacy.durable(STATUS_PATH,status);return status


def run_forever():
    from device_config import load_cached_cloud_config
    import zigbee_manager as ha
    while True:
        try:
            i=device_identity()
            if matches(i):cycle(i,load_cached_cloud_config(),ha)
        except Exception as e:logging.warning('F114 R70 local coordinator hold: %s',type(e).__name__)
        time.sleep(shadow.POLL_SECONDS)
