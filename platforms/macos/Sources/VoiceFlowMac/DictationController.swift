import AppKit
import ApplicationServices
import AVFoundation
import Combine
import Speech
import VoiceFlowCore

struct Preferences: Codable, Equatable {
    var onDevice = true
    var locale = "en-US"
    var holdControl = true
    var cloudModel = "gpt-transcribe"
    var cloudCleanup = false
    var cleanupModel = "gpt-6.1-terra"
    var vocabulary = "VoiceFlow, ChatGPT, EnerCore"
}

@MainActor
final class DictationController: ObservableObject {
    enum State: Equatable { case idle, listening, processing }
    @Published private(set) var state = State.idle
    @Published private(set) var status = "Ready when you are"
    @Published private(set) var preferences = Preferences()
    @Published private(set) var microphoneAllowed = false
    @Published private(set) var speechAllowed = false
    @Published private(set) var accessibilityAllowed = false
    @Published private(set) var shortcutStatus = "Grant Accessibility to enable Control hold."
    @Published private(set) var lastTranscript = ""
    @Published private(set) var originalTranscript = ""
    @Published var settingsMessage = ""
    private let hold = CtrlHoldMonitor()
    private let hud = StatusHUD()
    private let cloud = CloudClient()
    private var capture: AudioCapture?
    private var target: FocusTarget?
    private var sessionID = UUID()
    private var work: Task<Void, Never>?
    private var timer: Timer?
    private var silence = SilencePolicy(started: 0)
    private var recordingPreferences = Preferences()

    init() {
        if let data = UserDefaults.standard.data(forKey: "voiceflow.preferences"),
           let value = try? JSONDecoder().decode(Preferences.self, from: data) { preferences = value }
        hold.onActivate = { [weak self] in
            guard let self, self.state == .idle else { return }
            do { try self.start(target: FocusTarget.capture()) }
            catch { self.report(error) }
        }
        hold.onCancel = { [weak self] in self?.cancel() }
        refreshPermissions()
        let timer = Timer(timeInterval: 0.08, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.tick() }
        }
        self.timer = timer
        RunLoop.main.add(timer, forMode: .common)
    }
    func refreshPermissions() {
        microphoneAllowed = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        speechAllowed = SFSpeechRecognizer.authorizationStatus() == .authorized
        accessibilityAllowed = AXIsProcessTrusted()
        if preferences.holdControl && accessibilityAllowed {
            if !hold.running {
                do { try hold.start(); shortcutStatus = "Hold Control alone for 2 seconds. Release, then speak." }
                catch { shortcutStatus = error.localizedDescription }
            }
        } else {
            hold.stop()
            shortcutStatus = preferences.holdControl ? "Grant Accessibility to enable Control hold." : "Control hold is off. Use the menu to start."
        }
    }
    func save(_ draft: Preferences, newKey: String) {
        guard state == .idle else { settingsMessage = "Finish dictation before changing settings."; return }
        let pattern = #"^[A-Za-z0-9_.-]{1,100}$"#
        guard draft.cloudModel.range(of: pattern, options: .regularExpression) != nil,
              draft.cleanupModel.range(of: pattern, options: .regularExpression) != nil else {
            settingsMessage = "Enter valid cloud model names."; return
        }
        do {
            if !newKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { try APIKeyStore.save(newKey) }
            var saved = draft
            saved.vocabulary = String(saved.vocabulary.prefix(1000))
            UserDefaults.standard.set(try JSONEncoder().encode(saved), forKey: "voiceflow.preferences")
            preferences = saved
            refreshPermissions()
            settingsMessage = "Saved. Return to your text field to dictate."
        } catch { settingsMessage = error.localizedDescription }
    }
    func removeKey() {
        guard state == .idle else { return }
        do { try APIKeyStore.save(""); settingsMessage = "API key removed from Keychain." }
        catch { settingsMessage = error.localizedDescription }
    }
    func start(target: FocusTarget) throws {
        guard state == .idle else { return }
        try target.validate()
        guard microphoneAllowed else { throw FlowError.message("Open Settings and grant Microphone permission first.") }
        if !preferences.onDevice || preferences.cloudCleanup {
            let key = try APIKeyStore.read()
            if key.isEmpty { throw FlowError.message("Save an OpenAI API key, or choose local speech with cloud cleanup off.") }
        }
        let id = UUID()
        sessionID = id
        self.target = target
        recordingPreferences = preferences
        silence = SilencePolicy(started: ProcessInfo.processInfo.systemUptime,
                                maximumDuration: preferences.onDevice ? 55 : 300)
        let capture = AudioCapture()
        self.capture = capture
        do {
            try capture.start(onDevice: preferences.onDevice, locale: preferences.locale, vocabulary: preferences.vocabulary,
                onLevel: { [weak self] level in
                    Task { @MainActor in
                        guard let self, self.sessionID == id, self.state == .listening else { return }
                        self.silence.observe(rms: level, now: ProcessInfo.processInfo.systemUptime)
                    }
                }, onFailure: { [weak self] error in
                    Task { @MainActor in
                        guard let self, self.sessionID == id, self.state == .listening else { return }
                        self.cancel(); self.report(error)
                    }
                })
            state = .listening; status = "Listening…"
            hud.show("Listening…", detail: "Release Control and speak. Pause for 2 seconds to finish.")
        } catch {
            capture.cancel(); self.capture = nil; self.target = nil
            throw error
        }
    }
    private func tick() {
        guard state == .listening else { return }
        switch silence.decision(now: ProcessInfo.processInfo.systemUptime) {
        case .keepRecording: break
        case .finish: finish()
        case .cancelNoSpeech: cancel(); hud.show("No speech detected", detail: "Check your microphone and try again.", seconds: 4)
        }
    }
    func finish() {
        guard state == .listening, let capture, let target else { return }
        state = .processing; status = "Transcribing…"
        hud.show("Turning speech into text…", detail: "Keep the original field focused.")
        capture.stopInput()
        let id = sessionID
        let prefs = recordingPreferences
        work = Task { [weak self] in
            guard let self else { return }
            defer { capture.cancel() }
            do {
                let key: String
                if !prefs.onDevice || prefs.cloudCleanup { key = try APIKeyStore.read() }
                else { key = "" }
                let raw: String
                if prefs.onDevice { raw = try await capture.finishLocal() }
                else {
                    let language = prefs.locale.components(separatedBy: CharacterSet(charactersIn: "-_"))[0]
                    raw = try await self.cloud.transcribe(wav: capture.waveData(), model: prefs.cloudModel,
                                                          language: language, vocabulary: prefs.vocabulary, key: key)
                }
                try Task.checkCancellation()
                guard self.sessionID == id else { return }
                var result = raw
                var cleanupFailed = false
                if prefs.cloudCleanup && !raw.isEmpty {
                    self.status = "Polishing your words…"
                    self.hud.show("Polishing your words…", detail: "Your transcript is being edited by the selected cloud model.")
                    do { result = try await self.cloud.clean(raw, model: prefs.cleanupModel, vocabulary: prefs.vocabulary, key: key) }
                    catch is CancellationError { throw CancellationError() }
                    catch { cleanupFailed = true }
                }
                try Task.checkCancellation()
                guard self.sessionID == id else { return }
                self.originalTranscript = raw
                self.lastTranscript = result
                guard !result.isEmpty else { throw FlowError.message("No clear speech was detected.") }
                try await self.waitForModifiers()
                try Task.checkCancellation()
                guard self.sessionID == id else { return }
                try await target.insert(result)
                guard self.sessionID == id else { return }
                self.state = .idle; self.capture = nil; self.target = nil
                self.status = cleanupFailed ? "Original transcript inserted; cloud cleanup was unavailable." : "Text inserted"
                self.hud.show(cleanupFailed ? "Original wording inserted" : "Text inserted",
                              detail: cleanupFailed ? "Cloud cleanup failed. Your original words were kept." : "Ready for your next thought.",
                              error: cleanupFailed, seconds: cleanupFailed ? 6 : 2)
            } catch is CancellationError { }
            catch {
                guard self.sessionID == id else { return }
                self.state = .idle; self.capture = nil; self.target = nil
                self.report(error)
            }
        }
    }
    private func waitForModifiers() async throws {
        for _ in 0..<75 {
            if NSEvent.modifierFlags.intersection([.control, .option, .shift, .command]).isEmpty { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        throw FlowError.message("Release the modifier keys, then choose Insert last transcript from the menu.")
    }
    func insertLast(target: FocusTarget) {
        guard state == .idle, !lastTranscript.isEmpty else { return }
        state = .processing
        let id = UUID(); sessionID = id
        work = Task { [weak self] in
            guard let self else { return }
            do {
                try await self.waitForModifiers()
                try Task.checkCancellation()
                guard self.sessionID == id else { return }
                try await target.insert(self.lastTranscript)
                guard self.sessionID == id else { return }
                self.state = .idle; self.status = "Text inserted"
                self.hud.show("Text inserted", detail: "", seconds: 2)
            } catch is CancellationError { }
            catch { if self.sessionID == id { self.state = .idle; self.report(error) } }
        }
    }
    func cancel() {
        guard state != .idle else { return }
        sessionID = UUID(); work?.cancel(); work = nil
        capture?.cancel(); capture = nil; target = nil
        state = .idle; status = "Cancelled"
        hud.show("Cancelled", detail: "The pending result was discarded.", seconds: 2)
    }
    func report(_ error: Error) { status = error.localizedDescription; hud.show("Dictation needs attention", detail: status, error: true, seconds: 8) }
    func shutdown() { cancel(); hold.stop(); timer?.invalidate(); timer = nil; cloud.close(); hud.hide() }
}
