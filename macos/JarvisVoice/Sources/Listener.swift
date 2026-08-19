// Microphone and speech recognition.
//
// SFSpeechRecognizer streams partial results while you are still talking, so
// by the time you stop there is almost nothing left to transcribe — which is
// what makes the phase 2 latency gate reachable. Whisper would have to start
// working only once the utterance was complete.
//
// Two things bite here and both are handled below:
//
//   * A recognition task does not run forever. Apple caps a single request at
//     around a minute, so an assistant that idles all day has to cycle the
//     task or it goes deaf without saying so.
//   * The transcript accumulates for the life of the task. After a command is
//     dispatched the task has to be restarted, or the next utterance arrives
//     with the previous one still glued to the front of it.

import AVFoundation
import Foundation
import Speech

final class Listener {
    /// How long the transcript must stop changing before we call it the end of
    /// a sentence. This is a real cost against the gate — the user has already
    /// stopped talking and is waiting — so it is short, at the price of
    /// occasionally cutting off someone who pauses mid-thought.
    var silenceThreshold: TimeInterval = 0.9

    /// Cycle the recognition task well before Apple's own limit.
    private let taskLifetime: TimeInterval = 50

    private let engine = AVAudioEngine()
    private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?

    private var transcript = ""
    private var lastChangeAt = Date()
    private var taskStartedAt = Date()
    private var silenceTimer: DispatchSourceTimer?
    private var running = false

    /// Bumped on every startTask. Cancelling a recognition task delivers its
    /// error *asynchronously*, so a handler from a task we already threw away
    /// can run after its replacement is live — and act on the replacement's
    /// state. Handlers check their generation and stale ones do nothing.
    private var generation = 0

    /// Audio is dropped rather than the engine stopped while Jarvis speaks.
    /// Tearing the engine down and back up per turn is slow and can fail;
    /// ignoring buffers cannot.
    ///
    /// With echo cancellation available this is only used for shutdown and
    /// for the moment right after a reply — see `listenWhileSpeaking`.
    private var muted = false

    /// Keep listening while Jarvis talks, so he can be interrupted.
    ///
    /// Only safe with acoustic echo cancellation: without it the recogniser
    /// hears his own voice, treats it as the next utterance, and he answers
    /// himself. macOS provides AEC through `setVoiceProcessingEnabled`, which
    /// subtracts the output signal from the input — verified available on this
    /// machine before any of this was written.
    ///
    /// Set from `start()` according to whether enabling it actually succeeded,
    /// never assumed.
    private(set) var canHearOverSpeech = false

    /// Names to bias recognition towards, sent by the brain on connect: the
    /// wake word, the vocabulary Jarvis talks about itself with, and every
    /// proper noun in memory. A recogniser mishears what it has never heard
    /// of — "Fable 5" came back as "table 5" — and no amount of downstream
    /// reasoning reliably repairs a name the model has never seen either.
    var vocabulary: [String] = [] {
        didSet {
            // Contextual strings are set per request, so the running task has
            // to be recycled for them to take effect.
            if running { reset() }
        }
    }

    /// Transcript so far, updated as the user speaks.
    var onPartial: ((String) -> Void)?
    /// The transcript stopped changing. Carries the moment speech actually
    /// ended, not the moment the timer noticed — the gate is measured from the
    /// former.
    var onEndpoint: ((String, Date) -> Void)?
    var onStatus: ((String) -> Void)?

    var isRunning: Bool { running }

    // MARK: - Permission

    static func requestAuthorization(_ completion: @escaping (Bool, String) -> Void) {
        SFSpeechRecognizer.requestAuthorization { speechStatus in
            guard speechStatus == .authorized else {
                completion(false, "speech recognition not authorised")
                return
            }
            // Asking for the microphone separately: speech authorisation alone
            // does not grant it, and being refused here is silent otherwise.
            AVCaptureDevice.requestAccess(for: .audio) { micGranted in
                DispatchQueue.main.async {
                    completion(micGranted, micGranted ? "authorised" : "microphone refused")
                }
            }
        }
    }

    // MARK: - Lifecycle

    func start() {
        guard !running else { return }
        guard let recognizer = recognizer, recognizer.isAvailable else {
            onStatus?("recogniser unavailable")
            return
        }
        running = true
        startTask()
    }

    func stop() {
        running = false
        cancelSilenceTimer()
        endTask()
        if engine.isRunning {
            engine.stop()
            engine.inputNode.removeTap(onBus: 0)
        }
    }

    /// Drop the accumulated transcript and listen afresh. Called after a
    /// command is dispatched and after Jarvis finishes speaking.
    func reset() {
        guard running else { return }
        cancelSilenceTimer()
        endTask()
        startTask()
    }

    /// Stop feeding audio to the recogniser. Used while Jarvis is speaking:
    /// otherwise he transcribes his own reply, which at best wastes a
    /// recognition session and at worst becomes the next utterance.
    func mute() {
        muted = true
        cancelSilenceTimer()
    }

    /// Unmute and start a clean task — whatever leaked in before the mute
    /// took effect is not wanted.
    func unmute() {
        muted = false
        reset()
    }

    // MARK: - Internals

    private func startTask() {
        guard let recognizer = recognizer else { return }

        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        // Keep audio on the machine. Also removes a network round trip from
        // every single utterance, which the gate cannot afford.
        if recognizer.supportsOnDeviceRecognition {
            request.requiresOnDeviceRecognition = true
        } else {
            onStatus?("on-device recognition unavailable — falling back to Apple's servers")
        }
        if !vocabulary.isEmpty {
            request.contextualStrings = vocabulary
        }
        self.request = request

        transcript = ""
        lastChangeAt = Date()
        taskStartedAt = Date()

        generation += 1
        let myGeneration = generation

        task = recognizer.recognitionTask(with: request) { [weak self] result, error in
            guard let self = self else { return }
            // A handler from a task that has already been replaced must not
            // touch anything. Without this, cancelling one task restarts the
            // next, whose cancellation restarts the one after that, and the
            // recogniser never lives long enough to hear a word.
            guard myGeneration == self.generation else { return }

            if let result = result {
                let text = result.bestTranscription.formattedString
                if text != self.transcript && !text.isEmpty {
                    self.transcript = text
                    self.lastChangeAt = Date()
                    self.onPartial?(text)
                    self.armSilenceTimer()
                }
            }
            if error != nil || (result?.isFinal ?? false) {
                // Recycle rather than going quietly deaf.
                if self.running && self.transcript.isEmpty {
                    DispatchQueue.main.async { [weak self] in
                        guard let self = self, myGeneration == self.generation else { return }
                        self.reset()
                    }
                }
            }
        }

        if !engine.isRunning {
            let input = engine.inputNode

            // Echo cancellation, which is what makes barge-in possible at all.
            // It changes the input format, so it must be enabled *before* the
            // format is read — reading first and enabling after installs a tap
            // expecting the wrong shape and the engine refuses to start.
            if !canHearOverSpeech {
                do {
                    try input.setVoiceProcessingEnabled(true)
                    try engine.outputNode.setVoiceProcessingEnabled(true)
                    canHearOverSpeech = true
                    onStatus?("echo cancellation on — you can interrupt")
                } catch {
                    // Not fatal. Without it the microphone is simply closed
                    // while he speaks, which is how this worked before.
                    canHearOverSpeech = false
                    onStatus?("no echo cancellation (\(error.localizedDescription)) "
                        + "— interrupting disabled")
                }
            }

            let format = input.inputFormat(forBus: 0)
            input.removeTap(onBus: 0)
            input.installTap(onBus: 0, bufferSize: 1024, format: format) {
                [weak self] buffer, _ in
                guard let self = self, !self.muted else { return }
                self.request?.append(buffer)
                self.recycleIfStale()
            }
            engine.prepare()
            do {
                try engine.start()
                onStatus?("listening")
            } catch {
                running = false
                onStatus?("microphone failed: \(error.localizedDescription)")
            }
        }
    }

    private func endTask() {
        request?.endAudio()
        task?.cancel()
        task = nil
        request = nil
    }

    /// Restart a long-lived task, but only between utterances — cycling
    /// mid-sentence would throw away what the user is in the middle of saying.
    private func recycleIfStale() {
        guard running, transcript.isEmpty,
              Date().timeIntervalSince(taskStartedAt) > taskLifetime else { return }
        DispatchQueue.main.async { [weak self] in self?.reset() }
    }

    private func armSilenceTimer() {
        cancelSilenceTimer()
        let timer = DispatchSource.makeTimerSource(queue: .main)
        timer.schedule(deadline: .now() + silenceThreshold)
        timer.setEventHandler { [weak self] in
            guard let self = self else { return }
            self.cancelSilenceTimer()
            let text = self.transcript.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { return }
            self.onEndpoint?(text, self.lastChangeAt)
        }
        silenceTimer = timer
        timer.resume()
    }

    private func cancelSilenceTimer() {
        silenceTimer?.cancel()
        silenceTimer = nil
    }
}
