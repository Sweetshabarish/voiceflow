import SwiftUI
import UIKit
import AVFoundation
import Speech
import VoiceFlowShared

struct AppPreferences: Codable {
    var provider: SpeechProvider = .local
    var locale = "en-US"
    var vocabulary = "VoiceFlow, ChatGPT, Claude"
    var cloudCleanup = false
}

@MainActor
final class SessionController: ObservableObject {
    @Published var preferences: AppPreferences {
        didSet { if let data = try? JSONEncoder().encode(preferences) { UserDefaults.standard.set(data, forKey: "preferences") } }
    }
    @Published private(set) var session: MicrophoneSession?
    @Published private(set) var status = "Ready when you are"
    @Published private(set) var draft = ""
    @Published private(set) var latest = ""
    @Published private(set) var original = ""
    @Published private(set) var notice = ""
    @Published private(set) var remaining = 0
    @Published private(set) var recording = false
    @Published private(set) var preparing = false
    private let engine = AVAudioEngine()
    private let capture = AudioCapture()
    private var mailbox: Mailbox?
    private var pollTimer: Timer?
    private var request: DictationRequest?
    private var recognizer: SFSpeechRecognizer?
    private var speechRequest: SFSpeechAudioBufferRecognitionRequest?
    private var speechTask: SFSpeechRecognitionTask?
    private var processingTask: Task<Void, Never>?
    private var finalTimeout: Task<Void, Never>?
    private var sessionPreferences = AppPreferences()
    private let hostID = UUID()
    private var recordingStarted = Date()
    private var observers: [NSObjectProtocol] = []
    private var tapInstalled = false
    private var recognizedRequestID: UUID?

    init() {
        preferences = UserDefaults.standard.data(forKey: "preferences").flatMap { try? JSONDecoder().decode(AppPreferences.self, from: $0) } ?? AppPreferences()
        do {
            mailbox = try Mailbox.configured()
            try mailbox?.transaction { $0.session = nil; $0.request = nil }
        } catch { notice = error.localizedDescription }
        for name in [AVAudioSession.interruptionNotification, AVAudioSession.routeChangeNotification, AVAudioSession.mediaServicesWereResetNotification] {
            observers.append(NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { [weak self] notification in
                if name == AVAudioSession.interruptionNotification,
                   notification.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt != AVAudioSession.InterruptionType.began.rawValue { return }
                if name == AVAudioSession.routeChangeNotification {
                    let reason = notification.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt
                    if reason == AVAudioSession.RouteChangeReason.categoryChange.rawValue || reason == AVAudioSession.RouteChangeReason.override.rawValue { return }
                }
                Task { @MainActor in
                    guard self?.session != nil else { return }
                    self?.stopSession(message: "Audio was interrupted or the microphone changed. Start a new session.")
                }
            })
        }
    }

    func startSession() async {
        guard session == nil, !preparing, UIApplication.shared.applicationState == .active else { return }
        preparing = true
        defer { preparing = false }
        notice = ""
        do {
            guard mailbox != nil else { throw MailboxError.unavailable }
            if preferences.provider == .cloud || preferences.cloudCleanup {
                guard !(try KeychainStore.read()).isEmpty else { throw VoiceError.message("Save your OpenAI API key before enabling cloud features.") }
            }
            guard await AVAudioApplication.requestRecordPermission() else { throw VoiceError.message("Microphone permission is required. Enable it in iOS Settings.") }
            if preferences.provider == .local {
                let permission = await withCheckedContinuation { continuation in
                    SFSpeechRecognizer.requestAuthorization { continuation.resume(returning: $0) }
                }
                guard permission == .authorized else { throw VoiceError.message("Speech recognition permission is required for local mode.") }
                guard let speech = SFSpeechRecognizer(locale: Locale(identifier: preferences.locale)), speech.supportsOnDeviceRecognition, speech.isAvailable else {
                    throw VoiceError.message("On-device speech is unavailable for this language/device. Choose another language or explicitly select Cloud.")
                }
                recognizer = speech
            }
            guard UIApplication.shared.applicationState == .active else { throw VoiceError.message("Open VoiceFlow to start a microphone session.") }
            let audio = AVAudioSession.sharedInstance()
            try audio.setCategory(.playAndRecord, mode: .measurement, options: [.mixWithOthers, .allowBluetooth])
            try audio.setActive(true)
            let input = engine.inputNode
            let format = input.outputFormat(forBus: 0)
            guard format.sampleRate > 0, format.channelCount > 0 else { throw VoiceError.message("No usable microphone was found.") }
            input.installTap(onBus: 0, bufferSize: 1024, format: format) { [capture] buffer, _ in capture.append(buffer) }
            tapInstalled = true
            engine.prepare()
            try engine.start()
            sessionPreferences = preferences
            let value = MicrophoneSession(now: Date(), provider: preferences.provider)
            try mailbox?.transaction { $0.session = value; $0.request = nil }
            session = value
            remaining = 300
            status = "Microphone session active"
            pollTimer = Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { [weak self] _ in
                Task { @MainActor in self?.tick() }
            }
        } catch { stopSession(message: error.localizedDescription) }
    }

    func stopSession(message: String = "Microphone session stopped") {
        pollTimer?.invalidate(); pollTimer = nil
        abortRequest()
        engine.stop()
        if tapInstalled { engine.inputNode.removeTap(onBus: 0); tapInstalled = false }
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        try? mailbox?.transaction { $0.session = nil; $0.request = nil }
        session = nil; remaining = 0; status = "Session inactive"; notice = message
    }

    func dictateHere() {
        guard let mailbox, session != nil else { return }
        if recording { finishRecording(); return }
        do { _ = try mailbox.transaction { try $0.begin(keyboardID: hostID, contextID: "host-app", now: Date()) } }
        catch { notice = error.localizedDescription }
    }

    func cancelDictation() {
        if let request { try? mailbox?.transaction { $0.cancel(id: request.id) } }
        abortRequest(); status = "Microphone session active"
    }

    private func tick() {
        guard var session, let mailbox else { return }
        let now = Date()
        guard session.isLive(at: now), engine.isRunning else { stopSession(message: "Session expired or was suspended. The microphone is off."); return }
        do {
            session.heartbeatAt = now
            let state = try mailbox.transaction { state -> MailboxState in
                guard state.session?.id == session.id else { throw MailboxError.sessionExpired }
                state.session = session
                if let request = state.request, request.expiresAt <= now { state.cancel(id: request.id) }
                return state
            }
            self.session = session
            remaining = max(0, Int(session.expiresAt.timeIntervalSince(now)))
            if let current = request {
                guard state.request?.id == current.id, state.request?.phase != .cancelled else { abortRequest(); status = "Dictation cancelled"; return }
                let meter = capture.state()
                if let error = meter.error { failRequest(error); return }
                if recording && (state.request?.stopRequested == true || now.timeIntervalSince(recordingStarted) >= 50
                    || (meter.hasSpeech && now.timeIntervalSince(meter.lastVoice) >= 2.2)) { finishRecording() }
                else if recording && !meter.hasSpeech && now.timeIntervalSince(recordingStarted) >= 8 { failRequest("No speech detected. Tap the microphone and try again.") }
            } else if let next = state.request, next.phase == .requested, next.sessionID == session.id {
                try beginRecording(next)
            }
        } catch { stopSession(message: error.localizedDescription) }
    }

    private func beginRecording(_ value: DictationRequest) throws {
        guard let mailbox else { throw MailboxError.unavailable }
        try mailbox.transaction { try $0.transition(id: value.id, sessionID: value.sessionID, to: .recording, now: Date()) }
        request = value; recognizedRequestID = nil; draft = ""; notice = ""; recordingStarted = Date()
        if sessionPreferences.provider == .local {
            guard let recognizer, recognizer.supportsOnDeviceRecognition else { throw VoiceError.message("On-device speech is no longer available.") }
            let speech = SFSpeechAudioBufferRecognitionRequest()
            speech.requiresOnDeviceRecognition = true
            speech.shouldReportPartialResults = true
            speech.addsPunctuation = true
            speech.contextualStrings = sessionPreferences.vocabulary.split(separator: ",").map { String($0).trimmingCharacters(in: .whitespaces) }
            speechRequest = speech
            speechTask = recognizer.recognitionTask(with: speech) { [weak self] result, error in
                Task { @MainActor in
                    guard let self, self.request?.id == value.id else { return }
                    if let result {
                        self.draft = result.bestTranscription.formattedString
                        if result.isFinal {
                            if self.recording { self.finishRecording() }
                            self.finalTimeout?.cancel()
                            self.processRecognized(self.draft, request: value)
                            return
                        }
                    }
                    if let error { self.failRequest("On-device recognition stopped: " + error.localizedDescription) }
                }
            }
            try capture.begin(local: speech, cloud: false, format: engine.inputNode.outputFormat(forBus: 0))
        } else {
            try capture.begin(local: nil, cloud: true, format: engine.inputNode.outputFormat(forBus: 0))
        }
        recording = true; status = "Listening — pause to finish"
    }

    private func finishRecording() {
        guard recording, let value = request else { return }
        recording = false; status = "Transcribing…"
        let pcm = capture.detach()
        do { try mailbox?.transaction { try $0.transition(id: value.id, sessionID: value.sessionID, to: .processing, now: Date()) } }
        catch { failRequest(error.localizedDescription); return }
        if sessionPreferences.provider == .local {
            speechRequest?.endAudio()
            finalTimeout = Task { [weak self] in
                try? await Task.sleep(nanoseconds: 10_000_000_000)
                guard !Task.isCancelled, self?.request?.id == value.id else { return }
                self?.failRequest("Recognition did not finish. The partial text remains visible in VoiceFlow.")
            }
        } else {
            processingTask = Task { [weak self] in
                guard let self else { return }
                do {
                    let raw = try await CloudSpeech.transcribe(pcm16: pcm, locale: sessionPreferences.locale, vocabulary: sessionPreferences.vocabulary, key: KeychainStore.read())
                    guard !Task.isCancelled, self.request?.id == value.id else { return }
                    self.processRecognized(raw, request: value)
                } catch { if !Task.isCancelled { self.failRequest(error.localizedDescription) } }
            }
        }
    }

    private func processRecognized(_ raw: String, request value: DictationRequest) {
        guard request?.id == value.id, recognizedRequestID != value.id else { return }
        recognizedRequestID = value.id
        original = raw
        let settings = sessionPreferences
        processingTask = Task { [weak self] in
            guard let self else { return }
            var text = raw
            var warning: String?
            if settings.cloudCleanup {
                status = "Polishing your words…"
                do { text = try await CloudSpeech.cleanup(raw, vocabulary: settings.vocabulary, key: KeychainStore.read()) }
                catch { warning = "Cleanup failed; original words kept. " + error.localizedDescription }
            }
            guard !Task.isCancelled, self.request?.id == value.id else { return }
            do {
                try mailbox?.transaction { try $0.complete(id: value.id, sessionID: value.sessionID, text: text, notice: warning, now: Date()) }
                latest = text; notice = warning ?? "Ready in your keyboard. Keep the same text field selected."
                if value.keyboardID == hostID {
                    _ = try mailbox?.transaction { try $0.claim(id: value.id, sessionID: value.sessionID, keyboardID: hostID, contextID: "host-app", now: Date()) }
                }
                self.request = nil; speechRequest = nil; speechTask = nil
                status = "Microphone session active"
            } catch { failRequest(error.localizedDescription) }
        }
    }

    private func failRequest(_ message: String) {
        if let request {
            try? mailbox?.transaction { state in
                if state.request?.id == request.id {
                    state.request?.phase = .failed; state.request?.text = nil; state.request?.notice = message
                }
            }
        }
        abortRequest(); notice = message; status = "Dictation needs attention"
    }

    private func abortRequest() {
        _ = capture.detach(); recording = false
        finalTimeout?.cancel(); finalTimeout = nil
        processingTask?.cancel(); processingTask = nil
        request = nil
        recognizedRequestID = nil
        speechRequest?.endAudio(); speechRequest = nil
        speechTask?.cancel(); speechTask = nil
    }
}
