"""Exercise the real configuration and executable selection without a model."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from emberos.config import ROOT_DIR, load_config
from emberos.bitnet_manager import BitNetManager


class CpuStartup(unittest.TestCase):
    def test_default_install_has_no_gpu_dependency(self):
        defaults = json.loads((ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(defaults["gpu_mode"], "cpu")
        self.assertEqual(defaults["gpu_layers"], 0)
        self.assertNotIn("gpu_name", defaults)

    def test_native_server_path(self):
        path = BitNetManager(load_config()).server_binary
        self.assertEqual(path.suffix, ".exe" if os.name == "nt" else "")

    def test_cpu_runtime_uses_the_current_process_limits(self):
        env = os.environ.copy()
        env.pop("EMBEROS_ENABLE_CUDA", None)
        code = """
import json
from emberos.config import load_config
c = load_config()
print(json.dumps([c.gpu_mode, c.gpu_layers, c.threads, c.cpu_threads]))
"""
        result = subprocess.check_output(
            [sys.executable, "-B", "-c", code], cwd=ROOT_DIR, env=env, text=True, timeout=20
        )
        mode, layers, threads, available = json.loads(result)
        self.assertEqual((mode, layers), ("cpu", 0))
        self.assertGreaterEqual(threads, 1)
        self.assertLessEqual(threads, available)
        if hasattr(os, "sched_getaffinity"):
            self.assertEqual(available, len(os.sched_getaffinity(0)))
