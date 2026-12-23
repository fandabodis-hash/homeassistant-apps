"""Read-only live schema for a paired display.

This module only reads local snapshots. It never writes relays, registers,
or cloud commands. Pairing is supplied by cloud config and is not tied to
one serial.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DISPLAY_PORT = 8100
PAIRING_KEY = "display_pairing_v1"


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def load_pairing(cloud_config: dict | None) -> dict | None:
    if not isinstance(cloud_config, dict):
        return None
    settings = cloud_config.get("settings")
    if not isinstance(settings, dict):
        return None
    pairing = settings.get(PAIRING_KEY)
    if not isinstance(pairing, dict):
        return None
    if pairing.get("read_only") is not True or pairing.get("control_allowed") is not False:
        return None
    role = str(pairing.get("role") or "")
    if role not in {"house", "display"}:
        return None
    house_uuid = str(pairing.get("house_device_uuid") or "").strip()
    display_uuid = str(pairing.get("display_device_uuid") or "").strip()
    token = str(pairing.get("lan_token") or "").strip()
    if not house_uuid or not display_uuid or not token or house_uuid == display_uuid:
        return None
    return pairing


def _leaf_values(node: Any, prefix: str, out: list[dict]) -> None:
    if isinstance(node, dict):
        if "entity_key" in node and "value" in node:
            out.append(
                {
                    "entity_key": str(node.get("entity_key")),
                    "value": node.get("value"),
                    "unit": node.get("unit"),
                    "module_key": node.get("module_key"),
                    "quality": node.get("quality"),
                }
            )
            return
        for key, value in node.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            _leaf_values(value, path, out)
        return
    if isinstance(node, list):
        for index, value in enumerate(node):
            _leaf_values(value, f"{prefix}.{index}" if prefix else str(index), out)
        return
    if prefix and isinstance(node, (str, int, float, bool)):
        out.append({"entity_key": prefix, "value": node, "unit": None, "module_key": None, "quality": None})


def collect_values(communication: dict) -> list[dict]:
    values: list[dict] = []
    entities = communication.get("entities")
    if isinstance(entities, list):
        for item in entities:
            if isinstance(item, dict) and item.get("entity_key") is not None:
                values.append(
                    {
                        "entity_key": str(item.get("entity_key")),
                        "value": item.get("value"),
                        "unit": item.get("unit"),
                        "module_key": item.get("module_key"),
                        "quality": item.get("quality"),
                    }
                )
    if values:
        return values
    _leaf_values(communication, "", values)
    return values


def module_keys_from_config(cloud_config: dict) -> list[str]:
    keys: list[str] = []
    runtime = cloud_config.get("module_runtime_configurations")
    if isinstance(runtime, list):
        for item in runtime:
            if isinstance(item, dict) and item.get("module_key"):
                keys.append(str(item.get("module_key")))
    active = cloud_config.get("active_modules")
    if isinstance(active, list):
        for item in active:
            text = str(item)
            if text and text not in keys:
                keys.append(text)
    return keys


def build_house_schema(
    *,
    identity: dict,
    cloud_config: dict,
    communication: dict,
    pairing: dict,
) -> dict:
    serial = str(identity.get("device_serial_number") or identity.get("serial_number") or "")
    device_uuid = str(identity.get("device_uuid") or "")
    expected_uuid = str(pairing.get("house_device_uuid") or "")
    expected_serial = str(pairing.get("house_serial") or "")
    if device_uuid != expected_uuid or (expected_serial and serial and serial != expected_serial):
        raise ValueError("house identity does not match pairing")
    values = collect_values(communication)
    return {
        "read_only": True,
        "control_allowed": False,
        "source": "lan",
        "house_serial": expected_serial or serial,
        "house_device_uuid": device_uuid,
        "house_name": identity.get("device_name") or cloud_config.get("device_name"),
        "display_serial": pairing.get("display_serial"),
        "display_device_uuid": pairing.get("display_device_uuid"),
        "software_version": identity.get("software_version"),
        "module_keys": module_keys_from_config(cloud_config),
        "values": values,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def load_local_house_schema(
    *,
    device_path: Path,
    cloud_config_path: Path,
    communication_path: Path,
) -> dict:
    identity = _read_json(device_path)
    cloud_config = _read_json(cloud_config_path)
    pairing = load_pairing(cloud_config)
    if pairing is None or pairing.get("role") != "house":
        raise PermissionError("unit is not paired as a house display source")
    communication = _read_json(communication_path)
    return build_house_schema(
        identity=identity,
        cloud_config=cloud_config,
        communication=communication,
        pairing=pairing,
    )
