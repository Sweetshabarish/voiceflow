"""Clickable microphone control tests; no real mic or external app input."""
import ctypes
from ctypes import wintypes
import os
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from voiceflow import windows
from voiceflow.mic_button import (
    FloatingMic, _Native, _MONITORINFO, SIZE, BUTTON_STYLES, GWL_EXSTYLE,
    WS_EX_APPWINDOW, WS_EX_TRANSPARENT, WM_MOUSEACTIVATE, MA_NOACTIVATE,
    SWP_NOACTIVATE, SWP_SHOWWINDOW, SW_SHOWNOACTIVATE,
)


class FloatingMicTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.native = Mock()
        self.native.wrapper.return_value = 9876
        self.native.position.return_value = (1800, 900)
        self.patcher = patch("voiceflow.mic_button._Native", return_value=self.native)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.toggle = Mock()
        self.button = FloatingMic(self.root, self.toggle)
        self.addCleanup(self.button.destroy)

    def test_show_and_update_never_activate_a_tk_window(self):
        forbidden = Mock(side_effect=AssertionError("Focus must remain in the user's app."))
        with patch.object(tk.Toplevel, "deiconify", forbidden), \
             patch.object(tk.Toplevel, "lift", forbidden), \
             patch.object(tk.Toplevel, "focus_force", forbidden), \
             patch.object(tk.Toplevel, "focus_set", forbidden):
            self.button.show()
            self.button.update("listening", "F9")
            self.button.update("cleaning", "F9")
        self.assertTrue(self.button.visible)
        self.assertEqual(self.button.window.state(), "withdrawn")
        self.assertEqual(self.root.state(), "withdrawn")
        self.native.show.assert_called_with(9876, self.button._child, 1800, 900)
        self.assertEqual(self.native.protect.call_count, 3)

    def test_click_snapshots_the_original_foreground_and_focus(self):
        self.button.show()
        with patch.object(windows, "foreground_window", return_value=123), \
             patch.object(windows, "current_focus", return_value=456):
            self.button._press()
            self.button._release(SimpleNamespace(x=30, y=30))
        self.toggle.assert_called_once_with((123, 456))
        self.assertEqual(self.root.state(), "withdrawn")

    def test_release_without_press_busy_and_outside_do_not_toggle(self):
        event = SimpleNamespace(x=30, y=30)
        self.button.show()
        self.button._release(event)
        self.button._press()
        self.button._release(SimpleNamespace(x=-10, y=30))
        self.button.update("transcribing", "F9")
        self.button._press()
        self.button._release(event)
        self.toggle.assert_not_called()

    def test_rapid_double_click_does_not_immediately_stop_new_recording(self):
        self.button.show()
        with patch.object(windows, "foreground_window", return_value=123), \
             patch.object(windows, "current_focus", return_value=456), \
             patch("voiceflow.mic_button.time.monotonic", side_effect=[10, 10.1]):
            for _ in range(2):
                self.button._press()
                self.button._release(SimpleNamespace(x=30, y=30))
        self.toggle.assert_called_once()

    def test_hide_and_destroy_release_subclasses_and_remain_repeatable(self):
        self.button.show()
        self.button.hide()
        self.assertFalse(self.button.visible)
        self.button.destroy()
        self.button.destroy()
        self.button.update("idle", "F8")
        self.button.show()
        self.native.release.assert_called_once()
        self.assertEqual(self.root.state(), "withdrawn")


@unittest.skipUnless(os.name == "nt", "Native button requires Windows")
class NativeMicTests(unittest.TestCase):
    def test_show_has_no_activation_calls(self):
        native = _Native()
        native.user = Mock()
        native.show(123, 456, 10, 20)
        flags = native.user.SetWindowPos.call_args.args[-1]
        self.assertTrue(flags & SWP_NOACTIVATE)
        self.assertTrue(flags & SWP_SHOWWINDOW)
        self.assertEqual([call.args[1] for call in native.user.ShowWindow.call_args_list],
                         [SW_SHOWNOACTIVATE, SW_SHOWNOACTIVATE])
        native.user.SetForegroundWindow.assert_not_called()
        native.user.SetFocus.assert_not_called()

    def test_mouse_activation_is_blocked_but_other_messages_are_forwarded(self):
        native = _Native()
        native.common = Mock()
        native.common.DefSubclassProc.return_value = 25
        self.assertEqual(native._dispatch(123, WM_MOUSEACTIVATE, 0, 0, 0, 0), MA_NOACTIVATE)
        native.common.DefSubclassProc.assert_not_called()
        self.assertEqual(native._dispatch(123, 0x000F, 0, 0, 0, 0), 25)
        native.common.DefSubclassProc.assert_called_once_with(123, 0x000F, 0, 0)

    def test_bottom_right_position_respects_negative_monitor_coordinates(self):
        native = _Native()
        native.user = Mock()

        def monitor_info(_monitor, pointer):
            work = ctypes.cast(pointer, ctypes.POINTER(_MONITORINFO)).contents.rcWork
            work.left, work.top, work.right, work.bottom = -1920, -100, 0, 940
            return True

        native.user.GetMonitorInfoW.side_effect = monitor_info
        self.assertEqual(native.position(), (-SIZE - 22, 940 - SIZE - 22))

    def test_real_native_lifecycle_keeps_foreground_and_blocks_mouse_activation(self):
        before = (windows.foreground_window(), windows.current_focus())
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        callback = Mock()
        button = FloatingMic(root, callback)
        self.addCleanup(button.destroy)
        api = button._native.user
        api.IsWindowVisible.argtypes = [wintypes.HWND]
        api.IsWindowVisible.restype = wintypes.BOOL
        api.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        api.SendMessageW.restype = ctypes.c_ssize_t
        button.show()
        root.update()
        self.assertEqual((windows.foreground_window(), windows.current_focus()), before)
        self.assertTrue(api.IsWindowVisible(button._hwnd))
        style = button._native.get_style(button._hwnd, GWL_EXSTYLE)
        self.assertEqual(style & BUTTON_STYLES, BUTTON_STYLES)
        self.assertFalse(style & (WS_EX_TRANSPARENT | WS_EX_APPWINDOW))
        # Query only our own HWNDs. No mouse click or other app input occurs.
        for hwnd in (button._hwnd, button._child, button.canvas.winfo_id()):
            self.assertEqual(api.SendMessageW(hwnd, WM_MOUSEACTIVATE, button._hwnd, 0), MA_NOACTIVATE)
        self.assertEqual((windows.foreground_window(), windows.current_focus()), before)
        callback.assert_not_called()
        button.update("listening", "F9")
        root.update()
        button.hide()
        root.update()
        self.assertFalse(api.IsWindowVisible(button._hwnd))
        button.show()
        root.update()
        button.destroy()
        root.update()
        self.assertEqual((windows.foreground_window(), windows.current_focus()), before)
        self.assertEqual(button._native._subclassed, set())


if __name__ == "__main__":
    unittest.main()
