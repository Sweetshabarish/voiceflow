# VoiceFlow for iPhone and iPad

Native iOS 17+ app and keyboard extension source. The app captures and recognizes speech; the keyboard inserts the result into the selected field. An English QWERTY keyboard, symbols, shift, space, delete, Return, and keyboard switcher work without voice setup.

**Validation status:** source and project configuration were prepared on Windows. The iOS application and Swift tests have not been compiled or run here. This is not an IPA, signed release, TestFlight build, or App Store listing. A Mac or macOS build runner with Xcode is required for native compilation. Real-device microphone, background-session, keyboard, and signing checks remain required.

## Why the phone workflow differs

Apple does not give a custom keyboard extension direct microphone access. VoiceFlow therefore uses a microphone session explicitly started in its containing app. There is no unsupported hidden web view, responder-chain app launch, automatic return to another app, or private API.

1. Install a signed build using Xcode or TestFlight.
2. Add VoiceFlow under **Settings → General → Keyboard → Keyboards**. Enable **Full Access** for voice: the keyboard needs the app-group container to exchange dictation requests/results with its app. Ordinary typing works without it.
3. Open VoiceFlow. Choose **On this device** or explicitly choose **OpenAI cloud**. Cloud features need your personal OpenAI API key; API billing is separate from ChatGPT.
4. Tap **Start 5-minute microphone session** and grant microphone permission. Local speech also requires speech-recognition permission and on-device support for the selected language.
5. Return manually to the destination app and field. Choose VoiceFlow with the globe key, tap **Speak**, wait for Listening, and dictate. Pause for approximately 2.2 seconds or tap **Finish**. The keyboard inserts the result once.
6. Stop the session in VoiceFlow when finished. It expires after five minutes and stops on audio interruptions or a failed heartbeat.

The microphone remains active throughout that visible, user-started session, including between dictations. Idle audio is discarded. Only an active dictation is collected or sent to the chosen recognizer. Each recording is limited to 50 seconds; eight seconds without detected speech cancels it. The app declares background audio specifically for this active recording session. Actual background behavior and App Review eligibility need validation; the source does not guarantee approval.

Secure fields, phone-pad fields, and apps that disable third-party keyboards use Apple's keyboard. Hosts that hide all document context cannot safely receive automatic VoiceFlow insertion. Mobile does not provide the Windows Ctrl-hold or wake-phrase gesture.

## Build on a Mac

Install Xcode 15+ and [XcodeGen](https://github.com/yonaskolb/XcodeGen) 2.42+. No third-party Swift packages are required. From this folder:

```bash
bash scripts/build-ios.sh
```

This generates `VoiceFlowiOS.xcodeproj`, runs the shared protocol tests with `swift test`, and compiles the app and extension for an unsigned iOS simulator. The scheme is **VoiceFlowiOS**. The app is `build/DerivedData/Build/Products/Debug-iphonesimulator/VoiceFlow.app`; it cannot be installed on a physical phone.

The project also contains **VoiceFlowShared**, **VoiceFlowKeyboard**, and **VoiceFlowSharedTests** targets. `swift test` tests shared protocol/cleanup/mailbox logic on the Mac; it does not compile UIKit, audio, or the app UI.

For a physical device, edit `Config/VoiceFlow.xcconfig` with your unique bundle prefix, App Group identifier, and Apple development team. Register the same App Group for the app and keyboard identifiers in your developer account, then build/run the **VoiceFlowiOS** scheme in Xcode on your device. Both entitlement files and both Info.plists use the same `APP_GROUP_IDENTIFIER`. The host app embeds the shared framework and the keyboard extension; the extension loads that framework from the host's Frameworks directory.

The XcodeGen specification references the checked-in Info.plists and entitlement files through build settings. Do not replace those references with empty generated `info` or `entitlements` blocks: that would overwrite required microphone, keyboard, and App Group configuration.

The repository's manual `Apple source validation` GitHub Actions workflow is an optional macOS runner path after you explicitly place the project in a repository. It has not been run or published here. CI simulator builds do not solve device signing, provisioning, or real microphone testing.

## Processing and privacy

- On-device mode uses `SFSpeechRecognizer` with `requiresOnDeviceRecognition = true` after checking support. It fails when unavailable; it never silently uploads speech.
- Cloud mode sends a bounded in-memory PCM/WAV dictation to the fixed OpenAI transcription endpoint. Cloud cleanup optionally sends transcript text through the Responses API. Defaults are `gpt-transcribe` and `gpt-6.1-terra` in `App/CloudSpeech.swift`. No network request was tested against a real account here.
- Cleanup can be cloud or off. This first Apple client does not include the Windows local Qwen cleanup model. Failed or rejected cleanup keeps original wording; conservative number/negation/word-retention checks cannot guarantee perfect meaning preservation.
- The API key lives in the host app's device-only Keychain item. It is never shared with the keyboard, put in an App Group file, logged, or embedded in source.
- Audio stays in memory. The shared App Group file contains a time-bounded session/request/result, not audio or API keys. Latest and original transcripts in the app are in-memory only.
- The keyboard checks document identity and a local hash of nearby context/selection. The surrounding text is not sent to AI. Changing a field, moving the selection, hiding the keyboard, typing, or cancellation invalidates the pending insertion.
- A durable single-use claim is written before `textDocumentProxy.insertText`. This prevents replay after a process restart. A crash between the claim and UIKit insertion can lose automatic insertion; those two operations cannot be atomic across the app-group file and the host editor. Recover a completed transcript from the app if necessary.
- Automatic dictation removes action/control characters; it does not press Send or Return. The visible manual Return key follows normal keyboard behavior in the host app.

## Device acceptance checks

Test microphone denial/revocation, on-device languages offline, explicit cloud with your own key, cloud cleanup failure, cancellation at each stage, switching apps/fields while processing, keyboard Full Access off, App Group mismatch, session expiry, phone calls/headset changes, device lock/unlock, host termination, iPad rotation, and large text settings. Verify insertion in disposable Notes and browser fields without sending a message. Do not describe this client as released until those checks and a signed native build succeed.

Sources: [Apple custom-keyboard constraints](https://developer.apple.com/library/archive/documentation/General/Conceptual/ExtensibilityPG/CustomKeyboard.html), [keyboard configuration](https://developer.apple.com/documentation/uikit/configuring-a-custom-keyboard-interface), [on-device speech requests](https://developer.apple.com/documentation/speech/sfspeechrecognitionrequest/requiresondevicerecognition), and [App Review Guidelines](https://developer.apple.com/app-store/review/guidelines/).
