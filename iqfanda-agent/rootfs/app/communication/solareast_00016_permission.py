"""F188 R21: private cached, admin-projected read-only permission for 00016.

Only the dedicated TOP-LEVEL config response member is accepted, never
DeviceConfig.settings, modules or arbitrary cloud commands. Requires paired
server authorization; absent member preserves the legacy local marker.
No network calls, writes, hardware access, or control here.
"""
import json
import os
import stat
from pathlib import Path
from communication import solareast_00016_live as live

KEY = 'solareast_00016_live_permission_v1'
CACHE = Path('/config/cloud-config.json')
INHIBIT = Path('/config/solareast-00016-live-stop')
MAX_BYTES = 8 * 1024 * 1024
# Server must construct these constants; it must not pass through arbitrary input.
ALLOW = {**live.ENABLE_RECORD, 'schema_version': 1, 'source': 'admin_readonly_00016'}
DENY = {**ALLOW, 'periodic_read_enabled': False, 'exclusive_owner_confirmed': False}


def decision(identity, config):
    """Return local/allow/deny. Invalid or foreign records fail closed."""
    if not live.matches(identity):
        return 'deny'
    if config is None:
        return 'local'
    if type(config) is not dict or config.get('device_uuid') != live.IDENTITY['device_uuid']:
        return 'deny'
    record = config.get(KEY)
    if record is None:
        return 'local'
    if type(record) is not dict:
        return 'deny'
    def exact(expected):
        return record.keys() == expected.keys() and all(
            type(record[k]) is type(v) and record[k] == v for k,v in expected.items())
    if exact(DENY):
        return 'deny'
    if (exact(ALLOW) and config.get('cloud_enabled') is True
            and config.get('remote_commands_enabled') is True
            and identity.get('api_base_url', 'https://api.tngiqfanda.cz') in
                ('https://api.tngiqfanda.cz', 'https://api.tngiqfanda.cz/')):
        return 'allow'
    return 'deny'


def unique_pairs(pairs):
    result = {}
    for key,value in pairs:
        if key in result:
            raise ValueError('duplicate configuration key')
        result[key] = value
    return result


def read_private_cache(path=CACHE):
    """None only means absent; errors are not an implicit authorization."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(f.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > MAX_BYTES):
            raise ValueError('untrusted configuration cache')
        raw = f.read(MAX_BYTES+1)
    if len(raw) > MAX_BYTES:
        raise ValueError('configuration too large')
    value = json.loads(raw, object_pairs_hook=unique_pairs)
    if type(value) is not dict:
        raise ValueError('configuration must be a mapping')
    return value


def enabled(identity, *, cache_path=CACHE, inhibit_path=INHIBIT, local_check=live.local_enabled):
    """Explicit local stop dominates remote/local grants; no WAN dependency.

    Evaluated before each serial read cycle and again after the cycle by the
    existing R12 scheduler. A delivered denial is persistent across reboot.
    While offline the last valid grant remains in force; remote revocation
    cannot take effect until config sync succeeds.
    """
    if not live.matches(identity):
        return False
    try:
        try:
            os.lstat(inhibit_path)
        except FileNotFoundError:
            pass
        else:
            return False
        result = decision(identity, read_private_cache(cache_path))
        return result == 'allow' or (result == 'local' and local_check() is True)
    except (OSError, ValueError, TypeError, AttributeError):
        return False
