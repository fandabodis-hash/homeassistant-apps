"""Replay portal OTA: stale HA latest until Supervisor store/reload."""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "rootfs" / "app" / "agent_updater.py"


def load_updater():
    spec = importlib.util.spec_from_file_location(
        "agent_updater_under_test",
        MODULE_PATH,
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class AgentUpdaterStoreReloadTests(unittest.TestCase):
    def setUp(self):
        self.updater = load_updater()
        self._version = tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            delete=False,
        )
        self._version.write("0.1.229\n")
        self._version.flush()
        self.updater.VERSION_PATH = Path(self._version.name)
        self.updater.UPDATE_ENTITY_WAIT_SECONDS = 3
        self.updater.UPDATE_ENTITY_REFRESH_TIMEOUT_SECONDS = 1

    def tearDown(self):
        Path(self._version.name).unlink(missing_ok=True)

    def _entity(self, *, installed: str, latest: str):
        return {
            "entity_id": "update.tng_iq_fanda_agent",
            "state": "on",
            "attributes": {
                "title": self.updater.AGENT_NAME,
                "installed_version": installed,
                "latest_version": latest,
                "supported_features": 8,
                "in_progress": False,
            },
        }

    def test_validate_reloads_store_then_sees_target(self):
        calls = {"store": 0, "latest": "0.1.229"}

        def supervisor_request(**kwargs):
            self.assertEqual(kwargs["method"], "POST")
            self.assertEqual(kwargs["path"], "/store/reload")
            calls["store"] += 1
            calls["latest"] = "0.1.232"
            return {"result": "ok", "data": {}}

        def home_assistant_request(**kwargs):
            method = kwargs["method"]
            path = kwargs["path"]
            if method == "GET" and path == "/states":
                return [
                    self._entity(
                        installed="0.1.229",
                        latest=calls["latest"],
                    )
                ]
            if method == "POST" and path.endswith("/update_entity"):
                return None
            raise AssertionError(f"unexpected Core call {method} {path}")

        with mock.patch.object(
            self.updater,
            "supervisor_request",
            side_effect=supervisor_request,
        ), mock.patch.object(
            self.updater,
            "home_assistant_request",
            side_effect=home_assistant_request,
        ), mock.patch.object(
            self.updater,
            "_supervisor_token",
            return_value="token",
        ):
            result = self.updater.validate_update_target("0.1.232")

        self.assertEqual(calls["store"], 1)
        self.assertEqual(result["target_version"], "0.1.232")
        self.assertEqual(result["latest_version"], "0.1.232")
        self.assertFalse(result["staged_update"])

    def test_stale_without_reload_times_out_with_hint(self):
        def supervisor_request(**kwargs):
            return {"result": "ok", "data": {}}

        def home_assistant_request(**kwargs):
            method = kwargs["method"]
            path = kwargs["path"]
            if method == "GET" and path == "/states":
                return [
                    self._entity(
                        installed="0.1.229",
                        latest="0.1.229",
                    )
                ]
            if method == "POST" and path.endswith("/update_entity"):
                return None
            raise AssertionError(f"unexpected Core call {method} {path}")

        with mock.patch.object(
            self.updater,
            "supervisor_request",
            side_effect=supervisor_request,
        ), mock.patch.object(
            self.updater,
            "home_assistant_request",
            side_effect=home_assistant_request,
        ), mock.patch.object(
            self.updater,
            "_supervisor_token",
            return_value="token",
        ):
            with self.assertRaises(self.updater.AgentUpdateError) as ctx:
                self.updater.validate_update_target("0.1.232")

        message = str(ctx.exception)
        self.assertIn("nevidi verzi 0.1.232", message)
        self.assertIn("Posledni latest=0.1.229", message)

    def test_intermediate_latest_is_not_installed(self):
        def supervisor_request(**kwargs):
            return {"result": "ok", "data": {}}

        def home_assistant_request(**kwargs):
            method = kwargs["method"]
            path = kwargs["path"]
            if method == "GET" and path == "/states":
                return [
                    self._entity(
                        installed="0.1.229",
                        latest="0.1.230",
                    )
                ]
            if method == "POST" and path.endswith("/update_entity"):
                return None
            raise AssertionError(f"unexpected Core call {method} {path}")

        with mock.patch.object(
            self.updater,
            "supervisor_request",
            side_effect=supervisor_request,
        ), mock.patch.object(
            self.updater,
            "home_assistant_request",
            side_effect=home_assistant_request,
        ), mock.patch.object(
            self.updater,
            "_supervisor_token",
            return_value="token",
        ):
            with self.assertRaises(self.updater.AgentUpdateError) as ctx:
                self.updater.validate_update_target("0.1.232")

        message = str(ctx.exception)
        self.assertIn("nevidi verzi 0.1.232", message)
        self.assertIn("meziverzi", message)


if __name__ == "__main__":
    unittest.main()
