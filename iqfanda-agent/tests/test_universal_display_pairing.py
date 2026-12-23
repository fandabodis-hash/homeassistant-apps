"""Replay 00011 house values through LAN display, then internet fallback."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import error, request

APP = Path(__file__).resolve().parents[1] / "rootfs" / "app"
import sys

sys.path.insert(0, str(APP))

import display_schema
import display_server


FIXTURE = Path(__file__).resolve().parent / "fixtures" / "00011-display-replay-20261222.json"

HOUSE_UUID = "1a882c71-aaf3-4f50-95fc-22cb6962af88"
DISPLAY_UUID = "d31f1b38-251b-4763-bb12-00e6683be735"
OTHER_HOUSE = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
OTHER_DISPLAY = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"


def _pairing(role, house_uuid, house_serial, display_uuid, display_serial, token="lan-token"):
    return {
        "role": role,
        "house_device_uuid": house_uuid,
        "house_serial": house_serial,
        "display_device_uuid": display_uuid,
        "display_serial": display_serial,
        "lan_token": token,
        "lan_port": 8100,
        "read_only": True,
        "control_allowed": False,
    }


class FakeInternet(BaseHTTPRequestHandler):
    payload = {}

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        body = json.dumps(self.payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.send_response(405)
        self.end_headers()


class DisplayReplay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.house_root = self.root / "house"
        self.display_root = self.root / "display"
        self.house_root.mkdir()
        self.display_root.mkdir()
        self.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.house_port = 18100
        self.display_port = 18101
        self.internet_port = 18102
        os.environ["IQF_DEVICE_CONFIG_PATH"] = str(self.root / "device.json")
        os.environ["IQF_CLOUD_CONFIG_PATH"] = str(self.root / "cloud-config.json")
        os.environ["IQF_COMMUNICATION_STATE_PATH"] = str(self.root / "communication.json")
        display_server.DEVICE_CONFIG_PATH = Path(os.environ["IQF_DEVICE_CONFIG_PATH"])
        display_server.CLOUD_CONFIG_PATH = Path(os.environ["IQF_CLOUD_CONFIG_PATH"])
        display_server.COMMUNICATION_STATE_PATH = Path(os.environ["IQF_COMMUNICATION_STATE_PATH"])

    def tearDown(self):
        self.tmp.cleanup()

    def _write_house(self):
        (self.house_root / "device.json").write_text(
            json.dumps(
                {
                    "device_uuid": HOUSE_UUID,
                    "device_serial_number": "F800711-TNG-00011",
                    "device_name": "TNG IQ FANDA",
                    "software_version": "0.1.198",
                    "device_token": "house-token",
                    "api_base_url": "http://127.0.0.1:%s" % self.internet_port,
                }
            ),
            encoding="utf-8",
        )
        (self.house_root / "cloud-config.json").write_text(
            json.dumps(
                {
                    "device_uuid": HOUSE_UUID,
                    "site_id": "1ebc9f57-15e3-42e6-a418-cfdf6fd598e2",
                    "active_modules": self.fixture["module_keys"],
                    "module_runtime_configurations": [
                        {
                            "module_key": key,
                            "module_type": key,
                            "name": key,
                            "status": "verified",
                            "manufacturer": "deye" if key == "photovoltaic" else None,
                            "model": "3xDEYE LV off grid" if key == "photovoltaic" else None,
                            "configuration": {"grid_connected": False} if key == "building" else {},
                        }
                        for key in self.fixture["module_keys"]
                    ],
                    "settings": {
                        "display_pairing_v1": _pairing(
                            "house",
                            HOUSE_UUID,
                            "F800711-TNG-00011",
                            DISPLAY_UUID,
                            "F800711-TNG-00021",
                        )
                    },
                }
            ),
            encoding="utf-8",
        )
        (self.house_root / "communication.json").write_text(
            json.dumps({"entities": self.fixture["entities"]}),
            encoding="utf-8",
        )

    def _start(self, port, root):
        server = display_server.ThreadingHTTPServer(("127.0.0.1", port), display_server.DisplayHandler)
        server.device_config_path = root / "device.json"
        server.cloud_config_path = root / "cloud-config.json"
        server.communication_path = root / "communication.json"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        time.sleep(0.05)
        return server

    def _get(self, url, token=None):
        headers = {}
        if token:
            headers["X-Display-Token"] = token
        req = request.Request(url, headers=headers)
        with request.urlopen(req, timeout=3) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_replay_lan_then_internet_and_reject_control(self):
        self._write_house()
        house = self._start(self.house_port, self.house_root)
        house_stopped = False
        try:
            status, schema = self._get(
                "http://127.0.0.1:%s/display/v1/schema" % self.house_port,
                token="lan-token",
            )
            self.assertEqual(status, 200)
            self.assertTrue(schema["read_only"])
            self.assertFalse(schema["control_allowed"])
            self.assertEqual(schema["house_serial"], "F800711-TNG-00011")
            self.assertEqual(schema["source"], "lan")
            values = {item["entity_key"]: item["value"] for item in schema["values"]}
            self.assertEqual(values["baterie.soc"], 37.0)
            self.assertEqual(values["spotreba.vykon_celkem"], 224)
            self.assertEqual(values["budova.vnitrni_teplota"], 22.4)
            self.assertIn("photovoltaic", schema["module_keys"])
            self.assertIn("heat_pump", schema["module_keys"])
            portal = schema["portal"]
            self.assertTrue(portal["read_only"])
            self.assertFalse(portal["control_allowed"])
            self.assertEqual(portal["overview"]["serial_number"], "F800711-TNG-00011")
            self.assertEqual(portal["overview"]["site_id"], "1ebc9f57-15e3-42e6-a418-cfdf6fd598e2")
            portal_values = {item["entity_key"]: item["value"] for item in portal["values"]}
            self.assertEqual(portal_values["baterie.soc"], 37.0)
            self.assertEqual(portal_values["spotreba.vykon_celkem"], 224)
            self.assertEqual(portal_values["budova.vnitrni_teplota"], 22.4)

            post = request.Request(
                "http://127.0.0.1:%s/display/v1/schema" % self.house_port,
                data=b"{}",
                method="POST",
            )
            with self.assertRaises(error.HTTPError) as raised:
                request.urlopen(post, timeout=3)
            self.assertEqual(raised.exception.code, 405)

            with self.assertRaises(error.HTTPError) as denied:
                self._get("http://127.0.0.1:%s/display/v1/schema" % self.house_port, token="wrong")
            self.assertEqual(denied.exception.code, 401)
        finally:
            if not house_stopped:
                house.shutdown()
                house.server_close()

        internet_payload = {
            "read_only": True,
            "control_allowed": False,
            "source": "internet",
            "house_serial": "F800711-TNG-00011",
            "house_device_uuid": HOUSE_UUID,
            "values": self.fixture["entities"],
            "module_keys": self.fixture["module_keys"],
        }
        FakeInternet.payload = internet_payload
        internet = ThreadingHTTPServer(("127.0.0.1", self.internet_port), FakeInternet)
        threading.Thread(target=internet.serve_forever, daemon=True).start()
        (self.display_root / "device.json").write_text(
            json.dumps(
                {
                    "device_uuid": DISPLAY_UUID,
                    "device_serial_number": "F800711-TNG-00021",
                    "device_token": "display-token",
                    "api_base_url": "http://127.0.0.1:%s" % self.internet_port,
                }
            ),
            encoding="utf-8",
        )
        pairing = _pairing("display", HOUSE_UUID, "F800711-TNG-00011", DISPLAY_UUID, "F800711-TNG-00021")
        pairing["house_lan_ip"] = "127.0.0.1"
        pairing["lan_port"] = self.house_port
        (self.display_root / "cloud-config.json").write_text(
            json.dumps({"settings": {"display_pairing_v1": pairing}}),
            encoding="utf-8",
        )
        house = self._start(self.house_port, self.house_root)
        display = self._start(self.display_port, self.display_root)
        try:
            status, target = self._get("http://127.0.0.1:%s/display/v1/target" % self.display_port)
            self.assertEqual(status, 200)
            self.assertEqual(target["house_serial"], "F800711-TNG-00011")
            lan_status, lan_schema = self._get(
                "http://%s:%s/display/v1/schema" % (target["house_lan_ip"], target["lan_port"]),
                token=target["lan_token"],
            )
            self.assertEqual(lan_status, 200)
            self.assertEqual(lan_schema["source"], "lan")
            self.assertEqual(
                {item["entity_key"]: item["value"] for item in lan_schema["values"]}["baterie.soc"],
                37.0,
            )
            house.shutdown()
            house.server_close()
            house = None
            house_stopped = True
            with self.assertRaises(error.URLError):
                self._get(
                    "http://%s:%s/display/v1/schema" % (target["house_lan_ip"], target["lan_port"]),
                    token=target["lan_token"],
                )
            status, schema = self._get("http://127.0.0.1:%s/display/v1/internet-schema" % self.display_port)
            self.assertEqual(status, 200)
            self.assertEqual(schema["source"], "internet")
            values = {item["entity_key"]: item["value"] for item in schema["values"]}
            self.assertEqual(values["baterie.soc"], 37.0)
            self.assertEqual(values["stridac.vykon_celkem"], 224)
            status, portal = self._get("http://127.0.0.1:%s/display/v1/internet-portal" % self.display_port)
            self.assertEqual(status, 200)
            self.assertEqual(portal["source"], "internet")
            self.assertTrue(portal["read_only"])
            self.assertFalse(portal["control_allowed"])
            portal_values = {item["entity_key"]: item["value"] for item in portal["values"]}
            self.assertEqual(portal_values["baterie.soc"], 37.0)
            self.assertEqual(portal_values["spotreba.vykon_celkem"], 224)
            self.assertEqual(portal_values["budova.vnitrni_teplota"], 22.4)
            self.assertIn("overview", portal)
        finally:
            if house is not None:
                house.shutdown()
                house.server_close()
            display.shutdown()
            display.server_close()
            internet.shutdown()
            internet.server_close()

    def test_pairing_is_not_limited_to_00011_and_00021(self):
        pairing = display_schema.load_pairing(
            {
                "settings": {
                    "display_pairing_v1": _pairing(
                        "house",
                        OTHER_HOUSE,
                        "F800711-TNG-00030",
                        OTHER_DISPLAY,
                        "F800711-TNG-00031",
                    )
                }
            }
        )
        self.assertEqual(pairing["house_serial"], "F800711-TNG-00030")
        self.assertEqual(pairing["display_serial"], "F800711-TNG-00031")

    def test_kiosk_is_portal_schema_not_value_table(self):
        pairing = _pairing("display", HOUSE_UUID, "F800711-TNG-00011", DISPLAY_UUID, "F800711-TNG-00021")
        (self.display_root / "cloud-config.json").write_text(
            json.dumps({"settings": {"display_pairing_v1": pairing}}),
            encoding="utf-8",
        )
        (self.display_root / "device.json").write_text(json.dumps({"device_uuid": DISPLAY_UUID}), encoding="utf-8")
        server = self._start(self.display_port, self.display_root)
        try:
            req = request.Request("http://127.0.0.1:%s/" % self.display_port)
            with request.urlopen(req, timeout=3) as response:
                html = response.read().decode("utf-8")
            self.assertIn("data-display-kiosk=\"portal-schema\"", html)
            self.assertIn("pvGenerationPower", html)
            self.assertIn("^pv([1-9][0-9]*)\\.vykon$", html)
            self.assertIn("cil|target|consumer|spotrebic", html)
            self.assertIn("pv_surplus_control.energy_today", html)
            self.assertNotIn("stridac.vykon_celkem", html)
            self.assertIn("Fotovoltaika", html)
            self.assertIn("Dnešní výroba", html)
            self.assertIn("Baterie", html)
            self.assertIn("SOH", html)
            self.assertIn("Chytré řízení", html)
            self.assertIn("VYTÁPĚNÍ", html)
            self.assertIn("Tepelné čerpadlo", html)
            self.assertIn("Kogenerační jednotka", html)
            self.assertIn("Schéma", html)
            self.assertIn("Chytré funkce", html)
            self.assertIn("iqfanda-house-universal.png", html)
            self.assertIn("disabled", html)
            self.assertIn("/display/v1/portal-session", html)
            self.assertIn("iqf_display_session", html)
            self.assertNotIn("<table>", html)
            self.assertNotIn("password", html.lower())
            asset = request.Request("http://127.0.0.1:%s/display/assets/iqfanda-house-universal.png" % self.display_port)
            with request.urlopen(asset, timeout=3) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get_content_type(), "image/png")
                self.assertGreater(len(response.read()), 1000)
            post = request.Request("http://127.0.0.1:%s/" % self.display_port, data=b"{}", method="POST")
            with self.assertRaises(error.HTTPError) as raised:
                request.urlopen(post, timeout=3)
            self.assertEqual(raised.exception.code, 405)
            portal_req = request.Request("http://127.0.0.1:%s/portal" % self.display_port)
            with request.urlopen(portal_req, timeout=3) as response:
                self.assertEqual(response.status, 200)
        finally:
            server.shutdown()
            server.server_close()

    def test_display_session_uses_house_portal_control(self):
        class FakeSession(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                if self.path != "/api/v1/device/display/session":
                    self.send_response(404)
                    self.end_headers()
                    return
                body = json.dumps(
                    {
                        "access_token": "house-client-token",
                        "control_allowed": True,
                        "role": "client",
                        "house_serial": "F800711-TNG-00011",
                        "house_device_uuid": HOUSE_UUID,
                        "portal_url": "https://tngiqfanda.cz/portal",
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        internet = ThreadingHTTPServer(("127.0.0.1", self.internet_port), FakeSession)
        threading.Thread(target=internet.serve_forever, daemon=True).start()
        (self.display_root / "device.json").write_text(
            json.dumps(
                {
                    "device_uuid": DISPLAY_UUID,
                    "device_serial_number": "F800711-TNG-00021",
                    "device_token": "display-token",
                    "api_base_url": "http://127.0.0.1:%s" % self.internet_port,
                }
            ),
            encoding="utf-8",
        )
        pairing = _pairing("display", HOUSE_UUID, "F800711-TNG-00011", DISPLAY_UUID, "F800711-TNG-00021")
        (self.display_root / "cloud-config.json").write_text(
            json.dumps({"settings": {"display_pairing_v1": pairing}}),
            encoding="utf-8",
        )
        display = self._start(self.display_port, self.display_root)
        try:
            status, session = self._get("http://127.0.0.1:%s/display/v1/portal-session" % self.display_port)
            self.assertEqual(status, 200)
            self.assertTrue(session["control_allowed"])
            self.assertEqual(session["house_serial"], "F800711-TNG-00011")
            self.assertEqual(session["access_token"], "house-client-token")
            self.assertEqual(session["portal_url"], "https://tngiqfanda.cz/portal")
        finally:
            display.shutdown()
            display.server_close()
            internet.shutdown()
            internet.server_close()

    def test_unpaired_unit_does_not_publish_schema(self):
        (self.house_root / "cloud-config.json").write_text(json.dumps({"settings": {}}), encoding="utf-8")
        (self.house_root / "device.json").write_text(json.dumps({"device_uuid": HOUSE_UUID}), encoding="utf-8")
        server = self._start(self.house_port, self.house_root)
        try:
            with self.assertRaises(error.HTTPError) as raised:
                self._get("http://127.0.0.1:%s/display/v1/schema" % self.house_port, token="lan-token")
            self.assertEqual(raised.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
