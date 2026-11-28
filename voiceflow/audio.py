"""Bounded, in-memory microphone recording. No audio is written to disk."""
from __future__ import annotations

import array
import io
import math
import threading
import wave
from typing import Callable


def _sounddevice():
    try:
        import sounddevice
    except ImportError as exc:
        raise RuntimeError("Microphone support is not installed. Run setup.bat first.") from exc
    return sounddevice


def list_microphones() -> list[dict]:
    """Discover input devices without opening or recording from any device."""
    sd = _sounddevice()
    host_apis = sd.query_hostapis()
    return [
        {"id": index,
         "name": f"{device['name']} ({host_apis[device['hostapi']]['name']})"}
        for index, device in enumerate(sd.query_devices())
        if device["max_input_channels"] > 0
    ]


class AudioRecorder:
    """Capture mono PCM16 audio for at most five minutes.

    on_level receives RMS in [0, 1] from a worker thread, at most about 20 times
    per second. on_limit is called once from a separate notification thread;
    it is safe for it to enqueue a GUI stop event. A callback must not touch
    tkinter widgets directly. stop() raises if audio overflow caused data loss.
    """
    MAX_SECONDS = 300

    def __init__(self, on_level: Callable[[float], None] | None = None,
                 on_limit: Callable[[], None] | None = None):
        self.on_level = on_level
        self.on_limit = on_limit
        # Optional tap: on_audio(pcm16_bytes, sample_rate) from the capture thread.
        self.on_audio: Callable[[bytes, int], None] | None = None
        self._lock = threading.Lock()
        self._operation_lock = threading.Lock()
        self._stream = None
        self._chunks: list[bytes] = []
        self._frames = 0
        self._sample_rate = 16000
        self._recording = False
        self._limit_notified = False
        self._last_level_frame = 0
        self.last_warning: str | None = None

    @property
    def recording(self) -> bool:
        with self._lock:
            return self._recording

    @property
    def duration(self) -> float:
        with self._lock:
            return self._frames / self._sample_rate

    def start(self, device=None) -> None:
        sd = _sounddevice()
        with self._operation_lock:
            with self._lock:
                if self._stream is not None:
                    raise RuntimeError("A recording is already in progress.")
            info = sd.query_devices(device, "input")
            if info["max_input_channels"] < 1:
                raise RuntimeError("Select an available microphone in Settings.")
            rate = int(round(info["default_samplerate"]))
            with self._lock:
                self._sample_rate = rate
                self._chunks = []
                self._frames = 0
                self._last_level_frame = 0
                self._limit_notified = False
                self.last_warning = None
                self._recording = True
            stream = None
            try:
                stream = sd.RawInputStream(
                    samplerate=rate, device=device, channels=1, dtype="int16",
                    blocksize=max(1, rate // 20), latency="high", callback=self._callback,
                )
                self._stream = stream
                stream.start()
            except Exception:
                with self._lock:
                    self._recording = False
                    self._chunks = []
                    self._stream = None
                if stream is not None:
                    stream.close()
                raise

    def _callback(self, indata, frames, time_info, status) -> None:
        notify_limit = False
        level_data = None
        tap_data, tap_rate = None, 0
        with self._lock:
            if not self._recording:
                return
            if status:
                self.last_warning = f"Microphone audio was interrupted ({status}). Please record again."
            remaining = int(self.MAX_SECONDS * self._sample_rate) - self._frames
            count = min(frames, max(0, remaining))
            if count:
                data = bytes(indata)[:count * 2]
                self._chunks.append(data)
                tap_data, tap_rate = data, self._sample_rate
                self._frames += count
                if self._frames - self._last_level_frame >= self._sample_rate // 20:
                    level_data = data
                    self._last_level_frame = self._frames
            if self._frames >= int(self.MAX_SECONDS * self._sample_rate):
                self._recording = False
                if not self._limit_notified:
                    self._limit_notified = True
                    notify_limit = True
        tap = self.on_audio
        if tap_data and tap:
            try:
                tap(tap_data, tap_rate)
            except Exception:
                pass  # A failed recognizer tap must never break microphone capture.
        if level_data and self.on_level:
            samples = array.array("h", level_data)
            rms = math.sqrt(sum(value * value for value in samples) / len(samples)) / 32768
            try:
                self.on_level(min(1.0, rms))
            except Exception:
                pass  # A failed display callback must never break microphone capture.
        if notify_limit and self.on_limit:
            threading.Thread(target=self.on_limit, name="voiceflow-recording-limit", daemon=True).start()

    def _finish(self, discard: bool) -> bytes:
        with self._operation_lock:
            with self._lock:
                self._recording = False
                stream = self._stream
                self._stream = None
            stream_error = None
            if stream is not None:
                try:
                    try:
                        stream.stop()
                    finally:
                        stream.close()
                except Exception as exc:
                    stream_error = exc
            with self._lock:
                data = b"" if discard else b"".join(self._chunks)
                self._chunks.clear()
                warning = self.last_warning
                rate = self._sample_rate
                if discard:
                    self._frames = 0
            if discard:
                return b""
            if stream_error:
                raise RuntimeError("The microphone disconnected or could not stop. Please record again.") from stream_error
            if warning:
                raise RuntimeError(warning)
            if not data:
                raise RuntimeError("No microphone audio was recorded. Check your selected microphone.")
            result = io.BytesIO()
            with wave.open(result, "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(rate)
                output.writeframes(data)
            return result.getvalue()

    def stop(self) -> bytes:
        return self._finish(discard=False)

    def cancel(self) -> None:
        self._finish(discard=True)
