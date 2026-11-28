import XCTest
@testable import VoiceFlowShared

final class DictationProtocolTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_800_000_000)

    private func readyState() throws -> (MailboxState, DictationRequest) {
        var state = MailboxState()
        state.session = MicrophoneSession(now: now, provider: .local)
        let request = try state.begin(keyboardID: UUID(), contextID: "document-and-selection-hash", now: now)
        try state.transition(id: request.id, sessionID: request.sessionID, to: .recording, now: now)
        try state.transition(id: request.id, sessionID: request.sessionID, to: .processing, now: now)
        try state.complete(id: request.id, sessionID: request.sessionID, text: "Hello world.", notice: nil, now: now)
        return (state, request)
    }

    func testResultCanBeClaimedOnlyOnce() throws {
        var (state, request) = try readyState()
        let claim = { (state: inout MailboxState) throws -> String in
            try state.claim(id: request.id, sessionID: request.sessionID, keyboardID: request.keyboardID, contextID: request.contextID, now: self.now)
        }
        XCTAssertEqual(try claim(&state), "Hello world.")
        XCTAssertThrowsError(try claim(&state))
        XCTAssertNil(state.request?.text)
    }

    func testChangedFieldOrKeyboardCannotClaim() throws {
        var (state, request) = try readyState()
        XCTAssertThrowsError(try state.claim(id: request.id, sessionID: request.sessionID, keyboardID: request.keyboardID, contextID: "other-field", now: now))
        XCTAssertThrowsError(try state.claim(id: request.id, sessionID: request.sessionID, keyboardID: UUID(), contextID: request.contextID, now: now))
        XCTAssertEqual(state.request?.phase, .ready)
    }

    func testExpiredHeartbeatOrSessionCannotInsert() throws {
        var (state, request) = try readyState()
        XCTAssertThrowsError(try state.claim(id: request.id, sessionID: request.sessionID, keyboardID: request.keyboardID, contextID: request.contextID, now: now.addingTimeInterval(5)))
        state.expire(at: now.addingTimeInterval(301))
        XCTAssertNil(state.session)
        XCTAssertNil(state.request)
    }

    func testOldWorkerCannotPublishIntoNewSession() throws {
        var (state, old) = try readyState()
        state.session = MicrophoneSession(now: now, provider: .cloud)
        XCTAssertThrowsError(try state.complete(id: old.id, sessionID: old.sessionID, text: "stale", notice: nil, now: now))
    }

    func testCancelledRequestCannotPublish() throws {
        var (state, request) = try readyState()
        state.cancel(id: request.id)
        XCTAssertThrowsError(try state.complete(id: request.id, sessionID: request.sessionID, text: "late", notice: nil, now: now))
        XCTAssertNil(state.request?.text)
    }

    func testBusyRequestCannotBeOverwritten() throws {
        var state = MailboxState()
        state.session = MicrophoneSession(now: now, provider: .local)
        _ = try state.begin(keyboardID: UUID(), contextID: "one", now: now)
        XCTAssertThrowsError(try state.begin(keyboardID: UUID(), contextID: "two", now: now))
    }

    func testAutomaticInsertionRemovesActionCharacters() {
        XCTAssertEqual(MailboxState.insertionText("one\n\ttwo\rthree\u{0}"), "one two three")
    }

    func testCleanupRetainsNumbersAndNegations() {
        XCTAssertTrue(CleanupGuard.accepts(original: "please send 25 units do not change price", edited: "Please send 25 units. Do not change the price."))
        XCTAssertFalse(CleanupGuard.accepts(original: "do not send 25 units", edited: "Send 25 units."))
        XCTAssertFalse(CleanupGuard.accepts(original: "set to -25", edited: "Set to 25."))
    }

    func testClaimSurvivesMailboxReloadWithoutReplay() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let store = try Mailbox(directory: directory)
        let (ready, request) = try readyState()
        try store.transaction { $0 = ready }
        _ = try store.transaction { try $0.claim(id: request.id, sessionID: request.sessionID, keyboardID: request.keyboardID, contextID: request.contextID, now: now) }
        let reloaded = try Mailbox(directory: directory)
        XCTAssertThrowsError(try reloaded.transaction { try $0.claim(id: request.id, sessionID: request.sessionID, keyboardID: request.keyboardID, contextID: request.contextID, now: now) })
    }
}
