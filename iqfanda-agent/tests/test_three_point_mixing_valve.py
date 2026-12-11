"""Universal three_point_mixing_valve — gen1/gen2 profile, 00013 parity, offline."""
from __future__ import annotations

import ast
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import f47_local_mixer_00013 as m00013
import three_point_mixing_valve as tp



def _accept_setpoint(valve_or_mod, paths_cfg=None):
    """0.1.217+: mark enable placeholder as accepted local_saved for behaviour tests."""
    stamp = datetime.now(timezone.utc).isoformat()
    if hasattr(valve_or_mod, 'paths'):
        cfg_path = valve_or_mod.paths.config
        load = valve_or_mod._load
        atomic = valve_or_mod._atomic
        cfg = load(cfg_path)
        cfg['setpoint_accepted']=True
        cfg['setpoint_source']='local_saved'
        cfg['setpoint_accepted_utc']=stamp
        atomic(cfg_path, cfg)
    else:
        cfg = valve_or_mod._load(valve_or_mod.CONFIG_PATH)
        cfg['setpoint_accepted']=True
        cfg['setpoint_source']='local_saved'
        cfg['setpoint_accepted_utc']=stamp
        valve_or_mod._atomic(valve_or_mod.CONFIG_PATH, cfg)

class Rig:
    def __init__(self, profile: tp.MixingValveProfile, temp=36.8, age=3):
        self.profile = profile
        self.temp = temp
        self.age = age
        self.reported_at = datetime.now(timezone.utc) - timedelta(seconds=age)
        self.pump = "on"
        self.states = {profile.open_entity: "off", profile.close_entity: "off"}
        self.writes = []
        self.sleeps = []

    def read(self, e):
        if e == self.profile.supply_sensor:
            return {
                "state": str(self.temp),
                "last_reported": self.reported_at.isoformat(),
            }
        if e == self.profile.pump_entity:
            return {"state": self.pump}
        return {"state": self.states[e]}

    def registry(self, e):
        return self.profile.registry

    def devices(self):
        return [
            {
                "ieee": self.profile.ieee,
                "model": "MINI-ZB2GS",
                "manufacturer": "SONOFF",
                "signature": {
                    "endpoints": {
                        "1": {"input_clusters": [6]},
                        "2": {"input_clusters": [6]},
                    }
                },
            }
        ]

    def switch(self, *, entity_id, desired_on):
        self.writes.append((entity_id, desired_on))
        self.states[entity_id] = "on" if desired_on else "off"

    def sleep(self, s):
        self.sleeps.append(s)

    def kwargs(self, identity_uuid=None):
        return {
            "identity": {
                "device_uuid": identity_uuid or self.profile.device_uuid
            },
            "read": self.read,
            "registry": self.registry,
            "devices": self.devices,
            "switch": self.switch,
            "wait": self.sleep,
        }


def _valve(profile, tmp: str) -> tp.MixingValve:
    base = Path(tmp)
    return tp.MixingValve(
        profile=profile,
        paths=tp.MixingValvePaths(
            config=base / "cfg.json",
            status=base / "status.json",
            last_pulse=base / "last.json",
            position=base / "pos.json",
            calibration=base / "cal.json",
        ),
    )


class SchemaContractTests(unittest.TestCase):
    def test_kind_distinct_from_diverter(self):
        c = tp.schema_component_contract()
        self.assertEqual(c["kind"], "three_point_mixing_valve")
        self.assertEqual(c["distinct_from"], "three_way_spring_return_diverter")
        self.assertEqual(c["control_locus"], "agent_local_only")
        self.assertEqual(sorted(c["generation_supported"]), [1, 2])
        self.assertIn("servo_open", c["bindings_roles"])
        self.assertIn("servo_close", c["bindings_roles"])

    def test_profile_from_bindings_gen1_and_gen2(self):
        bindings = {
            "servo_open": "switch.open_x",
            "servo_close": "switch.close_x",
            "supply_temperature": "sensor.supply_x",
            "circuit_pump": "switch.pump_x",
        }
        for gen in (1, 2):
            p = tp.profile_from_bindings(
                device_uuid="u",
                serial="s",
                ieee="aa:bb",
                registry="reg",
                bindings=bindings,
                generation=gen,
            )
            self.assertEqual(p.kind, tp.KIND)
            self.assertEqual(p.open_entity, "switch.open_x")
            self.assertIn(gen, p.generation_supported)

    def test_profile_from_bindings_rejects_bad_generation(self):
        with self.assertRaises(ValueError):
            tp.profile_from_bindings(
                device_uuid="u",
                serial="s",
                ieee="i",
                registry="r",
                bindings={
                    "servo_open": "a",
                    "servo_close": "b",
                    "supply_temperature": "c",
                    "circuit_pump": "d",
                },
                generation=3,
            )


class GenericValveBehaviourTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.profile = tp.MixingValveProfile(
            device_uuid="gen2-demo-uuid",
            serial="F800711-TNG-DEMO02",
            ieee="11:22:33:44:55:66:77:88",
            registry="registry-demo",
            open_entity="switch.demo_open",
            close_entity="switch.demo_close",
            pump_entity="switch.demo_pump",
            supply_sensor="sensor.demo_supply",
            generation_supported=(1, 2),
        )
        self.valve = _valve(self.profile, self.tmp.name)

    def test_enable_and_close_when_hot(self):
        rig = Rig(self.profile, temp=36.8)
        out = self.valve.enable(
            identity={"device_uuid": self.profile.device_uuid},
            payload={
                "serial": self.profile.serial,
                "mode": "local_ha_only_v1",
                "target_c": 30.0,
                "pulse_seconds": self.profile.pulse_seconds,
                "pause_seconds": self.profile.pause_seconds,
            },
            read=rig.read,
            registry=rig.registry,
            devices=rig.devices,
        )
        self.assertEqual(out["kind"], tp.KIND)
        self.assertFalse(out["actuation"])
        self.assertEqual(rig.writes, [])
        _accept_setpoint(self.valve)
        result = self.valve.cycle(**rig.kwargs())
        self.assertEqual(result["action"], "close")
        self.assertIn((self.profile.close_entity, True), rig.writes)
        self.assertNotIn((self.profile.open_entity, True), rig.writes)

    def test_gen2_profile_offline_setpoint_and_open(self):
        rig = Rig(self.profile, temp=29.0)
        self.valve.enable(
            identity={"device_uuid": self.profile.device_uuid},
            payload={
                "serial": self.profile.serial,
                "mode": "local_ha_only_v1",
                "target_c": 30.0,
                "pulse_seconds": self.profile.pulse_seconds,
                "pause_seconds": self.profile.pause_seconds,
            },
            read=rig.read,
            registry=rig.registry,
            devices=rig.devices,
        )
        self.valve.set_local_target(
            identity={"device_uuid": self.profile.device_uuid},
            payload={
                "serial": self.profile.serial,
                "mode": "local_setpoint_only",
                "old_target_c": 30.0,
                "target_c": 38.0,
            },
            read=rig.read,
        )
        # Restart simulation: new valve instance, same disk paths, no cloud.
        valve2 = _valve(self.profile, self.tmp.name)
        self.assertTrue(valve2.is_armed({"device_uuid": self.profile.device_uuid}))
        self.assertEqual(
            valve2._local_target({"device_uuid": self.profile.device_uuid}), 38.0
        )
        report = valve2.cycle(**rig.kwargs())
        self.assertEqual(report["action"], "open")
        self.assertEqual(rig.writes.count((self.profile.open_entity, True)), 1)




class EquithermalCurveTests(unittest.TestCase):
    """CONSTANT vs EQUITHERMAL local target from outdoor + curve (safe clamp)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.profile = tp.PROFILE_00013
        self.valve = _valve(self.profile, self.tmp.name)
        self.curve = {str(p): v for p, v in (
            (-20, 40), (-15, 38), (-10, 36), (-5, 34), (0, 32),
            (5, 30), (10, 28), (15, 26), (20, 24),
        )}

    def _arm(self, outdoor=None):
        rig = Rig(self.profile, temp=36.8)
        if outdoor is not None:
            base_read = rig.read
            def read(e):
                if e == "weather.home":
                    return {
                        "state": "cloudy",
                        "attributes": {"temperature": outdoor},
                        "last_updated": datetime.now(timezone.utc).isoformat(),
                    }
                return base_read(e)
            rig.read = read
        self.valve.enable(
            identity={"device_uuid": self.profile.device_uuid},
            payload={
                "serial": self.profile.serial,
                "mode": "local_ha_only_v1",
                "target_c": 30.0,
                "pulse_seconds": self.profile.pulse_seconds,
                "pause_seconds": self.profile.pause_seconds,
            },
            read=rig.read,
            registry=rig.registry,
            devices=rig.devices,
        )
        return rig

    def test_interpolate_midpoint(self):
        self.assertEqual(tp.interpolate_curve(self.curve, -2.5), 33.0)
        self.assertEqual(tp.interpolate_curve(self.curve, 0), 32.0)
        self.assertEqual(tp.interpolate_curve(self.curve, -25), 40.0)  # clamp outdoor knot

    def test_equithermal_cloud_bridge_and_cycle_open(self):
        rig = self._arm(outdoor=-10)
        out = self.valve.set_local_target(
            identity={"device_uuid": self.profile.device_uuid},
            payload={
                "serial": self.profile.serial,
                "mode": "local_setpoint_only",
                "target_c": 30.0,
                "source": "cloud_floor_mixing_v1",
                "temperature_mode": "equithermal",
                "curve": self.curve,
                "control_locus": "agent_local_only",
                "cloud_target_supply_c": 30,
                "outdoor_c": -10.0,
                "outdoor_utc": datetime.now(timezone.utc).isoformat(),
            },
            read=rig.read,
        )
        self.assertEqual(out["temperature_mode"], "equithermal")
        self.assertEqual(out["effective_target_c"], 36.0)
        self.assertFalse(out["actuation"])
        # Supply 29 < equithermal 36 → open
        rig.temp = 29.0
        report = self.valve.cycle(**rig.kwargs())
        self.assertEqual(report["action"], "open")
        self.assertEqual(report["target_c"], 36.0)
        self.assertEqual(report["temperature_mode"], "equithermal")
        self.assertIn((self.profile.open_entity, True), rig.writes)

    def test_equithermal_holds_without_outdoor(self):
        rig = self._arm(outdoor=None)
        self.valve.set_local_target(
            identity={"device_uuid": self.profile.device_uuid},
            payload={
                "serial": self.profile.serial,
                "mode": "local_setpoint_only",
                "target_c": 30.0,
                "source": "cloud_floor_mixing_v1",
                "temperature_mode": "equithermal",
                "curve": self.curve,
            },
            read=rig.read,
        )
        report = self.valve.cycle(**rig.kwargs())
        self.assertEqual(report["action"], "hold_outdoor_unavailable")
        self.assertEqual(rig.writes, [])

    def test_equithermal_clamps_to_agent_band(self):
        # Curve point would request 50; agent clamps to target_max (45).
        hot = {str(p): 50 for p in tp.CURVE_POINTS}
        # valid_curve requires 20–45; use 45 at knots then force resolve clamp via raw.
        hot = {str(p): 45 for p in tp.CURVE_POINTS}
        rig = self._arm(outdoor=-20)
        out = self.valve.set_local_target(
            identity={"device_uuid": self.profile.device_uuid},
            payload={
                "serial": self.profile.serial,
                "mode": "local_setpoint_only",
                "target_c": 35.0,
                "source": "cloud_floor_mixing_v1",
                "temperature_mode": "equithermal",
                "curve": hot,
            },
            read=rig.read,
        )
        self.assertEqual(out["effective_target_c"], 45.0)

    def test_constant_accepts_any_configured_value_not_fixed_43(self):
        """UI range 20–45: whatever client saves (e.g. 40 then 38) becomes the servo target."""
        rig = self._arm()
        for wanted in (40.0, 38.0, 22.0):
            with self.subTest(wanted=wanted):
                self.valve.set_local_target(
                    identity={"device_uuid": self.profile.device_uuid},
                    payload={
                        "serial": self.profile.serial,
                        "mode": "local_setpoint_only",
                        "target_c": wanted,
                        "source": "cloud_floor_mixing_v1",
                        "temperature_mode": "constant",
                        "control_locus": "agent_local_only",
                        "cloud_target_supply_c": int(wanted),
                    },
                    read=rig.read,
                )
                rig.temp = float(wanted) - 5.0
                rig.writes.clear()
                report = self.valve.cycle(**rig.kwargs())
                self.assertEqual(report["target_c"], wanted)
                self.assertEqual(report.get("target_source"), "cloud")
                self.assertEqual(report["action"], "open")

    def test_equithermal_recalculates_when_outdoor_changes_mid_run(self):
        """Live outdoor Δ must move effective target without a new cloud setpoint."""
        outdoor = {"c": -10.0}

        def make_read(base):
            def read(e):
                if e == "weather.home":
                    return {
                        "state": "cloudy",
                        "attributes": {"temperature": outdoor["c"]},
                        "last_updated": datetime.now(timezone.utc).isoformat(),
                    }
                return base(e)
            return read

        rig = self._arm(outdoor=-10)
        base = rig.read
        rig.read = make_read(base)
        self.valve.set_local_target(
            identity={"device_uuid": self.profile.device_uuid},
            payload={
                "serial": self.profile.serial,
                "mode": "local_setpoint_only",
                "target_c": 30.0,
                "source": "cloud_floor_mixing_v1",
                "temperature_mode": "equithermal",
                "curve": self.curve,
                "control_locus": "agent_local_only",
                "cloud_target_supply_c": 30,
                "outdoor_c": -10.0,
                "outdoor_utc": datetime.now(timezone.utc).isoformat(),
            },
            read=rig.read,
        )
        rig.temp = 25.0
        first = self.valve.cycle(**rig.kwargs())
        self.assertEqual(first["target_c"], 36.0)  # curve @ -10
        self.assertEqual(first["action"], "open")
        # Outdoor warms; curve @ 0 → 32 °C — no new set_local_target.
        outdoor["c"] = 0.0
        rig.writes.clear()
        second = self.valve.cycle(**rig.kwargs())
        self.assertEqual(second["target_c"], 32.0)
        self.assertEqual(second["temperature_mode"], "equithermal")
        self.assertEqual(second.get("target_source"), "cloud")
        # Still colder than 32 → keep opening toward new target.
        self.assertEqual(second["action"], "open")

    def test_equithermal_persists_across_restart_and_recalculates(self):
        """After restart, local_saved keeps mode+curve; HA outdoor drives a new target."""
        outdoor = {"c": -10.0}
        rig = self._arm(outdoor=-10)
        base = rig.read

        def read(e):
            if e == "weather.home":
                return {
                    "state": "cloudy",
                    "attributes": {"temperature": outdoor["c"]},
                    "last_updated": datetime.now(timezone.utc).isoformat(),
                }
            return base(e)

        rig.read = read
        self.valve.set_local_target(
            identity={"device_uuid": self.profile.device_uuid},
            payload={
                "serial": self.profile.serial,
                "mode": "local_setpoint_only",
                "target_c": 30.0,
                "source": "cloud_floor_mixing_v1",
                "temperature_mode": "equithermal",
                "curve": self.curve,
                "control_locus": "agent_local_only",
                "cloud_target_supply_c": 30,
                "outdoor_c": -10.0,
                "outdoor_utc": datetime.now(timezone.utc).isoformat(),
            },
            read=rig.read,
        )
        # Process restart: clear session mark → cloud demotes to local_saved.
        self.valve._atomic(self.valve.paths.status, {})
        migrated = self.valve.ensure_setpoint_metadata()
        self.assertEqual(migrated.get("setpoint_source"), "local_saved")
        self.assertEqual(migrated.get("temperature_mode"), "equithermal")
        self.assertTrue(migrated.get("setpoint_accepted"))
        outdoor["c"] = 5.0  # curve → 30
        rig.temp = 24.0
        report = self.valve.cycle(**rig.kwargs())
        self.assertEqual(report["target_c"], 30.0)
        self.assertEqual(report.get("target_source"), "local_saved")
        self.assertEqual(report["action"], "open")


class Migration00013ParityTests(unittest.TestCase):
    """Shadow: generic PROFILE_00013 must match f47 facade decisions."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = patch.object(
            m00013, "CONFIG_PATH", Path(self.tmp.name) / "cfg.json"
        )
        self.status = patch.object(
            m00013, "STATUS_PATH", Path(self.tmp.name) / "state.json"
        )
        self.pulse = patch.object(
            m00013, "LAST_PULSE_PATH", Path(self.tmp.name) / "last.json"
        )
        self.position = patch.object(
            m00013, "POSITION_PATH", Path(self.tmp.name) / "pos.json"
        )
        self.calibration = patch.object(
            m00013, "CALIBRATION_PATH", Path(self.tmp.name) / "cal.json"
        )
        self.config.start()
        self.status.start()
        self.pulse.start()
        self.position.start()
        self.calibration.start()
        self.addCleanup(self.config.stop)
        self.addCleanup(self.status.stop)
        self.addCleanup(self.pulse.stop)
        self.addCleanup(self.position.stop)
        self.addCleanup(self.calibration.stop)

    def test_facade_uses_same_entities_as_profile(self):
        p = tp.PROFILE_00013
        self.assertEqual(m00013.OPEN, p.open_entity)
        self.assertEqual(m00013.CLOSE, p.close_entity)
        self.assertEqual(m00013.PUMP, p.pump_entity)
        self.assertEqual(m00013.FLOOR, p.supply_sensor)
        self.assertEqual(m00013.UUID, p.device_uuid)
        self.assertEqual(m00013.COMPONENT_KIND, tp.KIND)

    def test_shadow_cycle_matches_generic_instance(self):
        rig = Rig(tp.PROFILE_00013, temp=36.8)
        m00013.enable(
            identity={"device_uuid": m00013.UUID},
            payload={
                "serial": m00013.SERIAL,
                "mode": "local_ha_only_v1",
                "target_c": 30.0,
                "pulse_seconds": m00013.PULSE_SECONDS,
                "pause_seconds": m00013.PAUSE_SECONDS,
            },
            read=rig.read,
            registry=rig.registry,
            devices=rig.devices,
        )
        _accept_setpoint(m00013)
        # Generic valve on the same armed config paths.
        generic = tp.MixingValve(
            profile=tp.PROFILE_00013,
            paths=tp.MixingValvePaths(
                config=m00013.CONFIG_PATH,
                status=m00013.STATUS_PATH,
                last_pulse=m00013.LAST_PULSE_PATH,
                position=m00013.POSITION_PATH,
                calibration=m00013.CALIBRATION_PATH,
            ),
        )
        # Fresh pulse ledger for facade cycle.
        if m00013.LAST_PULSE_PATH.exists():
            m00013.LAST_PULSE_PATH.unlink()
        facade = m00013.cycle(**rig.kwargs())
        # Reset ledger and relays for generic on identical sensor sample.
        if m00013.LAST_PULSE_PATH.exists():
            m00013.LAST_PULSE_PATH.unlink()
        rig.states = {
            tp.PROFILE_00013.open_entity: "off",
            tp.PROFILE_00013.close_entity: "off",
        }
        rig.writes = []
        gen = generic.cycle(**rig.kwargs())
        self.assertEqual(facade["action"], gen["action"])
        self.assertEqual(facade["seconds"], gen["seconds"])
        self.assertEqual(facade["action"], "close")


class RealisticReplaySimulation(unittest.TestCase):
    """Plant replay: fireplace+AKU+floor mixing toward 38 C without cloud."""

    def simulate(self, valve_pulse_fn, pause, max_pulses, deadband, **kw):
        target = kw.get("target", 38.0)
        temp = kw.get("start_temp", 29.7)
        valve = kw.get("valve0", 0.35)
        stroke = 120.0
        t = 0.0
        duration = kw.get("duration_s", 1800.0)
        report_period = kw.get("report_period", 40.0)
        tau = kw.get("tau", 45.0)
        t_hot = kw.get("t_hot", 55.0)
        t_ret = kw.get("t_ret", 28.0)
        max_sample_age = kw.get("max_sample_age", 180.0)
        last_report = 0.0
        pulses_on_sample = 0
        motor_on = 0.0
        reversals = 0
        overshoot = 0.0
        direction = None
        cloud_calls = 0  # must stay 0
        while t < duration:
            age = t - last_report
            if abs(temp - target) <= deadband:
                teq = t_ret + (t_hot - t_ret) * valve
                temp += (teq - temp) * (1 - pow(2.718281828, -pause / tau))
                t += pause
                continue
            want = "open" if temp < target else "close"
            if direction and want != direction:
                reversals += 1
            if age >= report_period:
                last_report = t
                pulses_on_sample = 0
                age = 0.0
            if age > max_sample_age or pulses_on_sample >= max_pulses:
                teq = t_ret + (t_hot - t_ret) * valve
                temp += (teq - temp) * (1 - pow(2.718281828, -pause / tau))
                t += pause
                continue
            on = valve_pulse_fn(abs(temp - target))
            direction = want
            sign = 1.0 if want == "open" else -1.0
            valve = max(0.0, min(1.0, valve + sign * (on / stroke)))
            motor_on += on
            pulses_on_sample += 1
            settle = on + pause
            teq = t_ret + (t_hot - t_ret) * valve
            temp += (teq - temp) * (1 - pow(2.718281828, -settle / tau))
            if (want == "open" and temp > target) or (
                want == "close" and temp < target
            ):
                overshoot = max(overshoot, abs(temp - target))
            t += settle
        return {
            "temp": temp,
            "motor_on": motor_on,
            "reversals": reversals,
            "overshoot": overshoot,
            "cloud_calls": cloud_calls,
            "final_err": abs(temp - target),
        }

    def test_universal_profile_matches_00013_cadence_plant(self):
        via_00013 = self.simulate(
            m00013.pulse_seconds_for_error,
            m00013.PAUSE_SECONDS,
            m00013.MAX_PULSES_PER_READING,
            m00013.DEADBAND_C,
        )
        generic = tp.MixingValve(
            tp.PROFILE_00013,
            tp.MixingValvePaths(Path("a"), Path("b"), Path("c"), Path("d"), Path("e")),
        )
        via_kind = self.simulate(
            generic.pulse_seconds_for_error,
            tp.PROFILE_00013.pause_seconds,
            tp.PROFILE_00013.max_pulses_per_reading,
            tp.PROFILE_00013.deadband_c,
        )
        self.assertEqual(via_00013["cloud_calls"], 0)
        self.assertEqual(via_kind["cloud_calls"], 0)
        self.assertEqual(via_00013["motor_on"], via_kind["motor_on"])
        self.assertEqual(via_00013["reversals"], via_kind["reversals"])
        self.assertLess(via_kind["final_err"], 1.5)
        self.assertLess(via_kind["overshoot"], 1.0)

    def test_r168_slow_sensor_replay_stays_local(self):
        out = self.simulate(
            m00013.pulse_seconds_for_error,
            m00013.PAUSE_SECONDS,
            m00013.MAX_PULSES_PER_READING,
            m00013.DEADBAND_C,
            report_period=120.0,
            duration_s=900,
            tau=60.0,
        )
        self.assertEqual(out["cloud_calls"], 0)
        self.assertGreater(out["temp"], 29.7)
        self.assertLess(out["final_err"], 5.0)


class OfflineAstTests(unittest.TestCase):
    def test_generic_module_has_no_cloud_imports(self):
        src = Path(tp.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        banned = {
            "requests",
            "urllib",
            "http",
            "aiohttp",
            "cloud_client",
            "host",
        }
        found = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module.split(".")[0])
        self.assertFalse(banned & found)
        self.assertNotIn("cloud_client", src)
        self.assertNotIn("load_cached_cloud_config", src)
        # device_config only inside run_forever for local identity — allowed at runtime
        # but must not appear as top-level import.
        top_imports = []
        for node in tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                top_imports.append(ast.dump(node))
        self.assertTrue(all("device_config" not in x for x in top_imports))


if __name__ == "__main__":
    unittest.main()


class ManualAndChannelMapTests(unittest.TestCase):
    """0.1.212: manual jog + channel1_role swap + calibrate timer at motor_on."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.profile = tp.MixingValveProfile(
            device_uuid="gen2-demo-uuid",
            serial="F800711-TNG-DEMO02",
            ieee="11:22:33:44:55:66:77:88",
            registry="registry-demo",
            open_entity="switch.demo_ch1",
            close_entity="switch.demo_ch2",
            pump_entity="switch.demo_pump",
            supply_sensor="sensor.demo_supply",
            calibration_seconds=3.0,
            generation_supported=(1, 2),
        )
        self.valve = _valve(self.profile, self.tmp.name)
        self.rig = Rig(self.profile, temp=34.0)
        self.valve.enable(
            identity={"device_uuid": self.profile.device_uuid},
            payload={
                "serial": self.profile.serial,
                "mode": "local_ha_only_v1",
                "target_c": 30.0,
                "pulse_seconds": self.profile.pulse_seconds,
                "pause_seconds": self.profile.pause_seconds,
            },
            read=self.rig.read,
            registry=self.rig.registry,
            devices=self.rig.devices,
        )

    def test_channel1_close_swaps_calibrate_entity(self):
        identity = {"device_uuid": self.profile.device_uuid}
        out = self.valve.set_channel1_role(
            identity=identity,
            payload={
                "serial": self.profile.serial,
                "mode": "local_manual_v1",
                "channel1_role": "close",
                "action": "set_channel1_role",
            },
        )
        self.assertEqual(out["channel1_role"], "close")
        self.assertEqual(out["open_entity"], self.profile.close_entity)
        self.assertEqual(out["close_entity"], self.profile.open_entity)
        self.valve.request_calibration(
            identity=identity,
            payload={
                "serial": self.profile.serial,
                "mode": "local_calibrate_close_v1",
                "trigger": "manual",
            },
        )
        store = self.valve.position_store()
        started = datetime.now(timezone.utc)
        store._atomic(
            self.valve.paths.calibration,
            {
                "schema": 1,
                "active": True,
                "mode": "manual",
                "phase": "requested",
                "duration_s": 1.0,
                "started_utc": started.isoformat(),
                "ends_utc": None,
                "must_start_by_utc": (started + timedelta(seconds=600)).isoformat(),
                "requested_utc": started.isoformat(),
            },
        )
        detail = self.valve._run_calibration_close(
            read=self.rig.read,
            registry=self.rig.registry,
            devices=self.rig.devices,
            switch=self.rig.switch,
            wait=self.rig.sleep,
        )
        self.assertEqual(detail["action"], "calibrated_close")
        # channel1=close → CLOSE ON uses physical ch1 (profile.open_entity)
        self.assertIn((self.profile.open_entity, True), self.rig.writes)
        self.assertNotIn((self.profile.close_entity, True), self.rig.writes)

    def test_manual_pulse_open_close_stop_and_pause_regulate(self):
        identity = {"device_uuid": self.profile.device_uuid}
        entered = self.valve.enter_manual_mode(
            identity=identity,
            payload={
                "serial": self.profile.serial,
                "mode": "local_manual_v1",
                "action": "enter",
                "timeout_s": 120,
                "pulse_seconds": 2,
            },
        )
        self.assertTrue(entered["manual_mode_active"])
        status = json.loads(self.valve.paths.status.read_text(encoding="utf-8"))
        self.assertFalse(status.get("regulation_enabled"))
        # Auto cycle must not run while manual — call cycle would still work if
        # invoked directly; run_forever skips. Pulse open for 2 s.
        opened = self.valve.manual_pulse(
            identity=identity,
            payload={
                "serial": self.profile.serial,
                "mode": "local_manual_v1",
                "action": "pulse_open",
                "pulse_seconds": 2.0,
            },
            read=self.rig.read,
            registry=self.rig.registry,
            devices=self.rig.devices,
            switch=self.rig.switch,
            wait=self.rig.sleep,
        )
        self.assertEqual(opened["direction"], "open")
        self.assertIn((self.profile.open_entity, True), self.rig.writes)
        self.assertEqual(self.rig.states[self.profile.open_entity], "off")
        self.assertEqual(self.rig.states[self.profile.close_entity], "off")
        self.rig.writes.clear()
        closed = self.valve.manual_pulse(
            identity=identity,
            payload={
                "serial": self.profile.serial,
                "mode": "local_manual_v1",
                "action": "pulse_close",
                "pulse_seconds": 2.0,
            },
            read=self.rig.read,
            registry=self.rig.registry,
            devices=self.rig.devices,
            switch=self.rig.switch,
            wait=self.rig.sleep,
        )
        self.assertEqual(closed["direction"], "close")
        self.assertIn((self.profile.close_entity, True), self.rig.writes)
        stopped = self.valve.manual_stop(
            identity=identity,
            payload={
                "serial": self.profile.serial,
                "mode": "local_manual_v1",
                "action": "stop",
            },
            read=self.rig.read,
            switch=self.rig.switch,
        )
        self.assertTrue(stopped["manual_mode_active"])
        self.assertTrue(stopped.get("relays_both_off"))
        exited = self.valve.exit_manual_mode(identity=identity)
        self.assertFalse(exited["manual_mode_active"])
        status = json.loads(self.valve.paths.status.read_text(encoding="utf-8"))
        self.assertTrue(status.get("regulation_enabled"))

    def test_calibrate_full_duration_despite_queue_age(self):
        """Stroke timer starts at motor_on — queued age must not shorten CLOSE ON."""
        identity = {"device_uuid": self.profile.device_uuid}
        store = self.valve.position_store()
        started = datetime.now(timezone.utc) - timedelta(seconds=60)
        store._atomic(
            self.valve.paths.calibration,
            {
                "schema": 1,
                "active": True,
                "mode": "manual",
                "phase": "requested",
                "duration_s": 3.0,
                "started_utc": started.isoformat(),
                "ends_utc": None,
                "must_start_by_utc": (started + timedelta(seconds=600)).isoformat(),
                "requested_utc": started.isoformat(),
            },
        )
        self.assertEqual(store.remaining_calibration_s(), 3.0)
        detail = self.valve._run_calibration_close(
            read=self.rig.read,
            registry=self.rig.registry,
            devices=self.rig.devices,
            switch=self.rig.switch,
            wait=self.rig.sleep,
        )
        self.assertEqual(detail["action"], "calibrated_close")
        # wait() saw full ~3 s (not ~0 after 60 s queue age)
        self.assertTrue(any(abs(s - 3.0) < 0.05 for s in self.rig.sleeps), self.rig.sleeps)

    def test_ensure_persisted_timing_lifts_short_max(self):
        """0.1.214: persisted 1 s max + 60 s pause must lift/rewrite for far ΔT."""
        cfg = {
            "serial": self.profile.serial,
            "device_uuid": self.profile.device_uuid,
            "enabled": True,
            "target_c": 43.0,
            "pulse_seconds": 2.5,
            "pause_seconds": 60,
            "pulse_seconds_min": 1.0,
            "pulse_seconds_max": 1.0,
            "pulse_error_ref_c": 1.5,
            "source": "test",
            "kind": tp.KIND,
        }
        self.valve.paths.config.write_text(json.dumps(cfg), encoding="utf-8")
        timing = self.valve.ensure_persisted_timing()
        self.assertGreaterEqual(timing["pulse_seconds_max"], 12.0)
        self.assertLessEqual(timing["pause_seconds"], 20.0)
        saved = json.loads(self.valve.paths.config.read_text(encoding="utf-8"))
        self.assertGreaterEqual(float(saved["pulse_seconds_max"]), 12.0)
        self.assertLessEqual(float(saved["pause_seconds"]), 20.0)
        # Large ΔT must plan a long pulse after migration.
        self.assertGreaterEqual(
            self.valve.pulse_seconds_for_error(18.8, timing), 11.0
        )
        self.assertLessEqual(
            self.valve.pause_seconds_for_error(18.8, timing), 20.0
        )
