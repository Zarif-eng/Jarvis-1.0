// JarvisVoice — the ears and the mouth.
//
// A window rather than a faceless background agent, because during phase 2 the
// thing you most need to see is which stage is slow, and a status line that
// shows state, transcript and per-turn timings is worth more than a tidier
// menu-bar icon.
//
// This must be launched through LaunchServices (`open -a JarvisVoice.app`).
// Run the executable directly and macOS kills it: TCC attributes the privacy
// request to the launching shell, which has no usage description, and the
// process is SIGABRT'd before it can ask for anything.

import AppKit
import Foundation

// MARK: - File log
//
// The window shows the last few lines; this keeps all of them. A voice bug is
// almost never reproducible on demand, and the app cannot be run from a
// terminal to watch stdout — LaunchServices detaches it.

let logURL = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent(".jarvis/voice.log")

func fileLog(_ line: String) {
    let stamp = ISO8601DateFormatter().string(from: Date())
    let entry = "\(stamp)  \(line)\n"
    let directory = logURL.deletingLastPathComponent()
    try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    if let handle = try? FileHandle(forWritingTo: logURL) {
        handle.seekToEndOfFile()
        handle.write(entry.data(using: .utf8)!)
        try? handle.close()
    } else {
        try? entry.data(using: .utf8)!.write(to: logURL)
    }
}

// MARK: - Arguments

func argument(_ name: String, default fallback: String) -> String {
    let arguments = ProcessInfo.processInfo.arguments
    guard let index = arguments.firstIndex(of: "--\(name)"),
          index + 1 < arguments.count else { return fallback }
    return arguments[index + 1]
}

let brainHost = argument("host", default: "127.0.0.1")
let brainPort = UInt16(argument("port", default: "8765")) ?? 8765

// MARK: - Window

final class StatusWindow: NSObject, NSWindowDelegate {
    let window: NSWindow
    private let stateLabel = NSTextField(labelWithString: "starting…")
    private let transcriptLabel = NSTextField(wrappingLabelWithString: "")
    private let replyLabel = NSTextField(wrappingLabelWithString: "")
    private let logView = NSTextView()
    private let alwaysOnToggle = NSButton(checkboxWithTitle: "Always on (skip wake word)",
                                          target: nil, action: nil)

    var onAlwaysOnChanged: ((Bool) -> Void)?

    override init() {
        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 560, height: 420),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        super.init()

        window.title = "Jarvis"
        window.delegate = self
        window.center()

        stateLabel.font = .systemFont(ofSize: 26, weight: .semibold)
        stateLabel.textColor = .labelColor

        transcriptLabel.font = .systemFont(ofSize: 14)
        transcriptLabel.textColor = .secondaryLabelColor

        replyLabel.font = .systemFont(ofSize: 15, weight: .medium)
        replyLabel.textColor = .labelColor

        alwaysOnToggle.target = self
        alwaysOnToggle.action = #selector(toggleAlwaysOn)

        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.documentView = logView
        scroll.translatesAutoresizingMaskIntoConstraints = false
        logView.isEditable = false
        logView.font = .monospacedSystemFont(ofSize: 11, weight: .regular)
        logView.textColor = .secondaryLabelColor
        logView.drawsBackground = false

        let stack = NSStackView(views: [
            stateLabel, transcriptLabel, replyLabel, alwaysOnToggle, scroll,
        ])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 10
        stack.edgeInsets = NSEdgeInsets(top: 20, left: 20, bottom: 20, right: 20)
        stack.translatesAutoresizingMaskIntoConstraints = false

        let content = window.contentView!
        content.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: content.topAnchor),
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            stack.bottomAnchor.constraint(equalTo: content.bottomAnchor),
            scroll.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -40),
            scroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 190),
        ])
    }

    @objc private func toggleAlwaysOn() {
        onAlwaysOnChanged?(alwaysOnToggle.state == .on)
    }

    func show() {
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func setState(_ text: String) { stateLabel.stringValue = text }

    func setTranscript(_ text: String) {
        transcriptLabel.stringValue = text.isEmpty ? "" : "“\(text)”"
    }

    func setReply(_ text: String) { replyLabel.stringValue = text }

    func log(_ line: String) {
        let stamp = DateFormatter.localizedString(
            from: Date(), dateStyle: .none, timeStyle: .medium)
        logView.string += "\(stamp)  \(line)\n"
        logView.scrollToEndOfDocument(nil)
    }

    func windowWillClose(_ notification: Notification) {
        NSApp.terminate(nil)
    }
}

// MARK: - Application

final class AppDelegate: NSObject, NSApplicationDelegate {
    private let status = StatusWindow()
    private var loop: VoiceLoop!

    func applicationDidFinishLaunching(_ notification: Notification) {
        loop = VoiceLoop(host: brainHost, port: brainPort)

        status.onAlwaysOnChanged = { [weak self] on in
            self?.loop.alwaysOn = on
            self?.status.log("always-on \(on ? "enabled" : "disabled")")
        }

        loop.onState = { [weak self] state in
            self?.status.setState(state.label)
            fileLog("state: \(state.label)")
        }
        loop.onTranscript = { [weak self] text in
            self?.status.setTranscript(text)
            fileLog("heard: \(text)")
        }
        loop.onReply = { [weak self] text in
            self?.status.setReply(text)
            fileLog("reply: \(text)")
        }
        loop.onLog = { [weak self] line in
            fileLog(line)
            DispatchQueue.main.async { self?.status.log(line) }
        }

        status.show()
        fileLog("=== launched ===")
        status.log("brain at \(brainHost):\(brainPort)")
        status.log("log: \(logURL.path)")
        status.log("voice: \(loop.voiceName)")
        loop.start()
    }

    func applicationWillTerminate(_ notification: Notification) {
        loop?.stop()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return true
    }
}

let application = NSApplication.shared
application.setActivationPolicy(.regular)
let delegate = AppDelegate()
application.delegate = delegate
application.run()
