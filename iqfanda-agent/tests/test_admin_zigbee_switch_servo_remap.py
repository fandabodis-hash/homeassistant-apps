"""Replay: admin zigbee_switch_set on 00013 servo must remap, not refuse.

Fanda confirmed manual = admin „servo otevřeno“ (kanál 1). On 0.1.236 the
R161 refuse path returned local_ha_only_cloud_read_only and the valve never
moved. 0.1.238 remaps switch_set → local manual enter+pulse/stop.
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "rootfs" / "app" / "command_worker.py"


class AdminZigbeeSwitchServoRemap(unittest.TestCase):
    def test_worker_remaps_instead_of_refusing_switch_set(self):
        text = WORKER.read_text(encoding="utf-8")
        self.assertIn("local_servo_admin_switch_remap", text)
        self.assertIn("zigbee_switch_set_via_local_manual", text)
        # Refuse remains for legacy cloud motor commands only.
        self.assertIn("local_ha_only_cloud_read_only", text)
        refuse_at = text.find('command_type in servo_commands')
        remap_at = text.find("local_servo_admin_switch_remap")
        self.assertGreater(refuse_at, 0)
        self.assertGreater(remap_at, refuse_at)
        # Parse still valid Python.
        ast.parse(text, filename=str(WORKER))


if __name__ == "__main__":
    unittest.main()
