# JarvisVoice — the macOS client

The ears and the mouth. The brain stays in Python; this app owns the
microphone, the speaker, and nothing else.

```
JarvisVoice.app  ──── newline-delimited JSON over TCP ────►  python -m jarvis.voice
  AVAudioEngine                                                 Agent + Memory
  SFSpeechRecognizer                                            Ollama / Anthropic
  AVSpeechSynthesizer
```

## Build and run

```bash
./macos/JarvisVoice/build.sh
```

Start the brain first, then the app — in that order, though the app retries
every two seconds if the brain is not up yet.

```bash
./.venv/bin/python -m jarvis.voice
```

```bash
open -a macos/JarvisVoice/build/JarvisVoice.app
```

The first launch asks for Microphone and Speech Recognition. Both are
required; denying either leaves the app connected to the brain but deaf.

Point it at a brain somewhere else with `--host` / `--port` — use a Tailscale
name, never a LAN address, which has already changed once mid-project:

```bash
open -a macos/JarvisVoice/build/JarvisVoice.app --args --host jarvis-pi --port 8765
```

Note that the brain binds loopback by default. Reaching it from another machine
means binding it wider, which has a security consequence — see the warning in
`jarvis/voice/__main__.py --help` and the note below.

## Launch it with `open`, never by running the binary

This is not a style preference. A process that touches speech recognition is
**killed by TCC** — SIGABRT, exit 134, before any of your code runs — unless
macOS can attribute the privacy request to a bundled, signed application that
LaunchServices started.

Measured on macOS 27, in order of increasing desperation:

| what was tried | result |
|---|---|
| plain `swiftc` binary, run from a shell | `namespace: TCC`, killed |
| same, with `Info.plist` embedded in `__TEXT,__info_plist` | killed |
| same, re-signed ad-hoc with a stable identifier | killed |
| inside a signed `.app`, executable invoked directly | killed |
| inside a signed `.app`, launched via `open` | **works** |

The crash report is unambiguous and worth knowing how to read:

```bash
grep -o '"termination" : {[^}]*}' ~/Library/Logs/DiagnosticReports/JarvisVoice-*.ips
```

The reason it fails is *responsible process attribution*: TCC checks the
process responsible for the request, and a binary started from a shell inherits
responsibility from that shell — which has no usage description. Going through
LaunchServices makes the app responsible for itself.

Two consequences shaped the design:

- **`stdio` is not available.** LaunchServices detaches it, so the app cannot
  talk to Python over a pipe. Hence the socket.
- **Re-sign after every change.** `build.sh` does it. An edited bundle with a
  stale signature is refused outright.

## Why Apple's recogniser and not Whisper

`SFSpeechRecognizer` streams partial results *while you are still speaking*, so
when you stop there is almost nothing left to transcribe. Whisper only starts
once the utterance is over, and that difference is most of the latency budget.
On-device recognition is requested explicitly, so no audio leaves the machine
and there is no network round trip per turn.

It is also not throwaway work: the native iOS client in phase 5 uses these same
two frameworks. A Whisper and Kokoro pipeline would have been replaced there.

The trade is that this half is Apple-only. That costs nothing today — audio
never runs on the Windows worker or the Pi coordinator, which do inference and
routing respectively — and if a Windows or Linux client is ever wanted, it
speaks the same socket protocol.

## Things that bite

- **Jarvis hears himself.** The microphone is closed while he speaks; without
  that he transcribes his own reply, treats it as the next utterance, and
  answers himself in a loop. Barge-in needs echo cancellation and is
  deliberately not attempted.
- **Recognition tasks expire.** Apple caps a single request at roughly a
  minute. `Listener` cycles the task every 50 seconds, but only between
  utterances — recycling mid-sentence throws away what is being said.
- **The transcript accumulates** for the life of a task, so it is reset after
  every dispatched command. Skip that and the next utterance arrives with the
  previous one glued to the front.
- **Endpointing is charged to the gate.** The 0.9s of silence that ends a turn
  is time the user spends waiting, so it counts. `Listener.silenceThreshold`
  is the dial; lowering it cuts latency and starts clipping people who pause
  mid-thought.
