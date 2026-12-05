"""00015 only: re-establish existing authorized journals after a real boot.
No device commands, authorization creation, sensor fabrication or relay writes.
The original heating and R70 priority controllers remain the only writers.
A narrowly bounded one-shot migration is included only for the documented
2026-12-05 00015 outage; all other existing locks require service.
Installation of this pilot release is a separate explicit operator decision.
"""
from __future__ import annotations
import hashlib, json, os, re, stat, time
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from pathlib import Path

IDENTITY = {'serial_number':'F800711-TNG-00015','device_uuid':'ec77027b-fea4-464b-bb11-94ea790f2706','site_id':'d6c0186c-c781-4b4a-993a-90408cce4b7e','module_id':'301e87ea-9d94-465d-bad1-f6df3ed47100'}
JOINT_COMMISSION='ac00678fc22a46dd8b5e86df83214cc6'
# Incident audit: 2026-12-05 12:38:02Z heartbeat, /proc/uptime 1156 s.
# Fixed migration scope; not editable from portal or generic cloud settings.
INCIDENT_ID='e4ffbfc0057f4e3f8d70d2c3c4dbb150'
INCIDENT_BOOT_MIN=datetime(2026,12,5,12,16,tzinfo=timezone.utc)
INCIDENT_BOOT_MAX=datetime(2026,12,5,12,22,tzinfo=timezone.utc)
INCIDENT_AUDIT_END=datetime(2026,12,5,12,40,tzinfo=timezone.utc)
INCIDENT_EXPIRES=datetime(2026,12,6,0,0,tzinfo=timezone.utc)
STATUS_KEY='f114_power_restore_status_v1'
LEDGER=Path('/config/f114-00015-power-recovery-v1.json')
STATUS=Path('/config/f114-00015-power-recovery-status-v1.json')
BACKUP=Path('/config/f114-00015-power-recovery-before-v1.json')
WAIT_SECONDS=15
MAX_SAMPLE_GAP=120
HEX32=re.compile(r'[a-f0-9]{32}')
HEX64=re.compile(r'[a-f0-9]{64}')
BOOT_RE=re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
PAIR=('switch.sonoff_mini_zbd','switch.sonoff_mini_zb2gs_spinac','switch.sonoff_mini_zbd_2','switch.sonoff_mini_zb2gs_spinac_2')
PUMP='switch.sonoff_zbminir2'
SENSORS=('sensor.ewelink_snzb_02p_teplota','sensor.sonoff_snzb_02ld','sensor.sonoff_snzb_02ld_2')
class Hold(RuntimeError): pass

def require(ok, reason):
    if not ok: raise Hold(reason)

def canonical(x):return json.dumps(x,sort_keys=True,ensure_ascii=True,separators=(',',':'),allow_nan=False).encode('ascii')
def digest(x):return hashlib.sha256(canonical(x)).hexdigest()
def stamp(x):
    require(isinstance(x,str),'timestamp_missing')
    d=datetime.fromisoformat(x.replace('Z','+00:00'))
    require(d.tzinfo is not None,'timestamp_not_aware');return d.astimezone(timezone.utc)
def utc():return datetime.now(timezone.utc)
def exact(i):
    return isinstance(i,dict) and all(str(i.get(k))==IDENTITY[k] for k in ('device_uuid','site_id')) and all(not i.get(k) or i[k]==IDENTITY['serial_number'] for k in ('serial_number','device_serial_number'))
def boot_info(now):
    boot=Path('/proc/sys/kernel/random/boot_id').read_text(encoding='ascii').strip()
    require(BOOT_RE.fullmatch(boot) is not None,'boot_id_unavailable')
    uptime=float(Path('/proc/uptime').read_text(encoding='ascii').split()[0])
    require(0<=uptime<10**9,'uptime_invalid')
    return boot,now-timedelta(seconds=uptime)

def stable_pairs(p):
    return type(p) is dict and set(p)==set(PAIR) and all(type(v) is bool for v in p.values()) and p[PAIR[0]]==p[PAIR[1]] and p[PAIR[2]]==p[PAIR[3]] and not(p[PAIR[0]] and p[PAIR[2]])
def read_private(path):
    # Reject symlinks, hardlinks and oversized or writable-by-other files.
    if not path.exists() and not path.is_symlink():return None
    fd=os.open(path,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0))
    try:
        s=os.fstat(fd); require(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_size<=131072 and s.st_uid==os.geteuid() and not(s.st_mode&0o077),'recovery_file_unsafe')
        def unique(rows):
            d={}
            for k,v in rows:
                require(k not in d,'duplicate_json_key');d[k]=v
            return d
        with os.fdopen(fd,'r',encoding='utf-8',closefd=False) as f:return json.load(f,object_pairs_hook=unique)
    finally:os.close(fd)

def incident_window(now,boot_start):
    return INCIDENT_BOOT_MIN<=boot_start<=INCIDENT_BOOT_MAX and boot_start<=now<=INCIDENT_EXPIRES


def incident_eligible(now,boot_start,top,journal,owner,joint):
    try:
        lock_time=stamp(journal.get('updated_utc'))
    except (Hold,TypeError,ValueError,AttributeError):return False
    if not boot_start-timedelta(seconds=2)<=lock_time<=INCIDENT_AUDIT_END:return False
    # The recovered room pump need not be switched off. Only an old joint
    # journal with the exact non-pending mismatch fault can be migrated.
    return (incident_window(now,boot_start) and top_healthy(top,owner)
            and joint.get('commission_id')==JOINT_COMMISSION
            and isinstance(journal,dict) and journal.get('identity')==IDENTITY
            and journal.get('commission_id')==JOINT_COMMISSION
            and journal.get('phase')=='locked' and journal.get('locked') is True
            and journal.get('reason')=='unexpected_or_mixed_feedback'
            and not any(k in journal for k in ('pending_group','desired_on','expected_before')))

def verify_relay(obj,e,now,boot_start):
    require(type(obj) is dict and obj.get('entity_id')==e and obj.get('state') in ('on','off'),'unknown_relay')
    t=stamp(obj.get('last_reported') or obj.get('last_updated'))
    require(boot_start-timedelta(seconds=2)<=t<=now+timedelta(seconds=5) and (now-t).total_seconds()<=3600,'relay_feedback_not_postboot')
    return obj['state']=='on'

def verify_sensor(obj,e,now,boot_start,maxage):
    require(type(obj) is dict and obj.get('entity_id')==e,'sensor_identity')
    attrs=obj.get('attributes') or {};require(attrs.get('device_class')=='temperature' and attrs.get('unit_of_measurement')=='°C','sensor_unit')
    require(type(obj.get('state')) in (int,float,str),'sensor_value');v=float(obj['state'])
    require((-20 if e==SENSORS[0] else -10)<=v<=(60 if e==SENSORS[0] else 100),'sensor_value')
    t=stamp(obj.get('last_reported') or obj.get('last_updated'))
    require(boot_start-timedelta(seconds=2)<=t<=now and (now-t).total_seconds()<=maxage,'sensor_stale_or_preboot')
    return v

def top_healthy(t,o):
    return isinstance(t,dict) and t.get('identity')==IDENTITY and t.get('commission_id')==o['commission_id'] and t.get('phase')=='armed' and t.get('status')=='active' and t.get('owns_relay') is True and t.get('locked') is False and t.get('physical_control_active') is True and t.get('readback_verified') is True and type(t.get('relay_on')) is bool

def joint_healthy(j,c):
    return isinstance(j,dict) and j.get('identity')==IDENTITY and j.get('commission_id')==c['commission_id'] and j.get('phase')=='confirmed' and j.get('locked') is False and stable_pairs(j.get('pairs')) and all(type(j.get(k)) is bool for k in ('aku_demand','tuv_demand')) and not any(k in j for k in ('pending_group','desired_on','expected_before'))

def make_plan(top,journal,owner,joint,actual,manual,now):
    """Pure. Reconcile only safe, confirmed feedback. No changes to owner/receipt."""
    require(type(actual) is dict and set(actual)==set(PAIR)|{PUMP} and all(type(v) is bool for v in actual.values()),'feedback_unknown')
    pairs={k:actual[k] for k in PAIR};require(stable_pairs(pairs),'mixed_or_both_groups_on')
    require(top.get('identity')==IDENTITY and top.get('commission_id')==owner['commission_id'] and top.get('owns_relay') is True and top.get('phase')=='armed','top_original_claim_missing')
    require(journal.get('identity')==IDENTITY and journal.get('commission_id')==joint['commission_id'] and stable_pairs(journal.get('pairs')) and all(type(journal.get(k)) is bool for k in ('aku_demand','tuv_demand')),'joint_original_claim_invalid')
    top_ok=top_healthy(top,owner);joint_ok=joint_healthy(journal,joint)
    if not manual:
        require(top_ok and joint_ok,'preexisting_fault_requires_explicit_recovery')
    else:
        require(top_ok and top.get('relay_on') is actual[PUMP],'incident_top_must_already_be_recovered')
        require(not joint_ok and journal.get('locked') is True and journal.get('phase')=='locked'
                and journal.get('reason')=='unexpected_or_mixed_feedback'
                and not any(k in journal for k in ('pending_group','desired_on','expected_before')),
                'incident_joint_fault_not_recoverable')
    # For a changed output (or clearing a lock) require it to be OFF. Never
    # adopt an unexpected ON, mixed group or in-flight partial transition.
    change_top=not top_ok or top.get('relay_on') is not actual[PUMP]
    change_joint=not joint_ok or journal['pairs']!=pairs
    if change_top:require(actual[PUMP] is False,'unexpected_pump_on')
    if change_joint:require(not any(pairs.values()),'unexpected_heat_group_on')
    new_top=deepcopy(top);new_joint=deepcopy(journal)
    if change_top:
        # Do not mark active or claim a command occurred. Existing ownership
        # already exists; the next original top cycle revalidates and decides.
        new_top.update(locked=False,relay_on=False,physical_control_active=False,readback_verified=True,service_called=False,status='recovered_pending_cycle',reason='power_restore_readback_reconciled',shadow_ready=False,updated_utc=now.isoformat())
    if change_joint:
        new_joint.update(phase='confirmed',locked=False,pairs=pairs,last_transition_utc=now.isoformat(),updated_utc=now.isoformat())
        new_joint.pop('reason',None)
        # Preserve both logical demands. Normal R70 independently re-evaluates
        # all measurements; the original minimum times remain authoritative.
    return new_top,new_joint


def ledger_valid(x):
    require(type(x) is dict and x.get('identity')==IDENTITY and x.get('schema')==1 and x.get('phase') in ('ready','intent') and type(x.get('boot_id')) is str and BOOT_RE.fullmatch(x['boot_id']) and all(type(x.get(k)) is str and HEX64.fullmatch(x[k]) for k in ('top_owner_sha','joint_owner_sha')),'ledger_contract')
    ids=x.get('consumed');require(type(ids) is list and len(ids)<=256 and len(set(ids))==len(ids) and all(type(i) is str and HEX32.fullmatch(i) for i in ids),'ledger_consumed')
    return x

class Recovery:
    def __init__(self):self.pending_sample=None
    def twice(self,key,actual,monotonic):
        s=self.pending_sample
        if s is None or s[0]!=key or s[1]!=actual or monotonic-s[2]>MAX_SAMPLE_GAP or monotonic<s[2]:
            self.pending_sample=(key,deepcopy(actual),monotonic);return False
        return monotonic-s[2]>=WAIT_SECONDS
    def reset(self):self.pending_sample=None

COORDINATOR=Recovery()

def publish(r,reason,**kw):
    r.legacy.durable(STATUS,{'identity':IDENTITY,'updated_utc':utc().isoformat(),'reason':reason,'recovery_writes_relays':False,**kw})

def current_status(identity):
    if not exact(identity):return None
    try:
        s=read_private(STATUS);return s if isinstance(s,dict) and s.get('identity')==IDENTITY else None
    except Exception:return None

def installed():
    from f114_joint_release_r72 import installed_version
    return installed_version()

def snapshot(identity,cloud,ha,top,r,release,now,boot_start):
    owner,draft=top.config_parts(identity,cloud)
    require(owner is not None and owner['phase']=='armed','existing_heating_authorization_required')
    require(release.receipt_ok() and not r.legacy.local_claim() and r.legacy.RELEASE_ARM_ENABLED is False and r.aku_runtime.RELEASE_ARM_ENABLED is False,'existing_joint_receipt_or_owner_invalid')
    joint=r.coord.commission(r.load(r.OWNER_PATH));require(joint['commission_id']==JOINT_COMMISSION,'joint_commission_changed')
    r.drafts(identity,cloud)
    top.check_hardware(ha,require_room_online=True);r.shadow.check_inventory(ha);r.aku_runtime.check_sensor_pin(ha);r.check_tuv_sensor(ha);r.aku_runtime.check_no_ha_owners(ha)
    require(getattr(ha.home_assistant_request,'__f114_r70_guard__',False) is True,'original_guard_missing')
    maxage=min(3600,joint['sensor_max_age_s'])
    for e in SENSORS:verify_sensor(ha.get_entity_state(e),e,now,boot_start,maxage)
    actual={e:verify_relay(ha.get_entity_state(e),e,now,boot_start) for e in (*PAIR,PUMP)}
    require(stable_pairs({e:actual[e] for e in PAIR}),'mixed_or_both_groups_on')
    require(r.aku_runtime.read_pairs(ha)=={e:actual[e] for e in PAIR} and top.relay_state(ha.get_entity_state(PUMP)) is actual[PUMP],'feedback_changed')
    return owner,joint,actual

def ready(boot,owner,joint,consumed):return {'schema':1,'identity':dict(IDENTITY),'phase':'ready','boot_id':boot,'top_owner_sha':digest(owner),'joint_owner_sha':digest(joint),'consumed':list(consumed)}

def precycle(identity,cloud,ha,top,r,release):
    """Run within original shared lock, before either original controller."""
    if not exact(identity) or installed()!='0.1.197':return True
    now=utc();boot,boot_start=boot_info(now)
    ledger=read_private(LEDGER)
    if ledger is not None:ledger_valid(ledger)
    consumed=[] if ledger is None else ledger['consumed']
    intent=ledger is not None and ledger['phase']=='intent'
    reboot=ledger is not None and ledger['boot_id']!=boot
    migration_possible=ledger is None and incident_window(now,boot_start)
    # Do not impose new owner or sensor requirements during ordinary cycles.
    if not (intent or reboot or migration_possible):return True
    if not r.local_claim():
        require(not intent,'recovery_intent_owner_missing')
        return True
    owner,draft=top.config_parts(identity,cloud)
    if owner is None or owner['phase']!='armed':
        require(not intent,'recovery_intent_owner_not_armed')
        return True
    joint=r.coord.commission(r.load(r.OWNER_PATH))
    t=top.load_json(top.STATE_PATH);j=r.load(r.JOURNAL_PATH)
    migration=migration_possible and incident_eligible(now,boot_start,t,j,owner,joint)
    if not (intent or reboot or migration):return True
    # Never clear a pending operation or an ordinary same-boot fault. The
    # single incident migration is limited to the exact reported boot window.
    if reboot or intent:
        require(ledger['top_owner_sha']==digest(owner) and ledger['joint_owner_sha']==digest(joint),'owner_changed_since_prior_checkpoint')
    owner,joint,actual=snapshot(identity,cloud,ha,top,r,release,now,boot_start)
    t=top.load_json(top.STATE_PATH);j=r.load(r.JOURNAL_PATH)
    if intent:
        data=ledger.get('intent');require(type(data) is dict and set(data)=={'actual','config_version','top_draft_sha','before_top_sha','before_joint_sha','after_top','after_joint'} and data['actual']==actual and data['config_version']==cloud.get('config_version') and data['top_draft_sha']==top.revision(draft),'recovery_intent_changed')
        require(digest(t) in (data['before_top_sha'],digest(data['after_top'])) and digest(j) in (data['before_joint_sha'],digest(data['after_joint'])),'recovery_journal_changed')
        nt,nj=data['after_top'],data['after_joint']
        require(isinstance(nt,dict) and nt.get('identity')==IDENTITY and nt.get('commission_id')==owner['commission_id'] and nt.get('phase')=='armed' and nt.get('owns_relay') is True and nt.get('locked') is False and nt.get('relay_on') is actual[PUMP] and joint_healthy(nj,joint) and nj['pairs']=={e:actual[e] for e in PAIR},'recovery_intent_after_invalid')
    else:
        nt,nj=make_plan(t,j,owner,joint,actual,migration,now)
        data=None
    key=(boot,digest(owner),digest(joint),cloud.get('config_version'),top.revision(draft),digest(t),digest(j),INCIDENT_ID if migration else None,intent)
    if not COORDINATOR.twice(key,actual,time.monotonic()):
        publish(r,'waiting_second_postboot_readback',boot_id=boot,physical_control_resumed=False);return False
    # Revalidate cached config identity/revision on same locked call. No cloud I/O.
    from device_config import load_cached_cloud_config,load_device_identity
    fresh=load_cached_cloud_config();fresh_identity=load_device_identity()
    require(exact(fresh_identity) and fresh_identity.get('device_token')==identity.get('device_token') and digest(fresh)==digest(cloud),'configuration_changed_during_recovery')
    require(top.load_json(top.STATE_PATH)==t and r.load(r.JOURNAL_PATH)==j and release.receipt_ok(),'journal_or_receipt_changed')
    if not intent:
        new_ids=consumed+([INCIDENT_ID] if migration else []);require(len(new_ids)<=256,'recovery_history_full')
        data={'actual':actual,'config_version':cloud.get('config_version'),'top_draft_sha':top.revision(draft),'before_top_sha':digest(t),'before_joint_sha':digest(j),'after_top':nt,'after_joint':nj}
        # Before altering either state file, durably record exact snapshots.
        r.legacy.durable(BACKUP,{'identity':IDENTITY,'boot_id':boot,'top':t,'joint':j,'updated_utc':now.isoformat()})
        ledger={**ready(boot,owner,joint,new_ids),'phase':'intent','intent':data}
        r.legacy.durable(LEDGER,ledger)
    require(read_private(LEDGER)==ledger,'intent_not_durable')
    # If interrupted, the original regulators cannot run until the exact
    # persisted intent and unchanged live feedback are reverified.
    if t!=nt:r.legacy.durable(top.STATE_PATH,nt)
    if j!=nj:r.legacy.durable(r.JOURNAL_PATH,nj)
    require(top.load_json(top.STATE_PATH)==nt and r.load(r.JOURNAL_PATH)==nj,'recovery_readback_failed')
    r.legacy.durable(LEDGER,ready(boot,owner,joint,ledger['consumed']))
    COORDINATOR.reset();publish(r,'journals_reconciled_original_control_next_cycle',boot_id=boot,physical_control_resumed=False)
    return False # Never run an actuator in the recovery cycle itself.

def checkpoint(identity,cloud,top,r,release):
    if not exact(identity) or installed()!='0.1.197':return
    now=utc();boot,_=boot_info(now);old=read_private(LEDGER)
    if old is not None:
        ledger_valid(old)
        if old['phase']!='ready' or old['boot_id']!=boot:return
    owner,draft=top.config_parts(identity,cloud)
    if owner is None or owner['phase']!='armed' or not release.receipt_ok():return
    joint=r.coord.commission(r.load(r.OWNER_PATH))
    if joint['commission_id']!=JOINT_COMMISSION:return
    t=top.load_json(top.STATE_PATH);j=r.load(r.JOURNAL_PATH);s=r.get_local_status(identity)
    if not (top_healthy(t,owner) and joint_healthy(j,joint) and isinstance(s,dict) and s.get('status') in ('confirmed','confirmed_noop') and s.get('physical_control_active') is True and 0<=(now-stamp(t['updated_utc'])).total_seconds()<=90 and 0<=(now-stamp(s['updated_utc'])).total_seconds()<=90):return
    new=ready(boot,owner,joint,old['consumed'] if old else [])
    if new!=old:r.legacy.durable(LEDGER,new)
    previous=current_status(identity) or {}
    if new!=old or previous.get('physical_control_resumed') is not True:
        publish(r,'normal_boot_checkpoint_ready',boot_id=boot,physical_control_resumed=True)

def run_cycle(original,identity,cloud,ha):
    if not exact(identity):return original(identity,cloud,ha)
    import f114_heating_circuit_local as top
    import f114_tuv_local_r70 as r
    import f114_joint_release_r72 as release
    with r.shared_lock():
        # No writes or owner changes on an invalid recovery. Do not mask an
        # unknown boot/ledger failure by calling the old controller.
        try:allowed=precycle(identity,cloud,ha,top,r,release)
        except Exception as e:
            COORDINATOR.reset()
            try:publish(r,str(e) if isinstance(e,Hold) else type(e).__name__,physical_control_resumed=False)
            except Exception:pass
            return None
        if not allowed:return None
        out=original(identity,cloud,ha)
        try:checkpoint(identity,cloud,top,r,release)
        except Exception:pass # checkpoint failure never grants ownership
        return out
