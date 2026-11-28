"""Ctrl-hold integration checks; no real keyboard hook, microphone or model."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from voiceflow.app import App


class CtrlHoldFlowTests(unittest.TestCase):
    def setUp(self):
        # Written for the Polished/live modes and their old defaults; new installs now start in Flow.
        _legacy = patch.dict("voiceflow.storage.DEFAULT_SETTINGS", {"dictation_mode": "polished", "pause_seconds": 2.2})
        _legacy.start()
        self.addCleanup(_legacy.stop)
        temporary = tempfile.TemporaryDirectory(prefix="voiceflow-ctrl-ui-test-")
        self.addCleanup(temporary.cleanup)
        self.recorder = Mock(duration=0.0, recording=False)
        self.recorder.stop.return_value = b"test-audio-never-decoded"
        self.engine = Mock()
        self.engine.local_ready.return_value = True
        self.cleaner = Mock()
        self.cleaner.local_ready.return_value = True
        self.wake = Mock(running=False)
        self.wake.ready.return_value = True
        self.controller = Mock(error=None)
        self.mic = Mock()
        boundaries = [
            patch("voiceflow.app.AudioRecorder", return_value=self.recorder),
            patch("voiceflow.app.Transcriber", return_value=self.engine),
            patch("voiceflow.app.Cleaner", return_value=self.cleaner),
            patch("voiceflow.app.WakeListener", return_value=self.wake),
            patch("voiceflow.app.FloatingMic", return_value=self.mic),
            patch("voiceflow.app.CtrlHold", return_value=self.controller),
            patch("voiceflow.app.Tray"), patch("voiceflow.app.Indicator"),
            patch("voiceflow.app.windows.Hotkeys"),
            patch("voiceflow.app.windows.type_text"),
            patch("voiceflow.app.windows.process_id", return_value=os.getpid() + 1),
            patch("voiceflow.app.windows.window_title", return_value="Scratch document"),
            patch("voiceflow.app.windows.foreground_window", return_value=123),
            patch("voiceflow.app.windows.current_focus", return_value=456),
            patch.object(App, "refresh_mics"),
            patch.object(App, "_start_background"),
            patch.dict(os.environ, {"OPENAI_API_KEY": ""}),
        ]
        for boundary in boundaries:
            boundary.start()
            self.addCleanup(boundary.stop)
        from voiceflow import app as app_module, windows
        self.module = app_module
        self.windows = windows
        self.app = App(data_dir=Path(temporary.name), background=True)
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

    def _install_controller(self):
        self.app.settings["hold_ctrl"] = True
        self.app._sync_ctrl_hold()
        self.assertIs(self.app.ctrl_hold, self.controller)
        return self.module.CtrlHold.call_args.args[0]

    def test_new_profiles_enable_ctrl_hold_without_starting_a_hook_in_constructor(self):
        self.assertTrue(self.app.settings["hold_ctrl"])
        self.assertIsNone(self.app.ctrl_hold)
        self.controller.start.assert_not_called()

    def test_control_setup_starts_once_and_disabling_stops_it(self):
        self.app.settings.update(hold_ctrl=True, floating_mic=False, wake_enabled=False)
        self.app._apply_controls()
        self.app._apply_controls()
        self.controller.start.assert_called_once()
        self.assertIs(self.app.ctrl_hold, self.controller)
        self.app.settings["hold_ctrl"] = False
        self.app._apply_controls()
        self.controller.stop.assert_called_once()
        self.assertIsNone(self.app.ctrl_hold)

    def test_closed_app_does_not_install_or_restart_a_controller(self):
        self.app.closed = True
        self.app._sync_ctrl_hold()
        self.module.CtrlHold.assert_not_called()
        self.controller.start.assert_not_called()

    def test_hold_captures_destination_at_callback_and_keeps_main_window_hidden(self):
        callback = self._install_controller()
        self.app.settings["auto_stop"] = False
        callback()
        # Focus can change before Tk drains the queue. Keep the original target;
        # the existing insertion guard will refuse to type into a changed field.
        self.windows.foreground_window.return_value = 987
        self.windows.current_focus.return_value = 654
        with patch.object(self.app, "show_window") as show:
            self.app._poll()
        self.recorder.start.assert_called_once_with(device=None)
        self.assertEqual((self.app.target, self.app.target_focus), (123, 456))
        self.assertEqual(self.app.state, "listening")
        self.assertTrue(self.app._auto_finish)
        self.assertEqual(self.app.wm_state(), "withdrawn")
        show.assert_not_called()

    def test_duplicate_queued_holds_never_stop_the_new_recording(self):
        self.app.settings.update(hold_ctrl=True, auto_stop=False)
        self.app.events.put(("ctrl_hold", (123, 456)))
        self.app.events.put(("ctrl_hold", (123, 456)))
        self.app._poll()
        self.recorder.start.assert_called_once()
        self.recorder.stop.assert_not_called()
        self.assertEqual(self.app.state, "listening")
        self.assertTrue(self.app._auto_finish)

    def test_queued_events_ignored_when_disabled_or_busy(self):
        with patch.object(self.app, "toggle") as toggle:
            for enabled, state in ((False, "idle"), (True, "listening"),
                                   (True, "transcribing"), (True, "preparing")):
                with self.subTest(enabled=enabled, state=state):
                    self.app.settings["hold_ctrl"] = enabled
                    self.app.state = state
                    self.app.events.put(("ctrl_hold", (123, 456)))
                    self.app._poll()
            toggle.assert_not_called()
        self.recorder.start.assert_not_called()
        self.recorder.stop.assert_not_called()

    def test_disabled_or_busy_callback_does_not_capture_focus_or_enqueue(self):
        callback = self._install_controller()
        for enabled, state, closed in ((False, "idle", False), (True, "listening", False),
                                        (True, "transcribing", False), (True, "preparing", False),
                                        (True, "idle", True)):
            with self.subTest(enabled=enabled, state=state, closed=closed):
                self.app.settings["hold_ctrl"] = enabled
                self.app.state, self.app.closed = state, closed
                callback()
                self.assertTrue(self.app.events.empty())
        self.windows.foreground_window.assert_not_called()
        self.windows.current_focus.assert_not_called()

    def test_busy_hold_cannot_start_after_an_already_queued_completion(self):
        callback = self._install_controller()
        self.app.state = "transcribing"
        self.app.target, self.app.target_focus = 123, 456
        self.app.recording_settings = dict(self.app.settings)
        self.app.events.put(("transcribed", "A completed dictation."))
        callback()  # Fired while busy, even though completion is waiting for Tk.
        self.app._poll()
        self.windows.type_text.assert_called_once_with("A completed dictation.", 123, 456)
        self.recorder.start.assert_not_called()
        self.assertEqual(self.app.state, "idle")

    def test_disabling_after_enqueue_prevents_recording(self):
        callback = self._install_controller()
        callback()
        self.app.settings["hold_ctrl"] = False
        self.app._poll()
        self.recorder.start.assert_not_called()
        self.assertEqual(self.app.state, "idle")

    def test_failed_speech_preflight_does_not_enable_auto_finish(self):
        self.engine.local_ready.return_value = False
        self.app.settings.update(hold_ctrl=True, auto_stop=False)
        self.app._auto_finish = False
        self.app.events.put(("ctrl_hold", (123, 456)))
        self.app._poll()
        self.recorder.start.assert_not_called()
        self.assertEqual(self.app.state, "idle")
        self.assertFalse(self.app._auto_finish)

    def test_hold_in_own_settings_never_records(self):
        self.windows.process_id.return_value = os.getpid()
        self.app.settings["hold_ctrl"] = True
        self.app.events.put(("ctrl_hold", (123, 456)))
        self.app._poll()
        self.recorder.start.assert_not_called()
        self.assertEqual(self.app.state, "idle")

    def test_hold_recording_finishes_after_speech_pause_even_when_auto_stop_is_off(self):
        self.app.settings.update(hold_ctrl=True, auto_stop=False)
        with patch("voiceflow.app.time.monotonic", return_value=100.0):
            self.app.events.put(("ctrl_hold", (123, 456)))
            self.app._poll()
        with patch.object(self.app, "stop_recording") as finish:
            with patch("voiceflow.app.time.monotonic", return_value=101.0):
                self.app._level(0.05)
            with patch("voiceflow.app.time.monotonic", return_value=103.0):
                self.app._animate()
            finish.assert_not_called()
            with patch("voiceflow.app.time.monotonic", return_value=103.3):
                self.app._animate()
            finish.assert_called_once()

    def test_f9_toggle_still_starts_and_stops_without_forcing_auto_finish(self):
        self.app.settings.update(hold_ctrl=False, auto_stop=False)
        self.app.events.put(("toggle", (123, 456)))
        self.app._poll()
        self.recorder.start.assert_called_once()
        self.assertEqual(self.app.state, "listening")
        self.assertFalse(self.app._auto_finish)
        with patch.object(self.app, "_transcribe") as transcribe:
            self.app.events.put(("toggle", (123, 456)))
            self.app._poll()
        self.recorder.stop.assert_called_once()
        transcribe.assert_called_once()

    def test_optional_hook_start_failure_keeps_other_controls_available(self):
        self.controller.start.side_effect = RuntimeError("Hook unavailable")
        self.app.settings.update(hold_ctrl=True, floating_mic=True, wake_enabled=True)
        self.app._apply_controls()
        self.controller.stop.assert_called_once()
        self.assertIsNone(self.app.ctrl_hold)
        self.assertTrue(self.app.settings["hold_ctrl"])
        self.assertIn("F9", self.app.ctrl_hold_error)
        self.mic.show.assert_called_once()
        self.wake.start.assert_called_once_with(device=None)

    def test_optional_hook_constructor_failure_keeps_other_controls_available(self):
        self.module.CtrlHold.side_effect = RuntimeError("Hook library unavailable")
        self.app.settings.update(hold_ctrl=True, floating_mic=True, wake_enabled=True)
        self.app._apply_controls()
        self.assertIsNone(self.app.ctrl_hold)
        self.assertIn("F9", self.app.ctrl_hold_error)
        self.mic.show.assert_called_once()
        self.wake.start.assert_called_once_with(device=None)

    def test_disable_stop_failure_blocks_holds_and_keeps_other_controls_available(self):
        callback = self._install_controller()
        self.controller.stop.side_effect = RuntimeError("Hook thread is still closing")
        self.app.settings.update(hold_ctrl=False, floating_mic=True, wake_enabled=True)
        self.app._apply_controls()
        self.assertIs(self.app.ctrl_hold, self.controller)  # Retained for shutdown retry.
        self.assertIn("still closing", self.app.ctrl_hold_error)
        self.assertNotIn("Hold Ctrl", self.app._activation_hint())
        self.assertNotIn("Hold Ctrl", self.app.shortcut_label.cget("text"))
        callback()
        self.assertTrue(self.app.events.empty())
        self.mic.show.assert_called_once()
        self.wake.start.assert_called_once_with(device=None)
        self.recorder.start.assert_not_called()

    def test_quit_stops_controller_even_when_it_reports_a_cleanup_failure(self):
        self.app.ctrl_hold = self.controller
        self.controller.stop.side_effect = RuntimeError("Hook already closed")
        with patch.object(self.app, "destroy") as destroy:
            self.app._quit()
        self.controller.stop.assert_called_once()
        self.wake.stop.assert_called_once()
        self.recorder.cancel.assert_called_once()
        self.cleaner.close.assert_called_once()
        destroy.assert_called_once()
        self.assertTrue(self.app.closed)
        self.assertTrue(self.app._cancel_event.is_set())

    def test_runtime_error_reports_fallback_and_blocks_queued_and_new_holds(self):
        callback = self._install_controller()
        callback()  # A healthy event already waiting in the Tk queue.
        self.controller.error = "Keyboard listener stopped unexpectedly"
        with patch.object(self.app, "_hud") as hud:
            self.app._check_instance()
            self.app._check_instance()  # Status checks must not repeatedly restart or notify.
        self.assertIn("stopped unexpectedly", self.app.ctrl_hold_error)
        self.assertIn("Save AI & controls", self.app.intelligence_status.cget("text"))
        self.assertEqual(self.app.shortcut_label.cget("text"), "F9")
        self.assertFalse(self.app._ctrl_hold_available())
        self.assertNotIn("Hold Ctrl", self.app._activation_hint())
        callback()
        self.app._poll()
        self.recorder.start.assert_not_called()
        self.assertEqual(self.app.state, "idle")
        self.module.CtrlHold.assert_called_once()
        self.controller.start.assert_called_once()
        self.controller.stop.assert_not_called()
        hud.assert_called_once()

    def test_saving_controls_replaces_failed_controller_and_restores_activation(self):
        self._install_controller()
        self.controller.error = "Keyboard listener stopped unexpectedly"
        self.app._check_ctrl_hold()
        replacement = Mock(error=None)
        self.module.CtrlHold.return_value = replacement
        self.app.hold_ctrl_var.set(True)
        self.app.save_intelligence()
        self.controller.stop.assert_called_once()
        replacement.start.assert_called_once()
        self.assertIs(self.app.ctrl_hold, replacement)
        self.assertEqual(self.app.ctrl_hold_error, "")
        self.assertTrue(self.app._ctrl_hold_available())
        self.assertIn("Hold Ctrl", self.app._activation_hint())
        self.assertTrue(self.app.store.load_settings()["hold_ctrl"])
        self.module.CtrlHold.call_args.args[0]()
        self.app._poll()
        self.recorder.start.assert_called_once_with(device=None)
        self.assertEqual(self.app.state, "listening")
        self.assertTrue(self.app._auto_finish)


if __name__ == "__main__":
    unittest.main()
