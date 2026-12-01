"""F114 R107: isolated read-only DEYE snapshot for the exact 00015 pilot.
No device commands, Modbus register writes, relay calls or persistent changes.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

DEVICE = "ec77027b-fea4-464b-bb11-94ea790f2706"
SITE = "d6c0186c-c781-4b4a-993a-90408cce4b7e"
SERIAL = "F800711-TNG-00015"
STATUS_KEY = "f114_deye_telemetry_r107_v1"
LOCK_TIMEOUT = 10.0
READ_TIMEOUT = 120.0
SOURCE = "deye_50_hybrid_hv_live_rs485"
_STATUS_LOCK = threading.Lock()
_status = {"phase": "not_started"}
_changed = time.monotonic()


class DeyeReadError(RuntimeError):
    def __init__(self, code, blocks=()):
        super().__init__(code)
        self.code = code
        self.blocks = tuple(blocks)


def matches(identity):
    return (isinstance(identity, dict)
            and str(identity.get("device_uuid", "")).lower() == DEVICE
            and str(identity.get("site_id", "")).lower() == SITE
            and all(not identity.get(k) or identity[k] == SERIAL
                    for k in ("serial_number", "device_serial_number")))


def mark(phase, **fields):
    global _changed
    now = datetime.now(timezone.utc).isoformat()
    with _STATUS_LOCK:
        _changed = time.monotonic()
        for name in ("error_code", "failed_blocks", "http_status", "entity_count"):
            _status.pop(name, None)
        _status.update(phase=phase, updated_utc=now, **fields)
        if fields.get("error_code"):
            _status["last_error"] = {"phase": phase, "code": fields["error_code"],
                                     "blocks": list(fields.get("failed_blocks", [])), "at_utc": now}
        if phase == "read_ok":
            _status["last_read_ok_utc"] = now
        if phase == "cloud_accepted":
            _status["last_cloud_ok_utc"] = now


def stage_for(identity):
    return mark if matches(identity) else lambda *args, **kwargs: None


def status(identity):
    if not matches(identity):
        return None
    with _STATUS_LOCK:
        # Copy nested fields too, so heartbeat cannot mutate live diagnostics.
        return {"schema_version": 1, **json.loads(json.dumps(_status)),
                "phase_age_s": round(max(0.0, time.monotonic() - _changed), 1)}


def classify(exc):
    if isinstance(exc, DeyeReadError):
        return exc.code, list(exc.blocks)
    message = str(exc)
    if message.startswith("Deye 50 HV identity blok"):
        return "identity_read_failed", [0]
    if message.startswith("Deye 50 HV live read nebyl uplny:"):
        blocks = sorted({int(x) for x in re.findall(r"'address':\s*(\d+)", message[:8192])
                         if 0 <= int(x) <= 65535})
        return "live_blocks_failed", blocks[:16]
    if "Stabilni seriova cesta neexistuje" in message:
        return "serial_path_missing", []
    if "port nelze otevrit" in message:
        return "port_open_failed", []
    if "Komunikator" in message:
        return "communicator_unavailable", []
    if "identity nebyla potvrzena" in message:
        return "identity_unverified", []
    return type(exc).__name__, []


def read_isolated(*, runtime_configuration, profile, serial_path, bus_lock):
    if runtime_configuration.get("read_only") is not True:
        raise DeyeReadError("not_read_only")
    if profile.get("profile_id") != "deye_50_hybrid_hv":
        raise DeyeReadError("wrong_profile")
    if not isinstance(serial_path, str) or not serial_path.startswith("/dev/serial/by-id/"):
        raise DeyeReadError("invalid_serial_path")
    # Hold the EXISTING shared lock for the entire child lifetime. Never release
    # another owner's lock, create a second master, or retry a still-running child.
    mark("waiting_bus")
    if not bus_lock.acquire(timeout=LOCK_TIMEOUT):
        mark("read_error", error_code="bus_lock_timeout", failed_blocks=[])
        raise DeyeReadError("bus_lock_timeout")
    try:
        mark("reading_rs485")
        request = json.dumps({"runtime_configuration": {"read_only": True},
                              "profile": {"profile_id": profile["profile_id"],
                                          "protocol": profile["protocol"]},
                              "serial_path": serial_path}, allow_nan=False)
        try:
            # subprocess.run kills and waits for its own child on TimeoutExpired.
            # If the OS cannot reap the process, the lock remains held: fail safe.
            proc = subprocess.run(
                [sys.executable, "-m", "f114_deye_telemetry_r107"],
                input=request, text=True, encoding="utf-8", stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=READ_TIMEOUT, check=False,
                cwd=str(Path(__file__).resolve().parent), close_fds=True)
        except subprocess.TimeoutExpired as exc:
            raise DeyeReadError("snapshot_timeout") from exc
        if proc.returncode != 0 or len(proc.stdout) > 1024 * 1024:
            raise DeyeReadError("worker_failed")
        try:
            reply = json.loads(proc.stdout)
        except (ValueError, TypeError) as exc:
            raise DeyeReadError("worker_invalid_json") from exc
        if not isinstance(reply, dict):
            raise DeyeReadError("worker_invalid_reply")
        if reply.get("ok") is not True:
            code = reply.get("code")
            if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,80}", code):
                code = "worker_read_failed"
            blocks = reply.get("blocks")
            if not isinstance(blocks, list):
                blocks = []
            raise DeyeReadError(code, [x for x in blocks[:16] if type(x) is int and 0 <= x <= 65535])
        snapshot = reply.get("snapshot")
        if not isinstance(snapshot, dict):
            raise DeyeReadError("invalid_snapshot")
        entities = snapshot.get("entities")
        if (snapshot.get("complete") is not True or snapshot.get("read_only") is not True
                or snapshot.get("profile_id") != "deye_50_hybrid_hv"
                or snapshot.get("telemetry_source") != SOURCE
                or not isinstance(entities, list) or not entities):
            raise DeyeReadError("incomplete_snapshot")
        # F114 R117: independent, bounded optional native PV counter. Preserve
        # all required entities if the supplemental read fails or is unavailable.
        if serial_path == "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_BG01EV0L-if00-port0":
            try:
                from f114_deye_pv_lifetime_r117 import append_optional
                append_optional(snapshot, serial_path=serial_path)
            except Exception:
                pass
        mark("read_ok", entity_count=len(entities))
        return snapshot
    except Exception as exc:
        code, blocks = classify(exc)
        mark("read_error", error_code=code, failed_blocks=blocks)
        raise
    finally:
        bus_lock.release()


def _worker():
    # No cloud token or HA call; input contains only the read-only profile and path.
    try:
        args = json.loads(sys.stdin.read(65536))
        from communication.deye_50_hybrid_hv import _read_snapshot_in_process
        snapshot = _read_snapshot_in_process(**args, bus_lock=threading.Lock())
        reply = {"ok": True, "snapshot": snapshot}
    except Exception as exc:
        code, blocks = classify(exc)
        reply = {"ok": False, "code": code, "blocks": blocks}
    print(json.dumps(reply, ensure_ascii=True, allow_nan=False), flush=True)


if __name__ == "__main__":
    _worker()
