"""F47 R127: exact model 00013, obtain OWON floor-temperature reading.

0.1.235: Zigbee battery probes often keep a stable last HA value for many
minutes without a new report. Prefer that online numeric HA state. An
uncached ZHA Temperature Measurement read (0x0402/0x0000) is optional and
must not discard a usable HA reading when the sleepy end-device times out
(`zha_zigbee_timeout`). Direct ZHA is only required when require_direct is
set or HA has no usable online value within the emergency fuse.
"""
from __future__ import annotations
from datetime import datetime,timezone
from math import isfinite
from typing import Callable,Any
import re

MODEL_UUID="014a0d23-d440-4131-abb4-28a860595043"
FLOOR="sensor.owon_ths317_et_4"
# Soft preference window (legacy diagnose threshold).
MAX_AGE_S=300
# Absolute fuse — same policy as R87 / mixer (0.1.235).
EMERGENCY_AGE_S=6*3600
MAX_FLOOR_C=43
ZCL_TEMPERATURE=0x0402
ZCL_MEASURED_VALUE=0x0000
_OFFLINE={"unavailable","unknown","","none","nan"}

class SensorNotFresh(RuntimeError):
    pass

def classify_ha_read_error(exc: Exception) -> str:
    """Only stable public error categories; NEVER forward exception messages.

    Home Assistant WebSocket errors may contain device and user information.
    This classifier emits no raw string, addresses or credentials.
    """
    if isinstance(exc, TimeoutError):
        return "zha_zigbee_timeout"
    normalized=str(exc).lower()[:8192]
    category="unknown_ha_error"
    rules=(
        ("ws_command_unknown",("unknown_command","unknown command",
                               "unknown websocket command","not a registered command")),
        ("ws_not_authorized",("unauthorized","not authorized",
                             "requires admin","permission denied","forbidden")),
        ("zha_integration_unavailable",("zha integration is not loaded",
                                        "zha integration not found","gateway not found")),
        ("zha_device_unavailable",("device not found","device is not available",
                                   "device unavailable","unknown device")),
        ("zha_cluster_missing",("cluster 1026 not found","cluster 0x0402 not found",
                                "cluster not found","unknown cluster")),
        ("zha_attribute_unsupported",("unsupported_attribute","unsupported attribute",
                                      "unsup_attribute","attribute not supported")),
        ("zha_zigbee_no_reply",("deliveryerror","failed to deliver",
                               "delivery failed","no route")),
        ("zha_zigbee_timeout",("timed out","timeout","deadline exceeded")),
        ("zha_read_failed",("failed to read attribute","failed to read from",
                            "readattributesresponse","read_attribute")),
        ("ws_internal_error",("internal_error","internal server error","server got itself")),
        ("ws_connection_failure",("websocket neni dostupny","connection closed",
                                   "connection refused","broken pipe")),
    )
    for name,patterns in rules:
        if any(p in normalized for p in patterns):
            category=name
            break
    return category


def _stop(reason:str):
    raise SensorNotFresh(reason)

def _age(record:dict)->float:
    """Freshest of last_reported / last_updated (seconds), or +inf."""
    best=float("inf")
    for key in ("last_reported","last_updated"):
        raw=record.get(key)
        if not isinstance(raw,str) or not raw:
            continue
        try:
            stamp=datetime.fromisoformat(raw.replace("Z","+00:00"))
            if stamp.tzinfo is None:
                continue
            age=(datetime.now(timezone.utc)-stamp).total_seconds()
        except (ValueError,TypeError):
            continue
        if age<-60:
            continue
        best=min(best,max(0.0,age))
    return best

def _num(raw:Any) -> float:
    try: value=float(raw)
    except (ValueError,TypeError) as exc: raise SensorNotFresh("floor_value_invalid") from exc
    if not isfinite(value) or not -10<value<MAX_FLOOR_C:
        _stop("floor_value_out_of_range")
    return value

def locate_sensor(*, device_id:str,devices:list[dict])->tuple[str,int]:
    if not isinstance(devices,list):
        _stop("zha_inventory_invalid")
    candidates=[]
    for d in devices:
        if not isinstance(d,dict):
            continue
        entities=d.get("entities") or []
        linked=d.get("device_reg_id")==device_id
        if not linked and isinstance(entities,list):
            linked=any(isinstance(ent,dict)
                       and ent.get("entity_id")==FLOOR
                       for ent in entities)
        if not linked:
            continue
        ieee=str(d.get("ieee") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{2}(?::[0-9a-f]{2}){7}",ieee):
            _stop("floor_zha_ieee_invalid")
        signature=d.get("signature") or {}
        eps=signature.get("endpoints") or {}
        if not isinstance(eps,dict):
            _stop("floor_zha_signature_missing")
        endpoints=[]
        for k,v in eps.items():
            if not isinstance(v,dict):
                continue
            clusters=set()
            for raw in v.get("input_clusters") or []:
                try:
                    clusters.add(int(raw,0) if isinstance(raw,str)
                                 and raw.lower().startswith("0x") else int(raw))
                except (TypeError,ValueError):
                    continue
            if ZCL_TEMPERATURE in clusters:
                try:
                    ep=int(k)
                    if ep>0:endpoints.append(ep)
                except (ValueError,TypeError):
                    pass
        if len(endpoints)!=1:
            _stop("floor_zha_temperature_endpoint_not_unique")
        candidates.append((ieee,endpoints[0]))
    if len(candidates)!=1:
        _stop("floor_zha_device_not_unique")
    return candidates[0]

def read(*,identity:dict,get_state:Callable[[str],dict],
         get_registry:Callable[[str],str|None],
         get_devices:Callable[[],list[dict]],
         read_cluster:Callable[[dict],Any],
         require_direct:bool=False)->dict:
    if identity.get("device_uuid")!=MODEL_UUID:
        _stop("wrong_model")
    record=get_state(FLOOR)
    if not isinstance(record,dict):
        _stop("floor_entity_missing")
    state_raw=str(record.get("state") or "").strip().lower()
    if state_raw in _OFFLINE:
        _stop("floor_entity_offline")
    original=_num(record.get("state"))
    age=_age(record)
    ha_usable=isfinite(age) and 0<=age<=EMERGENCY_AGE_S
    # Prefer HA when online and within the emergency fuse. Sleepy OWON often
    # times out on uncached ZHA reads while HA still holds a valid last value.
    if ha_usable and not require_direct:
        return {"temperature_c":original,"source":"ha_last_value",
                "reported_age_s":round(age,1),"fresh":True,"direct_read":False,
                "age_soft_exceeded":age>MAX_AGE_S}
    device_id=get_registry(FLOOR)
    if not isinstance(device_id,str) or not device_id:
        if ha_usable:
            return {"temperature_c":original,"source":"ha_last_value",
                    "reported_age_s":round(age,1),"fresh":True,"direct_read":False,
                    "age_soft_exceeded":age>MAX_AGE_S}
        _stop("floor_device_registry_missing")
    ieee,endpoint=locate_sensor(device_id=device_id,devices=get_devices())
    payload={"ieee":ieee,"endpoint_id":endpoint,"cluster_id":ZCL_TEMPERATURE,
             "cluster_type":"in","attribute":ZCL_MEASURED_VALUE}
    try:
        raw=read_cluster(payload)
    except Exception as exc:
        # Battery end-device timed out: keep usable HA last value.
        if ha_usable and not require_direct:
            return {"temperature_c":original,"source":"ha_last_value_after_zha_timeout",
                    "reported_age_s":round(age,1),"fresh":True,"direct_read":False,
                    "age_soft_exceeded":age>MAX_AGE_S,
                    "zha_error":classify_ha_read_error(exc)}
        raise SensorNotFresh("floor_zha_direct_read_"+type(exc).__name__+"_"+classify_ha_read_error(exc)) from exc
    if type(raw) not in (str,int):
        _stop("floor_zha_direct_read_invalid_response")
    try:centidegrees=int(str(raw).strip())
    except ValueError: _stop("floor_zha_direct_read_not_number")
    if centidegrees in (0x8000,-32768) or not -1000<centidegrees<MAX_FLOOR_C*100:
        _stop("floor_zha_direct_read_out_of_range")
    temp=centidegrees/100.0
    return {"temperature_c":temp,"source":"direct_zha_uncached",
            "reported_age_s":round(age,1) if isfinite(age) else None,
            "fresh":True,"direct_read":True,"temperature_endpoint":endpoint}

def safe_read(**kwargs)->dict:
    try:
        return read(**kwargs)
    except SensorNotFresh as exc:
        return {"fresh":False,"reason":str(exc),"direct_read":False}
    except Exception as exc:
        return {"fresh":False,"reason":"floor_read_"+type(exc).__name__,
                "direct_read":False}
