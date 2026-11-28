# Current Windows mode: Flow (offline, six languages)

This PC now uses **Flow · fast + accurate · types when you finish**. You speak, you pause, and the tidy text is typed into your field in one go, the way Wispr Flow works. English, Hindi, Tamil, Telugu, Kannada and Malayalam are all recognized on this PC: no API key, no per-minute charge, no audio upload. Leave Spoken language on Automatic; you never have to choose.

**Typing while you speak (new):** with *Type while I speak, then autocorrect when I pause* switched on (Words & flow; it is on for this PC), your words appear in the field as you say them, about every half second, so you can see whether you were heard correctly. When you pause, the text is corrected in place: fillers, capitals, dictionary, snippets and spoken commands are applied and the last word is completed.

- Leave **Spoken language** on **Automatic**: you never have to choose. A local Whisper model names the language from your voice in the background.
- **Fixed 28 Nov:** Indian-accented English and Telugu/Kannada speech were being written in Hindi (Devanagari) letters, sometimes even Greek. Cause: the English + Hindi model was left to guess the language itself. It is now always told which language to write, and Whisper (which named Indian-accented English correctly in 14 of 14 test clips) makes that choice.
- English: words appear about 2 seconds after you begin.
- Hindi: about 3 to 5 seconds after you begin.
- Tamil, Telugu, Kannada, Malayalam: live once two language checks in a row agree (usually 4 to 6 seconds in); if they do not agree, the sentence is typed in one go when you pause. Text in these scripts is never typed on a guess, because it cannot be erased afterwards.
- Selecting one language (tray icon → Spoken language) is optional and only makes the first words appear sooner.
- English on screen can be rewritten by the final correction. Hindi, Tamil and Telugu words already on screen are never erased (Backspace is unreliable for those scripts), so the correction only adds what is missing.
- Clicking elsewhere or pressing a key while you dictate stops the dictation; words already typed stay. New lines appear only at the final correction, never as an Enter key.

**How to use it:** click your text field, hold **Ctrl** alone (1.2 seconds on this PC) until the **Listening** pill appears, and speak. You can keep holding Ctrl while you talk (it never stops while Ctrl is held) or let go and keep talking. It finishes after **3 seconds of silence** once Ctrl is released, or when you press F9. The silence detector follows your microphone's own background level, so soft speech is not mistaken for silence. F9 also starts and stops. Both timings are adjustable in **Words & flow**.

**What Flow does**

- **English and Hindi** are decoded by the local Nemotron streaming model while you speak, so the text is ready almost as soon as you stop.
- **Tamil and Telugu** use AI4Bharat IndicConformer models (about 130 MB each) that decode a sentence in under a second.
- With **Spoken language = Automatic**, a local Whisper model (small) only decides which language you spoke; it never writes the text. Limit the choice in **Settings → Automatic picks between** (default `en, hi, ta, te`), or pick one language to skip the check and get the fastest result.
- **Tidy speech** removes um / uh and stutters and fixes capitals and spacing. **Spoken commands**: new line, new paragraph, bullet point, comma, full stop, question mark, exclamation mark, and *scratch that* (removes the sentence before it).
- **Personal dictionary** (`ener core => EnerCore`) and **snippets** (`sign off => Regards,\nShabarish`) are on the **Words & flow** page. They also work on Hindi, Tamil and Telugu text.
- The **pill** shows a live waveform while listening and never takes focus from your app.
- **Start VoiceFlow when I sign in to Windows** is in Settings (it is switched on for this PC).

**What was measured (27 Nov 2026, this laptop on battery)**: 16 public FLEURS test clips (4 per language, read speech by other speakers) plus 2 project recordings, played at real-time pace. The language was chosen correctly 18 of 18 times. Character error rate averaged about 8% English (mostly numbers written as words), 3% Hindi, under 1% Telugu and about 3% Tamil on the clips with a clean reference. Text was ready 0.6 seconds after the pause on average (worst case 1.9 seconds). Details are in `dist/validation.json`.

**Honest limits**

- This has **not** been tested with your own voice, your microphone, or sentences that mix two languages. Read speech is easier than natural speech, so expect more errors than the numbers above.
- Tamil and Telugu come out **without punctuation**, and English words spoken inside Tamil or Telugu are written in that script.
- Numbers are written as words ("twenty five").
- Flow mode supports these four languages only. For any other language use Polished mode (Whisper).
- Whisper large-v3-turbo is downloaded and selectable for Polished mode, but it needed about 25 seconds for a 10-second clip on this laptop, so Flow does not use it.
- Optional AI rewriting (AI & controls) is off. In Flow it applies to English only.

The Flow models live under `%LOCALAPPDATA%/VoiceFlow/models` (about 650 MB for English + Hindi, 130 MB each for Tamil and Telugu). On another PC, open **Words & flow → Download Flow language models** once. Sources: Nemotron via sherpa-onnx (https://k2-fsa.github.io/sherpa/onnx/nemo/nemotron-streaming.html); IndicConformer by AI4Bharat (MIT), community sherpa-onnx exports pinned by revision and SHA-256 in `voiceflow/flow.py`. The older Live streaming, Live phrases, Live typing and Polished modes remain available in **Settings → Typing style**; the sections below describe them.

# VoiceFlow

A Windows dictation app that runs in the background and types into your selected text field. **Live phrases** recognizes Hindi and English in short chunks using local Whisper. Faster **Live typing** is an English-only option. **Polished dictation** processes the whole recording after you finish, with local or cloud speech recognition and optional AI cleanup.

VoiceFlow is an independent app inspired by Wispr Flow's dictation workflow. It is not affiliated with Wispr Flow or a complete feature-for-feature copy.

Android phone/tablet, iPhone/iPad, and Mac clients are developed under [platforms](platforms/README.md). See that page for their separate build and validation status. The instructions below describe the existing Windows app.

## Start talking

1. Double-click **launch.cmd**. VoiceFlow runs in the system tray beside the Windows clock.
2. Click the text field where you want to write.
3. Hold **Ctrl by itself for more than two seconds**, then release it. Wait for **Listening** before speaking; **Getting microphone ready…** means it is still starting.
4. Speak in short phrases. In **Live phrases**, recognized chunks appear after processing; keep the field focused. Pause for about **2.2 seconds** to finish, or press **F9**, then let any pending phrase finish. In **Polished** mode, that pause starts processing the whole recording and any enabled AI cleanup.

The optional **Live phrases · Hindi + English** mode uses local **Whisper small**. It aims to write Hindi in Devanagari and English in Latin letters; recognition, script choice, and names can still be wrong. Review the result.

Change modes in **Settings → Typing style**, then save. Choose **Live phrases · Hindi + English**, **Live typing · English · on this PC**, or **Polished dictation · local or cloud**. The faster English-only mode requires **English** or **Automatic** as its language and does not recognize Hindi. New profiles default to Polished.

The long Ctrl hold starts dictation once; you do not keep holding the key while talking. Releasing Ctrl does not stop the recording or submit text. A short Ctrl press does nothing to dictation, and normal combinations such as Ctrl+C and Ctrl+V remain unchanged. The Ctrl-hold option is enabled by default and can be switched off in **AI & controls**.

You can also start with **F9** or the floating microphone, then wait for Listening and speak. The floating button keeps your text field focused. F9 or the microphone button can stop an active recording manually.

With wake mode enabled, say **“Hey VoiceFlow”**, pause until **Listening** appears, then dictate your sentence. Wait for Listening before starting the sentence so its beginning is recorded. Wake dictation finishes after your pause.

**Whisper small** is already prepared on this PC for Live phrases and local Polished dictation. The **Qwen2.5 1.5B** cleanup model is ready for Polished mode. The small English **Vosk model** supports the optional faster English-only mode and wake detection. Local modes need no API key. Wake mode is enabled here at your request; it is optional and can be turned off at any time.

| Action | Default | Fallback if occupied |
| --- | --- | --- |
| Start / stop manually | F9 | F8, then Ctrl + Alt + F9 |
| Cancel | Ctrl + Alt + Escape | Ctrl + Alt + F10 |
| Insert last transcript | Ctrl + Alt + V | Ctrl + Alt + F8 |

The tray menu shows the actual registered shortcuts. **AI & controls** lets you choose another start/stop key. Automatic finish can be turned off for F9/button dictation; Ctrl-hold and wake-phrase dictation always finish after a pause. Recordings with no detected speech cancel after eight seconds when automatic finish is active.

## Background controls

Right-click the tray icon for **Open settings**, **History**, wake listening controls, the active shortcuts, and **Quit VoiceFlow**. The icon may be inside the hidden-icons arrow near the clock.

Closing the window or selecting **Run in background** keeps dictation running. **Quit VoiceFlow** stops the app, microphone, and local AI helper. Launching the app again while it is running opens its existing Settings window. Automatic startup with Windows is not implemented yet; launch it after signing in.

In either **live mode**, clicking, typing, or changing focus stops dictation. Cancelling also stops further typing. Words already inserted stay in the field; edit them there. Live phrases appends recognized chunks; faster English-only Live typing can revise recent words. Keep the cursor in place until you finish. Insert last transcript inserts the full text again; use it only where you want another copy.

In **Polished** mode, if you changed focus before insertion, click the intended field and use **Insert last transcript**. This inserts the latest completed transcript from the current app session without another recording. Check for partial text first if insertion stopped midway. After a transcription failure, **Retry audio** reprocesses the recording in memory; then use Insert last transcript in your chosen field. Retry never reuses an old destination automatically. Live mode has no audio retry.

## Speech and AI settings

**Settings** controls typing style, speech recognition, microphone, language, history, and the OpenAI key. **AI & controls** controls cleanup, vocabulary hints, the Ctrl-hold option, shortcut choice, the floating microphone, automatic finish, and wake listening. Save changes on the relevant page.

**Live phrases uses the selected local Whisper model** and spoken-language setting. It supports Hindi and English, with recognized phrases appended rather than rewritten after insertion. Use short phrases and allow several seconds for processing. The delay depends on your CPU, model, and speech; it is not instant word-by-word typing. Names and specialist-word hints can help, but there is no guarantee of correct words or script.

**Faster Live typing uses the small English-only Vosk model.** It can update more frequently, but may produce more recognition errors and cannot handle Hindi. It bypasses Whisper and vocabulary hints.

Both live modes process audio locally and skip AI cleanup and cloud transcription, regardless of saved cloud preferences. Choose Polished when you want whole-recording processing and optional cleanup.

| Feature | Local | Cloud |
| --- | --- | --- |
| Live phrases · Hindi + English | Short phrases processed by the selected local Whisper model | Not used |
| Faster Live typing · English only | Streaming Vosk recognition on this PC | Not used |
| Polished speech recognition | Whisper tiny, base, or small on your CPU | Recorded dictation is sent to OpenAI; default model `gpt-transcribe` |
| Polished AI text cleanup | Qwen2.5 1.5B on your CPU; about 1.2 GB download with runtime | Transcript text is sent to OpenAI; default model `gpt-6.1-terra` |
| Wake phrase | Vosk English model, about 40 MB; always processed on this PC | No cloud wake detection |

In Polished mode, AI cleanup can also be **Off** to keep the recognizer's original wording. Local speech and cloud cleanup can be selected separately: local speech alone does not keep text private if you explicitly enable cloud cleanup. Cloud features use the same saved API key and may incur API charges. No real cloud request has been tested with your account.

For Live phrases and Polished mode, add names, product names, and specialist terms under **Names and specialist words** to help recognition. Cleanup aims to improve punctuation, capitalization, and readability while preserving your meaning. It cannot recover words the microphone did not capture, and neither recognition nor AI cleanup guarantees perfect accuracy.

If cleanup fails, VoiceFlow keeps and types the original transcript and shows a warning. When cleanup changes the text and history is enabled, **History** also preserves the original under **Original dictation**.

## Microphone and data

- With wake mode **off**, the microphone is used only for a dictation you start. With wake mode **on**, it stays active while idle to listen locally for “Hey VoiceFlow.” This continuous listening is opt-in; turn it off in the tray or **AI & controls**.
- Ambient wake-listening audio is neither saved nor sent to a server. The wake stream closes before dictation recording starts. Wait for Listening before speaking your message.
- Live audio is processed in memory on this PC and is never uploaded. It is saved only if you tick **Keep my last 20 dictations** on the Words & flow page (off by default; the newest 20 are kept under `%LOCALAPPDATA%\VoiceFlow\recordings`). Polished audio is also held in memory, including audio available for Retry; only explicitly selected cloud speech uploads that dictation recording.
- Optional local history keeps up to 100 transcripts. You can disable history and clear previous entries.
- Settings, history, and downloaded models are under `%LOCALAPPDATA%\VoiceFlow`. The API key is encrypted with Windows DPAPI for your account. An existing `OPENAI_API_KEY` environment variable is also supported; deleting the saved key does not delete that variable.
- The local cleanup engine is an app-owned, authenticated helper bound to localhost. It runs on this PC and is stopped when VoiceFlow quits. Local modes never silently switch to cloud.
- Automatic typing uses Unicode keyboard input and leaves the clipboard unchanged. Copy is available when a destination rejects simulated input.

## Installation and development

Use Windows 10 or 11, a microphone, and 64-bit Python with tkinter. Python 3.14 is the development environment. First launch creates an isolated `.venv`; dependencies are not installed into system Python. Setup uses `requirements.lock.txt` when present.

On another PC, download a Whisper model in **Settings** before using Live phrases or local Polished dictation; small is the model used here. Use **Download live / wake model** in **AI & controls** for faster English-only Live typing or wake detection. Download local AI in **AI & controls** if you want Polished cleanup. Downloads require internet; prepared local models work offline. The default local setup needs no GPU, separately installed FFmpeg, or C/C++ compiler. Setup permits the small pure-Python `srt` dependency to build from source while using binary wheels for native dependencies.

Run setup explicitly if needed:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
```

The execution-policy option applies only to that setup process. Pass `-PythonExe` with a full Python path to select a specific installation.

```powershell
.\.venv\Scripts\python.exe -m voiceflow
.\.venv\Scripts\python.exe -m voiceflow --settings
.\.venv\Scripts\python.exe -m voiceflow --quit
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## If something needs attention

**No app window:** Startup is hidden. Open it from the tray or run launch.cmd again. Startup failures are logged in `%LOCALAPPDATA%\VoiceFlow\app.log`.

**No microphone or wake response:** Check Windows microphone permission for desktop apps and the selected input. Confirm wake mode is enabled and its model is ready. Say the full wake phrase, then wait for Listening. F9 and the floating button remain available.

**Ctrl hold does not start:** Enable the Ctrl-hold option in AI & controls, click your destination field, and hold only Ctrl for more than two seconds. Do not press another key during that hold. Release Ctrl, wait for Listening, then speak. F9 and the floating button remain available.

**Dictation ends too early:** Start with F9 or the floating button and turn off automatic finish in AI & controls, then stop manually with the key or button. Ctrl-hold and wake-phrase dictation always use automatic finish.

**Live typing stopped:** Clicking, pressing a typing/navigation key, or changing focus stops live output. Existing words remain. Finish editing, click the intended field, and start a new dictation. F9 remains available to finish without editing.

**Nothing was typed:** Wait for Listening before speaking and keep the intended field focused. In Polished mode, also wait for recognition and cleanup; use Insert last transcript if focus changed before insertion. Some elevated apps, games, and remote sessions reject simulated input; use Copy in those cases. Browser fields can share a native control, so every focus change cannot be detected.

**Live phrases feels slow:** Speak in shorter phrases and allow the local model to process them. F9 finishes capture while pending recognition completes. A smaller Whisper model can be faster but may lose accuracy; the optional faster Live typing mode is English-only.

**Local AI is slow:** CPU performance and message length affect processing time. Try a shorter message or turn cleanup Off. A smaller speech model can also reduce recognition time.

**Cloud error:** Check the saved key, account permissions/billing, model setting, and internet connection. A ChatGPT login does not provide an API key automatically. Cloud speech follows the [OpenAI transcription API](https://developers.openai.com/api/docs/guides/speech-to-text); local recognition uses [faster-whisper](https://github.com/SYSTRAN/faster-whisper).

Live phrases appends recognized chunks; faster English-only Live typing updates words more frequently. Polished mode inserts text after recording and processing. Review the result before sending it or running a command; VoiceFlow does not submit it for you. Automated tests do not establish recognition quality for every speaker or compatibility with every destination app.
