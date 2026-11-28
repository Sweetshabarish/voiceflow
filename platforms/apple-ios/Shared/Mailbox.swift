import Foundation
#if canImport(Darwin)
import Darwin
#elseif canImport(Glibc)
import Glibc
#endif

/// Cross-process, locked, atomic mailbox. No key or audio is stored here.
public final class Mailbox: @unchecked Sendable {
    private let directory: URL
    private let file: URL
    private let localLock = NSLock()

    public init(directory: URL) throws {
        self.directory = directory
        self.file = directory.appendingPathComponent("mailbox-v1.json")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }

    public static func configured() throws -> Mailbox {
        #if os(iOS) || os(macOS)
        guard let group = Bundle.main.object(forInfoDictionaryKey: "VoiceFlowAppGroup") as? String,
              !group.contains("$("),
              let container = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group)
        else { throw MailboxError.unavailable }
        return try Mailbox(directory: container.appendingPathComponent("VoiceFlow", isDirectory: true))
        #else
        throw MailboxError.unavailable
        #endif
    }

    @discardableResult
    public func transaction<T>(_ body: (inout MailboxState) throws -> T) throws -> T {
        localLock.lock()
        defer { localLock.unlock() }
        #if canImport(Darwin) || canImport(Glibc)
        let descriptor = open(directory.appendingPathComponent("mailbox.lock").path, O_CREAT | O_RDWR, 0o600)
        guard descriptor >= 0 else { throw MailboxError.unavailable }
        defer { close(descriptor) }
        guard flock(descriptor, LOCK_EX) == 0 else { throw MailboxError.unavailable }
        defer { flock(descriptor, LOCK_UN) }
        #endif
        var state: MailboxState
        if FileManager.default.fileExists(atPath: file.path) {
            let data = try Data(contentsOf: file)
            guard data.count < 256_000 else { throw MailboxError.unavailable }
            state = try JSONDecoder().decode(MailboxState.self, from: data)
            guard state.version == 1 else { throw MailboxError.unavailable }
        } else {
            state = MailboxState()
        }
        let result = try body(&state)
        let encoded = try JSONEncoder().encode(state)
        #if os(iOS)
        try encoded.write(to: file, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        #else
        try encoded.write(to: file, options: .atomic)
        #endif
        return result
    }

    public func snapshot(now: Date = Date()) throws -> MailboxState {
        try transaction { state in state.expire(at: now); return state }
    }
}
