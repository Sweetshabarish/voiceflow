"""Live dictation lifecycle checks with no microphone, keyboard hook, or network."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from voiceflow.app import App


class FakeRecognizer:
    """Manually delivered worker callbacks, including deliberately stale results."""

    def __init__(self, model_dir, on_partial, on_final, on_error, on_level=None, on_ready=None):
        self.model_dir = model_dir
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_error = on_error
        self.on_level = on_level
        self.on_ready = on_ready
        self.auto_ready = True
        self.running = False
        self.duration = 0.0
        self.ready = Mock(return_value=True)
        self.warmup = Mock()
        self.start = Mock(side_effect=self._start)
        self.finish = Mock()
        self.cancel = Mock(side_effect=self._cancel)

    def _start(self, device=None):
        self.running = True
        if self.auto_ready and self.on_ready is not None:
            self.on_ready()

    def _cancel(self):
        self.running = False

    def partial(self, text):
        self.on_partial(text)

    def final(self, text):
        self.running = False
        self.on_final(text)


class FakeOutput:
    """An idempotent focused-field sink that can defer or reject a revision."""

    def __init__(self, target_hwnd, target_focus, *, on_interrupt=None, allowed_keys=()):
        self.target = (target_hwnd, target_focus)
        self.on_interrupt = on_interrupt
        self.allowed_keys = allowed_keys
        self.active = False
        self.text = ""
        self.blocked = False
        self.error = None
        self.mutations = []
        self.start = Mock(side_effect=self._start)
        self.update = Mock(side_effect=self._update)
        self.close = Mock(side_effect=self._close)

    def _start(self):
        self.active = True

    def _update(self, text):
        if self.error:
            raise RuntimeError(self.error)
        if not self.active:
            raise RuntimeError("Live output is no longer active")
        if self.blocked:
            return False
        if text != self.text:
            self.text = text
            self.mutations.append(text)
        return True

    def _close(self):
        self.active = False

    def interrupt(self, reason):
        self.active = False
        self.on_interrupt(reason)


class LiveAppFlowTests(unittest.TestCase):
    def setUp(self):
        # Written for the Polished/live modes and their old defaults; new installs now start in Flow.
        _legacy = patch.dict("voiceflow.storage.DEFAULT_SETTINGS", {"dictation_mode": "polished", "pause_seconds": 2.2})
        _legacy.start()
        self.addCleanup(_legacy.stop)
        temporary = tempfile.TemporaryDirectory(prefix="voiceflow-live-ui-test-")
        self.addCleanup(temporary.cleanup)
        self.recorder = Mock(duration=0.0, recording=False)
        self.engine = Mock()
        self.engine.local_ready.return_value = True
        self.cleaner = Mock()
        self.cleaner.local_ready.return_value = True
        self.wake = Mock(running=False)
        self.wake.ready.return_value = True
        self.recognizers = []
        self.outputs = []
        boundaries = [
            patch("voiceflow.app.AudioRecorder", return_value=self.recorder),
            patch("voiceflow.app.Transcriber", return_value=self.engine),
            patch("voiceflow.app.Cleaner", return_value=self.cleaner),
            patch("voiceflow.app.WakeListener", return_value=self.wake),
            patch("voiceflow.app.LiveRecognizer", side_effect=self._recognizer),
            patch("voiceflow.app.LiveOutput", side_effect=self._output),
            patch("voiceflow.app.FloatingMic"),
            patch("voiceflow.app.CtrlHold"),
            patch("voiceflow.app.Tray"),
            patch("voiceflow.app.Indicator"),
            patch("voiceflow.app.windows.Hotkeys"),
            patch("voiceflow.app.windows.type_text"),
            patch("voiceflow.app.windows.process_id", return_value=os.getpid() + 1),
            patch("voiceflow.app.windows.window_title", return_value="Scratch document"),
            patch("voiceflow.app.windows.foreground_window", return_value=123),
            patch("voiceflow.app.windows.current_focus", return_value=456),
            patch.object(App, "refresh_mics"),
            patch.object(App, "_start_hotkeys"),
            patch.object(App, "_start_background"),
            patch.dict(os.environ, {"OPENAI_API_KEY": ""}),
        ]
        for boundary in boundaries:
            boundary.start()
            self.addCleanup(boundary.stop)
        from voiceflow import windows
        self.type_text = windows.type_text
        self.app = App(data_dir=Path(temporary.name), background=True)
        self.addCleanup(self._destroy_app)
        self.app.settings.update(dictation_mode="live", keep_history=True,
                                 wake_enabled=False, auto_stop=False)

    def _recognizer(self, *args, **kwargs):
        recognizer = FakeRecognizer(*args, **kwargs)
        self.recognizers.append(recognizer)
        return recognizer

    def _output(self, *args, **kwargs):
        output = FakeOutput(*args, **kwargs)
        self.outputs.append(output)
        return output

    def _destroy_app(self):
        self.app.closed = True
        try:
            for identifier in self.app.tk.splitlist(self.app.tk.call("after", "info")):
                self.app.after_cancel(identifier)
            if self.app.winfo_exists():
                tk.Tk.destroy(self.app)
        except tk.TclError:
            pass

    def _start(self):
        self.app.toggle(True, (123, 456))
        self.app._poll()  # Deliver the normal worker-ready notification.
        self.assertEqual(self.app.state, "listening")
        self.assertEqual(self.outputs[-1].target, (123, 456))
        return self.recognizers[-1], self.outputs[-1]

    def _tick(self):
        self.app._poll()
        self.app._animate()

    def _assert_no_batch_pipeline(self):
        self.recorder.start.assert_not_called()
        self.engine.transcribe.assert_not_called()
        self.cleaner.cleanup.assert_not_called()
        self.type_text.assert_not_called()

    def test_partial_is_inserted_while_listening_without_whisper_or_cleanup(self):
        self.app.settings.update(provider="cloud", cleanup_mode="cloud")
        with patch.object(self.app, "_api_key", side_effect=AssertionError("Live is local")):
            recognizer, output = self._start()
            recognizer.partial("words while speaking")
            self._tick()
        self.assertEqual(output.text, "words while speaking")
        self.assertEqual(self.app.state, "listening")
        self.assertEqual(self.app.wm_state(), "withdrawn")
        self.assertEqual(self.app.store.load_history(), [])
        self._assert_no_batch_pipeline()

    def test_duplicate_partials_and_final_do_not_repeat_text_or_history(self):
        recognizer, output = self._start()
        for text in ("hello", "hello", "hello world", "hello world"):
            recognizer.partial(text)
            self._tick()
        self.app.stop_recording()
        recognizer.finish.assert_called_once()
        recognizer.final("hello world")
        self._tick()
        recognizer.final("hello world")
        self._tick()
        self.assertEqual(output.mutations, ["hello", "hello world"])
        self.assertEqual(self.app.state, "idle")
        self.assertEqual(self.app.last_text, "hello world")
        history = self.app.store.load_history()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["text"], "hello world")
        self._assert_no_batch_pipeline()

    def test_cancel_keeps_inserted_text_and_discards_all_late_callbacks(self):
        recognizer, output = self._start()
        recognizer.partial("already inserted")
        self._tick()
        self.app.cancel()
        history = self.app.store.load_history()
        last_text = self.app.last_text
        recognizer.partial("late partial must be ignored")
        recognizer.final("late final must be ignored")
        recognizer.on_error("late failure must be ignored")
        self._tick()
        self.assertEqual(output.text, "already inserted")
        self.assertEqual(output.mutations, ["already inserted"])
        self.assertFalse(output.active)
        recognizer.cancel.assert_called()
        self.assertEqual(self.app.state, "idle")
        self.assertEqual(self.app.last_text, last_text)
        self.assertEqual(self.app.store.load_history(), history)
        self._assert_no_batch_pipeline()

    def test_old_session_callbacks_cannot_modify_or_stop_new_session(self):
        old_recognizer, old_output = self._start()
        self.app.cancel()
        recognizer, output = self._start()
        old_recognizer.partial("old partial")
        old_recognizer.final("old final")
        old_recognizer.on_error("old error")
        self._tick()
        self.assertEqual(self.app.state, "listening")
        self.assertEqual(output.text, "")
        self.assertEqual(old_output.text, "")
        recognizer.cancel.assert_not_called()
        recognizer.partial("new session")
        self._tick()
        self.assertEqual(output.text, "new session")

    def test_stale_level_callback_cannot_restart_silence_timer_for_new_session(self):
        old_recognizer, _ = self._start()
        self.app.cancel()
        recognizer, _ = self._start()
        self.assertFalse(self.app._speech_seen)
        before = self.app._last_voice_at
        old_recognizer.on_level(0.2)
        self._tick()
        self.assertFalse(self.app._speech_seen)
        self.assertEqual(self.app._last_voice_at, before)
        recognizer.on_level(0.2)
        self._tick()
        self.assertTrue(self.app._speech_seen)

    def test_focus_or_manual_interruption_stops_before_queued_speech_can_type(self):
        for reason in ("The focused field changed", "Keyboard or pointer input detected"):
            with self.subTest(reason=reason):
                recognizer, output = self._start()
                recognizer.partial("keep this")
                self._tick()
                # A speech event can already be queued when a hook invalidates
                # the sink. The queued text must not beat the interruption.
                recognizer.partial("must not replace this")
                output.interrupt(reason)
                self._tick()
                self.assertEqual(output.text, "keep this")
                self.assertFalse(output.active)
                self.assertEqual(self.app.state, "idle")
                recognizer.cancel.assert_called()
        self._assert_no_batch_pipeline()

    def test_output_failure_stops_capture_and_ignores_later_result(self):
        recognizer, output = self._start()
        recognizer.partial("successful text")
        self._tick()
        output.error = "The focused field changed"
        recognizer.partial("unsafe revision")
        self._tick()
        recognizer.final("late final")
        self._tick()
        self.assertEqual(output.text, "successful text")
        self.assertEqual(self.app.state, "idle")
        self.assertFalse(output.active)
        recognizer.cancel.assert_called()
        self._assert_no_batch_pipeline()

    def test_ctrl_hold_starts_once_and_speech_pause_finishes_with_auto_stop_disabled(self):
        self.app.settings.update(hold_ctrl=True, auto_stop=False)
        with patch("voiceflow.app.time.monotonic", return_value=100.0):
            self.app.events.put(("ctrl_hold", (123, 456)))
            self.app.events.put(("ctrl_hold", (123, 456)))
            self.app._poll()
            recognizer = self.recognizers[-1]
            recognizer.on_level(0.1)
            self.app._poll()
        self.assertEqual(self.app.state, "listening")
        self.assertTrue(self.app._auto_finish)
        recognizer.start.assert_called_once()
        recognizer.finish.assert_not_called()
        with patch("voiceflow.app.time.monotonic", return_value=102.21):
            self.app._animate()
        recognizer.finish.assert_called_once()
        self._assert_no_batch_pipeline()

    def test_f9_respects_disabled_auto_stop_until_explicit_stop(self):
        recognizer, _ = self._start()
        with patch("voiceflow.app.time.monotonic", return_value=100.0):
            recognizer.on_level(0.1)
            self.app._poll()
        with patch("voiceflow.app.time.monotonic", return_value=110.0):
            self.app._animate()
        recognizer.finish.assert_not_called()
        self.assertEqual(self.app.state, "listening")
        self.app.stop_recording()
        recognizer.finish.assert_called_once()

    def test_ctrl_hold_without_speech_cancels_after_eight_seconds(self):
        with patch("voiceflow.app.time.monotonic", return_value=100.0):
            self.app.events.put(("ctrl_hold", (123, 456)))
            self.app._poll()
        recognizer = self.recognizers[-1]
        with patch("voiceflow.app.time.monotonic", return_value=108.01):
            self.app._animate()
        recognizer.cancel.assert_called()
        recognizer.finish.assert_not_called()
        self.assertEqual(self.app.state, "idle")
        self.assertEqual(self.app.store.load_history(), [])

    def test_modifier_deferred_partial_flushes_without_another_speech_event(self):
        recognizer, output = self._start()
        output.blocked = True
        recognizer.partial("pending while Ctrl is held")
        self._tick()
        self.assertEqual(output.text, "")
        self.assertEqual(self.app.state, "listening")
        output.blocked = False
        self._tick()
        self.assertEqual(output.text, "pending while Ctrl is held")
        self.assertEqual(output.mutations, ["pending while Ctrl is held"])

    def test_modifier_deferred_revisions_flush_only_the_latest_cumulative_text(self):
        recognizer, output = self._start()
        output.blocked = True
        for text in ("write a", "write the", "write the correct sentence"):
            recognizer.partial(text)
            self._tick()
        self.assertEqual(output.text, "")
        output.blocked = False
        self._tick()
        self.assertEqual(output.mutations, ["write the correct sentence"])

    def test_final_waits_for_modifier_release_then_saves_exact_inserted_text(self):
        recognizer, output = self._start()
        output.blocked = True
        recognizer.partial("complete words")
        self._tick()
        self.app.stop_recording()
        recognizer.final("complete words")
        self._tick()
        self.assertEqual(output.text, "")
        self.assertEqual(self.app.store.load_history(), [])
        output.blocked = False
        self._tick()
        self.assertEqual(output.text, "complete words")
        self.assertEqual(output.mutations, ["complete words"])
        self.assertEqual(self.app.last_text, "complete words")
        self.assertEqual(self.app.store.load_history()[0]["text"], "complete words")
        self.assertEqual(self.app.state, "idle")
        self._assert_no_batch_pipeline()

    def test_cancelling_pending_final_never_flushes_into_field(self):
        recognizer, output = self._start()
        output.blocked = True
        self.app.stop_recording()
        recognizer.final("cancel before release")
        self._tick()
        self.app.cancel()
        output.blocked = False
        self._tick()
        self.assertEqual(output.text, "")
        self.assertEqual(output.mutations, [])
        self.assertEqual(self.app.state, "idle")
        self.assertEqual(self.app.store.load_history(), [])

    def test_quit_invalidates_callbacks_closes_output_and_cancels_capture(self):
        recognizer, output = self._start()
        recognizer.partial("before quitting")
        self._tick()
        with patch.object(self.app, "destroy") as destroy:
            self.app._quit()
        self.assertTrue(self.app.closed)
        self.assertFalse(output.active)
        recognizer.cancel.assert_called()
        self.wake.stop.assert_called()
        self.cleaner.close.assert_called_once()
        destroy.assert_called_once()
        recognizer.partial("after quit")
        recognizer.final("after quit")
        self.app._poll()
        self.assertEqual(output.text, "before quitting")
        self._assert_no_batch_pipeline()

    def test_settings_cannot_change_live_mode_during_operation(self):
        before = dict(self.app.settings)
        self.app.dictation_mode_var.set("polished")
        with patch.object(self.app.store, "save_settings") as save:
            for state in ("listening", "transcribing", "preparing"):
                with self.subTest(state=state):
                    self.app.state = state
                    self.app.save_settings()
                    self.assertEqual(self.app.settings, before)
            save.assert_not_called()

    def test_missing_live_model_does_not_open_microphone_or_output(self):
        factory = self._recognizer

        def unavailable(*args, **kwargs):
            recognizer = factory(*args, **kwargs)
            recognizer.ready.return_value = False
            return recognizer

        with patch("voiceflow.app.LiveRecognizer", side_effect=unavailable):
            self.app.toggle(True, (123, 456))
        self.assertEqual(self.app.state, "idle")
        self.recognizers[-1].start.assert_not_called()
        for output in self.outputs:
            output.start.assert_not_called()
        self._assert_no_batch_pipeline()

    def test_non_english_live_selection_does_not_open_microphone(self):
        self.app.settings["language"] = "hi"
        self.app.toggle(True, (123, 456))
        self.assertEqual(self.app.state, "idle")
        for recognizer in self.recognizers:
            recognizer.start.assert_not_called()
        for output in self.outputs:
            output.start.assert_not_called()
        self._assert_no_batch_pipeline()

    def test_output_guard_must_start_successfully_before_microphone_opens(self):
        factory = self._output

        def unavailable(*args, **kwargs):
            output = factory(*args, **kwargs)
            output.start.side_effect = RuntimeError("Cannot watch the destination field")
            return output

        with patch("voiceflow.app.LiveOutput", side_effect=unavailable):
            self.app.toggle(True, (123, 456))
        self.assertEqual(self.app.state, "idle")
        self.recognizers[-1].start.assert_not_called()
        self.recognizers[-1].cancel.assert_called()
        self.outputs[-1].close.assert_called()
        self._assert_no_batch_pipeline()

    def test_failed_recognizer_shutdown_blocks_new_capture_and_wake_restart(self):
        recognizer, output = self._start()
        recognizer.cancel.side_effect = RuntimeError("The microphone worker did not stop")
        self.app.cancel()
        self.assertFalse(output.active)
        self.assertEqual(self.app.state, "idle")
        self.wake.start.reset_mock()
        self.app.settings.update(wake_enabled=True, dictation_mode="polished")
        self.app._sync_wake()
        self.app.toggle(True, (123, 456))
        self.wake.start.assert_not_called()
        self.recorder.start.assert_not_called()
        self.assertEqual(len(self.recognizers), 1)
        self.assertEqual(self.app.state, "idle")

    def _delayed_recognizer(self, *args, **kwargs):
        recognizer = self._recognizer(*args, **kwargs)
        recognizer.auto_ready = False
        return recognizer

    def test_startup_does_not_show_listening_until_microphone_is_ready(self):
        with patch("voiceflow.app.LiveRecognizer", side_effect=self._delayed_recognizer), \
                patch.object(self.app, "_hud") as hud:
            recognizer, _ = self._start()
            self.assertFalse(self.app._live_ready)
            self.assertIn("Getting microphone ready", self.app.status_label.cget("text"))
            startup_titles = [str(call.args[0]).lower() for call in hud.call_args_list]
            self.assertFalse(any("listening" in title for title in startup_titles))
            self.assertFalse(any("live typing" in title for title in startup_titles))
            self.assertTrue(any("getting microphone ready" in title for title in startup_titles))
            hud.reset_mock()
            recognizer.on_ready()
            self.app._poll()
            self.assertTrue(self.app._live_ready)
            self.assertEqual(self.app.state, "listening")
            self.assertNotIn("Getting microphone ready", self.app.status_label.cget("text"))
            self.assertTrue(hud.called)

    def test_no_speech_timeout_starts_when_microphone_becomes_ready(self):
        self.app.settings["auto_stop"] = True
        with patch("voiceflow.app.LiveRecognizer", side_effect=self._delayed_recognizer), \
                patch("voiceflow.app.time.monotonic", return_value=100.0):
            recognizer, _ = self._start()
        with patch("voiceflow.app.time.monotonic", return_value=500.0):
            self.app._animate()
            recognizer.cancel.assert_not_called()
            self.assertEqual(self.app.state, "listening")
            recognizer.on_ready()
            self.app._poll()
        self.assertEqual(self.app._recording_started, 500.0)
        with patch("voiceflow.app.time.monotonic", return_value=507.99):
            self.app._animate()
        recognizer.cancel.assert_not_called()
        with patch("voiceflow.app.time.monotonic", return_value=508.01):
            self.app._animate()
        recognizer.cancel.assert_called_once()
        self.assertEqual(self.app.state, "idle")

    def test_old_ready_callback_cannot_ready_or_reset_new_session(self):
        with patch("voiceflow.app.LiveRecognizer", side_effect=self._delayed_recognizer):
            old_recognizer, _ = self._start()
            self.app.cancel()
            recognizer, _ = self._start()
            before = self.app._recording_started
            status = self.app.status_label.cget("text")
            old_recognizer.on_ready()
            self.app._poll()
            self.assertFalse(self.app._live_ready)
            self.assertEqual(self.app._recording_started, before)
            self.assertEqual(self.app.status_label.cget("text"), status)
            recognizer.on_ready()
            self.app._poll()
            self.assertTrue(self.app._live_ready)

    def test_ready_after_stop_does_not_resume_listening_or_restart_timers(self):
        with patch("voiceflow.app.LiveRecognizer", side_effect=self._delayed_recognizer):
            recognizer, _ = self._start()
            self.app.stop_recording()
            before = self.app._recording_started
            status = self.app.status_label.cget("text")
            recognizer.on_ready()
            self.app._poll()
        self.assertEqual(self.app.state, "transcribing")
        self.assertFalse(self.app._live_ready)
        self.assertEqual(self.app._recording_started, before)
        self.assertEqual(self.app.status_label.cget("text"), status)
        recognizer.finish.assert_called_once()


if __name__ == "__main__":
    unittest.main()
