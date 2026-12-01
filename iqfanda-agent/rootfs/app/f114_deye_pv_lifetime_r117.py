"""F114 R117: optional native PV lifetime counter for exact DEYE 00015.

The existing R107 shared lock covers the original child and this optional
child. No independent scheduler, cloud command, write or control path.
The core snapshot is already complete before this child is attempted.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

PORT = "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_BG01EV0L-if00-port0"
SIGNATURE = "8e3c1b07897d740a50edbd71dde9d9b22cf674478b634b07675f47e5c0ef5650"
KEY = "vyroba.energie_celkem"
TIMEOUT = 12.0


def word(value):
    return type(value) is int and 0 <= value <= 65535


def exact_identity(words):
    if not isinstance(words, (tuple, list)) or len(words) != 23:
        return False
    if not all(word(v) for v in words) or words[1] not in (1, 0x0500):
        return False
    return hashlib.sha256(b"".join(v.to_bytes(2, "big")
                                   for i, v in enumerate(words) if i != 1)).hexdigest() == SIGNATURE


def decode_counter(words):
    if not isinstance(words, (list, tuple)) or len(words) != 2 or not all(word(v) for v in words):
        raise ValueError("invalid_counter_words")
    raw = words[0] | (words[1] << 16)
    if raw == 0xffffffff:
        raise ValueError("counter_sentinel")
    return raw


def eligible(snapshot, serial_path, identity):
    from f114_deye_telemetry_r107 import matches, SOURCE
    if not matches(identity) or serial_path != PORT:
        return False
    try:
        if (snapshot["serial_path"] != PORT or snapshot["profile_id"] != "deye_50_hybrid_hv"
                or snapshot["telemetry_source"] != SOURCE or snapshot["identity"]["verified"] is not True
                or snapshot["read_only"] is not True or snapshot["complete"] is not True
                or len(snapshot["inverters"]) != 1 or snapshot["inverters"][0]["device_id"] != 1
                or any(x.get("entity_key") == KEY for x in snapshot["entities"])):
            return False
        regs = snapshot["inverters"][0]["registers"]
        return exact_identity([regs[str(i)] for i in range(23)])
    except (KeyError, TypeError, IndexError, AttributeError):
        return False


def entity(raw):
    if type(raw) is not int or not 0 <= raw < 0xffffffff:
        raise ValueError("invalid_counter")
    return {
        "entity_key": KEY, "category": "pv_vstup", "name": "Absolutní výroba FVE",
        "value": raw / 10, "unit": "kWh", "value_type": "number", "quality": "good",
        "source_address": 534,
        "attributes": {"vendor": "deye", "model_family": "sun_sg01hp3_20_50kw_hv",
            "read_only": True, "native_lifetime_counter": True, "not_lifetime": False,
            "registers": [534, 535], "word_order": "low_high", "scale": 0.1, "raw_u32": raw,
            "verification_status": "r117_native_register_map_field_survey_replay"}
    }


def read_native(*, identity, client_factory):
    from f114_deye_telemetry_r107 import matches
    if not matches(identity):
        raise ValueError("foreign_installation")
    client = client_factory(port=PORT, baudrate=9600, bytesize=8, parity="N",
                            stopbits=1, timeout=1.5, retries=0)
    def read(address, count):
        response = client.read_holding_registers(address=address, count=count, device_id=1)
        if response is None or response.isError():
            raise ValueError("read_failed")
        words = response.registers
        if not isinstance(words, (list, tuple)) or len(words) != count or not all(word(v) for v in words):
            raise ValueError("invalid_response")
        return list(words)
    try:
        if not client.connect():
            raise ValueError("connect_failed")
        before = read(0, 23)
        if not exact_identity(before):
            raise ValueError("identity_unverified")
        raw = decode_counter(read(534, 2))
        if read(0, 23) != before:
            raise ValueError("identity_changed")
        return raw
    finally:
        client.close()


def append_optional(snapshot, *, serial_path):
    """Call only inside the existing R107 shared bus lock. Never mutate the
    required snapshot unless one fully verified optional entity is available.
    """
    if serial_path != PORT:
        return False
    try:
        from device_config import load_device_identity
        if not eligible(snapshot, serial_path, load_device_identity()):
            return False
        result = subprocess.run([sys.executable, "-m", "f114_deye_pv_lifetime_r117"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            timeout=TIMEOUT, check=False, cwd=str(Path(__file__).resolve().parent),
            close_fds=True)
        if result.returncode != 0 or len(result.stdout) > 1024:
            return False
        reply = json.loads(result.stdout)
        if not isinstance(reply, dict) or set(reply) != {"raw_u32"}:
            return False
        item = entity(reply["raw_u32"])
    except Exception:
        return False
    snapshot["entities"].append(item)
    return True


def main():
    try:
        from device_config import load_device_identity
        from pymodbus.client import ModbusSerialClient
        raw = read_native(identity=load_device_identity(), client_factory=ModbusSerialClient)
        print(json.dumps({"raw_u32": raw}), flush=True)
        return 0
    except Exception:
        return 1


if __name__ == "__main__":
    sys.exit(main())
