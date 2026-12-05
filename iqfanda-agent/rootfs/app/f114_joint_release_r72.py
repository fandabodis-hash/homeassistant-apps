"""00015 only: single-process, explicit local commissioning of R70.
An installation/update is not permission to operate relays. No network I/O
except the existing local Home Assistant API via R70. R91 accepts an exact,
authenticated one-time commissioning record via the existing cached config.
Cloud configuration alone cannot operate a relay; the local R72/R70 gates remain.
"""
import hashlib
import hmac
import re
import json
import logging
import os
import time
from pathlib import Path

import f114_tuv_local_r70 as r70
from f114_aku_settings import IDENTITY
from f114_aku_pair_executor_r64 import Stop, check

VERSION = '0.1.187'  # immutable R91/R94 approval/receipt protocol version
SUPPORTED_RUNTIME_VERSIONS = (VERSION, '0.1.188', '0.1.189', '0.1.190', '0.1.191', '0.1.192', '0.1.193', '0.1.194', '0.1.195', '0.1.196', '0.1.197', '0.1.198')
CLOUD_KEY = 'f114_joint_commission_r91_v1'
CLOUD_DOMAIN = b'TNG-IQ-FANDA/00015/R91/commission/v1\0'
MAX_CLOUD_AGE = 1800
REQUEST_PATH = Path('/config/f114-00015-r72-commission-request.json')
RECEIPT_PATH = r70.COMMISSION_RECEIPT_PATH
USED_REQUEST_PATH = Path('/config/f114-00015-r72-commission-request-consumed.json')
MAX_REQUEST_AGE = 86400


def installed_version():
    return Path(__file__).with_name('VERSION').read_text(encoding='utf-8').strip()


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def read_request(now):
    check(REQUEST_PATH.is_file() and not REQUEST_PATH.is_symlink() and REQUEST_PATH.stat().st_size <= 16384, 'local_request_invalid_file')
    x = json.loads(REQUEST_PATH.read_text(encoding='utf-8'))
    return validate_request(x, now)


def validate_request(x, now):
    check(type(x) is dict and set(x) == {'identity','agent_version','approved_by','approved_utc','physical_evidence_reference','approval'}, 'request_fields')
    check(x['identity'] == IDENTITY and x['agent_version'] == VERSION, 'request_identity_or_version')
    for k in ('approved_by','physical_evidence_reference'):
        check(type(x[k]) is str and 3 <= len(x[k].strip()) <= 512, 'request_evidence_missing')
    check(r70.shadow.age(x['approved_utc'], now) <= MAX_REQUEST_AGE, 'request_expired')
    r70.coord.commission(x['approval'])
    return x



def cloud_configuration(cloud):
    check(type(cloud) is dict and cloud.get('device_uuid') == IDENTITY['device_uuid'], 'r91_cloud_identity')
    mods = cloud.get('module_runtime_configurations')
    check(type(mods) is list, 'r91_modules_missing')
    hp = [m for m in mods if type(m) is dict and m.get('module_key') == 'heat_pump']
    check(len(hp) == 1 and type(hp[0].get('configuration')) is dict, 'r91_hp_module_missing')
    for k in ('module_id', 'installation_module_id', 'id'):
        if hp[0].get(k) is not None:
            check(str(hp[0][k]) == IDENTITY['module_id'], 'r91_module_identity')
    return hp[0]['configuration']


def signed_bytes(body):
    return CLOUD_DOMAIN + json.dumps(body, sort_keys=True, ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode('ascii')


def cloud_request(identity, cloud, now):
    # This is the same cached authenticated device configuration used by R54.
    # A client draft, untrusted JSON, or an old cache cannot create approval.
    check(r70.matches(identity), 'r91_foreign_device')
    cfg = cloud_configuration(cloud)
    if CLOUD_KEY not in cfg:
        return None
    x = cfg[CLOUD_KEY]
    check(type(x) is dict and set(x) == {'request','config_version','configuration_sha256','signature'}, 'r91_envelope_fields')
    body = {k:x[k] for k in ('request','config_version','configuration_sha256')}
    check(type(x['config_version']) is int and x['config_version'] > 0 and type(cloud.get('config_version')) is int and x['config_version'] == cloud['config_version'], 'r91_config_revision')
    check(x['configuration_sha256'] == digest({k:v for k,v in cfg.items() if k != CLOUD_KEY}), 'r91_configuration_changed')
    check(type(x['signature']) is str and re.fullmatch('[0-9a-f]{64}', x['signature']), 'r91_signature_format')
    token = identity.get('device_token')
    check(type(token) is str and len(token) >= 32, 'r91_device_credential_missing')
    expected = hmac.new(token.encode('utf-8'), signed_bytes(body), hashlib.sha256).hexdigest()
    check(hmac.compare_digest(expected, x['signature']), 'r91_signature_invalid')
    request = validate_request(x['request'], now)
    check(r70.shadow.age(request['approved_utc'], now) <= MAX_CLOUD_AGE, 'r91_approval_expired')
    return request


def receipt_ok():
    try:
        c = r70.coord.commission(r70.load(r70.OWNER_PATH))
        x = r70.load(RECEIPT_PATH)
        return (type(x) is dict and set(x) == {'identity','agent_version','commission_id','approval_sha256','accepted_utc','physical_evidence_reference'} and x['identity'] == IDENTITY and x['agent_version'] in ('0.1.185', '0.1.186', VERSION) and x['commission_id'] == c['commission_id'] and x['approval_sha256'] == digest(c) and type(x['physical_evidence_reference']) is str and bool(x['physical_evidence_reference'].strip()) and r70.JOURNAL_PATH.is_file())
    except Exception:
        return False


def status(reason, **fields):
    x = {'identity':dict(IDENTITY), 'updated_utc':r70.clock().isoformat(), 'physical_control_active':False, 'release_arm_enabled':False, 'writes':0, 'status':'hold', 'reason':reason, **fields}
    r70.legacy.durable(r70.STATUS_PATH,x)
    return x


def shadow_ready(s, now):
    try:
        return (isinstance(s,dict) and s.get('identity') == IDENTITY and s.get('status') == 'shadow' and s.get('physical_control_active') is False and s.get('fault') is False and type(s.get('aku_demand')) is bool and type(s.get('tuv_demand')) is bool and r70.coord.stable(r70.coord.read_pairs(lambda:s.get('pairs'))) and r70.shadow.age(s.get('updated_utc'),now)<=180)
    except Exception:
        return False


def tick(identity, cloud, ha):
    if not r70.matches(identity):
        return None
    # Only the claimed or commissioning path needs the shared write lock.
    # Ordinary shadow reads must not delay the existing room-pump loop.
    r70.RELEASE_ARM_ENABLED = False
    try:
        check(installed_version() in SUPPORTED_RUNTIME_VERSIONS, 'installed_version_mismatch')
        check(r70.legacy.RELEASE_ARM_ENABLED is False and r70.aku_runtime.RELEASE_ARM_ENABLED is False, 'legacy_writer_enabled')
        if r70.local_claim() or RECEIPT_PATH.exists() or USED_REQUEST_PATH.exists():
            with r70.shared_lock():
                if not receipt_ok():
                    return status('claim_without_valid_r72_receipt_requires_recovery')
                from f114_joint_timing_r94 import correction
                zero,newly=correction(identity,cloud,ha)
                if newly:
                    return status('r94_timing_corrected_no_relay_write',status='timing_corrected',effective_min_on_s=0,effective_min_off_s=0)
                r70.RELEASE_ARM_ENABLED = True
                try:
                    return r70.cycle(identity,cloud,ha,mode_delay_zero=True) if zero else r70.cycle(identity,cloud,ha)
                finally:
                    r70.RELEASE_ARM_ENABLED = False
        prior = r70.get_local_status(identity)
        s = r70.cycle(identity,cloud,ha)
        # Local approval is still supported. The R91 transport only stages
        # an authenticated record; never enables control directly.
        cfg = cloud_configuration(cloud) if not REQUEST_PATH.exists() and s.get('status') == 'shadow' else {}
        from_cloud = not REQUEST_PATH.exists() and CLOUD_KEY in cfg
        if not REQUEST_PATH.exists() and not from_cloud:
            return s
        now = r70.clock()
        if not shadow_ready(prior,now) or not shadow_ready(s,now):
            return s
        with r70.shared_lock():
            check(not r70.local_claim() and not RECEIPT_PATH.exists() and not USED_REQUEST_PATH.exists(),'existing_claim_requires_recovery')
            from device_config import load_cached_cloud_config
            fresh = load_cached_cloud_config()
            # Revalidate signed cloud approval using a freshly loaded cache and
            # device identity. It is a one-shot request, never a relay command.
            if from_cloud:
                check(not REQUEST_PATH.exists() and not REQUEST_PATH.is_symlink(), 'r91_local_request_conflict')
                request = cloud_request(identity, cloud, r70.clock())
                check(request is not None and cloud_request(r70.device_identity(), fresh, r70.clock()) == request, 'r91_approval_changed')
                r70.legacy.durable(USED_REQUEST_PATH, request)
            else:
                request = read_request(r70.clock())
                os.replace(REQUEST_PATH,USED_REQUEST_PATH)
            # A live independent read is repeated by commission_local. The
            # consumed request must persist before creating the local owner.
            check(digest(json.loads(USED_REQUEST_PATH.read_text(encoding='utf-8')))==digest(request),'request_changed_during_acceptance')
            r70.RELEASE_ARM_ENABLED = True
            try:
                result = r70.commission_local(identity,fresh,ha,request['approval'])
                check(result.get('status')=='commissioned_no_relay_write','commission_not_confirmed')
                receipt={'identity':dict(IDENTITY),'agent_version':VERSION,'commission_id':request['approval']['commission_id'],'approval_sha256':digest(request['approval']),'accepted_utc':r70.clock().isoformat(),'physical_evidence_reference':request['physical_evidence_reference']}
                r70.legacy.durable(RECEIPT_PATH,receipt)
                # Claim/receipt survive restart. Never replay an approval or send an
                # actuator command in the commissioning cycle itself.
                return status('commissioned_no_relay_write',status='commissioned',pairs=result['pairs'])
            finally:
                r70.RELEASE_ARM_ENABLED = False
    except Exception as e:
        return status(str(e) if isinstance(e,(Stop,ValueError)) else type(e).__name__)


def run_forever():
    from device_config import load_cached_cloud_config
    import zigbee_manager as ha
    while True:
        try:
            identity=r70.device_identity()
            if r70.matches(identity):
                from f114_startup_r198 import run_cycle
                run_cycle("joint",tick,identity,load_cached_cloud_config(),ha)
        except Exception as exc:
            logging.warning('F114 R72 local loop hold: %s',type(exc).__name__)
        time.sleep(r70.shadow.POLL_SECONDS)


def matches(identity):
    return r70.matches(identity)
