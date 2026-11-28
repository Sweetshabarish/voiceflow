"""Flow mode: offline recognition that types while you speak and corrects at the pause.

English and Hindi are decoded by the local Nemotron streaming model, always told
which of the two to write. Tamil, Telugu, Kannada and Malayalam use AI4Bharat
IndicConformer models. In Automatic a local Whisper model only identifies the
language; it never writes the text. Nothing here uses a cloud service, and
only prepare() may download.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import tarfile
import threading
from typing import Callable
import urllib.request

from .live_streaming import MODEL_NAME as STREAM_MODEL, _MODELS as _STREAM_MODELS, _LOCK as _STREAM_LOCK
from .transcribe import _decode_audio, _validate_audio

STREAM_LANGUAGES = ("en", "hi")
STREAM_FILES = ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")
STREAM_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{STREAM_MODEL}.tar.bz2"
# AI4Bharat IndicConformer (MIT), CTC head exported for sherpa-onnx. Pinned by
# revision and SHA-256 so a changed upstream file is rejected, never loaded.
INDIC_MODELS = {
    "ta": {"name": "Tamil", "repo": "csndhanasekar/sherpa-onnx-indicconformer-ta-int8",
           "revision": "a41ba03ed8e489eda5e108cb49099b7c9cf83e8b",
           "files": {"model.int8.onnx": (137563718, "dfedd42ca1a143fa0f08808b6b5d8f03d1a86e904d68375b335e39417128c0de"),
                     "tokens.txt": (3299, "61c6ad5e1d4b28ebbd38853209cf169bdc4dcd62cc32d9ec5185f3530371636d")}},
    "te": {"name": "Telugu", "repo": "csndhanasekar/sherpa-onnx-indicconformer-te-int8",
           "revision": "638940e6fe0302e50042e865a26d5e45579ebce5",
           "files": {"model.int8.onnx": (137563720, "076cce7dfc7103d35776323c29cb13422be914d58018f625c08cbb0471683359"),
                     "tokens.txt": (2963, "02488cdcc1e893b392b1ba24f47508e7b7c64b117be249a0d09c5d8b65ecdfcb")}},
    "kn": {"name": "Kannada", "repo": "OpenVoiceOS/ai4bharat-indicconformer-kn-onnx",
           "revision": "55b6f618ade2fc7cf8127f1c6778ea069961fb8c", "vocabulary": "vocab.txt",
           "files": {"model.int8.onnx": (137677313, "40f8b318a22bb2f1ba943bb7d897369776707b98b746821e914420aa82619813"),
                     "vocab.txt": (2814, "824b76f9295353912cc416dbf3c85d111ab397a2813108c7c171e9d75233b4cf")}},
    "ml": {"name": "Malayalam", "repo": "csndhanasekar/sherpa-onnx-indicconformer-ml-int8",
           "revision": "394e2c20b57eb0db12839ecff00f904a55ea9f47",
           "files": {"model.int8.onnx": (137563723, "357382eb9ad4ef45c9269042af953e627ec9ca66a396cad1a2f4ed8562c012a1"),
                     "tokens.txt": (3080, "60eb97740574a55504786d4ac0699b14280977ec346a7d9a9bbef4deeb1e559b")}},
}
SUPPORTED = STREAM_LANGUAGES + tuple(INDIC_MODELS)
LANGUAGE_NAMES = {"en": "English", "hi": "Hindi", "ta": "Tamil", "te": "Telugu", "kn": "Kannada", "ml": "Malayalam"}
DEFAULT_AUTO = "en, hi, ta, te, kn, ml"
# First installed one is used, only to name the language. On short clips Whisper small told
# Hindi, Tamil and Telugu apart far better than base (15/16 vs 10/16 at 3.5 s; 16/16 vs 14/16 at 5 s).
LID_MODELS = ("small", "base", "tiny")
RATE = 16000
TAIL_SECONDS = 0.7
SEGMENT_SECONDS = 14.0
VOICE_LEVEL = 0.005
LOCK_AFTER_SECONDS = 8
# Live typing in Automatic: the language is checked in the background from LIVE_LID_FIRST seconds
# of speech, then again LIVE_LID_GAP seconds after each check ends.
LIVE_LID_FIRST = 1.5
LIVE_LID_GAP = 0.6
LIVE_LID_CHECKS = 12
LID_COVERAGE = 0.95  # at the end, a check that heard nearly all the speech is not repeated (short clips mislead)
# Thresholds measured on 38 clips (FLEURS en/hi/ta/te/kn/ml, Indian-accented English from EdAcc):
# English shown tentatively at >= 0.6 never happened for non-English speech, and two agreeing
# checks from 2 s on at >= 0.5 never chose a wrong Indian language. Text in an Indian script
# cannot be erased once typed, so that decision has to be strict; until then the sentence is
# typed in one go at the pause, in the language Whisper names from the whole recording.
SHOW_ENGLISH = 0.6
AGREE_CONFIDENCE = 0.5
AGREE_FROM_SECONDS = 2.0


def decide(history: list[tuple[float, str, float]]) -> tuple[str | None, bool]:
    """From (seconds heard, language, confidence) checks: (language to lock or None, show English now)."""
    heard, language, confidence = history[-1]
    previous = history[-2] if len(history) > 1 else None
    agrees = (previous is not None and previous[1] == language and previous[2] >= AGREE_CONFIDENCE
              and confidence >= AGREE_CONFIDENCE)
    if language == "en":
        locked = "en" if agrees and previous[2] >= SHOW_ENGLISH and confidence >= SHOW_ENGLISH else None
        return locked, confidence >= SHOW_ENGLISH
    if agrees and heard >= AGREE_FROM_SECONDS and previous[0] >= AGREE_FROM_SECONDS:
        return language, False
    return None, False


INDIC_LIVE_INTERVAL = 1.0


class FlowError(RuntimeError):
    """An actionable, safe-to-display Flow error."""


def auto_languages(settings: dict) -> list[str]:
    value = settings.get("auto_languages", DEFAULT_AUTO)
    codes = [code for code in re.split(r"[,;\s]+", str(value).lower()) if code in SUPPORTED]
    return list(dict.fromkeys(codes)) or ["en", "hi"]


def wanted_languages(settings: dict) -> list[str]:
    language = settings.get("language", "auto")
    return auto_languages(settings) if language == "auto" else [language]


def split_long(samples, limit: float = SEGMENT_SECONDS, rate: int = RATE) -> list:
    """Cut long audio at its quietest points so each part suits the CTC model."""
    import numpy as np
    maximum, frame, start, parts = int(limit * rate), int(0.03 * rate), 0, []
    while len(samples) - start > maximum:
        low = start + maximum // 2
        window = samples[low:start + maximum]
        frames = window[:len(window) // frame * frame].reshape(-1, frame)
        energy = np.convolve((frames * frames).mean(axis=1), np.ones(7) / 7, mode="same")
        cut = low + int(np.argmin(energy)) * frame + frame // 2
        parts.append(samples[start:cut])
        start = cut
    parts.append(samples[start:])
    return parts


def safe_revision(previous: str, text: str, limit: int = 4000) -> bool:
    """True when going from previous to text only appends, or rewrites a short ASCII tail.

    Text already typed in Hindi, Tamil or Telugu is never rewritten: one
    Backspace does not reliably remove one character of those scripts.
    """
    if text.startswith(previous):
        return True
    prefix = 0
    for before, after in zip(previous, text):
        if before != after:
            break
        prefix += 1
    while prefix and previous[prefix - 1] != " ":
        prefix -= 1
    tail = previous[prefix:]
    return len(tail) <= limit and tail.isascii() and all(32 <= ord(char) <= 126 for char in tail)


class FlowSession:
    """One dictation. feed() is called from the microphone thread and never blocks.

    The English/Hindi model is always told which language to write. It is never
    left to guess: on Indian-accented English or on Telugu/Kannada speech its own
    guess produced Hindi (Devanagari) or even Greek text.

    In Automatic, decoding starts in English while Whisper names the language in
    the background (about 0.3 s per check, from 1.5 s of speech). English words
    are shown only once the check agrees; being Latin letters they can still be
    erased if a later check disagrees. When Hindi is confirmed, the audio heard so
    far is re-decoded as Hindi and replaces the English; for Tamil/Telugu the
    IndicConformer model takes over. The final text always comes from the model
    and language that match the whole dictation.
    """

    def __init__(self, engine: "FlowEngine", settings: dict, on_partial: Callable[[str], None] | None = None):
        self.engine = engine
        self.settings = dict(settings)
        self.languages = wanted_languages(self.settings)
        self.on_partial = on_partial
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._chunks: list[bytes] = []
        self._frames = 0
        self._rate = RATE
        self._first_voiced = None
        self._last_voiced = 0
        self._sent = ""
        self._error: Exception | None = None
        self._final = None             # (language, text) from the streaming decoder
        self._cancelled = threading.Event()
        self._closed = threading.Event()     # no more audio; background work winds down
        self._finalize = threading.Event()   # streaming decoder: finish with the current language
        pinned = self.languages[0] if len(self.languages) == 1 else None
        self._locked = pinned
        if pinned is not None:
            self._stream_lang = pinned if pinned in STREAM_LANGUAGES else None
        else:
            self._stream_lang = next((code for code in ("en", "hi") if code in self.languages), None)
        self._show = pinned in STREAM_LANGUAGES   # may the streaming text be typed now?
        self._lid_thread = None
        self._lid_checks = 0
        self._lid_next = LIVE_LID_FIRST
        self._lid_last = None          # (frames heard, language) from the newest background check
        self._lid_history: list[tuple[float, str, float]] = []
        self._indic_thread = None
        self._indic_cache: dict = {}
        self._thread = None
        if self._stream_lang is not None:
            self._thread = threading.Thread(target=self._decode, daemon=True, name="VoiceFlow flow decoder")
            self._thread.start()
        if on_partial is not None and pinned in INDIC_MODELS:
            self._start_indic_live(pinned)

    # ---- microphone thread ------------------------------------------------
    def feed(self, pcm: bytes, rate: int) -> None:
        if self._cancelled.is_set() or self._closed.is_set() or not pcm:
            return
        import numpy as np
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
        voiced = float(np.sqrt(np.mean(samples * samples))) / 32768 >= VOICE_LEVEL
        worker = None
        with self._lock:
            self._chunks.append(pcm)
            self._rate = rate
            self._frames += len(samples)
            if voiced:
                self._last_voiced = self._frames
                if self._first_voiced is None:
                    self._first_voiced = self._frames
            if (self._locked is None and self._lid_thread is None and self._first_voiced is not None
                    and self._lid_checks < LIVE_LID_CHECKS
                    and (self._frames - self._first_voiced) / rate >= self._lid_next):
                heard = (self._frames - self._first_voiced) / rate
                self._lid_checks += 1
                worker = self._lid_thread = threading.Thread(
                    target=self._check_language, args=(list(self._chunks), rate, heard, self._frames),
                    daemon=True, name="VoiceFlow flow language check")
            self._wake.notify_all()
        if worker is not None:
            worker.start()

    # ---- typing while speaking ------------------------------------------
    def _emit(self, text: str) -> None:
        if self.on_partial is None or self._cancelled.is_set() or self._closed.is_set():
            return
        text = " ".join(text.split())
        if text == self._sent or not safe_revision(self._sent, text):
            return
        if not text and not self._sent:
            return
        self._sent = text
        try:
            self.on_partial(text)
        except Exception:
            pass  # a display problem must never stop recognition

    @property
    def sent(self) -> str:
        """The last text reported through on_partial."""
        return self._sent

    # ---- language checks ----------------------------------------------------
    def _check_language(self, chunks: list[bytes], rate: int, heard: float, frames: int) -> None:
        try:
            samples = self.engine.resample(b"".join(chunks), rate)
            language, confidence = self.engine.rank_language(samples, self.settings)
            with self._lock:
                self._lid_last = (frames, language)
            self._lid_history.append((heard, language, confidence))
            if self._locked is None and not self._closed.is_set() and not self._cancelled.is_set():
                lock, show_english = decide(self._lid_history)
                if lock is not None:
                    self._lock_language(lock)
                elif show_english and self._stream_lang == "en":
                    self._show = True          # tentative: Latin letters can still be erased
                else:
                    self._show = False
                    if self._sent and self._sent.isascii():
                        self._emit("")         # take back tentative English
        except Exception:
            pass  # finish() names the language from the whole recording instead
        with self._lock:
            self._lid_thread = None
            if self._first_voiced is not None:
                self._lid_next = (self._frames - self._first_voiced) / self._rate + LIVE_LID_GAP

    def _lock_language(self, language: str) -> None:
        with self._lock:
            self._locked = language
            if language in STREAM_LANGUAGES:
                self._stream_lang = language   # the decoder re-reads the audio so far if it changed
                self._show = True
            else:
                self._stream_lang = None
                self._show = False
            self._wake.notify_all()
        if language in INDIC_MODELS:
            if self._sent.isascii():
                self._emit("")
            if self.on_partial is not None:
                self._start_indic_live(language)

    # ---- Tamil / Telugu live --------------------------------------------
    def _start_indic_live(self, language: str) -> None:
        self._indic_thread = threading.Thread(target=self._indic_live, args=(language,), daemon=True,
                                              name="VoiceFlow flow live decoder")
        self._indic_thread.start()

    def _indic_live(self, language: str) -> None:
        """Re-decode as audio grows; report only words two decodes in a row agree on."""
        previous: list[str] = []
        emitted: list[str] = []
        decoded_frames = 0
        try:
            while not (self._cancelled.is_set() or self._closed.is_set()):
                with self._lock:
                    frames, rate, chunks = self._frames, self._rate, None
                    if frames - decoded_frames >= rate * INDIC_LIVE_INTERVAL and self._last_voiced > decoded_frames:
                        chunks = list(self._chunks)
                if chunks is None:
                    self._cancelled.wait(0.1)
                    continue
                decoded_frames = frames
                words = self.engine.indic(language, self.engine.resample(b"".join(chunks), rate),
                                          self._indic_cache).split()
                agreed = 0
                for before, now in zip(previous, words[:-1]):   # the newest word may still be incomplete
                    if before != now:
                        break
                    agreed += 1
                previous = words
                if agreed > len(emitted):
                    emitted += words[len(emitted):agreed]   # words already shown are never rewritten
                    self._emit(" ".join(emitted))
        except Exception:
            pass  # finish() still decodes the whole recording

    # ---- English / Hindi streaming decoder --------------------------------
    def _decode(self) -> None:
        try:
            import numpy as np
            recognizer = self.engine._stream_model()
            stream, language, fed = None, None, 0
            while True:
                with self._lock:
                    while not (self._cancelled.is_set() or fed < len(self._chunks)
                               or self._stream_lang != language or self._finalize.is_set()):
                        self._wake.wait(0.2)
                    if self._cancelled.is_set():
                        return
                    wanted = self._stream_lang
                    if wanted is None:
                        return                     # Tamil/Telugu: this decoder is not needed
                    if wanted != language:
                        stream = recognizer.create_stream()
                        stream.set_option("language", wanted)   # never "auto"
                        language, fed = wanted, 0
                    batch, fed, rate = self._chunks[fed:], len(self._chunks), self._rate
                    finishing = self._finalize.is_set() and not batch
                if finishing:
                    break
                for pcm in batch:
                    stream.accept_waveform(rate, np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768)
                    while recognizer.is_ready(stream) and not self._cancelled.is_set():
                        recognizer.decode_stream(stream)
                    if self._stream_lang != language:
                        break                      # switching language; the new stream re-reads all audio
                if self.on_partial is not None and self._show and self._stream_lang == language:
                    heard = " ".join(recognizer.get_result(stream).split())
                    if heard.isascii() or self._locked == language:
                        # Hold the newest word until the next one starts; it may still change.
                        self._emit(heard.rsplit(" ", 1)[0] if " " in heard else "")
            with self._lock:
                rate, quiet = self._rate, (self._frames - self._last_voiced) / self._rate
            padding = max(0.0, TAIL_SECONDS - quiet)  # a real pause already flushed the last words
            if padding:
                stream.accept_waveform(rate, np.zeros(int(rate * padding), dtype=np.float32))
            stream.input_finished()
            while recognizer.is_ready(stream):
                recognizer.decode_stream(stream)
            self._final = (language, " ".join(recognizer.get_result(stream).split()))
        except Exception as exc:  # reported from finish(), on the caller's thread
            self._error = exc

    def cancel(self) -> None:
        self._cancelled.set()
        self._closed.set()
        with self._lock:
            self._wake.notify_all()

    def finish(self, wav_bytes: bytes) -> tuple[str, str]:
        """Return (text, language code). Blocks; call from a worker thread."""
        self._closed.set()
        for thread in (self._lid_thread, self._indic_thread):
            if thread is not None:
                thread.join()
        with self._lock:
            checked, last_voiced = self._lid_last, self._last_voiced
        samples = _decode_audio(wav_bytes)
        if self._locked is not None:
            language = self._locked
        elif checked is not None and checked[0] >= LID_COVERAGE * max(1, last_voiced):
            language = checked[1]     # a background check already heard most of this dictation
        else:
            language = self.engine.choose_language(samples, self.settings)
        if language in INDIC_MODELS:
            with self._lock:
                self._stream_lang = None
                self._wake.notify_all()
            return self.engine.indic(language, samples, self._indic_cache), language
        if self._thread is None:
            return self.engine.stream_offline(samples, language), language
        with self._lock:
            self._stream_lang = language       # re-reads everything if it was decoding another language
            self._finalize.set()
            self._wake.notify_all()
        self._thread.join()
        if self._error is not None or self._final is None or self._final[0] != language:
            raise FlowError("Offline recognition stopped unexpectedly. Please dictate again.") from self._error
        return self._final[1], language


class FlowEngine:
    def __init__(self, cache_dir: Path | str):
        self.cache_dir = Path(cache_dir)
        self._indic: dict[str, object] = {}
        self._lid = None
        self._lock = threading.Lock()
        self._lid_lock = threading.Lock()

    # ---- readiness -------------------------------------------------------
    def _stream_dir(self) -> Path:
        return self.cache_dir / STREAM_MODEL

    def stream_ready(self) -> bool:
        return all((self._stream_dir() / name).is_file() for name in STREAM_FILES)

    def indic_ready(self, language: str) -> bool:
        spec = INDIC_MODELS.get(language)
        folder = self.cache_dir / f"indic-{language}"
        return bool(spec) and all((folder / name).is_file() and (folder / name).stat().st_size == size
                                  for name, (size, _digest) in spec["files"].items())

    def _lid_name(self) -> str | None:
        for name in LID_MODELS:
            folder = self.cache_dir / name
            if all((folder / part).is_file() for part in ("model.bin", "config.json", "tokenizer.json")):
                return name
        return None

    def missing(self, settings: dict) -> list[str]:
        """Human-readable names of what Flow still needs for these settings."""
        languages = wanted_languages(settings)
        unsupported = [code for code in languages if code not in SUPPORTED]
        if unsupported:
            raise FlowError("Flow mode supports English, Hindi, Tamil, Telugu, Kannada and Malayalam. "
                            "Choose one of them, or use Polished mode for other languages.")
        needed = []
        if any(code in STREAM_LANGUAGES for code in languages) and not self.stream_ready():
            needed.append("English + Hindi model")
        needed += [INDIC_MODELS[code]["name"] + " model" for code in languages
                   if code in INDIC_MODELS and not self.indic_ready(code)]
        if len(languages) > 1 and not self._lid_name():
            needed.append("language detector (Whisper small)")
        return needed

    def ready(self, settings: dict) -> bool:
        return not self.missing(settings)

    # ---- models ----------------------------------------------------------
    def _stream_model(self):
        if not self.stream_ready():
            raise FlowError("The English + Hindi model is missing. Open Words & flow and download the Flow models.")
        path = self._stream_dir().resolve()
        with _STREAM_LOCK:
            if path not in _STREAM_MODELS:
                import sherpa_onnx
                _STREAM_MODELS[path] = sherpa_onnx.OnlineRecognizer.from_transducer(
                    tokens=str(path / "tokens.txt"), encoder=str(path / "encoder.int8.onnx"),
                    decoder=str(path / "decoder.int8.onnx"), joiner=str(path / "joiner.int8.onnx"), num_threads=4)
            return _STREAM_MODELS[path]

    def _indic_model(self, language: str):
        if not self.indic_ready(language):
            raise FlowError(f"The {INDIC_MODELS[language]['name']} model is missing. "
                            "Open Words & flow and download the Flow models.")
        with self._lock:
            if language not in self._indic:
                from .ctc import CtcModel
                folder = self.cache_dir / f"indic-{language}"
                vocabulary = INDIC_MODELS[language].get("vocabulary", "tokens.txt")
                self._indic[language] = CtcModel(folder / "model.int8.onnx", folder / vocabulary)
            return self._indic[language]

    def _lid_model(self):
        with self._lid_lock:
            if self._lid is None:
                name = self._lid_name()
                if name is None:
                    return None
                from faster_whisper import WhisperModel
                self._lid = WhisperModel(str(self.cache_dir / name), device="cpu", compute_type="int8",
                                         cpu_threads=4, local_files_only=True)
            return self._lid

    def warmup(self, settings: dict) -> None:
        """Load installed models before the first sentence. Never downloads."""
        languages = wanted_languages(settings)
        if any(code in STREAM_LANGUAGES for code in languages) and self.stream_ready():
            self._stream_model()
        for code in languages:
            if code in INDIC_MODELS and self.indic_ready(code):
                self._indic_model(code)
        if len(languages) > 1:
            self._lid_model()

    # ---- recognition -----------------------------------------------------
    @staticmethod
    def resample(pcm: bytes, rate: int):
        """Microphone PCM16 at its native rate -> 16 kHz float32."""
        import io
        import wave
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(rate)
            writer.writeframes(pcm)
        return _decode_audio(buffer.getvalue())

    def rank_language(self, samples, settings: dict) -> tuple[str, float]:
        """Best allowed language and the detector's confidence in it (0-1)."""
        languages = wanted_languages(settings)
        if len(languages) == 1:
            return languages[0], 1.0
        fallback = next((code for code in languages if code in STREAM_LANGUAGES), languages[0])
        model = self._lid_model()
        if model is None or len(samples) < RATE // 2:
            return fallback, 0.0
        try:
            with self._lid_lock:
                scores = self._language_scores(model, samples[:RATE * 30])
            ranked = [(score, code) for code, score in scores if code in languages]
            if not ranked:
                return fallback, 0.0
            score, code = max(ranked)
            return code, float(score)
        except Exception:
            return fallback, 0.0

    @staticmethod
    def _language_scores(model, samples) -> list[tuple[str, float]]:
        """Whisper language scores without padding the clip to 30 seconds.

        Encoding only the speech itself (plus one second of silence) took about
        0.3 s instead of 2.7 s on this laptop and named the language of every
        3.5-second test clip correctly.
        """
        import numpy as np
        try:
            padded = np.concatenate([samples, np.zeros(RATE, dtype=np.float32)])
            features = model.feature_extractor(padded)
            features = features[:, : features.shape[1] // 2 * 2]
            return [(token[2:-2], float(score)) for token, score in model.model.detect_language(model.encode(features))[0]]
        except Exception:
            _language, _probability, scores = model.detect_language(samples)
            return list(scores)

    def choose_language(self, samples, settings: dict) -> str:
        return self.rank_language(samples, settings)[0]

    def indic(self, language: str, samples, cache: dict | None = None) -> str:
        """Decode Tamil/Telugu. cache keeps finished earlier parts of a growing recording."""
        recognizer = self._indic_model(language)
        texts, offset = [], 0
        parts = split_long(samples)
        with self._lock:
            for index, part in enumerate(parts):
                key = (offset, len(part))
                offset += len(part)
                if len(part) < RATE // 5:
                    continue
                closed = cache is not None and index < len(parts) - 1
                if closed and key in cache:
                    texts.append(cache[key])
                    continue
                text = recognizer.recognize(part).strip()
                if closed:
                    cache[key] = text
                texts.append(text)
        return " ".join(text for text in texts if text)

    def stream_offline(self, samples, language: str = "auto") -> str:
        import numpy as np
        recognizer = self._stream_model()
        stream = recognizer.create_stream()
        stream.set_option("language", language if language in STREAM_LANGUAGES else "en")  # never "auto"
        stream.accept_waveform(RATE, samples)
        stream.accept_waveform(RATE, np.zeros(int(RATE * TAIL_SECONDS), dtype=np.float32))
        stream.input_finished()
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
        return " ".join(recognizer.get_result(stream).split())

    def begin(self, settings: dict, on_partial: Callable[[str], None] | None = None) -> FlowSession:
        needed = self.missing(settings)
        if needed:
            raise FlowError("Flow needs a one-time download: " + ", ".join(needed) + ". Open Words & flow.")
        return FlowSession(self, settings, on_partial)

    def transcribe(self, wav_bytes: bytes, settings: dict) -> tuple[str, str]:
        """Recognize a finished recording (used by Retry audio)."""
        _validate_audio(wav_bytes)
        needed = self.missing(settings)
        if needed:
            raise FlowError("Flow needs a one-time download: " + ", ".join(needed) + ". Open Words & flow.")
        samples = _decode_audio(wav_bytes)
        language = self.choose_language(samples, settings)
        if language in INDIC_MODELS:
            return self.indic(language, samples), language
        return self.stream_offline(samples, language), language

    # ---- one-time downloads ---------------------------------------------
    @staticmethod
    def _fetch(url: str, target: Path, size: int | None, digest: str | None, report, label: str) -> None:
        if not url.startswith("https://"):
            raise FlowError("Refusing a non-HTTPS model download.")
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        checksum, done = hashlib.sha256(), 0
        request = urllib.request.Request(url, headers={"User-Agent": "VoiceFlow"})
        try:
            with urllib.request.urlopen(request, timeout=120) as response, open(partial, "wb") as output:
                total = size or int(response.headers.get("Content-Length") or 0)
                while chunk := response.read(1 << 20):
                    output.write(chunk)
                    checksum.update(chunk)
                    done += len(chunk)
                    if total:
                        report(f"Downloading {label}: {done * 100 // total}%")
            if (size is not None and done != size) or (digest and checksum.hexdigest() != digest):
                raise FlowError(f"The {label} download did not match its expected checksum. Nothing was installed.")
            os.replace(partial, target)
        finally:
            partial.unlink(missing_ok=True)

    def prepare(self, settings: dict, progress: Callable[[str], None] | None = None, transcriber=None) -> None:
        report = progress or (lambda _message: None)
        languages = wanted_languages(settings)
        try:
            for code in languages:
                if code in INDIC_MODELS and not self.indic_ready(code):
                    spec = INDIC_MODELS[code]
                    for name, (size, digest) in spec["files"].items():
                        url = f"https://huggingface.co/{spec['repo']}/resolve/{spec['revision']}/{name}"
                        self._fetch(url, self.cache_dir / f"indic-{code}" / name, size, digest, report,
                                    f"{spec['name']} model")
            if any(code in STREAM_LANGUAGES for code in languages) and not self.stream_ready():
                archive = self.cache_dir / (STREAM_MODEL + ".tar.bz2")
                self._fetch(STREAM_URL, archive, None, None, report, "English + Hindi model (about 650 MB)")
                report("Unpacking the English + Hindi model…")
                with tarfile.open(archive, "r:bz2") as bundle:
                    bundle.extractall(self.cache_dir, filter="data")
                archive.unlink(missing_ok=True)
            if len(languages) > 1 and not self._lid_name() and transcriber is not None:
                transcriber.prepare_local("small", report)
            report("Loading the Flow models…")
            self.warmup(settings)
        except FlowError:
            raise
        except Exception as exc:
            raise FlowError("Could not prepare the Flow models. Check your internet connection and free disk "
                            "space, then try again.") from exc
