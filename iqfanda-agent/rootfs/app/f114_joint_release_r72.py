"""00015 only: single-process, explicit local commissioning of R70.
An installation/update is not permission to operate relays. No network I/O
except the existing local Home Assistant API via R70; no cloud command arms it.
"""
import hashlib
import json
import logging
import os
import time
from pathlib import Path

import f114_tuv_local_r70 as r70
from f114_aku_settings import IDENTITY
from f114_aku_pair_executor_r64 import Stop, check

VERSION = '0.1.185'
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
    check(type(x) is dict and set(x) == {'identity','agent_version','approved_by','approved_utc','physical_evidence_reference','approval'}, 'request_fields')
    check(x['identity'] == IDENTITY and x['agent_version'] == VERSION, 'request_identity_or_version')
    for k in ('approved_by','physical_evidence_reference'):
        check(type(x[k]) is str and 3 <= len(x[k].strip()) <= 512, 'request_evidence_missing')
    check(r70.shadow.age(x['approved_utc'], now) <= MAX_REQUEST_AGE, 'request_expired')
    r70.coord.commission(x['approval'])
    return x


def receipt_ok():
    try:
        c = r70.coord.commission(r70.load(r70.OWNER_PATH))
        x = r70.load(RECEIPT_PATH)
        return (type(x) is dict and set(x) == {'identity','agent_version','commission_id','approval_sha256','accepted_utc','physical_evidence_reference'} and x['identity'] == IDENTITY and x['agent_version'] == VERSION and x['commission_id'] == c['commission_id'] and x['approval_sha256'] == digest(c) and type(x['physical_evidence_reference']) is str and bool(x['physical_evidence_reference'].strip()) and r70.JOURNAL_PATH.is_file())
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
        check(installed_version() == VERSION, 'installed_version_mismatch')
        check(r70.legacy.RELEASE_ARM_ENABLED is False and r70.aku_runtime.RELEASE_ARM_ENABLED is False, 'legacy_writer_enabled')
        if r70.local_claim() or RECEIPT_PATH.exists() or USED_REQUEST_PATH.exists():
            with r70.shared_lock():
                if not receipt_ok():
                    return status('claim_without_valid_r72_receipt_requires_recovery')
                r70.RELEASE_ARM_ENABLED = True
                try:
                    return r70.cycle(identity,cloud,ha)
                finally:
                    r70.RELEASE_ARM_ENABLED = False
        prior = r70.get_local_status(identity)
        s = r70.cycle(identity,cloud,ha)
        if not REQUEST_PATH.exists():
            return s
        now = r70.clock()
        if not shadow_ready(prior,now) or not shadow_ready(s,now):
            return s
        with r70.shared_lock():
            check(not r70.local_claim() and not RECEIPT_PATH.exists() and not USED_REQUEST_PATH.exists(),'existing_claim_requires_recovery')
            request = read_request(r70.clock())
            from device_config import load_cached_cloud_config
            fresh = load_cached_cloud_config()
            # A live, independent local read is made again by commission_local.
            # An approval never defaults to true and cannot come from a portal draft.
            os.replace(REQUEST_PATH,USED_REQUEST_PATH)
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
            if r70.matches(identity):tick(identity,load_cached_cloud_config(),ha)
        except Exception as exc:
            logging.warning('F114 R72 local loop hold: %s',type(exc).__name__)
        time.sleep(r70.shadow.POLL_SECONDS)


def matches(identity):
    return r70.matches(identity)
