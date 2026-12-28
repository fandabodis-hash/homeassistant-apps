"""Cloudovy vykonavatel prikazu TNG IQ FANDA Agentu."""

import json
from datetime import datetime, timedelta, timezone
import logging
import os
import time
from pathlib import Path
from typing import Any

from communication.inverter_control_adapter import (
    execute_battery_control_from_cloud_config,
)
from communication.inverter_adapter import (
    probe_inverter_modbus,
)
from communication.pylontech_us5000 import (
    probe_pylontech_us5000,
)
from communication.foxess_remote_control_probe import (
    probe_foxess_remote_control_from_cloud_config,
)
from communication.deye_50_hv_register_survey import (
    probe_deye_50_hv_register_survey_from_cloud_config,
)
from agent_updater import (
    AgentUpdateError,
    clear_pending_agent_update,
    load_pending_agent_update,
    pending_update_age_seconds,
    read_installed_agent_version,
    save_pending_agent_update,
    trigger_agent_update,
    update_pending_agent_update,
    utc_now_iso,
    validate_update_target,
)
from device_config import load_cached_cloud_config
from host.cloud_client import cloud_client
from spot_battery_intent import save_spot_battery_intent
from spot_boiler_intent import save_spot_boiler_intent
from pv_surplus_target_control import (
    apply_pv_surplus_target_intent,
    reconcile_expired_pv_surplus_target_intents,
)
from zigbee_manager import (
    HomeAssistantApiError,
    call_binary_power_output_service,
    call_home_assistant_service,
    find_entities_by_capability,
    find_existing_temperature_devices,
    get_binary_power_output_service_domain,
    get_entity_device_id,
    get_entity_state,
    get_home_assistant_entity_ids,
    get_zha_devices,
    open_zigbee_permit,
    reconfigure_zha_device,
    trigger_zha_topology_update,
    wait_for_new_device,
)
from wifi_manager import discover_home_assistant_wifi_devices
from wifi_native_onboarding import (
    discover_native_wifi_infrastructure,
    onboard_shelly_access_point,
)


DEVICE_CONFIG_PATH = Path(
    os.getenv(
        "IQF_DEVICE_CONFIG_PATH",
        "/config/device.json",
    )
)

CLAIM_INTERVAL_SECONDS = 2
ERROR_RETRY_SECONDS = 15

ZIGBEE_RECONFIGURE_MARKER_PATH = Path(
    os.getenv(
        "IQF_ZIGBEE_RECONFIGURE_MARKER_PATH",
        "/data/zigbee_device_reconfigure_pending.json",
    )
)

ZIGBEE_RECONFIGURE_WAIT_SECONDS = 24 * 60 * 60
ZIGBEE_RECONFIGURE_TIMEOUT_SECONDS = 180
ZIGBEE_RECONFIGURE_POLL_SECONDS = 15

_zigbee_reconfigure_next_check_monotonic = 0.0



# PHASE28_R160_FIX2_COMMAND_PAYLOAD_SECRET_REDACTION_START
_PHASE28_R160_FIX2_SENSITIVE_PAYLOAD_KEYS = {
    "password",
    "wifi_password",
    "target_wifi_password",
    "pass",
    "passwd",
    "psk",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "api_key",
    "authorization",
}


def redact_sensitive_payload_for_logging(value):
    """Return a copy safe for logs and command result previews."""
    if isinstance(value, dict):
        safe = {}
        for key, item in value.items():
            key_text = str(key)
            key_lower = key_text.lower()
            if (
                key_lower in _PHASE28_R160_FIX2_SENSITIVE_PAYLOAD_KEYS
                or "password" in key_lower
                or "secret" in key_lower
                or key_lower.endswith("_token")
            ):
                safe[key_text] = "***REDACTED***"
            else:
                safe[key_text] = redact_sensitive_payload_for_logging(item)
        return safe

    if isinstance(value, list):
        return [
            redact_sensitive_payload_for_logging(item)
            for item in value
        ]

    return value
# PHASE28_R160_FIX2_COMMAND_PAYLOAD_SECRET_REDACTION_END

def load_device_identity() -> dict[str, Any]:
    """Nacte cloudovou identitu a token zarizeni."""

    if not DEVICE_CONFIG_PATH.exists():
        raise FileNotFoundError(
            f"Konfiguracni soubor zarizeni neexistuje: "
            f"{DEVICE_CONFIG_PATH}"
        )

    with DEVICE_CONFIG_PATH.open(
        "r",
        encoding="utf-8-sig",
    ) as file:
        identity = json.load(file)

    for field_name in (
        "device_uuid",
        "device_token",
    ):
        if not identity.get(field_name):
            raise ValueError(
                f"V konfiguraci zarizeni chybi pole: "
                f"{field_name}"
            )

    return identity


def require_cloud_success(
    response: dict[str, Any],
    operation: str,
) -> dict[str, Any]:
    """Overi sjednocenou odpoved cloudoveho klienta."""

    if not isinstance(response, dict):
        raise RuntimeError(
            f"{operation}: cloudovy klient vratil "
            "neplatny format."
        )

    if not response.get("ok"):
        raise RuntimeError(
            f"{operation}: "
            f"{response.get('error') or 'neznamy problem'}"
        )

    data = response.get("data")

    if data is None:
        return {}

    if not isinstance(data, dict):
        raise RuntimeError(
            f"{operation}: cloud vratil neplatna data."
        )

    return data


def claim_command(
    identity: dict[str, Any],
) -> dict[str, Any] | None:
    """Vyzvedne nejstarsi dostupny prikaz zarizeni."""

    response = cloud_client.claim_device_command(
        device_token=identity["device_token"],
    )

    data = require_cloud_success(
        response,
        "Vyzvednuti prikazu",
    )

    command = data.get("command")

    if command is None:
        return None

    if not isinstance(command, dict):
        raise ValueError(
            "Cloud vratil neplatny format prikazu."
        )

    for field_name in (
        "id",
        "command_type",
        "payload",
    ):
        if field_name not in command:
            raise ValueError(
                f"V prijatem prikazu chybi pole: "
                f"{field_name}"
            )

    return command


def submit_command_result(
    *,
    identity: dict[str, Any],
    command_id: str,
    status: str,
    result: dict[str, Any] | None = None,
    error_message: str | None = None,
) -> dict[str, Any]:
    """Odesle prubezny nebo konecny stav prikazu."""

    response = cloud_client.submit_device_command_result(
        device_token=identity["device_token"],
        command_id=command_id,
        status=status,
        result=result,
        error_message=error_message,
    )

    return require_cloud_success(
        response,
        f"Ulozeni stavu {status}",
    )


def normalize_duration_seconds(
    raw_duration: Any,
) -> int:
    """Overi delku Zigbee parovaciho rezimu."""

    try:
        duration = int(raw_duration)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "Delka Zigbee parovani musi byt cele cislo."
        ) from exc

    if duration < 1 or duration > 254:
        raise ValueError(
            "Delka Zigbee parovani musi byt "
            "v rozsahu 1 az 254 sekund."
        )

    return duration


# PHASE28_R120_WIFI_DEVICE_DISCOVERY_AGENT_START
def execute_wifi_device_discovery(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Discover already integrated Home Assistant Wi-Fi devices."""

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="running",
        result={
            "worker": "command_worker",
            "executor": "wifi_manager",
            "phase": "wifi_device_discovery_started",
            "infrastructure_mode": True,
            "transport": "wifi",
        },
    )

    result = discover_home_assistant_wifi_devices()

    if not isinstance(result, dict):
        raise HomeAssistantApiError(
            "Wi-Fi discovery returned invalid result format."
        )

    result["requested_action"] = command_payload.get(
        "requested_action",
        "discover_home_assistant_wifi_devices",
    )

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result=result,
    )
# PHASE28_R120_WIFI_DEVICE_DISCOVERY_AGENT_END

# PHASE28_R135_NATIVE_WIFI_DISCOVERY_AGENT_START
def execute_wifi_native_discovery(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Discover Wi-Fi/LAN candidates natively through Fanda Agent."""

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="running",
        result={
            "worker": "command_worker",
            "executor": "wifi_native_onboarding",
            "phase": "wifi_native_discovery_started",
            "infrastructure_mode": True,
            "requires_home_assistant_ui": False,
            "transport": "wifi",
            # PHASE28_R166_RUNNING_RESULT_ACTION_CONTEXT
            "requested_action": command_payload.get(
                "requested_action",
                "discover_native_wifi_infrastructure",
            ),
            "phase28_r166_failure_result_guard": True,
        },
    )

    # PHASE28_R166_WIFI_NATIVE_FAILURE_RESULT_GUARD_START
    phase28_r166_requested_action = str(
        command_payload.get(
            "requested_action",
            "",
        )
    ).strip()

    phase28_r166_is_shelly_onboarding = phase28_r166_requested_action in {
        "shelly_ap_onboard",
        "onboard_shelly_access_point",
        "shelly_access_point_onboard",
    }

    try:
        if phase28_r166_is_shelly_onboarding:
            result = onboard_shelly_access_point(
                command_payload,
            )
        else:
            result = discover_native_wifi_infrastructure(
                command_payload,
            )

        if not isinstance(result, dict):
            raise HomeAssistantApiError(
                "Native Wi-Fi discovery returned invalid result format."
            )

        result["requested_action"] = command_payload.get(
            "requested_action",
            "discover_native_wifi_infrastructure",
        )
        result["phase28_r166_failure_result_guard"] = True

    except Exception as exc:
        phase28_r166_failed_phase = (
            "shelly_ap_onboarding_failed"
            if phase28_r166_is_shelly_onboarding
            else "wifi_native_discovery_failed"
        )

        phase28_r166_failure_result = {
            "worker": "command_worker",
            "executor": "wifi_native_onboarding",
            "phase": phase28_r166_failed_phase,
            "requested_action": phase28_r166_requested_action,
            "phase28_r166_failure_result_guard": True,
            "requires_home_assistant_ui": False,
            "infrastructure_mode": bool(
                command_payload.get(
                    "infrastructure_mode",
                    True,
                )
            ),
            "transport": "wifi",
            "credential_write": bool(
                command_payload.get(
                    "credential_write",
                    False,
                )
            ),
            "wifi_runtime_change": bool(
                command_payload.get(
                    "wifi_runtime_change",
                    False,
                )
            ),
            "error_type": type(exc).__name__,
            "error_message": str(exc),
            "payload_keys": sorted(
                str(key)
                for key in command_payload.keys()
            ),
        }

        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result=phase28_r166_failure_result,
        )
        return
    # PHASE28_R166_WIFI_NATIVE_FAILURE_RESULT_GUARD_END
    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result=result,
    )
# PHASE28_R135_NATIVE_WIFI_DISCOVERY_AGENT_END

def execute_zigbee_permit_join(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """
    Otevre parovani, ceka na nove zarizeni
    a overi entity podle instalacniho kontextu.
    """

    duration_seconds = normalize_duration_seconds(
        command_payload.get(
            "duration_seconds",
            180,
        )
    )

    expected_device_type = str(
        command_payload.get(
            "expected_device_type",
            "",
        )
        or ""
    ).strip()

    building_module_id = str(
        command_payload.get(
            "building_module_id",
            "",
        )
        or ""
    ).strip()

    pv_surplus_module_id = str(
        command_payload.get(
            "pv_surplus_module_id",
            "",
        )
        or ""
    ).strip()

    energy_target_id = str(
        command_payload.get(
            "energy_target_id",
            "",
        )
        or ""
    ).strip()

    entity_role = str(
        command_payload.get(
            "entity_role",
            "",
        )
        or ""
    ).strip().lower()

    replacement_mode = bool(
        command_payload.get(
            "replacement_mode",
            False,
        )
    )

    current_device_id = str(
        command_payload.get(
            "current_device_id",
            "",
        )
        or ""
    ).strip()

    # ======================================================
    # PHASE 25 INFRASTRUCTURE PAIRING
    # ======================================================
    infrastructure_context = bool(
        command_payload.get(
            "infrastructure_mode",
            False,
        )
    )
    building_context = bool(
        building_module_id
    )

    energy_context_values = (
        pv_surplus_module_id,
        energy_target_id,
        entity_role,
    )

    energy_context_count = sum(
        bool(value)
        for value in energy_context_values
    )

    energy_target_context = (
        energy_context_count
        == len(energy_context_values)
    )

    if infrastructure_context:
        if building_context or energy_context_count:
            raise ValueError(
                "Zigbee prikaz obsahuje vice "
                "instalacnich kontextu."
            )

        # ==================================================
        # PHASE26_GENERIC_ZIGBEE_EXPECTED_TYPE_0102
        # ==================================================
        if expected_device_type not in {
            "zigbee_device",
            "zigbee_router_repeater",
        }:
            raise ValueError(
                "Obecne Zigbee parovani vyzaduje typ "
                "zigbee_device."
            )

        if replacement_mode or current_device_id:
            raise ValueError(
                "Infrastrukturni Zigbee parovani nepodporuje "
                "rezim vymeny."
            )

    if not infrastructure_context:
        if building_context and energy_context_count:
            raise ValueError(
                "Zigbee prikaz obsahuje vice instalacnich kontextu."
            )

        if not building_context and energy_context_count == 0:
            raise ValueError(
                "Zigbee prikaz neobsahuje instalacni kontext."
            )

        if (
            not building_context
            and not energy_target_context
        ):
            raise ValueError(
                "Kontext energetickeho cile neni uplny."
            )

        if building_context:
            if (
                expected_device_type
                != "indoor_temperature_humidity_sensor"
            ):
                raise ValueError(
                    "Modul Budova vyzaduje vnitrni teplotni cidlo."
                )
        else:
            expected_type_by_role = {
                "water_temperature":
                    "energy_target_temperature_sensor",
                "output_switch":
                    "energy_target_switch",
            }

            expected_type = expected_type_by_role.get(
                entity_role
            )

            if expected_type is None:
                raise ValueError(
                    "Nepodporovana role energetickeho cile."
                )

            if expected_device_type != expected_type:
                raise ValueError(
                    "Role energetickeho cile neodpovida "
                    "ocekavanemu typu Zigbee zarizeni."
                )

            if replacement_mode:
                raise ValueError(
                    "Vymena zatim neni pro energeticky cil podporovana."
                )

            if current_device_id:
                raise ValueError(
                    "current_device_id nelze pouzit pro energeticky cil."
                )

    if replacement_mode and not current_device_id:
        raise ValueError(
            "V režimu výměny musí být předáno "
            "current_device_id původního zařízení."
        )

    try:
        all_existing_devices = (
            find_existing_temperature_devices()
            if building_context
            else []
        )

        existing_devices = (
            []
            if replacement_mode
            else all_existing_devices
        )

        if len(existing_devices) > 1:
            candidate_names = [
                str(
                    candidate.get(
                        "device",
                        {},
                    ).get("name")
                    or candidate.get(
                        "device",
                        {},
                    ).get("model")
                    or "Nezname Zigbee zarizeni"
                )
                for candidate in existing_devices
                if isinstance(candidate, dict)
            ]

            raise HomeAssistantApiError(
                (
                    "Bylo nalezeno vice vhodnych "
                    "ZHA teplotnich zarizeni: "
                    + ", ".join(candidate_names)
                    + ". Je nutne doplnit vyber "
                    "konkretniho zarizeni."
                )
            )

        if len(existing_devices) == 1:
            discovery_result = existing_devices[0]
            discovery_source = (
                "existing_home_assistant_device"
            )
            permit_result = {
                "service": None,
            }

            submit_command_result(
                identity=identity,
                command_id=command_id,
                status="running",
                result={
                    "worker": "command_worker",
                    "executor": "zigbee_manager",
                    "phase": "existing_device_found",
                    "candidate_count": 1,
                    "expected_device_type": (
                        expected_device_type
                    ),
                    "building_module_id": (
                        building_module_id
                    ),
                },
            )

            logging.info(
                (
                    "Bylo nalezeno existujici vhodne "
                    "ZHA teplotni zarizeni. Prikaz: %s"
                ),
                command_id,
            )

        else:
            discovery_source = "newly_paired_device"

            entity_ids_before = (
                get_home_assistant_entity_ids()
            )

            zha_devices_before = (
                get_zha_devices()
            )

            zha_device_count_before = sum(
                1
                for item in zha_devices_before
                if (
                    isinstance(item, dict)
                    and not item.get(
                        "active_coordinator"
                    )
                )
            )

            logging.info(
                (
                    "Pred Zigbee parovanim bylo nalezeno "
                    "%s Home Assistant entit. Prikaz: %s"
                ),
                len(entity_ids_before),
                command_id,
            )

            submit_command_result(
                identity=identity,
                command_id=command_id,
                status="running",
                result={
                    "worker": "command_worker",
                    "executor": "zigbee_manager",
                    "phase": "snapshot_created",
                    "entity_count_before": len(
                        entity_ids_before
                    ),
                    "zha_device_count_before": (
                        zha_device_count_before
                    ),
                    "duration_seconds": (
                        duration_seconds
                    ),
                    "expected_device_type": (
                        expected_device_type
                    ),
                    "building_module_id": (
                        building_module_id
                    ),
                },
            )

            permit_result = open_zigbee_permit(
                duration_seconds=duration_seconds,
            )

            submit_command_result(
                identity=identity,
                command_id=command_id,
                status="running",
                result={
                    "worker": "command_worker",
                    "executor": "zigbee_manager",
                    "phase": "waiting_for_device",
                    "service": (
                        permit_result["service"]
                    ),
                    "duration_seconds": (
                        duration_seconds
                    ),
                    "entity_count_before": len(
                        entity_ids_before
                    ),
                    "zha_device_count_before": (
                        zha_device_count_before
                    ),
                    "expected_device_type": (
                        expected_device_type
                    ),
                    "building_module_id": (
                        building_module_id
                    ),
                },
            )

            logging.info(
                (
                    "Zigbee parovaci rezim byl otevren "
                    "na %s sekund. Cekam na nove "
                    "zarizeni. Prikaz: %s"
                ),
                duration_seconds,
                command_id,
            )

            discovery_result = wait_for_new_device(
                entity_ids_before=entity_ids_before,
                timeout_seconds=duration_seconds,
                excluded_device_ids=(
                    {current_device_id}
                    if current_device_id
                    else set()
                ),
                zha_devices_before=(
                    zha_devices_before
                ),
            )

        device = discovery_result.get(
            "device"
        )

        entities = discovery_result.get(
            "entities"
        )

        temperature_entity = discovery_result.get(
            "temperature_entity"
        )

        humidity_entity = discovery_result.get(
            "humidity_entity"
        )

        battery_entity = discovery_result.get(
            "battery_entity"
        )

        if not isinstance(device, dict):
            raise HomeAssistantApiError(
                "Nove zarizeni nema platna metadata."
            )

        if not isinstance(entities, list):
            raise HomeAssistantApiError(
                "Nove zarizeni nema platny seznam entit."
            )

        switch_entity = None
        power_entity = None
        energy_entity = None
        current_entity = None
        voltage_entity = None

        if infrastructure_context:
            # ==================================================
            # PHASE25_INFRASTRUCTURE_DEVICE_TYPE_VERIFY_0101
            # ==================================================
            #
            # Infrastructure pairing may succeed only when
            # the device really reports ZHA device_type Router.
            #
            paired_device_id = str(
                device.get("device_id")
                or ""
            ).strip()

            if not paired_device_id:
                raise HomeAssistantApiError(
                    "Nalezen\u00e9 Zigbee za\u0159\u00edzen\u00ed "
                    "nem\u00e1 platn\u00e9 HA device_id."
                )

            current_zha_devices = (
                get_zha_devices()
            )

            matched_zha_devices = [
                item
                for item in current_zha_devices
                if (
                    isinstance(item, dict)
                    and not item.get(
                        "active_coordinator"
                    )
                    and str(
                        item.get(
                            "device_reg_id"
                        )
                        or ""
                    ).strip()
                    == paired_device_id
                )
            ]

            if len(matched_zha_devices) != 1:
                raise HomeAssistantApiError(
                    "Nalezen\u00e9 Zigbee za\u0159\u00edzen\u00ed "
                    "nelze jednozna\u010dn\u011b ov\u011b\u0159it "
                    "v ZHA invent\u00e1\u0159i."
                )

            matched_zha_device = (
                matched_zha_devices[0]
            )

            actual_zha_device_type = str(
                matched_zha_device.get(
                    "device_type"
                )
                or ""
            ).strip()

            # ==================================================
            # PHASE26_GENERIC_ZIGBEE_PAIRING_0102
            # ==================================================
            # Konfigurace Zigbee prijima libovolne podporovane
            # non-coordinator ZHA zarizeni. Skutecny ZHA typ se
            # pouze zaznamena do vysledku; neni filtrem parovani.

            device = {
                **device,
                "zha_device_type": (
                    actual_zha_device_type
                ),
                "ieee": matched_zha_device.get(
                    "ieee"
                ),
                "nwk": matched_zha_device.get(
                    "nwk"
                ),
            }

        elif (
            energy_target_context
            and entity_role == "output_switch"
        ):
            switch_candidates = (
                find_entities_by_capability(
                    entities,
                    "binary_power_output",
                )
            )

            if len(switch_candidates) != 1:
                raise HomeAssistantApiError(
                    "Nove zarizeni musi obsahovat "
                    "prave jeden jednoznacny "
                    "binary_power_output."
                )

            switch_entity = (
                switch_candidates[0]
            )

            def find_measurement_entity(
                device_class: str,
            ) -> dict[str, Any] | None:
                candidates = [
                    item
                    for item in entities
                    if (
                        isinstance(item, dict)
                        and str(
                            item.get("entity_id") or ""
                        ).strip().startswith("sensor.")
                        and str(
                            item.get("device_class") or ""
                        ).strip().lower()
                        == device_class
                    )
                ]

                if len(candidates) > 1:
                    raise HomeAssistantApiError(
                        "Zigbee spinaci prvek obsahuje "
                        "vice mericich entit device_class "
                        f"{device_class}."
                    )

                if candidates:
                    return candidates[0]

                return None

            power_entity = (
                find_measurement_entity(
                    "power"
                )
            )

            energy_entity = (
                find_measurement_entity(
                    "energy"
                )
            )

            current_entity = (
                find_measurement_entity(
                    "current"
                )
            )

            voltage_entity = (
                find_measurement_entity(
                    "voltage"
                )
            )

        else:
            if not isinstance(
                temperature_entity,
                dict,
            ):
                raise HomeAssistantApiError(
                    "Nove zarizeni nema dostupnou platnou "
                    "teplotni entitu."
                )

        result = {
            "worker": "command_worker",
            "executor": "zigbee_manager",
            "phase": "device_verified",
            "expected_device_type": expected_device_type,
            "infrastructure_mode": infrastructure_context,
            "building_module_id": (
                building_module_id
                if building_context
                else None
            ),
            "pv_surplus_module_id": (
                pv_surplus_module_id
                if energy_target_context
                else None
            ),
            "energy_target_id": (
                energy_target_id
                if energy_target_context
                else None
            ),
            "entity_role": (
                entity_role
                if energy_target_context
                else None
            ),
            "device": device,
            "entities": entities,
            "entity_count": len(entities),
            "temperature_entity": temperature_entity,
            "humidity_entity": (
                humidity_entity
                if isinstance(humidity_entity, dict)
                else None
            ),
            "battery_entity": (
                battery_entity
                if isinstance(battery_entity, dict)
                else None
            ),
            "switch_entity": (
                switch_entity
                if isinstance(switch_entity, dict)
                else None
            ),
            "binary_power_output_entity": (
                switch_entity
                if isinstance(switch_entity, dict)
                else None
            ),
            "power_entity": (
                power_entity
                if isinstance(power_entity, dict)
                else None
            ),
            "energy_entity": (
                energy_entity
                if isinstance(energy_entity, dict)
                else None
            ),
            "current_entity": (
                current_entity
                if isinstance(current_entity, dict)
                else None
            ),
            "voltage_entity": (
                voltage_entity
                if isinstance(voltage_entity, dict)
                else None
            ),
            "system_roles": (
                {}
                if infrastructure_context
                else (
                {
                    "building_indoor_temperature": (
                        temperature_entity.get(
                            "entity_id"
                        )
                    ),
                    "building_indoor_humidity": (
                        humidity_entity.get(
                            "entity_id"
                        )
                        if isinstance(
                            humidity_entity,
                            dict,
                        )
                        else None
                    ),
                    "device_battery": (
                        battery_entity.get(
                            "entity_id"
                        )
                        if isinstance(
                            battery_entity,
                            dict,
                        )
                        else None
                    ),
                }
                if building_context
                else (
                    {
                        "water_temperature": (
                            temperature_entity.get(
                                "entity_id"
                            )
                        ),
                        "device_battery": (
                            battery_entity.get(
                                "entity_id"
                            )
                            if isinstance(
                                battery_entity,
                                dict,
                            )
                            else None
                        ),
                    }
                    if entity_role
                    == "water_temperature"
                    else {
                        "output_switch": (
                            switch_entity.get(
                                "entity_id"
                            )
                        ),
                        "binary_power_output": (
                            switch_entity.get(
                                "entity_id"
                            )
                        ),
                        "output_power": (
                            power_entity.get(
                                "entity_id"
                            )
                            if isinstance(
                                power_entity,
                                dict,
                            )
                            else None
                        ),
                        "output_energy": (
                            energy_entity.get(
                                "entity_id"
                            )
                            if isinstance(
                                energy_entity,
                                dict,
                            )
                            else None
                        ),
                        "output_current": (
                            current_entity.get(
                                "entity_id"
                            )
                            if isinstance(
                                current_entity,
                                dict,
                            )
                            else None
                        ),
                        "output_voltage": (
                            voltage_entity.get(
                                "entity_id"
                            )
                            if isinstance(
                                voltage_entity,
                                dict,
                            )
                            else None
                        ),
                    }
                )
            )
            ),
            "replacement_mode": replacement_mode,
            "replaced_device_id": (
                current_device_id
                if replacement_mode
                else None
            ),
            "discovery_source": discovery_source,
            "service": permit_result.get("service"),
            "duration_seconds": duration_seconds,
        }

        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="succeeded",
            result=result,
            error_message=None,
        )

        if infrastructure_context:
            logging.info(
                (
                    "Nove Zigbee infrastrukturni zarizeni "
                    "bylo naparovano. Device ID: %s, "
                    "pocet entit: %s, prikaz: %s"
                ),
                device.get("device_id"),
                len(entities),
                command_id,
            )
        elif (
            energy_target_context
            and entity_role == "output_switch"
        ):
            logging.info(
                (
                    "Nove Zigbee zarizeni bylo overeno. "
                    "Device ID: %s, switch: %s, "
                    "power: %s, energy: %s, "
                    "current: %s, voltage: %s, "
                    "pocet entit: %s, prikaz: %s"
                ),
                device.get("device_id"),
                switch_entity.get("entity_id"),
                (
                    power_entity.get("entity_id")
                    if isinstance(
                        power_entity,
                        dict,
                    )
                    else "neni dostupna"
                ),
                (
                    energy_entity.get("entity_id")
                    if isinstance(
                        energy_entity,
                        dict,
                    )
                    else "neni dostupna"
                ),
                (
                    current_entity.get("entity_id")
                    if isinstance(
                        current_entity,
                        dict,
                    )
                    else "neni dostupna"
                ),
                (
                    voltage_entity.get("entity_id")
                    if isinstance(
                        voltage_entity,
                        dict,
                    )
                    else "neni dostupna"
                ),
                len(entities),
                command_id,
            )
        else:
            logging.info(
                (
                    "Nove Zigbee zarizeni bylo overeno. "
                    "Device ID: %s, teplota: %s, "
                    "vlhkost: %s, baterie: %s, "
                    "pocet entit: %s, prikaz: %s"
                ),
                device.get("device_id"),
                temperature_entity.get("entity_id"),
                (
                    humidity_entity.get("entity_id")
                    if isinstance(
                        humidity_entity,
                        dict,
                    )
                    else "neni dostupna"
                ),
                (
                    battery_entity.get("entity_id")
                    if isinstance(
                        battery_entity,
                        dict,
                    )
                    else "neni dostupna"
                ),
                len(entities),
                command_id,
            )

    except (
        HomeAssistantApiError,
        ValueError,
    ) as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": "zigbee_manager",
                "phase": "device_discovery_failed",
                "duration_seconds": duration_seconds,
                "expected_device_type": (
                    expected_device_type
                ),
                "building_module_id": (
                    building_module_id
                    if building_context
                    else None
                ),
                "pv_surplus_module_id": (
                    pv_surplus_module_id
                    if energy_target_context
                    else None
                ),
                "energy_target_id": (
                    energy_target_id
                    if energy_target_context
                    else None
                ),
                "entity_role": (
                    entity_role
                    if energy_target_context
                    else None
                ),
            },
            error_message=str(exc),
        )

        logging.error(
            "Zigbee parovani pro prikaz %s selhalo: %s",
            command_id,
            exc,
        )



def execute_foxess_remote_control_probe(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Execute one strictly read-only FoxESS H3 control register probe."""

    try:
        if command_payload.get("read_only") is not True:
            raise ValueError(
                "FoxESS control probe vyzaduje read_only=true."
            )

        cloud_config = load_cached_cloud_config()

        if not isinstance(cloud_config, dict):
            raise RuntimeError(
                "Cloudova konfigurace neni lokalne dostupna."
            )

        result = probe_foxess_remote_control_from_cloud_config(
            cloud_config=cloud_config,
        )

        if result.get("write_performed") is not False:
            raise RuntimeError(
                "FoxESS control probe porusil read-only kontrakt."
            )

    except Exception as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": "foxess_remote_control_probe",
                "phase": "read_only_probe_failed",
                "read_only": True,
                "write_performed": False,
                "error_type": type(exc).__name__,
            },
            error_message=str(exc),
        )

        logging.exception(
            "FoxESS remote control read-only probe %s selhal.",
            command_id,
        )
        return

    result["worker"] = "command_worker"
    result["executor"] = "foxess_remote_control_probe"
    result["phase"] = "read_only_probe_succeeded"

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result=result,
        error_message=None,
    )



def execute_deye_50_hv_register_survey(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Execute one strictly read-only Deye 50 HV register survey."""

    try:
        if command_payload.get("read_only") is not True:
            raise ValueError(
                "Deye 50 HV survey vyzaduje read_only=true."
            )

        cloud_config = load_cached_cloud_config()

        if not isinstance(cloud_config, dict):
            raise RuntimeError(
                "Cloudova konfigurace neni lokalne dostupna."
            )

        result = (
            probe_deye_50_hv_register_survey_from_cloud_config(
                cloud_config=cloud_config,
            )
        )

        if result.get("write_performed") is not False:
            raise RuntimeError(
                "Deye 50 HV survey porusil read-only kontrakt."
            )

    except Exception as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": "deye_50_hv_register_survey",
                "phase": "read_only_survey_failed",
                "read_only": True,
                "write_performed": False,
                "error_type": type(exc).__name__,
            },
            error_message=str(exc),
        )

        logging.exception(
            "Deye 50 HV register survey %s selhal.",
            command_id,
        )

        return

    result["worker"] = "command_worker"
    result["executor"] = "deye_50_hv_register_survey"
    result["phase"] = "read_only_survey_succeeded"

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result=result,
        error_message=None,
    )


def execute_photovoltaic_modbus_probe(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Provede profilovy read-only Modbus RTU test stridace."""

    try:
        probe_result = probe_inverter_modbus(
            command_payload
        )

        if not isinstance(
            probe_result,
            dict,
        ):
            raise RuntimeError(
                "Inverter adapter vratil "
                "neplatny probe vysledek."
            )

    except Exception as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": "inverter_adapter",
                "phase": "probe_failed",
                "read_only": True,
                "error_type": (
                    type(exc).__name__
                ),
            },
            error_message=str(exc),
        )

        logging.exception(
            "Inverter Modbus probe "
            "pro prikaz %s selhal.",
            command_id,
        )

        return

    verified = (
        probe_result.get(
            "profile_verified"
        )
        is True
    )

    probe_result[
        "worker"
    ] = "command_worker"

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status=(
            "succeeded"
            if verified
            else "failed"
        ),
        result=probe_result,
        error_message=(
            None
            if verified
            else (
                "Vybrany stridac nebyl "
                "profilove overen."
            )
        ),
    )

    if verified:
        logging.info(
            "Inverter Modbus komunikace "
            "byla potvrzena. "
            "Prikaz=%s profil=%s "
            "slave=%s phase=%s.",
            command_id,
            probe_result.get(
                "profile_id"
            ),
            probe_result.get(
                "matched_device_id"
            ),
            probe_result.get(
                "phase"
            ),
        )

    else:
        logging.warning(
            "Inverter Modbus komunikace "
            "nebyla profilove potvrzena. "
            "Prikaz=%s profil=%s.",
            command_id,
            probe_result.get(
                "profile_id"
            ),
        )


def execute_battery_rs232_probe(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """
    Provede pouze diagnosticky Pylontech US5000 pwr dotaz.

    UART obsahuje TX diagnosticke query, ale zadny prikaz
    pro zmenu konfigurace baterie.
    """
    try:
        probe_result = (
            probe_pylontech_us5000(
                command_payload
            )
        )

        if not isinstance(
            probe_result,
            dict,
        ):
            raise RuntimeError(
                "Pylontech adapter vratil "
                "neplatny probe vysledek."
            )

    except Exception as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": (
                    "pylontech_us5000_adapter"
                ),
                "phase": "probe_failed",
                "read_only": True,
                "diagnostic_query_only": True,
                "battery_configuration_write": False,
                "serial_tx": (
                    "diagnostic_query_only"
                ),
                "error_type": (
                    type(exc).__name__
                ),
            },
            error_message=str(exc),
        )

        logging.exception(
            "Pylontech US5000 RS232 probe "
            "pro prikaz %s selhal.",
            command_id,
        )

        return

    verified = (
        probe_result.get(
            "profile_verified"
        )
        is True
    )

    probe_result[
        "worker"
    ] = "command_worker"
    probe_result[
        "executor"
    ] = "pylontech_us5000_adapter"
    probe_result[
        "phase"
    ] = "console_response"

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status=(
            "succeeded"
            if verified
            else "failed"
        ),
        result=probe_result,
        error_message=(
            None
            if verified
            else (
                "Pylontech US5000 nebyl "
                "profilove overen."
            )
        ),
    )

    if verified:
        logging.info(
            "Pylontech US5000 komunikace potvrzena. "
            "Prikaz=%s prevodnik=%s moduly=%s/%s.",
            command_id,
            probe_result.get(
                "communicator_serial_number"
            ),
            probe_result.get(
                "detected_module_count"
            ),
            probe_result.get(
                "expected_module_count"
            ),
        )
    else:
        logging.warning(
            "Pylontech US5000 komunikace nebyla "
            "profilove potvrzena. Prikaz=%s.",
            command_id,
        )


def execute_spot_boiler_intent(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """
    Ulozi spotovy pozadavek.

    Zamerne zde nevola Home Assistant service.
    Fyzicky vystup zustava pouze v jednom
    spolecnem actuatoru.
    """

    try:
        stored = save_spot_boiler_intent(
            command_payload
        )

    except (
        OSError,
        TypeError,
        ValueError,
    ) as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": "spot_boiler_intent",
                "phase": "intent_rejected",
                "payload_received": command_payload,
            },
            error_message=str(exc),
        )

        logging.error(
            "Spot boiler intent %s selhal: %s",
            command_id,
            exc,
        )
        return

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result={
            "worker": "command_worker",
            "executor": "spot_boiler_intent",
            "phase": "intent_stored",
            "resource_key": stored[
                "resource_key"
            ],
            "output_reference": stored[
                "output_reference"
            ],
            "action": stored["action"],
            "desired_on": stored["desired_on"],
            "valid_until": stored[
                "valid_until"
            ],
        },
        error_message=None,
    )

    logging.info(
        "Spot boiler intent ulozen. "
        "Prikaz=%s action=%s output=%s valid_until=%s",
        command_id,
        stored["action"],
        stored["output_reference"],
        stored["valid_until"],
    )


def execute_pv_surplus_target_intent(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    try:
        applied = apply_pv_surplus_target_intent(command_payload)
    except Exception as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": "pv_surplus_target_intent",
                "phase": "target_control_failed",
                "physical_control_active": True,
                "payload_received": command_payload,
            },
            error_message=str(exc),
        )
        logging.exception(
            "PV surplus target intent %s selhal.",
            command_id,
        )
        return

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result={
            "worker": "command_worker",
            "executor": "pv_surplus_target_intent",
            "phase": "target_state_verified",
            "physical_control_active": True,
            "target_id": applied["target_id"],
            "resource_key": applied["resource_key"],
            "output_reference": applied["output_reference"],
            "action": applied["action"],
            "desired_on": applied["desired_on"],
            "reason": applied["reason"],
            "service_called": applied["service_called"],
            "readback_verified": applied["readback_verified"],
            "readback_state": applied["readback_state"],
            "valid_until": applied["valid_until"],
        },
        error_message=None,
    )

    logging.info(
        "PV target control | command=%s target=%s "
        "action=%s output=%s readback=%s",
        command_id,
        applied["target_id"],
        applied["action"],
        applied["output_reference"],
        applied["readback_state"],
    )


def execute_spot_battery_intent(
    *, identity: dict[str, Any], command_id: str, command_payload: dict[str, Any],
) -> None:
    """Hand a battery request to its persistent, locally supervised owner."""
    from manual_battery_runtime import (
        get_local_battery_status, submit_local_battery_intent,
    )
    try:
        config = load_cached_cloud_config()
        if not isinstance(config, dict):
            raise RuntimeError("Cloudova konfigurace neni lokalne dostupna.")
        outcome = submit_local_battery_intent(
            payload=command_payload, command_id=command_id, cloud_config=config,
        )
        applied = outcome.get("applied") or {}
        local_status = outcome["local_runtime"]
        active = local_status.get("state") == "active"
        result = {
            "worker": "command_worker", "executor": "local_battery_runtime",
            "phase": outcome["phase"], "physical_control_active": active,
            "real_modbus_write": applied.get("write_performed", False),
            "verified": applied.get("verified", False),
            "action": applied.get("action", local_status.get("action")),
            "applied_power_w": applied.get("applied_power_w", 0),
            "allowed_charge_power_w": applied.get("applied_power_w", 0)
                if applied.get("action") == "charge_grid" else 0,
            "allowed_discharge_power_w": applied.get("applied_power_w", 0)
                if applied.get("action") == "discharge_grid" else 0,
            "control_capability": "battery_charge_control",
            "local_runtime": local_status,
            "valid_until": local_status.get("expires_at"),
        }
    except Exception as exc:
        submit_command_result(
            identity=identity, command_id=command_id, status="failed",
            result={"worker": "command_worker", "executor": "local_battery_runtime",
                    "phase": "battery_control_apply_failed",
                    "local_runtime": get_local_battery_status()},
            error_message=str(exc),
        )
        logging.exception("Local battery command %s failed", command_id)
        return
    submit_command_result(identity=identity, command_id=command_id,
                          status="succeeded", result=result, error_message=None)


def execute_manual_battery_canary(
    *, identity: dict[str, Any], command_id: str, command_payload: dict[str, Any],
) -> None:
    """One bounded local FoxESS commissioning test; a PASS pins its exact scope."""
    try:
        if command_payload.get("commissioning") is not True:
            raise ValueError("Canary requires commissioning=true.")
        if command_payload.get("profile_id") != "foxess_h3_10_0_e":
            raise ValueError("This canary is restricted to FoxESS H3 protocol 115.")
        if command_payload.get("power_w") != 500:
            raise ValueError("Canary power is fixed at 500 W.")
        if command_payload.get("expected_agent_version") != read_installed_agent_version():
            raise ValueError("Canary requires the exact installed agent version.")
        # Keep the universal worker free of hardcoded installation identities;
        # a separate pure FoxESS-only guard reviews the 00007 pilot canary.
        from communication.foxess_175_00007_commissioning import require_foxess_175_pilot
        require_foxess_175_pilot(
            identity=identity, payload=command_payload,
            installed_version=read_installed_agent_version(),
        )
        fingerprint = command_payload.get("expected_runtime_fingerprint")
        if not isinstance(fingerprint, str) or len(fingerprint) != 64 or any(c not in "0123456789abcdef" for c in fingerprint):
            raise ValueError("Canary requires the explicit expected runtime fingerprint.")
        config = load_cached_cloud_config()
        if not isinstance(config, dict):
            raise RuntimeError("Local device configuration is unavailable.")
        from battery_control_canary import run_foxess_battery_canary
        from manual_battery_runtime import run_exclusive_battery_canary
        submit_command_result(identity=identity, command_id=command_id, status="running",
            result={"worker": "command_worker", "executor": "local_battery_canary",
                    "phase": "commissioning_local", "power_w": 500}, error_message=None)
        result = run_exclusive_battery_canary(callback=run_foxess_battery_canary,
            cloud_config=config, command_id=command_id, expected_runtime_fingerprint=fingerprint,
            expected_previous_pin_sha256=command_payload.get("expected_previous_pin_sha256"),
            explicitly_approved=command_payload.get("explicit_technician_approval") is True)
        succeeded = (result.get("status") == "passed" and result.get("verified") is True
                     and result.get("local_final_auto_verified") is True
                     and result.get("protection", {}).get("status") == "locked")
        submit_command_result(identity=identity, command_id=command_id,
            status="succeeded" if succeeded else "failed",
            result={"worker": "command_worker", "executor": "local_battery_canary", **result},
            error_message=None if succeeded else json.dumps(result.get("error") or result.get("final_auto_error") or "Canary not verified"))
    except Exception as exc:
        submit_command_result(identity=identity, command_id=command_id, status="failed",
            result={"worker": "command_worker", "executor": "local_battery_canary", "verified": False},
            error_message=str(exc))
        logging.exception("Local battery canary %s failed", command_id)


AGENT_UPDATE_TIMEOUT_SECONDS = 15 * 60


def reconcile_pending_agent_update(
    *,
    identity: dict[str, Any],
) -> bool:
    """
    Dokonci update az po startu
    noveho Agentu a overeni VERSION.
    """

    marker = load_pending_agent_update()

    if marker is None:
        return False

    command_id = str(
        marker.get("command_id")
        or ""
    ).strip()

    target_version = str(
        marker.get("target_version")
        or ""
    ).strip()

    if not command_id or not target_version:
        raise RuntimeError(
            "Pending update marker "
            "nema command_id nebo target_version."
        )

    installed_version = (
        read_installed_agent_version()
    )

    if installed_version == target_version:
        try:
            from agent_watchdog import (
                clear_ota_failure,
                mark_last_known_good,
            )

            mark_last_known_good(
                version=installed_version,
                reason="ota_version_confirmed_after_restart",
                source_version=marker.get("source_version"),
            )
            clear_ota_failure()
        except Exception:
            logging.exception(
                "Watchdog last_known_good po OTA selhal."
            )

        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="succeeded",
            result={
                "worker": "command_worker",
                "executor": (
                    "home_assistant_core_"
                    "agent_update"
                ),
                "phase": (
                    "version_confirmed_"
                    "after_restart"
                ),
                "source_version": (
                    marker.get(
                        "source_version"
                    )
                ),
                "target_version": (
                    target_version
                ),
                "installed_version": (
                    installed_version
                ),
                "update_entity_id": (
                    marker.get(
                        "update_entity_id"
                    )
                ),
                "backup": marker.get(
                    "backup"
                ),
            },
            error_message=None,
        )

        clear_pending_agent_update()

        logging.info(
            "Agent update %s potvrzen "
            "po restartu, verze=%s.",
            command_id,
            installed_version,
        )

        return True

    age_seconds = (
        pending_update_age_seconds(
            marker
        )
    )

    if (
        age_seconds is not None
        and age_seconds
        >= AGENT_UPDATE_TIMEOUT_SECONDS
    ):
        try:
            from agent_watchdog import mark_ota_failure

            mark_ota_failure(
                installed_version=installed_version,
                target_version=target_version,
                source_version=marker.get("source_version"),
                phase="update_timeout",
            )
        except Exception:
            logging.exception(
                "Watchdog OTA failure marker selhal."
            )

        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": (
                    "home_assistant_core_"
                    "agent_update"
                ),
                "phase": "update_timeout",
                "target_version": (
                    target_version
                ),
                "installed_version": (
                    installed_version
                ),
                "update_entity_id": (
                    marker.get(
                        "update_entity_id"
                    )
                ),
                "trigger_error": (
                    marker.get(
                        "trigger_error"
                    )
                ),
                "rollback_hint_cs": (
                    "OTA timeout — obnov addon ze Supervizor "
                    "zálohy (backup=true) nebo Restart Agent."
                ),
            },
            error_message=(
                "Po aktualizaci nebyla "
                "v casovem limitu potvrzena "
                f"verze {target_version}."
            ),
        )

        clear_pending_agent_update()

        return True

    return True


def execute_agent_update(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Spusti update pres Home Assistant Core."""

    try:
        target_version = str(
            command_payload.get(
                "target_version"
            )
            or ""
        ).strip()

        backup = command_payload.get(
            "backup",
            True,
        )

        if not target_version:
            raise ValueError(
                "Agent update nema target_version."
            )

        if type(backup) is not bool:
            raise ValueError(
                "Pole backup musi byt boolean."
            )

        if not backup:
            raise ValueError(
                "Vzdaleny Agent update "
                "vyzaduje backup=true."
            )

        if (
            load_pending_agent_update()
            is not None
        ):
            raise ValueError(
                "Jiny Agent update jiz probiha."
            )

        validation = (
            validate_update_target(
                target_version
            )
        )

    except Exception as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": (
                    "home_assistant_core_"
                    "agent_update"
                ),
                "phase": (
                    "update_validation_failed"
                ),
                "target_version": (
                    str(
                        command_payload.get(
                            "target_version"
                        )
                        or ""
                    ).strip()
                ),
            },
            error_message=str(exc),
        )

        return

    current_version = str(
        validation[
            "current_version"
        ]
    )

    if validation[
        "already_current"
    ]:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="succeeded",
            result={
                "worker": "command_worker",
                "executor": (
                    "home_assistant_core_"
                    "agent_update"
                ),
                "phase": "already_current",
                "target_version": (
                    target_version
                ),
                "installed_version": (
                    current_version
                ),
            },
            error_message=None,
        )

        return

    raw_entity = validation.get("update_entity_id")
    entity_id = (
        str(raw_entity).strip()
        if raw_entity
        else None
    )
    update_path = str(
        validation.get("update_path")
        or (
            "supervisor_self"
            if not entity_id
            else "core_update_entity"
        )
    )
    executor_name = (
        "supervisor_self_agent_update"
        if update_path == "supervisor_self"
        else "home_assistant_core_agent_update"
    )

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="running",
        result={
            "worker": "command_worker",
            "executor": executor_name,
            "phase": "update_validated",
            "source_version": (
                current_version
            ),
            "target_version": (
                target_version
            ),
            "update_entity_id": (
                entity_id
            ),
            "update_path": update_path,
            "backup": True,
        },
        error_message=None,
    )

    #
    # Marker MUSI existovat jeste pred
    # volanim update.install / supervisor update.
    #
    save_pending_agent_update(
        {
            "schema_version": 2,
            "command_id": command_id,
            "source_version": (
                current_version
            ),
            "target_version": (
                target_version
            ),
            "backup": True,
            "update_entity_id": (
                entity_id
            ),
            "update_path": update_path,
            "executor": executor_name,
            "requested_at": (
                utc_now_iso()
            ),
            "core_update_request_started_at": (
                utc_now_iso()
            ),
        }
    )

    try:
        trigger_agent_update(
            entity_id=entity_id,
            backup=True,
            update_path=update_path,
        )

    except Exception as exc:
        #
        # Toto NENI automaticky failure.
        #
        # Update mohl byt prijat Corem
        # a HTTP spojeni mohlo zmizet
        # prave proto, ze Supervisor
        # zastavil stary Agent.
        #
        try:
            update_pending_agent_update(
                {
                    "trigger_error": str(
                        exc
                    ),
                    "trigger_error_at": (
                        utc_now_iso()
                    ),
                }
            )

        except Exception:
            logging.exception(
                "Nepodarilo se doplnit "
                "trigger_error do markeru."
            )

        try:
            submit_command_result(
                identity=identity,
                command_id=command_id,
                status="running",
                result={
                    "worker": (
                        "command_worker"
                    ),
                    "executor": (
                        "home_assistant_core_"
                        "agent_update"
                    ),
                    "phase": (
                        "core_update_request_"
                        "uncertain"
                    ),
                    "source_version": (
                        current_version
                    ),
                    "target_version": (
                        target_version
                    ),
                    "update_entity_id": (
                        entity_id
                    ),
                    "detail": str(exc),
                },
                error_message=None,
            )

        except Exception:
            logging.exception(
                "Stav uncertain se "
                "nepodarilo odeslat."
            )

        logging.warning(
            "Core update request skoncil "
            "bez potvrzeni. Marker zustava. "
            "command=%s target=%s error=%s",
            command_id,
            target_version,
            exc,
        )

        return

    #
    # Pokud stary Agent jeste zije,
    # Core request se dokazal vratit.
    #
    try:
        update_pending_agent_update(
            {
                "core_update_request_"
                "returned_at": (
                    utc_now_iso()
                ),
            }
        )

    except Exception:
        logging.exception(
            "Core request se vratil, "
            "ale marker se nepodarilo "
            "aktualizovat."
        )

    try:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="running",
            result={
                "worker": "command_worker",
                "executor": (
                    "home_assistant_core_"
                    "agent_update"
                ),
                "phase": (
                    "core_update_service_"
                    "requested"
                ),
                "source_version": (
                    current_version
                ),
                "target_version": (
                    target_version
                ),
                "update_entity_id": (
                    entity_id
                ),
                "backup": True,
            },
            error_message=None,
        )

    except Exception:
        logging.exception(
            "Posledni running stav "
            "se nepodarilo odeslat. "
            "Marker zustava."
        )

    logging.warning(
        "Home Assistant Core update "
        "byl vyzvan. command=%s "
        "source=%s target=%s entity=%s",
        command_id,
        current_version,
        target_version,
        entity_id,
    )



# ==========================================================
# ZIGBEE DEVICE RECOVERY
# ==========================================================


def _normalize_zigbee_ieee(value: Any) -> str:
    """Overi IEEE adresu pred predanim do ZHA."""

    normalized = str(value or "").strip().lower()

    parts = normalized.split(":")

    if (
        len(parts) != 8
        or any(
            len(part) != 2
            or any(
                character not in "0123456789abcdef"
                for character in part
            )
            for part in parts
        )
    ):
        raise ValueError(
            "IEEE adresa Zigbee zarizeni nema platny format."
        )

    return normalized


def _find_zha_device_by_ieee(
    devices: list[dict[str, Any]],
    ieee: str,
) -> dict[str, Any] | None:
    """Najde presne jedno ZHA zarizeni podle IEEE."""

    for item in devices:
        if not isinstance(item, dict):
            continue

        item_ieee = str(
            item.get("ieee") or ""
        ).strip().lower()

        if item_ieee == ieee:
            return item

    return None


def _save_zigbee_reconfigure_marker(
    marker: dict[str, Any],
) -> None:
    """Atomicky ulozi cekajici obnovu Zigbee zarizeni."""

    ZIGBEE_RECONFIGURE_MARKER_PATH.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    temporary_path = (
        ZIGBEE_RECONFIGURE_MARKER_PATH.with_suffix(".tmp")
    )

    with temporary_path.open(
        "w",
        encoding="utf-8",
        newline="\n",
    ) as file:
        json.dump(
            marker,
            file,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        )
        file.write("\n")

    os.replace(
        temporary_path,
        ZIGBEE_RECONFIGURE_MARKER_PATH,
    )


def _load_zigbee_reconfigure_marker(
) -> dict[str, Any] | None:
    """Nacte cekajici obnovu, pokud existuje."""

    if not ZIGBEE_RECONFIGURE_MARKER_PATH.exists():
        return None

    with ZIGBEE_RECONFIGURE_MARKER_PATH.open(
        "r",
        encoding="utf-8-sig",
    ) as file:
        marker = json.load(file)

    if not isinstance(marker, dict):
        raise ValueError(
            "Marker obnovy Zigbee ma neplatny format."
        )

    return marker


def _clear_zigbee_reconfigure_marker() -> None:
    """Odstrani dokonceny marker obnovy."""

    try:
        ZIGBEE_RECONFIGURE_MARKER_PATH.unlink()
    except FileNotFoundError:
        pass


def _run_zigbee_device_reconfigure(
    *,
    identity: dict[str, Any],
    marker: dict[str, Any],
) -> None:
    """Spusti ZHA reconfigure a odesila prubeh do cloudu."""

    command_id = str(marker.get("command_id") or "").strip()
    ieee = _normalize_zigbee_ieee(marker.get("ieee"))
    device_reg_id = str(
        marker.get("device_reg_id") or ""
    ).strip()
    source = str(
        marker.get("source") or "admin_zigbee_network"
    ).strip()
    terminal_reported = False

    if not command_id:
        raise ValueError(
            "Marker obnovy Zigbee neobsahuje command_id."
        )

    def report_progress(
        progress: dict[str, Any],
    ) -> None:
        try:
            submit_command_result(
                identity=identity,
                command_id=command_id,
                status="running",
                result={
                    "worker": "command_worker",
                    "executor": "zigbee_device_reconfigure",
                    "phase": "reconfiguring",
                    "recovery_status": "device_reconfiguring",
                    "ieee": ieee,
                    "device_reg_id": device_reg_id,
                    "source": source,
                    **progress,
                },
            )
        except Exception:
            logging.exception(
                "Prubeh Zigbee reconfigure %s se nepodarilo "
                "docasne odeslat do cloudu.",
                command_id,
            )

    try:
        report_progress(
            {
                "event_type": "reconfigure_started",
                "event_counts": {},
                "elapsed_seconds": 0,
            }
        )

        result = reconfigure_zha_device(
            ieee=ieee,
            progress_callback=report_progress,
            timeout_seconds=ZIGBEE_RECONFIGURE_TIMEOUT_SECONDS,
        )

        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="succeeded",
            result={
                "worker": "command_worker",
                "executor": "zigbee_device_reconfigure",
                "phase": "reconfigure_completed",
                "recovery_status": "restored",
                "ieee": ieee,
                "device_reg_id": device_reg_id,
                "source": source,
                "home_assistant_command": (
                    "zha/devices/reconfigure"
                ),
                "event_counts": result.get("event_counts", {}),
                "elapsed_seconds": result.get("elapsed_seconds"),
                "pairing_mode": False,
                "device_removed": False,
                "zha_restarted": False,
            },
            error_message=None,
        )
        terminal_reported = True

    except Exception as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": "zigbee_device_reconfigure",
                "phase": "reconfigure_failed",
                "recovery_status": "device_unresponsive",
                "ieee": ieee,
                "device_reg_id": device_reg_id,
                "source": source,
                "pairing_mode": False,
                "device_removed": False,
                "zha_restarted": False,
            },
            error_message=str(exc),
        )
        terminal_reported = True
        logging.exception(
            "Zigbee reconfigure %s selhalo.",
            command_id,
        )

    finally:
        if terminal_reported:
            _clear_zigbee_reconfigure_marker()


def execute_zigbee_device_reconfigure(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Overi cil a spusti obnovu nebo ceka na probuzeni."""

    try:
        ieee = _normalize_zigbee_ieee(
            command_payload.get("ieee")
        )
        expected_device_reg_id = str(
            command_payload.get("device_reg_id") or ""
        ).strip()
        source = str(
            command_payload.get("source")
            or "admin_zigbee_network"
        ).strip()

        devices = get_zha_devices()
        target = _find_zha_device_by_ieee(devices, ieee)

        if target is None:
            raise RuntimeError(
                "Zigbee zarizeni s pozadovanou IEEE adresou "
                "neni v integraci ZHA."
            )

        actual_device_reg_id = str(
            target.get("device_reg_id") or ""
        ).strip()

        if (
            expected_device_reg_id
            and actual_device_reg_id != expected_device_reg_id
        ):
            raise RuntimeError(
                "IEEE adresa nepatri ocekavanemu Device ID."
            )

        now = datetime.now(timezone.utc)
        marker = {
            "schema_version": 1,
            "command_id": command_id,
            "ieee": ieee,
            "device_reg_id": (
                expected_device_reg_id or actual_device_reg_id
            ),
            "source": source,
            "created_at": now.isoformat(),
            "deadline_at": (
                now.replace(microsecond=0)
                + timedelta(
                    seconds=ZIGBEE_RECONFIGURE_WAIT_SECONDS
                )
            ).isoformat(),
            "initial_last_seen": target.get("last_seen"),
        }

        if target.get("available") is True:
            _save_zigbee_reconfigure_marker(marker)
            _run_zigbee_device_reconfigure(
                identity=identity,
                marker=marker,
            )
            return

        _save_zigbee_reconfigure_marker(marker)

        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="running",
            result={
                "worker": "command_worker",
                "executor": "zigbee_device_reconfigure",
                "phase": "waiting_for_wake",
                "recovery_status": "waiting_for_wake",
                "ieee": ieee,
                "device_reg_id": marker["device_reg_id"],
                "source": source,
                "deadline_at": marker["deadline_at"],
                "pairing_mode": False,
                "device_removed": False,
                "zha_restarted": False,
            },
        )

    except Exception as exc:
        _clear_zigbee_reconfigure_marker()
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": "zigbee_device_reconfigure",
                "phase": "validation_failed",
                "recovery_status": "physical_intervention_required",
                "pairing_mode": False,
                "device_removed": False,
                "zha_restarted": False,
            },
            error_message=str(exc),
        )
        logging.exception(
            "Validace Zigbee reconfigure %s selhala.",
            command_id,
        )


def reconcile_pending_zigbee_reconfigure(
    *,
    identity: dict[str, Any],
) -> bool:
    """Pri prirozenem probuzeni dokonci cekajici obnovu."""

    global _zigbee_reconfigure_next_check_monotonic

    marker = _load_zigbee_reconfigure_marker()

    if marker is None:
        return False

    now_monotonic = time.monotonic()

    if now_monotonic < _zigbee_reconfigure_next_check_monotonic:
        return False

    _zigbee_reconfigure_next_check_monotonic = (
        now_monotonic + ZIGBEE_RECONFIGURE_POLL_SECONDS
    )

    command_id = str(marker.get("command_id") or "").strip()
    ieee = _normalize_zigbee_ieee(marker.get("ieee"))
    deadline_raw = str(marker.get("deadline_at") or "").strip()

    deadline = datetime.fromisoformat(
        deadline_raw.replace("Z", "+00:00")
    )

    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)

    if datetime.now(timezone.utc) >= deadline:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": "zigbee_device_reconfigure",
                "phase": "wake_timeout",
                "recovery_status": "physical_intervention_required",
                "ieee": ieee,
                "device_reg_id": marker.get("device_reg_id"),
                "deadline_at": deadline.isoformat(),
                "pairing_mode": False,
                "device_removed": False,
                "zha_restarted": False,
            },
            error_message=(
                "Zarizeni se do 24 hodin prirozene neprobudilo. "
                "Je nutny fyzicky zasah u zarizeni."
            ),
        )
        _clear_zigbee_reconfigure_marker()
        return True

    target = _find_zha_device_by_ieee(
        get_zha_devices(),
        ieee,
    )

    if target is None:
        return False

    initial_last_seen = str(
        marker.get("initial_last_seen") or ""
    ).strip()
    current_last_seen = str(
        target.get("last_seen") or ""
    ).strip()

    woke_up = (
        target.get("available") is True
        or (
            bool(current_last_seen)
            and current_last_seen != initial_last_seen
        )
    )

    if not woke_up:
        return False

    _run_zigbee_device_reconfigure(
        identity=identity,
        marker=marker,
    )
    return True


# ==========================================================
# PHASE25_ZIGBEE_TOPOLOGY_REFRESH_0100
# ==========================================================


def execute_zigbee_topology_refresh(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """
    Spusti bezpečnou aktualizaci ZHA topologie.

    Nic neparuje, nic nemaze, nemeni sitovy
    klic a nerestartuje ZHA.
    """

    source = str(
        command_payload.get(
            "source",
            "admin_zigbee_infrastructure",
        )
        or "admin_zigbee_infrastructure"
    ).strip()

    try:
        devices_before = get_zha_devices()

        end_devices_before = [
            item
            for item in devices_before
            if (
                isinstance(item, dict)
                and not item.get(
                    "active_coordinator"
                )
            )
        ]

        trigger = (
            trigger_zha_topology_update()
        )

        if (
            not isinstance(trigger, dict)
            or trigger.get(
                "scan_started"
            )
            is not True
        ):
            raise RuntimeError(
                "ZHA topology scan nebyl potvrzen."
            )

    except Exception as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker":
                    "command_worker",
                "executor":
                    "zigbee_topology_refresh",
                "phase":
                    "topology_scan_failed",
                "source":
                    source,
            },
            error_message=str(exc),
        )

        logging.exception(
            "Zigbee topology refresh %s selhal.",
            command_id,
        )

        return

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result={
            "worker":
                "command_worker",
            "executor":
                "zigbee_topology_refresh",
            "phase":
                "topology_scan_started",
            "source":
                source,
            "home_assistant_command":
                "zha/topology/update",
            "scan_started":
                True,
            "device_count_before":
                len(end_devices_before),
        },
        error_message=None,
    )

    logging.info(
        "Zigbee topology scan spusten. "
        "Prikaz=%s zarizeni=%s source=%s",
        command_id,
        len(end_devices_before),
        source,
    )


# ==========================================================
# PHASE25_ZIGBEE_SWITCH_CONTROL
# ==========================================================


def execute_zigbee_switch_set(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """
    Provede povel nad overenym binary_power_output.

    Nazev commandu zustava kvuli zpetne kompatibilite.
    """

    entity_id = str(
        command_payload.get(
            "entity_id",
            "",
        )
        or ""
    ).strip()

    target_state = str(
        command_payload.get(
            "target_state",
            "",
        )
        or ""
    ).strip().lower()

    expected_device_id = str(
        command_payload.get(
            "device_reg_id",
            "",
        )
        or ""
    ).strip()

    ieee = str(
        command_payload.get(
            "ieee",
            "",
        )
        or ""
    ).strip().lower()

    source = str(
        command_payload.get(
            "source",
            "unknown",
        )
        or "unknown"
    ).strip()

    deadline_raw = str(
        command_payload.get(
            "deadline_at",
            "",
        )
        or ""
    ).strip()

    try:
        service_domain = (
            get_binary_power_output_service_domain(
                entity_id
            )
        )

        if target_state not in {
            "on",
            "off",
        }:
            raise ValueError(
                "target_state musi byt on nebo off."
            )

        if deadline_raw:
            deadline = datetime.fromisoformat(
                deadline_raw.replace(
                    "Z",
                    "+00:00",
                )
            )

            if deadline.tzinfo is None:
                deadline = deadline.replace(
                    tzinfo=timezone.utc,
                )

            if (
                datetime.now(timezone.utc)
                > deadline
            ):
                raise RuntimeError(
                    "Deadline Zigbee spinaciho "
                    "prikazu 180 sekund byl prekrocen."
                )

        actual_device_id = (
            get_entity_device_id(
                entity_id
            )
        )

        if (
            expected_device_id
            and actual_device_id
            != expected_device_id
        ):
            raise RuntimeError(
                "Binary power output nepatri "
                "ocekavanemu Zigbee zarizeni."
            )

        before = get_entity_state(
            entity_id
        )

        before_state = str(
            before.get("state")
            or ""
        ).strip().lower()

        service_called = False
        service_name = None
        f48_r10_povel_pokus = False

        if before_state != target_state:

            f48_r10_povel_pokus = True
            service_result = (
                call_binary_power_output_service(
                    entity_id=entity_id,
                    desired_on=(
                        target_state == "on"
                    ),
                )
            )

            service_called = True

            service_name = (
                service_result.get(
                    "service"
                )
            )

        readback_state = None

        for _ in range(20):

            state = get_entity_state(
                entity_id
            )

            readback_state = str(
                state.get("state")
                or ""
            ).strip().lower()

            if (
                readback_state
                == target_state
            ):
                break

            time.sleep(0.25)

        if (
            readback_state
            != target_state
        ):
            raise RuntimeError(
                "Binary power output nebyl "
                "potvrzen read-back kontrolou."
            )

    except Exception as exc:
        # F48 R10: presne 00012 bivalence OFF; po timeoutu POUZE cteni HA.
        # Pokud nove OFF nelze overit, zustava puvodni fail-closed vetev.
        if locals().get('f48_r10_povel_pokus') is True:
            try:
                from f48_r10_00012_off_readback import overit_off_po_timeoutu
                f48_r10_dokaz = overit_off_po_timeoutu(
                    identita=identity,
                    prikaz=command_payload,
                    pred_stavem=locals().get('before') or {},
                    chyba=exc,
                    registr_id=expected_device_id,
                    lokalni_id=locals().get('actual_device_id'),
                    pokus_o_povel=True,
                    nacti_stav=get_entity_state,
                )
                if f48_r10_dokaz is not None:
                    submit_command_result(
                        identity=identity,
                        command_id=command_id,
                        status='succeeded',
                        result={
                            'worker': 'command_worker',
                            'executor': 'zigbee_switch_set',
                            'phase': 'f48_r14_tuv_off_verified_after_timeout',
                            'capability': 'binary_power_output',
                            'entity_id': entity_id,
                            'ieee': ieee,
                            'device_reg_id': expected_device_id,
                            'source': source,
                            'requested_state': 'off',
                            'previous_state': 'on',
                            'readback_state': 'off',
                            'readback_verified': True,
                            'service_called': True,
                            'service': f48_r10_dokaz['service'],
                            'verification': f48_r10_dokaz['verification'],
                            'manual_override': False,
                            'fanda_has_priority': True,
                        },
                        error_message=None,
                    )
                    logging.info('F48 R10 00012: bivalence OFF potvrzeno po timeoutu, bez opakovani povelu')
                    return
            except Exception:
                logging.warning('F48 R10 00012: dodatecny readback neni spolehlivy, zachovana chyba OFF', exc_info=True)

        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker":
                    "command_worker",

                "executor":
                    "zigbee_switch_set",

                "phase":
                    "switch_control_failed",

                "capability":
                    "binary_power_output",

                "entity_id":
                    entity_id,

                "ieee":
                    ieee,

                "target_state":
                    target_state,

                "source":
                    source,

                "manual_override":
                    False,

                "fanda_has_priority":
                    True,
            },
            error_message=str(exc),
        )

        logging.exception(
            "Binary power output control %s selhal.",
            command_id,
        )

        return

    try:
        from f47_local_pumps_00013 import record_manual_switch_audit
        record_manual_switch_audit(
            identity=identity,
            entity_id=entity_id,
            desired_on=(target_state == "on"),
            actor=source,
        )
    except Exception:
        logging.debug(
            "manual override audit skipped for %s",
            entity_id,
            exc_info=True,
        )

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result={
            "worker":
                "command_worker",

            "executor":
                "zigbee_switch_set",

            "phase":
                "switch_state_verified",

            "capability":
                "binary_power_output",

            "entity_id":
                entity_id,

            "ieee":
                ieee,

            "device_reg_id":
                expected_device_id
                or actual_device_id,

            "source":
                source,

            "requested_state":
                target_state,

            "previous_state":
                before_state,

            "readback_state":
                readback_state,

            "service_called":
                service_called,

            "service":
                service_name,

            "service_domain":
                service_domain,

            "readback_verified":
                True,

            "manual_override":
                False,

            "fanda_has_priority":
                True,

            "max_execution_delay_seconds":
                180,

            "deadline_at":
                deadline_raw or None,
        },
        error_message=None,
    )

    logging.info(
        "Binary power output | command=%s "
        "entity=%s target=%s "
        "domain=%s source=%s readback=%s",
        command_id,
        entity_id,
        target_state,
        service_domain,
        source,
        readback_state,
    )

# PHASE47_R131_00013_HA_SENSOR_REPORT_TIMESTAMPS_READ_ONLY
def execute_zigbee_servo_sensor_timestamps_v1(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """No actuator command. Diagnose HA state timestamp vs changing value."""
    from servo_ha_sensor_timestamp_probe import inspect
    report=inspect(identity=identity,
                   payload=command_payload,
                   get_state=get_entity_state)
    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded" if report.get("ok") else "failed",
        result={"worker":"command_worker",
                "executor":"zigbee_servo_sensor_timestamps_v1",
                "phase":"ha_state_timestamps_read_only",
                "sensor":report,
                "actuation":False},
        error_message=None if report.get("ok") else
            "Sensor state timestamp read failed: "+report.get("reason","unknown"),
    )


# PHASE47_R127_00013_DIRECT_FLOOR_TEMPERATURE_READ_ONLY
def execute_zigbee_servo_floor_refresh_v1(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Get fresh temperature from exact physical floor ZHA sensor if stale."""
    try:
        if command_payload != {"serial":"F800711-TNG-00013","mode":"read_only"}:
            raise RuntimeError("floor_probe_payload_invalid")
        from servo_standard_bridge import read_floor_fresh
        from servo_floor_fresh import safe_read
        detail=safe_read(
            identity=identity,
            get_state=get_entity_state,
            get_registry=get_entity_device_id,
            get_devices=get_zha_devices,
            read_cluster=lambda payload: __import__("zigbee_manager").home_assistant_websocket_request(
                command_type="zha/devices/clusters/attributes/value",
                payload=payload,
            ),
        )
    except Exception as exc:
        detail={"fresh":False,"reason":"floor_probe_"+type(exc).__name__,
                "direct_read":False}
    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded" if detail.get("fresh") else "failed",
        result={"worker":"command_worker",
                "executor":"zigbee_servo_floor_refresh_v1",
                "phase":"read_only_direct_temperature",
                "detail":detail,
                "actuation":False,
                "relay_commands":0},
        error_message=None if detail.get("fresh") else "floor_sensor_"+detail.get("reason","unknown"),
    )


# PHASE47_R139_00013_ONE_TIME_SUPERVISED_FULL_CLOSE_120_SECONDS
def execute_zigbee_servo_supervised_full_close_120_v1(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Exact 00013 local CLOSE 120 s then OFF both, never OPEN."""
    from servo_standard_bridge import (
        _read_entity, _read_registry, _read_devices, _switch_entity,
    )
    from servo_supervised_full_close import run
    try:
        result=run(
            identity=identity,
            payload=command_payload,
            read_state=_read_entity,
            get_registry=_read_registry,
            get_zha_devices=_read_devices,
            switch=_switch_entity,
            physical_endstops_confirmed=True,
        )
    except Exception as exc:
        from servo_standard_pulse import PulseStopped
        code=str(exc)
        if (not isinstance(exc,PulseStopped) or len(code)>90 or not code or
            any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in code)):
            code="unclassified_local_error"
        submit_command_result(
            identity=identity,command_id=command_id,status="failed",
            result={"worker":"command_worker",
                    "executor":"zigbee_servo_supervised_full_close_120_v1",
                    "phase":"motor_close_failed_or_off_unproven",
                    "reason":code,
                    "exception_type":type(exc).__name__,
                    "motor_off_verified":False},
            error_message="Servo supervised close: "+code,
        )
        return
    submit_command_result(
        identity=identity,command_id=command_id,status="succeeded",
        result={"worker":"command_worker",
                "executor":"zigbee_servo_supervised_full_close_120_v1",
                "phase":"supervised_full_close_complete",
                "details":result,
                "motor_off_verified":result.get("relays_after")=="off_off"},
    )


# PHASE47_R144_SUPERVISED_EXACT_00013_240S_CLOSE
def execute_zigbee_servo_supervised_full_close_240_v1(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Exact 00013 local CLOSE 240 s then OFF both, never OPEN."""
    from servo_standard_bridge import (
        _read_entity, _read_registry, _read_devices, _switch_entity,
    )
    from servo_supervised_full_close_240 import run
    try:
        result=run(
            identity=identity,
            payload=command_payload,
            read_state=_read_entity,
            get_registry=_read_registry,
            get_zha_devices=_read_devices,
            switch=_switch_entity,
            physical_endstops_confirmed=True,
        )
    except Exception as exc:
        from servo_standard_pulse import PulseStopped
        code=str(exc)
        if (not isinstance(exc,PulseStopped) or len(code)>90 or not code or
            any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in code)):
            code="unclassified_local_error"
        submit_command_result(
            identity=identity,command_id=command_id,status="failed",
            result={"worker":"command_worker",
                    "executor":"zigbee_servo_supervised_full_close_240_v1",
                    "phase":"motor_close_failed_or_off_unproven",
                    "reason":code,
                    "exception_type":type(exc).__name__,
                    "motor_off_verified":False},
            error_message="Servo supervised close: "+code,
        )
        return
    submit_command_result(
        identity=identity,command_id=command_id,status="succeeded",
        result={"worker":"command_worker",
                "executor":"zigbee_servo_supervised_full_close_240_v1",
                "phase":"supervised_full_close_complete",
                "details":result,
                "motor_off_verified":result.get("relays_after")=="off_off"},
    )


# PHASE47_R146_EXACT_00013_SUPERVISED_OPEN_120S
def execute_zigbee_servo_supervised_full_open_120_v1(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Exact 00013 local OPEN 120 s then OFF both, never CLOSE."""
    from servo_standard_bridge import (
        _read_entity, _read_registry, _read_devices, _switch_entity,
    )
    from servo_supervised_full_open_120 import run
    try:
        result=run(
            identity=identity,
            payload=command_payload,
            read_state=_read_entity,
            get_registry=_read_registry,
            get_zha_devices=_read_devices,
            switch=_switch_entity,
            physical_endstops_confirmed=True,
        )
    except Exception as exc:
        from servo_standard_pulse import PulseStopped
        code=str(exc)
        if (not isinstance(exc,PulseStopped) or len(code)>90 or not code or
            any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in code)):
            code="unclassified_local_error"
        submit_command_result(
            identity=identity,command_id=command_id,status="failed",
            result={"worker":"command_worker",
                    "executor":"zigbee_servo_supervised_full_open_120_v1",
                    "phase":"motor_open_failed_or_off_unproven",
                    "reason":code,
                    "exception_type":type(exc).__name__,
                    "motor_off_verified":False},
            error_message="Servo supervised open: "+code,
        )
        return
    submit_command_result(
        identity=identity,command_id=command_id,status="succeeded",
        result={"worker":"command_worker",
                "executor":"zigbee_servo_supervised_full_open_120_v1",
                "phase":"supervised_full_open_complete",
                "details":result,
                "motor_off_verified":result.get("relays_after")=="off_off"},
    )


def _mixer_api(identity: dict[str, Any]):
    """00013 facade or config-driven MixingValve for universal property units."""
    from f47_local_mixer_00013 import LocalSafetyStop, UUID as UUID_00013
    if str(identity.get("device_uuid") or "") == UUID_00013:
        import f47_local_mixer_00013 as m
        return m, LocalSafetyStop
    from mixing_valve_runtime import resolve_valve
    from three_point_mixing_valve import LocalSafetyStop as _LSS
    valve = resolve_valve(identity=identity)
    if valve is None:
        raise _LSS("mixing_valve_not_configured")
    return valve, _LSS


# PHASE47_R163_00013_LOCAL_TARGET_CONFIG_ONLY
def execute_zigbee_servo_local_setpoint_v1(
    *, identity: dict[str, Any], command_id: str, command_payload: dict[str, Any],
) -> None:
    """Only changes persisted local target; never creates a motor command."""
    try:
        api, LocalSafetyStop = _mixer_api(identity)
        result = api.set_local_target(identity=identity, payload=command_payload)
    except Exception as exc:
        from f47_local_mixer_00013 import LocalSafetyStop as _LS
        from three_point_mixing_valve import LocalSafetyStop as _LS2
        code = str(exc)
        if (
            not isinstance(exc, (_LS, _LS2))
            or len(code) > 90
            or not code
            or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in code)
        ):
            code = "local_target_preflight_failed"
        submit_command_result(
            identity=identity, command_id=command_id, status="failed",
            result={"worker": "command_worker",
                    "executor": "zigbee_servo_local_setpoint_v1",
                    "phase": "local_target_rejected",
                    "reason": code, "actuation": False},
            error_message="local target update refused: " + code,
        )
        return
    submit_command_result(
        identity=identity, command_id=command_id, status="succeeded",
        result={"worker": "command_worker",
                "executor": "zigbee_servo_local_setpoint_v1",
                "phase": "local_target_saved_no_motor",
                "details": result, "actuation": False},
    )


# LOCAL CLOSE calibration queue (~150 s → 0 %); motor runs in mixer loop.
def execute_zigbee_servo_local_calibrate_v1(
    *, identity: dict[str, Any], command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Queue Agent-local CLOSE calibration. Loop executes the motor."""
    try:
        api, LocalSafetyStop = _mixer_api(identity)
        detail = api.request_calibration(identity=identity, payload=command_payload)
    except Exception as exc:
        from f47_local_mixer_00013 import LocalSafetyStop as _LS
        from three_point_mixing_valve import LocalSafetyStop as _LS2
        if isinstance(exc, (_LS, _LS2)):
            submit_command_result(
                identity=identity, command_id=command_id, status="failed",
                result={"worker": "command_worker",
                        "executor": "zigbee_servo_local_calibrate_v1",
                        "reason": str(exc), "actuation": False},
                error_message="local calibrate refused: " + str(exc),
            )
            return
        submit_command_result(
            identity=identity, command_id=command_id, status="failed",
            result={"worker": "command_worker",
                    "executor": "zigbee_servo_local_calibrate_v1",
                    "reason": type(exc).__name__, "actuation": False},
            error_message="local calibrate error: " + type(exc).__name__,
        )
        return
    submit_command_result(
        identity=identity, command_id=command_id, status="succeeded",
        result={"worker": "command_worker",
                "executor": "zigbee_servo_local_calibrate_v1",
                "details": detail, "actuation": False,
                "note": "queued_for_local_loop"},
    )


# LOCAL manual jog + channel map (Speciální). Short pulses only; Agent interlock.
def execute_zigbee_servo_local_manual_v1(
    *, identity: dict[str, Any], command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Enter/exit manual, pulse open/close, stop, or set channel1_role."""
    action = str((command_payload or {}).get("action") or "").strip().lower()
    try:
        api, LocalSafetyStop = _mixer_api(identity)
        if action in ("set_channel1_role", "channel_map", "set_map"):
            detail = api.set_channel1_role(identity=identity, payload=command_payload)
        elif action in ("enter", "manual_enter", "start"):
            detail = api.enter_manual_mode(identity=identity, payload=command_payload)
        elif action in ("exit", "manual_exit", "end"):
            detail = api.exit_manual_mode(identity=identity, payload=command_payload)
        elif action in ("stop", "manual_stop"):
            detail = api.manual_stop(identity=identity, payload=command_payload)
        elif action in (
            "pulse_open", "open", "pulse_close", "close", "otevirat", "zavirat",
            "otevírat", "zavírat",
        ):
            detail = api.manual_pulse(identity=identity, payload=command_payload)
        else:
            raise LocalSafetyStop("manual_action_invalid")
    except Exception as exc:
        from f47_local_mixer_00013 import LocalSafetyStop as _LS
        from three_point_mixing_valve import LocalSafetyStop as _LS2
        if isinstance(exc, (_LS, _LS2)):
            submit_command_result(
                identity=identity, command_id=command_id, status="failed",
                result={"worker": "command_worker",
                        "executor": "zigbee_servo_local_manual_v1",
                        "reason": str(exc), "actuation": False},
                error_message="local manual refused: " + str(exc),
            )
            return
        submit_command_result(
            identity=identity, command_id=command_id, status="failed",
            result={"worker": "command_worker",
                    "executor": "zigbee_servo_local_manual_v1",
                    "reason": type(exc).__name__, "actuation": False},
            error_message="local manual error: " + type(exc).__name__,
        )
        return
    submit_command_result(
        identity=identity, command_id=command_id, status="succeeded",
        result={"worker": "command_worker",
                "executor": "zigbee_servo_local_manual_v1",
                "details": detail,
                "actuation": bool(detail.get("actuation"))},
    )


# PHASE47_R161_00013_ONE_TIME_LOCAL_CONTROL_ARM (+ universal mixing_valve_v1)
def execute_zigbee_servo_local_enable_v1(
    *, identity: dict[str, Any], command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """One-time local configuration. All future servo pulses are HA-local."""
    from f47_local_mixer_00013 import LocalSafetyStop, UUID as UUID_00013

    payload = command_payload if isinstance(command_payload, dict) else {}
    try:
        if str(identity.get("device_uuid") or "") == UUID_00013:
            from f47_local_mixer_00013 import enable
            result = enable(identity=identity, payload=payload)
            phase = "local_3s15s_enabled"
        else:
            from mixing_valve_runtime import resolve_valve, save_instance_from_enable
            save_instance_from_enable(payload, identity)
            valve = resolve_valve(identity=identity)
            if valve is None:
                raise LocalSafetyStop("mixing_valve_instance_missing")
            p = valve.profile
            arm_payload = {
                "serial": p.serial,
                "mode": p.enable_mode,
                "target_c": float(payload.get("target_c") or p.default_target_c),
                "pulse_seconds": p.pulse_seconds,
                "pause_seconds": p.pause_seconds,
            }
            # Property arm may re-run after config edits — allow replace.
            if valve.paths.config.exists():
                try:
                    valve.paths.config.unlink()
                except OSError:
                    pass
            # 0.1.247: install bindings arm the existing 0.1.246 law.
            # 00013 keeps the historic enable() preflight above.
            result = valve.arm_installed_instance(identity)
            phase = "mixing_valve_v1_enabled"
    except Exception as exc:
        code = str(exc)
        if (
            not isinstance(exc, LocalSafetyStop)
            or len(code) > 90
            or not code
            or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in code)
        ):
            code = "local_preflight_failed"
        submit_command_result(
            identity=identity, command_id=command_id, status="failed",
            result={"worker": "command_worker", "executor": "zigbee_servo_local_enable_v1",
                    "phase": "local_enable_rejected", "reason": code,
                    "actuation": False},
            error_message="local mixer enable blocked: " + code,
        )
        return
    submit_command_result(
        identity=identity, command_id=command_id, status="succeeded",
        result={"worker": "command_worker", "executor": "zigbee_servo_local_enable_v1",
                "phase": phase, "actuation": False, "details": result},
    )


# PHASE47_R87_00013_LOCAL_PUMPS_ARM
def execute_zigbee_pumps_local_enable_v1(
    *, identity: dict[str, Any], command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """One-time local R87 arm. Requires VPS R87 stopped handoff."""
    from f47_local_pumps_00013 import enable, LocalSafetyStop
    try:
        result=enable(identity=identity,payload=command_payload)
    except Exception as exc:
        code=str(exc)
        if not isinstance(exc,LocalSafetyStop) or len(code)>90 or any(
            c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in code
        ):
            code="local_pumps_preflight_failed"
        submit_command_result(
            identity=identity,command_id=command_id,status="failed",
            result={"worker":"command_worker",
                    "executor":"zigbee_pumps_local_enable_v1",
                    "phase":"local_pumps_enable_rejected","reason":code,
                    "actuation":False},
            error_message="00013 local R87 enable blocked: "+code,
        )
        return
    submit_command_result(
        identity=identity,command_id=command_id,status="succeeded",
        result={"worker":"command_worker",
                "executor":"zigbee_pumps_local_enable_v1",
                "phase":"local_r87_pumps_enabled","actuation":False,
                "details":result},
    )


def execute_zigbee_pumps_local_program_v1(
    *, identity: dict[str, Any], command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Sync house/fireplace program to local disk only; no relay command."""
    from f47_local_pumps_00013 import update_program, LocalSafetyStop
    try:
        result=update_program(identity=identity,payload=command_payload)
    except Exception as exc:
        code=str(exc)
        if not isinstance(exc,LocalSafetyStop) or len(code)>90 or any(
            c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in code
        ):
            code="local_pumps_program_rejected"
        submit_command_result(
            identity=identity,command_id=command_id,status="failed",
            result={"worker":"command_worker",
                    "executor":"zigbee_pumps_local_program_v1",
                    "phase":"local_pumps_program_rejected","reason":code,
                    "actuation":False},
            error_message="00013 local R87 program sync blocked: "+code,
        )
        return
    submit_command_result(
        identity=identity,command_id=command_id,status="succeeded",
        result={"worker":"command_worker",
                "executor":"zigbee_pumps_local_program_v1",
                "phase":"local_r87_program_saved","actuation":False,
                "details":result},
    )


def execute_zigbee_pumps_local_disarm_v1(
    *, identity: dict[str, Any], command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Emergency: drop local R87 ownership so cloud may drive _5/_6."""
    from f47_local_pumps_00013 import disarm, LocalSafetyStop
    try:
        result = disarm(identity=identity, payload=command_payload)
    except Exception as exc:
        code = str(exc)
        if not isinstance(exc, LocalSafetyStop) or len(code) > 90 or any(
            c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in code
        ):
            code = "local_pumps_disarm_rejected"
        submit_command_result(
            identity=identity, command_id=command_id, status="failed",
            result={"worker": "command_worker",
                    "executor": "zigbee_pumps_local_disarm_v1",
                    "phase": "local_pumps_disarm_rejected", "reason": code,
                    "actuation": False},
            error_message="00013 local R87 disarm blocked: " + code,
        )
        return
    submit_command_result(
        identity=identity, command_id=command_id, status="succeeded",
        result={"worker": "command_worker",
                "executor": "zigbee_pumps_local_disarm_v1",
                "phase": "local_r87_pumps_disarmed", "actuation": False,
                "details": result},
    )


def execute_zigbee_pumps_local_manual_override_v1(
    *, identity: dict[str, Any], command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Enter/exit timed portal override while R87 stays armed (0.1.235)."""
    from f47_local_pumps_00013 import (
        LocalSafetyStop,
        enter_manual_override,
        exit_manual_override,
        refresh_manual_override,
    )
    action = str((command_payload or {}).get("action") or "enter").strip().lower()
    try:
        if action in ("enter", "start", "begin"):
            result = enter_manual_override(
                identity=identity, payload=command_payload,
            )
        elif action in ("exit", "end", "stop", "resume"):
            result = exit_manual_override(
                identity=identity, payload=command_payload,
            )
        elif action in ("status", "refresh"):
            result = refresh_manual_override()
        else:
            raise LocalSafetyStop("override_action_invalid")
    except Exception as exc:
        code = str(exc)
        if not isinstance(exc, LocalSafetyStop) or len(code) > 90 or any(
            c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in code
        ):
            code = "local_pumps_override_rejected"
        submit_command_result(
            identity=identity, command_id=command_id, status="failed",
            result={"worker": "command_worker",
                    "executor": "zigbee_pumps_local_manual_override_v1",
                    "phase": "local_pumps_override_rejected", "reason": code,
                    "actuation": False},
            error_message="00013 R87 manual override blocked: " + code,
        )
        return
    submit_command_result(
        identity=identity, command_id=command_id, status="succeeded",
        result={"worker": "command_worker",
                "executor": "zigbee_pumps_local_manual_override_v1",
                "phase": "local_r87_manual_override",
                "actuation": False, "details": result},
    )


def execute_zigbee_servo_local_disarm_v1(
    *, identity: dict[str, Any], command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Emergency: drop local mixer ownership so cloud may drive open/close."""
    from f47_local_mixer_00013 import disarm, LocalSafetyStop
    try:
        result = disarm(identity=identity, payload=command_payload)
    except Exception as exc:
        code = str(exc)
        if not isinstance(exc, LocalSafetyStop) or len(code) > 90 or any(
            c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in code
        ):
            code = "local_mixer_disarm_rejected"
        submit_command_result(
            identity=identity, command_id=command_id, status="failed",
            result={"worker": "command_worker",
                    "executor": "zigbee_servo_local_disarm_v1",
                    "phase": "local_mixer_disarm_rejected", "reason": code,
                    "actuation": False},
            error_message="00013 local mixer disarm blocked: " + code,
        )
        return
    submit_command_result(
        identity=identity, command_id=command_id, status="succeeded",
        result={"worker": "command_worker",
                "executor": "zigbee_servo_local_disarm_v1",
                "phase": "local_mixer_disarmed", "actuation": False,
                "details": result},
    )


# PHASE47_R150_00013_FEEDBACK_CLOSE_10S
def execute_zigbee_servo_feedback_close_10_v1(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """One exact-model 10s CLOSE and 10s OFF temperature observation."""
    from servo_standard_bridge import (
        _read_entity, _read_registry, _read_devices, _switch_entity,
    )
    from servo_feedback_close_10 import run
    try:
        result=run(
            identity=identity, payload=command_payload,
            read_state=_read_entity, get_registry=_read_registry,
            get_zha_devices=_read_devices, switch=_switch_entity,
            physical_endstops_confirmed=True,
        )
    except Exception as exc:
        from servo_standard_pulse import PulseStopped
        code=str(exc)
        if (not isinstance(exc,PulseStopped) or len(code)>90 or not code or
            any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in code)):
            code="unclassified_local_error"
        submit_command_result(
            identity=identity,command_id=command_id,status="failed",
            result={"worker":"command_worker","executor":"zigbee_servo_feedback_close_10_v1",
                    "phase":"feedback_close_failed_or_off_unproven",
                    "reason":code,"exception_type":type(exc).__name__,
                    "motor_off_verified":False},
            error_message="Servo 10s CLOSE failure: "+code,
        )
        return
    submit_command_result(
        identity=identity,command_id=command_id,status="succeeded",
        result={"worker":"command_worker","executor":"zigbee_servo_feedback_close_10_v1",
                "phase":"feedback_close_observed",
                "details":result,"motor_off_verified":result.get("relays_after")=="off_off"},
    )


# PHASE47_R126_MODEL_00013_STANDARD_ON_OFF_LOCAL_SERVO_PULSE
def execute_zigbee_servo_standard_step_v1(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
    command_type: str,
) -> None:
    """Ordinary local HA ON/OFF, never cloud-timed Zigbee cluster commands."""
    try:
        from servo_standard_bridge import execute
        report=execute(
            identity=identity,
            command_type=command_type,
            payload=command_payload,
        )
    except Exception as exc:
        from servo_standard_pulse import PulseStopped
        code=str(exc)
        if not isinstance(exc,PulseStopped) or len(code)>90 or not code or any(
            c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in code
        ):
            code="unclassified_local_error"
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={"worker":"command_worker",
                    "executor":"zigbee_servo_standard_step_v1",
                    "phase":"local_fail_closed",
                    "reason":code,
                    "exception_type":type(exc).__name__,
                    "actuation_verified":False},
            error_message="Servo local pulse stopped: "+code,
        )
        return
    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result={"worker":"command_worker",
                "executor":"zigbee_servo_standard_step_v1",
                "phase":"local_standard_pulse_complete",
                "details":report,
                "actuation_verified":report.get("relays_after")=="off_off"},
    )


# PHASE47_R122_00013_READ_ONLY_SERVO_PREFLIGHT
def execute_zigbee_servo_preflight_v1(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Inspect local ZHA/HA before physical commissioning; no relay writes."""
    from servo_atomic_preflight import safe_preflight
    from servo_standard_bridge import floor_aware_state
    summary=safe_preflight(
        identity=identity,
        payload=command_payload,
        read_state=floor_aware_state(identity=identity),
        get_registry=get_entity_device_id,
        get_zha_devices=get_zha_devices,
    )
    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded" if summary.get("ready") else "failed",
        result={
            "worker":"command_worker",
            "executor":"zigbee_servo_preflight_v1",
            "phase":"read_only_preconditions",
            "preflight":summary,
            "actuation":False,
        },
        error_message=(None if summary.get("ready") else
            "Servo preflight blocked: "+summary.get("reason","unknown")),
    )


# PHASE47_R120_00013_SUPERVISED_ATOMIC_TIMED_PULSE
def execute_zigbee_servo_timed_step(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
    command_type: str,
) -> None:
    """Commission exact 00013 timed OFF, or execute only after commissioning."""
    try:
        from servo_timed_bridge import run
        result=run(identity=identity,command_type=command_type,payload=command_payload)
    except Exception as exc:
        from servo_timed_command_definition import SafetyStop
        # Only static machine-readable guard names; never leak HA credentials.
        reason=str(exc)
        if not isinstance(exc,SafetyStop) or not reason or len(reason)>80 or any(
            ch not in "abcdefghijklmnopqrstuvwxyz0123456789_" for ch in reason
        ):
            reason="unclassified"
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={"worker":"command_worker","executor":"zigbee_servo_timed_step_v2",
                    "phase":"fail_closed","error_type":type(exc).__name__,
                    "safety_reason":reason,
                    "cause_type":type(exc.__cause__).__name__ if exc.__cause__ else None,
                    "actuation_verified":False},
            error_message=("Servo 00013 timed step failed: "+reason),
        )
        return
    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result={"worker":"command_worker","executor":"zigbee_servo_timed_step_v2",
                "phase":"local_timed_pulse_complete","details":result,
                "actuation_verified":result.get("native_timed_off_observed",False)},
    )


# PHASE47_R118_MODEL_00013_ZHA_ERROR_DIAGNOSTICS_ONLY
def execute_zigbee_servo_zha_error_probe_v1(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Sanitized read-only HA ZHA error signatures; no relay action."""
    try:
        from servo_zha_error_probe import inspect, local_error_log
        from zigbee_manager import (
            get_home_assistant_services,
            get_supervisor_token,
            SUPERVISOR_CORE_API_URL,
        )
        result=inspect(
            identity=identity,
            payload=command_payload,
            read_zha_devices=get_zha_devices,
            read_ha_services=get_home_assistant_services,
            read_error_log=lambda: local_error_log(
                api_base=SUPERVISOR_CORE_API_URL,
                supervisor_token=get_supervisor_token(),
            ),
        )
    except Exception as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={"worker":"command_worker",
                    "executor":"zigbee_servo_zha_error_probe_v1",
                    "phase":"read_only_failure",
                    "error_class":type(exc).__name__,
                    "actuation":False},
            error_message="ZHA diagnosis unavailable: "+type(exc).__name__,
        )
        return
    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result={"worker":"command_worker",
                "executor":"zigbee_servo_zha_error_probe_v1",
                "phase":"read_only_complete",
                "diagnostic":result,
                "actuation":False},
    )


# PHASE47_R117_00013_NATIVE_INCHING_CONFIG_PREPARE_NO_MOTOR_ON
def execute_zigbee_servo_inching_prepare_v1(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Prepare device-side 1s OFF timing; NOT evidence of physical protection."""
    try:
        from servo_inching_prepare import prepare
        from zigbee_manager import get_home_assistant_services

        result = prepare(
            identity=identity,
            payload=command_payload,
            get_zha_devices=get_zha_devices,
            get_entity_state=get_entity_state,
            get_entity_device_id=get_entity_device_id,
            get_ha_services=get_home_assistant_services,
            call_ha_service=call_home_assistant_service,
        )
    except Exception as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": "zigbee_servo_inching_prepare_v1",
                "phase": "config_attempt_failed_no_actuation",
                "actuation_allowed": False,
                "native_auto_off_verified": False,
                "interlock_verified": False,
            },
            error_message=str(exc),
        )
        return
    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result={
            "worker": "command_worker",
            "executor": "zigbee_servo_inching_prepare_v1",
            "phase": "configuration_requested_not_verified",
            "device_report": result,
            "actuation_allowed": False,
        },
    )


# PHASE47_R112_READ_ONLY_ZHA_SERVO_CAPABILITY_PROBE_DRAFT
def execute_zigbee_servo_capability_probe_v1(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Read-only ZHA signature; NEVER changes a cluster or switch."""
    try:
        if str(command_payload.get("serial") or "") != "F800711-TNG-00013":
            raise RuntimeError("SERVO_PROBE_WRONG_SERIAL")
        from servo_zha_inching_probe import probe
        report = probe(identity, get_zha_devices)
    except Exception as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={"worker": "command_worker", "executor": "zigbee_servo_capability_probe_v1",
                    "phase": "read_only_failed", "actuation": False},
            error_message=str(exc),
        )
        return
    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result={"worker": "command_worker", "executor": "zigbee_servo_capability_probe_v1",
                "phase": "read_only_complete", "actuation": False,
                "probe": report},
    )


# PHASE47_R111_LOCAL_SERVO_PULSE_COMMAND_DRAFT
def execute_zigbee_servo_pulse_v1(
    *,
    identity: dict[str, Any],
    command_id: str,
    command_payload: dict[str, Any],
) -> None:
    """Model-isolated servo command. Fail-closed until local OFF is proven.

    No fabricated hardware attestation and no cloud-managed pulse timer.
    The live HA Agent has no proven native device auto-off adapter yet.
    """
    try:
        from servo_pulse_command import execute as safe_execute, UnsafeServo

        def _freshness_seconds(entity_id: str) -> float:
            # HA last_updated may mean last *change*, not last report.
            # Require explicit last_reported until proven for the real Agent.
            record = get_entity_state(entity_id)
            stamp = record.get("last_reported") if isinstance(record, dict) else None
            if not stamp:
                return float("inf")
            parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - parsed).total_seconds()

        def _set_servo_output(entity_id: str, desired_on: bool) -> None:
            if entity_id not in {
                "switch.sonoff_mini_zb2gs_spinac_3",
                "switch.sonoff_mini_zb2gs_spinac_4",
            }:
                raise RuntimeError("SERVO_OUTPUT_NOT_ALLOWED")
            call_binary_power_output_service(
                entity_id=entity_id,
                desired_on=desired_on,
            )

        # IMPORTANT: no arm_device_auto_off argument is deliberately provided.
        # servo_pulse_command.execute MUST reject before any ON until a trusted
        # actual HA-local device-side OFF mechanism and interlock are verified.
        result = safe_execute(
            identity=identity,
            payload={**command_payload, "command_type": "zigbee_servo_pulse_v1"},
            get_entity_state=get_entity_state,
            get_entity_device_id=get_entity_device_id,
            freshness_seconds=_freshness_seconds,
            set_output=_set_servo_output,
        )
    except Exception as exc:
        submit_command_result(
            identity=identity,
            command_id=command_id,
            status="failed",
            result={
                "worker": "command_worker",
                "executor": "zigbee_servo_pulse_v1",
                "phase": "fail_closed",
                "source": "F47_R111_00013_DRAFT",
                "actuation": False,
            },
            error_message=str(exc),
        )
        return

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="succeeded",
        result={
            "worker": "command_worker",
            "executor": "zigbee_servo_pulse_v1",
            "source": "F47_R111_00013_DRAFT",
            "result": result,
        },
    )


def execute_command(
    *,
    identity: dict[str, Any],
    command: dict[str, Any],
) -> None:
    """Provede prijaty cloudovy prikaz."""

    command_id = str(command["id"])
    command_type = str(command["command_type"])
    command_payload = command.get("payload") or {}

    if not isinstance(command_payload, dict):
        command_payload = {}

    logging.info(
        "Prikaz prevzat. ID: %s, typ: %s, payload: %s",
        command_id,
        command_type,
        json.dumps(
            # PHASE28_R160_FIX2_COMMAND_PAYLOAD_LOG_REDACTION_APPLIED
            redact_sensitive_payload_for_logging(
                command_payload,
            ),
            ensure_ascii=False,
            sort_keys=True,
        ),
    )

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="running",
        result={
            "worker": "command_worker",
            "phase": "validation",
        },
    )

    # F47 R161: Cloud becomes observation-only for this model's servo when
    # local owner has been armed. Even authenticated manual cloud ON/OFF is
    # refused to avoid conflicting with the 3s/15s HA-local motor loop.
    from f47_local_mixer_00013 import (
        is_armed as local_servo_armed, OPEN as local_servo_open,
        CLOSE as local_servo_close, UUID as local_servo_uuid,
        CONFIG_PATH as local_servo_config_path,
    )
    servo_commands = {
        "zigbee_servo_pulse_v1",
        "zigbee_servo_standard_pulse_v1",
        "zigbee_servo_standard_commission_v1",
        "zigbee_servo_timed_step_v2",
        "zigbee_servo_commission_v1",
        "zigbee_servo_supervised_full_close_120_v1",
        "zigbee_servo_supervised_full_close_240_v1",
        "zigbee_servo_supervised_full_open_120_v1",
        "zigbee_servo_feedback_close_10_v1",
    }
    if (identity.get("device_uuid")==local_servo_uuid
        and (local_servo_armed(identity) or local_servo_config_path.exists())
        and command_type in servo_commands):
        # Legacy cloud motor commands stay refused — local mixer owns the loop.
        submit_command_result(
            identity=identity,command_id=command_id,status="failed",
            result={"worker":"command_worker","phase":"local_servo_owns_outputs",
                    "actuation":False,"reason":"local_ha_only_cloud_read_only"},
            error_message="Servo model 00013 je rizeno lokalne. Cloud je pouze pro zobrazeni.",
        )
        return

    # Fanda: admin Zigbee „servo otevřeno“ (kanál 1 / spinac_3) must still move
    # the valve. Remap zigbee_switch_set → local manual enter+pulse/stop instead
    # of refusing (R161 refuse broke admin Zapnout on live 0.1.236).
    if (identity.get("device_uuid")==local_servo_uuid
        and (local_servo_armed(identity) or local_servo_config_path.exists())
        and command_type=="zigbee_switch_set"
        and command_payload.get("entity_id") in
            (local_servo_open, local_servo_close)):
        from f47_local_mixer_00013 import (
            SERIAL as local_servo_serial,
            LocalSafetyStop as _ServoLocalSafetyStop,
            enter_manual_mode as _servo_enter_manual,
            manual_pulse as _servo_manual_pulse,
            manual_stop as _servo_manual_stop,
        )
        entity = str(command_payload.get("entity_id") or "")
        target = str(command_payload.get("target_state") or "").strip().lower()
        try:
            seconds = float(command_payload.get("pulse_seconds") or 15.0)
        except (TypeError, ValueError):
            seconds = 15.0
        base = {
            "serial": local_servo_serial,
            "mode": "local_manual_v1",
        }
        try:
            if target == "on":
                direction = "open" if entity == local_servo_open else "close"
                _servo_enter_manual(
                    identity=identity,
                    payload={
                        **base,
                        "action": "enter",
                        "timeout_s": 180.0,
                        "pulse_seconds": seconds,
                    },
                )
                detail = _servo_manual_pulse(
                    identity=identity,
                    payload={
                        **base,
                        "action": "pulse_" + direction,
                        "direction": direction,
                        "pulse_seconds": seconds,
                    },
                )
            else:
                _servo_enter_manual(
                    identity=identity,
                    payload={
                        **base,
                        "action": "enter",
                        "timeout_s": 60.0,
                        "pulse_seconds": 5.0,
                    },
                )
                detail = _servo_manual_stop(
                    identity=identity,
                    payload={**base, "action": "stop"},
                )
        except _ServoLocalSafetyStop as exc:
            submit_command_result(
                identity=identity, command_id=command_id, status="failed",
                result={
                    "worker": "command_worker",
                    "phase": "local_servo_admin_switch_remap",
                    "actuation": False,
                    "reason": str(exc),
                },
                error_message="local manual refused: " + str(exc),
            )
            return
        except Exception as exc:
            submit_command_result(
                identity=identity, command_id=command_id, status="failed",
                result={
                    "worker": "command_worker",
                    "phase": "local_servo_admin_switch_remap",
                    "actuation": False,
                    "reason": type(exc).__name__,
                },
                error_message="local manual error: " + type(exc).__name__,
            )
            return
        submit_command_result(
            identity=identity, command_id=command_id, status="succeeded",
            result={
                "worker": "command_worker",
                "phase": "local_servo_admin_switch_remap",
                "executor": "zigbee_switch_set_via_local_manual",
                "details": detail,
                "actuation": bool(detail.get("actuation")),
            },
        )
        return

    # F47 R87 local: when Agent owns fireplace/floor pumps, refuse VPS/cloud
    # zigbee_switch_set on _5/_6 so dual command paths cannot fight.
    from f47_local_pumps_00013 import (
        owns_outputs as local_pumps_own, FLOOR_PUMP as local_floor_pump,
        FIRE_PUMP as local_fire_pump, UUID as local_pumps_uuid,
    )
    if (identity.get("device_uuid")==local_pumps_uuid
        and local_pumps_own(identity)
        and command_type=="zigbee_switch_set"
        and command_payload.get("entity_id") in
            (local_floor_pump, local_fire_pump)):
        submit_command_result(
            identity=identity,command_id=command_id,status="failed",
            result={"worker":"command_worker","phase":"local_pumps_own_outputs",
                    "actuation":False,"reason":"local_r87_ha_only_cloud_read_only"},
            error_message="Cerpadla 00013 (_5/_6) ridi lokalni Agent R87. Cloud/VPS je pouze read-only.",
        )
        return

    # F52 Reset OS: generic, single-device, Supervisor Core restart only.
    if command_type == "reset_os":
        from reset_os import execute_reset_os
        execute_reset_os(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
            submit_result=submit_command_result,
        )
        return

    if command_type == "agent_self_restart":
        from agent_self_restart import execute_agent_self_restart
        execute_agent_self_restart(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
            submit_result=submit_command_result,
        )
        return

    if command_type == "zigbee_topology_refresh":
        execute_zigbee_topology_refresh(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_device_reconfigure":
        execute_zigbee_device_reconfigure(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_switch_set":
        execute_zigbee_switch_set(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_servo_pulse_v1":
        execute_zigbee_servo_pulse_v1(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_servo_supervised_full_close_240_v1":
        execute_zigbee_servo_supervised_full_close_240_v1(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    # Installer provisioning only. Runtime loop does NOT request cloud commands.
    if command_type == "zigbee_servo_local_setpoint_v1":
        execute_zigbee_servo_local_setpoint_v1(
            identity=identity,command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_servo_local_enable_v1":
        execute_zigbee_servo_local_enable_v1(
            identity=identity,command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_servo_local_calibrate_v1":
        execute_zigbee_servo_local_calibrate_v1(
            identity=identity,command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_servo_local_manual_v1":
        execute_zigbee_servo_local_manual_v1(
            identity=identity, command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_pumps_local_enable_v1":
        execute_zigbee_pumps_local_enable_v1(
            identity=identity,command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_pumps_local_program_v1":
        execute_zigbee_pumps_local_program_v1(
            identity=identity,command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_pumps_local_manual_override_v1":
        execute_zigbee_pumps_local_manual_override_v1(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_pumps_local_disarm_v1":
        execute_zigbee_pumps_local_disarm_v1(
            identity=identity,command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_servo_local_disarm_v1":
        execute_zigbee_servo_local_disarm_v1(
            identity=identity,command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_servo_feedback_close_10_v1":
        execute_zigbee_servo_feedback_close_10_v1(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_servo_supervised_full_open_120_v1":
        execute_zigbee_servo_supervised_full_open_120_v1(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_servo_supervised_full_close_120_v1":
        execute_zigbee_servo_supervised_full_close_120_v1(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_servo_sensor_timestamps_v1":
        execute_zigbee_servo_sensor_timestamps_v1(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_servo_floor_refresh_v1":
        execute_zigbee_servo_floor_refresh_v1(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type in ("zigbee_servo_standard_commission_v1", "zigbee_servo_standard_pulse_v1"):
        execute_zigbee_servo_standard_step_v1(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
            command_type=command_type,
        )
        return

    if command_type == "zigbee_servo_preflight_v1":
        execute_zigbee_servo_preflight_v1(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type in ("zigbee_servo_commission_v1", "zigbee_servo_timed_step_v2"):
        execute_zigbee_servo_timed_step(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
            command_type=command_type,
        )
        return

    if command_type == "zigbee_servo_zha_error_probe_v1":
        execute_zigbee_servo_zha_error_probe_v1(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_servo_inching_prepare_v1":
        execute_zigbee_servo_inching_prepare_v1(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "zigbee_servo_capability_probe_v1":
        execute_zigbee_servo_capability_probe_v1(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return


    if command_type == "wifi_native_discovery":
        execute_wifi_native_discovery(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "wifi_device_discovery":
        execute_wifi_device_discovery(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return
    elif command_type == "zigbee_permit_join":
        execute_zigbee_permit_join(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "spot_boiler_intent":
        execute_spot_boiler_intent(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "pv_surplus_target_intent":
        execute_pv_surplus_target_intent(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "spot_battery_intent":
        execute_spot_battery_intent(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "foxess_zero_remote_release_v1":
        from foxess_zero_remote_release import execute_foxess_zero_remote_release
        execute_foxess_zero_remote_release(
            identity=identity, command_id=command_id,
            command_payload=command_payload, submit_result=submit_command_result,
        )
        return

    if command_type == "manual_battery_canary_v1":
        execute_manual_battery_canary(
            identity=identity, command_id=command_id, command_payload=command_payload,
        )
        return

    if command_type == "foxess_remote_control_probe":
        execute_foxess_remote_control_probe(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "deye_50_hv_register_survey":
        execute_deye_50_hv_register_survey(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    # F180_SOLAREAST_00016_READONLY_START
    if (
        command_type == "solareast_00016_modbus_readonly_v1"
        and identity.get("device_uuid") == "e08b4744-4154-4ef5-b0fe-6ddaedaf6116"
        and identity.get("site_id") == "5def8d5d-23d6-4f6f-8ee1-89c872ae8229"
    ):
        from communication.solareast_cloud_probe import execute_readonly_command
        execute_readonly_command(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
            submit_result=submit_command_result,
        )
        return
    # F180_SOLAREAST_00016_READONLY_END

    # F187: fixed read-only inventory page; no generic register API.
    if (
        command_type == "solareast_00016_inventory_page_v1"
        and identity.get("device_uuid") == "e08b4744-4154-4ef5-b0fe-6ddaedaf6116"
        and identity.get("site_id") == "5def8d5d-23d6-4f6f-8ee1-89c872ae8229"
    ):
        from communication.solareast_inventory_readonly import execute_inventory_command
        execute_inventory_command(identity=identity, command_id=command_id,
                                  command_payload=command_payload, submit_result=submit_command_result)
        return

    # F107: strictly one device, read-only Midea RTU. No universal Modbus writes.
    if (
        command_type == "midea_00019_modbus_readonly_v1"
        and str(identity.get("device_uuid") or "").lower()
        == "648d4229-7c17-400f-bbed-ffe5ab04b844"
        and str(identity.get("site_id") or "").lower()
        == "980e5e5e-76b4-4cac-9b6c-1f31fa5fd6e1"
    ):
        from communication.midea_00019_cloud_probe import execute_readonly_command
        execute_readonly_command(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
            submit_result=submit_command_result,
        )
        return

    # F169: exact Midea zone 1 heating command; other devices remain unchanged.
    if command_type == "midea_00019_zone1_power_v1":
        if (str(identity.get("device_uuid") or "").lower() == "648d4229-7c17-400f-bbed-ffe5ab04b844"
                and str(identity.get("site_id") or "").lower() == "980e5e5e-76b4-4cac-9b6c-1f31fa5fd6e1"):
            from communication.midea_00019_power import execute_power_command
            execute_power_command(identity=identity, command_id=command_id,
                                  command_payload=command_payload, submit_result=submit_command_result)
            return
        submit_command_result(identity=identity, command_id=command_id, status="failed",
                              result={"phase": "rejected", "reason": "IDENTITY_MISMATCH"},
                              error_message="IDENTITY_MISMATCH")
        return

    # 00011 SOC config stays disarmed. Saving it does not switch Zigbee.
    if command_type == "generator_soc_config":
        from generator_soc_runtime_00011 import execute_generator_soc_config
        execute_generator_soc_config(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
            submit_result=submit_command_result,
        )
        return

    if command_type == "generator_soc_commission_00011":
        from generator_soc_runtime_00011 import execute_generator_soc_commission
        execute_generator_soc_commission(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
            submit_result=submit_command_result,
        )
        return

    # 00011 Rotek ECU-RTG3: FC03 read-only probe. Other units stay unchanged.
    if command_type == "generator_modbus_probe":
        from communication.rotek_ecu_rtg3_readonly import (
            execute_generator_modbus_probe,
        )
        execute_generator_modbus_probe(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
            submit_result=submit_command_result,
        )
        return

    if command_type == "photovoltaic_modbus_probe":
        execute_photovoltaic_modbus_probe(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "battery_rs232_probe":
        execute_battery_rs232_probe(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    if command_type == "agent_update":
        execute_agent_update(
            identity=identity,
            command_id=command_id,
            command_payload=command_payload,
        )
        return

    submit_command_result(
        identity=identity,
        command_id=command_id,
        status="failed",
        result={
            "worker": "command_worker",
            "phase": "unsupported_command",
        },
        error_message=(
            f"Nepodporovany typ prikazu: {command_type}"
        ),
    )


def process_once() -> bool:
    """Provede jeden pokus o vyzvednuti prikazu."""

    identity = load_device_identity()

    expiry_results = reconcile_expired_pv_surplus_target_intents()

    for item in expiry_results:
        if item.get("action") == "fail_safe_off":
            logging.warning(
                "PV target fail-safe OFF | resource=%s output=%s",
                item.get("resource_key"),
                item.get("output_reference"),
            )

    if reconcile_pending_agent_update(
        identity=identity,
    ):
        return False

    if reconcile_pending_zigbee_reconfigure(
        identity=identity,
    ):
        return True

    command = claim_command(identity)

    if command is None:
        return False

    execute_command(
        identity=identity,
        command=command,
    )

    return True


def main() -> None:
    """Spusti nepretrzite zpracovani cloudovych prikazu."""

    logging.info(
        "Command Worker TNG IQ FANDA byl spusten."
    )
    try:
        from agent_watchdog import record_boot

        record_boot(
            installed_version=read_installed_agent_version()
        )
    except Exception:
        logging.exception(
            "Agent boot watchdog zapis selhal."
        )

    while True:
        sleep_seconds = CLAIM_INTERVAL_SECONDS

        try:
            process_once()

        except (
            FileNotFoundError,
            ValueError,
            RuntimeError,
        ) as exc:
            logging.error("%s", exc)
            sleep_seconds = ERROR_RETRY_SECONDS

        except Exception:
            logging.exception(
                "Command Worker skoncil neocekavanou chybou."
            )
            sleep_seconds = ERROR_RETRY_SECONDS

        time.sleep(sleep_seconds)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    main()
