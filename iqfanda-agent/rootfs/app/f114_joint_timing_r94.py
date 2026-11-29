"""Exact 00015 R92R1 correction: no extra mode-request delay.
Never authorizes hardware ownership or changes the immutable R92R1 receipt.
Independent equipment safety and original R70 journal/readback remain required.
"""
import hashlib,hmac,json,re
from datetime import datetime
from copy import deepcopy
from f114_aku_settings import IDENTITY
from f114_aku_pair_executor_r64 import check
import f114_tuv_local_r70 as r
KEY='f114_joint_timing_r94_v1'
DOMAIN=b'TNG-IQ-FANDA/00015/R94/mode-delay/v1\0'
COMMISSION='ac00678fc22a46dd8b5e86df83214cc6'
OLD={'min_on_s':36000,'min_off_s':18000}
NEW={'min_on_s':0,'min_off_s':0}
VERSION='0.1.187'
SCOPE='external_mode_requests_only_independent_equipment_protections_retained'

def canonical(x):return json.dumps(x,sort_keys=True,ensure_ascii=True,separators=(',',':'),allow_nan=False).encode('ascii')
def digest(x):return hashlib.sha256(canonical(x)).hexdigest()
def eligible(owner):
    c=r.coord.commission(owner)
    return c['commission_id']==COMMISSION and all(c[k]==v for k,v in OLD.items()) and c['independent_safety_verified'] is True

def path():return r.OWNER_PATH.with_name('f114-00015-r94-mode-delay-correction.json')

def validate(x,identity,owner,now,*,accept=False,cloud=None):
    check(r.matches(identity) and eligible(owner),'r94_owner_scope')
    check(type(x) is dict and set(x)=={'body','signature'},'r94_envelope_fields')
    b=x['body'];check(type(b) is dict and set(b)=={'identity','agent_version','commission_id','owner_sha256','old','new','scope','config_version','configuration_sha256','approved_utc','correction_id'},'r94_body_fields')
    check(b['identity']==IDENTITY and b['agent_version']==VERSION and b['commission_id']==COMMISSION and b['owner_sha256']==digest(owner),'r94_owner_mismatch')
    check(b['old']==OLD and b['new']==NEW and all(type(v) is int for v in b['new'].values()) and b['scope']==SCOPE,'r94_timing_scope')
    check(type(b['config_version']) is int and b['config_version']>0 and type(b['configuration_sha256']) is str and re.fullmatch('[0-9a-f]{64}',b['configuration_sha256']) and type(b['correction_id']) is str and re.fullmatch('[0-9a-f]{32}',b['correction_id']),'r94_revision_or_id')
    token=identity.get('device_token');sig=x['signature'];check(type(token) is str and len(token)>=32 and type(sig) is str and re.fullmatch('[0-9a-f]{64}',sig),'r94_signature_fields')
    check(hmac.compare_digest(hmac.new(token.encode('utf-8'),DOMAIN+canonical(b),hashlib.sha256).hexdigest(),sig),'r94_signature_invalid')
    if accept:
        from f114_joint_release_r72 import cloud_configuration
        cfg=cloud_configuration(cloud)
        check(cfg.get(KEY)==x and cloud.get('config_version')==b['config_version'] and digest({k:v for k,v in cfg.items() if k!=KEY})==b['configuration_sha256'],'r94_config_changed')
        stamp=datetime.fromisoformat(b['approved_utc'].replace('Z','+00:00'))
        check(stamp.tzinfo is not None and 0<=(now-stamp).total_seconds()<=1800,'r94_approval_expired')
    return deepcopy(b)

def correction(identity,cloud,ha):
    """Called under R72's shared lock AFTER original receipt validation.
    Return (effective_zero, newly_persisted). No relay command here.
    """
    from f114_joint_release_r72 import cloud_configuration,receipt_ok
    owner=r.load(r.OWNER_PATH)
    p=path()
    if p.exists() or p.is_symlink():
        check(p.is_file() and not p.is_symlink() and p.stat().st_size<=16384,'r94_invalid_local_record')
        record=json.loads(p.read_text(encoding='utf-8'))
        validate(record,identity,owner,r.clock())
        return True,False
    # No extra work for every other commission, including prior 185 owners.
    if not eligible(owner):return False,False
    cfg=cloud_configuration(cloud)
    if KEY not in cfg:return False,False
    x=cfg[KEY];validate(x,identity,owner,r.clock(),accept=True,cloud=cloud)
    from device_config import load_cached_cloud_config
    from f114_heating_circuit_local import get_local_status
    fresh=load_cached_cloud_config();validate(x,r.device_identity(),owner,r.clock(),accept=True,cloud=fresh)
    j=r.load(r.JOURNAL_PATH);before,_=r.coord.journal_valid(j,owner,r.clock())
    check(not r.legacy.local_claim() and r.legacy.RELEASE_ARM_ENABLED is False and r.aku_runtime.RELEASE_ARM_ENABLED is False,'r94_competing_owner')
    obs,detail=r.observed(identity,fresh,ha,get_local_status(identity),j,owner,r.clock())
    check(not obs.plan.fault and type(obs.plan.aku) is bool and type(obs.plan.tuv) is bool and obs.pairs==before and r.aku_runtime.read_pairs(ha)==before,'r94_readback_or_demand_changed')
    check(receipt_ok() and r.load(r.OWNER_PATH)==owner and r.load(r.JOURNAL_PATH)==j,'r94_local_owner_changed')
    validate(x,r.device_identity(),owner,r.clock(),accept=True,cloud=load_cached_cloud_config())
    r.legacy.durable(p,x)
    check(json.loads(p.read_text(encoding='utf-8'))==x,'r94_local_record_readback')
    return True,True
