"""F180: authorized, one-shot SolarEast pilot bridge. No startup or control hook."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import os
import stat
from typing import Any
from uuid import UUID

from communication.solareast_readonly import PILOT, PORT, PROFILE, ProbeError, probe_once

COMMAND = "solareast_00016_modbus_readonly_v1"
EXPECTED = {**PILOT, "profile_key": PROFILE, "port_path": PORT,
            "unit_id": 1, "function_code": 3, "read_only": True,
            "scope": "single_probe_no_writes", "exclusive_owner_confirmed": True}


def validate_command(identity, payload, command_id):
    # The UUID and site originate from the provisioned local device identity,
    # not from a cloud request. Older identity files may omit the serial.
    if not isinstance(identity, dict) or any(identity.get(k) != PILOT[k]
                                              for k in ("device_uuid", "site_id")):
        raise ProbeError("LOCAL_IDENTITY_MISMATCH")
    for key in ("serial_number", "device_serial_number"):
        if key in identity and identity[key] != PILOT["serial_number"]:
            raise ProbeError("LOCAL_SERIAL_MISMATCH")
    try:
        if str(UUID(command_id)) != command_id:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ProbeError("INVALID_COMMAND_ID") from None
    if not isinstance(payload, dict) or set(payload) != set(EXPECTED):
        raise ProbeError("EXACT_PROBE_PAYLOAD_REQUIRED")
    for k, expected in EXPECTED.items():
        if type(payload[k]) is not type(expected) or payload[k] != expected:
            raise ProbeError("PROBE_PAYLOAD_MISMATCH_" + k.upper())


def visible_port_owners(path):
    """Best effort in the local process namespace, never proof of host ownership."""
    real = Path(path).resolve(strict=True)
    device = real.stat()
    if not stat.S_ISCHR(device.st_mode):
        raise ProbeError("NOT_CHARACTER_DEVICE")
    owners = set()
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            for fd in (p / "fd").iterdir():
                try:
                    info = fd.stat()
                    if stat.S_ISCHR(info.st_mode) and info.st_rdev == device.st_rdev:
                        owners.add(int(p.name))
                except FileNotFoundError:
                    continue
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            # Refuse ambiguity, do not disable protections to gain visibility.
            raise ProbeError("PORT_OWNER_INSPECTION_DENIED") from None
    return owners


def exclusive_client_factory(**kwargs):
    """Use kernel tty exclusion as well as the existing per-port Agent lock.

    Privileged or external masters can defeat local exclusion; the authorized
    installer must independently confirm the dedicated physical RS485 bus.
    No changes to HA settings, device protections, or other running clients.
    """
    from pymodbus.client import ModbusSerialClient
    import fcntl
    import termios

    port = kwargs["port"]
    if visible_port_owners(port):
        raise ProbeError("SERIAL_PORT_ALREADY_OPEN")
    client = ModbusSerialClient(**kwargs)

    class ExclusiveClient:
        def __init__(self):
            self.fd = None
        def connect(self):
            if visible_port_owners(port):
                raise ProbeError("SERIAL_PORT_ALREADY_OPEN")
            if client.connect() is not True:
                return False
            sock = getattr(client, "socket", None)
            if sock is None or not callable(getattr(sock, "fileno", None)):
                raise ProbeError("SERIAL_FD_NOT_AVAILABLE")
            fd = sock.fileno()
            if os.fstat(fd).st_rdev != Path(port).stat().st_rdev:
                raise ProbeError("SERIAL_FD_TARGET_MISMATCH")
            fcntl.ioctl(fd, termios.TIOCEXCL)
            self.fd = fd
            if visible_port_owners(port) - {os.getpid()}:
                raise ProbeError("SERIAL_PORT_OTHER_OWNER")
            return True
        def read_holding_registers(self, **args):
            if self.fd is None:
                raise ProbeError("SERIAL_EXCLUSIVE_LOCK_REQUIRED")
            return client.read_holding_registers(**args)
        def close(self):
            # Keep TIOCEXCL through the final close; Linux clears it when the
            # last open reference is closed. No premature unlock window.
            client.close()
            self.fd = None
    return ExclusiveClient()


def execute_readonly_command(*, identity, command_id, command_payload,
                             submit_result, probe=None):
    """No generic shell/Modbus interface. Exactly one predetermined FC03 read."""
    try:
        validate_command(identity, command_payload, command_id)
        driver = probe if probe is not None else probe_once
        result = driver(identity=dict(PILOT), profile_key=PROFILE, port_path=PORT,
                        exclusive_owner_confirmed=True,
                        client_factory=exclusive_client_factory)
        if not isinstance(result, dict) or any(result.get(k) != v for k,v in PILOT.items()):
            raise ProbeError("PROBE_RESULT_IDENTITY_MISMATCH")
        if (result.get("profile_key") != PROFILE or result.get("read_only") is not True
                or result.get("writes_performed") is not False
                or result.get("control_enabled") is not False
                or type(result.get("probe_success")) is not bool
                or type(result.get("physical_modbus_read")) is not bool):
            raise ProbeError("PROBE_RESULT_CONTRACT_MISMATCH")
        success = result["probe_success"]
        if success and (result["physical_modbus_read"] is not True
                        or result.get("signature_match") is not True
                        or len(result.get("registers", [])) != 14
                        or len(result.get("identity_reads", [])) != 2):
            raise ProbeError("INCOMPLETE_READ_EVIDENCE")
        result = {**result, "executor": "solareast_cloud_probe",
                  "command_id": command_id, "schema": "solareast_00016_diagnostic_v1",
                  "is_live_stream": False, "control_enabled": False,
                  "manufacturer_model_code_verified": False, "scaling_verified": False}
        reason = None if success else str(result.get("reason") or "PROBE_FAILED")[:120]
    except Exception as exc:
        success = False
        reason = str(exc)[:120] if isinstance(exc, ProbeError) else type(exc).__name__
        result = {**PILOT, "profile_key": PROFILE, "executor": "solareast_cloud_probe",
                  "command_id": command_id, "schema": "solareast_00016_diagnostic_v1",
                  "read_only": True, "writes_performed": False, "control_enabled": False,
                  "probe_success": False, "is_live_stream": False, "reason": reason,
                  "completed_at_utc": datetime.now(timezone.utc).isoformat()}
    # Do not retry physical IO on a result submission failure.
    submit_result(identity=identity, command_id=command_id,
                  status="succeeded" if success else "failed", result=result, error_message=reason)
