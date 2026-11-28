import Foundation

public enum SpeechProvider: String, Codable, CaseIterable, Sendable {
    case local, cloud
}

public struct MicrophoneSession: Codable, Equatable, Sendable {
    public var id: UUID
    public var expiresAt: Date
    public var heartbeatAt: Date
    public var provider: SpeechProvider

    public init(now: Date, provider: SpeechProvider) {
        id = UUID()
        expiresAt = now.addingTimeInterval(300)
        heartbeatAt = now
        self.provider = provider
    }

    public func isLive(at now: Date) -> Bool {
        now < expiresAt && now.timeIntervalSince(heartbeatAt) >= -2
            && now.timeIntervalSince(heartbeatAt) < 4
    }
}

public enum RequestPhase: String, Codable, Sendable {
    case requested, recording, processing, ready, consumed, cancelled, failed
    public var isBusy: Bool { self == .requested || self == .recording || self == .processing }
}

public struct DictationRequest: Codable, Equatable, Sendable {
    public var id: UUID
    public var sessionID: UUID
    public var keyboardID: UUID
    public var contextID: String
    public var createdAt: Date
    public var expiresAt: Date
    public var phase: RequestPhase
    public var stopRequested: Bool
    public var text: String?
    public var notice: String?

    public init(session: MicrophoneSession, keyboardID: UUID, contextID: String, now: Date) {
        id = UUID()
        sessionID = session.id
        self.keyboardID = keyboardID
        self.contextID = contextID
        createdAt = now
        expiresAt = min(session.expiresAt, now.addingTimeInterval(120))
        phase = .requested
        stopRequested = false
    }
}

public enum MailboxError: LocalizedError {
    case unavailable, sessionExpired, busy, stale, invalidText
    public var errorDescription: String? {
        switch self {
        case .unavailable: return "Shared keyboard storage is unavailable. Check App Group signing and Full Access."
        case .sessionExpired: return "Open VoiceFlow and start a new microphone session."
        case .busy: return "Another dictation is still finishing."
        case .stale: return "This dictation no longer matches the current field or session."
        case .invalidText: return "No usable dictation text was returned."
        }
    }
}

public struct MailboxState: Codable, Sendable {
    public var version = 1
    public var session: MicrophoneSession?
    public var request: DictationRequest?
    public init() {}

    public mutating func expire(at now: Date) {
        guard let session, session.isLive(at: now) else {
            self.session = nil
            request = nil
            return
        }
        if let request, request.expiresAt <= now || request.sessionID != session.id {
            self.request = nil
        }
    }

    public mutating func begin(keyboardID: UUID, contextID: String, now: Date) throws -> DictationRequest {
        expire(at: now)
        guard let session, session.isLive(at: now) else { throw MailboxError.sessionExpired }
        guard request?.phase.isBusy != true else { throw MailboxError.busy }
        let value = DictationRequest(session: session, keyboardID: keyboardID, contextID: contextID, now: now)
        request = value
        return value
    }

    public mutating func transition(id: UUID, sessionID: UUID, to phase: RequestPhase, now: Date) throws {
        guard let live = session, live.id == sessionID, live.isLive(at: now),
              var pending = request, pending.id == id, pending.sessionID == sessionID,
              pending.expiresAt > now, pending.phase.isBusy else { throw MailboxError.stale }
        let allowed = (pending.phase == .requested && phase == .recording)
            || (pending.phase == .recording && phase == .processing)
        guard allowed else { throw MailboxError.stale }
        pending.phase = phase
        request = pending
    }

    public mutating func complete(id: UUID, sessionID: UUID, text: String, notice: String?, now: Date) throws {
        guard let session, session.id == sessionID, session.isLive(at: now),
              var value = request, value.id == id, value.sessionID == sessionID,
              value.phase == .processing, value.expiresAt > now else { throw MailboxError.stale }
        let cleaned = Self.insertionText(text)
        guard !cleaned.isEmpty, cleaned.count <= 12_000 else { throw MailboxError.invalidText }
        value.phase = .ready
        value.text = cleaned
        value.notice = notice
        value.expiresAt = min(session.expiresAt, now.addingTimeInterval(45))
        request = value
    }

    /// Durable single-use claim. UIKit insertion occurs after this transaction.
    /// A crash between claim and insert may lose an insertion; it cannot duplicate it.
    public mutating func claim(id: UUID, sessionID: UUID, keyboardID: UUID, contextID: String, now: Date) throws -> String {
        guard let session, session.id == sessionID, session.isLive(at: now),
              var value = request, value.id == id, value.sessionID == sessionID,
              value.keyboardID == keyboardID, value.contextID == contextID,
              value.phase == .ready, value.expiresAt > now, let text = value.text else { throw MailboxError.stale }
        value.phase = .consumed
        value.text = nil
        request = value
        return text
    }

    public mutating func cancel(id: UUID) {
        guard var value = request, value.id == id, value.phase != .consumed else { return }
        value.phase = .cancelled
        value.text = nil
        request = value
    }

    public static func insertionText(_ text: String) -> String {
        // Automatic dictation never emits Return/Tab action characters.
        text.components(separatedBy: .whitespacesAndNewlines)
            .map { $0.unicodeScalars.filter { !CharacterSet.controlCharacters.contains($0) }.map(String.init).joined() }
            .filter { !$0.isEmpty }.joined(separator: " ")
    }
}
