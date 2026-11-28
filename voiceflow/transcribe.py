"""Local Whisper and explicit opt-in cloud transcription.

Recordings remain in memory. Local dictation never downloads a model or falls
back to a cloud provider; only prepare_local() is permitted to download.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
import re
import socket
import threading
from typing import Callable
import urllib.error
import urllib.request
import uuid
import wave


LOCAL_MODELS = ("tiny", "base", "small")
CLOUD_ENDPOINT = "https://api.openai.com/v1/audio/transcriptions"
MAX_AUDIO_BYTES = 25_000_000


def _vocabulary_prompt(settings: dict) -> str | None:
    terms = settings.get("vocabulary", "VoiceFlow, ChatGPT, Claude")
    terms = " ".join(str(terms).replace("\x00", "").split())[:2000] if terms else ""
    return ("Possible spellings of names, only when actually spoken: " + terms) if terms else None


class TranscriptionError(RuntimeError):
    """An actionable, safe-to-display transcription error."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # A redirect must never forward an API key to another origin.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _validate_audio(data: bytes) -> None:
    if not isinstance(data, bytes) or not data:
        raise TranscriptionError("The recording is empty. Please try speaking again.")
    try:
        with wave.open(io.BytesIO(data), "rb") as audio:
            if audio.getnframes() == 0 or audio.getframerate() <= 0:
                raise ValueError("empty")
            if audio.getcomptype() != "NONE":
                raise ValueError("compressed")
    except (wave.Error, EOFError, ValueError) as exc:
        raise TranscriptionError("The recording is not a valid PCM WAV file. Please record again.") from exc


def _decode_audio(audio: bytes):
    """Decode in memory with PyAV's current API, returning 16 kHz float32 mono.

    Passing an ndarray also avoids faster-whisper 1.2.x's metadata_errors
    argument, which newer PyAV versions no longer accept.
    """
    import av
    import numpy as np

    resampler = av.AudioResampler(format="flt", layout="mono", rate=16000)
    chunks = []
    with av.open(io.BytesIO(audio), mode="r") as container:
        for frame in container.decode(audio=0):
            for output in resampler.resample(frame):
                chunks.append(output.to_ndarray().reshape(-1))
        for output in resampler.resample(None):
            chunks.append(output.to_ndarray().reshape(-1))
    return np.concatenate(chunks).astype(np.float32, copy=False) if chunks else np.empty(0, dtype=np.float32)


def _cloud_audio(audio: bytes) -> bytes:
    """High-rate Windows devices can exceed the API limit within five minutes."""
    if len(audio) <= MAX_AUDIO_BYTES:
        return audio
    try:
        samples = _decode_audio(audio)
        pcm = (samples.clip(-1.0, 1.0) * 32767).astype("<i2").tobytes()
        output = io.BytesIO()
        with wave.open(output, "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(16000)
            writer.writeframes(pcm)
        result = output.getvalue()
    except Exception as exc:
        raise TranscriptionError("Could not resize the recording for cloud upload. Try a shorter recording.") from exc
    if len(result) > MAX_AUDIO_BYTES:
        raise TranscriptionError("The recording is too large. Record a shorter message (under 25 MB).")
    return result


def _multipart(fields: list[tuple[str, str]], audio: bytes) -> tuple[bytes, str]:
    boundary = "VoiceFlow" + uuid.uuid4().hex
    chunks: list[bytes] = []
    for name, value in fields:
        chunks.append(
            (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
             f'{value}\r\n').encode("utf-8")
        )
    chunks.append(
        (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="dictation.wav"\r\n'
         'Content-Type: audio/wav\r\n\r\n').encode("ascii")
    )
    chunks.extend((audio, f"\r\n--{boundary}--\r\n".encode("ascii")))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class Transcriber:
    def __init__(self, cache_dir: Path):
        self.cache_dir = Path(cache_dir)
        self._model = None
        self._model_name: str | None = None
        self._lock = threading.Lock()

    def _path(self, model: str) -> Path:
        if model not in LOCAL_MODELS:
            raise TranscriptionError("Choose a supported local model: tiny, base, or small.")
        return self.cache_dir / model

    def local_ready(self, model: str) -> bool:
        path = self._path(model)
        return all((path / name).is_file() for name in (".ready", "model.bin", "config.json", "tokenizer.json"))

    @staticmethod
    def _whisper_class():
        try:
            from faster_whisper import WhisperModel
        except (ImportError, OSError) as exc:
            raise TranscriptionError(
                "Local speech components are unavailable. Run launch.cmd to finish setup, then restart VoiceFlow."
            ) from exc
        return WhisperModel

    def _load_local(self, model: str):
        if self._model_name != model or self._model is None:
            model_class = self._whisper_class()
            self._model = model_class(
                str(self._path(model)), device="cpu", compute_type="int8", local_files_only=True,
            )
            self._model_name = model
        return self._model

    def prepare_local(self, model: str, progress: Callable[[str], None] | None = None) -> None:
        path = self._path(model)
        report = progress or (lambda message: None)
        with self._lock:
            try:
                self._whisper_class()
                if not self.local_ready(model):
                    from faster_whisper.utils import download_model
                    path.mkdir(parents=True, exist_ok=True)
                    report(f"Downloading {model} model. Keep VoiceFlow open; this can take a few minutes.")
                    download_model(model, output_dir=str(path), cache_dir=str(self.cache_dir / ".downloads"))
                report("Loading the local speech model…")
                self._load_local(model)
                (path / ".ready").write_text("1\n", encoding="ascii")
                report(f"The {model} model is ready for offline dictation.")
            except TranscriptionError:
                raise
            except Exception as exc:
                raise TranscriptionError(
                    "Could not prepare the local model. Check your internet connection and free disk space, then try again."
                ) from exc

    def transcribe(self, wav_bytes: bytes, settings: dict, api_key: str = "") -> str:
        _validate_audio(wav_bytes)
        provider = settings.get("provider", "local")
        if provider == "cloud":
            return self._cloud(wav_bytes, settings, api_key)
        if provider != "local":
            raise TranscriptionError("Choose Local or Cloud as the speech provider.")
        model = settings.get("local_model", "base")
        if not self.local_ready(model):
            raise TranscriptionError("Download the selected local model in Settings before dictating.")
        language = settings.get("language", "auto")
        with self._lock:
            try:
                engine = self._load_local(model)
                segments, _ = engine.transcribe(
                    _decode_audio(wav_bytes), language=None if language == "auto" else language,
                    task="transcribe", beam_size=5, vad_filter=True,
                    condition_on_previous_text=False,
                    initial_prompt=_vocabulary_prompt(settings),
                )
                return " ".join(segment.text.strip() for segment in segments if segment.text.strip()).strip()
            except TranscriptionError:
                raise
            except Exception as exc:
                raise TranscriptionError(
                    "Local transcription failed. Try a shorter recording, or download the model again in Settings."
                ) from exc

    def warmup(self, model: str) -> None:
        """Load an already-installed model; never download on background startup."""
        if self.local_ready(model):
            with self._lock:
                self._load_local(model)

    def _cloud(self, audio: bytes, settings: dict, api_key: str) -> str:
        key = api_key.strip()
        if not key:
            raise TranscriptionError("Add your OpenAI API key in Settings to use Cloud mode.")
        if any(character.isspace() for character in key) or not key.isascii():
            raise TranscriptionError("The API key contains invalid characters. Paste the key again in Settings.")
        model = settings.get("cloud_model", "gpt-transcribe").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", model):
            raise TranscriptionError("Enter a valid transcription model name in Settings.")
        fields = [("model", model)]
        prompt = _vocabulary_prompt(settings)
        if prompt:
            fields.append(("prompt", prompt))
        language = settings.get("language", "auto")
        if language != "auto":
            if not isinstance(language, str) or not re.fullmatch(r"[a-z]{2,3}(?:-[a-z]{2})?", language):
                raise TranscriptionError("Choose a valid speech language in Settings.")
            fields.append(("languages[]" if model.startswith("gpt-transcribe") else "language", language))
        body, content_type = _multipart(fields, _cloud_audio(audio))
        request = urllib.request.Request(
            CLOUD_ENDPOINT, data=body,
            headers={"Authorization": f"Bearer {key}", "Content-Type": content_type, "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.build_opener(_NoRedirect).open(request, timeout=120) as response:
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise TranscriptionError("The cloud service returned an unexpectedly large response.")
                result = json.loads(raw)
                text = result.get("text") if isinstance(result, dict) else None
                if not isinstance(text, str):
                    raise TranscriptionError("The cloud service returned no transcript. Try another recording.")
                return text.strip()
        except urllib.error.HTTPError as exc:
            messages = {
                400: "The cloud service rejected this recording or model setting. Check the cloud model in Settings.",
                401: "The API key was rejected. Check your OpenAI API key in Settings.",
                403: "This API key does not have access to transcription. Check your OpenAI project permissions.",
                404: "The selected cloud model is unavailable. Check the cloud model name and account access.",
                413: "The recording is too large for cloud transcription. Record a shorter message.",
                429: "Cloud quota or rate limit reached. Check API billing, or wait and try again.",
            }
            message = messages.get(exc.code, "The cloud service is unavailable. Wait a moment and try again.")
            exc.close()
            raise TranscriptionError(message) from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError):
            raise TranscriptionError("Could not reach OpenAI. Check your internet connection and try again.") from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise TranscriptionError("The cloud service returned an unreadable response. Try again.") from None
