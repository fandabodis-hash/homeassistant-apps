"""F114 R63: 00015 local AKU runtime integration candidate, shadow only.
No HA service writes, no internet, no cloud dependency in the control cycle.
This source is not an authorization to operate the physical relay pair.
"""
from __future__ import annotations
from datetime import datetime, timezone
from pathlib import Path
import math
import time
import logging
from f114_aku_settings import IDENTITY, extract, revision

SENSOR = 'sensor.sonoff_snzb_02ld'
HEAT = ('switch.sonoff_mini_zbd', 'switch.sonoff_mini_zb2gs_spinac')
DHW = ('switch.sonoff_mini_zbd_2', 'switch.sonoff_mini_zb2gs_spinac_2')
PUMP = 'switch.sonoff_zbminir2'
STATUS_KEY = 'f114_aku_local_shadow_v1'
STATE_PATH = Path('/config/f114-aku-00015-shadow.json')
POLL_SECONDS = 15
SENSOR_MAX_AGE = 3600  # candidate limit; physical commissioning must approve
WEATHER_MAX_AGE = 7200
PAIR_HW = {
    HEAT[0]: ('7cad8e97e5a634ee7dc8371ee8ace021', 'b0:e8:e8:ff:fe:48:b6:32', 'MINI-ZBD'),
    HEAT[1]: ('45f6b1e2f8b6babef50f70a4326db16d', '18:69:0a:ff:fe:19:6c:02', 'MINI-ZB2GS'),
    DHW[0]: ('b11d6ce4ddc1ce0b9ade2b27465d52f1', 'b0:e8:e8:ff:fe:48:aa:a1', 'MINI-ZBD'),
    DHW[1]: ('45f6b1e2f8b6babef50f70a4326db16d', '18:69:0a:ff:fe:19:6c:02', 'MINI-ZB2GS'),
}
class Hold(ValueError): pass

def require(ok, reason):
    if not ok: raise Hold(reason)

def matches(identity):
    return isinstance(identity, dict) and all(identity.get(k)==IDENTITY[k] for k in ('device_uuid','site_id')) and all(not identity.get(k) or identity[k]==IDENTITY['serial_number'] for k in ('serial_number','device_serial_number'))

def finite(v, low, high):
    return type(v) in (int,float) and math.isfinite(v) and low <= v <= high

def age(stamp, now):
    require(isinstance(stamp,str),'timestamp_missing')
    dt = datetime.fromisoformat(stamp.replace('Z','+00:00'))
    require(dt.tzinfo is not None,'timestamp_without_timezone')
    sec=(now-dt).total_seconds()
    require(sec>=-10,'timestamp_future')
    return max(0,sec)

def target(draft, outdoor):
    # R58 settings are normalized by extract; R62 display calculation is identical.
    if draft['mode'] is None: return None, None, 'not_configured'
    if draft['mode']=='static': t=draft['static_c']; source='static'
    elif finite(outdoor,-80,65):
        x=max(-20,min(20,outdoor)); lo=math.floor(x/5)*5; hi=min(20,lo+5)
        a,b=draft['curve_c'][str(lo)],draft['curve_c'][str(hi)]
        t=a if lo==hi else a+(b-a)*(x-lo)/(hi-lo); source='curve'
    elif draft['static_c'] is not None: t=draft['static_c']; source='static_fallback'
    else: return None,None,'weather_unavailable'
    return t,t-draft['hysteresis_c'],source

def read_temperature(obj, now):
    require(isinstance(obj,dict) and obj.get('entity_id')==SENSOR,'buffer_identity')
    a=obj.get('attributes') or {}
    require(a.get('device_class')=='temperature' and a.get('unit_of_measurement')=='°C','buffer_unit')
    v=obj.get('state');require(type(v) in (int,float,str),'buffer_type')
    v=float(v);require(finite(v,-10,100),'buffer_range')
    sec=age(obj.get('last_reported') or obj.get('last_updated'),now)
    require(sec<=SENSOR_MAX_AGE,'buffer_stale')
    return v,round(sec)

def read_group(ha, group):
    values=[]
    for entity in group:
        obj=ha.get_entity_state(entity)
        require(isinstance(obj,dict) and obj.get('entity_id')==entity and obj.get('state') in ('on','off'),'unknown_relay:'+entity)
        values.append(obj['state']=='on')
    return values

def check_mapping(cfg):
    require(cfg.get('generation')==1 and type(cfg.get('generation')) is int,'generation')
    pts=cfg.get('f49_r28_optional_points_v1'); bindings=cfg.get('schema_entity_bindings_v1')
    require(isinstance(pts,dict) and isinstance(bindings,dict),'mapping_missing')
    roles=[('buffer_temperature','aku-temperature',SENSOR),('heating_switch','hp-heating-switch',HEAT[0]),('heating_switch_3','hp-heating-switch-3',HEAT[1]),('dhw_switch','hp-dhw-switch',DHW[0]),('dhw_switch_2','hp-dhw-switch-2',DHW[1]),('heating_pump_switch','heating-circulation-pump-state',PUMP)]
    for role, element, entity in roles:
        p=pts.get(role) or {}; b=bindings.get(element) or {}
        require(p.get('mode')=='entity' and p.get('entity_id')==entity and b.get('entity_id')==entity and b.get('transport')=='zigbee','mapping_changed:'+role)
    p=pts.get('heating_switch_2') or {};require(p.get('mode')=='none' and not p.get('entity_id'),'disabled_heating_2_changed')
    for role in ('dhw_switch_3','heating_pump_switch_2','heating_pump_switch_3'):
        p=pts.get(role) or {}; require(not p.get('entity_id'),'unexpected_output:'+role)
    expected={role:entity for role,_,entity in roles}; expected_native={el:entity for _,el,entity in roles}
    for role,v in pts.items():
        if isinstance(v,dict) and v.get('mode')=='entity' and v.get('entity_id') in (*HEAT,*DHW,PUMP):require(expected.get(role)==v.get('entity_id'),'duplicate_optional_output')
    for role,v in bindings.items():
        if isinstance(v,dict) and v.get('entity_id') in (*HEAT,*DHW,PUMP):
            require(expected_native.get(role)==v.get('entity_id') or (role=='hp-heating-switch-2' and v.get('entity_id')==PUMP),'duplicate_native_output')

def check_inventory(ha):
    entries=ha.get_entity_registry_entries(); devices=ha.get_zha_devices()
    require(isinstance(entries,list) and isinstance(devices,list),'registry_missing')
    for entity in (SENSOR,*HEAT,*DHW):
        reg=[r for r in entries if isinstance(r,dict) and r.get('entity_id')==entity]
        require(len(reg)==1 and reg[0].get('platform')=='zha' and not reg[0].get('disabled_by'),'registry_entity:'+entity)
        rid=reg[0].get('device_id');require(isinstance(rid,str) and rid,'registry_device:'+entity)
        dev=[d for d in devices if isinstance(d,dict) and d.get('device_reg_id')==rid]
        require(len(dev)==1 and dev[0].get('available') is True,'unavailable_device:'+entity)
        d=dev[0]; sig=d.get('signature') or {}; model=d.get('model') or sig.get('model'); manufacturer=d.get('manufacturer') or sig.get('manufacturer')
        require(str(manufacturer).lower()=='sonoff','manufacturer:'+entity)
        if entity==SENSOR:require(model=='SNZB-02LD','sensor_model')
        else:
            expected_id,ieee,expected_model=PAIR_HW[entity]
            require(rid==expected_id and str(d.get('ieee')).lower()==ieee and model==expected_model,'relay_registry_changed:'+entity)
    # The two channels of MINI-ZB2GS are deliberately not treated as one device output.
    # Physical contact polarity/interlock remain unverified by registry reads.

def season_and_weather(top_draft, status, now):
    season=top_draft.get('season_mode');outdoor=None;fallback=False
    if isinstance(status,dict) and status.get('identity')==IDENTITY:
        try:
            dt=age(status.get('updated_utc'),now); a=status.get('outdoor_age_s'); v=status.get('outdoor_c')
            if dt<=180 and finite(a,0,WEATHER_MAX_AGE) and dt+a<=WEATHER_MAX_AGE and finite(v,-80,65):outdoor=v
            fallback=(dt<=180 and status.get('outdoor_fallback_active') is True and status.get('room_error') is False and status.get('configuration_confirmed',True) is True)
        except (Hold,ValueError,TypeError,OverflowError):pass
    if season=='summer':return False,outdoor
    if season=='winter':return True,outdoor
    if season=='auto':
        lim=top_draft.get('outdoor_threshold_c')
        if outdoor is not None and finite(lim,5,30):return outdoor<lim,outdoor
        if fallback:return True,outdoor
    return None,outdoor

def decide(draft, *, buffer_c, outdoor, season_allowed, heat, dhw):
    t,start,source=target(draft,outdoor)
    out={'target_c':t,'start_c':start,'target_source':source,'desired_on':None,'reason':'hold'}
    def result(desired, reason):return {**out,'desired_on':desired,'reason':reason}
    if len(heat)!=2 or len(dhw)!=2 or any(type(x) is not bool for x in (*heat,*dhw)):return result(None,'unknown_relay')
    if heat[0]!=heat[1]:return result(None,'mixed_heating_pair')
    if dhw[0]!=dhw[1]:return result(None,'mixed_dhw_pair')
    if dhw[0]:return result(False,'dhw_priority')
    if season_allowed is False:return result(False,'season_block')
    if season_allowed is not True:return result(None,'season_unknown')
    if t is None:return result(None,source)
    if not finite(buffer_c,-10,100):return result(None,'buffer_invalid')
    if buffer_c>=t:return result(False,'target_reached')
    if buffer_c<=start:return result(True,'at_or_below_start')
    return result(heat[0],'deadband_keep_confirmed_pair')

def observation(identity, cloud, ha, *, now, top_status, top_draft):
    if not matches(identity):return None
    out={'identity':dict(IDENTITY),'updated_utc':now.isoformat(),'phase':'shadow','status':'hold','physical_control_active':False,'owns_relays':False,'service_called':False,'readback_verified':False,'shadow_ready':False,'desired_on':None,'reason':'not_checked'}
    try:
        require(isinstance(cloud,dict) and cloud.get('device_uuid')==IDENTITY['device_uuid'],'cache_identity')
        mods=[m for m in cloud.get('module_runtime_configurations',[]) if isinstance(m,dict) and m.get('module_key')=='heat_pump']
        require(len(mods)==1 and mods[0].get('module_type')=='heat_pump' and mods[0].get('status') in ('configuration','configured','verified'),'module_invalid')
        cfg=mods[0].get('configuration');require(isinstance(cfg,dict),'module_config_missing');check_mapping(cfg)
        d=extract(cfg);out['draft_sha256']=revision(d)
        if d['mode'] is None:out['reason']='not_configured';return out
        check_inventory(ha)
        heat=read_group(ha,HEAT);dhw=read_group(ha,DHW);out.update(heat_pair_on=heat,dhw_pair_on=dhw,readback_verified=heat[0]==heat[1] and dhw[0]==dhw[1])
        buffer_c,seconds=read_temperature(ha.get_entity_state(SENSOR),now);out.update(buffer_c=buffer_c,buffer_age_s=seconds)
        allowed,outdoor=season_and_weather(top_draft,top_status,now);out.update(outdoor_c=outdoor,season_allowed=allowed)
        out.update(decide(d,buffer_c=buffer_c,outdoor=outdoor,season_allowed=allowed,heat=heat,dhw=dhw))
        if out['desired_on'] is not None and out['readback_verified']:
            out.update(status='shadow',shadow_ready=True,proposed_pair=[out['desired_on']]*2)
        return out
    except Exception as e:
        out['reason']=str(e) if isinstance(e,Hold) else type(e).__name__;return out

def cycle(identity, cloud, ha, *, now=None, state_path=None):
    from f114_heating_circuit_local import config_parts,get_local_status,atomic
    if not matches(identity):return None
    now=now or datetime.now(timezone.utc)
    try:
        owner,top_draft=config_parts(identity,cloud)
        require(owner is not None and top_draft is not None,'existing_top_circuit_config_not_verified')
        s=observation(identity,cloud,ha,now=now,top_status=get_local_status(identity),top_draft=top_draft)
    except Exception as exc:
        s={'identity':dict(IDENTITY),'updated_utc':now.isoformat(),'phase':'shadow','status':'hold','reason':str(exc) if isinstance(exc,Hold) else type(exc).__name__,'desired_on':None,'physical_control_active':False,'owns_relays':False,'service_called':False,'shadow_ready':False,'readback_verified':False}
    atomic(state_path or STATE_PATH,s);return s

def get_local_status(identity):
    from f114_heating_circuit_local import load_json
    if not matches(identity):return None
    s=load_json(STATE_PATH)
    if s.get('identity')!=IDENTITY:return None
    return {k:v for k,v in s.items() if k in {'identity','updated_utc','phase','status','reason','desired_on','physical_control_active','owns_relays','service_called','readback_verified','shadow_ready','draft_sha256','heat_pair_on','dhw_pair_on','buffer_c','buffer_age_s','outdoor_c','season_allowed','target_c','start_c','target_source','proposed_pair'}}

def run_forever():
    from device_config import load_device_identity,load_cached_cloud_config
    import zigbee_manager as ha
    while True:
        try:
            identity=load_device_identity()
            if matches(identity):cycle(identity,load_cached_cloud_config(),ha)
        except Exception as exc:logging.warning('F114 R63 AKU shadow hold: %s',type(exc).__name__)
        time.sleep(POLL_SECONDS)
