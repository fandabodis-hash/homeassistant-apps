"""Bezpecna vzdálena aktualizace TNG IQ FANDA Agentu."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import error, request


HOME_ASSISTANT_API_BASE_URL = (
    os.getenv(
        "IQF_HOME_ASSISTANT_API_BASE_URL",
        "http://supervisor/core/api",
    )
    .strip()
    .rstrip("/")
)

SUPERVISOR_API_BASE_URL = (
    os.getenv(
        "IQF_SUPERVISOR_API_BASE_URL",
        "http://supervisor",
    )
    .strip()
    .rstrip("/")
)

VERSION_PATH = Path(
    os.getenv(
        "IQF_VERSION_PATH",
        "/app/VERSION",
    )
)

PENDING_UPDATE_PATH = Path(
    os.getenv(
        "IQF_PENDING_AGENT_UPDATE_PATH",
        "/config/pending_agent_update.json",
    )
)

AGENT_NAME = "TNG IQ FANDA Agent"
# GET /addons/self/info resolves self. POST /addons/self/update does not:
# Supervisor reroutes that legacy path to the store handler, which looks up
# the literal slug and rejects an app updating itself.
ADDON_SUPERVISOR_SLUG = "self"

DEFAULT_TIMEOUT_SECONDS = 30
SUPERVISOR_UPDATE_TIMEOUT_SECONDS = 300

UPDATE_ENTITY_REFRESH_TIMEOUT_SECONDS = 180
UPDATE_ENTITY_WAIT_SECONDS = 180
SUPERVISOR_LATEST_WAIT_SECONDS = 180
SUPERVISOR_RELOAD_RETRY_SECONDS = 30

VERSION_PATTERN = re.compile(
    r"^[0-9]+\.[0-9]+\.[0-9]+$"
)


class AgentUpdateError(RuntimeError):
    """Chyba kontrolovane aktualizace Agentu."""


class AgentUpdateTransportError(
    AgentUpdateError
):
    """
    Transportni chyba, u ktere mohl
    vzdaleny pozadavek stale dobehnout.
    """


def utc_now_iso() -> str:
    return datetime.now(
        timezone.utc
    ).isoformat()


def read_installed_agent_version(
    path: Path | None = None,
) -> str:
    version_path = (
        VERSION_PATH
        if path is None
        else Path(path)
    )

    version = version_path.read_text(
        encoding="utf-8-sig"
    ).strip()

    if not version:
        raise AgentUpdateError(
            "Soubor VERSION je prazdny."
        )

    return version


def _supervisor_token() -> str:
    token = str(
        os.getenv(
            "SUPERVISOR_TOKEN",
            "",
        )
        or ""
    ).strip()

    if not token:
        raise AgentUpdateError(
            "SUPERVISOR_TOKEN neni dostupny."
        )

    return token


def _http_json_request(
    *,
    base_url: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    api_label: str,
) -> Any:
    data = None

    headers = {
        "Authorization": (
            f"Bearer {_supervisor_token()}"
        ),
        "Accept": "application/json",
        "User-Agent": (
            "TNG-IQ-FANDA-"
            "Home-Assistant-Updater"
        ),
    }

    if payload is not None:
        data = json.dumps(
            payload
        ).encode("utf-8")

        headers[
            "Content-Type"
        ] = "application/json"

    http_request = request.Request(
        base_url + path,
        data=data,
        method=method,
        headers=headers,
    )

    try:
        with request.urlopen(
            http_request,
            timeout=timeout,
        ) as response:
            raw = response.read()

    except error.HTTPError as exc:
        body = exc.read().decode(
            "utf-8",
            errors="replace",
        )

        raise AgentUpdateError(
            f"{api_label} "
            f"vratilo HTTP {exc.code}: "
            f"{body}"
        ) from exc

    except (
        error.URLError,
        TimeoutError,
        OSError,
    ) as exc:
        raise AgentUpdateTransportError(
            f"{api_label} "
            f"transport selhal: {exc}"
        ) from exc

    if not raw:
        return None

    try:
        return json.loads(
            raw.decode("utf-8")
        )

    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
    ) as exc:
        raise AgentUpdateError(
            f"{api_label} "
            "vratilo neplatny JSON."
        ) from exc


def home_assistant_request(
    *,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> Any:
    return _http_json_request(
        base_url=HOME_ASSISTANT_API_BASE_URL,
        method=method,
        path=path,
        payload=payload,
        timeout=timeout,
        api_label="Home Assistant Core API",
    )


def supervisor_request(
    *,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> Any:
    return _http_json_request(
        base_url=SUPERVISOR_API_BASE_URL,
        method=method,
        path=path,
        payload=payload,
        timeout=timeout,
        api_label="Home Assistant Supervisor API",
    )


def reload_addon_store() -> str | None:
    """Force Supervisor to re-read git addon repositories.

    Core ``update_entity`` alone often keeps a stale ``latest_version``.
    Without ``POST /store/reload``, portal OTA to a just-published tip
    fails with ``nevidi verzi <target>`` while GitHub already has it.
    Soft-fail: return an error string and let the caller keep waiting.
    """

    try:
        response = supervisor_request(
            method="POST",
            path="/store/reload",
            payload=None,
            timeout=120,
        )
    except AgentUpdateTransportError as exc:
        return str(exc)
    except AgentUpdateError as exc:
        return str(exc)

    if response is None:
        return None

    if (
        isinstance(response, dict)
        and str(response.get("result") or "").lower()
        not in {"", "ok"}
    ):
        return (
            "Supervisor store reload "
            f"vratil: {response!r}"
        )

    return None


def _get_update_states() -> list[dict[str, Any]]:
    states = home_assistant_request(
        method="GET",
        path="/states",
    )

    if not isinstance(
        states,
        list,
    ):
        raise AgentUpdateError(
            "Home Assistant /states "
            "nevratil seznam."
        )

    return [
        state
        for state in states
        if isinstance(
            state,
            dict,
        )
    ]


def _normalize_update_entity(
    state: dict[str, Any],
) -> dict[str, Any] | None:
    entity_id = str(
        state.get("entity_id")
        or ""
    ).strip()

    if not entity_id.startswith(
        "update."
    ):
        return None

    attributes = state.get(
        "attributes"
    )

    if not isinstance(
        attributes,
        dict,
    ):
        return None

    return {
        "entity_id": entity_id,
        "title": str(
            attributes.get("title")
            or ""
        ).strip(),
        "state": state.get(
            "state"
        ),
        "installed_version": str(
            attributes.get(
                "installed_version"
            )
            or ""
        ).strip(),
        "latest_version": str(
            attributes.get(
                "latest_version"
            )
            or ""
        ).strip(),
        "supported_features": (
            attributes.get(
                "supported_features"
            )
        ),
        "in_progress": (
            attributes.get(
                "in_progress"
            )
        ),
    }


def find_agent_update_entity(
    *,
    current_version: str,
) -> dict[str, Any]:
    """Najdi Core update.* entitu Agentu.

    Presny match: title (casefold) + installed_version == current.
    Pri chybe vraci konkrétní důvod (missing / version_drift / title),
    aby Supervisor fallback a portálové hinty nebyly zaměnitelné.
    """
    title_matches: list[dict[str, Any]] = []
    exact: list[dict[str, Any]] = []
    other_titles: list[str] = []

    for state in _get_update_states():
        candidate = _normalize_update_entity(state)
        if candidate is None:
            continue
        title = str(candidate.get("title") or "")
        if title.casefold() != AGENT_NAME.casefold():
            if title:
                other_titles.append(title)
            continue
        title_matches.append(candidate)
        if candidate.get("installed_version") == current_version:
            exact.append(candidate)

    if exact:
        if len(exact) > 1:
            raise AgentUpdateError(
                "Home Assistant obsahuje "
                "vice odpovidajicich update entit."
            )
        return exact[0]

    if title_matches:
        found = sorted(
            {
                str(item.get("installed_version") or "").strip()
                for item in title_matches
                if str(item.get("installed_version") or "").strip()
            }
        )
        raise AgentUpdateError(
            "Home Assistant update entita "
            "TNG IQ FANDA Agentu "
            "nebyla nalezena "
            f"(version_drift: HA installed="
            f"{','.join(found) or '—'}; "
            f"Agent VERSION={current_version})."
        )

    hint = ""
    if other_titles:
        sample = ", ".join(sorted(set(other_titles))[:5])
        hint = f" Jine update title ve states: {sample}."
    raise AgentUpdateError(
        "Home Assistant update entita "
        "TNG IQ FANDA Agentu "
        "nebyla nalezena."
        + hint
    )


def refresh_update_entity_metadata(
    *,
    entity_id: str,
) -> str | None:
    """
    Vynuti refresh pres Home Assistant Core.

    Transportni timeout neznamena,
    ze refresh nebyl prijat. V takovem
    pripade pokracujeme pollingem stavu.
    """

    try:
        home_assistant_request(
            method="POST",
            path=(
                "/services/"
                "homeassistant/"
                "update_entity"
            ),
            payload={
                "entity_id": (
                    entity_id
                )
            },
            timeout=(
                UPDATE_ENTITY_REFRESH_TIMEOUT_SECONDS
            ),
        )

    except AgentUpdateTransportError as exc:
        return str(exc)

    return None


# PHASE28_R145_FIX2_UNIVERSAL_STAGED_AGENT_UPDATE_HELPERS_START
def _phase28_r145_semver_tuple(value):
    normalized = str(value or "").strip()
    parts = normalized.split(".")

    if (
        len(parts) != 3
        or any(not part.isdigit() for part in parts)
    ):
        return None

    return (
        int(parts[0]),
        int(parts[1]),
        int(parts[2]),
    )


def _phase28_r145_is_forward_intermediate_latest(
    *,
    current_version,
    latest_version,
    target_version,
):
    current = _phase28_r145_semver_tuple(current_version)
    latest = _phase28_r145_semver_tuple(latest_version)
    target = _phase28_r145_semver_tuple(target_version)

    if current is None or latest is None or target is None:
        return False

    return current < latest < target
# PHASE28_R145_FIX2_UNIVERSAL_STAGED_AGENT_UPDATE_HELPERS_END


def wait_for_update_entity(
    *,
    entity_id: str,
    current_version: str,
    target_version: str,
    refresh_error: str | None = None,
) -> dict[str, Any]:
    deadline = (
        time.monotonic()
        + UPDATE_ENTITY_WAIT_SECONDS
    )

    last_latest = ""

    while True:
        matching = []

        for state in _get_update_states():
            candidate = (
                _normalize_update_entity(
                    state
                )
            )

            if candidate is None:
                continue

            if (
                candidate["entity_id"]
                != entity_id
            ):
                continue

            matching.append(
                candidate
            )

        if len(matching) != 1:
            raise AgentUpdateError(
                "Update entita zmenila "
                "nebo ztratila identitu."
            )

        candidate = matching[0]

        if (
            candidate["title"]
            != AGENT_NAME
        ):
            raise AgentUpdateError(
                "Update entita jiz nepatri "
                "TNG IQ FANDA Agentu."
            )

        installed = str(
            candidate[
                "installed_version"
            ]
        )

        latest = str(
            candidate[
                "latest_version"
            ]
        )

        last_latest = latest

        if installed != current_version:
            raise AgentUpdateError(
                "Nainstalovana verze se "
                "behem validace zmenila. "
                f"expected={current_version} "
                f"actual={installed}"
            )

        if latest == target_version:
            candidate["requested_target_version"] = target_version
            candidate["target_version"] = target_version
            candidate["effective_target_version"] = target_version
            candidate["final_target_version"] = target_version
            candidate["staged_update"] = False
            candidate["staged_reason"] = None
            return candidate

        #
        # current == latest znamena,
        # ze Core jeste stale vidi
        # predchozi metadata — cekame dal
        # po store/reload.
        #
        # Meziverze (current < latest < target)
        # NEinstalujeme: pending marker by
        # cekal na final target a po 15 min
        # timeoutnul i kdyz mezikrok uspel.
        #

        if (
            latest
            and latest
            not in {
                current_version,
                target_version,
            }
            and not _phase28_r145_is_forward_intermediate_latest(
                current_version=current_version,
                latest_version=latest,
                target_version=target_version,
            )
        ):
            raise AgentUpdateError(
                "Cilova verze jiz neni "
                "posledni verzi dostupnou "
                "v Home Assistantu. "
                f"target={target_version} "
                f"latest={latest}"
            )

        if time.monotonic() >= deadline:
            detail = (
                f" Posledni latest={last_latest}."
            )

            if refresh_error:
                detail += (
                    " Refresh/store: "
                    + refresh_error
                )

            if _phase28_r145_is_forward_intermediate_latest(
                current_version=current_version,
                latest_version=last_latest,
                target_version=target_version,
            ):
                detail += (
                    " HA stale hlasi meziverzi; "
                    "po store/reload opakujte az "
                    f"uvidi {target_version}."
                )

            raise AgentUpdateError(
                "Home Assistant update entita "
                "v casovem limitu nevidi "
                f"verzi {target_version}."
                + detail
            )

        time.sleep(1)


def validate_update_target(
    target_version: str,
) -> dict[str, Any]:
    target = str(
        target_version
        or ""
    ).strip()

    if not VERSION_PATTERN.fullmatch(
        target
    ):
        raise AgentUpdateError(
            "Cilova verze nema "
            "povoleny format X.Y.Z."
        )

    current = (
        read_installed_agent_version()
    )

    if current == target:
        return {
            "current_version": current,
            "latest_version": current,
            "target_version": target,
            "already_current": True,
            "update_entity_id": None,
            "supported_features": None,
            "metadata_refresh_error": None,
        }

    #
    # Nejdrive Supervisor store/reload
    # (git pull addon repo). Instalace jde
    # jen pres Core update.* entitu.
    # Supervisor POST /addons/self/update
    # addon zevnitr aktualizovat nesmi.
    #
    store_reload_error = reload_addon_store()

    try:
        entity = find_agent_update_entity(
            current_version=current
        )
    except AgentUpdateError as exc:
        message = str(exc)
        if "nebyla nalezena" not in message:
            raise
        entity = wait_for_agent_update_entity(
            current_version=current,
            entity_error=message,
            store_reload_error=store_reload_error,
        )

    entity_id = str(
        entity["entity_id"]
    )

    refresh_error = (
        refresh_update_entity_metadata(
            entity_id=entity_id
        )
    )

    combined_refresh_error = None
    notes = [
        note
        for note in (
            store_reload_error,
            refresh_error,
        )
        if note
    ]
    if notes:
        combined_refresh_error = " | ".join(notes)

    entity = wait_for_update_entity(
        entity_id=entity_id,
        current_version=current,
        target_version=target,
        refresh_error=combined_refresh_error,
    )

    supported_features = (
        entity.get(
            "supported_features"
        )
    )

    try:
        supported_features_int = int(
            supported_features
        )

    except (
        TypeError,
        ValueError,
    ) as exc:
        raise AgentUpdateError(
            "Update entita nema platne "
            "supported_features."
        ) from exc

    #
    # BACKUP feature = 8.
    #
    if (
        supported_features_int & 8
    ) != 8:
        raise AgentUpdateError(
            "Update entita nepodporuje "
            "zalohu pred aktualizaci."
        )

    in_progress = entity.get(
        "in_progress"
    )

    if in_progress not in (
        False,
        None,
    ):
        raise AgentUpdateError(
            "Update entita jiz hlasi "
            "probihajici aktualizaci."
        )

    return {
        "current_version": current,
        "latest_version": str(
            entity[
                "latest_version"
            ]
        ),
        "target_version": str(
            entity.get(
                "target_version"
            )
            or target
        ),
        "requested_target_version": str(
            entity.get(
                "requested_target_version"
            )
            or target
        ),
        "effective_target_version": str(
            entity.get(
                "effective_target_version"
            )
            or entity.get(
                "target_version"
            )
            or target
        ),
        "final_target_version": str(
            entity.get(
                "final_target_version"
            )
            or target
        ),
        "staged_update": bool(
            entity.get(
                "staged_update"
            )
        ),
        "staged_reason": entity.get(
            "staged_reason"
        ),
        "already_current": False,
        "update_entity_id": (
            entity_id
        ),
        "update_path": "core_update_entity",
        "supported_features": (
            supported_features_int
        ),
        "metadata_refresh_error": (
            refresh_error
        ),
    }


def _supervisor_self_info() -> dict[str, Any]:
    info = supervisor_request(
        method="GET",
        path=f"/addons/{ADDON_SUPERVISOR_SLUG}/info",
        payload=None,
        timeout=60,
    )
    data = info.get("data") if isinstance(info, dict) else None
    if not isinstance(data, dict):
        raise AgentUpdateError(
            "Supervisor /addons/self/info "
            "nevratil data (update bez entity)."
        )
    return data


def snapshot_addon_store() -> dict[str, Any]:
    """Heartbeat telemetry. Never reloads store or installs."""
    stamp = utc_now_iso()
    try:
        data = _supervisor_self_info()
    except Exception as exc:
        return {
            "schema": "addon_store_v1",
            "ok": False,
            "error": str(exc)[:220],
            "fetched_at": stamp,
        }
    installed = str(
        data.get("version") or data.get("installed") or ""
    ).strip()
    latest = str(
        data.get("version_latest") or data.get("latest_version") or ""
    ).strip()
    return {
        "schema": "addon_store_v1",
        "ok": True,
        "addon_version": installed or None,
        "version_latest": latest or None,
        "update_available": bool(data.get("update_available")),
        "state": str(data.get("state") or "") or None,
        "fetched_at": stamp,
        "error": None,
    }


def wait_for_agent_update_entity(
    *,
    current_version: str,
    entity_error: str,
    store_reload_error: str | None = None,
) -> dict[str, Any]:
    """Wait until the Core update entity exists.

    A missing entity used to fall through to Supervisor
    POST /addons/self/update. That call cannot install this addon:
    the store handler does not resolve slug self, and an app cannot
    update itself. Keep looking for the Core entity after store reload.
    """
    deadline = time.monotonic() + UPDATE_ENTITY_WAIT_SECONDS
    next_reload_at = time.monotonic() + SUPERVISOR_RELOAD_RETRY_SECONDS
    last_error = entity_error
    last_reload_error = store_reload_error

    while True:
        try:
            return find_agent_update_entity(
                current_version=current_version
            )
        except AgentUpdateError as exc:
            message = str(exc)
            if "nebyla nalezena" not in message:
                raise
            last_error = message

        now = time.monotonic()
        if now >= deadline:
            detail = ""
            if last_reload_error:
                detail = " store/reload=" + last_reload_error
            raise AgentUpdateError(
                last_error
                + " Supervisor self-update se nepouzije: "
                "addon nesmi aktualizovat sam sebe. "
                "Instalace ceka na Core update entitu."
                + detail
            )

        if now >= next_reload_at:
            last_reload_error = reload_addon_store() or last_reload_error
            next_reload_at = now + SUPERVISOR_RELOAD_RETRY_SECONDS

        time.sleep(1)


def validate_supervisor_self_update(
    *,
    current_version: str,
    target_version: str,
    store_reload_error: str | None = None,
    entity_error: str | None = None,
) -> dict[str, Any]:
    """Fallback when Core update.* entity is missing (00013).

    After the initial store/reload, wait until Supervisor version_latest
    equals the portal target (same budget as Core entity wait). Extra
    store/reload at most once per SUPERVISOR_RELOAD_RETRY_SECONDS.
    Does not install — only validates.
    """
    deadline = time.monotonic() + SUPERVISOR_LATEST_WAIT_SECONDS
    next_reload_at = time.monotonic() + SUPERVISOR_RELOAD_RETRY_SECONDS
    last_latest = ""
    last_reload_error = store_reload_error
    reload_attempts = 1 if store_reload_error is None else 0

    while True:
        data = _supervisor_self_info()
        installed = str(
            data.get("version")
            or data.get("installed")
            or current_version
            or ""
        ).strip()
        latest = str(
            data.get("version_latest")
            or data.get("latest_version")
            or ""
        ).strip()
        last_latest = latest
        if installed and installed != current_version:
            current_version = installed
        if current_version == target_version:
            return {
                "current_version": current_version,
                "latest_version": current_version,
                "target_version": target_version,
                "already_current": True,
                "update_entity_id": None,
                "update_path": "supervisor_self",
                "supported_features": None,
                "metadata_refresh_error": last_reload_error,
                "entity_lookup_error": entity_error,
            }
        if latest == target_version:
            return {
                "current_version": current_version,
                "latest_version": latest,
                "target_version": target_version,
                "requested_target_version": target_version,
                "effective_target_version": target_version,
                "final_target_version": target_version,
                "staged_update": False,
                "staged_reason": None,
                "already_current": False,
                "update_entity_id": None,
                "update_path": "supervisor_self",
                "supported_features": None,
                "metadata_refresh_error": last_reload_error,
                "entity_lookup_error": entity_error,
            }

        now = time.monotonic()
        if now >= deadline:
            detail = (
                f" Posledni latest={last_latest or '—'}."
                f" store/reload={last_reload_error or 'ok'}"
                f" reload_attempts={reload_attempts}."
            )
            raise AgentUpdateError(
                "Supervisor nevidi verzi "
                f"{target_version} pro addon self "
                "(update entita chybi; nevidi cilovou verzi)."
                + detail
            )

        if now >= next_reload_at:
            last_reload_error = reload_addon_store() or last_reload_error
            reload_attempts += 1
            next_reload_at = now + SUPERVISOR_RELOAD_RETRY_SECONDS

        time.sleep(1)


def trigger_agent_update_via_supervisor(
    *,
    backup: bool,
) -> Any:
    """Refuse Supervisor self-update.

    POST /addons/self/update is rerouted to the store handler. That
    handler looks up slug self and returns HTTP 404
    store_app_not_found_error. The real slug is refused too, because
    an app cannot update itself. Core update.install is the install path.
    """
    if backup is not True:
        raise AgentUpdateError(
            "Vzdaleny Agent update "
            "vyzaduje backup=true."
        )
    raise AgentUpdateError(
        "Supervisor POST /addons/self/update "
        "se nepouziva. Addon nesmi aktualizovat "
        "sam sebe. Instalace jde jen pres "
        "Home Assistant Core update.install."
    )


def trigger_agent_update(
    *,
    entity_id: str | None,
    backup: bool,
    update_path: str = "core_update_entity",
) -> Any:
    if backup is not True:
        raise AgentUpdateError(
            "Vzdaleny Agent update "
            "vyzaduje backup=true."
        )

    if update_path == "supervisor_self" or not entity_id:
        return trigger_agent_update_via_supervisor(
            backup=True,
        )

    normalized_entity_id = str(
        entity_id
        or ""
    ).strip()

    if not normalized_entity_id.startswith(
        "update."
    ):
        raise AgentUpdateError(
            "Neplatne update entity_id."
        )

    return home_assistant_request(
        method="POST",
        path="/services/update/install",
        payload={
            "entity_id": (
                normalized_entity_id
            ),
            "backup": True,
        },
        #
        # Core muze cekat na Supervisor,
        # ale stary Agent muze byt mezitim
        # sam zastaven.
        #
        timeout=120,
    )


def load_pending_agent_update(
    path: Path | None = None,
) -> dict[str, Any] | None:
    target_path = (
        PENDING_UPDATE_PATH
        if path is None
        else Path(path)
    )

    if not target_path.exists():
        return None

    with target_path.open(
        "r",
        encoding="utf-8-sig",
    ) as file:
        payload = json.load(
            file
        )

    if not isinstance(
        payload,
        dict,
    ):
        raise AgentUpdateError(
            "Pending update marker "
            "ma neplatny format."
        )

    return payload


def save_pending_agent_update(
    payload: dict[str, Any],
    path: Path | None = None,
) -> None:
    target_path = (
        PENDING_UPDATE_PATH
        if path is None
        else Path(path)
    )

    target_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    descriptor, temp_name = (
        tempfile.mkstemp(
            prefix=(
                "pending-agent-update-"
            ),
            suffix=".tmp",
            dir=target_path.parent,
        )
    )

    temp_path = Path(
        temp_name
    )

    try:
        with os.fdopen(
            descriptor,
            "w",
            encoding="utf-8",
        ) as file:
            json.dump(
                payload,
                file,
                ensure_ascii=False,
                indent=2,
            )

            file.write("\n")
            file.flush()
            os.fsync(
                file.fileno()
            )

        temp_path.replace(
            target_path
        )

    except Exception:
        temp_path.unlink(
            missing_ok=True
        )
        raise


def update_pending_agent_update(
    changes: dict[str, Any],
    path: Path | None = None,
) -> None:
    marker = load_pending_agent_update(
        path=path
    )

    if marker is None:
        raise AgentUpdateError(
            "Pending update marker neexistuje."
        )

    marker.update(
        changes
    )

    save_pending_agent_update(
        marker,
        path=path,
    )


def clear_pending_agent_update(
    path: Path | None = None,
) -> None:
    target_path = (
        PENDING_UPDATE_PATH
        if path is None
        else Path(path)
    )

    target_path.unlink(
        missing_ok=True
    )


def pending_update_age_seconds(
    marker: dict[str, Any],
) -> float | None:
    raw = str(
        marker.get(
            "requested_at"
        )
        or ""
    ).strip()

    if not raw:
        return None

    try:
        requested_at = (
            datetime.fromisoformat(
                raw
            )
        )

    except ValueError:
        return None

    if (
        requested_at.tzinfo is None
        or requested_at.utcoffset()
        is None
    ):
        return None

    return max(
        0.0,
        (
            datetime.now(
                timezone.utc
            )
            - requested_at.astimezone(
                timezone.utc
            )
        ).total_seconds(),
    )
