"""Scratch text target for manual dictation tests; never simulates user input.

Run in a separate process, click the large field, then use VoiceFlow shortcuts.
The only output is .test-output/insertion.json containing scratch field text,
native focus handles and Enter key event counts. A second field permits testing
that changing the native focused control blocks automatic insertion.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tkinter as tk
import time

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from voiceflow import windows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=PROJECT / ".test-output" / "insertion.json")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    root = tk.Tk()
    root.title("VoiceFlow insertion test")
    root.geometry("900x560+120+100")
    root.configure(bg="#172027")
    tk.Label(root, text="VoiceFlow insertion test", font=("Segoe UI", 24, "bold"),
             bg="#172027", fg="#DBF89B").pack(anchor="w", padx=24, pady=(22, 8))
    tk.Label(root, text="Click the large field. Press the dictation shortcut twice.\n"
                       "This scratch window records inserted text and whether Enter was pressed.",
             justify="left", font=("Segoe UI", 12), bg="#172027", fg="#E7EEEF").pack(anchor="w", padx=24, pady=(0, 14))
    field = tk.Text(root, name="dictation_field", font=("Segoe UI", 19), height=7,
                    wrap="word", bg="#F8FBF5", fg="#101315", insertbackground="#101315", padx=16, pady=16)
    field.pack(fill="both", expand=True, padx=24)
    tk.Label(root, text="Optional second field — switch here while transcribing to test focus protection.",
             font=("Segoe UI", 10), bg="#172027", fg="#A6BAC6").pack(anchor="w", padx=24, pady=(16, 5))
    other = tk.Text(root, name="other_field", font=("Segoe UI", 14), height=2, wrap="word",
                    bg="#E9F0F3", fg="#101315", insertbackground="#101315", padx=12, pady=8)
    other.pack(fill="x", padx=24, pady=(0, 22))
    enter_events = 0
    updates = 0
    closed = False
    started = time.monotonic()

    def save():
        nonlocal updates
        updates += 1
        output = {
            "pid": os.getpid(), "title": root.title(), "text": field.get("1.0", "end-1c"),
            "other_text": other.get("1.0", "end-1c"), "enter_key_events": enter_events,
            "field_hwnd": field.winfo_id(), "other_field_hwnd": other.winfo_id(),
            "foreground": windows.foreground_window(), "focus": windows.current_focus(),
            "updates": updates, "seconds": round(time.monotonic() - started, 3), "closed": closed,
        }
        temporary = args.output.with_suffix(".tmp")
        temporary.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(args.output)

    def modified(event):
        if event.widget.edit_modified():
            event.widget.edit_modified(False)
            save()

    def key(event):
        nonlocal enter_events
        if event.keysym in ("Return", "KP_Enter"):
            enter_events += 1
            root.after_idle(save)

    def close():
        nonlocal closed
        closed = True
        save()
        root.destroy()

    for widget in (field, other):
        widget.bind("<<Modified>>", modified)
        widget.bind("<KeyPress>", key)
        widget.bind("<FocusIn>", lambda _event: root.after_idle(save))
    root.protocol("WM_DELETE_WINDOW", close)
    root.after(100, save)
    root.mainloop()


if __name__ == "__main__":
    main()
