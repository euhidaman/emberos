"""PCM utterances and task holds before local transcription."""
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass
from enum import StrEnum
from http.client import HTTPConnection
import json
from math import sqrt
import struct
import threading
from uuid import uuid4
from emberos.local_access import read_token, verify_connection

SAMPLE_RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000
FRAME_BYTES = FRAME_SAMPLES * 2
WAIT_FRAMES = 10_000 // FRAME_MS
MAX_SPEECH_FRAMES = 10_000 // FRAME_MS
PREFIX_FRAMES = 300 // FRAME_MS
END_FRAMES = 900 // FRAME_MS
AMBIENT_FRAMES = 500 // FRAME_MS
ATTACK_FRAMES = 200 // FRAME_MS
CALIBRATION_FRAMES = 100 // FRAME_MS
WEAK_ATTACK_FRAMES = 120 // FRAME_MS
STRONG_ATTACK_FRAMES = 80 // FRAME_MS
FAST_FRAMES = 40 // FRAME_MS
RELEASE_FRAMES = 100 // FRAME_MS
RELEASE_MIN_FRAMES = 60 // FRAME_MS
FAST_RMS = 450


class CaptureEnd(StrEnum):
    QUIET = "quiet"
    NO_SPEECH = "no_speech"
    LIMIT = "capture_limit"
    STREAM_END = "stream_end"
    CANCELED = "canceled"


class Utterance:
    """Retain one contiguous PCM segment for an explicit voice turn."""

    def __init__(self, on_speech, *, require_strong=False):
        self.on_speech = on_speech
        self.require_strong = require_strong
        # Before a required interruption, keep at most one pause interval
        # of tentative speech in addition to the prefix and attack window.
        lead = END_FRAMES if require_strong else 0
        self.prefix = deque(maxlen=PREFIX_FRAMES + ATTACK_FRAMES + lead)
        self._lead = deque(maxlen=lead)
        self.audio = bytearray()
        self.frames = 0
        # Frame numbers start at one. The callback marks the end of its frame.
        self.speech_start_frame = None
        self.reason = None
        self._interrupted = False
        self._fast = 0
        self._noise = deque(maxlen=AMBIENT_FRAMES)
        self._attack = deque(maxlen=ATTACK_FRAMES)
        self._release = deque(maxlen=RELEASE_FRAMES)
        self._release_rms = 0
        self._quiet = 0

    @property
    def done(self):
        return self.reason is not None

    @property
    def complete(self):
        return self.reason == CaptureEnd.QUIET

    def _stop(self, reason):
        self.reason = reason
        self.prefix.clear()
        self._lead.clear()
        self._attack.clear()
        self._noise.clear()
        self._release.clear()
        if not self.complete:
            self.audio.clear()

    def _check_fast_onset(self, sum_squares):
        if self._interrupted:
            return
        # Keep the original interruption threshold independent of the
        # noise estimate, DC removal and sustained speech decision.
        fast = sum_squares >= FAST_RMS ** 2 * FRAME_SAMPLES
        self._fast = self._fast + 1 if fast else 0
        if self._fast >= FAST_FRAMES:
            self._interrupted = True
            self.on_speech()

    def _seek_speech(self, pcm, rms):
        # Use the low part of the recent idle levels. Short peaks do not raise
        # the floor. Use the estimate after at least five frames.
        calibrated = len(self._noise) >= CALIBRATION_FRAMES
        ambient = sorted(self._noise)[len(self._noise) // 4] if calibrated else 0
        self.prefix.append(pcm)
        # Recheck the entire window against the current floor. A loud room at
        # startup must not count as weak speech before the floor is ready.
        self._attack.append(rms)
        attack_rms = max(60, ambient * 3, ambient + 45)
        active = [level for level in self._attack if level >= attack_rms]
        required = STRONG_ATTACK_FRAMES if self._interrupted else WEAK_ATTACK_FRAMES
        sustained = len(active) >= required and max(active) >= min(active) * 1.5
        if sustained and (calibrated or self._interrupted):
            first = next(index for index, level in enumerate(self._attack) if level >= attack_rms)
            start = self.frames - len(self._attack) + 1 + first
            if self.require_strong and not self._interrupted:
                # A quiet lead cannot request a hold or start recognition.
                self._lead.append(start)
            else:
                while self._lead and start - self._lead[0] >= END_FRAMES:
                    self._lead.popleft()
                if self._lead:
                    start = min(start, self._lead[0])
                self._start_speech(start, ambient)
                return
        else:
            self._noise.append(rms)
        if self.frames >= WAIT_FRAMES:
            self._stop(CaptureEnd.NO_SPEECH)

    def _start_speech(self, start, ambient):
        self.speech_start_frame = start
        # Freeze the floor so quiet syllables cannot raise the threshold.
        self._release_rms = max(35, ambient * 1.7, ambient + 22)
        keep = PREFIX_FRAMES + self.frames - start + 1
        while len(self.prefix) > keep:
            self.prefix.popleft()
        self.audio.extend(b"".join(self.prefix))
        self.prefix.clear()
        self._lead.clear()

    def feed(self, pcm):
        if self.done:
            raise ValueError("The utterance is complete or canceled.")
        if len(pcm) != FRAME_BYTES:
            self.end_input()
            raise ValueError("Incomplete PCM frame. Start a new voice turn.")
        self.frames += 1
        samples = struct.unpack(f"<{FRAME_SAMPLES}h", pcm)
        sum_squares = sum(sample * sample for sample in samples)
        self._check_fast_onset(sum_squares)
        if self.done:
            return True
        total = sum(samples)
        # Remove DC bias from the energy estimate. Keep the original PCM.
        power = sum_squares * FRAME_SAMPLES - total * total
        rms = sqrt(power) / FRAME_SAMPLES
        if self.speech_start_frame is None:
            self._seek_speech(pcm, rms)
        else:
            self.audio.extend(pcm)
            # A brief noise spike cannot restart the entire quiet interval.
            self._release.append(rms >= self._release_rms)
            self._quiet = 0 if sum(self._release) >= RELEASE_MIN_FRAMES else self._quiet + 1
            # The limit wins even if quiet also reaches its threshold.
            # Do not accept a new burst as the last frame of a quiet tail.
            if self.frames - self.speech_start_frame + 1 >= MAX_SPEECH_FRAMES:
                self._stop(CaptureEnd.LIMIT)
            elif self._quiet >= END_FRAMES and not any(self._release):
                self._stop(CaptureEnd.QUIET)
        return self.done

    def end_input(self):
        """Reject stream termination before a complete quiet endpoint."""
        if not self.done:
            self._stop(CaptureEnd.STREAM_END)

    def clear(self):
        self._stop(CaptureEnd.CANCELED)


@dataclass(frozen=True)
class VoiceResult:
    intent: str
    message: str
    draft: str = ""
    invalidate_preview: bool = False


class LocalTaskClient:
    """Use loopback directly, without a proxy or a model request."""

    def __init__(self, port, *, authorization=None):
        if not 0 < port < 65536:
            raise ValueError("Invalid service port.")
        self.port = port
        self._authorization = authorization

    def for_turn(self):
        # A service restart can reuse a task generation and an empty task ID.
        return LocalTaskClient(self.port, authorization="Bearer " + read_token(self.port))

    def _request(self, method, path, data=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            body = json.dumps(data) if data is not None else None
            headers = verify_connection(conn, self.port)
            if self._authorization is not None and headers["Authorization"] != self._authorization:
                raise VoiceServiceChanged("The service changed. Select Talk or Listen again.")
            headers["Content-Type"] = "application/json"
            conn.request(method, path, body, headers)
            with conn.getresponse() as response:
                payload = response.read(16385)
                if len(payload) > 16384:
                    raise ValueError("Invalid task response.")
                return response.status, json.loads(payload)
        finally:
            conn.close()

    def status(self):
        code, data = self._request("GET", "/task-status")
        if code != 200 or not isinstance(data, dict):
            raise RuntimeError("Task status unavailable.")
        return data

    def control_reply(self, action, target, voice_id, *, pause_generation=None):
        fields = {"action": action, "request_id": target["request_id"],
                  "generation": target["generation"], "voice_id": voice_id}
        if "service_epoch" in target:
            fields["service_epoch"] = target["service_epoch"]
        if pause_generation is not None:
            fields["pause_generation"] = pause_generation
        code, data = self._request("POST", "/control", fields)
        if (code == 200 and data.get("request_id") == fields["request_id"]
                and data.get("generation") == fields["generation"]
                and ("service_epoch" not in fields
                     or data.get("service_epoch") == fields["service_epoch"])):
            return data
        return None

    def control(self, action, target, voice_id, *, pause_generation=None):
        if pause_generation is None:
            return self.control_reply(action, target, voice_id) is not None
        return self.control_reply(action, target, voice_id, pause_generation=pause_generation) is not None


class VoiceControlError(RuntimeError):
    pass


class VoiceServiceChanged(VoiceControlError):
    pass


class VoiceTurn:
    """Bind one utterance to the task present at opt-in."""

    def __init__(self, client, flush, current):
        self.client = client
        self.flush = flush
        self.current = current
        self.voice_id = uuid4().hex
        self.target = None
        self.active = False
        self.has_preview = False
        self.held = False
        self.preview_invalidated = False
        self.observed_generation = None
        self.service_epoch = None
        self.pause_generation = None
        self.closed = False
        self.lock = threading.Lock()

    def begin(self, expected_id=None, *, pause=True, expected_state=None):
        with self.lock:
            if self.closed:
                return False
            return self._begin(expected_id, pause, expected_state)

    def _begin(self, expected_id, pause, expected_state):
        if not self.current():
            return False
        self.flush()
        self.client = self.client.for_turn()
        task = self.client.status()
        # The service can restart or admit another task before this process
        # receives a desktop command. Never transfer consent to that task.
        if expected_state is not None and expected_state != (
                task["service_epoch"], task["generation"], task["pause_generation"]):
            raise VoiceControlError("Task state changed. Select voice control again.")
        self.observed_generation = task["generation"]
        self.service_epoch = task["service_epoch"]
        self.active = bool(task["busy"])
        self.has_preview = bool(task["has_preview"])
        self.target = task if self.active else task["last_task"]
        if expected_id is not None and (
                self.target is None or self.target["request_id"] != expected_id):
            raise VoiceControlError("Task state changed. Select Talk or Listen again.")
        if pause:
            self._hold()
        return self.current()

    def _hold(self):
        if self.active and not self.held:
            reply = None
            if self.current():
                reply = self.client.control_reply("voice_pause", self.target, self.voice_id,
                                                  pause_generation=self.target["pause_generation"])
            self.held = bool(reply and reply.get("voice_id") == self.voice_id
                             and type(reply.get("pause_generation")) is int)
            if not self.held:
                raise VoiceControlError("The active task cannot pause. Check task status.")
            self.pause_generation = reply["pause_generation"]

    def pause(self):
        with self.lock:
            if self.closed or not self.current():
                return False
            self._hold()
            return self.current()

    def check_current(self):
        """Check the task again before a native device opens."""
        with self.lock:
            if self.closed or not self.current():
                return False
            task = self.client.status()
            if task["generation"] != self.observed_generation or task["busy"] != self.active:
                raise VoiceControlError("Task state changed. Select voice control again.")
            if self.active:
                pause = self.pause_generation if self.held else self.target["pause_generation"]
                if (task["request_id"] != self.target["request_id"]
                        or task["task_state"] == "stopping" or task["pause_generation"] != pause
                        or (self.held and task["voice_id"] != self.voice_id)):
                    raise VoiceControlError("Task state changed. Select voice control again.")
            elif task["last_task"] != self.target or bool(task["has_preview"]) != self.has_preview:
                raise VoiceControlError("Task state changed. Select voice control again.")
            return self.current()

    def start_speech(self):
        """Request the hold without blocking the capture consumer."""
        result = Future()

        def hold():
            try:
                self.on_speech(flush=False)
            except Exception as exc:
                result.set_exception(exc)
            else:
                result.set_result(None)

        threading.Thread(target=hold, daemon=True).start()
        return result

    def on_speech(self, notify=None, *, flush=True):
        # The audio worker supplies its own cancellation gate for an async hold.
        with self.lock:
            if self.closed or not self.current():
                return
            try:
                if not self.active:
                    task = self.client.status()
                    if (task["busy"] or task["last_task"] != self.target
                            or task["generation"] != self.observed_generation
                            or bool(task["has_preview"]) != self.has_preview):
                        raise VoiceControlError("Task state changed. Select Talk or Listen again.")
                self._hold()
                if self.has_preview and not self.active and not self.preview_invalidated:
                    if not self._control("discard_preview"):
                        raise VoiceControlError("The preview changed. Select Talk or Listen again.")
                    self.preview_invalidated = True
                if notify is not None and self.current():
                    notify()
            finally:
                if flush and self.current():
                    self.flush()

    def _control(self, action):
        return bool(self.target and self.current()
                    and self.client.control(action, self.target, self.voice_id))

    def finish(self, text, *, reply=None):
        with self.lock:
            if self.closed or not self.current():
                return None
            return self._finish(text, reply)

    def _finish(self, text, reply):
        if not self.current():
            return None
        if not text.strip():
            return VoiceResult("empty", "No speech detected. Check task status.",
                               invalidate_preview=self.preview_invalidated)
        task = self.client.status()
        if not self.current():
            return None
        target = task if task["busy"] else task["last_task"]
        if target is None:
            matching = self.target is None
        else:
            matching = (self.target is not None and target["request_id"] == self.target["request_id"]
                        and target["generation"] == self.target["generation"])
        if not matching or task["generation"] != self.observed_generation or task["busy"] != self.active:
            return VoiceResult("obsolete", "The task changed. Select Talk or Listen again.")
        # The client submits the complete transcript with the exact pause.
        if self.active:
            if (not task["busy"] or not self.held or task["voice_id"] != self.voice_id
                    or task["pause_generation"] != self.pause_generation
                    or task["task_state"] not in ("paused", "pausing")):
                return VoiceResult("obsolete", "The task pause changed. Select Talk or Listen again.")
            return VoiceResult("draft", "The task remains paused. Request local interpretation.",
                               draft=text)
        return VoiceResult("draft", "Review the draft before you send it.", draft=text,
                           invalidate_preview=self.preview_invalidated)

    def close(self):
        # A mute, failure, or unrecognized command must leave the task paused.
        # Convert only this turn's own hold. A separate manual pause survives.
        with self.lock:
            if self.closed:
                return
            self.closed = True
            if self.held:
                try:
                    self.client.control("voice_keep", self.target, self.voice_id,
                                        pause_generation=self.pause_generation)
                except VoiceServiceChanged:
                    pass
