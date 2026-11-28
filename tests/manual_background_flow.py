r"""Manual Windows integration harness; never opens a microphone or uses cloud.

Run with the app's venv after quitting normal VoiceFlow instances:
    .venv\Scripts\pythonw.exe tests\manual_background_flow.py

It starts the real background UI, tray, native shortcuts, local Whisper engine,
and insertion path. Only microphone capture is replaced by fixtures/speech.wav.
Click the separate manual_target.py field and press the displayed toggle
shortcut twice. Inspect .test-output/status.json and insertion.json afterward.
The script never activates another app or synthesizes a shortcut.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time
import traceback
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from voiceflow import app as app_module
from voiceflow import windows
from voiceflow.instance import Instance
from voiceflow.transcribe import Transcriber
from voiceflow.cleanup import Cleaner


class FixtureRecorder:
    fixture = PROJECT / "tests" / "fixtures" / "logo-cleanup.wav"

    def __init__(self, on_level=None, on_limit=None):
        self.on_level = on_level
        self.on_limit = on_limit
        self.recording = False
        self.started = None
        self.last_warning = None

    @property
    def duration(self):
        return time.monotonic() - self.started if self.recording else 0.0

    def start(self, device=None):
        if self.recording:
            raise RuntimeError("Fixture recording is already in progress.")
        self.fixture.read_bytes()  # Fail before entering Listening if missing.
        self.recording = True
        self.started = time.monotonic()
        if self.on_level:
            self.on_level(0.08)

    def stop(self):
        if not self.recording:
            raise RuntimeError("Fixture recording has not started.")
        self.recording = False
        if self.on_level:
            self.on_level(0.0)
        return self.fixture.read_bytes()

    def cancel(self):
        self.recording = False
        if self.on_level:
            self.on_level(0.0)


class OfflineOnlyTranscriber(Transcriber):
    def transcribe(self, wav_bytes, settings, api_key=""):
        if settings.get("provider") != "local":
            raise RuntimeError("This test permits local transcription only.")
        return super().transcribe(wav_bytes, settings, "")

    def prepare_local(self, model, progress=None):
        raise RuntimeError("This test reads existing models and never downloads or changes them.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, default=Path(r"C:\Users\gshab\AppData\Local\VoiceFlow\models"))
    parser.add_argument("--output", type=Path, default=PROJECT / ".test-output")
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    status_path = args.output / "status.json"
    data_dir = args.output / "app-data"
    data_dir.mkdir(parents=True, exist_ok=True)
    # Only this scratch data folder is written; real preferences and API keys
    # are never opened. Model files are shared for read-only inference.
    (data_dir / "settings.json").write_text(json.dumps({
        "provider": "local", "local_model": "small", "language": "en",
        "auto_type": True, "keep_history": False,
        "cleanup_mode": "local", "toggle_key": "F9", "floating_mic": True,
        "wake_enabled": False, "auto_stop": True,
    }), encoding="utf-8")
    events = []
    started = time.monotonic()
    state = {"pid": os.getpid(), "fixture_audio": True, "cloud_disabled": True,
             "microphone_opened": False, "model_cache": str(args.models), "closed": False}

    def write_status():
        temporary = status_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(status_path)

    write_status()
    instance = Instance(data_dir)
    window = None
    try:
        if not instance.acquire():
            raise RuntimeError("Another manual background harness is already running.")
        engine = OfflineOnlyTranscriber(args.models)
        if not engine.local_ready("small"):
            raise RuntimeError(f"The existing small model is not ready at {args.models}. No download was attempted.")
        cleaner = Cleaner(args.models / "cleanup")
        with patch.object(app_module, "AudioRecorder", FixtureRecorder), \
             patch.object(app_module, "list_microphones", return_value=[]), \
             patch.object(app_module, "Transcriber", return_value=engine), \
             patch.object(app_module, "Cleaner", return_value=cleaner):
            window = app_module.App(data_dir=data_dir, background=True, instance=instance)

            def update_status():
                if window.closed:
                    return
                signature = (window.state, window.last_text, window.notice.cget("text"))
                if not events or events[-1]["signature"] != list(signature):
                    events.append({"seconds": round(time.monotonic() - started, 3), "signature": list(signature)})
                state.update({
                    "state": window.state, "last_text": window.last_text,
                    "notice": window.notice.cget("text"), "main_window_state": window.wm_state(),
                    "toggle_label": window.toggle_label, "cancel_label": window.cancel_label,
                    "insert_label": window.insert_label, "hotkey_error": window.hotkey_error,
                    "optional_hotkey_warning": window.hotkeys.warning if window.hotkeys else None,
                    "target": window.target, "target_focus": window.target_focus,
                    "foreground": windows.foreground_window(), "focus": windows.current_focus(),
                    "indicator_visible": bool(window.indicator and window.indicator.visible),
                    "cleanup_mode": window.settings["cleanup_mode"], "original_text": window.last_raw_text,
                    "events": events,
                })
                try:
                    write_status()
                except PermissionError:
                    pass  # A Windows inspector can briefly lock the scratch log.
                finally:
                    window.after(150, update_status)

            window.after(100, update_status)
            window.after(max(1, args.timeout) * 1000, lambda: window.events.put(("quit", None)))
            window.mainloop()
    except Exception:
        state["error"] = traceback.format_exc()
        raise
    finally:
        if window is not None and not window.closed:
            window._quit()
        instance.close()
        state["closed"] = True
        write_status()


if __name__ == "__main__":
    main()
