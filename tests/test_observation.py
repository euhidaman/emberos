"""Check real process, file and program boundaries without a live desktop."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from emberos.config import ROOT_DIR, MODEL_CATALOG_PATH, protected_model_path
from emberos.desktop_observation import DesktopScope
from emberos.model_catalog import ModelError
from emberos.native_observation import ObservationError, process_identity
from emberos.perception_ocr import CropGrant, _check_traineddata, _crop_image, _decode_crop, read_ocr_catalog
from emberos.tools import ToolRegistry


class ObservationBoundaries(unittest.TestCase):
    def test_model_free_registry_has_no_desktop_scope(self):
        registry = ToolRegistry()
        self.addCleanup(registry.desktop.close)
        names = {tool["name"] for tool in registry.list_tools()}
        self.assertFalse(names & {"observe_desktop", "ocr_shared_crop", "set_desktop_checkbox", "get_open_windows",
                                  "get_active_window", "focus_window", "take_screenshot"})
        for name in ("observe_desktop", "ocr_shared_crop"):
            result = registry.execute_tool(name, {})
            self.assertFalse(result.success)
            self.assertIsNone(registry.desktop._process)

    def test_worker_refuses_reads_before_window_list(self):
        response = subprocess.run([sys.executable, "-B", "-m", "emberos.observation_worker"],
                                  cwd=ROOT_DIR, input='{"action":"observe"}\n', text=True,
                                  capture_output=True, timeout=5, check=True)
        self.assertIn("List the native windows", json.loads(response.stdout)["error"])

    def test_worker_refuses_effects_before_window_list(self):
        ident = hashlib.sha256((ROOT_DIR / "README.md").read_bytes()).hexdigest()[:32]
        for data in (
            {"action": "prepare_checkbox", "observation_id": ident, "control_id": ident,
             "checked": True, "expires": 0},
            {"action": "execute_checkbox", "ticket": ident},
        ):
            response = subprocess.run([sys.executable, "-B", "-m", "emberos.observation_worker"],
                                      cwd=ROOT_DIR, input=json.dumps(data) + "\n", text=True,
                                      capture_output=True, timeout=5, check=True)
            self.assertIn("List the native windows", json.loads(response.stdout)["error"])

    def test_real_emberos_process_is_excluded(self):
        for options in (["-B"], ["-X", "dev", "-X", "utf8", "-X", "warn_default_encoding", "-B"]):
            with self.subTest(options=options):
                with subprocess.Popen([sys.executable, *options, "-m", "emberos.observation_worker"],
                                      cwd=ROOT_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL) as child:
                    try:
                        # A platform interpreter launcher can perform another exec
                        # after Popen succeeds. Check the actual module invocation.
                        if sys.platform.startswith("linux"):
                            proc = Path("/proc") / str(child.pid)
                            deadline = time.monotonic() + 5
                            while True:
                                with (proc / "cmdline").open("rb") as stream:
                                    args = stream.read(8193).split(b"\0")
                                executable = Path(os.readlink(proc / "exe")).name
                                if (executable.startswith("python") and b"-m" in args
                                        and b"emberos.observation_worker" in args):
                                    break
                                self.assertIsNone(child.poll())
                                if time.monotonic() >= deadline:
                                    self.fail("The real module invocation did not become available.")
                                time.sleep(0.005)
                        self.assertIsNone(process_identity(child.pid))
                        self.assertIsNone(child.poll())
                    finally:
                        child.terminate()
                        child.wait(timeout=5)

    def test_headless_linux_reader_fails_without_native_access(self):
        if not sys.platform.startswith("linux"):
            # The portable suite must never inspect a real Windows or macOS
            # desktop. The explicit native smoke test checks those systems.
            return
        env = os.environ.copy()
        for key in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE",
                    "DBUS_SESSION_BUS_ADDRESS", "AT_SPI_BUS_ADDRESS"):
            env.pop(key, None)
        script = """
from emberos.desktop_observation import DesktopScope
from emberos.native_observation import ObservationError
scope = DesktopScope()
try:
    scope.list_windows()
except ObservationError as exc:
    assert "local desktop" in str(exc), str(exc)
    assert scope._process is None
else:
    raise AssertionError("A headless desktop returned windows.")
finally:
    scope.close()
"""
        subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT_DIR, env=env,
                       timeout=15, capture_output=True, check=True)

    def test_grant_without_list_or_valid_identity_fails(self):
        scope = DesktopScope()
        self.addCleanup(scope.close)
        actual = hashlib.sha256((ROOT_DIR / "README.md").read_bytes()).hexdigest()
        with self.assertRaisesRegex(ObservationError, "Refresh"):
            scope.grant(actual[:32])
        with self.assertRaisesRegex(ObservationError, "identity"):
            scope.grant(actual)
        self.assertFalse(scope.available)

    def test_ocr_catalog_rejects_real_text_catalog_and_wrong_digest(self):
        raw = MODEL_CATALOG_PATH.read_bytes()
        actual = hashlib.sha256(raw).hexdigest()
        with self.assertRaisesRegex(ModelError, "Invalid trusted OCR"):
            read_ocr_catalog(MODEL_CATALOG_PATH, actual)
        other = hashlib.sha256((ROOT_DIR / "README.md").read_bytes()).hexdigest()
        with self.assertRaisesRegex(ModelError, "independently trusted"):
            read_ocr_catalog(MODEL_CATALOG_PATH, other)
        with self.assertRaisesRegex(ModelError, "component table"):
            _check_traineddata(ROOT_DIR / "README.md")
        self.assertTrue(protected_model_path(ROOT_DIR / "emberos" / "perception_ocr.py"))

    def test_actual_image_crop_bounds_and_pixels(self):
        try:
            from PIL import Image
        except ImportError:
            # Pillow is optional. Verify its absence instead of installing it.
            with self.assertRaisesRegex(ObservationError, "Pillow"):
                _crop_image(ROOT_DIR / "desktop" / "EmberOS.ico", (0, 0, 1, 1))
            return
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            source, output = root / "source.png", root / "crop.png"
            with Image.open(ROOT_DIR / "desktop" / "EmberOS.ico") as icon:
                icon.convert("RGBA").save(source, format="PNG")
            with Image.open(source) as image:
                width, height = image.size
                x, y = width // 4, height // 4
                w, h = width // 2, height // 2
                region = image.crop((x, y, x + w, y + h))
                expected = Image.alpha_composite(Image.new("RGBA", region.size, "white"), region).convert("RGB").tobytes()
            grant = CropGrant.issue(str(source), (x, y, w, h), lambda: None)
            self.assertEqual(grant.size, (width, height))
            self.assertEqual(grant.sha256, hashlib.sha256(source.read_bytes()).hexdigest())
            _decode_crop(source, grant.box, lambda: None, output)
            with Image.open(output) as actual:
                self.assertEqual(actual.size, (w, h))
                self.assertEqual(actual.tobytes(), expected)
                self.assertFalse(actual.info)
            with self.assertRaisesRegex(ObservationError, "bounds"):
                CropGrant.issue(str(source), (x, y, width, height), lambda: None)
            invalid = root / "README.png"
            shutil.copyfile(ROOT_DIR / "README.md", invalid)
            with self.assertRaisesRegex(ObservationError, "supported still PNG or JPEG"):
                CropGrant.issue(str(invalid), grant.box, lambda: None)
            shutil.copyfile(output, source)
            with self.assertRaisesRegex(ObservationError, "changed"):
                grant.check_source()
