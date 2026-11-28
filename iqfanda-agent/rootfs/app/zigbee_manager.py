import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Callable

import websocket

from dual_channel_capabilities import mini_zb2gs_relay_channels
from urllib import error, request


SUPERVISOR_CORE_API_URL = (
    "http://supervisor/core/api"
)

REQUEST_TIMEOUT_SECONDS = 15
ZIGBEE_DISCOVERY_POLL_SECONDS = 2


class HomeAssistantApiError(RuntimeError):
    """Chyba komunikace s Home Assistant Core API."""


def get_supervisor_token() -> str:
    """Vrati token prideleny add-onu Supervisorem."""

    token = os.getenv(
        "SUPERVISOR_TOKEN",
        "",
    ).strip()

    if not token:
        raise HomeAssistantApiError(
            "Promenna SUPERVISOR_TOKEN neni dostupna."
        )

    return token


# F114 R17: a commissioned local owner cannot be overridden by cloud relay commands.
from f114_heating_circuit_local import guarded_ha_request as _f114_guard_ha_request
from f114_aku_live_r68 import guarded_ha_request as _r68_rest, guarded_websocket as _r68_ws, guarded_reconfigure as _r68_reconfigure
from f114_tuv_local_r70 import guarded_rest as _r70_rest, guarded_websocket as _r70_ws, guarded_reconfigure as _r70_reconfigure

from f171_midea_00019_thermostat import guarded_ha_request as _f171_guard_ha_request

@_f171_guard_ha_request
@_f114_guard_ha_request
@_r68_rest
@_r70_rest
def home_assistant_request(
    *,
    path: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> Any:
    """Provede pozadavek na Home Assistant Core API."""

    normalized_path = "/" + path.lstrip("/")
    url = SUPERVISOR_CORE_API_URL + normalized_path

    data = None

    if payload is not None:
        data = json.dumps(payload).encode("utf-8")

    http_request = request.Request(
        url=url,
        data=data,
        method=method,
        headers={
            "Authorization": (
                f"Bearer {get_supervisor_token()}"
            ),
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "TNG-IQ-FANDA-Agent",
        },
    )

    try:
        with request.urlopen(
            http_request,
            timeout=REQUEST_TIMEOUT_SECONDS,
        ) as response:
            response_body = response.read().decode(
                "utf-8",
                errors="strict",
            )

            normalized_response_body = (
                response_body.strip()
            )

            if not normalized_response_body:
                return None

            if normalized_path == "/template":
                if normalized_response_body.startswith(
                    ("[", "{")
                ):
                    try:
                        return json.loads(
                            normalized_response_body
                        )

                    except json.JSONDecodeError as exc:
                        raise HomeAssistantApiError(
                            "Home Assistant sablona "
                            "vratila neplatnou JSON "
                            "odpoved."
                        ) from exc

                return normalized_response_body

            try:
                return json.loads(
                    normalized_response_body
                )

            except json.JSONDecodeError as exc:
                raise HomeAssistantApiError(
                    "Home Assistant API vratilo "
                    "neplatnou JSON odpoved."
                ) from exc

    except error.HTTPError as exc:
        response_body = exc.read().decode(
            "utf-8",
            errors="replace",
        )

        raise HomeAssistantApiError(
            f"Home Assistant API vratilo HTTP "
            f"{exc.code}: {response_body}"
        ) from exc

    except error.URLError as exc:
        raise HomeAssistantApiError(
            "Home Assistant API neni dostupne: "
            f"{exc.reason}"
        ) from exc


@_r68_ws
@_r70_ws
def home_assistant_websocket_request(
    *,
    command_type: str,
    payload: dict[str, Any] | None = None,
) -> Any:
    """Provede jeden prikaz pres Home Assistant WebSocket API."""

    normalized_command_type = str(
        command_type or ""
    ).strip()

    if not normalized_command_type:
        raise ValueError(
            "Typ Home Assistant WebSocket prikazu "
            "nesmi byt prazdny."
        )

    websocket_url = os.environ.get(
        "SUPERVISOR_CORE_WEBSOCKET_URL",
        "ws://supervisor/core/websocket",
    ).strip()

    command: dict[str, Any] = {
        "id": 1,
        "type": normalized_command_type,
    }

    if payload:
        command.update(payload)

    connection = None

    try:
        connection = websocket.create_connection(
            websocket_url,
            timeout=REQUEST_TIMEOUT_SECONDS,
            origin="http://supervisor",
        )

        hello_raw = connection.recv()
        hello = json.loads(hello_raw)

        if hello.get("type") != "auth_required":
            raise HomeAssistantApiError(
                "Home Assistant WebSocket nevyzadal "
                "ocekavanou autentizaci."
            )

        connection.send(
            json.dumps(
                {
                    "type": "auth",
                    "access_token": get_supervisor_token(),
                }
            )
        )

        auth_raw = connection.recv()
        auth = json.loads(auth_raw)

        if auth.get("type") != "auth_ok":
            raise HomeAssistantApiError(
                "Autentizace Home Assistant WebSocket "
                f"selhala: {auth}"
            )

        connection.send(
            json.dumps(command)
        )

        response_raw = connection.recv()
        response = json.loads(response_raw)

        if response.get("id") != command["id"]:
            raise HomeAssistantApiError(
                "Home Assistant WebSocket vratil "
                "odpoved pro jiny pozadavek."
            )

        if response.get("type") != "result":
            raise HomeAssistantApiError(
                "Home Assistant WebSocket vratil "
                f"neocekavany typ odpovedi: {response}"
            )

        if response.get("success") is not True:
            raise HomeAssistantApiError(
                "Home Assistant WebSocket prikaz selhal: "
                f"{response.get('error') or response}"
            )

        return response.get("result")

    except HomeAssistantApiError:
        raise

    except (
        OSError,
        ValueError,
        json.JSONDecodeError,
        websocket.WebSocketException,
    ) as exc:
        raise HomeAssistantApiError(
            "Home Assistant WebSocket neni dostupny "
            f"nebo vratil neplatnou odpoved: {exc}"
        ) from exc

    finally:
        if connection is not None:
            try:
                connection.close()
            except websocket.WebSocketException:
                pass



# ==========================================================
# PHASE28_GENERIC_BINARY_POWER_OUTPUT_0104
# ==========================================================
#
# TNG IQ FANDA classifies Zigbee devices by capability.
#
# Manufacturer, model and user-visible entity/device names
# MUST NOT participate in classification.
#
# Home Assistant domains are used only as adapters to the
# actual Home Assistant control service.
# ==========================================================


BINARY_POWER_OUTPUT_CAPABILITY = (
    "binary_power_output"
)


def get_entity_registry_entries(
) -> list[dict[str, Any]]:
    """Nacte Home Assistant Entity Registry."""

    result = (
        home_assistant_websocket_request(
            command_type=(
                "config/entity_registry/list"
            ),
        )
    )

    if not isinstance(
        result,
        list,
    ):
        raise HomeAssistantApiError(
            "Home Assistant Entity Registry "
            "vratilo neplatny seznam."
        )

    return [
        item
        for item in result
        if (
            isinstance(item, dict)
            and str(
                item.get("entity_id")
                or ""
            ).strip()
        )
    ]


def get_entity_registry_index(
) -> dict[str, dict[str, Any]]:
    """Index Entity Registry podle entity_id."""

    return {
        str(
            item.get("entity_id")
            or ""
        ).strip(): item
        for item in (
            get_entity_registry_entries()
        )
    }


def get_entity_domain(
    entity_id: str,
) -> str:
    """Vrati technickou HA domenu entity."""

    normalized = str(
        entity_id or ""
    ).strip()

    if "." not in normalized:
        return ""

    return normalized.split(
        ".",
        1,
    )[0].strip().lower()


def is_binary_power_output_entity(
    entity: dict[str, Any],
    registry_entry: (
        dict[str, Any]
        | None
    ),
) -> bool:
    """
    Rozpozna obecny binarni vykonovy vystup.

    Rozhodovani je zalozeno na skutecnych
    technickych vlastnostech HA/ZHA.

    Nepouziva:
    - vyrobce,
    - model,
    - friendly_name,
    - uzivatelsky nazev,
    - text za teckou v entity_id.
    """

    if not isinstance(
        entity,
        dict,
    ):
        return False

    if not isinstance(
        registry_entry,
        dict,
    ):
        return False

    platform = str(
        registry_entry.get(
            "platform"
        )
        or ""
    ).strip().lower()

    if (
        platform
        and platform != "zha"
    ):
        return False

    entity_category = str(
        registry_entry.get(
            "entity_category"
        )
        or ""
    ).strip().lower()

    if entity_category in {
        "config",
        "diagnostic",
    }:
        return False

    if registry_entry.get(
        "disabled_by"
    ) not in {
        None,
        "",
    }:
        return False

    entity_id = str(
        entity.get("entity_id")
        or ""
    ).strip()

    domain = get_entity_domain(
        entity_id
    )

    # HA switch je binarni ON/OFF adapter.
    #
    # Konfiguracni/diagnosticke switch entity
    # byly vyrazeny vyse pres Entity Registry.
    if domain == "switch":
        return True

    # Nektera rele jsou v HA reprezentovana
    # jako light, prestoze umi pouze ON/OFF.
    if domain != "light":
        return False

    attributes = entity.get(
        "attributes"
    )

    if not isinstance(
        attributes,
        dict,
    ):
        return False

    supported_modes = (
        attributes.get(
            "supported_color_modes"
        )
    )

    if not isinstance(
        supported_modes,
        (list, tuple, set),
    ):
        return False

    normalized_modes = {
        str(mode or "")
        .strip()
        .lower()
        for mode in supported_modes
        if str(
            mode or ""
        ).strip()
    }

    # Pouze ciste ON/OFF light.
    # Stmivani, jas ani barvy nejsou
    # automaticky technologicky vystup.
    return normalized_modes == {
        "onoff"
    }


def enrich_entity_capabilities(
    entity: dict[str, Any],
    registry_entry: (
        dict[str, Any]
        | None
    ),
) -> dict[str, Any]:
    """Doplni jednotne capability metadata."""

    result = dict(
        entity
    )

    entity_id = str(
        result.get("entity_id")
        or ""
    ).strip()

    registry = (
        registry_entry
        if isinstance(
            registry_entry,
            dict,
        )
        else {}
    )

    result["ha_domain"] = (
        get_entity_domain(
            entity_id
        )
    )

    result["entity_category"] = (
        registry.get(
            "entity_category"
        )
    )

    result["registry_platform"] = (
        registry.get(
            "platform"
        )
    )

    result["translation_key"] = (
        registry.get(
            "translation_key"
        )
    )

    result["original_name"] = (
        registry.get(
            "original_name"
        )
    )

    capabilities: list[str] = []

    if is_binary_power_output_entity(
        result,
        registry_entry,
    ):
        capabilities.append(
            BINARY_POWER_OUTPUT_CAPABILITY
        )

    result["capabilities"] = (
        capabilities
    )

    return result


def find_entities_by_capability(
    entities: list[dict[str, Any]],
    capability: str,
) -> list[dict[str, Any]]:
    """Najde entity podle logicke capability."""

    normalized_capability = str(
        capability or ""
    ).strip()

    if not normalized_capability:
        return []

    found = []

    for entity in entities:

        if not isinstance(
            entity,
            dict,
        ):
            continue

        capabilities = (
            entity.get(
                "capabilities"
            )
        )

        if not isinstance(
            capabilities,
            list,
        ):
            continue

        if normalized_capability in {
            str(item or "").strip()
            for item in capabilities
        }:
            found.append(
                entity
            )

    return found


def get_binary_power_output_service_domain(
    entity_id: str,
) -> str:
    """
    Vrati HA adapter jiz overeneho
    binary_power_output.
    """

    domain = get_entity_domain(
        entity_id
    )

    if domain not in {
        "switch",
        "light",
    }:
        raise ValueError(
            "Binary power output nema "
            "podporovanou HA domenu."
        )

    return domain


def call_binary_power_output_service(
    *,
    entity_id: str,
    desired_on: bool,
) -> dict[str, Any]:
    """
    Ovladne jiz overeny binary_power_output
    pres odpovidajici HA adapter.
    """

    normalized_entity_id = str(
        entity_id or ""
    ).strip()

    domain = (
        get_binary_power_output_service_domain(
            normalized_entity_id
        )
    )

    service = (
        "turn_on"
        if bool(desired_on)
        else "turn_off"
    )

    response = (
        call_home_assistant_service(
            domain=domain,
            service=service,
            payload={
                "entity_id":
                    normalized_entity_id,
            },
        )
    )

    return {
        "capability":
            BINARY_POWER_OUTPUT_CAPABILITY,

        "domain":
            domain,

        "service":
            f"{domain}.{service}",

        "home_assistant_response":
            response,
    }


# ==========================================================
# PHASE25_ZIGBEE_TOPOLOGY_REFRESH_0100
# ==========================================================


def trigger_zha_topology_update(
) -> dict[str, Any]:
    """
    Spusti nativni ZHA topology scan.

    Home Assistant prikaz zha/topology/update
    je fire-and-forget: server spusti scan jako
    background task a neposila standardni result.

    Proto zde zamerne nepouzivame
    home_assistant_websocket_request().
    """

    websocket_url = os.environ.get(
        "SUPERVISOR_CORE_WEBSOCKET_URL",
        "ws://supervisor/core/websocket",
    ).strip()

    connection = None

    try:
        connection = websocket.create_connection(
            websocket_url,
            timeout=REQUEST_TIMEOUT_SECONDS,
            origin="http://supervisor",
        )

        hello = json.loads(
            connection.recv()
        )

        if hello.get("type") != "auth_required":
            raise HomeAssistantApiError(
                "Home Assistant WebSocket "
                "nevyzadal autentizaci."
            )

        connection.send(
            json.dumps(
                {
                    "type": "auth",
                    "access_token":
                        get_supervisor_token(),
                }
            )
        )

        auth = json.loads(
            connection.recv()
        )

        if auth.get("type") != "auth_ok":
            raise HomeAssistantApiError(
                "Autentizace Home Assistant "
                "WebSocket selhala."
            )

        connection.send(
            json.dumps(
                {
                    "id": 1,
                    "type":
                        "zha/topology/update",
                }
            )
        )

        # HA topology handler pouze zalozi
        # background scan a neodesila result.
        # Kratka prodleva umozni predat frame
        # serveru pred uzavrenim spojeni.
        time.sleep(0.25)

        return {
            "ok": True,
            "command":
                "zha/topology/update",
            "scan_started": True,
        }

    except HomeAssistantApiError:
        raise

    except (
        OSError,
        ValueError,
        json.JSONDecodeError,
        websocket.WebSocketException,
    ) as exc:
        raise HomeAssistantApiError(
            "Spusteni ZHA topology scanu "
            f"selhalo: {exc}"
        ) from exc

    finally:
        if connection is not None:
            try:
                connection.close()
            except websocket.WebSocketException:
                pass


@_r68_reconfigure
@_r70_reconfigure
def reconfigure_zha_device(
    *,
    ieee: str,
    progress_callback: (
        Callable[[dict[str, Any]], None]
        | None
    ) = None,
    timeout_seconds: int = 180,
) -> dict[str, Any]:
    """
    Spusti nativni ZHA reconfigure a ceka na cfg_done.

    Prikaz nemaze zarizeni, neotevira parovani,
    nemeni Zigbee sit a nerestartuje ZHA.
    """

    normalized_ieee = str(ieee or "").strip().lower()

    if not normalized_ieee:
        raise ValueError(
            "IEEE adresa Zigbee zarizeni nesmi byt prazdna."
        )

    try:
        normalized_timeout = int(timeout_seconds)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "Timeout ZHA reconfigure musi byt cele cislo."
        ) from exc

    if normalized_timeout < 30 or normalized_timeout > 600:
        raise ValueError(
            "Timeout ZHA reconfigure musi byt 30 az 600 sekund."
        )

    websocket_url = os.environ.get(
        "SUPERVISOR_CORE_WEBSOCKET_URL",
        "ws://supervisor/core/websocket",
    ).strip()

    connection = None
    started_monotonic = time.monotonic()
    event_counts: dict[str, int] = {}
    last_event: dict[str, Any] | None = None

    try:
        connection = websocket.create_connection(
            websocket_url,
            timeout=REQUEST_TIMEOUT_SECONDS,
            origin="http://supervisor",
        )

        hello = json.loads(connection.recv())

        if hello.get("type") != "auth_required":
            raise HomeAssistantApiError(
                "Home Assistant WebSocket nevyzadal autentizaci."
            )

        connection.send(
            json.dumps(
                {
                    "type": "auth",
                    "access_token": get_supervisor_token(),
                }
            )
        )

        auth = json.loads(connection.recv())

        if auth.get("type") != "auth_ok":
            raise HomeAssistantApiError(
                "Autentizace Home Assistant WebSocket selhala."
            )

        connection.send(
            json.dumps(
                {
                    "id": 1,
                    "type": "zha/devices/reconfigure",
                    "ieee": normalized_ieee,
                }
            )
        )

        while True:
            elapsed = time.monotonic() - started_monotonic

            if elapsed >= normalized_timeout:
                raise HomeAssistantApiError(
                    "ZHA reconfigure nebylo dokonceno v casovem limitu."
                )

            connection.settimeout(
                min(
                    REQUEST_TIMEOUT_SECONDS,
                    max(1.0, normalized_timeout - elapsed),
                )
            )

            try:
                response = json.loads(connection.recv())
            except websocket.WebSocketTimeoutException:
                continue

            if response.get("id") != 1:
                continue

            if response.get("type") == "result":
                if response.get("success") is not True:
                    raise HomeAssistantApiError(
                        "Home Assistant ZHA reconfigure selhalo: "
                        f"{response.get('error') or response}"
                    )
                continue

            if response.get("type") == "error":
                raise HomeAssistantApiError(
                    "Home Assistant ZHA reconfigure selhalo: "
                    f"{response.get('error') or response}"
                )

            if response.get("type") != "event":
                continue

            event_data = response.get("event")

            if not isinstance(event_data, dict):
                continue

            event_type = str(
                event_data.get("type") or "unknown"
            ).strip()

            event_counts[event_type] = (
                event_counts.get(event_type, 0) + 1
            )
            last_event = event_data

            if progress_callback is not None:
                progress_callback(
                    {
                        "event_type": event_type,
                        "event_counts": dict(event_counts),
                        "elapsed_seconds": round(elapsed, 1),
                    }
                )

            if event_type == "zha_channel_cfg_done":
                return {
                    "ok": True,
                    "command": "zha/devices/reconfigure",
                    "ieee": normalized_ieee,
                    "event_counts": event_counts,
                    "last_event": last_event,
                    "elapsed_seconds": round(
                        time.monotonic() - started_monotonic,
                        1,
                    ),
                }

    except HomeAssistantApiError:
        raise

    except (
        OSError,
        ValueError,
        json.JSONDecodeError,
        websocket.WebSocketException,
    ) as exc:
        raise HomeAssistantApiError(
            "ZHA reconfigure neni dostupne nebo vratilo "
            f"neplatnou odpoved: {exc}"
        ) from exc

    finally:
        if connection is not None:
            try:
                connection.close()
            except websocket.WebSocketException:
                pass


def get_zha_devices() -> list[dict[str, Any]]:
    """Nacte kompletni seznam zarizeni integrace ZHA."""

    result = home_assistant_websocket_request(
        command_type="zha/devices",
    )

    if not isinstance(result, list):
        raise HomeAssistantApiError(
            "Home Assistant ZHA vratilo "
            "neplatny seznam zarizeni."
        )

    return [
        item
        for item in result
        if isinstance(item, dict)
    ]


def normalize_zha_device(
    device: dict[str, Any],
    *,
    entity_registry_by_entity_id: (
        dict[str, dict[str, Any]]
        | None
    ) = None,
) -> dict[str, Any]:
    """Normalizuje jedno ZHA zarizeni pro cloud."""

    if not isinstance(device, dict):
        raise ValueError(
            "ZHA zarizeni nema platny format."
        )

    signature = device.get("signature")

    if not isinstance(signature, dict):
        signature = {}

    entities = device.get("entities")

    if not isinstance(entities, list):
        entities = []

    neighbors = device.get("neighbors")

    if not isinstance(neighbors, list):
        neighbors = []

    routes = device.get("routes")

    if not isinstance(routes, list):
        routes = []

    endpoint_names = device.get(
        "endpoint_names"
    )

    if not isinstance(endpoint_names, list):
        endpoint_names = []

    normalized_entities = [
        {
            "entity_id": entity.get(
                "entity_id"
            ),
            "name": entity.get("name"),
        }
        for entity in entities
        if isinstance(entity, dict)
        and entity.get("entity_id")
    ]

    normalized_neighbors = [
        {
            "ieee": neighbor.get("ieee"),
            "nwk": neighbor.get("nwk"),
            "lqi": neighbor.get("lqi"),
            "device_type": neighbor.get(
                "device_type"
            ),
            "relationship": neighbor.get(
                "relationship"
            ),
            "rx_on_when_idle": neighbor.get(
                "rx_on_when_idle"
            ),
        }
        for neighbor in neighbors
        if isinstance(neighbor, dict)
    ]

    normalized_routes = [
        {
            "destination": route.get(
                "destination"
            ),
            "next_hop": route.get(
                "next_hop"
            ),
            "status": route.get("status"),
            "memory_constrained": route.get(
                "memory_constrained"
            ),
            "many_to_one": route.get(
                "many_to_one"
            ),
            "route_record_required": route.get(
                "route_record_required"
            ),
        }
        for route in routes
        if isinstance(route, dict)
    ]

    normalized_endpoint_names = [
        str(endpoint.get("name"))
        for endpoint in endpoint_names
        if isinstance(endpoint, dict)
        and endpoint.get("name")
    ]

    manufacturer = (
        device.get("manufacturer")
        or signature.get("manufacturer")
    )

    model = (
        device.get("model")
        or signature.get("model")
    )

    telemetry_entity_inventory = None

    device_reg_id = str(
        device.get("device_reg_id") or ""
    ).strip()

    if device_reg_id:
        try:
            telemetry_entity_inventory = (
                build_entity_inventory(
                    device_reg_id,
                    entity_registry_by_entity_id=(
                        entity_registry_by_entity_id
                    ),
                )
            )
        except HomeAssistantApiError:
            telemetry_entity_inventory = None

    if (
        isinstance(
            telemetry_entity_inventory,
            list,
        )
        and telemetry_entity_inventory
    ):
        normalized_entities = [
            entity
            for entity in telemetry_entity_inventory
            if isinstance(entity, dict)
        ]

    device_capabilities = sorted(
        {
            str(capability)
            for entity in normalized_entities
            if isinstance(entity, dict)
            for capability in (
                entity.get("capabilities")
                if isinstance(
                    entity.get("capabilities"),
                    list,
                )
                else []
            )
            if str(
                capability or ""
            ).strip()
        }
    )

    return {
        "device_reg_id": device.get(
            "device_reg_id"
        ),
        "ieee": device.get("ieee"),
        "nwk": device.get("nwk"),
        "device_type": device.get(
            "device_type"
        ),
        "active_coordinator": bool(
            device.get("active_coordinator")
        ),
        "available": bool(
            device.get("available")
        ),
        "lqi": device.get("lqi"),
        "rssi": device.get("rssi"),
        "last_seen": device.get(
            "last_seen"
        ),
        "manufacturer": manufacturer,
        "model": model,
        "user_given_name": device.get(
            "user_given_name"
        ),
        "area_id": device.get("area_id"),
        "entities": normalized_entities,
        "capabilities": device_capabilities,
        "relay_channels": mini_zb2gs_relay_channels(model, normalized_entities),
        "entity_count": len(
            normalized_entities
        ),
        "endpoint_names": (
            normalized_endpoint_names
        ),
        "neighbors": normalized_neighbors,
        "neighbor_count": len(
            normalized_neighbors
        ),
        "routes": normalized_routes,
        "route_count": len(
            normalized_routes
        ),
    }


def get_zha_telemetry_snapshot() -> dict[str, Any]:
    """Sestavi aktualni snapshot cele Zigbee site."""

    try:
        entity_registry_by_entity_id = (
            get_entity_registry_index()
        )

    except HomeAssistantApiError as exc:
        logging.warning(
            "HA Entity Registry neni dostupny "
            "pro capability klasifikaci: %s",
            exc,
        )

        entity_registry_by_entity_id = {}

    devices = [
        normalize_zha_device(
            device,
            entity_registry_by_entity_id=(
                entity_registry_by_entity_id
            ),
        )
        for device in get_zha_devices()
    ]

    coordinator = next(
        (
            device
            for device in devices
            if device.get(
                "active_coordinator"
            )
        ),
        None,
    )

    end_devices = [
        device
        for device in devices
        if not device.get(
            "active_coordinator"
        )
    ]

    online_device_count = sum(
        1
        for device in end_devices
        if device.get("available") is True
    )

    offline_device_count = (
        len(end_devices)
        - online_device_count
    )

    return {
        "zha_available": True,
        "network_initialized": (
            coordinator is not None
        ),
        "updated_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "coordinator": coordinator,
        "devices": end_devices,
        "device_count": len(
            end_devices
        ),
        "online_device_count": (
            online_device_count
        ),
        "offline_device_count": (
            offline_device_count
        ),
    }


def get_zha_device_telemetry(
    device_reg_id: str,
    *,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Najde ZHA telemetrii podle HA device registry ID."""

    normalized_device_reg_id = str(
        device_reg_id or ""
    ).strip()

    if not normalized_device_reg_id:
        raise ValueError(
            "Device registry ID nesmi byt prazdne."
        )

    if snapshot is None:
        snapshot = (
            get_zha_telemetry_snapshot()
        )

    if not isinstance(snapshot, dict):
        raise ValueError(
            "Snapshot ZHA telemetrie "
            "nema platny format."
        )

    devices = snapshot.get("devices")

    if not isinstance(devices, list):
        return None

    for device in devices:
        if not isinstance(device, dict):
            continue

        current_device_reg_id = str(
            device.get("device_reg_id")
            or ""
        ).strip()

        if (
            current_device_reg_id
            == normalized_device_reg_id
        ):
            return device

    return None


def render_home_assistant_template(
    template: str,
) -> Any:
    """Vyrenderuje Home Assistant Jinja sablonu."""

    normalized_template = str(
        template or ""
    ).strip()

    if not normalized_template:
        raise ValueError(
            "Home Assistant sablona nesmi byt prazdna."
        )

    return home_assistant_request(
        path="/template",
        method="POST",
        payload={
            "template": normalized_template,
        },
    )


def get_home_assistant_config() -> dict[str, Any]:
    """Overi dostupnost Home Assistant Core API."""

    result = home_assistant_request(
        path="/config",
    )

    if not isinstance(result, dict):
        raise HomeAssistantApiError(
            "Home Assistant vratil neplatnou konfiguraci."
        )

    return result


def get_home_assistant_services() -> list[dict[str, Any]]:
    """Nacte seznam dostupnych domen a sluzeb."""

    result = home_assistant_request(
        path="/services",
    )

    if not isinstance(result, list):
        raise HomeAssistantApiError(
            "Home Assistant vratil neplatny seznam sluzeb."
        )

    return result


def get_home_assistant_states() -> list[dict[str, Any]]:
    """Nacte aktualni stavy vsech entit."""

    result = home_assistant_request(
        path="/states",
    )

    if not isinstance(result, list):
        raise HomeAssistantApiError(
            "Home Assistant vratil neplatny seznam entit."
        )

    return [
        item
        for item in result
        if isinstance(item, dict)
        and item.get("entity_id")
    ]


def get_home_assistant_entity_ids() -> set[str]:
    """Vrati mnozinu aktualne existujicich entity_id."""

    return {
        str(item["entity_id"])
        for item in get_home_assistant_states()
    }


def get_entity_state(
    entity_id: str,
) -> dict[str, Any]:
    """Nacte stav jedne konkretni entity."""

    normalized_entity_id = str(
        entity_id or ""
    ).strip()

    if not normalized_entity_id:
        raise ValueError(
            "Entity ID nesmi byt prazdne."
        )

    result = home_assistant_request(
        path=f"/states/{normalized_entity_id}",
    )

    if not isinstance(result, dict):
        raise HomeAssistantApiError(
            "Home Assistant vratil neplatny stav entity "
            f"{normalized_entity_id}."
        )

    return result


def get_entity_device_id(
    entity_id: str,
) -> str | None:
    """Zjisti HA device_id, ke kteremu entita patri."""

    normalized_entity_id = str(
        entity_id or ""
    ).strip()

    if not normalized_entity_id:
        raise ValueError(
            "Entity ID nesmi byt prazdne."
        )

    template = (
        "{{ device_id("
        + json.dumps(normalized_entity_id)
        + ") | default('', true) }}"
    )

    result = render_home_assistant_template(
        template
    )

    if result is None:
        return None

    normalized_device_id = str(result).strip()

    return normalized_device_id or None


def get_device_entity_ids(
    device_id: str,
) -> list[str]:
    """Nacte vsechny entity prirazene k HA zarizeni."""

    normalized_device_id = str(
        device_id or ""
    ).strip()

    if not normalized_device_id:
        raise ValueError(
            "Device ID nesmi byt prazdne."
        )

    template = (
        "{{ device_entities("
        + json.dumps(normalized_device_id)
        + ") | tojson }}"
    )

    result = render_home_assistant_template(
        template
    )

    if isinstance(result, list):
        entity_ids = result

    elif isinstance(result, str):
        try:
            entity_ids = json.loads(result)
        except json.JSONDecodeError as exc:
            raise HomeAssistantApiError(
                "Home Assistant vratil neplatny seznam "
                "entit zarizeni."
            ) from exc

    else:
        raise HomeAssistantApiError(
            "Home Assistant vratil neocekavany "
            "format entit zarizeni."
        )

    if not isinstance(entity_ids, list):
        raise HomeAssistantApiError(
            "Seznam entit zarizeni nema platny format."
        )

    return sorted(
        {
            str(entity_id).strip()
            for entity_id in entity_ids
            if str(entity_id or "").strip()
        }
    )


def get_device_metadata(
    device_id: str,
) -> dict[str, Any]:
    """Nacte zakladni metadata HA zarizeni."""

    normalized_device_id = str(
        device_id or ""
    ).strip()

    if not normalized_device_id:
        raise ValueError(
            "Device ID nesmi byt prazdne."
        )

    template = """
{% set device_id_value = DEVICE_ID %}
{{
  {
    "name": (
      device_attr(device_id_value, "name_by_user")
      or device_attr(device_id_value, "name")
    ),
    "manufacturer": device_attr(
      device_id_value,
      "manufacturer"
    ),
    "model": device_attr(
      device_id_value,
      "model"
    ),
    "sw_version": device_attr(
      device_id_value,
      "sw_version"
    ),
    "hw_version": device_attr(
      device_id_value,
      "hw_version"
    )
  } | tojson
}}
""".replace(
        "DEVICE_ID",
        json.dumps(normalized_device_id),
    )

    result = render_home_assistant_template(
        template
    )

    if isinstance(result, dict):
        metadata = result

    elif isinstance(result, str):
        try:
            metadata = json.loads(result)
        except json.JSONDecodeError as exc:
            raise HomeAssistantApiError(
                "Home Assistant vratil neplatna "
                "metadata zarizeni."
            ) from exc

    else:
        raise HomeAssistantApiError(
            "Home Assistant vratil neocekavany "
            "format metadat zarizeni."
        )

    if not isinstance(metadata, dict):
        raise HomeAssistantApiError(
            "Metadata zarizeni nemaji platny format."
        )

    return {
        "device_id": normalized_device_id,
        "name": metadata.get("name"),
        "manufacturer": metadata.get("manufacturer"),
        "model": metadata.get("model"),
        "sw_version": metadata.get("sw_version"),
        "hw_version": metadata.get("hw_version"),
    }


def build_entity_inventory(
    device_id: str,
    *,
    entity_registry_by_entity_id: (
        dict[str, dict[str, Any]]
        | None
    ) = None,
) -> list[dict[str, Any]]:
    """
    Sestavi inventar vsech entit jednoho HA zarizeni.

    Capability vrstva pouziva technicka metadata,
    ne vyrobce, model ani nazvy.
    """

    inventory: list[
        dict[str, Any]
    ] = []

    registry_index = (
        entity_registry_by_entity_id
        if isinstance(
            entity_registry_by_entity_id,
            dict,
        )
        else {}
    )

    for entity_id in get_device_entity_ids(
        device_id
    ):

        registry_entry = (
            registry_index.get(
                entity_id
            )
        )

        try:
            state = get_entity_state(
                entity_id
            )

            attributes = state.get(
                "attributes",
                {},
            )

            if not isinstance(
                attributes,
                dict,
            ):
                attributes = {}

            raw_entity = {
                "entity_id":
                    entity_id,

                "state":
                    state.get("state"),

                "friendly_name":
                    attributes.get(
                        "friendly_name"
                    ),

                "device_class":
                    attributes.get(
                        "device_class"
                    ),

                "state_class":
                    attributes.get(
                        "state_class"
                    ),

                "unit_of_measurement":
                    attributes.get(
                        "unit_of_measurement"
                    ),

                "attributes":
                    attributes,

                "last_changed":
                    state.get(
                        "last_changed"
                    ),

                "last_updated":
                    state.get(
                        "last_updated"
                    ),
            }

            inventory.append(
                enrich_entity_capabilities(
                    raw_entity,
                    registry_entry,
                )
            )

        except HomeAssistantApiError as exc:

            inventory.append(
                enrich_entity_capabilities(
                    {
                        "entity_id":
                            entity_id,

                        "state":
                            None,

                        "error":
                            str(exc),
                    },
                    registry_entry,
                )
            )

    return inventory

def find_entity_by_device_class(
    entities: list[dict[str, Any]],
    device_class: str,
) -> dict[str, Any] | None:
    """Najde prvni platnou entitu podle device_class."""

    normalized_device_class = str(
        device_class or ""
    ).strip().lower()

    for entity in entities:
        if not isinstance(entity, dict):
            continue

        entity_id = str(
            entity.get("entity_id") or ""
        ).strip()

        if not entity_id.startswith("sensor."):
            continue

        entity_device_class = str(
            entity.get("device_class") or ""
        ).strip().lower()

        if entity_device_class != normalized_device_class:
            continue

        state = str(
            entity.get("state") or ""
        ).strip().lower()

        if state in {
            "",
            "unknown",
            "unavailable",
            "none",
        }:
            continue

        return entity

    return None


def get_integration_entity_ids(
    integration: str,
) -> list[str]:
    """Nacte entity konkretni Home Assistant integrace."""

    normalized_integration = str(
        integration or ""
    ).strip()

    if not normalized_integration:
        raise ValueError(
            "Nazev integrace nesmi byt prazdny."
        )

    template = (
        "{{ integration_entities("
        + json.dumps(normalized_integration)
        + ") | tojson }}"
    )

    result = render_home_assistant_template(
        template
    )

    if isinstance(result, list):
        entity_ids = result

    elif isinstance(result, str):
        try:
            entity_ids = json.loads(result)
        except json.JSONDecodeError as exc:
            raise HomeAssistantApiError(
                "Home Assistant vratil neplatny seznam "
                "entit integrace."
            ) from exc

    else:
        raise HomeAssistantApiError(
            "Home Assistant vratil neocekavany format "
            "entit integrace."
        )

    if not isinstance(entity_ids, list):
        raise HomeAssistantApiError(
            "Entity integrace nemaji platny format."
        )

    return sorted(
        {
            str(entity_id).strip()
            for entity_id in entity_ids
            if str(entity_id or "").strip()
        }
    )


def find_existing_temperature_devices(
) -> list[dict[str, Any]]:
    """
    Najde existujici ZHA zarizeni s platnou
    teplotni entitou.
    """

    zha_entity_ids = set(
        get_integration_entity_ids("zha")
    )

    if not zha_entity_ids:
        return []

    states_by_entity_id = {
        str(state["entity_id"]): state
        for state in get_home_assistant_states()
        if str(state.get("entity_id") or "")
        in zha_entity_ids
    }

    device_ids: set[str] = set()

    for entity_id, state in states_by_entity_id.items():
        attributes = state.get(
            "attributes",
            {},
        )

        if not isinstance(attributes, dict):
            continue

        device_class = str(
            attributes.get("device_class") or ""
        ).strip().lower()

        entity_state = str(
            state.get("state") or ""
        ).strip().lower()

        if device_class != "temperature":
            continue

        if entity_state in {
            "",
            "unknown",
            "unavailable",
            "none",
        }:
            continue

        device_id = get_entity_device_id(
            entity_id
        )

        if device_id:
            device_ids.add(device_id)

    candidates: list[dict[str, Any]] = []

    for device_id in sorted(device_ids):
        metadata = get_device_metadata(
            device_id
        )

        entities = build_entity_inventory(
            device_id
        )

        temperature_entity = (
            find_entity_by_device_class(
                entities,
                "temperature",
            )
        )

        if not isinstance(
            temperature_entity,
            dict,
        ):
            continue

        humidity_entity = (
            find_entity_by_device_class(
                entities,
                "humidity",
            )
        )

        battery_entity = (
            find_entity_by_device_class(
                entities,
                "battery",
            )
        )

        candidates.append(
            {
                "device": metadata,
                "entities": entities,
                "temperature_entity": (
                    temperature_entity
                ),
                "humidity_entity": humidity_entity,
                "battery_entity": battery_entity,
            }
        )

    return candidates



# ==========================================================
# PHASE25_ZHA_DEVICE_DISCOVERY_0197
# ==========================================================


def wait_for_new_device(
    *,
    entity_ids_before: set[str],
    timeout_seconds: int,
    excluded_device_ids: set[str] | None = None,
    zha_devices_before: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Ceka na nove nebo znovu pripojene ZHA zarizeni.

    Primarni detekce pouziva primo inventar ZHA zarizeni
    (device registry ID / IEEE / dostupnost / NWK).

    Puvodni detekce podle novych entity_id zustava jako
    zpetne kompatibilni zaloha.
    """

    try:
        timeout = int(
            timeout_seconds
        )
    except (
        TypeError,
        ValueError,
    ) as exc:
        raise ValueError(
            "Cas cekani musi byt cele cislo."
        ) from exc

    if timeout < 1:
        raise ValueError(
            "Cas cekani musi byt vetsi nez nula."
        )

    normalized_excluded_device_ids = {
        str(
            device_id or ""
        ).strip()
        for device_id in (
            excluded_device_ids
            or set()
        )
        if str(
            device_id or ""
        ).strip()
    }

    def device_keys(
        device: dict[str, Any],
    ) -> list[tuple[str, str]]:
        keys: list[
            tuple[str, str]
        ] = []

        device_reg_id = str(
            device.get(
                "device_reg_id"
            )
            or ""
        ).strip()

        ieee = str(
            device.get("ieee")
            or ""
        ).strip().lower()

        if device_reg_id:
            keys.append(
                (
                    "device_reg_id",
                    device_reg_id,
                )
            )

        if ieee:
            keys.append(
                (
                    "ieee",
                    ieee,
                )
            )

        return keys

    before_by_key: dict[
        tuple[str, str],
        dict[str, Any],
    ] = {}

    for device in (
        zha_devices_before
        or []
    ):
        if not isinstance(
            device,
            dict,
        ):
            continue

        if device.get(
            "active_coordinator"
        ):
            continue

        for key in device_keys(
            device
        ):
            before_by_key[
                key
            ] = device

    deadline = (
        time.monotonic()
        + timeout
    )

    detected_device_id: (
        str | None
    ) = None

    detection_reason: (
        str | None
    ) = None

    while (
        time.monotonic()
        < deadline
    ):
        # ==================================================
        # 1. PRIMARNI DETEKCE PRIMO PRES ZHA DEVICE INVENTAR
        # ==================================================

        current_zha_devices = (
            get_zha_devices()
        )

        for device in (
            current_zha_devices
        ):
            if not isinstance(
                device,
                dict,
            ):
                continue

            if device.get(
                "active_coordinator"
            ):
                continue

            current_device_id = str(
                device.get(
                    "device_reg_id"
                )
                or ""
            ).strip()

            if not current_device_id:
                continue

            if (
                current_device_id
                in normalized_excluded_device_ids
            ):
                continue

            keys = device_keys(
                device
            )

            previous = None

            for key in keys:
                previous = (
                    before_by_key.get(
                        key
                    )
                )

                if previous is not None:
                    break

            # Zcela nove ZHA zarizeni.
            if previous is None:
                detected_device_id = (
                    current_device_id
                )

                detection_reason = (
                    "new_zha_device"
                )

                break

            previous_available = bool(
                previous.get(
                    "available"
                )
            )

            current_available = bool(
                device.get(
                    "available"
                )
            )

            previous_nwk = str(
                previous.get("nwk")
                or ""
            ).strip()

            current_nwk = str(
                device.get("nwk")
                or ""
            ).strip()

            # Drive zname zarizeni muze pri novem
            # parovani pouzit stejny HA registry zaznam
            # i stejne entity_id.
            #
            # Za navrat zarizeni povazujeme:
            # - offline -> online,
            # - nebo zmenu NWK adresy pri online zarizeni.
            rejoined = (
                current_available
                and (
                    not previous_available
                    or (
                        previous_nwk
                        and current_nwk
                        and (
                            previous_nwk
                            != current_nwk
                        )
                    )
                )
            )

            if rejoined:
                detected_device_id = (
                    current_device_id
                )

                detection_reason = (
                    "rejoined_zha_device"
                )

                break

        if detected_device_id:
            break

        # ==================================================
        # 2. ZALOHA — PUVODNI DETEKCE PRES NOVE ENTITY_ID
        # ==================================================

        current_entity_ids = (
            get_home_assistant_entity_ids()
        )

        new_entity_ids = sorted(
            current_entity_ids
            - set(
                entity_ids_before
            )
        )

        for entity_id in (
            new_entity_ids
        ):
            device_id = (
                get_entity_device_id(
                    entity_id
                )
            )

            if not device_id:
                continue

            if (
                device_id
                in normalized_excluded_device_ids
            ):
                continue

            detected_device_id = (
                device_id
            )

            detection_reason = (
                "new_entity_id"
            )

            break

        if detected_device_id:
            break

        time.sleep(
            ZIGBEE_DISCOVERY_POLL_SECONDS
        )

    if not detected_device_id:
        raise HomeAssistantApiError(
            "V povolenem casovem limitu nebylo "
            "nalezeno nove ani znovu pripojene "
            "ZHA zarizeni."
        )

    # ZHA muze entity doplnovat postupne.
    time.sleep(3)

    metadata = get_device_metadata(
        detected_device_id
    )

    try:
        entity_registry_by_entity_id = (
            get_entity_registry_index()
        )

    except HomeAssistantApiError:
        entity_registry_by_entity_id = {}

    entities = build_entity_inventory(
        detected_device_id,
        entity_registry_by_entity_id=(
            entity_registry_by_entity_id
        ),
    )

    temperature_entity = (
        find_entity_by_device_class(
            entities,
            "temperature",
        )
    )

    humidity_entity = (
        find_entity_by_device_class(
            entities,
            "humidity",
        )
    )

    battery_entity = (
        find_entity_by_device_class(
            entities,
            "battery",
        )
    )

    return {
        "device": metadata,
        "entities": entities,
        "temperature_entity": (
            temperature_entity
        ),
        "humidity_entity": (
            humidity_entity
        ),
        "battery_entity": (
            battery_entity
        ),
        "detection_reason": (
            detection_reason
        ),
    }


def find_service_domain(
    services: list[dict[str, Any]],
    domain_name: str,
) -> dict[str, Any] | None:
    """Vyhleda domenu sluzeb podle nazvu."""

    for domain in services:
        if not isinstance(domain, dict):
            continue

        if domain.get("domain") == domain_name:
            return domain

    return None


def get_zigbee_runtime_status() -> dict[str, Any]:
    """
    Zjisti pouze pripravenost Zigbee vrstvy.

    Tato funkce nic neinstaluje, nemeni konfiguraci
    a neotevira parovani.
    """

    ha_config = get_home_assistant_config()
    services = get_home_assistant_services()

    zha_domain = find_service_domain(
        services,
        "zha",
    )

    zha_services: list[str] = []

    if zha_domain:
        raw_services = zha_domain.get(
            "services",
            {},
        )

        if isinstance(raw_services, dict):
            zha_services = sorted(
                str(service_name)
                for service_name in raw_services
            )

    return {
        "home_assistant_available": True,
        "home_assistant_version": (
            ha_config.get("version")
        ),
        "location_name": (
            ha_config.get("location_name")
        ),
        "zha_service_domain_available": (
            zha_domain is not None
        ),
        "zha_services": zha_services,
        "zigbee_network_initialized": (
            zha_domain is not None
        ),
        "permit_join_available": (
            "permit" in zha_services
            or "permit_join" in zha_services
        ),
    }


def call_home_assistant_service(
    *,
    domain: str,
    service: str,
    payload: dict[str, Any] | None = None,
) -> Any:
    """Zavola sluzbu Home Assistant Core API."""

    normalized_domain = str(domain or "").strip()
    normalized_service = str(service or "").strip()

    if not normalized_domain:
        raise ValueError(
            "Domena sluzby nesmi byt prazdna."
        )

    if not normalized_service:
        raise ValueError(
            "Nazev sluzby nesmi byt prazdny."
        )

    return home_assistant_request(
        path=(
            "/services/"
            f"{normalized_domain}/"
            f"{normalized_service}"
        ),
        method="POST",
        payload=payload or {},
    )


def open_zigbee_permit(
    duration_seconds: int = 180,
) -> dict[str, Any]:
    """Otevre ZHA parovaci rezim na zadany cas."""

    try:
        duration = int(duration_seconds)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "Delka parovani musi byt cele cislo."
        ) from exc

    if duration < 1 or duration > 254:
        raise ValueError(
            "Delka parovani musi byt v rozsahu 1 az 254 sekund."
        )

    runtime_status = get_zigbee_runtime_status()

    if not runtime_status.get(
        "zha_service_domain_available"
    ):
        raise HomeAssistantApiError(
            "Domena sluzeb ZHA neni dostupna."
        )

    zha_services = runtime_status.get(
        "zha_services"
    ) or []

    if "permit" not in zha_services:
        raise HomeAssistantApiError(
            "Sluzba zha.permit neni dostupna."
        )

    response = call_home_assistant_service(
        domain="zha",
        service="permit",
        payload={
            "duration": duration,
        },
    )

    return {
        "ok": True,
        "service": "zha.permit",
        "duration_seconds": duration,
        "home_assistant_response": response,
    }


def diagnostic_main() -> None:
    """Vypise diagnostiku bez zmeny systemu."""

    try:
        status = get_zigbee_runtime_status()

        logging.info(
            "Zigbee diagnostika: %s",
            json.dumps(
                status,
                ensure_ascii=False,
                sort_keys=True,
            ),
        )

    except Exception:
        logging.exception(
            "Zigbee diagnostika selhala."
        )
        raise


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    diagnostic_main()
