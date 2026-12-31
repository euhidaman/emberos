"""Check language preferences in a private copy of the setup directory."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from emberos.config import ROOT_DIR
from emberos.model_catalog import ModelError
from emberos.voice_languages import choose_language, parse_codes, read_preferences, save_preferences


class SpeechLanguages(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "config").mkdir()
        self.path = self.root / "config" / "voice-languages.json"

    def test_order_and_duplicates(self):
        self.assertEqual(parse_codes(" fr_CA, en, FR-ca, es "), ("fr-ca", "en", "es"))
        self.assertEqual(choose_language(("es", "fr-ca", "en"), ("en", "fr")), "fr")
        self.assertEqual(choose_language(("fr-ca", "en"), ("fr", "fr_CA")), "fr_CA")
        self.assertEqual(choose_language(("uz",), ("uz-Latn", "uz-Cyrl")), "uz-Latn")

    def test_no_silent_switch_to_an_unrelated_language(self):
        with self.assertRaises(ValueError):
            choose_language(("fr", "es"), ("en", "uk"))
        with self.assertRaises(ValueError):
            choose_language(("zh-Hant",), ("zh-Hans",))

    def test_invalid_input_preserves_settings(self):
        self.assertEqual(read_preferences(self.path), ())
        save_preferences("fr,es", self.path)
        for text in ("", ".", "english", "en,,fr", "x", "en;fr", "en\x00", "en," * 100):
            with self.assertRaises(ValueError):
                save_preferences(text, self.path)
        self.assertEqual(read_preferences(self.path), ("fr", "es"))

    def test_linked_file_is_not_overwritten(self):
        other = self.root / "other"
        other.write_text("original")
        os.link(other, self.path)
        with self.assertRaises(ModelError):
            save_preferences("en", self.path)
        self.assertEqual(other.read_text(), "original")

    def test_unattended_setup_keeps_existing_preferences(self):
        shutil.copytree(ROOT_DIR / "emberos", self.root / "emberos")
        env = dict(os.environ, EMBEROS_SETUP_LANGUAGES="en,uk")
        def setup(*args):
            subprocess.run([sys.executable, "-B", "-m", "emberos.voice_languages", *args],
                           cwd=self.root, env=env, stdin=subprocess.DEVNULL, check=True, timeout=15)
        setup()
        self.assertEqual(read_preferences(self.path), ("en", "uk"))
        setup("--languages=es,en")
        env.pop("EMBEROS_SETUP_LANGUAGES")
        setup()
        setup("--languages=")
        self.assertEqual(read_preferences(self.path), ("es", "en"))

    def test_all_setup_paths_call_the_same_preference_module(self):
        for script in ("scripts/windows/setup.ps1", "scripts/portable.py"):
            self.assertIn("emberos.voice_languages", (ROOT_DIR / script).read_text(encoding="utf-8"))
        wizard = (ROOT_DIR / "installer/emberos.nsi.in").read_text(encoding="utf-8")
        self.assertIn("Page custom SpeechPage SpeechLeave", wizard)
        self.assertIn("EMBEROS_SETUP_LANGUAGES", wizard)
        self.assertNotIn("$SpeechCodes", wizard.split('Section "Install"')[1])
