// The loop: wake word, command, brain, answer, back to listening.
//
// You can interrupt him. The microphone stays open while he speaks and his
// own voice is subtracted from what the recogniser hears, via macOS's
// `setVoiceProcessingEnabled` — without that he transcribes his own reply,
// takes it as the next utterance, and answers himself until someone stops him.
//
// Echo cancellation is asked for, never assumed: `Listener.canHearOverSpeech`
// records whether enabling it actually worked, and if it did not the
// microphone is simply closed while he talks, exactly as before. A single
// stray word does not count as an interruption either — see
// `isDeliberateInterruption`.

import Foundation

enum LoopState {
    case connecting
    case idle       // waiting for the wake word
    case armed      // wake word heard, floor is open
    case collecting // mid-utterance
    case thinking   // brain has it
    case speaking

    /// Two states read the same to the user on purpose — whether the floor was
    /// opened by "Jarvis" alone or by the start of a sentence is our business,
    /// not theirs.
    var label: String {
        switch self {
        case .connecting: return "connecting"
        case .idle: return "say “Jarvis”"
        case .armed, .collecting: return "listening…"
        case .thinking: return "thinking…"
        case .speaking: return "speaking"
        }
    }
}

final class VoiceLoop {
    private let listener = Listener()
    private let speaker = Speaker()
    private let brain: BrainClient

    /// Skip the wake word entirely — every utterance is a command. Useful when
    /// testing, and the right mode for a push-to-talk trigger later.
    var alwaysOn = false

    /// How long "Jarvis" on its own keeps the floor open before giving up.
    private let armedTimeout: TimeInterval = 8

    private(set) var state: LoopState = .connecting {
        didSet { onState?(state) }
    }

    private var endpointAt: Date?
    private var armedUntil: Date?
    private var sawFirstAudio = false

    var onState: ((LoopState) -> Void)?
    var onTranscript: ((String) -> Void)?
    var onReply: ((String) -> Void)?
    var onLog: ((String) -> Void)?

    init(host: String, port: UInt16) {
        brain = BrainClient(host: host, port: port)
        wireBrain()
        wireListener()
        wireSpeaker()
    }

    // MARK: - Start

    func start() {
        // Connect first and independently. The permission prompt blocks on a
        // dialog the user may not have noticed, and hanging the brain
        // connection behind it makes one stalled thing look like two.
        brain.connect()

        Listener.requestAuthorization { [weak self] granted, message in
            guard let self = self else { return }
            self.onLog?("permissions: \(message)")
            guard granted else {
                self.onLog?("Grant Microphone and Speech Recognition in "
                    + "System Settings ▸ Privacy & Security ▸ Microphone and "
                    + "Speech Recognition, then relaunch.")
                return
            }
            self.listener.start()
            if self.state == .connecting { self.state = .idle }
        }
    }

    func stop() {
        listener.stop()
        speaker.stop()
        brain.close()
    }

    var voiceName: String { speaker.voiceName }

    // MARK: - Wiring

    private func wireListener() {
        listener.onStatus = { [weak self] status in self?.onLog?(status) }

        listener.onPartial = { [weak self] text in
            DispatchQueue.main.async { self?.onTranscript?(text) }
        }

        listener.onEndpoint = { [weak self] text, endedAt in
            DispatchQueue.main.async { self?.handleEndpoint(text, endedAt: endedAt) }
        }
    }

    private func wireSpeaker() {
        speaker.onStart = { [weak self] in
            guard let self = self else { return }
            // The gate: end of speech to the first sound out of the speaker.
            if !self.sawFirstAudio, let endpoint = self.endpointAt {
                self.sawFirstAudio = true
                let ms = Int(Date().timeIntervalSince(endpoint) * 1000)
                self.onLog?("first audio \(ms)ms after end of speech")
            }
            DispatchQueue.main.async {
                // Stay listening if echo cancellation is available, so he can
                // be interrupted; go deaf otherwise, or he hears himself and
                // answers his own reply.
                if self.listener.canHearOverSpeech {
                    self.listener.reset()   // clear the transcript, keep the ears
                } else {
                    self.listener.mute()
                }
                self.state = .speaking
            }
        }

        speaker.onFinish = { [weak self] in
            guard let self = self else { return }
            DispatchQueue.main.async {
                // Fresh ears: unmute and drop whatever leaked in. Harmless
                // when never muted, and it still clears the transcript.
                self.listener.unmute()
                self.state = self.alwaysOn ? .armed : .idle
                self.onLog?("listening again")
            }
        }
    }

    private func wireBrain() {
        brain.onStatus = { [weak self] status in self?.onLog?("brain: \(status)") }

        brain.onFrame = { [weak self] frame in
            guard let self = self else { return }
            DispatchQueue.main.async { self.handle(frame: frame) }
        }
    }

    // MARK: - Turns

    private func handleEndpoint(_ transcript: String, endedAt: Date) {
        // Spoken over. Stop talking and take the new utterance as the turn —
        // this is the whole point of keeping the microphone open, and it only
        // reaches here at all when echo cancellation is on, because otherwise
        // the listener is muted and produces no endpoint.
        if state == .speaking, listener.canHearOverSpeech,
           isDeliberateInterruption(transcript) {
            onLog?("interrupted")
            speaker.stop()
            state = .armed
            // Falls through: what was said while he talked is the next turn.
        }

        guard state == .idle || state == .armed || state == .collecting else { return }

        let command = extractCommand(from: transcript)

        switch command {
        case .none:
            return  // heard speech, but nothing addressed to us
        case .wakeOnly:
            // "Jarvis" by itself — hold the floor open rather than making the
            // user say the wake word and the request in one breath.
            armedUntil = Date().addingTimeInterval(armedTimeout)
            state = .armed
            listener.reset()
            speaker.say("Sir?")
        case .text(let text):
            endpointAt = endedAt
            sawFirstAudio = false
            armedUntil = nil
            state = .thinking
            onTranscript?(text)
            brain.send([
                "type": "utterance",
                "text": text,
                "endpoint_ms": Int(endedAt.timeIntervalSince1970 * 1000),
            ])
            // Clear now so the next utterance does not arrive with this one
            // still attached to the front of it.
            listener.reset()
        }
    }

    /// Guards against echo cancellation leaving a trace, a cough, or the tail
    /// of his own sentence tripping an interruption. Echo cancellation is very
    /// good but not perfect, and cutting him off mid-answer for a stray
    /// syllable is worse than making the user say one more word.
    private func isDeliberateInterruption(_ transcript: String) -> Bool {
        let words = transcript.split(whereSeparator: { $0 == " " || $0 == "\n" })
        if words.count >= 2 { return true }
        // A single word only counts if it is the wake word — "Jarvis" alone is
        // exactly how someone cuts a butler off.
        return transcript.lowercased().contains("jarvis")
    }

    private enum Command {
        case none
        case wakeOnly
        case text(String)
    }

    private func extractCommand(from transcript: String) -> Command {
        let armedNow = alwaysOn
            || state == .collecting
            || (state == .armed && (armedUntil ?? .distantPast) > Date())

        let lowered = transcript.lowercased()
        guard let range = lowered.range(of: "jarvis", options: .backwards) else {
            // No wake word. Only a command if we are already holding the floor.
            let trimmed = transcript.trimmingCharacters(in: .whitespacesAndNewlines)
            return armedNow && !trimmed.isEmpty ? .text(trimmed) : .none
        }

        let after = transcript[range.upperBound...]
            .trimmingCharacters(in: CharacterSet(charactersIn: " ,.:;!?—-\n\t"))
        return after.isEmpty ? .wakeOnly : .text(after)
    }

    private func handle(frame: [String: Any]) {
        switch frame["type"] as? String ?? "" {
        case "ready":
            let model = frame["model"] as? String ?? "?"
            onLog?("brain ready — \(model)")
            // Names from the brain's memory, to bias recognition. Sent on
            // connect, so telling Jarvis about someone new improves how well
            // it hears that name from the next connection onwards.
            if let words = frame["vocabulary"] as? [String], !words.isEmpty {
                listener.vocabulary = words
                onLog?("recogniser primed with \(words.count) names")
            }
            if state == .connecting { state = .idle }

        case "speak":
            guard let text = frame["text"] as? String else { return }
            let isFinal = frame["final"] as? Bool ?? true
            if isFinal { onReply?(text) }
            // Prefer audio the brain already made: it is the butler voice, and
            // it is the same on every client because one machine produces it.
            // Text is the fallback when the voice service is down.
            if let encoded = frame["audio"] as? String,
               let data = Data(base64Encoded: encoded) {
                speaker.play(data)
            } else {
                speaker.say(text)
            }

        case "timing":
            let gate = frame["endpoint_to_first_audio_ms"] as? Int ?? -1
            let total = frame["endpoint_to_complete_ms"] as? Int ?? -1
            let tools = (frame["tools"] as? [String]) ?? []
            let suffix = tools.isEmpty ? "no tools" : "tools: \(tools.joined(separator: ", "))"
            onLog?("brain: first audio \(gate)ms, complete \(total)ms, \(suffix)")

        case "error":
            let text = frame["text"] as? String ?? "unknown error"
            onLog?("brain error: \(text)")
            speaker.say("Something went wrong there.")

        default:
            break
        }
    }
}
