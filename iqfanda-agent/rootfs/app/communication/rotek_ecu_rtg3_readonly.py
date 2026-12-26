"""00011-only Rotek ECU-RTG3 read-only Modbus RTU reader.

Contract:
- Identity is F800711-TNG-00011 only. Other units, including 00019, never enter.
- FC03 holding reads only. No FC06, no register 200, no start/stop, no Zigbee.
- Converter is FTDI A9T872DV, slave 1, 9600 8N1.
- Shared per-port Modbus lock. One probe at a time.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable

from communication.modbus_bus_lock import ziskej_zamek_modbus_sbernice


PROFILE_ID = "rotek_ecu_rtg3_modbus_rtu_readonly_v1"
CAPABILITY = "generator_modbus_probe_v1"
SERIAL = "F800711-TNG-00011"
DEVICE_UUID = "1a882c71-aaf3-4f50-95fc-22cb6962af88"
SITE_ID = "1ebc9f57-15e3-42e6-a418-cfdf6fd598e2"
CONVERTER_SERIAL = "A9T872DV"
CONVERTER_PATH = (
    "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_A9T872DV-if00-port0"
)
COMMUNICATION_STATE = Path(
    os.getenv("IQF_COMMUNICATION_STATE_PATH", "/config/communication.json")
)
SERIAL_PATH_PATTERN = re.compile(
    r"^/dev/serial/by-id/[A-Za-z0-9_.+\-]{8,180}$"
)
BAUDRATE = 9600
SLAVE_ID = 1
TIMEOUT_S = 1.0

# Catalog probe 23-26, F54 blocks, ECU-RTG3 FW 1.8 currents 15-17.
# Register 200 is intentionally absent.
ALLOWED_BLOCKS = (
    (0, 2),
    (9, 2),
    (14, 1),
    (15, 3),
    (18, 9),
)

ALLOWED_ADDRESSES = frozenset(
    address
    for start, count in ALLOWED_BLOCKS
    for address in range(start, start + count)
)


class RotekProbeError(RuntimeError):
    pass


def _str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def identity_is_00011(identity: dict[str, Any] | None) -> bool:
    if not isinstance(identity, dict):
        return False
    uuid = _str(identity.get("device_uuid")).lower()
    site = _str(identity.get("site_id")).lower()
    serial = _str(
        identity.get("serial_number")
        or identity.get("device_serial_number")
    )
    if uuid != DEVICE_UUID or site != SITE_ID:
        return False
    if serial and serial != SERIAL:
        return False
    return True


def attach_capability(
    communication_state: dict[str, Any],
    config: dict[str, Any] | None,
) -> dict[str, Any]:
    """Advertise the probe capability only for the 00011 identity."""
    if not isinstance(communication_state, dict):
        communication_state = {}
    if not identity_is_00011(config):
        return communication_state
    capabilities = communication_state.get("agent_capabilities")
    if not isinstance(capabilities, dict):
        capabilities = {}
    else:
        capabilities = dict(capabilities)
    capabilities[CAPABILITY] = True
    communication_state["agent_capabilities"] = capabilities
    return communication_state


def _load_inventory(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("communicators"), list):
        raise RotekProbeError("Komunikacni inventar Agenta neni dostupny.")
    return [item for item in data["communicators"] if isinstance(item, dict)]


def _is_usb_hub_alias(item: dict[str, Any]) -> bool:
    product = _str(item.get("product")).lower()
    vid = _str(item.get("vid")).upper()
    pid = _str(item.get("pid")).upper()
    return (
        "usb hub" in product
        or "usb2.1 hub" in product
        or (vid == "0BDA" and pid in {"5411", "0411"})
    )


def _is_ftdi_converter(item: dict[str, Any]) -> bool:
    manufacturer = _str(item.get("manufacturer")).upper()
    product = _str(item.get("product")).upper()
    serial = _str(item.get("serial_number"))
    path = _str(item.get("preferred_path"))
    if serial != CONVERTER_SERIAL:
        return False
    if path != CONVERTER_PATH:
        return False
    if manufacturer == "FTDI":
        return True
    return "FT232R" in product or "FTDI" in product or "FTDI" in path.upper()


def validate_probe_input(
    payload: dict[str, Any],
    inventory: list[dict[str, Any]],
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise RotekProbeError("Pozadavek neni objekt.")
    if payload.get("read_only") is not True:
        raise RotekProbeError("Rotek probe musi byt read-only.")
    if payload.get("control_enabled") is not False:
        raise RotekProbeError("Rotek probe nesmi povolit ovladani.")
    if payload.get("probe_profile_id") != PROFILE_ID:
        raise RotekProbeError("Neplatny Rotek profil.")
    if payload.get("communication_type") != "rs485":
        raise RotekProbeError("Generator nema RS485 komunikaci.")
    if payload.get("manufacturer") != "rotek":
        raise RotekProbeError("Nespravny vyrobce generatoru.")
    if type(payload.get("slave_id")) is not int or payload["slave_id"] != SLAVE_ID:
        raise RotekProbeError("Nepovolena Modbus adresa jednotky.")
    if type(payload.get("baudrate")) is not int or payload["baudrate"] != BAUDRATE:
        raise RotekProbeError("Nepovolena rychlost Modbus RTU.")

    communicator_id = _str(payload.get("communicator_id"))
    serial = _str(payload.get("communicator_serial_number"))
    path = _str(payload.get("preferred_path"))

    if serial != CONVERTER_SERIAL or path != CONVERTER_PATH:
        raise RotekProbeError("Rotek 00011 vyzaduje FTDI A9T872DV.")
    if not communicator_id or not SERIAL_PATH_PATTERN.fullmatch(path):
        raise RotekProbeError("Neni urcena stabilni identita prevodniku.")

    matches = [
        item for item in inventory
        if _str(item.get("communicator_id")) == communicator_id
    ]
    if len(matches) != 1:
        raise RotekProbeError("Komunikator neni jednoznacny.")

    selected = matches[0]
    if _is_usb_hub_alias(selected):
        raise RotekProbeError("Vybrany komunikator je USB hub, ne FTDI port.")
    if not _is_ftdi_converter(selected):
        raise RotekProbeError("Rotek profil vyzaduje potvrzeny FTDI prevodnik A9T872DV.")

    stable = selected.get("stable_paths")
    capabilities = selected.get("capabilities")

    if selected.get("connected") is not True or selected.get("status") != "ready":
        raise RotekProbeError("Komunikator neni aktualne pripraven.")
    if (
        _str(selected.get("preferred_path")) != path
        or not isinstance(stable, list)
        or path not in stable
    ):
        raise RotekProbeError("Stabilni cesta neodpovida inventari.")
    if _str(selected.get("serial_number")) != serial:
        raise RotekProbeError("Seriove cislo prevodniku nesouhlasi.")
    if _str(selected.get("type")) not in {"usb_serial", "usb_rs485"}:
        raise RotekProbeError("Vybrany komunikator neni USB seriovy prevodnik.")
    if (
        not isinstance(capabilities, list)
        or "serial" not in capabilities
        or not any(
            item in capabilities
            for item in ("rs485", "rs485_or_rs232", "modbus_rtu")
        )
    ):
        raise RotekProbeError("Vybrane zarizeni nema RS485 moznosti.")

    physical = [
        item for item in inventory
        if isinstance(item, dict)
        and _str(item.get("preferred_path")) == path
    ]
    real_serial = [
        item for item in physical
        if _str(item.get("type")) in {"usb_serial", "usb_rs485"}
        and not _is_usb_hub_alias(item)
        and bool(_str(item.get("serial_number")))
    ]
    if (
        len(real_serial) != 1
        or _str(real_serial[0].get("communicator_id")) != communicator_id
    ):
        raise RotekProbeError("Fyzicky seriovy port neni jednoznacny.")

    return {
        "communicator_id": communicator_id,
        "serial_number": serial,
        "preferred_path": path,
    }


def _read_block(client: Any, start: int, count: int) -> dict[int, int]:
    if (start, count) not in ALLOWED_BLOCKS:
        raise RotekProbeError("Nepovoleny blok registru.")
    if start == 200 or 200 in range(start, start + count):
        raise RotekProbeError("Registr 200 se necte a nezapisuje.")
    if hasattr(client, "write_register") or hasattr(client, "write_registers"):
        # Presence of a writer is allowed; this reader never calls it.
        pass
    try:
        response = client.read_holding_registers(
            address=start,
            count=count,
            device_id=SLAVE_ID,
        )
    except TypeError:
        response = client.read_holding_registers(
            address=start,
            count=count,
            slave=SLAVE_ID,
        )
    except Exception as exc:
        raise RotekProbeError(
            f"Cteni registru {start}:{count} selhalo: {type(exc).__name__}."
        ) from None

    if response is None or response.isError():
        raise RotekProbeError(f"ECU neodpovedela na registry {start}:{count}.")

    values = getattr(response, "registers", None)
    if (
        not isinstance(values, (list, tuple))
        or len(values) != count
        or any(type(value) is not int or not 0 <= value <= 65535 for value in values)
    ):
        raise RotekProbeError(f"Neplatna odpoved registru {start}:{count}.")

    return {start + offset: value for offset, value in enumerate(values)}


def _scaled(
    readings: dict[int, int],
    address: int,
    multiplier: float,
    minimum: float,
    maximum: float,
    digits: int | None = None,
) -> float | int | None:
    raw = readings.get(address)
    if type(raw) is not int:
        return None
    value = raw * multiplier
    if not minimum <= value <= maximum:
        return None
    if digits is None:
        return int(value) if float(value).is_integer() else value
    rounded = round(value, digits)
    if digits == 0:
        return int(rounded)
    return rounded


def decode_readings(readings: dict[int, int]) -> dict[str, Any]:
    energy = None
    if type(readings.get(0)) is int and type(readings.get(1)) is int:
        raw_energy = (readings[1] << 16) | readings[0]
        candidate = raw_energy * 0.1
        if 0 <= candidate <= 999_999_999:
            energy = round(candidate, 1)

    power_factor = _scaled(readings, 9, 0.01, 0, 1.50, 2)
    active_power = _scaled(readings, 10, 0.1, 0, 250, 1)
    remote_word = readings.get(14)
    if type(remote_word) is not int:
        remote_word = None

    current_l1 = _scaled(readings, 15, 0.1, 0, 200, 1)
    current_l2 = _scaled(readings, 16, 0.1, 0, 200, 1)
    current_l3 = _scaled(readings, 17, 0.1, 0, 200, 1)
    voltage_l1 = _scaled(readings, 18, 1.0, 0, 300, 0)
    voltage_l2 = _scaled(readings, 19, 1.0, 0, 300, 0)
    voltage_l3 = _scaled(readings, 20, 1.0, 0, 300, 0)
    coolant = _scaled(readings, 21, 1.0, 0, 180, 0)
    oil = _scaled(readings, 22, 0.01, 0, 20, 2)
    fuel = _scaled(readings, 23, 1.0, 0, 100, 0)
    battery = _scaled(readings, 24, 0.1, 5, 30, 1)
    frequency = _scaled(readings, 25, 0.1, 0, 70, 1)
    rpm = _scaled(readings, 26, 1.0, 0, 4000, 0)

    essential_ok = (
        battery is not None
        and frequency is not None
        and rpm is not None
    )
    voltage_count = sum(
        value is not None
        for value in (voltage_l1, voltage_l2, voltage_l3)
    )

    return {
        "total_electric_energy_kwh": energy,
        "power_factor": power_factor,
        "generator_active_power_kw": active_power,
        "remote_start_input_word": remote_word,
        "remote_start_active": bool(remote_word & 0x0100) if remote_word is not None else None,
        "current_l1_a": current_l1,
        "current_l2_a": current_l2,
        "current_l3_a": current_l3,
        "voltage_l1_v": voltage_l1,
        "voltage_l2_v": voltage_l2,
        "voltage_l3_v": voltage_l3,
        "coolant_temperature_c": coolant,
        "oil_pressure_bar": oil,
        "fuel_level_percent": fuel,
        "fuel_level_status": "available" if fuel is not None else "not_supported_or_invalid",
        "battery_voltage_v": battery,
        "frequency_hz": frequency,
        "rpm": rpm,
        "engine_running": bool(rpm is not None and rpm >= 300),
        "plausible": bool(essential_ok and voltage_count >= 1),
    }


def probe_rotek_ecu_rtg3_readonly(
    payload: dict[str, Any],
    *,
    inventory: list[dict[str, Any]] | None = None,
    client_factory: Callable[..., Any] | None = None,
    identity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if identity is not None and not identity_is_00011(identity):
        raise RotekProbeError("Rotek cteni je jen pro F800711-TNG-00011.")

    if inventory is None:
        inventory = _load_inventory(COMMUNICATION_STATE)

    chosen = validate_probe_input(payload, inventory)

    if client_factory is None:
        from pymodbus.client import ModbusSerialClient
        client_factory = ModbusSerialClient

    path = chosen["preferred_path"]
    lock = ziskej_zamek_modbus_sbernice(path)

    if not lock.acquire(blocking=False):
        raise RotekProbeError("Seriovou sbernici pouziva jiny proces nebo adapter.")

    client = None
    readings: dict[int, int] = {}
    errors: dict[str, str] = {}

    try:
        client = client_factory(
            port=path,
            baudrate=BAUDRATE,
            bytesize=8,
            parity="N",
            stopbits=1,
            timeout=TIMEOUT_S,
            retries=0,
        )
        if not client.connect():
            raise RotekProbeError("Seriovy port nelze otevrit.")

        for start, count in ALLOWED_BLOCKS:
            key = f"{start}:{count}"
            try:
                readings.update(_read_block(client, start, count))
            except RotekProbeError as exc:
                errors[key] = str(exc)

        decoded = decode_readings(readings)
        verified = bool(
            decoded["plausible"] is True
            and len(readings) >= 8
            and {24, 25, 26}.issubset(readings)
        )

        return {
            "profile_id": PROFILE_ID,
            "executor": "rotek_ecu_rtg3_readonly",
            "read_only": True,
            "write_performed": False,
            "communication_type": "rs485",
            "manufacturer": "rotek",
            "communicator_id": chosen["communicator_id"],
            "communicator_serial_number": chosen["serial_number"],
            "serial_path": path,
            "matched_device_id": SLAVE_ID,
            "baudrate": BAUDRATE,
            "function_code": 3,
            "communication_detected": bool(readings),
            "register_readable": bool(readings),
            "profile_verified": verified,
            "phase": (
                "profile_identified" if verified
                else "register_response" if readings
                else "no_response"
            ),
            "raw_registers": {
                str(address): value for address, value in sorted(readings.items())
            },
            "register_errors": errors,
            "telemetry": decoded,
        }
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        lock.release()


def execute_generator_modbus_probe(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
    submit_result: Callable[..., Any],
    probe: Callable[..., dict[str, Any]] | None = None,
) -> None:
    """Cloud handler: FC03 read of ECU-RTG3 on 00011 only."""
    if not identity_is_00011(identity):
        submit_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": "rotek_ecu_rtg3_readonly",
                "phase": "rejected",
                "reason": "IDENTITY_MISMATCH",
                "read_only": True,
                "write_performed": False,
            },
            error_message="IDENTITY_MISMATCH",
        )
        return

    driver = probe if probe is not None else probe_rotek_ecu_rtg3_readonly
    try:
        probe_result = driver(command_payload, identity=identity)
        if not isinstance(probe_result, dict):
            raise RuntimeError("Rotek adapter vratil neplatny vysledek.")
    except Exception as exc:
        submit_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": "rotek_ecu_rtg3_readonly",
                "phase": "probe_failed",
                "read_only": True,
                "write_performed": False,
                "error_type": type(exc).__name__,
            },
            error_message=(
                "Read-only komunikacni test Rotek selhal: "
                + type(exc).__name__
            ),
        )
        return

    verified = (
        probe_result.get("profile_verified") is True
        and probe_result.get("read_only") is True
        and probe_result.get("write_performed") is False
        and probe_result.get("function_code") == 3
    )
    probe_result = dict(probe_result)
    probe_result["worker"] = "command_worker"
    if verified:
        try:
            from generator_soc_runtime_00011 import cache_probe_result
            cache_probe_result(probe_result)
        except Exception:
            pass
    submit_result(
        identity=identity,
        command_id=command_id,
        status="succeeded" if verified else "failed",
        result=probe_result,
        error_message=(
            None if verified
            else "Rotek ECU profil nebyl potvrzen read-only ctenim."
        ),
    )
