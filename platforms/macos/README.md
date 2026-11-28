# VoiceFlow for macOS

Native menu-bar app source for **macOS 14 or newer**. It implements Control-only hold activation, microphone capture, strict on-device Apple speech recognition or explicit cloud transcription, optional cloud text cleanup, and direct insertion into the focused app.

**Build status:** authored on Windows without Swift, Xcode, or a Mac. Native compilation, signing, permissions, microphone operation, and destination-app integration have not been validated here. The included tests are source tests awaiting execution on a Mac or macOS CI runner. This folder is not a compiled or signed app release.

## Build on a Mac or macOS CI runner

Requirements: Xcode 15 or newer selected with `xcode-select`, its command-line tools, and [XcodeGen](https://github.com/yonaskolb/XcodeGen). There are no third-party Swift package dependencies.

From this folder:

```bash
xcodegen generate
swift test
xcodebuild -project VoiceFlowMac.xcodeproj -scheme VoiceFlowMac \
  -configuration Debug -destination 'platform=macOS' \
  -derivedDataPath build/DerivedData CODE_SIGNING_ALLOWED=NO build
```

Or run `bash scripts/build-macos.sh`, which performs the same generation, core tests, and unsigned compile. Its artifact path is `build/DerivedData/Build/Products/Debug/VoiceFlow.app`.

Project: **VoiceFlowMac.xcodeproj**. Scheme: **VoiceFlowMac**. Targets: **VoiceFlowMac** (application), **VoiceFlowCore** (policy framework), and **VoiceFlowCoreTests** (hostless unit tests). The Swift Package runs only the portable core tests; it does not compile the native application.

For native Xcode tests:

```bash
xcodebuild -project VoiceFlowMac.xcodeproj -scheme VoiceFlowMac \
  -destination 'platform=macOS' CODE_SIGNING_ALLOWED=NO \
  -only-testing:VoiceFlowCoreTests test
```

For actual use, open the generated project in Xcode, choose your own signing team/identity, and build and run **VoiceFlowMac**. A stable signed app identity matters for macOS permission grants. The app uses Accessibility across other apps, so App Sandbox is disabled. Hardened Runtime microphone access is declared. No App Group, shared keychain group, provisioning profile, signing identity, notarization, or distribution certificate is supplied. A distribution build and any required account capabilities must be configured and validated on a Mac by its owner.

Nothing in this folder uploads source, signs a release, or publishes an app. A macOS CI compile can check source compatibility while you only have Windows; real microphone, on-device language support, TCC permissions, and text insertion still require a Mac session.

## Use

1. Open VoiceFlow and grant **Microphone**, **Speech Recognition** for local mode, and **Accessibility** using its first-run Settings screen. After enabling Accessibility in System Settings, click **Refresh permission status**. Restart VoiceFlow if macOS requires it.
2. Choose **On-device** or explicitly choose **Cloud**, then save. Local mode requires the selected language to support on-device recognition on that Mac. It fails with an explanation if unsupported; it never silently uses Apple's server recognition or OpenAI.
3. Close Settings and click an editable text field in another app.
4. Hold **Control alone for at least two seconds**. When Listening appears, release Control and speak. Release does not finish recording. Short Control presses and ordinary Control key combinations pass through unchanged.
5. Pause for **2.2 seconds** to finish and insert the text. Keep the original field and cursor focused. Eight seconds without detected speech cancels. Local recordings are limited to 55 seconds per utterance to stay within short native speech sessions; cloud recordings are limited to five minutes.

The menu-bar waveform provides **Start dictation / Stop and type**, **Cancel dictation**, **Insert last transcript**, **Settings & permissions**, and **Quit VoiceFlow**. **Control + Option + Escape** also requests cancellation while the passive monitor is enabled; it is not swallowed from the destination app. Closing Settings keeps the app running. Quit stops capture and removes the event monitors.

The status card is a nonactivating, click-through panel. VoiceFlow captures the destination before showing it and never brings the destination app forward itself. Accessibility insertion is preferred; supported fields can fall back to short Unicode keyboard-event batches directed to the captured process. The clipboard is not used, and Return/Tab/control characters are converted to spaces so dictation cannot submit a form or command. Password/protected fields are refused. A changed app, focused Accessibility element, or initial selection stops insertion; after a partial insertion, inspect the field before using Insert last transcript.

## Cloud and data

Cloud speech defaults to `gpt-transcribe`; optional cloud cleanup defaults to `gpt-6.1-terra`. Model names can be changed. Both use the same API key saved in **Keychain**, not UserDefaults or source. API billing is separate from the app. Cloud speech sends the recording to OpenAI; cloud cleanup sends transcript text. Redirects are rejected so the authorization header cannot move to another server.

Local speech uses `requiresOnDeviceRecognition = true` and checks `supportsOnDeviceRecognition`. Microphone audio remains in memory and is discarded on completion/cancel; there is no continuous wake listening in this macOS version. Latest and original transcripts remain in memory for the current app session. Cleanup failures preserve the original wording and show a warning; the original is also visible in Settings when cleanup changes it. Cancellation invalidates asynchronous results so a completed cloud/speech response cannot insert after cancellation.

This first native port does not include the Windows local Qwen cleanup engine, Whisper model downloads, wake phrase, persistent history, or automatic login startup. Apple on-device language availability, microphone accuracy, permission behavior, and Unicode insertion compatibility vary by Mac and destination. Neither AI cleanup nor recognition can reconstruct unheard speech or guarantee perfect wording.

## Validation on a Mac

Run the policy tests, build the native scheme, and then check these real flows in a scratch TextEdit document and a browser field:

- Control held for two seconds starts exactly once; release continues recording; Control+C/V and short Control presses do not start recording.
- HUD display preserves the foreground app, focused field, and selection. Pause inserts once without opening Settings or submitting the field.
- Switching fields, password fields, denied permissions, unsupported local language, cancellation during transcription/cleanup, and failed cloud requests retain safe behavior.
- Cloud cleanup failure inserts the original text with a warning; API keys stay in Keychain. Quit releases the microphone and monitors.

Primary API references: [Apple event monitoring](https://developer.apple.com/library/archive/documentation/Cocoa/Conceptual/EventOverview/MonitoringEvents/MonitoringEvents.html), [on-device speech requirement](https://developer.apple.com/documentation/speech/sfspeechrecognitionrequest/requiresondevicerecognition), [speech audio-buffer requests](https://developer.apple.com/documentation/speech/sfspeechaudiobufferrecognitionrequest), [Unicode keyboard events](https://developer.apple.com/documentation/coregraphics/cgevent/keyboardsetunicodestring(stringlength:unicodestring:)), [Keychain services](https://developer.apple.com/documentation/security/keychain-services), [OpenAI file transcription](https://developers.openai.com/api/docs/guides/speech-to-text), and [GPT-6.1 Terra](https://developers.openai.com/api/docs/models/gpt-6.1-terra).
