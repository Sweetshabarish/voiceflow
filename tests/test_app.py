"""UI lifecycle checks with real Tk widgets and mocked device/network boundaries."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from voiceflow.app import App


class AppLifecycleTests(unittest.TestCase):
    def setUp(self):
        # Written for the Polished/live modes and their old defaults; new installs now start in Flow.
        _legacy = patch.dict("voiceflow.storage.DEFAULT_SETTINGS", {"dictation_mode": "polished", "pause_seconds": 2.2})
        _legacy.start()
        self.addCleanup(_legacy.stop)
        self.temporary = tempfile.TemporaryDirectory(prefix="voiceflow-ui-test-")
        self.addCleanup(self.temporary.cleanup)
        self.recorder = Mock(duration=0.0)
        self.engine = Mock()
        self.engine.local_ready.return_value = True
        self.patches = [
            patch("voiceflow.app.AudioRecorder", return_value=self.recorder),
            patch("voiceflow.app.Transcriber", return_value=self.engine),
            patch("voiceflow.app.CtrlHold"),
            patch.object(App, "refresh_mics"),
            patch.object(App, "_start_hotkeys"),
            patch.object(App, "_start_background"),
            patch("voiceflow.app.windows.type_text"),
            patch.dict(os.environ, {"OPENAI_API_KEY": ""}),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        from voiceflow import windows
        self.type_text = windows.type_text
        self.app = App(data_dir=Path(self.temporary.name))
        self.app.withdraw()
        self.addCleanup(self._destroy_app)
        self.app.recording_settings = dict(self.app.settings)

    def _destroy_app(self):
        self.app.closed = True
        for identifier in self.app.tk.splitlist(self.app.tk.call("after", "info")):
            self.app.after_cancel(identifier)
        self.app.destroy()

    def test_cancelled_transcription_result_never_types_or_enters_history(self):
        self.app.state = "transcribing"
        self.app.target, self.app.target_focus = 123, 456
        self.app.last_audio = b"recording"
        self.app.last_text = "previous completed transcript"
        self.app.cancel()
        self.assertEqual(self.app.state, "transcribing")
        self.app.events.put(("transcribed", "discard this result"))
        self.app._poll()
        self.assertEqual(self.app.state, "idle")
        self.assertIsNone(self.app.last_audio)
        self.assertEqual(self.app.last_text, "previous completed transcript")
        self.assertEqual(self.app.store.load_history(), [])
        self.type_text.assert_not_called()

    def test_cancelled_transcription_error_does_not_restore_retry_audio(self):
        self.app.state = "transcribing"
        self.app.last_audio = b"recording"
        self.app.cancel()
        self.app.events.put(("transcription_error", "an error after cancellation"))
        self.app._poll()
        self.assertEqual(self.app.state, "idle")
        self.assertIsNone(self.app.last_audio)
        self.assertEqual(str(self.app.retry_btn.cget("state")), "disabled")
        self.type_text.assert_not_called()

    def test_cancelling_recording_discards_audio_without_transcribing(self):
        self.app.state = "listening"
        self.app.last_audio = b"recording"
        self.app.cancel()
        self.recorder.cancel.assert_called_once()
        self.engine.transcribe.assert_not_called()
        self.assertEqual(self.app.state, "idle")
        self.assertIsNone(self.app.last_audio)
        self.type_text.assert_not_called()

    def test_focus_failure_keeps_result_for_insert_shortcut(self):
        self.app.state = "transcribing"
        self.app.target, self.app.target_focus = 123, 456
        self.type_text.side_effect = RuntimeError("The focused field changed.")
        self.app._complete("  A useful transcript.  ")
        self.type_text.assert_called_once_with("A useful transcript.", 123, 456)
        self.assertEqual(self.app.last_text, "A useful transcript.")
        self.assertEqual(self.app.transcript.get("1.0", "end-1c"), "A useful transcript.")
        self.assertEqual(self.app.store.load_history()[0]["text"], "A useful transcript.")
        self.assertIn("Ctrl+Alt+V inserts the full transcript", self.app.notice.cget("text"))
        self.assertEqual((self.app.target, self.app.target_focus), (0, 0))

    def test_retry_uses_current_settings_but_clears_the_old_destination(self):
        self.app.last_audio = b"failed recording"
        self.app.target, self.app.target_focus = 123, 456
        self.app.recording_settings = dict(self.app.settings, provider="cloud")
        self.app.settings["provider"] = "local"
        with patch.object(self.app, "_transcribe") as transcribe:
            self.app.retry()
        transcribe.assert_called_once_with()
        self.assertEqual((self.app.target, self.app.target_focus), (0, 0))
        self.assertEqual(self.app.recording_settings["provider"], "local")
        self.assertEqual(self.app.last_audio, b"failed recording")
        self.type_text.assert_not_called()

    def test_cloud_preflight_requires_key_before_opening_microphone(self):
        self.app.settings["provider"] = "cloud"
        with patch.object(self.app, "_api_key", return_value=""):
            self.app.toggle(global_trigger=True, target=(123, 456))
        self.recorder.start.assert_not_called()
        self.engine.transcribe.assert_not_called()
        self.assertEqual(self.app.state, "idle")
        self.assertIn("API key", self.app.settings_status.cget("text"))

    def test_local_preflight_requires_ready_model_before_opening_microphone(self):
        self.engine.local_ready.return_value = False
        self.app.toggle()
        self.recorder.start.assert_not_called()
        self.assertEqual(self.app.state, "idle")
        self.assertIn("Download", self.app.settings_status.cget("text"))

    def test_settings_cannot_change_provider_or_key_during_operation(self):
        before = dict(self.app.settings)
        self.app.provider_var.set("cloud")
        self.app.key_var.set("test-key-not-for-network")
        with patch.object(self.app.store, "save_settings") as save_settings, \
                patch.object(self.app.store, "save_api_key") as save_key:
            for state in ("listening", "transcribing", "preparing"):
                with self.subTest(state=state):
                    self.app.state = state
                    self.app.save_settings()
                    self.assertEqual(self.app.settings, before)
                    self.assertIn("Finish", self.app.settings_status.cget("text"))
            save_settings.assert_not_called()
            save_key.assert_not_called()

    def test_model_ready_returns_to_idle_without_unsaved_model_switch(self):
        self.app.state = "preparing"
        self.app.model_var.set("small")
        self.app.events.put(("model_ready", "small"))
        self.app._poll()
        self.assertEqual(self.app.state, "idle")
        self.assertEqual(self.app.settings["local_model"], "base")
        self.assertIn("small", self.app.model_status.cget("text"))
        self.assertIn("Save settings", self.app.settings_status.cget("text"))
        self.assertEqual(str(self.app.download_btn.cget("state")), "normal")

    def test_background_launch_does_not_map_main_window(self):
        self.app.update_idletasks()
        self.assertEqual(self.app.wm_state(), "withdrawn")

    def test_close_hides_settings_without_stopping_dictation(self):
        self.app.tray = Mock(available=True)
        self.app.hotkeys = Mock()
        self.app.show_window("settings")
        self.app._close()
        self.assertFalse(self.app.closed)
        self.assertEqual(self.app.wm_state(), "withdrawn")
        self.app.hotkeys.stop.assert_not_called()
        self.app.tray.stop.assert_not_called()

    def test_background_success_types_directly_without_opening_window(self):
        self.app.state = "transcribing"
        self.app.target, self.app.target_focus = 123, 456
        self.app.settings["auto_type"] = False  # Old preference cannot restore preview mode.
        with patch.object(self.app, "show_window") as show:
            self.app._complete("This goes into my document.")
        self.type_text.assert_called_once_with("This goes into my document.", 123, 456)
        show.assert_not_called()
        self.assertEqual(self.app.wm_state(), "withdrawn")

    def test_insert_last_uses_new_field_without_copying(self):
        self.app.last_text = "Recovered without copying."
        with patch("voiceflow.app.windows.process_id", return_value=os.getpid() + 1), \
                patch.object(self.app, "clipboard_append") as clipboard:
            self.app.insert_last((789, 101))
        self.type_text.assert_called_once_with("Recovered without copying.", 789, 101)
        clipboard.assert_not_called()

    def test_shortcut_in_own_settings_does_not_record_preview(self):
        with patch("voiceflow.app.windows.process_id", return_value=os.getpid()):
            self.app.toggle(True, (123, 456))
        self.recorder.start.assert_not_called()

    def test_tray_or_indicator_failure_does_not_lose_transcript(self):
        self.app.tray = Mock()
        self.app.tray.update.side_effect = RuntimeError("Explorer restarted")
        self.app.indicator = Mock()
        self.app.indicator.show.side_effect = RuntimeError("Overlay unavailable")
        self.app.target, self.app.target_focus = 123, 456
        self.app._complete("Still inserted.")
        self.type_text.assert_called_once_with("Still inserted.", 123, 456)

    def test_global_shortcut_keeps_destination_and_main_window_hidden(self):
        with patch("voiceflow.app.windows.process_id", return_value=os.getpid() + 1), \
                patch("voiceflow.app.windows.window_title", return_value="Test document"):
            self.app.toggle(True, (123, 456))
        self.assertEqual((self.app.target, self.app.target_focus), (123, 456))
        self.assertEqual(self.app.state, "listening")
        self.recorder.start.assert_called_once()
        self.assertEqual(self.app.wm_state(), "withdrawn")


if __name__ == "__main__":
    unittest.main()
