"""Guarded cumulative live typing; no clipboard, selection or Enter actions.

Physical keyboard/mouse hooks retain only modifier state and an interrupted
flag. They do not translate, collect or log text. They always forward input.
The optional interruption callback runs after hooks are released and should
only queue work onto the app's UI thread.

Live revisions are limited to printable ASCII tails. A generic Windows editor
can transform or reject injected characters; SendInput cannot acknowledge the
editor's resulting document. This component therefore fails closed on known
uncertainty, but cannot promise arbitrary editors implement plain-text typing.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import threading
import time
from typing import Callable, Iterable

from .windows import (INPUT, KEYBDINPUT, _literal_text, _unicode_inputs,
                      _user32, current_focus, foreground_window, is_window)


WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
WM_TIMER, WM_QUIT = 0x0113, 0x0012
DOWN_MESSAGES = frozenset((WM_KEYDOWN, WM_SYSKEYDOWN))
UP_MESSAGES = frozenset((WM_KEYUP, WM_SYSKEYUP))
MODIFIERS = frozenset((0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5))
MOUSE_BUTTONS = (0x01, 0x02, 0x04, 0x05, 0x06)
MOUSE_ACTIVITY = frozenset((0x0201, 0x0202, 0x0203, 0x0204, 0x0205, 0x0206,
                            0x0207, 0x0208, 0x0209, 0x020A, 0x020B, 0x020C,
                            0x020D, 0x020E))
MAX_REVISION = 256
FINAL_REVISION = 4000   # the closing autocorrect may rewrite a whole dictation
BATCH_SIZE = 16
_UNRELEASED_GUARDS: list["LiveOutput"] = []


def _normalize(text: str) -> str:
    if not isinstance(text, str):
        raise TypeError("Live dictation must be text.")
    if len(text) > 24_000:
        raise ValueError("Live dictation is too long for safe automatic typing.")
    # A live stream never emits newline, Tab, CR, or control-key actions.
    result = _literal_text(text).replace("\n", " ")
    result.encode("utf-16-le")  # Reject unmatched surrogate code points before any edit.
    return result


def _patch(previous: str, desired: str, limit: int = MAX_REVISION) -> tuple[int, str]:
    """Return own-tail backspaces and replacement; never includes outside text."""
    prefix = 0
    for before, after in zip(previous, desired):
        if before != after:
            break
        prefix += 1
    if prefix == len(previous):
        return 0, desired[prefix:]
    # Revisions replace complete affected words. Appends need no deletion.
    while prefix and previous[prefix - 1] != " ":
        prefix -= 1
    tail = previous[prefix:]
    if not tail.isascii() or any(not (32 <= ord(char) <= 126) for char in tail):
        raise RuntimeError("Live typing paused because this Unicode correction cannot be safely erased. Already typed text was kept.")
    if len(tail) > limit:
        raise RuntimeError("Live typing paused because the correction was too large. Already typed text was kept.")
    return len(tail), desired[prefix:]


def _allowed_keys(values: Iterable[int | str]) -> frozenset[int]:
    result = set()
    for value in values:
        if isinstance(value, str):
            name = value.upper().strip()
            if not (name.startswith("F") and name[1:].isdigit() and 1 <= int(name[1:]) <= 24):
                raise ValueError("Only an actual F-key dictation shortcut can bypass the live typing guard.")
            value = 0x6F + int(name[1:])
        if not isinstance(value, int) or not 0x70 <= value <= 0x87:
            raise ValueError("Only an actual F-key dictation shortcut can bypass the live typing guard.")
        result.add(value)
    return frozenset(result)


class _ActivityGuard:
    """Event policy, separate from native callbacks for deterministic tests."""
    def __init__(self, interrupt: Callable[[str], None], allowed: frozenset[int]):
        self.interrupt = interrupt
        self.allowed = allowed
        self.modifiers: set[int] = set()

    def key(self, key: int, down: bool, *, injected=False) -> None:
        if injected:
            return
        if key in MODIFIERS:
            if down:
                self.modifiers.add(key)
            else:
                self.modifiers.discard(key)
            return
        if key not in self.allowed:
            # A key-up seen first can be a held navigation key from before
            # startup. Fail closed rather than assuming it was harmless.
            self.interrupt("Live typing paused because you used the keyboard. Already typed text was kept.")

    def mouse(self, message: int, *, injected=False) -> None:
        if not injected and message in MOUSE_ACTIVITY:
            self.interrupt("Live typing paused because you clicked or scrolled. Already typed text was kept.")


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", ctypes.c_uint32), ("scanCode", ctypes.c_uint32),
                ("flags", ctypes.c_uint32), ("time", ctypes.c_uint32),
                ("dwExtraInfo", ctypes.c_size_t)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class _MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", _POINT), ("mouseData", ctypes.c_uint32),
                ("flags", ctypes.c_uint32), ("time", ctypes.c_uint32),
                ("dwExtraInfo", ctypes.c_size_t)]


_HOOKPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class _Native:
    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("Guarded live typing requires Windows.")
        self.user = _user32()
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        self.user.SetWindowsHookExW.restype = wintypes.HANDLE
        self.user.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
        self.user.UnhookWindowsHookEx.restype = wintypes.BOOL
        self.user.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        self.user.CallNextHookEx.restype = ctypes.c_ssize_t
        self.user.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        self.user.SetTimer.restype = ctypes.c_size_t
        self.user.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        self.user.KillTimer.restype = wintypes.BOOL
        self.kernel.GetCurrentThreadId.argtypes = []
        self.kernel.GetCurrentThreadId.restype = wintypes.DWORD
        self.kernel.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        self.kernel.GetModuleHandleW.restype = wintypes.HMODULE


class LiveOutput:
    """Send cumulative recognizer output into the original focused control.

    start() either installs both passive hooks or raises. update() returns
    False ONLY for a temporarily held modifier; call again with the latest
    cumulative text after release. Unsafe/inactive updates raise RuntimeError.
    text is the last successfully sent cumulative text, including completed
    batches when a later batch is deferred. close() never erases typed text.
    Each instance owns one session and cannot be restarted after close/interrupt.
    """
    def __init__(self, target_hwnd: int, target_focus: int, *,
                 on_interrupt: Callable[[str], None] | None = None,
                 allowed_keys: Iterable[int | str] = ()):
        self.target_hwnd = int(target_hwnd)
        self.target_focus = int(target_focus)
        self.on_interrupt = on_interrupt
        self.allowed_keys = _allowed_keys(allowed_keys)
        self.error: str | None = None
        self.reason: str | None = None
        self._text = ""
        self._api: _Native | None = None
        self._active = threading.Event()
        self._ready = threading.Event()
        self._stopping = threading.Event()
        self._lifecycle_lock = threading.RLock()
        self._update_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._keyboard_hook = None
        self._mouse_hook = None
        self._timer = 0
        self._last_tick = 0.0
        self._started = False
        self._closed = False
        self._guard = _ActivityGuard(self._interrupt, self.allowed_keys)
        self._keyboard_callback = _HOOKPROC(self._keyboard)
        self._mouse_callback = _HOOKPROC(self._mouse)

    @property
    def active(self) -> bool:
        return self._active.is_set() and not self._stopping.is_set()

    @property
    def text(self) -> str:
        return self._text

    def _matches(self) -> bool:
        return bool(self.target_hwnd and self.target_focus and is_window(self.target_hwnd) and
                    foreground_window() == self.target_hwnd and current_focus() == self.target_focus)

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._started or self._closed:
                if self.active:
                    return
                raise RuntimeError(self.reason or "This live typing session is closed. Start a new dictation.")
            self._api = _Native()
            if not self._matches():
                raise RuntimeError("Focus the intended text field before starting live dictation.")
            self._started = True
            self._active.set()
            self._thread = threading.Thread(target=self._run, name="voiceflow-live-input-guard", daemon=True)
            self._thread.start()
            if not self._ready.wait(3):
                self.close()
                raise RuntimeError("Windows did not initialize the live typing guard. No text was typed.")
            if self.error or not self.active:
                message = self.error or self.reason or "The live typing guard stopped. No text was typed."
                self.close()
                raise RuntimeError(message)

    def _interrupt(self, reason: str) -> None:
        # This runs inside the hook BEFORE the physical event reaches an app.
        # Do not acquire the update lock or call UI code here.
        was_active = self._active.is_set()
        self._active.clear()
        self._stopping.set()
        if was_active and self.reason is None:
            self.reason = reason
        if self._thread_id and self._api is not None:
            try:
                self._api.user.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass  # The timer also wakes the worker to observe _stopping.

    def _keyboard(self, code, message, pointer):
        try:
            if code == 0 and self.active and message in DOWN_MESSAGES | UP_MESSAGES:
                event = ctypes.cast(pointer, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                self._guard.key(int(event.vkCode), message in DOWN_MESSAGES,
                                injected=bool(event.flags & (0x10 | 0x02)))
        except Exception:
            self._interrupt("The live typing input guard failed. Already typed text was kept.")
        return self._api.user.CallNextHookEx(None, code, message, pointer)

    def _mouse(self, code, message, pointer):
        try:
            if code == 0 and self.active and message in MOUSE_ACTIVITY:
                event = ctypes.cast(pointer, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                self._guard.mouse(message, injected=bool(event.flags & 0x03))
        except Exception:
            self._interrupt("The live typing input guard failed. Already typed text was kept.")
        return self._api.user.CallNextHookEx(None, code, message, pointer)

    def _tick(self) -> None:
        self._last_tick = time.monotonic()
        if self.active and not self._matches():
            self._interrupt("The active window or field changed. Already typed text was kept.")
        # Recover a modifier release hidden by a desktop transition. A key
        # physically held still defers output via GetAsyncKeyState below.
        self._guard.modifiers.intersection_update(
            key for key in tuple(self._guard.modifiers) if self._api.user.GetAsyncKeyState(key) & 0x8000)

    def _run(self) -> None:
        api = self._api
        try:
            self._thread_id = int(api.kernel.GetCurrentThreadId())
            message = wintypes.MSG()
            api.user.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
            module = api.kernel.GetModuleHandleW(None)
            self._keyboard_hook = api.user.SetWindowsHookExW(13, self._keyboard_callback, module, 0)
            if not self._keyboard_hook:
                raise RuntimeError(f"Windows could not enable the live keyboard guard (error {ctypes.get_last_error()}). Live typing is unavailable.")
            self._mouse_hook = api.user.SetWindowsHookExW(14, self._mouse_callback, module, 0)
            if not self._mouse_hook:
                raise RuntimeError(f"Windows could not enable the live mouse guard (error {ctypes.get_last_error()}). Live typing is unavailable.")
            for key in range(1, 256):
                if api.user.GetAsyncKeyState(key) & 0x8000:
                    if key in MODIFIERS:
                        self._guard.modifiers.add(key)
                    elif key not in self.allowed_keys:
                        self._interrupt("Release other keys and mouse buttons before starting live dictation.")
                        break
            if not self.active:
                return
            self._timer = int(api.user.SetTimer(None, 0, 50, None))
            if not self._timer:
                raise RuntimeError("Windows could not start the live input guard timer.")
            self._last_tick = time.monotonic()
            self._ready.set()
            while not self._stopping.is_set():
                result = api.user.GetMessageW(ctypes.byref(message), None, 0, 0)
                if result == 0:
                    if not self._stopping.is_set():
                        self._interrupt("The live input guard stopped. Already typed text was kept.")
                    break
                if result == -1:
                    raise RuntimeError("The live input guard stopped unexpectedly. Already typed text was kept.")
                if message.message == WM_TIMER and message.wParam == self._timer:
                    self._tick()
        except Exception as exc:
            self.error = str(exc)
            self._interrupt(self.error)
        finally:
            self._active.clear()
            self._stopping.set()
            if self._timer:
                try:
                    api.user.KillTimer(None, self._timer)
                except Exception:
                    self.error = self.error or "Could not release the live guard timer."
                self._timer = 0
            for attribute in ("_mouse_hook", "_keyboard_hook"):
                handle = getattr(self, attribute)
                if handle:
                    try:
                        if not api.user.UnhookWindowsHookEx(handle):
                            raise RuntimeError("Windows did not release the input hook.")
                    except Exception:
                        self.error = self.error or "Could not release a live typing input guard."
                        # Retain native callback pointers on an uncertain API
                        # failure; an inactive callback only forwards events.
                        if self not in _UNRELEASED_GUARDS:
                            _UNRELEASED_GUARDS.append(self)
                    setattr(self, attribute, None)
            self._thread_id = 0
            self._ready.set()
            if self.reason is not None and self.on_interrupt is not None:
                try:
                    self.on_interrupt(self.reason)
                except Exception:
                    # Input is already disabled; UI failure cannot re-enable it.
                    self.error = self.error or "VoiceFlow could not display the live typing interruption."

    def _ensure(self) -> None:
        if not self.active:
            raise RuntimeError(self.reason or "Live typing is no longer active. Already typed text was kept.")
        if not self._thread or not self._thread.is_alive() or time.monotonic() - self._last_tick > 0.75:
            self._interrupt("The live input guard stopped responding. Already typed text was kept.")
            raise RuntimeError(self.reason)
        if not self._matches():
            self._interrupt("The active window or field changed. Already typed text was kept.")
            raise RuntimeError(self.reason)

    def _held(self) -> bool:
        return bool(self._guard.modifiers) or any(self._api.user.GetAsyncKeyState(key) & 0x8000 for key in MODIFIERS)

    def _send(self, values) -> bool:
        self._ensure()
        if self._held():
            return False
        # Recheck immediately before each short native batch. Hooks never wait
        # on _update_lock, so physical activity can invalidate us synchronously.
        if not self.active:
            raise RuntimeError(self.reason or "Live typing was interrupted.")
        count = self._api.user.SendInput(len(values), values, ctypes.sizeof(INPUT))
        if count != len(values):
            self._interrupt("Windows blocked live typing. Some text may have been inserted; check the field before inserting the transcript again.")
            raise RuntimeError(self.reason)
        return True

    def finalize(self, final_text: str) -> bool:
        """Replace the live words with the corrected text (line breaks allowed).

        Same contract as update(): False only while a modifier is held.
        """
        return self.update(final_text, final=True)

    def update(self, cumulative_text: str, final: bool = False, limit: int | None = None) -> bool:
        with self._update_lock:
            self._ensure()
            try:
                desired = _normalize(cumulative_text)
                if final:  # only the closing correction may contain line breaks
                    desired = _literal_text(cumulative_text)
                    desired.encode("utf-16-le")
            except (TypeError, ValueError, UnicodeError):
                self._interrupt("Live typing received unsupported text. Already typed text was kept.")
                raise RuntimeError(self.reason) from None
            if desired == self._text:
                return True
            try:
                remove, replacement = _patch(self._text, desired, limit or (FINAL_REVISION if final else MAX_REVISION))
            except RuntimeError as exc:
                self._interrupt(str(exc))
                raise
            if self._held():
                return False
            while remove:
                count = min(BATCH_SIZE, remove)
                entries = []
                for _ in range(count):
                    entries.extend((INPUT(type=1, ki=KEYBDINPUT(0x08, 0, 0, 0, 0)),
                                    INPUT(type=1, ki=KEYBDINPUT(0x08, 0, 0x0002, 0, 0))))
                values = (INPUT * len(entries))(*entries)
                if not self._send(values):
                    return False
                self._text = self._text[:-count]
                remove -= count
            for offset in range(0, len(replacement), BATCH_SIZE):
                chunk = replacement[offset:offset + BATCH_SIZE]
                if not self._send(_unicode_inputs(chunk)):
                    return False
                self._text += chunk
            self._ensure()
            return True

    def close(self) -> None:
        with self._lifecycle_lock:
            self._closed = True
            self._active.clear()
            self._stopping.set()
            if self._thread_id and self._api is not None:
                try:
                    self._api.user.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
                except Exception:
                    pass
            if self._thread and self._thread is not threading.current_thread():
                self._thread.join(timeout=3)
                if self._thread.is_alive():
                    raise RuntimeError("The live input guard is still stopping. Restart VoiceFlow if this continues.")
