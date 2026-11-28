import AppKit
import SwiftUI

private final class PassivePanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

@MainActor
final class StatusHUD {
    private let panel = PassivePanel(contentRect: NSRect(x: 0, y: 0, width: 430, height: 90),
                                     styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
    private var hideTask: Task<Void, Never>?
    init() {
        panel.level = .floating
        panel.isOpaque = false; panel.backgroundColor = .clear
        panel.hasShadow = true; panel.hidesOnDeactivate = false
        panel.ignoresMouseEvents = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
    }
    func show(_ title: String, detail: String, error: Bool = false, seconds: Double? = nil) {
        hideTask?.cancel()
        panel.contentView = NSHostingView(rootView: HStack(spacing: 16) {
            Image(systemName: error ? "exclamationmark.circle" : "waveform")
                .font(.system(size: 25)).foregroundStyle(error ? Color.orange : Color(red: 0.86, green: 0.97, blue: 0.61))
            VStack(alignment: .leading, spacing: 5) {
                Text(title).font(.system(size: 15, weight: .semibold)).lineLimit(1)
                Text(detail).font(.system(size: 11)).foregroundStyle(.secondary).lineLimit(2)
            }
            Spacer(minLength: 0)
        }.padding(20).frame(width: 430, height: 90)
            .background(Color(red: 0.09, green: 0.11, blue: 0.12), in: RoundedRectangle(cornerRadius: 16))
            .preferredColorScheme(.dark))
        let screen = NSScreen.screens.first { NSMouseInRect(NSEvent.mouseLocation, $0.frame, false) } ?? NSScreen.main
        if let frame = screen?.visibleFrame { panel.setFrameOrigin(NSPoint(x: frame.midX - 215, y: frame.minY + 24)) }
        panel.orderFrontRegardless() // Nonactivating panel; never makeKey/activate here.
        if let seconds {
            hideTask = Task { [weak self] in
                try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
                guard !Task.isCancelled else { return }
                self?.panel.orderOut(nil)
            }
        }
    }
    func hide() { hideTask?.cancel(); hideTask = nil; panel.orderOut(nil) }
}
