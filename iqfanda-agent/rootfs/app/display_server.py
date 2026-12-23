"""LAN display server. Read-only. Separate from installer port 8099."""
from __future__ import annotations

import json
import logging
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import error, request
from urllib.parse import parse_qs, urlsplit

from display_schema import (
    DISPLAY_PORT,
    load_local_house_schema,
    load_pairing,
)


DEVICE_CONFIG_PATH = Path(os.getenv("IQF_DEVICE_CONFIG_PATH", "/config/device.json"))
CLOUD_CONFIG_PATH = Path(os.getenv("IQF_CLOUD_CONFIG_PATH", "/config/cloud-config.json"))
COMMUNICATION_STATE_PATH = Path(os.getenv("IQF_COMMUNICATION_STATE_PATH", "/config/communication.json"))
LISTEN_HOST = os.getenv("IQF_DISPLAY_HOST", "0.0.0.0")
LISTEN_PORT = int(os.getenv("IQF_DISPLAY_PORT", str(DISPLAY_PORT)))

KIOSK_HTML = """<!DOCTYPE html>
<html lang="cs">
<head>
  <meta charset="utf-8">
  <title>TNG IQ FANDA display</title>
  <style>
    body { font-family: sans-serif; margin: 24px; background: #101418; color: #f4f7fb; }
    h1 { font-size: 28px; margin: 0 0 8px; }
    .meta { color: #b7c3d0; margin-bottom: 16px; }
    table { border-collapse: collapse; width: 100%; }
    td, th { border-bottom: 1px solid #2a3542; padding: 6px 8px; text-align: left; }
    .bad { color: #ffb4b4; }
  </style>
</head>
<body>
  <h1>TNG IQ FANDA</h1>
  <div class="meta" id="meta">Načítám párování…</div>
  <table><thead><tr><th>Hodnota</th><th>Stav</th></tr></thead><tbody id="rows"></tbody></table>
  <script>
    const meta = document.getElementById("meta");
    const rows = document.getElementById("rows");
    function render(schema, path) {
      meta.textContent = (schema.house_serial || "") + " · " + path + " · jen čtení";
      rows.innerHTML = "";
      (schema.values || []).forEach(function (item) {
        const tr = document.createElement("tr");
        const unit = item.unit ? (" " + item.unit) : "";
        tr.innerHTML = "<td>" + item.entity_key + "</td><td>" + item.value + unit + "</td>";
        rows.appendChild(tr);
      });
    }
    async function load() {
      const target = await fetch("/display/v1/target").then(function (r) { return r.json(); });
      if (!target.paired) {
        meta.textContent = "Display není spárovaný.";
        return;
      }
      const lanUrl = "http://" + target.house_lan_ip + ":" + target.lan_port + "/display/v1/schema";
      try {
        if (!target.house_lan_ip) throw new Error("no lan ip");
        const lan = await fetch(lanUrl, { headers: { "X-Display-Token": target.lan_token } });
        if (!lan.ok) throw new Error("lan " + lan.status);
        const schema = await lan.json();
        if (schema.house_device_uuid !== target.house_device_uuid) throw new Error("lan identity");
        render(schema, "LAN");
        return;
      } catch (err) {
        const remote = await fetch("/display/v1/internet-schema");
        if (!remote.ok) {
          meta.textContent = "Dům není dostupný ani na LAN, ani přes internet.";
          meta.className = "meta bad";
          return;
        }
        render(await remote.json(), "internet");
      }
    }
    load();
    setInterval(load, 15000);
  </script>
</body>
</html>
"""


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _paths(handler: BaseHTTPRequestHandler) -> tuple[Path, Path, Path]:
    server = handler.server
    return (
        Path(getattr(server, "device_config_path", DEVICE_CONFIG_PATH)),
        Path(getattr(server, "cloud_config_path", CLOUD_CONFIG_PATH)),
        Path(getattr(server, "communication_path", COMMUNICATION_STATE_PATH)),
    )


def current_pairing(cloud_config_path: Path | None = None) -> dict | None:
    return load_pairing(_read_json(cloud_config_path or CLOUD_CONFIG_PATH))


def _token_from(handler: BaseHTTPRequestHandler) -> str:
    header = handler.headers.get("X-Display-Token") or ""
    if header.strip():
        return header.strip()
    query = parse_qs(urlsplit(handler.path).query)
    values = query.get("token") or []
    return values[0].strip() if values else ""


class DisplayHandler(BaseHTTPRequestHandler):
    server_version = "IQFandaDisplay/1"

    def log_message(self, fmt: str, *args) -> None:
        logging.info("display " + fmt, *args)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "X-Display-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send(HTTPStatus.NO_CONTENT, b"", "text/plain")

    def do_POST(self) -> None:  # noqa: N802
        self._json(HTTPStatus.METHOD_NOT_ALLOWED, {"detail": "read-only"})

    def do_PUT(self) -> None:  # noqa: N802
        self.do_POST()

    def do_PATCH(self) -> None:  # noqa: N802
        self.do_POST()

    def do_DELETE(self) -> None:  # noqa: N802
        self.do_POST()

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        device_path, cloud_path, communication_path = _paths(self)
        pairing = current_pairing(cloud_path)
        if path == "/health":
            self._json(HTTPStatus.OK, {"status": "ok", "service": "display", "read_only": True})
            return
        if path == "/":
            if pairing and pairing.get("role") == "display":
                self._send(HTTPStatus.OK, KIOSK_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            self._json(HTTPStatus.NOT_FOUND, {"detail": "display kiosk is only on a paired display unit"})
            return
        if path == "/display/v1/target":
            if not pairing or pairing.get("role") != "display":
                self._json(HTTPStatus.NOT_FOUND, {"paired": False})
                return
            self._json(
                HTTPStatus.OK,
                {
                    "paired": True,
                    "read_only": True,
                    "control_allowed": False,
                    "house_serial": pairing.get("house_serial"),
                    "house_device_uuid": pairing.get("house_device_uuid"),
                    "house_lan_ip": pairing.get("house_lan_ip"),
                    "lan_port": int(pairing.get("lan_port") or DISPLAY_PORT),
                    "lan_token": pairing.get("lan_token"),
                },
            )
            return
        if path == "/display/v1/schema":
            if not pairing or pairing.get("role") != "house":
                self._json(HTTPStatus.NOT_FOUND, {"detail": "not a paired house unit"})
                return
            if _token_from(self) != str(pairing.get("lan_token") or ""):
                self._json(HTTPStatus.UNAUTHORIZED, {"detail": "display token required"})
                return
            try:
                schema = load_local_house_schema(
                    device_path=device_path,
                    cloud_config_path=cloud_path,
                    communication_path=communication_path,
                )
            except PermissionError as exc:
                self._json(HTTPStatus.FORBIDDEN, {"detail": str(exc)})
                return
            except ValueError as exc:
                self._json(HTTPStatus.CONFLICT, {"detail": str(exc)})
                return
            self._json(HTTPStatus.OK, schema)
            return
        if path == "/display/v1/internet-schema":
            if not pairing or pairing.get("role") != "display":
                self._json(HTTPStatus.NOT_FOUND, {"detail": "not a paired display unit"})
                return
            try:
                schema = fetch_internet_schema(device_path, cloud_path)
            except Exception as exc:
                self._json(HTTPStatus.BAD_GATEWAY, {"detail": type(exc).__name__})
                return
            self._json(HTTPStatus.OK, schema)
            return
        self._json(HTTPStatus.NOT_FOUND, {"detail": "not found"})


def fetch_internet_schema(device_path: Path | None = None, cloud_config_path: Path | None = None) -> dict:
    identity = _read_json(device_path or DEVICE_CONFIG_PATH)
    token = str(identity.get("device_token") or "")
    api = str(identity.get("api_base_url") or "https://api.tngiqfanda.cz").rstrip("/")
    if not token:
        raise RuntimeError("missing device token")
    req = request.Request(
        api + "/api/v1/device/display/paired-schema",
        method="GET",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            "User-Agent": "TNG-IQ-FANDA-Agent-Display",
        },
    )
    try:
        with request.urlopen(req, timeout=8) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except error.HTTPError as exc:
        raise RuntimeError("internet schema http " + str(exc.code)) from exc
    if not isinstance(payload, dict) or payload.get("read_only") is not True or payload.get("control_allowed") is not False:
        raise RuntimeError("internet schema is not read-only")
    pairing = current_pairing(cloud_config_path) or {}
    if str(payload.get("house_device_uuid") or "") != str(pairing.get("house_device_uuid") or ""):
        raise RuntimeError("internet schema house mismatch")
    payload["source"] = "internet"
    return payload


def serve_forever(host: str = LISTEN_HOST, port: int = LISTEN_PORT) -> None:
    server = ThreadingHTTPServer((host, port), DisplayHandler)
    logging.info("Display server listening on %s:%s", host, port)
    server.serve_forever()


def main() -> None:
    serve_forever()


def start_in_thread() -> threading.Thread:
    thread = threading.Thread(target=main, name="display-server", daemon=True)
    thread.start()
    return thread
