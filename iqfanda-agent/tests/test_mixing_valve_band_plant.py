"""0.1.228 plant replay of the universal three-point law.

Drives the real 00013 cycle (same code path as any other profile) against a
first-order mixer: supply moves toward return + (source - return) * opening.
The source can be colder than the setpoint even at 100 % open.
"""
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

    def read(self, entity):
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


class DecideThreePointTests(unittest.TestCase):
    def test_states_are_not_tied_to_00013_entities(self):
        other = tp.profile_from_bindings(
            device_uuid="other-uuid",
            serial="F800711-TNG-00999",
            ieee="aa:bb:cc:dd:ee:ff:00:11",
            registry="ab" * 16,
            bindings={
                "servo_open": "switch.other_open",
                "servo_close": "switch.other_close",
                "supply_temperature": "sensor.other_supply",
                "circuit_pump": "switch.other_pump",
            },
            hold_band_below_c=3.0,
            supply_ceiling_c=45.0,
        )
        self.assertEqual(other.open_entity, "switch.other_open")
        self.assertNotEqual(other.serial, tp.PROFILE_00013.serial)
        # Wider band: 40 °C is inside [39, 42], but the setpoint is not yet
        # reached, so the valve keeps opening.
        wide = tp.decide_three_point(
            supply_c=40.0,
            target_c=42.0,
            position_percent=40.0,
            pump_on=True,
            band_below_c=other.hold_band_below_c,
            supply_ceiling_c=other.supply_ceiling_c,
        )
        self.assertEqual(wide["state"], "opening")
        self.assertEqual(wide["action"], "open")
        held = tp.decide_three_point(
            supply_c=40.0,
            target_c=42.0,
            position_percent=40.0,
            pump_on=True,
            band_below_c=other.hold_band_below_c,
            supply_ceiling_c=other.supply_ceiling_c,
            target_reached=True,
        )
        self.assertEqual(held["state"], "holding")
        self.assertEqual(held["action"], "hold")
        # Default 2 °C band: 39 °C is below [40, 42]. 00013 uses that default
        # without a new config key.
        narrow = tp.decide_three_point(
            supply_c=39.0,
            target_c=42.0,
            position_percent=40.0,
            pump_on=True,
            band_below_c=tp.PROFILE_00013.hold_band_below_c,
            supply_ceiling_c=tp.PROFILE_00013.supply_ceiling_c,
        )
        self.assertEqual(narrow["state"], "opening")
        self.assertEqual(narrow["action"], "open")
        self.assertEqual(tp.PROFILE_00013.hold_band_below_c, 2.0)
        self.assertEqual(tp.PROFILE_00013.supply_ceiling_c, 45.0)

    def test_unreachable_open_then_wait_never_closes(self):
        waiting = tp.decide_three_point(
            supply_c=36.0, target_c=42.0, position_percent=100.0, pump_on=True,
        )
        self.assertEqual(waiting["state"], "waiting_for_target")
        self.assertEqual(waiting["action"], "hold")
        opening = tp.decide_three_point(
            supply_c=36.0, target_c=42.0, position_percent=20.0, pump_on=True,
        )
        self.assertEqual(opening["action"], "open")
        self.assertNotEqual(opening["action"], "close")
        # After a prior hot run, still open fully when short of the band —
        # 100 % without the target is not a fault (Fanda).
        again = tp.decide_three_point(
            supply_c=42.0, target_c=45.0, position_percent=40.0, pump_on=True,
        )
        self.assertEqual(again["state"], "opening")
        self.assertEqual(again["action"], "open")
        self.assertEqual(again["reason"], "below_band")
        short = tp.decide_three_point(
            supply_c=41.0, target_c=42.0, position_percent=40.0, pump_on=True,
        )
        self.assertEqual(short["action"], "open")
        self.assertEqual(short["reason"], "below_target")

    def test_above_target_and_ceiling_only_close(self):
        above = tp.decide_three_point(
            supply_c=43.0, target_c=42.0, position_percent=70.0, pump_on=True,
        )
        self.assertEqual(above["state"], "closing_to_band")
        self.assertEqual(above["action"], "close")
        self.assertEqual(above["reason"], "above_target")
        ceiling = tp.decide_three_point(
            supply_c=46.0, target_c=42.0, position_percent=70.0, pump_on=True,
        )
        self.assertEqual(ceiling["action"], "close")
        self.assertEqual(ceiling["reason"], "supply_ceiling")
        at_cap = tp.decide_three_point(
            supply_c=45.0, target_c=45.0, position_percent=80.0, pump_on=True,
        )
        self.assertNotEqual(at_cap["action"], "open")

    def test_band_hold_and_pump_off(self):
        # Below the setpoint and not yet reached: keep opening.
        mid = tp.decide_three_point(
            supply_c=41.0, target_c=42.0, position_percent=55.0, pump_on=True,
        )
        self.assertEqual(mid["state"], "opening")
        self.assertEqual(mid["action"], "open")
        # After the setpoint was reached, hold inside [target-2, target].
        high = tp.decide_three_point(
            supply_c=41.8, target_c=42.0, position_percent=55.0, pump_on=True,
            target_reached=True,
        )
        self.assertEqual(high["action"], "hold")
        self.assertEqual(high["reason"], "in_band")
        low = tp.decide_three_point(
            supply_c=40.1, target_c=42.0, position_percent=55.0, pump_on=True,
            target_reached=True,
        )
        self.assertEqual(low["action"], "hold")
        self.assertEqual(low["reason"], "in_band")
        at_set = tp.decide_three_point(
            supply_c=42.0, target_c=42.0, position_percent=55.0, pump_on=True,
        )
        self.assertEqual(at_set["action"], "hold")
        below = tp.decide_three_point(
            supply_c=39.5, target_c=42.0, position_percent=55.0, pump_on=True,
            target_reached=True,
        )
        self.assertEqual(below["action"], "open")
        off = tp.decide_three_point(
            supply_c=41.0, target_c=42.0, position_percent=55.0, pump_on=False,
        )
        self.assertEqual(off["state"], "closed_waiting_pump")
        stale = tp.decide_three_point(
            supply_c=None, target_c=42.0, position_percent=55.0,
            pump_on=True, supply_ok=False,
        )
        self.assertEqual(stale["action"], "hold")


class BandPlantReplay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.patches = [
            patch.object(m, "CONFIG_PATH", root / "cfg.json"),
            patch.object(m, "STATUS_PATH", root / "state.json"),
            patch.object(m, "LAST_PULSE_PATH", root / "last.json"),
            patch.object(m, "POSITION_PATH", root / "pos.json"),
            patch.object(m, "CALIBRATION_PATH", root / "cal.json"),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def arm(self, rig, target_c):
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
        cfg = m._load(m.CONFIG_PATH)
        cfg["target_c"] = float(target_c)
        cfg["setpoint_accepted"] = True
        cfg["setpoint_source"] = "local_saved"
        cfg["setpoint_accepted_utc"] = datetime.now(timezone.utc).isoformat()
        m._atomic(m.CONFIG_PATH, cfg)
        self.assertTrue(m.is_armed({"device_uuid": m.UUID}))
        self.assertNotIn("hold_band_below_c", cfg)

    def _seed(self, percent):
        m._atomic(m.POSITION_PATH, {
            "schema": 1,
            "position_percent": percent,
            "calibrated": True,
            "source": "plant",
            "motion": "hold",
            "hold_in_band_since_utc": None,
            "last_calibrated_utc": None,
        })

    def _position(self):
        raw = m._load(m.POSITION_PATH).get("position_percent")
        return 0.0 if raw is None else float(raw)

    def _blend(self, temp, t_hot, t_ret, tau, dt):
        opening = max(0.0, min(1.0, self._position() / 100.0))
        teq = t_ret + (t_hot - t_ret) * opening
        return temp + (teq - temp) * (1.0 - math.exp(-max(dt, 0.1) / tau))

    def test_source_cannot_reach_target_waits_at_open_stop(self):
        """AKU/TČ equilibrium 36 °C, target 42 °C. Open to 100 %, never close."""
        rig = _Rig(temp=30.0)
        self.arm(rig, 42.0)
        self._seed(12.0)
        temp = 30.0
        closes = 0
        opens = 0
        waits = 0
        for _ in range(16):
            rig.temp = temp
            rig.reported_at = datetime.now(timezone.utc)
            out = m.cycle(**rig.kwargs())
            self.assertNotEqual(out["action"], "close")
            if out["action"] == "open":
                opens += 1
                dt = float(out["seconds"]) + float(out.get("settle_pause_s") or 0)
            else:
                self.assertEqual(out["action"], "hold_waiting_for_target")
                self.assertEqual(out["regulation_phase"], "waiting_for_target")
                waits += 1
                dt = 1.0
            closes += rig.writes.count((m.CLOSE, True))
            temp = self._blend(temp, t_hot=36.0, t_ret=28.0, tau=50.0, dt=dt)
            self.assertLess(temp, 40.0)
        self.assertGreaterEqual(opens, 8)
        self.assertGreaterEqual(waits, 1)
        self.assertEqual(rig.writes.count((m.CLOSE, True)), 0)
        self.assertGreaterEqual(self._position(), 99.0)
        self.assertLess(temp, 38.0)

    def test_fanda_cold_wait_then_slow_rise_into_band(self):
        """Fanda: cold AKU → hold 100 %; then source rises past target → ease into band.

        No slam to 0 %, no pump off, no treating 100 %-without-target as a fault.
        """
        import f47_local_pumps_00013 as pumps
        from test_f47_local_pumps_00013 import fire_cfg, house_cfg

        rig = _Rig(temp=30.0)
        self.arm(rig, 42.0)
        self._seed(10.0)
        actual = 30.0
        seen = 30.0
        sim_s = 0.0
        trail = [(0.0, 30.0)]
        base = datetime(2026, 12, 12, 18, 0, tzinfo=timezone.utc)
        hot_since = None
        latched = False
        t_hot = 36.0
        waited = False
        closed_after = False
        slams = 0
        pump_offs = 0
        # Reach 100 % and wait on a cold source, then heat the source so the
        # delayed supply climbs past the target and the valve must close into
        # the band — without slamming to 0 % or dropping the pump.
        for i in range(90):
            if waited and t_hot < 45.0:
                # Hot enough to cross the 42 °C target into the band / just
                # over it, but stay under the 48 °C calibrate-to-0 stop.
                t_hot = 47.0
            now = base + timedelta(seconds=sim_s)
            decision = pumps.decide_r87(
                room_c=22.0, room_ok=True, fire_c=44.0, fire_ok=True,
                floor_c=seen, floor_ok=True,
                house=house_cfg(constant_target_c=23.0, hysteresis_c=0.2),
                fireplace=fire_cfg(44.0, 39.0),
                heating_allowed=True, floor_hot_limit_c=45.0,
                previous_house_demand=True, previous_fire_on=True,
                now_utc=now, previous_overheat_latched=latched,
                floor_hot_since=hot_since,
            )
            if decision["floor_pump"] is False:
                pump_offs += 1
            pump_on = bool(decision["floor_pump"])
            latched = bool(decision["floor_overheat_latched"])
            hot_since = decision["floor_hot_since"]
            rig.pump = "on" if pump_on else "off"
            rig.temp = seen
            rig.reported_at = datetime.now(timezone.utc)
            out = m.cycle(
                identity={"device_uuid": m.UUID},
                read=rig.read, registry=rig.registry, devices=rig.devices,
                switch=rig.switch, wait=rig.sleep,
                pump_off_for_s=None if pump_on else 0.0,
            )
            if out["action"] == "closing_pump_off_done":
                slams += 1
            if out["action"] == "hold_waiting_for_target":
                waited = True
                pos = self._position()
                self.assertGreaterEqual(pos, 99.0)
                # Open-limit wait: keep a real % (no wrap/neznámá / fake ~10 %).
                disk = m._load(m.POSITION_PATH)
                self.assertIsNotNone(disk.get("position_percent"))
                self.assertGreaterEqual(float(disk["position_percent"]), 99.0)
                self.assertNotAlmostEqual(
                    float(disk["position_percent"]), 10.0, places=0
                )
            if waited and out["action"] == "close":
                closed_after = True
                # CLOSE decreases from the held open %, not from a reset 0.
                self.assertLess(self._position(), 100.0)
                self.assertGreater(self._position(), 0.0)
            if out["action"] in ("open", "close"):
                dt = float(out["seconds"]) + float(out.get("settle_pause_s") or 0)
            else:
                dt = 2.0
            actual = self._blend(actual, t_hot=t_hot, t_ret=28.0, tau=18.0, dt=dt)
            sim_s += dt
            trail.append((sim_s, actual))
            cutoff = sim_s - 25.0
            seen = next((s for stamp, s in reversed(trail) if stamp <= cutoff), trail[0][1])
        self.assertTrue(waited)
        self.assertTrue(closed_after)
        self.assertEqual(slams, 0)
        self.assertEqual(pump_offs, 0)
        self.assertNotEqual(self._position(), 0.0)
        self.assertGreater(seen, 40.0)
        self.assertLessEqual(seen, 45.0)
        self.assertGreater(self._position(), 15.0)

    def test_source_can_reach_target_then_holds_band(self):
        """Hot source. Valve opens, crosses the target, then stays in the band."""
        rig = _Rig(temp=30.0)
        self.arm(rig, 38.0)
        self._seed(15.0)
        temp = 30.0
        saw_open_before_close = False
        opened = False
        closed_after_reach = False
        min_pos_after_reach = 100.0
        reached = False
        for _ in range(50):
            rig.temp = temp
            rig.reported_at = datetime.now(timezone.utc)
            out = m.cycle(**rig.kwargs())
            if out["action"] == "open":
                opened = True
                if not closed_after_reach:
                    saw_open_before_close = True
                dt = float(out["seconds"]) + float(out.get("settle_pause_s") or 0)
            elif out["action"] == "close":
                self.assertGreaterEqual(temp, 36.0)
                if temp >= 38.0 or reached:
                    closed_after_reach = True
                dt = float(out["seconds"]) + float(out.get("settle_pause_s") or 0)
            else:
                dt = 1.0
            if temp >= 38.0:
                reached = True
            if reached:
                min_pos_after_reach = min(min_pos_after_reach, self._position())
            temp = self._blend(temp, t_hot=55.0, t_ret=26.0, tau=40.0, dt=dt)
        self.assertTrue(opened)
        self.assertTrue(saw_open_before_close)
        self.assertTrue(reached)
        self.assertTrue(closed_after_reach)
        self.assertGreater(min_pos_after_reach, 15.0)
        self.assertLess(temp, 42.0)
        self.assertGreater(temp, 34.0)

    def test_band_wiggle_does_not_slam_shut(self):
        """Supply wandering inside and just over the band only takes short steps."""
        rig = _Rig(temp=41.0)
        self.arm(rig, 42.0)
        self._seed(60.0)
        samples = [41.2, 41.9, 42.4, 41.5, 40.2, 41.0, 42.1, 40.9]
        far = m.PULSE_SECONDS_FAR
        reached = False
        for sample in samples:
            rig.temp = sample
            rig.reported_at = datetime.now(timezone.utc)
            before = self._position()
            out = m.cycle(**rig.kwargs())
            if sample + 1e-9 >= 42.0:
                reached = True
            if sample > 42.0:
                self.assertIn(out["action"], ("close", "hold_in_band"))
            elif reached and 40.0 <= sample <= 42.0:
                self.assertEqual(out["action"], "hold_in_band")
            elif sample < 42.0:
                self.assertIn(out["action"], ("open", "hold_waiting_for_target"))
            if sample < 40.0:
                self.assertIn(out["action"], ("open", "hold_waiting_for_target"))
            if out["action"] in ("open", "close"):
                self.assertLess(float(out["seconds"]), far)
                self.assertLess(abs(self._position() - before), 8.0)
        self.assertGreater(self._position(), 40.0)
        self.assertLess(self._position(), 80.0)

    def test_pump_off_closes_then_pump_on_reopens(self):
        """Water already in the band and the pump off still closes to 0 %."""
        rig = _Rig(temp=41.5)
        self.arm(rig, 42.0)
        self._seed(48.0)
        rig.pump = "off"
        rig.reported_at = datetime.now(timezone.utc)
        closed = m.cycle(**rig.kwargs())
        self.assertEqual(closed["regulation_phase"], "closed_waiting_pump")
        self.assertEqual(float(closed["position_percent"]), 0.0)
        again = m.cycle(**rig.kwargs())
        self.assertEqual(again["action"], "hold_pump_off_closed")
        rig.pump = "on"
        rig.temp = 33.0
        rig.reported_at = datetime.now(timezone.utc)
        resumed = m.cycle(**rig.kwargs())
        self.assertEqual(resumed["action"], "open")
        self.assertEqual(resumed["regulation_phase"], "opening")

    def test_soft_window_silence_still_regulates(self):
        # 0.1.235: 600 s silence is normal for sleepy OWON — not floor_stale.
        rig = _Rig(temp=30.0)
        self.arm(rig, 42.0)
        self._seed(25.0)
        rig.reported_at = datetime.now(timezone.utc) - timedelta(seconds=600)
        out = m.cycle(**rig.kwargs())
        self.assertIn(out["action"], ("open", "hold_in_band", "close"))

    def test_emergency_stale_supply_does_not_move(self):
        rig = _Rig(temp=30.0)
        self.arm(rig, 42.0)
        self._seed(25.0)
        rig.reported_at = datetime.now(timezone.utc) - timedelta(hours=7)
        with self.assertRaisesRegex(m.LocalSafetyStop, "floor_stale"):
            m.cycle(**rig.kwargs())
        self.assertEqual(rig.writes, [])
        self.assertEqual(self._position(), 25.0)

    def test_above_target_never_opens_even_under_45(self):
        """43 °C at a 42 °C target closes. 46 °C still closes (under the 48 °C fault)."""
        rig = _Rig(temp=43.0)
        self.arm(rig, 42.0)
        for sample in (43.0, 44.5, 46.0):
            rig.temp = sample
            rig.writes.clear()
            self._seed(70.0)
            rig.reported_at = datetime.now(timezone.utc)
            out = m.cycle(**rig.kwargs())
            self.assertEqual(out["action"], "close", sample)
            self.assertEqual(out["regulation_phase"], "closing_to_band")
            self.assertNotIn((m.OPEN, True), rig.writes)
            self.assertEqual(out["supply_ceiling_c"], 45.0)
            if sample > 45.0:
                self.assertEqual(out["decision_reason"], "supply_ceiling")
            else:
                self.assertEqual(out["decision_reason"], "above_target")

    def test_aku_46_target_45_does_not_hunt_pump_or_slam_valve(self):
        """Portal after 0.1.229: room 22 / target 23, fire on, AKU 46, valve 45.

        Supply reaches the sensor 45 s after the valve moves, so the first
        opening runs past the band and the valve then has to close. 0.1.229
        turned the pump off on the first sample at 48 °C and the mixer then
        ran the 150 s close to 0 %. This plant keeps _5 on and damps inside
        the band instead of travelling back to the stop.
        """
        import f47_local_pumps_00013 as pumps
        from test_f47_local_pumps_00013 import fire_cfg, house_cfg

        rig = _Rig(temp=40.0)
        self.arm(rig, 45.0)
        self._seed(40.0)
        actual = 40.0
        seen = 40.0
        sim_s = 0.0
        trail = [(0.0, 40.0)]
        base = datetime(2026, 12, 12, 18, 0, tzinfo=timezone.utc)
        hot_since = None
        latched = False
        pump_on = True
        positions = []
        actions = []
        slams = 0
        pump_offs = 0
        for _ in range(36):
            now = base + timedelta(seconds=sim_s)
            decision = pumps.decide_r87(
                room_c=22.0, room_ok=True, fire_c=44.0, fire_ok=True,
                floor_c=seen, floor_ok=True,
                house=house_cfg(constant_target_c=23.0, hysteresis_c=0.2),
                fireplace=fire_cfg(44.0, 39.0),
                heating_allowed=True, floor_hot_limit_c=45.0,
                previous_house_demand=True, previous_fire_on=True,
                now_utc=now, previous_overheat_latched=latched,
                floor_hot_since=hot_since,
            )
            if decision["floor_pump"] is False:
                pump_offs += 1
            pump_on = bool(decision["floor_pump"])
            latched = bool(decision["floor_overheat_latched"])
            hot_since = decision["floor_hot_since"]
            rig.pump = "on" if pump_on else "off"
            rig.temp = seen
            rig.reported_at = datetime.now(timezone.utc)
            out = m.cycle(
                identity={"device_uuid": m.UUID},
                read=rig.read, registry=rig.registry, devices=rig.devices,
                switch=rig.switch, wait=rig.sleep,
                pump_off_for_s=None if pump_on else 0.0,
            )
            actions.append(out["action"])
            if out["action"] == "closing_pump_off_done":
                slams += 1
            positions.append(self._position())
            if out["action"] in ("open", "close"):
                dt = float(out["seconds"]) + float(out.get("settle_pause_s") or 0)
            else:
                dt = 1.0
            actual = self._blend(actual, t_hot=46.0, t_ret=28.0, tau=20.0, dt=dt)
            sim_s += dt
            trail.append((sim_s, actual))
            cutoff = sim_s - 45.0
            seen = next((sample for stamp, sample in reversed(trail) if stamp <= cutoff), trail[0][1])
        self.assertEqual(pump_offs, 0)
        self.assertEqual(slams, 0)
        self.assertGreater(min(positions), 20.0)
        self.assertLess(max(positions[-8:]) - min(positions[-8:]), 2.0)
        self.assertTrue(any(a == "open" for a in actions))
        self.assertGreater(seen, 43.0)
        self.assertLess(seen, 45.5)
        self.assertNotEqual(self._position(), 0.0)
        self.assertTrue(
            any(a == "hold_in_band" for a in actions) or any(a == "close" for a in actions)
        )

    def test_falling_aku_does_not_close_valve_in_band(self):
        """Target 45 °C, supply in band, AKU/source falling: hold, then 100 % wait.

        0.1.236 closed on the 45 °C ceiling / band_high edge while Fanda's
        rule is only [target-2, target] on the floor sensor — never on AKU.
        """
        rig = _Rig(temp=44.2)
        self.arm(rig, 45.0)
        self._seed(72.0)
        t_hot = 50.0
        temp = 44.2
        closes_while_in_band = 0
        waited = False
        reached = False
        for _ in range(40):
            rig.temp = temp
            rig.reported_at = datetime.now(timezone.utc)
            out = m.cycle(**rig.kwargs())
            if temp + 1e-9 >= 45.0:
                reached = True
            if 43.0 <= temp <= 45.0:
                if reached and temp <= 45.0:
                    self.assertEqual(out["action"], "hold_in_band", temp)
                else:
                    self.assertIn(out["action"], ("open", "hold_waiting_for_target"), temp)
                if out["action"] == "close":
                    closes_while_in_band += 1
            if temp < 43.0:
                self.assertIn(out["action"], ("open", "hold_waiting_for_target"))
                self.assertNotEqual(out["action"], "close")
            if out["action"] == "hold_waiting_for_target":
                waited = True
                self.assertGreaterEqual(self._position(), 99.0)
            if out["action"] in ("open", "close"):
                dt = float(out["seconds"]) + float(out.get("settle_pause_s") or 0)
            else:
                dt = 2.0
            t_hot = max(32.0, t_hot - 0.8)
            temp = self._blend(temp, t_hot=t_hot, t_ret=28.0, tau=25.0, dt=dt)
        self.assertEqual(closes_while_in_band, 0)
        self.assertTrue(waited)
        self.assertGreaterEqual(self._position(), 99.0)

    def test_fireplace_on_spike_48_calibrates_zero_then_opens_to_band(self):
        """Fanda 0.1.238: krbové čerpadlo ON, skok >48 °C → kalibrace na 0,
        pak postupné otevírání do [target-2, target] bez čekání na AKU.
        """
        import f47_local_pumps_00013 as pumps
        from test_f47_local_pumps_00013 import fire_cfg, house_cfg

        now = datetime(2026, 12, 13, 18, 0, tzinfo=timezone.utc)
        r87 = pumps.decide_r87(
            room_c=22.0, room_ok=True, fire_c=55.0, fire_ok=True,
            floor_c=49.2, floor_ok=True,
            house=house_cfg(constant_target_c=23.0, hysteresis_c=0.2),
            fireplace=fire_cfg(44.0, 39.0),
            heating_allowed=True, floor_hot_limit_c=45.0,
            previous_house_demand=True, previous_fire_on=True,
            now_utc=now,
        )
        self.assertTrue(r87["fire_pump"])
        self.assertTrue(r87["floor_pump"])
        self.assertEqual(r87["floor_overheat_reason"], "floor_hot_confirming")

        rig = _Rig(temp=49.2)
        self.arm(rig, 45.0)
        self._seed(80.0)
        rig.pump = "on"
        rig.reported_at = datetime.now(timezone.utc)
        calibrated = m.cycle(**rig.kwargs())
        self.assertEqual(calibrated["action"], "closing_overheat_done")
        self.assertEqual(float(calibrated["position_percent"]), 0.0)
        self.assertTrue(calibrated.get("overheat_calibrated"))
        self.assertIn((m.CLOSE, True), rig.writes)
        self.assertNotIn((m.OPEN, True), rig.writes)
        held = m.cycle(**rig.kwargs())
        self.assertEqual(held["action"], "hold_overheat_closed")
        self.assertEqual(self._position(), 0.0)

        # Cool under 48 °C with a cold AKU: open gradually from 0, never wait
        # on the tank, never slam open with a far pulse.
        actual = 40.0
        seen = 40.0
        sim_s = 0.0
        trail = [(0.0, 40.0)]
        t_hot = 36.0
        opened = 0
        far = m.PULSE_SECONDS_FAR
        max_open_s = 0.0
        for _ in range(90):
            rig.temp = seen
            rig.reported_at = datetime.now(timezone.utc)
            out = m.cycle(**rig.kwargs())
            self.assertNotEqual(out["action"], "close")
            self.assertNotEqual(out["action"], "closing_pump_off_done")
            if out["action"] == "open":
                opened += 1
                pulse = float(out["seconds"])
                max_open_s = max(max_open_s, pulse)
                self.assertLess(pulse, far)
                self.assertEqual(pulse, float(m.PULSE_SECONDS_NEAR))
                self.assertTrue(out.get("overheat_resume"))
                dt = pulse + float(out.get("settle_pause_s") or 0)
            elif out["action"] == "hold_waiting_for_target":
                self.assertGreaterEqual(self._position(), 99.0)
                dt = 2.0
            else:
                dt = 2.0
            actual = self._blend(actual, t_hot=t_hot, t_ret=28.0, tau=20.0, dt=dt)
            sim_s += dt
            trail.append((sim_s, actual))
            cutoff = sim_s - 20.0
            seen = next((s for stamp, s in reversed(trail) if stamp <= cutoff), trail[0][1])
        self.assertGreaterEqual(opened, 4)
        self.assertLess(max_open_s, far)
        self.assertGreaterEqual(self._position(), 99.0)
        self.assertLess(seen, 43.0)

        # Source recovers: climb into the band and hold, no second 0 % slam.
        t_hot = 52.0
        in_band = False
        slams = 0
        for _ in range(50):
            rig.temp = seen
            rig.reported_at = datetime.now(timezone.utc)
            out = m.cycle(**rig.kwargs())
            if out["action"] in ("closing_overheat_done", "closing_pump_off_done"):
                slams += 1
            if out["action"] in ("open", "close"):
                dt = float(out["seconds"]) + float(out.get("settle_pause_s") or 0)
            else:
                dt = 2.0
            if 43.0 <= seen <= 45.0:
                in_band = True
                self.assertIn(
                    out["action"],
                    ("hold_in_band", "close", "open", "hold_waiting_for_target"),
                )
            actual = self._blend(actual, t_hot=t_hot, t_ret=28.0, tau=18.0, dt=dt)
            sim_s += dt
            trail.append((sim_s, actual))
            cutoff = sim_s - 20.0
            seen = next((s for stamp, s in reversed(trail) if stamp <= cutoff), trail[0][1])
            if seen > 47.5:
                seen = 47.5
                actual = 47.5
        self.assertEqual(slams, 0)
        self.assertTrue(in_band)
        self.assertGreater(self._position(), 10.0)
        self.assertNotEqual(self._position(), 0.0)

    def test_supply_spike_to_48_closes_without_dropping_the_pump(self):
        import f47_local_pumps_00013 as pumps
        from test_f47_local_pumps_00013 import fire_cfg, house_cfg

        rig = _Rig(temp=46.0)
        self.arm(rig, 45.0)
        self._seed(80.0)
        now = datetime(2026, 12, 12, 18, 0, tzinfo=timezone.utc)
        decision = pumps.decide_r87(
            room_c=22.0, room_ok=True, fire_c=44.0, fire_ok=True,
            floor_c=48.2, floor_ok=True,
            house=house_cfg(constant_target_c=23.0, hysteresis_c=0.2),
            fireplace=fire_cfg(44.0, 39.0),
            heating_allowed=True, floor_hot_limit_c=45.0,
            previous_house_demand=True, previous_fire_on=True,
            now_utc=now,
        )
        self.assertTrue(decision["floor_pump"])
        self.assertEqual(decision["floor_overheat_reason"], "floor_hot_confirming")
        rig.temp = 48.2
        rig.reported_at = datetime.now(timezone.utc)
        out = m.cycle(
            identity={"device_uuid": m.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch, wait=rig.sleep,
        )
        self.assertEqual(out["action"], "closing_overheat_done")
        self.assertNotEqual(out["action"], "closing_pump_off_done")
        self.assertEqual(self._position(), 0.0)
        later = now + timedelta(seconds=61)
        held = pumps.decide_r87(
            room_c=22.0, room_ok=True, fire_c=44.0, fire_ok=True,
            floor_c=48.2, floor_ok=True,
            house=house_cfg(constant_target_c=23.0, hysteresis_c=0.2),
            fireplace=fire_cfg(44.0, 39.0),
            heating_allowed=True, floor_hot_limit_c=45.0,
            previous_house_demand=True, previous_fire_on=True,
            now_utc=later, floor_hot_since=decision["floor_hot_since"],
        )
        self.assertFalse(held["floor_pump"])
        rig.pump = "off"
        pending = m.cycle(
            identity={"device_uuid": m.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch, wait=rig.sleep, pump_off_for_s=5.0,
        )
        self.assertEqual(pending["action"], "hold_pump_off_pending")
        self.assertEqual(self._position(), 0.0)
        slammed = m.cycle(
            identity={"device_uuid": m.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch, wait=rig.sleep, pump_off_for_s=60.0,
        )
        self.assertEqual(slammed["action"], "closing_pump_off_done")
        self.assertEqual(self._position(), 0.0)

    def test_portal_26_9_target_40_holds_then_opens_when_pump_returns(self):
        """Screenshot: room 21.8/23, fire 41.7 on, AKU 30.7, supply 26.9, valve 40.

        R87 still wants _5 on. A sticky off must not slam the 150 s close and
        must not open with no flow either: hold through the settle window,
        then open once the pump is back on. A sustained off (room satisfied)
        still closes to 0 % even when the cooled supply sits under the band.
        """
        import f47_local_pumps_00013 as pumps
        from test_f47_local_pumps_00013 import fire_cfg, house_cfg

        now = datetime(2026, 12, 12, 19, 17, tzinfo=timezone.utc)
        decision = pumps.decide_r87(
            room_c=21.8, room_ok=True, fire_c=41.7, fire_ok=True,
            floor_c=26.9, floor_ok=True,
            house=house_cfg(constant_target_c=23.0, hysteresis_c=0.2),
            fireplace=fire_cfg(44.0, 39.0),
            heating_allowed=True, floor_hot_limit_c=45.0,
            previous_house_demand=True, previous_fire_on=True,
            buffer_c=30.7, buffer_ok=True, buffer_threshold_c=80.0,
            valve_present=True, valve_target_c=40.0,
            now_utc=now,
        )
        self.assertTrue(decision["house_demand"])
        self.assertTrue(decision["fire_demand"])
        self.assertFalse(decision["floor_hot_limit"])
        self.assertTrue(decision["floor_pump"])
        self.assertEqual(decision["floor_reason"], "floor_demand")
        self.assertNotEqual(decision["floor_reason"], "floor_hot_limit")
        blocked = pumps.decide_r87(
            room_c=21.8, room_ok=True, fire_c=41.7, fire_ok=True,
            floor_c=26.9, floor_ok=True,
            house=house_cfg(constant_target_c=23.0, hysteresis_c=0.2),
            fireplace=fire_cfg(44.0, 39.0),
            heating_allowed=False, floor_hot_limit_c=45.0,
            previous_house_demand=True, previous_fire_on=True,
            now_utc=now,
        )
        self.assertFalse(blocked["floor_pump"])
        self.assertEqual(blocked["floor_reason"], "floor_heating_blocked")

        rig = _Rig(temp=26.9)
        self.arm(rig, 40.0)
        self._seed(60.0)
        rig.pump = "off"
        rig.reported_at = datetime.now(timezone.utc)
        pending = m.cycle(
            identity={"device_uuid": m.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch, wait=rig.sleep, pump_off_for_s=5.0,
        )
        self.assertEqual(pending["action"], "hold_pump_off_pending")
        self.assertEqual(self._position(), 60.0)
        self.assertNotEqual(pending["action"], "closing_pump_off_done")
        self.assertNotEqual(pending["action"], "open")
        rig.pump = "on"
        opened = m.cycle(**rig.kwargs())
        self.assertEqual(opened["action"], "open")
        self.assertGreater(self._position(), 60.0)
        self._seed(60.0)
        rig.pump = "off"
        slam = m.cycle(
            identity={"device_uuid": m.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch, wait=rig.sleep, pump_off_for_s=60.0,
        )
        self.assertEqual(slam["action"], "closing_pump_off_done")
        self.assertEqual(self._position(), 0.0)

    def test_room_satisfied_cold_supply_still_closes_to_zero(self):
        """After the room hits target, _5 stays off and supply cools under band.

        0.1.230 opened in that state (short_of_heat). Fanda's rule is pump off
        → calibrate / close to 0 % and wait for the next demand.
        """
        rig = _Rig(temp=26.9)
        self.arm(rig, 40.0)
        self._seed(55.0)
        rig.pump = "off"
        rig.reported_at = datetime.now(timezone.utc)
        pending = m.cycle(
            identity={"device_uuid": m.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch, wait=rig.sleep, pump_off_for_s=12.0,
        )
        self.assertEqual(pending["action"], "hold_pump_off_pending")
        self.assertEqual(self._position(), 55.0)
        closed = m.cycle(
            identity={"device_uuid": m.UUID},
            read=rig.read, registry=rig.registry, devices=rig.devices,
            switch=rig.switch, wait=rig.sleep, pump_off_for_s=60.0,
        )
        self.assertEqual(closed["action"], "closing_pump_off_done")
        self.assertEqual(self._position(), 0.0)
