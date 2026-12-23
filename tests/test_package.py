"""Exercise the real portable distribution in private temporary directories."""
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import urlsplit
from zipfile import ZipFile

from benchmarks.latency import child_environment, get, post, private_runtime, ready, shutdown
from emberos.config import ROOT_DIR


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="emberos package ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.source = self.root / "Source copy"
        self.target = self.root / "Installed EmberOS"
        self.other = self.root / "Other directory"
        self.other.mkdir()
        self.paths = [Path(line) for line in
                      (ROOT_DIR / "installer/payload.txt").read_text(encoding="utf-8").splitlines()]
        for relative in [*self.paths, Path("installer/emberos.wxs"),
                         Path("installer/emberos.nsi.in")]:
            destination = self.source / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT_DIR / relative, destination)
        self.env = child_environment(self.root)

    def command(self, script, *arguments, ok=True, env=None):
        result = subprocess.run([sys.executable, "-B", str(script), *map(str, arguments)],
                                cwd=self.other, env=self.env if env is None else env,
                                capture_output=True, text=True, timeout=30)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        return result

    def package(self, action, target=None, *, media=None, ok=True):
        source = self.source if media is None else media
        return self.command(source / "installer/package.py", action,
                            self.target if target is None else target, ok=ok)

    def launch(self, *arguments, ok=True, env=None):
        return self.command(self.target / "scripts/portable.py", *arguments, ok=ok, env=env)

    def test_archive_install_upgrade_remove_and_reinstall(self):
        archive_path = self.root / "EmberOS source.zip"
        self.package("build", archive_path)
        archive_bytes = archive_path.read_bytes()
        self.package("build", archive_path, ok=False)
        self.assertEqual(archive_path.read_bytes(), archive_bytes)

        media = self.root / "Extracted source"
        with ZipFile(archive_path) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(set(archive.namelist()), {path.as_posix() for path in self.paths})
            for relative in self.paths:
                self.assertEqual(archive.read(relative.as_posix()),
                                 (self.source / relative).read_bytes())
            archive.extractall(media)

        self.package("install", media=media)
        for relative in self.paths:
            self.assertEqual((self.target / relative).read_bytes(),
                             (media / relative).read_bytes())

        config_path = self.target / "config/default.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["agent_api_port"] = 0
        config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
        toml = self.target / "config/emberos.toml"
        toml.write_bytes(toml.read_bytes() + b"\n")
        user_files = [config_path, toml, self.target / "data/CONTRIBUTING.md",
                      self.target / "docs/retained guide.md"]
        for path in user_files[2:]:
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.source / "CONTRIBUTING.md", path)
        retained = {path: path.read_bytes() for path in user_files}
        shutil.copyfile(self.source / "CONTRIBUTING.md", self.target / "README.md")

        self.package("upgrade", media=media)
        self.assertEqual((self.target / "README.md").read_bytes(), (media / "README.md").read_bytes())
        for path, data in retained.items():
            self.assertEqual(path.read_bytes(), data)

        self.package("remove", media=media)
        for path, data in retained.items():
            self.assertEqual(path.read_bytes(), data)
        for relative in self.paths:
            if relative not in (Path("config/default.json"), Path("config/emberos.toml")):
                self.assertFalse((self.target / relative).exists(), str(relative))
        self.package("upgrade", media=media)
        for path, data in retained.items():
            self.assertEqual(path.read_bytes(), data)
        self.assertFalse((self.target / ".emberos-update").exists())

    def media_tools(self):
        spec = importlib.util.spec_from_file_location(
            "emberos_package", self.source / "installer/package.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_media_inventory_copies_only_approved_bytes(self):
        package = self.media_tools()
        relative = Path("CONTRIBUTING.md")
        original = (self.source / relative).read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        manifest = self.source / "media.sha256"
        manifest.write_text(f"{digest}  {relative.as_posix()}\n", encoding="utf-8")
        entries = package.hash_manifest(manifest)
        target = self.root / "Verified copy"
        package.stage_approved_files(self.source, target, entries)
        self.assertEqual(list(target.iterdir()), [target / relative])
        self.assertEqual((target / relative).read_bytes(), original)
        # Replace the approved resource with other actual project bytes.
        shutil.copyfile(self.source / "README.md", self.source / relative)
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            package.stage_approved_files(self.source, self.root / "Changed copy", entries)

    def test_media_rejects_hard_links_to_project_files(self):
        package = self.media_tools()
        source = self.source / "CONTRIBUTING.md"
        other = self.root / source.name
        os.link(source, other)
        entries = {Path(source.name): hashlib.sha256(source.read_bytes()).hexdigest()}
        with self.assertRaisesRegex(ValueError, "independent media file"):
            package.stage_approved_files(self.source, self.root / "Verified copy", entries)
        self.assertEqual(source.read_bytes(), other.read_bytes())

    def test_exact_setup_requires_the_inventory_before_venv(self):
        self.package("install")
        wheels = self.root / "wheels"
        wheels.mkdir()
        result = self.launch("setup", "--exact-wheels", "--wheels", wheels, ok=False)
        self.assertIn("media manifest file", result.stderr)
        self.assertFalse((self.target / "env/venv").exists())

    def test_media_manifest_rejects_duplicate_windows_paths(self):
        digest = hashlib.sha256((self.source / "README.md").read_bytes()).hexdigest()
        manifest = self.source / "media.sha256"
        manifest.write_text(f"{digest}  README.md\n{digest}  readme.md\n", encoding="utf-8")
        result = self.command(self.source / "installer/package.py", "verify-media", manifest, ok=False)
        self.assertIn("Duplicate media path", result.stderr)

    def test_wheel_kit_rejects_unapproved_layout_before_archive(self):
        digest = hashlib.sha256((self.source / "README.md").read_bytes()).hexdigest()
        manifest = self.source / "media.sha256"
        manifest.write_text(f"{digest}  README.md\n", encoding="utf-8")
        archive = self.root / "Offline kit.zip"
        result = self.command(self.source / "installer/package.py", "build", archive,
                              "--wheel-manifest", manifest, ok=False)
        self.assertIn("outside the permitted layout", result.stderr)
        self.assertFalse(archive.exists())
        result = self.command(self.source / "installer/package.py", "verify-media", manifest,
                              "--windows", ok=False)
        self.assertIn("outside the permitted layout", result.stderr)

    def test_media_verifier_rejects_source_archive_as_wheel(self):
        archive = self.root / "EmberOS.zip"
        self.package("build", archive)
        with self.assertRaisesRegex(ValueError, "wheel metadata"):
            self.media_tools().check_wheel(archive)

    def test_offline_exe_rejects_invalid_media_before_output(self):
        output = self.root / "EmberOS-Windows-Offline-Setup.exe"
        result = self.command(self.source / "installer/package.py", "offline-exe", output,
                              "--icon", self.source / "desktop/EmberOS.ico",
                              "--manifest", self.source / "installer/payload.txt",
                              "--makensis", self.root / "Absent compiler", ok=False)
        self.assertIn("Package operation failed", result.stderr)
        self.assertFalse(output.exists())

    def test_missing_resource_and_existing_directory_fail_before_write(self):
        self.target.mkdir()
        retained = self.target / "CONTRIBUTING.md"
        shutil.copyfile(self.source / retained.name, retained)
        self.package("install", ok=False)
        self.assertEqual(list(self.target.iterdir()), [retained])
        (self.source / "emberos/model_catalog.json").unlink()
        archive = self.root / "Incomplete.zip"
        result = self.package("build", archive, ok=False)
        self.assertIn("Missing package resource", result.stderr)
        self.assertFalse(archive.exists())

    def test_upgrade_checks_conflicts_before_replace(self):
        self.package("install")
        directory = self.target / "emberos/model_catalog.json"
        directory.unlink()
        directory.mkdir()
        copied = directory / "CONTRIBUTING.md"
        shutil.copyfile(self.source / copied.name, copied)
        result = self.package("upgrade", ok=False)
        self.assertIn("regular file", result.stderr)
        self.assertEqual(copied.read_bytes(), (self.source / copied.name).read_bytes())
        self.assertEqual((self.target / "README.md").read_bytes(),
                         (self.source / "README.md").read_bytes())
        self.assertFalse((self.target / ".emberos-update").exists())

    @unittest.skipIf(os.name == "nt", "The native test requires POSIX directory permissions.")
    def test_upgrade_rolls_back_after_real_replace_failure(self):
        if os.geteuid() == 0:
            self.skipTest("Use a non-administrator test account.")
        self.package("install")
        # Use actual project bytes to distinguish the prior file from the update.
        installed = self.target / "README.md"
        shutil.copyfile(self.source / "CONTRIBUTING.md", installed)
        before = {relative: (self.target / relative).read_bytes() for relative in self.paths}
        blocked = self.target / "desktop"
        mode = blocked.stat().st_mode
        blocked.chmod(0o500)
        try:
            result = self.package("upgrade", ok=False)
            self.assertIn("Permission", result.stderr)
        finally:
            blocked.chmod(mode)
        for relative, data in before.items():
            self.assertEqual((self.target / relative).read_bytes(), data, str(relative))
        self.assertFalse((self.target / ".emberos-update").exists())
        self.package("upgrade")
        self.assertEqual(installed.read_bytes(), (self.source / "README.md").read_bytes())

    def test_redirected_resource_is_rejected(self):
        self.package("install")
        path = self.target / "README.md"
        path.unlink()
        outside = self.other / "CONTRIBUTING.md"
        shutil.copyfile(self.source / outside.name, outside)
        try:
            path.symlink_to(outside)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"The native filesystem cannot create a file link: {type(exc).__name__}")
        for action in ("upgrade", "remove"):
            result = self.package(action, ok=False)
            self.assertIn("redirected path", result.stderr)
            self.assertTrue(path.is_symlink())
            self.assertEqual(outside.read_bytes(), (self.source / outside.name).read_bytes())

    def test_interrupted_update_directory_blocks_package_changes(self):
        self.package("install")
        backup = self.target / ".emberos-update/old"
        backup.mkdir(parents=True)
        retained = backup / "README.md"
        shutil.copyfile(self.target / retained.name, retained)
        for action in ("upgrade", "remove"):
            result = self.package(action, ok=False)
            self.assertIn("active or interrupted", result.stderr)
            self.assertEqual(retained.read_bytes(), (self.source / retained.name).read_bytes())
        result = self.launch("cli", "--help", ok=False)
        self.assertIn("active or interrupted", result.stderr)
        shutil.rmtree(backup.parent)
        self.package("upgrade")

    def test_setup_rejects_missing_wheels_and_incomplete_environment(self):
        self.package("install")
        for path in (self.root / "Absent wheels", self.source / "README.md"):
            self.launch("setup", "--wheels", path, ok=False)
            self.assertFalse((self.target / "env/venv").exists())
        (self.target / "env/venv").mkdir(parents=True)
        result = self.launch("cli", "--help", ok=False)
        self.assertIn("virtual environment is incomplete", result.stderr)

    def test_exact_wheel_setup_requires_local_wheels_before_venv(self):
        self.package("install")
        result = self.launch("setup", "--exact-wheels", ok=False)
        self.assertIn("verified local wheel directory", result.stderr)
        self.assertFalse((self.target / "env/venv").exists())
        result = self.launch("setup", "--exact-wheels", "--wheels", self.source, ok=False)
        self.assertIn("wheels directory", result.stderr)
        self.assertFalse((self.target / "env/venv").exists())

    @contextmanager
    def service(self):
        config_path = self.target / "config/default.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["agent_api_port"] = 0
        config_path.write_text(json.dumps(config), encoding="utf-8")

        # Use a private listener with an OS-selected port and no model packs.
        with private_runtime(self.target) as runtime:
            env = dict(self.env, EMBEROS_RUNTIME_DIR=str(runtime))
            if os.name == "nt":
                # Match the native benchmark's console-group shutdown path.
                command = [sys.executable, "-I", "-B", "-c",
                           "import sys, signal; sys.path.insert(0, '.'); "
                           "signal.signal(signal.SIGBREAK, signal.default_int_handler); "
                           "from emberos.service import run_standalone; run_standalone()"]
                cwd = self.target
            else:
                command = [sys.executable, "-B", str(self.target / "scripts/portable.py"), "start"]
                cwd = self.other
            started = time.monotonic()
            process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       start_new_session=os.name != "nt",
                                       creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
            try:
                base, status = ready(process, runtime, started)
                config["agent_api_port"] = urlsplit(base).port
                config_path.write_text(json.dumps(config), encoding="utf-8")
                self.assertEqual(status["gpu_mode"], "cpu")
                self.assertEqual(status["runtime_server"], "stopped")
                yield base, env
            finally:
                exit_code, forced = shutdown(process)
                self.assertEqual(exit_code, 0)
                self.assertFalse(forced)
                self.assertFalse(list(runtime.glob("api-*.token")))
        runtime.rmdir()

    def approve(self, preview, env, *, ok=True):
        return self.launch("cli", "approval", "approve", preview["approval_id"],
                           preview["request_id"], preview["generation"], env=env, ok=ok)

    def test_installed_cli_and_authenticated_service(self):
        self.package("install")
        self.assertIn("Usage", self.launch("cli", "--help").stdout)
        self.launch("cli", "--invalid-option", ok=False)
        self.assertIn("foreground", self.launch("start", "--help").stdout)
        source = self.target / "CONTRIBUTING.md"

        work = self.target / "Work documents"
        work.mkdir()
        original = work / source.name
        moved = work / "Moved contributor guide.md"
        shutil.copyfile(source, original)
        contents = original.read_bytes()

        with self.service() as (base, env):
            self.assertIn("running", self.launch("cli", "status", env=env).stdout)
            arguments = json.dumps({"path": str(source)})
            self.launch("cli", "operation", "read_file", arguments, env=env)
            result = self.approve(get(base, "/preview"), env)
            self.assertIn(source.read_text(encoding="utf-8"), result.stdout)

            self.launch("cli", "operation", "read_file", arguments, env=env)
            preview = get(base, "/preview")
            code, _ = post(base, "/control", {"action": "discard_preview",
                "request_id": preview["request_id"], "generation": preview["generation"]})
            self.assertEqual(code, 200)
            self.assertFalse(get(base, "/task-status")["has_preview"])

            self.launch("cli", "operation", "move_file",
                        json.dumps({"src": str(original), "dst": str(moved)}), env=env)
            move_review = get(base, "/preview")
            self.approve(move_review, env)
            self.assertFalse(original.exists())
            self.assertEqual(moved.read_bytes(), contents)
            self.assertEqual(get(base, "/status")["runtime_server"], "stopped")

        self.assertFalse((self.target / "models").exists())
        database = self.target / "data/ember.db"
        self.assertTrue(database.is_file())
        retained = {path: path.read_bytes() for path in (self.target / "data").rglob("*")
                    if path.is_file()}
        self.assertTrue(any(path.is_relative_to(self.target / "data/backups") for path in retained))
        self.package("upgrade")
        for path, data in retained.items():
            self.assertEqual(path.read_bytes(), data)

        with self.service() as (base, env):
            self.approve(move_review, env, ok=False)
            self.launch("cli", "recover", env=env)
            self.approve(get(base, "/preview"), env)
            self.assertEqual(original.read_bytes(), contents)
            self.assertFalse(moved.exists())

        database_bytes = database.read_bytes()
        self.package("remove")
        self.assertEqual(database.read_bytes(), database_bytes)
        self.assertEqual(original.read_bytes(), contents)


if __name__ == "__main__":
    unittest.main()
