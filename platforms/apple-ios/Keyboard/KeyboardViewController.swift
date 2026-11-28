import UIKit
import CryptoKit
import VoiceFlowShared

final class KeyboardViewController: UIInputViewController {
    private let keyboardID = UUID()
    private var pending: DictationRequest?
    private var mailbox: Mailbox?
    private var timer: Timer?
    private var inserting = false
    private var shifted = true
    private var numbers = false
    private var alphabetButtons: [(UIButton, String)] = []
    private let status = UILabel()
    private let microphone = UIButton(type: .system)
    private let cancel = UIButton(type: .system)
    private let rows = UIStackView()
    private let background = UIColor(red: 0.063, green: 0.075, blue: 0.082, alpha: 1)
    private let lime = UIColor(red: 0.86, green: 0.97, blue: 0.61, alpha: 1)

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = background
        let root = UIStackView()
        root.axis = .vertical; root.spacing = 7
        root.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(root)
        NSLayoutConstraint.activate([
            root.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 6),
            root.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -6),
            root.topAnchor.constraint(equalTo: view.topAnchor, constant: 7),
            root.bottomAnchor.constraint(equalTo: view.bottomAnchor, constant: -6)
        ])
        let header = UIStackView(); header.axis = .horizontal; header.spacing = 8
        status.textColor = .white; status.font = .systemFont(ofSize: 12); status.numberOfLines = 2
        status.text = "voiceflow · type or dictate"
        status.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        microphone.setTitle(" Speak", for: .normal)
        microphone.setImage(UIImage(systemName: "mic.fill"), for: .normal)
        microphone.tintColor = .black; microphone.backgroundColor = lime
        microphone.layer.cornerRadius = 10
        microphone.titleLabel?.font = .systemFont(ofSize: 14, weight: .semibold)
        microphone.accessibilityLabel = "Start or finish dictation"
        microphone.addTarget(self, action: #selector(toggleMicrophone), for: .touchUpInside)
        microphone.widthAnchor.constraint(equalToConstant: 94).isActive = true
        cancel.setImage(UIImage(systemName: "xmark.circle"), for: .normal)
        cancel.tintColor = .lightGray; cancel.accessibilityLabel = "Cancel dictation"
        cancel.addTarget(self, action: #selector(cancelPressed), for: .touchUpInside)
        cancel.widthAnchor.constraint(equalToConstant: 32).isActive = true
        header.addArrangedSubview(status); header.addArrangedSubview(microphone); header.addArrangedSubview(cancel)
        header.heightAnchor.constraint(equalToConstant: 46).isActive = true
        root.addArrangedSubview(header)
        rows.axis = .vertical; rows.spacing = 6
        root.addArrangedSubview(rows)
        buildKeys()
        view.heightAnchor.constraint(equalToConstant: 278).isActive = true
    }

    override func viewWillAppear(_ animated: Bool) {
        super.viewWillAppear(animated)
        refreshMailboxAccess()
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in self?.poll() }
    }

    override func viewWillDisappear(_ animated: Bool) {
        cancelPending(message: nil)
        timer?.invalidate(); timer = nil
        super.viewWillDisappear(animated)
    }

    override func textWillChange(_ textInput: UITextInput?) {
        if !inserting { cancelPending(message: "Field changed. Tap Speak again.") }
    }

    override func selectionWillChange(_ textInput: UITextInput?) {
        if !inserting { cancelPending(message: "Selection changed. Tap Speak again.") }
    }

    private func refreshMailboxAccess() {
        guard hasFullAccess else {
            if pending != nil { cancelPending(message: nil) }
            mailbox = nil
            status.text = "Typing works. Enable Full Access for voice."
            return
        }
        if mailbox == nil {
            do { mailbox = try Mailbox.configured() }
            catch { status.text = "Voice setup unavailable. Open VoiceFlow." }
        }
    }

    private func fingerprint() -> String? {
        let proxy = textDocumentProxy
        let before = proxy.documentContextBeforeInput
        let after = proxy.documentContextAfterInput
        // Some hosts hide all context. Refuse automatic insertion in that case.
        guard before != nil || after != nil else { return nil }
        let parts = [proxy.documentIdentifier.uuidString,
                     String((before ?? "").suffix(160)), String((after ?? "").prefix(160)),
                     proxy.selectedText ?? ""]
        guard let data = try? JSONEncoder().encode(parts) else { return nil }
        return SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    @objc private func toggleMicrophone() {
        refreshMailboxAccess()
        guard hasFullAccess, let mailbox else {
            status.text = "Enable Full Access, then start a session in VoiceFlow."
            return
        }
        do {
            if let pending {
                try mailbox.transaction { state in
                    guard state.request?.id == pending.id else { throw MailboxError.stale }
                    state.request?.stopRequested = true
                }
                status.text = "Finishing… Keep this field selected."
            } else {
                guard let context = fingerprint() else { status.text = "This field hides its context. Dictate in VoiceFlow instead."; return }
                pending = try mailbox.transaction { try $0.begin(keyboardID: keyboardID, contextID: context, now: Date()) }
                status.text = "Starting microphone…"
            }
            poll()
        } catch { status.text = error.localizedDescription }
    }

    private func poll() {
        refreshMailboxAccess()
        guard hasFullAccess, let mailbox else { return }
        do {
            let state = try mailbox.snapshot()
            if let pending {
                guard let request = state.request, request.id == pending.id,
                      state.session?.id == pending.sessionID,
                      fingerprint() == pending.contextID else {
                    cancelPending(message: "Session or field changed. Tap Speak again.")
                    return
                }
                switch request.phase {
                case .requested: status.text = "Starting microphone…"
                case .recording: status.text = "Listening · pause or tap Finish"
                case .processing: status.text = "Writing your words…"
                case .ready:
                    guard let context = fingerprint(), context == pending.contextID else { throw MailboxError.stale }
                    let text = try mailbox.transaction {
                        try $0.claim(id: pending.id, sessionID: pending.sessionID, keyboardID: keyboardID, contextID: context, now: Date())
                    }
                    guard fingerprint() == context else {
                        self.pending = nil
                        status.text = "Field changed. Recover the latest text in VoiceFlow."
                        return
                    }
                    // No await or dispatch between the final context check and UIKit insertion.
                    self.pending = nil
                    inserting = true
                    textDocumentProxy.insertText(text)
                    inserting = false
                    status.text = request.notice ?? "Inserted · voiceflow"
                case .failed:
                    self.pending = nil
                    status.text = request.notice ?? "Dictation failed. Try again."
                case .cancelled, .consumed:
                    self.pending = nil
                    status.text = "Dictation cancelled"
                }
            } else if state.session == nil {
                status.text = "Open VoiceFlow and start a 5-minute session."
            }
            microphone.setTitle(pending == nil ? " Speak" : " Finish", for: .normal)
            cancel.isEnabled = pending != nil
        } catch { cancelPending(message: error.localizedDescription); status.text = error.localizedDescription }
    }

    @objc private func cancelPressed() { cancelPending(message: "Dictation cancelled") }

    private func cancelPending(message: String?) {
        guard let pending else { return }
        try? mailbox?.transaction { $0.cancel(id: pending.id) }
        self.pending = nil
        if let message { status.text = message }
        microphone.setTitle(" Speak", for: .normal)
    }

    private func key(_ title: String, action: Selector) -> UIButton {
        let button = UIButton(type: .system)
        button.setTitle(title, for: .normal)
        button.setTitleColor(.white, for: .normal)
        button.backgroundColor = UIColor(white: 0.19, alpha: 1)
        button.layer.cornerRadius = 7
        button.titleLabel?.font = .systemFont(ofSize: 20)
        button.addTarget(self, action: action, for: .touchUpInside)
        button.heightAnchor.constraint(greaterThanOrEqualToConstant: 42).isActive = true
        return button
    }

    private func buildKeys() {
        rows.arrangedSubviews.forEach { rows.removeArrangedSubview($0); $0.removeFromSuperview() }
        alphabetButtons = []
        let layouts = numbers ? [Array("1234567890"), Array("-/:;()$&@\""), Array(".,?!'#+=")] : [Array("qwertyuiop"), Array("asdfghjkl"), Array("zxcvbnm")]
        for (index, letters) in layouts.enumerated() {
            let row = UIStackView(); row.axis = .horizontal; row.distribution = .fillEqually; row.spacing = 5
            if index == 2 {
                let shift = key(numbers ? "ABC" : "⇧", action: #selector(shiftPressed))
                shift.accessibilityLabel = numbers ? "Letters" : "Shift"
                row.addArrangedSubview(shift)
            }
            for letter in letters {
                let value = String(letter)
                let button = key(shifted && !numbers ? value.uppercased() : value, action: #selector(letterPressed(_:)))
                alphabetButtons.append((button, value))
                row.addArrangedSubview(button)
            }
            if index == 2 {
                let delete = key("⌫", action: #selector(deletePressed))
                delete.accessibilityLabel = "Delete"
                row.addArrangedSubview(delete)
            }
            rows.addArrangedSubview(row)
        }
        let bottom = UIStackView(); bottom.axis = .horizontal; bottom.spacing = 5
        let number = key(numbers ? "ABC" : "123", action: #selector(numbersPressed))
        number.widthAnchor.constraint(equalToConstant: 50).isActive = true
        let globe = key("🌐", action: #selector(globePressed))
        globe.accessibilityLabel = "Next keyboard"
        globe.widthAnchor.constraint(equalToConstant: 42).isActive = true
        let space = key("space", action: #selector(spacePressed))
        space.titleLabel?.font = .systemFont(ofSize: 16)
        let enter = key("return", action: #selector(returnPressed))
        enter.titleLabel?.font = .systemFont(ofSize: 15)
        enter.widthAnchor.constraint(equalToConstant: 72).isActive = true
        [number, globe, space, enter].forEach { bottom.addArrangedSubview($0) }
        rows.addArrangedSubview(bottom)
    }

    @objc private func letterPressed(_ sender: UIButton) {
        cancelPending(message: "Voice dictation cancelled while typing")
        textDocumentProxy.insertText(sender.title(for: .normal) ?? "")
        if shifted && !numbers { shifted = false; alphabetButtons.forEach { $0.0.setTitle($0.1, for: .normal) } }
    }
    @objc private func shiftPressed() { if numbers { numbers = false } else { shifted.toggle() }; buildKeys() }
    @objc private func numbersPressed() { numbers.toggle(); buildKeys() }
    @objc private func globePressed() { cancelPending(message: nil); advanceToNextInputMode() }
    @objc private func deletePressed() { cancelPending(message: nil); textDocumentProxy.deleteBackward() }
    @objc private func spacePressed() { cancelPending(message: nil); textDocumentProxy.insertText(" ") }
    @objc private func returnPressed() { cancelPending(message: nil); textDocumentProxy.insertText("\n") }
}
