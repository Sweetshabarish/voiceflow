import AppKit
import ApplicationServices
import VoiceFlowCore

@MainActor
final class CtrlHoldMonitor {
    private var global: Any?
    private var local: Any?
    private var timer: Timer?
    private var gesture = HoldGesture()
    var onActivate: (() -> Void)?
    var onCancel: (() -> Void)?
    var running: Bool { global != nil && timer != nil }

    func start() throws {
        stop()
        guard AXIsProcessTrusted() else { throw FlowError.message("Accessibility access is needed to observe the Control shortcut.") }
        gesture.seed(control: NSEvent.modifierFlags.contains(.control))
        let mask: NSEvent.EventTypeMask = [.flagsChanged, .keyDown, .keyUp]
        global = NSEvent.addGlobalMonitorForEvents(matching: mask) { [weak self] event in
            Task { @MainActor in self?.observe(event) }
        }
        local = NSEvent.addLocalMonitorForEvents(matching: mask) { [weak self] event in
            Task { @MainActor in self?.observe(event) }
            return event // Never swallow or rewrite ordinary Control shortcuts.
        }
        guard global != nil, local != nil else { stop(); throw FlowError.message("macOS could not enable Control monitoring. Recheck Accessibility and restart VoiceFlow.") }
        let timer = Timer(timeInterval: 0.025, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.gesture.due(now: ProcessInfo.processInfo.systemUptime) else { return }
                self.onActivate?()
            }
        }
        self.timer = timer
        RunLoop.main.add(timer, forMode: .common)
    }
    private func observe(_ event: NSEvent) {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if event.type == .flagsChanged {
            let other = !flags.intersection([.command, .option, .shift, .function]).isEmpty
            gesture.flags(control: flags.contains(.control), otherModifier: other, now: ProcessInfo.processInfo.systemUptime)
        } else {
            gesture.key(event.keyCode, down: event.type == .keyDown)
            if event.type == .keyDown && event.keyCode == 53 && flags.contains([.control, .option]) { onCancel?() }
        }
    }
    func stop() {
        timer?.invalidate(); timer = nil
        if let global { NSEvent.removeMonitor(global) }; global = nil
        if let local { NSEvent.removeMonitor(local) }; local = nil
        gesture.seed(control: false)
    }
}
