import io
import importlib.util
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch
import urllib.error
import wave

from voiceflow.transcribe import Transcriber, TranscriptionError, _NoRedirect, _cloud_audio


def wav_bytes(frames=100):
    result = io.BytesIO()
    with wave.open(result, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(16000)
        writer.writeframes(b"\x01\x00" * frames)
    return result.getvalue()


class TranscriberTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.engine = Transcriber(Path(self.temporary.name))

    def response(self, data=b'{"text":" Hello world. "}'):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = data
        return response

    def test_local_missing_model_does_not_download_or_use_network(self):
        with patch("urllib.request.build_opener") as network:
            with self.assertRaisesRegex(TranscriptionError, "Download"):
                self.engine.transcribe(wav_bytes(), {"provider": "local"})
            network.assert_not_called()

    def test_local_prepare_rejects_path_traversal(self):
        with self.assertRaises(TranscriptionError):
            self.engine.prepare_local("../secret")

    def test_partial_model_is_not_ready(self):
        model = self.engine.cache_dir / "base"
        model.mkdir()
        (model / "model.bin").write_bytes(b"partial")
        self.assertFalse(self.engine.local_ready("base"))

    def test_local_uses_memory_offline_model_and_vad(self):
        model_path = self.engine.cache_dir / "base"
        model_path.mkdir()
        for name in (".ready", "model.bin", "config.json", "tokenizer.json"):
            (model_path / name).write_bytes(b"placeholder")
        model_class = MagicMock()
        model_class.return_value.transcribe.return_value = (
            iter([types.SimpleNamespace(text=" Hello"), types.SimpleNamespace(text=" world. ")]), None,
        )
        samples = object()
        with patch.object(self.engine, "_whisper_class", return_value=model_class), patch("voiceflow.transcribe._decode_audio", return_value=samples):
            result = self.engine.transcribe(wav_bytes(), {"language": "hi"})
        self.assertEqual(result, "Hello world.")
        self.assertTrue(model_class.call_args.kwargs["local_files_only"])
        self.assertTrue(model_class.return_value.transcribe.call_args.kwargs["vad_filter"])
        self.assertIs(model_class.return_value.transcribe.call_args.args[0], samples)
        self.assertEqual(model_class.return_value.transcribe.call_args.kwargs["language"], "hi")
        self.assertIn("VoiceFlow", model_class.return_value.transcribe.call_args.kwargs["initial_prompt"])

    def test_cloud_request_fields_current_model(self):
        with patch("urllib.request.build_opener") as factory:
            factory.return_value.open.return_value = self.response()
            result = self.engine.transcribe(wav_bytes(), {"provider": "cloud", "language": "hi"}, "test-secret")
        self.assertEqual(result, "Hello world.")
        request = factory.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.openai.com/v1/audio/transcriptions")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-secret")
        self.assertIn(b'name="languages[]"\r\n\r\nhi', request.data)
        self.assertNotIn(b'name="language"', request.data)
        self.assertIn(b"gpt-transcribe", request.data)
        self.assertIn(wav_bytes(), request.data)
        self.assertIn(b'name="prompt"', request.data)
        self.assertIn(b"only when actually spoken", request.data)

    def test_legacy_cloud_language_field(self):
        with patch("urllib.request.build_opener") as factory:
            factory.return_value.open.return_value = self.response()
            self.engine.transcribe(wav_bytes(), {"provider": "cloud", "language": "en", "cloud_model": "whisper-1"}, "test-secret")
        self.assertIn(b'name="language"\r\n\r\nen', factory.return_value.open.call_args.args[0].data)
        self.assertNotIn(b"languages[]", factory.return_value.open.call_args.args[0].data)

    def test_cloud_missing_key_does_not_send_audio(self):
        with patch("urllib.request.build_opener") as factory:
            with self.assertRaisesRegex(TranscriptionError, "API key"):
                self.engine.transcribe(wav_bytes(), {"provider": "cloud"})
            factory.assert_not_called()

    def test_cloud_http_errors_do_not_leak_key_or_server_body(self):
        with patch("urllib.request.build_opener") as factory:
            factory.return_value.open.side_effect = urllib.error.HTTPError(
                "https://api.openai.com", 401, "test-secret", {}, io.BytesIO(b"test-secret"),
            )
            with self.assertRaises(TranscriptionError) as caught:
                self.engine.transcribe(wav_bytes(), {"provider": "cloud"}, "test-secret")
        self.assertIn("API key was rejected", str(caught.exception))
        self.assertNotIn("test-secret", str(caught.exception))

    def test_cloud_malformed_json_has_actionable_error(self):
        with patch("urllib.request.build_opener") as factory:
            factory.return_value.open.return_value = self.response(b"not json")
            with self.assertRaisesRegex(TranscriptionError, "unreadable"):
                self.engine.transcribe(wav_bytes(), {"provider": "cloud"}, "test-key")

    def test_cloud_redirect_is_blocked(self):
        self.assertIsNone(_NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.example"))

    def test_invalid_audio_rejected_before_request(self):
        with patch("urllib.request.build_opener") as factory:
            for data in (b"", b"not a recording", wav_bytes(0)):
                with self.assertRaises(TranscriptionError):
                    self.engine.transcribe(data, {"provider": "cloud"}, "test-key")
            factory.assert_not_called()

    def test_small_audio_not_reencoded(self):
        recording = wav_bytes()
        self.assertIs(_cloud_audio(recording), recording)

    @unittest.skipUnless(importlib.util.find_spec("faster_whisper"), "Local speech dependencies are not installed")
    def test_high_rate_cloud_audio_resamples_below_limit(self):
        original = io.BytesIO()
        with wave.open(original, "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(96000)
            writer.writeframes(b"\x00\x00" * 96000 * 10)
        with patch("voiceflow.transcribe.MAX_AUDIO_BYTES", 500_000):
            converted = _cloud_audio(original.getvalue())
        self.assertLess(len(converted), 500_000)
        with wave.open(io.BytesIO(converted), "rb") as reader:
            self.assertEqual(reader.getframerate(), 16000)
            self.assertEqual(reader.getnchannels(), 1)
            self.assertAlmostEqual(reader.getnframes() / 16000, 10, places=2)


if __name__ == "__main__":
    unittest.main()
