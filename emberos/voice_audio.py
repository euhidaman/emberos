"""Optional CPU audio adapters for the interactive desktop session."""
from collections import deque
import ctypes
import ctypes.util
import math
import queue
import threading
import time

from emberos.model_catalog import ModelError, regular_file
from emberos.policy import parse_json
from emberos.voice import FRAME_BYTES, FRAME_MS, SAMPLE_RATE

ECHO_TAIL_SECONDS = 0.2
ECHO_REFERENCE_FRAMES = 32
MAX_OUTPUT_SECONDS = 30
CAPTURE_SLACK_SECONDS = 1


class VoiceUnavailable(RuntimeError):
    pass


class AudioReleaseError(VoiceUnavailable):
    pass


def abort_stream(stream):
    try:
        if not stream.stopped:
            stream.abort(ignore_errors=False)
    except Exception as exc:
        # A callback can stop the stream between the state check and abort.
        try:
            if stream.stopped:
                return
        except Exception:
            pass
        raise AudioReleaseError("Audio device abort failed. The audio process must close.") from exc


def close_stream(stream):
    try:
        abort_stream(stream)
        return time.monotonic()
    finally:
        try:
            stream.close(ignore_errors=False)
        except Exception as exc:
            raise AudioReleaseError("Audio device release failed. The audio process must close.") from exc


def require_files(folder, names):
    for name in names:
        path = folder / name
        try:
            path, _ = regular_file(path)
            with path.open("rb") as stream:
                if not stream.read(1):
                    raise VoiceUnavailable("The local voice pack is incomplete.")
        except (FileNotFoundError, ModelError) as exc:
            raise VoiceUnavailable("The local voice pack is incomplete. Use ordinary local files without links.") from exc
        except OSError as exc:
            raise VoiceUnavailable("Cannot read the local voice pack. Check file permissions.") from exc


def read_speech_config(path):
    try:
        limit = 4 * 1024 * 1024
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise VoiceUnavailable("The speech configuration exceeds 4 MiB. Check the voice pack.")
        data = parse_json(raw.decode("utf-8"))
        rate = data["audio"]["sample_rate"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise VoiceUnavailable("Invalid local speech configuration. Check the voice pack.") from exc
    if type(rate) is not int or not 8000 <= rate <= 48000:
        raise VoiceUnavailable("The voice has an unsupported sample rate.")
    return data


class SherpaRecognizer:
    """Use the streaming transducer API with files from the local pack."""

    def __init__(self, folder):
        require_files(folder, ("tokens.txt", "encoder.onnx", "decoder.onnx", "joiner.onnx"))
        try:
            import sherpa_onnx
        except ImportError as exc:
            raise VoiceUnavailable("The local Sherpa-ONNX package is unavailable.") from exc
        self.recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=str(folder / "tokens.txt"), encoder=str(folder / "encoder.onnx"),
            decoder=str(folder / "decoder.onnx"), joiner=str(folder / "joiner.onnx"),
            num_threads=1, sample_rate=SAMPLE_RATE, feature_dim=80,
            decoding_method="greedy_search", provider="cpu",
        )

    def close(self):
        self.recognizer = None

    def recognize(self, pcm, current):
        import numpy as np
        stream = self.recognizer.create_stream()
        for offset in range(0, len(pcm), FRAME_BYTES * 5):
            if not current():
                return ""
            block = np.frombuffer(pcm[offset:offset + FRAME_BYTES * 5], dtype="<i2")
            stream.accept_waveform(SAMPLE_RATE, block.astype(np.float32) / 32768)
            while current() and self.recognizer.is_ready(stream):
                self.recognizer.decode_stream(stream)
        if not current():
            return ""
        stream.input_finished()
        while current() and self.recognizer.is_ready(stream):
            self.recognizer.decode_stream(stream)
        return self.recognizer.get_result(stream) if current() else ""


class PiperSynthesizer:
    """Use the local Piper 1.2 API with a CPU voice."""

    def __init__(self, folder):
        require_files(folder, ("voice.onnx", "voice.onnx.json"))
        data = read_speech_config(folder / "voice.onnx.json")
        try:
            import onnxruntime as ort
            from piper.config import PiperConfig
            from piper.voice import PiperVoice
        except ImportError as exc:
            raise VoiceUnavailable("The local Piper package is unavailable.") from exc
        config = PiperConfig.from_dict(data)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        session = ort.InferenceSession(str(folder / "voice.onnx"), sess_options=options,
                                       providers=["CPUExecutionProvider"])
        self.voice = PiperVoice(config=config, session=session)
        self.rate = self.voice.config.sample_rate
        if type(self.rate) is not int or not 8000 <= self.rate <= 48000:
            raise VoiceUnavailable("The voice has an unsupported sample rate.")

    def synthesize(self, text, current):
        if not current():
            return b""
        pcm = bytearray()
        limit = self.rate * 2 * MAX_OUTPUT_SECONDS
        for block in self.voice.synthesize_stream_raw(text[:400]):
            if not current():
                return b""
            if len(block) + len(pcm) > limit:
                raise VoiceUnavailable("The speech output is too long.")
            pcm.extend(block)
        if len(pcm) % 2:
            raise VoiceUnavailable("Invalid speech output.")
        return bytes(pcm)


def stream_rate(device, name, direction, preferred):
    """Use the requested PCM rate or the selected device's native rate."""
    check = (device.check_input_settings if direction == "input"
             else device.check_output_settings)
    try:
        check(device=name, channels=1, dtype="int16", samplerate=preferred)
        return preferred
    except device.PortAudioError:
        info = device.query_devices(name, direction)
        rate = int(info["default_samplerate"])
        if not 8000 <= rate <= 192000 or rate % (1000 // FRAME_MS):
            raise VoiceUnavailable("The audio device has an unsupported sample rate.")
        check(device=name, channels=1, dtype="int16", samplerate=rate)
        return rate


def convert_rate(pcm, source, target, state=None):
    if source == target:
        return pcm, state
    # Python 3.11 provides this CPU-only PCM converter.
    import audioop
    return audioop.ratecv(pcm, 2, 1, source, target, state)


def echo_library(configured=None):
    name = str(configured) if configured else ctypes.util.find_library("speexdsp")
    if not name:
        raise VoiceUnavailable("Echo cancellation unavailable. Select Talk.")
    return name


class SpeexEcho:
    """Own a native CPU echo filter for one duplex stream."""

    def __init__(self, rate, library_path=None):
        self.samples = rate * FRAME_MS // 1000
        name = echo_library(library_path)
        try:
            library = ctypes.CDLL(name)
            library.speex_echo_state_init.argtypes = [ctypes.c_int, ctypes.c_int]
            library.speex_echo_state_init.restype = ctypes.c_void_p
            library.speex_echo_state_destroy.argtypes = [ctypes.c_void_p]
            library.speex_echo_state_destroy.restype = None
            library.speex_echo_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            library.speex_echo_ctl.restype = ctypes.c_int
            samples_pointer = ctypes.POINTER(ctypes.c_int16)
            library.speex_echo_cancellation.argtypes = [
                ctypes.c_void_p, samples_pointer, samples_pointer, samples_pointer]
            library.speex_echo_cancellation.restype = None
        except (OSError, AttributeError) as exc:
            raise VoiceUnavailable("Echo cancellation unavailable. Select Talk.") from exc
        self.library = library
        self.frame_type = ctypes.c_int16 * self.samples
        # Cover the delay between the device output and microphone input.
        self.state = library.speex_echo_state_init(self.samples, rate * 3 // 10)
        if not self.state:
            raise VoiceUnavailable("Echo cancellation unavailable. Select Talk.")
        sample_rate = ctypes.c_int(rate)
        # SPEEX_ECHO_SET_SAMPLING_RATE is part of the SpeexDSP C API.
        if library.speex_echo_ctl(self.state, 24, ctypes.byref(sample_rate)) != 0:
            self.close()
            raise VoiceUnavailable("Echo cancellation unavailable. Select Talk.")

    def cancel(self, captured, rendered):
        if not self.state or len(captured) != self.samples * 2 or len(rendered) != len(captured):
            raise ValueError("Invalid echo filter frame.")
        output = self.frame_type()
        self.library.speex_echo_cancellation(
            self.state, self.frame_type.from_buffer_copy(captured),
            self.frame_type.from_buffer_copy(rendered), output)
        return bytes(output)

    def close(self):
        if self.state:
            self.library.speex_echo_state_destroy(self.state)
            self.state = None


def duplex_rate(device, input_name, output_name):
    """Find a shared rate for the actual mono input and output devices."""
    rates = [SAMPLE_RATE]
    for name, direction in ((input_name, "input"), (output_name, "output")):
        rate = int(device.query_devices(name, direction)["default_samplerate"])
        if rate not in rates and 8000 <= rate <= 48000 and rate % (1000 // FRAME_MS) == 0:
            rates.append(rate)
    for rate in rates:
        try:
            device.check_input_settings(device=input_name, channels=1, dtype="int16", samplerate=rate)
            device.check_output_settings(device=output_name, channels=1, dtype="int16", samplerate=rate)
            return rate
        except device.PortAudioError:
            continue
    raise VoiceUnavailable("No shared audio sample rate. Select Talk.")


def device_time(timing, attribute):
    """Map one PortAudio timestamp to the monotonic clock of this process."""
    stamp = getattr(timing, attribute)
    delta = stamp - timing.currentTime
    if (stamp == 0 or not math.isfinite(delta)
            or abs(delta) > ECHO_REFERENCE_FRAMES * FRAME_MS / 1000):
        raise VoiceUnavailable("The audio device clock is unavailable.")
    return time.monotonic() + delta


class EchoReference:
    """Keep a bounded timestamped history of the actual render blocks."""

    def __init__(self, rate):
        self.rate = rate
        self.frames = deque(maxlen=ECHO_REFERENCE_FRAMES)
        self.discarded_until = None
        self.lock = threading.Lock()

    def append(self, pcm, timing):
        start = device_time(timing, "outputBufferDacTime")
        with self.lock:
            if len(self.frames) == self.frames.maxlen:
                oldest, block = self.frames[0]
                self.discarded_until = oldest + len(block) / (self.rate * 2)
            self.frames.append((start, pcm))

    def samples(self, start, count):
        # Input and output callbacks can have different frame boundaries.
        # Copy samples whose device timestamps overlap this capture block.
        result = bytearray(count * 2)
        with self.lock:
            if self.discarded_until is not None and start < self.discarded_until:
                raise VoiceUnavailable("The echo reference expired. Select Talk.")
            blocks = tuple(self.frames)
        for rendered_at, pcm in blocks:
            offset = round((rendered_at - start) * self.rate)
            first = max(0, offset)
            last = min(count, offset + len(pcm) // 2)
            if first < last:
                result[first * 2:last * 2] = pcm[(first - offset) * 2:(last - offset) * 2]
        return bytes(result)

    def discard_future(self, cutoff):
        # An abort discards queued output. Keep the reference for samples
        # that may already have reached the speaker and its acoustic tail.
        with self.lock:
            played = []
            for start, pcm in self.frames:
                count = max(0, min(len(pcm) // 2, int((cutoff - start) * self.rate)))
                if count:
                    played.append((start, pcm[:count * 2]))
            self.frames.clear()
            self.frames.extend(played)


class Microphone:
    """Open a bounded PCM stream only for one explicit request."""

    def __init__(self, device, name=None):
        self.device = device
        self.name = name
        self.lock = threading.Lock()
        self.stream = None

    def mute(self):
        with self.lock:
            if self.stream is not None:
                stream = self.stream
                self.stream = None
                close_stream(stream)

    def record(self, utterance, current, opened, *, rate=None, echo=None, reference=None):
        if not current():
            return
        if rate is None:
            rate = stream_rate(self.device, self.name, "input", SAMPLE_RATE)
        block_samples = rate * FRAME_MS // 1000
        frames = queue.Queue(maxsize=8 if echo else 32)
        failed = threading.Event()
        finished = threading.Event()

        def callback(indata, count, timing, status):
            if not current():
                raise self.device.CallbackAbort
            if status or count != block_samples or len(indata) != block_samples * 2:
                failed.set()
                raise self.device.CallbackAbort
            try:
                start = device_time(timing, "inputBufferAdcTime") if echo else None
                frames.put_nowait((bytes(indata), start))
            except (queue.Full, VoiceUnavailable):
                failed.set()
                raise self.device.CallbackAbort

        stream = None
        try:
            with self.lock:
                if not current():
                    return
                stream = self.device.RawInputStream(
                    device=self.name, samplerate=rate, channels=1, dtype="int16",
                    blocksize=block_samples, latency="low", callback=callback,
                    finished_callback=finished.set,
                )
                self.stream = stream
                if not current():
                    return
                stream.start()
                started = time.monotonic()
                if current():
                    opened()
            pending = bytearray()
            conversion = None
            while current() and not utterance.done:
                # Bound the wait even if the driver stalls before the first
                # frame. A gap cannot consume the separate speech allowance.
                expected = started + utterance.frames * FRAME_MS / 1000
                if time.monotonic() > expected + CAPTURE_SLACK_SECONDS:
                    utterance.end_input()
                    raise VoiceUnavailable("Audio capture timed out. Select Talk or Listen again.")
                if finished.is_set() or failed.is_set():
                    utterance.end_input()
                    break
                try:
                    frame, start = frames.get(timeout=0.05)
                except queue.Empty:
                    continue
                if not current():
                    break
                if echo:
                    frame = echo.cancel(frame, reference.samples(start, block_samples))
                pcm, conversion = convert_rate(frame, rate, SAMPLE_RATE, conversion)
                pending.extend(pcm)
                while len(pending) >= FRAME_BYTES and current() and not utterance.done:
                    utterance.feed(bytes(pending[:FRAME_BYTES]))
                    del pending[:FRAME_BYTES]
            if not current():
                utterance.clear()
        finally:
            with self.lock:
                if stream is not None and self.stream is stream:
                    self.stream = None
                    close_stream(stream)
        if current() and failed.is_set():
            raise VoiceUnavailable("Audio capture failed or exceeded its buffer. Select Talk or Listen again.")


class Playback:
    """Render local PCM and enforce a quiet interval before capture.

    Talk and Listen use the quiet guard. Read & listen also supplies
    the timestamped render reference to the local echo filter.
    """

    def __init__(self, device, name=None):
        self.device = device
        self.name = name
        self.lock = threading.Lock()
        self.stream = None
        self.finished = None
        self.echo_reference = None
        self.quiet_after = 0.0

    def flush(self):
        with self.lock:
            self._release()

    def _release(self):
        # The caller owns the lock. Abort discards the device queue.
        if self.stream is None:
            return
        stream = self.stream
        self.stream = None
        cutoff = time.monotonic()
        try:
            cutoff = close_stream(stream)
        finally:
            if self.echo_reference is not None:
                self.echo_reference.discard_future(cutoff)
            if self.quiet_after > cutoff:
                self.quiet_after = max(self.quiet_after, cutoff + ECHO_TAIL_SECONDS)
            self.echo_reference = None
            self.finished.set()
            self.finished = None

    def wait_quiet(self, canceled):
        with self.lock:
            delay = max(0, self.quiet_after - time.monotonic())
        return not canceled.wait(delay)

    def play(self, pcm, rate, current, *, native_rate=None, echo_reference=None):
        if not pcm or not current():
            return
        if len(pcm) % 2 or len(pcm) > rate * 2 * MAX_OUTPUT_SECONDS:
            raise VoiceUnavailable("Invalid or excessive speech output.")
        if native_rate is None:
            native_rate = stream_rate(self.device, self.name, "output", rate)
        pcm, _ = convert_rate(pcm, rate, native_rate)
        rate = native_rate
        offset = 0
        failed = threading.Event()
        finished = threading.Event()

        def callback(outdata, count, timing, status):
            nonlocal offset
            if not current() or status or count != rate * FRAME_MS // 1000:
                outdata[:] = bytes(count * 2)
                if current():
                    failed.set()
                raise self.device.CallbackAbort
            block = pcm[offset:offset + count * 2]
            offset += len(block)
            rendered = block.ljust(count * 2, b"\0")
            try:
                if echo_reference is not None:
                    echo_reference.append(rendered, timing)
                # Use the DAC time for the last reference block.
                delay = timing.outputBufferDacTime - timing.currentTime
                if not math.isfinite(delay) or delay > MAX_OUTPUT_SECONDS:
                    raise VoiceUnavailable("The audio device clock is unavailable.")
                tail = max(0.0, delay)
                self.quiet_after = time.monotonic() + tail + count / rate + ECHO_TAIL_SECONDS
            except VoiceUnavailable:
                outdata[:] = bytes(count * 2)
                failed.set()
                raise self.device.CallbackAbort
            outdata[:] = rendered
            if offset == len(pcm):
                raise self.device.CallbackStop

        stream = None
        try:
            with self.lock:
                if not current():
                    return
                stream = self.device.RawOutputStream(
                    device=self.name, samplerate=rate, channels=1, dtype="int16",
                    blocksize=rate * FRAME_MS // 1000, latency="low",
                    callback=callback, finished_callback=finished.set,
                )
                self.stream = stream
                self.finished = finished
                self.echo_reference = echo_reference
                if not current():
                    return
                stream.start()
            deadline = time.monotonic() + len(pcm) / (rate * 2) + 2
            while current() and not finished.wait(FRAME_MS / 1000):
                if time.monotonic() >= deadline:
                    raise VoiceUnavailable("Audio output timed out.")
            if failed.is_set():
                raise VoiceUnavailable("Audio output failed.")
        finally:
            with self.lock:
                if stream is not None and self.stream is stream:
                    self._release()
