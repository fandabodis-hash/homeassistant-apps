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


def _runtime_modules(cloud_config: dict) -> list[dict]:
    runtime = cloud_config.get("module_runtime_configurations")
    modules: list[dict] = []
    if isinstance(runtime, list):
        for item in runtime:
            if isinstance(item, dict) and item.get("module_key"):
                modules.append(item)
    if modules:
        return modules
    for key in module_keys_from_config(cloud_config):
        modules.append({"module_key": key, "module_type": key, "name": key, "status": "unknown", "configuration": {}})
    return modules


def _module_values_from_runtime(item: dict) -> dict:
    configuration = item.get("configuration") if isinstance(item.get("configuration"), dict) else {}
    key = str(item.get("module_key") or "")
    if key == "building":
        indoor = configuration.get("indoor_climate") if isinstance(configuration.get("indoor_climate"), dict) else {}
        return {
            "building_type": configuration.get("building_type"),
            "grid_connected": configuration.get("grid_connected"),
            "main_breaker_phases": configuration.get("main_breaker_phases"),
            "main_breaker_current_a": configuration.get("main_breaker_current_a"),
            "indoor_temperature": indoor.get("temperature_entity"),
            "indoor_humidity": indoor.get("humidity_entity"),
        }
    if key == "photovoltaic":
        communication = configuration.get("communication") if isinstance(configuration.get("communication"), dict) else {}
        return {
            "manufacturer": item.get("manufacturer"),
            "model": item.get("model"),
            "nominal_ac_power_kw": configuration.get("nominal_ac_power_kw"),
            "pv_array_power_kwp": configuration.get("pv_array_power_kwp"),
            "battery_capacity_kwh": configuration.get("battery_capacity_kwh"),
            "communication_type": communication.get("type") or item.get("communication_type"),
        }
    if key in {"battery", "battery_converter", "battery_storage"}:
        return {
            "manufacturer": item.get("manufacturer"),
            "model": item.get("model"),
        }
    if key == "pv_surplus_control":
        targets = []
        raw_targets = configuration.get("targets")
        if isinstance(raw_targets, list):
            for raw in raw_targets:
                if not isinstance(raw, dict):
                    continue
                conditions = raw.get("conditions") if isinstance(raw.get("conditions"), dict) else {}
                output = raw.get("output") if isinstance(raw.get("output"), dict) else {}
                sensors = []
                for sensor in raw.get("sensors") or []:
                    if isinstance(sensor, dict):
                        sensors.append(
                            {
                                "role": sensor.get("role"),
                                "status": sensor.get("status"),
                                "source": sensor.get("source"),
                            }
                        )
                targets.append(
                    {
                        "id": raw.get("id"),
                        "name": raw.get("name"),
                        "type": raw.get("type"),
                        "enabled": raw.get("enabled"),
                        "conditions": {"target_temperature_c": conditions.get("target_temperature_c")},
                        "output": {"type": output.get("type"), "source": output.get("source"), "status": output.get("status")},
                        "sensors": sensors,
                    }
                )
        return {
            "enabled": item.get("enabled", configuration.get("enabled")),
            "targets": targets,
        }
    return {}


def _entities_for_module(values: list[dict], module_key: str) -> list[dict]:
    entities = []
    for item in values:
        if not isinstance(item, dict):
            continue
        if str(item.get("module_key") or "") != module_key:
            continue
        entities.append(
            {
                "entity_key": item.get("entity_key"),
                "value": item.get("value"),
                "unit": item.get("unit"),
                "quality": item.get("quality"),
                "module_key": module_key,
            }
        )
    return entities


def build_portal_bundle(
    *,
    schema: dict,
    cloud_config: dict | None = None,
    source: str | None = None,
) -> dict:
    """Portal-shaped read model for the paired house. No control fields."""
    cloud_config = cloud_config if isinstance(cloud_config, dict) else {}
    values = schema.get("values") if isinstance(schema.get("values"), list) else []
    runtime = _runtime_modules(cloud_config)
    modules = []
    for item in runtime:
        key = str(item.get("module_key") or "")
        modules.append(
            {
                "module_key": key,
                "module_type": item.get("module_type") or key,
                "name": item.get("name") or key,
                "status": item.get("status") or "unknown",
                "manufacturer": item.get("manufacturer"),
                "model": item.get("model"),
                "values": _module_values_from_runtime(item),
            }
        )
    if not modules:
        for key in schema.get("module_keys") or []:
            modules.append(
                {
                    "module_key": str(key),
                    "module_type": str(key),
                    "name": str(key),
                    "status": "unknown",
                    "manufacturer": None,
                    "model": None,
                    "values": {},
                }
            )
    site_id = str(
        schema.get("site_id")
        or cloud_config.get("site_id")
        or ""
    )
    overview = {
        "device_uuid": schema.get("house_device_uuid"),
        "serial_number": schema.get("house_serial"),
        "device_status": schema.get("device_status") or "online",
        "site_id": site_id,
        "site_name": schema.get("site_name") or cloud_config.get("site_name") or schema.get("house_name"),
        "site_type": schema.get("site_type") or "house",
        "modules": modules,
        "connections": [],
        "weather": schema.get("weather"),
    }
    photovoltaic = {
        "device_uuid": schema.get("house_device_uuid"),
        "serial_number": schema.get("house_serial"),
        "module_key": "photovoltaic",
        "entities": _entities_for_module(values, "photovoltaic")
        or [item for item in values if isinstance(item, dict)],
        "entity_count": 0,
    }
    photovoltaic["entity_count"] = len(photovoltaic["entities"])
    bundle = {
        "read_only": True,
        "control_allowed": False,
        "source": source or schema.get("source") or "lan",
        "house_serial": schema.get("house_serial"),
        "house_device_uuid": schema.get("house_device_uuid"),
        "house_name": schema.get("house_name"),
        "site_id": site_id,
        "display_serial": schema.get("display_serial"),
        "display_device_uuid": schema.get("display_device_uuid"),
        "software_version": schema.get("software_version"),
        "module_keys": list(schema.get("module_keys") or [item["module_key"] for item in modules]),
        "values": values,
        "overview": overview,
        "photovoltaic": photovoltaic,
        "heat_pump_schema": schema.get("heat_pump_schema") if isinstance(schema.get("heat_pump_schema"), dict) else {},
        "generated_at": schema.get("generated_at") or datetime.now(timezone.utc).isoformat(),
    }
    return bundle


def portal_from_schema(schema: dict, cloud_config: dict | None = None) -> dict:
    if not isinstance(schema, dict):
        raise ValueError("schema missing")
    if schema.get("read_only") is not True or schema.get("control_allowed") is not False:
        raise PermissionError("schema is not read-only")
    existing = schema.get("portal")
    if isinstance(existing, dict) and existing.get("overview"):
        portal = dict(existing)
        portal["read_only"] = True
        portal["control_allowed"] = False
        portal["source"] = schema.get("source") or portal.get("source")
        return portal
    return build_portal_bundle(schema=schema, cloud_config=cloud_config, source=schema.get("source"))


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
    schema = build_house_schema(
        identity=identity,
        cloud_config=cloud_config,
        communication=communication,
        pairing=pairing,
    )
    schema["site_id"] = identity.get("site_id") or cloud_config.get("site_id")
    schema["portal"] = build_portal_bundle(schema=schema, cloud_config=cloud_config, source="lan")
    return schema
