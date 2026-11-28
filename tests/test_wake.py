"""Wake recognition, safe model installation, and microphone ownership tests.

No test opens a real microphone. PCM passed to mocked streams is synthetic.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
import stat
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, patch
import zipfile

from voiceflow.wake import (
    WakeListener, WakeError, MODEL_NAME, REQUIRED_FILES, MAX_DOWNLOAD,
    _matches_result, _extract_model, _safe_remove,
)


def model_zip(extra: str | None = None) -> bytes:
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w") as archive:
        for path in REQUIRED_FILES:
            archive.writestr(f"{MODEL_NAME}/{path}", b"model fixture")
        if extra:
            archive.writestr(extra, b"must not escape")
    return result.getvalue()


class RecognitionTests(unittest.TestCase):
    def test_only_complete_wake_phrase_matches(self):
        for text in ("hey voice flow", "Hey VoiceFlow", "hey, voice flow!"):
            self.assertTrue(_matches_result(json.dumps({"text": text})), text)
        for text in ("hey", "hey voice", "voice flow", "hey voice flow write this", "[unk]", "say hey voice flow"):
            self.assertFalse(_matches_result(json.dumps({"text": text})), text)
        self.assertFalse(_matches_result('{"partial":"hey voice flow"}'))
        self.assertFalse(_matches_result("invalid json"))

    def test_low_confidence_final_phrase_is_rejected(self):
        result = {"text": "hey voice flow", "result": [{"word": "hey", "conf": 0.9},
                                                          {"word": "voice", "conf": 0.4}]}
        self.assertFalse(_matches_result(json.dumps(result)))


class ModelInstallTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="voiceflow-wake-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_archive_traversal_and_symlinks_are_rejected(self):
        for bad in ("../escape", f"{MODEL_NAME}/../../escape", "C:/escape", "/escape",
                    f"{MODEL_NAME}\\..\\..\\escape"):
            with self.subTest(path=bad):
                archive = self.root / "bad.zip"
                archive.write_bytes(model_zip(bad))
                stage = self.root / "stage"
                stage.mkdir(exist_ok=True)
                with self.assertRaises(WakeError):
                    _extract_model(archive, stage)
                self.assertFalse((self.root / "escape").exists())
        archive = self.root / "link.zip"
        with zipfile.ZipFile(archive, "w") as package:
            member = zipfile.ZipInfo(f"{MODEL_NAME}/link")
            member.external_attr = (stat.S_IFLNK | 0o777) << 16
            package.writestr(member, "../../outside")
        with self.assertRaises(WakeError):
            _extract_model(archive, self.root / "stage")

    def test_safe_remove_refuses_root_or_outside_path(self):
        with self.assertRaises(WakeError):
            _safe_remove(self.root, self.root)
        with self.assertRaises(WakeError):
            _safe_remove(self.root.parent, self.root)
        self.assertTrue(self.root.exists())

    def test_prepare_downloads_verifies_marks_ready_and_then_stays_offline(self):
        listener = WakeListener(self.root / "wake", lambda: None)
        response = io.BytesIO(model_zip())
        response.headers = {"Content-Length": str(len(response.getvalue()))}
        opener = Mock()
        opener.open.return_value = response
        with patch("voiceflow.wake._vosk"), patch.object(listener, "_load_model"), \
                patch("voiceflow.wake.urllib.request.build_opener", return_value=opener):
            listener.prepare()
            self.assertTrue(listener.ready())
            listener.prepare()
        opener.open.assert_called_once()
        self.assertEqual(list(listener.cache_dir.glob(".wake-setup-*")), [])

    def test_oversized_model_response_is_rejected_without_ready_marker(self):
        listener = WakeListener(self.root / "wake", lambda: None)
        response = io.BytesIO(b"")
        response.headers = {"Content-Length": str(MAX_DOWNLOAD + 1)}
        opener = Mock()
        opener.open.return_value = response
        with patch("voiceflow.wake._vosk"), \
                patch("voiceflow.wake.urllib.request.build_opener", return_value=opener):
            with self.assertRaises(WakeError):
                listener.prepare()
        self.assertFalse(listener.ready())
        self.assertEqual(list(listener.cache_dir.glob(".wake-setup-*")), [])


class FakeStream:
    def __init__(self, callback, timeline, data):
        self.callback = callback
        self.timeline = timeline
        self.data = data
        self.active = False

    def start(self):
        self.active = True
        self.timeline.append("start")
        for chunk in self.data:
            self.callback(chunk, len(chunk) // 2, None, False)

    def abort(self):
        self.active = False
        self.timeline.append("abort")

    def close(self):
        self.active = False
        self.timeline.append("close")


class ListenerOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="voiceflow-wake-test-")
        self.addCleanup(self.temporary.cleanup)
        self.timeline = []
        self.woken = threading.Event()
        self.failed = threading.Event()
        self.errors = []
        def on_wake():
            self.timeline.append("wake")
            self.woken.set()
        def on_error(message):
            self.errors.append(message)
            self.failed.set()
        self.listener = WakeListener(Path(self.temporary.name), on_wake, on_error)
        self.listener.ready = Mock(return_value=True)
        self.listener._load_model = Mock(return_value=object())
        self.addCleanup(self.listener.stop)
        self.recognizer = Mock()
        self.recognizer.AcceptWaveform.return_value = True
        self.recognizer.Result.return_value = '{"text":"hey voice flow"}'
        self.vosk = types.SimpleNamespace(KaldiRecognizer=Mock(return_value=self.recognizer))
        self.data = [b"\0" * 3200]
        self.sd = Mock()
        self.sd.RawInputStream.side_effect = lambda **kwargs: FakeStream(kwargs["callback"], self.timeline, self.data)
        for item in (patch("voiceflow.wake._vosk", return_value=self.vosk),
                     patch("voiceflow.wake._sounddevice", return_value=self.sd)):
            item.start()
            self.addCleanup(item.stop)

    def test_wake_callback_happens_after_microphone_close_only_once(self):
        self.data = [b"\0" * 3200] * 3
        self.listener.start()
        self.assertTrue(self.woken.wait(2), self.errors)
        self.listener.stop()
        self.assertEqual(self.timeline, ["start", "abort", "close", "wake"])
        self.assertFalse(self.listener.running)
        self.assertFalse(self.errors)

    def test_stop_during_model_load_never_opens_microphone_or_emits_callback(self):
        entered = threading.Event()
        release = threading.Event()
        def load():
            entered.set()
            release.wait(3)
            return object()
        self.listener._load_model.side_effect = load
        self.listener.start()
        self.assertTrue(entered.wait(2))
        stopper = threading.Thread(target=self.listener.stop)
        stopper.start()
        # stop invalidates this generation before the blocked model load ends.
        self.assertTrue(self.listener._stop.wait(2))
        release.set()
        stopper.join(3)
        self.assertFalse(stopper.is_alive())
        self.assertFalse(self.woken.is_set())
        self.assertFalse(self.failed.is_set())
        self.sd.RawInputStream.assert_not_called()

    def test_stop_is_repeatable_and_no_match_never_triggers(self):
        self.recognizer.Result.return_value = '{"text":"hey voice"}'
        self.listener.start()
        self.listener.stop()
        self.listener.stop()
        self.assertFalse(self.listener.running)
        self.assertFalse(self.woken.is_set())
        self.assertFalse(self.errors)

    def test_stop_during_phrase_recognition_suppresses_the_completed_wake(self):
        entered = threading.Event()
        release = threading.Event()
        def recognize(_pcm):
            entered.set()
            release.wait(3)
            return True
        self.recognizer.AcceptWaveform.side_effect = recognize
        self.listener.start()
        self.assertTrue(entered.wait(2))
        stopper = threading.Thread(target=self.listener.stop)
        stopper.start()
        self.assertTrue(self.listener._stop.wait(2))
        release.set()
        stopper.join(3)
        self.assertFalse(stopper.is_alive())
        self.assertFalse(self.woken.is_set())
        self.assertFalse(self.failed.is_set())
        self.assertEqual(self.timeline, ["start", "abort", "close"])

    def test_stream_close_failure_never_hands_microphone_to_dictation(self):
        def broken_stream(**kwargs):
            stream = FakeStream(kwargs["callback"], self.timeline, self.data)
            stream.close = Mock(side_effect=RuntimeError("close failed"))
            return stream
        self.sd.RawInputStream.side_effect = broken_stream
        self.listener.start()
        self.assertTrue(self.failed.wait(2))
        with self.assertRaises(WakeError):
            self.listener.stop()
        with self.assertRaises(WakeError):
            self.listener.start()
        self.assertFalse(self.woken.is_set())
        self.assertIn("could not close", self.errors[0])
        self.listener._close_failed = False  # The fake stream has no native resource.

    def test_native_sample_rate_fallback_resamples_before_recognition(self):
        self.sd.check_input_settings.side_effect = [RuntimeError("16 kHz unsupported"), None]
        self.sd.query_devices.return_value = {"default_samplerate": 48000}
        self.data = [b"\0" * 9600]
        self.listener.start(device=7)
        self.assertTrue(self.woken.wait(4), self.errors)
        self.listener.stop()
        self.assertEqual(self.sd.RawInputStream.call_args.kwargs["samplerate"], 48000)
        pcm = self.recognizer.AcceptWaveform.call_args.args[0]
        self.assertGreater(len(pcm), 0)
        self.assertLessEqual(len(pcm), 3200)

    def test_audio_queue_overflow_resets_phrase_state(self):
        self.data = [b"\0" * 3200] * 40
        self.listener.start()
        self.assertTrue(self.woken.wait(2), self.errors)
        self.listener.stop()
        self.recognizer.Reset.assert_called()

    def test_device_error_emits_error_without_wake(self):
        self.sd.RawInputStream.side_effect = RuntimeError("device unavailable")
        self.listener.start()
        self.assertTrue(self.failed.wait(2))
        self.listener.stop()
        self.assertFalse(self.woken.is_set())
        self.assertFalse(self.listener.running)
        self.assertIn("microphone", self.errors[0])


if __name__ == "__main__":
    unittest.main()
