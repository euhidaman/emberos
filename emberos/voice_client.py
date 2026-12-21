"""Private desktop audio process. JSON lines are sent through anonymous pipes."""
import argparse
import json
import os
import queue
import subprocess
import sys
import threading

from emberos.config import ROOT_DIR, load_config

from emberos.voice import LocalTaskClient, Utterance, VoiceControlError, VoiceTurn
from emberos.voice_audio import (Microphone, Playback, PiperSynthesizer,
                                 SherpaRecognizer, VoiceUnavailable, require_files)


class VoiceProcess:
    """Run optional audio code in an owned child of a Python client."""

    def __init__(self, port, emit, root=ROOT_DIR):
        self.emit = emit
        self.commands = queue.Queue(maxsize=1)
        self.closed = threading.Event()
        self.command_lock = threading.Lock()
        self.process = subprocess.Popen(
            [sys.executable, "-B", "-u", "-m", "emberos.voice_client", "--port", str(port)],
            cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._write, daemon=True).start()

    def _read(self):
        try:
            with self.process.stdout:
                for line in self.process.stdout:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if (isinstance(event, dict) and not self.closed.is_set()
                            and type(event.get("generation")) is int
                            and event.get("mode") in ("idle", "capture", "speech")
                            and isinstance(event.get("message"), str)):
                        self.emit(self, event)
        finally:
            self.emit(self, None)

    def _write(self):
        try:
            with self.process.stdin:
                while (command := self.commands.get()) is not None:
                    self.process.stdin.write(json.dumps(command) + "\n")
                    self.process.stdin.flush()
        except (OSError, ValueError):
            self.emit(self, None)

    def _queue(self, command):
        try:
            self.commands.get_nowait()
        except queue.Empty:
            pass
        self.commands.put_nowait(command)

    def send(self, command):
        with self.command_lock:
            if self.closed.is_set() or self.process.poll() is not None:
                raise RuntimeError("The audio process is unavailable.")
            self._queue(command)

    def close(self):
        with self.command_lock:
            if self.closed.is_set():
                return
            self.closed.set()
            self._queue(None)
            if self.process.poll() is None:
                try:
                    self.process.terminate()
                except OSError:
                    pass

        # Never wait for a native audio driver in the UI thread.
        def reap():
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        threading.Thread(target=reap).start()


class VoiceClient:
    def __init__(self, tasks, emit, config=None):
        self.tasks = tasks
        self.emit = emit
        self.config = config or load_config()
        self.device = None
        self.microphone = None
        self.playback = None
        self.generation = 0
        self.canceled = threading.Event()
        self.lock = threading.Lock()
        self.capture_worker = None
        self.turn = None
        self.speech_worker = None

    def _audio(self):
        if self.device is None:
            import sounddevice
            self.device = sounddevice
        if self.microphone is None:
            self.microphone = Microphone(self.device, self.config.voice_input_device or None)
            self.playback = Playback(self.device, self.config.voice_output_device or None)

    def _flush_playback(self):
        if self.playback is not None:
            self.playback.flush()

    def _send(self, generation, event, **data):
        with self.lock:
            if generation == self.generation:
                self.emit(dict(generation=generation, event=event, **data))

    def _replace(self, generation):
        with self.lock:
            if type(generation) is not int or generation <= self.generation:
                return False
            self.canceled.set()
            self.canceled = threading.Event()
            self.generation = generation
        try:
            self._flush_playback()
        finally:
            try:
                if self.microphone is not None:
                    self.microphone.mute()
            finally:
                # Retire the voice ID even if ASR is still busy.
                with self.lock:
                    turn = self.turn
                if turn is not None:
                    turn.close()
        return True

    def command(self, command):
        generation = command.get("generation")
        if not self._replace(generation):
            return
        action = command.get("action")
        if action == "mute":
            self._send(generation, "state", message="Microphone muted. Speech is silent.", mode="idle")
            return
        if action not in ("listen", "speak"):
            return
        worker = self.capture_worker if action == "listen" else self.speech_worker
        if ((worker is not None and worker.is_alive()) or
                (action == "speak" and self.capture_worker is not None and self.capture_worker.is_alive())):
            self._send(generation, "state", message="Audio is busy. Try again.", mode="idle")
            return
        try:
            if action == "listen":
                folder = self.config.resolve_path(self.config.voice_asr_path)
                require_files(folder, ("tokens.txt", "encoder.onnx", "decoder.onnx", "joiner.onnx"))
            else:
                folder = self.config.resolve_path(self.config.voice_tts_path)
                require_files(folder, ("voice.onnx", "voice.onnx.json"))
            self._audio()
        except VoiceUnavailable as exc:
            self._send(generation, "unavailable", message=str(exc), mode="idle")
            return
        except Exception:
            self._send(generation, "unavailable", message="Local audio is unavailable. Check the PortAudio installation.", mode="idle")
            return
        canceled = self.canceled
        current = lambda: not canceled.is_set()
        if action == "listen":
            self.capture_worker = threading.Thread(
                target=self._listen, args=(generation, canceled, current, command.get("request_id"), folder),
                daemon=True)
            self.capture_worker.start()
        else:
            text = command.get("text")
            if not isinstance(text, str) or not text.strip():
                self._send(generation, "state", message="There is no reply to speak.", mode="idle")
                return
            self.speech_worker = threading.Thread(
                target=self._speak, args=(generation, text[:400], current, folder), daemon=True)
            self.speech_worker.start()

    def _listen(self, generation, canceled, current, expected_id, folder):
        turn = VoiceTurn(self.tasks, self._flush_playback, current)
        audio = Utterance(turn.on_speech)
        with self.lock:
            if not current():
                return
            self.turn = turn
        try:
            self._send(generation, "state", message="Prepare microphone. Wait for the prompt.", mode="capture")
            if not turn.begin(expected_id):
                return
            # A canceled synthesis may still be inside a native model call.
            # Keep the task paused and wait for that worker to exit.
            while self.speech_worker is not None and self.speech_worker.is_alive():
                if canceled.wait(0.05):
                    return
            if not current():
                return
            recognizer = SherpaRecognizer(folder)
            if not current() or not self.playback.wait_quiet(canceled):
                return

            def opened():
                self._send(generation, "state", message="Microphone on. Speak now, or select Mute.", mode="capture")

            self.microphone.record(audio, current, opened)
            if not current():
                return
            self._send(generation, "state", message="Microphone muted. Local recognition.", mode="capture")
            text = recognizer.recognize(audio.audio, current) if audio.detected else ""
            result = turn.finish(text[:1000])
            if result is not None:
                self._send(generation, "result", message=result.message, draft=result.draft,
                           invalidate_preview=result.invalidate_preview,
                           intent=result.intent, mode="idle",
                           request_id=turn.target["request_id"] if turn.target else None)
        except (VoiceUnavailable, VoiceControlError) as exc:
            self._send(generation, "unavailable", message=str(exc), mode="idle")
        except self.device.PortAudioError:
            self._send(generation, "unavailable", message="Microphone unavailable. Check the selected device and OS permission.", mode="idle")
        except Exception:
            self._send(generation, "unavailable", message="Voice unavailable. Check the local pack, input device, and service.", mode="idle")
        finally:
            audio.clear()
            try:
                turn.close()
            except Exception:
                self._send(generation, "state", message="Task pause state is unknown. Check task status.", mode="idle")
            finally:
                with self.lock:
                    if self.turn is turn:
                        self.turn = None

    def _speak(self, generation, text, current, folder):
        try:
            self._send(generation, "state", message="Microphone muted. Prepare local speech.", mode="speech")
            synthesizer = PiperSynthesizer(folder)
            if not current():
                return
            pcm = synthesizer.synthesize(text, current)
            if current():
                self._send(generation, "state", message="Microphone muted. Speech output active.", mode="speech")
                self.playback.play(pcm, synthesizer.rate, current)
            self._send(generation, "state", message="Microphone muted. Speech is silent.", mode="idle")
        except VoiceUnavailable as exc:
            self._send(generation, "unavailable", message=str(exc), mode="idle")
        except self.device.PortAudioError:
            self._send(generation, "unavailable", message="Output device unavailable. Check the selected device and OS permission.", mode="idle")
        except Exception:
            self._send(generation, "unavailable", message="Local speech output unavailable. Check the Piper pack and output device.", mode="idle")

    def close(self):
        self._replace(self.generation + 1)


def main():
    parser = argparse.ArgumentParser(description="Local audio process for EmberOS desktop")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    # Do not write speech, transcripts, or model exceptions to any log.
    client = VoiceClient(LocalTaskClient(args.port),
                         lambda event: print(json.dumps(event, ensure_ascii=True), flush=True))
    try:
        while line := sys.stdin.buffer.readline(8193):
            if len(line) > 8192 or not line.endswith(b"\n"):
                break
            try:
                command = json.loads(line.decode("utf-8"))
                if isinstance(command, dict):
                    client.command(command)
            except Exception:
                # Close this process if a driver or control call fails during mute.
                # Its exit releases the device even if the task pause is unresolved.
                break
    finally:
        client.close()


if __name__ == "__main__":
    main()
