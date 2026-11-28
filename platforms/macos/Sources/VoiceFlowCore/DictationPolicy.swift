import Foundation

/// A long hold activates once. Releasing Control only rearms the gesture.
public struct HoldGesture {
    private var control = false
    private var started: TimeInterval?
    private var disqualified = false
    private var fired = false
    private var keys = Set<UInt16>()
    public init() {}

    public mutating func seed(control: Bool) {
        self.control = control
        started = nil
        disqualified = control
        fired = false
        keys.removeAll()
    }
    public mutating func flags(control: Bool, otherModifier: Bool, now: TimeInterval) {
        if control && !self.control {
            started = now
            disqualified = otherModifier || !keys.isEmpty
            fired = false
        }
        if control && otherModifier { disqualified = true }
        if !control { started = nil; disqualified = false; fired = false }
        self.control = control
    }
    public mutating func key(_ code: UInt16, down: Bool) {
        if down { keys.insert(code); if control { disqualified = true } }
        else { keys.remove(code) }
    }
    public mutating func due(now: TimeInterval) -> Bool {
        guard control, !disqualified, !fired, let started, now - started >= 2 else { return false }
        fired = true
        return true
    }
}

public struct SilencePolicy {
    public enum Decision: Equatable { case keepRecording, finish, cancelNoSpeech }
    private var started: TimeInterval
    private var lastSpeech: TimeInterval?
    public var maximumDuration: TimeInterval
    public init(started: TimeInterval, maximumDuration: TimeInterval = 55) {
        self.started = started; self.maximumDuration = maximumDuration
    }
    public mutating func observe(rms: Double, now: TimeInterval) {
        if rms.isFinite && rms >= 0.006 { lastSpeech = now }
    }
    public func decision(now: TimeInterval) -> Decision {
        if let lastSpeech {
            if now - lastSpeech >= 2.2 || now - started >= maximumDuration { return .finish }
        } else if now - started >= 8 { return .cancelNoSpeech }
        return .keepRecording
    }
}

public enum TextPolicy {
    public enum ChunkError: Error { case characterTooLong }
    public static func unicodeChunks(_ text: String, maximumUnits: Int = 20) throws -> [String] {
        var chunks = [String]()
        var current = ""
        for character in text {
            let fragment = String(character)
            guard fragment.utf16.count <= maximumUnits else { throw ChunkError.characterTooLong }
            if current.utf16.count + fragment.utf16.count > maximumUnits {
                chunks.append(current); current = ""
            }
            current += fragment
        }
        if !current.isEmpty { chunks.append(current) }
        return chunks
    }
    /// No Return/Tab/control key injection: destination apps must not submit text.
    public static func literal(_ text: String) -> String {
        String(text.unicodeScalars.map { scalar -> Character in
            CharacterSet.controlCharacters.contains(scalar) ? " " : Character(String(scalar))
        }).trimmingCharacters(in: .whitespacesAndNewlines)
    }
    public static func acceptCleanup(_ edited: String, original: String) -> Bool {
        CleanupGuard.accepts(original: original, edited: edited)
    }
}

public enum WAV {
    public static func pcm16Mono(_ pcm: Data, sampleRate: UInt32 = 16_000) -> Data {
        precondition(pcm.count <= Int(UInt32.max) - 36 && pcm.count.isMultiple(of: 2))
        var data = Data()
        func text(_ value: String) { data.append(contentsOf: value.utf8) }
        func u16(_ value: UInt16) { var little = value.littleEndian; withUnsafeBytes(of: &little) { data.append(contentsOf: $0) } }
        func u32(_ value: UInt32) { var little = value.littleEndian; withUnsafeBytes(of: &little) { data.append(contentsOf: $0) } }
        text("RIFF"); u32(UInt32(pcm.count) + 36); text("WAVEfmt ")
        u32(16); u16(1); u16(1); u32(sampleRate); u32(sampleRate * 2); u16(2); u16(16)
        text("data"); u32(UInt32(pcm.count)); data.append(pcm)
        return data
    }
}
