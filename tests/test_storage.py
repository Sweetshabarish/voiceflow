import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from voiceflow.storage import DEFAULT_SETTINGS, Store


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name)
        self.store = Store(self.path)

    def test_bad_or_missing_settings_recover_to_defaults(self):
        self.assertEqual(self.store.load_settings(), DEFAULT_SETTINGS)
        (self.path / "settings.json").write_text("{broken", encoding="utf-8")
        self.assertEqual(self.store.load_settings(), DEFAULT_SETTINGS)

    def test_settings_cannot_persist_api_keys_or_invalid_values(self):
        self.store.save_settings({"provider": "cloud", "api_key": "secret", "microphone": True, "local_model": "../../x"})
        content = (self.path / "settings.json").read_text(encoding="utf-8")
        self.assertNotIn("secret", content)
        settings = self.store.load_settings()
        self.assertEqual(settings["provider"], "cloud")
        self.assertIsNone(settings["microphone"])
        self.assertEqual(settings["local_model"], "base")

    def test_history_unicode_limit_and_order(self):
        for index in range(102):
            self.store.add_history(f"नमस्ते {index}", "local")
        history = self.store.load_history()
        self.assertEqual(len(history), 100)
        self.assertEqual(history[0]["text"], "नमस्ते 101")
        self.assertEqual(history[-1]["text"], "नमस्ते 2")

    def test_ctrl_hold_migrates_old_settings_and_persists_opt_out(self):
        self.store.save_settings({"toggle_key": "F9"})
        self.assertTrue(self.store.load_settings()["hold_ctrl"])
        self.store.save_settings({"hold_ctrl": False})
        self.assertFalse(self.store.load_settings()["hold_ctrl"])
        self.store.save_settings({"hold_ctrl": "false"})
        self.assertTrue(self.store.load_settings()["hold_ctrl"])

    def test_disabling_history_does_not_save_new_transcripts(self):
        self.store.save_settings({**DEFAULT_SETTINGS, "keep_history": False})
        self.assertIsNone(self.store.add_history("private", "cloud"))
        self.assertFalse((self.path / "history.json").exists())

    def test_clear_history(self):
        self.store.add_history("something", "local")
        self.store.clear_history()
        self.assertEqual(self.store.load_history(), [])

    def test_atomic_failure_preserves_previous_settings(self):
        self.store.save_settings(DEFAULT_SETTINGS)
        original = (self.path / "settings.json").read_bytes()
        with patch("voiceflow.storage.os.replace", side_effect=OSError("disk error")):
            with self.assertRaises(OSError):
                self.store.save_settings({"provider": "cloud"})
        self.assertEqual((self.path / "settings.json").read_bytes(), original)
        self.assertEqual(list(self.path.glob("*.tmp")), [])

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI integration")
    def test_api_key_dpapi_roundtrip_and_delete(self):
        key = "test-key-only-not-a-real-credential"
        self.store.save_api_key(key)
        ciphertext = (self.path / "api-key.dpapi").read_bytes()
        self.assertNotIn(key.encode(), ciphertext)
        self.assertEqual(self.store.load_api_key(), key)
        self.store.save_api_key("")
        self.assertEqual(self.store.load_api_key(), "")
        self.assertFalse((self.path / "api-key.dpapi").exists())

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI integration")
    def test_corrupt_api_key_gives_no_secret_in_error(self):
        (self.path / "api-key.dpapi").write_bytes(b"invalid encrypted key")
        with self.assertRaisesRegex(RuntimeError, "Save your key again"):
            self.store.load_api_key()


class FlowSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = Store(Path(self.temporary.name))

    def test_flow_settings_round_trip(self):
        self.store.save_settings({"dictation_mode": "flow", "local_model": "large-v3-turbo", "pause_seconds": 1.5,
                                  "hold_seconds": 1, "auto_languages": "EN; ta te, zz9", "smart_format": False,
                                  "autostart": True, "replacements": " ener core => EnerCore ", "snippets": "a => b"})
        settings = self.store.load_settings()
        self.assertEqual(settings["dictation_mode"], "flow")
        self.assertEqual(settings["local_model"], "large-v3-turbo")
        self.assertEqual((settings["pause_seconds"], settings["hold_seconds"]), (1.5, 1.0))
        self.assertEqual(settings["auto_languages"], "en, ta, te")
        self.assertFalse(settings["smart_format"])
        self.assertTrue(settings["autostart"])
        self.assertEqual(settings["replacements"], "ener core => EnerCore")

    def test_out_of_range_or_wrongly_typed_flow_values_fall_back(self):
        self.store.save_settings({"pause_seconds": 0.1, "hold_seconds": "fast", "smart_format": "yes",
                                  "replacements": 5, "auto_languages": ["en"], "snippets": "x" * 20000})
        settings = self.store.load_settings()
        for name in ("pause_seconds", "hold_seconds", "smart_format", "replacements", "auto_languages"):
            self.assertEqual(settings[name], DEFAULT_SETTINGS[name], name)
        self.assertEqual(len(settings["snippets"]), 12000)


class RecordingTests(unittest.TestCase):
    def test_only_the_newest_recordings_are_kept_and_off_by_default(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder))
            self.assertFalse(store.load_settings()["keep_recordings"])
            for index in range(5):
                store.save_recording(b"RIFF" + bytes([index]), {"language": "ta", "recognised": "வணக்கம்"}, keep=3)
            saved = sorted((Path(folder) / "recordings").glob("*"))
            self.assertEqual(len([p for p in saved if p.suffix == ".wav"]), 3)
            self.assertEqual(len([p for p in saved if p.suffix == ".json"]), 3)
            self.assertIn("வணக்கம்", [p for p in saved if p.suffix == ".json"][-1].read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
