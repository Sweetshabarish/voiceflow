"""Start VoiceFlow in the tray when the user signs in to Windows (per-user, no admin)."""
from __future__ import annotations

import os
from pathlib import Path
import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "VoiceFlow"


def command() -> str:
    if getattr(sys, "frozen", False):           # packaged VoiceFlow.exe
        return f'"{sys.executable}"'
    executable = Path(sys.executable)
    windowless = executable.with_name("pythonw.exe")
    launcher = Path(__file__).resolve().parent.parent / "start_voiceflow.pyw"
    return f'"{windowless if windowless.exists() else executable}" "{launcher}"'


AGENT = Path.home() / "Library" / "LaunchAgents" / "app.voiceflow.plist"


def _mac_program() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, str(Path(__file__).resolve().parent.parent / "start_voiceflow.pyw")]


def is_enabled() -> bool:
    if sys.platform == "darwin":
        return AGENT.exists()
    if os.name != "nt":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, VALUE_NAME)[0] == command()
    except OSError:
        return False


def set_enabled(enabled: bool) -> None:
    if sys.platform == "darwin":
        import plistlib
        if enabled:
            AGENT.parent.mkdir(parents=True, exist_ok=True)
            AGENT.write_bytes(plistlib.dumps({"Label": "app.voiceflow", "ProgramArguments": _mac_program(),
                                              "RunAtLoad": True, "ProcessType": "Interactive"}))
        else:
            AGENT.unlink(missing_ok=True)
        return
    if os.name != "nt":
        raise RuntimeError("Starting automatically is supported on Windows and macOS.")
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command())
        else:
            try:
                winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
