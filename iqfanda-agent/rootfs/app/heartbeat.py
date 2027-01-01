import json
import logging
import os
import time
from pathlib import Path
from urllib import error, request

from communication.json_utils import nacti_json
from communication.inverter_control_adapter import (
    build_inverter_control_capability_state,
)
from agent_updater import read_installed_agent_version
from device_config import load_cached_cloud_config
from runtime_config import load_runtime_configuration
from sync_signal import request_config_sync
from system_telemetry import collect_system_telemetry
from network_telemetry import collect_network_telemetry

from zigbee_manager import (
    HomeAssistantApiError,
    get_zha_telemetry_snapshot,
)


COMMUNICATION_STATE_PATH = Path(
    os.getenv(
        "IQF_COMMUNICATION_STATE_PATH",
        "/config/communication.json",
    )
)

DEFAULT_API_BASE_URL = "https://api.tngiqfanda.cz"
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 60
DEFAULT_SOFTWARE_VERSION = "0.1.0"


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)


def load_communication_state() -> dict | None:
    """Nacte aktualni stav komunikacniho centra."""

    return nacti_json(
        COMMUNICATION_STATE_PATH
    )


def build_communication_state() -> dict:
    """
    Nacte existujici komunikacni stav a doplni
    aktualni telemetrii Zigbee site.
    """

    communication_state = (
        load_communication_state()
    )

    if not isinstance(
        communication_state,
        dict,
    ):
        communication_state = {}

    try:
        zigbee_telemetry = (
            get_zha_telemetry_snapshot()
        )

        communication_state[
            "zigbee_telemetry"
        ] = zigbee_telemetry

        communicators = (
            communication_state.get(
                "communicators"
            )
        )

        if isinstance(communicators, list):
            for communicator in communicators:
                if not isinstance(
                    communicator,
                    dict,
                ):
                    continue

                if (
                    communicator.get("type")
                    != "zigbee_coordinator"
                ):
                    continue

                communicator[
                    "zha_available"
                ] = zigbee_telemetry.get(
                    "zha_available"
                )

                communicator[
                    "network_initialized"
                ] = zigbee_telemetry.get(
                    "network_initialized"
                )

                communicator[
                    "paired_devices_count"
                ] = zigbee_telemetry.get(
                    "device_count"
                )

                communicator[
                    "online_devices_count"
                ] = zigbee_telemetry.get(
                    "online_device_count"
                )

                communicator[
                    "offline_devices_count"
                ] = zigbee_telemetry.get(
                    "offline_device_count"
                )

                communicator[
                    "runtime_updated_at"
                ] = zigbee_telemetry.get(
                    "updated_at"
                )

                coordinator = (
                    zigbee_telemetry.get(
                        "coordinator"
                    )
                )

                if isinstance(
                    coordinator,
                    dict,
                ):
                    communicator[
                        "coordinator_telemetry"
                    ] = coordinator

                break

    except (
        HomeAssistantApiError,
        OSError,
        ValueError,
    ) as exc:
        logging.warning(
            "ZHA telemetrii se nepodarilo "
            "nacist: %s",
            exc,
        )

        previous_telemetry = (
            communication_state.get(
                "zigbee_telemetry"
            )
        )

        if not isinstance(
            previous_telemetry,
            dict,
        ):
            communication_state[
                "zigbee_telemetry"
            ] = {
                "zha_available": False,
                "network_initialized": None,
                "updated_at": None,
                "coordinator": None,
                "devices": [],
                "device_count": None,
                "online_device_count": None,
                "offline_device_count": None,
                "error": str(exc),
            }

    #
    # Univerzalni ridici capabilities
    # instalovaneho menice.
    #
    # Cloud dostava pouze verejny capability
    # kontrakt, nikoli implementacni detaily.
    #
    try:
        cloud_config = (
            load_cached_cloud_config()
        )

        if isinstance(
            cloud_config,
            dict,
        ):
            communication_state[
                "inverter_control"
            ] = (
                build_inverter_control_capability_state(
                    cloud_config
                )
            )

        else:
            communication_state[
                "inverter_control"
            ] = {
                "schema_version": 1,
                "complete": False,
                "capabilities": {},
                "reason":
                    "cloud_config_not_available",
            }

    except Exception as exc:
        logging.warning(
            "Control capability snapshot "
            "se nepodarilo sestavit: %s",
            exc,
        )

        communication_state[
            "inverter_control"
        ] = {
            "schema_version": 1,
            "complete": False,
            "capabilities": {},
            "reason":
                "capability_snapshot_failed",
        }


    # F30_04C_R6_REGISTERED_WIFI_RUNTIME: no discovery or registry writes.
    from wifi_runtime_telemetry import collect_registered_wifi_telemetry
    communication_state["wifi_telemetry"] = collect_registered_wifi_telemetry()

    return communication_state


def get_api_url(config: dict) -> str:
    api_base_url = config.get(
        "api_base_url",
        DEFAULT_API_BASE_URL,
    ).rstrip("/")

    return f"{api_base_url}/api/v1/device/heartbeat"


def get_heartbeat_interval(config: dict) -> int:
    try:
        cloud_config = load_cached_cloud_config()
    except Exception:
        logging.exception(
            "Nepodařilo se načíst interval z cloudové konfigurace."
        )
        cloud_config = None

    if cloud_config:
        value = cloud_config.get(
            "heartbeat_interval_seconds",
            DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        )
    else:
        value = config.get(
            "heartbeat_interval_seconds",
            DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        )

    try:
        interval = int(value)
    except (TypeError, ValueError):
        logging.warning(
            "Neplatný interval heartbeatu %r, používám %s sekund.",
            value,
            DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        )
        return DEFAULT_HEARTBEAT_INTERVAL_SECONDS

    return max(interval, 10)



def get_reported_software_version(
    config: dict,
) -> str:
    """
    Skutecna VERSION beziciho image
    ma prednost pred persistentnimi options.
    """

    try:
        return read_installed_agent_version()

    except (
        FileNotFoundError,
        OSError,
        ValueError,
        RuntimeError,
    ) as exc:
        logging.warning(
            "VERSION nelze nacist, "
            "pouzivam fallback: %s",
            exc,
        )

        return str(
            config.get(
                "software_version",
                DEFAULT_SOFTWARE_VERSION,
            )
            or DEFAULT_SOFTWARE_VERSION
        ).strip()



def send_heartbeat(config: dict) -> dict:
    system_telemetry = collect_system_telemetry()
    network_telemetry = collect_network_telemetry()

    communication_state = build_communication_state()

    # 00011 Rotek: advertise read-only FC03 capability. No bus I/O in heartbeat.
    try:
        from communication.rotek_ecu_rtg3_readonly import attach_capability as _rotek_capability
        communication_state = _rotek_capability(communication_state, config)
    except Exception as _rotek_exc:
        logging.warning("Rotek capability unavailable: %s", type(_rotek_exc).__name__)

    # 00011 SOC runtime: advertise disarmed start/stop path. No Zigbee I/O.
    try:
        from generator_soc_runtime_00011 import attach_capability as _soc_capability
        communication_state = _soc_capability(communication_state, config)
    except Exception as _soc_exc:
        logging.warning("Generator SOC capability unavailable: %s", type(_soc_exc).__name__)

    # 00011 heating: advertise the disarmed space-heating path. No Zigbee I/O.
    try:
        from heating_runtime_00011 import attach_capability as _heat_capability
        communication_state = _heat_capability(communication_state, config)
    except Exception as _heat_exc:
        logging.warning("00011 heating capability unavailable: %s", type(_heat_exc).__name__)

    # F188 R28: use the same registered identity as the local reader, not merged options.
    if str(config.get("device_uuid") or "") == "e08b4744-4154-4ef5-b0fe-6ddaedaf6116":
        communication_state.pop("solareast_00016_live_v1", None)
        communication_state.pop("solareast_00016_reader_diagnostic_v1", None)
        try:
            from communication.solareast_00016_heartbeat import attach as _f188_attach
            _f188_attach(communication_state, config)
        except Exception as _f188_exc:
            communication_state.pop("solareast_00016_live_v1", None)
            communication_state["solareast_00016_reader_diagnostic_v1"] = {
                "schema_version": 1, "source": "f188_reader_heartbeat", "status_published": False,
                "reason": "READER_HEARTBEAT_HOOK_EXCEPTION", "read_only": True,
                "control_enabled": False, "modbus_writes": False,
            }
            logging.warning("F188 SolarEast status unavailable: %s", type(_f188_exc).__name__)

    # F114 R107: exact pilot, observation only; no serial, HA or cloud I/O here.
    try:
        from f114_deye_telemetry_r107 import status as _deye_status, STATUS_KEY as _DEYE_KEY
        _deye = _deye_status(config)
        if _deye is not None:
            communication_state[_DEYE_KEY] = _deye
    except Exception as _deye_exc:
        logging.warning("F114 DEYE status unavailable: %s", type(_deye_exc).__name__)

    # F132: exclusively for FANDA 00019 and only from real USB inventory.
    # No serial reads, device commands, configuration writes or side effects.
    if str(config.get("device_uuid") or "").lower() == "648d4229-7c17-400f-bbed-ffe5ab04b844":
        try:
            from communication.midea_00019_ftdi_inventory import enrich_if_verified
            communication_state = enrich_if_verified(
                communication_state, device_uuid=config["device_uuid"]
            )
        except (OSError, ValueError, TypeError) as exc:
            logging.warning("F132 Midea FTDI inventory unavailable: %s", type(exc).__name__)

    # F152: the exact existing Midea identity starts a separate local reader.
    # The heartbeat only copies a cached snapshot and never waits for Modbus.
    if (str(config.get("device_uuid") or "").lower() == "648d4229-7c17-400f-bbed-ffe5ab04b844"
            and str(config.get("site_id") or "").lower() == "980e5e5e-76b4-4cac-9b6c-1f31fa5fd6e1"):
        communication_state.pop("midea_00019_live", None)
        try:
            from communication.midea_00019_live import get_or_start_snapshot
            snapshot = get_or_start_snapshot(config)
            if snapshot is not None:
                communication_state["midea_00019_live"] = snapshot
        except Exception as exc:
            logging.warning("F152 Midea live snapshot unavailable: %s", type(exc).__name__)

        # F169: cached durable capability only; no new RTU I/O from heartbeat.
        communication_state.pop("midea_00019_power", None)
        try:
            from communication.midea_00019_power import heartbeat_status
            power = heartbeat_status(config)
            if power is not None:
                communication_state["midea_00019_power"] = power
        except Exception as exc:
            logging.warning("F169 Midea capability unavailable: %s", type(exc).__name__)

    # F171: exact 00019 local readback; no actuator calls in heartbeat.
    try:
        from f171_midea_00019_thermostat import get_local_status as _f171_status, STATUS_KEY as _F171_KEY
        _f171 = _f171_status(config)
        if _f171 is not None:
            communication_state[_F171_KEY] = _f171
    except Exception as _f171_exc:
        logging.warning("F171 status unavailable: %s", type(_f171_exc).__name__)

    # F114 R17: copy local readback/status only, never execute a relay command here.
    if str(config.get("device_uuid") or "") == "ec77027b-fea4-464b-bb11-94ea790f2706":
        try:
            from f114_heating_circuit_local import get_local_status, STATUS_KEY
            _f114_status = get_local_status(config)
            if _f114_status is not None:
                communication_state[STATUS_KEY] = _f114_status
        except Exception as _f114_exc:
            logging.warning("F114 local heating status unavailable: %s", type(_f114_exc).__name__)

    # F114 R63: status only. No AKU actuator call in heartbeat.
    if str(config.get("device_uuid") or "") == "ec77027b-fea4-464b-bb11-94ea790f2706":
        try:
            from f114_aku_local_r63 import get_local_status as _r63_status, STATUS_KEY as _R63_KEY
            _r63 = _r63_status(config)
            if _r63 is not None:
                communication_state[_R63_KEY] = _r63
        except Exception as _r63_exc:
            logging.warning("F114 R63 AKU status unavailable: %s", type(_r63_exc).__name__)

    # F114 R67: independent local AKU runtime status, no actuator call.
    if str(config.get("device_uuid") or "") == "ec77027b-fea4-464b-bb11-94ea790f2706":
        try:
            from f114_aku_runtime_r67 import get_local_status as _r67_status, STATUS_KEY as _R67_KEY
            _r67 = _r67_status(config)
            if _r67 is not None:
                communication_state[_R67_KEY] = _r67
        except Exception as _r67_exc:
            logging.warning("F114 R67 AKU status unavailable: %s", type(_r67_exc).__name__)

    # F114 R70: exact 00015 joint status, observation only.
    if str(config.get("device_uuid") or "") == "ec77027b-fea4-464b-bb11-94ea790f2706":
        try:
            from f114_tuv_local_r70 import get_local_status as _r70_status, STATUS_KEY as _R70_KEY
            _r70 = _r70_status(config)
            if _r70 is not None:
                communication_state[_R70_KEY] = _r70
        except Exception as _r70_exc:
            logging.warning("F114 R70 joint status unavailable: %s", type(_r70_exc).__name__)

    # F114 R197: observation only, exact registered device; no recovery or HA I/O in heartbeat.
    if str(config.get("device_uuid") or "") == "ec77027b-fea4-464b-bb11-94ea790f2706":
        try:
            from device_config import load_device_identity as _r197_identity
            from f114_startup_r198 import current_status as _r197_status
            from f114_power_recovery_r197 import STATUS_KEY as _R197_KEY
            _r197_registered = _r197_identity()
            if _r197_registered.get("device_token") == config.get("device_token"):
                _r197 = _r197_status(_r197_registered)
                if _r197 is not None:
                    communication_state[_R197_KEY] = _r197
        except Exception as _r197_exc:
            logging.warning("F114 R197 recovery status unavailable: %s", type(_r197_exc).__name__)

    # Observation only: the local battery loop never waits for the heartbeat.
    try:
        from manual_battery_runtime import get_local_battery_status
        communication_state["local_battery_runtime"] = get_local_battery_status()
    except Exception as exc:
        logging.warning("Local battery status is unavailable: %s", type(exc).__name__)

    # F47 R161: outbound status ONLY. The regulation thread never reads this
    # cloud response or sends any motor commands through the internet.
    try:
        from agent_watchdog import health_snapshot

        communication_state["agent_health_v1"] = health_snapshot()
    except Exception as exc:
        logging.warning(
            "Agent health snapshot unavailable: %s",
            type(exc).__name__,
        )

    try:
        from agent_updater import snapshot_addon_store

        communication_state["addon_store_v1"] = snapshot_addon_store()
    except Exception as exc:
        logging.warning(
            "Addon store snapshot unavailable: %s",
            type(exc).__name__,
        )

    try:
        from mixing_valve_runtime import STATUS_KEY, status_snapshot
        local_status = status_snapshot()
        if local_status:
            allowed = (
                "mode", "status", "updated_utc", "pulse_seconds",
                "pause_seconds", "pulse_seconds_min", "pulse_seconds_max",
                "pulse_error_ref_c", "target_c", "target_source",
                "setpoint_accepted", "setpoint_status_cs", "action", "direction",
                "temperature_c", "sensor_age_seconds", "reason",
                "off_commands_ok", "completed_pulses_on_sample",
                "max_pulses_per_report", "max_pulse_sample_age_s",
                "position_percent", "position_calibrated", "position_source",
                "motion", "stroke_seconds", "calibration_active",
                "calibration_mode", "calibration_phase",
                "calibration_remaining_s", "last_calibrated_utc",
                "last_calibrate_duration_s", "last_calibrate_motor_on_s",
                "thermal_mismatch_since_utc", "last_thermal_heal_utc",
                "last_thermal_heal_reason", "position_thermal_heal",
                "seconds", "auto_calibrate", "kind",
                "regulation_state", "regulation_enabled",
                "regulation_phase", "phase_remaining_s", "planned_pulse_s",
                "last_pulse_seconds", "settle_pause_s", "time_based_step",
                "sample_stale", "applied_on_seconds", "approach_band_c",
                "closed_waiting_pump",
                "temperature_mode", "outdoor_c",
                "relay_open", "relay_close", "relays_both_off",
                "relays_both_on",
                "channel1_role", "channel1_entity", "channel2_entity",
                "channel1_label_cs", "channel2_label_cs",
                "open_entity", "close_entity",
                "manual_mode_active", "manual_entered_utc",
                "manual_timeout_s", "manual_remaining_s",
                "manual_pulse_seconds", "manual_last_action",
            )
            snap = {
                key: local_status[key]
                for key in allowed if key in local_status
            }
            communication_state[STATUS_KEY] = snap
            # Lacina portal overlays still read the historic heartbeat key.
            if config.get("device_uuid") == "014a0d23-d440-4131-abb4-28a860595043":
                communication_state["f47_local_mixing_00013"] = snap
    except Exception as exc:
        logging.warning(
            "Mixing valve read-only status not available: %s",
            type(exc).__name__,
        )

    network_state = network_telemetry.get(
        "network_state"
    )

    if isinstance(network_state, dict):
        communication_state[
            "network_state"
        ] = network_state

    payload = {
        "device_uuid": config["device_uuid"],
        "status": "online",
        "software_version": (
            get_reported_software_version(
                config
            )
        ),
        **system_telemetry,
        "ip_address": network_telemetry.get(
            "ip_address"
        ),
        "mac_address": network_telemetry.get(
            "mac_address"
        ),
        "home_assistant_running": (
            network_telemetry.get(
                "home_assistant_running"
            )
        ),
        "home_assistant_version": (
            network_telemetry.get(
                "home_assistant_version"
            )
        ),
        "communication_state": communication_state,
    }

    encoded_payload = json.dumps(payload).encode("utf-8")

    http_request = request.Request(
        get_api_url(config),
        data=encoded_payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {config['device_token']}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "TNG-IQ-FANDA-Agent",
        },
    )

    with request.urlopen(http_request, timeout=15) as response:
        response_body = response.read().decode(
            "utf-8",
            errors="strict",
        )

        response_data = json.loads(response_body)

        logging.info(
            "Heartbeat úspěšný, HTTP %s: %s",
            response.status,
            response_body,
        )

        return response_data


def get_local_config_version() -> int | None:
    try:
        cloud_config = load_cached_cloud_config()
    except Exception:
        logging.exception(
            "Načtení lokální verze konfigurace selhalo."
        )
        return None

    if not cloud_config:
        return None

    try:
        return int(cloud_config.get("config_version"))
    except (TypeError, ValueError):
        return None


def process_config_version(heartbeat_response: dict) -> None:
    raw_server_version = heartbeat_response.get("config_version")

    try:
        server_version = int(raw_server_version)
    except (TypeError, ValueError):
        logging.warning(
            "Heartbeat neobsahuje platnou config_version: %r",
            raw_server_version,
        )
        return

    local_version = get_local_config_version()

    if local_version == server_version:
        logging.debug(
            "Konfigurace je aktuální, verze: %s.",
            local_version,
        )
        return

    logging.info(
        "Zjištěna nová konfigurace. "
        "Lokální verze: %s, serverová verze: %s.",
        local_version,
        server_version,
    )

    request_config_sync()


def main() -> None:
    logging.info(
        "IQ FANDA heartbeat agent spuštěn.",
    )

    from wifi_runtime_telemetry import cycle_sleep, fast_cycle_required

    while True:
        cycle_started = time.monotonic()
        interval = DEFAULT_HEARTBEAT_INTERVAL_SECONDS

        try:
            config = load_runtime_configuration()
            interval = get_heartbeat_interval(config)

            heartbeat_response = send_heartbeat(config)
            process_config_version(heartbeat_response)

            next_interval = heartbeat_response.get(
                "next_heartbeat_seconds"
            )

            if next_interval is not None:
                try:
                    interval = max(int(next_interval), 10)
                except (TypeError, ValueError):
                    logging.warning(
                        "Server vrátil neplatný heartbeat interval: %r",
                        next_interval,
                    )

        except error.HTTPError as exc:
            response_body = exc.read().decode(
                "utf-8",
                errors="replace",
            )

            logging.error(
                "Heartbeat odmítnut, HTTP %s: %s",
                exc.code,
                response_body,
            )

        except error.URLError as exc:
            logging.warning(
                "Cloud není dostupný: %s",
                exc.reason,
            )

        except FileNotFoundError as exc:
            logging.warning("%s", exc)

        except ValueError as exc:
            logging.error("%s", exc)

        except Exception:
            logging.exception(
                "Heartbeat skončil neočekávanou chybou."
            )

        # A fresh registered-device cycle is scheduled relative to its START.
        # Other installations retain their original configured heartbeat sleep.
        time.sleep(cycle_sleep(interval, cycle_started, fast=fast_cycle_required()))


if __name__ == "__main__":
    main()
