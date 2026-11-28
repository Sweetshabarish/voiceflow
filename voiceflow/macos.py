"""macOS back end: the same small API as windows.py, built on Quartz, AppKit and pynput.

Needs two macOS permissions, which the system asks for on first use:
Accessibility (to type into other apps) and Input Monitoring (to notice the Ctrl
hold, F9, and clicks or typing that should stop live dictation). The microphone
permission is requested by macOS when recording starts.

A "window" here is the process id of the frontmost app; a "focus" is a hash of
the focused accessibility element, so typing stops if the user moves elsewhere.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Iterable

from .windows import _literal_text, TOGGLE_KEYS

MAGIC = 0x564F4943            # "VOIC": marks our own synthetic key events
_CHUNK = 16                   # UTF-16 units per synthetic key event
_last_own_event = [0.0]


# ------------------------------------------------------------------ apps & focus
def _workspace():
    from AppKit import NSWorkspace
    return NSWorkspace.sharedWorkspace()


def foreground_window() -> int:
    try:
        app = _workspace().frontmostApplication()
        return int(app.processIdentifier()) if app is not None else 0
    except Exception:
        return 0


def is_window(handle: int) -> bool:
    try:
        from AppKit import NSRunningApplication
        return NSRunningApplication.runningApplicationWithProcessIdentifier_(int(handle)) is not None
    except Exception:
        return False


def window_title(handle: int) -> str:
    try:
        from AppKit import NSRunningApplication
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(handle))
        return str(app.localizedName()) if app is not None else ""
    except Exception:
        return ""


def is_foreground(handle: int) -> bool:
    return bool(handle) and foreground_window() == handle


def current_focus() -> int:
    """Identity of the focused text element (falls back to the app's pid)."""
    pid = foreground_window()
    try:
        import ApplicationServices as AS
        system = AS.AXUIElementCreateSystemWide()
        error, element = AS.AXUIElementCopyAttributeValue(system, AS.kAXFocusedUIElementAttribute, None)
        if error == 0 and element is not None:
            from CoreFoundation import CFHash
            return int(CFHash(element)) & 0x7FFFFFFF or pid
    except Exception:
        pass
    return pid


def process_id(handle: int) -> int:
    return int(handle or 0)


def set_app_id() -> None:
    """Dock-only app: no tray on macOS; reopening from the Dock shows the window."""


def accessibility_trusted(prompt: bool = True) -> bool:
    try:
        import ApplicationServices as AS
        from Foundation import NSDictionary
        options = NSDictionary.dictionaryWithObject_forKey_(bool(prompt), AS.kAXTrustedCheckOptionPrompt)
        return bool(AS.AXIsProcessTrustedWithOptions(options))
    except Exception:
        return False


# ------------------------------------------------------------------ keyboard state
def _flags() -> int:
    import Quartz
    return int(Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateHIDSystemState))


def ctrl_down() -> bool:
    try:
        import Quartz
        return bool(_flags() & Quartz.kCGEventFlagMaskControl)
    except Exception:
        return False


def modifiers_down() -> bool:
    try:
        import Quartz
        mask = (Quartz.kCGEventFlagMaskControl | Quartz.kCGEventFlagMaskShift |
                Quartz.kCGEventFlagMaskAlternate | Quartz.kCGEventFlagMaskCommand)
        return bool(_flags() & mask)
    except Exception:
        return False


# ------------------------------------------------------------------ synthetic typing
def _post(event) -> None:
    import Quartz
    Quartz.CGEventSetIntegerValueField(event, Quartz.kCGEventSourceUserData, MAGIC)
    Quartz.CGEventSetFlags(event, 0)          # never combine with a held Ctrl/Cmd
    _last_own_event[0] = time.monotonic()
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


def _unicode(text: str) -> None:
    import Quartz
    units = text.encode("utf-16-le")
    for offset in range(0, len(units), _CHUNK * 2):
        piece = units[offset:offset + _CHUNK * 2].decode("utf-16-le", errors="ignore")
        if not piece:
            continue
        for down in (True, False):
            event = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
            Quartz.CGEventKeyboardSetUnicodeString(event, len(piece.encode("utf-16-le")) // 2, piece)
            _post(event)
        time.sleep(0.004)


def _key(code: int) -> None:
    import Quartz
    for down in (True, False):
        _post(Quartz.CGEventCreateKeyboardEvent(None, code, down))
    time.sleep(0.004)


def backspace(count: int) -> None:
    for _ in range(count):
        _key(51)                               # kVK_Delete


def new_line() -> None:
    """Shift+Return: a line break that does not send the message in chat apps."""
    import Quartz
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(None, 36, down)    # kVK_Return
        Quartz.CGEventSetIntegerValueField(event, Quartz.kCGEventSourceUserData, MAGIC)
        Quartz.CGEventSetFlags(event, Quartz.kCGEventFlagMaskShift)
        _last_own_event[0] = time.monotonic()
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
    time.sleep(0.004)


def send_text(text: str) -> None:
    """Type literal text; line feeds become Shift+Return."""
    for index, part in enumerate(text.split("\n")):
        if index:
            new_line()
        if part:
            _unicode(part)


def type_text(text: str, target_hwnd: int, target_focus: int | None = None) -> None:
    text = _literal_text(text)
    if not text:
        return
    if not accessibility_trusted(prompt=True):
        raise RuntimeError("Allow VoiceFlow in System Settings > Privacy & Security > Accessibility, then try again. "
                           "Your transcript is kept in VoiceFlow.")

    def target_matches():
        return is_foreground(target_hwnd) and (target_focus is None or current_focus() == target_focus)

    if not target_matches():
        raise RuntimeError("The active app or field changed. Your transcript is available in VoiceFlow; focus the "
                           "intended field and use Insert last transcript.")
    deadline = time.monotonic() + 1.5
    while modifiers_down():
        if time.monotonic() >= deadline:
            raise RuntimeError("Release the shortcut keys. Your transcript is available in VoiceFlow.")
        time.sleep(0.02)
    for start in range(0, len(text), 32):
        if not target_matches():
            raise RuntimeError("The active app or field changed during typing. Some text may have been inserted.")
        send_text(text[start:start + 32])


# ------------------------------------------------------------------ global keys (pynput)
def _key_name(key) -> str:
    try:
        from pynput.keyboard import Key
        names = {Key.ctrl: "ctrl", Key.ctrl_l: "ctrl", Key.ctrl_r: "ctrl", Key.alt: "alt", Key.alt_l: "alt",
                 Key.alt_r: "alt", Key.shift: "shift", Key.shift_l: "shift", Key.shift_r: "shift", Key.cmd: "cmd",
                 Key.cmd_l: "cmd", Key.cmd_r: "cmd", Key.f8: "f8", Key.f9: "f9", Key.space: "space",
                 Key.esc: "esc", Key.caps_lock: "caps"}
        if key in names:
            return names[key]
        char = getattr(key, "char", None)
        if char:
            return char.lower()
    except Exception:
        pass
    return str(key)


MODIFIER_NAMES = frozenset(("ctrl", "alt", "shift", "cmd", "caps"))


def _own_event() -> bool:
    return time.monotonic() - _last_own_event[0] < 0.12


class Hotkeys:
    """Toggle (F9, F8, Ctrl+Alt+Space or Ctrl+Alt+F9), cancel (Ctrl+Alt+Esc), insert last (Ctrl+Alt+V)."""
    OPTIONS = TOGGLE_KEYS

    def __init__(self, on_toggle: Callable[[], None], on_cancel: Callable[[], None],
                 on_insert_last: Callable[[], None] | None = None, toggle_key: str = "F9"):
        if toggle_key not in TOGGLE_KEYS:
            raise ValueError("Choose a supported dictation shortcut: " + ", ".join(TOGGLE_KEYS))
        self.on_toggle, self.on_cancel, self.on_insert_last = on_toggle, on_cancel, on_insert_last
        self.toggle_key = toggle_key
        self.toggle_label = toggle_key
        self.cancel_label = "Ctrl+Alt+Escape"
        self.insert_label = "Ctrl+Alt+V" if on_insert_last else ""
        self.error: str | None = None
        self.warning: str | None = None
        self._down: set[str] = set()
        self._listener = None

    def _matches(self, name: str) -> str | None:
        held = self._down
        combo = {"F9": ({"f9"}, "f9"), "F8": ({"f8"}, "f8"), "Ctrl+Alt+Space": ({"ctrl", "alt"}, "space"),
                 "Ctrl+Alt+F9": ({"ctrl", "alt"}, "f9")}[self.toggle_key]
        mods = held & MODIFIER_NAMES
        if name == combo[1] and mods == (combo[0] - {combo[1]}):
            return "toggle"
        if mods == {"ctrl", "alt"} and name == "esc":
            return "cancel"
        if mods == {"ctrl", "alt"} and name == "v" and self.on_insert_last:
            return "insert"
        return None

    def _press(self, key) -> None:
        if _own_event():
            return
        name = _key_name(key)
        action = None if name in self._down else self._matches(name)
        self._down.add(name)
        try:
            if action == "toggle":
                self.on_toggle()
            elif action == "cancel":
                self.on_cancel()
            elif action == "insert" and self.on_insert_last:
                self.on_insert_last()
        except Exception as exc:
            self.error = str(exc)

    def _release(self, key) -> None:
        self._down.discard(_key_name(key))

    def start(self) -> None:
        from pynput import keyboard
        self._listener = keyboard.Listener(on_press=self._press, on_release=self._release)
        self._listener.start()
        self._listener.wait()
        if not getattr(self._listener, "IS_TRUSTED", True):
            self.warning = ("Allow VoiceFlow in System Settings > Privacy & Security > Input Monitoring "
                            "so its shortcuts work in other apps.")

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None


class CtrlHold:
    """Fire once when Ctrl alone stays down for THRESHOLD_SECONDS (shared with Windows)."""

    def __init__(self, on_activate: Callable[[], None]):
        self.on_activate = on_activate
        self.error: str | None = None
        self._down: set[str] = set()
        self._started: float | None = None
        self._spoiled = False
        self._fired = False
        self._listener = None
        self._timer = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def _press(self, key) -> None:
        if _own_event():
            return
        name = _key_name(key)
        with self._lock:
            if name == "ctrl":
                if "ctrl" not in self._down:
                    self._started = time.monotonic()
                    self._spoiled = bool(self._down - {"ctrl"})
                    self._fired = False
            elif "ctrl" in self._down:
                self._spoiled = True
            self._down.add(name)

    def _release(self, key) -> None:
        name = _key_name(key)
        with self._lock:
            self._down.discard(name)
            if name == "ctrl":
                self._started, self._spoiled, self._fired = None, False, False

    def _watch(self) -> None:
        from . import ctrl_hold
        while not self._stop.wait(0.05):
            fire = False
            with self._lock:
                if (self._started is not None and not self._spoiled and not self._fired
                        and time.monotonic() - self._started >= ctrl_hold.THRESHOLD_SECONDS):
                    self._fired = fire = True
            if fire:
                try:
                    self.on_activate()
                except Exception as exc:
                    self.error = str(exc)

    def start(self) -> None:
        from pynput import keyboard
        self._stop.clear()
        self._listener = keyboard.Listener(on_press=self._press, on_release=self._release)
        self._listener.start()
        self._listener.wait()
        self._timer = threading.Thread(target=self._watch, daemon=True, name="voiceflow-ctrl-hold")
        self._timer.start()

    def stop(self) -> None:
        self._stop.set()
        if self._listener is not None:
            self._listener.stop()
            self._listener = None


class LiveOutput:
    """Type cumulative live text into the original field; any real key or click stops it.

    Same contract as live_output.LiveOutput on Windows: update() returns False only
    while a modifier is held; finalize() applies the closing correction.
    """

    def __init__(self, target_hwnd: int, target_focus: int, *,
                 on_interrupt: Callable[[str], None] | None = None, allowed_keys: Iterable = ()):
        self.target_hwnd = int(target_hwnd)
        self.target_focus = int(target_focus)
        self.on_interrupt = on_interrupt
        self.allowed = {"f9", "f8"} & {str(k).lower() for k in allowed_keys} | {"f9"}
        self.reason: str | None = None
        self._text = ""
        self._active = False
        self._lock = threading.Lock()
        self._keys = None
        self._mouse = None

    @property
    def text(self) -> str:
        return self._text

    @property
    def active(self) -> bool:
        return self._active

    def _interrupt(self, reason: str) -> None:
        if not self._active:
            return
        self._active = False
        self.reason = reason
        if self.on_interrupt:
            try:
                self.on_interrupt(reason)
            except Exception:
                pass

    def _press(self, key) -> None:
        if _own_event():
            return
        name = _key_name(key)
        if name in MODIFIER_NAMES or name in self.allowed:
            return
        self._interrupt("Live typing paused because you used the keyboard. Already typed text was kept.")

    def _click(self, x, y, button, pressed) -> None:
        if pressed:
            self._interrupt("Live typing paused because you clicked. Already typed text was kept.")

    def _scroll(self, x, y, dx, dy) -> None:
        self._interrupt("Live typing paused because you scrolled. Already typed text was kept.")

    def start(self) -> None:
        if not accessibility_trusted(prompt=True):
            raise RuntimeError("Allow VoiceFlow in System Settings > Privacy & Security > Accessibility to type live.")
        if not (is_foreground(self.target_hwnd) and current_focus() == self.target_focus):
            raise RuntimeError("Focus the intended text field before starting live dictation.")
        from pynput import keyboard, mouse
        self._active = True
        self._keys = keyboard.Listener(on_press=self._press)
        self._mouse = mouse.Listener(on_click=self._click, on_scroll=self._scroll)
        self._keys.start()
        self._mouse.start()
        self._keys.wait()
        self._mouse.wait()

    def _ensure(self) -> None:
        if not self._active:
            raise RuntimeError(self.reason or "Live typing is no longer active. Already typed text was kept.")
        if not (is_foreground(self.target_hwnd) and current_focus() == self.target_focus):
            self._interrupt("The active app or field changed. Already typed text was kept.")
            raise RuntimeError(self.reason)

    def update(self, cumulative_text: str, final: bool = False, limit: int | None = None) -> bool:
        from .live_output import _normalize, _patch, FINAL_REVISION, MAX_REVISION
        with self._lock:
            self._ensure()
            desired = _literal_text(cumulative_text) if final else _normalize(cumulative_text)
            if desired == self._text:
                return True
            remove, replacement = _patch(self._text, desired, limit or (FINAL_REVISION if final else MAX_REVISION))
            if modifiers_down():
                return False
            if remove:
                backspace(remove)
                self._text = self._text[:-remove]
            for offset in range(0, len(replacement), 16):
                self._ensure()
                chunk = replacement[offset:offset + 16]
                send_text(chunk)
                self._text += chunk
            return True

    def finalize(self, final_text: str) -> bool:
        return self.update(final_text, final=True)

    def close(self) -> None:
        self._active = False
        for listener in (self._keys, self._mouse):
            if listener is not None:
                try:
                    listener.stop()
                except Exception:
                    pass
        self._keys = self._mouse = None
