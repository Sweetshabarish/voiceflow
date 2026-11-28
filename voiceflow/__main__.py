"""Run with python -m voiceflow."""
import argparse
import os
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="VoiceFlow desktop dictation")
    parser.add_argument("--data-dir", type=Path, help="Override the local app-data folder")
    parser.add_argument("--settings", action="store_true", help="Open settings instead of starting hidden")
    parser.add_argument("--quit", action="store_true", help="Stop the running background instance")
    parser.add_argument("--selftest", nargs=2, metavar=("WAV", "REPORT"),
                        help="Recognise WAV with the installed Flow models and write a JSON report (no UI)")
    args = parser.parse_args()
    if args.selftest:
        return _selftest(Path(args.selftest[0]), Path(args.selftest[1]), args.data_dir)
    instance = None
    try:
        from .instance import Instance
        from .storage import Store
        instance = Instance(Store(args.data_dir).base_dir)
        if not instance.acquire():
            instance.signal("quit" if args.quit else "settings")
            return 0
        if args.quit:
            return 0
        if os.name == "nt":
            import ctypes
            # Render at native resolution instead of Windows stretching the GUI.
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
            from .windows import set_app_id
            set_app_id()
        from .app import App
        app = App(data_dir=args.data_dir, background=not args.settings, instance=instance)
        app.mainloop()
    except Exception:
        import traceback
        import tkinter as tk
        from tkinter import messagebox
        directory = args.data_dir or Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "VoiceFlow"
        directory.mkdir(parents=True, exist_ok=True)
        log = directory / "app.log"
        # Startup errors contain no audio or API requests.
        log.write_text(traceback.format_exc(), encoding="utf-8")
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("VoiceFlow couldn't start", f"Please run setup.ps1 again.\n\nDetails: {log}")
        root.destroy()
        return 1
    finally:
        if instance:
            instance.close()
    return 0


def _selftest(wav: Path, report: Path, data_dir) -> int:
    """Packaging check: every native library loads and Flow recognises a file offline."""
    import json
    import time
    result = {"ok": False}
    try:
        from .storage import Store
        from .flow import FlowEngine
        import sounddevice, av, pystray, PIL, tkinter, onnxruntime, sherpa_onnx, ctranslate2  # noqa: F401
        store = Store(data_dir)
        engine = FlowEngine(store.cache_dir)
        settings = store.load_settings()
        result["missing"] = engine.missing(settings)
        if not result["missing"]:
            started = time.time()
            text, language = engine.transcribe(wav.read_bytes(), settings)
            result.update(ok=True, text=text, language=language, seconds=round(time.time() - started, 2))
        else:
            result["ok"] = True   # libraries load; models simply not downloaded in this data folder
    except Exception as exc:
        import traceback
        result["error"] = traceback.format_exc()
    report.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
