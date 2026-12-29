"""Local control checks with real tasks. No audio devices or models are open."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection
import json
import os
import queue
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from uuid import uuid4

from emberos import snapshot
from emberos.agent import EmberAgent
from emberos.config import Config, ROOT_DIR
from emberos.request_control import AgentServer
from emberos.service import AgentAPIHandler
from emberos.voice import (CaptureEnd, LocalTaskClient, SAMPLE_RATE, Utterance,
                           VoiceControlError, VoiceTurn)
from emberos.voice_audio import (ECHO_TAIL_SECONDS, Playback, SpeexEcho, VoiceUnavailable,
                                 echo_library, read_speech_config, require_files)
from emberos.voice_client import VoiceClient, VoiceProcess


class VoiceBoundaryTests(unittest.TestCase):
    def test_wpf_runtime_path_has_valid_text(self):
        # Static verification only. This check does not launch WPF.
        source = (ROOT_DIR / "desktop" / "Chat.cs").read_text(encoding="utf-8")
        self.assertIn(r'@"env\python-embed\python.exe"', source)
        self.assertIn(r'@"env\venv\Scripts\python.exe"', source)
        self.assertFalse(any(ord(char) < 32 and char not in "\t\n\r" for char in source))

    def test_native_echo_filter_lifecycle(self):
        # This opens the actual installed CPU library. No audio is supplied.
        try:
            library = echo_library()
            echo = SpeexEcho(SAMPLE_RATE, library)
        except VoiceUnavailable as exc:
            self.skipTest(str(exc))
        self.addCleanup(echo.close)
        self.assertTrue(echo.state)
        with self.assertRaises(ValueError):
            echo.cancel(b"", b"")
        echo.close()
        echo.close()
        self.assertIsNone(echo.state)

    def test_missing_echo_library_reports_push_to_talk(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(VoiceUnavailable, "Select Talk"):
                SpeexEcho(SAMPLE_RATE, Path(directory) / "absent-library")

    def test_transcript_and_controls_are_present_in_wpf(self):
        # Static XAML check only; no WPF runtime is available here.
        from xml.etree import ElementTree
        root = ElementTree.parse(ROOT_DIR / "desktop" / "Chat.xaml").getroot()
        elements = {element.get("Name"): element for element in root.iter() if element.get("Name")}
        self.assertEqual(elements["VoiceTranscript"].get("IsReadOnly"), "True")
        self.assertEqual(elements["VoiceTranscript"].get("Visibility"), "Collapsed")
        for name in ("VoiceTalk", "VoiceListen", "VoiceRead", "VoiceDuplex", "StopTask"):
            self.assertIn(name, elements)

    def test_clear_and_invalid_pcm(self):
        # No recording is available. Check input validation and buffer disposal.
        utterance = Utterance(threading.Event().set)
        with self.assertRaises(ValueError):
            utterance.feed(b"")
        self.assertEqual(utterance.reason, CaptureEnd.STREAM_END)
        self.assertFalse(utterance.complete)
        utterance.clear()
        self.assertTrue(utterance.done)
        self.assertEqual(utterance.reason, CaptureEnd.CANCELED)
        self.assertFalse(utterance.complete)
        self.assertFalse(utterance.audio)
        self.assertFalse(utterance.prefix)

    def test_early_stream_end_cannot_complete_or_restart_a_turn(self):
        onset = threading.Event()
        utterance = Utterance(onset.set)
        utterance.end_input()
        self.assertTrue(utterance.done)
        self.assertEqual(utterance.reason, CaptureEnd.STREAM_END)
        self.assertFalse(utterance.complete)
        self.assertFalse(utterance.audio)
        self.assertFalse(onset.is_set())
        with self.assertRaises(ValueError):
            utterance.feed(b"")
        utterance.clear()
        utterance.end_input()
        self.assertEqual(utterance.reason, CaptureEnd.CANCELED)

    def test_voice_pack_rejects_directory_and_wrong_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = ROOT_DIR / "config" / "default.json"
            copied = folder / source.name
            shutil.copy2(source, copied)
            require_files(folder, (copied.name,))
            with self.assertRaisesRegex(VoiceUnavailable, "Invalid local speech configuration"):
                read_speech_config(copied)
            with self.assertRaisesRegex(VoiceUnavailable, "pack is incomplete"):
                require_files(folder.parent, (folder.name,))

    def test_voice_pack_rejects_linked_project_file(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            copied = folder / "default.json"
            shutil.copy2(ROOT_DIR / "config" / copied.name, copied)
            (folder / "linked.json").hardlink_to(copied)
            with self.assertRaisesRegex(VoiceUnavailable, "without links"):
                require_files(folder, (copied.name,))

    def test_voice_pack_rejects_empty_file(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = ROOT_DIR / "config" / "default.json"
            copied = folder / source.name
            shutil.copy2(source, copied)
            with copied.open("rb+") as stream:
                stream.truncate(0)
            with self.assertRaisesRegex(VoiceUnavailable, "pack is incomplete"):
                require_files(folder, (copied.name,))

    def test_quiet_guard_waits_for_deadline_and_accepts_mute(self):
        # Test the real software timer without a device or PCM.
        playback = Playback(None)
        canceled = threading.Event()
        playback.quiet_after = time.monotonic() + ECHO_TAIL_SECONDS
        self.assertTrue(playback.wait_quiet(canceled))
        self.assertGreaterEqual(time.monotonic(), playback.quiet_after)
        playback.quiet_after = time.monotonic() + ECHO_TAIL_SECONDS
        canceled.set()
        self.assertFalse(playback.wait_quiet(canceled))


class VoiceServiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        old_runtime = os.environ.get("EMBEROS_RUNTIME_DIR")
        os.environ["EMBEROS_RUNTIME_DIR"] = str(self.root / "runtime")
        def restore_runtime():
            if old_runtime is None:
                os.environ.pop("EMBEROS_RUNTIME_DIR", None)
            else:
                os.environ["EMBEROS_RUNTIME_DIR"] = old_runtime
        self.addCleanup(restore_runtime)
        self.folder = self.root / "project"
        self.folder.mkdir()
        for source in (ROOT_DIR / "README.md", ROOT_DIR / "emberos" / "config.py"):
            shutil.copy2(source, self.folder)
        self.originals = {path.name: path.read_bytes() for path in self.folder.iterdir()}

        # Use the real journal in the temporary directory.
        previous_backup = snapshot.BACKUP_DIR
        snapshot.BACKUP_DIR = self.root / "backups"
        self.addCleanup(setattr, snapshot, "BACKUP_DIR", previous_backup)
        self.config = Config(memory_db_path=str(self.root / "memory.db"),
                             model_path=str(self.root / "absent-model"),
                             model_pack_dir=str(self.root / "packs"),
                             voice_asr_path=str(self.root / "absent-asr"),
                             voice_tts_path=str(self.root / "absent-tts"))
        # Do not load any embedding pack from the user's environment.
        embedding = os.environ.pop("EMBEROS_EMBEDDING_PATH", None)
        try:
            self.agent = EmberAgent(self.config)
        finally:
            if embedding is not None:
                os.environ["EMBEROS_EMBEDDING_PATH"] = embedding
        self.addCleanup(self.agent.stop)
        # Do not start the model or the desktop context monitor.
        self.server = AgentServer(("127.0.0.1", 0), AgentAPIHandler, self.agent)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.stop_for_shutdown)
        self.tasks = LocalTaskClient(self.server.server_port)
        self.events = []
        self.voice = VoiceClient(self.tasks, self.events.append, config=self.config)
        self.addCleanup(self.voice.close)

    def post(self, path, **fields):
        client = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            client.request("POST", path, json.dumps(fields), {"Content-Type": "application/json", "Authorization": "Bearer " + self.server.access.token})
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def preview(self, folder=None):
        source = self.folder if folder is None else folder
        code, preview = self.post("/operations", steps=[
            {"id": "organize", "depends_on": [], "tool": "organize_folder",
             "params": {"folder": str(source), "preview_only": False}}])
        self.assertEqual(code, 200)
        self.assertTrue(preview["pending_confirmation"])
        return preview

    def decide(self, preview, decision="approve", **fields):
        return self.post("/approval", decision=decision, approval_id=preview["approval_id"],
                         preview_request_id=preview["request_id"], preview_generation=preview["generation"],
                         **fields)

    def test_transcript_passes_unchanged_to_language_boundary(self):
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        turn = self.new_turn()
        self.assertTrue(turn.begin())
        turn.on_speech()
        result = turn.finish(text)
        self.assertEqual(result.draft, text)
        turn.close()
        code, data = self.post("/query", input=result.draft, voice=True,
                               expected_generation=turn.observed_generation, service_epoch=turn.service_epoch)
        self.assertEqual(code, 200)
        self.assertIn("unavailable", data["response"])
        self.assertFalse(data["pending_confirmation"])
        self.assert_originals()
        with sqlite3.connect(self.config.memory_db_path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0], 0)
        records = self.agent.conv_store.get_recent(self.agent.session_id)
        self.assertTrue(any(row["content"] == text for row in records))
        self.assertEqual(self.agent.conv_store.get_session_count(self.agent.session_id), len(records))
        self.assertIn(self.agent.session_id, self.agent.conv_store.get_all_sessions())
        messages = self.agent.ctx_manager.get_messages_for_llm(
            self.agent.session_id, "Interpret the request.", text, 512)
        context = json.loads(messages[-1]["content"])
        self.assertTrue(context["history_complete"])
        self.assertTrue(any(record.get("data") == text for record in context["history"]))

    def new_turn(self):
        token = self.voice.canceled
        turn = VoiceTurn(self.tasks, self.voice._flush_playback, lambda: not token.is_set())
        self.voice.turn = turn
        self.addCleanup(turn.close)
        return turn

    def assert_originals(self):
        self.assertEqual({path.name: path.read_bytes() for path in self.folder.iterdir()
                          if path.is_file()}, self.originals)

    def assert_moved(self):
        self.assertFalse(any((self.folder / name).exists() for name in self.originals))
        self.assertEqual({path.name: path.read_bytes() for path in self.folder.rglob("*")
                          if path.is_file()}, self.originals)

    @contextmanager
    def paused_move(self, *, pause=True):
        preview = self.preview()
        ident = uuid4().hex
        task = None
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                # Hold the actual agent lock until the service accepts the query.
                # The voice pause can then reach the checkpoint before any file effect.
                with self.agent._lock:
                    answer = pool.submit(self.decide, preview, request_id=ident)
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        observed = self.tasks.status()
                        if observed["request_id"] == ident:
                            task = observed
                            break
                        time.sleep(0.005)
                    self.assertIsNotNone(task)
                    turn = self.new_turn()
                    self.assertTrue(turn.begin(ident, pause=pause))
                    job = self.agent.job_token
                    if not pause:
                        self.assertEqual(self.tasks.status()["task_state"], "running")
                        self.assert_originals()
                        # Invoke the real control boundary directly. No audio is supplied.
                        notifications = []
                        turn.on_speech(lambda: notifications.append(self.tasks.status()["task_state"]))
                        self.assertEqual(notifications, ["pausing"])
                    self.assertEqual(self.tasks.status()["task_state"], "pausing")
                with job.condition:
                    self.assertTrue(job.condition.wait_for(lambda: job.state == "paused", timeout=5))
                self.assert_originals()
                yield turn, task, answer
            finally:
                if task is None:
                    self.server.stop_for_shutdown()
                else:
                    self.tasks.control("interrupt", task, None)

    def test_stop_at_real_checkpoint_and_restore_project_files(self):
        with self.paused_move() as (turn, task, answer):
            start = time.monotonic_ns()
            self.assertTrue(self.tasks.control("interrupt", task, None))
            elapsed = (time.monotonic_ns() - start) / 1_000_000
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")
            self.assertFalse(self.tasks.control("resume", task, None))
        # This is a manual control over loopback. No audio latency is measured.
        print(f"\nManual Stop acknowledgement: {elapsed:.2f} ms")
        self.assert_originals()
        preview = self.preview()
        self.assertEqual(self.decide(preview)[0], 200)
        self.assert_moved()
        code, undo = self.post("/control", action="rollback")
        self.assertEqual(code, 200)
        self.assertTrue(undo["pending_confirmation"])
        self.assertEqual(self.decide(undo)[0], 200)
        self.assert_originals()
        self.assertEqual({path for path in self.folder.rglob("*") if path.is_file()},
                         {self.folder / name for name in self.originals})

    def test_speech_onset_pauses_real_job_before_recognition(self):
        with self.paused_move(pause=False) as (turn, task, answer):
            self.assertTrue(turn.held)
            self.assertEqual(self.tasks.status()["task_state"], "paused")
            self.assertEqual(turn.finish("stop").draft, "stop")
            self.assertFalse(answer.done())
            self.assertTrue(self.tasks.control("interrupt", task, None))
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")
            self.assertFalse(self.tasks.control("resume", task, None))
        self.assert_originals()

    def test_active_voice_transcript_reaches_model_free_dialogue(self):
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        with self.paused_move(pause=False) as (turn, task, answer):
            result = turn.finish(text)
            self.assertEqual(result.draft, text)
            turn.close()
            fields = {"input": result.draft, "voice": True, "request_id": task["request_id"],
                      "generation": task["generation"], "pause_generation": turn.pause_generation,
                      "dialogue_id": uuid4().hex, "service_epoch": turn.service_epoch}
            start = time.monotonic_ns()
            code, data = self.post("/dialogue", **fields)
            elapsed = (time.monotonic_ns() - start) / 1_000_000
            self.assertEqual(code, 200)
            self.assertIn("unavailable", data["response"])
            print(f"\nModel-free paused dialogue acknowledgement: {elapsed:.2f} ms")
            self.assertEqual(data["task_state"], "paused")
            self.assertFalse(data["pending_confirmation"])
            self.assertNotIn("revision_id", data)
            self.assertEqual(self.post("/dialogue", **fields)[0], 409)
            self.assertEqual(self.post("/dialogue", **{**fields, "dialogue_id": uuid4().hex})[0], 409)
            self.assertFalse(answer.done())
            self.assert_originals()
            self.assertEqual(self.agent.bitnet.get_server_status(), "stopped")
            with sqlite3.connect(self.config.memory_db_path) as connection:
                rows = connection.execute("SELECT content, tool_calls, context_snapshot FROM conversations").fetchall()
                self.assertFalse(any(text in value for row in rows for value in row if isinstance(value, str)))
            self.assertTrue(any(row["content"] == text for row in self.agent.conv_store.get_recent(self.agent.session_id)))
            self.assertTrue(self.tasks.control("interrupt", task, None))
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")

    def test_busy_model_and_stale_pause_do_not_release_effects(self):
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        with self.paused_move() as (turn, task, answer):
            turn.close()
            fields = {"input": text, "request_id": task["request_id"], "generation": task["generation"],
                      "pause_generation": turn.pause_generation, "dialogue_id": uuid4().hex}
            self.assertEqual(self.post("/dialogue", **{**fields, "request_id": uuid4().hex})[0], 409)
            with self.agent.bitnet._lock:
                code, data = self.post("/dialogue", **fields)
            self.assertEqual(code, 200)
            self.assertIn("busy", data["response"])
            self.assertFalse(answer.done())
            self.assert_originals()
            self.assertEqual(self.tasks.status()["task_state"], "paused")
            self.assertTrue(self.tasks.control("interrupt", task, None))
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")

    def test_revision_requires_stopped_task_and_new_exact_approval(self):
        source = self.folder / "README.md"
        target = self.root / source.name
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        steps = [{"id": "copy", "depends_on": [], "tool": "copy_file",
                  "params": {"src": str(source), "dst": str(target)}}]
        # Prepare the typed draft with real registry and target state.
        # This checks the revision boundary independently of inference.
        draft = self.agent._run(lambda: self.agent._prepare_revision(steps, text))
        self.assertFalse(target.exists())
        with self.paused_move() as (turn, task, answer):
            turn.close()
            dialog_id = uuid4().hex
            ticket = self.server.start_dialogue(task["request_id"], task["generation"],
                                                turn.pause_generation, dialog_id)
            self.assertIsNotNone(ticket)
            try:
                response = self.server.settle_dialogue(ticket, draft)
                self.assertEqual(response["revision_id"], dialog_id)
            finally:
                self.server.finish_dialogue(ticket)
            fields = {"revision_id": dialog_id, "task_request_id": task["request_id"],
                      "task_generation": task["generation"]}
            self.assertEqual(self.post("/revision", **fields)[0], 409)
            self.assertFalse(self.tasks.control("resume", task, None))
            self.assert_originals()
            self.assertFalse(target.exists())
            self.assertTrue(self.tasks.control("interrupt", task, None))
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")
        self.assertEqual(self.post("/revision", **{**fields, "task_generation": task["generation"] + 1})[0], 409)
        code, preview = self.post("/revision", **fields)
        self.assertEqual(code, 200)
        self.assertTrue(preview["pending_confirmation"])
        self.assertFalse(target.exists())
        self.assertEqual(self.post("/revision", **fields)[0], 409)
        self.assertEqual(self.decide(preview)[0], 200)
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertEqual(self.decide(preview)[0], 409)
        self.assert_originals()

    def test_desktop_dialogue_reply_expires_after_a_second_pause(self):
        from emberos.desktop_control import dialogue_matches
        text = (ROOT_DIR / "desktop" / "Chat.xaml").read_text(encoding="utf-8")
        with self.paused_move(pause=False) as (turn, task, answer):
            turn.close()
            dialogue = uuid4().hex
            pause = self.tasks.status()["pause_generation"]
            code, reply = self.post("/dialogue",input=text,dialogue_id=dialogue,
                                    request_id=task["request_id"],generation=task["generation"],
                                    pause_generation=pause)
            self.assertEqual(code,200)
            current = self.tasks.status()
            self.assertTrue(dialogue_matches(reply,current,task["request_id"],task["generation"],pause,dialogue))
            self.assertTrue(self.tasks.control("pause",current,None,pause_generation=current["pause_generation"]))
            later = self.tasks.status()
            self.assertFalse(dialogue_matches(reply,later,task["request_id"],task["generation"],pause,dialogue))
            self.assertFalse(self.tasks.control("resume",later,None,pause_generation=current["pause_generation"]))
            self.assertEqual(later["task_state"],"paused")
            self.assertTrue(self.tasks.control("interrupt",later,None))
            self.assertEqual(answer.result(timeout=5)[1]["task_state"],"stopped")
        self.assert_originals()

    def test_late_dialogue_result_cannot_replace_resumed_task(self):
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        with self.paused_move() as (turn, task, answer):
            turn.close()
            ticket = self.server.start_dialogue(task["request_id"], task["generation"],
                                                turn.pause_generation, uuid4().hex)
            self.assertIsNotNone(ticket)
            try:
                result = self.agent.interpret_dialogue(ticket[0], text,
                                                      lambda: self.server.dialogue_obsolete(ticket))
                self.assertIn("unavailable", result["response"])
                self.assertFalse(self.tasks.control("resume", task, None))
                # A new manual pause invalidates the reply. Resume can proceed
                # only after the dialogue has released the model boundary.
                self.assertTrue(self.tasks.control("pause", task, None))
                self.assertTrue(self.server.dialogue_obsolete(ticket))
                self.server.finish_dialogue(ticket)
                current = self.tasks.status()
                self.assertTrue(self.tasks.control("resume", current, None,
                                                   pause_generation=current["pause_generation"]))
                self.assertIsNone(self.server.settle_dialogue(ticket, result))
                self.assertEqual(answer.result(timeout=5)[1]["task_state"], "completed")
            finally:
                self.server.finish_dialogue(ticket)
        self.assert_moved()

    def test_revision_rechecks_destination_after_stop(self):
        source = self.folder / "README.md"
        target = self.root / source.name
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        steps = [{"id": "copy", "depends_on": [], "tool": "copy_file",
                  "params": {"src": str(source), "dst": str(target)}}]
        draft = self.agent._run(lambda: self.agent._prepare_revision(steps, text))
        with self.paused_move() as (turn, task, answer):
            turn.close()
            dialog_id = uuid4().hex
            ticket = self.server.start_dialogue(task["request_id"], task["generation"],
                                                turn.pause_generation, dialog_id)
            self.assertIsNotNone(ticket)
            try:
                self.assertEqual(self.server.settle_dialogue(ticket, draft)["revision_id"], dialog_id)
            finally:
                self.server.finish_dialogue(ticket)
            self.assertTrue(self.tasks.control("interrupt", task, None))
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")
        shutil.copy2(ROOT_DIR / "config" / "default.json", target)
        original = target.read_bytes()
        code, data = self.post("/revision", revision_id=dialog_id, task_request_id=task["request_id"],
                               task_generation=task["generation"])
        self.assertEqual(code, 200)
        self.assertIn("changed", data["response"])
        self.assertFalse(data["pending_confirmation"])
        self.assertEqual(target.read_bytes(), original)
        self.assert_originals()

    def test_mute_before_onset_does_not_pause_running_job(self):
        preview = self.preview()
        ident = uuid4().hex
        task = None
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                with self.agent._lock:
                    answer = pool.submit(self.decide, preview, request_id=ident)
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        observed = self.tasks.status()
                        if observed["request_id"] == ident:
                            task = observed
                            break
                        time.sleep(0.005)
                    self.assertIsNotNone(task)
                    turn = self.new_turn()
                    self.assertTrue(turn.begin(ident, pause=False))
                    self.voice.command({"action": "mute", "generation": 1})
                    turn.on_speech()
                    self.assertIsNone(turn.finish("stop"))
                    self.assertEqual(self.tasks.status()["task_state"], "running")
                    self.assert_originals()
                self.assertEqual(answer.result(timeout=5)[1]["task_state"], "completed")
            finally:
                if task is None:
                    self.server.stop_for_shutdown()
                else:
                    self.tasks.control("interrupt", task, None)
        self.assert_moved()

    def test_silence_keeps_voice_pause(self):
        with self.paused_move() as (turn, task, answer):
            self.assertEqual(turn.finish("").intent, "empty")
            turn.close()
            self.assertFalse(answer.done())
            self.assertEqual(self.tasks.status()["task_state"], "paused")
            self.assertTrue(self.tasks.control("interrupt", task, None))
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")
        self.assert_originals()

    def test_only_manual_resume_can_continue_real_job(self):
        with self.paused_move(pause=False) as (turn, task, answer):
            self.assertEqual(turn.finish("continue").draft, "continue")
            turn.close()
            self.assertEqual(self.tasks.status()["task_state"], "paused")
            self.assertFalse(answer.done())
            self.assertTrue(self.tasks.control("resume", task, None))
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "completed")
        self.assert_moved()

    def test_reply_text_cannot_resume_held_job(self):
        # Use the actual documented reply text. This is a control policy
        # check, and does not provide acoustic echo evidence.
        reply = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
        with self.paused_move(pause=False) as (turn, task, answer):
            result = turn.finish("resume", reply=reply)
            self.assertEqual(result.draft, "resume")
            self.assertIn("paused", result.message)
            turn.close()
            self.assertEqual(self.tasks.status()["task_state"], "paused")
            self.assertFalse(answer.done())
            self.assert_originals()

    def test_manual_pause_survives_silence_and_old_voice_id(self):
        with self.paused_move() as (turn, task, answer):
            self.assertTrue(self.tasks.control("pause", task, None))
            self.assertFalse(self.tasks.control("resume", task, turn.voice_id))
            second = self.new_turn()
            self.assertTrue(second.begin(task["request_id"]))
            self.assertEqual(second.finish("silence").draft, "silence")
            self.assertEqual(self.tasks.status()["task_state"], "paused")
            self.assertFalse(self.tasks.control("voice_pause", task, turn.voice_id))
            self.assertFalse(answer.done())
            self.assert_originals()
            self.assertTrue(self.tasks.control("interrupt", task, None))
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")

    def test_mute_retires_turn_before_delayed_text_control(self):
        with self.paused_move() as (turn, task, answer):
            self.voice.command({"action": "mute", "generation": 1})
            self.assertEqual(self.events[-1]["mode"], "idle")
            self.assertFalse(turn.check_current())
            self.assertIsNone(turn.finish("continue"))
            self.assertFalse(self.tasks.control("resume", task, turn.voice_id))
            self.assertFalse(self.tasks.control("voice_pause", task, turn.voice_id))
            self.assertEqual(self.tasks.status()["task_state"], "paused")
            self.assert_originals()
            self.assertFalse(answer.done())
            self.assertTrue(self.tasks.control("interrupt", task, None))
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")

    def test_onset_hold_does_not_block_capture_consumer(self):
        with self.paused_move() as (turn, task, answer):
            turn.close()
            next_turn = self.new_turn()
            self.assertTrue(next_turn.begin(task["request_id"], pause=False))
            # The real service cannot accept the hold until this lock is free.
            # The capture consumer must remain free during that interval.
            with self.server._state:
                onset = next_turn.start_speech()
                self.assertFalse(onset.done())
            onset.result(timeout=5)
            self.assertTrue(next_turn.held)
            status = self.tasks.status()
            self.assertEqual(status["voice_id"], next_turn.voice_id)
            self.assertEqual(status["task_state"], "paused")
            next_turn.close()
            self.assertFalse(answer.done())
            self.assert_originals()

    def test_manual_pause_rejects_delayed_voice_onset(self):
        with self.paused_move() as (turn, task, answer):
            turn.close()
            next_turn = self.new_turn()
            self.assertTrue(next_turn.begin(task["request_id"], pause=False))
            self.assertTrue(next_turn.check_current())
            self.assertTrue(self.tasks.control("pause", task, None))
            manual = self.tasks.status()
            with self.assertRaisesRegex(VoiceControlError, "Task state changed"):
                next_turn.check_current()
            with self.assertRaisesRegex(VoiceControlError, "cannot pause"):
                next_turn.start_speech().result(timeout=5)
            next_turn.close()
            self.assertEqual(self.tasks.status()["pause_generation"], manual["pause_generation"])
            self.assertIsNone(self.tasks.status()["voice_id"])
            self.assertFalse(answer.done())
            self.assert_originals()

    def test_manual_resume_rejects_delayed_voice_onset(self):
        preview = self.preview()
        ident = uuid4().hex
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                with self.agent._lock:
                    answer = pool.submit(self.decide, preview, request_id=ident)
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        task = self.tasks.status()
                        if task["request_id"] == ident:
                            break
                        time.sleep(0.005)
                    self.assertEqual(task["request_id"], ident)
                    self.assertTrue(self.tasks.control("pause", task, None))
                    turn = self.new_turn()
                    self.assertTrue(turn.begin(ident, pause=False))
                    self.assertTrue(self.tasks.control("resume", task, None))
                    with self.assertRaisesRegex(VoiceControlError, "cannot pause"):
                        turn.start_speech().result(timeout=5)
                    self.assertEqual(self.tasks.status()["task_state"], "running")
                    self.assertIsNone(self.tasks.status()["voice_id"])
                    self.assert_originals()
                self.assertEqual(answer.result(timeout=5)[1]["task_state"], "completed")
            finally:
                self.server.stop_for_shutdown()
        self.assert_moved()

    def test_stop_rejects_delayed_onset_and_text(self):
        with self.paused_move() as (turn, task, answer):
            turn.close()
            next_turn = self.new_turn()
            self.assertTrue(next_turn.begin(task["request_id"], pause=False))
            self.assertTrue(next_turn.check_current())
            self.assertTrue(self.tasks.control("interrupt", task, None))
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")
            with self.assertRaisesRegex(VoiceControlError, "Task state changed"):
                next_turn.check_current()
            with self.assertRaisesRegex(VoiceControlError, "cannot pause"):
                next_turn.start_speech().result(timeout=5)
            text = (self.folder / "README.md").read_text(encoding="utf-8")
            result = next_turn.finish(text)
            self.assertEqual(result.intent, "obsolete")
            self.assertFalse(result.draft)
            next_turn.close()
            self.assert_originals()

    def test_empty_or_decision_text_cannot_resume_or_approve(self):
        with self.paused_move() as (turn, task, answer):
            self.assertEqual(turn.finish("").intent, "empty")
            self.assertEqual(turn.finish("yes").draft, "yes")
            turn.close()
            self.assertEqual(self.tasks.status()["task_state"], "paused")
            self.assertFalse(answer.done())
            self.assert_originals()

    def test_delayed_voice_activation_rejects_new_service_or_task(self):
        def observed():
            task = self.tasks.status()
            return task["service_epoch"], task["generation"], task["pause_generation"]

        before = observed()
        self.restart_listener()
        after = observed()
        self.assertNotEqual(before[0], after[0])
        with self.assertRaises(VoiceControlError):
            self.new_turn().begin(expected_state=before)
        preview = self.preview()
        with self.assertRaises(VoiceControlError):
            self.new_turn().begin(expected_state=after)
        self.assertEqual(self.server.approval_id, preview["approval_id"])
        self.assert_originals()

    def test_voice_target_and_generation_must_match(self):
        with self.paused_move() as (turn, task, answer):
            different = self.new_turn()
            with self.assertRaises(VoiceControlError):
                different.begin(uuid4().hex)
            old = dict(task, generation=task["generation"] - 1)
            self.assertFalse(self.tasks.control("interrupt", old, None))
            self.assertEqual(self.tasks.status()["task_state"], "paused")
            self.assertFalse(answer.done())

    def test_correction_cancels_only_observed_preview(self):
        old = self.preview()
        turn = self.new_turn()
        self.assertTrue(turn.begin(old["request_id"]))
        turn.on_speech()
        self.assertTrue(turn.finish("correct").invalidate_preview)
        self.assertEqual(self.decide(old)[0], 409)
        revised = self.preview()
        self.assertFalse(turn.finish("exclude PDFs").invalidate_preview)
        self.assertEqual(self.server.approval_id, revised["approval_id"])
        self.assert_originals()

    def test_correction_requires_new_target_preview_and_approval(self):
        old = self.preview()
        turn = self.new_turn()
        self.assertTrue(turn.begin(old["request_id"], pause=False))
        turn.on_speech()
        result = turn.finish("change that")
        self.assertTrue(result.invalidate_preview)
        self.assertEqual(result.draft, "change that")
        turn.close()

        target = self.root / "revised"
        target.mkdir()
        source = ROOT_DIR / "desktop" / "Chat.xaml"
        copied = target / source.name
        shutil.copy2(source, copied)
        revised = self.preview(target)
        self.assertIn(str(copied), revised["response"])
        self.assertNotEqual(old["approval_id"], revised["approval_id"])
        self.assertEqual(self.decide(old)[0], 409)
        self.assertTrue(copied.is_file())
        self.assertEqual(self.decide(revised)[0], 200)
        self.assertFalse(copied.exists())
        self.assertEqual([path.read_bytes() for path in target.rglob("*") if path.is_file()],
                         [source.read_bytes()])
        self.assert_originals()

    def test_no_speech_onset_preserves_preview(self):
        preview = self.preview()
        turn = self.new_turn()
        self.assertTrue(turn.begin(preview["request_id"], pause=False))
        self.assertEqual(turn.finish("").intent, "empty")
        turn.close()
        self.assertEqual(self.server.approval_id, preview["approval_id"])
        self.assert_originals()

    def test_fast_onset_discards_preview_without_a_draft(self):
        preview = self.preview()
        turn = self.new_turn()
        self.assertTrue(turn.begin(preview["request_id"], pause=False))
        turn.start_speech().result(timeout=5)
        turn.close()
        self.assertTrue(turn.preview_invalidated)
        self.assertEqual(self.decide(preview)[0], 409)
        self.assert_originals()

    def test_onset_rejects_replaced_preview(self):
        old = self.preview()
        turn = self.new_turn()
        self.assertTrue(turn.begin(old["request_id"], pause=False))
        revised = self.preview()
        with self.assertRaisesRegex(VoiceControlError, "Task state changed"):
            turn.on_speech()
        turn.close()
        self.assertIsNone(turn.finish("stop"))
        self.assertEqual(self.server.approval_id, revised["approval_id"])
        self.assert_originals()

    def test_mute_rejects_late_speech_onset(self):
        preview = self.preview()
        turn = self.new_turn()
        self.assertTrue(turn.begin(preview["request_id"], pause=False))
        self.voice.command({"action": "mute", "generation": 1})
        turn.start_speech().result(timeout=5)
        turn.on_speech()
        self.assertIsNone(turn.finish("correct"))
        self.assertFalse(self.events[-1]["microphone_open"])
        self.assertEqual(self.server.approval_id, preview["approval_id"])
        self.assert_originals()

    def restart_listener(self):
        port = self.server.server_port
        self.server.shutdown()
        self.server.server_close()
        self.server = AgentServer(("127.0.0.1", port), AgentAPIHandler, self.agent)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.stop_for_shutdown)

    def test_service_restart_rejects_old_idle_voice_turn(self):
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        turn = self.new_turn()
        self.assertTrue(turn.begin())
        turn.on_speech()
        self.restart_listener()

        self.assertEqual(self.tasks.status()["generation"], turn.observed_generation)
        with self.assertRaisesRegex(VoiceControlError, "The service changed"):
            turn.check_current()
        with self.assertRaisesRegex(VoiceControlError, "The service changed"):
            turn.finish(text)
        self.assertFalse(self.tasks.status()["busy"])
        self.voice.command({"action": "mute", "generation": 1})
        self.assertIsNone(turn.finish(text))
        next_turn = self.new_turn()
        self.assertTrue(next_turn.begin())
        next_turn.on_speech()
        self.assertEqual(next_turn.finish(text).draft, text)
        self.assertIsNone(self.voice.device)
        self.assert_originals()

    def test_service_restart_rejects_old_held_voice_cleanup(self):
        with self.paused_move() as (turn, task, answer):
            self.assertTrue(self.tasks.control("interrupt", task, None))
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")
        self.restart_listener()
        preview = self.preview()
        # Reuse the old IDs deliberately. The new listener must never receive
        # the old turn's cleanup, even if every task field matches.
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                with self.agent._lock:
                    answer = pool.submit(self.decide, preview, request_id=task["request_id"])
                    deadline = time.monotonic() + 2
                    while self.tasks.status()["request_id"] != task["request_id"] and time.monotonic() < deadline:
                        threading.Event().wait(0.01)
                    current = self.tasks.status()
                    self.assertEqual(current["request_id"], task["request_id"])
                    self.assertEqual(current["generation"], task["generation"])
                    self.assertTrue(self.tasks.control("voice_pause", current, turn.voice_id))
                    held = self.tasks.status()
                    self.assertEqual(held["voice_id"], turn.voice_id)
                    self.assertFalse(self.tasks.control("interrupt", task, None))
                    code, _ = self.post("/dialogue", voice=True,
                                        input=(ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8"),
                                        request_id=task["request_id"], generation=task["generation"],
                                        pause_generation=held["pause_generation"], dialogue_id=uuid4().hex,
                                        service_epoch=turn.service_epoch)
                    self.assertEqual(code, 409)
                    self.assertFalse(self.tasks.status()["dialogue_busy"])
                    with self.assertRaisesRegex(VoiceControlError, "The service changed"):
                        turn.finish((ROOT_DIR / "README.md").read_text(encoding="utf-8"))
                    turn.close()
                    self.assertEqual(self.tasks.status()["voice_id"], turn.voice_id)
                    self.assertTrue(self.tasks.control("interrupt", current, None))
                self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")
            finally:
                self.server.stop_for_shutdown()
        self.assert_originals()

    def test_finished_idle_draft_cannot_cross_service_restart(self):
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        turn = self.new_turn()
        self.assertTrue(turn.begin())
        turn.on_speech()
        draft = turn.finish(text).draft
        turn.close()
        self.restart_listener()
        self.assertEqual(self.tasks.status()["generation"], turn.observed_generation)
        code, _ = self.post("/query", input=draft, voice=True,
                            expected_generation=turn.observed_generation, service_epoch=turn.service_epoch)
        self.assertEqual(code, 409)
        self.assertEqual(self.post("/query", input=draft, voice=True,
                                   expected_generation=turn.observed_generation)[0], 400)
        self.assertEqual(self.tasks.status()["generation"], turn.observed_generation)
        self.assertFalse(self.tasks.status()["busy"])
        next_turn = self.new_turn()
        self.assertTrue(next_turn.begin())
        next_turn.on_speech()
        fresh = next_turn.finish(text)
        next_turn.close()
        code, result = self.post("/query", input=fresh.draft, voice=True,
                                 expected_generation=next_turn.observed_generation,
                                 service_epoch=next_turn.service_epoch)
        self.assertEqual(code, 200)
        self.assertIn("unavailable", result["response"])
        self.assertFalse(result["pending_confirmation"])
        self.assert_originals()

    def test_missing_packs_do_not_open_audio_or_change_task(self):
        preview = self.preview()
        self.voice.command({"action": "listen", "generation": 1})
        self.voice.command({"action": "speak", "generation": 2, "text": "Read reply"})
        self.voice.command({"action": "listen_onset", "generation": 3})
        self.voice.command({"action": "read_listen", "generation": 4, "text": "Read reply"})
        self.assertIsNone(self.voice.device)
        self.assertEqual([event["mode"] for event in self.events], ["idle"] * 4)
        self.assertTrue(all(not event["microphone_open"] for event in self.events))
        self.assertTrue(all("pack is incomplete" in event["message"] for event in self.events))
        self.assertEqual(self.server.approval_id, preview["approval_id"])
        self.assert_originals()

    def copy_voice_program(self):
        package = self.root / "emberos"
        package.mkdir()
        for name in ("__init__.py", "config.py", "model_catalog.py", "policy.py", "voice.py", "voice_audio.py",
                     "voice_client.py", "platform_runtime.py", "cli.py", "local_access.py"):
            shutil.copy2(ROOT_DIR / "emberos" / name, package)

    def test_real_audio_process_protocol_with_absent_packs(self):
        # Run the actual entry point in a copy with no model packs.
        self.copy_voice_program()
        commands = [
            {"action": "listen", "generation": 1},
            {"action": "mute", "generation": 2},
            {"action": "listen", "generation": 1},
            {"action": "speak", "generation": 3, "text": "Read reply"},
            {"action": "listen_onset", "generation": 4},
            {"action": "read_listen", "generation": 5, "text": "Read reply"},
        ]
        start = time.monotonic_ns()
        process = subprocess.run(
            [sys.executable, "-B", "-u", "-m", "emberos.voice_client",
             "--port", str(self.server.server_port)],
            cwd=self.root, input="".join(json.dumps(command) + "\n" for command in commands),
            text=True, capture_output=True, timeout=10, check=True)
        elapsed = (time.monotonic_ns() - start) / 1_000_000
        events = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual([event["generation"] for event in events], [1, 2, 3, 4, 5])
        self.assertTrue(all(event["mode"] == "idle" for event in events))
        self.assertIn("pack is incomplete", events[0]["message"])
        self.assertIn("Microphone muted", events[1]["message"])
        self.assertTrue(all("pack is incomplete" in event["message"] for event in events[2:]))
        self.assertTrue(all(not event["microphone_open"] for event in events))
        self.assertEqual(process.stderr, "")
        self.assertFalse(self.tasks.status()["busy"])
        print(f"\nModel-free voice process and six commands: {elapsed:.2f} ms")

    def test_portable_launcher_closes_the_owned_audio_process(self):
        self.copy_voice_program()
        events = queue.Queue()
        process = VoiceProcess(self.server.server_port, lambda owner, event: events.put(event),
                               root=self.root)
        try:
            process.send({"action": "listen", "generation": 1})
            event = events.get(timeout=5)
            self.assertEqual(event["event"], "unavailable")
            self.assertIsNone(process.process.poll())
            process.send({"action": "mute", "generation": 2})
            event = events.get(timeout=5)
            self.assertEqual(event["generation"], 2)
            self.assertEqual(event["mode"], "idle")
        finally:
            process.close()
            process.process.wait(timeout=5)
        self.assertIsNotNone(process.process.returncode)

    def test_audio_process_rejects_stale_reply_after_mute(self):
        self.copy_voice_program()
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        commands = [
            {"action": "mute", "generation": 2},
            {"action": "speak", "generation": 1, "text": text},
            {"action": "read_listen", "generation": 2, "text": text},
            {"action": "mute", "generation": 3},
        ]
        process = subprocess.run(
            [sys.executable, "-B", "-u", "-m", "emberos.voice_client",
             "--port", str(self.server.server_port)],
            cwd=self.root, input="".join(json.dumps(command) + "\n" for command in commands),
            text=True, capture_output=True, timeout=10, check=True)
        events = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual([event["generation"] for event in events], [2, 3])
        self.assertTrue(all(event["mode"] == "idle" for event in events))
        self.assertTrue(all(event["event"] == "state" for event in events))
        self.assertTrue(all(not event["microphone_open"] for event in events))
        self.assertEqual(process.stderr, "")

    def test_cli_uses_real_task_generation(self):
        from emberos.cli import _control_action

        with self.paused_move() as (turn, task, answer):
            base = f"http://127.0.0.1:{self.server.server_port}"
            self.assertIn("error", _control_action("interrupt", base, uuid4().hex))
            self.assertEqual(_control_action("interrupt", base, task["request_id"])["status"],
                             "Stop requested.")
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")
        self.assert_originals()

    def test_cli_ordinary_text_uses_current_paused_dialogue(self):
        self.copy_voice_program()
        config_dir = self.root / "config"
        config_dir.mkdir()
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        config = json.loads(text)
        config["agent_api_port"] = self.server.server_port
        config["server_host"] = "127.0.0.1"
        (config_dir / "default.json").write_text(json.dumps(config), encoding="utf-8")
        with self.paused_move() as (turn, task, answer):
            turn.close()
            process = subprocess.run([sys.executable, "-B", "-m", "emberos.cli", "query", text],
                                     cwd=self.root, text=True, capture_output=True, timeout=10)
            self.assertEqual(process.returncode, 0)
            self.assertIn("unavailable", process.stdout)
            self.assertIn("paused", process.stdout)
            self.assertEqual(process.stderr, "")
            self.assertEqual(self.tasks.status()["task_state"], "paused")
            self.assertFalse(answer.done())
            self.assert_originals()
            self.assertTrue(self.tasks.control("interrupt", task, None))
            self.assertEqual(answer.result(timeout=5)[1]["task_state"], "stopped")

    def test_cli_voice_confirmation_requires_an_interactive_terminal(self):
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "from emberos.cli import _confirm_voice_draft; assert not _confirm_voice_draft()"],
            cwd=ROOT_DIR, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"")

    def test_cli_talk_reports_missing_pack(self):
        self.copy_voice_program()
        config_dir = self.root / "config"
        config_dir.mkdir()
        # The port belongs to the actual test service.
        data = json.loads((ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8-sig"))
        data["agent_api_port"] = self.server.server_port
        data["server_host"] = "127.0.0.1"
        data["voice_asr_path"] = self.config.voice_asr_path
        (config_dir / "default.json").write_text(json.dumps(data), encoding="utf-8")
        for options in ([], ["--listen"]):
            with self.subTest(options=options):
                process = subprocess.run(
                    [sys.executable, "-B", "-m", "emberos.cli", "talk", *options],
                    cwd=self.root, text=True, capture_output=True, timeout=10)
                self.assertEqual(process.returncode, 1)
                self.assertIn("pack is incomplete", process.stdout)
                self.assertEqual(process.stderr, "")
        self.assertFalse(self.tasks.status()["busy"])



if __name__ == "__main__":
    unittest.main()
