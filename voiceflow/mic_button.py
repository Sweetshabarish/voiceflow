"""A small clickable dictation control that preserves another app's focus.

All methods belong on Tk's UI thread. The callback receives (HWND, focus HWND)
and should queue the normal dictation-toggle event. F9 is the keyboard route.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import time
import tkinter as tk
from typing import Callable

from . import windows

SIZE = 62
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_TRANSPARENT = 0x00000020
BUTTON_STYLES = WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
WM_MOUSEACTIVATE = 0x0021
WM_NCDESTROY = 0x0082
MA_NOACTIVATE = 3
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_NOOWNERZORDER = 0x0200
SW_SHOWNOACTIVATE = 4
BG = "#DBF89B"
INK = "#172021"
CORAL = "#FF947F"


class _RECT(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int32) for name in ("left", "top", "right", "bottom")]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("rcMonitor", _RECT),
                ("rcWork", _RECT), ("dwFlags", ctypes.c_uint32)]


_SUBCLASSPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
    wintypes.LPARAM, ctypes.c_size_t, ctypes.c_size_t,
)


class _Native:
    SUBCLASS_ID = 0x56464D49

    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("The floating microphone button requires Windows.")
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        self.common = ctypes.WinDLL("comctl32", use_last_error=True)
        self.user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user.GetAncestor.restype = wintypes.HWND
        self.user.GetForegroundWindow.argtypes = []
        self.user.GetForegroundWindow.restype = wintypes.HWND
        self.user.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        self.user.MonitorFromWindow.restype = wintypes.HANDLE
        self.user.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)]
        self.user.GetMonitorInfoW.restype = wintypes.BOOL
        self.user.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
        self.user.SystemParametersInfoW.restype = wintypes.BOOL
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.get_style, self.set_style = self.user.GetWindowLongPtrW, self.user.SetWindowLongPtrW
        else:
            self.get_style, self.set_style = self.user.GetWindowLongW, self.user.SetWindowLongW
        self.get_style.argtypes = [wintypes.HWND, ctypes.c_int]
        self.get_style.restype = ctypes.c_ssize_t
        self.set_style.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        self.set_style.restype = ctypes.c_ssize_t
        self.user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user.ShowWindow.restype = wintypes.BOOL
        self.user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        self.user.SetWindowPos.restype = wintypes.BOOL
        self.user.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.BOOL]
        self.user.SetWindowRgn.restype = ctypes.c_int
        self.gdi.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
        self.gdi.CreateRoundRectRgn.restype = wintypes.HANDLE
        self.gdi.DeleteObject.argtypes = [wintypes.HANDLE]
        self.gdi.DeleteObject.restype = wintypes.BOOL
        self.common.SetWindowSubclass.argtypes = [wintypes.HWND, _SUBCLASSPROC, ctypes.c_size_t, ctypes.c_size_t]
        self.common.SetWindowSubclass.restype = wintypes.BOOL
        self.common.RemoveWindowSubclass.argtypes = [wintypes.HWND, _SUBCLASSPROC, ctypes.c_size_t]
        self.common.RemoveWindowSubclass.restype = wintypes.BOOL
        self.common.DefSubclassProc.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self.common.DefSubclassProc.restype = ctypes.c_ssize_t
        self._subclassed: set[int] = set()
        # Win32 does not retain Python callbacks; keep it alive until all HWNDs
        # have removed the subclass or have completed WM_NCDESTROY.
        self._callback = _SUBCLASSPROC(self._dispatch)

    def _dispatch(self, hwnd, message, wparam, lparam, subclass_id, reference):
        if message == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE  # Accept the click, but do not activate.
        if message == WM_NCDESTROY:
            self.common.RemoveWindowSubclass(hwnd, self._callback, self.SUBCLASS_ID)
            self._subclassed.discard(int(hwnd))
        return self.common.DefSubclassProc(hwnd, message, wparam, lparam)

    def protect(self, hwnd: int) -> None:
        if hwnd in self._subclassed:
            return
        if not self.common.SetWindowSubclass(hwnd, self._callback, self.SUBCLASS_ID, 0):
            raise RuntimeError("Windows could not protect the microphone button from taking keyboard focus.")
        self._subclassed.add(hwnd)

    def release(self) -> None:
        for hwnd in tuple(self._subclassed):
            self.common.RemoveWindowSubclass(hwnd, self._callback, self.SUBCLASS_ID)
            self._subclassed.discard(hwnd)

    def wrapper(self, child: int) -> int:
        return int(self.user.GetAncestor(child, 2) or child)

    def prepare(self, hwnd: int) -> None:
        style = (self.get_style(hwnd, GWL_EXSTYLE) | BUTTON_STYLES) & ~(WS_EX_APPWINDOW | WS_EX_TRANSPARENT)
        ctypes.set_last_error(0)
        old = self.set_style(hwnd, GWL_EXSTYLE, style)
        if not old and ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())
        region = self.gdi.CreateRoundRectRgn(0, 0, SIZE + 1, SIZE + 1, 32, 32)
        if region and not self.user.SetWindowRgn(hwnd, region, False):
            self.gdi.DeleteObject(region)

    def position(self) -> tuple[int, int]:
        monitor = self.user.MonitorFromWindow(self.user.GetForegroundWindow(), 2)
        info = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
        if self.user.GetMonitorInfoW(monitor, ctypes.byref(info)):
            work = info.rcWork
        else:
            work = _RECT()
            if not self.user.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0):
                raise ctypes.WinError(ctypes.get_last_error())
        return max(work.left, work.right - SIZE - 22), max(work.top, work.bottom - SIZE - 22)

    def show(self, hwnd: int, child: int, x: int, y: int) -> None:
        flags = SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_NOOWNERZORDER
        if not self.user.SetWindowPos(hwnd, -1, x, y, SIZE, SIZE, flags):
            raise ctypes.WinError(ctypes.get_last_error())
        self.user.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        self.user.ShowWindow(child, SW_SHOWNOACTIVATE)

    def hide(self, hwnd: int) -> None:
        self.user.ShowWindow(hwnd, 0)


class FloatingMic:
    def __init__(self, root, on_toggle: Callable[[tuple[int, int]], None]):
        self._native = _Native()
        self._on_toggle = on_toggle
        self._destroyed = False
        self._pressed = False
        self._last_click = float("-inf")
        self.visible = False
        self.state = "idle"
        self.label = "F9"
        self.window = tk.Toplevel(root, takefocus=False)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.configure(bg=BG)
        self.window.geometry(f"{SIZE}x{SIZE}+0+0")
        self.window.resizable(False, False)
        self.window.focusmodel("passive")
        self.window.title("VoiceFlow microphone — F9")
        self.canvas = tk.Canvas(self.window, width=SIZE, height=SIZE, bg=BG, takefocus=False,
                                borderwidth=0, highlightthickness=0, cursor="hand2")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self._draw()
        try:
            self.window.update_idletasks()
            self._child = self.window.winfo_id()
            self._hwnd = self._native.wrapper(self._child)
            self._native.prepare(self._hwnd)
            for hwnd in dict.fromkeys((self._hwnd, self._child, self.canvas.winfo_id())):
                self._native.protect(hwnd)
        except Exception:
            self._native.release()
            self.window.destroy()
            raise

    def _press(self, _event=None):
        self._pressed = not self._destroyed
        return "break"

    def _release(self, event):
        pressed, self._pressed = self._pressed, False
        if not pressed or self._destroyed or not self.visible:
            return "break"
        if not (0 <= event.x < SIZE and 0 <= event.y < SIZE):
            return "break"
        if self.state not in ("idle", "listening"):
            return "break"
        now = time.monotonic()
        if now - self._last_click < 0.35:
            return "break"
        self._last_click = now
        # The native WM_MOUSEACTIVATE guard has kept this exact field focused.
        target = (windows.foreground_window(), windows.current_focus())
        self._on_toggle(target)
        return "break"

    def _draw(self):
        listening = self.state == "listening"
        busy = self.state not in ("idle", "listening")
        color = CORAL if listening else BG
        self.window.configure(bg=color)
        self.canvas.configure(bg=color, cursor="watch" if busy else "hand2")
        self.canvas.delete("all")
        if listening:
            self.canvas.create_rectangle(23, 16, 39, 32, fill=INK, outline=INK)
        elif busy:
            for x in (21, 31, 41):
                self.canvas.create_oval(x - 2, 23, x + 2, 27, fill=INK, outline=INK)
        else:
            # Native vector mic stays sharp without a platform emoji font.
            self.canvas.create_line(31, 15, 31, 27, fill=INK, width=10, capstyle="round")
            self.canvas.create_line(20, 25, 20, 30, 23, 36, 31, 39, 39, 36, 42, 30, 42, 25,
                                    fill=INK, width=3, smooth=True, capstyle="round")
            self.canvas.create_line(31, 39, 31, 43, fill=INK, width=3, capstyle="round")
            self.canvas.create_line(25, 43, 37, 43, fill=INK, width=3, capstyle="round")
        text = "STOP" if listening else "AI" if self.state == "cleaning" else "…" if busy else self.label
        if len(text) > 7:
            text = "MIC"  # Full configured shortcut remains in the window title.
        self.canvas.create_text(31, 53, text=text, fill=INK, font=("Segoe UI", 8, "bold"))

    def show(self):
        if self._destroyed:
            return
        self.window.update_idletasks()
        self._native.prepare(self._hwnd)
        x, y = self._native.position()
        self._native.show(self._hwnd, self._child, x, y)
        self.visible = True

    def hide(self):
        if self._destroyed:
            return
        self._pressed = False
        self._native.hide(self._hwnd)
        self.visible = False

    def update(self, state: str, label: str = "F9"):
        if self._destroyed:
            return
        self.state, self.label = str(state), str(label)
        self.window.title(f"VoiceFlow microphone — {self.label}")
        self._draw()
        if self.visible:
            self.show()

    def destroy(self):
        if self._destroyed:
            return
        self.hide()
        self._destroyed = True
        try:
            self._native.release()
        finally:
            self.window.destroy()
