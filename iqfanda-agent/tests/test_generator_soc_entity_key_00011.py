"""00011 SOC reader must accept the real Pylontech entity_key shape."""
from __future__ import annotations

import sys
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parents[1] / "rootfs" / "app"
sys.path.insert(0, str(APP))

import generator_soc_runtime_00011 as soc  # noqa: E402

PYLONTECH = APP / "communication" / "pylontech_us5000.py"


def real_pylontech_soc_entity(value, quality):
    """Same fields communication.pylontech_us5000._entity writes for baterie.soc."""
    return {
        "entity_key": "baterie.soc",
        "category": "baterie",
        "name": "SOC baterie",
        "value": value,
        "unit": "%",
        "value_type": "number",
        "quality": quality,
        "source_address": None,
        "attributes": {"aggregation": "minimum"},
    }


def _old_key_only_reader(entities):
    """Agent 0.1.258 reader. The live Pylontech snapshot has no key field."""
    for item in entities:
        if isinstance(item, dict) and item.get("key") == "baterie.soc":
            value = item.get("value")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value), item.get("quality") == "good"
    return None, False


class GeneratorSocEntityKeyTests(unittest.TestCase):
    def setUp(self):
        self.quality = "good"
        self.soc = 73.0
        device_config = types.ModuleType("device_config")
        device_config.load_cached_cloud_config = lambda: {"modules": ["battery"]}
        telemetry = types.ModuleType("telemetrie_modulu")
        telemetry.najdi_baterie_runtime = lambda cloud: {"module": "battery"}
        pylontech = types.ModuleType("communication.pylontech_us5000")
        pylontech.read_pylontech_snapshot = self.snapshot
        import communication

        patches = [
            mock.patch.dict(sys.modules, {
                "device_config": device_config,
                "telemetrie_modulu": telemetry,
                "communication.pylontech_us5000": pylontech,
            }),
            mock.patch.object(communication, "pylontech_us5000", pylontech, create=True),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def snapshot(self, runtime):
        entity = real_pylontech_soc_entity(self.soc, self.quality)
        self.assertEqual(entity["entity_key"], "baterie.soc")
        self.assertNotIn("key", entity)
        return {"entities": [entity]}

    def test_pylontech_builder_stores_entity_key(self):
        source = PYLONTECH.read_text(encoding="utf-8")
        start = source.index("def _entity(")
        end = source.index("def _build_entities(")
        builder = source[start:end]
        self.assertIn('"entity_key": key', builder)
        self.assertNotIn('"key": key', builder)
        self.assertIn('"baterie.soc"', source)

    def test_real_entity_key_shape_is_fresh_and_old_key_reader_misses_it(self):
        entity = self.snapshot({})["entities"][0]
        self.assertEqual(_old_key_only_reader([entity]), (None, False))
        self.assertEqual(soc._read_soc(), (73.0, True))

    def test_key_only_mock_is_not_accepted(self):
        mocked = [{"key": "baterie.soc", "value": 73.0, "quality": "good"}]
        self.assertEqual(_old_key_only_reader(mocked), (73.0, True))
        sys.modules["communication.pylontech_us5000"].read_pylontech_snapshot = (
            lambda runtime: {"entities": mocked}
        )
        self.assertEqual(soc._read_soc(), (None, False))

    def test_partial_quality_stays_stale_and_does_not_start(self):
        self.quality = "partial"
        self.assertEqual(soc._read_soc(), (73.0, False))
        decision = soc.decide(
            config={
                "runtime_armed": True,
                "automatic_control_enabled": True,
                "control_enabled": True,
                "wiring_verified": True,
                "fail_safe_verified": True,
                "declared_dry_contact": True,
                "requested_enabled": True,
                "entity_id": "switch.tz3000_2iiimqs9_ts011f_5",
                "ieee": "40:30:59:ff:fe:bc:d4:a8",
                "start_soc_percent": 81,
                "stop_soc_percent": 86,
                "confirmation_seconds": 240,
            },
            soc_percent=73.0,
            soc_fresh=False,
            engine_running=False,
            switch_on=False,
            now=datetime(2026, 12, 29, 9, 25, tzinfo=timezone.utc),
            runtime={},
        )
        self.assertEqual(decision["reason"], "SOC_STALE")
        self.assertFalse(decision["actuate"])


if __name__ == "__main__":
    unittest.main()
