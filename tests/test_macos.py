"""macOS back end logic, with Quartz/AppKit/pynput replaced by fakes (runs on any OS)."""
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch


def _fake_modules():
    quartz = types.ModuleType("Quartz")
    quartz.posted = []
    quartz.flags = 0
    for name, value in dict(kCGEventSourceStateHIDSystemState=1, kCGEventFlagMaskControl=1 << 18,
                            kCGEventFlagMaskShift=1 << 17, kCGEventFlagMaskAlternate=1 << 19,
                            kCGEventFlagMaskCommand=1 << 20, kCGEventSourceUserData=42, kCGHIDEventTap=0).items():
        setattr(quartz, name, value)

    class Event(dict):
        pass

    def create(source, code, down):
        return Event(code=code, down=down, text="", flags=None, user=None)

    quartz.CGEventCreateKeyboardEvent = create
    quartz.CGEventKeyboardSetUnicodeString = lambda e, n, s: e.__setitem__("text", s)
    quartz.CGEventSetIntegerValueField = lambda e, f, v: e.__setitem__("user", v)
    quartz.CGEventSetFlags = lambda e, f: e.__setitem__("flags", f)
    quartz.CGEventPost = lambda tap, e: quartz.posted.append(dict(e))
    quartz.CGEventSourceFlagsState = lambda state: quartz.flags

    keyboard = types.ModuleType("pynput.keyboard")

    class Key:
        pass
    for name in ("ctrl", "ctrl_l", "ctrl_r", "alt", "alt_l", "alt_r", "shift", "shift_l", "shift_r", "cmd",
                 "cmd_l", "cmd_r", "f8", "f9", "space", "esc", "caps_lock", "enter"):
        setattr(Key, name, object())

    class Listener:
        IS_TRUSTED = True
        instances = []

        def __init__(self, on_press=None, on_release=None, on_click=None, on_scroll=None):
            self.on_press, self.on_release, self.on_click, self.on_scroll = on_press, on_release, on_click, on_scroll
            Listener.instances.append(self)

        def start(self):
            pass

        def wait(self):
            pass

        def stop(self):
            pass

    keyboard.Key, keyboard.Listener = Key, Listener
    mouse = types.ModuleType("pynput.mouse")
    mouse.Listener = Listener
    pynput = types.ModuleType("pynput")
    pynput.keyboard, pynput.mouse = keyboard, mouse
    return {"Quartz": quartz, "pynput": pynput, "pynput.keyboard": keyboard, "pynput.mouse": mouse}


class Char:
    def __init__(self, char):
        self.char = char


class MacBackendTests(unittest.TestCase):
    def setUp(self):
        self.mods = _fake_modules()
        self.patch = patch.dict(sys.modules, self.mods)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        sys.modules.pop("voiceflow.macos", None)
        from voiceflow import macos
        self.macos = macos
        self.quartz = self.mods["Quartz"]
        self.Key = self.mods["pynput.keyboard"].Key
        self.Listener = self.mods["pynput.keyboard"].Listener
        self.Listener.instances.clear()
        macos._last_own_event[0] = 0.0
        self.fg = patch.object(macos, "foreground_window", return_value=4242)
        self.focus = patch.object(macos, "current_focus", return_value=77)
        self.trusted = patch.object(macos, "accessibility_trusted", return_value=True)
        for item in (self.fg, self.focus, self.trusted):
            item.start()
            self.addCleanup(item.stop)

    def typed(self):
        return "".join(e["text"] for e in self.quartz.posted if e["down"])

    def test_typing_marks_events_never_adds_modifiers_and_uses_shift_return_for_lines(self):
        self.macos.type_text("Hello नमस्ते\nBye", 4242, 77)
        self.assertEqual(self.typed(), "Hello नमस्तेBye")
        self.assertTrue(all(e["user"] == self.macos.MAGIC for e in self.quartz.posted))
        returns = [e for e in self.quartz.posted if e["code"] == 36]
        self.assertEqual(len(returns), 2)                                   # key down + up
        self.assertTrue(all(e["flags"] == self.quartz.kCGEventFlagMaskShift for e in returns))
        self.assertTrue(all(e["flags"] == 0 for e in self.quartz.posted if e["code"] != 36))

    def test_typing_refuses_another_app_or_field(self):
        with self.assertRaises(RuntimeError):
            self.macos.type_text("hi", 1111, 77)
        with self.assertRaises(RuntimeError):
            self.macos.type_text("hi", 4242, 99)
        self.assertEqual(self.quartz.posted, [])

    def test_typing_requires_accessibility_permission(self):
        with patch.object(self.macos, "accessibility_trusted", return_value=False):
            with self.assertRaises(RuntimeError) as caught:
                self.macos.type_text("hi", 4242, 77)
        self.assertIn("Accessibility", str(caught.exception))

    def test_hotkeys_toggle_cancel_insert_and_ignore_own_events(self):
        calls = []
        keys = self.macos.Hotkeys(lambda: calls.append("t"), lambda: calls.append("c"), lambda: calls.append("i"))
        keys.start()
        keys._press(self.Key.f9); keys._release(self.Key.f9)
        keys._press(self.Key.f9); keys._press(self.Key.f9)                 # autorepeat fires once
        keys._release(self.Key.f9)
        keys._press(self.Key.ctrl); keys._press(self.Key.alt); keys._press(self.Key.esc)
        keys._release(self.Key.esc); keys._press(Char("V"))
        keys._release(self.Key.ctrl); keys._release(self.Key.alt)
        self.macos._last_own_event[0] = time.monotonic()
        keys._press(self.Key.f9)                                            # our own synthetic key
        self.assertEqual(calls, ["t", "t", "c", "i"])

    def test_ctrl_alone_held_fires_once_and_other_keys_spoil_it(self):
        from voiceflow import ctrl_hold
        fired = threading.Event()
        count = []
        hold = self.macos.CtrlHold(lambda: (count.append(1), fired.set()))
        with patch.object(ctrl_hold, "THRESHOLD_SECONDS", 0.15):
            hold.start()
            hold._press(self.Key.ctrl)
            self.assertTrue(fired.wait(1.0))
            time.sleep(0.2)
            hold._release(self.Key.ctrl)
            hold._press(self.Key.ctrl); hold._press(Char("c"))              # Ctrl+C is never a hold
            time.sleep(0.3)
            hold.stop()
        self.assertEqual(len(count), 1)

    def test_live_output_appends_rewrites_english_and_stops_on_keys_or_clicks(self):
        reasons = []
        out = self.macos.LiveOutput(4242, 77, on_interrupt=reasons.append, allowed_keys=("F9",))
        out.start()
        self.assertTrue(out.update("hello wor"))
        self.assertTrue(out.update("hello world"))
        self.assertTrue(out.update("hello there"))                          # erase "world", type "there"
        self.assertEqual(out.text, "hello there")
        backspaces = [e for e in self.quartz.posted if e["code"] == 51 and e["down"]]
        self.assertEqual(len(backspaces), len("world"))
        self.quartz.flags = self.quartz.kCGEventFlagMaskControl
        self.assertFalse(out.update("hello there friend"))                  # Ctrl held: wait, type nothing
        self.assertEqual(out.text, "hello there")
        self.quartz.flags = 0
        self.assertTrue(out.finalize("Hello there.\nThanks "))
        self.assertEqual(out.text, "Hello there.\nThanks ")
        self.macos._last_own_event[0] = 0.0                                  # a real key, after our typing
        keyboard_listener = self.Listener.instances[0]
        keyboard_listener.on_press(self.Key.f9)                              # finish key is allowed
        self.assertEqual(reasons, [])
        keyboard_listener.on_press(Char("a"))
        self.assertEqual(len(reasons), 1)
        with self.assertRaises(RuntimeError):
            out.update("anything")
        out.close()

    def test_live_output_click_or_field_change_stops_it(self):
        reasons = []
        out = self.macos.LiveOutput(4242, 77, on_interrupt=reasons.append)
        out.start()
        self.Listener.instances[1].on_click(0, 0, None, True)
        self.assertIn("clicked", reasons[0])
        out2 = self.macos.LiveOutput(4242, 77, on_interrupt=reasons.append)
        out2.start()
        with patch.object(self.macos, "current_focus", return_value=5):
            with self.assertRaises(RuntimeError):
                out2.update("hi")
        self.assertIn("changed", reasons[-1])


if __name__ == "__main__":
    unittest.main()
