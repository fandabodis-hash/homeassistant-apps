"""F171 development candidate, exact Midea 00019. Local secondary pump plus
zone 1 follow via existing F169 FC06 holding 0 bit 1. No start on import.
No default temperatures. No physical writes without shadow/arm.
"""
from __future__ import annotations
import functools
import json
import logging
import math
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

SERIAL='F800711-TNG-00019'
UUID='648d4229-7c17-400f-bbed-ffe5ab04b844'
SITE='980e5e5e-76b4-4cac-9b6c-1f31fa5fd6e1'
MODULE='059ab88f-4e85-465b-bdf6-6aee4729c06d'
ROOM='sensor.tze284_9ern5sfh_ts0601_teplota'  # hallway / chodba
ROOM_IEEE='a4:c1:38:12:7d:73:ea:39'
HALLWAY=ROOM
HALLWAY_IEEE=ROOM_IEEE
# F173 R5: 00019 audit verified these two residential sensors. Never accept AKU/battery as the room sensor.
# F202: dual indoor regulation — ON if kitchen OR hallway below target−hysteresis; OFF from kitchen only.
KITCHEN='sensor.ewelink_snzb_02p_teplota'
KITCHEN_IEEE='70:d0:7e:ff:fe:a4:18:e6'
ROOM_SENSORS={ROOM:(ROOM_IEEE,('_tze284_9ern5sfh',),'TS0601'),KITCHEN:(KITCHEN_IEEE,('ewelink','sonoff'),'SNZB-02P')}
PUMP='switch.sonoff_zbminir2'
PUMP_IEEE='c0:2c:ed:ff:fe:bf:86:7b'
KEY='f171_midea_00019_thermostat_v1'
STATUS_KEY=KEY
STATE_PATH=Path('/config/f171-midea-00019-thermostat.json')
# 0.1.235: sleepy Zigbee room probes — last value + online; long emergency fuse.
ROOM_MAX_AGE=6*3600
POLL_SECONDS=15
# F175: selectable kitchen|hallway sensor, ±hysteresis/2, min dwell, antifreeze fail-safe.
DEFAULT_HYSTERESIS_C=Decimal('0.5')
MIN_HYSTERESIS_C=Decimal('0.2')
MAX_HYSTERESIS_C=Decimal('2.0')
MIN_ON_SECONDS=120
MIN_OFF_SECONDS=120
ANTIFREEZE_C=Decimal('5')
LEGACY_CONFIG_FIELDS=frozenset({'schema','phase','commission_id','revision','mode','comfort_c','frost_c','pump_reg','room_reg','module_id'})
CONFIG_FIELDS=LEGACY_CONFIG_FIELDS|frozenset({'regulation_sensor','hysteresis_c','automation_enabled'})
# F173 R4: local restart recovery for the previously commissioned 00019 owner.
BOOT_ID_PATH=Path('/proc/sys/kernel/random/boot_id')
RESTART_SETTLE_SECONDS=30
RESTART_MIN_SAMPLES=3
RESTART_ROOM_MAX_AGE=180
TRANSIENT_REASONS=frozenset(('zigbee_inventory_unavailable','zigbee_device_temporarily_unavailable','entity_registry_temporarily_unavailable','relay_state_unknown','room_entity_unavailable','room_measurement_unavailable','room_measurement_stale','restart_room_not_fresh','automation_inventory_unavailable','measurement_time_missing','measurement_time_invalid','measurement_time_missing_zone'))
_LOCK=threading.RLock()
_LOCAL=threading.local()

class Hold(RuntimeError): pass

def require(ok,reason):
    if not ok: raise Hold(reason)

def matches(identity):
    return isinstance(identity,dict) and str(identity.get('device_uuid'))==UUID and str(identity.get('site_id'))==SITE and all(not identity.get(k) or identity[k]==SERIAL for k in ('serial_number','device_serial_number'))

def number(v,lo,hi,*,tenths=False):
    require(type(v) in (int,float,str),'invalid_number')
    try: d=Decimal(str(v))
    except InvalidOperation: raise Hold('invalid_number') from None
    require(d.is_finite() and Decimal(str(lo))<=d<=Decimal(str(hi)),'invalid_number')
    if tenths: require(d*10==(d*10).to_integral_value(),'invalid_temperature_step')
    return d

def targets(mode,comfort_c,frost_c):
    require(mode in ('comfort','frost'),'invalid_mode')
    comfort=number(comfort_c,5,35,tenths=True);frost=number(frost_c,5,20,tenths=True)
    require(frost<=comfort,'frost_above_comfort')
    return comfort if mode=='comfort' else frost

def decide(mode,comfort_c,frost_c,kitchen_c,hallway_c,pump_on):
    """Legacy dual indoor sensors: OR for ON, kitchen-only for OFF (pre-F175 configs)."""
    target=targets(mode,comfort_c,frost_c)
    require(type(pump_on) is bool,'unknown_relay_state')
    hyst=Decimal('0.3'); on_at=target-hyst
    kitchen=None if kitchen_c is None else number(kitchen_c,-20,60)
    hallway=None if hallway_c is None else number(hallway_c,-20,60)
    require(kitchen is not None or hallway is not None,'room_temperature_unavailable')
    # Kitchen-only OFF has priority over hallway demand so Protizámrz/comfort
    # can release the pump once the kitchen proves the target was reached.
    if kitchen is not None and kitchen>=target:
        desired=False
    elif (kitchen is not None and kitchen<=on_at) or (hallway is not None and hallway<=on_at):
        desired=True
    else:
        # Kitchen in hysteresis band, or kitchen missing so OFF cannot be proven.
        desired=pump_on
    return {'target_c':float(target),'on_at_c':float(on_at),'off_at_c':float(target),'desired_on':desired,
            'kitchen_c':None if kitchen is None else float(kitchen),'hallway_c':None if hallway is None else float(hallway)}

def hysteresis_band(target,hysteresis_c=None):
    hyst=DEFAULT_HYSTERESIS_C if hysteresis_c is None else number(hysteresis_c,float(MIN_HYSTERESIS_C),float(MAX_HYSTERESIS_C),tenths=True)
    half=hyst/Decimal('2')
    return hyst,target-half,target+half

def decide_selected(mode,comfort_c,frost_c,room_c,pump_on,*,hysteresis_c=None,sensor_ok=True,last_known_c=None):
    """F175 single selected sensor: ON at target−hyst/2, OFF at target+hyst/2; antifreeze on sensor loss."""
    target=targets(mode,comfort_c,frost_c)
    require(type(pump_on) is bool,'unknown_relay_state')
    hyst,on_at,off_at=hysteresis_band(target,hysteresis_c)
    if not sensor_ok or room_c is None:
        known=None if last_known_c is None else number(last_known_c,-20,60)
        # Fail-safe: protect freeze when unknown or at/below antifreeze floor; otherwise hold.
        if known is None or known<=ANTIFREEZE_C:
            desired=True
            reason='sensor_fail_antifreeze'
        else:
            desired=pump_on
            reason='sensor_fail_hold'
        return {'target_c':float(target),'on_at_c':float(on_at),'off_at_c':float(off_at),'desired_on':desired,
                'hysteresis_c':float(hyst),'sensor_ok':False,'fail_safe_reason':reason,
                'room_c':None if known is None else float(known)}
    room=number(room_c,-20,60)
    if room<=on_at:desired=True
    elif room>=off_at:desired=False
    else:desired=pump_on
    return {'target_c':float(target),'on_at_c':float(on_at),'off_at_c':float(off_at),'desired_on':desired,
            'hysteresis_c':float(hyst),'sensor_ok':True,'fail_safe_reason':None,'room_c':float(room)}

def apply_min_dwell(desired_on,pump_on,last_change_utc,now):
    """Hold previous relay state until min on/off seconds elapsed."""
    require(type(desired_on) is bool and type(pump_on) is bool,'unknown_relay_state')
    if desired_on==pump_on or last_change_utc is None:
        return desired_on,None
    try:elapsed=(now-stamp(last_change_utc)).total_seconds()
    except Hold:return desired_on,None
    if elapsed<0:return desired_on,None
    if pump_on and not desired_on and elapsed<MIN_ON_SECONDS:return True,'min_on_dwell'
    if (not pump_on) and desired_on and elapsed<MIN_OFF_SECONDS:return False,'min_off_dwell'
    return desired_on,None

def load_state(path):
    try:
        s=json.loads(path.read_text(encoding='utf-8'))
        return s if isinstance(s,dict) and s.get('device_uuid')==UUID and s.get('site_id')==SITE else {}
    except (OSError,ValueError,TypeError): return {}

def atomic(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=path.name+'.',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(data,f,allow_nan=False,ensure_ascii=True); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def selected_room(mappings):
    """Optional display/admin mapping. Dual regulation does not require a single regulating sensor."""
    room=mappings.get('midea19-room-temperature')
    if room is None:return None
    require(isinstance(room,dict) and room.get('entity_id') in ROOM_SENSORS and room.get('transport')=='zigbee','room_binding_changed')
    entity=room['entity_id']
    if entity==KITCHEN:
        require(room.get('device_id')==KITCHEN_IEEE and room.get('source_device_uuid')==UUID and room.get('capability')=='temperature','room_binding_identity_invalid')
    else:
        require(room.get('device_id',ROOM_IEEE)==ROOM_IEEE and room.get('source_device_uuid',UUID)==UUID and room.get('capability','temperature')=='temperature','room_binding_identity_invalid')
    return entity

def room_from_cloud(cloud):
    modules=[m for m in cloud['module_runtime_configurations'] if isinstance(m,dict) and m.get('module_key')=='individual_project']
    return selected_room(modules[0]['configuration']['schema_entity_bindings_v1'])

def config(identity,cloud):
    require(matches(identity),'foreign_device')
    require(isinstance(cloud,dict) and cloud.get('device_uuid')==UUID,'foreign_or_missing_config')
    settings=cloud.get('settings'); c=settings.get(KEY) if isinstance(settings,dict) else None
    if c is None: return None
    require(isinstance(c,dict) and c.get('schema')==1 and type(c['schema']) is int,'invalid_config_contract')
    keys=set(c)
    require(keys==LEGACY_CONFIG_FIELDS or keys==CONFIG_FIELDS,'invalid_config_contract')
    require(c['phase'] in ('shadow','armed','disarmed'),'invalid_phase')
    require(isinstance(c['commission_id'],str) and re.fullmatch('[0-9a-f]{32}',c['commission_id']),'invalid_commission_id')
    require(type(c['revision']) is int and c['revision']>0,'invalid_revision')
    for k in ('pump_reg','room_reg'): require(isinstance(c[k],str) and re.fullmatch('[0-9a-f]{32}',c[k]),'invalid_registry_id')
    require(c['pump_reg']!=c['room_reg'],'duplicate_registry_id')
    require(c['module_id']==MODULE,'owner_module_identity_changed')
    targets(c['mode'],c['comfort_c'],c['frost_c'])
    if keys==CONFIG_FIELDS:
        require(c['regulation_sensor'] in ('kitchen','hallway'),'invalid_regulation_sensor')
        number(c['hysteresis_c'],float(MIN_HYSTERESIS_C),float(MAX_HYSTERESIS_C),tenths=True)
        require(type(c['automation_enabled']) is bool,'invalid_automation_enabled')
        c={**c,'regulation':'selected_sensor'}
    else:
        c={**c,'regulation':'dual_kitchen_or_hallway_on_kitchen_off'}
    if c['phase']=='disarmed': return c
    modules=cloud.get('module_runtime_configurations')
    require(isinstance(modules,list),'runtime_modules_missing')
    exact=[m for m in modules if isinstance(m,dict) and m.get('module_key')=='individual_project']
    # DeviceModuleRuntimeConfiguration may omit the database module ID.
    # Cloud proves that exact ID in its scoped owner contract before saving.
    # If the runtime serializer supplies IDs, every supplied ID must agree.
    require(len(exact)==1 and exact[0].get('module_type')=='custom_project','individual_module_identity_changed')
    require(all(str(exact[0][k])==MODULE for k in ('module_id','installation_module_id','id') if exact[0].get(k) is not None),'individual_module_identity_changed')
    cfg=exact[0].get('configuration');require(isinstance(cfg,dict),'module_config_missing')
    mappings=cfg.get('schema_entity_bindings_v1');require(isinstance(mappings,dict),'schema_bindings_missing')
    pump=mappings.get('midea19-radiator-pump-switch');require(isinstance(pump,dict) and pump.get('entity_id')==PUMP and pump.get('transport')=='zigbee','pump_binding_changed')
    selected_room(mappings)
    refs={PUMP,PUMP_IEEE,c['pump_reg']}
    require(not has_ref({k:v for k,v in mappings.items() if k!='midea19-radiator-pump-switch'},refs),'competing_schema_binding')
    # F108 declared a passive duplicate radiator_pump record, separate from
    # the schema binding. Accept it ONLY with exact disabled control flags,
    # recognized scalar metadata and the same physical relay. Nothing else is
    # excluded from the competing-owner scan.
    extra={k:v for k,v in cfg.items() if k!='schema_entity_bindings_v1'}
    legacy=extra.get('radiator_pump')
    if 'radiator_pump' in extra:
        require(passive_radiator_binding(legacy,c),'legacy_radiator_pump_not_proven_passive')
        del extra['radiator_pump']
    # R3 production evidence: the original F108 alias is nested inside
    # midea_00019_v1. Exempt ONLY the exact passive radiator_pump record,
    # not the whole project configuration or its other subtrees.
    legacy_project=extra.get('midea_00019_v1')
    if isinstance(legacy_project,dict) and 'radiator_pump' in legacy_project:
        block=legacy_project['radiator_pump']
        require(isinstance(block,dict) and block.get('confirmed_entity_id')==PUMP
                and passive_radiator_binding(block,c),'nested_f108_radiator_pump_not_proven_passive')
        extra['midea_00019_v1']={k:v for k,v in legacy_project.items() if k!='radiator_pump'}
    require(not has_ref(extra,refs),'competing_module_configuration')
    require(not any(has_ref(m.get('configuration'),refs) for m in modules if isinstance(m,dict) and m is not exact[0]),'competing_module_configuration')
    require(not has_ref({k:v for k,v in settings.items() if k not in (KEY,'zigbee_device_names')},refs),'competing_device_settings')
    return c

def passive_radiator_binding(block,c):
    """F108 passive duplicate; no generic ignore and no active flag tolerated."""
    if not isinstance(block,dict):return False
    if block.get('command_enabled') is not False or block.get('autostart') is not False:return False
    expected={
        'entity_id':PUMP,'switch_entity_id':PUMP,'zigbee_entity_id':PUMP,'confirmed_entity_id':PUMP,
        'ieee':PUMP_IEEE,'device_ieee':PUMP_IEEE,'device_reg_id':c['pump_reg'],
        'transport':'zigbee','source':'zigbee','capability':'switch',
        'command_enabled':False,'autostart':False,'control_enabled':False,
        'enabled':False,
    }
    # The two F108 safety flags are mandatory; every extra key must be one of
    # these exact metadata values. In particular, no modes, rules, nested
    # settings, schedules, or alternate actuator may be silently ignored.
    # F171 R5: F108 production audit revealed these two historical proof
    # fields. They are informational, never commissioning/actuation authority.
    # Accept only a boolean proof flag or a short scalar installer annotation;
    # no embedded references, containers or additional arbitrary keys.
    refs={PUMP,PUMP_IEEE,c['pump_reg']}
    for k,v in block.items():
        if k=='binding_verified':
            if type(v) is not bool:return False
        elif k=='verified_by_installer':
            if type(v) is bool:continue
            if not (isinstance(v,str) and 0<len(v)<=128 and v.strip() and v.isprintable() and not has_ref(v,refs)):return False
        elif k not in expected or type(v) is not type(expected[k]) or v!=expected[k]:
            return False
    return True


def has_ref(x,refs):
    if isinstance(x,str): return x.lower().strip() in refs
    if isinstance(x,dict): return any(has_ref(k,refs) or has_ref(v,refs) for k,v in x.items())
    if isinstance(x,list): return any(has_ref(v,refs) for v in x)
    return False

def ha_read(ha,fn,reason,*args,**kwargs):
    # The real local HA adapter raises HomeAssistantApiError during Core/ZHA startup.
    # Convert only read failures; never mask uncertain service calls or bad identities.
    api_error=getattr(ha,'HomeAssistantApiError',None)
    try:
        return fn(*args,**kwargs)
    except OSError:
        raise Hold(reason) from None
    except Exception as exc:
        if isinstance(api_error,type) and isinstance(exc,api_error):
            raise Hold(reason) from None
        raise

def check_hardware(ha,c,room_entity=None):
    """Verify pump plus both residential indoor sensors. room_reg may be kitchen or hallway (legacy)."""
    devices=ha_read(ha,ha.get_zha_devices,'zigbee_inventory_unavailable')
    entries=ha_read(ha,ha.get_entity_registry_entries,'entity_registry_temporarily_unavailable')
    require(isinstance(devices,list) and isinstance(entries,list),'zigbee_inventory_unavailable')
    found_regs={}
    checklist=[(PUMP,PUMP_IEEE,('sonoff',),'ZBMINIR2'),(HALLWAY,HALLWAY_IEEE,('_tze284_9ern5sfh',),'TS0601'),(KITCHEN,KITCHEN_IEEE,('ewelink','sonoff'),'SNZB-02P')]
    for entity,ieee,allowed_manufacturers,model in checklist:
        ee=[e for e in entries if isinstance(e,dict) and e.get('entity_id')==entity]
        require(bool(ee),'entity_registry_temporarily_unavailable')
        require(len(ee)==1 and ee[0].get('platform')=='zha' and not ee[0].get('disabled_by'),'entity_registry_mismatch')
        reg=ee[0].get('device_id');require(isinstance(reg,str) and re.fullmatch('[0-9a-f]{32}',reg),'entity_registry_mismatch')
        dd=[d for d in devices if isinstance(d,dict) and str(d.get('ieee','')).lower()==ieee]
        require(bool(dd),'zigbee_device_temporarily_unavailable')
        require(len(dd)==1 and dd[0].get('device_reg_id')==reg,'zigbee_device_identity_mismatch')
        require(dd[0].get('available') is True,'zigbee_device_temporarily_unavailable')
        sig=dd[0].get('signature') or {}
        require(str(dd[0].get('manufacturer') or sig.get('manufacturer') or '').lower() in allowed_manufacturers and (dd[0].get('model') or sig.get('model'))==model,'zigbee_model_mismatch')
        if entity==PUMP:
            clusters=[str(x).lower() for ep in (sig.get('endpoints') or {}).values() if isinstance(ep,dict) for x in ep.get('input_clusters',[])]
            require(any(x in ('6','0x0006','0x6') for x in clusters),'onoff_cluster_not_verified')
            require(reg==c['pump_reg'],'entity_registry_mismatch')
        found_regs[entity]=reg
    require(c['room_reg'] in (found_regs[HALLWAY],found_regs[KITCHEN]),'entity_registry_mismatch')
    if room_entity in ROOM_SENSORS:
        require(c['room_reg']==found_regs[room_entity],'entity_registry_mismatch')
    states=ha_read(ha,ha.home_assistant_request,'automation_inventory_unavailable',path='/states')
    require(isinstance(states,list),'automation_inventory_unavailable')
    # Conservative ownership check, never disable other automations.
    for st in states:
        if isinstance(st,dict) and str(st.get('entity_id','')).startswith(('automation.','script.')):
            require(st.get('state')=='off','possible_competing_ha_automation')
    return found_regs

def stamp(s):
    require(isinstance(s,str),'measurement_time_missing')
    try: t=datetime.fromisoformat(s.replace('Z','+00:00'))
    except ValueError: raise Hold('measurement_time_invalid') from None
    require(t.tzinfo is not None,'measurement_time_missing_zone')
    return t.astimezone(timezone.utc)

def room_state(ha,now,room_entity=ROOM):
    s=ha_read(ha,ha.get_entity_state,'room_entity_unavailable',room_entity)
    require(isinstance(s,dict),'room_entity_unavailable')
    require(s.get('entity_id')==room_entity,'room_entity_mismatch')
    require(s.get('state') not in (None,'unknown','unavailable'),'room_measurement_unavailable')
    a=s.get('attributes');require(isinstance(a,dict) and a.get('device_class')=='temperature' and a.get('unit_of_measurement')=='°C','room_unit_invalid')
    t=stamp(s.get('last_reported') or s.get('last_updated'))
    require(0<=(now-t).total_seconds()<=ROOM_MAX_AGE,'room_measurement_stale')
    return float(number(s.get('state'),-20,60)),t.isoformat()

def relay_state(ha):
    s=ha_read(ha,ha.get_entity_state,'relay_state_unknown',PUMP);require(isinstance(s,dict) and s.get('entity_id')==PUMP and s.get('state') in ('on','off'),'relay_state_unknown')
    return s['state']=='on'

def host_boot_id():
    try:
        boot=BOOT_ID_PATH.read_text(encoding='ascii').strip().lower()
        return boot if re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',boot) else None
    except (OSError,ValueError):
        return None

def trusted_relay(prev):
    v=prev.get('last_verified_relay_on')
    if type(v) is bool:return v
    if prev.get('status')=='active' and prev.get('readback_verified') is True and type(prev.get('relay_on')) is bool:
        return prev['relay_on']
    return None

def restart_recheck(prev,boot):
    # No automatic clearing of a hard lock, interrupted write or unknown ownership.
    if prev.get('owns_relay') is not True or prev.get('locked') is True or type(trusted_relay(prev)) is not bool:
        return None
    prior=prev.get('host_boot_id')
    if boot and isinstance(prior,str) and prior!=boot:
        return {'cause':'host_reboot','boot_id':boot,'samples':0}
    old=prev.get('restart_recheck')
    if isinstance(old,dict) and old.get('boot_id')==boot and old.get('cause') in ('host_reboot','zigbee_rejoin'):
        if old.get('cause')=='zigbee_rejoin' or boot:
            return dict(old)
    if prev.get('reason') in TRANSIENT_REASONS:
        return {'cause':'zigbee_rejoin','boot_id':boot,'samples':0}
    return None

def confirm_recheck(s,c,actual,room_timestamp,now):
    r=s['restart_recheck']
    require(0<=(now-stamp(room_timestamp)).total_seconds()<=RESTART_ROOM_MAX_AGE,'restart_room_not_fresh')
    same=r.get('commission_id')==c['commission_id'] and r.get('revision')==c['revision']
    if same and r.get('samples',0)>0 and type(r.get('relay_on')) is bool:
        require(r['relay_on']==actual,'unexpected_external_relay_change')
    try:
        since=(now-stamp(r.get('last_ok_utc'))).total_seconds() if same else -1
        elapsed=(now-stamp(r.get('first_ok_utc'))).total_seconds() if same else -1
    except Hold:
        since=-1;elapsed=-1
    if same and r.get('samples',0)>0 and 0<since<=120 and elapsed>=0:
        r['samples']=min(RESTART_MIN_SAMPLES,r['samples']+1)
    else:
        r.update(commission_id=c['commission_id'],revision=c['revision'],relay_on=actual,first_ok_utc=now.isoformat(),samples=1)
        elapsed=0
    r['last_ok_utc']=now.isoformat()
    return r['samples']>=RESTART_MIN_SAMPLES and elapsed>=RESTART_SETTLE_SECONDS

def owner_claimed():
    return load_state(STATE_PATH).get('owns_relay') is True

def guarded_ha_request(fn):
    """Stack outside existing F114 decorator; retain F114 for 00015."""
    @functools.wraps(fn)
    def wrapped(*,path,method='GET',payload=None):
        if method.upper()=='GET' or not str(path).lstrip('/').startswith('services/'): return fn(path=path,method=method,payload=payload)
        try:
            from device_config import load_device_identity
            own=matches(load_device_identity())
        except Exception: own=owner_claimed()
        if not own:return fn(path=path,method=method,payload=payload)
        with _LOCK:
            if owner_claimed():
                p=payload if isinstance(payload,dict) else {}
                service=str(path).strip('/').split('/')
                if getattr(_LOCAL,'pump_write',False):
                    require(service in (['services','switch','turn_on'],['services','switch','turn_off']) and p=={'entity_id':PUMP},'local_write_scope')
                else:
                    state=load_state(STATE_PATH);refs={PUMP,PUMP_IEEE,state.get('pump_reg','')}
                    require(not has_ref(p,refs),'local_thermostat_owns_pump')
                    if len(service)>1 and service[1] in ('switch','light','homeassistant','group','script','automation'):
                        ents=p.get('entity_id');ents=[ents] if isinstance(ents,str) else ents
                        require(isinstance(ents,list) and bool(ents) and all(isinstance(x,str) and x.startswith(('switch.','light.')) and x not in refs for x in ents) and not set(p)&{'device_id','area_id','target','floor_id','label_id'},'indirect_service_owner_unknown')
            return fn(path=path,method=method,payload=payload)
    return wrapped

def follow_zone1(identity, desired_on):
    """Armed 00019 only: reuse F169 FC06 holding 0 bit 1 and its OFF guards."""
    try:
        from communication.midea_00019_power import follow_local_zone1, follow_ok
        result = follow_local_zone1(identity, desired_on)
        if isinstance(result, dict):
            result = dict(result)
            result['ok'] = follow_ok(result)
            return result
        return {'ok': False, 'phase': 'rejected', 'reason': 'invalid_follow_result', 'desired_on': desired_on}
    except Exception as exc:
        return {'ok': False, 'phase': 'rejected', 'reason': type(exc).__name__, 'desired_on': desired_on}


def zone1_summary(result):
    if not isinstance(result, dict):
        return {'ok': False, 'phase': 'rejected', 'reason': 'invalid_follow_result'}
    return {k: result.get(k) for k in ('ok', 'phase', 'reason', 'desired_on', 'before_word', 'after_word',
                                      'writes_attempted', 'physical_transition', 'readback_verified')}


def write_pump(ha, s, path, desired_on, wait, now):
    s['service_called'] = True
    s['locked'] = True
    atomic(path, s)  # latch before uncertain I/O, even after abrupt restart
    _LOCAL.pump_write = True
    try:
        ha.call_binary_power_output_service(entity_id=PUMP, desired_on=desired_on)
    finally:
        _LOCAL.pump_write = False
    for _ in range(12):
        s['relay_on'] = relay_state(ha)
        if s['relay_on'] == desired_on:
            break
        wait(.5)
    require(s['relay_on'] == desired_on, 'relay_readback_mismatch')
    s['last_relay_change_utc'] = now.isoformat()


def cycle(identity,cloud,ha,*,now=None,state_path=None,wait=time.sleep,boot_id=None,zone1_follow=None):
    if not matches(identity): return None
    now=now or datetime.now(timezone.utc);path=state_path or STATE_PATH
    with _LOCK:
        prev=load_state(path)
        boot=host_boot_id() if boot_id is None else boot_id
        s={'schema':1,'device_uuid':UUID,'site_id':SITE,'serial_number':SERIAL,'updated_utc':now.isoformat(),'phase':'uncommissioned','status':'hold','owns_relay':prev.get('owns_relay') is True,'locked':prev.get('locked') is True,'physical_control_active':False,'shadow_ready':False,'readback_verified':False,'service_called':False}
        if boot:s['host_boot_id']=boot
        elif isinstance(prev.get('host_boot_id'),str):s['host_boot_id']=prev['host_boot_id']
        verified=trusted_relay(prev)
        if type(verified) is bool:s['last_verified_relay_on']=verified
        if prev.get('locked') is True and isinstance(prev.get('latched_reason'),str):s['latched_reason']=prev['latched_reason']
        recheck=restart_recheck(prev,boot)
        if recheck is not None:s['restart_recheck']=recheck
        for key in ('commission_id','pump_reg','room_reg','relay_on','revision','mode','comfort_c','frost_c','regulation_sensor','hysteresis_c','automation_enabled','last_relay_change_utc','zone1_follow'):
            if key in prev:s[key]=prev[key]
        def done():atomic(path,s);return s
        try:
            c=config(identity,cloud)
            if c is None: s['reason']='no_settings';return done()
            selected_fields=('mode','comfort_c','frost_c')
            if c.get('regulation')=='selected_sensor':
                selected_fields=('mode','comfort_c','frost_c','regulation_sensor','hysteresis_c','automation_enabled')
            # Cloud disarm must release ownership even when commission_id / pump_reg /
            # room_reg already diverged (owned_identity_changed). Identity hold applies
            # only while Cloud is not disarmed. Replay 2026-12-20 00019: Cloud
            # disarmed+kitchen vs Agent hallway prev must drop owns_relay with no write.
            if c['phase']=='disarmed':
                s.update({k:c[k] for k in ('commission_id','revision','phase','mode','comfort_c','frost_c','pump_reg','room_reg')})
                if c.get('regulation')=='selected_sensor':
                    s.update(regulation_sensor=c['regulation_sensor'],hysteresis_c=float(c['hysteresis_c']),automation_enabled=c['automation_enabled'])
                for k in ('restart_recheck','latched_reason','last_verified_relay_on'):s.pop(k,None)
                s.update(status='disarmed',owns_relay=False,locked=False,reason='explicit_disarm_no_write');return done()
            if prev.get('owns_relay'):
                require(prev.get('commission_id')==c['commission_id'] and all(prev.get(k)==c[k] for k in ('pump_reg','room_reg')),'owned_identity_changed')
                require(type(prev.get('revision')) is int and c['revision']>=prev['revision'],'config_revision_rollback')
                if c['revision']==prev['revision']:
                    require(all(prev.get(k)==c[k] for k in selected_fields),'config_changed_without_revision')
            s.update({k:c[k] for k in ('commission_id','revision','phase','mode','comfort_c','frost_c','pump_reg','room_reg')})
            if c.get('regulation')=='selected_sensor':
                s.update(regulation_sensor=c['regulation_sensor'],hysteresis_c=float(c['hysteresis_c']),automation_enabled=c['automation_enabled'])
            require(not (prev.get('owns_relay') and prev.get('commission_id')!=c['commission_id']),'explicit_disarm_before_new_owner')
            # Dual residential sensors: optional admin mapping must not block OR kitchen|hallway regulation.
            mapped=room_from_cloud(cloud)
            # F175: room_reg must match the portal-selected sensor. Admin SEB midea19-room-temperature
            # is display metadata only and must not force entity_registry_mismatch when Fando picks hallway.
            if c.get('regulation')=='selected_sensor':
                hardware_room=KITCHEN if c['regulation_sensor']=='kitchen' else HALLWAY
            else:
                # Legacy dual: mapping edit alone cannot replace the commissioned room registry.
                hardware_room=mapped
            check_hardware(ha,c,hardware_room)
            actual=relay_state(ha);s['relay_on']=actual
            kitchen=hallway=None; kitchen_t=hallway_t=None; sensor_errors=[]
            for entity,slot in ((KITCHEN,'kitchen'),(HALLWAY,'hallway')):
                try:
                    value,ts=room_state(ha,now,entity)
                except Hold as exc:
                    sensor_errors.append(str(exc)); continue
                if slot=='kitchen': kitchen,kitchen_t=value,ts
                else: hallway,hallway_t=value,ts
            regulation=c.get('regulation')
            if regulation=='selected_sensor':
                selected_entity=KITCHEN if c['regulation_sensor']=='kitchen' else HALLWAY
                selected_c=kitchen if selected_entity==KITCHEN else hallway
                selected_t=kitchen_t if selected_entity==KITCHEN else hallway_t
                sensor_ok=selected_c is not None
                last_known=prev.get('room_c') if prev.get('room_entity')==selected_entity else None
                decision=decide_selected(c['mode'],c['comfort_c'],c['frost_c'],selected_c,actual,
                                         hysteresis_c=c['hysteresis_c'],sensor_ok=sensor_ok,last_known_c=last_known)
                primary_entity=selected_entity
                primary_c=selected_c if sensor_ok else decision.get('room_c')
                primary_t=selected_t if selected_t is not None else prev.get('room_observed_utc')
                if primary_t is None:primary_t=now.isoformat()
                s.update(kitchen_c=kitchen,hallway_c=hallway,kitchen_observed_utc=kitchen_t,hallway_observed_utc=hallway_t,
                         room_c=primary_c,room_observed_utc=primary_t,room_entity=primary_entity,
                         mapped_room_entity=mapped,regulation='selected_sensor',
                         sensor_ok=sensor_ok,fail_safe_reason=decision.get('fail_safe_reason'))
                s.update({k:decision[k] for k in ('target_c','on_at_c','off_at_c','desired_on','hysteresis_c')})
            else:
                require(kitchen is not None or hallway is not None,(sensor_errors[0] if sensor_errors else 'room_temperature_unavailable'))
                # Primary OFF authority and cloud-compatible room_* fields prefer kitchen.
                primary_entity=KITCHEN if kitchen is not None else HALLWAY
                primary_c=kitchen if kitchen is not None else hallway
                primary_t=kitchen_t if kitchen_t is not None else hallway_t
                s.update(kitchen_c=kitchen,hallway_c=hallway,kitchen_observed_utc=kitchen_t,hallway_observed_utc=hallway_t,
                         room_c=primary_c,room_observed_utc=primary_t,room_entity=primary_entity,
                         mapped_room_entity=mapped,regulation='dual_kitchen_or_hallway_on_kitchen_off')
                s.update(decide(c['mode'],c['comfort_c'],c['frost_c'],kitchen,hallway,actual))
            same=prev.get('commission_id')==c['commission_id']
            if c['phase']=='shadow':
                require(not prev.get('owns_relay'),'disarm_before_shadow')
                require(not (same and prev.get('locked')),'new_commission_id_required')
                for k in ('restart_recheck','latched_reason','last_verified_relay_on'):s.pop(k,None)
                s.update(status='shadow',locked=False,shadow_ready=True,readback_verified=True,reason='shadow_no_write');return done()
            require(same and not prev.get('locked'),'uncommissioned_or_latched_fault')
            require(prev.get('owns_relay') is True or (prev.get('phase')=='shadow' and prev.get('shadow_ready') is True and prev.get('revision')==c['revision'] and 0<=(now-stamp(prev.get('updated_utc'))).total_seconds()<=120),'fresh_matching_shadow_required')
            # Owner may disable automation without admin disarm; keep ownership, never write.
            if regulation=='selected_sensor' and c.get('automation_enabled') is False:
                s.update(status='automation_disabled',owns_relay=True,physical_control_active=False,readback_verified=True,
                         reason='automation_disabled_no_write',desired_on=actual)
                return done()
            prior_relay=verified if type(verified) is bool else prev.get('relay_on')
            recovery=s.get('restart_recheck')
            reboot_proven=isinstance(recovery,dict) and recovery.get('cause')=='host_reboot' and bool(boot) and recovery.get('boot_id')==boot
            # Manual / external change has priority: latch and stop writing until explicit recover.
            require(reboot_proven or not (prev.get('owns_relay') and type(prior_relay) is bool and prior_relay!=actual),'unexpected_external_relay_change')
            if recovery is not None:
                if not confirm_recheck(s,c,actual,primary_t,now):
                    s.update(status='recovering',reason='revalidating_'+recovery['cause'])
                    return done()
                s.pop('restart_recheck',None)
            if regulation=='selected_sensor':
                desired,dwell_reason=apply_min_dwell(s['desired_on'],actual,prev.get('last_relay_change_utc'),now)
                s['desired_on']=desired
                if dwell_reason:s['dwell_reason']=dwell_reason
                else:s.pop('dwell_reason',None)
            s['owns_relay']=True; s['status']='armed_checking';atomic(path,s)
            follower = follow_zone1 if zone1_follow is None else zone1_follow
            # ON: zone 1 first, then pump. OFF: pump first, then zone 1.
            # Never force zone 1 OFF; F169 guards may refuse and the next cycle retries.
            if s['desired_on']:
                zone = follower(identity, True)
                s['zone1_follow'] = zone1_summary(zone)
                if not (isinstance(zone, dict) and zone.get('ok') is True):
                    s['relay_on'] = actual
                    s.pop('restart_recheck', None)
                    s['last_verified_relay_on'] = actual
                    s.update(status='active', locked=False, physical_control_active=actual is True,
                             readback_verified=True, reason='zone1_on_pending')
                    return done()
                if not actual:
                    write_pump(ha, s, path, True, wait, now)
            else:
                if actual:
                    write_pump(ha, s, path, False, wait, now)
                zone = follower(identity, False)
                s['zone1_follow'] = zone1_summary(zone)
                if not (isinstance(zone, dict) and zone.get('ok') is True):
                    s.pop('restart_recheck', None)
                    s['last_verified_relay_on'] = s['relay_on']
                    s.update(status='active', locked=False, physical_control_active=True,
                             readback_verified=True, reason='zone1_off_pending')
                    return done()
            s.pop('restart_recheck',None);s.pop('latched_reason',None)
            s['last_verified_relay_on']=s['relay_on']
            s.update(status='active',locked=False,physical_control_active=True,readback_verified=True,reason='thermostat_active');return done()
        except Exception as exc:
            reason=str(exc) if isinstance(exc,Hold) else type(exc).__name__
            if s.get('service_called') or reason=='unexpected_external_relay_change':
                s['locked']=True;s['latched_reason']=reason
            if s['locked'] or reason not in TRANSIENT_REASONS:
                s.pop('restart_recheck',None)
            elif 'restart_recheck' in s:
                s['restart_recheck']['samples']=0
            # No blind switch on stale/unknown state; no replay of uncertain writes.
            if s['locked'] and s.get('latched_reason') and reason=='uncommissioned_or_latched_fault':reason='latched_'+s['latched_reason']
            status='locked' if s['locked'] else ('recovering' if reason in TRANSIENT_REASONS and s.get('owns_relay') else 'hold')
            s.update(status=status,physical_control_active=False,reason=reason);return done()

def get_local_status(identity):
    if not matches(identity):return None
    s=load_state(STATE_PATH)
    return s or None

def run_forever():
    from device_config import load_device_identity,load_cached_cloud_config
    import zigbee_manager as ha
    while True:
        try:
            identity=load_device_identity()
            if matches(identity):cycle(identity,load_cached_cloud_config(),ha)
        except Exception as exc:logging.warning('F171 00019 thermostat hold: %s',type(exc).__name__)
        time.sleep(POLL_SECONDS)
