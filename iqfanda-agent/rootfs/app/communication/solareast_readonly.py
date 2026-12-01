"""F179 development-only SolarEast RTU read-only profile. No startup hook."""
from datetime import datetime, timezone
from pathlib import Path
import stat
import time

PROFILE = "solareast_12kw_230v_1ph_prototype_v1"
PILOT = {"serial_number": "F800711-TNG-00016",
         "device_uuid": "e08b4744-4154-4ef5-b0fe-6ddaedaf6116",
         "site_id": "5def8d5d-23d6-4f6f-8ee1-89c872ae8229"}
PORT = "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_BG01FGDW-if00-port0"
SIGNATURE = (446, 0, 1, 143)
# F187: exact measured 00016 firmware word, no model/scaling/write approval.
OBSERVED_00016_SIGNATURE = (448, 0, 1, 143)
PILOT_SIGNATURES = (SIGNATURE, OBSERVED_00016_SIGNATURE)
ADDRESSES = (0x004A, 0x0050, 0x0054, 0x0059, 0x0074, 0x0021, 0x0305)


class ProbeError(RuntimeError):
    pass


def utc():
    return datetime.now(timezone.utc).isoformat()


def verify_port(path):
    p = Path(path)
    if not p.is_symlink():
        raise ProbeError("EXACT_FTDI_SYMLINK_REQUIRED")
    real = p.resolve(strict=True)
    if real.parent != Path("/dev") or not real.name.startswith("ttyUSB"):
        raise ProbeError("UNEXPECTED_FTDI_TARGET")
    if not stat.S_ISCHR(real.stat().st_mode):
        raise ProbeError("NOT_CHARACTER_DEVICE")


def words(response, count):
    if response is None or response.isError():
        raise ProbeError("NO_VALID_FC03_RESPONSE")
    v = getattr(response, "registers", None)
    if not isinstance(v, list) or len(v) != count:
        raise ProbeError("INVALID_REGISTER_COUNT")
    if any(type(x) is not int or not 0 <= x <= 65535 for x in v):
        raise ProbeError("INVALID_RAW_U16")
    return tuple(v)


def probe_once(*, identity, profile_key, port_path, exclusive_owner_confirmed,
               client_factory=None, lock_factory=None, port_check=verify_port,
               sleep=time.sleep):
    """One bounded pilot read, inert until called. No transport fallback.

    Caller must verify exclusive physical bus ownership, including other
    processes/HA add-ons; the Agent lock alone is in-process only.
    Raw words are not validated engineering measurements or control inputs.
    Dependency injection exists for tests; production uses the default lock.
    """
    if not isinstance(identity, dict) or any(identity.get(k) != v for k, v in PILOT.items()):
        raise ProbeError("PILOT_IDENTITY_MISMATCH")
    if profile_key != PROFILE or port_path != PORT:
        raise ProbeError("PROFILE_OR_PORT_MISMATCH")
    if exclusive_owner_confirmed is not True:
        raise ProbeError("EXCLUSIVE_BUS_OWNER_REQUIRED")
    port_check(port_path)
    if client_factory is None:
        from pymodbus.client import ModbusSerialClient
        client_factory = ModbusSerialClient
    if lock_factory is None:
        from communication.modbus_bus_lock import ziskej_zamek_modbus_sbernice
        lock_factory = ziskej_zamek_modbus_sbernice
    result = {**PILOT, "profile_key": PROFILE, "read_only": True,
              "writes_performed": False, "control_enabled": False,
              "physical_modbus_read": False, "probe_success": False,
              "manufacturer_model_code_verified": False,
              "scaling_verified": False, "signature_match": False,
              "historical_signature": list(SIGNATURE), "registers": [],
              "identity_reads": [], "started_at_utc": utc(), "reason": None}
    lock = lock_factory(port_path)
    if not lock.acquire(timeout=3):
        raise ProbeError("BUS_LOCK_BUSY")
    client = None
    try:
        # Recheck after acquisition; no scan or alternate /dev/tty fallback.
        port_check(port_path)
        client = client_factory(port=port_path, baudrate=9600, bytesize=8,
                                parity="N", stopbits=1, timeout=1.2, retries=0)
        if client.connect() is not True:
            raise ProbeError("PORT_NOT_OPEN")

        def read(address, count):
            v = words(client.read_holding_registers(address=address, count=count,
                                                    device_id=1), count)
            result["physical_modbus_read"] = True
            sleep(0.15)
            return v

        ident = read(0x0360, 4)
        result["identity_reads"].append({"raw_u16": list(ident), "sampled_at_utc": utc()})
        if ident not in PILOT_SIGNATURES:
            raise ProbeError("HISTORICAL_SIGNATURE_MISMATCH")
        result["signature_match"] = True
        for round_number in (1, 2):
            for address in ADDRESSES:
                value = read(address, 1)[0]
                result["registers"].append({"round": round_number, "function_code": 3,
                    "address": address, "raw_u16": value, "unit_verified": False,
                    "sampled_at_utc": utc()})
        ident_end = read(0x0360, 4)
        result["identity_reads"].append({"raw_u16": list(ident_end), "sampled_at_utc": utc()})
        if ident_end != ident:
            result["signature_match"] = False
            raise ProbeError("IDENTITY_CHANGED_DURING_READ")
        result["probe_success"] = True
    except Exception as exc:
        result["reason"] = str(exc) if isinstance(exc, ProbeError) else type(exc).__name__
    finally:
        try:
            if client is not None:
                client.close()
        except Exception:
            result["probe_success"] = False
            result["reason"] = "PORT_CLOSE_FAILED"
        finally:
            lock.release()
    result["completed_at_utc"] = utc()
    return result
