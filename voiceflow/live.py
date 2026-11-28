"""Offline English dictation that delivers revisable text while audio arrives.

Callbacks run on a worker thread; enqueue GUI events rather than touching widgets.
Partial and final texts are cumulative for the whole session. Partials can revise
earlier words in the current utterance. Endpointed utterances are retained. No
audio is saved, uploaded, or retained after the bounded processing queue drains.
"""
from __future__ import annotations

import array
import json
import math
from pathlib import Path
import queue
import threading
import time
from typing import Callable


SAMPLE_RATE = 16000
BLOCK_FRAMES = 1600
REQUIRED_FILES = ("am/final.mdl", "conf/model.conf", "graph/Gr.fst", "graph/HCLr.fst")
# Vosk Models are immutable; each session still gets its own KaldiRecognizer.
# Keep strong references so a temporary preload instance warms future sessions.
_MODEL_CACHE: dict[Path, object] = {}
_MODEL_CACHE_LOCK = threading.Lock()


class LiveError(RuntimeError):
    pass


def _vosk():
    try:
        import vosk
        vosk.SetLogLevel(-1)
        return vosk
    except (ImportError, OSError) as exc:
        raise LiveError("Live speech components are missing. Run setup.ps1, then restart VoiceFlow.") from exc


def _sounddevice():
    try:
        import sounddevice
        return sounddevice
    except (ImportError, OSError) as exc:
        raise LiveError("Microphone components are missing. Run setup.ps1, then restart VoiceFlow.") from exc


def _text(result: str, field: str) -> str:
    try:
        data = json.loads(result)
        value = data.get(field, "")
        if not isinstance(value, str) or len(value) > 50000:
            raise ValueError("Invalid recognition text")
        return " ".join(value.split())
    except (ValueError, TypeError, AttributeError) as exc:
        raise LiveError("The live speech engine returned an invalid result. Please try again.") from exc


class LiveRecognizer:
    """One microphone, one recognizer worker, and at most two seconds of queued audio.

    ready() means installed, not loaded. warmup() preloads asynchronously and never
    records. start() is asynchronous too. finish() requests a final; cancel()
    suppresses every subsequent callback and waits up to three seconds for close.
    A close failure prevents reuse, because exclusive microphone ownership could
    no longer be guaranteed. Callbacks should be fast and must not block.
    """
    MAX_SECONDS = 300
    QUEUE_BLOCKS = 20
    CANCEL_TIMEOUT = 3.0

    def __init__(self, model_dir: Path, on_partial: Callable[[str], None],
                 on_final: Callable[[str], None], on_error: Callable[[str], None],
                 on_level: Callable[[float], None] | None = None,
                 on_ready: Callable[[], None] | None = None):
        self.model_dir = Path(model_dir)
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_error = on_error
        self.on_level = on_level
        self.on_ready = on_ready
        self._lock = threading.RLock()
        self._model_lock = threading.Lock()
        self._model = None
        self._warmup_thread = None
        self._thread = None
        self._generation = 0
        self._active = False
        self._frames = 0
        self._cancel = threading.Event()
        self._finish = threading.Event()
        self._close_failed = False

    @property
    def running(self) -> bool:
        with self._lock:
            return self._active

    @property
    def duration(self) -> float:
        with self._lock:
            return self._frames / SAMPLE_RATE

    def ready(self) -> bool:
        return (self.model_dir / ".ready").is_file() and all(
            (self.model_dir / name).is_file() for name in REQUIRED_FILES)

    def _load_model(self):
        with self._model_lock:
            if self._model is None:
                if not self.ready():
                    raise LiveError("Download the offline English speech model before using Live typing.")
                path = self.model_dir.resolve()
                with _MODEL_CACHE_LOCK:
                    if path not in _MODEL_CACHE:
                        try:
                            _MODEL_CACHE[path] = _vosk().Model(str(path))
                        except LiveError:
                            raise
                        except Exception as exc:
                            raise LiveError("The offline English model could not load. Download it again in Settings.") from exc
                    self._model = _MODEL_CACHE[path]
            return self._model

    def warmup(self) -> None:
        """Preload in the background; a later start reports any model-load error."""
        with self._lock:
            if self._model is not None or (self._warmup_thread and self._warmup_thread.is_alive()):
                return
            def load():
                try:
                    self._load_model()
                except Exception:
                    pass  # start() retries and reports through its own generation.
            self._warmup_thread = threading.Thread(target=load, daemon=True,
                                                   name="VoiceFlow live model preload")
            self._warmup_thread.start()

    def start(self, device=None) -> None:
        with self._lock:
            if self._close_failed:
                raise LiveError("The live microphone could not close. Restart VoiceFlow before recording.")
            if self._thread and self._thread.is_alive():
                raise LiveError("Live speech is already running or still stopping.")
            if not self.ready():
                raise LiveError("Download the offline English speech model before using Live typing.")
            self._generation += 1
            generation = self._generation
            self._cancel = threading.Event()
            self._finish = threading.Event()
            self._frames = 0
            self._active = True
            self._thread = threading.Thread(target=self._run,
                args=(device, generation, self._cancel, self._finish),
                daemon=True, name="VoiceFlow live dictation")
            self._thread.start()

    def finish(self) -> None:
        """Stop accepting audio and asynchronously deliver one cumulative final."""
        with self._lock:
            if self._active:
                self._finish.set()

    def cancel(self) -> None:
        with self._lock:
            self._generation += 1
            self._cancel.set()
            self._finish.set()
            self._active = False
            thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=self.CANCEL_TIMEOUT)
            if thread.is_alive():
                raise LiveError("The live microphone is still stopping. Wait a moment before recording again.")
        with self._lock:
            if self._close_failed:
                raise LiveError("The live microphone could not close. Restart VoiceFlow before recording.")

    def _emit(self, generation: int, callback, *values) -> None:
        # Serializing delivery with cancel prevents stale callbacks after cancel
        # returns. GUI callbacks must only enqueue, never wait for the UI thread.
        with self._lock:
            if generation != self._generation or self._cancel.is_set() or callback is None:
                return
            try:
                callback(*values)
            except Exception:
                pass

    def _create_decoder(self, model):
        return _vosk().KaldiRecognizer(model, SAMPLE_RATE)

    def _run(self, device, generation: int, cancel: threading.Event,
             finish: threading.Event) -> None:
        chunks = queue.Queue(maxsize=self.QUEUE_BLOCKS)
        fault = threading.Event()
        failure = ""
        stream = None
        committed: list[str] = []
        last_partial = ""
        final_text = ""
        completed = False

        def capture(data, frames, _timing, status):
            # No recognition, user callbacks, logging, or file IO in PortAudio.
            if cancel.is_set() or finish.is_set() or fault.is_set():
                return
            if status:
                fault.set()
                return
            with self._lock:
                if generation != self._generation or cancel.is_set() or finish.is_set():
                    return
                remaining = int(self.MAX_SECONDS * SAMPLE_RATE) - self._frames
                count = min(frames, max(0, remaining))
                pcm = bytes(data)[:count * 2]
                if len(pcm) != count * 2:
                    fault.set()
                    return
                if count:
                    samples = array.array("h", pcm)
                    rms = math.sqrt(sum(value * value for value in samples) / count) / 32768
                    try:
                        chunks.put_nowait((pcm, min(1.0, rms)))
                    except queue.Full:
                        fault.set()  # Never drop audio and pretend the text is complete.
                        return
                    self._frames += count
                if self._frames >= int(self.MAX_SECONDS * SAMPLE_RATE):
                    finish.set()

        def close_stream():
            nonlocal stream
            if stream is None:
                return
            closing, stream = stream, None
            try:
                try:
                    closing.abort()
                finally:
                    closing.close()
            except Exception as exc:
                with self._lock:
                    self._close_failed = True
                raise LiveError("The live microphone could not close. Restart VoiceFlow before recording.") from exc

        def cumulative(tail: str) -> str:
            result = " ".join([*committed, tail] if tail else committed)
            if len(result) > 50000:
                raise LiveError("The live transcript reached its size limit. Start a new dictation.")
            return result

        try:
            if cancel.is_set():
                return
            model = self._load_model()
            if cancel.is_set():
                return
            recognizer = self._create_decoder(model)
            if not finish.is_set() and not cancel.is_set():
                sd = _sounddevice()
                stream = sd.RawInputStream(samplerate=SAMPLE_RATE, blocksize=BLOCK_FRAMES,
                    device=device, channels=1, dtype="int16", latency="low", callback=capture)
                if not cancel.is_set() and not finish.is_set():
                    stream.start()
                    self._emit(generation, self.on_ready)
            started = time.monotonic()
            while not cancel.is_set():
                if fault.is_set():
                    raise LiveError("Live microphone audio was interrupted or processing fell behind. Please try again.")
                if time.monotonic() - started >= self.MAX_SECONDS:
                    finish.set()
                if finish.is_set():
                    close_stream()  # Release the microphone before draining or finalizing.
                try:
                    pcm, level = chunks.get(timeout=0.05)
                except queue.Empty:
                    if finish.is_set():
                        break
                    continue
                self._emit(generation, self.on_level, level)
                endpoint = recognizer.AcceptWaveform(pcm)
                if fault.is_set():
                    raise LiveError("Live microphone audio was interrupted or processing fell behind. Please try again.")
                if endpoint:
                    text = _text(recognizer.Result(), "text")
                    if text:
                        committed.append(text)
                    candidate = cumulative("")
                else:
                    candidate = cumulative(_text(recognizer.PartialResult(), "partial"))
                if candidate != last_partial:
                    last_partial = candidate
                    self._emit(generation, self.on_partial, candidate)
            if not cancel.is_set():
                if fault.is_set():
                    raise LiveError("Live microphone audio was interrupted. Please try again.")
                close_stream()
                final_text = cumulative(_text(recognizer.FinalResult(), "text"))
                completed = True
        except LiveError as exc:
            failure = str(exc)
        except Exception:
            failure = "Live speech could not start or continue. Check the selected microphone and restart dictation."
        finally:
            try:
                close_stream()
            except LiveError as exc:
                failure = str(exc)
                completed = False
            while True:
                try:
                    chunks.get_nowait()
                except queue.Empty:
                    break
            with self._lock:
                if generation == self._generation:
                    self._active = False
            if failure:
                self._emit(generation, self.on_error, failure)
            elif completed:
                self._emit(generation, self.on_final, final_text)
