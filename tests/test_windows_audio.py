"""Recording and insertion boundary checks; never captures or types real input."""
import array
import ctypes
import io
import threading
import unittest
import wave
from unittest.mock import Mock, patch

from voiceflow import audio, windows


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.stream = Mock()
        self.sd = Mock()
        self.sd.query_devices.return_value = {"max_input_channels": 1, "default_samplerate": 16000}
        self.sd.RawInputStream.return_value = self.stream
        self.patcher = patch.object(audio, "_sounddevice", return_value=self.sd)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_wav_preserves_samples_and_clears_buffer(self):
        recorder = audio.AudioRecorder()
        recorder.start()
        pcm = array.array("h", [100, -200, 32767, -32768]).tobytes()
        recorder._callback(pcm, 4, None, None)
        result = recorder.stop()
        with wave.open(io.BytesIO(result), "rb") as source:
            self.assertEqual(source.getframerate(), 16000)
            self.assertEqual(source.getnchannels(), 1)
            self.assertEqual(source.readframes(4), pcm)
        self.assertEqual(recorder._chunks, [])
        self.stream.stop.assert_called_once()
        self.stream.close.assert_called_once()

    def test_cancel_discards_audio(self):
        recorder = audio.AudioRecorder()
        recorder.start()
        recorder._callback(b"\x00\x00" * 100, 100, None, None)
        recorder.cancel()
        self.assertEqual(recorder.duration, 0)
        with self.assertRaisesRegex(RuntimeError, "No microphone audio"):
            recorder.stop()

    def test_overflow_is_reported_instead_of_transcribing_incomplete_audio(self):
        recorder = audio.AudioRecorder()
        recorder.start()
        recorder._callback(b"\x00\x00" * 100, 100, None, "input overflow")
        with self.assertRaisesRegex(RuntimeError, "input overflow"):
            recorder.stop()
        self.assertEqual(recorder._chunks, [])

    def test_limit_is_bounded_and_notifies_once(self):
        event = threading.Event()
        notify = Mock(side_effect=event.set)
        recorder = audio.AudioRecorder(on_limit=notify)
        recorder.MAX_SECONDS = 0.01
        recorder.start()
        recorder._callback(b"\x01\x00" * 400, 400, None, None)
        recorder._callback(b"\x01\x00" * 400, 400, None, None)
        self.assertTrue(event.wait(1))
        notify.assert_called_once()
        self.assertEqual(recorder.duration, 0.01)
        with wave.open(io.BytesIO(recorder.stop()), "rb") as source:
            self.assertEqual(source.getnframes(), 160)

    def test_start_failure_closes_stream_and_allows_retry(self):
        recorder = audio.AudioRecorder()
        self.stream.start.side_effect = RuntimeError("disconnected")
        with self.assertRaisesRegex(RuntimeError, "disconnected"):
            recorder.start()
        self.assertFalse(recorder.recording)
        self.stream.close.assert_called_once()
        self.stream.start.side_effect = None
        recorder.start()
        recorder.cancel()

    def test_disconnect_clears_audio_and_allows_retry(self):
        recorder = audio.AudioRecorder()
        recorder.start()
        recorder._callback(b"\x01\x00" * 100, 100, None, None)
        self.stream.stop.side_effect = RuntimeError("device removed")
        with self.assertRaisesRegex(RuntimeError, "disconnected"):
            recorder.stop()
        self.assertEqual(recorder._chunks, [])
        self.assertIsNone(recorder._stream)
        self.stream.stop.side_effect = None
        recorder.start()
        recorder.cancel()

    def test_duplicate_start_keeps_original_recording(self):
        recorder = audio.AudioRecorder()
        recorder.start()
        recorder._callback(b"\x01\x00" * 100, 100, None, None)
        with self.assertRaisesRegex(RuntimeError, "already in progress"):
            recorder.start()
        self.assertEqual(recorder.duration, 100 / 16000)
        recorder.cancel()

    def test_level_callback_failure_does_not_lose_audio(self):
        recorder = audio.AudioRecorder(on_level=Mock(side_effect=ValueError("UI is gone")))
        recorder.start()
        recorder._callback(b"\x00\x40" * 800, 800, None, None)
        self.assertGreater(len(recorder.stop()), 1600)


class WindowsTests(unittest.TestCase):
    def _run_listener(self, listener, api):
        kernel = Mock()
        kernel.GetCurrentThreadId.return_value = 999
        with patch.object(windows, "_user32", return_value=api), patch.object(ctypes, "WinDLL", return_value=kernel, create=True):
            listener._run()

    def test_two_argument_constructor_does_not_register_insert(self):
        listener = windows.Hotkeys(Mock(), Mock())
        api = Mock()
        api.RegisterHotKey.return_value = True
        api.GetMessageW.return_value = 0
        self._run_listener(listener, api)
        self.assertEqual(api.RegisterHotKey.call_count, 2)
        self.assertEqual(api.UnregisterHotKey.call_count, 2)
        self.assertEqual(listener.insert_label, "")
        self.assertIsNone(listener.warning)
        self.assertIsNone(listener.error)
        self.assertEqual(listener.toggle_label, "F9")
        self.assertEqual(api.RegisterHotKey.call_args_list[0].args,
                         (None, windows.Hotkeys.TOGGLE_ID, 0x4000, 0x78))

    def test_plain_f9_falls_back_to_f8_then_modified_f9(self):
        listener = windows.Hotkeys(Mock(), Mock())
        api = Mock()
        api.RegisterHotKey.side_effect = [False, False, True, True]
        api.GetMessageW.return_value = 0
        with patch.object(ctypes, "get_last_error", return_value=1409, create=True):
            self._run_listener(listener, api)
        self.assertEqual(listener.toggle_label, "Ctrl+Alt+F9")
        self.assertEqual([call.args[2:] for call in api.RegisterHotKey.call_args_list[:3]],
                         [(0x4000, 0x78), (0x4000, 0x77), (0x4003, 0x78)])
        self.assertIsNone(listener.error)

    def test_selected_binding_is_attempted_before_fallbacks(self):
        listener = windows.Hotkeys(Mock(), Mock(), toggle_key="Ctrl+Alt+Space")
        self.assertEqual(listener._toggle_bindings()[0], (0x20, "Ctrl+Alt+Space", 0x4003))
        self.assertEqual([binding[1] for binding in listener._toggle_bindings()],
                         ["Ctrl+Alt+Space", "F9", "F8", "Ctrl+Alt+F9"])
        self.assertEqual(windows.Hotkeys(Mock(), Mock(), toggle_key="F8")._toggle_bindings()[0],
                         (0x77, "F8", 0x4000))
        with self.assertRaises(ValueError):
            windows.Hotkeys(Mock(), Mock(), toggle_key="F12")

    def test_optional_insert_registers_dispatches_and_releases(self):
        insert = Mock()
        listener = windows.Hotkeys(Mock(), Mock(), insert)
        api = Mock()
        api.RegisterHotKey.return_value = True
        messages = [windows.Hotkeys.INSERT_ID, None]

        def get_message(pointer, *_):
            key = messages.pop(0)
            if key is None:
                return 0
            message = ctypes.cast(pointer, ctypes.POINTER(windows.wintypes.MSG)).contents
            message.message = 0x0312
            message.wParam = key
            return 1

        api.GetMessageW.side_effect = get_message
        self._run_listener(listener, api)
        insert.assert_called_once_with()
        self.assertEqual(listener.insert_label, "Ctrl+Alt+V")
        self.assertEqual(api.RegisterHotKey.call_count, 3)
        self.assertEqual(api.UnregisterHotKey.call_count, 3)
        self.assertIsNone(listener.error)

    def test_optional_insert_conflict_falls_back(self):
        listener = windows.Hotkeys(Mock(), Mock(), Mock())
        api = Mock()
        api.RegisterHotKey.side_effect = [True, True, False, True]
        api.GetMessageW.return_value = 0
        with patch.object(ctypes, "get_last_error", return_value=1409, create=True):
            self._run_listener(listener, api)
        self.assertEqual(listener.insert_label, "Ctrl+Alt+F8")
        self.assertEqual(api.UnregisterHotKey.call_count, 3)
        self.assertIsNone(listener.warning)
        self.assertIsNone(listener.error)

    def test_unavailable_optional_insert_keeps_required_shortcuts(self):
        listener = windows.Hotkeys(Mock(), Mock(), Mock())
        api = Mock()
        api.RegisterHotKey.side_effect = [True, True, False, False]
        api.GetMessageW.return_value = 0
        with patch.object(ctypes, "get_last_error", return_value=1409, create=True):
            self._run_listener(listener, api)
        self.assertEqual(listener.insert_label, "")
        self.assertIn("Insert last transcript shortcut is unavailable", listener.warning)
        self.assertIsNone(listener.error)
        self.assertEqual(api.UnregisterHotKey.call_count, 2)
        api.GetMessageW.assert_called_once()

    def test_required_registration_failure_releases_prior_shortcut(self):
        listener = windows.Hotkeys(Mock(), Mock())
        api = Mock()
        api.RegisterHotKey.side_effect = [True, False, False]
        with patch.object(ctypes, "get_last_error", return_value=1409, create=True):
            self._run_listener(listener, api)
        self.assertIsNotNone(listener.error)
        api.UnregisterHotKey.assert_called_once_with(None, windows.Hotkeys.TOGGLE_ID)
        api.GetMessageW.assert_not_called()

    def test_line_breaks_are_unicode_lf_without_enter_or_navigation_keys(self):
        inputs = windows._unicode_inputs("first\r\nsecond\rlast\tcell\x1b\x08\x7f")
        units = [item.ki.wScan for item in inputs[::2]]
        self.assertEqual("".join(map(chr, units)), "first\nsecond\nlast    cell")
        self.assertTrue(all(item.ki.wVk == 0 for item in inputs))
        self.assertNotIn(13, units)
        self.assertNotIn(9, units)

    def test_shortcut_conflict_uses_fallback(self):
        api = Mock()
        api.RegisterHotKey.side_effect = [False, True]
        with patch.object(ctypes, "get_last_error", return_value=1409, create=True):
            label = windows.Hotkeys._register(api, 1, ((0x20, "Space"), (0x78, "F9")))
        self.assertEqual(label, "F9")
        self.assertEqual(api.RegisterHotKey.call_count, 2)

    def test_shortcut_access_denied_does_not_try_fallback(self):
        api = Mock()
        api.RegisterHotKey.return_value = False
        with patch.object(ctypes, "get_last_error", return_value=5, create=True):
            with self.assertRaisesRegex(RuntimeError, "denied access"):
                windows.Hotkeys._register(api, 1, ((0x20, "Space"), (0x78, "F9")))
        api.RegisterHotKey.assert_called_once()

    def test_win32_structure_layout(self):
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(windows.KEYBDINPUT), 24)
            self.assertEqual(ctypes.sizeof(windows.INPUT), 40)
            self.assertEqual(ctypes.sizeof(windows.GUITHREADINFO), 72)
        else:
            self.assertEqual(ctypes.sizeof(windows.INPUT), 28)

    def test_unicode_input_keeps_hindi_and_surrogate_pairs(self):
        text = "A\u0939\U0001f680"
        inputs = windows._unicode_inputs(text)
        self.assertEqual(len(inputs), 8)
        self.assertEqual([item.ki.wScan for item in inputs[::2]], [65, 0x0939, 0xD83D, 0xDE80])
        self.assertTrue(all(item.ki.wVk == 0 for item in inputs))
        self.assertEqual([item.ki.dwFlags for item in inputs[:2]], [4, 6])

    def test_changed_window_never_inserts(self):
        api = Mock()
        with patch.object(windows, "_user32", return_value=api), patch.object(windows, "is_foreground", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "active window or field changed"):
                windows.type_text("private text", 1)
        api.SendInput.assert_not_called()

    def test_changed_focus_never_inserts(self):
        api = Mock()
        with patch.object(windows, "_user32", return_value=api), patch.object(windows, "is_foreground", return_value=True), patch.object(windows, "current_focus", return_value=9):
            with self.assertRaisesRegex(RuntimeError, "active window or field changed"):
                windows.type_text("private text", 1, 5)
        api.SendInput.assert_not_called()

    def test_partial_send_is_reported_without_retry(self):
        api = Mock()
        api.GetAsyncKeyState.return_value = 0
        api.SendInput.return_value = 1
        with patch.object(windows, "_user32", return_value=api), patch.object(windows, "is_foreground", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "Windows blocked"):
                windows.type_text("hello", 1)
        api.SendInput.assert_called_once()

    def test_rechecks_window_between_batches(self):
        api = Mock()
        api.GetAsyncKeyState.return_value = 0
        api.SendInput.side_effect = lambda count, *_: count
        with patch.object(windows, "_user32", return_value=api), patch.object(windows, "is_foreground", side_effect=[True, True, False]):
            with self.assertRaisesRegex(RuntimeError, "Some text may have been inserted"):
                windows.type_text("a" * 64, 1)
        api.SendInput.assert_called_once()

    def test_held_modifiers_prevent_typing(self):
        api = Mock()
        api.GetAsyncKeyState.return_value = 0x8000
        with patch.object(windows, "_user32", return_value=api), patch.object(windows, "is_foreground", return_value=True), patch.object(windows.time, "monotonic", side_effect=[0, 2]):
            with self.assertRaisesRegex(RuntimeError, "Release the shortcut"):
                windows.type_text("hello", 1)
        api.SendInput.assert_not_called()


if __name__ == "__main__":
    unittest.main()
