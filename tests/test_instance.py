import tempfile
import unittest
from pathlib import Path

from voiceflow.instance import Instance


class InstanceTests(unittest.TestCase):
    def test_second_instance_signals_first_without_acquiring_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            first, second = Instance(Path(directory)), Instance(Path(directory))
            try:
                self.assertTrue(first.acquire())
                self.assertFalse(second.acquire())
                second.signal("settings")
                self.assertEqual(first.consume(), "settings")
                self.assertIsNone(first.consume())
                second.signal("quit")
                self.assertEqual(first.consume(), "quit")
                first.close()
                self.assertTrue(second.acquire())
            finally:
                first.close()
                second.close()

    def test_stale_signals_not_replayed_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            instance = Instance(Path(directory))
            instance.signal("quit")
            try:
                self.assertTrue(instance.acquire())
                self.assertIsNone(instance.consume())
            finally:
                instance.close()

    def test_unknown_command_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                Instance(Path(directory)).signal("../../bad")
