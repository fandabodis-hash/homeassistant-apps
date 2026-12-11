"""F206: F169 zone1 OFF must remain callable on cumulative Agents 0.1.201–0.1.205.

Fake serial only. Proves the version allowlist no longer rejects production
identity for dual-heating / FoxESS Agents while preserving prior OFF behavior.
"""
from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs/app"))
from communication import midea_00019_power as m  # noqa: E402


class Response:
    def __init__(self, regs, fc=3, address=0, error=False):
        self.registers = regs
        self.function_code = fc
        self.address = address
        self.error = error

    def isError(self):
        return self.error


class Fake:
    def __init__(self, word=2, mode=3, prot=0, loads=0, temps=(37, 35)):
        self.word = word
        self.mode = mode
        self.prot = prot
        self.loads = loads
        self.temps = temps
        self.writes = []
        self.closed = False

    def connect(self):
        return True

    def close(self):
        self.closed = True

    def read_holding_registers(self, *, address, count, device_id):
        assert device_id == 1
        return Response({0: [self.word, self.mode], 128: [self.prot, self.loads], 104: list(self.temps)}[address])

    def write_register(self, *, address, value, device_id):
        assert device_id == 1 and address == 0
        self.writes.append((address, value))
        self.word = value
        return Response([value], fc=6)


class TestF206F169Admit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "state.json"
        self.clock = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
        self.lock = threading.Lock()
        self.id = {"device_uuid": m.DEVICE_UUID, "site_id": m.SITE_ID}
        self.patcher = patch.object(m, "now", lambda: self.clock)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def payload(self, on=False, before=2, commission=True):
        return dict(
            device_uuid=m.DEVICE_UUID,
            site_id=m.SITE_ID,
            serial_number=m.SERIAL,
            profile=m.PROFILE,
            desired_on=on,
            expected_word=before,
            commissioning=commission,
            safety_confirmed=True,
            nonce=str(uuid4()),
            expires_at=(self.clock + timedelta(seconds=90)).isoformat(),
        )

    def test_supported_versions_include_cumulative_through_0205(self):
        for version in ("0.1.198", "0.1.201", "0.1.204", "0.1.205", "0.1.206", "0.1.207", "0.1.208", "0.1.209", "0.1.210", "0.1.211", "0.1.212", "0.1.213", "0.1.214"):
            self.assertIn(version, m.SUPPORTED_VERSIONS)
        self.assertNotIn("0.1.999", m.SUPPORTED_VERSIONS)
        # Prior F169 runtimes remain.
        for version in ("0.1.181", "0.1.183", "0.1.184"):
            self.assertIn(version, m.SUPPORTED_VERSIONS)

    def test_realistic_off_write_with_installed_0201_and_0205(self):
        """Replay: heating zone1 ON (word=2), water 37/35 °C → FC06 OFF."""
        for version in ("0.1.201", "0.1.205"):
            with self.subTest(version=version):
                path = Path(self.tmp.name) / f"state-{version}.json"
                fake = Fake(word=2)
                # Mirror production_identity's version membership without host I/O.
                self.assertIn(version, m.SUPPORTED_VERSIONS)

                def identity_check(identity, installed=version):
                    return m.exact(identity) and installed in m.SUPPORTED_VERSIONS

                result = m.execute(
                    self.id,
                    str(uuid4()),
                    self.payload(on=False, before=2, commission=True),
                    path=path,
                    client_factory=lambda **k: fake,
                    identity_check=identity_check,
                    port_check=lambda i: True,
                    lock_factory=lambda p: self.lock,
                    sleep=lambda t: None,
                )
                self.assertEqual(result["phase"], "confirmed", result)
                self.assertEqual(fake.writes, [(0, 0)])
                self.assertTrue(result["physical_transition"])
                self.assertTrue(fake.closed)

    def test_pre_fix_cap_would_have_blocked_0201(self):
        """Document the Dec-8 gap: old allowlist ended at 0.1.198."""
        old = (
            "0.1.181", "0.1.183", "0.1.184", "0.1.185", "0.1.186", "0.1.187",
            "0.1.188", "0.1.189", "0.1.190", "0.1.191", "0.1.192", "0.1.193",
            "0.1.194", "0.1.195", "0.1.196", "0.1.197", "0.1.198",
        )
        self.assertNotIn("0.1.201", old)
        self.assertIn("0.1.201", m.SUPPORTED_VERSIONS)


if __name__ == "__main__":
    unittest.main()
