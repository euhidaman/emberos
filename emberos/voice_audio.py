"""Optional CPU audio adapters for the interactive desktop session."""
from collections import deque
import json
import queue
import threading
import time

from emberos.voice import FRAME_BYTES, FRAME_MS, SAMPLE_RATE

ECHO_TAIL_SECONDS = 0.2
MAX_OUTPUT_SECONDS = 30


class VoiceUnavailable(RuntimeError):
    pass


def require_files(folder, names):
    for name in names:
        if not (folder / name).is_file():
            raise VoiceUnavailable("The local voice pack is incomplete.")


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
        try:
            import onnxruntime as ort
            from piper.config import PiperConfig
            from piper.voice import PiperVoice
        except ImportError as exc:
            raise VoiceUnavailable("The local Piper package is unavailable.") from exc
        with (folder / "voice.onnx.json").open(encoding="utf-8") as stream:
            config = PiperConfig.from_dict(json.load(stream))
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
                self.stream.abort()

    def record(self, utterance, current, opened):
        if not current():
            return
        rate = stream_rate(self.device, self.name, "input", SAMPLE_RATE)
        block_samples = rate * FRAME_MS // 1000
        frames = queue.Queue(maxsize=32)
        failed = threading.Event()

        def callback(indata, count, timing, status):
            if not current():
                raise self.device.CallbackAbort
            if status or count != block_samples:
                failed.set()
                raise self.device.CallbackAbort
            try:
                frames.put_nowait(bytes(indata))
            except queue.Full:
                failed.set()
                raise self.device.CallbackAbort

        stream = self.device.RawInputStream(
            device=self.name, samplerate=rate, channels=1, dtype="int16",
            blocksize=block_samples, latency="low", callback=callback,
        )
        try:
            with self.lock:
                if not current():
                    return
                self.stream = stream
                stream.start()
            opened()
            deadline = time.monotonic() + 11
            pending = bytearray()
            conversion = None
            while current() and not utterance.done and time.monotonic() < deadline:
                if failed.is_set():
                    raise VoiceUnavailable("Audio capture failed or exceeded its buffer.")
                try:
                    frame = frames.get(timeout=0.05)
                except queue.Empty:
                    continue
                if current():
                    pcm, conversion = convert_rate(frame, rate, SAMPLE_RATE, conversion)
                    pending.extend(pcm)
                    while len(pending) >= FRAME_BYTES and current() and not utterance.done:
                        utterance.feed(bytes(pending[:FRAME_BYTES]))
                        del pending[:FRAME_BYTES]
            if failed.is_set():
                raise VoiceUnavailable("Audio capture failed or exceeded its buffer.")
            if current() and not utterance.done:
                raise VoiceUnavailable("Audio capture timed out.")
        finally:
            with self.lock:
                self.stream = None
                try:
                    stream.abort()
                finally:
                    stream.close()


class Playback:
    """Render local PCM and enforce a quiet interval before capture.

    This is a half-duplex echo guard. Actual acoustic echo cancellation is
    unavailable. The render reference contains only the last ten blocks.
    """

    def __init__(self, device, name=None):
        self.device = device
        self.name = name
        self.lock = threading.Lock()
        self.stream = None
        self.finished = None
        self.reference = deque(maxlen=10)
        self.quiet_after = 0.0

    def flush(self):
        with self.lock:
            if self.stream is not None:
                # Abort discards the device queue. Stop would drain it.
                self.stream.abort()
                self.finished.set()
            if self.reference:
                self.quiet_after = max(self.quiet_after, time.monotonic() + ECHO_TAIL_SECONDS)
            self.reference.clear()

    def wait_quiet(self, canceled):
        with self.lock:
            delay = max(0, self.quiet_after - time.monotonic())
        return not canceled.wait(delay)

    def play(self, pcm, rate, current):
        if not pcm or not current():
            return
        if len(pcm) % 2 or len(pcm) > rate * 2 * MAX_OUTPUT_SECONDS:
            raise VoiceUnavailable("Invalid or excessive speech output.")
        native_rate = stream_rate(self.device, self.name, "output", rate)
        pcm, _ = convert_rate(pcm, rate, native_rate)
        rate = native_rate
        offset = 0
        failed = threading.Event()
        finished = threading.Event()

        def callback(outdata, count, timing, status):
            nonlocal offset
            if not current() or status:
                outdata[:] = bytes(count * 2)
                if status:
                    failed.set()
                raise self.device.CallbackAbort
            block = pcm[offset:offset + count * 2]
            offset += len(block)
            outdata[:] = block.ljust(count * 2, b"\0")
            self.reference.append(block)
            # Use the DAC time for the last reference block if available.
            tail = max(0.0, timing.outputBufferDacTime - timing.currentTime)
            self.quiet_after = time.monotonic() + tail + count / rate + ECHO_TAIL_SECONDS
            if offset == len(pcm):
                raise self.device.CallbackStop

        stream = self.device.RawOutputStream(
            device=self.name, samplerate=rate, channels=1, dtype="int16",
            blocksize=rate * FRAME_MS // 1000, latency="low",
            callback=callback, finished_callback=finished.set,
        )
        try:
            with self.lock:
                if not current():
                    return
                self.stream = stream
                self.finished = finished
                stream.start()
            if not finished.wait(len(pcm) / (rate * 2) + 2):
                raise VoiceUnavailable("Audio output timed out.")
            if failed.is_set() and current():
                raise VoiceUnavailable("Audio output failed.")
        finally:
            with self.lock:
                self.stream = None
                self.finished = None
                try:
                    stream.abort()
                finally:
                    stream.close()
                    self.reference.clear()
