# VoiceFlow for Android

A native Android app and voice keyboard for phones and tablets. The keyboard inserts dictation directly into the field where recording started. It also includes an English QWERTY keyboard, symbols, shift, backspace, a literal line-break key, and a keyboard switcher.

## Build

Toolchain: Android Gradle Plugin **8.9.2**, Gradle **8.11.1**, Kotlin **2.2.0**, JDK **17 or compatible newer JDK**, Android platform/build tools **35 / 35.0.0**. Minimum Android version: **8.0 / API 26**. Target: **API 35**. Kotlin 2.2.0 is used because its supported AGP range includes 8.9; Kotlin 2.1.20's fully supported range ends at AGP 8.7.2.

Set `ANDROID_HOME` to your Android SDK, or put its escaped path in an untracked `local.properties` as `sdk.dir=...`. From this directory:

```powershell
.\gradlew.bat :app:assembleDebug :app:testDebugUnitTest :app:lintDebug
```

On macOS/Linux, use `./gradlew` instead. The debug APK is `app/build/outputs/apk/debug/app-debug.apk`. It is a personal debug build, not a Play Store release. No publishing or signing account is configured. A release build needs your own signing configuration; never commit its key or passwords.

## Install and enable

1. Transfer the APK to your Android phone or tablet and open it. Android may ask you to allow installation from the browser or file manager used to open it. Alternatively, use `adb install -r app/build/outputs/apk/debug/app-debug.apk` with your own USB-debugging device.
2. Open **VoiceFlow**. Tap **Allow microphone**. VoiceFlow only requests permission here; it does not start recording in the setup screen.
3. Tap **Enable VoiceFlow keyboard**, enable it in Android's keyboard settings, then return and tap **Choose your keyboard**. Android displays its standard privacy warning for any third-party keyboard.
4. Choose on-device or cloud speech, optionally enable AI cleanup, then **Save preferences**.
5. Tap a writing field, select VoiceFlow, and tap **Speak**. Speak a sentence and pause, or tap **Finish**. The words are inserted without pressing Send, Search, Go, or Enter.

Use **×** to cancel, **◎** to choose another keyboard, and **⚙** for settings. In a multiline field, **↵** inserts a literal line break with `commitText`; it never invokes an editor action. In a single-line field, that key hides the keyboard.

## Speech and cleanup choices

- **On-device** uses only Android's explicit `createOnDeviceSpeechRecognizer`, available starting at Android 12/API 31. The phone must expose an on-device recognition service and have the selected language supported/downloaded. Availability of the service does not guarantee every language is installed. VoiceFlow shows a clear error when unsupported and **never falls back to a cloud recognizer**. Automatic language uses the device's default language in this mode. No audio file is saved by VoiceFlow in this mode; the operating system's speech service controls its internal processing.
- **OpenAI cloud** records an AAC/M4A file in private cache and sends it directly to the fixed HTTPS OpenAI transcription endpoint using your personal API key. It stops after approximately 2.3 seconds of quiet after speech, at 2 minutes, or when you tap Finish. Eight seconds without detected speech cancels. Noise detection is amplitude-based, so noisy rooms or very quiet microphones may need the Finish button. Cloud automatic language uses model detection. Model names are editable; availability depends on the API account. API billing is separate from ChatGPT subscriptions.
- **AI cleanup off** inserts the transcript directly.
- **AI cleanup on** sends dictation text to OpenAI even if recognition was on-device. It asks for minimal edits and rejects edits with changed numeric notation/negation, excessive content changes, or commentary. If cleanup fails or is rejected, original wording is inserted. These conservative checks are safeguards, not proof that every name or sentence is unchanged; read consequential text before sending. Local AI cleanup is not included on Android.

The on-device recognizer controls its own silence endpoint; behavior varies by device and speech service. Both modes have a bounded recording/recognition session. There is no always-on wake word, background microphone service, or hold-Ctrl gesture on mobile.

## Privacy and insertion safety

- The API key is encrypted with AES-GCM using a key stored in **Android Keystore**. Only ciphertext and its random IV are kept in private preferences. The key is never filled back into the setup field, written to logs, or included in device backup.
- Cloud requests use `https://api.openai.com/v1/audio/transcriptions` and `/v1/responses`. Redirects are disabled. No proxy/alternate host setting is supplied, and no transcript/request/body logging is implemented. Cleanup requests set `store: false`; your OpenAI account's API data policies still apply to requests it receives.
- Temporary cloud audio is deleted after success, error, or cancellation. A queued request cancelled before execution is also cleaned up. At service startup, stale app-private recordings left by a killed process are removed. No transcript or typing history is persisted.
- An operation captures the editor identity, exact input connection, session generation, and selection. Switching field, restarting input, hiding the keyboard, moving the cursor/selection, typing manually, cancelling, or destroying the keyboard cancels the operation and discards late results. Cancellation disconnects the active cloud connection; data already sent cannot be recalled.
- Password, visible-password, web-password, numeric-password, `TYPE_NULL`, and `IME_FLAG_NO_PERSONALIZED_LEARNING` fields disable dictation. Ordinary manual typing remains available. VoiceFlow does not inspect surrounding text for its AI prompt.
- Text is committed once with `InputConnection.commitText`. VoiceFlow never simulates Enter, calls `performEditorAction`, changes the clipboard, sends messages, or submits forms. The receiving app ultimately controls how committed text is handled.

## Validation and device checks

JVM tests cover original-session insertion, cursor changes, restart, cancellation, consume-once results, password/protected fields, Unicode/control-character handling, conservative cleanup, and cancellation of active/next-phase network requests. Build and lint checks do not exercise a physical microphone or send API requests.

Before relying on a device, verify: local recognition with Wi-Fi/mobile data off and a downloaded language; cloud recognition with your own key; local speech plus optional cloud cleanup; switching fields during recognition; cancelling before/during a request; password-field disable; typing in Notes, a message compose box, and a browser; multiline text without submission; landscape and tablet layouts; keyboard switching; microphone denial/revocation; airplane-mode cloud errors. Audio quality, on-device service support, microphone capture from an active IME, and keyboard insets require real device validation and are not guaranteed merely by a successful APK build.

The fallback keyboard is a small English layout, without predictive text, glide typing, emoji picker, or full language-specific key layouts. Dictation can use the language selected in settings when its speech backend supports it. Switch back to your usual keyboard whenever needed.

## Primary references

- [Android Gradle Plugin 8.9 compatibility](https://developer.android.com/build/releases/agp-8-9-0-release-notes)
- [Kotlin Gradle/AGP compatibility](https://kotlinlang.org/docs/gradle-configure-project.html)
- [SpeechRecognizer: explicit on-device recognition and lifecycle](https://developer.android.com/reference/android/speech/SpeechRecognizer)
- [InputMethodService and input lifecycle](https://developer.android.com/reference/android/inputmethodservice/InputMethodService)
- [InputConnection.commitText](https://developer.android.com/reference/android/view/inputmethod/InputConnection#commitText(java.lang.CharSequence,int))
- [MediaRecorder](https://developer.android.com/reference/android/media/MediaRecorder)
- [Android Keystore](https://developer.android.com/privacy-and-security/keystore)
- [OpenAI speech-to-text](https://developers.openai.com/api/docs/guides/speech-to-text)
