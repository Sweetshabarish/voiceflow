"""Flow mode wiring in the app, with the microphone, models and Windows input mocked."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from voiceflow.app import App, DICTATION_MODES
from voiceflow import ctrl_hold
from voiceflow.storage import Store, DEFAULT_SETTINGS


class FlowAppTests(unittest.TestCase):
    live = False   # these tests cover "type once at the end"; LiveFlowAppTests covers typing while speaking

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="voiceflow-flow-ui-test-")
        self.addCleanup(temporary.cleanup)
        Store(Path(temporary.name)).save_settings({"dictation_mode": "flow", "flow_live": self.live,
                                                    "replacements": "ener core => EnerCore",
                                                    "snippets": "sign off => Regards,\\nShabarish"})
        self.recorder = Mock(duration=0.0, recording=False)
        self.recorder.stop.return_value = b"wav-bytes-never-decoded"
        self.session = Mock()
        self.session.finish.return_value = ("um so the ener core gateway is ready new line sign off", "en")
        self.flow = Mock()
        self.flow.missing.return_value = []
        self.flow.begin.return_value = self.session
        self.flow.transcribe.return_value = ("retried words", "en")
        self.cleaner = Mock()
        self.patches = [
            patch("voiceflow.app.AudioRecorder", return_value=self.recorder),
            patch("voiceflow.app.Transcriber"), patch("voiceflow.app.FlowEngine", return_value=self.flow),
            patch("voiceflow.app.Cleaner", return_value=self.cleaner),
            patch("voiceflow.app.WakeListener"), patch("voiceflow.app.FloatingMic"),
            patch("voiceflow.app.CtrlHold"), patch("voiceflow.app.Tray"), patch("voiceflow.app.Indicator"),
            patch("voiceflow.app.LiveOutput", side_effect=self._make_output),
            patch("voiceflow.app.windows.Hotkeys"), patch("voiceflow.app.windows.type_text"),
            patch("voiceflow.app.windows.process_id", return_value=os.getpid() + 1),
            patch("voiceflow.app.windows.window_title", return_value="Scratch document"),
            patch("voiceflow.app.autostart.set_enabled"),
            patch.object(App, "refresh_mics"), patch.object(App, "_start_background"),
            patch.dict(os.environ, {"OPENAI_API_KEY": ""}),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        from voiceflow import windows, app as app_module
        self.type_text = windows.type_text
        self.set_autostart = app_module.autostart.set_enabled
        self.addCleanup(ctrl_hold.set_threshold, 2.0)
        self.app = App(data_dir=Path(temporary.name), background=True)
        self.addCleanup(self._destroy_app)

    def _make_output(self, hwnd, focus, on_interrupt=None, allowed_keys=()):
        output = self.output = Mock(text="", on_interrupt=on_interrupt)
        def update(text, final=False, limit=None):
            if self.held:
                return False
            output.text = text
            return True
        output.update.side_effect = update
        output.finalize.side_effect = lambda text: update(text, True)
        return output

    held = False
    output = None

    def _destroy_app(self):
        self.app.closed = True
        try:
            for identifier in self.app.tk.splitlist(self.app.tk.call("after", "info")):
                self.app.after_cancel(identifier)
            if self.app.winfo_exists():
                tk.Tk.destroy(self.app)
        except tk.TclError:
            pass

    def _dictate(self):
        self.app.toggle(True, (123, 456))
        self.assertEqual(self.app.state, "listening")
        with patch("voiceflow.app.threading.Thread") as thread:
            self.app.stop_recording()
        thread.call_args.kwargs["target"]()
        self.app._poll()

    def test_flow_is_offered_first_and_defaults_are_unchanged(self):
        self.assertEqual(next(iter(DICTATION_MODES.values())), "flow")
        self.assertEqual(DEFAULT_SETTINGS["dictation_mode"], "flow")       # a new user starts in Flow
        self.assertEqual((DEFAULT_SETTINGS["pause_seconds"], DEFAULT_SETTINGS["hold_seconds"]), (3.0, 2.0))
        self.assertEqual(DEFAULT_SETTINGS["language"], "auto")

    def test_dictation_feeds_the_session_then_types_polished_text_once(self):
        self._dictate()
        self.flow.begin.assert_called_once()
        self.assertIsNone(self.recorder.on_audio)                 # the tap is released after recording
        self.session.finish.assert_called_once_with(b"wav-bytes-never-decoded")
        self.type_text.assert_called_once_with("So the EnerCore gateway is ready\nRegards,\nShabarish ", 123, 456)
        self.assertEqual(self.app.last_text, "So the EnerCore gateway is ready\nRegards,\nShabarish")
        history = self.app.store.load_history()
        self.assertEqual(history[0]["provider"], "local")
        self.assertIn("um so", history[0]["original_text"])
        self.cleaner.cleanup.assert_not_called()                   # AI cleanup is off by default

    def test_ai_cleanup_is_skipped_for_non_english_flow_text(self):
        self.app.settings["cleanup_mode"] = "local"
        self.session.finish.return_value = ("வணக்கம் new line நன்றி", "ta")
        self._dictate()
        self.cleaner.cleanup.assert_not_called()
        self.type_text.assert_called_once_with("வணக்கம்\nநன்றி ", 123, 456)

    def test_missing_models_never_start_the_microphone(self):
        self.flow.missing.return_value = ["Tamil model"]
        self.app.toggle(True, (123, 456))
        self.assertEqual(self.app.state, "idle")
        self.recorder.start.assert_not_called()
        self.assertIn("Tamil model", self.app.flow_status.cget("text"))

    def test_cancel_and_microphone_failure_release_the_session(self):
        self.app.toggle(True, (123, 456))
        self.app.cancel()
        self.session.cancel.assert_called_once()
        self.assertIsNone(self.app.flow_session)
        self.type_text.assert_not_called()
        self.recorder.start.side_effect = RuntimeError("Microphone unavailable")
        self.app.toggle(True, (123, 456))
        self.assertEqual(self.app.state, "idle")
        self.assertEqual(self.session.cancel.call_count, 2)
        self.assertIsNone(self.recorder.on_audio)

    def test_retry_uses_the_offline_path_without_a_session(self):
        self.app.last_audio = b"kept-audio"
        with patch("voiceflow.app.threading.Thread") as thread:
            self.app.retry()
        thread.call_args.kwargs["target"]()
        self.app._poll()
        self.flow.transcribe.assert_called_once()
        self.assertEqual(self.app.last_text, "Retried words")
        self.type_text.assert_not_called()                         # retry never reuses an old destination

    def test_words_page_saves_dictionary_timing_and_updates_ctrl_hold(self):
        self.app.word_boxes["replacements"].delete("1.0", "end")
        self.app.word_boxes["replacements"].insert("1.0", "mod bus => Modbus")
        self.app.pause_var.set("1.5")
        self.app.hold_var.set("1.2")
        self.app.commands_var.set(False)
        self.app.save_words()
        saved = self.app.store.load_settings()
        self.assertEqual((saved["replacements"], saved["pause_seconds"], saved["hold_seconds"], saved["voice_commands"]),
                         ("mod bus => Modbus", 1.5, 1.2, False))
        self.assertEqual(ctrl_hold.THRESHOLD_SECONDS, 1.2)
        self.assertIn("1.2 seconds", self.app._activation_hint().replace("Press", "")) if self.app._ctrl_hold_available() else None

    def test_autostart_is_only_touched_when_the_choice_changes(self):
        # The model warm-up worker is mocked: no test may leave a thread running beside Tk.
        with patch("voiceflow.app.threading.Thread") as thread:
            self.app.save_settings()
            self.set_autostart.assert_not_called()
            self.app.autostart_var.set(True)
            self.app.save_settings()
        self.set_autostart.assert_called_once_with(True)
        self.assertEqual(thread.call_count, 2)
        self.assertTrue(self.app.store.load_settings()["autostart"])

    def test_soft_speech_on_a_quiet_microphone_keeps_dictation_alive(self):
        self.app.toggle(True, (123, 456))
        for _ in range(40):
            self.app._level(0.0008)               # quiet room on a quiet microphone
        self.app._last_voice_at = 0.0
        self.app._level(0.003)                    # soft speech: below the old fixed 0.006 threshold
        self.assertTrue(self.app._speech_seen)
        self.assertGreater(self.app._last_voice_at, 0.0)
        for _ in range(60):
            self.app._level(0.02)                 # a noisy room raises the bar, capped at 0.006
        self.app._last_voice_at = 0.0
        self.app._level(0.004)
        self.assertEqual(self.app._last_voice_at, 0.0)

    def test_holding_ctrl_never_times_out_and_release_starts_the_pause_timer(self):
        self.app.events.put(("ctrl_hold", (123, 456)))
        self.app._poll()
        self.assertEqual(self.app.state, "listening")
        self.app._speech_seen = True
        self.app._last_voice_at = 0.0             # a very long silence
        with patch("voiceflow.app.windows.ctrl_down", return_value=True):
            self.app._animate()
        self.assertEqual(self.app.state, "listening")
        self.app._last_voice_at -= 10
        with patch("voiceflow.app.windows.ctrl_down", return_value=False), \
                patch("voiceflow.app.threading.Thread"):
            self.app._animate()
        self.assertNotEqual(self.app.state, "listening")

    def test_tray_language_switch_saves_and_is_ignored_while_dictating(self):
        with patch("voiceflow.app.threading.Thread"):
            self.app.events.put(("language", "ta"))
            self.app._poll()
        self.assertEqual(self.app.store.load_settings()["language"], "ta")
        self.assertEqual(self.app.language_var.get(), "Tamil")
        self.app.toggle(True, (123, 456))
        self.app.set_language("en")
        self.assertEqual(self.app.settings["language"], "ta")

    def test_unsupported_flow_language_is_refused_on_save(self):
        from voiceflow.flow import FlowError
        self.flow.missing.side_effect = FlowError("Flow mode supports English, Hindi, Tamil, Telugu, Kannada and Malayalam.")
        self.app.language_var.set("Bengali")
        self.app.save_settings()
        self.assertIn("Flow mode supports", self.app.settings_status.cget("text"))
        self.assertEqual(self.app.store.load_settings()["language"], "auto")



class LiveFlowAppTests(FlowAppTests):
    live = True

    def _speak(self, *partials):
        self.app.toggle(True, (123, 456))
        self.assertEqual(self.app.state, "listening")
        on_partial = self.flow.begin.call_args.args[1]
        for text in partials:
            on_partial(text)
            self.app._poll()
        with patch("voiceflow.app.threading.Thread") as thread:
            self.app.stop_recording()
        thread.call_args.kwargs["target"]()
        self.app._poll()

    def test_dictation_feeds_the_session_then_types_polished_text_once(self):
        self._speak("um so the", "um so the ener core gateway")
        self.assertEqual([call.args[0] for call in self.output.update.call_args_list if not call.kwargs.get("final") and len(call.args) == 1],
                         ["So the", "So the EnerCore gateway"])
        self.output.finalize.assert_called_once_with("So the EnerCore gateway is ready\nRegards,\nShabarish ")
        self.type_text.assert_not_called()                         # nothing is typed a second time
        self.output.close.assert_called_once()
        self.assertIsNone(self.app.flow_output)
        self.assertEqual(self.app.last_text, "So the EnerCore gateway is ready\nRegards,\nShabarish")

    def test_ai_cleanup_is_skipped_for_non_english_flow_text(self):
        self.session.finish.return_value = ("வணக்கம் நண்பரே நன்றி", "ta")
        self._speak("வணக்கம்", "வணக்கம் நண்பா")              # the last live word differs from the final one
        # Tamil on screen is never erased: the live words stay and only the missing word is added.
        self.output.finalize.assert_called_once_with("வணக்கம் நண்பா நன்றி ")
        self.cleaner.cleanup.assert_not_called()

    def test_held_modifier_delays_typing_until_released(self):
        self.held = True
        self._speak("hello there")
        self.assertIsNotNone(self.app.flow_output)                 # still waiting to type
        self.assertEqual(self.output.text, "")
        self.held = False
        self.app._flush_flow()
        self.assertEqual(self.output.text, "So the EnerCore gateway is ready\nRegards,\nShabarish ")
        self.assertIsNone(self.app.flow_output)

    def test_click_or_typing_stops_dictation_and_keeps_words(self):
        self.app.toggle(True, (123, 456))
        on_partial = self.flow.begin.call_args.args[1]
        on_partial("hello there")
        self.app._poll()
        self.output.on_interrupt("You clicked in another place.")
        self.app._poll()
        self.assertEqual(self.app.state, "idle")
        self.session.cancel.assert_called_once()
        self.output.close.assert_called_once()
        self.output.finalize.assert_not_called()
        self.assertIn("stay in your field", self.app.notice.cget("text"))

    def test_focus_loss_during_live_typing_cancels_instead_of_retyping(self):
        self.app.toggle(True, (123, 456))
        self.output.update.side_effect = RuntimeError("The active window or field changed.")
        self.flow.begin.call_args.args[1]("hello there")
        self.app._poll()
        self.assertEqual(self.app.state, "idle")
        self.type_text.assert_not_called()
        self.assertIsNone(self.app.flow_output)

    def test_cancel_and_microphone_failure_release_the_session(self):
        self.app.toggle(True, (123, 456))
        self.app.cancel()
        self.session.cancel.assert_called_once()
        self.output.close.assert_called_once()
        self.assertIsNone(self.app.flow_output)

    def test_words_page_saves_dictionary_timing_and_updates_ctrl_hold(self):
        self.app.flow_live_var.set(False)
        self.app.save_words()
        self.assertFalse(self.app.store.load_settings()["flow_live"])


if __name__ == "__main__":
    unittest.main()
