// Synthesis, and the honest clock for the phase 2 gate.
//
// The gate is "end of speech to first audio", so the number has to come from
// the synthesiser actually starting — didStart — not from the moment we handed
// it a string. Those differ by enough to matter.

import AVFoundation
import Foundation

final class Speaker: NSObject, AVSpeechSynthesizerDelegate, AVAudioPlayerDelegate {
    private let synthesizer = AVSpeechSynthesizer()
    private var voice: AVSpeechSynthesisVoice?

    /// Audio synthesised by the brain's voice service, queued so sentences of
    /// one reply play back to back. The brain streams them a sentence at a
    /// time — the first arrives in about 3.5s while the rest are still being
    /// made — so they must not overlap or reorder.
    private var player: AVAudioPlayer?
    private var queue: [Data] = []
    private var playing = false

    /// Fires the instant audio begins. The gate is measured to here.
    var onStart: (() -> Void)?
    /// Fires when the queue is empty and the room is quiet again.
    var onFinish: (() -> Void)?

    var isSpeaking: Bool { synthesizer.isSpeaking }

    override init() {
        super.init()
        synthesizer.delegate = self
        voice = Speaker.bestEnglishVoice()
    }

    /// Closest thing to the character, from what Apple ships: British, male,
    /// and the best quality tier installed.
    ///
    /// Quality matters more than the accent here. macOS ships `default` voices
    /// and downloads `enhanced` and `premium` on request; the default tier is
    /// the one that sounds like a 2005 satnav, and no amount of voice-picking
    /// fixes it. System Settings ▸ Accessibility ▸ Spoken Content ▸ System
    /// Voice ▸ Manage Voices — get Daniel (Enhanced) or Oliver (Premium).
    ///
    /// Override with JARVIS_VOICE, matched on name: `JARVIS_VOICE=Oliver`.
    private static func bestEnglishVoice() -> AVSpeechSynthesisVoice? {
        let all = AVSpeechSynthesisVoice.speechVoices()

        if let wanted = ProcessInfo.processInfo.environment["JARVIS_VOICE"],
           !wanted.isEmpty,
           let match = all.first(where: {
               $0.name.localizedCaseInsensitiveContains(wanted)
           }) {
            return match
        }

        let english = all.filter { $0.language.hasPrefix("en") }

        func rank(_ v: AVSpeechSynthesisVoice) -> (Int, Int, Int) {
            // Quality first, then British, then male.
            return (v.quality.rawValue,
                    v.language.hasPrefix("en-GB") ? 1 : 0,
                    v.gender == .male ? 1 : 0)
        }

        // Prefer a British male outright when one exists at the best tier
        // available, rather than letting a higher-quality US voice win on
        // quality alone.
        let britishMale = english.filter {
            $0.language.hasPrefix("en-GB") && $0.gender == .male
        }
        if let best = britishMale.max(by: { rank($0) < rank($1) }) {
            return best
        }
        return english.max(by: { rank($0) < rank($1) })
            ?? AVSpeechSynthesisVoice(language: "en-GB")
    }

    var voiceName: String { voice?.name ?? "system default" }

    func say(_ text: String) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        let utterance = AVSpeechUtterance(string: trimmed)
        utterance.voice = voice
        // Slightly quicker than default; a personal assistant that drawls is
        // worse than one that is a little brisk.
        utterance.rate = AVSpeechUtteranceDefaultSpeechRate * 1.05
        synthesizer.speak(utterance)
    }

    /// Play audio the brain already synthesised. Preferred over `say` whenever
    /// the frame carries it: it is the butler voice rather than Apple's, and
    /// it is identical on every client because only one machine makes it.
    func play(_ data: Data) {
        queue.append(data)
        if !playing { playNext() }
    }

    private func playNext() {
        guard !queue.isEmpty else {
            playing = false
            onFinish?()
            return
        }
        let data = queue.removeFirst()
        do {
            let p = try AVAudioPlayer(data: data)
            p.delegate = self
            player = p
            playing = true
            p.play()
            onStart?()
        } catch {
            // A clip that will not decode must not strand the queue.
            playing = false
            playNext()
        }
    }

    var isBusy: Bool { playing || synthesizer.isSpeaking }

    func stop() {
        synthesizer.stopSpeaking(at: .immediate)
        player?.stop()
        player = nil
        queue.removeAll()
        playing = false
    }

    // MARK: - AVSpeechSynthesizerDelegate

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer,
                           didStart utterance: AVSpeechUtterance) {
        onStart?()
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer,
                           didFinish utterance: AVSpeechUtterance) {
        // Only quiet once nothing else is queued — a filler frame is followed
        // by the real answer, and the microphone must stay shut until both are
        // out or Jarvis transcribes himself.
        if !synthesizer.isSpeaking { onFinish?() }
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer,
                           didCancel utterance: AVSpeechUtterance) {
        if !synthesizer.isSpeaking { onFinish?() }
    }

    // MARK: - AVAudioPlayerDelegate

    func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        // Straight on to the next sentence — onFinish fires only when the
        // whole queue is empty, or the microphone would reopen mid-reply and
        // Jarvis would hear his own next sentence.
        playNext()
    }

    func audioPlayerDecodeErrorDidOccur(_ player: AVAudioPlayer, error: Error?) {
        playNext()
    }
}
