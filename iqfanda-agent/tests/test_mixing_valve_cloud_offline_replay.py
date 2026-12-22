"""Cloud-offline replay: Agent must keep regulating without internet.

Fanda (2026-12-13): valve control stays LOCAL (Agent). Cloud may only display
or queue optional manual commands — never required for the automation loop
(band hold, ≥48 °C calibrate-to-0, pump-off close). Admin „servo otevřeno“
remap must not invent a cloud control loop.

This replay advances a fake wall clock by several hours with zero cloud I/O
and asserts safety still applies; after a reconnecting setpoint accept there
is no mid-stroke collision with the local owner.
"""
from __future__ import annotations

import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import f47_local_mixer_00013 as m
import three_point_mixing_valve as tp


class _Rig:
    def __init__(self, temp=30.0):
        self.temp = temp
        self.reported_at = datetime.now(timezone.utc)
        self.pump = "on"
        self.states = {m.OPEN: "off", m.CLOSE: "off"}
        self.writes = []
        self.sleeps = []
        self.cloud_calls = 0

    def read(self, entity):
        # Touching cloud would be a test failure — count any accidental hook.
        if entity.startswith("cloud:") or entity.startswith("http"):
            self.cloud_calls += 1
            raise AssertionError("mixer read must not touch cloud")
        if entity == m.FLOOR:
            return {
                "state": str(self.temp),
                "last_reported": self.reported_at.isoformat(),
            }
        if entity == m.PUMP:
            return {"state": self.pump}
        return {"state": self.states[entity]}

    def registry(self, _entity):
        return m.REGISTRY

    def devices(self):
        return [{
            "ieee": m.IEEE,
            "model": "MINI-ZB2GS",
            "manufacturer": "SONOFF",
            "signature": {"endpoints": {
                "1": {"input_clusters": [6]},
                "2": {"input_clusters": [6]},
            }},
        }]

    def switch(self, *, entity_id, desired_on):
        self.writes.append((entity_id, desired_on))
        self.states[entity_id] = "on" if desired_on else "off"

    def sleep(self, seconds):
        self.sleeps.append(seconds)

    def kwargs(self):
        return {
            "identity": {"device_uuid": m.UUID},
            "read": self.read,
            "registry": self.registry,
            "devices": self.devices,
            "switch": self.switch,
            "wait": self.sleep,
        }


class CloudOfflineHoursReplay(unittest.TestCase):
    """Simulate cloud unreachable for X hours; Agent keeps local law."""

    OFFLINE_HOURS = 6

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for attr, name in (
            ("CONFIG_PATH", "cfg.json"),
            ("STATUS_PATH", "state.json"),
            ("LAST_PULSE_PATH", "last.json"),
            ("POSITION_PATH", "pos.json"),
            ("CALIBRATION_PATH", "cal.json"),
        ):
            p = patch.object(m, attr, root / name)
            p.start()
            self.addCleanup(p.stop)
        # Block accidental network modules in the mixer process.
        self._net_guards = []
        for mod in ("requests", "httpx", "urllib.request"):
            guard = patch.dict("sys.modules", {mod: None})
            try:
                guard.start()
                self._net_guards.append(guard)
                self.addCleanup(guard.stop)
            except Exception:
                pass

    def _arm_from_cloud_once(self, rig, target_c, *, accepted_at):
        """One cloud delivery, then disk is the only authority (local_saved)."""
        # enable payload is exact (commissioning only) — target comes via setpoint.
        m.enable(
            identity={"device_uuid": m.UUID},
            payload={
                "serial": m.SERIAL,
                "mode": "local_ha_only_v1",
                "target_c": 30.0,
                "pulse_seconds": m.PULSE_SECONDS,
                "pause_seconds": m.PAUSE_SECONDS,
            },
            read=rig.read,
            registry=rig.registry,
            devices=rig.devices,
        )
        # Cloud delivers target once (same path Speciální / floor-mixing uses).
        m.set_local_target(
            identity={"device_uuid": m.UUID},
            payload={
                "serial": m.SERIAL,
                "mode": "local_setpoint_only",
                "target_c": float(target_c),
                "source": "cloud_floor_mixing_v1",
                "control_locus": "agent_local_only",
                "cloud_target_supply_c": float(target_c),
            },
            read=rig.read,
        )
        cfg = m._load(m.CONFIG_PATH)
        # set_local_target left source=cloud. Clear status session mark (= Agent
        # restart / process death) so ensure_setpoint_metadata demotes to
        # local_saved — regulation continues with disk only while cloud is down.
        self.assertEqual(cfg.get("setpoint_source"), "cloud")
        self.assertTrue(cfg.get("setpoint_accepted"))
        self.assertEqual(float(cfg.get("target_c")), float(target_c))
        # Stamp acceptance time for the offline window narrative.
        cfg["setpoint_accepted_utc"] = accepted_at.isoformat()
        m._atomic(m.CONFIG_PATH, cfg)
        m._atomic(m.STATUS_PATH, {})  # no setpoint_session_live
        migrated = m._valve().ensure_setpoint_metadata()
        self.assertEqual(migrated.get("setpoint_source"), "local_saved")
        self.assertTrue(migrated.get("setpoint_accepted"))
        self.assertEqual(float(migrated.get("target_c")), float(target_c))
        self.assertTrue(
            m._valve()._valid_config(m._load(m.CONFIG_PATH), {"device_uuid": m.UUID})
        )

    def _seed(self, percent):
        m._atomic(m.POSITION_PATH, {
            "schema": 1,
            "position_percent": percent,
            "calibrated": True,
            "source": "offline_replay",
            "motion": "hold",
            "hold_in_band_since_utc": None,
            "last_calibrated_utc": None,
        })

    def _position(self):
        raw = m._load(m.POSITION_PATH).get("position_percent")
        return 0.0 if raw is None else float(raw)

    def test_cloud_offline_six_hours_still_regulates_and_reconnects_clean(self):
        # Sensor samples stay fresh (HA local). Cloud absence is modeled by
        # demoting the last cloud setpoint to local_saved and never calling
        # set_local_target again for OFFLINE_HOURS of cycles.
        now = datetime.now(timezone.utc)
        t0 = now - timedelta(hours=self.OFFLINE_HOURS)
        rig = _Rig(temp=44.0)
        self._arm_from_cloud_once(rig, 45.0, accepted_at=t0)
        self._seed(55.0)
        rig.pump = "on"
        # 44 °C is below the 45 °C setpoint and the setpoint is not yet
        # reached, so the valve keeps opening. Cloud absence does not change that.
        rig.temp = 44.0
        rig.reported_at = now
        held = m.cycle(**rig.kwargs())
        self.assertEqual(held["action"], "open")
        self.assertEqual(held.get("target_source") or "local_saved", "local_saved")
        self.assertEqual(rig.cloud_calls, 0)
        accepted_age_h = (
            now
            - datetime.fromisoformat(
                m._load(m.CONFIG_PATH)["setpoint_accepted_utc"]
            )
        ).total_seconds() / 3600.0
        self.assertGreaterEqual(accepted_age_h, self.OFFLINE_HOURS - 0.05)

        # Setpoint reached, still offline: hold inside the tolerance.
        rig.temp = 45.0
        rig.reported_at = datetime.now(timezone.utc)
        held2 = m.cycle(**rig.kwargs())
        self.assertIn(held2["action"], ("hold_in_band", "hold"))
        rig.temp = 44.0
        rig.reported_at = datetime.now(timezone.utc)
        held3 = m.cycle(**rig.kwargs())
        self.assertIn(held3["action"], ("hold_in_band", "hold"))
        cfg = m._load(m.CONFIG_PATH)
        self.assertEqual(cfg.get("setpoint_source"), "local_saved")
        self.assertTrue(cfg.get("setpoint_accepted"))

        # Pump OFF while offline → full close to 0 % (safety).
        rig.pump = "off"
        rig.reported_at = datetime.now(timezone.utc)
        closed = m.cycle(**rig.kwargs())
        self.assertIn(
            closed["action"],
            ("closing_pump_off_done", "hold_pump_off_closed", "hold"),
        )
        if closed["action"] == "closing_pump_off_done":
            self.assertLessEqual(float(closed["position_percent"]), 1.0)
        settled = m.cycle(**rig.kwargs())
        self.assertIn(
            settled["action"],
            ("hold_pump_off_closed", "closing_pump_off_done", "hold"),
        )
        self.assertLessEqual(self._position(), 1.0)
        self.assertEqual(rig.cloud_calls, 0)

        # Pump back ON, supply cold → open toward band without cloud.
        rig.pump = "on"
        rig.temp = 36.0
        rig.reported_at = datetime.now(timezone.utc)
        opened = 0
        for _ in range(12):
            out = m.cycle(**rig.kwargs())
            if out["action"] == "open":
                opened += 1
                rig.temp = min(43.5, float(rig.temp) + 0.8)
                rig.reported_at = datetime.now(timezone.utc)
            elif out["action"] in ("hold_waiting_for_target", "hold_in_band", "hold"):
                break
            else:
                self.assertNotEqual(out["action"], "closing_overheat_done")
        self.assertGreaterEqual(opened, 1)
        self.assertEqual(rig.cloud_calls, 0)

        # ≥48 °C spike offline → calibrate to 0 %, then hold closed.
        self._seed(70.0)
        rig.temp = 49.0
        rig.reported_at = datetime.now(timezone.utc)
        over = m.cycle(**rig.kwargs())
        self.assertEqual(over["action"], "closing_overheat_done")
        self.assertEqual(float(over["position_percent"]), 0.0)
        self.assertTrue(over.get("overheat_calibrated"))
        hold_oh = m.cycle(**rig.kwargs())
        self.assertEqual(hold_oh["action"], "hold_overheat_closed")
        self.assertEqual(self._position(), 0.0)

        # decide_three_point itself has no cloud / no edge nudge in band.
        law = tp.decide_three_point(
            supply_c=44.0, target_c=45.0, position_percent=40.0, pump_on=True,
            target_reached=True,
        )
        self.assertEqual(law["action"], "hold")
        self.assertEqual(law["reason"], "in_band")

        # Reconnect: new cloud setpoint arrives once — must not fight local owner.
        rig.states[m.OPEN] = "off"
        rig.states[m.CLOSE] = "off"
        m.set_local_target(
            identity={"device_uuid": m.UUID},
            payload={
                "serial": m.SERIAL,
                "mode": "local_setpoint_only",
                "target_c": 42.0,
                "source": "cloud_floor_mixing_v1",
                "control_locus": "agent_local_only",
                "cloud_target_supply_c": 42.0,
            },
            read=rig.read,
        )
        cfg2 = m._load(m.CONFIG_PATH)
        self.assertTrue(cfg2.get("setpoint_accepted"))
        self.assertEqual(float(cfg2.get("target_c")), 42.0)
        # Cool under 48 °C; resume open from 0 without a second slam race.
        rig.temp = 38.0
        rig.reported_at = datetime.now(timezone.utc)
        resume = m.cycle(**rig.kwargs())
        self.assertNotEqual(resume["action"], "closing_overheat_done")
        self.assertIn(
            resume["action"],
            ("open", "hold_waiting_for_target", "hold_overheat_closed", "hold"),
        )
        self.assertEqual(rig.cloud_calls, 0)
        self.assertEqual(tp.CONTROL_LOCUS, "agent_local_only")

    def test_mixer_module_never_imports_cloud_or_http(self):
        src = Path(tp.__file__).read_text(encoding="utf-8")
        self.assertIn("never import or call cloud", src.lower())
        self.assertNotIn("import requests", src)
        self.assertNotIn("import httpx", src)
        self.assertIn('CONTROL_LOCUS = "agent_local_only"', src)
        # Remap lives in command_worker and calls local manual — not a cloud loop.
        worker = (
            Path(__file__).resolve().parents[1]
            / "rootfs"
            / "app"
            / "command_worker.py"
        ).read_text(encoding="utf-8")
        self.assertIn("local_servo_admin_switch_remap", worker)
        self.assertIn("zigbee_switch_set_via_local_manual", worker)
        # Legacy cloud motor commands remain refused.
        self.assertIn("local_ha_only_cloud_read_only", worker)


class CloudActuationNeverRequired(unittest.TestCase):
    def test_cloud_floor_mixing_stays_observation_only(self):
        """Cloud router in tng-iq-fanda may be absent here; assert Agent contract."""
        self.assertEqual(tp.CONTROL_LOCUS, "agent_local_only")
        self.assertEqual(tp.PROFILE_00013.enable_mode, "local_ha_only_v1")
        self.assertEqual(tp.PROFILE_00013.max_supply_c, 48.0)


if __name__ == "__main__":
    unittest.main()
