"""PCM utterances and model-independent voice controls.

Audio and transcripts stay in the desktop process. Only exact control
commands and task identities cross the local API.
"""
from collections import deque
from dataclasses import dataclass
from http.client import HTTPConnection
import json
import math
import re
import struct
import threading
from uuid import uuid4
from emberos.local_access import verify_connection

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
    silent: bool = False


def voice_intent(text):
    """Use exact phrases for controls. Keep all other phrases as drafts."""
    phrase = " ".join(text.casefold().split()).rstrip(".!?")
    commands = {
        "stop": "stop", "stop now": "stop", "cancel": "cancel",
        "cancel task": "cancel", "cancel preview": "cancel", "pause": "pause", "wait": "pause",
        "continue": "continue", "resume": "continue",
        "be quiet": "silence", "silence": "silence", "stop talking": "silence",
        "explain": "explain", "what are you doing": "explain", "status": "explain",
        "undo": "undo", "undo that": "undo",
        "give me control": "surrender", "release control": "surrender",
        "surrender desktop control": "surrender",
        "correct": "correct", "change that": "correct", "prioritize": "prioritize",
    }
    if phrase in commands:
        return commands[phrase]
    if re.match(r"^(correct|change|exclude|instead|only|no,)( |$)", phrase):
        return "correct"
    if phrase.startswith("prioritize "):
        return "prioritize"
    if phrase in ("yes", "no", "ok", "okay", "approve", "confirm", "go ahead",
                  "sure", "proceed", "do it", "y", "n", "yep", "yeah", "nope", "abort",
                  "don't"):
        return "decision"
    return "draft" if phrase else "empty"


class LocalTaskClient:
    """Use loopback directly, without a proxy or a model request."""

    def __init__(self, port):
        if not 0 < port < 65536:
            raise ValueError("Invalid service port.")
        self.port = port

    def _request(self, method, path, data=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            body = json.dumps(data) if data is not None else None
            headers = verify_connection(conn, self.port)
            headers["Content-Type"] = "application/json"
            conn.request(method, path, body, headers)
            response = conn.getresponse()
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

    def control(self, action, target, voice_id):
        code, _ = self._request("POST", "/control", {
            "action": action, "request_id": target["request_id"],
            "generation": target["generation"], "voice_id": voice_id,
        })
        return code == 200


class VoiceControlError(RuntimeError):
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
        self.released = False
        self.closed = False
        self.lock = threading.Lock()

    def begin(self, expected_id=None, *, pause=True):
        with self.lock:
            if self.closed:
                return False
            return self._begin(expected_id, pause)

    def _begin(self, expected_id, pause):
        if not self.current():
            return False
        self.flush()
        task = self.client.status()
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
            self.held = self._control("voice_pause")
            if not self.held:
                raise VoiceControlError("The active task cannot pause. Check task status.")

    def on_speech(self, notify=None):
        # The render callback has its own cancellation gate. Request the task
        # hold independently of a driver abort, then flush the device queue.
        with self.lock:
            if self.closed or not self.current():
                return
            try:
                if not self.active:
                    task = self.client.status()
                    if (task["busy"] or task["last_task"] != self.target
                            or bool(task["has_preview"]) != self.has_preview):
                        raise VoiceControlError("Task state changed. Select Talk or Listen again.")
                self._hold()
                if notify is not None and self.current():
                    notify()
            finally:
                if self.current():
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
        intent = voice_intent(text)
        if intent == "silence":
            self.flush()
            if self.held:
                self.released = self._control("voice_release")
                if not self.released:
                    return VoiceResult(intent, "Speech is silent. Check the task pause state.", silent=True)
            return VoiceResult(intent, "Speech is silent.", silent=True)
        if intent in ("stop", "cancel", "surrender", "correct", "prioritize"):
            revision = ("What must change? Enter the full revised request for a new preview."
                        if intent == "correct" else
                        "Which items have priority? Enter the full revised request for a new preview.")
            if not self.active and not self.has_preview:
                if intent in ("correct", "prioritize"):
                    return VoiceResult(intent, revision)
                return VoiceResult(intent, "No active task.")
            action = "interrupt" if self.active else "discard_preview"
            accepted = self._control(action)
            if not accepted:
                return VoiceResult(intent, "The service did not confirm the control.")
            self.released = True
            if intent in ("correct", "prioritize"):
                message = ("Stop requested. Wait for the task to stop. " + revision
                           if self.active else revision)
                return VoiceResult(intent, message, invalidate_preview=True)
            message = "Stop requested." if self.active else "No active task. Preview canceled."
            if intent == "surrender":
                message = ("Stop requested. Desktop input will release at the action boundary."
                           if self.active else "No active task.")
            return VoiceResult(intent, message, invalidate_preview=True)
        if intent == "continue":
            # Residual echo must not resume a task when the reply itself
            # contains a resume command. The user can use Talk or Resume.
            if reply and re.search(r"\b(?:continue|resume)\b", reply, re.IGNORECASE):
                return VoiceResult(intent, "The reply contains a resume command. Select Talk or Resume.")
            if self.active and self.held and self._control("resume"):
                self.released = True
                return VoiceResult(intent, "Resume requested.")
            return VoiceResult(intent, "No matching task to resume.")
        if intent == "pause":
            if not self.active:
                return VoiceResult(intent, "No active task.")
            self.released = self._control("voice_keep")
            return VoiceResult(intent, "Task remains paused." if self.released
                               else "The task state changed. Check task status.")
        if intent == "explain":
            task = self.client.status()
            return VoiceResult(intent, "Task state is " + task["task_state"] + ".")
        if intent == "undo":
            message = ("Stop the active task. Then send the undo request." if self.active
                       else "Review and send the undo request.")
            return VoiceResult(intent, message, draft="undo")
        if intent == "decision":
            return VoiceResult(intent, "Use the visible approval controls.")
        if intent == "empty":
            return VoiceResult(intent, "No speech detected. The microphone is muted. Check task status.")
        message = ("Stop the active task. Then review and send the text." if self.active
                   else "Review the text before you send it.")
        return VoiceResult(intent, message, draft=text[:1000])

    def close(self):
        # A mute, failure, or unrecognized command must leave the task paused.
        # Convert only this turn's own hold. A separate manual pause survives.
        with self.lock:
            if self.closed:
                return
            self.closed = True
            if self.held and not self.released:
                self.client.control("voice_keep", self.target, self.voice_id)
