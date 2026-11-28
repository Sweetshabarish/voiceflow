"""Minimal NeMo Conformer-CTC runner on onnxruntime, for exports without sherpa-onnx metadata.

Features follow NeMo's AudioToMelSpectrogramPreprocessor defaults used by AI4Bharat
IndicConformer: 16 kHz, 0.97 pre-emphasis, 25 ms Hann window in a 512-point FFT,
10 ms hop, 80 Slaney mel bands, natural log with 2^-24 guard, per-feature normalisation.
"""
from __future__ import annotations

from pathlib import Path
import threading

RATE = 16000
N_FFT, HOP, WINDOW, MELS = 512, 160, 400, 80


def _hz_to_mel(f):
    import numpy as np
    f = np.asarray(f, dtype=np.float64)
    linear = f / (200.0 / 3.0)
    logstep = np.log(6.4) / 27.0
    return np.where(f >= 1000.0, 15.0 + np.log(np.maximum(f, 1e-9) / 1000.0) / logstep, linear)


def _mel_to_hz(m):
    import numpy as np
    m = np.asarray(m, dtype=np.float64)
    logstep = np.log(6.4) / 27.0
    return np.where(m >= 15.0, 1000.0 * np.exp(logstep * (m - 15.0)), m * 200.0 / 3.0)


def _filterbank():
    import numpy as np
    freqs = np.linspace(0, RATE / 2, N_FFT // 2 + 1)
    points = _mel_to_hz(np.linspace(_hz_to_mel(0), _hz_to_mel(RATE / 2), MELS + 2))
    bank = np.zeros((MELS, len(freqs)))
    for index in range(MELS):
        low, centre, high = points[index:index + 3]
        rising = (freqs - low) / (centre - low)
        falling = (high - freqs) / (high - centre)
        bank[index] = np.maximum(0, np.minimum(rising, falling)) * 2.0 / (high - low)
    return bank.astype(np.float32)


_BANK = None
_WINDOW = None


def features(samples):
    """16 kHz float32 mono -> (80, frames) normalised log-mel features."""
    import numpy as np
    global _BANK, _WINDOW
    if _BANK is None:
        _BANK = _filterbank()
        pad = (N_FFT - WINDOW) // 2
        _WINDOW = np.pad(np.hanning(WINDOW).astype(np.float32), (pad, N_FFT - WINDOW - pad))
    audio = np.asarray(samples, dtype=np.float32)
    if len(audio) < WINDOW:
        audio = np.pad(audio, (0, WINDOW - len(audio)))
    audio = np.concatenate([audio[:1], audio[1:] - 0.97 * audio[:-1]])
    audio = np.pad(audio, N_FFT // 2, mode="reflect")
    count = 1 + (len(audio) - N_FFT) // HOP
    index = np.arange(N_FFT)[None, :] + HOP * np.arange(count)[:, None]
    power = np.abs(np.fft.rfft(audio[index] * _WINDOW, axis=1)) ** 2
    mel = np.log(power @ _BANK.T + 2.0 ** -24).T
    mean = mel.mean(axis=1, keepdims=True)
    std = mel.std(axis=1, keepdims=True) + 1e-5
    return ((mel - mean) / std).astype(np.float32)


class CtcModel:
    """Greedy CTC decoding of one NeMo export with a 'token id' vocabulary (blank last)."""

    def __init__(self, model: Path | str, vocabulary: Path | str, threads: int = 4):
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        self._session = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
        tokens = {}
        for line in Path(vocabulary).read_text(encoding="utf-8").splitlines():
            if line.strip():
                token, number = line.rsplit(" ", 1)
                tokens[int(number)] = token
        self._tokens = [tokens.get(index, "") for index in range(max(tokens) + 1)]
        self._lock = threading.Lock()

    def recognize(self, samples) -> str:
        import numpy as np
        feats = features(samples)[None]
        with self._lock:
            logprobs = self._session.run(None, {"audio_signal": feats,
                                                "length": np.array([feats.shape[2]], dtype=np.int64)})[0][0]
        best = logprobs.argmax(axis=1)
        blank = logprobs.shape[1] - 1
        pieces, previous = [], -1
        for token in best:
            token = int(token)
            if token != blank and token != previous and token < len(self._tokens):
                pieces.append(self._tokens[token])
            previous = token
        text = "".join(piece for piece in pieces if piece not in ("<unk>", "<blk>"))
        return " ".join(text.replace("▁", " ").split())
