"""Detect a two-second Ctrl-only hold without consuming normal keyboard input.

This is an activation gesture, not push-to-talk: key release only rearms the
gesture. No text is decoded, recorded, or logged. on_activate must be a short
callback that queues work; it runs on the dedicated Windows message thread.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import threading
import time
from typing import Callable, Iterable

THRESHOLD_SECONDS = 2.0


def set_threshold(seconds: float) -> float:
    """Change how long Ctrl must be held alone (clamped to 0.5-4 seconds)."""
    global THRESHOLD_SECONDS
    try:
        THRESHOLD_SECONDS = min(4.0, max(0.5, float(seconds)))
    except (TypeError, ValueError):
        THRESHOLD_SECONDS = 2.0
    return THRESHOLD_SECONDS
VK_CONTROL = 0x11
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
CTRL_KEYS = frozenset((VK_LCONTROL, VK_RCONTROL))
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
WM_TIMER, WM_QUIT = 0x0113, 0x0012
DOWN_MESSAGES = frozenset((WM_KEYDOWN, WM_SYSKEYDOWN))
UP_MESSAGES = frozenset((WM_KEYUP, WM_SYSKEYUP))
INJECTED_FLAGS = 0x10 | 0x02


def _canonical_key(key: int, flags: int = 0) -> int:
    if key == VK_CONTROL:
        return VK_RCONTROL if flags & 0x01 else VK_LCONTROL
    return key


class _HoldState:
    """Transient key-state bookkeeping; no callback or native API dependencies."""

    def __init__(self):
        self.ctrl: set[int] = set()
        self.other: set[int] = set()
        self.started: float | None = None
        self.disqualified = False
        self.fired = False
        self.stopped = False

    def seed(self, pressed: Iterable[int]) -> None:
        """A Ctrl already down at startup must be released before a new hold."""
        keys = {_canonical_key(key) for key in pressed}
        self.ctrl = keys & CTRL_KEYS
        self.other = keys - CTRL_KEYS
        self.started = None
        self.disqualified = bool(self.ctrl)
        self.fired = False

    def feed(self, key: int, down: bool, now: float, *, injected=False, flags=0) -> None:
        if self.stopped or injected:
            return
        key = _canonical_key(key, flags)
        if key in CTRL_KEYS:
            if down:
                if key in self.ctrl:  # Autorepeat never restarts the hold timer.
                    return
                if not self.ctrl:
                    self.started = now
                    self.disqualified = bool(self.other)
                    self.fired = False
                self.ctrl.add(key)
            else:
                self.ctrl.discard(key)
                if not self.ctrl:
                    self.started = None
                    self.disqualified = False
                    self.fired = False
        elif down:
            self.other.add(key)
            if self.ctrl:
                self.disqualified = True
        else:
            self.other.discard(key)

    def due(self, now: float) -> bool:
        if (self.stopped or not self.ctrl or self.started is None or
                self.disqualified or self.fired or now - self.started < THRESHOLD_SECONDS):
            return False
        self.fired = True
        return True

    def stop(self) -> None:
        self.stopped = True
        self.ctrl.clear()
        self.other.clear()
        self.started = None


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", ctypes.c_uint32), ("scanCode", ctypes.c_uint32),
                ("flags", ctypes.c_uint32), ("time", ctypes.c_uint32),
                ("dwExtraInfo", ctypes.c_size_t)]


_HOOKPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM,
)


class _Win32:
    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("The hold-Ctrl dictation gesture requires Windows.")
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        self.user.SetWindowsHookExW.restype = wintypes.HANDLE
        self.user.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
        self.user.UnhookWindowsHookEx.restype = wintypes.BOOL
        self.user.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        self.user.CallNextHookEx.restype = ctypes.c_ssize_t
        self.user.GetAsyncKeyState.argtypes = [ctypes.c_int]
        self.user.GetAsyncKeyState.restype = ctypes.c_short
        self.user.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        self.user.SetTimer.restype = ctypes.c_size_t
        self.user.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        self.user.KillTimer.restype = wintypes.BOOL
        self.user.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                         wintypes.UINT, wintypes.UINT, wintypes.UINT]
        self.user.PeekMessageW.restype = wintypes.BOOL
        self.user.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        self.user.GetMessageW.restype = wintypes.BOOL
        self.user.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self.user.PostThreadMessageW.restype = wintypes.BOOL
        self.kernel.GetCurrentThreadId.argtypes = []
        self.kernel.GetCurrentThreadId.restype = wintypes.DWORD
        self.kernel.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        self.kernel.GetModuleHandleW.restype = wintypes.HMODULE

    def pressed_keys(self) -> set[int]:
        # Exclude mouse buttons and generic modifier aliases. Tracking aliases
        # alongside left/right keys would leave stale state after a release.
        return {key for key in range(8, 255) if key not in (0x10, 0x11, 0x12)
                and self.user.GetAsyncKeyState(key) & 0x8000}


class CtrlHold:
    """Fire once when physical Ctrl alone remains down for at least 2 seconds.

    start() reports setup errors synchronously. stop() disables callbacks first,
    then joins and removes the hook/timer. Starting again requires a fresh Ctrl
    press; a key already held at startup never activates dictation.
    """

    def __init__(self, on_activate: Callable[[], None]):
        self.on_activate = on_activate
        self.error: str | None = None
        self._api: _Win32 | None = None
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._hook_handle = None
        self._timer = 0
        self._ready = threading.Event()
        self._stopping = threading.Event()
        self._lifecycle_lock = threading.RLock()
        self._activation_lock = threading.RLock()
        self._state = _HoldState()
        self._hook_callback = _HOOKPROC(self._hook)

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._thread and self._thread.is_alive():
                if self._stopping.is_set():
                    raise RuntimeError("The Ctrl shortcut is still stopping. Try again in a moment.")
                return
            self._api = _Win32()
            self.error = None
            self._state = _HoldState()
            self._ready.clear()
            self._stopping.clear()
            self._thread = threading.Thread(target=self._run, name="voiceflow-ctrl-hold", daemon=True)
            self._thread.start()
            if not self._ready.wait(3):
                self.stop()
                raise RuntimeError("Windows did not initialize the hold-Ctrl shortcut.")
            if self.error:
                error = self.error
                self.stop()
                raise RuntimeError(error)

    def _hook(self, code, message, pointer):
        # Every path forwards the original event. This listener never blocks a
        # shortcut, creates a key event, translates text, or logs key details.
        try:
            if code == 0 and not self._stopping.is_set() and message in DOWN_MESSAGES | UP_MESSAGES:
                event = ctypes.cast(pointer, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                if not event.flags & INJECTED_FLAGS:
                    self._state.feed(int(event.vkCode), message in DOWN_MESSAGES,
                                     time.monotonic(), flags=int(event.flags))
        except Exception:
            # Fail closed for this hold without breaking other apps' keyboard input.
            self._state.disqualified = True
        return self._api.user.CallNextHookEx(None, code, message, pointer)

    def _tick(self) -> None:
        if self._stopping.is_set() or not self._state.due(time.monotonic()):
            return
        # A desktop switch can hide a physical release from the hook. Recheck
        # Ctrl only before activation; synthetic text events remain ignored.
        if not any(self._api.user.GetAsyncKeyState(key) & 0x8000 for key in CTRL_KEYS):
            self._state.seed(self._api.pressed_keys())
            return
        with self._activation_lock:
            if self._stopping.is_set():
                return
            try:
                self.on_activate()
            except Exception:
                self.error = "The Ctrl shortcut could not notify VoiceFlow. Restart the app."

    def _run(self) -> None:
        api = self._api
        try:
            self._thread_id = int(api.kernel.GetCurrentThreadId())
            message = wintypes.MSG()
            api.user.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
            self._hook_handle = api.user.SetWindowsHookExW(
                13, self._hook_callback, api.kernel.GetModuleHandleW(None), 0,
            )
            if not self._hook_handle:
                raise RuntimeError(f"Windows could not enable the hold-Ctrl shortcut (error {ctypes.get_last_error()}). Launch VoiceFlow outside a restricted sandbox.")
            self._state.seed(api.pressed_keys())
            self._timer = int(api.user.SetTimer(None, 0, 25, None))
            if not self._timer:
                raise RuntimeError("Windows could not start the hold-Ctrl shortcut timer.")
            self._ready.set()
            while not self._stopping.is_set():
                result = api.user.GetMessageW(ctypes.byref(message), None, 0, 0)
                if result == 0:
                    break
                if result == -1:
                    raise RuntimeError("The hold-Ctrl shortcut listener stopped unexpectedly.")
                if message.message == WM_TIMER and message.wParam == self._timer:
                    self._tick()
        except Exception as exc:
            self.error = str(exc)
        finally:
            self._stopping.set()
            self._state.stop()
            if self._timer:
                try:
                    api.user.KillTimer(None, self._timer)
                except Exception:
                    self.error = self.error or "Windows could not release the Ctrl shortcut timer."
                self._timer = 0
            if self._hook_handle:
                try:
                    api.user.UnhookWindowsHookEx(self._hook_handle)
                except Exception:
                    self.error = self.error or "Windows could not release the Ctrl shortcut listener."
                self._hook_handle = None
            self._thread_id = 0
            self._ready.set()

    def stop(self) -> None:
        with self._lifecycle_lock:
            with self._activation_lock:
                self._stopping.set()
            if self._thread_id and self._api is not None:
                self._api.user.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            if self._thread and self._thread is not threading.current_thread():
                self._thread.join(timeout=3)
                if self._thread.is_alive():
                    raise RuntimeError("The Ctrl shortcut is still stopping. Restart VoiceFlow if this continues.")
