"""Offline Hindi/English phrase dictation with append-only cumulative output.

The microphone and meter run independently of Whisper. No network, downloads,
audio files, translation, or generative rewriting are used. Callbacks must only
enqueue UI work. finish()/cancel() close the microphone without joining inference.
"""
from __future__ import annotations

import array
from dataclasses import dataclass, field
import math
from pathlib import Path
import queue
import threading
import time
import unicodedata

SAMPLE_RATE = 16000
BLOCK_FRAMES = 1600
_MODEL_LOCK = threading.Lock()
_MODELS = {}
_DECODE_LOCK = threading.Lock()


class LiveError(RuntimeError):
    pass


def _reject_repetition(text):
    tokens = text.split()
    for width in range(1, 9):
        for start in range(max(0, len(tokens) - width * 6 + 1)):
            block = tokens[start:start + width]
            if block and tokens[start:start + width * 6] == block * 6:
                raise LiveError("Unreliable repeated speech was blocked. Please try again; no guessed text was inserted.")


class _BoundaryUnclear(LiveError):
    pass


def _sounddevice():
    try:
        import sounddevice
        return sounddevice
    except (ImportError, OSError) as exc:
        raise LiveError("Microphone support is missing. Run setup.ps1 and restart VoiceFlow.") from exc


def _whisper():
    from faster_whisper import WhisperModel
    return WhisperModel


def _normalized(word):
    return "".join(ch.casefold() for ch in unicodedata.normalize("NFC", word)
                   if unicodedata.category(ch)[0] in "LNM")


@dataclass
class _Run:
    generation: int
    audio: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=310))
    levels: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=1))
    finish: threading.Event = field(default_factory=threading.Event)
    cancel: threading.Event = field(default_factory=threading.Event)
    fault: threading.Event = field(default_factory=threading.Event)
    closed: threading.Event = field(default_factory=threading.Event)
    stream_lock: threading.Lock = field(default_factory=threading.Lock)
    counts_lock: threading.Lock = field(default_factory=threading.Lock)
    stream: object = None
    frames: int = 0
    pending: int = 0
    active: bool = True
    close_failed: bool = False
    failure: str = ""
    text: str = ""
    decoder: object = None


class MultilingualLiveRecognizer:
    MAX_SECONDS = 300
    MAX_PENDING_SECONDS = 30
    PAUSE_SECONDS = 0.65
    FIRST_WINDOW_SECONDS = 6.0
    WINDOW_SECONDS = 8.0
    MAX_WINDOW_SECONDS = 24.0
    EDGE_SECONDS = 1.0
    OVERLAP_SECONDS = 0.35
    PRE_ROLL_SECONDS = 0.3
    VOICE_RMS = 0.004

    def __init__(self, cache_dir, on_partial, on_final, on_error,
                 on_level=None, on_ready=None, settings=None):
        self.settings = dict(settings or {})
        self.settings.setdefault("local_model", "small")
        self.settings.setdefault("language", "hi")
        model = self.settings["local_model"]
        if model not in ("tiny", "base", "small"):
            raise LiveError("Choose an installed Whisper model: tiny, base, or small.")
        self.model_dir = Path(cache_dir) / model
        self.on_partial, self.on_final, self.on_error = on_partial, on_final, on_error
        self.on_level, self.on_ready = on_level, on_ready
        self._lock = threading.RLock()
        self._generation = 0
        self._run_state = None
        self._warmup_thread = None

    def ready(self):
        return all((self.model_dir / name).is_file()
                   for name in (".ready", "model.bin", "config.json", "tokenizer.json"))

    @property
    def running(self):
        with self._lock:
            return bool(self._run_state and self._run_state.active)

    @property
    def duration(self):
        with self._lock:
            return self._run_state.frames / SAMPLE_RATE if self._run_state else 0.0

    def _model(self):
        if not self.ready():
            raise LiveError("Download the selected Whisper model in Settings before using multilingual live typing.")
        path = self.model_dir.resolve()
        with _MODEL_LOCK:
            if path not in _MODELS:
                try:
                    _MODELS[path] = _whisper()(str(path), device="cpu",
                        compute_type="int8", local_files_only=True)
                except Exception as exc:
                    raise LiveError("The offline Whisper model could not load. Check its installation in Settings.") from exc
            return _MODELS[path]

    def warmup(self):
        with self._lock:
            if self._warmup_thread and self._warmup_thread.is_alive():
                return
            def load():
                try:
                    self._model()
                except Exception:
                    pass
            self._warmup_thread = threading.Thread(target=load, daemon=True,
                                                   name="VoiceFlow multilingual preload")
            self._warmup_thread.start()

    def start(self, device=None):
        with self._lock:
            old = self._run_state
            if old and old.close_failed:
                raise LiveError("Restart VoiceFlow: the multilingual microphone could not close safely.")
            if old and old.active:
                raise LiveError("Multilingual live dictation is already running.")
            if not self.ready():
                raise LiveError("Download the selected Whisper model in Settings before using multilingual live typing.")
            self._generation += 1
            run = self._run_state = _Run(self._generation)
            run.decoder = threading.Thread(target=self._decode_loop, args=(run,), daemon=True,
                                            name="VoiceFlow multilingual decoder")
            run.decoder.start()
            threading.Thread(target=self._meter, args=(run,), daemon=True,
                             name="VoiceFlow multilingual meter").start()
            threading.Thread(target=self._capture, args=(run, device), daemon=True,
                             name="VoiceFlow multilingual microphone").start()

    def _emit(self, run, callback, *values):
        with self._lock:
            if self._run_state is not run or run.generation != self._generation or run.cancel.is_set():
                return
            if callback:
                try:
                    callback(*values)
                except Exception:
                    pass

    def _fail(self, run, message):
        run.failure = message
        run.fault.set()
        run.finish.set()

    def _close_capture(self, run):
        # Recognition never owns this lock. A slow decoder cannot hold the mic open.
        if not run.stream_lock.acquire(timeout=2):
            run.close_failed = True
            raise LiveError("The microphone is still opening or stopping. Restart VoiceFlow before recording again.")
        try:
            if run.stream is not None:
                stream = run.stream
                try:
                    try:
                        stream.abort()
                    finally:
                        stream.close()
                except Exception as exc:
                    run.close_failed = True
                    raise LiveError("The microphone could not close. Restart VoiceFlow before recording again.") from exc
                finally:
                    run.stream = None
            run.closed.set()
        finally:
            run.stream_lock.release()

    def finish(self):
        with self._lock:
            run = self._run_state
            if not run or not run.active:
                return
            run.finish.set()
        self._close_capture(run)

    def cancel(self):
        with self._lock:
            run = self._run_state
            self._generation += 1
            if not run:
                return
            run.cancel.set()
            run.finish.set()
            run.active = False
        self._close_capture(run)
        if run.close_failed:
            raise LiveError("The microphone could not close. Restart VoiceFlow before recording again.")

    def _capture(self, run, device):
        def callback(data, frames, _timing, status):
            if run.finish.is_set() or run.cancel.is_set() or run.fault.is_set():
                return
            if status:
                self._fail(run, "Microphone audio was interrupted. Text already typed is preserved; please try again.")
                return
            with run.counts_lock:
                count = min(frames, max(0, int(self.MAX_SECONDS * SAMPLE_RATE) - run.frames))
                pcm = bytes(data)[:count * 2]
                if len(pcm) != count * 2:
                    self._fail(run, "The microphone returned incomplete audio. Please try again.")
                    return
                if count:
                    values = array.array("h", pcm)
                    rms = min(1.0, math.sqrt(sum(x*x for x in values) / count) / 32768)
                    if run.pending + count > self.MAX_PENDING_SECONDS * SAMPLE_RATE:
                        self._fail(run, "Speech processing fell behind. Text already typed is preserved; start a shorter phrase.")
                        return
                    try:
                        run.audio.put_nowait((run.frames, pcm, rms))
                    except queue.Full:
                        self._fail(run, "Speech processing fell behind. Text already typed is preserved; please try again.")
                        return
                    run.frames += count
                    run.pending += count
                    try:
                        run.levels.put_nowait(rms)
                    except queue.Full:
                        try:
                            run.levels.get_nowait()
                            run.levels.put_nowait(rms)
                        except (queue.Empty, queue.Full):
                            pass  # Meter samples may coalesce; audio never does.
                if run.frames >= int(self.MAX_SECONDS * SAMPLE_RATE):
                    run.finish.set()
        try:
            with run.stream_lock:
                if run.finish.is_set() or run.cancel.is_set():
                    run.closed.set()
                    return
                run.stream = _sounddevice().RawInputStream(samplerate=SAMPLE_RATE,
                    blocksize=BLOCK_FRAMES, device=device, channels=1, dtype="int16",
                    latency="low", callback=callback)
                if not run.finish.is_set() and not run.cancel.is_set():
                    run.stream.start()
                    self._emit(run, self.on_ready)
            started = time.monotonic()
            while not run.finish.wait(0.05):
                if time.monotonic() - started >= self.MAX_SECONDS:
                    run.finish.set()
        except Exception:
            self._fail(run, "The microphone could not start. Check the selected input device and try again.")
        finally:
            try:
                self._close_capture(run)
            except LiveError as exc:
                self._fail(run, str(exc))

    def _meter(self, run):
        while not run.closed.is_set() and not run.cancel.is_set():
            try:
                value = run.levels.get(timeout=0.05)
            except queue.Empty:
                continue
            self._emit(run, self.on_level, value)

    def _release(self, run, frames):
        with run.counts_lock:
            run.pending = max(0, run.pending - frames)

    def _recognize(self, run, pcm):
        # Only one decoder call may run at a time, including cancelled generations.
        while not _DECODE_LOCK.acquire(timeout=0.05):
            if run.cancel.is_set() or run.fault.is_set():
                return []
        try:
            if run.cancel.is_set() or run.fault.is_set():
                return []
            import numpy as np
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
            vocabulary = " ".join(str(self.settings.get("vocabulary", "VoiceFlow, ChatGPT, Claude")).split())[:2000]
            prompt = ("Transcribe the original mixed Hindi and English speech. "
                      "Hindi uses Devanagari; English words keep Latin spelling. Do not translate.")
            if vocabulary:
                prompt += " Possible spellings, only when actually spoken: " + vocabulary
            language = self.settings.get("language", "hi")
            segments, _ = self._model().transcribe(samples,
                language=None if language == "auto" else language, task="transcribe",
                beam_size=3, temperature=0, vad_filter=True,
                condition_on_previous_text=False, word_timestamps=True,
                initial_prompt=prompt, hotwords=vocabulary or None)
            segments = list(segments)  # Inference happens while this iterator is consumed.
            if run.cancel.is_set() or run.fault.is_set():
                return []
            _reject_repetition(" ".join(segment.text for segment in segments))
            words = []
            previous = previous_end = -0.01
            duration = len(samples) / SAMPLE_RATE
            for segment in segments:
                for word in (segment.words or []):
                    start, end = float(word.start), float(word.end)
                    if (not math.isfinite(start) or not math.isfinite(end) or start < -0.05
                            or end < start or start < previous - 0.02 or end < previous_end - 0.02 or end > duration + 0.15
                            or not isinstance(word.word, str)):
                        raise LiveError("Speech timing was inconsistent. Text already typed is preserved; please try again.")
                    previous, previous_end = start, end
                    words.append((max(0.0, start), min(duration, end), word.word))
            if not words and any(segment.text.strip() for segment in segments):
                raise LiveError("Speech word timing was unavailable. Text already typed is preserved; please try again.")
            return words
        finally:
            _DECODE_LOCK.release()

    @staticmethod
    def _new_words(words, offset, committed_end, last_word, cutoff=None, last_word_start=None):
        """Only the audio overlap can be deduplicated; later repeats are retained."""
        result = []
        for start, end, text in words:
            start, end = start + offset, end + offset
            if end <= committed_end + 0.015:
                continue
            if start < committed_end - 0.02:
                overlap = max(0.0, committed_end - start)
                if (last_word_start is not None and abs(start - last_word_start) <= 0.15
                        and overlap >= 0.6 * max(0.01, end - start)
                        and _normalized(text) and _normalized(text) == _normalized(last_word)):
                    continue
                raise _BoundaryUnclear("The phrase boundary is unclear; keep speaking briefly or try a shorter phrase.")
            if cutoff is not None and end > cutoff:
                break
            if text.strip():
                result.append((start, end, text))
        return result

    def _decode_loop(self, run):
        buffer = bytearray()
        base = 0
        last_voice = 0
        has_voice = False
        committed_end = -1.0
        last_word = ""
        last_word_start = None
        window = self.FIRST_WINDOW_SECONDS
        complete = False
        error = ""
        try:
            while not run.cancel.is_set():
                if run.fault.is_set():
                    raise LiveError(run.failure)
                try:
                    frame_start, pcm, rms = run.audio.get(timeout=0.05)
                except queue.Empty:
                    if not run.closed.is_set():
                        continue
                    final_input = True
                else:
                    final_input = False
                    if not buffer:
                        base = frame_start
                    expected = base + len(buffer) // 2
                    if expected != frame_start:
                        raise LiveError("An audio gap was detected. Text already typed is preserved; please try again.")
                    buffer.extend(pcm)
                    if rms >= self.VOICE_RMS:
                        has_voice = True
                        last_voice = frame_start + len(pcm) // 2
                if run.fault.is_set():
                    raise LiveError(run.failure)
                if not has_voice:
                    if final_input:
                        complete = True
                        break
                    retain = int(self.PRE_ROLL_SECONDS * SAMPLE_RATE)
                    trim = max(0, len(buffer) // 2 - retain)
                    if trim:
                        del buffer[:trim * 2]
                        base += trim
                        self._release(run, trim)
                    continue
                end_frame = base + len(buffer) // 2
                silence = (end_frame - last_voice) / SAMPLE_RATE
                natural = silence >= self.PAUSE_SECONDS
                continuous = len(buffer) / (2 * SAMPLE_RATE) >= window
                if not (natural or continuous or final_input):
                    continue
                words = self._recognize(run, bytes(buffer))
                if run.cancel.is_set():
                    break
                if run.fault.is_set():
                    raise LiveError(run.failure)
                cutoff = None if natural or final_input else end_frame / SAMPLE_RATE - self.EDGE_SECONDS
                try:
                    fresh = self._new_words(words, base / SAMPLE_RATE, committed_end, last_word, cutoff, last_word_start)
                except _BoundaryUnclear:
                    if natural or final_input or len(buffer) / (2 * SAMPLE_RATE) >= self.MAX_WINDOW_SECONDS:
                        raise
                    window = min(self.MAX_WINDOW_SECONDS, window + 2)
                    continue
                overlap_only = (bool(words) and (natural or final_input)
                    and max(end for _start, end, _text in words) + base / SAMPLE_RATE <= committed_end + 0.015
                    and last_voice / SAMPLE_RATE <= committed_end + 0.15)
                if not fresh and not overlap_only:
                    if final_input or natural or len(buffer) / (2 * SAMPLE_RATE) >= self.MAX_WINDOW_SECONDS:
                        raise LiveError("Speech could not be recognized reliably. Text already typed is preserved; please try again.")
                    window = min(self.MAX_WINDOW_SECONDS, window + 2)
                    continue
                addition = " ".join("".join(word[2] for word in fresh).split())
                if addition:
                    _reject_repetition(run.text + " " + addition)
                    run.text = (run.text + " " + addition).strip()
                    if len(run.text) > 50000:
                        raise LiveError("The transcript reached its limit. Start another dictation.")
                    self._emit(run, self.on_partial, run.text)
                if fresh:
                    last_word_start, committed_end, last_word = fresh[-1]
                if final_input:
                    complete = True
                    break
                if natural:
                    retain = min(len(buffer) // 2, int(self.PRE_ROLL_SECONDS * SAMPLE_RATE))
                    trim = len(buffer) // 2 - retain
                    del buffer[:trim * 2]
                    base += trim
                    self._release(run, trim)
                    has_voice = False
                    window = self.FIRST_WINDOW_SECONDS
                else:
                    # Keep all uncommitted audio plus overlap, never a blind time cut.
                    trim = max(0, int((committed_end - self.OVERLAP_SECONDS) * SAMPLE_RATE) - base)
                    trim = min(trim, len(buffer) // 2)
                    del buffer[:trim * 2]
                    base += trim
                    self._release(run, trim)
                    window = self.WINDOW_SECONDS
        except Exception as exc:
            error = str(exc) if isinstance(exc, LiveError) else "Local speech recognition failed. Text already typed is preserved; please try again."
        finally:
            run.finish.set()
            try:
                self._close_capture(run)
            except LiveError as exc:
                error = str(exc)
                complete = False
            with self._lock:
                run.active = False
            while True:
                try:
                    run.audio.get_nowait()
                except queue.Empty:
                    break
            buffer.clear()
            with run.counts_lock:
                run.pending = 0
            if error:
                self._emit(run, self.on_error, error)
            elif complete:
                self._emit(run, self.on_final, run.text)


LiveMultilingualRecognizer = MultilingualLiveRecognizer

