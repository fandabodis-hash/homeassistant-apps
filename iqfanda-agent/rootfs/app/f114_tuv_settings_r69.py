"""00015-only TUV draft; pure settings, no I/O or permission to switch.
The two calendar groups and modes are a proposed UI contract, not a live config.
No thermal-disinfection target or timing is invented.
"""
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
import json
import re
from f114_aku_settings import IDENTITY

KEY = 'f114_tuv_draft_v1'
TZ = 'Europe/Prague'
GROUPS = ('weekday', 'weekend')
class Invalid(ValueError): pass

def number(value):
    if type(value) not in (int, float, Decimal): raise Invalid('number_required')
    try: n = Decimal(str(value))
    except (InvalidOperation, ValueError): raise Invalid('number_invalid') from None
    if not n.is_finite(): raise Invalid('number_invalid')
    return n

def temp(value):
    if value is None: return None
    n = number(value)
    # Broad schema envelope ONLY; live installation limits separately required.
    if not 5 <= n <= 90 or n*10 != (n*10).to_integral_value(): raise Invalid('temperature_invalid')
    return float(n)

def default():
    return {'schema_version':1, 'mode':'off', 'static_c':None, 'hysteresis_c':None,
            'timezone':TZ, 'week':{'weekday':[], 'weekend':[]}}

def normalize(raw):
    if type(raw) is not dict or set(raw)!=set(default()) or type(raw['schema_version']) is not int or raw['schema_version']!=1 or raw['timezone']!=TZ: raise Invalid('contract_invalid')
    mode=raw['mode']
    if mode not in ('off','static','schedule'): raise Invalid('mode_invalid')
    h=raw['hysteresis_c']
    if h is not None:
        h=number(h)
        if not Decimal('0.1')<=h<=10 or h*10!=(h*10).to_integral_value(): raise Invalid('hysteresis_invalid')
        h=float(h)
    static=temp(raw['static_c']); week=raw['week']
    if type(week) is not dict or set(week)!=set(GROUPS): raise Invalid('week_invalid')
    result={}
    for group in GROUPS:
        rows=week[group]
        if type(rows) is not list or len(rows)>24: raise Invalid('rows_invalid')
        seen=set(); out=[]
        for row in rows:
            if type(row) is not dict or set(row)!={'at','target_c'}: raise Invalid('row_invalid')
            at=row['at']
            if type(at) is not str or re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]',at) is None or at in seen: raise Invalid('time_invalid_or_duplicate')
            seen.add(at);out.append({'at':at,'target_c':temp(row['target_c'])})
        result[group]=sorted(out,key=lambda row:row['at'])
    if mode!='off' and h is None: raise Invalid('hysteresis_required')
    if mode=='static' and static is None: raise Invalid('static_required')
    if mode=='schedule' and any(not result[k] for k in GROUPS): raise Invalid('both_calendar_groups_required')
    return {'schema_version':1,'mode':mode,'static_c':static,'hysteresis_c':h,'timezone':TZ,'week':result}

def revision(draft):
    return sha256(json.dumps(normalize(draft),ensure_ascii=True,sort_keys=True,separators=(',',':'),allow_nan=False).encode('ascii')).hexdigest()

def extract(cfg):
    if type(cfg) is not dict: raise Invalid('module_invalid')
    item=cfg.get(KEY)
    if item is None: return default()
    if type(item) is not dict or set(item)!={'identity','draft'} or item['identity']!=IDENTITY: raise Invalid('foreign_identity')
    return normalize(item['draft'])

def save(cfg, expected, draft):
    if revision(extract(cfg))!=expected: raise Invalid('revision_mismatch')
    d=normalize(draft);updated=deepcopy(cfg)
    if d!=extract(cfg): updated[KEY]={'identity':dict(IDENTITY),'draft':d}
    return updated

def current_target(draft, now):
    d=normalize(draft)
    if d['mode']=='off':return None
    if d['mode']=='static':return d['static_c']
    if not isinstance(now,datetime) or now.tzinfo is None or now.utcoffset() is None: raise Invalid('time_not_aware')
    local=now.astimezone(ZoneInfo(TZ)); at=local.strftime('%H:%M')
    def rows(day):return d['week']['weekday' if day.weekday()<5 else 'weekend']
    eligible=[r for r in rows(local) if r['at']<=at]
    if eligible:return eligible[-1]['target_c']
    return rows(local-timedelta(days=1))[-1]['target_c']
