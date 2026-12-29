"""Check the endpoint with authorized local WAV files. See docs/verification.md."""
import os
from pathlib import Path
import unittest
import wave

from emberos.voice import (CaptureEnd, FRAME_BYTES, MAX_SPEECH_FRAMES, PREFIX_FRAMES,
                           SAMPLE_RATE, Utterance)


class VoiceRecordingTests(unittest.TestCase):
    def recording(self, name):
        path = Path(os.environ["EMBEROS_VOICE_TEST_AUDIO"]) / name
        with wave.open(str(path), "rb") as wav:
            self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()),
                             (SAMPLE_RATE, 1, 2))
            self.assertLessEqual(wav.getnframes(), SAMPLE_RATE * 30)
            return wav.readframes(wav.getnframes())

    def capture(self, pcm, *, require_strong=False):
        triggers = []
        audio = Utterance(lambda: triggers.append(audio.frames), require_strong=require_strong)
        start = None
        for offset in range(0, len(pcm) - FRAME_BYTES + 1, FRAME_BYTES):
            done = audio.feed(pcm[offset:offset + FRAME_BYTES])
            if start is None and audio.audio:
                start = audio.frames - len(audio.audio) // FRAME_BYTES
            if done:
                break
        return audio, triggers, start

    def test_quiet_speech_reaches_endpoint_with_source_preroll(self):
        pcm = self.recording("quiet.wav")
        audio, triggers, start = self.capture(pcm)
        self.assertEqual(triggers, [])
        self.assertTrue(audio.complete)
        self.assertEqual(audio.reason, CaptureEnd.QUIET)
        self.assertIsNotNone(start)
        self.assertEqual(start, max(0, audio.speech_start_frame - 1 - PREFIX_FRAMES))
        self.assertLess(audio.frames * FRAME_BYTES, len(pcm))
        self.assertEqual(audio.audio, pcm[start * FRAME_BYTES:audio.frames * FRAME_BYTES])

    def test_quiet_speech_cannot_interrupt_playback(self):
        audio, triggers, start = self.capture(self.recording("quiet.wav"), require_strong=True)
        self.assertEqual(triggers, [])
        self.assertIsNone(start)
        self.assertFalse(audio.complete)
        self.assertFalse(audio.audio)

    def test_guard_retains_the_quiet_lead_before_a_strong_onset(self):
        pcm = self.recording("lead.wav")
        ordinary, _, start = self.capture(pcm)
        guarded, triggers, guarded_start = self.capture(pcm, require_strong=True)
        self.assertEqual(len(triggers), 1)
        self.assertLess(ordinary.speech_start_frame, triggers[0] - PREFIX_FRAMES)
        self.assertEqual(guarded_start, start)
        self.assertEqual(guarded.audio, pcm[start * FRAME_BYTES:guarded.frames * FRAME_BYTES])

    def test_cancel_at_onset_cannot_restore_buffered_speech(self):
        pcm = self.recording("stream.wav")
        audio = Utterance(lambda: audio.clear())
        for offset in range(0, len(pcm) - FRAME_BYTES + 1, FRAME_BYTES):
            if audio.feed(pcm[offset:offset + FRAME_BYTES]):
                break
        self.assertEqual(audio.reason, CaptureEnd.CANCELED)
        self.assertFalse(audio.complete)
        self.assertFalse(audio.audio)
        self.assertFalse(audio.prefix)

    def test_cancel_retires_a_complete_segment(self):
        audio, _, _ = self.capture(self.recording("quiet.wav"))
        self.assertTrue(audio.complete)
        audio.clear()
        self.assertEqual(audio.reason, CaptureEnd.CANCELED)
        self.assertFalse(audio.complete)
        self.assertFalse(audio.audio)
        self.assertFalse(audio.prefix)

    def test_stream_end_discards_speech_with_an_incomplete_endpoint(self):
        pcm = self.recording("stream.wav")
        audio, triggers, start = self.capture(pcm)
        self.assertEqual(len(triggers), 1)
        self.assertIsNotNone(start)
        self.assertFalse(audio.done)
        self.assertEqual(audio.audio, pcm[start * FRAME_BYTES:audio.frames * FRAME_BYTES])
        self.assertLess(audio.frames * FRAME_BYTES, len(pcm))
        audio.end_input()
        self.assertTrue(audio.done)
        self.assertEqual(audio.reason, CaptureEnd.STREAM_END)
        self.assertFalse(audio.complete)
        self.assertFalse(audio.audio)

    def test_long_speech_survives_pause_and_discards_capture_at_limit(self):
        pcm = self.recording("limit.wav")
        audio, triggers, start = self.capture(pcm)
        self.assertEqual(len(triggers), 1)
        self.assertIsNotNone(start)
        self.assertGreater(audio.speech_start_frame, 1)
        self.assertEqual(audio.frames - audio.speech_start_frame + 1, MAX_SPEECH_FRAMES)
        self.assertGreater(len(pcm), audio.frames * FRAME_BYTES)
        self.assertEqual(audio.reason, CaptureEnd.LIMIT)
        self.assertFalse(audio.complete)
        self.assertFalse(audio.audio)
