import AppKit
import ApplicationServices
import AVFoundation
import Combine
import Speech
import SwiftUI

@main
struct VoiceFlowApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    var body: some Scene { Settings { EmptyView() } }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private var controller: DictationController!
    private var statusItem: NSStatusItem!
    private var settingsWindow: NSWindow?
    private var menuTarget: FocusTarget?
    private var recentTarget: FocusTarget?
    private var focusTimer: Timer?
    private var subscription: AnyCancellable?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        controller = DictationController()
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        statusItem.button?.image = NSImage(systemSymbolName: "waveform", accessibilityDescription: "VoiceFlow")
        statusItem.button?.toolTip = "VoiceFlow · hold Control for 2 seconds"
        let menu = NSMenu(); menu.delegate = self; menu.autoenablesItems = false
        statusItem.menu = menu
        subscription = controller.$state.sink { [weak self] _ in DispatchQueue.main.async { self?.refreshMenu() } }
        focusTimer = Timer.scheduledTimer(withTimeInterval: 0.3, repeats: true) { [weak self] _ in
            Task { @MainActor in if let target = try? FocusTarget.capture() { self?.recentTarget = target } }
        }
        refreshMenu()
        if !UserDefaults.standard.bool(forKey: "voiceflow.onboardingShown") {
            UserDefaults.standard.set(true, forKey: "voiceflow.onboardingShown")
            openSettings()
        }
    }
    func menuWillOpen(_ menu: NSMenu) {
        // Capture the foreign field before any VoiceFlow window or HUD is shown.
        menuTarget = (try? FocusTarget.capture()) ?? recentTarget
        refreshMenu()
    }
    private func refreshMenu() {
        guard let menu = statusItem?.menu, let controller else { return }
        menu.removeAllItems()
        let heading = NSMenuItem(title: "VoiceFlow", action: nil, keyEquivalent: "")
        heading.isEnabled = false; menu.addItem(heading)
        let start = NSMenuItem(title: controller.state == .listening ? "Stop and type" : "Start dictation", action: #selector(toggle), keyEquivalent: "")
        start.target = self; start.isEnabled = controller.state != .processing; menu.addItem(start)
        let cancel = NSMenuItem(title: "Cancel dictation", action: #selector(cancel), keyEquivalent: "")
        cancel.target = self; cancel.isEnabled = controller.state != .idle; menu.addItem(cancel)
        let insert = NSMenuItem(title: "Insert last transcript", action: #selector(insertLast), keyEquivalent: "")
        insert.target = self; insert.isEnabled = controller.state == .idle && !controller.lastTranscript.isEmpty; menu.addItem(insert)
        menu.addItem(.separator())
        let settings = NSMenuItem(title: "Settings & permissions…", action: #selector(openSettings), keyEquivalent: ",")
        settings.target = self; menu.addItem(settings)
        let quit = NSMenuItem(title: "Quit VoiceFlow", action: #selector(quit), keyEquivalent: "q")
        quit.target = self; menu.addItem(quit)
    }
    @objc private func toggle() {
        if controller.state == .listening { controller.finish(); return }
        let captured = menuTarget
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 120_000_000) // Let the menu close without activating VoiceFlow.
            guard controller.state == .idle else { return }
            do {
                guard let captured else { throw FlowError.message("Click a text field in another app first.") }
                try controller.start(target: captured)
            } catch { controller.report(error) }
        }
    }
    @objc private func cancel() { controller.cancel() }
    @objc private func insertLast() {
        let captured = menuTarget
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 120_000_000)
            guard let captured else { return }
            controller.insertLast(target: captured)
        }
    }
    @objc private func openSettings() {
        if settingsWindow == nil {
            let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 660, height: 710),
                                  styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
            window.title = "VoiceFlow · settings"
            window.contentView = NSHostingView(rootView: SettingsView(controller: controller))
            window.isReleasedWhenClosed = false
            window.center(); settingsWindow = window
        }
        controller.refreshPermissions()
        NSApp.activate(ignoringOtherApps: true)
        settingsWindow?.makeKeyAndOrderFront(nil)
    }
    @objc private func quit() { NSApp.terminate(nil) }
    func applicationWillTerminate(_ notification: Notification) {
        focusTimer?.invalidate(); controller.shutdown()
    }
}

private struct SettingsView: View {
    @ObservedObject var controller: DictationController
    @State private var draft = Preferences()
    @State private var key = ""
    private let lime = Color(red: 0.86, green: 0.97, blue: 0.61)
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                HStack { Image("VoiceFlowMark").resizable().scaledToFit().frame(width: 36, height: 36); Text("voiceflow").font(.system(size: 28, weight: .bold)) }
                Text("Hold Control. Release. Speak.").font(.title2.bold())
                Text("Click your text field first. Hold Control alone for 2 seconds, release it when Listening appears, then speak. A 2.2-second pause finishes the sentence.").foregroundStyle(.secondary)
                GroupBox("1 · Permissions") {
                    VStack(alignment: .leading, spacing: 10) {
                        permission("Microphone", allowed: controller.microphoneAllowed) {
                            Task { _ = await AVCaptureDevice.requestAccess(for: .audio); controller.refreshPermissions() }
                        }
                        permission("Speech Recognition · local mode", allowed: controller.speechAllowed) {
                            SFSpeechRecognizer.requestAuthorization { _ in Task { @MainActor in controller.refreshPermissions() } }
                        }
                        permission("Accessibility · shortcut and typing", allowed: controller.accessibilityAllowed) {
                            let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
                            _ = AXIsProcessTrustedWithOptions(options)
                            if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility") { NSWorkspace.shared.open(url) }
                        }
                        Button("Refresh permission status") { controller.refreshPermissions() }
                        Text(controller.shortcutStatus).font(.caption).foregroundStyle(lime)
                    }.padding(8)
                }
                GroupBox("2 · Speech and cleanup") {
                    VStack(alignment: .leading, spacing: 12) {
                        Picker("Speech", selection: $draft.onDevice) {
                            Text("On-device · private").tag(true)
                            Text("Cloud · OpenAI API").tag(false)
                        }.pickerStyle(.segmented)
                        Picker("Spoken language", selection: $draft.locale) {
                            Text("English (US)").tag("en-US"); Text("English (India)").tag("en-IN")
                            Text("Hindi").tag("hi-IN"); Text("Spanish").tag("es-ES")
                            Text("French").tag("fr-FR"); Text("German").tag("de-DE")
                        }
                        Text("Local mode requires Apple's on-device support for the selected language. It never falls back to a server.").font(.caption).foregroundStyle(.secondary)
                        Toggle("Enable Control-only hold to start", isOn: $draft.holdControl)
                        Toggle("Clean punctuation and grammar with cloud AI", isOn: $draft.cloudCleanup)
                        Text("Cloud speech uploads dictation audio. Cloud cleanup sends transcript text. Both are explicit choices and require an API key; API charges may apply.").font(.caption).foregroundStyle(.secondary)
                        TextField("Speech model", text: $draft.cloudModel)
                        TextField("Cleanup model", text: $draft.cleanupModel)
                        TextField("Names and spelling hints, separated by commas", text: $draft.vocabulary)
                        SecureField("New API key · leave blank to keep saved key", text: $key)
                        Button("Remove saved API key") { controller.removeKey() }
                    }.padding(8)
                }
                HStack {
                    Button("Save settings") { controller.save(draft, newKey: key); key = "" }.buttonStyle(.borderedProminent).tint(lime).foregroundStyle(.black)
                    Text(controller.settingsMessage).font(.caption).foregroundStyle(.secondary)
                }.disabled(controller.state != .idle)
                if !controller.lastTranscript.isEmpty {
                    GroupBox("Latest transcript · kept only for this app session") {
                        VStack(alignment: .leading, spacing: 8) {
                            Text(controller.lastTranscript).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                            if controller.originalTranscript != controller.lastTranscript {
                                Text("Original: " + controller.originalTranscript).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                            }
                            Text("Return to your text field and choose Insert last transcript from the menu if insertion was interrupted.").font(.caption).foregroundStyle(.secondary)
                        }.padding(8)
                    }
                }
            }.padding(26)
        }.frame(width: 660, height: 710).background(Color(red: 0.06, green: 0.075, blue: 0.08))
            .preferredColorScheme(.dark).onAppear { draft = controller.preferences }
    }
    private func permission(_ name: String, allowed: Bool, action: @escaping () -> Void) -> some View {
        HStack {
            Image(systemName: allowed ? "checkmark.circle.fill" : "circle").foregroundStyle(allowed ? lime : .gray)
            Text(name); Spacer(); Button(allowed ? "Granted" : "Grant", action: action).disabled(allowed)
        }
    }
}
