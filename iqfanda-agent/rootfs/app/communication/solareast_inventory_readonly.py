"""F187: fixed one-page read-only inventory. No startup or control hook."""
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID
import hashlib
import json
import os
import stat
import time

from communication.solareast_readonly import (
    PILOT, PORT, PROFILE, OBSERVED_00016_SIGNATURE, ProbeError, verify_port, words,
)
from communication.solareast_cloud_probe import visible_port_owners

COMMAND = "solareast_00016_inventory_page_v1"
CATALOG_SHA = "6ecf92dd34c14f5265101a403d50790da39f19722c4cc7864140400c8dab6221"
PLAN_SHA = "b421ffabea97eb6b6695677a88e4fb5034a433aaa499e2b67e17161cd60fef69"
PLAN = (
    (3, 0, 15),
    (3, 25, 9),
    (3, 36, 6),
    (3, 43, 5),
    (3, 64, 16),
    (3, 80, 14),
    (3, 114, 16),
    (3, 130, 15),
    (3, 250, 16),
    (3, 266, 16),
    (3, 282, 12),
    (3, 295, 16),
    (3, 311, 16),
    (3, 327, 16),
    (3, 343, 16),
    (3, 359, 16),
    (3, 375, 16),
    (3, 391, 16),
    (3, 407, 4),
    (3, 412, 16),
    (3, 428, 16),
    (3, 444, 16),
    (3, 460, 16),
    (3, 476, 16),
    (3, 492, 16),
    (3, 508, 13),
    (3, 522, 9),
    (3, 532, 6),
    (3, 539, 16),
    (3, 555, 5),
    (3, 768, 8),
    (3, 777, 2),
    (3, 780, 2),
    (3, 787, 5),
    (3, 793, 1),
    (3, 800, 6),
    (3, 816, 4),
    (3, 822, 2),
    (3, 826, 2),
    (3, 830, 1),
    (3, 838, 1),
    (3, 864, 4),
    (3, 929, 1),
    (3, 931, 1),
    (3, 933, 1),
    (3, 935, 1),
    (3, 937, 1),
    (3, 939, 5),
    (3, 947, 1),
    (3, 949, 1),
    (3, 951, 1),
    (3, 953, 1),
    (3, 955, 1),
    (3, 957, 5),
    (3, 969, 5),
    (3, 2048, 6),
    (3, 2059, 16),
    (3, 2075, 16),
    (3, 2091, 16),
    (3, 2107, 1),
    (3, 2110, 2),
    (1, 4096, 2),
    (1, 4114, 4),
    (1, 4120, 1),
    (1, 4122, 1),
    (1, 4125, 1),
    (1, 4128, 16),
    (1, 4144, 16),
    (1, 4160, 16),
)
PAGE_SIZE = 4
PAGE_COUNT = (len(PLAN) + PAGE_SIZE - 1) // PAGE_SIZE
RESULT_SCHEMA = "solareast_inventory_page/1"
RECEIPT_DIR = Path("/config/solareast-00016-inventory-v1")
EXPECTED = {**PILOT, "profile_key": PROFILE, "port_path": PORT,
            "unit_id": 1, "read_only": True, "scope": "inventory_page_no_writes",
            "exclusive_owner_confirmed": True, "catalog_sha256": CATALOG_SHA,
            "plan_sha256": PLAN_SHA}


def need(ok, reason):
    if not ok:
        raise ProbeError(reason)


def utc():
    return datetime.now(timezone.utc).isoformat()


def valid_uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def validate_command(identity, payload, command_id):
    need(isinstance(identity, dict) and all(identity.get(k) == PILOT[k]
         for k in ("device_uuid", "site_id")), "LOCAL_IDENTITY_MISMATCH")
    for k in ("serial_number", "device_serial_number"):
        need(k not in identity or identity[k] == PILOT["serial_number"], "LOCAL_SERIAL_MISMATCH")
    need(valid_uuid(command_id), "INVALID_COMMAND_ID")
    need(isinstance(payload, dict) and set(payload) == set(EXPECTED) | {"scan_id", "page"},
         "EXACT_INVENTORY_PAYLOAD_REQUIRED")
    for k, v in EXPECTED.items():
        need(type(payload[k]) is type(v) and payload[k] == v, "INVENTORY_PAYLOAD_MISMATCH_" + k.upper())
    need(valid_uuid(payload["scan_id"]), "INVALID_SCAN_ID")
    need(type(payload["page"]) is int and 0 <= payload["page"] < PAGE_COUNT, "PAGE_RANGE")


def coil_values(response, count):
    need(response is not None and not response.isError(), "NO_VALID_FC01_RESPONSE")
    bits = getattr(response, "bits", None)
    need(isinstance(bits, list) and len(bits) in (count, ((count + 7) // 8) * 8),
         "INVALID_COIL_COUNT")
    need(all(type(v) is bool for v in bits), "INVALID_COIL_TYPE")
    return tuple(bits[:count])


def exclusive_inventory_client(**kw):
    """No write methods. External masters still require installer confirmation."""
    from pymodbus.client import ModbusSerialClient
    import fcntl
    import termios
    port = kw["port"]
    verify_port(port)
    need(not visible_port_owners(port), "SERIAL_PORT_ALREADY_OPEN")
    client = ModbusSerialClient(**kw)
    class Client:
        fd = None
        def connect(self):
            verify_port(port)
            need(not visible_port_owners(port), "SERIAL_PORT_ALREADY_OPEN")
            if client.connect() is not True:
                return False
            sock = getattr(client, "socket", None)
            need(sock is not None and callable(getattr(sock, "fileno", None)), "SERIAL_FD_NOT_AVAILABLE")
            fd = sock.fileno()
            need(os.fstat(fd).st_rdev == Path(port).stat().st_rdev, "SERIAL_FD_TARGET_MISMATCH")
            fcntl.ioctl(fd, termios.TIOCEXCL)
            need(not (visible_port_owners(port) - {os.getpid()}), "SERIAL_PORT_OTHER_OWNER")
            self.fd = fd
            return True
        def check(self):
            need(self.fd is not None and client.socket is not None
                 and client.socket.fileno() == self.fd
                 and os.fstat(self.fd).st_rdev == Path(port).stat().st_rdev,
                 "SERIAL_EXCLUSIVE_LOCK_REQUIRED")
        def read_holding_registers(self, **args):
            self.check()
            result = client.read_holding_registers(**args)
            self.check()
            return result
        def read_coils(self, **args):
            self.check()
            result = client.read_coils(**args)
            self.check()
            return result
        def close(self):
            try:
                client.close()
            finally:
                self.fd = None
    return Client()


def receipt_create(directory, name, data):
    root = Path(directory)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
         and not (info.st_mode & 0o077), "RECEIPT_DIR_NOT_PRIVATE")
    rootfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fd = None
    try:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=rootfd)
        raw = (json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()
        with os.fdopen(fd, "wb") as f:
            fd = None
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.fsync(rootfd)
        return hashlib.sha256(raw).hexdigest()
    finally:
        if fd is not None:
            os.close(fd)
        os.close(rootfd)


def inventory_page(*, identity, payload, command_id, receipt_dir=RECEIPT_DIR,
                   client_factory=exclusive_inventory_client, lock_factory=None,
                   port_check=verify_port, sleep=time.sleep, monotonic=time.monotonic):
    validate_command(identity, payload, command_id)
    scan_id, page = payload["scan_id"], payload["page"]
    batch = PLAN[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    result = {**PILOT, "schema": RESULT_SCHEMA, "profile_key": PROFILE,
              "catalog_sha256": CATALOG_SHA, "plan_sha256": PLAN_SHA,
              "scan_id": scan_id, "command_id": command_id, "page": page,
              "page_count": PAGE_COUNT, "started_at_utc": utc(),
              "read_only": True, "writes_performed": False, "control_enabled": False,
              "engineering_units_verified": False, "is_live_stream": False,
              "manufacturer_model_verified": False, "identity_verified_for_page": False,
              "page_complete": False, "physical_read": False, "identity_reads": [],
              "records": [], "reason": None}
    stem = f"{scan_id}.page-{page:02d}"
    receipt_create(receipt_dir, f"{command_id}.claim.json", result)
    receipt_create(receipt_dir, stem + ".started.json", result)
    if lock_factory is None:
        from communication.modbus_bus_lock import ziskej_zamek_modbus_sbernice
        lock_factory = ziskej_zamek_modbus_sbernice
    lock, client, locked = None, None, False
    try:
        port_check(PORT)
        lock = lock_factory(PORT)
        locked = lock.acquire(timeout=3)
        need(locked, "BUS_LOCK_BUSY")
        port_check(PORT)
        client = client_factory(port=PORT, baudrate=9600, bytesize=8,
                                parity="N", stopbits=1, timeout=1.2, retries=0)
        need(client.connect() is True, "PORT_NOT_OPEN")
        deadline = monotonic() + 12
        def read(fc, a, n):
            need(monotonic() < deadline, "PAGE_DEADLINE")
            args = dict(address=a, count=n, device_id=1)
            response = client.read_holding_registers(**args) if fc == 3 else client.read_coils(**args)
            values = words(response, n) if fc == 3 else coil_values(response, n)
            result["physical_read"] = True
            sampled = utc()
            sleep(.15)
            return values, sampled
        def identity_read():
            values, sampled = read(3, 0x0360, 4)
            result["identity_reads"].append({"raw_u16": list(values), "sampled_at_utc": sampled})
            need(values == OBSERVED_00016_SIGNATURE, "OBSERVED_SIGNATURE_MISMATCH")
        identity_read()
        for fc, address, count in batch:
            values, sampled = read(fc, address, count)
            for i, value in enumerate(values):
                result["records"].append({"id": f"rtu:fc{fc:02d}:{address+i:04X}",
                    "function_code": fc, "address": address+i, "raw": value,
                    "sampled_at_utc": sampled, "quality": "raw_read",
                    "unit_verified": False, "control_enabled": False})
        identity_read()
        result["identity_verified_for_page"] = True
        result["page_complete"] = True
    except Exception as exc:
        result["reason"] = str(exc) if isinstance(exc, ProbeError) else type(exc).__name__
        sleep(.5)
    finally:
        try:
            if client is not None:
                client.close()
        except Exception:
            result["reason"] = "PORT_CLOSE_FAILED"
            result["page_complete"] = False
        finally:
            if locked:
                lock.release()
    if not result["page_complete"]:
        for row in result["records"]:
            row["quality"] = "partial_unverified"
    result["completed_at_utc"] = utc()
    receipt_create(receipt_dir, stem + ".result.json", result)
    return result


def execute_inventory_command(*, identity, command_id, command_payload, submit_result):
    try:
        result = inventory_page(identity=identity, payload=command_payload, command_id=command_id)
        success = result["page_complete"] is True
        reason = None if success else result["reason"]
    except Exception as exc:
        success = False
        reason = str(exc)[:120] if isinstance(exc, ProbeError) else type(exc).__name__
        result = {**PILOT, "schema": RESULT_SCHEMA, "command_id": command_id,
                  "read_only": True, "writes_performed": False, "control_enabled": False,
                  "page_complete": False, "physical_read": False,
                  "is_live_stream": False, "reason": reason}
    submit_result(identity=identity, command_id=command_id,
                  status="succeeded" if success else "failed", result=result, error_message=reason)
