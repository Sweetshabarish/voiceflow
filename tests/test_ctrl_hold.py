"""Ctrl-hold state and lifecycle tests; no real key input is generated."""
import ctypes
import unittest
from unittest.mock import Mock, patch

from voiceflow.ctrl_hold import (
    CtrlHold, _HoldState, _KBDLLHOOKSTRUCT, VK_LCONTROL, VK_RCONTROL,
    WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP,
)


class HoldStateTests(unittest.TestCase):
    def test_long_hold_activates_once_and_release_does_not_activate(self):
        state = _HoldState()
        state.feed(VK_LCONTROL, True, 10)
        self.assertFalse(state.due(11.99))
        self.assertTrue(state.due(12))
        self.assertFalse(state.due(40))
        state.feed(VK_LCONTROL, False, 41)
        self.assertFalse(state.due(42))
        state.feed(VK_LCONTROL, True, 43)
        self.assertTrue(state.due(45))

    def test_short_tap_and_autorepeat(self):
        state = _HoldState()
        state.feed(VK_LCONTROL, True, 0)
        state.feed(VK_LCONTROL, False, 1)
        self.assertFalse(state.due(3))
        state.feed(VK_LCONTROL, True, 5)
        state.feed(VK_LCONTROL, True, 6.9)
        self.assertTrue(state.due(7))

    def test_copy_paste_modifiers_and_other_keys_disqualify_entire_hold(self):
        for key in (ord("C"), ord("V"), 0xA0, 0xA4, 0x5B, 0x09, 0x1B):
            with self.subTest(key=key):
                state = _HoldState()
                state.feed(VK_LCONTROL, True, 0)
                state.feed(key, True, 0.2)
                state.feed(key, False, 0.5)
                self.assertFalse(state.due(10))
                state.feed(VK_LCONTROL, False, 11)
                state.feed(VK_LCONTROL, True, 12)
                self.assertTrue(state.due(14))

    def test_key_already_down_blocks_ctrl_even_after_that_key_releases(self):
        state = _HoldState()
        state.feed(ord("C"), True, 0)
        state.feed(VK_RCONTROL, True, 1)
        state.feed(ord("C"), False, 1.5)
        self.assertFalse(state.due(4))

    def test_seeded_keys_and_ctrl_already_down_at_start_are_not_new_gestures(self):
        state = _HoldState()
        state.seed({0xA0})
        state.feed(VK_LCONTROL, True, 1)
        self.assertFalse(state.due(5))
        state.seed({VK_RCONTROL})
        self.assertFalse(state.due(100))
        state.feed(VK_RCONTROL, False, 101)
        state.feed(VK_RCONTROL, True, 102)
        self.assertTrue(state.due(104))

    def test_both_ctrl_keys_share_one_hold_and_rearm_only_after_both_release(self):
        state = _HoldState()
        state.feed(VK_LCONTROL, True, 0)
        state.feed(VK_RCONTROL, True, 1)
        self.assertTrue(state.due(2))
        state.feed(VK_LCONTROL, False, 3)
        self.assertFalse(state.due(5))
        state.feed(VK_RCONTROL, False, 6)
        state.feed(VK_RCONTROL, True, 7)
        self.assertTrue(state.due(9))

    def test_injected_events_do_not_start_cancel_or_disqualify_a_hold(self):
        state = _HoldState()
        state.feed(VK_LCONTROL, True, 0, injected=True)
        self.assertFalse(state.due(10))
        state.feed(VK_LCONTROL, True, 11)
        state.feed(ord("A"), True, 12, injected=True)
        state.feed(VK_LCONTROL, False, 12, injected=True)
        self.assertTrue(state.due(13))

    def test_stop_erases_state_and_prevents_future_activation(self):
        state = _HoldState()
        state.feed(VK_LCONTROL, True, 0)
        state.stop()
        state.feed(VK_RCONTROL, True, 3)
        self.assertFalse(state.due(10))
        self.assertEqual(state.ctrl, set())
        self.assertEqual(state.other, set())


class ListenerBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.callback = Mock()
        self.listener = CtrlHold(self.callback)
        self.api = Mock()
        self.api.user.CallNextHookEx.return_value = 917
        self.api.user.GetAsyncKeyState.return_value = 0x8000
        self.api.pressed_keys.return_value = set()
        self.listener._api = self.api

    def test_all_hook_messages_are_forwarded_including_injected_and_negative_codes(self):
        for message in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
            for flags in (0, 0x10, 0x02):
                event = _KBDLLHOOKSTRUCT(VK_LCONTROL, 0, flags, 0, 0)
                address = ctypes.addressof(event)
                self.assertEqual(self.listener._hook(0, message, address), 917)
                self.api.user.CallNextHookEx.assert_called_with(None, 0, message, address)
        self.assertEqual(self.listener._hook(-1, WM_KEYDOWN, 0), 917)
        self.callback.assert_not_called()  # Hook never invokes app code directly.

    def test_injected_hook_events_never_reach_state_machine(self):
        with patch.object(self.listener._state, "feed") as feed:
            event = _KBDLLHOOKSTRUCT(VK_LCONTROL, 0, 0x10, 0, 0)
            self.listener._hook(0, WM_KEYDOWN, ctypes.addressof(event))
            feed.assert_not_called()

    def test_timer_activation_happens_once_and_never_after_stop(self):
        self.listener._state.feed(VK_LCONTROL, True, 0)
        with patch("voiceflow.ctrl_hold.time.monotonic", return_value=2):
            self.listener._tick()
            self.listener._tick()
        self.callback.assert_called_once_with()
        self.listener._state.feed(VK_LCONTROL, False, 3)
        self.listener._state.feed(VK_LCONTROL, True, 4)
        self.listener.stop()
        with patch("voiceflow.ctrl_hold.time.monotonic", return_value=10):
            self.listener._tick()
        self.callback.assert_called_once()

    def test_missed_release_does_not_activate_from_stale_hook_state(self):
        self.listener._state.feed(VK_LCONTROL, True, 0)
        self.api.user.GetAsyncKeyState.return_value = 0
        with patch("voiceflow.ctrl_hold.time.monotonic", return_value=20):
            self.listener._tick()
        self.callback.assert_not_called()
        self.assertEqual(self.listener._state.ctrl, set())

    def test_start_failure_is_synchronous(self):
        self.api.kernel.GetCurrentThreadId.return_value = 123
        self.api.user.SetWindowsHookExW.return_value = 0
        with patch("voiceflow.ctrl_hold._Win32", return_value=self.api), \
                patch.object(ctypes, "get_last_error", return_value=5, create=True):
            with self.assertRaisesRegex(RuntimeError, "error 5"):
                self.listener.start()
        self.assertFalse(self.listener._thread.is_alive())
        self.callback.assert_not_called()

    def test_timer_setup_failure_releases_successful_hook(self):
        self.api.kernel.GetCurrentThreadId.return_value = 123
        self.api.user.SetWindowsHookExW.return_value = 456
        self.api.user.SetTimer.return_value = 0
        with patch("voiceflow.ctrl_hold._Win32", return_value=self.api):
            with self.assertRaisesRegex(RuntimeError, "timer"):
                self.listener.start()
        self.api.user.UnhookWindowsHookEx.assert_called_once_with(456)
        self.callback.assert_not_called()

    def test_cleanup_attempts_hook_release_even_if_timer_cleanup_raises(self):
        self.api.kernel.GetCurrentThreadId.return_value = 123
        self.api.user.SetWindowsHookExW.return_value = 456
        self.api.user.SetTimer.return_value = 789
        self.api.user.GetMessageW.return_value = 0
        self.api.user.KillTimer.side_effect = RuntimeError("synthetic cleanup failure")
        self.listener._run()
        self.api.user.UnhookWindowsHookEx.assert_called_once_with(456)
        self.assertTrue(self.listener._ready.is_set())
        self.assertEqual(self.listener._thread_id, 0)

    def test_hook_structure_has_pointer_sized_extra_info(self):
        self.assertEqual(ctypes.sizeof(_KBDLLHOOKSTRUCT), 24 if ctypes.sizeof(ctypes.c_void_p) == 8 else 20)


if __name__ == "__main__":
    unittest.main()
