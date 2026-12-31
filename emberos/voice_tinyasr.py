"""CPU transcription of complete utterances with a local TinyASR v10 pack."""
from array import array
import ctypes as c
import re
import sys

from emberos.model_catalog import (MIB, ModelError, checked_file, is_digest,
                                    read_json_file, system_name)
from emberos.model_runtime import check_native_binary
from emberos.policy import parse_json
from emberos.voice import SAMPLE_RATE
from emberos.voice_audio import VoiceUnavailable
from emberos.voice_languages import choose_language, read_preferences


def read_pack(folder, pin):
    """Require independent approval of the library, weights, detector and language."""
    if not is_digest(pin):
        raise VoiceUnavailable("Set the trusted SHA-256 digest for the speech manifest.")
    library = {"linux": "libtinyasr.so", "macos": "libtinyasr.dylib",
               "windows": "tinyasr.dll"}.get(system_name())
    if not library:
        raise VoiceUnavailable("The speech library does not support this OS.")
    try:
        data = read_json_file(folder / "asr.json", expected=pin)
        if not isinstance(data, dict) or set(data) != {"language", "files"}:
            raise ModelError("Invalid manifest.")
        language, files = data["language"], data["files"]
        if not isinstance(language, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", language):
            raise ModelError("Invalid language.")
        if not isinstance(files, dict) or set(files) != {library, "model.tzf", "silero_vad.onnx"}:
            raise ModelError("Incorrect pack files.")
        if not all(is_digest(value) for value in files.values()):
            raise ModelError("Invalid digest.")
        return library, language.encode("ascii"), files
    except (OSError, ModelError) as exc:
        raise VoiceUnavailable("Check the local speech manifest and its approved digest.") from exc


def _bind(path):
    # On Windows resolve dependencies only from the system directory.
    lib = c.CDLL(str(path), winmode=0x800) if sys.platform == "win32" else c.CDLL(str(path))
    pointer, text, size, number = c.c_void_p, c.c_char_p, c.c_size_t, c.c_uint32

    def bind(name, result, *args):
        function = getattr(lib, "tinyasr_" + name)
        function.restype = result
        function.argtypes = args
        return function

    if bind("version", number)() != 10:
        raise VoiceUnavailable("Use version 10 of the TinyASR API.")
    bind("load_file", pointer, text, text, text, size)
    bind("free", None, pointer)
    bind("lang_count", number, pointer)
    bind("lang", text, pointer, number)
    bind("file_new", pointer, pointer, text, number, text, size)
    bind("file_push", None, pointer, c.POINTER(c.c_float), size)
    bind("file_finish", None, pointer)
    bind("file_next", text, pointer)
    bind("file_free", None, pointer)
    return lib


def _append_words(parts, raw):
    words = parse_json(raw)
    if not isinstance(words, list):
        raise VoiceUnavailable("Invalid speech result.")
    for word in words:
        if (not isinstance(word, dict) or not isinstance(word.get("text"), str)
                or not isinstance(word.get("join", False), bool)):
            raise VoiceUnavailable("Invalid speech result.")
        if parts and not word.get("join"):
            parts.append(" ")
        parts.append(word["text"])


class TinyRecognizer:
    """Use a single native model and a fresh decoder for each complete clip."""

    def __init__(self, folder, pin):
        library, default, files = read_pack(folder, pin)
        try:
            for name, digest in files.items():
                checked_file(folder / name, lambda: None, expected=digest, maximum=128 * MIB)
            check_native_binary(folder / library, shared_library=True)
            self.lib = _bind(folder / library)
            model = str(folder / "model.tzf").encode("utf-8")
            detector = str(folder / "silero_vad.onnx").encode("utf-8")
            self.handle = self.lib.tinyasr_load_file(model, detector, None, 0)
        except (AttributeError, OSError, ModelError) as exc:
            raise VoiceUnavailable("Check the speech files and native library for this CPU.") from exc
        if not self.handle:
            raise VoiceUnavailable("The speech model or detector is incompatible.")

        available = []
        try:
            available = [self.lib.tinyasr_lang(self.handle, i).decode("ascii")
                         for i in range(self.lib.tinyasr_lang_count(self.handle))]
            preferred = read_preferences() or (default.decode("ascii"),)
            self.language = choose_language(preferred, available)
        except (ValueError, ModelError, OSError, AttributeError) as exc:
            self.close()
            raise VoiceUnavailable("Check your speech preferences. This pack supports "
                                   + ", ".join(available) + ".") from exc

    def close(self):
        if self.handle:
            self.lib.tinyasr_free(self.handle)
            self.handle = None

    def recognize(self, pcm, current):
        if not current() or not pcm:
            return ""
        if not self.handle or len(pcm) % 2:
            raise VoiceUnavailable("The speech decoder or audio is invalid.")
        stream = self.lib.tinyasr_file_new(self.handle, self.language.encode("ascii"), 4, None, 0)
        if not stream:
            raise VoiceUnavailable("Check the language in the speech manifest.")
        parts = []
        try:
            block = SAMPLE_RATE * 2
            for start in range(0, len(pcm), block):
                if not current():
                    return ""
                samples = array("h", pcm[start:start + block])
                if sys.byteorder != "little":
                    samples.byteswap()
                floats = array("f", (sample / 32768 for sample in samples))
                data = (c.c_float * len(floats)).from_buffer(floats)
                self.lib.tinyasr_file_push(stream, data, len(floats))
                self._drain(stream, parts, current)
            if not current():
                return ""
            self.lib.tinyasr_file_finish(stream)
            self._drain(stream, parts, current)
            return "".join(parts).strip() if current() else ""
        except (ValueError, RecursionError) as exc:
            raise VoiceUnavailable("Invalid speech result.") from exc
        finally:
            self.lib.tinyasr_file_free(stream)

    def _drain(self, stream, parts, current):
        while current():
            raw = self.lib.tinyasr_file_next(stream)
            if raw is None:
                break
            _append_words(parts, raw)
