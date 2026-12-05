"""F114 R68: final 00015 AKU local writer and exclusive output guard.
Additive unreleased candidate. The release switch is deliberately OFF until
AKU/TUV coordination and commissioning are independently accepted. No cloud
fetch, no hardware action on import, no fabricated installer approvals.
"""
from __future__ import annotations
import functools
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
import f114_aku_runtime_r67 as runtime
from f114_aku_pair_executor_r64 import Stop, check, validate_observation
from f114_aku_pair_parallel_r65 import local_ha_group_request

RELEASE_ARM_ENABLED = False
HEAT, DHW, IDENTITY = runtime.HEAT, runtime.DHW, runtime.IDENTITY
OWNER_PATH, JOURNAL_PATH = runtime.OWNER_PATH, runtime.JOURNAL_PATH
_LOCAL = threading.local()


def matches(identity):
    return runtime.matches(identity)


def shared_lock():
    # SAME RLock as the already working 00015 secondary heating owner.
    from f114_heating_circuit_local import _LOCK
    return _LOCK


def load(path):
    from f114_heating_circuit_local import load_json
    return load_json(path)


def device_identity():
    from device_config import load_device_identity
    return load_device_identity()


def local_claim():
    # A lost/corrupt journal must not silently release the relays. A pending
    # commissioning file or any existing journal is also a maintenance hold.
    return OWNER_PATH.exists() or JOURNAL_PATH.exists()


def claimed():
    if not local_claim():
        return False
    try:
        identity = device_identity()
        if matches(identity):
            return True
        # A different known installation must never inherit 00015 ownership.
        if isinstance(identity, dict) and identity.get('device_uuid'):
            return False
    except Exception:
        pass
    return any(load(p).get('identity') == IDENTITY or
               (isinstance(load(p).get('commission'), dict) and
                load(p)['commission'].get('identity') == IDENTITY)
               for p in (OWNER_PATH, JOURNAL_PATH))


def pilot():
    if RELEASE_ARM_ENABLED is not True and not local_claim():
        return False
    try:
        return matches(device_identity()) or claimed()
    except Exception:
        return claimed()


def durable(path, data):
    """Journal intent reaches stable storage before a physical request."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name+'.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
            f.write('\n'); f.flush(); os.fsync(f.fileno())
        os.replace(name, path)
        # Agent runs on Linux. Persist the directory entry as well as the file.
        if os.name == 'posix':
            dfd = os.open(str(path.parent), os.O_RDONLY | os.O_DIRECTORY)
            try: os.fsync(dfd)
            finally: os.close(dfd)
    finally:
        if os.path.exists(name): os.unlink(name)


def exact_entities(payload):
    if not isinstance(payload, dict) or set(payload) != {'entity_id'}:
        return None
    e = payload['entity_id']; e = [e] if type(e) is str else e
    if type(e) is not list or not e or len(set(x for x in e if type(x) is str)) != len(e):
        return None
    if any(type(x) is not str or not x.startswith(('switch.', 'light.')) or
           not x.split('.', 1)[1] or not all(c.isascii() and (c.islower() or c.isdigit() or c=='_') for c in x.split('.',1)[1]) for x in e):
        return None
    return e


def journal_matches_request(wanted):
    try:
        c = runtime.load_commission(load(OWNER_PATH)); j = load(JOURNAL_PATH)
        return (j.get('identity') == IDENTITY and j.get('commission_id') == c.commission_id
                and j.get('phase') == 'transition' and j.get('locked') is True
                and j.get('desired_on') is wanted and j.get('pending_entities') == list(HEAT))
    except Exception:
        return False


def guarded_ha_request(fn):
    """Add a 00015-only gate INSIDE the existing secondary-owner guard.
    Unarmed/no-owner and foreign installations retain original behavior.
    During a commissioned claim, deny ambiguous targets and external AKU writes.
    TUV remains separate; explicit TUV ON requires verified AKU OFF, never an
    inferred command or automatic TUV write. Future TUV owner will share lock.
    """
    @functools.wraps(fn)
    def wrapped(*, path, method='GET', payload=None):
        route = '/' + str(path).lstrip('/')
        pending = getattr(_LOCAL, 'permit', None)
        if pending is None and (method.upper() == 'GET' or (route == '/template' and method.upper() == 'POST') or not pilot()):
            return fn(path=path, method=method, payload=payload)
        with shared_lock():
            if not claimed():
                check(getattr(_LOCAL, 'permit', None) is None, 'aku_owner_lost_before_write')
                return fn(path=path, method=method, payload=payload)
            permit = getattr(_LOCAL, 'permit', None)
            if permit is not None:
                check(RELEASE_ARM_ENABLED is True and method.upper()=='POST' and
                      route == '/services/switch/'+('turn_on' if permit else 'turn_off') and
                      payload == {'entity_id':list(HEAT)} and journal_matches_request(permit),
                      'aku_group_write_not_authorized')
                _LOCAL.permit = None  # consume exactly once, before transport
                return fn(path=path, method=method, payload=payload)
            parts=route.split('/')
            check(method.upper()=='POST' and len(parts)==4 and parts[1]=='services' and
                  parts[2] in ('switch','light','homeassistant') and parts[3] in ('turn_on','turn_off','toggle'),
                  'aku_claim_blocks_ambiguous_mutation')
            entities=exact_entities(payload)
            check(entities is not None, 'aku_claim_requires_explicit_entity_target')
            check(not set(entities)&set(HEAT), 'aku_local_owner_refuses_external_write')
            if set(entities)&set(DHW):
                check(parts[3] != 'toggle', 'aku_tuv_toggle_not_allowed')
                if parts[3]=='turn_on':
                    # No TUV ON during an AKU transition, fault or confirmed ON.
                    j=load(JOURNAL_PATH); c=runtime.load_commission(load(OWNER_PATH))
                    check(j.get('identity')==IDENTITY and j.get('commission_id')==c.commission_id and
                          j.get('phase')=='confirmed' and j.get('locked') is False and j.get('confirmed_on') is False,
                          'aku_must_be_confirmed_off_before_tuv')
                    for e in HEAT:
                        v=fn(path='/states/'+e,method='GET',payload=None)
                        check(isinstance(v,dict) and v.get('entity_id')==e and v.get('state')=='off', 'aku_live_off_required_before_tuv')
            return fn(path=path, method=method, payload=payload)
    wrapped.__f114_r68_guard__ = True
    return wrapped


def guarded_websocket(fn):
    # Only known inventory reads bypass the guard during active ownership.
    # Prevent raw call_service / ZHA cluster writes circumventing the REST guard.
    @functools.wraps(fn)
    def wrapped(*, command_type, payload=None):
        if not pilot():
            return fn(command_type=command_type,payload=payload)
        if command_type in ('config/entity_registry/list','zha/devices') and not payload:
            return fn(command_type=command_type,payload=payload)
        if command_type == 'zha/devices/clusters/attributes/value':
            from f114_startup_r198 import allow_transport
            if allow_transport(command_type, payload, device_identity()):
                return fn(command_type=command_type, payload=payload)
        with shared_lock():
            check(not claimed(), 'aku_owner_requires_rest_guard_or_disarm_for_maintenance')
            return fn(command_type=command_type,payload=payload)
    return wrapped


def guarded_reconfigure(fn):
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        if not pilot(): return fn(*args, **kwargs)
        with shared_lock():
            check(not claimed(),'aku_owner_requires_disarm_for_zha_reconfigure')
            return fn(*args, **kwargs)
    return wrapped


def dispatch(ha, entities, wanted):
    check(RELEASE_ARM_ENABLED is True, 'aku_release_or_owner_not_authorized')
    check(type(entities) is tuple and entities==HEAT and type(wanted) is bool, 'aku_exact_pair_required')
    check(getattr(ha.home_assistant_request,'__f114_r68_guard__',False) is True, 'aku_rest_guard_not_installed')
    with shared_lock():
        check(claimed() and journal_matches_request(wanted), 'aku_durable_intent_required')
        check(getattr(_LOCAL,'permit',None) is None, 'aku_nested_write')
        _LOCAL.permit=wanted
        try:
            result=local_ha_group_request(ha,entities,wanted)
            check(getattr(_LOCAL,'permit',None) is None,'aku_guard_not_executed')
            return result
        finally: _LOCAL.permit=None


def commission_local(identity, cloud, ha, approval):
    """Separate explicit local installer operation, never called by run_forever.
    approval = a validated Commission dict supplied after physical commissioning.
    A missing journal in a previously claimed install cannot be auto-recreated.
    The first dwell timer starts now (never backdate a cached relay state).
    Does not write any relay. Existing claim recovery remains a separate action.
    """
    check(RELEASE_ARM_ENABLED is True and matches(identity),'aku_release_not_authorized')
    check(getattr(ha.home_assistant_request,'__f114_r68_guard__',False) is True,'aku_rest_guard_not_installed')
    with shared_lock():
        check(not local_claim(),'existing_claim_requires_explicit_recovery')
        owner={'phase':'armed','commission':approval}
        c=runtime.load_commission(owner); now=runtime.clock()
        from f114_heating_circuit_local import get_local_status
        obs=runtime.verify_current(identity,cloud,ha,get_local_status(identity),now)
        validate_observation(obs,c,runtime.clock())
        check(obs['dhw_pair_on']==[False,False], 'tuv_must_be_off_for_first_claim')
        actual=runtime.read_pairs(ha)
        check([actual[e] for e in HEAT]==obs['heat_pair_on'] and [actual[e] for e in DHW]==[False,False],'initial_pair_changed')
        stamp=runtime.clock().isoformat()
        # Journal first. A crash before owner write leaves a hold, not an arm.
        durable(JOURNAL_PATH,{'identity':dict(IDENTITY),'commission_id':c.commission_id,'phase':'confirmed','locked':False,'confirmed_on':obs['heat_pair_on'][0],'last_transition_utc':stamp,'updated_utc':stamp,'draft_sha256':obs['draft_sha256']})
        durable(OWNER_PATH,owner)
        return {'status':'commissioned_no_relay_write','confirmed_on':obs['heat_pair_on'][0]}


def cycle(identity, cloud, ha):
    if not matches(identity): return None
    # Current candidate retains the existing review-only cycle with NO lock
    # around long reads. No release or commissioning may be inferred from UI.
    if RELEASE_ARM_ENABLED is not True or not local_claim():
        return runtime.cycle(identity,cloud,ha)
    from f114_heating_circuit_local import get_local_status
    from device_config import load_cached_cloud_config
    with shared_lock():
        # Re-read the local config after taking the same lock as all service writes.
        fresh=load_cached_cloud_config()
        result=runtime.integrate(identity,fresh,ha,top_status=get_local_status(identity),owner=load(OWNER_PATH),journal=load(JOURNAL_PATH),persist=lambda j:durable(JOURNAL_PATH,j),read_cloud=load_cached_cloud_config,read_owner=lambda:load(OWNER_PATH),read_top=lambda:get_local_status(identity),write_group=lambda e,w:dispatch(ha,e,w),allow_arm=True)
        # Preserve legacy shadow telemetry; keep active status separate.
        obs=result.get('observation') or {'identity':dict(IDENTITY),'updated_utc':result['updated_utc'],'phase':'shadow','status':'hold','reason':result['reason'],'desired_on':None,'physical_control_active':False,'owns_relays':False,'service_called':False,'shadow_ready':False,'readback_verified':False}
        durable(runtime.shadow.STATE_PATH,obs)
        durable(runtime.STATUS_PATH,result)
        return result


def run_forever():
    from device_config import load_cached_cloud_config
    import zigbee_manager as ha
    while True:
        try:
            identity=device_identity()
            if matches(identity):cycle(identity,load_cached_cloud_config(),ha)
        except Exception as exc:logging.warning('F114 R68 AKU local hold: %s',type(exc).__name__)
        time.sleep(runtime.shadow.POLL_SECONDS)
