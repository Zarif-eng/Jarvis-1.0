# Jarvis — a self-hosted voice assistant

A voice assistant that runs entirely on hardware I own. Speak to it, it answers out
loud, and it remembers who people are between sessions — with no audio, transcript
or personal fact leaving my network.

**Status:** archived at the end of phase 2, with phase 3 partly built. Everything
claimed below is built and measured. Phases 4–6 were designed but never written, and
are listed as such.

```
Python · SQLite · Ollama (Qwen3) · Swift/AVFoundation · Tailscale · 138 tests, no third-party deps in the core
```

---

## It works — a real session

Three separate process invocations. The second and third prove the memory survives a
restart, and that "her" resolves to a person the model was never told about in that
process:

```console
$ python3 -m jarvis.cli "my sister is Aisha, her number is 416-555-0142"
I have stored that.

$ python3 -m jarvis.cli "who is my sister?"          # new process
Your sister is Aisha, and her phone number is +14165550142.

$ python3 -m jarvis.cli "what is her number?"        # new process again
Her number is +14165550142.
```

What actually landed in the database — note the normalised phone number, and that
provenance is recorded rather than assumed:

```
key     value   source     confidence   active     attrs
sister  Aisha   explicit   1.0          1          {"phone": "+14165550142"}
```

`explicit` facts are never silently overwritten by something the model merely
inferred, and deletes are soft, so a bad inference can be found and audited instead
of vanishing.

---

## Measured, not estimated

Warm model, reasoning disabled, fact-extraction on a background thread.

| Turn | MacBook M3 / qwen3:8b | Desktop RTX 5060 Ti / qwen3:14b, over the network |
|---|---|---|
| Resolve a stored fact (one tool call) | 6.2s | **2.9–3.1s** |
| State a fact (one tool call) | 11.7s | **2.6s** |
| No tool call needed | 1.8s | — |

**The desktop is faster on the bigger model across the network than the laptop is
locally.** The network hop costs far less than the M3's lack of a real GPU — which is
the whole argument for a separate worker node.

Three findings that changed the design:

| Finding | Effect |
|---|---|
| Reasoning models think before *every* reply | Disabling it cut a recall from **47.0s → 1.8s** |
| Fact-extraction ran inside the reply path | Moving it off the hot path: **22.4s → 3.0s** |
| A worker thread alone didn't fix it — Ollama serialises per model, so extraction ran *in front of* the next reply | Holding extraction until the conversation is idle 2s: **3.94s → 1.18s** |

That last one is the bug I'm most pleased with: the fix wasn't concurrency, it was
noticing that a background task with no deadline should wait for a gap.

---

## How it's put together

| Component | Does | Runs on |
|---|---|---|
| Brain (`jarvis/`) | Agent loop, tool calling, memory | Anywhere — stdlib only |
| Memory (`jarvis/memory.py`) | SQLite; facts injected into every prompt, conversation reached by search | With the brain |
| Voice service (`tts/`) | Synthesis, exposed over HTTP so one voice serves every client | Apple Silicon (MLX) |
| macOS client (`macos/`) | Microphone, playback, ~1,000 lines of Swift | MacBook |
| Worker | Inference | Desktop GPU, reached by Tailscale name |

Two rules did most of the architectural work:

**The brain owns no hardware.** It returns something to *say* or an action to *do*;
the client owns the microphone and speaker. That meant the Mac app and a future phone
app are the same kind of client on the same protocol, so the phone never needed a
special case.

**Facts are small, conversations are large.** Facts are injected into every prompt.
History is reached through a search tool. Conflating them is how a context window
gets wasted on small talk.

---

## The hard parts

**Choosing a slow voice on purpose.** The synthesised butler voice takes 3.5–3.8s a
sentence against Apple's ~0.05s. Rather than quietly drop the 3-second latency gate, I
measured the real figure (3.81–4.62s) and **revised the gate to ~5s as a documented
decision**. Piper was the fast alternative at 0.25s and genuinely good; it lost on
character. Writing down that I traded latency for voice quality — and by how much — is
more useful than a gate that silently stopped meaning anything.

**Speech recognition doesn't know your vocabulary.** Generic word-error-rate is the
wrong metric when the words that matter are names — "Aisha", "CATIA", "McMaster".
I used `SFSpeechRecognizer` with contextual biasing towards known names rather than
Whisper, partly for accuracy on those words and partly because it streams partial
transcripts *while* you speak, so there's almost nothing left to transcribe when you
stop. Whisper only starts once the utterance is over, which is most of the latency
budget.

**The memory extractor captured a credential.** It was storing things that weren't
facts about me — a lookup result (`prime_minister_canada`), and once an API key
placeholder pasted into a chat. Since memory is injected into every prompt, a captured
key would have been read out to every later model call, invisibly. The prompt was
already being ignored, so the fix is in code: `looks_like_a_secret()` drops them
before they're stored, deliberately over-eager. A missed fact costs nothing; a
captured key doesn't.

**Model size showed up somewhere I didn't expect.** `qwen3:8b` confuses grammatical
person — asked "who is my sister" it replies "*My* sister is Aisha". A system-prompt
instruction didn't fix it. `qwen3:14b` gets it right with no prompt changes. The 8B is
a dev fallback only.

---

## Running it

The core has no third-party dependencies — it speaks plain HTTP from the standard
library.

```bash
python3 -m venv .venv
ollama pull qwen3:14b          # or point OLLAMA_HOST at another machine
./.venv/bin/python -m jarvis.cli
```

Tests need no model, microphone or voice service — a scripted provider stands in for
the model and the socket is driven directly:

```bash
python3 -m unittest discover -s tests -t .
# Ran 138 tests in 2.2s — OK
```

Voice needs the Swift client and the synthesis service; see [`macos/README.md`](macos/README.md).

---

## What isn't built

Being straight about the boundary, because an unverifiable claim is worth less than a
smaller true one:

| Phase | |
|---|---|
| 1 — Agent core, memory, tool calling | **done, measured** |
| 2 — Voice loop on one machine | **done, measured** |
| 3 — Pi coordinator, Tailscale, Wake-on-LAN | **partly built** — WoL code and tests exist but were never fired at a sleeping machine; client authentication and startup warm-up are done; the tailnet policy in [`ops/`](ops/tailscale-acl.hujson) is a reviewed draft, never applied |
| 4–6 — iPhone client, desktop control | designed only, no code |

**The Raspberry Pi never came up.** It was browning out on an underpowered phone
charger — diagnosed as undervoltage, not resolved. The SD card is flashed and correct;
it needs a real 5V 2.5A supply.

Known limitations: the voice protocol has no transport encryption and relies on
Tailscale for that; barge-in is unsolved without acoustic echo cancellation, so the
microphone is simply closed while it speaks; and English only.

[`HANDOFF.md`](HANDOFF.md) is the full engineering record — every decision, every
measured number, and the 24 bugs found by running it for real.
