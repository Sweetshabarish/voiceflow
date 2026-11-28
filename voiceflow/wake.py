"""Optional local-only wake phrase listener; it never stores or uploads audio.

The dictation controller owns when this listener runs. Its microphone is closed
before on_wake is delivered, so AudioRecorder can then take exclusive ownership.
Callbacks execute on a worker thread and must be marshalled onto the GUI queue.
"""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
import queue
import re
import shutil
import stat
import tempfile
import threading
from typing import Callable
import urllib.parse
import urllib.request
import zipfile


MODEL_NAME = "vosk-model-small-en-us-0.15"
MODEL_URL = f"https://alphacephei.com/vosk/models/{MODEL_NAME}.zip"
GRAMMAR = json.dumps(["hey voice flow", "[unk]"])
SAMPLE_RATE = 16000
MAX_DOWNLOAD = 80 * 1024 * 1024
MAX_EXTRACTED = 250 * 1024 * 1024
REQUIRED_FILES = ("am/final.mdl", "conf/model.conf", "graph/Gr.fst", "graph/HCLr.fst")


class WakeError(RuntimeError):
    pass


def _vosk():
    try:
        import vosk
        vosk.SetLogLevel(-1)
        return vosk
    except (ImportError, OSError) as exc:
        raise WakeError("Wake phrase components are missing. Run setup.ps1, then restart VoiceFlow.") from exc


def _sounddevice():
    try:
        import sounddevice
        return sounddevice
    except (ImportError, OSError) as exc:
        raise WakeError("Microphone components are missing. Run setup.ps1, then restart VoiceFlow.") from exc


def _matches_result(result: str) -> bool:
    """Require the complete phrase, never a prefix or a phrase with extra words."""
    try:
        decoded = json.loads(result)
        text = decoded.get("text", "")
        if not isinstance(text, str) or re.sub(r"[^a-z]", "", text.lower()) != "heyvoiceflow":
            return False
        words = decoded.get("result", [])
        return not words or all(float(word.get("conf", 0)) >= 0.65 for word in words)
    except (ValueError, TypeError, AttributeError):
        return False


def _safe_remove(path: Path, root: Path) -> None:
    root = root.resolve()
    resolved = path.resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise WakeError("Refusing to remove a model path outside the wake model folder.")
    if path.is_symlink():
        raise WakeError("The wake model path must not be a symbolic link.")
    if path.exists():
        shutil.rmtree(path)


def _extract_model(archive: Path, staging: Path) -> Path:
    """Extract only bounded regular model files beneath a verified staging root."""
    root = staging.resolve()
    total = 0
    with zipfile.ZipFile(archive) as package:
        members = package.infolist()
        if len(members) > 1000:
            raise WakeError("The wake model archive contains too many files.")
        for member in members:
            name = member.filename.replace("\\", "/")
            relative = PurePosixPath(name)
            if (relative.is_absolute() or ".." in relative.parts or ":" in name
                    or not relative.parts or relative.parts[0] != MODEL_NAME):
                raise WakeError("The wake model archive contains an unsafe path.")
            mode = stat.S_IFMT(member.external_attr >> 16)
            if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise WakeError("The wake model archive contains a non-regular file.")
            target = (staging / Path(*relative.parts)).resolve()
            if not target.is_relative_to(root):
                raise WakeError("The wake model archive escaped its destination.")
            total += member.file_size
            if member.file_size < 0 or total > MAX_EXTRACTED:
                raise WakeError("The wake model archive is unexpectedly large.")
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with package.open(member) as source, target.open("wb") as destination:
                while chunk := source.read(1024 * 1024):
                    written += len(chunk)
                    if written > member.file_size:
                        raise WakeError("The wake model archive exceeds its declared size.")
                    destination.write(chunk)
    model = staging / MODEL_NAME
    if not all((model / name).is_file() for name in REQUIRED_FILES):
        raise WakeError("The wake model download is incomplete. Please try again.")
    return model


class _OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme != "https" or parsed.hostname != "alphacephei.com":
            raise WakeError("The wake model download redirected to an unexpected server.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class WakeListener:
    def __init__(self, cache_dir: Path, on_wake: Callable[[], None],
                 on_error: Callable[[str], None] | None = None):
        self.cache_dir = Path(cache_dir)
        self.model_dir = self.cache_dir / MODEL_NAME
        self.on_wake = on_wake
        self.on_error = on_error
        self._lock = threading.RLock()
        self._model_lock = threading.Lock()
        self._prepare_lock = threading.Lock()
        self._model = None
        self._thread = None
        self._stop = threading.Event()
        self._generation = 0
        self._active = False
        self._close_failed = False

    @property
    def running(self) -> bool:
        with self._lock:
            return self._active and not self._stop.is_set()

    def ready(self) -> bool:
        return (self.model_dir / ".ready").is_file() and all(
            (self.model_dir / name).is_file() for name in REQUIRED_FILES)

    def _load_model(self):
        with self._model_lock:
            if self._model is None:
                self._model = _vosk().Model(str(self.model_dir))
            return self._model

    def prepare(self, progress: Callable[[str], None] | None = None) -> None:
        report = progress or (lambda _text: None)
        with self._prepare_lock:
            if self.running:
                raise WakeError("Pause wake listening before downloading its model.")
            _vosk()
            if self.ready():
                self._load_model()
                report("Hey VoiceFlow is ready for offline wake detection.")
                return
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".wake-setup-", dir=self.cache_dir))
            archive = staging / "model.zip"
            try:
                report("Downloading the 40 MB offline wake model…")
                request = urllib.request.Request(MODEL_URL, headers={"User-Agent": "VoiceFlow/0.1"})
                with urllib.request.build_opener(_OfficialRedirect).open(request, timeout=60) as response:
                    expected = int(response.headers.get("Content-Length", 0))
                    if expected > MAX_DOWNLOAD:
                        raise WakeError("The wake model download is unexpectedly large.")
                    received = 0
                    with archive.open("wb") as output:
                        while chunk := response.read(1024 * 1024):
                            received += len(chunk)
                            if received > MAX_DOWNLOAD:
                                raise WakeError("The wake model download exceeded its size limit.")
                            output.write(chunk)
                            report(f"Downloading wake model: {received // (1024 * 1024)} MB")
                report("Preparing the offline wake model…")
                extracted = _extract_model(archive, staging)
                self._model = None
                if self.model_dir.exists():
                    _safe_remove(self.model_dir, self.cache_dir)
                extracted.replace(self.model_dir)
                self._load_model()
                (self.model_dir / ".ready").write_text("1\n", encoding="ascii")
                report("Hey VoiceFlow is ready for offline wake detection.")
            except WakeError:
                raise
            except Exception as exc:
                raise WakeError("Could not prepare the wake model. Check your internet connection and free disk space, then try again.") from exc
            finally:
                _safe_remove(staging, self.cache_dir)

    def start(self, device=None) -> None:
        with self._lock:
            if self._close_failed:
                raise WakeError("The wake microphone could not close. Restart VoiceFlow before dictating.")
            if self._thread and self._thread.is_alive():
                return
            if not self.ready():
                raise WakeError("Download the offline wake model before enabling Hey VoiceFlow.")
            self._generation += 1
            generation = self._generation
            self._stop = threading.Event()
            self._active = True
            self._thread = threading.Thread(target=self._run, args=(device, generation, self._stop),
                                            daemon=True, name="VoiceFlow local wake listener")
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
            self._stop.set()
            self._active = False
            thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=8)
            if thread.is_alive():
                raise WakeError("The wake microphone is still stopping. Wait a moment before dictating.")
        with self._lock:
            if self._close_failed:
                raise WakeError("The wake microphone could not close. Restart VoiceFlow before dictating.")

    def _run(self, device, generation: int, stop: threading.Event) -> None:
        stream = None
        fired = False
        failure = ""
        chunks = queue.Queue(maxsize=16)
        discontinuity = threading.Event()
        def capture(data, _frames, _timing, status):
            if stop.is_set():
                return
            if status:
                discontinuity.set()
            try:
                chunks.put_nowait(bytes(data))
            except queue.Full:
                discontinuity.set()
                while True:
                    try:
                        chunks.get_nowait()
                    except queue.Empty:
                        break
                try:
                    chunks.put_nowait(bytes(data))
                except queue.Full:
                    pass
        try:
            library = _vosk()
            model = self._load_model()
            if stop.is_set():
                return
            sd = _sounddevice()
            rate = SAMPLE_RATE
            try:
                sd.check_input_settings(device=device, channels=1, dtype="int16", samplerate=rate)
            except Exception:
                rate = int(sd.query_devices(device, "input")["default_samplerate"])
                sd.check_input_settings(device=device, channels=1, dtype="int16", samplerate=rate)
            recognizer = library.KaldiRecognizer(model, SAMPLE_RATE, GRAMMAR)
            recognizer.SetWords(True)
            resampler = None
            if rate != SAMPLE_RATE:
                import av
                import numpy as np
                resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
            if stop.is_set():
                return
            stream = sd.RawInputStream(samplerate=rate, blocksize=max(1, rate // 10),
                                       device=device, channels=1, dtype="int16", callback=capture)
            if stop.is_set():
                return
            stream.start()
            while not stop.is_set():
                try:
                    data = chunks.get(timeout=0.1)
                except queue.Empty:
                    if not stream.active:
                        raise WakeError("Wake listening lost the microphone. Check your input device and enable it again.")
                    continue
                if discontinuity.is_set():
                    recognizer.Reset()
                    discontinuity.clear()
                    if resampler is not None:
                        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
                pcm = data
                if resampler is not None:
                    frame = av.AudioFrame.from_ndarray(np.frombuffer(data, dtype=np.int16).reshape(1, -1),
                                                      format="s16", layout="mono")
                    frame.sample_rate = rate
                    pcm = b"".join(bytes(part.planes[0])[:part.samples * 2] for part in resampler.resample(frame))
                if pcm and recognizer.AcceptWaveform(pcm) and _matches_result(recognizer.Result()):
                    fired = True
                    break
        except Exception as exc:
            if not stop.is_set():
                failure = str(exc) if isinstance(exc, WakeError) else "Wake listening could not use this microphone. Check Windows microphone permission and the selected input."
        finally:
            # This runs on the worker, never inside PortAudio's callback.
            if stream is not None:
                try:
                    stream.abort()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    fired = False
                    failure = "The wake microphone could not close. Disable wake mode and restart VoiceFlow."
                    with self._lock:
                        self._close_failed = True
            with self._lock:
                if generation == self._generation:
                    self._active = False
            # All room audio is dropped here, including the wake phrase itself.
            while True:
                try:
                    chunks.get_nowait()
                except queue.Empty:
                    break
            with self._lock:
                if generation == self._generation and not stop.is_set():
                    if fired:
                        self.on_wake()
                    elif failure and self.on_error:
                        self.on_error(failure)
