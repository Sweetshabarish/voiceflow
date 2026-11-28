"""Small atomic local store; cloud secrets use Windows DPAPI, never plain JSON."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import uuid


DEFAULT_SETTINGS = {
    "dictation_mode": "flow",
    "provider": "local",
    "local_model": "base",
    "cloud_model": "gpt-transcribe",
    "language": "auto",
    "microphone": None,
    "auto_type": True,
    "keep_history": True,
    "cleanup_mode": "off",
    "cleanup_cloud_model": "gpt-6.1-terra",
    "vocabulary": "VoiceFlow, ChatGPT, Claude",
    "toggle_key": "F9",
    "hold_ctrl": True,
    "floating_mic": True,
    "wake_enabled": False,
    "auto_stop": True,
    "smart_format": True,
    "voice_commands": True,
    "trailing_space": True,
    "flow_live": True,
    "keep_recordings": False,
    "autostart": False,
    "replacements": "",
    "snippets": "",
    "auto_languages": "en, hi, ta, te, kn, ml",
    "pause_seconds": 3.0,
    "hold_seconds": 2.0,
}
LOCAL_MODELS = ("tiny", "base", "small", "large-v3-turbo")


def _settings(data: object) -> dict:
    result = DEFAULT_SETTINGS.copy()
    if not isinstance(data, dict):
        return result
    if data.get("dictation_mode") in ("flow", "live", "multilingual", "streaming", "polished"):
        result["dictation_mode"] = data["dictation_mode"]
    if data.get("provider") in ("local", "cloud"):
        result["provider"] = data["provider"]
    if data.get("local_model") in LOCAL_MODELS:
        result["local_model"] = data["local_model"]
    model = data.get("cloud_model")
    if isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", model):
        result["cloud_model"] = model
    language = data.get("language")
    if isinstance(language, str) and (language == "auto" or re.fullmatch(r"[a-z]{2,3}(?:-[a-z]{2})?", language)):
        result["language"] = language
    microphone = data.get("microphone")
    if microphone is None or (type(microphone) is int and microphone >= 0):
        result["microphone"] = microphone
    for name in ("auto_type", "keep_history", "floating_mic", "wake_enabled", "auto_stop", "hold_ctrl",
                 "smart_format", "voice_commands", "trailing_space", "autostart", "flow_live", "keep_recordings"):
        if type(data.get(name)) is bool:
            result[name] = data[name]
    if data.get("cleanup_mode") in ("off", "local", "cloud"):
        result["cleanup_mode"] = data["cleanup_mode"]
    model = data.get("cleanup_cloud_model")
    if isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", model):
        result["cleanup_cloud_model"] = model
    if data.get("toggle_key") in ("F9", "F8", "Ctrl+Alt+Space", "Ctrl+Alt+F9"):
        result["toggle_key"] = data["toggle_key"]
    if isinstance(data.get("vocabulary"), str):
        result["vocabulary"] = data["vocabulary"].strip()[:2000]
    for name in ("replacements", "snippets"):
        if isinstance(data.get(name), str):
            result[name] = data[name].replace("\x00", "").strip()[:12000]
    languages = data.get("auto_languages")
    if isinstance(languages, str):
        codes = [code for code in re.split(r"[,;\s]+", languages.strip().lower()) if re.fullmatch(r"[a-z]{2,3}", code)]
        result["auto_languages"] = ", ".join(dict.fromkeys(codes))[:80]
    for name, low, high in (("pause_seconds", 0.8, 5.0), ("hold_seconds", 0.5, 4.0)):
        value = data.get(name)
        if type(value) in (int, float) and low <= value <= high:
            result[name] = round(float(value), 1)
    return result


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".voiceflow-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(data: bytes, decrypt: bool = False) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Saving an API key securely requires Windows.")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt.CryptProtectData.argtypes = [ctypes.POINTER(_Blob), wintypes.LPCWSTR, ctypes.POINTER(_Blob),
                                      ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    crypt.CryptProtectData.restype = wintypes.BOOL
    crypt.CryptUnprotectData.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                                        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    crypt.CryptUnprotectData.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = _Blob()
    if decrypt:
        ok = crypt.CryptUnprotectData(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target))
    else:
        ok = crypt.CryptProtectData(ctypes.byref(source), "VoiceFlow API key", None, None, None, 1, ctypes.byref(target))
    if not ok:
        raise RuntimeError("Windows could not unlock the API key. Save your key again in Settings." if decrypt
                           else "Windows could not securely save the API key.")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel.LocalFree(target.pbData)


class Store:
    def __init__(self, base_dir: Path | str | None = None):
        default = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "VoiceFlow"
        self.base_dir = Path(base_dir) if base_dir is not None else default
        self.cache_dir = self.base_dir / "models"
        self._lock = threading.RLock()

    @staticmethod
    def _read(path: Path, default):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return default

    def load_settings(self) -> dict:
        with self._lock:
            return _settings(self._read(self.base_dir / "settings.json", {}))

    def save_settings(self, settings: dict) -> None:
        with self._lock:
            data = json.dumps(_settings(settings), ensure_ascii=False, indent=2).encode("utf-8")
            _atomic_write(self.base_dir / "settings.json", data)

    def load_history(self) -> list[dict]:
        with self._lock:
            history = self._read(self.base_dir / "history.json", [])
            if not isinstance(history, list):
                return []
            return [entry for entry in history if isinstance(entry, dict) and isinstance(entry.get("text"), str)
                    and isinstance(entry.get("created_at"), str) and entry.get("provider") in ("local", "cloud")][:100]

    def add_history(self, text: str, provider: str, original_text: str = "") -> dict | None:
        with self._lock:
            if not self.load_settings()["keep_history"] or not text.strip():
                return None
            entry = {"id": uuid.uuid4().hex, "text": text.strip(), "provider": provider,
                     "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            if original_text and original_text.strip() != text.strip():
                entry["original_text"] = original_text.strip()
            history = [entry, *self.load_history()][:100]
            _atomic_write(self.base_dir / "history.json", json.dumps(history, ensure_ascii=False, indent=2).encode("utf-8"))
            return entry

    def save_recording(self, wav: bytes, details: dict, keep: int = 20) -> Path:
        """Opt-in troubleshooting copy of one dictation (audio + what was recognised), newest `keep` only."""
        with self._lock:
            folder = self.base_dir / "recordings"
            folder.mkdir(parents=True, exist_ok=True)
            stem = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
            _atomic_write(folder / f"{stem}.wav", wav)
            _atomic_write(folder / f"{stem}.json", json.dumps(details, ensure_ascii=False, indent=1).encode("utf-8"))
            stems = sorted({path.stem for path in folder.glob("*.wav")})
            for old in stems[:-keep]:
                for suffix in (".wav", ".json"):
                    (folder / (old + suffix)).unlink(missing_ok=True)
            return folder / f"{stem}.wav"

    def clear_history(self) -> None:
        with self._lock:
            _atomic_write(self.base_dir / "history.json", b"[]\n")

    def save_api_key(self, key: str) -> None:
        with self._lock:
            path = self.base_dir / "api-key.dpapi"
            if not key.strip():
                path.unlink(missing_ok=True)
                return
            _atomic_write(path, _dpapi(key.strip().encode("utf-8")))

    def load_api_key(self) -> str:
        with self._lock:
            path = self.base_dir / "api-key.dpapi"
            if not path.exists():
                return ""
            return _dpapi(path.read_bytes(), decrypt=True).decode("utf-8")
