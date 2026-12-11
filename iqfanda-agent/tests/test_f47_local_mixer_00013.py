"""F47 R172: exact-model HA-only mixing — proportional pulse / 60 s settle."""
import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timedelta,timezone
from unittest.mock import patch
import f47_local_mixer_00013 as m

class Rig:
    def __init__(self,temp=36.8,age=3):
        self.temp=temp
        self.age=age
        self.reported_at=datetime.now(timezone.utc)-timedelta(seconds=age)
        self.pump="on"
        self.states={m.OPEN:"off",m.CLOSE:"off"}
        self.writes=[]
        self.sleeps=[]
    def read(self,e):
        if e==m.FLOOR:
            return {"state":str(self.temp),"last_reported":
                self.reported_at.isoformat()}
        if e==m.PUMP:
            return {"state":self.pump}
        return {"state":self.states[e]}
    def registry(self,e):return m.REGISTRY
    def devices(self):
        return [{"ieee":m.IEEE,"model":"MINI-ZB2GS","manufacturer":"SONOFF",
                "signature":{"endpoints":{"1":{"input_clusters":[6]},
                                          "2":{"input_clusters":[6]}}}}]
    def switch(self,*,entity_id,desired_on):
        self.writes.append((entity_id,desired_on))
        self.states[entity_id]="on" if desired_on else "off"
    def sleep(self,s):
        self.sleeps.append(s)
    def kwargs(self):
        return {"identity":{"device_uuid":m.UUID},"read":self.read,
                "registry":self.registry,"devices":self.devices,
                "switch":self.switch,"wait":self.sleep}

class LocalMixerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config=patch.object(m,"CONFIG_PATH",Path(self.tmp.name)/"cfg.json")
        self.status=patch.object(m,"STATUS_PATH",Path(self.tmp.name)/"state.json")
        self.pulse=patch.object(m,"LAST_PULSE_PATH",Path(self.tmp.name)/"last.json")
        self.position=patch.object(m,"POSITION_PATH",Path(self.tmp.name)/"pos.json")
        self.calibration=patch.object(m,"CALIBRATION_PATH",Path(self.tmp.name)/"cal.json")
        self.config.start();self.status.start();self.pulse.start()
        self.position.start();self.calibration.start()
        self.addCleanup(self.config.stop);self.addCleanup(self.status.stop)
        self.addCleanup(self.pulse.stop)
        self.addCleanup(self.position.stop);self.addCleanup(self.calibration.stop)
    def activate(self,rig=None):
        rig=rig or Rig()
        m.enable(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"mode":"local_ha_only_v1",
                "target_c":30.0,"pulse_seconds":m.PULSE_SECONDS,
                "pause_seconds":m.PAUSE_SECONDS},
            read=rig.read,registry=rig.registry,devices=rig.devices)
        return rig
    def test_enable_is_read_only_and_exact(self):
        rig=self.activate()
        self.assertEqual(rig.writes,[])
        self.assertTrue(m.is_armed({"device_uuid":m.UUID}))
        self.assertFalse(m.is_armed({"device_uuid":"00012"}))
        cfg=json.loads(m.CONFIG_PATH.read_text())
        self.assertEqual(cfg["pulse_seconds"],m.PULSE_SECONDS)
        self.assertEqual(cfg["pause_seconds"],m.PAUSE_SECONDS)
    def test_existing_3_second_config_works_after_upgrade(self):
        rig=self.activate(Rig(temp=30.4))
        cfg=m._load(m.CONFIG_PATH)
        cfg["pulse_seconds"]=3.0
        cfg["pause_seconds"]=15.0
        cfg["target_c"]=38.0
        m._atomic(m.CONFIG_PATH,cfg)
        self.assertTrue(m.is_armed({"device_uuid":m.UUID}))
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["action"],"open")
        self.assertEqual(result["seconds"],m.PULSE_SECONDS_FAR)
        self.assertIn(m.PULSE_SECONDS_FAR,rig.sleeps)
        self.assertEqual(m._load(m.CONFIG_PATH)["pulse_seconds"],3.0)
        self.assertEqual(m._load(m.CONFIG_PATH)["target_c"],38.0)
    def test_existing_5_second_config_works_after_upgrade(self):
        rig=self.activate(Rig(temp=36.8))
        cfg=m._load(m.CONFIG_PATH)
        cfg["pulse_seconds"]=5.0
        cfg["pause_seconds"]=15.0
        m._atomic(m.CONFIG_PATH,cfg)
        self.assertTrue(m.is_armed({"device_uuid":m.UUID}))
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["action"],"close")
        self.assertEqual(result["seconds"],m.PULSE_SECONDS_FAR)
        self.assertEqual(m._load(m.CONFIG_PATH)["pulse_seconds"],5.0)
    def test_reject_out_of_band_timing_config(self):
        """Configurable timing is allowed in-band; out-of-band pause/pulse disarms."""
        rig=self.activate()
        cfg=m._load(m.CONFIG_PATH)
        cfg["pulse_seconds"]=4.0  # valid base within 1–6 s
        m._atomic(m.CONFIG_PATH,cfg)
        self.assertTrue(m.is_armed({"device_uuid":m.UUID}))
        cfg["pause_seconds"]=5.0  # below PAUSE_SECONDS_MIN=15
        m._atomic(m.CONFIG_PATH,cfg)
        self.assertFalse(m.is_armed({"device_uuid":m.UUID}))
        self.assertEqual(rig.writes,[])
        cfg["pause_seconds"]=60.0
        cfg["pulse_seconds"]=99.0  # above PULSE_BASE_MAX
        m._atomic(m.CONFIG_PATH,cfg)
        self.assertFalse(m.is_armed({"device_uuid":m.UUID}))
    def test_wrong_model_never_arms(self):
        rig=Rig()
        with self.assertRaises(m.LocalSafetyStop):
            m.enable(identity={"device_uuid":"00012"},
                payload={"serial":m.SERIAL,"mode":"local_ha_only_v1",
                    "target_c":30.0,"pulse_seconds":m.PULSE_SECONDS,
                    "pause_seconds":m.PAUSE_SECONDS},
                read=rig.read,registry=rig.registry,devices=rig.devices)
        self.assertEqual(rig.writes,[])
    def test_adaptive_pulse_near_mid_far(self):
        # Proportional: clamp(min, base*|ΔT|/ref, max); defaults min=1.5, base=2.5@1.5°C, max=12.0
        self.assertEqual(m.pulse_seconds_for_error(0.6),m.PULSE_SECONDS_NEAR)
        self.assertEqual(m.pulse_seconds_for_error(1.5),m.PULSE_SECONDS_MID)
        self.assertEqual(m.pulse_seconds_for_error(2.0),round(2.5*2.0/1.5,2))
        self.assertEqual(m.pulse_seconds_for_error(2.9),round(2.5*2.9/1.5,2))
        # Far ceiling (~12 s) reached around |ΔT| >= 7.2 °C with defaults.
        self.assertEqual(m.pulse_seconds_for_error(7.2),m.PULSE_SECONDS_FAR)
        self.assertEqual(m.pulse_seconds_for_error(18.5),m.PULSE_SECONDS_FAR)
        self.assertEqual(m.pulse_seconds_for_error(0.9),1.5)
    def test_close_far_error_uses_far_pulse(self):
        # Large under-temp: 24.5 → 43 °C hits far ceiling (12 s OPEN).
        rig=self.activate(Rig(temp=24.5))
        cfg=m._load(m.CONFIG_PATH);cfg["target_c"]=43.0;m._atomic(m.CONFIG_PATH,cfg)
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["action"],"open")
        self.assertEqual(result["seconds"],m.PULSE_SECONDS_FAR)
        self.assertIn(m.PULSE_SECONDS_FAR,rig.sleeps)
        self.assertIn((m.OPEN,True),rig.writes)
        self.assertIn((m.OPEN,False),rig.writes)
        self.assertIn((m.CLOSE,False),rig.writes)
        self.assertNotIn((m.CLOSE,True),rig.writes)
        self.assertEqual(rig.states[m.CLOSE],"off")
        self.assertEqual(rig.states[m.OPEN],"off")
    def test_near_band_uses_short_pulse(self):
        rig=self.activate(Rig(temp=30.7))
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["action"],"close")
        self.assertEqual(result["seconds"],m.PULSE_SECONDS_NEAR)
        self.assertIn(m.PULSE_SECONDS_NEAR,rig.sleeps)
    def test_three_pulses_then_sample_budget(self):
        # Modest |ΔT| keeps pulse <6 s → full budget of 3 pulses / OWON sample.
        rig=self.activate(Rig(temp=32.0))
        expected_pulse=round(2.5*abs(32.0-30.0)/1.5,2)
        for count in range(1,4):
            event=m.cycle(**rig.kwargs())
            self.assertEqual(event["action"],"close")
            self.assertEqual(event["completed_pulses_on_sample"],count)
            self.assertEqual(rig.states[m.OPEN],"off")
            self.assertEqual(rig.states[m.CLOSE],"off")
        self.assertEqual(rig.sleeps.count(expected_pulse),3)
        self.assertEqual(rig.writes.count((m.CLOSE,True)),3)
        hold=m.cycle(**rig.kwargs())
        self.assertEqual(hold["action"],"hold_sample_motion_budget")
        self.assertEqual(hold["completed_pulses_on_sample"],3)
        self.assertEqual(rig.writes.count((m.CLOSE,True)),3)
    def test_new_owon_report_renews_movement_budget(self):
        rig=self.activate(Rig(temp=32.0))
        for _ in range(3):m.cycle(**rig.kwargs())
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"hold_sample_motion_budget")
        rig.reported_at=datetime.now(timezone.utc)
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["action"],"close")
        self.assertEqual(result["completed_pulses_on_sample"],1)
        self.assertEqual(rig.writes.count((m.CLOSE,True)),4)
    def test_long_pulse_reduces_sample_budget(self):
        # |ΔT| large → ~12 s pulse → only 1 pulse per OWON sample (anti-overshoot).
        rig=self.activate(Rig(temp=24.5))
        cfg=m._load(m.CONFIG_PATH);cfg["target_c"]=43.0;m._atomic(m.CONFIG_PATH,cfg)
        first=m.cycle(**rig.kwargs())
        self.assertEqual(first["action"],"open")
        self.assertEqual(first["seconds"],m.PULSE_SECONDS_FAR)
        self.assertEqual(first["max_pulses_per_report"],1)
        hold=m.cycle(**rig.kwargs())
        self.assertEqual(hold["action"],"hold_sample_motion_budget")
        self.assertEqual(rig.writes.count((m.OPEN,True)),1)
    def test_sensor_age_over_180_holds_and_does_not_actuate(self):
        rig=self.activate(Rig(temp=35.0,age=200))
        report=m.cycle(**rig.kwargs())
        self.assertEqual(report["action"],"hold_sensor_too_old_for_pulse")
        self.assertEqual(rig.writes,[])
    def test_change_direction_requires_new_owon_report(self):
        rig=self.activate(Rig(temp=32.0))
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"close")
        rig.temp=28.0  # Must not reverse on an unchanged timestamp
        report=m.cycle(**rig.kwargs())
        self.assertEqual(report["action"],"hold_direction_changed_wait_new_owon")
        self.assertNotIn((m.OPEN,True),rig.writes)
    def test_legacy_last_report_record_counts_first_pulse(self):
        rig=self.activate(Rig(temp=32.0))
        m._atomic(m.LAST_PULSE_PATH,{
            "last_report_epoch":rig.reported_at.timestamp(),
            "direction":"close"})
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["completed_pulses_on_sample"],2)
        self.assertEqual(m._load(m.LAST_PULSE_PATH)["pulse_count"],2)
    def test_corrupt_ledger_never_resets_budget_to_zero(self):
        rig=self.activate()
        m.LAST_PULSE_PATH.write_text('{"last_report_epoch":"bad"}')
        with self.assertRaisesRegex(m.LocalSafetyStop,"pulse_ledger_corrupt"):
            m.cycle(**rig.kwargs())
        self.assertEqual(rig.writes,[])
    def test_owon_time_regression_no_motion(self):
        rig=self.activate()
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"close")
        rig.reported_at=rig.reported_at-timedelta(seconds=2)
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"hold_owon_report_regressed")
        self.assertEqual(rig.writes.count((m.CLOSE,True)),1)
    def test_floor_stale_is_safe_hold_in_main_loop(self):
        rig=self.activate(Rig(age=1))
        rig.reported_at=datetime.now(timezone.utc)-timedelta(seconds=600)
        seen=[]
        def sleep(seconds):
            seen.append(seconds)
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run_forever(read=rig.read,registry=rig.registry,devices=rig.devices,
                switch=rig.switch,sleep=sleep,
                load_identity=lambda:{"device_uuid":m.UUID})
        self.assertEqual(m._load(m.STATUS_PATH)["status"],"hold")
        self.assertNotIn((m.CLOSE,True),rig.writes)
        # Interruptible settle sleeps ≤1 s chunks (wake on queued calibrate/manual).
        self.assertEqual(seen,[min(1.0, m.PAUSE_SECONDS)])
    def test_dynamic_target_38_opens_at_29_9(self):
        # 29.9 vs 30.0 is inside 0.5 C deadband; 38 C target must open.
        rig=self.activate(Rig(temp=29.9))
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"hold_in_band")
        target=m.set_local_target(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"mode":"local_setpoint_only",
                     "old_target_c":30.0,"target_c":38.0},read=rig.read)
        self.assertEqual(target["action"],"local_setpoint_saved")
        self.assertFalse(target["actuation"])
        self.assertEqual(rig.writes,[])
        report=m.cycle(**rig.kwargs())
        self.assertEqual(report["action"],"open")
        self.assertIn((m.OPEN,True),rig.writes)
        self.assertNotIn((m.CLOSE,True),rig.writes)
        self.assertEqual(m._load(m.CONFIG_PATH)["target_c"],38)
        self.assertEqual(m._load(m.STATUS_PATH)["target_c"],38)
    def test_cloud_bridge_setpoint_without_old_target(self):
        """Portal Speciální Save uses source=cloud_floor_mixing_v1 (no CAS old)."""
        rig=self.activate(Rig(temp=29.9))
        out=m.set_local_target(
            identity={"device_uuid":m.UUID},
            payload={
                "serial":m.SERIAL,
                "mode":"local_setpoint_only",
                "target_c":38.0,
                "source":"cloud_floor_mixing_v1",
            },
            read=rig.read,
        )
        self.assertEqual(out["action"],"local_setpoint_saved")
        self.assertEqual(out["source"],"cloud_floor_mixing_v1")
        self.assertEqual(out["old_target_c"],30.0)
        self.assertFalse(out["actuation"])
        self.assertEqual(rig.writes,[])
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"open")
    def test_cloud_bridge_persists_step_and_pause_locally(self):
        """Cloud delivers timing once; Agent keeps it after restart (no cloud loop)."""
        rig=self.activate(Rig(temp=29.9))
        out=m.set_local_target(
            identity={"device_uuid":m.UUID},
            payload={
                "serial":m.SERIAL,
                "mode":"local_setpoint_only",
                "target_c":38.0,
                "source":"cloud_floor_mixing_v1",
                "pulse_seconds":2.0,
                "pause_seconds":90.0,
                "pulse_seconds_min":1.0,
                "pulse_seconds_max":3.5,
                "pulse_error_ref_c":1.5,
            },
            read=rig.read,
        )
        self.assertEqual(out["action"],"local_setpoint_saved")
        cfg=m._load(m.CONFIG_PATH)
        self.assertEqual(cfg["pulse_seconds"],2.0)
        self.assertEqual(cfg["pause_seconds"],90.0)
        self.assertEqual(cfg["pulse_seconds_min"],1.0)
        self.assertEqual(cfg["pulse_seconds_max"],3.5)
        self.assertEqual(cfg["pulse_error_ref_c"],1.5)
        self.assertTrue(m.is_armed({"device_uuid":m.UUID}))
        # Proportional uses persisted base/min/max (still local, no cloud).
        self.assertEqual(m.pulse_seconds_for_error(1.5),2.0)
        self.assertEqual(m.pulse_seconds_for_error(0.3),1.0)
        self.assertEqual(m.pulse_seconds_for_error(4.0),3.5)
        report=m.cycle(**rig.kwargs())
        self.assertEqual(report["action"],"open")
        self.assertEqual(report["pause_seconds"],90.0)
    def test_portal_value_cannot_change_target_without_config_command(self):
        rig=self.activate(Rig(temp=29.9))
        self.assertEqual(m._local_target({"device_uuid":m.UUID}),30)
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"hold_in_band")
        self.assertEqual(rig.writes,[])
    def test_setpoint_update_preserves_locked_status(self):
        rig=self.activate()
        m._status("locked",reason="off_readback_unproven")
        change=m.set_local_target(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"mode":"local_setpoint_only",
                     "old_target_c":30.0,"target_c":38.0},read=rig.read)
        self.assertFalse(change["actuation"])
        state=m._load(m.STATUS_PATH)
        self.assertEqual(state["status"],"locked")
        self.assertEqual(state["reason"],"off_readback_unproven")
        self.assertEqual(state["target_c"],38)
    def test_setpoint_revision_mismatch_blocks(self):
        rig=self.activate()
        with self.assertRaisesRegex(m.LocalSafetyStop,"target_revision_mismatch"):
            m.set_local_target(identity={"device_uuid":m.UUID},
                payload={"serial":m.SERIAL,"mode":"local_setpoint_only",
                         "old_target_c":29.0,"target_c":38.0},read=rig.read)
        self.assertEqual(m._load(m.CONFIG_PATH)["target_c"],30)
    def test_setpoint_both_relays_off_required(self):
        rig=self.activate()
        rig.states[m.CLOSE]="on"
        with self.assertRaisesRegex(m.LocalSafetyStop,"setpoint_relays_not_both_off"):
            m.set_local_target(identity={"device_uuid":m.UUID},
                payload={"serial":m.SERIAL,"mode":"local_setpoint_only",
                         "old_target_c":30.0,"target_c":38.0},read=rig.read)
        self.assertEqual(m._load(m.CONFIG_PATH)["target_c"],30)
    def test_setpoint_wrong_model_never_writes(self):
        rig=self.activate()
        with self.assertRaisesRegex(m.LocalSafetyStop,"wrong_device"):
            m.set_local_target(identity={"device_uuid":"00012"},
                payload={"serial":m.SERIAL,"mode":"local_setpoint_only",
                         "old_target_c":30.0,"target_c":38.0},read=rig.read)
        self.assertEqual(m._load(m.CONFIG_PATH)["target_c"],30)
    def test_out_of_bounds_or_unknown_config_is_not_armed(self):
        rig=self.activate()
        conf=m._load(m.CONFIG_PATH)
        for invalid in (float("nan"),46,-5,False,"38"):
            conf["target_c"]=invalid
            m._atomic(m.CONFIG_PATH,conf)
            self.assertFalse(m.is_armed({"device_uuid":m.UUID}))
            self.assertEqual(rig.writes,[])
    def test_open_when_too_cold(self):
        rig=self.activate(Rig(temp=28.0))
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["action"],"open")
        self.assertIn((m.OPEN,True),rig.writes)
        self.assertNotIn((m.CLOSE,True),rig.writes)
    def test_near_target_no_actuation(self):
        # Deadband widened to 0.5 C: 30.1 and 30.4 stay in band.
        for temp in (30.1, 30.4):
            rig=Rig(temp=temp)
            # Re-arm each case with a clean config path.
            if m.CONFIG_PATH.exists():
                m.CONFIG_PATH.unlink()
            self.activate(rig)
            self.assertEqual(m.cycle(**rig.kwargs())["action"],"hold_in_band")
            self.assertEqual(rig.writes,[])
    def test_stale_owon_blocks_actuation(self):
        rig=self.activate(Rig(temp=34,age=1))
        rig.reported_at=datetime.now(timezone.utc)-timedelta(seconds=600)
        with self.assertRaisesRegex(m.LocalSafetyStop,"floor_stale"):
            m.cycle(**rig.kwargs())
        self.assertEqual(rig.writes,[])
    def test_high_temp_stops(self):
        rig=self.activate(Rig(temp=35))
        rig.temp=float(m.MAX_FLOOR_C)
        with self.assertRaises(m.LocalSafetyStop):
            m.cycle(**rig.kwargs())
        self.assertEqual(rig.writes,[])
    def test_pump_off_holds(self):
        rig=self.activate();rig.pump="off"
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"hold_pump_off")
        self.assertEqual(rig.writes,[])
    def test_wrong_registration_blocks(self):
        rig=self.activate()
        args=rig.kwargs()
        args["registry"]=lambda x:"wrong"
        with self.assertRaisesRegex(m.LocalSafetyStop,"servo_registry_drift"):
            m.cycle(**args)
        self.assertEqual(rig.writes,[])
    def test_open_relay_active_no_motor_on(self):
        """Stuck OPEN that ignores OFF must not allow a regulate pulse ON."""
        rig=self.activate();rig.states[m.OPEN]="on"
        def sticky(*,entity_id,desired_on):
            rig.writes.append((entity_id,desired_on))
            if desired_on:
                rig.states[entity_id]="on"
            elif entity_id!=m.OPEN:
                # CLOSE OFF works; OPEN stays stuck ON
                rig.states[entity_id]="off"
        args=rig.kwargs();args["switch"]=sticky
        with self.assertRaisesRegex(m.LocalSafetyStop,"off_readback_unproven"):
            m.cycle(**args)
        self.assertNotIn((m.CLOSE,True),rig.writes)
        self.assertNotIn((m.OPEN,True),rig.writes)
    def test_failed_off_latches(self):
        rig=self.activate()
        def fail_off(*,entity_id,desired_on):
            rig.writes.append((entity_id,desired_on))
            if not desired_on:
                rig.states[entity_id]="off"
                raise RuntimeError("ha_off_refused")
            rig.states[entity_id]="on"
        args=rig.kwargs();args["switch"]=fail_off
        with self.assertRaisesRegex(m.LocalSafetyStop,"off_command_failed"):
            m.cycle(**args)
        self.assertNotIn((m.OPEN,True),rig.writes)
    def test_runtime_repeats_adaptive_pulses_with_thirty_second_pause(self):
        # Modest error keeps 3-pulse sample budget; long pulses would budget=1.
        rig=self.activate(Rig(temp=32.0,age=2))
        pauses=[]
        expected_pulse=round(2.5*abs(32.0-30.0)/1.5,2)
        def wait(seconds):
            pauses.append(seconds)
            # Stop after 3 CLOSE pulses and at least one full settle window.
            if rig.writes.count((m.CLOSE,True))>=3 and sum(pauses)+1e-9>=m.PAUSE_SECONDS:
                raise KeyboardInterrupt
            if sum(pauses)>4*m.PAUSE_SECONDS:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run_forever(read=rig.read,registry=rig.registry,
                devices=rig.devices,switch=rig.switch,sleep=wait,
                pulse_wait=rig.sleep,
                load_identity=lambda:{"device_uuid":m.UUID})
        self.assertEqual(rig.sleeps.count(expected_pulse),3)
        self.assertEqual(rig.writes.count((m.CLOSE,True)),3)
        self.assertNotIn((m.OPEN,True),rig.writes)
        self.assertEqual(rig.states[m.OPEN],"off")
        self.assertEqual(rig.states[m.CLOSE],"off")
        self.assertTrue(all(s<=1.0+1e-9 for s in pauses))
    def test_startup_uses_only_local_ha_and_30s_pause(self):
        rig=self.activate()
        sleeps=[]
        def wait(seconds):
            sleeps.append(seconds)
            if sum(sleeps)+1e-9>=m.PAUSE_SECONDS:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run_forever(read=rig.read,registry=rig.registry,
                devices=rig.devices,switch=rig.switch,
                sleep=wait,load_identity=lambda:{"device_uuid":m.UUID})
        self.assertAlmostEqual(sum(sleeps),m.PAUSE_SECONDS,places=5)
        self.assertTrue(all(s<=1.0+1e-9 for s in sleeps))
        self.assertIn((m.CLOSE,True),rig.writes)
    def test_unfinished_pulse_does_not_resume(self):
        rig=self.activate()
        m._status("pulse_active",direction="close")
        sleeps=[]
        def wait(seconds):
            sleeps.append(seconds)
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run_forever(read=rig.read,registry=rig.registry,
                devices=rig.devices,switch=rig.switch,
                sleep=wait,load_identity=lambda:{"device_uuid":m.UUID})
        self.assertEqual(m._load(m.STATUS_PATH)["status"],"locked")
        self.assertEqual(sleeps,[min(1.0, m.PAUSE_SECONDS)])
        self.assertNotIn((m.CLOSE,True),rig.writes)

class MixingPlantSimulation(unittest.TestCase):
    """First-order lag plant + 120 s stroke — compare old vs new cadence.

    Tuned to R168 facts: target 38 C, start ~29.7 C, OWON can be slow
    (report_period up to minutes), full servo stroke 120 s.
    """

    def simulate(self,*,pulse_fn,pause,max_pulses,deadband,duration_s=1800,
                 report_period=40.0,tau=45.0,start_temp=29.7,valve0=0.35,
                 t_hot=55.0,t_ret=28.0,max_sample_age=180.0):
        target=38.0
        temp=start_temp
        valve=valve0
        stroke=120.0
        t=0.0
        last_report=0.0
        pulses_on_sample=0
        direction=None
        motor_on=0.0
        reversals=0
        overshoot=0.0
        peak_temp=temp
        hold_budget_events=0
        while t<duration_s:
            age=t-last_report
            if abs(temp-target)<=deadband:
                t+=pause
                teq=t_ret+(t_hot-t_ret)*valve
                temp += (teq-temp)*(1-pow(2.718281828,-pause/tau))
                peak_temp=max(peak_temp,temp)
                continue
            want="open" if temp<target else "close"
            if direction and want!=direction:
                reversals+=1
            if age>=report_period:
                last_report=t
                pulses_on_sample=0
                age=0.0
            if age>max_sample_age:
                teq=t_ret+(t_hot-t_ret)*valve
                temp += (teq-temp)*(1-pow(2.718281828,-pause/tau))
                t+=pause
                peak_temp=max(peak_temp,temp)
                continue
            if pulses_on_sample>=max_pulses:
                hold_budget_events+=1
                teq=t_ret+(t_hot-t_ret)*valve
                temp += (teq-temp)*(1-pow(2.718281828,-pause/tau))
                t+=pause
                peak_temp=max(peak_temp,temp)
                continue
            on=pulse_fn(abs(temp-target))
            # Mirror Agent pulses_budget_for_step (long pulse → fewer per sample).
            if on >= 10.0:
                budget=1
            elif on >= 6.0:
                budget=min(2,max_pulses)
            else:
                budget=max_pulses
            if pulses_on_sample>=budget:
                hold_budget_events+=1
                teq=t_ret+(t_hot-t_ret)*valve
                temp += (teq-temp)*(1-pow(2.718281828,-pause/tau))
                t+=pause
                peak_temp=max(peak_temp,temp)
                continue
            direction=want
            sign=1.0 if want=="open" else -1.0
            valve=max(0.0,min(1.0,valve+sign*(on/stroke)))
            motor_on+=on
            pulses_on_sample+=1
            settle=on+pause
            teq=t_ret+(t_hot-t_ret)*valve
            temp += (teq-temp)*(1-pow(2.718281828,-settle/tau))
            peak_temp=max(peak_temp,temp)
            if (want=="open" and temp>target) or (want=="close" and temp<target):
                overshoot=max(overshoot,abs(temp-target))
            t+=settle
        return {"final_err":abs(temp-target),"motor_on":motor_on,
                "reversals":reversals,"overshoot":overshoot,"temp":temp,
                "valve":valve,"peak_temp":peak_temp,
                "hold_budget_events":hold_budget_events}

    def _old(self,**kw):
        return self.simulate(pulse_fn=lambda d:5.0,pause=15.0,max_pulses=12,
                             deadband=0.3,**kw)

    def _new(self,**kw):
        return self.simulate(pulse_fn=m.pulse_seconds_for_error,
                             pause=m.PAUSE_SECONDS,
                             max_pulses=m.MAX_PULSES_PER_READING,
                             deadband=m.DEADBAND_C,**kw)

    def test_large_error_24p5_to_43_longer_pulse_no_overshoot(self):
        """0.1.213: 24.5→43 °C with max pulse 12 s reaches faster than old 4 s ceiling, no OS."""
        import math
        def run(hi):
            target=43.0;temp=24.5;valve=0.05;stroke=120.0;t=0.0;last=0.0;pulses=0
            motor=0.0;oshoot=0.0;peak=temp;pause=m.PAUSE_SECONDS;tau=50.0
            t_hot=50.0;t_ret=28.0;report=45.0;max_p=m.MAX_PULSES_PER_READING;db=m.DEADBAND_C
            while t<3600:
                if abs(temp-target)<=db:
                    return {"t":t,"temp":temp,"peak":peak,"overshoot":oshoot,"motor":motor,"ok":True}
                age=t-last
                want="open" if temp<target else "close"
                if age>=report:
                    last=t;pulses=0;age=0.0
                if age>180 or pulses>=max_p:
                    teq=t_ret+(t_hot-t_ret)*valve
                    temp += (teq-temp)*(1-math.exp(-pause/tau));peak=max(peak,temp)
                    if (want=="open" and temp>target) or (want=="close" and temp<target):
                        oshoot=max(oshoot,abs(temp-target))
                    t+=pause;continue
                on=round(min(hi, max(1.5, 2.5*abs(temp-target)/1.5)),2)
                budget=1 if on>=10 else (2 if on>=6 else max_p)
                if pulses>=budget:
                    teq=t_ret+(t_hot-t_ret)*valve
                    temp += (teq-temp)*(1-math.exp(-pause/tau));peak=max(peak,temp)
                    if (want=="open" and temp>target) or (want=="close" and temp<target):
                        oshoot=max(oshoot,abs(temp-target))
                    t+=pause;continue
                sign=1.0 if want=="open" else -1.0
                valve=max(0.0,min(1.0,valve+sign*(on/stroke)));motor+=on;pulses+=1
                settle=on+pause
                teq=t_ret+(t_hot-t_ret)*valve
                temp += (teq-temp)*(1-math.exp(-settle/tau));peak=max(peak,temp)
                if (want=="open" and temp>target) or (want=="close" and temp<target):
                    oshoot=max(oshoot,abs(temp-target))
                t+=settle
            return {"t":t,"temp":temp,"peak":peak,"overshoot":oshoot,"motor":motor,"ok":False}
        old=run(4.0);new=run(12.0)
        self.assertTrue(new["ok"])
        self.assertTrue(old["ok"])
        self.assertLess(new["t"], old["t"] * 0.85)
        self.assertLessEqual(new["overshoot"], 0.6)
        self.assertLessEqual(new["peak"], 43.6)
        self.assertEqual(m.pulse_seconds_for_error(18.5), m.PULSE_SECONDS_FAR)
        self.assertEqual(m.pulses_budget_for_step(12.0), 1)

    def test_new_cadence_reduces_blind_travel_and_overshoot(self):
        old=self._old()
        new=self._new()
        self.assertLess(new["final_err"],1.5)
        self.assertLess(old["final_err"],3.0)
        self.assertLess(new["motor_on"],old["motor_on"])
        self.assertLessEqual(new["reversals"],old["reversals"])
        self.assertLessEqual(new["overshoot"],old["overshoot"]+0.05)

    def test_r168_slow_owon_replay_old_vs_new(self):
        # R168: 8 min window, floor stuck ~29.7 C vs 38 C, OWON rarely updates.
        # Longer far pulses (0.1.213) may allow modest OS; sample budget=1 caps it.
        old=self._old(report_period=120.0,duration_s=900,tau=60.0)
        new=self._new(report_period=120.0,duration_s=900,tau=60.0)
        self.assertLess(new["motor_on"],old["motor_on"])
        self.assertLessEqual(new["overshoot"], 1.5)
        # New policy still makes progress toward 38 C.
        self.assertLess(new["final_err"],5.0)
        self.assertGreater(new["temp"],29.7)

    def test_fast_sensor_still_avoids_hunting(self):
        old=self._old(report_period=10.0,duration_s=1200,tau=35.0)
        new=self._new(report_period=10.0,duration_s=1200,tau=35.0)
        self.assertLess(new["reversals"],old["reversals"])
        self.assertLess(new["motor_on"],old["motor_on"])

    def test_floor_tau_variants_no_overshoot_or_stall(self):
        """Realistic underfloor delays: settle without hunting or endless wait."""
        for tau in (30.0, 60.0, 120.0, 180.0):
            with self.subTest(tau=tau):
                out=self._new(report_period=45.0,duration_s=2400,tau=tau,
                              start_temp=29.7,valve0=0.2)
                self.assertLess(out["final_err"],2.0,msg=f"tau={tau} stall")
                self.assertLessEqual(out["overshoot"],1.2,msg=f"tau={tau} overshoot")
                self.assertLessEqual(out["reversals"],6,msg=f"tau={tau} hunting")
                self.assertGreater(out["temp"],31.0,msg=f"tau={tau} no progress")

    def test_pause_default_is_sixty_seconds(self):
        self.assertEqual(m.PAUSE_SECONDS,60.0)

class OfflineLocalMixerTests(unittest.TestCase):
    """Prove mixing loop stays local HA-only across restart / no internet."""

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config=patch.object(m,"CONFIG_PATH",Path(self.tmp.name)/"cfg.json")
        self.status=patch.object(m,"STATUS_PATH",Path(self.tmp.name)/"state.json")
        self.pulse=patch.object(m,"LAST_PULSE_PATH",Path(self.tmp.name)/"last.json")
        self.position=patch.object(m,"POSITION_PATH",Path(self.tmp.name)/"pos.json")
        self.calibration=patch.object(m,"CALIBRATION_PATH",Path(self.tmp.name)/"cal.json")
        self.config.start();self.status.start();self.pulse.start()
        self.position.start();self.calibration.start()
        self.addCleanup(self.config.stop);self.addCleanup(self.status.stop)
        self.addCleanup(self.pulse.stop)
        self.addCleanup(self.position.stop);self.addCleanup(self.calibration.stop)

    def test_source_has_no_cloud_imports(self):
        import ast
        src=Path(m.__file__).read_text(encoding="utf-8")
        tree=ast.parse(src)
        banned={"requests","urllib","http.client","aiohttp","host.cloud_client",
                "cloud_client","device_config.load_cached_cloud_config"}
        found=set()
        for node in ast.walk(tree):
            if isinstance(node,ast.Import):
                for alias in node.names:
                    found.add(alias.name.split(".")[0])
            elif isinstance(node,ast.ImportFrom) and node.module:
                found.add(node.module.split(".")[0])
                found.add(node.module)
        self.assertFalse(banned & found)
        self.assertNotIn("cloud_client",src)
        self.assertNotIn("requests",src)
        self.assertNotIn("load_cached_cloud_config",src)

    def test_armed_config_survives_process_restart_without_internet(self):
        rig=Rig(temp=36.8)
        m.enable(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"mode":"local_ha_only_v1",
                "target_c":30.0,"pulse_seconds":m.PULSE_SECONDS,
                "pause_seconds":m.PAUSE_SECONDS},
            read=rig.read,registry=rig.registry,devices=rig.devices)
        # Simulate Agent restart: only disk config remains; no cloud fetch.
        self.assertTrue(m.is_armed({"device_uuid":m.UUID}))
        result=m.cycle(**{"identity":{"device_uuid":m.UUID},"read":rig.read,
                          "registry":rig.registry,"devices":rig.devices,
                          "switch":rig.switch,"wait":rig.sleep})
        self.assertEqual(result["action"],"close")
        self.assertIn((m.CLOSE,True),rig.writes)

    def test_setpoint_persists_locally_after_restart(self):
        rig=Rig(temp=29.9)
        m.enable(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"mode":"local_ha_only_v1",
                "target_c":30.0,"pulse_seconds":m.PULSE_SECONDS,
                "pause_seconds":m.PAUSE_SECONDS},
            read=rig.read,registry=rig.registry,devices=rig.devices)
        m.set_local_target(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"mode":"local_setpoint_only",
                     "old_target_c":30.0,"target_c":38.0},read=rig.read)
        # Restart: target must still be 38 from local JSON, not portal.
        self.assertEqual(m._local_target({"device_uuid":m.UUID}),38.0)
        report=m.cycle(**{"identity":{"device_uuid":m.UUID},"read":rig.read,
                          "registry":rig.registry,"devices":rig.devices,
                          "switch":rig.switch,"wait":rig.sleep})
        self.assertEqual(report["action"],"open")

    def test_overheat_guard_blocks_without_cloud(self):
        # Arm while safe, then floor rises — guard must trip without any cloud.
        rig=Rig(temp=36.0)
        m.enable(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"mode":"local_ha_only_v1",
                "target_c":30.0,"pulse_seconds":m.PULSE_SECONDS,
                "pause_seconds":m.PAUSE_SECONDS},
            read=rig.read,registry=rig.registry,devices=rig.devices)
        rig.temp=float(m.MAX_FLOOR_C)  # at/above hard stop (48 °C after 0.1.213)
        with self.assertRaises(m.LocalSafetyStop) as caught:
            m.cycle(**{"identity":{"device_uuid":m.UUID},"read":rig.read,
                       "registry":rig.registry,"devices":rig.devices,
                       "switch":rig.switch,"wait":rig.sleep})
        self.assertEqual(str(caught.exception),"floor_overheat_or_invalid")
        self.assertEqual(rig.writes,[])

    def test_pump_off_is_local_hold(self):
        rig=Rig(temp=36.0)
        m.enable(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"mode":"local_ha_only_v1",
                "target_c":30.0,"pulse_seconds":m.PULSE_SECONDS,
                "pause_seconds":m.PAUSE_SECONDS},
            read=rig.read,registry=rig.registry,devices=rig.devices)
        rig.pump="off"
        self.assertEqual(
            m.cycle(**{"identity":{"device_uuid":m.UUID},"read":rig.read,
                       "registry":rig.registry,"devices":rig.devices,
                       "switch":rig.switch,"wait":rig.sleep})["action"],
            "hold_pump_off")
        self.assertEqual(rig.writes,[])

if __name__=="__main__": unittest.main()
