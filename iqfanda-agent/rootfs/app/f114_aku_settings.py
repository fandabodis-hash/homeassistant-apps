"""R57: shared, inert 00015 AKU settings contract. No hardware, network, or DB I/O."""
from copy import deepcopy
from hashlib import sha256
import json

IDENTITY={'serial_number':'F800711-TNG-00015','device_uuid':'ec77027b-fea4-464b-bb11-94ea790f2706','site_id':'d6c0186c-c781-4b4a-993a-90408cce4b7e','module_id':'301e87ea-9d94-465d-bad1-f6df3ed47100'}
KEY='f114_aku_draft_v1'
POINTS=tuple(range(-20,21,5))
# Technical envelope only. Commissioning MUST additionally validate actual equipment limits.
MIN_TARGET=5
MAX_TARGET=50

class Invalid(ValueError): pass

def default():
    return {'schema_version':1,'mode':None,'static_c':None,'curve_c':{str(x):None for x in POINTS},'hysteresis_c':None}

def integer(value,lo,hi):
    if value is None:return None
    if type(value) not in (int,float) or not lo<=value<=hi or int(value)!=value:
        raise Invalid('invalid_integer_or_range')
    return int(value)

def normalize(raw):
    if not isinstance(raw,dict) or set(raw)!=set(default()) or type(raw['schema_version']) is not int or raw['schema_version']!=1:
        raise Invalid('invalid_aku_contract')
    mode=raw['mode']
    if mode not in (None,'static','curve'):raise Invalid('invalid_mode')
    values=raw['curve_c']
    if not isinstance(values,dict) or set(values)!=set(default()['curve_c']):raise Invalid('nine_exact_curve_points_required')
    out={'schema_version':1,'mode':mode,'static_c':integer(raw['static_c'],MIN_TARGET,MAX_TARGET),'curve_c':{str(x):integer(values[str(x)],MIN_TARGET,MAX_TARGET) for x in POINTS},'hysteresis_c':integer(raw['hysteresis_c'],1,10)}
    if mode and out['hysteresis_c'] is None:raise Invalid('hysteresis_required')
    if mode=='static' and out['static_c'] is None:raise Invalid('static_target_required')
    if mode=='curve' and any(v is None for v in out['curve_c'].values()):raise Invalid('all_nine_curve_values_required')
    return out

def extract(module_config):
    if not isinstance(module_config,dict):raise Invalid('invalid_module')
    item=module_config.get(KEY)
    if item is None:return default()
    if not isinstance(item,dict) or set(item)!={'identity','draft'} or item['identity']!=IDENTITY:raise Invalid('foreign_aku_identity')
    return normalize(item['draft'])

def revision(draft):
    return sha256(json.dumps(normalize(draft),ensure_ascii=True,sort_keys=True,separators=(',',':'),allow_nan=False).encode('ascii')).hexdigest()

def save(module_config,expected,raw):
    if revision(extract(module_config))!=expected:raise Invalid('revision_mismatch')
    updated=deepcopy(module_config)
    d=normalize(raw)
    if d==extract(module_config):return updated
    updated[KEY]={'identity':dict(IDENTITY),'draft':d}
    return updated
