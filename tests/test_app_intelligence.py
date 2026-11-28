"""AI/control orchestration tests with every audio/model boundary mocked."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import Mock, call, patch

from voiceflow.app import App


class IntelligenceFlowTests(unittest.TestCase):
    def setUp(self):
        # Written for the Polished/live modes and their old defaults; new installs now start in Flow.
        _legacy = patch.dict("voiceflow.storage.DEFAULT_SETTINGS", {"dictation_mode": "polished", "pause_seconds": 2.2})
        _legacy.start()
        self.addCleanup(_legacy.stop)
        temporary = tempfile.TemporaryDirectory(prefix="voiceflow-ai-ui-test-")
        self.addCleanup(temporary.cleanup)
        self.recorder = Mock(duration=0.0, recording=False)
        self.recorder.stop.return_value = b"fixture-placeholder-never-decoded"
        self.engine = Mock()
        self.engine.local_ready.return_value = True
        self.engine.transcribe.return_value = "raw words"
        self.cleaner = Mock()
        self.cleaner.local_ready.return_value = True
        self.cleaner.cleanup.return_value = "Polished words."
        self.wake = Mock(running=False)
        self.wake.ready.return_value = True
        self.mic = Mock()
        self.patches = [
            patch("voiceflow.app.AudioRecorder", return_value=self.recorder),
            patch("voiceflow.app.Transcriber", return_value=self.engine),
            patch("voiceflow.app.Cleaner", return_value=self.cleaner),
            patch("voiceflow.app.WakeListener", return_value=self.wake),
            patch("voiceflow.app.FloatingMic", return_value=self.mic),
            patch("voiceflow.app.CtrlHold"),
            patch("voiceflow.app.Tray"), patch("voiceflow.app.Indicator"),
            patch("voiceflow.app.windows.Hotkeys"),
            patch("voiceflow.app.windows.type_text"),
            patch("voiceflow.app.windows.process_id", return_value=os.getpid() + 1),
            patch("voiceflow.app.windows.window_title", return_value="Scratch document"),
            patch.object(App, "refresh_mics"),
            patch.object(App, "_start_background"),
            patch.dict(os.environ, {"OPENAI_API_KEY": ""}),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        from voiceflow import windows
        self.type_text = windows.type_text
        self.app = App(data_dir=Path(temporary.name), background=True)
        self.app.recording_settings = dict(self.app.settings)
        self.app.target, self.app.target_focus = 123, 456
        self.addCleanup(self._destroy_app)

    def _destroy_app(self):
        self.app.closed = True
        try:
            for identifier in self.app.tk.splitlist(self.app.tk.call("after", "info")):
                self.app.after_cancel(identifier)
            if self.app.winfo_exists():
                tk.Tk.destroy(self.app)
        except tk.TclError:
            pass

    def _pending_transcription(self, mode="local"):
        self.app.recording_settings = dict(self.app.settings, cleanup_mode=mode)
        self.app.last_audio = b"fake-audio-never-decoded"
        with patch("voiceflow.app.threading.Thread") as thread, \
                patch.object(self.app, "_api_key", return_value="unit-test-key"):
            self.app._transcribe()
        return thread.call_args.kwargs["target"]

    def test_cancel_before_recognition_finishes_skips_cloud_cleanup_and_insertion(self):
        work = self._pending_transcription("cloud")
        self.app.cancel()
        work()
        self.app._poll()
        self.cleaner.cleanup.assert_not_called()
        self.type_text.assert_not_called()
        self.assertEqual(self.app.store.load_history(), [])
        self.assertEqual(self.app.state, "idle")

    def test_cancel_during_cleanup_handoff_skips_cloud_request(self):
        work = self._pending_transcription("cloud")
        original_put = self.app.events.put

        def cancel_on_phase(event):
            original_put(event)
            if event[0] == "cleanup_phase":
                self.app.cancel()

        with patch.object(self.app.events, "put", side_effect=cancel_on_phase):
            work()
        self.app._poll()
        self.cleaner.cleanup.assert_not_called()
        self.type_text.assert_not_called()
        self.assertEqual(self.app.store.load_history(), [])

    def test_cancel_while_cleanup_is_inflight_discards_its_result(self):
        work = self._pending_transcription("cloud")

        def finish_after_cancel(*_args):
            self.app.cancel()
            return "This result arrived after cancellation."

        self.cleaner.cleanup.side_effect = finish_after_cancel
        work()
        self.app._poll()
        self.cleaner.cleanup.assert_called_once()
        self.type_text.assert_not_called()
        self.assertEqual(self.app.store.load_history(), [])
        self.assertEqual(self.app.last_text, "")

    def test_cleanup_failure_inserts_the_original_and_explains_fallback(self):
        self.engine.transcribe.return_value = "keep these original words"
        self.cleaner.cleanup.side_effect = RuntimeError("Cleanup service unavailable")
        work = self._pending_transcription()
        work()
        self.app._poll()
        self.type_text.assert_called_once_with("keep these original words", 123, 456)
        self.assertEqual(self.app.last_text, "keep these original words")
        self.assertIn("Original transcript inserted", self.app.notice.cget("text"))
        self.assertIn("Cleanup service unavailable", self.app.intelligence_status.cget("text"))

    def test_cloud_cleanup_key_failure_does_not_block_local_transcription(self):
        self.app.recording_settings = dict(self.app.settings, provider="local", cleanup_mode="cloud")
        self.app.last_audio = b"fake-audio-never-decoded"
        self.engine.transcribe.return_value = "Keep my local words."
        # The real cleaner rejects a missing key before making a network call.
        def reject_missing_key(_text, _settings, key):
            self.assertEqual(key, "")
            raise RuntimeError("Add a valid cloud cleanup key. Original words were kept.")
        self.cleaner.cleanup.side_effect = reject_missing_key
        with patch("voiceflow.app.threading.Thread") as thread, \
                patch.object(self.app, "_api_key", side_effect=RuntimeError("Saved cloud key cannot be unlocked")):
            self.app._transcribe()
        thread.assert_called_once()
        thread.call_args.kwargs["target"]()
        self.app._poll()
        self.type_text.assert_called_once_with("Keep my local words.", 123, 456)
        self.cleaner.cleanup.assert_called_once()
        self.assertIn("Original transcript inserted", self.app.notice.cget("text"))

    def test_polished_text_is_inserted_and_original_is_kept_in_history(self):
        self.engine.transcribe.return_value = "hi alex i have sent 42 units"
        self.cleaner.cleanup.return_value = "Hi Alex, I have sent 42 units."
        work = self._pending_transcription()
        work()
        self.app._poll()
        self.type_text.assert_called_once_with("Hi Alex, I have sent 42 units.", 123, 456)
        entry = self.app.store.load_history()[0]
        self.assertEqual(entry["text"], "Hi Alex, I have sent 42 units.")
        self.assertEqual(entry["original_text"], "hi alex i have sent 42 units")
        self.assertEqual(self.app.last_raw_text, entry["original_text"])

    def test_cleanup_off_and_empty_speech_never_call_a_cleaner(self):
        for mode, transcript in (("off", "Original words"), ("local", "")):
            with self.subTest(mode=mode):
                self.engine.transcribe.return_value = transcript
                work = self._pending_transcription(mode)
                work()
                self.app._poll()
        self.cleaner.cleanup.assert_not_called()

    def test_wake_releases_microphone_before_recorder_opens_it(self):
        order = Mock()
        order.attach_mock(self.wake.stop, "wake_stop")
        order.attach_mock(self.recorder.start, "record_start")
        self.app.settings["wake_enabled"] = True
        self.app.toggle(True, (123, 456))
        self.assertEqual(order.mock_calls[:2], [call.wake_stop(), call.record_start(device=None)])
        self.assertEqual(self.app.state, "listening")
        self.assertEqual((self.app.target, self.app.target_focus), (123, 456))

    def test_wake_stop_failure_never_opens_a_second_microphone(self):
        self.wake.stop.side_effect = RuntimeError("Wake microphone is still closing")
        self.app.toggle(True, (123, 456))
        self.recorder.start.assert_not_called()
        self.assertEqual(self.app.state, "idle")
        self.assertIn("still closing", self.app.notice.cget("text"))

    def test_queued_wake_events_are_ignored_when_disabled_or_busy(self):
        with patch.object(self.app, "toggle") as toggle:
            for enabled, state in ((False, "idle"), (True, "listening"),
                                   (True, "transcribing"), (True, "preparing")):
                with self.subTest(enabled=enabled, state=state):
                    self.app.settings["wake_enabled"] = enabled
                    self.app.state = state
                    self.app.events.put(("wake", (123, 456)))
                    self.app._poll()
            toggle.assert_not_called()
        self.recorder.start.assert_not_called()

    def test_wake_sync_never_starts_when_disabled_busy_or_app_closed(self):
        for enabled, state in ((False, "idle"), (True, "listening"),
                               (True, "transcribing"), (True, "preparing")):
            with self.subTest(enabled=enabled, state=state):
                self.app.settings["wake_enabled"] = enabled
                self.app.state = state
                self.app._sync_wake()
        self.app.closed = True
        self.app.state = "idle"
        self.app._sync_wake()
        self.wake.start.assert_not_called()

    def test_floating_creation_failure_keeps_authorized_wake_controls_working(self):
        from voiceflow import app as app_module
        self.app.settings.update(floating_mic=True, wake_enabled=True)
        app_module.FloatingMic.side_effect = RuntimeError("Windows could not create the floating button")
        self.app._apply_controls()
        self.wake.start.assert_called_once_with(device=None)
        self.assertIsNone(self.app.floating_mic)

    def test_duplicate_wake_event_does_not_stop_new_recording(self):
        self.app.settings.update(wake_enabled=True, auto_stop=False)
        self.app.events.put(("wake", (123, 456)))
        self.app.events.put(("wake", (123, 456)))
        self.app._poll()
        self.recorder.start.assert_called_once()
        self.recorder.stop.assert_not_called()
        self.assertEqual(self.app.state, "listening")
        self.assertTrue(self.app._auto_finish)

    def test_silence_does_not_count_as_speech_or_start_transcription(self):
        self.app.state = "listening"
        self.app._auto_finish = True
        self.app._recording_started = 100.0
        self.app._speech_seen = False
        with patch("voiceflow.app.time.monotonic", return_value=105.0):
            self.app._level(0.004)
            self.app._animate()
        self.recorder.stop.assert_not_called()
        self.recorder.cancel.assert_not_called()
        with patch("voiceflow.app.time.monotonic", return_value=108.1):
            self.app._animate()
        self.recorder.cancel.assert_called_once()
        self.recorder.stop.assert_not_called()
        self.engine.transcribe.assert_not_called()
        self.assertFalse(self.app._speech_seen)
        self.assertEqual(self.app.state, "idle")

    def test_auto_stop_requires_speech_followed_by_a_full_pause(self):
        self.app.state = "listening"
        self.app._auto_finish = True
        self.app._speech_seen = False
        self.app._recording_started = 100.0
        with patch.object(self.app, "stop_recording") as finish:
            with patch("voiceflow.app.time.monotonic", return_value=101.0):
                self.app._level(0.05)
            with patch("voiceflow.app.time.monotonic", return_value=103.0):
                self.app._animate()
            finish.assert_not_called()
            with patch("voiceflow.app.time.monotonic", return_value=103.3):
                self.app._animate()
            finish.assert_called_once()

    def test_disabling_auto_stop_keeps_manual_recording_open(self):
        self.app.state = "listening"
        self.app._auto_finish = False
        self.app._recording_started = 0.0
        with patch("voiceflow.app.time.monotonic", return_value=60.0), \
                patch.object(self.app, "stop_recording") as finish:
            self.app._animate()
        self.recorder.cancel.assert_not_called()
        finish.assert_not_called()

    def test_floating_click_preserves_the_target_captured_at_click(self):
        from voiceflow import app as app_module
        self.app.settings["floating_mic"] = True
        self.app._apply_controls()
        callback = app_module.FloatingMic.call_args.args[1]
        callback((789, 101))
        self.app._poll()
        self.assertEqual((self.app.target, self.app.target_focus), (789, 101))
        self.recorder.start.assert_called_once()
        self.assertEqual(self.app.wm_state(), "withdrawn")

    def test_floating_update_failure_does_not_lose_a_completed_transcript(self):
        self.app.floating_mic = self.mic
        self.mic.update.side_effect = RuntimeError("Floating control unavailable")
        self.app._complete("Keep this dictated sentence.")
        self.type_text.assert_called_once_with("Keep this dictated sentence.", 123, 456)

    def test_resource_setup_stops_wake_and_blocks_new_recording(self):
        with patch("voiceflow.app.threading.Thread") as thread:
            self.app.prepare_resource("cleanup")
        self.wake.stop.assert_called_once()
        self.assertEqual(self.app.state, "preparing")
        self.app.toggle(True, (123, 456))
        self.recorder.start.assert_not_called()
        thread.call_args.kwargs["target"]()
        self.cleaner.prepare_local.assert_called_once()
        self.app._poll()
        self.assertEqual(self.app.state, "idle")

    def test_quit_attempts_every_resource_even_when_one_cleanup_fails(self):
        self.app.hotkeys, self.app.tray, self.app.indicator = Mock(), Mock(), Mock()
        self.app.floating_mic = self.mic
        operations = [self.wake.stop, self.recorder.cancel, self.app.hotkeys.stop,
                      self.app.tray.stop, self.app.indicator.destroy, self.mic.destroy, self.cleaner.close]
        with patch.object(self.app, "destroy") as destroy:
            for failing in operations:
                with self.subTest(failing=operations.index(failing)):
                    self.app.closed = False
                    for operation in operations:
                        operation.reset_mock(side_effect=True)
                    destroy.reset_mock()
                    failing.side_effect = RuntimeError("Synthetic cleanup failure")
                    try:
                        self.app._quit()
                    except RuntimeError:
                        pass  # Reporting after all resources are tried is also acceptable.
                    for operation in operations:
                        operation.assert_called_once()
                    destroy.assert_called_once()
                    self.assertTrue(self.app._cancel_event.is_set())


if __name__ == "__main__":
    unittest.main()
