"""Flow mode logic, exercised with fake engines (no models, microphone or network)."""
import gc
import io
import struct
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from voiceflow import flow
from voiceflow.flow import (FlowEngine, FlowError, FlowSession, auto_languages, decide, safe_revision, split_long,
                            wanted_languages)


def pcm(seconds: float, amplitude: int = 0, rate: int = 16000) -> bytes:
    return struct.pack("<h", amplitude) * int(seconds * rate)


def wav(data: bytes, rate: int = 16000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(data)
    return buffer.getvalue()


class FakeEngine(FlowEngine):
    """Counts work instead of running real models."""

    def __init__(self, language="ta", checks=None):
        super().__init__(tempfile.gettempdir())
        self.language = language
        self.checks = list(checks or [])     # (language, confidence) answers for background checks
        self.calls = []
        self.streams = []
        self.stream_started = threading.Event()

    def missing(self, settings):
        return []

    def rank_language(self, samples, settings):
        self.calls.append(("rank", len(samples)))
        if self.checks:
            return self.checks.pop(0)
        return self.language, 0.1

    def choose_language(self, samples, settings):
        self.calls.append(("language", len(samples)))
        return self.language

    def indic(self, language, samples, cache=None):
        self.calls.append(("indic", language, len(samples)))
        return f"{language}:{len(samples)}"

    def stream_offline(self, samples, language="auto"):
        self.calls.append(("offline", language))
        return "offline text"

    def _stream_model(self):
        self.stream_started.set()
        return FakeStreamModel(self.streams)


class FakeStream:
    def __init__(self):
        self.samples = 0
        self.finished = False
        self.options = {}

    def set_option(self, name, value):
        self.options[name] = value

    def accept_waveform(self, rate, samples):
        self.samples += len(samples)

    def input_finished(self):
        self.finished = True


class FakeStreamModel:
    def __init__(self, record=None):
        self.record = record if record is not None else []

    def create_stream(self):
        self.stream = FakeStream()
        self.record.append(self.stream)
        return self.stream

    def is_ready(self, stream):
        return False

    def decode_stream(self, stream):
        pass

    def get_result(self, stream):
        language = stream.options.get("language")
        return f"  {language}   {stream.samples} samples " if stream.finished else ""


class SettingsTests(unittest.TestCase):
    def test_auto_languages_keep_only_supported_codes_in_order(self):
        self.assertEqual(auto_languages({"auto_languages": "TA, xx; en te ta"}), ["ta", "en", "te"])
        self.assertEqual(auto_languages({"auto_languages": "fr"}), ["en", "hi"])
        self.assertEqual(wanted_languages({"language": "te", "auto_languages": "en"}), ["te"])

    def test_unsupported_language_is_an_actionable_error(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(FlowError) as caught:
                FlowEngine(folder).missing({"language": "bn"})
        self.assertIn("Polished", str(caught.exception))

    def test_missing_lists_each_download_and_begin_refuses(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = FlowEngine(folder)
            needed = engine.missing({"language": "auto", "auto_languages": "en, ta, te"})
            self.assertEqual(needed, ["English + Hindi model", "Tamil model", "Telugu model",
                                      "language detector (Whisper small)"])
            self.assertEqual(engine.missing({"language": "ta"}), ["Tamil model"])
            self.assertFalse(engine.ready({"language": "en"}))
            with self.assertRaises(FlowError):
                engine.begin({"language": "en"})

    def test_indic_ready_requires_exact_file_sizes(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = FlowEngine(folder)
            target = Path(folder) / "indic-ta"
            target.mkdir()
            (target / "model.int8.onnx").write_bytes(b"short")
            (target / "tokens.txt").write_bytes(b"x")
            self.assertFalse(engine.indic_ready("ta"))


class SplitTests(unittest.TestCase):
    def test_short_audio_is_one_part_and_long_audio_is_cut_in_the_quiet(self):
        import numpy as np
        self.assertEqual(len(split_long(np.ones(16000 * 5, dtype=np.float32))), 1)
        audio = np.ones(16000 * 30, dtype=np.float32)
        audio[16000 * 10:16000 * 11] = 0          # a pause at 10-11 s
        audio[16000 * 21:16000 * 22] = 0          # and at 21-22 s
        parts = split_long(audio)
        self.assertEqual(sum(len(part) for part in parts), len(audio))
        self.assertTrue(all(len(part) <= 16000 * 14 for part in parts))
        self.assertTrue(10 <= len(parts[0]) / 16000 <= 11)


class DecideTests(unittest.TestCase):
    def test_english_is_shown_tentatively_and_locked_after_two_confident_checks(self):
        self.assertEqual(decide([(1.5, "en", 0.7)]), (None, True))
        self.assertEqual(decide([(1.5, "en", 0.4)]), (None, False))
        self.assertEqual(decide([(1.5, "en", 0.7), (2.4, "en", 0.9)]), ("en", True))

    def test_an_indian_language_needs_two_agreeing_checks_from_two_seconds(self):
        self.assertEqual(decide([(1.5, "ta", 0.68), (2.4, "ta", 0.9)]), (None, False))   # first check too early
        self.assertEqual(decide([(2.4, "kn", 0.15), (3.3, "kn", 0.57)]), (None, False))  # first too unsure
        self.assertEqual(decide([(2.4, "te", 0.54), (3.3, "te", 0.81)]), ("te", False))
        self.assertEqual(decide([(2.4, "hi", 0.9), (3.3, "ta", 0.9)]), (None, False))


class SessionTests(unittest.TestCase):
    settings = {"language": "auto", "auto_languages": "en, hi, ta, te, kn, ml"}

    def setUp(self):
        # Earlier UI tests leave Tk objects as cyclic garbage. Collect them here, on the
        # main thread, and keep the collector off while worker threads run: Tk objects
        # must never be finalized from a decoder thread when no main loop is running.
        gc.collect()
        gc.disable()
        self.addCleanup(gc.enable)

    def test_streaming_model_is_never_left_to_guess_the_language(self):
        # Regression: with "auto" the model wrote Indian-accented English in Devanagari.
        engine = FakeEngine("en")
        session = FlowSession(engine, self.settings)
        session.feed(pcm(0.5, 8000), 16000)
        text, language = session.finish(wav(pcm(0.5, 8000)))
        self.assertEqual(language, "en")
        self.assertTrue(engine.streams)
        self.assertTrue(all(stream.options["language"] in ("en", "hi") for stream in engine.streams))
        self.assertTrue(text.startswith("en "))

    def test_hindi_named_at_the_end_re_reads_the_audio_as_hindi(self):
        engine = FakeEngine("hi")
        session = FlowSession(engine, self.settings)
        session.feed(pcm(0.5, 8000), 16000)
        text, language = session.finish(wav(pcm(0.5, 8000)))
        self.assertEqual((language, text), ("hi", "hi 19200 samples"))   # + 0.7 s closing silence
        self.assertEqual([stream.options["language"] for stream in engine.streams], ["en", "hi"])

    def test_indian_language_named_at_the_end_uses_its_own_model(self):
        for code in ("ta", "te", "kn", "ml"):
            engine = FakeEngine(code)
            session = FlowSession(engine, self.settings)
            session.feed(pcm(0.5, 8000), 16000)
            self.assertEqual(session.finish(wav(pcm(0.5, 8000))), (f"{code}:8000", code))

    def test_english_uses_the_streaming_decoder_and_cleans_spaces(self):
        engine = FakeEngine("en")
        session = FlowSession(engine, {"language": "en"})
        session.feed(pcm(0.5, 8000), 16000)
        text, language = session.finish(wav(pcm(0.5, 8000)))
        self.assertEqual((language, text), ("en", "en 19200 samples"))
        self.assertNotIn("language", [call[0] for call in engine.calls])   # a pinned language is never re-detected

    def test_pinned_tamil_never_starts_the_streaming_decoder(self):
        engine = FakeEngine("ta")
        session = FlowSession(engine, {"language": "ta"})
        self.assertIsNone(session._thread)
        session.feed(pcm(0.5, 8000), 16000)
        self.assertEqual(session.finish(wav(pcm(0.5, 8000))), ("ta:8000", "ta"))
        self.assertFalse(engine.stream_started.is_set())

    def test_cancel_stops_feeding_and_is_repeatable(self):
        engine = FakeEngine("en")
        session = FlowSession(engine, {"language": "en"})
        session.cancel()
        session.cancel()
        session.feed(pcm(0.5, 8000), 16000)
        session._thread.join(timeout=5)
        self.assertFalse(session._thread.is_alive())
        self.assertEqual(session._frames, 0)

    def test_streaming_failure_is_reported_as_a_flow_error(self):
        engine = FakeEngine("en")
        with patch.object(engine, "_stream_model", side_effect=RuntimeError("boom")):
            session = FlowSession(engine, {"language": "en"})
            with self.assertRaises(FlowError):
                session.finish(wav(pcm(0.5, 8000)))


class GrowingStreamModel(FakeStreamModel):
    """Becomes ready once per audio block and hears one more word each time."""
    words = "hello this is voice flow speaking".split()

    def create_stream(self):
        stream = super().create_stream()
        stream.blocks = stream.decoded = 0
        original = stream.accept_waveform
        def accept(rate, samples):
            original(rate, samples)
            stream.blocks += 1
        stream.accept_waveform = accept
        return stream

    def is_ready(self, stream):
        return stream.decoded < stream.blocks

    def decode_stream(self, stream):
        stream.decoded += 1

    def get_result(self, stream):
        return " ".join(self.words[:stream.decoded])


class LiveTests(unittest.TestCase):
    settings = {"language": "auto", "auto_languages": "en, hi, ta, te, kn, ml"}

    def setUp(self):
        gc.collect()
        gc.disable()
        self.addCleanup(gc.enable)
        self.partials = []

    def _speak(self, session, seconds, after_each=None):
        audio = b""
        for index in range(int(seconds * 10)):
            block = pcm(0.1, 8000)
            audio += block
            session.feed(block, 16000)
            thread = session._lid_thread
            if thread is not None:
                thread.join()
            threading.Event().wait(0.03)            # let the decoder threads run between blocks
            if after_each:
                after_each(index)
        return audio

    def test_safe_revision_allows_appends_and_ascii_rewrites_only(self):
        self.assertTrue(safe_revision("hello wor", "hello world"))
        self.assertTrue(safe_revision("hello word", "hello world again"))
        self.assertTrue(safe_revision("so " * 200, "नमस्ते"))     # Latin text may be replaced wholesale
        self.assertFalse(safe_revision("नमस्ते दुनिया", "नमस्ते दुनिये"))
        self.assertTrue(safe_revision("नमस्ते", "नमस्ते दुनिया"))

    def test_pinned_english_reports_words_while_speaking_and_holds_the_newest(self):
        engine = FakeEngine("en")
        engine._stream_model = lambda: GrowingStreamModel()
        session = FlowSession(engine, {"language": "en"}, on_partial=self.partials.append)
        for _ in range(4):
            session.feed(pcm(0.1, 8000), 16000)
        for _ in range(100):                           # the decoder thread reports as it catches up
            if self.partials and self.partials[-1] == "hello this is":
                break
            threading.Event().wait(0.02)
        text, language = session.finish(wav(pcm(0.4, 8000)))
        self.assertEqual(self.partials[-1], "hello this is")      # the newest word is held back
        self.assertTrue(all(later.startswith(earlier) for earlier, later in zip(self.partials, self.partials[1:])))
        self.assertEqual(language, "en")
        self.assertTrue(text.startswith("hello this is voice"))

    def test_automatic_english_appears_after_the_first_confident_check(self):
        engine = FakeEngine("en", checks=[("en", 0.9), ("en", 0.95)])
        engine._stream_model = lambda: GrowingStreamModel()
        session = FlowSession(engine, self.settings, on_partial=self.partials.append)
        shown_early = []
        self._speak(session, 1.2, lambda index: shown_early.append(list(self.partials)))
        self.assertEqual(shown_early[-1], [])            # nothing before the first check
        self._speak(session, 1.5)
        text, language = session.finish(wav(pcm(2.7, 8000)))
        self.assertTrue(self.partials and self.partials[0].startswith("hello"))
        self.assertEqual(language, "en")

    def test_automatic_hindi_replaces_tentative_english_once_confirmed(self):
        engine = FakeEngine("hi", checks=[("en", 0.7), ("hi", 0.6), ("hi", 0.8)])
        hindi = "यह एक परीक्षा है अब".split()
        def model():
            stream_model = GrowingStreamModel()
            original = stream_model.get_result
            stream_model.get_result = lambda stream: (" ".join(hindi[:stream.decoded])
                                                      if stream.options.get("language") == "hi" else original(stream))
            return stream_model
        engine._stream_model = model
        session = FlowSession(engine, self.settings, on_partial=self.partials.append)
        audio = self._speak(session, 4.5)
        session.finish(wav(audio))
        self.assertTrue(any(part.isascii() and part for part in self.partials))        # English shown first
        self.assertTrue(self.partials[-1].startswith("यह"))                           # then replaced by Hindi
        devanagari = [part for part in self.partials if not part.isascii()]
        self.assertTrue(all(later.startswith(earlier) for earlier, later in zip(devanagari, devanagari[1:])))

    def test_unsure_indian_language_is_typed_only_at_the_pause(self):
        engine = FakeEngine("kn", checks=[("en", 0.3), ("te", 0.32), ("kn", 0.3), ("te", 0.3)] * 3)
        engine._stream_model = lambda: GrowingStreamModel()
        session = FlowSession(engine, self.settings, on_partial=self.partials.append)
        audio = self._speak(session, 5.0)
        text, language = session.finish(wav(audio))
        self.assertEqual(self.partials, [])
        self.assertEqual(language, "kn")
        self.assertTrue(text.startswith("kn:"))

    def test_confirmed_tamil_is_typed_live_with_stable_words(self):
        engine = FakeEngine("ta", checks=[("ta", 0.2), ("ta", 0.71), ("ta", 0.95)])
        engine._stream_model = lambda: GrowingStreamModel()
        engine.indic = lambda language, samples, cache=None: " ".join(f"w{i}" for i in range(len(samples) // 8000))
        with patch.object(flow, "INDIC_LIVE_INTERVAL", 0.2):
            session = FlowSession(engine, self.settings, on_partial=self.partials.append)
            audio = self._speak(session, 5.0)
            text, language = session.finish(wav(audio))
        self.assertEqual(language, "ta")
        self.assertTrue(self.partials, "Tamil words should appear while speaking")
        self.assertTrue(all(part.startswith("w0") for part in self.partials))
        self.assertTrue(all(later.startswith(earlier) for earlier, later in zip(self.partials, self.partials[1:])))


class DownloadTests(unittest.TestCase):
    def test_fetch_rejects_wrong_checksum_and_leaves_nothing_behind(self):
        class Response(io.BytesIO):
            headers = {}
            def __enter__(self): return self
            def __exit__(self, *args): return False
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "model.onnx"
            with patch.object(flow.urllib.request, "urlopen", return_value=Response(b"abc")):
                with self.assertRaises(FlowError):
                    FlowEngine._fetch("https://example.invalid/m", target, 3, "0" * 64, lambda _m: None, "test")
            self.assertEqual(list(Path(folder).iterdir()), [])
            with self.assertRaises(FlowError):
                FlowEngine._fetch("http://example.invalid/m", target, None, None, lambda _m: None, "test")


if __name__ == "__main__":
    unittest.main()
