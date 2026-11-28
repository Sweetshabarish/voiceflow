"""Windows notification-area adapter with no Tk or microphone operations.

Callbacks must enqueue work for the application's UI thread. Notifications and
status labels are for application status only; do not pass transcript contents.
"""
from __future__ import annotations

import importlib
import threading
from typing import Callable

from .brand import icon_image


START_TIMEOUT = 4.0
STOP_TIMEOUT = 1.0


def _load_library():
    return importlib.import_module("pystray")


def _create_icon_image():
    return icon_image(64)


class Tray:
    def __init__(self, on_settings: Callable[[], None], on_history: Callable[[], None],
                 on_exit: Callable[[], None], on_cancel: Callable[[], None], on_wake_toggle: Callable[[], None] | None = None):
        self._callbacks = {"settings": on_settings, "history": on_history,
                           "exit": on_exit, "cancel": on_cancel, "wake": on_wake_toggle}
        self._wake_enabled = False
        # Optional quick language switch: set languages ({label: code}), language and on_language.
        self.languages: dict[str, str] = {}
        self.language = "auto"
        self.on_language: Callable[[str], None] | None = None
        self._status = "Ready"
        self._toggle_label = "Ctrl+Alt+Space"
        self._cancel_label = "Ctrl+Alt+Escape"
        self._insert_label = ""
        self._library = None
        self._icon = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop_requested = threading.Event()
        self._error: Exception | None = None
        self._lock = threading.RLock()

    def _callback(self, name: str):
        def invoke(_icon, _item):
            if not self._stop_requested.is_set():
                self._callbacks[name]()
        return invoke

    def _menu(self):
        library = self._library
        item = library.MenuItem
        entries = [
            item("Open settings", self._callback("settings"), default=True),
            item("History", self._callback("history")),
            library.Menu.SEPARATOR,
            item(f"Status: {self._status}", None, enabled=False),
            item(f"Dictate: {self._toggle_label}", None, enabled=False),
        ]
        if self._insert_label:
            entries.append(item(f"Insert last: {self._insert_label}", None, enabled=False))
        if self.on_language and self.languages:
            def choose(code):
                def invoke(_icon, _item):
                    if not self._stop_requested.is_set() and self.on_language:
                        self.on_language(code)
                return invoke
            entries.append(item("Spoken language", library.Menu(*(
                item(label, choose(code), checked=lambda _item, code=code: self.language == code, radio=True)
                for label, code in self.languages.items()))))
        if self._callbacks["wake"]:
            entries.append(item("Pause Hey VoiceFlow listening" if self._wake_enabled else "Enable Hey VoiceFlow listening", self._callback("wake")))
        entries.extend([
            item(f"Cancel dictation ({self._cancel_label})", self._callback("cancel")),
            library.Menu.SEPARATOR,
            item("Quit VoiceFlow", self._callback("exit")),
        ])
        return library.Menu(*entries)

    @property
    def available(self) -> bool:
        with self._lock:
            return bool(self._ready.is_set() and self._error is None and self._thread
                        and self._thread.is_alive() and not self._stop_requested.is_set())

    def start(self) -> None:
        """Return only after Windows accepted a visible tray icon, or raise."""
        with self._lock:
            if self.available:
                return
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("VoiceFlow's tray is still starting or stopping. Keep the window open and try again.")
            self._ready.clear()
            self._stop_requested.clear()
            self._error = None
            try:
                self._library = _load_library()
                self._icon = self._library.Icon(
                    "VoiceFlow", _create_icon_image(), f"VoiceFlow — {self._status}", menu=self._menu(),
                )
            except Exception as exc:
                self._error = exc
                raise RuntimeError("The Windows tray could not start. Run launch.cmd to finish setup and try again.") from exc
            icon = self._icon

            def setup(ready_icon):
                try:
                    if self._stop_requested.is_set():
                        ready_icon.stop()
                        return
                    ready_icon.visible = True
                except Exception as exc:
                    self._error = exc
                finally:
                    self._ready.set()

            def run():
                try:
                    # pystray explicitly supports a worker-thread loop on Windows.
                    icon.run(setup=setup)
                    if not self._stop_requested.is_set():
                        self._error = RuntimeError("The Windows tray stopped unexpectedly.")
                except Exception as exc:
                    self._error = exc
                finally:
                    self._ready.set()

            self._thread = threading.Thread(target=run, name="VoiceFlow tray", daemon=True)
            self._thread.start()

        if not self._ready.wait(START_TIMEOUT):
            self.stop()
            raise RuntimeError("The Windows tray did not become ready. Keep the VoiceFlow window open and try again.")
        if not self.available:
            error = self._error
            self.stop()
            raise RuntimeError("The Windows tray could not start. Keep the VoiceFlow window open and try again.") from error

    def stop(self) -> None:
        """Remove the icon; bounded and safe to call repeatedly."""
        self._stop_requested.set()
        with self._lock:
            icon, thread = self._icon, self._thread
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                # Shutdown must still complete when Windows Explorer has exited.
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(STOP_TIMEOUT)

    def update(self, status: str, toggle_label: str, cancel_label: str, insert_label: str = "", wake_enabled: bool = False) -> None:
        """Refresh status and shortcut labels without changing focus."""
        with self._lock:
            self._status = str(status).replace("\n", " ")[:160]
            self._toggle_label = str(toggle_label)[:80]
            self._cancel_label = str(cancel_label)[:80]
            self._insert_label = str(insert_label)[:80]
            self._wake_enabled = bool(wake_enabled)
            icon = self._icon
            if icon is None or not self.available:
                return
            try:
                icon.title = f"VoiceFlow — {self._status}"[:127]
                icon.menu = self._menu()
                icon.update_menu()
            except Exception as exc:
                self._error = exc
                raise RuntimeError("The Windows tray could not be updated. Open VoiceFlow to check its status.") from exc

    def notify(self, message: str, title: str = "VoiceFlow") -> bool:
        """Send a short status notification. Never pass dictated text here."""
        with self._lock:
            if not self.available or not self._icon.HAS_NOTIFICATION:
                return False
            try:
                self._icon.notify(str(message)[:240], str(title)[:63])
                return True
            except Exception:
                # A suppressed notification must not interrupt dictation.
                return False
