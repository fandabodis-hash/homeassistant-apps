"""Replay the 00015 OTA failure recorded on command ce777b4f.

00015 stayed on Agent 0.1.242. The Core update entity was not used.
The running agent called Supervisor POST /addons/self/update and Supervisor
returned the recorded HTTP 404 store_app_not_found_error for app self.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "iqfanda-agent" / "rootfs" / "app"
OLD_COMMIT = "173e7e1"
RECORDED_404 = (
    'Home Assistant Supervisor API vratilo HTTP 404: '
    '{"result":"error","message":"App self does not exist in the store",'
    '"error_key":"store_app_not_found_error","extra_fields":{"app":"self"}}'
)


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_01242():
    source = subprocess.check_output(
        ["git", "show", f"{OLD_COMMIT}:iqfanda-agent/rootfs/app/agent_updater.py"],
        cwd=ROOT,
    )
    handle = tempfile.NamedTemporaryFile("wb", suffix=".py", delete=False)
    handle.write(source)
    handle.close()
    return _load("agent_updater_00015_01242", Path(handle.name)), Path(handle.name)


class Recorded00015SelfUpdateReplay(unittest.TestCase):
    def setUp(self):
        self.fixed = _load("agent_updater_00015_fixed", APP / "agent_updater.py")
        self.old, self.old_path = _load_01242()
        self._version = tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False)
        self._version.write("0.1.242\n")
        self._version.flush()
        self.fixed.VERSION_PATH = Path(self._version.name)
        self.old.VERSION_PATH = Path(self._version.name)
        self.fixed.UPDATE_ENTITY_WAIT_SECONDS = 3
        self.fixed.SUPERVISOR_RELOAD_RETRY_SECONDS = 2
        self.old.SUPERVISOR_LATEST_WAIT_SECONDS = 3
        self.posts = []

    def tearDown(self):
        Path(self._version.name).unlink(missing_ok=True)
        self.old_path.unlink(missing_ok=True)

    def _supervisor(self, updater):
        def supervisor_request(**kwargs):
            method = kwargs["method"]
            path = kwargs["path"]
            if method == "POST" and path == "/store/reload":
                return {"result": "ok", "data": {}}
            if method == "GET" and path == "/addons/self/info":
                return {
                    "result": "ok",
                    "data": {
                        "version": "0.1.242",
                        "version_latest": "0.1.261",
                        "slug": "tng_iq_fanda_agent",
                    },
                }
            if method == "POST" and path == "/addons/self/update":
                self.posts.append(path)
                raise updater.AgentUpdateError(RECORDED_404)
            raise AssertionError(f"unexpected Supervisor call {method} {path}")

        return supervisor_request

    def _missing_entity_states(self):
        # Recorded failure did not include HA states. The running 0.1.242
        # agent reaches Supervisor self-update only when this entity is absent.
        return [
            {
                "entity_id": "update.sonoff_zbminir2_firmware",
                "state": "off",
                "attributes": {
                    "title": "SONOFF ZBMINIR2 Firmware",
                    "installed_version": "1.0.0",
                    "latest_version": "1.0.0",
                },
            }
        ]

    def test_01242_replays_recorded_self_update_404(self):
        clock = {"t": 0.0}

        with mock.patch.object(
            self.old, "supervisor_request", side_effect=self._supervisor(self.old)
        ), mock.patch.object(
            self.old, "_get_update_states", side_effect=self._missing_entity_states
        ), mock.patch.object(
            self.old, "_supervisor_token", return_value="token"
        ), mock.patch.object(
            self.old.time, "monotonic", side_effect=lambda: clock["t"]
        ), mock.patch.object(
            self.old.time,
            "sleep",
            side_effect=lambda seconds: clock.__setitem__("t", clock["t"] + float(seconds)),
        ):
            validation = self.old.validate_update_target("0.1.261")
            self.assertEqual(validation["update_path"], "supervisor_self")
            with self.assertRaises(self.old.AgentUpdateError) as ctx:
                self.old.trigger_agent_update(
                    entity_id=None,
                    backup=True,
                    update_path="supervisor_self",
                )

        self.assertEqual(self.posts, ["/addons/self/update"])
        self.assertEqual(str(ctx.exception), RECORDED_404)
        self.assertIn("store_app_not_found_error", str(ctx.exception))
        self.assertIn('"app":"self"', str(ctx.exception))

    def test_fixed_agent_does_not_repeat_recorded_self_update(self):
        clock = {"t": 0.0}

        with mock.patch.object(
            self.fixed, "supervisor_request", side_effect=self._supervisor(self.fixed)
        ), mock.patch.object(
            self.fixed, "_get_update_states", side_effect=self._missing_entity_states
        ), mock.patch.object(
            self.fixed, "_supervisor_token", return_value="token"
        ), mock.patch.object(
            self.fixed.time, "monotonic", side_effect=lambda: clock["t"]
        ), mock.patch.object(
            self.fixed.time,
            "sleep",
            side_effect=lambda seconds: clock.__setitem__("t", clock["t"] + float(seconds)),
        ):
            with self.assertRaises(self.fixed.AgentUpdateError) as ctx:
                self.fixed.validate_update_target("0.1.261")
            with self.assertRaises(self.fixed.AgentUpdateError) as trigger_ctx:
                self.fixed.trigger_agent_update(
                    entity_id=None,
                    backup=True,
                    update_path="supervisor_self",
                )

        self.assertEqual(self.posts, [])
        self.assertIn("nebyla nalezena", str(ctx.exception))
        self.assertIn("Supervisor self-update se nepouzije", str(ctx.exception))
        self.assertNotIn("store_app_not_found_error", str(ctx.exception))
        self.assertIn("update.install", str(trigger_ctx.exception))

    def test_fixed_agent_installs_through_core_update_entity(self):
        core_calls = []

        def home_assistant_request(**kwargs):
            core_calls.append((kwargs["method"], kwargs["path"]))
            if kwargs["method"] == "GET" and kwargs["path"] == "/states":
                return [
                    {
                        "entity_id": "update.tng_iq_fanda_agent",
                        "state": "on",
                        "attributes": {
                            "title": "TNG IQ FANDA Agent",
                            "installed_version": "0.1.242",
                            "latest_version": "0.1.261",
                            "supported_features": 8,
                            "in_progress": False,
                        },
                    }
                ]
            if kwargs["method"] == "POST" and str(kwargs["path"]).endswith("/update_entity"):
                return None
            if kwargs["method"] == "POST" and kwargs["path"] == "/services/update/install":
                self.assertEqual(kwargs["payload"]["entity_id"], "update.tng_iq_fanda_agent")
                self.assertTrue(kwargs["payload"]["backup"])
                return None
            raise AssertionError(kwargs)

        with mock.patch.object(
            self.fixed, "supervisor_request", side_effect=self._supervisor(self.fixed)
        ), mock.patch.object(
            self.fixed, "home_assistant_request", side_effect=home_assistant_request
        ), mock.patch.object(
            self.fixed, "_supervisor_token", return_value="token"
        ):
            validation = self.fixed.validate_update_target("0.1.261")
            self.fixed.trigger_agent_update(
                entity_id=validation["update_entity_id"],
                backup=True,
                update_path=validation["update_path"],
            )

        self.assertEqual(validation["update_path"], "core_update_entity")
        self.assertEqual(self.posts, [])
        self.assertIn(("POST", "/services/update/install"), core_calls)


if __name__ == "__main__":
    unittest.main()
