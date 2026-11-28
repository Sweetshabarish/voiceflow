"""Tk desktop interface. All UI updates and text insertion stay on the UI thread."""
from __future__ import annotations

import math
import os
import queue
import re
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from .audio import AudioRecorder, list_microphones
from .storage import Store
from .transcribe import Transcriber
from .tray import Tray
from .indicator import Indicator
from .mic_button import FloatingMic
from .cleanup import Cleaner
from .wake import WakeListener, MODEL_NAME
from .live import LiveRecognizer
from .live_streaming import StreamingRecognizer, MODEL_NAME as STREAMING_MODEL_NAME
from .live_multilingual import MultilingualLiveRecognizer
from .live_output import LiveOutput, _patch as live_patch, _normalize as live_normalize, FINAL_REVISION
from .ctrl_hold import CtrlHold, set_threshold
import sys
MAC = sys.platform == "darwin"
from .flow import FlowEngine, LANGUAGE_NAMES as FLOW_LANGUAGES
from .polish import polish, polish_live
from . import autostart
from . import brand, windows
if MAC:  # same API, built on Quartz/AppKit/pynput; no tray or floating button on macOS
    from . import macos as windows
    from .macos import CtrlHold, LiveOutput

BG = "#101315"
PANEL = "#191E21"
LINE = "#30383D"
TEXT = "#F1F3EF"
MUTED = "#A1AFB4"
ACCENT = "#DBF89B"
CORAL = "#FF947F"
LANGUAGES = {"Automatic": "auto", "English": "en", "Hindi": "hi", "Tamil": "ta", "Telugu": "te", "Bengali": "bn", "Marathi": "mr", "Gujarati": "gu", "Kannada": "kn", "Malayalam": "ml", "Punjabi": "pa", "Spanish": "es", "French": "fr", "German": "de", "Arabic": "ar", "Japanese": "ja"}
DICTATION_MODES = {"Flow · fast + accurate · types when you finish": "flow", "Live streaming · multilingual · offline": "streaming", "Live phrases · Hindi + English": "multilingual", "Live typing · English · on this PC": "live", "Polished dictation · local or cloud": "polished"}
PAUSE_CHOICES = ("1.5", "2.0", "2.5", "3.0", "4.0", "5.0")
HOLD_CHOICES = ("0.6", "0.8", "1.0", "1.2", "1.5", "2.0")
CLEANUP_MODES = {"Off · keep original wording": "off", "Local AI · private": "local", "Cloud AI · OpenAI": "cloud"}


class App(tk.Tk):
    def __init__(self, data_dir: Path | None = None, background=True, instance=None):
        super().__init__()
        self.withdraw()
        self.tk.call("tk", "scaling", 96 / 72)
        self.title("VoiceFlow — speak your mind")
        self.geometry("1100x810")
        self.minsize(1000, 760)
        self.configure(bg=BG)
        self._window_icons = [
            tk.PhotoImage(master=self, file=str(brand.asset_path(f"voiceflow-{size}.png")))
            for size in (16, 32, 48, 64, 128, 256)
        ]
        if os.name == "nt":
            self.iconbitmap(default=str(brand.icon_path()))
            self.iconbitmap(str(brand.icon_path()))
        else:
            self.iconphoto(True, *self._window_icons)
        self.store = Store(data_dir)
        self.settings = self.store.load_settings()
        self.settings["auto_type"] = True
        self.instance = instance
        self.background = background
        self.tray = None
        self.indicator = None
        self.floating_mic = None
        self.ctrl_hold = None
        self.ctrl_hold_error = ""
        self._hud_timer = None
        self.transcriber = Transcriber(self.store.cache_dir)
        self.cleaner = Cleaner(self.store.cache_dir / "cleanup")
        self.flow = FlowEngine(self.store.cache_dir)
        self.flow_session = None
        self.flow_output = None
        self._flow_token = 0
        self._flow_pending = None
        self._flow_closing = None
        self.events = queue.Queue()
        self.wake = WakeListener(
            self.store.base_dir / "wake",
            lambda: self.events.put(("wake", (windows.foreground_window(), windows.current_focus()))),
            lambda error: self.events.put(("wake_error", str(error))),
        )
        self.live_recognizer = None
        self.live_output = None
        self._live_session = 0
        self._live_pending = None
        self._live_final = False
        self._live_ready = False
        self._live_shutdown_error = ""
        self._cancel_event = threading.Event()
        self._recording_started = 0.0
        self._last_voice_at = 0.0
        self._speech_seen = False
        self._levels = []
        self._hold_started = False
        self._auto_finish = False
        self.state = "idle"
        self.cancelled = False
        self.target = 0
        self.target_focus = 0
        self.closed = False
        self.level = 0.0
        self.last_audio = None
        self.last_text = ""
        self.last_raw_text = ""
        self.recording_settings = {}
        self.recorder = AudioRecorder(on_level=self._level, on_limit=lambda: self.events.put(("limit", None)))
        self.hotkeys = None
        self.hotkey_error = ""
        self.toggle_label = "F9"
        self.cancel_label = "Ctrl+Alt+Escape"
        self.insert_label = "Ctrl+Alt+V"
        self._style()
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda _e: self.cancel())
        self.after(70, self._poll)
        self.after(90, self._animate)
        self.after(200, self._start_background)
        self.after(500, self._check_instance)
        self.refresh_mics()
        self.show_page("dictate")
        self._ready_message()
        if not background:
            self.show_window("settings")

    def _style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TCombobox", fieldbackground=BG, background=LINE, foreground=TEXT, arrowcolor=TEXT, bordercolor=LINE, lightcolor=LINE, darkcolor=LINE, padding=7)
        style.map("TCombobox", fieldbackground=[("readonly", BG)], foreground=[("readonly", TEXT)], selectbackground=[("readonly", BG)], selectforeground=[("readonly", TEXT)])
        self.option_add("*TCombobox*Listbox.background", PANEL)
        self.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", LINE)

    def label(self, parent, text, size=11, color=TEXT, bold=False, **kw):
        return tk.Label(parent, text=text, bg=parent.cget("bg"), fg=color, font=("Segoe UI", size, "bold" if bold else "normal"), **kw)

    def button(self, parent, text, command, primary=False, **kw):
        return tk.Button(parent, text=text, command=command, bg=ACCENT if primary else LINE, fg=BG if primary else TEXT, activebackground="#C8E98A" if primary else "#404B52", activeforeground=BG if primary else TEXT, relief="flat", borderwidth=0, font=("Segoe UI", 11, "bold"), padx=18, pady=10, cursor="hand2", **kw)

    def _build(self):
        sidebar = tk.Frame(self, bg=PANEL, width=200)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        identity = tk.Frame(sidebar, bg=PANEL)
        identity.pack(fill="x", padx=18, pady=(28, 3))
        self._brand_icon = tk.PhotoImage(master=self, file=str(brand.asset_path("voiceflow-32.png")))
        tk.Label(identity, image=self._brand_icon, bg=PANEL, borderwidth=0, padx=0, pady=0).pack(side="left")
        tk.Label(identity, text="voiceflow", bg=PANEL, fg=TEXT, font=("Segoe UI Semibold", 18),
                 borderwidth=0, padx=0, pady=0).pack(side="left", padx=(10, 0))
        self.label(sidebar, "A LITTLE LESS TYPING.", 8, MUTED).pack(anchor="w", padx=18, pady=(0, 44))
        self.nav = {}
        for key, title in [("dictate", "01   Dictate"), ("history", "02   History"), ("settings", "03   Settings"), ("intelligence", "04   AI & controls"), ("words", "05   Words & flow")]:
            b = self.button(sidebar, title, lambda k=key: self.show_page(k), anchor="w")
            b.pack(fill="x", padx=14, pady=4)
            self.nav[key] = b
        bottom = tk.Frame(sidebar, bg=PANEL)
        bottom.pack(side="bottom", fill="x", padx=22, pady=24)
        self.label(bottom, "YOUR VOICE.\nYOUR WORKFLOW.", 11, TEXT, True, justify="left").pack(anchor="w")
        self.label(bottom, "Offline in 6 languages\nWindows · v0.5", 9, MUTED, justify="left").pack(anchor="w", pady=(12, 0))
        self.button(bottom, "Run in background", self.hide_window).pack(fill="x", pady=(16, 0))
        content = tk.Frame(self, bg=BG)
        content.pack(side="left", fill="both", expand=True, padx=32, pady=25)
        top = tk.Frame(content, bg=BG)
        top.pack(fill="x", pady=(0, 22))
        self.label(top, "PERSONAL DICTATION", 9, MUTED, True).pack(side="left")
        self.mode_badge = self.label(top, "●  LOCAL MODE", 9, ACCENT, True)
        self.mode_badge.pack(side="right")
        self.pages = {key: tk.Frame(content, bg=BG) for key in self.nav}
        self._dictation_page(self.pages["dictate"])
        self._settings_page(self.pages["settings"])
        self._history_page(self.pages["history"])
        self._intelligence_page(self.pages["intelligence"])
        self._words_page(self.pages["words"])

    def _dictation_page(self, page):
        self.label(page, "Think it. Say it. Done.", 29, TEXT, True).pack(anchor="w")
        self.label(page, "Click a text field in any app. Your voice types right there.", 11, MUTED).pack(anchor="w", pady=(7, 24))
        hero = tk.Frame(page, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        hero.pack(fill="x")
        self.status_label = self.label(hero, "Ready when you are", 19, TEXT, True)
        self.status_label.pack(pady=(22, 5))
        self.timer_label = self.label(hero, "00:00  /  05:00", 10, MUTED)
        self.timer_label.pack()
        self.wave = tk.Canvas(hero, bg=PANEL, height=82, highlightthickness=0)
        self.wave.pack(fill="x", padx=28, pady=5)
        actions = tk.Frame(hero, bg=PANEL)
        actions.pack(pady=(0, 10))
        self.record_btn = self.button(actions, "Run in background", self.hide_window, True)
        self.record_btn.pack(side="left", padx=5)
        self.cancel_btn = self.button(actions, "Cancel", self.cancel)
        self.cancel_btn.pack(side="left", padx=5)
        self.cancel_btn.configure(state="disabled")
        self.label(hero, "Use your shortcut in the destination app. No copy or paste needed.", 9, MUTED).pack(pady=(0, 19))
        shortcut = tk.Frame(page, bg=BG)
        shortcut.pack(fill="x", pady=16)
        self.shortcut_label = self.label(shortcut, "F9", 11, ACCENT, True)
        self.shortcut_label.pack(side="left")
        self.label(shortcut, "Start dictation", 10, MUTED).pack(side="left", padx=16)
        self.cancel_shortcut_label = self.label(shortcut, "Ctrl + Alt + Esc to cancel", 9, MUTED)
        self.cancel_shortcut_label.pack(side="right")
        self.notice = self.label(page, "", 10, MUTED, anchor="w", justify="left", wraplength=780)
        self.notice.pack(fill="x", pady=(0, 14))
        heading = tk.Frame(page, bg=BG)
        heading.pack(fill="x", pady=(0, 8))
        self.label(heading, "LATEST TRANSCRIPT", 9, MUTED, True).pack(side="left")
        self.copy_btn = self.button(heading, "Copy text", self.copy_text)
        self.copy_btn.pack(side="right")
        self.retry_btn = self.button(heading, "Retry audio", self.retry)
        self.retry_btn.pack(side="right", padx=8)
        self.retry_btn.configure(state="disabled")
        self.transcript = tk.Text(page, height=5, bg=PANEL, fg=TEXT, insertbackground=ACCENT, relief="flat", font=("Segoe UI", 12), wrap="word", padx=18, pady=14, highlightthickness=1, highlightbackground=LINE)
        self.transcript.pack(fill="both", expand=True)
        self.transcript.insert("1.0", "Your latest transcript is kept here. Live words appear directly in your selected app.")
        self.transcript.configure(state="disabled")
        self.control_hint = self.label(page, "Click your text field → hold Ctrl → release → speak → pause.", 10, MUTED)
        self.control_hint.pack(anchor="w", pady=(15, 2))

    def _field(self, parent, title, variable, options=None, secret=False):
        self.label(parent, title, 10, MUTED).pack(anchor="w", pady=(10, 5))
        if options is not None:
            entry = ttk.Combobox(parent, textvariable=variable, values=options, state="readonly", font=("Segoe UI", 10))
        else:
            entry = tk.Entry(parent, textvariable=variable, bg=BG, fg=TEXT, insertbackground=ACCENT, relief="flat", font=("Segoe UI", 11), show="●" if secret else "", highlightthickness=1, highlightbackground=LINE)
        entry.pack(fill="x", ipady=4)
        return entry

    def _settings_page(self, page):
        self.label(page, "Your voice, your choice.", 27, TEXT, True).pack(anchor="w")
        self.label(page, "Speak in English, Hindi, Tamil, Telugu, Kannada or Malayalam. Automatic finds the language; all on this PC.", 11, MUTED).pack(anchor="w", pady=(6, 16))
        mode_row = tk.Frame(page, bg=BG)
        mode_row.pack(fill="x", pady=(0, 8))
        self.label(mode_row, "Typing style", 10, MUTED).pack(side="left", padx=(0, 16))
        self.dictation_mode_var = tk.StringVar(value=next(k for k, v in DICTATION_MODES.items() if v == self.settings["dictation_mode"]))
        ttk.Combobox(mode_row, textvariable=self.dictation_mode_var, values=list(DICTATION_MODES), state="readonly", font=("Segoe UI", 10), width=43).pack(side="left")
        self.provider_var = tk.StringVar(value=self.settings["provider"])
        modes = tk.Frame(page, bg=BG)
        modes.pack(fill="x", pady=(0, 12))
        for text, value in [("Polished: local", "local"), ("Polished: cloud · OpenAI API", "cloud")]:
            tk.Radiobutton(modes, text=text, value=value, variable=self.provider_var, bg=BG, fg=TEXT, selectcolor=LINE, activebackground=BG, activeforeground=ACCENT, font=("Segoe UI", 12), padx=15, pady=10).pack(side="left")
        columns = tk.Frame(page, bg=BG)
        columns.pack(fill="x")
        columns.grid_columnconfigure((0, 1), weight=1, uniform="settings")
        local = tk.Frame(columns, bg=PANEL, padx=18, pady=14)
        local.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        cloud = tk.Frame(columns, bg=PANEL, padx=18, pady=14)
        cloud.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        self.label(local, "01  Local engine", 14, TEXT, True).pack(anchor="w")
        self.label(local, "Used by Polished and Live phrases. Flow has its own fast models.", 9, MUTED).pack(anchor="w", pady=(6, 0))
        self.model_var = tk.StringVar(value=self.settings["local_model"])
        self._field(local, "Whisper model", self.model_var, ["tiny", "base", "small", "large-v3-turbo"])
        self.label(local, "tiny = fast · base = balanced · small = better · large-v3-turbo = best but slow on a laptop CPU.", 9, MUTED, wraplength=320, justify="left").pack(anchor="w", pady=8)
        self.download_btn = self.button(local, "Download selected model", self.prepare_model)
        self.download_btn.pack(fill="x", pady=(6, 4))
        self.model_status = self.label(local, "One-time download; then works offline.", 9, MUTED, wraplength=320, justify="left")
        self.model_status.pack(anchor="w", pady=4)
        self.label(cloud, "02  Cloud engine", 14, TEXT, True).pack(anchor="w")
        self.label(cloud, "Audio is sent to OpenAI. API charges apply.", 9, MUTED).pack(anchor="w", pady=(6, 0))
        self.cloud_model_var = tk.StringVar(value=self.settings["cloud_model"])
        self._field(cloud, "Transcription model", self.cloud_model_var)
        self.key_var = tk.StringVar()
        self._field(cloud, "API key · saved encrypted on this PC", self.key_var, secret=True)
        self.key_status = self.label(cloud, "", 9, MUTED)
        self.key_status.pack(anchor="w", pady=(7, 2))
        self.button(cloud, "Remove saved key", self.remove_key).pack(anchor="w", pady=(5, 0))
        shared = tk.Frame(page, bg=BG)
        shared.pack(fill="x", pady=8)
        shared.grid_columnconfigure(0, weight=2)
        shared.grid_columnconfigure(1, weight=1)
        shared.grid_columnconfigure(2, weight=1)
        mic = tk.Frame(shared, bg=BG)
        mic.grid(row=0, column=0, sticky="ew", padx=(0, 16))
        lang = tk.Frame(shared, bg=BG)
        lang.grid(row=0, column=1, sticky="ew")
        self.mic_var = tk.StringVar(value="System default")
        self.mics = {"System default": None}
        self.mic_combo = self._field(mic, "Microphone", self.mic_var, ["System default"])
        language = next((k for k, v in LANGUAGES.items() if v == self.settings["language"]), "Automatic")
        self.language_var = tk.StringVar(value=language)
        self._field(lang, "Spoken language", self.language_var, list(LANGUAGES))
        auto = tk.Frame(shared, bg=BG)
        auto.grid(row=0, column=2, sticky="ew", padx=(16, 0))
        self.auto_languages_var = tk.StringVar(value=self.settings["auto_languages"])
        self._field(auto, "Automatic picks between", self.auto_languages_var)
        self.autostart_var = tk.BooleanVar(value=self.settings["autostart"])
        self.auto_var = tk.BooleanVar(value=True)
        self.history_var = tk.BooleanVar(value=self.settings["keep_history"])
        checks = tk.Frame(page, bg=BG)
        checks.pack(fill="x", pady=(6, 0))
        for text, variable in [("Keep transcript history on this PC (up to 100)", self.history_var),
                               ("Start VoiceFlow when I sign in to Windows", self.autostart_var)]:
            tk.Checkbutton(checks, text=text, variable=variable, bg=BG, fg=TEXT, selectcolor=LINE, activebackground=BG, activeforeground=TEXT, font=("Segoe UI", 10), pady=3).pack(side="left", padx=(0, 22))
        footer = tk.Frame(page, bg=BG)
        footer.pack(fill="x", pady=(8, 0))
        self.button(footer, "Save settings", self.save_settings, True).pack(side="left")
        self.button(footer, "Refresh microphones", self.refresh_mics).pack(side="left", padx=10)
        self.settings_status = self.label(footer, "", 10, ACCENT, wraplength=430, justify="left")
        self.settings_status.pack(side="left", padx=6)
        self._key_status()

    def _history_page(self, page):
        self.label(page, "Words worth keeping.", 27, TEXT, True).pack(anchor="w")
        self.label(page, "Your recent transcripts, stored only on this PC.", 11, MUTED).pack(anchor="w", pady=(7, 22))
        bar = tk.Frame(page, bg=BG)
        bar.pack(fill="x", pady=(0, 15))
        self.button(bar, "Copy selected", self.copy_history, True).pack(side="left")
        self.button(bar, "Clear history", self.clear_history).pack(side="right")
        self.history_list = tk.Listbox(page, bg=PANEL, fg=TEXT, selectbackground=LINE, selectforeground=ACCENT, font=("Segoe UI", 11), relief="flat", highlightthickness=0, activestyle="none", height=9, exportselection=False)
        self.history_list.pack(fill="x")
        self.history_list.bind("<<ListboxSelect>>", self.select_history)
        self.history_detail = tk.Text(page, bg=PANEL, fg=TEXT, font=("Segoe UI", 12), relief="flat", padx=18, pady=18, wrap="word", height=8, state="disabled")
        self.history_detail.pack(fill="both", expand=True, pady=(16, 0))
        self.history_items = []

    def _intelligence_page(self, page):
        self.label(page, "A little smarter. A lot easier.", 25, TEXT, True).pack(anchor="w")
        self.label(page, "Optional AI rewriting for Polished mode and English Flow dictation. Everyday tidying lives in Words & flow.", 11, MUTED).pack(anchor="w", pady=(6, 20))
        cards = tk.Frame(page, bg=BG)
        cards.pack(fill="x")
        cards.grid_columnconfigure((0, 1), weight=1, uniform="ai")
        ai = tk.Frame(cards, bg=PANEL, padx=18, pady=16)
        ai.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        controls = tk.Frame(cards, bg=PANEL, padx=18, pady=16)
        controls.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        self.label(ai, "AI text cleanup", 16, TEXT, True).pack(anchor="w")
        self.cleanup_var = tk.StringVar(value=next(k for k, v in CLEANUP_MODES.items() if v == self.settings["cleanup_mode"]))
        self._field(ai, "After speech recognition", self.cleanup_var, list(CLEANUP_MODES))
        self.label(ai, "Fix punctuation and obvious grammar. Preserve your meaning, names and numbers.", 10, MUTED, wraplength=320, justify="left").pack(anchor="w", pady=10)
        self.local_ai_btn = self.button(ai, "Download local AI", lambda: self.prepare_resource("cleanup"))
        self.local_ai_btn.pack(fill="x", pady=(4, 8))
        self.ai_status = self.label(ai, "One-time download · about 1.2 GB · works offline.", 9, MUTED, wraplength=320, justify="left")
        self.ai_status.pack(anchor="w")
        self.cleanup_model_var = tk.StringVar(value=self.settings["cleanup_cloud_model"])
        self._field(ai, "Cloud cleanup model", self.cleanup_model_var)
        self.label(ai, "Cloud cleanup sends transcript text to OpenAI. Uses the API key in Settings; API fees apply.", 9, MUTED, wraplength=320, justify="left").pack(anchor="w", pady=(8, 2))
        self.label(controls, "Speak your way", 16, TEXT, True).pack(anchor="w")
        self.toggle_var = tk.StringVar(value=self.settings["toggle_key"])
        self._field(controls, "Alternative start / stop key", self.toggle_var, ["F9", "F8", "Ctrl+Alt+Space", "Ctrl+Alt+F9"])
        self.hold_ctrl_var = tk.BooleanVar(value=self.settings["hold_ctrl"])
        self.floating_var = tk.BooleanVar(value=self.settings["floating_mic"])
        self.auto_stop_var = tk.BooleanVar(value=self.settings["auto_stop"])
        self.wake_var = tk.BooleanVar(value=self.settings["wake_enabled"])
        for text, variable in [("Hold Ctrl alone to start (time is set in Words & flow)", self.hold_ctrl_var), ("Show floating microphone button", self.floating_var), ("Finish automatically after a pause", self.auto_stop_var), ('Listen for “Hey VoiceFlow”', self.wake_var)]:
            tk.Checkbutton(controls, text=text, variable=variable, bg=PANEL, fg=TEXT, selectcolor=LINE, activebackground=PANEL, activeforeground=TEXT, font=("Segoe UI", 10), pady=5).pack(anchor="w")
        self.wake_setup_btn = self.button(controls, "Download live / wake model", lambda: self.prepare_resource("wake"))
        self.wake_setup_btn.pack(fill="x", pady=(5, 8))
        self.wake_status = self.label(controls, "About 40 MB. Shared by live English typing and local wake detection.", 9, MUTED, wraplength=320, justify="left")
        self.wake_status.pack(anchor="w")
        self.label(controls, "Say “Hey VoiceFlow”, wait for Listening, then speak. The microphone remains on while wake mode is enabled.", 9, MUTED, wraplength=320, justify="left").pack(anchor="w", pady=(9, 0))
        self.vocabulary_var = tk.StringVar(value=self.settings["vocabulary"])
        self._field(page, "Names and specialist words · recognition hints", self.vocabulary_var)
        self.label(page, "Example: VoiceFlow, ChatGPT, Claude, EnerCore. These are spelling hints, not replacements for everything that sounds similar.", 9, MUTED, wraplength=780, justify="left").pack(anchor="w", pady=7)
        self.button(page, "Save AI & controls", self.save_intelligence, True).pack(anchor="w", pady=(9, 4))
        self.intelligence_status = self.label(page, "", 10, ACCENT, wraplength=780, justify="left")
        self.intelligence_status.pack(anchor="w", pady=5)
        if self.cleaner.local_ready():
            self.ai_status.configure(text="Local AI is installed and ready for offline cleanup.", fg=ACCENT)
            self.local_ai_btn.configure(text="Check local AI setup")
        if self.wake.ready():
            self.wake_status.configure(text="Wake-phrase model installed. Enable listening above.", fg=ACCENT)
            self.wake_setup_btn.configure(text="Check wake-phrase setup")

    def _words_page(self, page):
        self.label(page, "Your words, your way.", 25, TEXT, True).pack(anchor="w")
        self.label(page, "Flow and Polished modes tidy what you say, then apply your dictionary and snippets. All of it runs on this PC.", 11, MUTED, wraplength=800, justify="left").pack(anchor="w", pady=(6, 14))
        columns = tk.Frame(page, bg=BG)
        columns.pack(fill="x")
        columns.grid_columnconfigure((0, 1), weight=1, uniform="words")
        self.word_boxes = {}
        for column, (name, title, hint) in enumerate([
                ("replacements", "Personal dictionary", "One per line:  what it hears => what to write\nener core => EnerCore\nmod bus => Modbus"),
                ("snippets", "Snippets", "One per line:  what you say => what to type\nmy work mail => name@company.com\nsign off => Regards,\\nYour Name")]):
            card = tk.Frame(columns, bg=PANEL, padx=16, pady=12)
            card.grid(row=0, column=column, sticky="nsew", padx=(0, 8) if column == 0 else (8, 0))
            self.label(card, title, 14, TEXT, True).pack(anchor="w")
            self.label(card, hint, 9, MUTED, justify="left").pack(anchor="w", pady=(4, 8))
            box = tk.Text(card, height=7, bg=BG, fg=TEXT, insertbackground=ACCENT, relief="flat", font=("Segoe UI", 10), wrap="none", padx=10, pady=8, highlightthickness=1, highlightbackground=LINE, undo=True)
            box.pack(fill="x")
            box.insert("1.0", self.settings[name])
            self.word_boxes[name] = box
        options = tk.Frame(page, bg=BG)
        options.pack(fill="x", pady=(12, 0))
        self.smart_var = tk.BooleanVar(value=self.settings["smart_format"])
        self.commands_var = tk.BooleanVar(value=self.settings["voice_commands"])
        self.trailing_var = tk.BooleanVar(value=self.settings["trailing_space"])
        self.flow_live_var = tk.BooleanVar(value=self.settings["flow_live"])
        self.keep_recordings_var = tk.BooleanVar(value=self.settings["keep_recordings"])
        for text, variable in [("Tidy speech: remove um / uh and repeats, fix capitals and spacing", self.smart_var),
                               ("Spoken commands: new line, new paragraph, bullet point, comma, full stop, question mark, scratch that", self.commands_var),
                               ("Add a space after each dictation so the next one continues cleanly (Flow)", self.trailing_var),
                               ("Type while I speak, then autocorrect when I pause (Flow)", self.flow_live_var),
                               ("Keep my last 20 dictations on this PC to help fix recognition (audio + text, off by default)", self.keep_recordings_var)]:
            tk.Checkbutton(options, text=text, variable=variable, bg=BG, fg=TEXT, selectcolor=LINE, activebackground=BG, activeforeground=TEXT, font=("Segoe UI", 10), pady=2).pack(anchor="w")
        timing = tk.Frame(page, bg=BG)
        timing.pack(fill="x", pady=(8, 0))
        self.pause_var = tk.StringVar(value=f'{self.settings["pause_seconds"]:.1f}')
        self.hold_var = tk.StringVar(value=f'{self.settings["hold_seconds"]:.1f}')
        for title, variable, choices in [("Finish after a pause of (seconds)", self.pause_var, PAUSE_CHOICES), ("Hold Ctrl to start for (seconds)", self.hold_var, HOLD_CHOICES)]:
            self.label(timing, title, 10, MUTED).pack(side="left", padx=(0, 8))
            ttk.Combobox(timing, textvariable=variable, values=list(choices), state="readonly", font=("Segoe UI", 10), width=5).pack(side="left", padx=(0, 26))
        models = tk.Frame(page, bg=PANEL, padx=16, pady=10)
        models.pack(fill="x", pady=(12, 0))
        self.flow_btn = self.button(models, "Download Flow language models", lambda: self.prepare_resource("flow"))
        self.flow_btn.pack(side="right")
        self.flow_status = self.label(models, "", 9, MUTED, wraplength=520, justify="left")
        self.flow_status.pack(side="left")
        self.button(page, "Save words & flow", self.save_words, True).pack(anchor="w", pady=(12, 4))
        self.words_status = self.label(page, "", 10, ACCENT, wraplength=780, justify="left")
        self.words_status.pack(anchor="w", pady=4)
        self._flow_status()

    def _flow_status(self):
        try:
            needed = self.flow.missing(self.settings)
        except Exception as exc:
            self.flow_status.configure(text=str(exc), fg=CORAL)
            return
        if needed:
            self.flow_status.configure(text="Flow needs a one-time download: " + ", ".join(needed) + ".", fg=CORAL)
        else:
            self.flow_status.configure(text="Flow models are installed for all your languages. They work offline.", fg=ACCENT)

    def save_words(self):
        if self.state != "idle":
            self.words_status.configure(text="Finish dictation or setup before changing these settings.", fg=CORAL)
            return
        try:
            settings = dict(self.settings, smart_format=self.smart_var.get(), voice_commands=self.commands_var.get(),
                            trailing_space=self.trailing_var.get(), flow_live=self.flow_live_var.get(), keep_recordings=self.keep_recordings_var.get(), pause_seconds=float(self.pause_var.get()),
                            hold_seconds=float(self.hold_var.get()),
                            replacements=self.word_boxes["replacements"].get("1.0", "end").strip(),
                            snippets=self.word_boxes["snippets"].get("1.0", "end").strip())
            self.store.save_settings(settings)
            self.settings = self.store.load_settings()
            self._sync_ctrl_hold()
            self._update_tray()
            self.words_status.configure(text="Saved. " + self._activation_hint(), fg=ACCENT)
        except Exception as exc:
            self.words_status.configure(text=str(exc), fg=CORAL)

    def set_language(self, code):
        """Quick switch from the tray: pinning one language gives the fastest live typing."""
        if self.state != "idle" or code not in LANGUAGES.values():
            return
        try:
            settings = dict(self.settings, language=code)
            if settings["dictation_mode"] == "flow":
                self.flow.missing(settings)
            self.store.save_settings(settings)
            self.settings = self.store.load_settings()
            name = next(label for label, value in LANGUAGES.items() if value == code)
            self.language_var.set(name)
            self._ready_message()
            self._flow_status()
            self._update_tray()
            self._hud(f"Language: {name}", seconds=2)
            if self.settings["dictation_mode"] == "flow":
                snapshot, engine = dict(self.settings), self.flow
                threading.Thread(target=lambda: engine.ready(snapshot) and engine.warmup(snapshot), daemon=True,
                                 name="VoiceFlow flow warmup").start()
        except Exception as exc:
            self._hud("Language not changed", str(exc), True, seconds=6)

    def _resource_label(self, resource):
        return {"cleanup": self.ai_status, "flow": self.flow_status}.get(resource, self.wake_status)

    def show_page(self, name):
        for key, page in self.pages.items():
            page.pack_forget()
            self.nav[key].configure(bg=LINE if key == name else PANEL, fg=ACCENT if key == name else MUTED)
        self.pages[name].pack(fill="both", expand=True)
        if name == "history":
            self.refresh_history()

    def _level(self, value):
        self.level = value
        if self.recording_settings.get("dictation_mode") == "flow":
            # Follow this microphone's own background level so soft speech on a quiet mic is
            # never mistaken for silence (which used to end dictation mid-sentence).
            self._levels.append(value)
            del self._levels[:-60]                       # about the last 3 seconds
            quiet = sorted(self._levels)[len(self._levels) // 5]
            threshold = min(0.006, max(0.0025, quiet * 2.5))
        else:
            # Match the phrase recognizer so quiet speech does not finish early.
            threshold = 0.004 if self.recording_settings.get("dictation_mode") == "multilingual" else 0.006
        if value >= threshold:
            self._speech_seen = True
            self._last_voice_at = time.monotonic()

    def _start_background(self):
        if MAC:
            self._start_background_mac()
            return
        try:
            self.indicator = Indicator(self)
            self.tray = Tray(
                lambda: self.events.put(("settings", None)),
                lambda: self.events.put(("history", None)),
                lambda: self.events.put(("quit", None)),
                lambda: self.events.put(("cancel", None)),
                lambda: self.events.put(("wake_toggle", None)),
            )
            self.tray.languages = {name: code for name, code in LANGUAGES.items() if code == "auto" or code in FLOW_LANGUAGES}
            self.tray.language = self.settings["language"]
            self.tray.on_language = lambda code: self.events.put(("language", code))
            self.tray.start()
        except Exception as exc:
            if self.tray:
                self.tray.stop()
            self.tray = None
            self.show_window("dictate")
            self.notice.configure(text=f"Background mode could not start: {exc}", fg=CORAL)
        self._start_hotkeys()
        try:
            self._apply_controls()
        except Exception as exc:
            self.intelligence_status.configure(text=str(exc), fg=CORAL)
        if self.tray:
            self._update_tray()
            if not self.hotkey_error:
                self._hud("VoiceFlow is running", self._activation_hint(), seconds=5)
        if self.settings.get("dictation_mode") == "flow":
            try:
                if self.flow.missing(self.settings):
                    # First run on a new PC: show where to get the language models.
                    self.show_window("words")
                    self.words_status.configure(text="Welcome! Click Download Flow language models once "
                                                     "(about 1.7 GB). After that VoiceFlow works offline.", fg=ACCENT)
            except Exception:
                pass
        # Load installed models once in the background, before the first sentence.
        # This path never downloads, records audio, or makes a cloud request.
        def warmup():
            try:
                if self.settings.get("dictation_mode") in ("live", "multilingual", "streaming"):
                    self._make_live_recognizer(
                                   on_partial=lambda _text: None, on_final=lambda _text: None,
                                   on_error=lambda _error: None, on_level=lambda _level: None).warmup()
                    return
                if self.settings.get("dictation_mode") == "flow":
                    self.flow.warmup(self.settings)
                    if self.settings["cleanup_mode"] == "local":
                        self.cleaner.warmup()
                    return
                if self.settings["provider"] == "local":
                    self.transcriber.warmup(self.settings["local_model"])
                if self.settings["cleanup_mode"] == "local":
                    self.cleaner.warmup()
            except Exception:
                pass  # Normal dictation still reports an actionable error if needed.
        threading.Thread(target=warmup, daemon=True, name="VoiceFlow model warmup").start()

    def _start_background_mac(self):
        """macOS: Dock app (no tray). Closing hides the window; clicking the Dock icon shows it."""
        try:
            self.indicator = Indicator(self)
        except Exception as exc:
            self.notice.configure(text=f"Status pill unavailable: {exc}", fg=CORAL)
        try:
            self.createcommand("::tk::mac::ReopenApplication", lambda *_: self.show_window("dictate"))
            self.createcommand("::tk::mac::Quit", self._quit)
        except Exception:
            pass
        if not windows.accessibility_trusted(prompt=True):
            self.notice.configure(text="Allow VoiceFlow in System Settings > Privacy & Security > Accessibility and "
                                       "Input Monitoring, then restart VoiceFlow.", fg=ACCENT)
        self.settings["floating_mic"] = False
        self._start_hotkeys()
        try:
            self._apply_controls()
        except Exception as exc:
            self.intelligence_status.configure(text=str(exc), fg=CORAL)
        self._hud("VoiceFlow is running", self._activation_hint(), seconds=5)
        if self.settings.get("dictation_mode") == "flow":
            try:
                if self.flow.missing(self.settings):
                    self.show_window("words")
                    self.words_status.configure(text="Welcome! Click Download Flow language models once. After that "
                                                     "VoiceFlow works offline.", fg=ACCENT)
                else:
                    snapshot, engine = dict(self.settings), self.flow
                    threading.Thread(target=lambda: engine.warmup(snapshot), daemon=True,
                                     name="VoiceFlow flow warmup").start()
            except Exception:
                pass

    def _update_tray(self):
        if self.tray:
            try:
                label = f"Hold Ctrl {self._hold_text()} sec / {self.toggle_label}" if self._ctrl_hold_available() else self.toggle_label
                self.tray.language = self.settings["language"]
                self.tray.update(self.state, label, self.cancel_label, self.insert_label, self.settings["wake_enabled"])
            except Exception as exc:
                self.notice.configure(text=str(exc), fg=CORAL)

    def _hud(self, text, detail="", error=False, seconds=0):
        if self._hud_timer:
            self.after_cancel(self._hud_timer)
            self._hud_timer = None
        if self.indicator:
            try:
                self.indicator.show(text, detail, error)
                if seconds:
                    self._hud_timer = self.after(int(seconds * 1000), self._hide_hud)
            except Exception:
                # A cosmetic Windows overlay failure must not lose a recording.
                pass

    def _hide_hud(self):
        self._hud_timer = None
        if self.indicator:
            self.indicator.hide()

    def _apply_controls(self):
        self._sync_ctrl_hold()
        try:
            if self.settings["floating_mic"]:
                if self.floating_mic is None:
                    self.floating_mic = FloatingMic(self, lambda target: self.events.put(("toggle", target)))
                self.floating_mic.update(self.state, self.toggle_label)
                self.floating_mic.show()
            elif self.floating_mic:
                self.floating_mic.hide()
        except Exception as exc:
            self.intelligence_status.configure(text=f"Floating microphone unavailable: {exc}", fg=CORAL)
        self._sync_wake()

    def _hold_text(self):
        return f'{self.settings.get("hold_seconds", 2.0):g}'

    def _activation_hint(self):
        if self._ctrl_hold_available():
            return f"Hold Ctrl for {self._hold_text()} seconds, release, then speak."
        return f"Press {self.toggle_label} or click the microphone, then speak."

    def _ctrl_hold_available(self):
        return self.ctrl_hold is not None and self.settings["hold_ctrl"] and not self.ctrl_hold_error

    def _check_ctrl_hold(self):
        error = getattr(self.ctrl_hold, "error", None)
        if isinstance(error, str) and error and not self.ctrl_hold_error:
            self.ctrl_hold_error = f"Ctrl hold stopped: {error}. Save AI & controls to retry, or use {self.toggle_label}."
            self.intelligence_status.configure(text=self.ctrl_hold_error, fg=CORAL)
            self.shortcut_label.configure(text=self.toggle_label)
            self.control_hint.configure(text="Click your text field → " + self._activation_hint())
            self._update_tray()
            self._hud("Ctrl shortcut needs attention", f"Use {self.toggle_label} or the microphone button.", True, seconds=6)

    def _queue_ctrl_hold(self):
        # Ignore holds made during processing, even if completion is already queued.
        if not self.closed and self.settings["hold_ctrl"] and not self.ctrl_hold_error and self.state == "idle":
            self.events.put(("ctrl_hold", (windows.foreground_window(), windows.current_focus())))

    def _sync_ctrl_hold(self):
        if self.closed:
            return
        error = getattr(self.ctrl_hold, "error", None)
        if isinstance(error, str) and error:
            try:
                self.ctrl_hold.stop()
                self.ctrl_hold = None
            except Exception:
                self._check_ctrl_hold()
                return
        self.ctrl_hold_error = ""
        set_threshold(self.settings.get("hold_seconds", 2.0))
        if self.settings["hold_ctrl"] and self.ctrl_hold is None:
            control = None
            try:
                control = CtrlHold(self._queue_ctrl_hold)
                control.start()
                self.ctrl_hold = control
            except Exception as exc:
                try:
                    if control:
                        control.stop()
                except Exception:
                    pass
                self.ctrl_hold_error = f"Ctrl hold unavailable: {exc}. Use {self.toggle_label} or the mic button."
                self.intelligence_status.configure(text=self.ctrl_hold_error, fg=CORAL)
        elif not self.settings["hold_ctrl"] and self.ctrl_hold:
            try:
                self.ctrl_hold.stop()
                self.ctrl_hold = None
            except Exception as exc:
                self.ctrl_hold_error = f"Ctrl activation disabled; keyboard listener could not stop: {exc}"
                self.intelligence_status.configure(text=self.ctrl_hold_error, fg=CORAL)
        self.shortcut_label.configure(text=f"Hold Ctrl {self._hold_text()} sec / {self.toggle_label}" if self._ctrl_hold_available() else self.toggle_label)
        self.control_hint.configure(text="Click your text field → " + self._activation_hint())

    def _sync_wake(self):
        if self._live_shutdown_error:
            return
        if self.closed:
            return
        if self.state != "idle" or not self.settings["wake_enabled"]:
            self.wake.stop()
            return
        if not self.wake.ready():
            self.wake_status.configure(text="Download the wake-phrase model before enabling this mode.", fg=CORAL)
            return
        try:
            self.wake.start(device=self.settings["microphone"])
            self.wake_status.configure(text='Listening locally for “Hey VoiceFlow”.', fg=ACCENT)
        except Exception as exc:
            self.events.put(("wake_error", str(exc)))

    def toggle_wake(self):
        if not self.settings["wake_enabled"] and not self.wake.ready():
            self.show_window("intelligence")
            self.intelligence_status.configure(text="Download the wake-phrase model first.", fg=CORAL)
            return
        self.settings["wake_enabled"] = not self.settings["wake_enabled"]
        self.wake_var.set(self.settings["wake_enabled"])
        self.store.save_settings(self.settings)
        self._sync_wake()
        self._update_tray()
        self._hud("Wake listening on" if self.settings["wake_enabled"] else "Wake listening off", seconds=3)

    def show_window(self, page="settings"):
        self.show_page(page)
        self.deiconify()
        self.lift()

    def hide_window(self):
        if MAC:
            self.withdraw()
            return
        if not self.tray or not self.tray.available:
            self.notice.configure(text="The tray is not ready yet. Wait a moment before hiding this window.", fg=CORAL)
            return
        self.withdraw()
        if self.state == "idle":
            self._hud("Ready in the background", self._activation_hint(), seconds=4)

    def _check_instance(self):
        if self.closed:
            return
        self._check_ctrl_hold()
        if self.instance:
            command = self.instance.consume()
            if command == "quit":
                self._quit()
                return
            if command == "settings":
                self.show_window("settings")
        if self.tray and not self.tray.available and self.state == "idle":
            self.tray.stop()
            self.tray = None
            self.show_window("dictate")
            self.notice.configure(text="The tray stopped. Restart VoiceFlow to restore background mode.", fg=CORAL)
        self.after(500, self._check_instance)

    def insert_last(self, target):
        if self.state != "idle":
            return
        if not self.last_text:
            self._hud("No transcript yet", f"Use {self.toggle_label} to record a sentence first.", seconds=5)
            return
        hwnd, focus = target
        if not hwnd or windows.process_id(hwnd) == os.getpid():
            self._hud("Choose a text field", "Click the destination field, then use the insert shortcut.", seconds=5)
            return
        try:
            windows.type_text(self.last_text, hwnd, focus)
            self._hud("Text inserted", seconds=2)
        except Exception as exc:
            self._hud("Could not insert text", str(exc), True, seconds=8)

    def _start_hotkeys(self):
        try:
            if self.hotkeys:
                self.hotkeys.stop()
            self.hotkey_error = ""
            self.hotkeys = windows.Hotkeys(
                lambda: self.events.put(("toggle", (windows.foreground_window(), windows.current_focus()))),
                lambda: self.events.put(("cancel", None)),
                lambda: self.events.put(("insert", (windows.foreground_window(), windows.current_focus()))),
                toggle_key=self.settings["toggle_key"],
            )
            self.hotkeys.start()
            self.toggle_label = self.hotkeys.toggle_label
            self.cancel_label = self.hotkeys.cancel_label
            self.insert_label = self.hotkeys.insert_label
            self.shortcut_label.configure(text=self.toggle_label.replace("+", "  +  "))
            self.cancel_shortcut_label.configure(text=self.cancel_label.replace("+", " + ") + " to cancel")
            if self.hotkeys.warning:
                self.notice.configure(text=self.hotkeys.warning, fg=CORAL)
                self.settings_status.configure(text=self.hotkeys.warning, fg=CORAL)
        except Exception as exc:
            self.hotkey_error = str(exc)
            self.notice.configure(text=f"Shortcut unavailable: {exc}", fg=CORAL)
            self.show_window("dictate")

    def _ready_message(self):
        provider = self.settings["provider"]
        if self.settings.get("dictation_mode") == "flow":
            self.mode_badge.configure(text="●  FLOW · OFFLINE")
            try:
                needed = self.flow.missing(self.settings)
            except Exception as exc:
                self.notice.configure(text=str(exc), fg=CORAL)
                return
            if needed:
                self.notice.configure(text="Flow needs a one-time download. Open Words & flow and choose Download Flow language models.", fg=ACCENT)
            else:
                self.notice.configure(text="Speak, then pause: tidy text is typed in one go. English, Hindi, Tamil, Telugu, Kannada and Malayalam are recognized on this PC.", fg=MUTED)
            return
        if self.settings.get("dictation_mode") == "streaming":
            self.mode_badge.configure(text="●  LIVE STREAMING · OFFLINE")
            self.notice.configure(text="Free local streaming with automatic language detection. Complete words appear as you speak; recognition can still make mistakes.", fg=MUTED)
            return
        if self.settings.get("dictation_mode") == "multilingual":
            self.mode_badge.configure(text="●  LIVE PHRASES · LOCAL")
            self.notice.configure(text="Hindi + English recognition writes short phrases after a few seconds. Speak naturally and keep the cursor in place. AI rewriting is off.", fg=MUTED)
            return
        if self.settings.get("dictation_mode") == "live":
            self.mode_badge.configure(text="●  LIVE ENGLISH · LOCAL")
            self.notice.configure(text="Words appear while you speak, with a short recognition delay. Clicks or typing stop live dictation. AI cleanup is off in Live mode.", fg=MUTED)
            return
        self.mode_badge.configure(text=f"●  {provider.upper()} MODE")
        if self.hotkey_error:
            self.notice.configure(text=f"Shortcut unavailable: {self.hotkey_error}", fg=CORAL)
        elif provider == "local" and not self.transcriber.local_ready(self.settings["local_model"]):
            self.notice.configure(text="First, open Settings and download a speech model. Choose base for a balanced start.", fg=ACCENT)
        else:
            self.notice.configure(text="Local audio stays on this PC." if provider == "local" else "Cloud mode sends recorded audio to OpenAI for transcription.", fg=MUTED)

    def _set_state(self, state, title):
        self.state = state
        self.status_label.configure(text=title, fg=CORAL if state == "listening" else TEXT)
        self.record_btn.configure(text="Run in background")
        self.cancel_btn.configure(state="normal" if state in ("listening", "transcribing") else "disabled")
        self.download_btn.configure(state="normal" if state == "idle" else "disabled")
        self.retry_btn.configure(state="normal" if state == "idle" and self.last_audio else "disabled")
        self._update_tray()
        if self.floating_mic:
            try:
                self.floating_mic.update(state, self.toggle_label)
            except Exception:
                pass
        if state == "listening":
            if self.live_recognizer is not None and not self._live_ready:
                self._hud("Getting microphone ready…", "Wait for Listening, then speak.")
            else:
                self._hud("Listening…", f"{self.toggle_label} to finish · {self.cancel_label} to cancel")
        elif state == "transcribing":
            if self.live_recognizer is not None:
                self._hud("Finishing live typing…", "Keep your cursor in the same field; release any held keys.")
            elif self.recording_settings.get("dictation_mode") == "flow":
                self._hud("Writing…")
            else:
                self._hud("Turning speech into text…", "Keep the cursor in your text field.")
        elif state == "idle":
            self._hide_hud()
            self.after(800, self._sync_wake)

    def toggle(self, global_trigger=False, target=None):
        if self.state == "listening":
            self.stop_recording()
            return
        if self.state != "idle":
            return
        try:
            if self._live_shutdown_error:
                raise RuntimeError(self._live_shutdown_error)
            live_mode = self.settings.get("dictation_mode") in ("live", "multilingual", "streaming")
            flow_mode = self.settings.get("dictation_mode") == "flow"
            if flow_mode:
                needed = self.flow.missing(self.settings)
                if needed:
                    self._hud("Flow needs a one-time download", "Open VoiceFlow from the tray, then Words & flow.", True, seconds=8)
                    self._flow_status()
                    return
                live_mode = True  # skip the Whisper / cloud checks below; restored after them
            if not live_mode and self.settings["provider"] == "local" and not self.transcriber.local_ready(self.settings["local_model"]):
                self._hud("Local model needs setup", "Open VoiceFlow from the system tray and download a model.", True, seconds=8)
                self.settings_status.configure(text="Download your selected local model, then save settings.", fg=ACCENT)
                return
            if not live_mode and self.settings["provider"] == "cloud" and not self._api_key():
                self._hud("Cloud key needs setup", "Open Settings from the system tray and add your API key.", True, seconds=8)
                self.settings_status.configure(text="Enter your OpenAI API key and save settings first.", fg=CORAL)
                return
            if flow_mode:
                live_mode = False
            self.target, self.target_focus = target or (0, 0)
            if not global_trigger or windows.process_id(self.target) == os.getpid():
                self.target = self.target_focus = 0
            if not self.target:
                self._hud("Click the field you want to type in", f"Then press {self.toggle_label} and speak.", seconds=6)
                self.after(1200, self._sync_wake)
                return
            if self.settings.get("dictation_mode") == "live" and self.settings.get("language") not in ("auto", "en"):
                raise RuntimeError("Live typing currently recognizes English. Choose English or Automatic, or use Polished mode for other languages.")
            self.wake.stop()
            self.last_audio = None
            self.recording_settings = dict(self.settings)
            self.cancelled = False
            self._cancel_event.clear()
            self._speech_seen = False
            self._recording_started = self._last_voice_at = time.monotonic()
            self._auto_finish = self.settings["auto_stop"]
            if live_mode:
                self._start_live()
                return
            self._drop_flow()
            if flow_mode:
                on_partial = None
                if self.recording_settings.get("flow_live", True):
                    self._flow_token += 1
                    token = self._flow_token
                    # Allow only the registered finish shortcut; any other key or click stops live typing.
                    key = self.toggle_label.split("+")[-1].strip().upper()
                    allowed = {"F8": 0x77, "F9": 0x78}
                    self.flow_output = LiveOutput(
                        self.target, self.target_focus,
                        on_interrupt=lambda reason: self.events.put(("flow_interrupted", (token, reason))),
                        allowed_keys=(allowed[key],) if key in allowed else ())
                    self.flow_output.start()
                    on_partial = lambda text: self.events.put(("flow_partial", (token, text)))
                self.flow_session = self.flow.begin(self.recording_settings, on_partial)
                self.recorder.on_audio = self.flow_session.feed
            self.recorder.start(device=self.settings["microphone"])
            self._set_state("listening", "Listening. Take your time.")
            destination = windows.window_title(self.target)
            self.notice.configure(text=f"Recording for {destination[:100]}. Press {self.toggle_label} to finish.", fg=CORAL)
        except Exception as exc:
            self._error(exc)

    def _drop_flow(self):
        session, self.flow_session = self.flow_session, None
        self.recorder.on_audio = None
        if session is not None:
            session.cancel()
        self._close_flow_output()

    def _close_flow_output(self):
        """Stop live typing. Words already in the field always stay there."""
        output, self.flow_output = self.flow_output, None
        self._flow_token += 1
        self._flow_pending = self._flow_closing = None
        if output is not None:
            try:
                output.close()
            except Exception:
                pass

    def _flush_flow(self):
        """Type the newest live words, or the closing correction, when it is safe to."""
        output = self.flow_output
        if output is None:
            return
        try:
            if self._flow_closing is not None:
                final = self._flow_closing
                try:
                    live_patch(output.text, final, FINAL_REVISION)
                except RuntimeError:
                    # Hindi/Tamil/Telugu words on screen cannot be safely erased: keep them, add what is missing.
                    shown = output.text
                    missing = final.split()[len(shown.split()):]
                    final = shown if not missing else shown.rstrip(" ") + " " + " ".join(missing) + (" " if final.endswith(" ") else "")
                    if not final.startswith(shown):
                        final = shown
                if output.finalize(final):
                    self._close_flow_output()
                    self._hud("Text inserted", seconds=1.5)
                return
            if self._flow_pending is None:
                return
            desired = live_normalize(polish_live(self._flow_pending, self.recording_settings))
            # Latin text on screen may be replaced wholesale (e.g. English -> Hindi once the language is known).
            limit = FINAL_REVISION if output.text.isascii() else None
            try:
                live_patch(output.text, desired, limit or 256)
            except RuntimeError:
                self._flow_pending = None   # wait for a version that only appends
                return
            if output.update(desired, limit=limit):
                self._flow_pending = None
        except Exception as exc:
            closing = self._flow_closing is not None
            if not closing:
                # Focus moved or Windows refused input: stop here rather than type the rest somewhere else.
                self.cancel()
                self.notice.configure(text=f"Dictation stopped: {exc}", fg=CORAL)
                self._hud("Dictation stopped", "Words already typed were kept.", True, seconds=5)
            self._close_flow_output()
            if closing:
                hint = f"Check your text; {self.insert_label} inserts the corrected version." if self.insert_label else "Check your text field."
                self.notice.configure(text=f"Live words were kept; the final correction stopped: {exc} {hint}", fg=CORAL)
                self._hud("Live words kept", hint, True, seconds=8)

    def _make_live_recognizer(self, settings=None, **callbacks):
        snapshot = dict(self.settings if settings is None else settings)
        if snapshot.get("dictation_mode") == "streaming":
            return StreamingRecognizer(self.store.cache_dir / STREAMING_MODEL_NAME, **callbacks)
        if snapshot.get("dictation_mode") == "multilingual":
            return MultilingualLiveRecognizer(self.store.cache_dir, settings=snapshot, **callbacks)
        return LiveRecognizer(self.store.base_dir / "wake" / MODEL_NAME, **callbacks)

    def _start_live(self):
        self._live_session += 1
        token = self._live_session
        self._live_pending = None
        self._live_final = False
        self._live_ready = False
        self.live_recognizer = self._make_live_recognizer(
            settings=self.recording_settings,
            on_partial=lambda text: self.events.put(("live_partial", (token, text))),
            on_final=lambda text: self.events.put(("live_final", (token, text))),
            on_error=lambda error: self.events.put(("live_error", (token, str(error)))),
            on_level=lambda value: self._live_level(token, value),
            on_ready=lambda: self.events.put(("live_ready", (token, None))),
        )
        try:
            if not self.live_recognizer.ready():
                if self.recording_settings.get("dictation_mode") == "streaming":
                    raise RuntimeError("The downloaded offline streaming model is missing from the VoiceFlow model folder.")
                if self.recording_settings.get("dictation_mode") == "multilingual":
                    raise RuntimeError("Download the selected Whisper model in Settings before using Hindi + English live phrases. Choose small for better accuracy.")
                raise RuntimeError("Download the live / wake model in AI & controls before using Live typing.")
            # Allow only the actual registered finish shortcut, not arbitrary typing.
            key = self.toggle_label.split("+")[-1].strip().upper()
            allowed = {"F8": 0x77, "F9": 0x78}
            self.live_output = LiveOutput(
                self.target, self.target_focus,
                on_interrupt=lambda reason: self.events.put(("live_interrupted", (token, reason))),
                allowed_keys=(allowed[key],) if key in allowed else (),
            )
            self.live_output.start()
            self.live_recognizer.start(device=self.settings["microphone"])
            self._set_state("listening", "Getting microphone ready…")
            self._hud("Getting microphone ready…", "Wait for Listening, then speak.")
            self.notice.configure(text="Getting live typing ready. Wait for Listening before speaking.", fg=CORAL)
        except Exception as exc:
            self._end_live(str(exc), error=True)

    def _live_level(self, token, value):
        if not self.closed and token == self._live_session and self.live_recognizer is not None:
            self._level(value)

    def _live_event(self, kind, token, value):
        if self.closed or token != self._live_session or self.live_recognizer is None:
            return
        if kind == "live_ready":
            if self.state == "listening":
                self._live_ready = True
                self._recording_started = self._last_voice_at = time.monotonic()
                self.status_label.configure(text="Live typing. Speak naturally.")
                if self.recording_settings.get("dictation_mode") == "streaming":
                    self._hud("Listening · Offline streaming", "Speak naturally. Words appear in the selected field.")
                    self.notice.configure(text="Streaming locally. Keep the cursor in the same field.", fg=CORAL)
                elif self.recording_settings.get("dictation_mode") == "multilingual":
                    self._hud("Listening · Live phrases", "Speak Hindi + English. Short phrases appear after a few seconds.")
                    self.notice.configure(text="Recognizing Hindi + English locally. Phrases appear after brief pauses; keep the cursor in the same place.", fg=CORAL)
                else:
                    self._hud("Listening · Live English", "Release Ctrl and speak. Words appear in your selected field.")
                    self.notice.configure(text="Typing while you speak. Keep the same cursor position; clicks or keyboard input stop live typing.", fg=CORAL)
            return
        if kind in ("live_error", "live_interrupted"):
            self._end_live(f"Live typing stopped: {value} Text already typed stays in your field.", error=True)
            return
        if self._live_final:
            return
        self._live_pending = value
        if kind == "live_final":
            self._live_final = True
            self._set_state("transcribing", "Finishing live typing…")
        self._flush_live()

    def _flush_live(self):
        if self.live_output is None or self._live_pending is None:
            return
        try:
            if not self.live_output.update(self._live_pending):
                return  # Ctrl may still be held. Retry on the next UI tick.
            self._live_pending = None
            if self._live_final:
                self._end_live()
        except Exception as exc:
            self._end_live(f"Live typing stopped: {exc} Text already typed stays in your field.", error=True)

    def _end_live(self, reason="", error=False):
        # Invalidate callbacks before stopping either worker. Never erase visible text.
        self._live_session += 1
        output, recognizer = self.live_output, self.live_recognizer
        self.live_output = self.live_recognizer = None
        self._live_pending = None
        self._live_final = False
        self._live_ready = False
        text = output.text if output is not None else ""
        failures = []
        for resource, method in ((output, "close"), (recognizer, "cancel")):
            if resource is not None:
                try:
                    getattr(resource, method)()
                except Exception as exc:
                    failures.append(str(exc))
        if failures:
            self._live_shutdown_error = "Restart VoiceFlow before dictating again: " + "; ".join(failures)
            reason = self._live_shutdown_error
            error = True
        self.level = 0.0
        self.last_audio = None
        self.target = self.target_focus = 0
        self.last_text = self.last_raw_text = text.strip()
        if self.last_text:
            self.transcript.configure(state="normal")
            self.transcript.delete("1.0", "end")
            self.transcript.insert("1.0", self.last_text)
            self.transcript.configure(state="disabled")
            try:
                if self.recording_settings.get("keep_history", True):
                    self.store.add_history(self.last_text, "local", self.last_raw_text)
            except Exception as exc:
                reason += f" History could not be saved: {exc}"
                error = True
        self._set_state("idle", "Live typing stopped" if reason else "Live text inserted" if text else "No speech detected")
        detail = reason or ("Your words are already in the selected field." if text else "No clear speech was detected. Try again.")
        self.notice.configure(text=detail, fg=CORAL if error else ACCENT)
        self._hud("Live typing stopped" if reason else "Live text inserted" if text else "No speech detected", detail, error, seconds=6 if reason else 2)

    def stop_recording(self):
        if self.state != "listening":
            return
        if self.live_recognizer is not None:
            try:
                self._set_state("transcribing", "Finishing live typing…")
                self.live_recognizer.finish()
            except Exception as exc:
                self._end_live(str(exc), error=True)
            return
        try:
            audio = self.recorder.stop()
            self.level = 0.0
            if not audio:
                raise RuntimeError("No audio was captured. Check your microphone and try again.")
            self.last_audio = audio
            self._transcribe()
        except Exception as exc:
            self._error(exc)

    def _transcribe(self):
        try:
            flow_mode = self.recording_settings.get("dictation_mode") == "flow"
            cloud_speech = self.recording_settings["provider"] == "cloud" and not flow_mode
            key = self._api_key() if cloud_speech or self.recording_settings["cleanup_mode"] == "cloud" else ""
        except Exception as exc:
            if cloud_speech:
                self._error(exc)
                return
            key = ""  # Local speech can still succeed if a cloud-cleanup key is unavailable.
        self.cancelled = False
        self._cancel_event.clear()
        self._set_state("transcribing", "Turning speech into text…")
        self.notice.configure(text="Keep the original text field focused for automatic typing.", fg=MUTED)
        audio, settings = self.last_audio, dict(self.recording_settings)
        session, self.flow_session = self.flow_session, None
        self.recorder.on_audio = None
        def work():
            try:
                language = settings.get("language", "auto")
                if flow_mode:
                    raw, language = session.finish(audio) if session is not None else self.flow.transcribe(audio, settings)
                    if settings.get("keep_recordings"):
                        try:
                            self.store.save_recording(audio, {"language": language, "recognised": raw,
                                                              "live_typed": session.sent if session is not None else "",
                                                              "checks": getattr(session, "_lid_history", [])})
                        except Exception:
                            pass  # troubleshooting copies are optional
                else:
                    raw = self.transcriber.transcribe(audio, settings, key)
                clean, cleanup_error = raw, ""
                # The small local cleanup model is only trusted with English in Flow mode.
                wants_ai = settings["cleanup_mode"] != "off" and not (flow_mode and language != "en")
                if raw and wants_ai and not self._cancel_event.is_set():
                    self.events.put(("cleanup_phase", None))
                    try:
                        if not self._cancel_event.is_set():
                            clean = self.cleaner.cleanup(raw, settings, key)
                    except Exception as exc:
                        cleanup_error = str(exc)
                if raw and not cleanup_error:  # after a failed AI cleanup the untouched original is typed
                    try:
                        clean = polish(clean, settings)
                    except Exception:
                        pass  # Formatting is a convenience; never lose the spoken words to it.
                self.events.put(("transcribed", {"text": clean, "original_text": raw, "cleanup_error": cleanup_error}))
            except Exception as exc:
                self.events.put(("transcription_error", str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def retry(self):
        if self.state == "idle" and self.last_audio:
            # Retry has no destination. The insert-last shortcut chooses a fresh field.
            self.target = self.target_focus = 0
            self.recording_settings = dict(self.settings)
            self._transcribe()

    def cancel(self):
        self._cancel_event.set()
        self._drop_flow()
        if self.live_recognizer is not None:
            self._end_live("Live typing stopped. Text already typed stays in your field.")
            return
        if self.state == "listening":
            self.recorder.cancel()
            self.last_audio = None
            self.level = 0.0
            self._set_state("idle", "Recording cancelled")
            self.notice.configure(text="Recording discarded. Nothing was typed.", fg=MUTED)
            self._hud("Recording cancelled", seconds=2)
        elif self.state == "transcribing":
            self.cancelled = True
            self.last_audio = None
            self.status_label.configure(text="Cancelled. Finishing current request…")
            self.notice.configure(text="The result will be discarded. Nothing will be typed.", fg=MUTED)
            self.cancel_btn.configure(state="disabled")
            self._hud("Cancelled", "Finishing the request; its result will be discarded.")

    def _complete(self, text, original_text="", cleanup_error=""):
        if self.cancelled:
            self._close_flow_output()
            self._set_state("idle", "Ready when you are")
            return
        if not text.strip() or not self.target:
            self._close_flow_output()
        self.last_audio = None
        self.last_text = text.strip()
        self.last_raw_text = original_text.strip() or self.last_text
        self._set_state("idle", "Your words are ready" if self.last_text else "No speech detected")
        if not self.last_text:
            self.notice.configure(text="No clear speech was detected. Check the microphone and try again.", fg=MUTED)
            self._hud("No clear speech detected", "Check your microphone and try again.", seconds=5)
            return
        self.transcript.configure(state="normal")
        self.transcript.delete("1.0", "end")
        self.transcript.insert("1.0", self.last_text)
        self.transcript.configure(state="disabled")
        storage_error = ""
        try:
            if self.recording_settings.get("keep_history", True):
                provider = "local" if self.recording_settings.get("dictation_mode") == "flow" else self.recording_settings["provider"]
                self.store.add_history(self.last_text, provider, self.last_raw_text)
        except Exception as exc:
            storage_error = f" History could not be saved: {exc}"
        if self.target:
            try:
                typed = self.last_text
                if (self.recording_settings.get("dictation_mode") == "flow" and self.recording_settings.get("trailing_space", True)
                        and not typed.endswith(("\n", " "))):
                    typed += " "  # the next dictation continues the same paragraph
                if self.flow_output is not None:
                    # Words are already on screen: replace them with the corrected text.
                    self._flow_pending = None
                    self._flow_closing = typed
                    self._flush_flow()
                    self.notice.configure(text="Text typed while you spoke, then corrected." + storage_error, fg=ACCENT)
                    self.target = self.target_focus = 0
                    return
                windows.type_text(typed, self.target, self.target_focus)
                self.notice.configure(text="Text inserted in your app." + storage_error, fg=ACCENT)
                if cleanup_error:
                    self.notice.configure(text=f"Original transcript inserted. AI cleanup was unavailable: {cleanup_error}", fg=CORAL)
                    self._hud("Original transcript inserted", "AI cleanup was unavailable. Check AI & controls for details.", True, seconds=7)
                    self.intelligence_status.configure(text=cleanup_error, fg=CORAL)
                else:
                    self._hud("Text inserted", seconds=1.5)
            except Exception as exc:
                hint = f"Check your text field; {self.insert_label} inserts the full transcript." if self.insert_label else "Check your field, then open History from the tray."
                self.notice.configure(text=f"Transcript ready; automatic typing stopped: {exc} {hint}" + storage_error, fg=CORAL)
                self._hud("Your transcript is ready", hint, True, seconds=10)
        else:
            hint = f"Click your text field, then {self.insert_label} to insert." if self.insert_label else "Open History to recover your transcript."
            self.notice.configure(text=hint + storage_error, fg=ACCENT)
            self._hud("Your transcript is ready", hint, seconds=8)
        self.target = self.target_focus = 0

    def _error(self, error):
        self.level = 0.0
        self._drop_flow()
        self._set_state("idle", "Let's try that again")
        self.notice.configure(text=str(error), fg=CORAL)
        self._hud("Dictation needs attention", str(error), True, seconds=10)

    def _poll(self):
        if self.closed:
            return
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind in ("live_ready", "live_partial", "live_final", "live_error", "live_interrupted"):
                    self._live_event(kind, *value)
                elif kind == "flow_partial":
                    if value[0] == self._flow_token and self.flow_output is not None and self._flow_closing is None:
                        self._flow_pending = value[1]
                        self._flush_flow()
                elif kind == "flow_interrupted":
                    if value[0] == self._flow_token and self.flow_output is not None:
                        closing = self._flow_closing is not None
                        self.cancel()
                        self._close_flow_output()
                        self.notice.configure(text=f"Dictation stopped: {value[1]} Words already typed stay in your field.", fg=CORAL)
                        if not closing:
                            self._hud("Dictation stopped", "You clicked or typed. Words already typed were kept.", True, seconds=5)
                elif kind == "language":
                    self.set_language(value)
                elif kind == "toggle":
                    self.toggle(True, value)
                elif kind == "ctrl_hold":
                    # A long hold starts once. Releasing Ctrl never finishes a recording.
                    if self.settings["hold_ctrl"] and not self.ctrl_hold_error and self.state == "idle":
                        self.toggle(True, value)
                        if self.state == "listening":
                            self._auto_finish = True
                            self._hold_started = True
                            if self.live_recognizer is None:
                                pause = self.settings.get("pause_seconds", 2.2)
                                self._hud("Listening…", f"Speak freely. Ends after {pause:g} s of silence, or press {self.toggle_label}.")
                                self.notice.configure(text="Release Ctrl and speak. After a pause, your words go into the selected field.", fg=CORAL)
                elif kind == "wake":
                    if self.settings["wake_enabled"] and self.state == "idle":
                        self.toggle(True, value)
                        if self.state == "listening":
                            self._auto_finish = True
                        else:
                            self.after(1200, self._sync_wake)
                elif kind == "wake_toggle":
                    self.toggle_wake()
                elif kind == "wake_error":
                    self.settings["wake_enabled"] = False
                    self.wake_var.set(False)
                    self.wake_status.configure(text=value, fg=CORAL)
                    self._update_tray()
                    self._hud("Wake listening paused", value, True, seconds=8)
                elif kind == "cancel":
                    self.cancel()
                elif kind == "insert":
                    self.insert_last(value)
                elif kind in ("settings", "history"):
                    self.show_window(value or kind)
                elif kind == "quit":
                    self._quit()
                    return
                elif kind == "limit" and self.state == "listening":
                    self.stop_recording()
                elif kind == "transcribed":
                    self._complete(**value) if isinstance(value, dict) else self._complete(value)
                elif kind == "cleanup_phase":
                    if not self.cancelled:
                        self.status_label.configure(text="Polishing your words…")
                        self._hud("Polishing your words…", "Fixing punctuation and grammar while keeping your meaning.")
                elif kind == "resource_progress":
                    resource, message = value
                    self._resource_label(resource).configure(text=message, fg=MUTED)
                elif kind == "resource_ready":
                    self._set_state("idle", "Ready when you are")
                    self._resource_label(value).configure(text="Ready. Choose your settings and save below.", fg=ACCENT)
                    if value == "flow":
                        self._flow_status()
                        self._ready_message()
                elif kind == "resource_error":
                    resource, message = value
                    self._set_state("idle", "Setup needs attention")
                    self._resource_label(resource).configure(text=message, fg=CORAL)
                elif kind == "transcription_error":
                    if self.cancelled:
                        self._set_state("idle", "Recording cancelled")
                    else:
                        self._error(value)
                elif kind == "model_progress":
                    self.model_status.configure(text=value, fg=MUTED)
                elif kind == "model_ready":
                    self._set_state("idle", "Ready when you are")
                    self.model_status.configure(text=f"{value} is ready for offline dictation.", fg=ACCENT)
                    self.settings_status.configure(text="Model ready. Save settings to use your selection.", fg=ACCENT)
                    self._ready_message()
                elif kind == "model_error":
                    self._set_state("idle", "Model download needs attention")
                    self.model_status.configure(text=value, fg=CORAL)
                elif kind == "mics":
                    self.mics = {"System default": None}
                    for device in value:
                        self.mics[f'{device["id"]}: {device["name"]}'] = device["id"]
                    self.mic_combo.configure(values=list(self.mics))
                    self.mic_var.set(next((name for name, ident in self.mics.items() if ident == self.settings["microphone"]), "System default"))
                elif kind == "mic_error":
                    self.settings_status.configure(text=f"Microphone discovery: {value}", fg=CORAL)
        except queue.Empty:
            pass
        self.after(60, self._poll)

    def _animate(self):
        if self.closed:
            return
        self._flush_live()
        self._flush_flow()
        if self.state == "listening" and self._auto_finish and (self.live_recognizer is None or self._live_ready):
            now = time.monotonic()
            if self._hold_started and windows.ctrl_down():
                # Still holding Ctrl: keep listening however long the pause; timing starts on release.
                self._last_voice_at = self._recording_started = now
            if self._speech_seen and now - self._last_voice_at >= self.recording_settings.get("pause_seconds", 2.2):
                self.stop_recording()
            elif not self._speech_seen and now - self._recording_started >= 8:
                self.cancel()
                self._hud("No speech detected", "Try speaking closer to the microphone.", seconds=5)
        self.wave.delete("all")
        width = self.wave.winfo_width()
        for i in range(49):
            x = width / 2 + (i - 24) * 11
            envelope = max(0.1, 1 - abs(i - 24) / 27)
            motion = abs(math.sin(time.monotonic() * 6 + i * 0.71))
            level = min(1, self.level * 7) if self.state == "listening" else 0
            height = 4 + envelope * (9 + level * 60 * motion)
            self.wave.create_line(x, 41 - height / 2, x, 41 + height / 2, fill=CORAL if self.state == "listening" else ACCENT if self.state == "transcribing" else "#596846", width=4, capstyle="round")
        duration = (self.live_recognizer or self.recorder).duration if self.state == "listening" else 0
        self.timer_label.configure(text=f"{int(duration)//60:02}:{int(duration)%60:02}  /  05:00")
        if self.indicator:
            self.indicator.level(min(1, self.level * 7) if self.state == "listening" else 0)
        self.after(80, self._animate)

    def prepare_model(self):
        if self.state != "idle":
            return
        model = self.model_var.get()
        self.wake.stop()
        self._set_state("preparing", "Preparing your local engine…")
        self.model_status.configure(text="Downloading model files. This can take a few minutes.", fg=MUTED)
        def work():
            try:
                self.transcriber.prepare_local(model, lambda msg: self.events.put(("model_progress", msg)))
                self.events.put(("model_ready", model))
            except Exception as exc:
                self.events.put(("model_error", str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def prepare_resource(self, resource):
        if self.state != "idle":
            return
        self.wake.stop()
        self._set_state("preparing", "Preparing your local AI…" if resource == "cleanup" else "Preparing Flow models…" if resource == "flow" else "Preparing wake-phrase listening…")
        def work():
            progress = lambda message: self.events.put(("resource_progress", (resource, message)))
            try:
                if resource == "cleanup":
                    self.cleaner.prepare_local(progress)
                elif resource == "flow":
                    self.flow.prepare(self.settings, progress, self.transcriber)
                else:
                    self.wake.prepare(progress)
                self.events.put(("resource_ready", resource))
            except Exception as exc:
                self.events.put(("resource_error", (resource, str(exc))))
        threading.Thread(target=work, daemon=True).start()

    def save_intelligence(self):
        if self.state != "idle":
            self.intelligence_status.configure(text="Finish dictation or setup before changing these settings.", fg=CORAL)
            return
        try:
            mode = CLEANUP_MODES[self.cleanup_var.get()]
            if mode == "local" and not self.cleaner.local_ready():
                raise ValueError("Download local AI before enabling it.")
            if mode == "cloud" and not self._api_key():
                raise ValueError("Save your OpenAI API key in Settings first.")
            if self.wake_var.get() and not self.wake.ready():
                raise ValueError("Download the wake-phrase model before enabling it.")
            model = self.cleanup_model_var.get().strip()
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", model):
                raise ValueError("Enter a valid cloud cleanup model name.")
            old_key = self.settings["toggle_key"]
            settings = dict(self.settings, cleanup_mode=mode, cleanup_cloud_model=model, vocabulary=self.vocabulary_var.get().strip(), toggle_key=self.toggle_var.get(), hold_ctrl=self.hold_ctrl_var.get(), floating_mic=self.floating_var.get(), wake_enabled=self.wake_var.get(), auto_stop=self.auto_stop_var.get())
            self.wake.stop()
            self.store.save_settings(settings)
            self.settings = self.store.load_settings()
            if old_key != self.settings["toggle_key"]:
                self._start_hotkeys()
            self._apply_controls()
            self._update_tray()
            self.intelligence_status.configure(text=self.ctrl_hold_error or "Saved. " + self._activation_hint(), fg=CORAL if self.ctrl_hold_error else ACCENT)
        except Exception as exc:
            self.intelligence_status.configure(text=str(exc), fg=CORAL)

    def _api_key(self):
        return self.store.load_api_key() or os.environ.get("OPENAI_API_KEY", "")

    def _key_status(self):
        try:
            status = "Key available. Leave blank to keep it." if self._api_key() else "No API key saved yet."
        except Exception:
            status = "Saved key unavailable. Enter it again."
        self.key_status.configure(text=status)

    def save_settings(self):
        if self.state != "idle":
            self.settings_status.configure(text="Finish the current operation before changing settings.", fg=CORAL)
            return
        try:
            settings = dict(self.settings, dictation_mode=DICTATION_MODES[self.dictation_mode_var.get()], provider=self.provider_var.get(), local_model=self.model_var.get(), cloud_model=self.cloud_model_var.get().strip(), language=LANGUAGES[self.language_var.get()], microphone=self.mics.get(self.mic_var.get()), auto_type=True, keep_history=self.history_var.get(),
                            auto_languages=self.auto_languages_var.get(), autostart=self.autostart_var.get())
            if settings["dictation_mode"] == "flow":
                self.flow.missing(settings)  # raises a clear message for an unsupported language
            if settings["autostart"] != self.settings["autostart"]:
                autostart.set_enabled(settings["autostart"])
            if settings["dictation_mode"] == "live" and settings["language"] not in ("auto", "en"):
                raise ValueError("Live typing currently supports English. Choose English or Automatic, or select Polished mode.")
            if not settings["cloud_model"]:
                raise ValueError("Enter a cloud transcription model name.")
            if self.key_var.get().strip():
                self.store.save_api_key(self.key_var.get().strip())
                self.key_var.set("")
            self.store.save_settings(settings)
            self.settings = self.store.load_settings()
            self.wake.stop()
            self._sync_wake()
            self._key_status()
            self._ready_message()
            self.auto_languages_var.set(self.settings["auto_languages"])
            self._flow_status()
            if self.settings.get("dictation_mode") == "flow":
                snapshot, engine = dict(self.settings), self.flow  # never capture the Tk app in a worker
                threading.Thread(target=lambda: engine.ready(snapshot) and engine.warmup(snapshot), daemon=True,
                                 name="VoiceFlow flow warmup").start()
            if self.settings.get("dictation_mode") in ("live", "multilingual", "streaming"):
                self._make_live_recognizer(on_partial=lambda _text: None, on_final=lambda _text: None,
                                          on_error=lambda _error: None).warmup()
            self.settings_status.configure(text="Settings saved." + (" Existing history stays until you clear it." if not settings["keep_history"] else ""), fg=ACCENT)
        except Exception as exc:
            self.settings_status.configure(text=str(exc), fg=CORAL)

    def remove_key(self):
        try:
            self.store.save_api_key("")
            self.key_var.set("")
            self._key_status()
            self.settings_status.configure(text="Saved API key removed." + (" An environment key is still available." if os.environ.get("OPENAI_API_KEY") else ""), fg=ACCENT)
        except Exception as exc:
            self.settings_status.configure(text=str(exc), fg=CORAL)

    def refresh_mics(self):
        def work():
            try:
                self.events.put(("mics", list_microphones()))
            except Exception as exc:
                self.events.put(("mic_error", str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def copy_text(self):
        if self.last_text:
            self.clipboard_clear()
            self.clipboard_append(self.last_text)
            self.notice.configure(text="Copied to clipboard. Paste wherever you need it.", fg=ACCENT)

    def refresh_history(self):
        from datetime import datetime
        self.history_items = self.store.load_history()
        self.history_list.delete(0, "end")
        for item in self.history_items:
            try:
                date = datetime.fromisoformat(item["created_at"]).astimezone().strftime("%d %b %H:%M")
            except ValueError:
                date = item["created_at"][:16].replace("T", " ")
            self.history_list.insert("end", f'  {date}  ·  {item["provider"]}    {item["text"].replace(chr(10), " ")[:72]}')
        self.history_detail.configure(state="normal")
        self.history_detail.delete("1.0", "end")
        self.history_detail.insert("1.0", "Select a transcript to read it." if self.history_items else "A fresh start. Your saved transcripts will appear here.")
        self.history_detail.configure(state="disabled")

    def select_history(self, _event=None):
        selected = self.history_list.curselection()
        if selected:
            self.history_detail.configure(state="normal")
            self.history_detail.delete("1.0", "end")
            item = self.history_items[selected[0]]
            display = item["text"]
            if item.get("original_text"):
                display += "\n\nOriginal dictation:\n" + item["original_text"]
            self.history_detail.insert("1.0", display)
            self.history_detail.configure(state="disabled")

    def copy_history(self):
        selected = self.history_list.curselection()
        if selected:
            self.clipboard_clear()
            self.clipboard_append(self.history_items[selected[0]]["text"])

    def clear_history(self):
        self.store.clear_history()
        self.refresh_history()

    def _close(self):
        if MAC:
            self.hide_window()
            return
        if self.tray:
            self.hide_window()
        else:
            self._quit()

    def _quit(self):
        if self.closed:
            return
        self.closed = True
        self._live_session += 1
        self.cancelled = True
        self._cancel_event.set()
        for resource, method in ((self.live_output, "close"), (self.live_recognizer, "cancel"), (self.ctrl_hold, "stop"), (self.wake, "stop"), (self.recorder, "cancel"),
                                 (self.hotkeys, "stop"), (self.tray, "stop"),
                                 (self.indicator, "destroy"), (self.floating_mic, "destroy"),
                                 (self.cleaner, "close")):
            if resource is not None:
                try:
                    getattr(resource, method)()
                except Exception:
                    pass
        self.destroy()
