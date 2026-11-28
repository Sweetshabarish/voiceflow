"""Small Win32 bridge for shortcuts and clipboard-free Unicode typing.

Callbacks run on the hotkey worker; a GUI must marshal them onto its UI thread.
No keyboard hook is installed and no ordinary keystrokes are observed.
"""
from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from ctypes import wintypes
from typing import Callable


DWORD = ctypes.c_uint32
WORD = ctypes.c_uint16
LONG = ctypes.c_int32
ULONG_PTR = ctypes.c_size_t
TOGGLE_KEYS = ("F9", "F8", "Ctrl+Alt+Space", "Ctrl+Alt+F9")


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", WORD), ("wScan", WORD), ("dwFlags", DWORD),
                ("time", DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", LONG), ("dy", LONG), ("mouseData", DWORD),
                ("dwFlags", DWORD), ("time", DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", DWORD), ("wParamL", WORD), ("wParamH", WORD)]


class INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("value",)
    _fields_ = [("type", DWORD), ("value", INPUTUNION)]


class RECT(ctypes.Structure):
    _fields_ = [("left", LONG), ("top", LONG), ("right", LONG), ("bottom", LONG)]


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", DWORD), ("flags", DWORD),
                ("hwndActive", ctypes.c_void_p), ("hwndFocus", ctypes.c_void_p),
                ("hwndCapture", ctypes.c_void_p), ("hwndMenuOwner", ctypes.c_void_p),
                ("hwndMoveSize", ctypes.c_void_p), ("hwndCaret", ctypes.c_void_p),
                ("rcCaret", RECT)]


_api = None


def _user32():
    global _api
    if os.name != "nt":
        raise RuntimeError("Global dictation shortcuts and automatic typing require Windows.")
    if _api is None:
        api = ctypes.WinDLL("user32", use_last_error=True)
        api.GetForegroundWindow.argtypes = []
        api.GetForegroundWindow.restype = wintypes.HWND
        api.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GUITHREADINFO)]
        api.GetGUIThreadInfo.restype = wintypes.BOOL
        api.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        api.GetWindowThreadProcessId.restype = wintypes.DWORD
        api.IsWindow.argtypes = [wintypes.HWND]
        api.IsWindow.restype = wintypes.BOOL
        api.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        api.GetWindowTextLengthW.restype = ctypes.c_int
        api.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        api.GetWindowTextW.restype = ctypes.c_int
        api.GetAsyncKeyState.argtypes = [ctypes.c_int]
        api.GetAsyncKeyState.restype = ctypes.c_short
        api.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        api.SendInput.restype = wintypes.UINT
        api.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        api.RegisterHotKey.restype = wintypes.BOOL
        api.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        api.UnregisterHotKey.restype = wintypes.BOOL
        api.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                    wintypes.UINT, wintypes.UINT]
        api.GetMessageW.restype = wintypes.BOOL
        api.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                     wintypes.UINT, wintypes.UINT, wintypes.UINT]
        api.PeekMessageW.restype = wintypes.BOOL
        api.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT,
                                           wintypes.WPARAM, wintypes.LPARAM]
        api.PostThreadMessageW.restype = wintypes.BOOL
        _api = api
    return _api


def foreground_window() -> int:
    return int(_user32().GetForegroundWindow() or 0)


def is_window(hwnd: int) -> bool:
    return bool(hwnd and _user32().IsWindow(hwnd))


def window_title(hwnd: int) -> str:
    if not is_window(hwnd):
        return ""
    api = _user32()
    length = api.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    api.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value


def is_foreground(hwnd: int) -> bool:
    return is_window(hwnd) and foreground_window() == hwnd


def current_focus() -> int:
    """Return the foreground thread's native focused control, or zero."""
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    if not _user32().GetGUIThreadInfo(0, ctypes.byref(info)):
        return 0
    return int(info.hwndFocus or 0)


def process_id(hwnd: int) -> int:
    pid = wintypes.DWORD()
    _user32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def set_app_id() -> None:
    """Give the taskbar a stable application identity when supported."""
    if os.name == "nt":
        shell = ctypes.WinDLL("shell32", use_last_error=True)
        shell.SetCurrentProcessExplicitAppUserModelID.argtypes = [wintypes.LPCWSTR]
        shell.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
        shell.SetCurrentProcessExplicitAppUserModelID("VoiceFlow.Desktop.1")


def _literal_text(text: str) -> str:
    """Keep printable text and LF, never CR/Tab or other action characters."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    return "".join(char for char in text if char == "\n" or (ord(char) >= 32 and ord(char) != 127))


def _unicode_inputs(text: str):
    """Encode UTF-16 code units, including emoji surrogate pairs."""
    encoded = _literal_text(text).encode("utf-16-le")
    values = []
    for offset in range(0, len(encoded), 2):
        unit = int.from_bytes(encoded[offset:offset + 2], "little")
        values.append(INPUT(type=1, ki=KEYBDINPUT(0, unit, 0x0004, 0, 0)))
        values.append(INPUT(type=1, ki=KEYBDINPUT(0, unit, 0x0006, 0, 0)))
    return (INPUT * len(values))(*values)


def type_text(text: str, target_hwnd: int, target_focus: int | None = None) -> None:
    """Type into the original foreground window without changing the clipboard.

    Refuses insertion after switching windows or native focused controls.
    Browser fields may share a native control, so keep the cursor in the
    original field. Privileged apps may reject SendInput (Windows UIPI).
    """
    api = _user32()
    text = _literal_text(text)
    if not text:
        return
    def target_matches():
        return is_foreground(target_hwnd) and (target_focus is None or current_focus() == target_focus)

    if not target_matches():
        raise RuntimeError("The active window or field changed. Your transcript is available in VoiceFlow; focus the intended field and use the Insert last transcript shortcut.")
    deadline = time.monotonic() + 1.5
    modifiers = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Ctrl, Alt, Windows
    while any(api.GetAsyncKeyState(key) & 0x8000 for key in modifiers):
        if time.monotonic() >= deadline:
            raise RuntimeError("Release the shortcut keys. Your transcript is available in VoiceFlow; use the Insert last transcript shortcut to try again.")
        time.sleep(0.02)
    # Short batches recheck focus and limit how much can reach a changed window.
    for start in range(0, len(text), 32):
        if not target_matches():
            raise RuntimeError("The active window or field changed during typing. Some text may have been inserted. The full transcript is available in VoiceFlow; check the field before using Insert last transcript.")
        inputs = _unicode_inputs(text[start:start + 32])
        if not inputs:
            continue
        inserted = api.SendInput(len(inputs), inputs, ctypes.sizeof(INPUT))
        if inserted != len(inputs):
            raise RuntimeError("Windows blocked automatic typing. The target may be running as administrator and some text may have been inserted. Your transcript is available in VoiceFlow; check the field before using Insert last transcript.")


class Hotkeys:
    """Register toggle/cancel and an optional Insert last transcript shortcut.

    Read toggle_label, cancel_label, and insert_label after start() to display
    actual bindings. Plain F9 is the default; F8 and Ctrl+Alt+F9 are fallbacks.
    An unavailable optional Insert shortcut sets warning without disabling
    dictation. Callbacks run immediately on this worker, so their queue payload
    can capture foreground_window()/current_focus() at the key press.
    """
    TOGGLE_ID = 0x4F01
    CANCEL_ID = 0x4F02
    INSERT_ID = 0x4F03
    OPTIONS = TOGGLE_KEYS

    def __init__(self, on_toggle: Callable[[], None], on_cancel: Callable[[], None],
                 on_insert_last: Callable[[], None] | None = None, toggle_key: str = "F9"):
        if toggle_key not in TOGGLE_KEYS:
            raise ValueError("Choose a supported dictation shortcut: " + ", ".join(TOGGLE_KEYS))
        self.on_toggle = on_toggle
        self.on_cancel = on_cancel
        self.on_insert_last = on_insert_last
        self.toggle_key = toggle_key
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._stopping = threading.Event()
        self.error: str | None = None
        self.warning: str | None = None
        self.toggle_label = toggle_key
        self.cancel_label = "Ctrl+Alt+Escape"
        self.insert_label = ""

    def start(self) -> None:
        _user32()  # Fail synchronously on unsupported systems.
        if self._thread and self._thread.is_alive():
            return
        self.error = None
        self.warning = None
        self.insert_label = ""
        self._ready.clear()
        self._stopping.clear()
        self._thread = threading.Thread(target=self._run, name="voiceflow-hotkeys", daemon=True)
        self._thread.start()
        if not self._ready.wait(3):
            self.stop()
            raise RuntimeError("Windows did not initialize the dictation shortcuts.")
        if self.error:
            self.stop()
            raise RuntimeError(self.error)

    @staticmethod
    def _register(api, hotkey_id, alternatives) -> str:
        for alternative in alternatives:
            key, label = alternative[:2]
            modifiers = alternative[2] if len(alternative) == 3 else 0x4003
            if api.RegisterHotKey(None, hotkey_id, modifiers, key):
                return label
            error = ctypes.get_last_error()
            if error == 5:
                raise RuntimeError(f"Windows denied access to {label}. Launch VoiceFlow normally outside a restricted sandbox.")
            if error != 1409:
                raise RuntimeError(f"Cannot register {label} (Windows error {error}). Restart VoiceFlow and try again.")
        labels = " and ".join(alternative[1] for alternative in alternatives)
        raise RuntimeError(f"Other apps already use {labels}. Close the conflicting app and restart VoiceFlow.")

    def _toggle_bindings(self):
        choices = {"F9": (0x78, "F9", 0x4000), "F8": (0x77, "F8", 0x4000),
                   "Ctrl+Alt+Space": (0x20, "Ctrl+Alt+Space", 0x4003),
                   "Ctrl+Alt+F9": (0x78, "Ctrl+Alt+F9", 0x4003)}
        order = dict.fromkeys((self.toggle_key, "F9", "F8", "Ctrl+Alt+F9"))
        return tuple(choices[name] for name in order)

    def _run(self) -> None:
        api = _user32()
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentThreadId.argtypes = []
        kernel.GetCurrentThreadId.restype = wintypes.DWORD
        self._thread_id = int(kernel.GetCurrentThreadId())
        registered = []
        message = wintypes.MSG()
        # Explicitly create the thread's message queue before stop can post.
        api.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
        try:
            bindings = ((self.TOGGLE_ID, "toggle_label", self._toggle_bindings()),
                        (self.CANCEL_ID, "cancel_label", ((0x1B, "Ctrl+Alt+Escape"), (0x79, "Ctrl+Alt+F10"))))
            for hotkey_id, attribute, alternatives in bindings:
                setattr(self, attribute, self._register(api, hotkey_id, alternatives))
                registered.append(hotkey_id)
            if self.on_insert_last is not None:
                try:
                    self.insert_label = self._register(api, self.INSERT_ID,
                                                       ((0x56, "Ctrl+Alt+V"), (0x77, "Ctrl+Alt+F8")))
                    registered.append(self.INSERT_ID)
                except RuntimeError as exc:
                    self.insert_label = ""
                    self.warning = "Insert last transcript shortcut is unavailable. " + str(exc)
            self._ready.set()
            while not self._stopping.is_set():
                result = api.GetMessageW(ctypes.byref(message), None, 0, 0)
                if result == 0:
                    break
                if result == -1:
                    raise RuntimeError("The Windows shortcut listener stopped unexpectedly.")
                if message.message == 0x0312 and message.wParam in registered and not self._stopping.is_set():
                    callback = {self.TOGGLE_ID: self.on_toggle,
                                self.CANCEL_ID: self.on_cancel,
                                self.INSERT_ID: self.on_insert_last}.get(message.wParam)
                    if callback:
                        try:
                            callback()
                        except Exception:
                            logging.exception("Dictation shortcut callback failed")
        except Exception as exc:
            self.error = str(exc)
        finally:
            for hotkey_id in registered:
                api.UnregisterHotKey(None, hotkey_id)
            self._ready.set()
            self._thread_id = 0

    def stop(self) -> None:
        self._stopping.set()
        if self._thread_id:
            _user32().PostThreadMessageW(self._thread_id, 0x0012, 0, 0)
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)


def ctrl_down() -> bool:
    """Whether either Ctrl key is physically held right now."""
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(0x11) & 0x8000)
    except Exception:
        return False
