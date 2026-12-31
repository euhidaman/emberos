"""Check trust boundaries without a microphone or a model download."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from emberos.config import Config
from emberos.model_catalog import system_name
from emberos.voice_audio import VoiceUnavailable
from emberos.voice_client import _recognizer_type
from emberos.voice_tinyasr import TinyRecognizer, _append_words, read_pack


class SpeechPackTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.library = {"linux": "libtinyasr.so", "macos": "libtinyasr.dylib",
                        "windows": "tinyasr.dll"}[system_name()]
        self.files = {name: "0" * 64 for name in (self.library, "model.tzf", "silero_vad.onnx")}

    def manifest(self, language="en"):
        raw = json.dumps(dict(language=language, files=self.files)).encode()
        (self.root / "asr.json").write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def test_explicit_approval(self):
        pin = self.manifest()
        self.assertEqual(read_pack(self.root, pin), (self.library, b"en", self.files))
        for invalid in (None, "", "1" * 64):
            with self.assertRaises(VoiceUnavailable):
                read_pack(self.root, invalid)
        self.manifest("uk")
        with self.assertRaises(VoiceUnavailable):
            read_pack(self.root, pin)

    def test_pack_rejects_unlisted_paths_and_invalid_languages(self):
        for invalid in ("", "en,ru", "en\\0", "en\x00", None):
            with self.assertRaises(VoiceUnavailable):
                read_pack(self.root, self.manifest(invalid))
        self.files["../native"] = self.files.pop(self.library)
        with self.assertRaises(VoiceUnavailable):
            read_pack(self.root, self.manifest())

    def test_changed_files_fail_before_native_load(self):
        pin = self.manifest()
        for name in self.files:
            (self.root / name).write_bytes(b"changed")
        with self.assertRaisesRegex(VoiceUnavailable, "speech files"):
            TinyRecognizer(self.root, pin)

    def test_no_implicit_change_of_backend(self):
        self.assertEqual(Config().voice_asr_backend, "sherpa")
        with self.assertRaises(VoiceUnavailable):
            _recognizer_type(Config(voice_asr_backend="unknown"), self.root)

    def test_decoder_preserves_word_boundaries_across_chunks(self):
        parts = []
        _append_words(parts, '[{"text":"One"}]')
        _append_words(parts, '[{"text":"." , "join":true},{"text":"Two"}]')
        self.assertEqual("".join(parts), "One. Two")
        for raw in ('{}', '[1]', '[{"text":1}]', '[{"text":"x","join":"no"}]'):
            with self.assertRaises(VoiceUnavailable):
                _append_words([], raw)
