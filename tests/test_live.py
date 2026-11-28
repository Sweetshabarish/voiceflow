"""Deterministic streaming speech tests: no microphone, download, or cloud call."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

from voiceflow.live import LiveRecognizer, LiveError, REQUIRED_FILES, SAMPLE_RATE


def eventually(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


class FakeStream:
    def __init__(self, timeline, **kwargs):
        self.timeline = timeline
        self.callback = kwargs["callback"]
        self.active = False
        self.closed = False

    def start(self):
        self.active = True
        self.timeline.append("start")

    def feed(self, frames=1600, status=False):
        self.callback(b"\x00\x10" * frames, frames, None, status)

    def abort(self):
        self.active = False
        self.timeline.append("abort")

    def close(self):
        self.closed = True
        self.timeline.append("close")


class LiveTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="voiceflow-live-")
        self.addCleanup(temporary.cleanup)
        self.model_dir = Path(temporary.name)
        for name in REQUIRED_FILES:
            target = self.model_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"fixture")
        (self.model_dir / ".ready").write_text("1")
        self.timeline = []
        self.partials, self.finals, self.errors, self.levels = [], [], [], []
        self.terminal = threading.Event()
        def final(text):
            self.timeline.append("final")
            self.finals.append(text)
            self.terminal.set()
        def error(text):
            self.timeline.append("error")
            self.errors.append(text)
            self.terminal.set()
        self.live = LiveRecognizer(self.model_dir, self.partials.append, final, error, self.levels.append)
        self.live.on_ready = lambda: self.timeline.append("ready")
        self.addCleanup(self.cleanup_live)
        self.recognizer = Mock()
        self.recognizer.AcceptWaveform.return_value = False
        self.recognizer.PartialResult.return_value = '{"partial":"hello"}'
        self.recognizer.FinalResult.return_value = '{"text":"hello"}'
        self.vosk = types.SimpleNamespace(Model=Mock(return_value=object()),
            KaldiRecognizer=Mock(return_value=self.recognizer))
        self.streams = []
        def create(**kwargs):
            stream = FakeStream(self.timeline, **kwargs)
            self.streams.append(stream)
            return stream
        self.sd = types.SimpleNamespace(RawInputStream=Mock(side_effect=create))
        for item in (patch("voiceflow.live._vosk", return_value=self.vosk),
                     patch("voiceflow.live._sounddevice", return_value=self.sd)):
            item.start()
            self.addCleanup(item.stop)

    def cleanup_live(self):
        self.live._close_failed = False  # Fake streams have no native handles.
        self.live.cancel()

    def start(self):
        self.live.start(device=7)
        self.assertTrue(eventually(lambda: self.streams and self.streams[-1].active), self.errors)
        return self.streams[-1]

    def finish(self):
        self.live.finish()
        self.assertTrue(self.terminal.wait(2), self.errors)
        self.live._thread.join(2)

    def test_partial_revisions_and_endpoints_are_cumulative_before_finish(self):
        self.recognizer.AcceptWaveform.side_effect = [False, False, True, False]
        self.recognizer.PartialResult.side_effect = [json.dumps({"partial": value}) for value in
                                                   ("yellow", "hello", "my computer")]
        self.recognizer.Result.return_value = '{"text":"hello world"}'
        self.recognizer.FinalResult.return_value = '{"text":"my computer types"}'
        stream = self.start()
        for index in range(4):
            stream.feed()
            self.assertTrue(eventually(lambda: len(self.partials) == index + 1))
        self.assertEqual(self.partials, ["yellow", "hello", "hello world", "hello world my computer"])
        self.assertEqual(self.timeline[:2], ["start", "ready"])
        self.assertEqual(self.timeline.count("ready"), 1)
        self.assertFalse(self.finals)
        self.assertTrue(stream.active)
        self.assertTrue(self.live.running)
        self.assertAlmostEqual(self.live.duration, 0.4)
        self.finish()
        self.assertEqual(self.finals, ["hello world my computer types"])
        self.assertLess(self.timeline.index("close"), self.timeline.index("final"))
        self.assertFalse(self.live.running)
        self.assertTrue(all(0 < level <= 1 for level in self.levels))
        self.vosk.KaldiRecognizer.assert_called_once_with(self.vosk.Model.return_value, SAMPLE_RATE)
        options = self.sd.RawInputStream.call_args.kwargs
        self.assertEqual((options["samplerate"], options["channels"], options["dtype"], options["device"]),
                         (16000, 1, "int16", 7))

    def test_finish_drains_queued_audio_and_only_delivers_once(self):
        entered, release = threading.Event(), threading.Event()
        def recognize(_pcm):
            entered.set()
            release.wait(2)
            return False
        self.recognizer.AcceptWaveform.side_effect = recognize
        stream = self.start()
        stream.feed()
        self.assertTrue(entered.wait(2))
        stream.feed()
        self.live.finish()
        self.live.finish()
        stream.feed()  # Capture after finish is ignored.
        release.set()
        self.assertTrue(self.terminal.wait(2))
        self.live._thread.join(2)
        self.assertEqual(self.recognizer.AcceptWaveform.call_count, 2)
        self.assertEqual(self.finals, ["hello"])
        self.assertEqual(self.partials, ["hello"])
        self.assertEqual(self.timeline.count("close"), 1)

    def test_cancel_during_recognition_suppresses_partial_and_final(self):
        entered, release = threading.Event(), threading.Event()
        def recognize(_pcm):
            entered.set()
            release.wait(2)
            return False
        self.recognizer.AcceptWaveform.side_effect = recognize
        stream = self.start()
        stream.feed()
        self.assertTrue(entered.wait(2))
        canceller = threading.Thread(target=self.live.cancel)
        canceller.start()
        self.assertTrue(self.live._cancel.wait(2))
        release.set()
        canceller.join(2)
        self.assertFalse(canceller.is_alive())
        stream.feed()
        self.assertTrue(stream.closed)
        self.assertEqual((self.partials, self.finals, self.errors), ([], [], []))
        self.assertFalse(self.live.running)

    def test_cancel_during_model_load_never_opens_microphone(self):
        entered, release = threading.Event(), threading.Event()
        def load(_path):
            entered.set()
            release.wait(2)
            return object()
        self.vosk.Model.side_effect = load
        self.live.start()
        self.assertTrue(entered.wait(2))
        canceller = threading.Thread(target=self.live.cancel)
        canceller.start()
        self.assertTrue(self.live._cancel.wait(2))
        release.set()
        canceller.join(2)
        self.sd.RawInputStream.assert_not_called()
        self.assertFalse(self.terminal.is_set())
        self.assertNotIn("ready", self.timeline)

    def test_queue_overflow_fails_closed_instead_of_finalizing_missing_audio(self):
        entered, release = threading.Event(), threading.Event()
        def recognize(_pcm):
            entered.set()
            release.wait(2)
            return False
        self.recognizer.AcceptWaveform.side_effect = recognize
        self.live.QUEUE_BLOCKS = 2
        stream = self.start()
        stream.feed()
        self.assertTrue(entered.wait(2))
        for _ in range(4):
            stream.feed()
        release.set()
        self.assertTrue(self.terminal.wait(2))
        self.live._thread.join(2)
        self.assertEqual(len(self.errors), 1)
        self.assertIn("interrupted", self.errors[0])
        self.assertFalse(self.finals)
        self.assertTrue(stream.closed)
        self.assertLess(self.timeline.index("close"), self.timeline.index("error"))

    def test_portaudio_status_fails_and_never_infers_over_the_gap(self):
        stream = self.start()
        stream.feed(status=True)
        self.assertTrue(self.terminal.wait(2))
        self.assertTrue(stream.closed)
        self.recognizer.AcceptWaveform.assert_not_called()
        self.assertFalse(self.finals)

    def test_frame_limit_automatically_closes_and_finalizes(self):
        self.live.MAX_SECONDS = 0.15
        stream = self.start()
        stream.feed()
        stream.feed()
        self.assertTrue(self.terminal.wait(2))
        self.assertAlmostEqual(self.live.duration, 0.15)
        lengths = [len(call.args[0]) for call in self.recognizer.AcceptWaveform.call_args_list]
        self.assertEqual(lengths, [3200, 1600])
        self.assertEqual(self.finals, ["hello"])
        self.assertTrue(stream.closed)

    def test_start_and_warmup_are_async_and_model_is_reused(self):
        entered, release = threading.Event(), threading.Event()
        def load(_path):
            entered.set()
            release.wait(2)
            return object()
        self.vosk.Model.side_effect = load
        before = time.monotonic()
        self.live.warmup()
        self.assertLess(time.monotonic() - before, 0.2)
        self.assertTrue(entered.wait(2))
        before = time.monotonic()
        self.live.start()
        self.assertLess(time.monotonic() - before, 0.2)
        self.sd.RawInputStream.assert_not_called()
        release.set()
        self.assertTrue(eventually(lambda: self.streams and self.streams[-1].active))
        self.live.cancel()
        self.start()
        self.live.cancel()
        self.vosk.Model.assert_called_once()

    def test_missing_model_never_downloads_or_opens_microphone(self):
        (self.model_dir / ".ready").unlink()
        self.assertFalse(self.live.ready())
        with self.assertRaises(LiveError):
            self.live.start()
        self.vosk.Model.assert_not_called()
        self.sd.RawInputStream.assert_not_called()

    def test_temporary_preload_model_is_reused_by_a_new_session_instance(self):
        preload = LiveRecognizer(self.model_dir / ".", lambda _text: None,
                                 lambda _text: None, lambda _error: None)
        preload.warmup()
        preload._warmup_thread.join(2)
        self.assertFalse(preload._warmup_thread.is_alive())
        del preload
        self.start()
        self.live.cancel()
        self.vosk.Model.assert_called_once_with(str(self.model_dir.resolve()))
        self.vosk.KaldiRecognizer.assert_called_once_with(self.vosk.Model.return_value, 16000)

    def test_concurrent_instances_share_one_model_load(self):
        entered, release = threading.Event(), threading.Event()
        def load(_path):
            entered.set()
            release.wait(2)
            return object()
        self.vosk.Model.side_effect = load
        preload = LiveRecognizer(self.model_dir, lambda _text: None,
                                 lambda _text: None, lambda _error: None)
        preload.warmup()
        self.assertTrue(entered.wait(2))
        self.live.start()
        release.set()
        self.assertTrue(eventually(lambda: self.streams and self.streams[-1].active))
        self.live.cancel()
        self.vosk.Model.assert_called_once()

    def test_open_error_is_terminal_and_safe_to_retry(self):
        self.sd.RawInputStream.side_effect = RuntimeError("device missing")
        self.live.start()
        self.assertTrue(self.terminal.wait(2))
        self.live._thread.join(2)
        self.assertFalse(self.live.running)
        self.assertFalse(self.finals)
        self.assertEqual(len(self.errors), 1)
        self.assertIn("microphone", self.errors[0])
        self.assertNotIn("ready", self.timeline)

    def test_close_failure_blocks_reuse_and_final_delivery(self):
        stream = self.start()
        stream.close = Mock(side_effect=RuntimeError("close failed"))
        self.finish()
        self.assertFalse(self.finals)
        self.assertIn("could not close", self.errors[0])
        with self.assertRaises(LiveError):
            self.live.start()
        with self.assertRaises(LiveError):
            self.live.cancel()

    def test_malformed_recognition_is_not_inserted(self):
        self.recognizer.PartialResult.return_value = '{"partial": ["unsafe"]}'
        stream = self.start()
        stream.feed()
        self.assertTrue(self.terminal.wait(2))
        self.assertFalse(self.partials)
        self.assertFalse(self.finals)
        self.assertIn("invalid", self.errors[0])


if __name__ == "__main__":
    unittest.main()
