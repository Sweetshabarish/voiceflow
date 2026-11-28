import XCTest
@testable import VoiceFlowCore

final class PolicyTests: XCTestCase {
    func testHoldStartsOnceAndReleaseDoesNotStopAnything() {
        var gesture = HoldGesture()
        gesture.flags(control: true, otherModifier: false, now: 0)
        XCTAssertFalse(gesture.due(now: 1.99))
        XCTAssertTrue(gesture.due(now: 2.01))
        XCTAssertFalse(gesture.due(now: 20))
        gesture.flags(control: false, otherModifier: false, now: 21)
        XCTAssertFalse(gesture.due(now: 22))
        gesture.flags(control: true, otherModifier: false, now: 23)
        XCTAssertTrue(gesture.due(now: 25.01))
    }
    func testShortcutDisqualifiesEntireHoldEvenAfterLetterRelease() {
        var gesture = HoldGesture()
        gesture.flags(control: true, otherModifier: false, now: 0)
        gesture.key(8, down: true)
        gesture.key(8, down: false)
        XCTAssertFalse(gesture.due(now: 10))
    }
    func testAlreadyHeldControlAndOtherModifiersDoNotActivate() {
        var gesture = HoldGesture()
        gesture.seed(control: true)
        XCTAssertFalse(gesture.due(now: 100))
        gesture.flags(control: false, otherModifier: false, now: 101)
        gesture.flags(control: true, otherModifier: true, now: 102)
        XCTAssertFalse(gesture.due(now: 105))
    }
    func testSilenceOnlyFinishesAfterSpeechAndEightSecondsWithoutSpeechCancels() {
        var policy = SilencePolicy(started: 10)
        XCTAssertEqual(policy.decision(now: 17.9), .keepRecording)
        XCTAssertEqual(policy.decision(now: 18), .cancelNoSpeech)
        policy.observe(rms: 0.03, now: 18)
        XCTAssertEqual(policy.decision(now: 20), .keepRecording)
        XCTAssertEqual(policy.decision(now: 20.21), .finish)
    }
    func testRecordingHasDurationBound() {
        var policy = SilencePolicy(started: 0, maximumDuration: 55)
        policy.observe(rms: 0.1, now: 54.9)
        XCTAssertEqual(policy.decision(now: 55), .finish)
    }
    func testControlCharactersCannotSubmitDestination() {
        XCTAssertEqual(TextPolicy.literal("Hello\r\nworld\t🙂\u{0}"), "Hello  world 🙂")
    }
    func testCleanupRejectsChangedNumbersAndEmptyResponses() {
        XCTAssertFalse(TextPolicy.acceptCleanup("Pay 800 today.", original: "pay 80 today"))
        XCTAssertFalse(TextPolicy.acceptCleanup("", original: "some words"))
        XCTAssertTrue(TextPolicy.acceptCleanup("Pay 80 today.", original: "pay 80 today"))
        XCTAssertFalse(TextPolicy.acceptCleanup("Set the value to 25.", original: "set the value to -25"))
        XCTAssertFalse(TextPolicy.acceptCleanup("Send 25 units.", original: "do not send 25 units"))
    }
    func testWavHeaderUsesActualMemoryPayloadLength() {
        let wav = WAV.pcm16Mono(Data([1, 0, 2, 0]))
        XCTAssertEqual(wav.count, 48)
        XCTAssertEqual(String(data: wav.prefix(4), encoding: .ascii), "RIFF")
        XCTAssertEqual(Array(wav[40..<44]), [4, 0, 0, 0])
        XCTAssertEqual(Array(wav.suffix(4)), [1, 0, 2, 0])
    }
    func testTypingChunksPreserveEmojiAndNeverSplitSurrogatePairs() throws {
        let text = String(repeating: "Hello 🙂 ", count: 10)
        let chunks = try TextPolicy.unicodeChunks(text)
        XCTAssertEqual(chunks.joined(), text)
        XCTAssertTrue(chunks.allSatisfy { $0.utf16.count <= 20 })
    }
}
