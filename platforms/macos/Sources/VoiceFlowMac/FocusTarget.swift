import AppKit
import ApplicationServices
import VoiceFlowCore

enum FlowError: LocalizedError {
    case message(String)
    var errorDescription: String? { if case .message(let value) = self { return value }; return nil }
}

struct FocusTarget {
    let pid: pid_t
    let element: AXUIElement
    let selection: CFRange?

    private static func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else { return nil }
        return value
    }
    private static func focused(_ pid: pid_t) -> AXUIElement? {
        guard let value = attribute(AXUIElementCreateApplication(pid), kAXFocusedUIElementAttribute),
              CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
        return unsafeBitCast(value, to: AXUIElement.self)
    }
    private static func range(_ element: AXUIElement) -> CFRange? {
        guard let value = attribute(element, kAXSelectedTextRangeAttribute),
              CFGetTypeID(value) == AXValueGetTypeID() else { return nil }
        let ax = unsafeBitCast(value, to: AXValue.self)
        var result = CFRange()
        return AXValueGetValue(ax, .cfRange, &result) ? result : nil
    }
    private static func validateEditable(_ element: AXUIElement) throws {
        let role = attribute(element, kAXRoleAttribute) as? String ?? ""
        let subrole = attribute(element, kAXSubroleAttribute) as? String ?? ""
        let protected = (attribute(element, "AXProtectedContent") as? NSNumber)?.boolValue == true
        guard !protected, subrole != "AXSecureTextField", role != "AXSecureTextField" else {
            throw FlowError.message("VoiceFlow does not dictate into password or protected fields.")
        }
        var settable: DarwinBoolean = false
        let canSet = AXUIElementIsAttributeSettable(element, kAXSelectedTextAttribute as CFString, &settable) == .success && settable.boolValue
        guard canSet || (["AXTextField", "AXTextArea", "AXComboBox"].contains(role) && range(element) != nil) else {
            throw FlowError.message("Click an accessible editable text field before starting dictation.")
        }
    }
    static func capture() throws -> FocusTarget {
        guard AXIsProcessTrusted() else { throw FlowError.message("Enable Accessibility for VoiceFlow in System Settings first.") }
        guard let app = NSWorkspace.shared.frontmostApplication, app.processIdentifier != getpid(),
              let field = focused(app.processIdentifier) else {
            throw FlowError.message("Click a text field in another app, then hold Control alone for two seconds.")
        }
        try validateEditable(field)
        return FocusTarget(pid: app.processIdentifier, element: field, selection: range(field))
    }
    func validate(checkSelection: Bool = true) throws {
        guard AXIsProcessTrusted(), NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
              let current = Self.focused(pid), CFEqual(current, element) else {
            throw FlowError.message("The destination changed. Return to your field and choose Insert last transcript from the menu.")
        }
        try Self.validateEditable(current)
        if checkSelection, let saved = selection, let now = Self.range(current),
           saved.location != now.location || saved.length != now.length {
            throw FlowError.message("The cursor or selection moved. Choose Insert last transcript in your intended field.")
        }
    }
    func insert(_ text: String) async throws {
        try validate()
        let value = TextPolicy.literal(text)
        guard !value.isEmpty else { return }
        var settable: DarwinBoolean = false
        if AXUIElementIsAttributeSettable(element, kAXSelectedTextAttribute as CFString, &settable) == .success,
           settable.boolValue {
            let result = AXUIElementSetAttributeValue(element, kAXSelectedTextAttribute as CFString, value as CFString)
            if result == .success { return }
            // A failed write may have partially applied. Never retry it as key events.
            throw FlowError.message("The destination rejected direct insertion. The transcript remains in VoiceFlow.")
        }
        guard let source = CGEventSource(stateID: .hidSystemState) else {
            throw FlowError.message("macOS could not create a typing event.")
        }
        guard value.utf16.count <= 8192 else { throw FlowError.message("The transcript is too long for this destination. Use a shorter dictation.") }
        let chunks = try TextPolicy.unicodeChunks(value)
        for (index, chunk) in chunks.enumerated() {
            try Task.checkCancellation()
            // Selection changes after our first insertion; identity and secure-field
            // checks still apply to every short Unicode event batch.
            try validate(checkSelection: index == 0)
            guard let down = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: true),
                  let up = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: false) else {
                throw FlowError.message("Typing stopped. Some text may have been inserted; check your field before retrying.")
            }
            let units = Array(chunk.utf16)
            units.withUnsafeBufferPointer {
                down.keyboardSetUnicodeString(stringLength: $0.count, unicodeString: $0.baseAddress)
                up.keyboardSetUnicodeString(stringLength: $0.count, unicodeString: $0.baseAddress)
            }
            down.flags = []; up.flags = []
            down.postToPid(pid); up.postToPid(pid)
        }
    }
}
