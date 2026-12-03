"""F188 R28: publish 00016 reader status using the scheduler's identity source.
No physical I/O, authorization changes, or synthesized live samples.
"""
from communication import solareast_00016_live as live

STATUS = live.STATUS_KEY
DIAGNOSTIC = 'solareast_00016_reader_diagnostic_v1'


def load_registered_identity():
    from device_config import load_device_identity
    return load_device_identity()


def attach(state, runtime, *, identity_loader=None, status_reader=None):
    """Use exactly the provisioned identity, never an identity made from options.

    A blank optional serial in merged add-on options is not a registered serial.
    Any explicit conflicting serial or identity/token mismatch still fails closed.
    The diagnostic contains no tokens, arbitrary values or simulated RTU records.
    """
    if not isinstance(runtime, dict) or runtime.get('device_uuid') != live.IDENTITY['device_uuid']:
        return
    state.pop(STATUS, None)
    state.pop(DIAGNOSTIC, None)
    diag = {'schema_version': 1, 'source': 'f188_reader_heartbeat',
            'status_published': False, 'read_only': True,
            'control_enabled': False, 'modbus_writes': False,
            'runtime_optional_serial_blank': any(runtime.get(k) == '' for k in
                                               ('serial_number', 'device_serial_number'))}
    state[DIAGNOSTIC] = diag
    if runtime.get('site_id') != live.IDENTITY['site_id']:
        diag['reason'] = 'RUNTIME_SITE_MISMATCH'
        return
    try:
        identity = (identity_loader or load_registered_identity)()
    except Exception:
        diag['reason'] = 'REGISTERED_IDENTITY_UNAVAILABLE'
        return
    if not live.matches(identity):
        diag['reason'] = 'REGISTERED_IDENTITY_MISMATCH'
        return
    token = identity.get('device_token')
    if not isinstance(token, str) or not token or token != runtime.get('device_token'):
        diag['reason'] = 'REGISTERED_TOKEN_MISMATCH'
        return
    for k in ('serial_number', 'device_serial_number'):
        if k in runtime and runtime[k] not in ('', live.SERIAL):
            diag['reason'] = 'RUNTIME_SERIAL_CONFLICT'
            return
    try:
        snapshot = (status_reader or live.heartbeat_status)(identity)
    except Exception:
        diag['reason'] = 'READER_STATUS_EXCEPTION'
        return
    if (not isinstance(snapshot, dict)
            or snapshot.get('schema') != 'solareast_local_readonly_snapshot/1'
            or any(snapshot.get(k) != v for k,v in live.IDENTITY.items())
            or snapshot.get('profile_key') != live.PROFILE
            or snapshot.get('read_only') is not True
            or snapshot.get('writes_performed') is not False
            or snapshot.get('control_enabled') is not False
            or snapshot.get('engineering_units_verified') is not False
            or snapshot.get('manufacturer_model_verified') is not False):
        diag['reason'] = 'READER_STATUS_INVALID_OR_MISSING'
        return
    state[STATUS] = snapshot
    diag['status_published'] = True
    diag['reason'] = 'REGISTERED_IDENTITY_VERIFIED'
