"""English/Hindi live-mode orchestration; all capture, hooks and models are mocked."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from voiceflow import app as app_module
from voiceflow.app import App
from voiceflow.storage import Store


class FakeRecognizer:
    def __init__(self, cache_dir, on_partial, on_final, on_error, on_level=None,
                 on_ready=None, settings=None):
        self.cache_dir = Path(cache_dir)
        self.settings = settings
        self.on_partial, self.on_final, self.on_error = on_partial, on_final, on_error
        self.on_level, self.on_ready = on_level, on_ready
        self.duration = 0.0
        self.running = False
        self.ready = Mock(return_value=True)
        self.warmup = Mock()
        self.start = Mock(side_effect=self._start)
        self.finish = Mock()
        self.cancel = Mock(side_effect=self._cancel)

    def _start(self, device=None):
        self.running = True
        if self.on_ready:
            self.on_ready()

    def _cancel(self):
        self.running = False


class AppendOnlyOutput:
    """Models Unicode-safe appends and records each delta sent to the field."""

    def __init__(self, target_hwnd, target_focus, *, on_interrupt=None, allowed_keys=()):
        self.target = (target_hwnd, target_focus)
        self.on_interrupt = on_interrupt
        self.text = ""
        self.active = False
        self.insertions = []
        self.start = Mock(side_effect=lambda: setattr(self, "active", True))
        self.close = Mock(side_effect=lambda: setattr(self, "active", False))
        self.update = Mock(side_effect=self._update)

    def _update(self, text):
        if not self.active:
            raise RuntimeError("The destination guard has stopped")
        if not text.startswith(self.text):
            raise RuntimeError("Cannot erase a committed Unicode phrase")
        suffix = text[len(self.text):]
        if suffix:
            self.insertions.append(suffix)
        self.text = text
        return True


class MultilingualAppTests(unittest.TestCase):
    def setUp(self):
        # Written for the Polished/live modes and their old defaults; new installs now start in Flow.
        _legacy = patch.dict("voiceflow.storage.DEFAULT_SETTINGS", {"dictation_mode": "polished", "pause_seconds": 2.2})
        _legacy.start()
        self.addCleanup(_legacy.stop)
        temporary = tempfile.TemporaryDirectory(prefix="voiceflow-multilingual-ui-")
        self.addCleanup(temporary.cleanup)
        self.recorder = Mock(duration=0.0, recording=False)
        self.transcriber = Mock()
        self.transcriber.local_ready.return_value = True
        self.cleaner = Mock()
        self.cleaner.local_ready.return_value = True
        self.wake = Mock(running=False)
        self.wake.ready.return_value = True
        self.multilingual = []
        self.vosk = []
        self.outputs = []
        self.original_background = App._start_background
        self.multilingual_factory = Mock(side_effect=self._multilingual)
        self.vosk_factory = Mock(side_effect=self._vosk)
        boundaries = [
            patch("voiceflow.app.AudioRecorder", return_value=self.recorder),
            patch("voiceflow.app.Transcriber", return_value=self.transcriber),
            patch("voiceflow.app.Cleaner", return_value=self.cleaner),
            patch("voiceflow.app.WakeListener", return_value=self.wake),
            patch("voiceflow.app.MultilingualLiveRecognizer", self.multilingual_factory),
            patch("voiceflow.app.LiveRecognizer", self.vosk_factory),
            patch("voiceflow.app.LiveOutput", side_effect=self._output),
            patch("voiceflow.app.FloatingMic"), patch("voiceflow.app.CtrlHold"),
            patch("voiceflow.app.Tray"), patch("voiceflow.app.Indicator"),
            patch("voiceflow.app.windows.Hotkeys"),
            patch("voiceflow.app.windows.type_text"),
            patch("voiceflow.app.windows.process_id", return_value=os.getpid() + 1),
            patch("voiceflow.app.windows.window_title", return_value="Hindi scratch document"),
            patch.object(App, "refresh_mics"), patch.object(App, "_start_hotkeys"),
            patch.object(App, "_start_background"),
            patch.dict(os.environ, {"OPENAI_API_KEY": ""}),
        ]
        for boundary in boundaries:
            boundary.start()
            self.addCleanup(boundary.stop)
        self.app = App(data_dir=Path(temporary.name), background=True)
        self.addCleanup(self._destroy_app)
        self.app.settings.update(dictation_mode="multilingual", language="hi",
                                 local_model="small", keep_history=True,
                                 auto_stop=False, wake_enabled=False)

    def _multilingual(self, *args, **kwargs):
        recognizer = FakeRecognizer(*args, **kwargs)
        self.multilingual.append(recognizer)
        return recognizer

    def _vosk(self, *args, **kwargs):
        recognizer = FakeRecognizer(*args, **kwargs)
        self.vosk.append(recognizer)
        return recognizer

    def _output(self, *args, **kwargs):
        output = AppendOnlyOutput(*args, **kwargs)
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
        self.app._poll()
        self.assertEqual(self.app.state, "listening")
        self.assertTrue(self.app._live_ready)
        return self.multilingual[-1], self.outputs[-1]

    def _assert_no_batch_pipeline(self):
        self.recorder.start.assert_not_called()
        self.transcriber.transcribe.assert_not_called()
        self.cleaner.cleanup.assert_not_called()
        app_module.windows.type_text.assert_not_called()

    def test_multilingual_routes_to_whisper_cache_with_hindi_small_snapshot(self):
        recognizer, output = self._start()
        self.assertEqual(recognizer.cache_dir, self.app.store.cache_dir)
        self.assertEqual(recognizer.settings["language"], "hi")
        self.assertEqual(recognizer.settings["local_model"], "small")
        self.assertEqual(recognizer.settings["dictation_mode"], "multilingual")
        self.assertIsNot(recognizer.settings, self.app.settings)
        self.app.settings["language"] = "en"
        self.assertEqual(recognizer.settings["language"], "hi")
        self.assertEqual(output.target, (123, 456))
        self.vosk_factory.assert_not_called()
        self._assert_no_batch_pipeline()

    def test_existing_live_mode_still_routes_to_vosk(self):
        self.app.settings.update(dictation_mode="live", language="en")
        self.app.toggle(True, (123, 456))
        self.app._poll()
        self.assertEqual(self.app.state, "listening")
        self.vosk_factory.assert_called_once()
        self.vosk[-1].start.assert_called_once_with(device=None)
        self.multilingual_factory.assert_not_called()
        self.assertEqual(self.vosk[-1].cache_dir, self.app.store.base_dir / "wake" / app_module.MODEL_NAME)
        self._assert_no_batch_pipeline()

    def test_multilingual_warmup_does_not_open_microphone_or_warm_other_engines(self):
        with patch.object(self.app, "_apply_controls"), \
                patch("voiceflow.app.threading.Thread") as thread:
            self.original_background(self.app)
        warmups = [call.kwargs["target"] for call in thread.call_args_list
                   if call.kwargs.get("name") == "VoiceFlow model warmup"]
        self.assertEqual(len(warmups), 1)
        warmups[0]()
        self.multilingual_factory.assert_called_once()
        recognizer = self.multilingual[-1]
        recognizer.warmup.assert_called_once()
        recognizer.start.assert_not_called()
        self.assertEqual(recognizer.settings["language"], "hi")
        self.vosk_factory.assert_not_called()
        self.transcriber.warmup.assert_not_called()
        self.cleaner.warmup.assert_not_called()
        self.assertEqual(self.outputs, [])
        self._assert_no_batch_pipeline()

    def test_missing_multilingual_model_never_captures_or_falls_back_to_vosk(self):
        def unavailable(*args, **kwargs):
            recognizer = self._multilingual(*args, **kwargs)
            recognizer.ready.return_value = False
            return recognizer
        self.multilingual_factory.side_effect = unavailable
        self.app.toggle(True, (123, 456))
        self.assertEqual(self.app.state, "idle")
        self.multilingual[-1].start.assert_not_called()
        self.vosk_factory.assert_not_called()
        for output in self.outputs:
            output.start.assert_not_called()
        self._assert_no_batch_pipeline()

    def test_multilingual_is_local_even_when_cloud_preferences_are_saved(self):
        self.app.settings.update(provider="cloud", cleanup_mode="cloud")
        with patch.object(self.app, "_api_key", side_effect=AssertionError("Must not request a cloud key")):
            recognizer, output = self._start()
            recognizer.on_partial("यह local dictation है।")
            self.app._poll()
        self.assertEqual(output.text, "यह local dictation है।")
        self.vosk_factory.assert_not_called()
        self._assert_no_batch_pipeline()

    def test_hindi_and_english_append_while_listening_and_final_does_not_reinsert(self):
        recognizer, output = self._start()
        first = "नमस्ते दुनिया।"
        final = first + " Please send the report tomorrow."
        recognizer.on_partial(first)
        self.app._poll()
        self.assertEqual(self.app.state, "listening")
        self.assertEqual(output.text, first)
        self.assertEqual(self.app.store.load_history(), [])
        recognizer.on_partial(final)
        self.app._poll()
        self.assertEqual(self.app.state, "listening")
        self.app.stop_recording()
        recognizer.finish.assert_called_once()
        recognizer.on_final(final)
        self.app._poll()
        recognizer.on_final(final)
        self.app._poll()
        self.assertEqual(output.insertions, [first, " Please send the report tomorrow."])
        self.assertEqual(self.app.last_text, final)
        self.assertEqual(self.app.transcript.get("1.0", "end-1c"), final)
        self.assertEqual(self.app.state, "idle")
        history = self.app.store.load_history()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["text"], final)
        self.assertEqual(history[0]["provider"], "local")
        self._assert_no_batch_pipeline()

    def test_cancel_preserves_hindi_and_rejects_late_results_during_next_session(self):
        old_recognizer, old_output = self._start()
        old_recognizer.on_partial("पहले से लिखा हुआ।")
        self.app._poll()
        self.app.cancel()
        history = self.app.store.load_history()
        recognizer, output = self._start()
        old_recognizer.on_partial("यह नहीं लिखना है।")
        old_recognizer.on_final("पुराना परिणाम")
        old_recognizer.on_error("old failure")
        old_recognizer.on_ready()
        self.app._poll()
        self.assertEqual(old_output.text, "पहले से लिखा हुआ।")
        self.assertFalse(old_output.active)
        self.assertEqual(output.text, "")
        self.assertEqual(self.app.state, "listening")
        self.assertEqual(self.app.store.load_history(), history)
        recognizer.cancel.assert_not_called()
        recognizer.on_partial("नया session")
        self.app._poll()
        self.assertEqual(output.text, "नया session")
        self._assert_no_batch_pipeline()

    def test_hindi_settings_save_does_not_force_english_or_polished(self):
        label = next(label for label, value in app_module.DICTATION_MODES.items()
                     if value == "multilingual")
        self.app.dictation_mode_var.set(label)
        self.app.language_var.set("Hindi")
        self.app.model_var.set("small")
        self.app.save_settings()
        saved = self.app.store.load_settings()
        self.assertEqual(saved["dictation_mode"], "multilingual")
        self.assertEqual(saved["language"], "hi")
        self.assertEqual(saved["local_model"], "small")
        self.assertEqual(self.app.settings["language"], "hi")
        self._assert_no_batch_pipeline()

    def test_ctrl_hold_pause_finishes_multilingual_even_if_auto_stop_is_off(self):
        with patch("voiceflow.app.time.monotonic", return_value=100.0):
            self.app.events.put(("ctrl_hold", (123, 456)))
            self.app._poll()
            recognizer = self.multilingual[-1]
            recognizer.on_level(0.1)
            self.app._poll()
        self.assertTrue(self.app._auto_finish)
        with patch("voiceflow.app.time.monotonic", return_value=102.21):
            self.app._animate()
        recognizer.finish.assert_called_once()
        self.assertEqual(self.app.state, "transcribing")
        self._assert_no_batch_pipeline()

    def test_quiet_voice_uses_multilingual_threshold_without_changing_english_live(self):
        with patch("voiceflow.app.time.monotonic", return_value=100.0):
            recognizer, _ = self._start()
        self.assertFalse(self.app._speech_seen)
        with patch("voiceflow.app.time.monotonic", return_value=100.5):
            recognizer.on_level(0.005)
        self.assertTrue(self.app._speech_seen)
        self.assertEqual(self.app._last_voice_at, 100.5)
        self.app.cancel()

        self.app.settings.update(dictation_mode="live", language="en")
        with patch("voiceflow.app.time.monotonic", return_value=200.0):
            self.app.toggle(True, (123, 456))
            self.app._poll()
        english = self.vosk[-1]
        with patch("voiceflow.app.time.monotonic", return_value=200.5):
            english.on_level(0.005)
        self.assertFalse(self.app._speech_seen)
        self.assertEqual(self.app._last_voice_at, 200.0)
        with patch("voiceflow.app.time.monotonic", return_value=201.0):
            english.on_level(0.006)
        self.assertTrue(self.app._speech_seen)
        self.assertEqual(self.app._last_voice_at, 201.0)
        self._assert_no_batch_pipeline()


class MultilingualSettingsTests(unittest.TestCase):
    def setUp(self):
        # Written for the Polished/live modes and their old defaults; new installs now start in Flow.
        _legacy = patch.dict("voiceflow.storage.DEFAULT_SETTINGS", {"dictation_mode": "polished", "pause_seconds": 2.2})
        _legacy.start()
        self.addCleanup(_legacy.stop)
        temporary = tempfile.TemporaryDirectory(prefix="voiceflow-multilingual-settings-")
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name))

    def test_new_profile_still_defaults_to_polished(self):
        self.assertEqual(self.store.load_settings()["dictation_mode"], "polished")

    def test_all_modes_roundtrip_without_rewriting_the_existing_live_choice(self):
        for mode in ("multilingual", "live", "polished"):
            with self.subTest(mode=mode):
                self.store.save_settings({"dictation_mode": mode, "language": "hi",
                                          "local_model": "small"})
                saved = self.store.load_settings()
                self.assertEqual(saved["dictation_mode"], mode)
                self.assertEqual(saved["language"], "hi")
                self.assertEqual(saved["local_model"], "small")

    def test_unknown_mode_falls_back_to_polished(self):
        self.store.save_settings({"dictation_mode": "unknown-live-engine"})
        self.assertEqual(self.store.load_settings()["dictation_mode"], "polished")


if __name__ == "__main__":
    unittest.main()
