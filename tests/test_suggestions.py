"""Real resource and headless idle checks for optional suggestions."""

import json
import os
import subprocess
import sys
import unittest

from emberos.config import ROOT_DIR
from emberos.suggestion_idle import CpuLoad


class NativeIdlePolicyTests(unittest.TestCase):
    def test_cpu_load_uses_real_permitted_processors(self):
        sample = CpuLoad()
        first = sample.percent()
        second = sample.percent()
        self.assertGreaterEqual(first, 0)
        self.assertLessEqual(first, 100)
        self.assertGreaterEqual(second, 0)
        self.assertLessEqual(second, 100)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Headless Linux check")
    def test_headless_idle_policy_denies_background_work(self):
        env = os.environ.copy()
        for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "XDG_SESSION_ID"):
            env.pop(name, None)
        code = ("import json; from emberos.suggestion_idle import idle_seconds, idle_reason, CpuLoad; "
                "print(json.dumps([idle_seconds(), idle_reason(cpu_load=CpuLoad())]))")
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT_DIR, env=env,
                                text=True, capture_output=True, check=True, timeout=10)
        elapsed, reason = json.loads(result.stdout)
        self.assertIsNone(elapsed)
        self.assertIn("Native idle state is unavailable", reason)
