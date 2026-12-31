"""Private desktop audio process. JSON lines are sent through anonymous pipes."""
import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time

from emberos.config import ROOT_DIR, load_config
from emberos.platform_runtime import background_process_flags

from emberos.voice import CaptureEnd, LocalTaskClient, SAMPLE_RATE, Utterance, VoiceControlError, VoiceTurn
from emberos.voice_audio import (AudioReleaseError, EchoReference, Microphone, Playback, PiperSynthesizer,
                                 SherpaRecognizer, SpeexEcho, VoiceUnavailable, duplex_rate,
                                 echo_library, read_speech_config, require_files, stream_rate)

AUDIO_RELEASE_TIMEOUT = 2


def _recognizer_type(config, folder):
    if config.voice_asr_backend == "sherpa":
        require_files(folder, ("tokens.txt", "encoder.onnx", "decoder.onnx", "joiner.onnx"))
        return SherpaRecognizer
    if config.voice_asr_backend == "tinyasr":
        from emberos.voice_tinyasr import TinyRecognizer, read_pack
        pin = os.environ.get("EMBEROS_TINYASR_SHA256")
        read_pack(folder, pin)
        return lambda path: TinyRecognizer(path, pin)
    raise VoiceUnavailable("Select a supported local speech recognizer.")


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
            creationflags=background_process_flags())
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
                self.process.wait(timeout=AUDIO_RELEASE_TIMEOUT)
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
                data.setdefault("microphone_open", False)
                self.emit(dict(generation=generation, event=event, **data))

    def _device_failed(self, error):
        # This resource failure can outlive its voice generation.
        with self.lock:
            self.canceled.set()
            self.emit(dict(generation=self.generation, event="fatal", mode="capture",
                           message=str(error)))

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
        if action not in ("listen", "listen_onset", "read_listen", "speak"):
            self._send(generation, "unavailable", message="Unknown voice control.", mode="idle")
            return
        capture = action != "speak"
        worker = self.capture_worker if capture else self.speech_worker
        if ((worker is not None and worker.is_alive()) or
                (not capture and self.capture_worker is not None and self.capture_worker.is_alive())):
            self._send(generation, "state", message="Audio is busy. Try again.", mode="idle")
            return
        text = command.get("text")
        if action in ("speak", "read_listen") and (not isinstance(text, str) or not text.strip()):
            self._send(generation, "state", message="There is no reply to speak.", mode="idle")
            return
        try:
            asr_folder = self.config.resolve_path(self.config.voice_asr_path)
            tts_folder = self.config.resolve_path(self.config.voice_tts_path)
            if capture:
                recognizer_type = _recognizer_type(self.config, asr_folder)
            if action in ("speak", "read_listen"):
                require_files(tts_folder, ("voice.onnx", "voice.onnx.json"))
                speech_config = read_speech_config(tts_folder / "voice.onnx.json")
            echo = None
            if action == "read_listen":
                configured = self.config.voice_echo_library
                echo = echo_library(self.config.resolve_path(configured) if configured else None)
            self._audio()
        except VoiceUnavailable as exc:
            self._send(generation, "unavailable", message=str(exc), mode="idle")
            return
        except Exception:
            self._send(generation, "unavailable", message="Local audio is unavailable. Check the PortAudio installation.", mode="idle")
            return
        canceled = self.canceled
        current = lambda: not canceled.is_set()
        expected_state = (command.get("service_epoch"), command.get("task_generation"),
                          command.get("pause_generation"))
        if capture:
            self.capture_worker = threading.Thread(
                target=self._listen,
                args=(generation, canceled, current, command.get("request_id"), asr_folder, recognizer_type),
                kwargs={"pause": action == "listen", "reply": text[:400] if echo else None,
                        "tts_folder": tts_folder, "echo_path": echo, "expected_state": expected_state},
                daemon=True)
            self.capture_worker.start()
        else:
            self.speech_worker = threading.Thread(
                target=self._speak,
                args=(generation, text[:400], current, tts_folder,
                      speech_config["audio"]["sample_rate"], command.get("request_id"), expected_state),
                daemon=True)
            self.speech_worker.start()

    def _capture(self, audio, current, opened, render, echo_path, silence, rate):
        if render is None:
            self.microphone.record(audio, current, opened, rate=rate)
            return

        echo = SpeexEcho(rate, echo_path)
        reference = EchoReference(rate)
        failed = threading.Event()
        render_current = lambda: current() and not silence.is_set()

        def play_reply():
            try:
                self.playback.play(render[0], render[1], render_current,
                                   native_rate=rate, echo_reference=reference)
            except AudioReleaseError as exc:
                self._device_failed(exc)
            except Exception:
                if current():
                    failed.set()

        worker = threading.Thread(target=play_reply, daemon=True)

        def open_capture():
            if current():
                opened()
                self.speech_worker = worker
                worker.start()

        try:
            self.microphone.record(audio, lambda: current() and not failed.is_set(),
                                   open_capture, rate=rate, echo=echo, reference=reference)
        finally:
            silence.set()
            try:
                self._flush_playback()
            finally:
                if worker.ident is not None:
                    worker.join(timeout=AUDIO_RELEASE_TIMEOUT)
                echo.close()
                if worker.is_alive():
                    raise AudioReleaseError("Audio output did not close. The audio process must close.")
        if failed.is_set():
            raise VoiceUnavailable("Local reply interruption unavailable. Select Talk.")

    def _listen(self, generation, canceled, current, expected_id, folder, recognizer_type, *,
                expected_state, pause=True, reply=None, tts_folder=None, echo_path=None):
        turn = VoiceTurn(self.tasks, self._flush_playback, current)
        silence = threading.Event()
        onset = None

        def detected():
            nonlocal onset
            # Cancel render before the hold request. Keep the capture consumer
            # free to handle input frames until the request completes.
            silence.set()
            if not current():
                return
            onset = turn.start_speech()
            message = ("Speech detected. Task pause requested." if turn.active
                       else "Speech detected.")
            self._send(generation, "speech_onset", message=message,
                       mode="capture", microphone_open=True)

        def capturing():
            return current() and not (onset is not None and onset.done() and onset.exception())

        audio = None
        recognizer = None
        with self.lock:
            if not current():
                return
            self.turn = turn
        event = None
        data = {}
        try:
            self._send(generation, "state", message="Prepare microphone. Wait for the prompt.", mode="capture")
            if not turn.begin(expected_id, pause=False, expected_state=expected_state):
                return
            if echo_path is not None:
                rate = duplex_rate(self.device, self.microphone.name, self.playback.name)
            else:
                rate = stream_rate(self.device, self.microphone.name, "input", SAMPLE_RATE)
            if pause and not turn.pause():
                return
            # Wait for any canceled native synthesis before another stream opens.
            deadline = time.monotonic() + AUDIO_RELEASE_TIMEOUT
            while self.speech_worker is not None and self.speech_worker.is_alive():
                if canceled.wait(0.05):
                    return
                if time.monotonic() >= deadline:
                    raise AudioReleaseError("Canceled speech did not close. The audio process must close.")
            if not current():
                return
            render = None
            if reply is not None and current():
                synthesizer = PiperSynthesizer(tts_folder)
                pcm = synthesizer.synthesize(reply, current)
                if current() and not pcm:
                    raise VoiceUnavailable("No local speech output.")
                render = (pcm, synthesizer.rate)
                del synthesizer
            if not current():
                return
            recognizer = recognizer_type(folder)
            if not current() or not self.playback.wait_quiet(canceled):
                return
            if not turn.check_current():
                return

            # A quiet draft must not cause a late pause or replace an
            # approval. During playback require the original interruption.
            require_strong = echo_path is not None or turn.has_preview or (turn.active and not turn.held)
            audio = Utterance(detected, require_strong=require_strong)

            def opened():
                message = ("Microphone on. Interrupt the reply, or select Mute."
                           if render else "Microphone on. Speak now, or select Mute.")
                if getattr(recognizer, "language", None):
                    message = f"[{recognizer.language}] {message}"
                self._send(generation, "state", message=message, mode="capture", microphone_open=True)

            self._capture(audio, capturing, opened, render, echo_path, silence, rate)
            if not current():
                return
            message = ("Microphone muted. Local recognition." if audio.complete
                       else "Microphone muted.")
            self._send(generation, "state", message=message, mode="capture")
            if onset is not None:
                onset.result()
            if not current():
                return
            if audio.complete:
                text = recognizer.recognize(audio.audio, current)
            elif audio.reason == CaptureEnd.NO_SPEECH:
                text = ""
            elif audio.reason == CaptureEnd.LIMIT:
                raise VoiceUnavailable("Speech reached the capture limit. Use a shorter request.")
            else:
                raise VoiceUnavailable("Audio input ended before the speech endpoint. Select Talk or Listen again.")
            if not isinstance(text, str):
                raise VoiceUnavailable("Unsupported local recognition result.")
            if len(text) > 1000:
                raise VoiceUnavailable("The recognition result exceeds the text limit. Select Talk again.")
            result = turn.finish(text, reply=reply)
            if result is not None:
                event = "result"
                data = dict(message=result.message, draft=result.draft,
                            transcript=text if result.intent != "obsolete" else "",
                            invalidate_preview=result.invalidate_preview, intent=result.intent,
                            request_id=turn.target["request_id"] if turn.target else None,
                            task_generation=turn.target["generation"] if turn.target else None,
                            observed_generation=turn.observed_generation,
                            service_epoch=turn.service_epoch,
                            pause_generation=turn.pause_generation)
        except AudioReleaseError as exc:
            self._device_failed(exc)
        except (VoiceUnavailable, VoiceControlError) as exc:
            event, data = "unavailable", {"message": str(exc)}
        except self.device.PortAudioError:
            event, data = "unavailable", {"message": "Audio unavailable. Check the selected device and OS permission. Select Talk if duplex fails."}
        except Exception:
            event, data = "unavailable", {"message": "Voice unavailable. Check the local pack, input device, and service."}
        finally:
            if recognizer is not None:
                recognizer.close()
            if audio is not None:
                audio.clear()
            try:
                turn.close()
            except Exception:
                event, data = "unavailable", {"message": "Task pause state is unknown. Check task status."}
            finally:
                with self.lock:
                    if self.turn is turn:
                        self.turn = None
        if event is not None:
            self._send(generation, event, mode="idle", **data)

    def _speak(self, generation, text, current, folder, preferred_rate, expected_id, expected_state):
        try:
            self._send(generation, "state", message="Microphone muted. Prepare local speech.", mode="speech")
            turn = VoiceTurn(self.tasks, self._flush_playback, current)
            if not turn.begin(expected_id, pause=False, expected_state=expected_state):
                return
            rate = stream_rate(self.device, self.playback.name, "output", preferred_rate)
            if not current():
                return
            synthesizer = PiperSynthesizer(folder)
            if not current():
                return
            pcm = synthesizer.synthesize(text, current)
            if turn.check_current():
                if not pcm:
                    raise VoiceUnavailable("No local speech output.")
                self._send(generation, "state", message="Microphone muted. Speech output active.", mode="speech")
                self.playback.play(pcm, synthesizer.rate, current, native_rate=rate)
            self._send(generation, "state", message="Microphone muted. Speech is silent.", mode="idle")
        except AudioReleaseError as exc:
            self._device_failed(exc)
        except (VoiceUnavailable, VoiceControlError) as exc:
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
    def emit(event):
        try:
            print(json.dumps(event, ensure_ascii=True), flush=True)
        finally:
            if event["event"] == "fatal":
                # The process exit releases native resources. Any task hold
                # stays paused until an explicit user control.
                os._exit(1)

    client = VoiceClient(LocalTaskClient(args.port), emit)
    try:
        while line := sys.stdin.buffer.readline(8193):
            if len(line) > 8192 or not line.endswith(b"\n"):
                break
            try:
                command = json.loads(line.decode("utf-8"))
                if isinstance(command, dict):
                    client.command(command)
            except AudioReleaseError as exc:
                client._device_failed(exc)
            except Exception:
                # Close this process if a driver or control call fails during mute.
                # Its exit releases the device even if the task pause is unresolved.
                break
    finally:
        # The owner can exit before a native driver returns from close.
        watchdog = threading.Timer(AUDIO_RELEASE_TIMEOUT, os._exit, args=(1,))
        watchdog.daemon = True
        watchdog.start()
        try:
            client.close()
        except AudioReleaseError as exc:
            client._device_failed(exc)
        except Exception:
            os._exit(1)
        finally:
            watchdog.cancel()


if __name__ == "__main__":
    main()
