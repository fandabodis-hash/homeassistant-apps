"""R67 review candidate: local R63 observation -> R65 executor.
Never arm this development build. An installer-verified owner and journal,
physical interlocks, equipment limits, and a separate reviewed release are required.
No network/cloud fetch by this loop; all I/O is Home Assistant local or local disk.
"""
from __future__ import annotations
from datetime import datetime, timezone
from pathlib import Path
from dataclasses import fields
import logging
import time
import f114_aku_local_r63 as shadow
from f114_aku_settings import IDENTITY, revision
from f114_aku_pair_executor_r64 import Commission, Stop, check, validate_observation, validate_journal
from f114_aku_pair_parallel_r65 import ParallelIO, execute_parallel, validate_parallel_commission

# Explicit release stop: not a configurable cloud/UI flag. No code path in the
# installed candidate can call the real HA group request while this is False.
RELEASE_ARM_ENABLED = False
OWNER_PATH = Path('/config/f114-aku-00015-owner.json')
JOURNAL_PATH = Path('/config/f114-aku-00015-journal.json')
STATUS_PATH = Path('/config/f114-aku-00015-runtime.json')
STATUS_KEY = 'f114_aku_local_runtime_v1'
HEAT, DHW, SENSOR = shadow.HEAT, shadow.DHW, shadow.SENSOR
SENSOR_PIN = ('50596695981ebdf1369703d2804eeb12','a4:c1:38:0a:3e:9c:ff:ff','SNZB-02LD')
PROTECTED = frozenset((*HEAT,*DHW,*(v for p in shadow.PAIR_HW.values() for v in p[:2])))


def clock(): return datetime.now(timezone.utc)

def matches(identity): return shadow.matches(identity)

def load_commission(raw):
    # No default times, targets or approvals. Local file only, not a client draft.
    check(isinstance(raw,dict) and set(raw)=={'phase','commission'},'local_owner_required')
    check(raw['phase']=='armed','owner_not_armed')
    c=raw['commission']
    check(isinstance(c,dict) and set(c)=={f.name for f in fields(Commission)},'commission_contract')
    check(all(type(c[k]) is list for k in ('on_order','off_order')),'commission_pair_order')
    c=Commission(**{**c,'on_order':tuple(c['on_order']),'off_order':tuple(c['off_order'])})
    validate_parallel_commission(c)
    return c


def check_sensor_pin(ha):
    rows=[r for r in ha.get_entity_registry_entries() if isinstance(r,dict) and r.get('entity_id')==SENSOR]
    rid,ieee,model=SENSOR_PIN
    check(len(rows)==1 and rows[0].get('device_id')==rid and rows[0].get('platform')=='zha' and not rows[0].get('disabled_by'),'aku_sensor_registry_changed')
    rows=[d for d in ha.get_zha_devices() if isinstance(d,dict) and d.get('device_reg_id')==rid]
    check(len(rows)==1 and str(rows[0].get('ieee','')).lower()==ieee and (rows[0].get('model') or (rows[0].get('signature') or {}).get('model'))==model and rows[0].get('available') is True,'aku_sensor_device_changed')


def contains_ref(value):
    if isinstance(value,str):return value.strip().lower() in PROTECTED
    if isinstance(value,dict):return any(contains_ref(k) or contains_ref(v) for k,v in value.items())
    if isinstance(value,(list,tuple)):return any(contains_ref(v) for v in value)
    return False


def check_config(identity,cloud):
    from f114_heating_circuit_local import config_parts
    check(matches(identity) and isinstance(cloud,dict) and cloud.get('device_uuid')==IDENTITY['device_uuid'] and cloud.get('timezone')=='Europe/Prague','cache_identity')
    owner,top=config_parts(identity,cloud)
    check(owner is not None and top is not None and owner.get('phase')=='armed','top_owner_not_armed')
    mods=cloud.get('module_runtime_configurations')
    check(isinstance(mods,list),'module_list')
    hp=[m for m in mods if isinstance(m,dict) and m.get('module_key')=='heat_pump']
    check(len(hp)==1,'hp_module_not_unique')
    m=hp[0]
    for key in ('module_id','installation_module_id','id'):
        if m.get(key) is not None:check(str(m[key])==IDENTITY['module_id'],'module_identity_changed')
    cfg=m.get('configuration')
    check(isinstance(cfg,dict) and cfg.get('client_visibility') is True,'hp_config_missing')
    shadow.check_mapping(cfg)
    for other in mods:
        if other is not m:check(not contains_ref(other.get('configuration')),'other_module_owner')
    extra={k:v for k,v in cfg.items() if k not in ('schema_entity_bindings_v1','f49_r28_optional_points_v1')}
    check(not contains_ref(extra),'other_hp_owner')
    settings=cloud.get('settings');check(isinstance(settings,dict),'device_settings_missing')
    check(not contains_ref({k:v for k,v in settings.items() if k!='zigbee_device_names'}),'other_device_owner')
    return top


def check_no_ha_owners(ha):
    # Local state, not cloud inventory. A running automation or script might
    # bypass the Agent's REST guard, so an unresolved owner blocks actuation.
    rows=ha.get_home_assistant_states();check(isinstance(rows,list),'ha_inventory_unavailable')
    for row in rows:
        if isinstance(row,dict) and str(row.get('entity_id','')).startswith(('automation.','script.')):
            check(row.get('state')=='off','ha_automation_or_script_owner')


def read_pairs(ha):
    return dict(zip((*HEAT,*DHW),shadow.read_group(ha,(*HEAT,*DHW))))


def verify_current(identity,cloud,ha,top_status,now):
    top=check_config(identity,cloud)
    from f114_heating_circuit_local import revision as top_revision
    check(isinstance(top_status,dict) and top_status.get('identity')==IDENTITY and top_status.get('phase')=='armed' and top_status.get('status')=='active' and top_status.get('owns_relay') is True and top_status.get('readback_verified') is True and top_status.get('locked') is False and top_status.get('draft_sha256')==top_revision(top) and shadow.age(top_status.get('updated_utc'),now)<=180,'top_status_not_verified')
    check_sensor_pin(ha);check_no_ha_owners(ha)
    return shadow.observation(identity,cloud,ha,now=now,top_status=top_status,top_draft=top)


def integrate(identity,cloud,ha,*,top_status,owner,journal,persist,read_cloud,read_owner,read_top,now=clock,wait=time.sleep,write_group=None,allow_arm=False):
    """Lock must be held by caller. Test injection may exercise the future path.
    The real loop never passes allow_arm=True in this unreleased candidate.
    """
    if not matches(identity):return None
    stamp=now(); s={'identity':dict(IDENTITY),'updated_utc':stamp.isoformat(),'status':'hold','reason':'not_checked','writes':0,'physical_control_active':False,'release_arm_enabled':False}
    def finish(**kw):return {**s,**kw}
    try:
        obs=verify_current(identity,cloud,ha,top_status,stamp)
        s.update(observation=obs)
        if not obs or obs.get('shadow_ready') is not True:return finish(reason=(obs or {}).get('reason','no_shadow'))
        if allow_arm is not True:
            # Invoke the real executor with a deny-only I/O boundary. No physical
            # commission, journal, or write authorization is manufactured.
            def deny(*args):raise Stop('review_build_no_io')
            result=execute_parallel(IDENTITY,obs,None,None,ParallelIO(deny,deny,deny,deny,deny,now))
            check(result.get('writes')==0,'unexpected_review_write')
            return finish(status='shadow',reason='release_and_commissioning_pending',executor=result)
        c=load_commission(owner)
        check(callable(write_group),'local_writer_unavailable')
        validate_observation(obs,c,now());validate_journal(journal,c,now())
        # Recheck at the actual dispatch boundary, independent of the previous
        # calculation, including the local owner, current config and fresh HA states.
        def authorize(current,rev,entities,wanted,before):
            try:
                check(current==c and entities==HEAT and load_commission(read_owner())==c,'owner_or_scope_changed')
                fresh=verify_current(identity,read_cloud(),ha,read_top(),now())
                validate_observation(fresh,c,now())
                check(fresh['draft_sha256']==rev and fresh['desired_on'] is wanted,'demand_changed')
                check(read_pairs(ha)==before,'readback_changed')
                return True
            except Exception:return False
        def write(entities,wanted):
            # Authorize again after durable journal intent, immediately before the call.
            check(authorize(c,obs['draft_sha256'],entities,wanted,dict(zip((*HEAT,*DHW),(*obs['heat_pair_on'],*obs['dhw_pair_on'])))),'dispatch_authorization_refused')
            return write_group(entities,wanted)
        result=execute_parallel(IDENTITY,obs,c,journal,ParallelIO(authorize,lambda:read_pairs(ha),write,persist,wait,now))
        # Do not imply that a HA state is a direct hydraulic proof.
        return finish(status=result['status'],reason=result['reason'],writes=result['writes'],executor=result,physical_control_active=result['status'] in ('confirmed','confirmed_noop'),release_arm_enabled=True)
    except Exception as exc:
        return finish(reason=str(exc) if isinstance(exc,(shadow.Hold,ValueError,Stop)) else type(exc).__name__)


def cycle(identity,cloud,ha):
    from f114_heating_circuit_local import atomic, load_json, get_local_status
    if not matches(identity):return None
    from device_config import load_cached_cloud_config
    # Review mode performs reads outside the existing heating owner's service
    # lock. Do not hold that lock through registry/HA network timeouts.
    # The future live dispatch must install the shared lock/owner guard first.
    # Deliberately no real writer in this runtime, even if an owner file exists.
    def deny(*args):raise Stop('review_build_no_physical_io')
    s=integrate(identity,cloud,ha,top_status=get_local_status(identity),owner=load_json(OWNER_PATH),journal=load_json(JOURNAL_PATH),persist=deny,read_cloud=load_cached_cloud_config,read_owner=lambda:load_json(OWNER_PATH),read_top=lambda:get_local_status(identity),write_group=None,allow_arm=False)
    obs=s.get('observation')
    if obs is None:
        obs={'identity':dict(IDENTITY),'updated_utc':s['updated_utc'],'phase':'shadow','status':'hold','reason':s['reason'],'desired_on':None,'physical_control_active':False,'owns_relays':False,'service_called':False,'shadow_ready':False,'readback_verified':False}
    atomic(shadow.STATE_PATH,obs)
    atomic(STATUS_PATH,s);return s


def get_local_status(identity):
    from f114_heating_circuit_local import load_json
    if not matches(identity):return None
    s=load_json(STATUS_PATH)
    return s if s.get('identity')==IDENTITY else None


def run_forever():
    from device_config import load_device_identity, load_cached_cloud_config
    import zigbee_manager as ha
    while True:
        try:
            identity=load_device_identity()
            if matches(identity):cycle(identity,load_cached_cloud_config(),ha)
        except Exception as exc:logging.warning('F114 R67 AKU runtime hold: %s',type(exc).__name__)
        time.sleep(shadow.POLL_SECONDS)
