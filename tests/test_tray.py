import threading
import types
import unittest
from unittest.mock import Mock, patch

from voiceflow.tray import Tray


class FakeMenuItem:
    def __init__(self, text, action, **kwargs):
        self.text = text
        self.action = action
        self.default = kwargs.get("default", False)
        self.enabled = kwargs.get("enabled", True)


class FakeMenu:
    SEPARATOR = object()

    def __init__(self, *items):
        self.items = items


class FakeIcon:
    HAS_NOTIFICATION = True

    def __init__(self, name, image, title, menu):
        self.name = name
        self.image = image
        self.title = title
        self.menu = menu
        self.visible = False
        self.stopped = threading.Event()
        self.updated = 0
        self.notifications = []

    def run(self, setup):
        setup(self)
        self.stopped.wait(2)

    def stop(self):
        self.visible = False
        self.stopped.set()

    def update_menu(self):
        self.updated += 1

    def notify(self, message, title):
        self.notifications.append((message, title))


class TrayTests(unittest.TestCase):
    def setUp(self):
        self.callbacks = {name: Mock() for name in ("settings", "history", "exit", "cancel")}
        self.tray = Tray(*(self.callbacks[name] for name in ("settings", "history", "exit", "cancel")))
        self.library = types.SimpleNamespace(Icon=FakeIcon, MenuItem=FakeMenuItem, Menu=FakeMenu)
        self.module_patch = patch("voiceflow.tray._load_library", return_value=self.library)
        self.module_patch.start()
        self.addCleanup(self.module_patch.stop)
        self.image_patch = patch("voiceflow.tray._create_icon_image", return_value=object())
        self.image_patch.start()
        self.addCleanup(self.image_patch.stop)
        self.addCleanup(self.tray.stop)

    def items(self):
        return [item for item in self.tray._icon.menu.items if isinstance(item, FakeMenuItem)]

    def test_start_waits_for_visible_icon_and_stop_is_repeatable(self):
        self.tray.start()
        self.assertTrue(self.tray.available)
        self.assertTrue(self.tray._icon.visible)
        self.assertTrue(self.tray._thread.daemon)
        original = self.tray._thread
        self.tray.start()
        self.assertIs(self.tray._thread, original)
        self.tray.stop()
        self.tray.stop()
        self.assertFalse(self.tray.available)
        self.assertFalse(self.tray._icon.visible)

    def test_menu_callbacks_and_noninteractive_recording_shortcut(self):
        self.tray.start()
        entries = self.items()
        self.assertTrue(entries[0].default)
        for prefix, callback in (("Open settings", "settings"), ("History", "history"),
                                 ("Cancel dictation", "cancel"), ("Quit VoiceFlow", "exit")):
            item = next(entry for entry in entries if entry.text.startswith(prefix))
            item.action(self.tray._icon, item)
            self.callbacks[callback].assert_called_once_with()
        record = next(item for item in entries if item.text.startswith("Dictate:"))
        self.assertFalse(record.enabled)
        self.assertIsNone(record.action)

    def test_update_exposes_actual_shortcuts(self):
        self.tray.update("Ready", "Ctrl+Shift+Space", "Ctrl+Shift+Escape", "Ctrl+Alt+V")
        self.tray.start()
        self.tray.update("Listening", "Alt+F7", "Alt+F8", "Alt+F9")
        texts = [item.text for item in self.items()]
        self.assertIn("Status: Listening", texts)
        self.assertIn("Dictate: Alt+F7", texts)
        self.assertIn("Insert last: Alt+F9", texts)
        self.assertIn("Cancel dictation (Alt+F8)", texts)
        self.assertIn("Listening", self.tray._icon.title)
        self.assertEqual(self.tray._icon.updated, 1)

    def test_start_failure_is_visible_to_caller(self):
        class BrokenIcon(FakeIcon):
            def run(self, setup):
                raise OSError("No shell")
        self.library.Icon = BrokenIcon
        with self.assertRaisesRegex(RuntimeError, "tray could not start"):
            self.tray.start()
        self.assertFalse(self.tray.available)

    def test_start_timeout_stops_icon_and_does_not_claim_ready(self):
        class SlowIcon(FakeIcon):
            def run(self, setup):
                self.stopped.wait(2)
        self.library.Icon = SlowIcon
        with patch("voiceflow.tray.START_TIMEOUT", 0.02):
            with self.assertRaisesRegex(RuntimeError, "did not become ready"):
                self.tray.start()
        self.assertTrue(self.tray._icon.stopped.is_set())
        self.assertFalse(self.tray.available)

    def test_notifications_are_bounded_and_failures_nonfatal(self):
        self.assertFalse(self.tray.notify("Ready"))
        self.tray.start()
        self.assertTrue(self.tray.notify("R" * 1000, "T" * 100))
        message, title = self.tray._icon.notifications[0]
        self.assertEqual(len(message), 240)
        self.assertEqual(len(title), 63)
        self.tray._icon.notify = Mock(side_effect=OSError("Notifications disabled"))
        self.assertFalse(self.tray.notify("Ready"))
        self.assertTrue(self.tray.available)

    def test_callbacks_after_stop_are_ignored(self):
        self.tray.start()
        item = self.items()[0]
        self.tray.stop()
        item.action(self.tray._icon, item)
        self.callbacks["settings"].assert_not_called()


if __name__ == "__main__":
    unittest.main()
