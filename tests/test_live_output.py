"""Live output safety tests: all sends/hooks mocked; no real keystrokes or audio."""
import ctypes
import threading
import time
import unittest
from unittest.mock import Mock, patch

from voiceflow.live_output import (
    LiveOutput, _ActivityGuard, _KBDLLHOOKSTRUCT, _MSLLHOOKSTRUCT,
    _POINT, _patch, _normalize, _allowed_keys, _UNRELEASED_GUARDS,
    WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP, MODIFIERS,
)


class PatchTests(unittest.TestCase):
    def test_cumulative_append_and_duplicate_do_not_retype_words(self):
        self.assertEqual(_patch("hello", "hello world"), (0, " world"))
        self.assertEqual(_patch("hello world", "hello world"), (0, ""))
        self.assertEqual(_patch("", "first words"), (0, "first words"))

    def test_revised_word_replaces_only_own_tail(self):
        self.assertEqual(_patch("we met an", "we met Ann today"), (2, "Ann today"))
        self.assertEqual(_patch("I like cars", "I like cats"), (4, "cats"))
        self.assertEqual(_patch("we met Ann today", "we met Ann"), (9, "Ann"))

    def test_empty_final_can_remove_only_own_text(self):
        self.assertEqual(_patch("own text", ""), (8, ""))

    def test_unicode_append_is_allowed_but_unknown_backspace_units_are_rejected(self):
        self.assertEqual(_patch("hello", "hello 😀 नमस्ते"), (0, " 😀 नमस्ते"))
        self.assertEqual(_patch("😀 old", "😀 new"), (3, "new"))
        for old, new in (("hello 😀", "hello 🙂"), ("café", "cafe"), ("e\u0301", "e")):
            with self.subTest(old=old), self.assertRaisesRegex(RuntimeError, "Unicode"):
                _patch(old, new)

    def test_long_destructive_rewrite_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "too large"):
            _patch("a" * 257, "replacement")

    def test_normalization_never_produces_newline_tab_or_actions(self):
        self.assertEqual(_normalize("hello\r\nworld\t!\u0000\u001b"), "hello world    !")
        with self.assertRaises(UnicodeError):
            _normalize("bad\ud800")

    def test_allowed_keys_only_support_actual_f_key_shortcuts(self):
        self.assertEqual(_allowed_keys(("F9", "f8", 0x78)), frozenset((0x78, 0x77)))
        for value in ("A", "Ctrl+Alt+Space", "F25", 65):
            with self.subTest(value=value), self.assertRaises(ValueError):
                _allowed_keys((value,))


class ActivityPolicyTests(unittest.TestCase):
    def setUp(self):
        self.callback = Mock()
        self.guard = _ActivityGuard(self.callback, frozenset((0x78,)))

    def test_typing_navigation_delete_and_nonallowed_fkey_interrupt_immediately(self):
        for key in (ord("A"), 0x25, 0x28, 0x08, 0x2E, 0x09, 0x0D, 0x77):
            self.guard.key(key, True)
        self.assertEqual(self.callback.call_count, 8)

    def test_modifiers_defer_without_interrupt_and_release_rearms(self):
        for key in MODIFIERS:
            self.guard.key(key, True)
        self.assertEqual(self.guard.modifiers, set(MODIFIERS))
        for key in MODIFIERS:
            self.guard.key(key, False)
        self.assertFalse(self.guard.modifiers)
        self.callback.assert_not_called()

    def test_own_injected_keyboard_events_and_finish_shortcut_are_ignored(self):
        self.guard.key(ord("A"), True, injected=True)
        self.guard.key(0x08, True, injected=True)
        self.guard.key(0x11, True, injected=True)
        self.guard.key(0x78, True)
        self.guard.key(0x78, False)
        self.callback.assert_not_called()
        self.assertFalse(self.guard.modifiers)

    def test_mouse_move_does_not_interrupt_but_click_release_and_wheel_do(self):
        self.guard.mouse(0x0200)
        self.guard.mouse(0x0201, injected=True)
        self.guard.mouse(0x020A, injected=True)
        self.callback.assert_not_called()
        for message in (0x0201, 0x0202, 0x020A, 0x020E):
            self.guard.mouse(message)
        self.assertEqual(self.callback.call_count, 4)


class LiveTypingTests(unittest.TestCase):
    def setUp(self):
        self.output = LiveOutput(11, 22, allowed_keys={"F9"})
        self.output._api = Mock()
        self.output._api.user.GetAsyncKeyState.return_value = 0
        self.output._api.user.SendInput.side_effect = lambda count, values, size: count
        self.output._api.user.CallNextHookEx.return_value = 917
        self.output._thread = Mock()
        self.output._thread.is_alive.return_value = True
        self.output._active.set()
        self.output._started = True
        self.output._last_tick = time.monotonic()
        self.match = patch.object(self.output, "_matches", return_value=True)
        self.match.start()
        self.addCleanup(self.match.stop)

    def events(self):
        return [value for call in self.output._api.user.SendInput.call_args_list for value in call.args[1]]

    def test_partial_repetition_final_replacement_and_no_submit(self):
        self.assertTrue(self.output.update("hello car"))
        calls = self.output._api.user.SendInput.call_count
        self.assertTrue(self.output.update("hello car"))
        self.assertEqual(self.output._api.user.SendInput.call_count, calls)
        self.assertTrue(self.output.update("hello cat"))
        self.assertEqual(self.output.text, "hello cat")
        events = self.events()
        self.assertEqual(sum(event.ki.wVk == 8 and event.ki.dwFlags == 0 for event in events), 3)
        self.assertFalse(any(event.ki.wVk in (0x0D, 0x09, 0x11) for event in events))

    def test_finalize_rewrites_a_long_english_dictation_with_line_breaks_and_no_enter_key(self):
        live = "so " + "word " * 80 + "thanks"                      # longer than a live revision may erase
        self.assertTrue(self.output.update(live))
        final = "So " + "word " * 80 + "thanks.\nRegards "
        self.assertTrue(self.output.finalize(final))
        self.assertEqual(self.output.text, final)
        events = self.events()
        self.assertEqual(sum(event.ki.wVk == 8 and event.ki.dwFlags == 0 for event in events), len(live))
        self.assertTrue(any(event.ki.wScan == 0x0A and event.ki.wVk == 0 for event in events))   # Unicode line feed
        self.assertFalse(any(event.ki.wVk in (0x0D, 0x09, 0x11) for event in events))             # never Enter/Tab/Ctrl

    def test_finalize_only_appends_to_indic_text_and_refuses_to_erase_it(self):
        self.assertTrue(self.output.update("வணக்கம் நண்பா"))
        self.assertTrue(self.output.finalize("வணக்கம் நண்பா நன்றி "))
        self.assertEqual(self.output.text, "வணக்கம் நண்பா நன்றி ")
        self.assertFalse(any(event.ki.wVk == 8 for event in self.events()))
        with self.assertRaises(RuntimeError):
            self.output.finalize("வணக்கம் நண்பரே")
        self.assertEqual(self.output.text, "வணக்கம் நண்பா நன்றி ")

    def test_modifiers_temporarily_defer_without_changing_text(self):
        self.output._api.user.GetAsyncKeyState.return_value = 0x8000
        self.assertFalse(self.output.update("hello"))
        self.assertTrue(self.output.active)
        self.assertEqual(self.output.text, "")
        self.output._api.user.SendInput.assert_not_called()
        self.output._api.user.GetAsyncKeyState.return_value = 0
        self.assertTrue(self.output.update("hello"))
        self.assertEqual(self.output.text, "hello")

    def test_hook_modifier_state_defers_before_native_async_state_updates(self):
        self.output._guard.key(0xA2, True)
        self.assertFalse(self.output.update("hello"))
        self.output._guard.key(0xA2, False)
        self.assertTrue(self.output.update("hello"))

    def test_interruption_inside_first_batch_stops_later_batches(self):
        def send(count, values, size):
            self.output._guard.key(0x25, True)
            return count
        self.output._api.user.SendInput.side_effect = send
        with self.assertRaisesRegex(RuntimeError, "keyboard"):
            self.output.update("a" * 48)
        self.assertEqual(self.output._api.user.SendInput.call_count, 1)
        self.assertEqual(self.output.text, "a" * 16)
        self.assertFalse(self.output.active)

    def test_modifier_pressed_between_batches_defers_and_latest_update_resumes_without_duplicates(self):
        def send(count, values, size):
            self.output._guard.key(0x11, True)
            return count
        self.output._api.user.SendInput.side_effect = send
        self.assertFalse(self.output.update("a" * 32))
        self.assertEqual(self.output.text, "a" * 16)
        self.output._guard.key(0x11, False)
        self.output._api.user.SendInput.side_effect = lambda count, values, size: count
        self.assertTrue(self.output.update("a" * 32))
        self.assertEqual(self.output.text, "a" * 32)

    def test_focus_change_and_same_hwnd_click_prevent_any_further_deletion(self):
        self.output.update("own words")
        calls = self.output._api.user.SendInput.call_count
        self.output._guard.mouse(0x0201)
        with self.assertRaisesRegex(RuntimeError, "clicked"):
            self.output.update("changed words")
        self.assertEqual(self.output._api.user.SendInput.call_count, calls)
        self.assertEqual(self.output.text, "own words")

    def test_foreground_native_control_change_is_checked_before_send(self):
        self.output._matches.return_value = False
        with self.assertRaisesRegex(RuntimeError, "field changed"):
            self.output.update("hello")
        self.output._api.user.SendInput.assert_not_called()

    def test_partial_send_closes_session_without_retrying_or_erasing(self):
        self.output._api.user.SendInput.side_effect = lambda count, values, size: count - 1
        with self.assertRaisesRegex(RuntimeError, "Some text"):
            self.output.update("hello")
        self.assertFalse(self.output.active)
        self.assertEqual(self.output.text, "")
        self.assertEqual(self.output._api.user.SendInput.call_count, 1)

    def test_unsupported_unicode_revision_preserves_prior_text(self):
        self.output.update("hello 😀")
        calls = self.output._api.user.SendInput.call_count
        with self.assertRaisesRegex(RuntimeError, "Unicode"):
            self.output.update("hello 🙂")
        self.assertEqual(self.output.text, "hello 😀")
        self.assertEqual(self.output._api.user.SendInput.call_count, calls)
        self.assertFalse(self.output.active)

    def test_stalled_guard_or_dead_thread_fails_closed(self):
        self.output._last_tick = time.monotonic() - 2
        with self.assertRaisesRegex(RuntimeError, "stopped responding"):
            self.output.update("hello")
        self.output._api.user.SendInput.assert_not_called()

    def test_invalid_text_cannot_leave_live_session_enabled(self):
        with self.assertRaisesRegex(RuntimeError, "unsupported text"):
            self.output.update("\ud800")
        self.assertFalse(self.output.active)
        self.output._api.user.SendInput.assert_not_called()

    def test_normal_close_keeps_typed_text_and_never_notifies_interrupt(self):
        self.output.on_interrupt = Mock()
        self.output.update("keep these words")
        self.output._thread.is_alive.return_value = False
        calls = self.output._api.user.SendInput.call_count
        self.output.close()
        self.assertEqual(self.output.text, "keep these words")
        self.assertFalse(self.output.active)
        self.assertEqual(self.output._api.user.SendInput.call_count, calls)
        self.output.on_interrupt.assert_not_called()

    def test_hooks_mark_inactive_before_forwarding_physical_event(self):
        def forwarded(*args):
            self.assertFalse(self.output.active)
            return 917
        self.output._api.user.CallNextHookEx.side_effect = forwarded
        event = _KBDLLHOOKSTRUCT(ord("A"), 0, 0, 0, 0)
        self.assertEqual(self.output._keyboard(0, WM_KEYDOWN, ctypes.addressof(event)), 917)

    def test_mouse_hook_marks_inactive_even_when_native_window_has_not_changed(self):
        event = _MSLLHOOKSTRUCT(_POINT(10, 10), 0, 0, 0, 0)
        self.assertEqual(self.output._mouse(0, 0x0201, ctypes.addressof(event)), 917)
        self.assertFalse(self.output.active)
        self.assertTrue(self.output._matches())

    def test_injected_and_negative_hook_messages_always_forward_without_interrupt(self):
        for message in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
            for flags in (0x10, 0x02):
                event = _KBDLLHOOKSTRUCT(ord("A"), 0, flags, 0, 0)
                self.assertEqual(self.output._keyboard(0, message, ctypes.addressof(event)), 917)
        event = _MSLLHOOKSTRUCT(_POINT(0, 0), 0, 1, 0, 0)
        self.assertEqual(self.output._mouse(0, 0x0201, ctypes.addressof(event)), 917)
        self.assertEqual(self.output._keyboard(-1, WM_KEYDOWN, 0), 917)
        self.assertEqual(self.output._mouse(-1, 0x0201, 0), 917)
        self.assertTrue(self.output.active)


class NativeLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.output = LiveOutput(11, 22, on_interrupt=Mock(), allowed_keys={"F9"})
        self.api = Mock()
        self.api.kernel.GetCurrentThreadId.return_value = 123
        self.api.kernel.GetModuleHandleW.return_value = 456
        self.api.user.GetAsyncKeyState.return_value = 0
        self.api.user.SetWindowsHookExW.side_effect = [101, 202]
        self.api.user.UnhookWindowsHookEx.return_value = 1
        self.api.user.SetTimer.return_value = 303
        self.stop_event = threading.Event()
        self.api.user.GetMessageW.side_effect = lambda *args: self.stop_event.wait(0.5) and 0
        self.api.user.PostThreadMessageW.side_effect = lambda *args: self.stop_event.set() or 1
        self.native = patch("voiceflow.live_output._Native", return_value=self.api)
        self.matches = patch.object(self.output, "_matches", return_value=True)
        self.native.start(); self.matches.start()
        self.addCleanup(self.native.stop); self.addCleanup(self.matches.stop)
        self.addCleanup(_UNRELEASED_GUARDS.clear)

    def test_both_hooks_start_and_release_without_sending_any_input(self):
        self.output.start()
        self.assertTrue(self.output.active)
        self.output.close()
        self.assertFalse(self.output._thread.is_alive())
        self.assertEqual([call.args[0] for call in self.api.user.UnhookWindowsHookEx.call_args_list], [202, 101])
        self.api.user.KillTimer.assert_called_once_with(None, 303)
        self.api.user.SendInput.assert_not_called()
        self.output.on_interrupt.assert_not_called()

    def test_mouse_hook_failure_releases_keyboard_and_reports_synchronously(self):
        self.api.user.SetWindowsHookExW.side_effect = [101, 0]
        with patch.object(ctypes, "get_last_error", return_value=5, create=True):
            with self.assertRaisesRegex(RuntimeError, "mouse guard.*error 5"):
                self.output.start()
        self.api.user.UnhookWindowsHookEx.assert_called_once_with(101)
        self.assertFalse(self.output.active)
        self.api.user.SendInput.assert_not_called()

    def test_keyboard_hook_failure_cannot_fall_back_to_unguarded_output(self):
        self.api.user.SetWindowsHookExW.side_effect = [0]
        with patch.object(ctypes, "get_last_error", return_value=5, create=True):
            with self.assertRaisesRegex(RuntimeError, "keyboard guard"):
                self.output.start()
        with self.assertRaises(RuntimeError):
            self.output.update("unsafe")
        self.api.user.SendInput.assert_not_called()

    def test_timer_failure_releases_both_hooks(self):
        self.api.user.SetTimer.return_value = 0
        with self.assertRaisesRegex(RuntimeError, "timer"):
            self.output.start()
        self.assertEqual(self.api.user.UnhookWindowsHookEx.call_count, 2)

    def test_held_typing_key_or_mouse_button_fails_closed_at_start(self):
        self.api.user.GetAsyncKeyState.side_effect = lambda key: 0x8000 if key == 1 else 0
        with self.assertRaisesRegex(RuntimeError, "Release other keys"):
            self.output.start()
        self.assertFalse(self.output.active)
        self.api.user.SendInput.assert_not_called()

    def test_ctrl_already_held_at_start_is_allowed_but_must_release_before_typing(self):
        self.api.user.GetAsyncKeyState.side_effect = lambda key: 0x8000 if key == 0xA2 else 0
        self.output.start()
        self.assertTrue(self.output.active)
        self.assertFalse(self.output.update("hello"))
        self.output.close()
        self.api.user.SendInput.assert_not_called()

    def test_input_interruption_callback_runs_once_after_hooks_are_removed(self):
        self.output.start()
        def callback(reason):
            self.assertFalse(self.output.active)
            self.assertIsNone(self.output._keyboard_hook)
            self.assertIsNone(self.output._mouse_hook)
        self.output.on_interrupt.side_effect = callback
        self.output._guard.key(ord("A"), True)
        self.output._guard.mouse(0x0201)
        self.output.close()
        self.output.on_interrupt.assert_called_once()

    def test_cleanup_attempts_both_hooks_when_one_release_raises(self):
        self.api.user.UnhookWindowsHookEx.side_effect = [RuntimeError("synthetic failure"), 1]
        self.output.start()
        self.output.close()
        self.assertEqual(self.api.user.UnhookWindowsHookEx.call_count, 2)
        self.assertIn(self.output, _UNRELEASED_GUARDS)
        self.assertFalse(self.output.active)

    def test_pointer_sized_win32_structures(self):
        self.assertEqual(ctypes.sizeof(_KBDLLHOOKSTRUCT), 24 if ctypes.sizeof(ctypes.c_void_p) == 8 else 20)
        self.assertEqual(ctypes.sizeof(_MSLLHOOKSTRUCT), 32 if ctypes.sizeof(ctypes.c_void_p) == 8 else 24)


if __name__ == "__main__":
    unittest.main()
