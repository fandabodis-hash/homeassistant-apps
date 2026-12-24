"""00015 startup recovery: independent secondary-pump and heat-source scopes.

Only already commissioned owners may recover. Read ZCL OnOff attribute over
local ZHA without changing relay state, and reconcile one atomic journal at a
 time. Normal regulators remain the only actuator writers. No cloud requests.
A same-boot operational fault is not a power outage and is never auto-cleared.
"""
from __future__ import annotations

import re
import time
from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import f114_power_recovery_r197 as prior

VERSION = '0.1.254'
IDENTITY = prior.IDENTITY
PUMP = prior.PUMP
PAIR = prior.PAIR
SENSORS = prior.SENSORS
READ_COMMAND = 'zha/devices/clusters/attributes/value'
PINS = {
    PAIR[0]: ('7cad8e97e5a634ee7dc8371ee8ace021', 'b0:e8:e8:ff:fe:48:b6:32', 'MINI-ZBD'),
    PAIR[1]: ('45f6b1e2f8b6babef50f70a4326db16d', '18:69:0a:ff:fe:19:6c:02', 'MINI-ZB2GS'),
    PAIR[2]: ('b11d6ce4ddc1ce0b9ade2b27465d52f1', 'b0:e8:e8:ff:fe:48:aa:a1', 'MINI-ZBD'),
    PAIR[3]: ('45f6b1e2f8b6babef50f70a4326db16d', '18:69:0a:ff:fe:19:6c:02', 'MINI-ZB2GS'),
    PUMP: ('74b4b101c814ae43dcf686609b740d61', 'c0:2c:ed:ff:fe:e5:f5:b7', 'ZBMINIR2'),
}
SCOPES = {'top': (PUMP,), 'joint': PAIR}
LEDGERS = {k: Path('/config/f114-00015-power-' + k + '-r198.json') for k in SCOPES}
STATUSES = {k: Path('/config/f114-00015-power-' + k + '-status-r198.json') for k in SCOPES}
BACKUPS = {k: Path('/config/f114-00015-power-' + k + '-before-r198.json') for k in SCOPES}
SAMPLES = {k: prior.Recovery() for k in SCOPES}
Hold = prior.Hold
require = prior.require


def installed():
    return Path(__file__).with_name('VERSION').read_text(encoding='ascii').strip()


def allowed_read(command_type, payload):
    """Strict transport allowlist: exact device addresses and READ attribute 0.

    No command, write-attribute, service, binding, configuration, or arbitrary
    WS payload is allowed. No routing-key/id/type override via payload.
    Endpoint is verified against the exact registry and hardware signature by
    resolve_endpoints; this transport check also denies unpinned addresses.
    """
    return (command_type == READ_COMMAND and type(payload) is dict
            and set(payload) == {'ieee', 'endpoint_id', 'cluster_id', 'cluster_type', 'attribute'}
            and type(payload['ieee']) is str
            and payload['ieee'] in {p[1] for p in PINS.values()}
            and type(payload['endpoint_id']) is int and 1 <= payload['endpoint_id'] <= 240
            and type(payload['cluster_id']) is int and payload['cluster_id'] == 6
            and payload['cluster_type'] == 'in'
            and type(payload['attribute']) is int and payload['attribute'] == 0)


def allow_transport(command_type, payload, identity):
    return prior.exact(identity) and installed() == VERSION and allowed_read(command_type, payload)


def cluster_id(value):
    try:
        return int(value, 0) if isinstance(value, str) else value if type(value) is int else None
    except ValueError:
        return None


def resolve_endpoints(ha, entities):
    require(tuple(entities) in SCOPES.values(), 'read_scope_invalid')
    registry, devices = ha.get_entity_registry_entries(), ha.get_zha_devices()
    require(type(registry) is list and type(devices) is list, 'zha_inventory_missing')
    result = {}
    for entity in entities:
        rid, ieee, model = PINS[entity]
        rows = [r for r in registry if type(r) is dict and r.get('entity_id') == entity]
        require(len(rows) == 1, 'registry_not_unique:' + entity)
        row = rows[0]
        require(row.get('platform') == 'zha' and row.get('device_id') == rid
                and not row.get('disabled_by'), 'registry_changed:' + entity)
        # Legacy ZHA switch unique IDs are IEEE-endpoint or IEEE-endpoint-6.
        # Never infer the two outputs from their display names or list order.
        unique = row.get('unique_id')
        match = re.fullmatch(re.escape(ieee) + r'-(\d{1,3})(?:-(?:6|0x0006))?',
                             unique.lower() if type(unique) is str else '')
        require(match is not None, 'relay_endpoint_not_proven:' + entity)
        endpoint = int(match.group(1))
        require(1 <= endpoint <= 240, 'relay_endpoint_invalid:' + entity)
        found = [d for d in devices if type(d) is dict and str(d.get('ieee', '')).lower() == ieee]
        require(len(found) == 1, 'zha_device_not_unique:' + entity)
        device = found[0]
        signature = device.get('signature') or {}
        require(type(signature) is dict and device.get('device_reg_id') == rid
                and device.get('available') is True
                and str(device.get('manufacturer') or signature.get('manufacturer') or '').lower() == 'sonoff'
                and (device.get('model') or signature.get('model')) == model,
                'zha_device_unavailable_or_changed:' + entity)
        endpoints = signature.get('endpoints') or {}
        require(type(endpoints) is dict, 'zha_signature_missing:' + entity)
        matches = [v for k, v in endpoints.items() if str(k) == str(endpoint)]
        require(len(matches) == 1 and type(matches[0]) is dict
                and 6 in [cluster_id(v) for v in matches[0].get('input_clusters', [])],
                'onoff_cluster_not_proven:' + entity)
        result[entity] = (ieee, endpoint)
    require(len(set(result.values())) == len(result), 'duplicate_relay_endpoint')
    return result


def onoff_result(value):
    if type(value) is bool:
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    if type(value) is str:
        if value in ('0', 'False', 'false', 'Bool.false'):
            return False
        if value in ('1', 'True', 'true', 'Bool.true'):
            return True
    raise Hold('onoff_read_unconfirmed')


def ha_states(ha, entities):
    out = {}
    for entity in entities:
        row = ha.get_entity_state(entity)
        require(type(row) is dict and row.get('entity_id') == entity
                and row.get('state') in ('on', 'off'), 'ha_relay_state_unknown:' + entity)
        out[entity] = row['state'] == 'on'
    return out


def fresh_read(ha, entities):
    """One actual ZCL read per verified endpoint; HA state must agree.

    HA's ZHA attributes/value route uses allow_cache=False, only_cache=False.
    A device reply verifies its logical output, not external contactor current.
    We do not synthesize timestamps, set HA state, or toggle any output.
    """
    mapping = resolve_endpoints(ha, entities)
    values = {}
    started = time.monotonic()
    for entity, (ieee, endpoint) in mapping.items():
        payload = {'ieee': ieee, 'endpoint_id': endpoint, 'cluster_id': 6,
                   'cluster_type': 'in', 'attribute': 0}
        require(allowed_read(READ_COMMAND, payload), 'read_payload_invalid')
        try:
            response = ha.home_assistant_websocket_request(command_type=READ_COMMAND, payload=payload)
            values[entity] = onoff_result(response)
        except Exception as exc:
            raise Hold('zigbee_onoff_read_failed:' + entity) from exc
        # A partial/slow scan is not a valid single snapshot.
        require(time.monotonic() - started <= 30, 'relay_read_scan_expired')
    require(ha_states(ha, entities) == values, 'ha_and_zigbee_feedback_disagree')
    if tuple(entities) == PAIR:
        require(prior.stable_pairs(values), 'mixed_or_both_heat_groups_on')
    return values


def original_top_claim(j, owner):
    # Owner-relative: any F114 site whose commissioned owner matches the journal.
    return (type(j) is dict and type(owner) is dict
            and type(owner.get('identity')) is dict
            and j.get('identity') == owner['identity']
            and j.get('commission_id') == owner['commission_id']
            and j.get('phase') == 'armed' and j.get('owns_relay') is True
            and type(j.get('relay_on')) is bool)


def original_joint_claim(j, owner):
    return (type(j) is dict and j.get('identity') == IDENTITY
            and j.get('commission_id') == owner['commission_id']
            and prior.stable_pairs(j.get('pairs'))
            and all(type(j.get(k)) is bool for k in ('aku_demand', 'tuv_demand')))


def preboot_record(j, boot_start):
    try:
        return prior.stamp(j.get('updated_utc')) <= boot_start + timedelta(seconds=2)
    except (ValueError, TypeError, AttributeError, Hold):
        return False


def pending_joint_was_interrupted(j):
    return (j.get('phase') == 'transition' and j.get('locked') is True
            and j.get('pending_group') in (list(PAIR[:2]), list(PAIR[2:]))
            and type(j.get('desired_on')) is bool
            and prior.stable_pairs(j.get('expected_before'))
            and j['expected_before'] == j['pairs'] and not j.get('reason'))


def known_incident(j, owner, now, boot_start):
    # Retain exactly the reviewed R197 incident envelope; no generic same-boot
    # fault reset. A locked journal with pending/failed writes is not eligible.
    try:
        return (prior.incident_window(now, boot_start)
                and boot_start - timedelta(seconds=2) <= prior.stamp(j['updated_utc']) <= prior.INCIDENT_AUDIT_END
                and owner['commission_id'] == prior.JOINT_COMMISSION
                and original_joint_claim(j, owner) and j.get('phase') == 'locked'
                and j.get('locked') is True and j.get('reason') == 'unexpected_or_mixed_feedback'
                and not any(k in j for k in ('pending_group', 'desired_on', 'expected_before')))
    except (ValueError, TypeError, KeyError, Hold):
        return False


def plan(scope, journal, owner, actual, now, boot_start, previous_boot_proven):
    """Pure journal reconciliation. Never changes owner or a physical output."""
    require(type(actual) is dict and set(actual) == set(SCOPES[scope])
            and all(type(v) is bool for v in actual.values()), 'feedback_scope_invalid')
    old_boot = previous_boot_proven and preboot_record(journal, boot_start)
    new = deepcopy(journal)
    if scope == 'top':
        # Armed F114 owner with relay_on=null never passes original_top_claim;
        # Agent/HA restart cannot clear it. Heal once (owner-relative identity —
        # any site with F114 installed, not a hard-coded serial) to bool OFF +
        # armed_checking so the original cycle may run. No relay write here.
        if (type(owner) is dict and type(owner.get('identity')) is dict
                and new.get('identity') == owner['identity']
                and new.get('commission_id') == owner['commission_id']
                and new.get('phase') == 'armed' and new.get('owns_relay') is True
                and new.get('locked') is False and new.get('relay_on') is None):
            new.update(relay_on=False, status='armed_checking',
                       physical_control_active=False, readback_verified=True,
                       service_called=False, shadow_ready=False,
                       reason='r198_null_relay_on_autoheal', updated_utc=now.isoformat())
            return new
        require(original_top_claim(journal, owner), 'original_top_claim_invalid')
        healthy = prior.top_healthy(journal, owner)
        actual_on = actual[PUMP]
        if healthy and journal['relay_on'] is actual_on:
            return new
        # A recorded, healthy ON lost by a real power cut, or an unfinished
        # prior-boot checking cycle with proven OFF, can resume normal logic.
        interrupted = (journal.get('status') == 'armed_checking'
                       and journal.get('locked') is False)
        require(old_boot and (healthy or interrupted) and actual_on is False,
                'top_same_boot_or_unexpected_output_fault')
        new.update(locked=False, relay_on=False, status='recovered_pending_cycle',
                   physical_control_active=False, readback_verified=True,
                   service_called=False, shadow_ready=False,
                   reason='r198_postboot_readback_reconciled', updated_utc=now.isoformat())
        return new
    require(original_joint_claim(journal, owner), 'original_joint_claim_invalid')
    require(prior.stable_pairs(actual), 'mixed_or_both_heat_groups_on')
    healthy = prior.joint_healthy(journal, owner)
    if healthy and actual == journal['pairs']:
        return new
    approved_incident = known_incident(journal, owner, now, boot_start)
    interrupted = pending_joint_was_interrupted(journal)
    require(not any(actual.values()) and (approved_incident or (old_boot and (healthy or interrupted))),
            'joint_same_boot_or_unexpected_output_fault')
    # Reset a lost confirmed output or an interrupted prior-boot transition;
    # never replay that command, never bypass existing equipment timing.
    for key in ('reason', 'pending_group', 'desired_on', 'expected_before'):
        new.pop(key, None)
    new.update(phase='confirmed', locked=False, pairs=deepcopy(actual),
               last_transition_utc=now.isoformat(), updated_utc=now.isoformat())
    return new


def ready(scope, boot, owner):
    return {'schema': 1, 'scope': scope, 'identity': deepcopy(IDENTITY), 'phase': 'ready',
            'boot_id': boot, 'owner_sha': prior.digest(owner)}


def validate_record(scope, rec):
    if rec is None:
        return None
    fields = {'schema', 'scope', 'identity', 'phase', 'boot_id', 'owner_sha'}
    require(type(rec) is dict and rec.get('schema') == 1 and rec.get('scope') == scope
            and rec.get('identity') == IDENTITY and rec.get('phase') in ('ready', 'intent')
            and type(rec.get('boot_id')) is str and prior.BOOT_RE.fullmatch(rec['boot_id'])
            and type(rec.get('owner_sha')) is str and prior.HEX64.fullmatch(rec['owner_sha']),
            'scope_ledger_invalid')
    if rec['phase'] == 'ready':
        require(set(rec) == fields, 'scope_ready_fields_invalid')
    else:
        require(set(rec) == fields | {'intent'}, 'scope_intent_fields_invalid')
        data = rec.get('intent')
        require(type(data) is dict and set(data) == {'before_sha', 'after', 'actual', 'config_sha'}
                and type(data.get('before_sha')) is str and prior.HEX64.fullmatch(data['before_sha'])
                and type(data.get('config_sha')) is str and prior.HEX64.fullmatch(data['config_sha'])
                and type(data.get('after')) is dict and type(data.get('actual')) is dict,
                'scope_intent_invalid')
    return rec


def adapters(scope, identity, cloud, top, r, release):
    owner, draft = top.config_parts(identity, cloud)
    if scope == 'top':
        return owner if owner is not None and owner.get('phase') == 'armed' else None, top.STATE_PATH
    if not r.local_claim():
        return None, r.JOURNAL_PATH
    require(release.receipt_ok() and not r.legacy.local_claim()
            and r.legacy.RELEASE_ARM_ENABLED is False and r.aku_runtime.RELEASE_ARM_ENABLED is False,
            'existing_joint_owner_or_receipt_invalid')
    require(owner is not None and owner.get('phase') == 'armed', 'top_authorization_missing')
    r.drafts(identity, cloud)
    joint = r.coord.commission(r.load(r.OWNER_PATH))
    return joint, r.JOURNAL_PATH


def check_local(scope, ha, top, r, owner, now, boot_start):
    if scope == 'top':
        # The original independent pump controller handles the commissioned
        # temperature fallback/manual/off logic. Do not require AKU/TUV.
        top.check_hardware(ha, require_room_online=False)
    else:
        r.shadow.check_inventory(ha)
        r.aku_runtime.check_sensor_pin(ha)
        r.check_tuv_sensor(ha)
        r.aku_runtime.check_no_ha_owners(ha)
        maxage = min(3600, owner['sensor_max_age_s'])
        for e in SENSORS[1:]:
            prior.verify_sensor(ha.get_entity_state(e), e, now, boot_start, maxage)
    require(getattr(ha.home_assistant_request, '__f114_r70_guard__', False) is True,
            'original_priority_guard_missing')


def status(scope, r, reason, resumed=False, **extra):
    value = {'identity': deepcopy(IDENTITY), 'scope': scope, 'updated_utc': prior.utc().isoformat(),
             'reason': reason, 'physical_control_resumed': bool(resumed),
             'recovery_writes_relays': False, **extra}
    r.legacy.durable(STATUSES[scope], value)
    return value


def previous_checkpoint(scope, record, old, owner, boot, journal, boot_start):
    owner_sha = prior.digest(owner)
    if record is not None:
        return record['phase'] == 'ready' and record['boot_id'] != boot and record['owner_sha'] == owner_sha
    if old is not None:
        return (old['phase'] == 'ready' and old['boot_id'] != boot
                and old['top_owner_sha' if scope == 'top' else 'joint_owner_sha'] == owner_sha)
    # First installation of 198: a previously commissioned, confirmed journal
    # predating the *real host boot* is an existing durable baseline. No old
    # fault/unknown/pending state may use this fallback.
    healthy = prior.top_healthy(journal, owner) if scope == 'top' else prior.joint_healthy(journal, owner)
    return healthy and preboot_record(journal, boot_start)


def config_fingerprint(cloud):
    # Compare persisted configuration/ownership, not volatile delivery metadata.
    require(type(cloud) is dict, 'configuration_missing')
    return prior.digest({k: cloud.get(k) for k in ('device_uuid', 'site_id', 'timezone',
                         'config_version', 'settings', 'module_runtime_configurations')})


def precycle(scope, identity, cloud, ha, top, r, release):
    """Two independent samples per scope. Slow Zigbee I/O is outside the common
    actuator lock; revalidate identity, config and journal under the lock.
    """
    now = prior.utc()
    boot, boot_start = prior.boot_info(now)
    require(boot_start <= now, 'host_boot_timestamp_invalid')
    with r.shared_lock():
        old = prior.read_private(prior.LEDGER)
        if old is not None:
            prior.ledger_valid(old)
            # Never discard an unfinished legacy two-journal transaction.
            require(old['phase'] == 'ready', 'legacy_r197_intent_requires_reconciliation')
        owner, path = adapters(scope, identity, cloud, top, r, release)
        record = validate_record(scope, prior.read_private(LEDGERS[scope]))
        if owner is None:
            require(record is None or record['phase'] == 'ready', 'owner_missing_during_intent')
            return True
        journal = top.load_json(path) if scope == 'top' else r.load(path)
        if scope == 'top' and not journal.get('owns_relay') and record is None:
            # First original commissioning/shadow sequence is not recovery.
            return True
        owner_sha = prior.digest(owner)
        if record is not None and record['phase'] == 'ready' and record['boot_id'] == boot:
            if record['owner_sha'] == owner_sha:
                return True
            # A newly and explicitly commissioned owner must still pass the
            # original shadow -> arm sequence. Never use an old checkpoint to
            # clear its lock. Checkpoint is replaced only after original success.
            if (scope == 'top' and journal.get('identity') == IDENTITY
                    and journal.get('commission_id') == owner['commission_id']
                    and journal.get('phase') == 'shadow' and journal.get('shadow_ready') is True
                    and journal.get('locked') is False):
                return True
            healthy_new = prior.top_healthy(journal, owner) if scope == 'top' else prior.joint_healthy(journal, owner)
            require(healthy_new and not preboot_record(journal, boot_start), 'new_owner_not_confirmed')
            # Read back the newly confirmed owner without using prior-boot proof.
        elif record is not None:
            require(record['owner_sha'] == owner_sha, 'owner_changed_since_checkpoint')
        config_sha = config_fingerprint(cloud)
        journal_sha = prior.digest(journal)
        old_boot = previous_checkpoint(scope, record, old, owner, boot, journal, boot_start)
        if record is not None and record['owner_sha'] != owner_sha:
            old_boot = False
    # Local read-only network diagnostic. An unavailable heat contact must
    # not keep the independent heating-pump thread behind the shared lock.
    check_local(scope, ha, top, r, owner, now, boot_start)
    actual = fresh_read(ha, SCOPES[scope])
    sampled = time.monotonic()
    with r.shared_lock():
        from device_config import load_cached_cloud_config, load_device_identity
        fresh_cloud = load_cached_cloud_config()
        fresh_identity = load_device_identity()
        require(prior.exact(fresh_identity) and fresh_identity.get('device_token') == identity.get('device_token')
                and config_fingerprint(fresh_cloud) == config_sha, 'configuration_changed_during_recovery')
        owner2, path2 = adapters(scope, fresh_identity, fresh_cloud, top, r, release)
        require(owner2 == owner and path2 == path, 'owner_changed_during_recovery')
        current = top.load_json(path) if scope == 'top' else r.load(path)
        require(prior.digest(current) == journal_sha and prior.read_private(LEDGERS[scope]) == record
                and prior.read_private(prior.LEDGER) == old, 'journal_changed_during_recovery')
        require(time.monotonic() - sampled <= 15 and ha_states(ha, SCOPES[scope]) == actual,
                'feedback_changed_during_recovery')
        if record is not None and record['phase'] == 'intent':
            data = record['intent']
            require(data['config_sha'] == config_sha
                    and data['actual'] == actual
                    and journal_sha in (data['before_sha'], prior.digest(data['after'])),
                    'interrupted_scope_intent_changed')
            new = data['after']
            if scope == 'top':
                require(original_top_claim(new, owner) and new.get('locked') is False
                        and new.get('relay_on') is actual[PUMP]
                        and (prior.top_healthy(new, owner) or new.get('status') == 'recovered_pending_cycle'),
                        'scope_intent_top_invalid')
            else:
                require(prior.joint_healthy(new, owner) and new['pairs'] == actual,
                        'scope_intent_joint_invalid')
        else:
            if scope == 'joint' and old is not None and prior.INCIDENT_ID in old.get('consumed', []):
                require(not known_incident(current, owner, prior.utc(), boot_start),
                        'legacy_incident_already_consumed')
            new = plan(scope, current, owner, actual, prior.utc(), boot_start, old_boot)
        key = (scope, boot, owner_sha, config_sha, journal_sha,
               record['phase'] if record else None)
        if not SAMPLES[scope].twice(key, actual, sampled):
            status(scope, r, 'waiting_second_direct_zigbee_read')
            return False
        if record is None or record['phase'] != 'intent':
            if new != current:
                # Preserve exact previous journal; no replacement of owner/receipt.
                r.legacy.durable(BACKUPS[scope], {'identity': deepcopy(IDENTITY), 'scope': scope,
                                                 'boot_id': boot, 'before': current})
                record = {**ready(scope, boot, owner), 'phase': 'intent',
                          'intent': {'before_sha': journal_sha, 'after': new, 'actual': actual,
                                     'config_sha': config_sha}}
                r.legacy.durable(LEDGERS[scope], record)
                require(prior.read_private(LEDGERS[scope]) == record, 'scope_intent_not_durable')
        if new != current:
            r.legacy.durable(path, new)
            reread = top.load_json(path) if scope == 'top' else r.load(path)
            require(reread == new, 'scope_journal_reconciliation_not_durable')
        r.legacy.durable(LEDGERS[scope], ready(scope, boot, owner))
        require(prior.read_private(LEDGERS[scope]) == ready(scope, boot, owner), 'scope_ready_not_durable')
        SAMPLES[scope].reset()
        status(scope, r, 'direct_readback_verified_original_controller_next',
               relay_readback=actual, boot_id=boot)
        return True


def checkpoint(scope, identity, cloud, top, r, release):
    with r.shared_lock():
        owner, path = adapters(scope, identity, cloud, top, r, release)
        if owner is None:
            return
        journal = top.load_json(path) if scope == 'top' else r.load(path)
        observed = top.get_local_status(identity) if scope == 'top' else r.get_local_status(identity)
        now = prior.utc()
        healthy = prior.top_healthy(journal, owner) if scope == 'top' else prior.joint_healthy(journal, owner)
        if not (healthy and type(observed) is dict and observed.get('physical_control_active') is True
                and observed.get('status') in (('active',) if scope == 'top' else ('confirmed', 'confirmed_noop'))
                and 0 <= (now - prior.stamp(observed.get('updated_utc'))).total_seconds() <= 90):
            status(scope, r, 'original_controller_not_confirmed')
            return
        boot, _ = prior.boot_info(now)
        rec = validate_record(scope, prior.read_private(LEDGERS[scope]))
        want = ready(scope, boot, owner)
        if rec is None:
            r.legacy.durable(LEDGERS[scope], want)
        elif rec != want:
            # Explicit same-boot re-commissioning was verified by the original
            # controller; never replace an unresolved or earlier-boot record.
            require(rec['phase'] == 'ready' and rec['boot_id'] == boot, 'scope_checkpoint_conflict')
            r.legacy.durable(LEDGERS[scope], want)
        status(scope, r, 'normal_local_control_active', True, boot_id=boot)


def run_cycle(scope, original, identity, cloud, ha):
    # Enter only when F114 heating module matches this unit. Units without F114
    # (e.g. 00013 Lacina) take the original path — heal is a no-op for them.
    import f114_heating_circuit_local as top
    if not top.matches(identity) or installed() != VERSION:
        return original(identity, cloud, ha)
    require(scope in SCOPES, 'scope_invalid')
    import f114_tuv_local_r70 as r
    import f114_joint_release_r72 as release
    try:
        if not precycle(scope, identity, cloud, ha, top, r, release):
            return None
    except Exception as exc:
        SAMPLES[scope].reset()
        try:
            status(scope, r, str(exc) if isinstance(exc, Hold) else type(exc).__name__)
        except Exception:
            pass
        return None
    # Only the existing, reviewed local regulator is permitted to command.
    # Its own lock, mapping, sensor, journal, interlock and timing checks stay.
    out = original(identity, cloud, ha)
    try:
        checkpoint(scope, identity, cloud, top, r, release)
    except Exception:
        # A failed checkpoint never grants recovery authority.
        pass
    return out


def current_status(identity):
    if not prior.exact(identity):
        return None
    if installed() != VERSION:
        return prior.current_status(identity)
    try:
        scopes = {}
        now = prior.utc()
        for name in SCOPES:
            item = prior.read_private(STATUSES[name])
            if type(item) is dict and item.get('identity') == IDENTITY and item.get('scope') == name:
                scopes[name] = {k: item[k] for k in ('reason', 'updated_utc', 'physical_control_resumed') if k in item}
        active = (set(scopes) == set(SCOPES) and all(s.get('physical_control_resumed') is True
                  and 0 <= (now-prior.stamp(s.get('updated_utc'))).total_seconds() <= 120
                  for s in scopes.values()))
        return {'identity': deepcopy(IDENTITY), 'updated_utc': now.isoformat(), 'scopes': scopes,
                'reason': 'normal_boot_checkpoint_ready' if active else 'independent_scope_startup_check',
                'physical_control_resumed': active, 'recovery_writes_relays': False}
    except Exception:
        return None
