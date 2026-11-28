"""A click-through status pill that never activates the dictation app.

While listening it is a small pill with a live, scrolling waveform at the
bottom centre of the screen; messages with detail use a wider pill.

All methods must be called on Tk's UI thread. The Toplevel remains withdrawn
from Tk's window manager; native no-activate APIs alone control its visibility.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import os
import textwrap
import tkinter as tk


GWL_EXSTYLE = -20
GA_ROOT = 2
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
INDICATOR_STYLES = WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_LAYERED
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_NOOWNERZORDER = 0x0200
HWND_TOPMOST = -1
LWA_ALPHA = 2

BG = "#191E21"
ACCENT = "#DBF89B"
CORAL = "#FF947F"
TEXT = "#F1F3EF"
MUTED = "#A1AFB4"
WIDTH, HEIGHT = 430, 64
COMPACT_WIDTH, COMPACT_HEIGHT = 236, 46
BAR_COUNT = 14


class _RECT(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int32) for name in ("left", "top", "right", "bottom")]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("rcMonitor", _RECT),
                ("rcWork", _RECT), ("dwFlags", ctypes.c_uint32)]


class _Native:
    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("The background dictation indicator requires Windows.")
        self.size = (WIDTH, HEIGHT)
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi = ctypes.WinDLL("gdi32", use_last_error=True)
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
            self.get_style = self.user.GetWindowLongPtrW
            self.set_style = self.user.SetWindowLongPtrW
        else:
            self.get_style = self.user.GetWindowLongW
            self.set_style = self.user.SetWindowLongW
        self.get_style.argtypes = [wintypes.HWND, ctypes.c_int]
        self.get_style.restype = ctypes.c_ssize_t
        self.set_style.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        self.set_style.restype = ctypes.c_ssize_t
        self.user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user.ShowWindow.restype = wintypes.BOOL
        self.user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        self.user.SetWindowPos.restype = wintypes.BOOL
        self.user.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD]
        self.user.SetLayeredWindowAttributes.restype = wintypes.BOOL
        self.user.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.BOOL]
        self.user.SetWindowRgn.restype = ctypes.c_int
        self.gdi.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
        self.gdi.CreateRoundRectRgn.restype = wintypes.HANDLE
        self.gdi.DeleteObject.argtypes = [wintypes.HANDLE]
        self.gdi.DeleteObject.restype = wintypes.BOOL

    def resize(self, width: int, height: int) -> None:
        self.size = (int(width), int(height))

    def wrapper(self, child: int) -> int:
        return int(self.user.GetAncestor(child, GA_ROOT) or child)

    def prepare(self, hwnd: int) -> None:
        current = self.get_style(hwnd, GWL_EXSTYLE)
        style = (current | INDICATOR_STYLES) & ~WS_EX_APPWINDOW
        ctypes.set_last_error(0)
        previous = self.set_style(hwnd, GWL_EXSTYLE, style)
        if not previous and ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())
        # Layered + transparent makes mouse clicks pass through to other apps.
        if not self.user.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA):
            raise ctypes.WinError(ctypes.get_last_error())
        width, height = self.size
        region = self.gdi.CreateRoundRectRgn(0, 0, width + 1, height + 1, height, height)
        if region and not self.user.SetWindowRgn(hwnd, region, False):
            self.gdi.DeleteObject(region)
        # Windows owns the region after SetWindowRgn succeeds.

    def position(self) -> tuple[int, int]:
        monitor = self.user.MonitorFromWindow(self.user.GetForegroundWindow(), 2)
        info = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
        if self.user.GetMonitorInfoW(monitor, ctypes.byref(info)):
            work = info.rcWork
        else:
            work = _RECT()
            if not self.user.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0):
                raise ctypes.WinError(ctypes.get_last_error())
        width, height = self.size
        return work.left + max(0, (work.right - work.left - width) // 2), max(work.top, work.bottom - height - 22)

    def show(self, hwnd: int, child: int, x: int, y: int) -> None:
        flags = SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_NOOWNERZORDER
        width, height = self.size
        if not self.user.SetWindowPos(hwnd, HWND_TOPMOST, x, y, width, height, flags):
            raise ctypes.WinError(ctypes.get_last_error())
        self.user.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        # Tk may leave its client HWND hidden while its wrapper is withdrawn.
        # Showing a child with SW_SHOWNOACTIVATE cannot activate its parent.
        self.user.ShowWindow(child, SW_SHOWNOACTIVATE)

    def hide(self, hwnd: int) -> None:
        self.user.ShowWindow(hwnd, SW_HIDE)


class _MacNative:
    """macOS: a Tk 'help' window with noActivates never takes focus from the user's app."""

    def __init__(self, window):
        self.window = window
        self.size = (WIDTH, HEIGHT)
        window.tk.call("::tk::unsupported::MacWindowStyle", "style", window._w, "help", "noActivates")
        window.attributes("-topmost", True)

    def resize(self, width: int, height: int) -> None:
        self.size = (int(width), int(height))

    def wrapper(self, child: int) -> int:
        return child

    def prepare(self, hwnd: int) -> None:
        pass

    def position(self) -> tuple[int, int]:
        width, height = self.size
        screen_w, screen_h = self.window.winfo_screenwidth(), self.window.winfo_screenheight()
        return max(0, (screen_w - width) // 2), max(0, screen_h - height - 90)   # above the Dock

    def show(self, hwnd: int, child: int, x: int, y: int) -> None:
        width, height = self.size
        self.window.geometry(f"{width}x{height}+{x}+{y}")
        self.window.deiconify()
        self.window.lift()

    def hide(self, hwnd: int) -> None:
        self.window.withdraw()


class Indicator:
    def __init__(self, root):
        self._native = _Native() if os.name == "nt" else None
        self._destroyed = False
        self.visible = False
        self.error = False
        self.window = tk.Toplevel(root, takefocus=False)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.configure(bg=BG)
        self.window.geometry(f"{WIDTH}x{HEIGHT}+0+0")
        self.window.resizable(False, False)
        self.window.focusmodel("passive")
        self.window.title("VoiceFlow status")
        self.canvas = tk.Canvas(self.window, width=WIDTH, height=HEIGHT, bg=BG,
                                borderwidth=0, highlightthickness=0, takefocus=False)
        self.canvas.pack(fill="both", expand=True)
        self.title_item = self.canvas.create_text(24, 22, anchor="w", text="Listening…",
                                                  fill=TEXT, font=("Segoe UI", 11, "bold"))
        self.detail_item = self.canvas.create_text(24, 43, anchor="w", text="", width=300,
                                                   fill=MUTED, font=("Segoe UI", 9))
        self.bars = [self.canvas.create_line(0, 0, 0, 1, fill=ACCENT, width=3, capstyle="round")
                     for _index in range(BAR_COUNT)]
        self._history = [0.0] * BAR_COUNT
        self._size = (WIDTH, HEIGHT)
        self._bar_left, self._bar_gap = 340, 5
        if self._native is None:
            self._native = _MacNative(self.window)
        self.window.update_idletasks()
        self._child = self.window.winfo_id()
        self._hwnd = self._native.wrapper(self._child)
        self._native.prepare(self._hwnd)

    def _layout(self, compact: bool) -> None:
        width, height = (COMPACT_WIDTH, COMPACT_HEIGHT) if compact else (WIDTH, HEIGHT)
        self._size = (width, height)
        self._native.resize(width, height)
        self.window.geometry(f"{width}x{height}+0+0")
        self.canvas.configure(width=width, height=height)
        if compact:
            # Waveform first, like a recording pill; the short status sits beside it.
            self._bar_left, self._bar_gap = 24, 6
            self.canvas.coords(self.title_item, 24 + BAR_COUNT * 6 + 12, height // 2)
            self.canvas.itemconfigure(self.title_item, font=("Segoe UI", 10, "bold"))
            self.canvas.coords(self.detail_item, -1000, -1000)
        else:
            self._bar_left, self._bar_gap = width - 30 - BAR_COUNT * 5, 5
            self.canvas.coords(self.title_item, 26, 22)
            self.canvas.itemconfigure(self.title_item, font=("Segoe UI", 11, "bold"))
            self.canvas.coords(self.detail_item, 26, 43)

    def show(self, text, detail="", error=False):
        if self._destroyed:
            return
        self.error = bool(error)
        title = textwrap.shorten(str(text), width=44, placeholder="…")
        description = textwrap.shorten(str(detail), width=85, placeholder="…")
        compact = not error and (not description or title.startswith("Listening"))
        if compact:
            title = textwrap.shorten(title, width=16, placeholder="…")
        self._layout(compact)
        self.canvas.itemconfigure(self.title_item, text=title, fill=CORAL if error else TEXT)
        self.canvas.itemconfigure(self.detail_item, text=description)
        if not self.visible:
            self._history = [0.0] * BAR_COUNT
        self.level(0)
        self.window.update_idletasks()
        self._native.prepare(self._hwnd)
        x, y = self._native.position()
        self._native.show(self._hwnd, self._child, x, y)
        self.visible = True

    def hide(self):
        if self._destroyed:
            return
        self._native.hide(self._hwnd)
        self.visible = False

    def level(self, value: float):
        """Push one microphone level; the bars scroll like a waveform."""
        if self._destroyed:
            return
        try:
            amount = float(value)
            amount = min(1.0, max(0.0, amount)) if math.isfinite(amount) else 0.0
        except (ValueError, TypeError):
            amount = 0.0
        self._history = self._history[1:] + [amount]
        middle = self._size[1] / 2
        reach = self._size[1] - 20
        for index, item in enumerate(self.bars):
            height = 4 + self._history[index] * reach
            x = self._bar_left + index * self._bar_gap
            self.canvas.coords(item, x, middle - height / 2, x, middle + height / 2)
            self.canvas.itemconfigure(item, fill=CORAL if self.error else ACCENT)

    def destroy(self):
        if self._destroyed:
            return
        self.hide()
        self._destroyed = True
        self.window.destroy()
