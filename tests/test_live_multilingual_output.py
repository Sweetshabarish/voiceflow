"""Real UTF-16 INPUT arrays, mocked native sends; no audio or desktop input."""
import ctypes
from pathlib import Path
import time
import unittest
from unittest.mock import Mock, patch

from voiceflow.live_output import (
    LiveOutput, _KBDLLHOOKSTRUCT, _MSLLHOOKSTRUCT, _POINT, WM_KEYDOWN,
)
from voiceflow.windows import INPUT
from voiceflow.live_multilingual import MultilingualLiveRecognizer, _Run, SAMPLE_RATE


class _OutputHarness(unittest.TestCase):
    def setUp(self):
        self.output = LiveOutput(101, 202, allowed_keys={"F9"})
        self.output._api = Mock()
        self.output._api.user.GetAsyncKeyState.return_value = 0
        self.output._api.user.CallNextHookEx.return_value = 711
        self.output._thread = Mock()
        self.output._thread.is_alive.return_value = True
        self.output._active.set()
        self.output._started = True
        self.output._last_tick = time.monotonic()
        self.batches = []
        self.output._api.user.SendInput.side_effect = self.capture
        matches = patch.object(self.output, "_matches", return_value=True)
        matches.start()
        self.addCleanup(matches.stop)

    def capture(self, count, values, size):
        self.assertEqual(size, ctypes.sizeof(INPUT))
        self.assertEqual(count, len(values))
        # Copy the actual ctypes fields, so later assertions do not depend on
        # the lifetime of an INPUT array or only on the Python text tracker.
        self.batches.append(tuple((int(value.type), int(value.ki.wVk),
                                   int(value.ki.wScan), int(value.ki.dwFlags))
                                  for value in values))
        return count

    def assert_exact_unicode_stream(self, expected):
        entries = [entry for batch in self.batches for entry in batch]
        expected_bytes = expected.encode("utf-16-le")
        units = [int.from_bytes(expected_bytes[index:index + 2], "little")
                 for index in range(0, len(expected_bytes), 2)]
        expected_events = []
        for unit in units:
            expected_events.extend(((1, 0, unit, 0x0004), (1, 0, unit, 0x0006)))
        self.assertEqual(entries, expected_events)
        # No VK_BACK, Enter, Tab, Ctrl or other physical-key action appears.
        self.assertTrue(all(vk == 0 for _, vk, _, _ in entries))
        observed = b"".join(scan.to_bytes(2, "little") for _, _, scan, flags in entries if flags == 0x0004)
        self.assertEqual(observed.decode("utf-16-le"), expected)


class MultilingualOutputTests(_OutputHarness):

    def test_cumulative_hinglish_phrases_append_without_retyping_or_backspace(self):
        phrases = (
            "मैंने meeting का time 3 बजे रखा है।",
            "मैंने meeting का time 3 बजे रखा है। Please confirm कर देना।",
            "मैंने meeting का time 3 बजे रखा है। Please confirm कर देना। धन्यवाद!",
        )
        for phrase in phrases:
            self.assertTrue(self.output.update(phrase))
        sent_count = len(self.batches)
        self.assertTrue(self.output.update(phrases[-1]))  # Final callback repeats the last phrase.
        self.assertEqual(len(self.batches), sent_count)
        self.assertEqual(self.output.text, phrases[-1])
        self.assert_exact_unicode_stream(phrases[-1])

    def test_combining_devanagari_is_preserved_across_native_batch_boundaries(self):
        # The vowel sign falls in the next 16-code-point batch after its base.
        text = "x" * 15 + "कि क्ष त्र ज्ञ क़ क़ हिंदी English"
        self.assertTrue(self.output.update(text))
        self.assertGreater(len(self.batches), 1)
        self.assertEqual(self.output.text, text)
        self.assert_exact_unicode_stream(text)
        # Both decomposed KA+NUKTA and precomposed QA remain exactly as supplied.
        self.assertIn("क\u093c", self.output.text)
        self.assertIn("\u0958", self.output.text)

    def test_devanagari_smart_punctuation_symbols_and_surrogate_pairs_are_literal(self):
        text = "‘नमस्ते’ — project “VoiceFlow”: ₹५०, 3:30 बजे। 😀"
        self.assertTrue(self.output.update(text))
        self.assert_exact_unicode_stream(text)
        units = [scan for batch in self.batches for _, _, scan, flags in batch if flags == 0x0004]
        self.assertIn(0xD83D, units)
        self.assertIn(0xDE00, units)

    def test_punctuation_appended_to_completed_hindi_phrase_never_erases(self):
        for candidate in ("काम हो गया", "काम हो गया।", "काम हो गया। Done", "काम हो गया। Done!"):
            self.assertTrue(self.output.update(candidate))
        self.assert_exact_unicode_stream("काम हो गया। Done!")

    def test_long_mixed_session_can_append_beyond_revision_limit(self):
        cumulative = ""
        for index in range(15):
            cumulative += (" " if cumulative else "") + f"Meeting {index}: यह काम पूरा हो गया।"
            self.assertTrue(self.output.update(cumulative))
        self.assertGreater(len(cumulative), 256)
        self.assertEqual(self.output.text, cumulative)
        self.assert_exact_unicode_stream(cumulative)

    def test_held_ctrl_defers_then_only_latest_complete_multilingual_text_is_sent(self):
        self.output._guard.key(0xA2, True)
        self.assertFalse(self.output.update("नमस्ते"))
        self.assertFalse(self.output.update("नमस्ते team, आज meeting है।"))
        self.assertEqual(self.batches, [])
        self.assertEqual(self.output.text, "")
        self.output._guard.key(0xA2, False)
        self.assertTrue(self.output.update("नमस्ते team, आज meeting है।"))
        self.assert_exact_unicode_stream("नमस्ते team, आज meeting है।")

    def test_mid_phrase_modifier_deferral_resumes_exact_remaining_combining_marks(self):
        desired = "x" * 15 + "कि हमारी meeting अभी शुरू होगी।"
        def send_and_hold(count, values, size):
            result = self.capture(count, values, size)
            self.output._guard.key(0xA2, True)
            return result
        self.output._api.user.SendInput.side_effect = send_and_hold
        self.assertFalse(self.output.update(desired))
        self.assertEqual(self.output.text, desired[:16])
        self.output._guard.key(0xA2, False)
        self.output._api.user.SendInput.side_effect = self.capture
        self.assertTrue(self.output.update(desired))
        self.assert_exact_unicode_stream(desired)

    def test_hindi_revision_guard_remains_closed_without_erasing_any_character(self):
        original = "आज project पूरा होगा।"
        self.output.update(original)
        sent_count = len(self.batches)
        with self.assertRaisesRegex(RuntimeError, "Unicode"):
            self.output.update("आज project पूरा नहीं होगा।")
        self.assertFalse(self.output.active)
        self.assertEqual(self.output.text, original)
        self.assertEqual(len(self.batches), sent_count)
        self.assert_exact_unicode_stream(original)

    def test_combining_mark_revision_cannot_delete_unknown_editor_graphemes(self):
        self.output.update("कि")
        with self.assertRaisesRegex(RuntimeError, "Unicode"):
            self.output.update("की")
        self.assert_exact_unicode_stream("कि")

    def test_late_whisper_final_after_physical_typing_is_refused_in_same_native_field(self):
        original = "आज का update तैयार है।"
        self.output.update(original)
        event = _KBDLLHOOKSTRUCT(ord("A"), 0, 0, 0, 0)
        self.assertEqual(self.output._keyboard(0, WM_KEYDOWN, ctypes.addressof(event)), 711)
        self.assertFalse(self.output.active)
        self.assertTrue(self.output._matches())
        with self.assertRaisesRegex(RuntimeError, "keyboard"):
            self.output.update(original + " Please send it tomorrow.")
        self.assert_exact_unicode_stream(original)

    def test_late_final_after_click_or_scroll_never_appends_to_another_dom_field(self):
        for message in (0x0201, 0x020A, 0x020E):
            with self.subTest(message=message):
                output = LiveOutput(101, 202)
                output._api = self.output._api
                output._thread = self.output._thread
                output._active.set()
                output._last_tick = time.monotonic()
                with patch.object(output, "_matches", return_value=True):
                    event = _MSLLHOOKSTRUCT(_POINT(10, 10), 0, 0, 0, 0)
                    self.assertEqual(output._mouse(0, message, ctypes.addressof(event)), 711)
                    with self.assertRaisesRegex(RuntimeError, "clicked or scrolled"):
                        output.update("गलत field में मत लिखो।")
        self.assertEqual(self.batches, [])

    def test_final_after_close_keeps_existing_unicode_and_sends_nothing(self):
        self.output.update("यह text रहेगा।")
        self.output._thread.is_alive.return_value = False
        self.output.close()
        with self.assertRaisesRegex(RuntimeError, "no longer active"):
            self.output.update("यह text रहेगा। A late final.")
        self.assert_exact_unicode_stream("यह text रहेगा।")


class BackendOutputIntegrationTests(_OutputHarness):
    """Real decode-loop/boundary policy and real output arrays, fake PCM/Whisper."""

    def backend(self, timeline, hypotheses, interrupt_after_partial=False):
        partials, finals, errors, refused, snapshots = [], [], [], [], []
        def partial(text):
            self.output._last_tick = time.monotonic()
            try:
                self.output.update(text)
            except RuntimeError as exc:
                refused.append(str(exc))
            partials.append(text)
            if interrupt_after_partial:
                self.output._guard.key(ord("A"), True)
        def final(text):
            self.output._last_tick = time.monotonic()
            try:
                self.output.update(text)
            except RuntimeError as exc:
                refused.append(str(exc))
            finals.append(text)
        backend = MultilingualLiveRecognizer(Path("unused-model-cache"), partial, final,
            errors.append, settings={"local_model": "small", "language": "hi"})
        run = _Run(1)
        backend._run_state = run
        backend._generation = 1
        entire_audio = bytearray()
        # Distinct PCM values make accidental gaps/cuts detectable byte-for-byte.
        for index, voiced in enumerate(timeline):
            pcm = (index + 1).to_bytes(2, "little", signed=True) * 1600
            run.audio.put_nowait((run.frames, pcm, 0.1 if voiced else 0.0))
            run.frames += 1600
            run.pending += 1600
            entire_audio.extend(pcm)
        run.closed.set()  # A fake capture has finished; no microphone is opened.
        candidates = iter(hypotheses)
        def recognize(active_run, pcm):
            self.assertIs(active_run, run)
            snapshots.append(bytes(pcm))
            return next(candidates)
        with patch.object(backend, "_recognize", side_effect=recognize), \
                patch("voiceflow.live_multilingual._sounddevice", side_effect=AssertionError("No microphone")), \
                patch("voiceflow.live_multilingual._whisper", side_effect=AssertionError("No model loading")):
            backend._decode_loop(run)
        self.assertEqual(run.pending, 0)
        self.assertFalse(run.active)
        return backend, partials, finals, errors, refused, snapshots, bytes(entire_audio)

    def test_natural_phrases_keep_capture_audio_contiguous_and_append_real_unicode(self):
        timeline = [True] * 5 + [False] * 7 + [True] * 5 + [False] * 7
        candidates = [
            [(0.0, 0.2, "आज"), (0.2, 0.4, " meeting"), (0.4, 0.5, " है।")],
            [(0.3, 0.5, "Please"), (0.5, 0.7, " report"), (0.7, 0.8, " भेजो।")],
        ]
        _, partials, finals, errors, refused, snapshots, audio = self.backend(timeline, candidates)
        expected = "आज meeting है। Please report भेजो।"
        self.assertEqual(errors, [])
        self.assertEqual(refused, [])
        self.assertEqual(partials, ["आज meeting है।", expected])
        self.assertEqual(finals, [expected])
        self.assertEqual(snapshots[0], audio[:int(1.2 * SAMPLE_RATE) * 2])
        self.assertEqual(snapshots[1], audio[int(0.9 * SAMPLE_RATE) * 2:])
        self.assert_exact_unicode_stream(expected)

    def test_continuous_window_keeps_uncommitted_audio_and_time_overlap_preserves_repeat(self):
        timeline = [True] * 70
        candidates = [
            [(4.0, 4.8, "हाँ")],
            [(0.0, 0.35, "हाँ"), (0.55, 1.05, " हाँ"),
             (1.1, 1.6, " फिर"), (1.65, 2.55, " English")],
        ]
        _, partials, finals, errors, refused, snapshots, audio = self.backend(timeline, candidates)
        expected = "हाँ हाँ फिर English"
        self.assertEqual(errors, [])
        self.assertEqual(refused, [])
        self.assertEqual(partials, ["हाँ", expected])
        self.assertEqual(finals, [expected])
        self.assertEqual(snapshots[0], audio[:6 * SAMPLE_RATE * 2])
        trim = int((4.8 - 0.35) * SAMPLE_RATE)
        self.assertEqual(snapshots[1], audio[trim * 2:])
        self.assert_exact_unicode_stream(expected)

    def test_same_hindi_word_after_natural_pause_is_not_deduplicated(self):
        timeline = [True] * 5 + [False] * 7 + [True] * 5 + [False] * 7
        candidates = [[(0.0, 0.5, "नहीं")], [(0.3, 0.8, "नहीं")]]
        _, partials, finals, errors, refused, _, _ = self.backend(timeline, candidates)
        self.assertEqual(errors, [])
        self.assertEqual(refused, [])
        self.assertEqual(partials, ["नहीं", "नहीं नहीं"])
        self.assertEqual(finals, ["नहीं नहीं"])
        self.assert_exact_unicode_stream("नहीं नहीं")

    def test_delayed_backend_final_cannot_append_after_physical_activity(self):
        timeline = [True] * 5 + [False] * 7
        candidates = [[(0.0, 0.5, "यह मेरा draft है।")]]
        _, partials, finals, errors, refused, _, _ = self.backend(timeline, candidates, interrupt_after_partial=True)
        self.assertEqual(errors, [])
        self.assertEqual(partials, ["यह मेरा draft है।"])
        self.assertEqual(finals, ["यह मेरा draft है।"])
        self.assertEqual(len(refused), 1)
        self.assertIn("keyboard", refused[0])
        self.assert_exact_unicode_stream("यह मेरा draft है।")


if __name__ == "__main__":
    unittest.main()
