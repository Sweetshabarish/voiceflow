# VoiceFlow across devices

VoiceFlow's desktop workflow is: activate dictation, speak, and insert the result directly into the selected field. These native clients extend that workflow to phones, tablets, and Mac. Each operating system needs its own input integration; a responsive website alone cannot supply a system keyboard or desktop typing control.

| Device | Client | Activation and insertion | Validation status |
| --- | --- | --- | --- |
| Windows PC or Windows tablet | Existing Python app in the project root | Hold Ctrl alone for two seconds; speak after Listening; pause to insert | Running on the development PC; Windows regression suite verified |
| Android phone or tablet | [Android app and keyboard](android/README.md) | Select the VoiceFlow keyboard and tap its microphone; insert into the current editor | APK compiled and signature verified; 14 JVM tests and lint passed; physical device testing required |
| iPhone or iPad | [iOS app and keyboard extension](apple-ios/README.md) | Start a bounded microphone session in VoiceFlow, return to the destination, select its keyboard, and tap the mic | Native source supplied; needs an Xcode build, signing, and real-device testing |
| Mac laptop or desktop | [macOS menu-bar app](macos/README.md) | Hold Control alone for two seconds; background recording and direct field insertion | Native source supplied; needs a Mac build and permission/device testing |

The Apple projects have not been compiled on this Windows PC. They are not ready-to-install Apple releases. No App Store or Play Store listing has been published.

## Platform differences

- **Windows** keeps the existing local Whisper, local AI cleanup, cloud options, floating mic, and optional wake phrase.
- **Android** uses Android's on-device speech recognizer when the device and language support it. Local mode never silently switches to an online recognizer. OpenAI cloud speech is a separate explicit option. AI cleanup in this first native version is cloud or off; the desktop's downloaded local cleanup model is not bundled.
- **iPhone/iPad** custom keyboard extensions cannot directly record microphone audio. The containing app owns an explicit, visible, time-limited audio session. Keyboard requests and results travel through the app's shared container. A keyboard is not available in all fields or apps; Apple substitutes its keyboard for protected fields, and apps may disallow custom keyboards.
- **Mac** uses Apple on-device speech where available, or explicit cloud speech. It needs microphone, speech-recognition, and Accessibility access for the chosen features. The first Mac client provides cloud cleanup or off, with no claim of desktop Whisper/Qwen parity.

Mobile activation uses a microphone button. Desktop Ctrl-hold and Windows wake activation are not advertised as system-wide mobile shortcuts. Devices do not share accounts, keys, transcripts, or models automatically.

## Build Android on this Windows PC

The project-private toolchain avoids changing system Java, PATH, or Android Studio installations. Environment variables are set only for the build process.

```powershell
.\.venv\Scripts\python.exe scripts\setup_android_build.py
.\scripts\build_android.ps1 -InstallSdk
```

The first command downloads tools from Microsoft, Google, and Gradle and verifies their published checksums. The second accepts the Android SDK licenses, installs API 35/build tools, builds the APK, runs JVM tests and Android lint, and copies the test installer to `dist/VoiceFlow-Android-debug.apk`. Later builds can omit `-InstallSdk`.

The APK is a development build with debug signing. It is suitable for deliberate testing on your own Android device, not a Play Store release. Release signing, store declarations, and physical-device acceptance checks remain separate work.

For another development environment, open `android` in Android Studio or follow that client's README. Apple build instructions are in the two Apple client folders. A manually triggered workflow in `.github/workflows/apple-build.yml` can compile the Apple projects on a macOS runner after this project is placed in a repository; it does not install apps on a phone or perform release signing.

## Acceptance checks on real devices

1. Dictate into Notes or another disposable text field; confirm the result inserts once without sending/submitting the message.
2. Switch fields or apps during recognition; confirm the old dictation is not inserted into the new field.
3. Cancel during recognition and cleanup; confirm canceled results never insert.
4. Deny or revoke microphone permission; confirm the app explains how to recover and does not record.
5. Try local mode offline. Unsupported local recognition must report an error rather than upload audio.
6. Opt into cloud only with your own API key, test a short nonsensitive phrase, then delete the key and confirm it is no longer usable.
7. Verify phone/tablet rotation, large text, keyboard switching, password fields, and app shutdown.
8. On iPhone/iPad, verify session expiry, interruptions, background behavior, keyboard Full Access, and App Group signing on a real device.

## Primary platform references

- [Android input methods and direct editor insertion](https://developer.android.com/develop/ui/views/touch-and-input/creating-input-method)
- [Android SpeechRecognizer and on-device recognition](https://developer.android.com/reference/android/speech/SpeechRecognizer)
- [Apple custom keyboard constraints](https://developer.apple.com/library/archive/documentation/General/Conceptual/ExtensibilityPG/CustomKeyboard.html)
- [Apple keyboard configuration](https://developer.apple.com/documentation/uikit/configuring-a-custom-keyboard-interface)
- [Apple App Review Guidelines](https://developer.apple.com/app-store/review/guidelines/)
