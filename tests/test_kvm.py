#!/usr/bin/env python3
"""KVM enable script makes a device node readable and writable."""
from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "ci" / "enable_kvm.sh"


class EnableKvmTests(unittest.TestCase):
    def run_script(self, device: Path) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env["ALIAS_KVM_DEV"] = str(device)
        env["ALIAS_KVM_SKIP_UDEV"] = "1"
        return subprocess.run(
            ["bash", str(SCRIPT)],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )

    def test_unwritable_device_becomes_readable_and_writable(self):
        folder = Path(tempfile.mkdtemp())
        device = folder / "kvm"
        device.write_bytes(b"")
        device.chmod(0o400)
        result = self.run_script(device)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        mode = stat.S_IMODE(device.stat().st_mode)
        self.assertEqual(mode, 0o666)
        self.assertIn("KVM freigegeben", result.stdout)
        self.assertIn("KVM vorher:", result.stdout)
        self.assertIn("KVM nachher:", result.stdout)

    def test_missing_device_fails_with_a_clear_message(self):
        missing = Path(tempfile.mkdtemp()) / "missing-kvm"
        result = self.run_script(missing)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fehlt", result.stdout)
        self.assertIn("nicht lesbar und schreibbar", result.stdout)


if __name__ == "__main__":
    unittest.main()
