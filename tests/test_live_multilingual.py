"""Offline lifecycle and segmentation regressions; never open a microphone."""
from pathlib import Path
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

from voiceflow.live_multilingual import MultilingualLiveRecognizer, LiveError, _BoundaryUnclear


def eventually(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(.005)
    return bool(predicate())


def result(items):
    words = [types.SimpleNamespace(start=start, end=end, word=text) for start, end, text in items]
    return [types.SimpleNamespace(text="".join(item.word for item in words), words=words)], object()


class FakeStream:
    def __init__(self, callback, timeline, **_kwargs):
        self.callback, self.timeline = callback, timeline
        self.active = self.closed = False

    def start(self):
        self.active = True
        self.timeline.append("start")

    def feed(self, speech=True, frames=1600, status=False):
        self.callback((b"\x00\x10" if speech else b"\0\0") * frames, frames, None, status)

    def abort(self):
        self.active = False
        self.timeline.append("abort")

    def close(self):
        self.closed = True
        self.timeline.append("close")


class MultilingualTests(unittest.TestCase):
    def setUp(self):
        self.timeline, self.partials, self.finals, self.errors, self.levels = [], [], [], [], []
        self.terminal = threading.Event()
        def final(text):
            self.timeline.append("final")
            self.finals.append(text)
            self.terminal.set()
        def error(text):
            self.timeline.append("error")
            self.errors.append(text)
            self.terminal.set()
        self.live = MultilingualLiveRecognizer(Path("unused"), self.partials.append, final, error,
            self.levels.append, lambda: self.timeline.append("ready"),
            settings={"local_model":"small","language":"hi","vocabulary":"VoiceFlow, meeting"})
        self.live.ready = Mock(return_value=True)
        self.model = Mock()
        self.model.transcribe.return_value = result([(0.1,.3," मुझे"),(.3,.5," meeting"),(.5,.9," चाहिए।")])
        self.live._model = Mock(return_value=self.model)
        self.streams = []
        def create(**kwargs):
            stream = FakeStream(timeline=self.timeline, **kwargs)
            self.streams.append(stream)
            return stream
        self.sd = types.SimpleNamespace(RawInputStream=Mock(side_effect=create))
        patcher = patch("voiceflow.live_multilingual._sounddevice", return_value=self.sd)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        run = self.live._run_state
        if run:
            run.close_failed = False
        self.live.cancel()
        if run and run.decoder:
            run.decoder.join(3)

    def start(self):
        self.live.start(device=4)
        self.assertTrue(eventually(lambda: self.streams and self.streams[-1].active), self.errors)
        return self.streams[-1]

    def phrase(self, stream, speech=10, silence=7):
        for _ in range(speech):
            stream.feed()
        for _ in range(silence):
            stream.feed(False)

    def finish(self):
        self.live.finish()
        self.assertTrue(self.terminal.wait(3), self.errors)
        self.live._run_state.decoder.join(3)

    def test_mixed_script_phrases_are_append_only_and_final_is_once_after_close(self):
        self.model.transcribe.side_effect = [
            result([(.1,.3," मुझे"),(.3,.5," meeting"),(.5,.9," चाहिए।")]),
            result([(.35,.65," हाँ"),(.65,.9," हाँ।")])]
        stream = self.start()
        self.phrase(stream)
        self.assertTrue(eventually(lambda: len(self.partials)==1), self.errors)
        self.assertEqual(self.partials, ["मुझे meeting चाहिए।"])
        self.phrase(stream)
        self.assertTrue(eventually(lambda: len(self.partials)==2), self.errors)
        self.assertEqual(self.partials[1], "मुझे meeting चाहिए। हाँ हाँ।")
        self.finish()
        self.live.finish()
        self.assertEqual(self.finals, [self.partials[-1]])
        self.assertLess(self.timeline.index("close"), self.timeline.index("final"))
        self.assertEqual(self.timeline[:2], ["start", "ready"])
        options = self.model.transcribe.call_args.kwargs
        self.assertEqual(options["language"], "hi")
        self.assertEqual(options["task"], "transcribe")
        self.assertEqual(options["beam_size"], 3)
        self.assertTrue(options["word_timestamps"])
        self.assertFalse(options["condition_on_previous_text"])
        self.assertIn("meeting", options["hotwords"])

    def test_finish_closes_mic_without_waiting_for_lazy_inference(self):
        entered, release = threading.Event(), threading.Event()
        def decode(*_args, **_kwargs):
            def segments():
                entered.set()
                release.wait(3)
                yield result([(.1,.8," Hello.")])[0][0]
            return segments(), object()
        self.model.transcribe.side_effect = decode
        stream = self.start()
        self.phrase(stream)
        self.assertTrue(entered.wait(2))
        started = time.monotonic()
        self.live.finish()
        self.assertLess(time.monotonic()-started, .3)
        self.assertTrue(stream.closed)
        self.assertFalse(self.finals)
        release.set()
        self.assertTrue(self.terminal.wait(3), self.errors)
        self.assertEqual(self.finals, ["Hello."])

    def test_cancel_during_inference_closes_immediately_and_suppresses_all_text(self):
        entered, release = threading.Event(), threading.Event()
        def decode(*_args, **_kwargs):
            entered.set()
            release.wait(3)
            return result([(.1,.8," stale")])
        self.model.transcribe.side_effect = decode
        stream = self.start()
        self.phrase(stream)
        self.assertTrue(entered.wait(2))
        started = time.monotonic()
        self.live.cancel()
        self.assertLess(time.monotonic()-started, .3)
        self.assertTrue(stream.closed)
        self.assertFalse(self.live.running)
        release.set()
        self.live._run_state.decoder.join(3)
        self.assertEqual((self.partials,self.finals,self.errors), ([],[],[]))

    def test_meter_continues_while_decoder_is_blocked(self):
        entered, release = threading.Event(), threading.Event()
        def decode(*_args, **_kwargs):
            entered.set()
            release.wait(3)
            return result([(.1,.8," Hello.")])
        self.model.transcribe.side_effect = decode
        stream = self.start()
        self.phrase(stream)
        self.assertTrue(entered.wait(2))
        count = len(self.levels)
        stream.feed()
        self.assertTrue(eventually(lambda: len(self.levels)>count))
        self.assertGreater(self.levels[-1], 0)
        self.live.cancel()
        release.set()

    def test_backlog_overflow_fails_visibly_without_finalizing_missing_audio(self):
        self.live.MAX_PENDING_SECONDS = 3
        entered, release = threading.Event(), threading.Event()
        def decode(*_args, **_kwargs):
            entered.set()
            release.wait(3)
            return result([(.1,.8," should not appear")])
        self.model.transcribe.side_effect = decode
        stream = self.start()
        self.phrase(stream)
        self.assertTrue(entered.wait(2))
        for _ in range(20):
            stream.feed()
        self.assertTrue(eventually(lambda: stream.closed))
        release.set()
        self.assertTrue(self.terminal.wait(3))
        self.assertIn("fell behind", self.errors[0])
        self.assertFalse(self.partials)
        self.assertFalse(self.finals)

    def test_continuous_windows_retain_uncommitted_audio_and_do_not_duplicate_overlap(self):
        self.live.FIRST_WINDOW_SECONDS=1
        self.live.WINDOW_SECONDS=1.2
        self.live.EDGE_SECONDS=.3
        self.live.OVERLAP_SECONDS=.2
        self.model.transcribe.side_effect=[
            result([(.1,.3," hello"),(.4,.6," world"),(.8,1," next")]),
            result([(0,.2," world"),(.4,.6," next"),(.8,1," repeat")]),
            result([(0,.2," next"),(.4,.6," repeat")])]
        stream=self.start()
        for _ in range(10): stream.feed()
        self.assertTrue(eventually(lambda: len(self.partials)==1),self.errors)
        self.assertEqual(self.partials[0],"hello world")
        for _ in range(6): stream.feed()
        self.assertTrue(eventually(lambda: len(self.partials)==2),self.errors)
        self.assertEqual(self.partials[1],"hello world next")
        self.finish()
        self.assertEqual(self.finals,["hello world next repeat"])
        lengths=[len(call.args[0]) for call in self.model.transcribe.call_args_list]
        self.assertEqual(lengths[0],16000)
        self.assertLessEqual(abs(lengths[1]-19200),1)
        self.assertLessEqual(abs(lengths[2]-12800),1)
        self.assertTrue(all(b.startswith(a) for a,b in zip(self.partials,self.partials[1:])))

    def test_later_repeated_words_are_not_globally_deduplicated(self):
        words=[(0,.3," नहीं"),(.6,.9," नहीं"),(1,1.2," नहीं")]
        fresh=self.live._new_words(words,2.1,2.3," नहीं",last_word_start=2.1)
        self.assertEqual([word[2] for word in fresh],[" नहीं"," नहीं"])

    def test_uncertain_overlap_is_rejected_without_guessing_a_splice(self):
        with self.assertRaises(_BoundaryUnclear):
            self.live._new_words([(0,.5," altered"),(.6,.9," next")],2,2.3," previous")

    def test_invalid_timestamps_fail_without_inserting(self):
        self.model.transcribe.return_value=result([(.1,float("nan")," unsafe")])
        stream=self.start()
        self.phrase(stream)
        self.assertTrue(self.terminal.wait(3))
        self.assertFalse(self.partials)
        self.assertIn("timing",self.errors[0])
        self.assertTrue(stream.closed)

    def test_missing_timestamps_do_not_silently_discard_recognized_audio(self):
        self.model.transcribe.return_value=([types.SimpleNamespace(text="recognized",words=[])],object())
        stream=self.start()
        self.phrase(stream)
        self.assertTrue(self.terminal.wait(3))
        self.assertFalse(self.finals)
        self.assertIn("timing",self.errors[0])

    def test_silence_never_calls_model_or_generates_text(self):
        stream=self.start()
        for _ in range(40): stream.feed(False)
        self.finish()
        self.model.transcribe.assert_not_called()
        self.assertEqual(self.finals,[""])
        self.assertFalse(self.partials)

    def test_audio_status_error_closes_before_error(self):
        stream=self.start()
        stream.feed(status=True)
        self.assertTrue(self.terminal.wait(3))
        self.assertTrue(stream.closed)
        self.assertLess(self.timeline.index("close"),self.timeline.index("error"))
        self.assertFalse(self.finals)

    def test_final_overlap_only_completes_without_duplicating_or_error(self):
        self.live.FIRST_WINDOW_SECONDS=1
        self.live.EDGE_SECONDS=.3
        self.live.OVERLAP_SECONDS=.2
        self.model.transcribe.side_effect=[
            result([(.1,.3," hello"),(.4,.6," world")]),
            result([(0,.2," world")])]
        stream=self.start()
        for _ in range(7): stream.feed()
        for _ in range(3): stream.feed(False)
        self.assertTrue(eventually(lambda: len(self.partials)==1),self.errors)
        self.finish()
        self.assertEqual(self.partials,["hello world"])
        self.assertEqual(self.finals,["hello world"])
        self.assertFalse(self.errors)

    def test_regressing_word_end_times_are_rejected(self):
        self.model.transcribe.return_value=result([(.1,.9," one"),(.2,.3," two")])
        stream=self.start()
        self.phrase(stream)
        self.assertTrue(self.terminal.wait(3))
        self.assertIn("timing",self.errors[0])
        self.assertFalse(self.partials)

    def test_repeated_word_crossing_boundary_is_not_deleted_by_text_match(self):
        with self.assertRaises(_BoundaryUnclear):
            self.live._new_words([(.55,.8," very")],0,.6," very",last_word_start=.3)

    def test_missing_model_never_opens_microphone(self):
        self.live.ready.return_value=False
        with self.assertRaises(LiveError): self.live.start()
        self.sd.RawInputStream.assert_not_called()


if __name__=="__main__":
    unittest.main()

