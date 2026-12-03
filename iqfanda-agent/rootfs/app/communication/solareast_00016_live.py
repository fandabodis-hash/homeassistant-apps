"""F188 R12 candidate: exact 00016, offline periodic FC03 observation.
No device commands, Modbus writes, actuator operations or control. A local,
private, explicit enable record is required before ANY periodic physical I/O.
All engineering scales and physical bit meanings remain unverified.
"""
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import os
import tempfile
import time
import copy
import logging
import stat
import threading

SERIAL = 'F800711-TNG-00016'
IDENTITY = {'serial_number': SERIAL,
            'device_uuid': 'e08b4744-4154-4ef5-b0fe-6ddaedaf6116',
            'site_id': '5def8d5d-23d6-4f6f-8ee1-89c872ae8229'}
PORT = '/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_BG01FGDW-if00-port0'
PROFILE = 'solareast_12kw_230v_1ph_prototype_v1'
SIGNATURE = (448, 0, 1, 143)
# Only addresses physically read and verified as RAW by F187 R8.
BLOCKS = ((0x0000,15),(0x0019,9),(0x002B,3),(0x0040,16),
          (0x0050,14),(0x0072,4),(0x0301,5))
ADDRESSES = tuple(a for start,n in BLOCKS for a in range(start,start+n))
FIELDS = {
 'compressor_frequency': (0x0040,'Provozni frekvence kompresoru'),
 'fan_frequency_or_speed': (0x0041,'Frekvence nebo otacky ventilatoru'),
 'outside_temperature': (0x004A,'Venkovni teplota T1'),
 'refrigerant_discharge_temperature': (0x004E,'Teplota vytlaku T5'),
 'water_return_temperature': (0x004F,'Teplota vratne vody T6'),
 'water_outlet_temperature': (0x0050,'Teplota vystupni vody T7'),
 'dhw_tank_candidate': (0x0054,'Teplota zasobniku; vazba na bojler neoverena'),
 'pump_pwm': (0x0057,'PWM cerpadla'),
 'water_flow': (0x0058,'Prutok vody'),
 'user_circuit_return': (0x0059,'Teplota vratne vody uzivatelskeho okruhu'),
 'input_voltage': (0x005A,'Vstupni napeti jednotky'),
 'input_current': (0x005B,'Vstupni proud jednotky'),
 'electric_power': (0x005C,'Elektricky prikon jednotky'),
 'electric_energy_total': (0x005D,'Celkova spotrebovana elektricka energie'),
 'buffer_tank_candidate': (0x0074,'Teplota zasobniku topne vody; vazba na AKU neoverena'),
 'fault_code': (0x0021,'Kod poruchy'),
 'operating_mode': (0x002D,'Aktualni provozni rezim'),
 'circulation_output_percent': (0x002B,'Procentni vystup obehoveho cerpadla'),
 'heating_target': (0x0301,'Pozadovana teplota vytapeni'),
 'dhw_target': (0x0302,'Pozadovana teplota teple vody'),
 'requested_mode': (0x0304,'Pozadovany provozni rezim'),
 'requested_on_off': (0x0305,'Pozadavek zapnuti nebo vypnuti; NENI dukaz fyzickeho chodu'),
}
BITS = {'defrost_indicated': (0x0000,8),
        'freeze_protection_stage_1': (0x0000,1),
        'freeze_protection_stage_2': (0x0000,2),
        'unit_running_indicated': (0x0000,14),
        'controller_enabled_indicated': (0x0001,10),
        'main_pump_output_indicated': (0x0019,6),
        'compressor_output_indicated': (0x001A,0),
        'fan_output_indicated': (0x001A,5)}

class SnapshotError(RuntimeError):
    pass

def need(ok, reason):
    if not ok:
        raise SnapshotError(reason)

def utc():
    return datetime.now(timezone.utc).isoformat()

def int16_view(raw):
    return raw-65536 if raw >= 32768 else raw

def parse_words(response, count):
    need(response is not None and not response.isError(), 'FC03_RESPONSE_ERROR')
    words = getattr(response,'registers',None)
    need(isinstance(words,list) and len(words)==count, 'FC03_COUNT_MISMATCH')
    need(all(type(v) is int and 0<=v<=65535 for v in words),'FC03_INVALID_U16')
    return tuple(words)

def validate_identity(identity, profile, port, exclusive_owner_confirmed):
    need(isinstance(identity,dict), 'IDENTITY_REQUIRED')
    for key in ('device_uuid','site_id'):
        need(identity.get(key)==IDENTITY[key], 'IDENTITY_MISMATCH_'+key.upper())
    for key in ('serial_number','device_serial_number'):
        if key in identity:
            need(identity[key]==SERIAL, 'SERIAL_MISMATCH')
    need(profile==PROFILE and port==PORT,'PROFILE_OR_PORT_MISMATCH')
    need(exclusive_owner_confirmed is True,'EXCLUSIVE_PHYSICAL_MASTER_REQUIRED')

def diagnostic_views(raw):
    # Document labels only; never publish engineering values as verified.
    fields = {k:{'address':a,'label':label,'raw_u16':raw[a],
                 'int16_view':int16_view(raw[a]),'engineering_verified':False,
                 'control_enabled':False} for k,(a,label) in FIELDS.items()}
    # Explicit V1.44 scale for power; the current prototype is not calibrated.
    fields['electric_power']['document_estimate_kw'] = raw[0x005C]/100
    fields['fault_code']['document_normal_indicated'] = raw[0x0021]==65535
    bits = {k:{'address':a,'bit':b,'indicated':bool(raw[a] & (1<<b)),
               'physical_function_verified':False,'control_enabled':False}
            for k,(a,b) in BITS.items()}
    return fields,bits

def read_local_snapshot(*,identity,profile_key=PROFILE,port_path=PORT,
                        exclusive_owner_confirmed=False,client_factory=None,
                        lock_factory=None,port_check=None,sleep=time.sleep,
                        monotonic=time.monotonic):
    """One read-only local cycle; not a scheduler or control service.

    Never calls cloud_client, HA services, a queue, or FC05/06/15/16.
    Caller must independently verify exclusive physical bus ownership.
    Default transport uses the exact 192 FD-checked read-only client and lock.
    """
    validate_identity(identity,profile_key,port_path,exclusive_owner_confirmed)
    if client_factory is None:
        from communication.solareast_inventory_readonly import exclusive_inventory_client
        client_factory=exclusive_inventory_client
    if lock_factory is None:
        from communication.modbus_bus_lock import ziskej_zamek_modbus_sbernice
        lock_factory=ziskej_zamek_modbus_sbernice
    if port_check is None:
        from communication.solareast_readonly import verify_port
        port_check=verify_port
    out={'schema':'solareast_local_readonly_snapshot/1',**IDENTITY,
         'profile_key':PROFILE,'started_at_utc':utc(),'read_only':True,
         'writes_performed':False,'control_enabled':False,
         'engineering_units_verified':False,'manufacturer_model_verified':False,
         'valid':False,'physical_read':False,'identity_reads':[],
         'raw_records':[],'fields':{},'indicators':{},'reason':None}
    lock=client=None
    locked=False
    raw={}
    try:
        port_check(PORT)
        lock=lock_factory(PORT)
        locked=lock.acquire(timeout=3)
        need(locked,'BUS_LOCK_BUSY')
        port_check(PORT)
        client=client_factory(port=PORT,baudrate=9600,bytesize=8,parity='N',
                              stopbits=1,timeout=1.2,retries=0)
        need(client.connect() is True,'PORT_NOT_OPEN')
        deadline=monotonic()+15
        def read(address,count):
            need(monotonic()<deadline,'SNAPSHOT_DEADLINE')
            w=parse_words(client.read_holding_registers(address=address,count=count,device_id=1),count)
            out['physical_read']=True
            need(monotonic()<deadline,'SNAPSHOT_DEADLINE')
            sampled=utc()
            sleep(.15)
            return w,sampled
        def identity_read():
            w,s=read(0x0360,4)
            out['identity_reads'].append({'raw_u16':list(w),'sampled_at_utc':s})
            need(w==SIGNATURE,'SIGNATURE_448_MISMATCH')
        identity_read()
        for start,count in BLOCKS:
            values,sampled=read(start,count)
            for offset,value in enumerate(values):
                address=start+offset
                raw[address]=value
                out['raw_records'].append({'function_code':3,'address':address,
                    'raw_u16':value,'sampled_at_utc':sampled,'quality':'raw_read'})
        identity_read()
        need(tuple(raw)==ADDRESSES,'ADDRESS_SET_MISMATCH')
        need(monotonic()<deadline,'SNAPSHOT_DEADLINE')
        out['fields'],out['indicators']=diagnostic_views(raw)
        out['valid']=True
    except Exception as exc:
        out['reason']=str(exc) if isinstance(exc,SnapshotError) else type(exc).__name__
    finally:
        try:
            if client is not None:
                client.close()
        except Exception:
            out['valid']=False
            out['reason']='PORT_CLOSE_FAILED'
        try:
            if locked:
                lock.release()
        except Exception:
            out['valid']=False
            out['reason']='BUS_LOCK_RELEASE_FAILED'
    if not out['valid']:
        out['fields']={}
        out['indicators']={}
        for record in out['raw_records']:
            record['quality']='partial_unverified'
    out['completed_at_utc']=utc()
    return out

def save_local_snapshot(snapshot, path):
    """Explicit local persistence, independent of WAN. Atomic replace, mode 0600.

    Stores a failed snapshot as failed; never relabels old data as fresh.
    Caller supplies an existing trusted private directory. No auto invocation.
    """
    need(isinstance(snapshot,dict) and snapshot.get('schema')=='solareast_local_readonly_snapshot/1'
         and all(snapshot.get(k)==v for k,v in IDENTITY.items())
         and snapshot.get('read_only') is True and snapshot.get('control_enabled') is False
         and snapshot.get('writes_performed') is False,'SNAPSHOT_CONTRACT_MISMATCH')
    target=Path(path)
    need(target.parent.is_dir() and not target.parent.is_symlink() and not target.is_symlink(),
         'UNTRUSTED_CACHE_PATH')
    raw=(json.dumps(snapshot,ensure_ascii=True,allow_nan=False,sort_keys=True)+'\n').encode()
    fd,temp=tempfile.mkstemp(prefix='.solareast-',dir=target.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(raw); f.flush(); os.fsync(f.fileno())
        os.replace(temp,target)
        dfd=os.open(target.parent,os.O_RDONLY)
        try: os.fsync(dfd)
        finally: os.close(dfd)
    finally:
        if os.path.exists(temp): os.unlink(temp)
    return hashlib.sha256(raw).hexdigest()

# No new WAN requests; heartbeat copies only in-memory observations.
STATUS_KEY = 'solareast_00016_live_v1'
ENABLE_PATH = Path('/config/solareast-00016-live-enable.json')
RUNTIME_DIR = Path('/run/tng-iq-fanda-solareast-00016')
PERIOD_SECONDS = 10.0
ERROR_PERIOD_SECONDS = 30.0
MAX_AGE_SECONDS = 30.0
ENABLE_RECORD = {**IDENTITY, 'profile_key': PROFILE, 'port_path': PORT,
                 'read_only': True, 'exclusive_owner_confirmed': True,
                 'periodic_read_enabled': True, 'control_enabled': False,
                 'modbus_writes': False}
_STATE_LOCK = threading.Lock()
_STATE = None
_STATE_MONO = None


def matches(identity):
    try:
        validate_identity(identity, PROFILE, PORT, True)
        return True
    except SnapshotError:
        return False


def local_enabled(path=ENABLE_PATH):
    """Strict local permission; no remote/cloud configuration can arm this reader."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as f:
            info = os.fstat(f.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 4096):
                return False
            raw = f.read(4097)
        def no_duplicate_keys(pairs):
            result = {}
            for k, v in pairs:
                if k in result:
                    raise ValueError('duplicate key')
                result[k] = v
            return result
        v = json.loads(raw, object_pairs_hook=no_duplicate_keys)
        return (type(v) is dict and v.keys() == ENABLE_RECORD.keys()
                and all(type(v[k]) is type(x) and v[k] == x for k,x in ENABLE_RECORD.items()))
    except (OSError, ValueError, TypeError):
        return False


def inactive(reason):
    return {'schema': 'solareast_local_readonly_snapshot/1', **IDENTITY,
            'profile_key': PROFILE, 'read_only': True, 'writes_performed': False,
            'control_enabled': False, 'engineering_units_verified': False,
            'manufacturer_model_verified': False, 'valid': False,
            'physical_read': False, 'raw_records': [], 'fields': {}, 'indicators': {},
            'identity_reads': [], 'reason': reason, 'completed_at_utc': utc()}


def record_state(snapshot, *, monotonic=time.monotonic):
    global _STATE, _STATE_MONO
    need(snapshot.get('schema') == 'solareast_local_readonly_snapshot/1'
         and all(snapshot.get(k) == v for k,v in IDENTITY.items())
         and snapshot.get('read_only') is True and snapshot.get('writes_performed') is False
         and snapshot.get('control_enabled') is False, 'SNAPSHOT_CONTRACT_MISMATCH')
    with _STATE_LOCK:
        _STATE = copy.deepcopy(snapshot)
        _STATE_MONO = monotonic()


def heartbeat_status(identity, *, monotonic=time.monotonic):
    """Fast copy, no hardware access, disk reads, network or credentials."""
    if not matches(identity):
        return None
    with _STATE_LOCK:
        snapshot = copy.deepcopy(_STATE)
        recorded = _STATE_MONO
    if snapshot is None or recorded is None:
        return inactive('LOCAL_READER_NOT_READY')
    age = monotonic() - recorded
    if age < 0 or age > MAX_AGE_SECONDS:
        return inactive('LOCAL_SAMPLE_STALE')
    if snapshot.get('valid') is True:
        # Completed wall-clock timestamp is never overwritten by heartbeat.
        try:
            completed = datetime.fromisoformat(snapshot['completed_at_utc'])
            wall_age = (datetime.now(timezone.utc)-completed).total_seconds()
            if not 0 <= wall_age <= MAX_AGE_SECONDS:
                return inactive('LOCAL_SAMPLE_CLOCK_OR_AGE_INVALID')
        except (KeyError, TypeError, ValueError):
            return inactive('LOCAL_SAMPLE_TIME_INVALID')
    snapshot['local_age_seconds'] = round(age, 3)
    return snapshot


def persist_runtime(snapshot, directory=RUNTIME_DIR):
    """Volatile local snapshot; no flash writes each 10s; no HTTP listener."""
    directory.mkdir(mode=0o700, exist_ok=True)
    meta = directory.lstat()
    need(stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.geteuid()
         and not (meta.st_mode & 0o077), 'RUNTIME_DIR_NOT_PRIVATE')
    save_local_snapshot(snapshot, directory / 'snapshot.json')


def run_cycle(identity, *, enabled=local_enabled, reader=read_local_snapshot,
              publish=record_state, persist=persist_runtime):
    """One scheduler cycle. Identity/permission checked before serial access."""
    if not matches(identity):
        snapshot = inactive('LOCAL_IDENTITY_MISMATCH')
    elif not enabled():
        snapshot = inactive('LOCAL_EXCLUSIVE_OWNER_APPROVAL_REQUIRED')
    else:
        try:
            snapshot = reader(identity=identity, exclusive_owner_confirmed=True)
            if not enabled():
                snapshot = inactive('LOCAL_APPROVAL_REVOKED')
        except Exception as exc:
            snapshot = inactive(type(exc).__name__)
    publish(snapshot)
    try:
        persist(snapshot)
    except Exception as exc:
        # A local disk problem must not stop or destabilize other Agent services.
        logging.warning('F188 local cache unavailable: %s', type(exc).__name__)
    return snapshot


def run_forever():
    """Independent local thread. No WAN and no cloud commands used for reading."""
    from device_config import load_device_identity
    from communication.solareast_00016_permission import enabled as permission_enabled
    last_reason = None
    while True:
        started = time.monotonic()
        try:
            identity = load_device_identity()
            snapshot = run_cycle(identity, enabled=lambda: permission_enabled(identity))
        except Exception as exc:
            snapshot = inactive(type(exc).__name__)
            record_state(snapshot)
            try:
                persist_runtime(snapshot)
            except Exception:
                pass
        reason = snapshot.get('reason')
        if reason != last_reason:
            logging.info('F188 SolarEast local reader status: %s', reason or 'read_ok')
            last_reason = reason
        interval = PERIOD_SECONDS if snapshot.get('valid') else ERROR_PERIOD_SECONDS
        # No catch-up bursts after a slow request; allow existing probe lock users.
        time.sleep(max(1.0, interval - (time.monotonic() - started)))
