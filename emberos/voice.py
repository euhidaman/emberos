"""PCM utterances and task holds before local transcription."""
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass
from http.client import HTTPConnection
import json
import math
import struct
import threading
from uuid import uuid4
from emberos.local_access import read_token, verify_connection

SAMPLE_RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000
FRAME_BYTES = FRAME_SAMPLES * 2
MAX_FRAMES = 500
ONSET_FRAMES = 2
END_FRAMES = 25
ENERGY_THRESHOLD = 450


class Utterance:
    """Detect speech in fixed PCM frames and retain at most 10 seconds."""

    def __init__(self, on_speech):
        self.on_speech = on_speech
        self.prefix = deque(maxlen=5)
        self.audio = bytearray()
        self.frames = 0
        self.loud = 0
        self.quiet = 0
        self.detected = False
        self.done = False

    def feed(self, pcm):
        if self.done or len(pcm) != FRAME_BYTES:
            raise ValueError("Invalid PCM frame or finished utterance.")
        samples = struct.unpack("<320h", pcm)
        rms = math.sqrt(sum(sample * sample for sample in samples) / FRAME_SAMPLES)
        voiced = rms >= ENERGY_THRESHOLD
        self.frames += 1
        if not self.detected:
            self.prefix.append(pcm)
            self.loud = self.loud + 1 if voiced else 0
            if self.loud >= ONSET_FRAMES:
                self.detected = True
                self.on_speech()
                self.audio.extend(b"".join(self.prefix))
                self.prefix.clear()
        else:
            self.audio.extend(pcm)
            self.quiet = 0 if voiced else self.quiet + 1
        self.done = self.frames >= MAX_FRAMES or self.quiet >= END_FRAMES
        return self.done

    def clear(self):
        self.prefix.clear()
        self.audio.clear()
        self.done = True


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
