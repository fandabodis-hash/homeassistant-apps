"""Koordinator startu sluzeb TNG IQ FANDA Agentu."""

import logging
import threading
import time

from command_worker import main as command_worker_main
from manual_battery_runtime import main as local_battery_runtime_main
from communication.communication_manager import main as communication_manager_main
from device_config import main as device_config_main
from display_server import main as display_server_main
from heartbeat import main as heartbeat_main
from host.access_point_manager import access_point_manager
from host.iqf_host_api import main as host_api_main
from installer.access_point_service import (
    release_access_point,
    request_access_point,
)
from installer.network_manager import (
    get_wifi_status,
)
from installer_v2.installer_api import (
    service_access_point_ssid,
    spustit_api,
)
from provisioning import DEVICE_CONFIG_PATH
from telemetrie_modulu import (
    main as telemetrie_modulu_main,
)
from usb_inventory import main as usb_inventory_main
from zha_bootstrap import main as zha_bootstrap_main


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)


PROVISIONING_RETRY_SECONDS = 30
SERVICE_CHECK_SECONDS = 5


def spustit_heartbeat() -> None:
    """Spusti heartbeat sluzbu."""

    heartbeat_main()


def spustit_command_worker() -> None:
    """Spusti vykonavatele cloudovych prikazu."""

    command_worker_main()


def spustit_synchronizaci_konfigurace() -> None:
    """Spusti synchronizaci cloudove konfigurace."""

    device_config_main()


def spustit_installer_api() -> None:
    """Spusti lokalni HTTP API Installeru."""

    spustit_api()


def spustit_display_server() -> None:
    """Spusti read-only LAN display. Nemeni rizeni jednotky."""

    display_server_main()


def spustit_host_api() -> None:
    """Spusti lokalni Host API."""

    host_api_main()


def spustit_access_point_manager() -> None:
    """Spusti spravce instalacniho Access Pointu."""

    access_point_manager.run_forever()


def spustit_servisni_ap_pri_chybejici_wifi() -> None:
    """
    Po startu jiz instalovaneho IQ FANDA
    poskytne wlan0 cas na obnoveni ulozene
    klientske Wi-Fi.

    Pokud wlan0 do 20 sekund nema aktivni
    klientskou Wi-Fi, SSID a IPv4 adresu,
    spusti servisni AP.

    Servisni AP zustava aktivni az do provedeni
    zmeny Wi-Fi.
    """

    if not DEVICE_CONFIG_PATH.exists():
        return

    wifi_wait_seconds = 20.0
    wifi_check_interval_seconds = 2.0

    deadline = (
        time.monotonic()
        + wifi_wait_seconds
    )

    last_status = None

    while time.monotonic() < deadline:
        try:
            status = get_wifi_status()

            last_status = status

            wifi_ready = (
                bool(
                    status.get("ok")
                )
                and bool(
                    status.get("connected")
                )
                and bool(
                    str(
                        status.get("ssid")
                        or ""
                    ).strip()
                )
                and bool(
                    str(
                        status.get("ip_address")
                        or ""
                    ).strip()
                )
            )

            if wifi_ready:
                logging.info(
                    "Klientska Wi-Fi je dostupna: "
                    "SSID=%s IP=%s. "
                    "Servisni AP se nespousti.",
                    status.get("ssid"),
                    status.get("ip_address"),
                )
                return

        except Exception:
            logging.exception(
                "Kontrola klientske Wi-Fi "
                "behem startu selhala."
            )

        time.sleep(
            wifi_check_interval_seconds
        )

    try:
        ssid = (
            service_access_point_ssid()
        )

        result = request_access_point(
            reason=(
                "installed_device_"
                "wifi_unavailable"
            ),
            ssid=ssid,
            security="open",
            psk="",
        )

        logging.warning(
            "Klientska Wi-Fi po %.0f sekundach "
            "neni dostupna. "
            "Spoustim servisni AP %s: %s. "
            "Posledni stav Wi-Fi: %s",
            wifi_wait_seconds,
            ssid,
            result.get("path"),
            last_status,
        )

    except Exception:
        logging.exception(
            "Spusteni servisniho AP "
            "pri nedostupne Wi-Fi selhalo."
        )


def spustit_usb_inventory() -> None:
    """Spusti automatickou inventarizaci USB zarizeni."""

    usb_inventory_main()


def spustit_communication_manager() -> None:
    """Spusti spravu komunikacniho centra."""

    communication_manager_main()


def spustit_telemetrii_modulu() -> None:
    """Spusti periodickou telemetrii modulu."""

    telemetrie_modulu_main()


def spustit_lokalni_smesovani_00013() -> None:
    """Adaptive local HA mixing loop; no cloud decision or polling.

    00013 uses the historic facade; other units run only when
    mixing_valve_v1 instance is armed on disk (install property).
    """
    from mixing_valve_runtime import run_forever
    run_forever()


def spustit_lokalni_cerpadla_00013() -> None:
    """R87 fireplace/floor pumps local HA loop; no cloud decision or polling."""
    from f47_local_pumps_00013 import run_forever
    run_forever()


def spustit_zha_bootstrap() -> None:
    """Spusti automatickou inicializaci ZHA."""

    zha_bootstrap_main()


def cekat_na_registraci_zarizeni(
    installer_api_thread: threading.Thread,
    host_api_thread: threading.Thread,
    access_point_thread: threading.Thread,
) -> None:
    """Ceka na dokonceni cloudove registrace zarizeni."""

    logging.info(
        "Kontroluji, zda je dokoncena cloudova registrace zarizeni."
    )

    access_point_requested = False

    while True:
        if not installer_api_thread.is_alive():
            raise RuntimeError(
                "Installer API se behem cekani na registraci ukoncilo."
            )

        if not host_api_thread.is_alive():
            raise RuntimeError(
                "Host API se behem cekani na registraci ukoncilo."
            )

        if not access_point_thread.is_alive():
            raise RuntimeError(
                "Access Point Manager se behem cekani "
                "na registraci ukoncil."
            )

        if DEVICE_CONFIG_PATH.exists():
            logging.info(
                "Cloudova identita zarizeni byla vytvorena: %s",
                DEVICE_CONFIG_PATH,
            )
            return

        if not access_point_requested:
            try:
                vysledek_ap = request_access_point(
                    reason="device_not_provisioned",
                )

                logging.info(
                    "Access Point Manager byl pozadan "
                    "o spusteni instalacniho Access Pointu: %s",
                    vysledek_ap.get("path"),
                )

                access_point_requested = True

            except Exception:
                logging.exception(
                    "Pozadavek na spusteni instalacniho "
                    "Access Pointu se nepodarilo ulozit."
                )

        logging.info(
            "Zarizeni ceka na dokonceni instalace "
            "a cloudovou registraci. "
            "Dalsi kontrola za %s sekund.",
            PROVISIONING_RETRY_SECONDS,
        )

        time.sleep(PROVISIONING_RETRY_SECONDS)


def vytvorit_vlakno(
    cil,
    nazev: str,
) -> threading.Thread:
    """Vytvori daemon vlakno pro dlouhodobou sluzbu."""

    return threading.Thread(
        target=cil,
        name=nazev,
        daemon=True,
    )


def kontrolovat_sluzby(
    vlakna: dict[str, threading.Thread],
) -> None:
    """Prubezne kontroluje beh hlavnich sluzeb."""

    while True:
        for nazev, vlakno in vlakna.items():
            if not vlakno.is_alive():
                raise RuntimeError(
                    f"Sluzba '{nazev}' se neocekavane ukoncila."
                )

        time.sleep(SERVICE_CHECK_SECONDS)


def main() -> None:
    """Spusti lokalni API a po registraci cloudove sluzby."""

    logging.info("IQ FANDA Agent Core spusten.")

    zarizeni_bylo_nainstalovane_pri_startu = (
        DEVICE_CONFIG_PATH.exists()
    )

    if zarizeni_bylo_nainstalovane_pri_startu:
        try:
            release_access_point(
                reason=(
                    "installed_startup_"
                    "reset_stale_ap"
                )
            )

        except Exception:
            logging.exception(
                "Reset stareho servisniho "
                "AP requestu selhal."
            )

    installer_api_thread = vytvorit_vlakno(
        cil=spustit_installer_api,
        nazev="installer-api",
    )

    host_api_thread = vytvorit_vlakno(
        cil=spustit_host_api,
        nazev="host-api",
    )

    access_point_thread = vytvorit_vlakno(
        cil=spustit_access_point_manager,
        nazev="access-point-manager",
    )

    installer_api_thread.start()
    host_api_thread.start()
    access_point_thread.start()

    logging.info("Installer API bylo spusteno.")
    logging.info("Host API bylo spusteno.")
    logging.info("Access Point Manager byl spusten.")

    cekat_na_registraci_zarizeni(
        installer_api_thread=installer_api_thread,
        host_api_thread=host_api_thread,
        access_point_thread=access_point_thread,
    )

    logging.info(
        "Identita zarizeni je pripravena. "
        "Spoustim cloudove sluzby."
    )

    if zarizeni_bylo_nainstalovane_pri_startu:
        service_wifi_thread = vytvorit_vlakno(
            cil=(
                spustit_servisni_ap_pri_chybejici_wifi
            ),
            nazev="service-wifi-fallback",
        )

        service_wifi_thread.start()

    else:
        logging.info(
            "Prvni instalace byla dokoncena "
            "v tomto behu Agentu. "
            "Servisni Wi-Fi fallback se nyn? "
            "znovu nespousti."
        )

    device_config_thread = vytvorit_vlakno(
        cil=spustit_synchronizaci_konfigurace,
        nazev="device-config-sync",
    )

    heartbeat_thread = vytvorit_vlakno(
        cil=spustit_heartbeat,
        nazev="heartbeat",
    )

    command_worker_thread = vytvorit_vlakno(
        cil=spustit_command_worker,
        nazev="command-worker",
    )

    local_battery_thread = vytvorit_vlakno(
        cil=local_battery_runtime_main,
        nazev="local-battery-runtime",
    )

    usb_inventory_thread = vytvorit_vlakno(
        cil=spustit_usb_inventory,
        nazev="usb-inventory",
    )

    communication_manager_thread = vytvorit_vlakno(
        cil=spustit_communication_manager,
        nazev="communication-manager",
    )

    module_telemetry_thread = vytvorit_vlakno(
        cil=spustit_telemetrii_modulu,
        nazev="module-telemetry",
    )

    zha_bootstrap_thread = vytvorit_vlakno(
        cil=spustit_zha_bootstrap,
        nazev="zha-bootstrap",
    )

    # F114 R17: exact 00015 only. No other model starts this loop.
    local_heating_thread = None
    try:
        from device_config import load_device_identity as _f114_identity
        from f114_heating_circuit_local import matches as _f114_matches, run_forever as _f114_run
        if _f114_matches(_f114_identity()):
            local_heating_thread = vytvorit_vlakno(cil=_f114_run, nazev="f114-00015-heating")
    except Exception as _f114_exc:
        logging.warning("F114 pilot heating service not started: %s", type(_f114_exc).__name__)

    # F114 R63: separate 00015 AKU shadow loop; never writes relays.
    local_aku_shadow_thread = None
    try:
        from device_config import load_device_identity as _r63_identity
        from f114_joint_release_r72 import matches as _r63_matches, run_forever as _r63_run
        if _r63_matches(_r63_identity()):
            local_aku_shadow_thread = vytvorit_vlakno(cil=_r63_run, nazev="f114-00015-aku-shadow")
    except Exception as _r63_exc:
        logging.warning("F114 R63 AKU shadow not started: %s", type(_r63_exc).__name__)

    # F171: isolated local thermostat, exact 00019 only.
    midea_thermostat_thread = None
    try:
        from device_config import load_device_identity as _f171_identity
        from f171_midea_00019_thermostat import matches as _f171_matches, run_forever as _f171_run
        if _f171_matches(_f171_identity()):
            midea_thermostat_thread = vytvorit_vlakno(cil=_f171_run, nazev="f171-00019-thermostat")
    except Exception as _f171_exc:
        logging.warning("F171 thermostat not started: %s", type(_f171_exc).__name__)

    # F188 R12: exact 00016 pilot; local permission required before any FC03 IO.
    solareast_live_thread = None
    try:
        from device_config import load_device_identity as _f188_identity
        from communication.solareast_00016_live import matches as _f188_matches, run_forever as _f188_run
        if _f188_matches(_f188_identity()):
            solareast_live_thread = vytvorit_vlakno(cil=_f188_run, nazev="f188-00016-live-readonly")
    except Exception as _f188_exc:
        logging.warning("F188 SolarEast reader not started: %s", type(_f188_exc).__name__)

    local_mixing_thread = vytvorit_vlakno(
        cil=spustit_lokalni_smesovani_00013,
        nazev="f47-00013-local-mixing",
    )
    local_pumps_thread = vytvorit_vlakno(
        cil=spustit_lokalni_cerpadla_00013,
        nazev="f47-00013-local-pumps-r87",
    )

    display_thread = vytvorit_vlakno(
        cil=spustit_display_server,
        nazev="display-server",
    )

    display_thread.start()
    device_config_thread.start()
    heartbeat_thread.start()
    local_battery_thread.start()
    command_worker_thread.start()
    usb_inventory_thread.start()
    communication_manager_thread.start()
    module_telemetry_thread.start()
    zha_bootstrap_thread.start()
    local_mixing_thread.start()
    local_pumps_thread.start()
    if midea_thermostat_thread is not None:
        midea_thermostat_thread.start()
    if local_heating_thread is not None:
        local_heating_thread.start()
    if local_aku_shadow_thread is not None:
        local_aku_shadow_thread.start()

    if solareast_live_thread is not None:
        solareast_live_thread.start()

    generator_soc_thread = None
    try:
        from device_config import load_device_identity as _soc_identity
        from generator_soc_runtime_00011 import identity_is_00011 as _soc_matches, run_forever as _soc_run
        if _soc_matches(_soc_identity()):
            generator_soc_thread = vytvorit_vlakno(cil=_soc_run, nazev="00011-generator-soc")
            generator_soc_thread.start()
    except Exception as _soc_exc:
        logging.warning("00011 generator SOC loop not started: %s", type(_soc_exc).__name__)

    heating_00011_thread = None
    try:
        from device_config import load_device_identity as _heat_identity
        from heating_runtime_00011 import identity_is_00011 as _heat_matches, run_forever as _heat_run
        if _heat_matches(_heat_identity()):
            heating_00011_thread = vytvorit_vlakno(cil=_heat_run, nazev="00011-heating")
            heating_00011_thread.start()
    except Exception as _heat_exc:
        logging.warning("00011 heating loop not started: %s", type(_heat_exc).__name__)

    kontrolovat_sluzby(
        {
            **({"f188-00016-live-readonly": solareast_live_thread} if solareast_live_thread is not None else {}),
            **({"00011-generator-soc": generator_soc_thread} if generator_soc_thread is not None else {}),
            **({"00011-heating": heating_00011_thread} if heating_00011_thread is not None else {}),
            "installer-api": installer_api_thread,
            "host-api": host_api_thread,
            "access-point-manager": access_point_thread,
            "display-server": display_thread,
            "device-config-sync": device_config_thread,
            "heartbeat": heartbeat_thread,
            "command-worker": command_worker_thread,
            "local-battery-runtime": local_battery_thread,
            "usb-inventory": usb_inventory_thread,
            "communication-manager": communication_manager_thread,
            "module-telemetry": module_telemetry_thread,
            "zha-bootstrap": zha_bootstrap_thread,
            "f47-00013-local-mixing": local_mixing_thread,
            "f47-00013-local-pumps-r87": local_pumps_thread,
            **({"f114-00015-heating": local_heating_thread} if local_heating_thread is not None else {}),
            **({"f114-00015-aku-shadow": local_aku_shadow_thread} if local_aku_shadow_thread is not None else {}),
            **({"f171-00019-thermostat": midea_thermostat_thread} if midea_thermostat_thread is not None else {}),
        }
    )


if __name__ == "__main__":
    main()
