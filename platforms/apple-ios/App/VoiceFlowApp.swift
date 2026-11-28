import SwiftUI
import UIKit
import VoiceFlowShared

@main
struct VoiceFlowApp: App {
    @StateObject private var controller = SessionController()
    var body: some Scene {
        WindowGroup { HomeView(controller: controller).preferredColorScheme(.dark) }
    }
}

private struct HomeView: View {
    @ObservedObject var controller: SessionController
    @State private var apiKey = ""
    @State private var keyMessage = "API key stays in this app's Keychain."
    private let lime = Color(red: 0.86, green: 0.97, blue: 0.61)
    private let panel = Color(red: 0.098, green: 0.118, blue: 0.129)

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 24) {
                    HStack(spacing: 12) {
                        Image("VoiceFlowMark").resizable().frame(width: 48, height: 48)
                        VStack(alignment: .leading, spacing: 2) {
                            Text("voiceflow").font(.system(size: 29, weight: .semibold, design: .rounded))
                            Text("A LITTLE LESS TYPING.").font(.caption2).tracking(1.8).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Text("iPhone + iPad").font(.caption).foregroundStyle(lime)
                    }
                    VStack(alignment: .leading, spacing: 16) {
                        Text(controller.status).font(.title2.bold())
                        if controller.session != nil {
                            HStack {
                                Label("Microphone active", systemImage: "mic.fill").foregroundStyle(lime)
                                Spacer()
                                Text(String(format: "%d:%02d", controller.remaining / 60, controller.remaining % 60)).monospacedDigit()
                            }
                            Text("Return to your text field and choose the VoiceFlow keyboard. Tap Speak, then pause to finish.")
                            HStack {
                                Button(controller.recording ? "Finish dictation" : "Dictate here") { controller.dictateHere() }
                                    .buttonStyle(.borderedProminent).tint(lime).foregroundStyle(.black)
                                Button("Stop session", role: .destructive) { controller.stopSession() }.buttonStyle(.bordered)
                            }
                            Button("Cancel current dictation") { controller.cancelDictation() }.font(.callout)
                        } else {
                            Text("Speak naturally. Your keyboard inserts the words into the field you selected.").foregroundStyle(.secondary)
                            Button {
                                Task { await controller.startSession() }
                            } label: {
                                Label(controller.preparing ? "Preparing…" : "Start 5-minute microphone session", systemImage: "mic.fill")
                                    .frame(maxWidth: .infinity).padding(.vertical, 8)
                            }.buttonStyle(.borderedProminent).tint(lime).foregroundStyle(.black).disabled(controller.preparing)
                        }
                        Text("During an active session the microphone stays on, including between dictations. Unused audio is discarded. Stop the session here at any time; it ends automatically after five minutes.")
                            .font(.caption).foregroundStyle(.secondary)
                        if !controller.notice.isEmpty { Text(controller.notice).font(.callout).foregroundStyle(lime) }
                    }.padding(22).background(panel, in: RoundedRectangle(cornerRadius: 22))

                    VStack(alignment: .leading, spacing: 14) {
                        Text("Your voice, your choice.").font(.title2.bold())
                        Picker("Speech processing", selection: $controller.preferences.provider) {
                            Text("On this device").tag(SpeechProvider.local)
                            Text("OpenAI cloud").tag(SpeechProvider.cloud)
                        }.pickerStyle(.segmented)
                        Text(controller.preferences.provider == .local ? "Uses Apple's on-device recognizer. If this language/device is unsupported, recording will not start. No silent cloud fallback." : "Recorded dictations are sent to OpenAI. Internet and paid API access are required.")
                            .font(.caption).foregroundStyle(.secondary)
                        Picker("Speech language", selection: $controller.preferences.locale) {
                            Text("English (US)").tag("en-US")
                            Text("English (India)").tag("en-IN")
                            Text("Hindi").tag("hi-IN")
                            Text("Spanish").tag("es-ES")
                            Text("French").tag("fr-FR")
                            Text("German").tag("de-DE")
                        }
                        TextField("Names and vocabulary", text: $controller.preferences.vocabulary, axis: .vertical)
                            .textFieldStyle(.roundedBorder).autocorrectionDisabled()
                        Toggle("Polish grammar with OpenAI", isOn: $controller.preferences.cloudCleanup)
                        Text("Optional cloud cleanup sends the transcript to OpenAI even with on-device speech. Original words are kept if cleanup fails. No local AI cleanup is included in this iOS version.")
                            .font(.caption).foregroundStyle(.secondary)
                        SecureField("OpenAI API key", text: $apiKey).textFieldStyle(.roundedBorder)
                            .textInputAutocapitalization(.never).autocorrectionDisabled()
                        HStack {
                            Button("Save key") {
                                do { try KeychainStore.save(apiKey); apiKey = ""; keyMessage = "Key saved securely on this device." }
                                catch { keyMessage = error.localizedDescription }
                            }.disabled(apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                            Spacer()
                            Button("Remove key", role: .destructive) {
                                do { try KeychainStore.save(""); keyMessage = "Saved key removed." }
                                catch { keyMessage = error.localizedDescription }
                            }
                        }
                        Text(keyMessage).font(.caption).foregroundStyle(.secondary)
                    }.padding(22).background(panel, in: RoundedRectangle(cornerRadius: 22)).disabled(controller.session != nil || controller.preparing)

                    VStack(alignment: .leading, spacing: 12) {
                        Text("Connect your keyboard").font(.title2.bold())
                        setupStep("1", "In Settings → General → Keyboard → Keyboards, add VoiceFlow.")
                        setupStep("2", "Enable Full Access for voice. This permits the keyboard and app to share dictation results; ordinary typing works without it.")
                        setupStep("3", "Open VoiceFlow, start a microphone session, then manually return to your text field. Use the globe key to choose VoiceFlow.")
                        Text("iOS does not give custom keyboards microphone access. Password and phone-pad fields use Apple's keyboard, and some apps block custom keyboards.")
                            .font(.caption).foregroundStyle(.secondary)
                        Link("Open app settings", destination: URL(string: UIApplication.openSettingsURLString)!)
                    }.padding(22).background(panel, in: RoundedRectangle(cornerRadius: 22))

                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Text("Latest dictation").font(.title2.bold())
                            Spacer()
                            Button("Copy") { UIPasteboard.general.string = controller.latest }.disabled(controller.latest.isEmpty)
                        }
                        Text(controller.recording ? controller.draft : controller.latest.isEmpty ? "Your words will appear here." : controller.latest)
                            .frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
                        if !controller.original.isEmpty && controller.original != controller.latest {
                            DisclosureGroup("Original transcript") { Text(controller.original).textSelection(.enabled).foregroundStyle(.secondary) }
                        }
                        Text("Latest text is kept in memory while this app runs. If a field changes, VoiceFlow cancels automatic insertion; you can copy the latest completed result here.")
                            .font(.caption).foregroundStyle(.secondary)
                    }.padding(22).background(panel, in: RoundedRectangle(cornerRadius: 22))
                }.frame(maxWidth: 780).padding(20).frame(maxWidth: .infinity)
            }.background(Color(red: 0.063, green: 0.075, blue: 0.082)).toolbar(.hidden, for: .navigationBar)
        }.tint(lime)
    }

    private func setupStep(_ number: String, _ text: String) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Text(number).font(.headline).foregroundStyle(lime).frame(width: 20)
            Text(text).font(.callout)
        }
    }
}
