"""Regression checks for a status HUD that must not steal the typing focus."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from voiceflow.indicator import (
    Indicator, _Native, INDICATOR_STYLES, GWL_EXSTYLE, SW_SHOWNOACTIVATE,
    SWP_NOACTIVATE, SWP_SHOWWINDOW, WS_EX_APPWINDOW,
)


class IndicatorWidgetTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.native = Mock()
        self.native.wrapper.return_value = 9876
        self.native.position.return_value = (200, 600)
        self.native_patch = patch("voiceflow.indicator._Native", return_value=self.native)
        self.native_patch.start()
        self.addCleanup(self.native_patch.stop)
        self.indicator = Indicator(self.root)
        self.addCleanup(self.indicator.destroy)

    def test_show_keeps_root_and_toplevel_withdrawn_without_focus_operations(self):
        def forbidden(*args, **kwargs):
            raise AssertionError("The indicator must never activate or deiconify a Tk window.")
        with patch.object(tk.Toplevel, "deiconify", forbidden), \
                patch.object(tk.Toplevel, "lift", forbidden), \
                patch.object(tk.Toplevel, "focus_force", forbidden), \
                patch.object(tk.Toplevel, "focus_set", forbidden), \
                patch.object(tk.Tk, "deiconify", forbidden):
            self.indicator.show("Listening", "Press the shortcut to finish")
            self.indicator.show("Transcribing", "Keep your text field focused")
        self.assertEqual(self.root.state(), "withdrawn")
        self.assertEqual(self.indicator.window.state(), "withdrawn")
        self.assertTrue(self.indicator.visible)
        self.native.show.assert_called_with(9876, self.indicator._child, 200, 600)
        self.assertEqual(self.indicator.canvas.itemcget(self.indicator.title_item, "text"), "Transcribing")

    def test_hide_and_destroy_are_repeatable_and_do_not_reopen_root(self):
        self.indicator.show("Listening")
        self.indicator.hide()
        self.indicator.hide()
        self.assertFalse(self.indicator.visible)
        self.indicator.destroy()
        self.indicator.destroy()
        self.indicator.show("Already destroyed")
        self.indicator.level(0.4)
        self.indicator.hide()
        self.assertEqual(self.root.state(), "withdrawn")

    def test_level_is_bounded_and_error_state_is_visible(self):
        self.indicator.show("Microphone unavailable", "Check your input device", error=True)
        self.indicator.level(float("nan"))
        self.indicator.level(1000)
        for item in self.indicator.bars:
            _, top, _, bottom = self.indicator.canvas.coords(item)
            self.assertGreaterEqual(top, 0)
            self.assertLessEqual(bottom, 88)
            self.assertEqual(self.indicator.canvas.itemcget(item, "fill"), "#FF947F")

    def test_long_error_text_is_shortened_to_fit_the_status_card(self):
        self.indicator.show("An exceptionally long status title " * 6,
                            "A detailed error message with multiple lines.\n" * 8, error=True)
        title = self.indicator.canvas.itemcget(self.indicator.title_item, "text")
        detail = self.indicator.canvas.itemcget(self.indicator.detail_item, "text")
        self.assertLessEqual(len(title), 44)
        self.assertLessEqual(len(detail), 85)
        self.assertNotIn("\n", detail)
        self.assertTrue(title.endswith("…"))
        self.assertTrue(detail.endswith("…"))


@unittest.skipUnless(os.name == "nt", "Native indicator requires Windows")
class NativeIndicatorTests(unittest.TestCase):
    def test_native_show_only_uses_noactivate_flags(self):
        native = _Native()
        native.user = Mock()
        native.show(123, 456, 10, 20)
        flags = native.user.SetWindowPos.call_args.args[-1]
        self.assertEqual(flags & SWP_NOACTIVATE, SWP_NOACTIVATE)
        self.assertEqual(flags & SWP_SHOWWINDOW, SWP_SHOWWINDOW)
        self.assertEqual([call.args[1] for call in native.user.ShowWindow.call_args_list],
                         [SW_SHOWNOACTIVATE, SW_SHOWNOACTIVATE])
        native.user.SetForegroundWindow.assert_not_called()
        native.user.SetActiveWindow.assert_not_called()
        native.user.SetFocus.assert_not_called()

    def test_actual_native_styles_visibility_and_foreground_stability(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        indicator = Indicator(root)
        self.addCleanup(indicator.destroy)
        native = indicator._native
        api = native.user
        api.IsWindowVisible.argtypes = [wintypes.HWND]
        api.IsWindowVisible.restype = wintypes.BOOL
        foreground_before = api.GetForegroundWindow()
        indicator.show("VoiceFlow test", "Non-focusing status indicator")
        root.update()
        self.assertEqual(api.GetForegroundWindow(), foreground_before)
        style = native.get_style(indicator._hwnd, GWL_EXSTYLE)
        self.assertEqual(style & INDICATOR_STYLES, INDICATOR_STYLES)
        self.assertFalse(style & WS_EX_APPWINDOW)
        self.assertTrue(api.IsWindowVisible(indicator._hwnd))
        self.assertTrue(api.IsWindowVisible(indicator.canvas.winfo_id()))
        self.assertEqual(root.state(), "withdrawn")
        indicator.hide()
        root.update()
        self.assertFalse(api.IsWindowVisible(indicator._hwnd))
        self.assertEqual(api.GetForegroundWindow(), foreground_before)
        indicator.show("VoiceFlow test again")
        root.update()
        self.assertTrue(api.IsWindowVisible(indicator._hwnd))
        self.assertEqual(api.GetForegroundWindow(), foreground_before)
        # HWND and LONG_PTR declarations must retain all pointer bits on x64.
        self.assertEqual(native.set_style.restype, ctypes.c_ssize_t)
        self.assertEqual(native.get_style.restype, ctypes.c_ssize_t)


if __name__ == "__main__":
    unittest.main()
