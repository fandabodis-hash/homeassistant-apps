"""Stateful regressions for local ownership, STOP and recovery; no hardware."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "rootfs" / "app"
sys.path.insert(0, str(APP))
from manual_battery_runtime import LocalBatteryRuntime
from communication.battery_control_safety import BatteryControlSafetyStop


@dataclass
class Result:
    action: str
    applied_power_w: int
    requested_power_w: int = 500
    verified: bool = True
    write_performed: bool = True


class Clock:
    def __init__(self):
        self.now = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
    def __call__(self):
        return self.now
    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class Inverter:
    def __init__(self):
        self.calls = []
        self.start_error = None
        self.stop_error = None
        self.verified = True
    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        action = kwargs["action"]
        if action == "auto" and self.stop_error:
            raise self.stop_error
        if action != "auto" and self.start_error:
            raise self.start_error
        power = kwargs["allowed_charge_power_w"] if action == "charge_grid" else kwargs["allowed_discharge_power_w"]
        return Result(action, power, verified=self.verified if action != "auto" else True)


class LocalRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "runtime.json"
        self.clock = Clock()
        self.inverter = Inverter()
        self.config = {"module_runtime_configurations": [{"module_key": "photovoltaic",
            "manufacturer": "goodwe", "model": "GW5K-ET", "communicator_id": "usb-one",
            "modbus_device_id": 247, "communication_type": "rs485"}]}
        self.runtime = self.new_runtime()

    def new_runtime(self):
        return LocalBatteryRuntime(path=self.path, clock=self.clock, execute=self.inverter,
            config_loader=lambda: self.config, feature_guard=lambda: "feature-1")

    def payload(self, action="discharge_grid", manual=True, **extra):
        return {"action": action, "reason": "test", "manual_immediate_charge": manual,
            "control_source": "manual_immediate_charge" if manual else "spot",
            "requested_charge_power_w": 500 if action == "charge_grid" else 0,
            "allowed_charge_power_w": 500 if action == "charge_grid" else 0,
            "requested_discharge_power_w": 500 if action == "discharge_grid" else 0,
            "allowed_discharge_power_w": 500 if action == "discharge_grid" else 0,
            "target_soc_percent": 80 if action == "charge_grid" else 40,
            "minimum_discharge_soc_percent": 40, "current_soc_percent": 60,
            "battery_capacity_kwh": 20,
            "valid_until": (self.clock() + timedelta(seconds=180)).isoformat(), **extra}

    def submit(self, action="discharge_grid", **extra):
        return self.runtime.submit(payload=self.payload(action, **extra),
                                   command_id="cmd-1", cloud_config=self.config)

    def test_both_directions_use_the_common_local_owner(self):
        for action in ("discharge_grid", "charge_grid"):
            self.submit(action)
            self.assertEqual(self.runtime.status()["state"], "active")
            self.assertEqual(self.inverter.calls[-1]["action"], action)
            self.submit("auto")
            self.assertEqual(self.runtime.status()["state"], "stopped")
            self.clock.advance(1)

    def _foxess_config(self):
        self.config = {"module_runtime_configurations": [{
            "module_key": "photovoltaic",
            "manufacturer": "foxess",
            "model": "H3-10.0-E",
            "communicator_id": "usb-one",
            "modbus_device_id": 247,
            "communication_type": "rs485",
        }]}
        self.runtime = self.new_runtime()

    def test_f201_foxess_reclaimable_stop_backoff_is_zero(self):
        self._foxess_config()
        foreign = RuntimeError(
            "FoxESS AUTO neni potvrzeno: remote control je aktivni "
            "bez vlastnictvi TNG IQ FANDA; cizi rizeni nebude zmeneno."
        )
        self.path.write_text(json.dumps({
            "schema_version": 1,
            "state": "active",
            "manual": True,
            "action": "discharge_grid",
            "profile_id": "foxess_h3_10_0_e",
            "intent": self.payload(),
            "control_config": self.config,
            "signature": "live",
            "command_id": "cmd",
            "session_id": "cmd",
            "started_at": self.clock().isoformat(),
            "expires_at": (self.clock() + timedelta(seconds=180)).isoformat(),
            "verified": True,
            "stop_attempts": 4835,
        }), encoding="utf-8")
        runtime = self.new_runtime()
        self.inverter.stop_error = foreign
        started = self.clock()
        with self.assertRaisesRegex(RuntimeError, "STOP is unverified"):
            runtime.submit(
                payload=self.payload("auto"),
                command_id="stop-1",
                cloud_config=self.config,
            )
        status = runtime.status()
        self.assertEqual(status["state"], "stop_pending")
        retry_at = datetime.fromisoformat(status["next_stop_retry_at"])
        self.assertLessEqual((retry_at - started).total_seconds(), 10)
        self.assertEqual((retry_at - started).total_seconds(), 0)

    def test_f201_reclaimable_stop_pending_clears_and_discharge_within_10s(self):
        """Hard budget: even a 300s backoff must not block reclaim → discharge."""
        self._foxess_config()
        foreign = (
            "FoxESS AUTO neni potvrzeno: remote control je aktivni "
            "bez vlastnictvi TNG IQ FANDA; cizi rizeni nebude zmeneno."
        )
        future = (self.clock() + timedelta(seconds=300)).isoformat()
        self.path.write_text(json.dumps({
            "schema_version": 1,
            "state": "stop_pending",
            "manual": True,
            "action": "discharge_grid",
            "profile_id": "foxess_h3_10_0_e",
            "reason": "process_restart",
            "verified": False,
            "stop_attempts": 4835,
            "stop_error": foreign,
            "next_stop_retry_at": future,
            "started_at": "2026-11-19T00:00:00+00:00",
            "expires_at": "2026-11-19T00:03:00+00:00",
            "intent": self.payload(),
            "control_config": self.config,
            "signature": "stale",
            "command_id": "old",
            "session_id": "old",
        }), encoding="utf-8")
        runtime = self.new_runtime()
        # Skip process_restart recover so the persisted 300s backoff stays;
        # reclaimable FoxESS errors must still force an immediate STOP retry.
        runtime.recovered = True
        started = self.clock()
        result = runtime.submit(
            payload=self.payload("discharge_grid", manual=False),
            command_id="post-199",
            cloud_config=self.config,
        )
        elapsed = (self.clock() - started).total_seconds()
        self.assertLessEqual(elapsed, 10)
        self.assertEqual(elapsed, 0)
        self.assertEqual(result["phase"], "local_battery_active")
        self.assertEqual(runtime.status()["state"], "active")
        self.assertEqual(
            [call["action"] for call in self.inverter.calls],
            ["auto", "discharge_grid"],
        )

    def test_f201_non_reclaimable_stop_keeps_exponential_backoff(self):
        self.submit()
        self.inverter.stop_error = RuntimeError("bus locked by peer")
        with self.assertRaisesRegex(RuntimeError, "STOP is unverified"):
            self.submit("auto")
        retry_at = datetime.fromisoformat(self.runtime.status()["next_stop_retry_at"])
        self.assertGreater((retry_at - self.clock()).total_seconds(), 10)
        before = len(self.inverter.calls)
        self.runtime.tick()
        self.assertEqual(len(self.inverter.calls), before)

    def test_f203_multicycle_foxess_discharge_survives_stop_pending_rebound(self):
        """≥5 discharge cycles with reclaimable stop_pending between them."""
        self._foxess_config()
        runtime = self.new_runtime()
        foreign = RuntimeError(
            "FoxESS AUTO neni potvrzeno: remote control je aktivni "
            "bez vlastnictvi TNG IQ FANDA; cizi rizeni nebude zmeneno."
        )
        for cycle in range(5):
            with self.subTest(cycle=cycle):
                session = f"cycle-{cycle}"
                result = runtime.submit(
                    payload=self.payload(
                        "discharge_grid",
                        manual_session_id=session,
                        manual_session_expires_at=(
                            self.clock() + timedelta(seconds=600)
                        ).isoformat(),
                    ),
                    command_id=session,
                    cloud_config=self.config,
                )
                self.assertEqual(result["phase"], "local_battery_active")
                self.assertEqual(runtime.status()["state"], "active")
                runtime.submit(
                    payload=self.payload("auto", manual_session_id=f"stop-{cycle}"),
                    command_id=f"stop-{cycle}",
                    cloud_config=self.config,
                )
                self.assertEqual(runtime.status()["state"], "stopped")
                # Post-cycle idle rebound latches stop_pending once, then heals.
                self.path.write_text(json.dumps({
                    **json.loads(self.path.read_text(encoding="utf-8")),
                    "state": "stop_pending",
                    "verified": False,
                    "stop_error": str(foreign),
                    "stop_attempts": cycle + 1,
                    "next_stop_retry_at": (
                        self.clock() + timedelta(seconds=300)
                    ).isoformat(),
                    "reason": "idle_rebound",
                }), encoding="utf-8")
                self.inverter.stop_error = foreign
                with self.assertRaisesRegex(RuntimeError, "STOP is unverified"):
                    runtime.tick()
                self.assertEqual(runtime.status()["state"], "stop_pending")
                self.inverter.stop_error = None
                runtime.tick()
                self.assertEqual(runtime.status()["state"], "stopped")
                self.clock.advance(1)
        final = runtime.submit(
            payload=self.payload(
                "discharge_grid",
                manual_session_id="final",
                manual_session_expires_at=(
                    self.clock() + timedelta(seconds=600)
                ).isoformat(),
            ),
            command_id="final",
            cloud_config=self.config,
        )
        self.assertEqual(final["phase"], "local_battery_active")
        self.assertEqual(runtime.status()["state"], "active")

    def test_tick_renews_locally_without_a_cloud_request(self):
        self.submit()
        self.clock.advance(10)
        self.runtime.tick()
        self.assertEqual([c["action"] for c in self.inverter.calls], ["discharge_grid"] * 2)

    def test_background_auto_cannot_overwrite_manual(self):
        self.submit()
        result = self.submit("auto", manual=False)
        self.assertEqual(result["phase"], "local_manual_owner_preserved")
        self.assertEqual(len(self.inverter.calls), 1)
        self.assertEqual(self.runtime.status()["state"], "active")

    def test_explicit_manual_stop_overrides_active_manual(self):
        self.submit()
        self.submit("auto")
        self.assertEqual(self.inverter.calls[-1]["action"], "auto")
        self.assertTrue(self.runtime.status()["verified"])

    def test_offline_legacy_lease_expires_to_auto(self):
        self.submit()
        self.clock.advance(181)
        self.runtime.tick()
        self.assertEqual(self.runtime.status()["reason"], "authorization_expired")
        self.assertEqual(self.inverter.calls[-1]["action"], "auto")

    def test_explicit_local_session_can_outlive_transport_lease(self):
        self.submit(manual_session_id="session-1", manual_session_expires_at=(self.clock() + timedelta(minutes=20)).isoformat())
        self.clock.advance(181)
        self.runtime.tick()
        self.assertEqual(self.runtime.status()["state"], "active")
        self.clock.advance(1020)
        self.runtime.tick()
        self.assertEqual(self.runtime.status()["state"], "stopped")

    def test_cloud_renewal_does_not_reset_twelve_hour_session_start(self):
        self.submit()
        started = self.runtime.status()["started_at"]
        self.clock.advance(100)
        self.submit()
        self.assertEqual(self.runtime.status()["started_at"], started)
        self.assertEqual(self.runtime.status()["expires_at"], (self.clock() + timedelta(seconds=180)).isoformat())

    def test_safety_stop_is_terminal_and_is_not_restarted_by_refresh(self):
        self.submit()
        self.inverter.start_error = BatteryControlSafetyStop("minimum_soc_reached", 42)
        self.clock.advance(10)
        self.runtime.tick()
        self.assertEqual(self.runtime.status()["state"], "stopped")
        self.assertEqual(self.runtime.status()["observed_soc_percent"], 42)
        self.inverter.start_error = None
        with self.assertRaisesRegex(RuntimeError, "already ended locally"):
            self.submit()
        self.assertEqual(self.inverter.calls[-1]["action"], "auto")

    def test_explicit_stop_rearms_a_new_user_request(self):
        self.submit()
        self.clock.advance(181)
        self.runtime.tick()
        self.submit("auto")
        self.clock.advance(1)
        self.submit()
        self.assertEqual(self.runtime.status()["state"], "active")

    def test_failed_apply_cleans_up_then_latches_the_request(self):
        self.inverter.start_error = RuntimeError("mode write rejected")
        with self.assertRaisesRegex(RuntimeError, "mode write rejected"):
            self.submit()
        self.assertEqual(self.inverter.calls[-1]["action"], "auto")
        self.assertEqual(self.runtime.status()["state"], "stopped")
        self.inverter.start_error = None
        with self.assertRaisesRegex(RuntimeError, "already ended locally"):
            self.submit()

    def test_failed_stop_keeps_owner_and_retries_only_auto(self):
        self.submit()
        self.inverter.stop_error = RuntimeError("remote still enabled")
        with self.assertRaisesRegex(RuntimeError, "STOP is unverified"):
            self.submit("auto")
        self.assertEqual(self.runtime.status()["state"], "stop_pending")
        self.assertFalse(self.runtime.status()["verified"])
        before = len(self.inverter.calls)
        self.runtime.tick()
        self.assertEqual(len(self.inverter.calls), before)
        self.inverter.stop_error = None
        self.clock.advance(21)
        self.runtime.tick()
        self.assertEqual(self.runtime.status()["state"], "stopped")
        self.assertEqual(self.inverter.calls[-1]["action"], "auto")

    def test_reboot_restores_auto_without_resuming_old_power(self):
        self.submit()
        restarted = self.new_runtime()
        restarted.tick()
        self.assertEqual(self.inverter.calls[-1]["action"], "auto")
        self.assertEqual(restarted.status()["reason"], "process_restart")
        with self.assertRaisesRegex(RuntimeError, "already ended locally"):
            restarted.submit(payload=self.payload(), command_id="retry", cloud_config=self.config)

    def test_changed_device_route_stops_the_original_device(self):
        self.submit()
        self.config["module_runtime_configurations"][0]["communicator_id"] = "usb-two"
        self.runtime.tick()
        self.assertEqual(self.inverter.calls[-1]["action"], "auto")
        self.assertEqual(self.inverter.calls[-1]["cloud_config"]["module_runtime_configurations"][0]["communicator_id"], "usb-one")

    def test_invalid_and_expired_payloads_never_write(self):
        for extra in ({"battery_capacity_kwh": float("nan")}, {"target_soc_percent": float("inf")},
                      {"valid_until": (self.clock() - timedelta(seconds=1)).isoformat()}):
            with self.assertRaises(ValueError):
                self.submit(**extra)
        self.assertEqual(self.inverter.calls, [])

    def test_unverified_driver_result_is_a_failure_and_auto_cleanup(self):
        self.inverter.verified = False
        with self.assertRaisesRegex(RuntimeError, "did not verify"):
            self.submit()
        self.assertEqual(self.inverter.calls[-1]["action"], "auto")

    def test_source_drift_stops_an_active_request(self):
        self.submit()
        self.runtime.feature_guard = lambda: "changed-feature"
        with self.assertRaisesRegex(RuntimeError, "implementation changed"):
            self.runtime.tick()
        self.assertEqual(self.inverter.calls[-1]["action"], "auto")
        self.assertEqual(self.runtime.status()["state"], "stopped")

    def test_stop_is_available_even_if_feature_guard_rejects_code(self):
        self.submit()
        def reject():
            raise RuntimeError("hash mismatch")
        self.runtime.feature_guard = reject
        self.submit("auto")
        self.assertEqual(self.runtime.status()["state"], "stopped")

    def test_automatic_interval_can_start_after_previous_lease_expires(self):
        self.submit(manual=False)
        self.clock.advance(181)
        self.runtime.tick()
        self.submit(manual=False)
        self.assertEqual(self.runtime.status()["state"], "active")

    def test_clock_rollback_stops_instead_of_extending_lease(self):
        self.submit()
        self.clock.advance(-60)
        self.runtime.tick()
        self.assertEqual(self.runtime.status()["reason"], "clock_moved_backwards")

    def test_persisted_control_config_contains_no_device_token(self):
        self.config["device_token"] = "should-not-persist"
        self.submit()
        self.assertNotIn("should-not-persist", self.path.read_text())
        self.assertEqual(json.loads(self.path.read_text())["schema_version"], 1)

    def test_spot_interval_cannot_erase_a_terminated_manual_session(self):
        old = self.payload()
        self.submit()
        self.inverter.start_error = BatteryControlSafetyStop("minimum_soc_reached", 42)
        self.runtime.tick()
        self.inverter.start_error = None
        self.submit("charge_grid", manual=False)
        with self.assertRaisesRegex(RuntimeError, "already ended locally"):
            self.runtime.submit(payload=old, command_id="delayed", cloud_config=self.config)

    def test_delayed_manual_refresh_cannot_rearm_after_user_stop(self):
        old = self.payload()
        self.submit()
        self.clock.advance(1)
        self.submit("auto")
        with self.assertRaisesRegex(RuntimeError, "before the last explicit STOP"):
            self.runtime.submit(payload=old, command_id="delayed", cloud_config=self.config)

    def test_failed_persistence_after_start_immediately_stops(self):
        real_save = self.runtime._save
        def save(state):
            if state.get("state") == "active":
                raise OSError("disk full")
            real_save(state)
        with patch.object(self.runtime, "_save", side_effect=save):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.submit()
        self.assertEqual(self.inverter.calls[-1]["action"], "auto")

    def test_disk_failure_during_restart_never_resumes_previous_power(self):
        self.submit()
        restarted = self.new_runtime()
        with patch.object(restarted, "_save", side_effect=OSError("read-only disk")):
            with self.assertRaisesRegex(RuntimeError, "could not be saved"):
                restarted.tick()
            restarted.tick()
        self.assertEqual([c["action"] for c in self.inverter.calls], ["discharge_grid", "auto"])

    def test_start_hash_rejection_does_not_touch_an_unowned_inverter(self):
        def reject():
            raise RuntimeError("hash mismatch")
        self.runtime.feature_guard = reject
        with self.assertRaisesRegex(RuntimeError, "hash mismatch"):
            self.submit()
        self.assertEqual(self.inverter.calls, [])

    def test_normal_refresh_respects_stop_retry_backoff(self):
        self.submit()
        self.inverter.stop_error = RuntimeError("stop rejected")
        with self.assertRaises(RuntimeError):
            self.submit("auto")
        calls = len(self.inverter.calls)
        with self.assertRaisesRegex(RuntimeError, "backoff"):
            self.submit()
        self.assertEqual(len(self.inverter.calls), calls)

    def foxess_config(self):
        return {"module_runtime_configurations": [{"module_key": "photovoltaic",
            "manufacturer": "foxess", "model": "H3-10.0-E", "communicator_id": "fox-usb",
            "modbus_device_id": 247, "profile_id": "foxess_h3_10_0_e", "communication_type": "rs485"}]}

    def canary_result(self):
        auto = {"verified": True, "registers": {"remote_enable": 0, "remote_active_power_w": 0}}
        phases = []
        for action, sign in (("discharge_grid", 1), ("charge_grid", -1)):
            phases.append({"action": action, "status": "passed", "requested_setpoint_w": sign * 500,
                "samples": [{"readback_verified": True, "physical_power_within_tolerance": True,
                    "registers": {"battery_power_w": sign * 400, "remote_enable": 1,
                                  "remote_active_power_w": sign * 500, "work_mode": 2}} for _ in range(3)]})
        return {"status": "passed", "verified": True, "profile_id": "foxess_h3_10_0_e",
                "verification_scope": "bidirectional_500w_and_stop", "phases": phases,
                "preflight": {"auto": auto}, "between_phases_auto": auto, "final_auto": auto, "error": None}

    def test_canary_does_not_pin_an_incomplete_pass_claim(self):
        result = self.runtime.canary(callback=lambda **kw: {"status": "passed", "verified": False},
                                     cloud_config=self.foxess_config(), command_id="canary-1", expected_runtime_fingerprint="feature-1")
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["verified"])
        self.assertFalse((self.path.parent / "manual_battery_verified_fingerprint.json").exists())

    def test_complete_physical_canary_pins_only_its_profile_and_scope(self):
        pins = {"schema_version": 1, "profiles": {"goodwe_et": {"status": "pending"}}}
        pin_path = self.path.parent / "manual_battery_verified_fingerprint.json"
        pin_path.write_text(json.dumps(pins))
        result = self.runtime.canary(callback=lambda **kw: self.canary_result(),
                                     cloud_config=self.foxess_config(), command_id="canary-1", expected_runtime_fingerprint="feature-1")
        self.assertEqual(result["protection"]["status"], "locked")
        saved = json.loads(pin_path.read_text())["profiles"]
        self.assertEqual(saved["goodwe_et"], {"status": "pending"})
        self.assertEqual(saved["foxess_h3_10_0_e"]["verification_scope"], "bidirectional_500w_and_stop")

    def _f58_old_00007_pin(self):
        previous = {"schema_version": 1, "profiles": {
            "foxess_h3_10_0_e": {
                "status": "physically_verified", "agent_version": "0.1.169",
                "runtime_fingerprint": "a" * 64,
                "evidence_id": "old-physically-verified-00007",
                "report_sha256": "b" * 64,
            },
            "goodwe_et": {"status": "pending"},
        }}
        path = self.path.parent / "manual_battery_verified_fingerprint.json"
        original = json.dumps(previous,sort_keys=True).encode()
        path.write_bytes(original)
        import hashlib
        return path, original, hashlib.sha256(original).hexdigest()

    def test_f58_old_00007_pin_never_overwritten_without_exact_approval(self):
        path, original, digest = self._f58_old_00007_pin()
        commands=[]
        with self.assertRaisesRegex(RuntimeError, "exact SHA256"):
            self.runtime.canary(callback=lambda **kw:commands.append(kw),
                cloud_config=self.foxess_config(), command_id="c175",
                expected_runtime_fingerprint="feature-1")
        self.assertEqual(commands, [])
        self.assertEqual(path.read_bytes(), original)
        with self.assertRaisesRegex(RuntimeError, "exact SHA256"):
            self.runtime.canary(callback=lambda **kw:commands.append(kw),
                cloud_config=self.foxess_config(), command_id="c175",
                expected_runtime_fingerprint="feature-1",
                expected_previous_pin_sha256="0"*64,explicitly_approved=True)
        self.assertEqual(commands, [])
        self.assertEqual(path.read_bytes(), original)

    def test_f58_old_00007_pin_archives_before_test_and_new_pin_only_after_pass(self):
        path, original, digest = self._f58_old_00007_pin()
        result = self.runtime.canary(callback=lambda **kw: self.canary_result(),
            cloud_config=self.foxess_config(), command_id="c175",
            expected_runtime_fingerprint="feature-1",
            expected_previous_pin_sha256=digest, explicitly_approved=True)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["protection"]["status"], "locked")
        archive=(path.parent/"manual_battery_acceptance"/"prior_pins"/("pin-registry-"+digest+".json"))
        self.assertEqual(archive.read_bytes(), original)
        new=json.loads(path.read_text())["profiles"]
        self.assertEqual(new["goodwe_et"], {"status":"pending"})
        self.assertEqual(new["foxess_h3_10_0_e"]["agent_version"], (APP / "VERSION").read_text().strip())
        self.assertEqual(len(new["foxess_h3_10_0_e"]["foxess_control_fingerprint"]),64)

    def test_f58_failed_175_canary_retains_original_pin_and_archive(self):
        path, original, digest = self._f58_old_00007_pin()
        result = self.runtime.canary(callback=lambda **kw:{"status":"failed","verified":False},
            cloud_config=self.foxess_config(),command_id="failed175",
            expected_runtime_fingerprint="feature-1",
            expected_previous_pin_sha256=digest, explicitly_approved=True)
        self.assertEqual(result["status"],"failed")
        self.assertEqual(path.read_bytes(),original)
        archive=(path.parent/"manual_battery_acceptance"/"prior_pins"/("pin-registry-"+digest+".json"))
        self.assertEqual(archive.read_bytes(), original)

    def test_f58_foxess_background_auto_no_longer_reblocks_stopped_manual(self):
        fox=self.foxess_config()
        for action in ("charge_grid","discharge_grid"):
            self.runtime.submit(payload=self.payload(action), command_id="start-175",cloud_config=fox)
            self.runtime.submit(payload=self.payload("auto"), command_id="stop-175",cloud_config=fox)
            for j in range(3):
                self.runtime.submit(payload=self.payload("auto",manual=False),
                                    command_id="spot-auto-"+str(j),cloud_config=fox)
                self.assertIsNone(self.runtime._load().get("blocked_signature"))
            self.clock.advance(1)
            self.runtime.submit(payload=self.payload(action),command_id="restarted-175",cloud_config=fox)
            self.runtime.submit(payload=self.payload("auto"),command_id="stop2-175",cloud_config=fox)
            self.clock.advance(1)

    def test_canary_fingerprint_mismatch_is_rejected_before_physical_io(self):
        calls = []
        with self.assertRaisesRegex(RuntimeError, "selected runtime fingerprint"):
            self.runtime.canary(callback=lambda **kw: calls.append(kw),
                cloud_config=self.foxess_config(), command_id="wrong-build-canary",
                expected_runtime_fingerprint="different-build")
        self.assertEqual(calls, [])
        self.assertEqual(self.inverter.calls, [])
        self.assertFalse(self.path.exists())
        self.assertFalse((self.path.parent / "manual_battery_verified_fingerprint.json").exists())

    def test_failed_final_auto_makes_canary_failed_and_unverified(self):
        self.inverter.stop_error = RuntimeError("stop rejected")
        result = self.runtime.canary(callback=lambda **kw: self.canary_result(),
                                     cloud_config=self.foxess_config(), command_id="canary-1", expected_runtime_fingerprint="feature-1")
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["verified"])
        self.assertFalse((self.path.parent / "manual_battery_verified_fingerprint.json").exists())

    def test_failed_canary_preserves_previous_manual_safety_latches(self):
        self.submit()
        self.inverter.start_error = BatteryControlSafetyStop("minimum_soc_reached", 42)
        self.runtime.tick()
        self.inverter.start_error = None
        self.runtime.canary(callback=lambda **kw: {"status": "failed"},
                            cloud_config=self.foxess_config(), command_id="canary-1", expected_runtime_fingerprint="feature-1")
        with self.assertRaisesRegex(RuntimeError, "already ended locally"):
            self.submit()

    def test_unsupported_deye_start_does_not_persist_or_send_auto(self):
        self.config["module_runtime_configurations"][0].update(manufacturer="deye", model="Deye 50 hybrid HV")
        with self.assertRaisesRegex(RuntimeError, "unsupported"):
            self.submit()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.inverter.calls, [])


if __name__ == "__main__":
    unittest.main()
