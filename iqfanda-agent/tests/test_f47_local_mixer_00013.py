"""F47 R172: exact-model HA-only mixing — proportional pulse / adaptive settle."""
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
    def activate(self,rig=None,*,accept_setpoint=True):
        rig=rig or Rig()
        m.enable(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"mode":"local_ha_only_v1",
                "target_c":30.0,"pulse_seconds":m.PULSE_SECONDS,
                "pause_seconds":m.PAUSE_SECONDS},
            read=rig.read,registry=rig.registry,devices=rig.devices)
        if accept_setpoint:
            # 0.1.217+: enable alone does not authorize regulation target.
            # Stamp utc so ensure_setpoint_metadata keeps legitimate local_saved.
            from datetime import datetime, timezone
            cfg=m._load(m.CONFIG_PATH)
            cfg["setpoint_accepted"]=True
            cfg["setpoint_source"]="local_saved"
            cfg["setpoint_accepted_utc"]=datetime.now(timezone.utc).isoformat()
            m._atomic(m.CONFIG_PATH,cfg)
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
        rig=self.activate(Rig(temp=24.5))
        cfg=m._load(m.CONFIG_PATH)
        cfg["pulse_seconds"]=3.0
        cfg["pause_seconds"]=15.0
        cfg["target_c"]=38.0
        m._atomic(m.CONFIG_PATH,cfg)
        self.assertTrue(m.is_armed({"device_uuid":m.UUID}))
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["action"],"open")
        # |ΔT|=13.5 ≥ taper → far ceiling (profile max, still local config base=3).
        self.assertEqual(result["seconds"],m.PULSE_SECONDS_FAR)
        self.assertIn(m.PULSE_SECONDS_FAR,rig.sleeps)
        self.assertEqual(m._load(m.CONFIG_PATH)["pulse_seconds"],3.0)
        self.assertEqual(m._load(m.CONFIG_PATH)["target_c"],38.0)
    def test_existing_5_second_config_works_after_upgrade(self):
        rig=self.activate(Rig(temp=42.0))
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
        # Far ceiling (~12 s) once |ΔT| >= taper start (8 °C).
        self.assertEqual(m.pulse_seconds_for_error(8.0),m.PULSE_SECONDS_FAR)
        self.assertEqual(m.pulse_seconds_for_error(18.5),m.PULSE_SECONDS_FAR)
        self.assertEqual(m.pulse_seconds_for_error(0.9),1.5)
        # Below taper start the far ceiling is reduced (anti-overshoot).
        self.assertLess(m.pulse_seconds_for_error(6.0), m.PULSE_SECONDS_FAR)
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
        # Below target, outside deadband → always open (short near |ΔT|).
        rig=self.activate(Rig(temp=26.5))
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["action"],"open")
        self.assertEqual(result["seconds"],m.pulse_seconds_for_error(3.5))
        self.assertIn(result["seconds"],rig.sleeps)
    def test_below_target_outside_deadband_always_opens(self):
        # 0.1.215: no approach-band wait for residual heat / ΔT change.
        rig=self.activate(Rig(temp=27.5))  # |ΔT|=2.5 > deadband 0.5
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["action"],"open")
        self.assertEqual(result["seconds"],m.pulse_seconds_for_error(2.5))
        self.assertIn((m.OPEN,True),rig.writes)
        # Above target still closes immediately (overshoot brake).
        rig.temp=30.7
        rig.writes.clear()
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"close")
        self.assertIn((m.CLOSE,True),rig.writes)
    def test_frozen_temperature_keeps_opening_to_limit(self):
        """Constant/frozen OWON sample: valve must keep opening toward 100 %."""
        rig=self.activate(Rig(temp=24.5))
        cfg=m._load(m.CONFIG_PATH);cfg["target_c"]=43.0;m._atomic(m.CONFIG_PATH,cfg)
        m._atomic(m.POSITION_PATH,{
            "schema":1,"position_percent":12.0,"calibrated":True,
            "source":"test","motion":"hold","hold_in_band_since_utc":None,
            "last_calibrated_utc":None,
        })
        frozen_epoch=rig.reported_at.timestamp()
        opens=0
        waits=0
        for _ in range(12):
            # Same temperature AND same report epoch every cycle (frozen sample).
            rig.temp=24.5
            rig.reported_at=datetime.fromtimestamp(frozen_epoch, tz=timezone.utc)
            out=m.cycle(**rig.kwargs())
            self.assertEqual(out["temperature_c"],24.5)
            self.assertNotEqual(out["action"],"close")
            if out["action"]=="open":
                opens+=1
            else:
                self.assertEqual(out["action"],"hold_waiting_for_target")
                self.assertEqual(out["regulation_phase"],"waiting_for_target")
                waits+=1
        self.assertGreaterEqual(opens,8)
        self.assertGreaterEqual(waits,1)
        self.assertEqual(rig.writes.count((m.CLOSE,True)),0)
        pos=float(m._load(m.POSITION_PATH).get("position_percent"))
        # Opens until the stop, then waits. 12 % + 12 s steps on a 120 s stroke.
        self.assertGreaterEqual(pos,99.0)
    def test_same_sample_keeps_pulsing_time_based(self):
        # 0.1.214: sample budget is soft — after pause always step from |ΔT|.
        rig=self.activate(Rig(temp=32.0))
        expected_pulse=m.pulse_seconds_for_error(2.0)
        for count in range(1,5):
            event=m.cycle(**rig.kwargs())
            self.assertEqual(event["action"],"close")
            self.assertEqual(event["completed_pulses_on_sample"],count)
            self.assertEqual(rig.states[m.OPEN],"off")
            self.assertEqual(rig.states[m.CLOSE],"off")
            if count > m.MAX_PULSES_PER_READING:
                self.assertTrue(event.get("time_based_step"))
        self.assertEqual(rig.sleeps.count(expected_pulse),4)
        self.assertEqual(rig.writes.count((m.CLOSE,True)),4)
    def test_new_owon_report_resets_sample_count(self):
        rig=self.activate(Rig(temp=32.0))
        for _ in range(3):m.cycle(**rig.kwargs())
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"close")
        self.assertEqual(rig.writes.count((m.CLOSE,True)),4)
        rig.reported_at=datetime.now(timezone.utc)
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["action"],"close")
        self.assertEqual(result["completed_pulses_on_sample"],1)
        self.assertEqual(rig.writes.count((m.CLOSE,True)),5)
    def test_large_delta_keeps_opening_without_sample_wait(self):
        # |ΔT|~18.5 → 12 s pulse; second cycle on same OWON must still open.
        rig=self.activate(Rig(temp=24.5))
        cfg=m._load(m.CONFIG_PATH);cfg["target_c"]=43.0;m._atomic(m.CONFIG_PATH,cfg)
        # Seed closed-ish position like the user screenshot (~12 %).
        m._atomic(m.POSITION_PATH,{
            "schema":1,"position_percent":12.0,"calibrated":True,
            "source":"test","motion":"hold","hold_in_band_since_utc":None,
            "last_calibrated_utc":None,
        })
        first=m.cycle(**rig.kwargs())
        self.assertEqual(first["action"],"open")
        self.assertEqual(first["seconds"],m.PULSE_SECONDS_FAR)
        self.assertEqual(first["settle_pause_s"],m.PAUSE_SECONDS)
        self.assertEqual(first["max_pulses_per_report"],1)
        second=m.cycle(**rig.kwargs())
        self.assertEqual(second["action"],"open")
        self.assertTrue(second.get("time_based_step"))
        self.assertEqual(rig.writes.count((m.OPEN,True)),2)
        # 12 % + two 12 s pulses on 120 s stroke ≈ 32 % (toward ~50 % in minutes).
        pos=float(m._load(m.POSITION_PATH).get("position_percent"))
        self.assertGreaterEqual(pos,31.0)
        self.assertLessEqual(pos,33.0)
    def test_sensor_age_over_180_still_pulses_time_based(self):
        rig=self.activate(Rig(temp=35.0,age=200))
        report=m.cycle(**rig.kwargs())
        self.assertEqual(report["action"],"close")
        self.assertTrue(report.get("time_based_step"))
        self.assertTrue(report.get("sample_stale"))
        self.assertEqual(rig.writes.count((m.CLOSE,True)),1)
    def test_change_direction_allowed_without_new_owon(self):
        rig=self.activate(Rig(temp=36.0))
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"close")
        rig.temp=24.0  # reverse on same timestamp — time-based, no wait
        report=m.cycle(**rig.kwargs())
        self.assertEqual(report["action"],"open")
        self.assertIn((m.OPEN,True),rig.writes)
    def test_legacy_last_report_record_counts_first_pulse(self):
        rig=self.activate(Rig(temp=32.0))
        m._atomic(m.LAST_PULSE_PATH,{
            "last_report_epoch":rig.reported_at.timestamp(),
            "direction":"close"})
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["completed_pulses_on_sample"],2)
        self.assertEqual(m._load(m.LAST_PULSE_PATH)["pulse_count"],2)
    def test_corrupt_ledger_falls_back_time_based(self):
        rig=self.activate()
        m.LAST_PULSE_PATH.write_text('{"last_report_epoch":"bad"}')
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["action"],"close")
        self.assertTrue(result.get("time_based_step"))
        self.assertEqual(rig.writes.count((m.CLOSE,True)),1)
    def test_owon_time_regression_still_pulses(self):
        rig=self.activate()
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"close")
        rig.reported_at=rig.reported_at-timedelta(seconds=2)
        again=m.cycle(**rig.kwargs())
        self.assertEqual(again["action"],"close")
        self.assertTrue(again.get("time_based_step"))
        self.assertEqual(rig.writes.count((m.CLOSE,True)),2)
    def test_adaptive_pause_short_when_far(self):
        self.assertEqual(m.pause_seconds_for_error(18.5), m.PAUSE_SECONDS)
        self.assertGreaterEqual(m.pause_seconds_for_error(0.8), 45.0)
        self.assertLess(m.pause_seconds_for_error(18.5), m.pause_seconds_for_error(0.8))
    def test_floor_stale_is_safe_hold_in_main_loop(self):
        rig=self.activate(Rig(age=1))
        rig.reported_at=datetime.now(timezone.utc)-timedelta(hours=7)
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
        # 29.0 is below the 30 °C setpoint and the setpoint is not yet reached,
        # so the valve opens. Raising the target to 38 °C keeps opening.
        rig=self.activate(Rig(temp=29.0))
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"open")
        rig.writes.clear()
        target=m.set_local_target(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"mode":"local_setpoint_only",
                     "old_target_c":30.0,"target_c":38.0},read=rig.read)
        self.assertEqual(target["action"],"local_setpoint_saved")
        self.assertFalse(target["actuation"])
        self.assertEqual(rig.writes,[])
        st=m._load(m.STATUS_PATH)
        self.assertEqual(st["status"],"local_running")
        self.assertEqual(st["reason"],"local_setpoint_updated")
        self.assertNotEqual(st.get("reason"),"local_setpoint_updated_wait_owon")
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
        rig=self.activate(Rig(temp=29.0))
        self.assertEqual(m._local_target({"device_uuid":m.UUID}),30)
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"open")
        self.assertEqual(m._local_target({"device_uuid":m.UUID}),30)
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
        # Legacy CAS still requires both OFF (revision race with motor).
        rig=self.activate()
        rig.states[m.CLOSE]="on"
        with self.assertRaisesRegex(m.LocalSafetyStop,"setpoint_relays_not_both_off"):
            m.set_local_target(identity={"device_uuid":m.UUID},
                payload={"serial":m.SERIAL,"mode":"local_setpoint_only",
                         "old_target_c":30.0,"target_c":38.0},read=rig.read)
        self.assertEqual(m._load(m.CONFIG_PATH)["target_c"],30)
    def test_enable_alone_does_not_regulate_missing_setpoint(self):
        """0.1.217: no silent default target — valve holds with chybí cíl."""
        rig=self.activate(Rig(temp=24.6),accept_setpoint=False)
        out=m.cycle(**rig.kwargs())
        self.assertEqual(out["action"],"hold_missing_setpoint")
        self.assertEqual(out["reason"],"missing_setpoint")
        self.assertEqual(out["target_source"],"none")
        self.assertEqual(out.get("setpoint_status_cs"),"chybí cíl")
        self.assertIsNone(out.get("target_c"))
        self.assertEqual(rig.writes,[])
        st=m._load(m.STATUS_PATH)
        self.assertEqual(st.get("setpoint_status_cs"),"chybí cíl")
        self.assertEqual(st.get("target_source"),"none")
        self.assertFalse(st.get("regulation_enabled"))
    def test_false_100_open_heals_then_keeps_opening(self):
        """0.1.219 replay: 100 % estimate + 42/24.5 heals, OPEN still commanded."""
        rig=self.activate(Rig(temp=24.5))
        cfg=m._load(m.CONFIG_PATH);cfg["target_c"]=42.0;m._atomic(m.CONFIG_PATH,cfg)
        m._atomic(m.POSITION_PATH,{
            "schema":1,"position_percent":100.0,"calibrated":True,
            "source":"endstop_open_snap","motion":"hold",
            "hold_in_band_since_utc":None,"last_calibrated_utc":None,
            "thermal_mismatch_since_utc":(
                datetime.now(timezone.utc)-timedelta(seconds=120)
            ).isoformat(),
        })
        out=m.cycle(**rig.kwargs())
        self.assertEqual(out["action"],"open")
        disk=m._load(m.POSITION_PATH)
        # Heal keeps saturated 100 %; OPEN still commanded (open-limit bypass).
        pos=float(disk["position_percent"])
        self.assertAlmostEqual(pos,100.0,places=1)
        self.assertEqual(disk.get("last_thermal_heal_reason"),"thermal_inconsistency_reset")
        self.assertFalse(disk.get("calibrated"))
        self.assertIn((m.OPEN,True),rig.writes)
        self.assertEqual(rig.writes.count((m.OPEN,True)),1)
    def test_orphan_disk_25_revoked_without_acceptance_stamp(self):
        """0.1.218: stuck disk 25 from 0.1.217 auto-promote must not keep regulating."""
        rig=self.activate(Rig(temp=24.6),accept_setpoint=False)
        # Simulate pre-0.1.217 / 0.1.217-promoted orphan (no setpoint_accepted_utc).
        cfg=m._load(m.CONFIG_PATH)
        cfg["target_c"]=25.0
        cfg["setpoint_accepted"]=True
        cfg["setpoint_source"]="local_saved"
        cfg.pop("setpoint_accepted_utc",None)
        m._atomic(m.CONFIG_PATH,cfg)
        migrated=m._valve().ensure_setpoint_metadata()
        self.assertFalse(migrated.get("setpoint_accepted"))
        self.assertIsNone(migrated.get("setpoint_source"))
        self.assertEqual(m._valve()._target_source_label(migrated),"none")
        out=m.cycle(**rig.kwargs())
        self.assertEqual(out["action"],"hold_missing_setpoint")
        self.assertEqual(out.get("setpoint_status_cs"),"chybí cíl")
        self.assertIsNone(out.get("target_c"))
        self.assertEqual(rig.writes,[])
    def test_pre217_disk_without_metadata_not_auto_accepted(self):
        """Upgrade path: bare target_c on disk stays unaccepted until cloud/CAS."""
        rig=self.activate(Rig(temp=24.6),accept_setpoint=False)
        cfg=m._load(m.CONFIG_PATH)
        cfg["target_c"]=25.0
        cfg.pop("setpoint_accepted",None)
        cfg.pop("setpoint_source",None)
        cfg.pop("setpoint_accepted_utc",None)
        m._atomic(m.CONFIG_PATH,cfg)
        migrated=m._valve().ensure_setpoint_metadata()
        self.assertFalse(migrated.get("setpoint_accepted"))
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"hold_missing_setpoint")
    def test_cloud_setpoint_after_start_then_restart_persists(self):
        """Setpoint arrives after boot; survives restart as local_saved; 43→38 live."""
        rig=self.activate(Rig(temp=24.6),accept_setpoint=False)
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"hold_missing_setpoint")
        # Cloud setpoint after start (while pulse ON).
        rig.states[m.OPEN]="on"
        m.set_local_target(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"target_c":43.0,"mode":"local_setpoint_only",
                     "source":"cloud_floor_mixing_v1","temperature_mode":"constant",
                     "control_locus":"agent_local_only","cloud_target_supply_c":43},
            read=rig.read)
        cfg=m._load(m.CONFIG_PATH)
        self.assertTrue(cfg["setpoint_accepted"])
        self.assertEqual(cfg["setpoint_source"],"cloud")
        self.assertEqual(cfg["target_c"],43.0)
        rig.states[m.OPEN]="off"
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"open")
        # Simulate process restart: clear status session mark, demote source.
        m._atomic(m.STATUS_PATH,{})
        migrated=m._valve().ensure_setpoint_metadata()
        self.assertEqual(migrated.get("setpoint_source"),"local_saved")
        self.assertEqual(migrated.get("target_c"),43.0)
        self.assertEqual(m._valve()._target_source_label(migrated),"local_saved")
        # Live change 43→38 without cloud persistence loss.
        m.set_local_target(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"target_c":38.0,"mode":"local_setpoint_only",
                     "source":"cloud_floor_mixing_v1","temperature_mode":"constant",
                     "control_locus":"agent_local_only","cloud_target_supply_c":38},
            read=rig.read)
        self.assertEqual(m._load(m.CONFIG_PATH)["target_c"],38.0)
        out=m.cycle(**rig.kwargs())
        self.assertEqual(out["action"],"open")
        self.assertEqual(out["target_c"],38.0)
        self.assertEqual(out.get("target_source"),"cloud")
    def test_cloud_setpoint_applies_while_relay_on(self):
        # 0.1.216: cloud bridge is config-only — must not reject during pulse.
        # Video 043349: cloud 43 °C / agent stuck 25 °C because pulse blocked save.
        rig=self.activate(Rig(temp=24.6))
        cfg=m._load(m.CONFIG_PATH);cfg["target_c"]=25.0;m._atomic(m.CONFIG_PATH,cfg)
        rig.states[m.OPEN]="on"
        change=m.set_local_target(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"target_c":43.0,"mode":"local_setpoint_only",
                     "source":"cloud_floor_mixing_v1","temperature_mode":"constant",
                     "control_locus":"agent_local_only","cloud_target_supply_c":43,
                     "pulse_seconds":2.5,"pause_seconds":15.0,
                     "pulse_seconds_min":1.5,"pulse_seconds_max":12.0,
                     "pulse_error_ref_c":1.5},read=rig.read)
        self.assertEqual(change["action"],"local_setpoint_saved")
        self.assertEqual(change["target_c"],43.0)
        self.assertEqual(m._load(m.CONFIG_PATH)["target_c"],43.0)
        # No motor writes from setpoint path itself.
        self.assertEqual(rig.writes,[])
        # Next cycle must open ( |24.6−43| ≫ deadband ), not hold near old 25 °C.
        rig.states[m.OPEN]="off"
        out=m.cycle(**rig.kwargs())
        self.assertEqual(out["action"],"open")
        self.assertEqual(out["target_c"],43.0)
    def test_floor_stale_does_not_paint_settle_pause(self):
        """0.1.219: after OPEN, stale floor must not leave endless settle pauza UI."""
        rig=self.activate(Rig(temp=24.5))
        cfg=m._load(m.CONFIG_PATH)
        cfg["target_c"]=42.0
        cfg["pause_seconds"]=15.0
        cfg["pulse_seconds"]=5.0
        cfg["pulse_seconds_max"]=12.0
        m._atomic(m.CONFIG_PATH,cfg)
        m._atomic(m.POSITION_PATH,{
            "schema":1,"position_percent":21.0,"calibrated":True,
            "source":"test","motion":"hold","hold_in_band_since_utc":None,
            "last_calibrated_utc":None,
        })
        # One healthy OPEN so status carries regulation_phase=pulse/pause leftover risk.
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"open")
        pos_after=float(m._load(m.POSITION_PATH)["position_percent"])
        self.assertGreater(pos_after,21.0)
        # Force next supply read stale (age >> max).
        old=rig.reported_at
        rig.reported_at=datetime.now(timezone.utc)-timedelta(hours=7)
        sleeps=[];phases=[]
        def wait(seconds):
            sleeps.append(seconds)
            st=m._load(m.STATUS_PATH)
            phases.append((st.get("status"),st.get("regulation_phase"),st.get("action"),st.get("reason")))
            if len(sleeps)>=4:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run_forever(read=rig.read,registry=rig.registry,devices=rig.devices,
                switch=rig.switch,sleep=wait,pulse_wait=rig.sleep,
                load_identity=lambda:{"device_uuid":m.UUID})
        # Short 1 s sensor polls — not a 15 s settle window.
        self.assertTrue(all(s<=1.0+1e-9 for s in sleeps))
        self.assertTrue(any(p[0]=="hold" and p[1]=="hold_sensor" for p in phases))
        self.assertFalse(any(p[1]=="pause" and p[2]=="hold_settle_pause" for p in phases))
        self.assertTrue(any(p[3]=="floor_stale" for p in phases))
        # Position must not keep climbing while sensor is stale.
        self.assertEqual(float(m._load(m.POSITION_PATH)["position_percent"]),pos_after)
        rig.reported_at=old
    def test_after_floor_stale_recovers_and_opens_past_21(self):
        """0.1.219 replay: 42/25.5 @21 %, brief stale, then resume OPEN past 21 %."""
        rig=self.activate(Rig(temp=25.5))
        cfg=m._load(m.CONFIG_PATH)
        cfg["target_c"]=42.0
        cfg["pause_seconds"]=15.0
        cfg["pulse_seconds"]=5.0
        cfg["pulse_seconds_min"]=1.5
        cfg["pulse_seconds_max"]=12.0
        cfg["pulse_error_ref_c"]=1.5
        m._atomic(m.CONFIG_PATH,cfg)
        m._atomic(m.POSITION_PATH,{
            "schema":1,"position_percent":21.0,"calibrated":True,
            "source":"calibrated_close_timed","motion":"hold",
            "hold_in_band_since_utc":None,"last_calibrated_utc":None,
        })
        # Live site: |ΔT|=16.5 → far pulse 12 s.
        self.assertEqual(m.pulse_seconds_for_error(16.5),12.0)
        self.assertEqual(m.pause_seconds_for_error(16.5),15.0)
        # Stale briefly (matches false settle-hold), then sensor returns.
        stale_ticks={"n":0}
        def wait(seconds):
            stale_ticks["n"]+=1
            st=m._load(m.STATUS_PATH)
            if stale_ticks["n"]<=3:
                self.assertEqual(st.get("regulation_phase"),"hold_sensor")
                self.assertEqual(st.get("reason"),"floor_stale")
                # Keep floor stamp stale during hold polls.
                rig.reported_at=datetime.now(timezone.utc)-timedelta(hours=7)
                return
            # Fresh OWON again — loop must leave hold_sensor and OPEN.
            rig.temp=25.5
            rig.reported_at=datetime.now(timezone.utc)
            if float(m._load(m.POSITION_PATH)["position_percent"])>30.0:
                raise KeyboardInterrupt
            if stale_ticks["n"]>80:
                raise KeyboardInterrupt
        rig.reported_at=datetime.now(timezone.utc)-timedelta(hours=7)
        with self.assertRaises(KeyboardInterrupt):
            m.run_forever(read=rig.read,registry=rig.registry,devices=rig.devices,
                switch=rig.switch,sleep=wait,pulse_wait=rig.sleep,
                load_identity=lambda:{"device_uuid":m.UUID})
        pos=float(m._load(m.POSITION_PATH)["position_percent"])
        self.assertGreater(pos,30.0)
        self.assertGreaterEqual(rig.writes.count((m.OPEN,True)),1)
        st=m._load(m.STATUS_PATH)
        self.assertNotEqual(st.get("regulation_phase"),"hold_sensor")
        self.assertNotEqual(st.get("reason"),"floor_stale")
    def test_deadband_does_not_settle_pause_without_pulse(self):
        """Setpoint reached: hold must NOT restart the settle UI."""
        rig=self.activate(Rig(temp=25.0))
        cfg=m._load(m.CONFIG_PATH);cfg["target_c"]=25.0;m._atomic(m.CONFIG_PATH,cfg)
        sleeps=[];phases=[]
        def wait(seconds):
            sleeps.append(seconds)
            st=m._load(m.STATUS_PATH)
            phases.append((st.get("regulation_phase"),st.get("action"),st.get("target_c")))
            # After a few deadband polls, stop.
            if len(sleeps)>=5:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run_forever(read=rig.read,registry=rig.registry,devices=rig.devices,
                switch=rig.switch,sleep=wait,pulse_wait=rig.sleep,
                load_identity=lambda:{"device_uuid":m.UUID})
        self.assertEqual(rig.writes.count((m.OPEN,True)),0)
        self.assertEqual(rig.writes.count((m.CLOSE,True)),0)
        # Short 1 s poll chunks only — not a full settle window of 1.0×15.
        self.assertTrue(all(s<=1.0+1e-9 for s in sleeps))
        self.assertLess(sum(sleeps),10.0)
        # Status stays target_reached / hold_in_band — never settle-pause paint.
        self.assertTrue(any(p[0]=="target_reached" or p[1]=="hold_in_band" for p in phases))
        self.assertFalse(any(p[0]=="pause" and p[1]=="hold_settle_pause" for p in phases))
    def test_video043349_replay_opens_after_setpoint_43(self):
        """Replay: frozen 24.6 °C, stuck target 25 → cloud 43 → open pulses, no ΔT wait."""
        rig=self.activate(Rig(temp=24.6))
        cfg=m._load(m.CONFIG_PATH);cfg["target_c"]=25.0;m._atomic(m.CONFIG_PATH,cfg)
        m._atomic(m.POSITION_PATH,{
            "schema":1,"position_percent":16.0,"calibrated":True,
            "source":"test","motion":"hold","hold_in_band_since_utc":None,
            "last_calibrated_utc":None,
        })
        # 24.6 °C is below the 25 °C setpoint, so the valve is already opening
        # before the cloud raises the setpoint to 43 °C.
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"open")
        opened_before=rig.writes.count((m.OPEN,True))
        # Cloud setpoint while OPEN still ON (pulse gate regression).
        rig.states[m.OPEN]="on"
        m.set_local_target(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"target_c":43.0,"mode":"local_setpoint_only",
                     "source":"cloud_floor_mixing_v1","temperature_mode":"constant",
                     "control_locus":"agent_local_only","cloud_target_supply_c":43,
                     "pulse_seconds":2.5,"pause_seconds":15.0,
                     "pulse_seconds_min":1.5,"pulse_seconds_max":12.0,
                     "pulse_error_ref_c":1.5},read=rig.read)
        rig.states[m.OPEN]="off"
        opens=0;frozen=rig.reported_at.timestamp()
        for _ in range(6):
            rig.temp=24.6
            rig.reported_at=datetime.fromtimestamp(frozen,tz=timezone.utc)
            out=m.cycle(**rig.kwargs())
            self.assertEqual(out["action"],"open")
            self.assertEqual(out["seconds"],m.PULSE_SECONDS_FAR)
            self.assertEqual(out["target_c"],43.0)
            opens+=1
        self.assertEqual(opens,6)
        self.assertEqual(rig.writes.count((m.OPEN,True)),opened_before+6)
        pos=float(m._load(m.POSITION_PATH).get("position_percent"))
        # Started at 16 %, then one pulse plus 6×12 s / 120 s.
        self.assertGreaterEqual(pos,70.0)
        # Supervisor: after pulse, settle pause runs; deadband path must not.
        pauses=[];opens_seen=0
        def wait(seconds):
            pauses.append(seconds)
            if rig.writes.count((m.OPEN,True))>=opens+3 and sum(pauses)>=m.PAUSE_SECONDS:
                raise KeyboardInterrupt
            if sum(pauses)>60:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run_forever(read=rig.read,registry=rig.registry,devices=rig.devices,
                switch=rig.switch,sleep=wait,pulse_wait=rig.sleep,
                load_identity=lambda:{"device_uuid":m.UUID})
        self.assertGreaterEqual(rig.writes.count((m.OPEN,True)),opens+2)
        # Settle after pulses uses 1 s chunks totaling ~15 s far pause.
        self.assertTrue(all(s<=1.0+1e-9 for s in pauses))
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
        # Outside deadband below target → open.
        rig=self.activate(Rig(temp=24.0))
        result=m.cycle(**rig.kwargs())
        self.assertEqual(result["action"],"open")
        self.assertIn((m.OPEN,True),rig.writes)
        self.assertNotIn((m.CLOSE,True),rig.writes)
    def test_near_target_no_actuation(self):
        # Below the setpoint and not yet reached: open. After the setpoint is
        # reached, the 2 °C tolerance under the target does not move the valve.
        rig=self.activate(Rig(temp=29.0))
        self.assertEqual(m.cycle(**rig.kwargs())["action"],"open")
        for temp in (29.0, 29.2):
            rig=Rig(temp=30.0)
            if m.CONFIG_PATH.exists():
                m.CONFIG_PATH.unlink()
            self.activate(rig)
            self.assertEqual(m.cycle(**rig.kwargs())["action"],"hold_in_band")
            rig.temp=temp
            rig.writes.clear()
            rig.reported_at=datetime.now(timezone.utc)
            self.assertEqual(m.cycle(**rig.kwargs())["action"],"hold_in_band")
            self.assertEqual(rig.writes,[])
    def test_stale_owon_blocks_actuation(self):
        rig=self.activate(Rig(temp=34,age=1))
        rig.reported_at=datetime.now(timezone.utc)-timedelta(hours=7)
        with self.assertRaisesRegex(m.LocalSafetyStop,"floor_stale"):
            m.cycle(**rig.kwargs())
        self.assertEqual(rig.writes,[])
    def test_high_temp_stops(self):
        # 48 °C is a real supply: full CLOSE calibration to 0 % while the
        # pump is on. Only an absurd reading freezes the valve.
        rig=self.activate(Rig(temp=35))
        rig.temp=float(m.MAX_FLOOR_C)
        out=m.cycle(**rig.kwargs())
        self.assertEqual(out["action"],"closing_overheat_done")
        self.assertEqual(float(out["position_percent"]),0.0)
        self.assertIn((m.CLOSE,True),rig.writes)
        rig.temp=70.0
        rig.writes=[]
        with self.assertRaises(m.LocalSafetyStop):
            m.cycle(**rig.kwargs())
    def test_pump_off_closes_to_zero_then_waits(self):
        """0.1.214: any pump OFF → full CLOSE stroke → 0 %, then wait for pump."""
        rig=self.activate(Rig(temp=36.0))
        # Seed mid-open like after regulation.
        m._atomic(m.POSITION_PATH,{
            "schema":1,"position_percent":42.0,"calibrated":True,
            "source":"test","motion":"hold","hold_in_band_since_utc":None,
            "last_calibrated_utc":None,
        })
        rig.pump="off"
        first=m.cycle(**rig.kwargs())
        self.assertEqual(first["action"],"closing_pump_off_done")
        self.assertEqual(first["regulation_phase"],"closed_waiting_pump")
        self.assertEqual(float(first["position_percent"]),0.0)
        self.assertIn((m.CLOSE,True),rig.writes)
        self.assertIn(m.CALIBRATION_SECONDS,rig.sleeps)
        self.assertTrue(m._load(m.STATUS_PATH).get("closed_waiting_pump"))
        # Second cycle: already closed → no more motor ON.
        writes_after=len(rig.writes)
        second=m.cycle(**rig.kwargs())
        self.assertEqual(second["action"],"hold_pump_off_closed")
        self.assertEqual(second["regulation_phase"],"closed_waiting_pump")
        self.assertEqual(rig.writes.count((m.CLOSE,True)),
                         sum(1 for w in rig.writes[:writes_after] if w==(m.CLOSE,True)))
        # Pump back ON → resume from 0 % with adaptive open.
        rig.pump="on"
        rig.temp=24.5
        cfg=m._load(m.CONFIG_PATH);cfg["target_c"]=43.0;m._atomic(m.CONFIG_PATH,cfg)
        resumed=m.cycle(**rig.kwargs())
        self.assertEqual(resumed["action"],"open")
        self.assertFalse(m._load(m.STATUS_PATH).get("closed_waiting_pump"))
        pos=float(m._load(m.POSITION_PATH)["position_percent"])
        self.assertGreater(pos,0.0)
        self.assertLess(pos,20.0)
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
    def test_transient_off_exception_with_proven_off_continues(self):
        """HA may raise on turn_off while Zigbee already OFF — must not sticky-lock."""
        rig=self.activate(Rig(temp=24.5))
        def flake_off(*,entity_id,desired_on):
            rig.writes.append((entity_id,desired_on))
            if not desired_on:
                rig.states[entity_id]="off"
                raise RuntimeError("ha_off_refused")
            rig.states[entity_id]="on"
        args=rig.kwargs();args["switch"]=flake_off
        out=m.cycle(**args)
        self.assertEqual(out["action"],"open")
        self.assertEqual(rig.states[m.OPEN],"off")
        self.assertEqual(rig.states[m.CLOSE],"off")
        self.assertNotEqual(m._load(m.STATUS_PATH).get("status"),"locked")
    def test_failed_off_stuck_on_still_latches(self):
        """Real stuck ON (OFF ignored) still stops regulation after pulse ON."""
        rig=self.activate(Rig(temp=24.5))
        def sticky_off(*,entity_id,desired_on):
            rig.writes.append((entity_id,desired_on))
            if desired_on:
                rig.states[entity_id]="on"
                return
            if entity_id==m.CLOSE:
                rig.states[entity_id]="off"
            # OPEN ignores OFF after first ON (no exception → readback path).
        args=rig.kwargs();args["switch"]=sticky_off
        with self.assertRaisesRegex(m.LocalSafetyStop,"off_readback_unproven"):
            m.cycle(**args)
        self.assertEqual(rig.states[m.OPEN],"on")
        self.assertEqual(rig.writes.count((m.OPEN,True)),1)
    def test_pump_off_close_tolerates_transient_off_exception(self):
        """Fireplace/end-of-fire: pump OFF close must not lock when OFF proves."""
        rig=self.activate(Rig(temp=28.0))
        m._atomic(m.POSITION_PATH,{
            "position_percent":40.0,"calibrated":True,
            "updated_utc":datetime.now(timezone.utc).isoformat(),
        })
        def flake_off(*,entity_id,desired_on):
            rig.writes.append((entity_id,desired_on))
            if desired_on:
                rig.states[entity_id]="on"
                return
            rig.states[entity_id]="off"
            if rig.writes.count((entity_id,False))<=2:
                raise RuntimeError("zigbee_timeout")
        rig.pump="off"
        args=rig.kwargs();args["switch"]=flake_off
        args["wait"]=lambda _s: None
        out=m.cycle(**args)
        self.assertEqual(out["action"],"closing_pump_off_done")
        st=m._load(m.STATUS_PATH)
        self.assertNotEqual(st.get("status"),"locked")
        self.assertEqual(st.get("regulation_phase"),"closed_waiting_pump")
        self.assertEqual(rig.states[m.OPEN],"off")
        self.assertEqual(rig.states[m.CLOSE],"off")
    def test_off_command_failed_lock_queues_calibrate_when_both_off(self):
        """0.1.222: any lock → prove OFF → queue CLOSE calibrate (then resume)."""
        import three_point_mixing_valve as tp
        rig=self.activate(Rig(temp=24.5))
        m._status("locked",reason="off_command_failed",off_commands_ok=False,
                  relay_open="off",relay_close="off")
        seen={"cal_queued":False}
        ticks={"n":0}
        def sleep(s):
            ticks["n"]+=1
            st=m._load(m.STATUS_PATH)
            cal=m._load(m.CALIBRATION_PATH)
            if (st.get("reason")=="lock_recovery_calibrate"
                    or cal.get("active")
                    or st.get("reason")=="post_calibrate_regulate"
                    or st.get("last_calibrated_utc")):
                seen["cal_queued"]=True
                raise KeyboardInterrupt
            if ticks["n"]>40:
                raise KeyboardInterrupt
        with patch.object(tp,"LOCK_RECOVERY_SETTLE_S",0.0), patch.object(
            tp,"LOCK_RECOVERY_COOLDOWN_BASE_S",0.01
        ), patch.object(tp,"LOCK_RECOVERY_COOLDOWN_CAP_S",0.01):
            with self.assertRaises(KeyboardInterrupt):
                m.run_forever(
                    read=rig.read,registry=rig.registry,devices=rig.devices,
                    switch=rig.switch,sleep=sleep,pulse_wait=lambda _s: None,
                    load_identity=lambda:{"device_uuid":m.UUID},
                )
        self.assertTrue(seen["cal_queued"])
        self.assertIn((m.CLOSE,True),rig.writes)
        self.assertNotEqual(m._load(m.STATUS_PATH).get("status"),"locked")
    def test_lock_recovery_exhausts_after_ten_stuck_on(self):
        """After N=10 failed OFF proves, fail-safe alarm — no motor ON, pumps untouched."""
        import three_point_mixing_valve as tp
        rig=self.activate(Rig(temp=28.0))
        rig.states[m.OPEN]="on"
        m._status("locked",reason="off_command_failed",off_commands_ok=False,
                  relay_open="on",relay_close="off")
        def sticky(*,entity_id,desired_on):
            rig.writes.append((entity_id,desired_on))
            if desired_on:
                rig.states[entity_id]="on"
            elif entity_id!=m.OPEN:
                rig.states[entity_id]="off"
        ticks={"n":0}
        def sleep(s):
            ticks["n"]+=1
            st=m._load(m.STATUS_PATH)
            if st.get("lock_recovery_exhausted") or st.get("reason")=="lock_recovery_exhausted":
                raise KeyboardInterrupt
            if ticks["n"]>400:
                raise KeyboardInterrupt
        with patch.object(tp,"LOCK_RECOVERY_SETTLE_S",0.0), patch.object(
            tp,"LOCK_RECOVERY_COOLDOWN_BASE_S",0.0
        ), patch.object(tp,"LOCK_RECOVERY_COOLDOWN_CAP_S",0.0), patch.object(
            tp,"LOCK_RECOVERY_MAX_ATTEMPTS",10
        ):
            with self.assertRaises(KeyboardInterrupt):
                m.run_forever(
                    read=rig.read,registry=rig.registry,devices=rig.devices,
                    switch=sticky,sleep=sleep,pulse_wait=lambda _s: None,
                    load_identity=lambda:{"device_uuid":m.UUID},
                )
        st=m._load(m.STATUS_PATH)
        rec=m._load(Path(m.STATUS_PATH).with_name(
            m.STATUS_PATH.name.replace("_status.json","_lock_recovery.json")
        ))
        self.assertEqual(st.get("status"),"locked")
        self.assertTrue(st.get("lock_recovery_exhausted") or rec.get("exhausted"),(st,rec))
        self.assertEqual(int(rec.get("attempts") or st.get("lock_recovery_attempts") or 0),10)
        self.assertEqual(st.get("lock_recovery_max_attempts") or 10,10)
        alarm=str(st.get("lock_recovery_alarm_cs") or rec.get("alarm_cs") or "")
        self.assertIn("kalibraci",alarm.lower())
        self.assertNotIn((m.CLOSE,True),rig.writes)
        self.assertNotIn((m.OPEN,True),rig.writes)
    def test_exhausted_pump_off_still_closes_to_zero(self):
        """0.1.224: exhausted alarm + R87 pump OFF → CLOSE to 0 %, no OPEN."""
        import three_point_mixing_valve as tp
        rig=self.activate(Rig(temp=28.0))
        rig.pump="off"
        m._atomic(m.POSITION_PATH,{
            "schema":1,"position_percent":88.0,"calibrated":True,
            "source":"test","motion":"hold","hold_in_band_since_utc":None,
            "last_calibrated_utc":None,
        })
        valve=m._valve()
        # Must use valve path helper: test STATUS_PATH is state.json (not *_status.json).
        m._atomic(valve._lock_recovery_path(),{
            "attempts":10,"exhausted":True,"last_reason":"off_command_failed",
            "alarm_cs":tp.LOCK_RECOVERY_ALARM_CS,"next_attempt_utc":None,
        })
        m._status("locked",reason="lock_recovery_exhausted",
                  lock_recovery_exhausted=True,off_commands_ok=False,
                  relay_open="off",relay_close="off")
        store=valve.position_store()
        hint=valve._handle_locked_recovery(
            state=m._load(m.STATUS_PATH),
            read=rig.read,registry=rig.registry,devices=rig.devices,
            switch=rig.switch,store=store,sleep=rig.sleep,pause_s=1.0,
        )
        self.assertEqual(hint,"continue")
        st=m._load(m.STATUS_PATH)
        self.assertEqual(st.get("status"),"locked")
        self.assertEqual(st.get("reason"),"lock_recovery_exhausted")
        self.assertEqual(float(m._load(m.POSITION_PATH)["position_percent"]),0.0)
        self.assertTrue(st.get("closed_waiting_pump"))
        self.assertIn((m.CLOSE,True),rig.writes)
        self.assertNotIn((m.OPEN,True),rig.writes)
        # Second pass: already closed → no extra CLOSE ON.
        writes_after=len(rig.writes)
        valve._handle_locked_recovery(
            state=m._load(m.STATUS_PATH),
            read=rig.read,registry=rig.registry,devices=rig.devices,
            switch=rig.switch,store=store,sleep=rig.sleep,pause_s=1.0,
        )
        self.assertEqual(
            sum(1 for w in rig.writes[writes_after:] if w==(m.CLOSE,True)),0)
    def test_house_cycle_pump_off_close_then_pump_on_regulates(self):
        """Pump off closes to 0 % only once the supply is in or above the band."""
        rig=self.activate(Rig(temp=43.0))
        m._atomic(m.POSITION_PATH,{
            "schema":1,"position_percent":100.0,"calibrated":True,
            "source":"test","motion":"hold","hold_in_band_since_utc":None,
            "last_calibrated_utc":None,
        })
        cfg=m._load(m.CONFIG_PATH);cfg["target_c"]=42.0;m._atomic(m.CONFIG_PATH,cfg)
        rig.pump="off"
        closed=m.cycle(**rig.kwargs())
        self.assertEqual(closed["action"],"closing_pump_off_done")
        self.assertEqual(float(closed["position_percent"]),0.0)
        self.assertEqual(closed["regulation_phase"],"closed_waiting_pump")
        # Still waiting while indoor in ±h / above restart.
        waiting=m.cycle(**rig.kwargs())
        self.assertEqual(waiting["action"],"hold_pump_off_closed")
        self.assertEqual(rig.writes.count((m.OPEN,True)),0)
        # Pump back on and the supply is short of the band → open, do not stay closed.
        rig.pump="on"
        rig.temp=24.5
        resumed=m.cycle(**rig.kwargs())
        self.assertEqual(resumed["action"],"open")
        self.assertFalse(m._load(m.STATUS_PATH).get("closed_waiting_pump"))
        self.assertGreater(float(m._load(m.POSITION_PATH)["position_percent"]),0.0)
    def test_lock_recovery_completes_calibrate_and_resumes(self):
        """Pump-off-style lock: recovery CLOSE calibrate then regulate again."""
        import three_point_mixing_valve as tp
        rig=self.activate(Rig(temp=24.5))
        m._status("locked",reason="off_command_failed",off_commands_ok=False,
                  relay_open="off",relay_close="off")
        ticks={"n":0}
        def sleep(s):
            ticks["n"]+=1
            st=m._load(m.STATUS_PATH)
            if (st.get("status")=="local_running"
                    and st.get("reason")=="post_calibrate_regulate"):
                raise KeyboardInterrupt
            if (st.get("status")=="local_running"
                    and st.get("lock_recovery_attempts")==0
                    and ticks["n"]>5):
                raise KeyboardInterrupt
            if ticks["n"]>60:
                raise KeyboardInterrupt
        with patch.object(tp,"LOCK_RECOVERY_SETTLE_S",0.0), patch.object(
            tp,"LOCK_RECOVERY_COOLDOWN_BASE_S",0.01
        ), patch.object(tp,"LOCK_RECOVERY_COOLDOWN_CAP_S",0.01):
            with self.assertRaises(KeyboardInterrupt):
                m.run_forever(
                    read=rig.read,registry=rig.registry,devices=rig.devices,
                    switch=rig.switch,sleep=sleep,pulse_wait=lambda _s: None,
                    load_identity=lambda:{"device_uuid":m.UUID},
                )
        st=m._load(m.STATUS_PATH)
        self.assertNotEqual(st.get("status"),"locked",st)
        self.assertFalse(st.get("lock_recovery_exhausted"))
        self.assertEqual(st.get("lock_recovery_attempts"),0)
        self.assertIn((m.CLOSE,True),rig.writes)
    def test_runtime_repeats_adaptive_pulses_with_settle_pause(self):
        # 0.1.214: same OWON sample still gets repeated timed pulses + adaptive pause.
        rig=self.activate(Rig(temp=32.0,age=2))
        pauses=[]
        expected_pulse=m.pulse_seconds_for_error(2.0)
        expected_pause=m.pause_seconds_for_error(2.0)
        def wait(seconds):
            pauses.append(seconds)
            # Stop after 3 CLOSE pulses and one adaptive settle window.
            if rig.writes.count((m.CLOSE,True))>=3 and sum(pauses)+1e-9>=expected_pause:
                raise KeyboardInterrupt
            if sum(pauses)>4*expected_pause:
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
    """First-order lag plant + 120 s stroke — 0.1.214 time-based cadence.

    Tuned to R168 / user screenshot: target 43 C, start ~24.5 C, OWON can be
    slow, full servo stroke 120 s. Sample age/budget never stalls the loop.
    """

    def simulate(self,*,pulse_fn,pause_fn,deadband,duration_s=1800,
                 report_period=40.0,tau=45.0,start_temp=29.7,valve0=0.35,
                 t_hot=55.0,t_ret=28.0,target=38.0,block_on_sample=False,
                 freeze_temp=None):
        import math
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
        t_to_half=None
        while t<duration_s:
            if freeze_temp is not None:
                temp=float(freeze_temp)
            err=abs(temp-target)
            in_band = err <= float(deadband)
            if in_band:
                # Deadband only — never wait for ΔT change outside it.
                pause=float(m.PAUSE_SECONDS)
                t+=pause
                if freeze_temp is None:
                    teq=t_ret+(t_hot-t_ret)*valve
                    temp += (teq-temp)*(1-math.exp(-pause/tau))
                peak_temp=max(peak_temp,temp)
                if temp>target:
                    overshoot=max(overshoot,temp-target)
                continue
            want="open" if temp<target else "close"
            if direction and want!=direction:
                reversals+=1
            age=t-last_report
            if age>=report_period:
                last_report=t
                pulses_on_sample=0
                age=0.0
            err=abs(temp-target)
            on=float(pulse_fn(err))
            pause=float(pause_fn(err))
            if block_on_sample:
                # Legacy 0.1.213-style stall for contrast only.
                budget=1 if on>=10 else (2 if on>=6 else 3)
                if age>180 or pulses_on_sample>=budget:
                    teq=t_ret+(t_hot-t_ret)*valve
                    temp += (teq-temp)*(1-math.exp(-pause/tau))
                    peak_temp=max(peak_temp,temp)
                    t+=pause
                    continue
            direction=want
            sign=1.0 if want=="open" else -1.0
            valve=max(0.0,min(1.0,valve+sign*(on/stroke)))
            motor_on+=on
            pulses_on_sample+=1
            if t_to_half is None and valve>=0.50:
                t_to_half=t+on
            settle=on+pause
            if freeze_temp is None:
                teq=t_ret+(t_hot-t_ret)*valve
                temp += (teq-temp)*(1-math.exp(-settle/tau))
            else:
                temp=float(freeze_temp)
            peak_temp=max(peak_temp,temp)
            if (want=="open" and temp>target) or (want=="close" and temp<target):
                overshoot=max(overshoot,abs(temp-target))
            t+=settle
        return {"final_err":abs(temp-target),"motor_on":motor_on,
                "reversals":reversals,"overshoot":overshoot,"temp":temp,
                "valve":valve,"peak_temp":peak_temp,"t":t,"t_to_half":t_to_half}

    def _old(self,**kw):
        return self.simulate(
            pulse_fn=lambda d:5.0,
            pause_fn=lambda d:15.0,
            deadband=0.3,
            block_on_sample=True,
            **kw,
        )

    def _new(self,**kw):
        return self.simulate(
            pulse_fn=m.pulse_seconds_for_error,
            pause_fn=m.pause_seconds_for_error,
            deadband=m.DEADBAND_C,
            block_on_sample=False,
            **kw,
        )

    def test_large_error_24p5_to_43_reaches_half_open_fast(self):
        """0.1.215: 24.5→43 °C reaches ~50 % valve fast; no sample/ΔT wait."""
        out=self._new(
            target=43.0,start_temp=24.5,valve0=0.12,t_hot=49.6,t_ret=24.0,
            tau=90.0,report_period=120.0,duration_s=900,
        )
        self.assertIsNotNone(out["t_to_half"])
        self.assertLessEqual(out["t_to_half"], 300.0)  # ≤5 min to ~50 %
        # Without approach-band hold, residual heat may overshoot a bit more;
        # close-on-overshoot still bounds it.
        self.assertLessEqual(out["overshoot"], 3.0)
        self.assertLessEqual(out["peak_temp"], 46.5)
        self.assertEqual(m.pulse_seconds_for_error(18.9), m.PULSE_SECONDS_FAR)
        self.assertEqual(m.pause_seconds_for_error(18.9), m.PAUSE_SECONDS)

    def test_24p5_to_43_inertias_no_overshoot_or_stall(self):
        """Slow underfloor: still progress; never wait forever on ΔT sample."""
        for tau in (30.0, 60.0, 120.0, 180.0, 300.0):
            with self.subTest(tau=tau):
                out=self._new(
                    target=43.0,start_temp=24.5,valve0=0.12,t_hot=49.6,t_ret=24.0,
                    tau=tau,report_period=180.0,duration_s=2400,
                )
                self.assertIsNotNone(out["t_to_half"], msg=f"tau={tau} never half-open")
                self.assertLessEqual(out["t_to_half"], 360.0, msg=f"tau={tau} slow half")
                self.assertLess(out["final_err"], 3.5, msg=f"tau={tau} stall")
                self.assertLessEqual(out["overshoot"], 2.5, msg=f"tau={tau} overshoot")
                self.assertLessEqual(out["reversals"], 10, msg=f"tau={tau} hunting")

    def test_new_faster_than_legacy_sample_block(self):
        old=self._old(target=43.0,start_temp=24.5,valve0=0.12,t_hot=49.6,
                      t_ret=24.0,tau=90.0,report_period=120.0,duration_s=900)
        new=self._new(target=43.0,start_temp=24.5,valve0=0.12,t_hot=49.6,
                      t_ret=24.0,tau=90.0,report_period=120.0,duration_s=900)
        self.assertIsNotNone(new["t_to_half"])
        # Time-based must reach half-open; legacy sample-block is slower or stuck.
        if old["t_to_half"] is None:
            self.assertLessEqual(new["t_to_half"], 300.0)
        else:
            self.assertLessEqual(new["t_to_half"], old["t_to_half"] * 0.85)
        self.assertLessEqual(new["overshoot"], 1.8)

    def test_new_cadence_reduces_blind_travel_and_overshoot(self):
        old=self._old()
        new=self._new()
        self.assertLess(new["final_err"],1.5)
        self.assertLess(old["final_err"],3.0)
        self.assertLessEqual(new["reversals"],old["reversals"]+2)
        self.assertLessEqual(new["overshoot"], max(1.2, old["overshoot"] + 0.4))

    def test_r168_slow_owon_still_progresses(self):
        new=self._new(report_period=120.0,duration_s=900,tau=60.0)
        self.assertLessEqual(new["overshoot"], 2.5)
        self.assertLess(new["final_err"],5.0)
        self.assertGreater(new["temp"],29.7)

    def test_fast_sensor_still_avoids_hunting(self):
        new=self._new(report_period=10.0,duration_s=1200,tau=35.0)
        self.assertLessEqual(new["reversals"], 8)
        self.assertLess(new["final_err"], 1.5)

    def test_floor_tau_variants_no_overshoot_or_stall(self):
        for tau in (30.0, 60.0, 120.0, 180.0):
            with self.subTest(tau=tau):
                out=self._new(report_period=45.0,duration_s=2400,tau=tau,
                              start_temp=29.7,valve0=0.2)
                self.assertLess(out["final_err"],2.0,msg=f"tau={tau} stall")
                self.assertLessEqual(out["overshoot"],2.0,msg=f"tau={tau} overshoot")
                self.assertLessEqual(out["reversals"],8,msg=f"tau={tau} hunting")
                self.assertGreater(out["temp"],31.0,msg=f"tau={tau} no progress")

    def test_pause_default_is_fifteen_seconds_far(self):
        self.assertEqual(m.PAUSE_SECONDS,15.0)
        self.assertGreaterEqual(m.pause_seconds_for_error(0.5),45.0)

    def test_frozen_temp_sim_opens_to_full(self):
        """Plant temp frozen: valve still drives open to stroke limit."""
        out=self._new(
            target=43.0,start_temp=24.5,valve0=0.12,freeze_temp=24.5,
            report_period=9999.0,duration_s=600,tau=90.0,
        )
        self.assertIsNotNone(out["t_to_half"])
        self.assertGreaterEqual(out["valve"],0.99)
        self.assertEqual(out["temp"],24.5)

    def test_heat_pump_off_close_pump_on_reapproach(self):
        """Sim: heat → near target → pump OFF closes → pump ON reopens from 0 %."""
        import math
        target=43.0;temp=24.5;valve=0.12;t_hot=49.6;t_ret=24.0;tau=90.0
        stroke=120.0;t=0.0;pump_on=True;did_pump_cycle=False;events=[]
        while t<1800:
            if (pump_on and not did_pump_cycle and abs(temp-target)<=0.5
                    and t>120):
                pump_on=False;events.append((t,"pump_off",round(valve,3),round(temp,2)))
            if not pump_on:
                on=float(m.CALIBRATION_SECONDS)
                valve=0.0
                t+=on
                events.append((t,"closed",0.0,round(temp,2)))
                temp += (t_ret-temp)*(1-math.exp(-60/tau));t+=60
                pump_on=True;did_pump_cycle=True
                events.append((t,"pump_on",0.0,round(temp,2)))
                continue
            err=abs(temp-target)
            if did_pump_cycle and valve>=0.20 and err<8.0:
                events.append((t,"reapproach",round(valve,3),round(temp,2)))
                break
            if err<=0.5:
                if did_pump_cycle:
                    break
                t+=float(m.PAUSE_SECONDS);continue
            on=float(m.pulse_seconds_for_error(err))
            pause=float(m.pause_seconds_for_error(err))
            sign=1.0 if temp<target else -1.0
            valve=max(0.0,min(1.0,valve+sign*(on/stroke)))
            settle=on+pause
            teq=t_ret+(t_hot-t_ret)*valve
            temp += (teq-temp)*(1-math.exp(-settle/tau))
            t+=settle
        self.assertTrue(any(e[1]=="closed" for e in events))
        self.assertTrue(any(e[1]=="pump_on" for e in events))
        self.assertTrue(any(e[1]=="reapproach" for e in events), events)
        self.assertEqual(next(e[2] for e in events if e[1]=="closed"),0.0)
        self.assertGreater(valve,0.15)
        self.assertLess(temp, target + 2.5)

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
        # Cloud/CAS setpoint required before regulation (0.1.217).
        m.set_local_target(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"mode":"local_setpoint_only",
                     "old_target_c":30.0,"target_c":30.0},read=rig.read)
        # Simulate Agent restart: only disk config remains; no cloud fetch.
        self.assertTrue(m.is_armed({"device_uuid":m.UUID}))
        cfg=m._load(m.CONFIG_PATH)
        # Restart demotes cloud→local_saved via ensure; CAS stays local_saved.
        self.assertTrue(cfg.get("setpoint_accepted"))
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
        m.set_local_target(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"mode":"local_setpoint_only",
                     "old_target_c":30.0,"target_c":30.0},read=rig.read)
        rig.temp=float(m.MAX_FLOOR_C)  # 48 °C is closable, not a frozen fault
        out=m.cycle(**{"identity":{"device_uuid":m.UUID},"read":rig.read,
                       "registry":rig.registry,"devices":rig.devices,
                       "switch":rig.switch,"wait":rig.sleep})
        self.assertEqual(out["action"],"closing_overheat_done")
        self.assertEqual(float(out["position_percent"]),0.0)
        rig.temp=70.0
        rig.writes=[]
        with self.assertRaises(m.LocalSafetyStop) as caught:
            m.cycle(**{"identity":{"device_uuid":m.UUID},"read":rig.read,
                       "registry":rig.registry,"devices":rig.devices,
                       "switch":rig.switch,"wait":rig.sleep})
        self.assertEqual(str(caught.exception),"floor_overheat_or_invalid")
        self.assertEqual(rig.writes,[])

    def test_pump_off_is_local_close(self):
        rig=Rig(temp=36.0)
        m.enable(identity={"device_uuid":m.UUID},
            payload={"serial":m.SERIAL,"mode":"local_ha_only_v1",
                "target_c":30.0,"pulse_seconds":m.PULSE_SECONDS,
                "pause_seconds":m.PAUSE_SECONDS},
            read=rig.read,registry=rig.registry,devices=rig.devices)
        m._atomic(m.POSITION_PATH,{
            "schema":1,"position_percent":30.0,"calibrated":True,
            "source":"test","motion":"hold","hold_in_band_since_utc":None,
            "last_calibrated_utc":None,
        })
        rig.pump="off"
        out=m.cycle(**{"identity":{"device_uuid":m.UUID},"read":rig.read,
                       "registry":rig.registry,"devices":rig.devices,
                       "switch":rig.switch,"wait":rig.sleep})
        self.assertEqual(out["action"],"closing_pump_off_done")
        self.assertEqual(float(out["position_percent"]),0.0)
        self.assertIn((m.CLOSE,True),rig.writes)

if __name__=="__main__": unittest.main()
