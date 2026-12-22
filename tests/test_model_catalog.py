"""Reject invalid catalog and runtime data with copies of real project files."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree

from emberos.bitnet_manager import BitNetManager
from emberos.config import Config, ROOT_DIR, MODEL_CATALOG_PATH, MODEL_RUNTIME_TRUST_DIR
from emberos.model_catalog import (
    ModelError, NEEDLE_DISABLED, checked_file, gguf_identity, load_catalog, read_json_file, native_arch, system_name,
)
from emberos.model_packs import discover_packs, install_model
from emberos.model_runtime import check_native_binary, read_release
from emberos.policy import ActionTarget, PolicyError, authorize, digest, local_path, LOCAL_PRINCIPAL
from emberos.platform_runtime import native_executable


class CatalogChecks(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.catalog = load_catalog()
        self.config = Config(model_pack_dir=str(self.root / "packs"),
                             model_path=str(self.root / "legacy.gguf"))
        self.checkpoint = lambda: None
        self.readme = self.root / "README.md"
        shutil.copyfile(ROOT_DIR / "README.md", self.readme)

    def test_publisher_catalog_and_package_files(self):
        # The complete catalog is part of the installed source package.
        data = read_json_file(MODEL_CATALOG_PATH)
        self.assertEqual(data["version"], 1)
        self.assertEqual([vars(entry) for entry in self.catalog.values()], data["models"])
        self.assertEqual(len(self.catalog), 6)
        self.assertEqual(len({entry.sha256 for entry in self.catalog.values()}), len(self.catalog))
        for entry in self.catalog.values():
            self.assertEqual(len(entry.revision), 40)
            self.assertEqual(len(entry.sha256), 64)
            self.assertIn(entry.license, ("apache-2.0", "mit"))
        self.assertEqual(self.catalog["needle-3"].runtime, "cactus")
        self.assertEqual(self.catalog["needle-3"].capabilities, {"proposals"})
        self.assertTrue(self.catalog["needle-3"].filename.endswith(".cact"))
        self.assertEqual(self.catalog["bonsai-1.7b"].runtime, "llama.cpp-q1_0")
        self.assertEqual(self.catalog["bonsai-2-2b"].runtime, "llama.cpp-q2_0")
        self.assertEqual(self.catalog["bitnet"].runtime, "bitnet")
        for entry in self.catalog.values():
            if entry.runtime == "llama.cpp":
                self.assertEqual(entry.capabilities, {"text", "proposals"})
        wix = ElementTree.parse(ROOT_DIR / "installer" / "emberos.wxs")
        sources = [node.attrib["Source"].replace("\\", "/") for node in
                   wix.findall(".//{http://schemas.microsoft.com/wix/2006/wi}File")]
        for name in ("model_catalog.json", "model_catalog.py", "model_runtime.py",
                     "model_packs.py", "bitnet_manager.py"):
            self.assertIn(f"$(var.ProjectRoot)/emberos/{name}", sources)
        script = self.root / "emberos.nsi"
        icon = self.root / "EmberOS Setup.ico"
        subprocess.run([sys.executable, "-B", str(ROOT_DIR / "scripts/generate_icon.py"), str(icon)],
                       cwd=self.root, check=True, capture_output=True, timeout=20)
        subprocess.run([sys.executable, "-B", str(ROOT_DIR / "installer/package.py"),
                        "nsis", str(script), str(self.root / "EmberOS Setup.exe"), "--icon", str(icon)],
                       cwd=self.root, check=True, capture_output=True, timeout=20)
        nsis = script.read_text(encoding="utf-8-sig")
        resources = [MODEL_CATALOG_PATH, *(ROOT_DIR / "emberos").glob("*.py")]
        for path in resources:
            quoted = str(path).replace("$", "$$").replace('"', r'$\"')
            self.assertIn(f'File "{quoted}"', nsis)

    def test_catalog_import_rejects_real_non_model_files_for_all_families(self):
        for entry in self.catalog.values():
            with self.subTest(family=entry.family):
                path = self.root / entry.filename
                shutil.copyfile(self.readme, path)
                with self.assertRaisesRegex(ModelError, "byte count"):
                    install_model(entry.family, path, self.config)
                self.assertTrue(path.is_file())
                self.assertFalse(Path(self.config.model_pack_dir).exists())

    def test_data_filename_and_unknown_family(self):
        entry = next(model for model in self.catalog.values() if model.role == "text")
        with self.assertRaisesRegex(ModelError, "filename"):
            entry.verify(self.readme, self.checkpoint)
        with self.assertRaisesRegex(ModelError, "Unknown model family"):
            install_model(self.readme.name, self.readme, self.config)

    def test_model_manifest_cannot_grant_trust(self):
        # Use the real catalog as an unapproved manifest inside the pack tree.
        # Its valid publisher digests cannot authorize a native executable.
        entry = self.catalog["smollm2-360m"]
        pack = Path(self.config.model_pack_dir) / entry.family
        pack.mkdir(parents=True)
        shutil.copyfile(MODEL_CATALOG_PATH, pack / "pack.json")
        shutil.copyfile(self.readme, pack / entry.filename)
        (pack / entry.filename).chmod(0o444)
        self.config.model_family = entry.family
        manager = BitNetManager(self.config)
        self.assertFalse(manager.available())
        with self.assertRaisesRegex(ModelError, "byte count"):
            manager.complete([{"role": "user", "content": self.readme.name}])
        self.assertEqual(manager.get_server_status(), "stopped")
        self.assertIsNone(manager._proc)

    def test_legacy_bitnet_path_cannot_bypass_catalog(self):
        entry = self.catalog["bitnet"]
        legacy = self.root / entry.filename
        shutil.copyfile(self.readme, legacy)
        legacy.chmod(0o444)
        self.config.model_family = entry.family
        self.config.model_path = str(legacy)
        with self.assertRaisesRegex(ModelError, "byte count"):
            discover_packs(self.config, self.checkpoint)
        self.assertFalse(BitNetManager(self.config).available())

    def test_needle_requires_cactus(self):
        self.config.model_family = "needle-3"
        manager = BitNetManager(self.config)
        self.assertFalse(manager.available("proposals"))
        with self.assertRaisesRegex(ModelError, "Cactus"):
            manager.complete([{"role": "user", "content": self.readme.name}])
        self.assertIn(".cact", NEEDLE_DISABLED)
        self.assertIsNone(manager._proc)

    def test_independent_runtime_digest_and_schema(self):
        manifest = self.root / "runtime.json"
        shutil.copyfile(MODEL_CATALOG_PATH, manifest)
        good_digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
        wrong_digest = hashlib.sha256(self.readme.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ModelError, "independently trusted SHA-256"):
            read_release(self.root, wrong_digest)
        with self.assertRaisesRegex(ModelError, "incompatible"):
            read_release(self.root, good_digest)
        with self.assertRaisesRegex(ModelError, "independent lowercase SHA-256"):
            read_release(self.root, "")

    def test_untrusted_runtime_manifest_cannot_install_project_data_as_code(self):
        project = self.root / "project"
        shutil.copytree(ROOT_DIR / "emberos", project / "emberos", ignore=shutil.ignore_patterns("__pycache__"))
        entry = self.catalog["qwen3-0.6b"]
        release = self.root / "release"
        release.mkdir()
        binary = release / native_executable("llama-server")
        shutil.copyfile(self.readme, binary)
        # This manifest is deliberately malicious. Use actual project bytes
        # and catalog metadata to try to label a document as native code.
        data = {
            "version": 1, "runtime": entry.runtime, "backend": "cpu",
            "revision": entry.revision, "os": system_name(), "arch": native_arch(),
            "files": {binary.name: {"bytes": binary.stat().st_size,
                                   "sha256": hashlib.sha256(binary.read_bytes()).hexdigest()}},
            "models": {entry.family: {"sha256": entry.sha256, "architecture": entry.family,
                                       "file_type": None, "memory_mib": self.config.model_memory_mib}},
        }
        manifest = release / "runtime.json"
        manifest.write_text(json.dumps(data), encoding="utf-8")
        manifest_digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
        result = subprocess.run(
            [sys.executable, "-B", "-m", "emberos.model_packs", "install-runtime",
             str(release), "--sha256", manifest_digest], cwd=project,
            text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertIn("native executable", result.stderr)
        trust = project / "data" / "model-runtimes"
        self.assertFalse((trust / manifest_digest).exists())
        self.assertEqual(list(trust.glob("*.pin")), [])
        self.assertEqual(binary.read_bytes(), self.readme.read_bytes())

        # A standard llama.cpp release cannot claim the specialized Q1_0
        # family, even if it supplies the exact publisher weight digest.
        bonsai = self.catalog["bonsai-1.7b"]
        data["models"][bonsai.family] = dict(data["models"][entry.family],
                                            sha256=bonsai.sha256)
        manifest.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ModelError, "compatible model support"):
            read_release(release, hashlib.sha256(manifest.read_bytes()).hexdigest())

    def test_gguf_metadata_rejects_project_text(self):
        with self.assertRaisesRegex(ModelError, "GGUF"):
            gguf_identity(self.readme, self.checkpoint)

    def test_embedding_path_requires_a_catalog(self):
        from emberos.memory import VectorStore
        vectors = self.root / "vectors"
        with self.assertRaisesRegex(ModelError, "embedding catalog"):
            VectorStore(str(vectors), model_path=str(self.readme))
        self.assertFalse(vectors.exists())

    def test_native_header_checks_real_executable_and_project_data(self):
        binary = self.root / native_executable("llama-server")
        shutil.copyfile(Path(sys.executable).resolve(), binary)
        # This checks only the native header. Python is never a model runtime.
        check_native_binary(binary)
        shutil.copyfile(self.readme, binary)
        with self.assertRaisesRegex(ModelError, "native executable"):
            check_native_binary(binary)

    def test_verified_copy_preserves_bytes_and_rejects_mutable_installation(self):
        data = self.readme.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        installed = self.root / "installed"
        checked_file(self.readme, self.checkpoint, expected=digest, size=len(data),
                     destination=installed)
        self.assertEqual(installed.read_bytes(), data)
        self.assertEqual(installed.stat().st_mode & 0o222, 0)
        checked_file(installed, self.checkpoint, expected=digest, readonly=True)
        installed.chmod(0o644)
        with self.assertRaisesRegex(ModelError, "writable"):
            checked_file(installed, self.checkpoint, expected=digest, readonly=True)

    def test_copy_rejects_modification_during_verification(self):
        calls = 0
        def checkpoint():
            nonlocal calls
            calls += 1
            if calls == 2:
                self.readme.write_bytes((ROOT_DIR / "config" / "default.json").read_bytes())
        digest = hashlib.sha256(self.readme.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ModelError, "changed during verification"):
            checked_file(self.readme, checkpoint, expected=digest)

    def test_copy_stop_checkpoint(self):
        def checkpoint():
            raise InterruptedError("Task stopped.")
        target = self.root / "output"
        with self.assertRaises(InterruptedError):
            checked_file(self.readme, checkpoint, destination=target)
        self.assertFalse(target.exists())

    def test_link_and_traversal_rejection(self):
        link = self.root / "hardlink"
        os.link(self.readme, link)
        with self.assertRaisesRegex(ModelError, "one link"):
            checked_file(link, self.checkpoint)
        link.unlink()
        folder = self.root / "folder"
        folder.mkdir()
        with self.assertRaisesRegex(ModelError, "traversal"):
            checked_file(folder / ".." / self.readme.name, self.checkpoint)
        alias = self.root / "alias"
        try:
            alias.symlink_to(self.readme)
        except OSError:
            self.skipTest("The OS denied symbolic link creation.")
        with self.assertRaisesRegex(ModelError, "Links"):
            checked_file(alias, self.checkpoint)

    def test_catalog_and_runtime_approval_paths_are_protected(self):
        for path in (MODEL_CATALOG_PATH, MODEL_RUNTIME_TRUST_DIR,
                     MODEL_RUNTIME_TRUST_DIR / "llama.cpp-cpu.pin"):
            with self.assertRaisesRegex(PolicyError, "model trust files"):
                local_path(str(path))
            arguments = {"path": str(path), "content": self.readme.name}
            self.assertEqual(authorize(
                LOCAL_PRINCIPAL, "protected-model-file", 1, "write_file", arguments,
                ActionTarget("proposal", (str(path),)), digest(arguments)), "deny")

    def test_catalog_cli_and_no_network_install_from_wrong_media(self):
        command = [sys.executable, "-B", "-m", "emberos.model_packs"]
        result = subprocess.run(command + ["catalog"], cwd=ROOT_DIR, text=True,
                                capture_output=True, timeout=10, check=True)
        self.assertEqual(json.loads(result.stdout), [vars(entry) for entry in self.catalog.values()])
        # The failure must occur before any installation path is created.
        result = subprocess.run(command + ["install", "qwen3-0.6b", str(self.readme)],
                                cwd=ROOT_DIR, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertIn("filename", result.stderr)


if __name__ == "__main__":
    unittest.main()
