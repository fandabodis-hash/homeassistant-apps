"""0.1.237: Supervisor OTA wait/retry + stale phrasing + addon_store_v1.

Replay 236 -> 237: entity missing / fallback / supervisor stale store.
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "rootfs" / "app"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class SupervisorWait0237(unittest.TestCase):
    def setUp(self):
        self.updater = _load("agent_updater_0237", APP / "agent_updater.py")
        self._version = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", delete=False
        )
        self._version.write("0.1.236\n")
        self._version.flush()
        self.updater.VERSION_PATH = Path(self._version.name)
        self.updater.SUPERVISOR_LATEST_WAIT_SECONDS = 5
        self.updater.SUPERVISOR_RELOAD_RETRY_SECONDS = 2

    def tearDown(self):
        Path(self._version.name).unlink(missing_ok=True)

    def _clock(self):
        state = {"t": 0.0}

        def monotonic():
            return state["t"]

        def sleep(seconds):
            state["t"] += float(seconds)

        return state, monotonic, sleep

    def test_236_to_237_fallback_when_entity_missing_and_store_ready(self):
        def supervisor_request(**kwargs):
            path = kwargs["path"]
            if path == "/store/reload":
                return {"result": "ok", "data": {}}
            if path.endswith("/info"):
                return {
                    "result": "ok",
                    "data": {
                        "version": "0.1.236",
                        "version_latest": "0.1.237",
                    },
                }
            raise AssertionError(path)

        with mock.patch.object(
            self.updater, "supervisor_request", side_effect=supervisor_request
        ), mock.patch.object(
            self.updater, "_get_update_states", return_value=[]
        ), mock.patch.object(
            self.updater, "_supervisor_token", return_value="token"
        ):
            result = self.updater.validate_update_target("0.1.237")

        self.assertEqual(result["update_path"], "supervisor_self")
        self.assertEqual(result["latest_version"], "0.1.237")
        self.assertEqual(result["target_version"], "0.1.237")

    def test_236_to_237_waits_until_supervisor_sees_target(self):
        calls = {"info": 0, "store": 0}
        state, monotonic, sleep = self._clock()

        def supervisor_request(**kwargs):
            path = kwargs["path"]
            if path == "/store/reload":
                calls["store"] += 1
                return {"result": "ok", "data": {}}
            if path.endswith("/info"):
                calls["info"] += 1
                latest = "0.1.236" if calls["info"] < 4 else "0.1.237"
                return {
                    "result": "ok",
                    "data": {
                        "version": "0.1.236",
                        "version_latest": latest,
                    },
                }
            raise AssertionError(path)

        with mock.patch.object(
            self.updater, "supervisor_request", side_effect=supervisor_request
        ), mock.patch.object(
            self.updater, "_get_update_states", return_value=[]
        ), mock.patch.object(
            self.updater, "_supervisor_token", return_value="token"
        ), mock.patch.object(
            self.updater.time, "monotonic", side_effect=monotonic
        ), mock.patch.object(
            self.updater.time, "sleep", side_effect=sleep
        ):
            result = self.updater.validate_update_target("0.1.237")

        self.assertGreaterEqual(calls["info"], 3)
        self.assertGreaterEqual(calls["store"], 2)
        self.assertEqual(result["latest_version"], "0.1.237")
        self.assertEqual(result["update_path"], "supervisor_self")

    def test_supervisor_stale_message_matches_portal_classifier(self):
        state, monotonic, sleep = self._clock()

        def supervisor_request(**kwargs):
            path = kwargs["path"]
            if path == "/store/reload":
                return {"result": "ok", "data": {}}
            if path.endswith("/info"):
                return {
                    "result": "ok",
                    "data": {
                        "version": "0.1.236",
                        "version_latest": "0.1.236",
                    },
                }
            raise AssertionError(path)

        with mock.patch.object(
            self.updater, "supervisor_request", side_effect=supervisor_request
        ), mock.patch.object(
            self.updater, "_get_update_states", return_value=[]
        ), mock.patch.object(
            self.updater, "_supervisor_token", return_value="token"
        ), mock.patch.object(
            self.updater.time, "monotonic", side_effect=monotonic
        ), mock.patch.object(
            self.updater.time, "sleep", side_effect=sleep
        ):
            with self.assertRaises(self.updater.AgentUpdateError) as ctx:
                self.updater.validate_update_target("0.1.237")

        message = str(ctx.exception)
        self.assertIn("nevidi verzi", message)
        self.assertIn("nevidi cilovou verzi", message)
        self.assertIn("0.1.237", message)

    def test_addon_store_v1_snapshot_read_only(self):
        calls = []

        def supervisor_request(**kwargs):
            calls.append(kwargs["path"])
            if kwargs["path"].endswith("/info"):
                return {
                    "result": "ok",
                    "data": {
                        "version": "0.1.236",
                        "version_latest": "0.1.237",
                        "update_available": True,
                        "state": "started",
                    },
                }
            raise AssertionError(kwargs)

        with mock.patch.object(
            self.updater, "supervisor_request", side_effect=supervisor_request
        ), mock.patch.object(
            self.updater, "_supervisor_token", return_value="token"
        ):
            snap = self.updater.snapshot_addon_store()

        self.assertEqual(calls, ["/addons/self/info"])
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["schema"], "addon_store_v1")
        self.assertEqual(snap["addon_version"], "0.1.236")
        self.assertEqual(snap["version_latest"], "0.1.237")


class OtaHardenPreservedOn238(unittest.TestCase):
    """0.1.238 mixer tip must keep 0.1.237 Supervisor wait / stale phrasing."""

    def test_wait_stale_and_store_telemetry_still_present(self):
        src = (APP / "agent_updater.py").read_text(encoding="utf-8")
        self.assertIn("SUPERVISOR_LATEST_WAIT_SECONDS = 180", src)
        self.assertIn("SUPERVISOR_RELOAD_RETRY_SECONDS = 30", src)
        self.assertIn("nevidi cilovou verzi", src)
        self.assertIn("nevidi verzi", src)
        self.assertIn("addon_store_v1", src)
        self.assertNotIn("def agent_update_probe", src)
        hb = (APP / "heartbeat.py").read_text(encoding="utf-8")
        self.assertIn("addon_store_v1", hb)
        self.assertEqual((APP / "VERSION").read_text().strip(), "0.1.245")


if __name__ == "__main__":
    unittest.main()
