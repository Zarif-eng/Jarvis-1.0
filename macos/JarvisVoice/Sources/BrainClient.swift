// The socket to the Python brain. Newline-delimited JSON, one object per line.
//
// See jarvis/voice/protocol.py for the frame types. This side sends `hello`
// and `utterance`; the brain sends `ready`, `speak`, `timing` and `error`.

import Foundation
import Network

final class BrainClient {
    private let host: NWEndpoint.Host
    private let port: NWEndpoint.Port
    private let queue = DispatchQueue(label: "jarvis.brain")
    private var connection: NWConnection?
    private var inbox = Data()

    /// One decoded frame from the brain. Called on `queue`.
    var onFrame: (([String: Any]) -> Void)?
    /// Human-readable connection state, for the status window.
    var onStatus: ((String) -> Void)?

    private(set) var isConnected = false

    init(host: String, port: UInt16) {
        self.host = NWEndpoint.Host(host)
        self.port = NWEndpoint.Port(rawValue: port)!
    }

    func connect() {
        let connection = NWConnection(host: host, port: port, using: .tcp)
        self.connection = connection

        connection.stateUpdateHandler = { [weak self] state in
            guard let self = self else { return }
            switch state {
            case .ready:
                self.isConnected = true
                self.onStatus?("connected")
                var hello: [String: Any] = ["type": "hello", "client": "mac-voice",
                                            "version": 1]
                // Matches JARVIS_VOICE_TOKEN on the brain. Absent when the
                // brain is on loopback and has none configured; required once
                // it binds to the tailnet in phase 3.
                if let token = ProcessInfo.processInfo.environment["JARVIS_VOICE_TOKEN"],
                   !token.isEmpty {
                    hello["token"] = token
                }
                self.send(hello)
                self.receiveLoop()
            case .waiting(let error):
                self.isConnected = false
                self.onStatus?("waiting — \(error.localizedDescription)")
            case .failed(let error):
                self.isConnected = false
                self.onStatus?("failed — \(error.localizedDescription)")
                // The daemon is often started after the app during development.
                self.retry()
            case .cancelled:
                self.isConnected = false
                self.onStatus?("disconnected")
            default:
                break
            }
        }
        connection.start(queue: queue)
    }

    private func retry() {
        queue.asyncAfter(deadline: .now() + 2) { [weak self] in
            guard let self = self, !self.isConnected else { return }
            self.onStatus?("reconnecting…")
            self.connect()
        }
    }

    func send(_ object: [String: Any]) {
        guard let connection = connection,
              var data = try? JSONSerialization.data(withJSONObject: object) else { return }
        data.append(0x0A)  // the frame delimiter the brain reads by
        connection.send(content: data, completion: .contentProcessed { _ in })
    }

    private func receiveLoop() {
        connection?.receive(minimumIncompleteLength: 1, maximumLength: 65536) {
            [weak self] data, _, isComplete, error in
            guard let self = self else { return }

            if let data = data, !data.isEmpty {
                self.inbox.append(data)
                self.drainFrames()
            }
            if isComplete || error != nil {
                self.isConnected = false
                self.onStatus?("brain hung up")
                self.retry()
                return
            }
            self.receiveLoop()
        }
    }

    /// A TCP read is not a message boundary — one read can hold half a frame or
    /// three of them, so split on newlines and keep the remainder.
    private func drainFrames() {
        while let index = inbox.firstIndex(of: 0x0A) {
            let line = inbox.subdata(in: inbox.startIndex..<index)
            inbox = inbox.subdata(in: (index + 1)..<inbox.endIndex)
            guard !line.isEmpty,
                  let object = try? JSONSerialization.jsonObject(with: line),
                  let frame = object as? [String: Any] else { continue }
            onFrame?(frame)
        }
    }

    func close() {
        send(["type": "bye"])
        connection?.cancel()
        connection = nil
    }
}
