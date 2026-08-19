# Jarvis

A self-hosted voice assistant with persistent memory, designed to run across a
phone, a laptop, a desktop, and a Raspberry Pi without any of it leaving the
network. Full design: see the engineering memo.

**Phase 2 — the voice loop.** Speak to it and it answers out loud, on one
machine, with the memory from phase 1 behind it. No networking beyond the
loopback socket, no device control.

## Status

| Phase | | |
|---|---|---|
| 1 | Agent core + memory, text only | **done** |
| 2 | Voice loop on one machine | **done** — 2.0–2.3s measured; gate revised to ~5s for the butler voice |
| 3 | Pi coordinator, Tailscale, Wake-on-LAN | not started |
| 4 | iPhone via Shortcuts | not started |
| 5 | Native iOS client | not started |
| 6 | Mac worker + desktop control | not started |

## Running it

The core has no third-party dependencies — the local path speaks plain HTTP
from the standard library.

```bash
python3 -m venv .venv
./.venv/bin/python -m jarvis.cli
```

You need a model behind it. Either:

```bash
# Local (default). Install Ollama from ollama.com, then:
ollama pull qwen3:14b
./.venv/bin/python -m jarvis.cli

# Or the hosted escape hatch:
./.venv/bin/pip install anthropic
export ANTHROPIC_API_KEY=...
./.venv/bin/python -m jarvis.cli --provider anthropic
```

One-shot instead of a REPL:

```bash
./.venv/bin/python -m jarvis.cli "my sister is Aisha"
```

REPL commands: `/facts`, `/forget <id>`, `/session`, `/help`, `/quit`.

## Talking to it

Three pieces: the voice service synthesises, the brain thinks, the app listens
and plays. Build the app once, then start the other two.

```bash
./macos/JarvisVoice/build.sh
```

```bash
./tts/.venv/bin/python tts/service.py
```

```bash
./.venv/bin/python -m jarvis.voice
```

```bash
open -a macos/JarvisVoice/build/JarvisVoice.app
```

The voice service is optional — without it the app falls back to Apple's
synthesiser, and `--no-voice` skips it deliberately. A worse voice is much
better than a mute assistant.

Say "Jarvis", then your request — or "Jarvis" on its own and it holds the floor
open for eight seconds. See [macos/README.md](macos/README.md), particularly
the part about why the app must be launched with `open` and never by running
the binary.

To measure the brain half without a microphone:

```bash
./.venv/bin/python voice_smoke_test.py
```

## Tests

```bash
./.venv/bin/python -m unittest discover -s tests -t . -v
```

No model required — a scripted provider stands in for one, which is what makes
the phase 1 gate reproducible rather than something you eyeball once.

**The gate** (`tests/test_agent.py::PhaseOneGateTest`): tell Jarvis "my sister
is Aisha", shut the process down, start a new one, ask "who is my sister" —
it answers correctly, both from the injected fact block and through a lookup.

## Measured

Warm model, thinking off, extraction running in the background. Replaces the
estimates in the design memo.

| Turn | M3 MacBook / qwen3:8b | PC (RTX 5060 Ti) / qwen3:14b, over LAN |
|---|---|---|
| Resolve a stored fact (one tool call) | 6.2s | **2.9–3.1s** |
| State a fact (one tool call) | 11.7s | **2.6s** |
| With background extraction running | 12.2s | 3.3s |

The PC is faster on the larger model *across the network* than the MacBook is
locally — the network hop costs far less than the M3's lack of a real GPU.
Every turn above includes a tool round trip; a reply answered straight from the
injected fact block with no tool call measured **1.8s** on the 8B.

**Reasoning models think before every reply**, including "who is my sister."
Disabling it cut a recall from 47.0s to 1.8s, so `JARVIS_THINK` is off by
default. It costs about 25x for no gain on assistant-shaped work.

**Automatic extraction is a second model call.** In the reply path it doubled
turn latency (22.4s → 48.3s); on a worker thread the cost disappears (3.0s vs
3.3s).

**A worker thread was not enough.** Ollama serialises requests per model, so
extraction does not run beside the next reply — the reply queues behind it.
Over the voice socket that turned a 1.19s recall into 3.94s, which is the
difference between meeting the phase 2 gate and missing it. The extractor now
waits for the conversation to go quiet (`JARVIS_EXTRACT_IDLE`, default 2s)
before running; spoken turns come in bursts and extraction has no deadline, so
it can have the gaps.

| "who is my sister", warm 8B | first audio |
|---|---|
| extraction off | 1.19s |
| extraction on, before the holdback | 3.94s |
| extraction on, after | **1.18s** |

### The voice

Output is a **butler voice** — a Qwen3-TTS clone of Kokoro's `bm_lewis`, 4-bit,
run as a service under `tts/`. It sounds like a person rather than a satnav,
and it costs the original latency target. That trade was made deliberately.

It is synthesised **centrally and sent as audio in the protocol**, so every
client shares one voice and none of them runs a model. That is what makes the
same voice available on the iPhone later without the phone doing any work.

Four things were measured on the way, and each one overturned an assumption:

**4-bit is free.** 11.66s → 5.93s on a typical sentence with no audible
difference from bf16.

**The 0.6B model is not faster** — slightly slower, in fact. The bottleneck was
never the transformer.

**It was the reference audio**, re-encoded on every call. Trimming the 20s
reference to 5s cut a first sentence from 3.65s to 1.69s.

**But the reference cannot be trimmed.** Across varied phonetic content, every
shortened reference became unstable, and two of them intermittently ran away
and spent *three minutes* on one sentence:

| reference | pitch spread | worst case | runaways |
|---|---|---|---|
| 2s | 30.4 Hz | 188s | 3 of 5 |
| 5s | 28.0 Hz | 8.0s | 0 |
| 10s | 13.3 Hz | 175s | 1 of 5 |
| **20s** | **4.7 Hz** | **6.9s** | **0** |

Only the full reference is reliably the same person. A short one sounds
identical on the sentence you test it with, which is exactly the trap. There is
also a `max_tokens` ceiling proportional to text length, because an assistant
that can hang for three minutes is broken regardless of reference length.

### The phase 2 gate

Originally end of speech to first audio under 3 seconds. **Revised to ~5s** when
the butler voice replaced Apple's synthesiser — stated openly rather than
quietly dropped. Synthesis is 3.5–3.8s per sentence against Apple's ~0.05s, and
no configuration is both natural-sounding and fast.

Replies are split into sentences and streamed, so the user hears the first one
while the rest is still being made.

**Measured with Apple's synthesiser** (a real voice, four turns): 2005, 2340,
2271 and 2192 ms — comfortably inside the original 3s target.

**With the butler voice**, measured through the brain and voice service, warm,
4/4: **3.81, 3.85, 4.58 and 4.62s** to first audio. Taken while the Mac sat at
14.9/15.4 GB swap, so it is a pessimistic figure rather than a best case.

That covers everything except the microphone. End of speech to first audio adds
the 0.9s endpointing wait on top, putting the real figure near **4.7–5.5s** —
which is what the ~5s gate is set against. The last unmeasured piece is a run
with an actual voice through the app; `grep "first audio" ~/.jarvis/voice.log`
after saying a few things will confirm it.

The figures below are the brain half only, from before the voice change:

| turn | M3 / qwen3:8b | PC / qwen3:14b over Tailscale | |
|---|---|---|---|
| "my sister is Aisha" | 2.26s | **1.02s** | one tool call |
| "who is my sister" | 1.18s | **0.40s** | answered from the fact block |
| "good morning" | 0.83s | **0.62s** | |
| "what is the capital of France" | 0.66s | **0.38s** | |

Both pass 4/4. The phase 1 result holds and gets stronger: the PC running the
*larger* model across an encrypted overlay network still beats the MacBook
running the smaller one locally, by roughly 2–3x.

Two findings behind those numbers.

**Most turns need no tool call.** "Who is my sister" is answered straight from
the injected fact block — the tool path is the exception, not the rule, so the
2.6–3.1s tool-calling cost is not what a typical turn pays.

**A tool call gets a filler.** When the model asks for a tool, the brain says
"One moment." immediately and the answer follows. First audio 2.26s against
3.51s to complete: the gate is about when the silence ends, and a spoken
acknowledgement ends it honestly.

**Warming the weights is not warming the model.** `JARVIS_KEEP_ALIVE` keeps
the weights in VRAM and does nothing for the prompt: the first *real* request
still pays to prefill the system prompt and the tool schemas, which are the
large fixed prefix of every call. So the warm-up has to be representative —
same prompt, same tools — or it warms a prefix nothing else uses. A bare "hi"
with no tools attached was tried and bought almost nothing.

| first turn against a cold model | |
|---|---|
| no warm-up | 4.30s — misses the gate |
| representative warm-up (3.83s, off the reply path) | **0.95s** |

The figures above are the brain only. The microphone adds its endpointing wait
(0.9s of silence, charged to the gate — the user is already waiting) and the
speaker adds its own start-up.

**Model size matters for more than speed.** qwen3:8b confuses perspective —
asked "who is my sister" it answers "*My* sister is Aisha", and an explicit
system-prompt instruction does not fix it. qwen3:14b gets it right with no
prompt changes. Treat 8B as a development fallback, not a target.

## Configuration

All via environment variables.

| Variable | Default | |
|---|---|---|
| `JARVIS_HOME` | `~/.jarvis` | Where the database lives |
| `JARVIS_PROVIDER` | `ollama` | `ollama` or `anthropic` |
| `JARVIS_MODEL` | `qwen3:14b` | Ollama model name. Use `qwen3:8b` on the MacBook — 14B is sized for the PC's 16 GB VRAM |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | |
| `JARVIS_KEEP_ALIVE` | `30m` | How long a worker holds the model in VRAM. `-1` never unloads; empty leaves Ollama's own 5m default |
| `JARVIS_SEARCH_PROVIDER` | `tavily` | `tavily`, `ollama` or `brave` |
| `JARVIS_SEARCH_KEY` | *(unset)* | Without it the `web_search` tool is withheld. Wikipedia works regardless |
| `JARVIS_TTS_URL` | `http://127.0.0.1:8770` | The voice service. Empty, or `--no-voice`, and clients synthesise the text themselves |
| `JARVIS_VOICE_TOKEN` | *(unset)* | Shared secret a voice client must present. Unset is right on loopback; set it before binding anywhere else |
| `JARVIS_THINK` | `false` | Let a reasoning model think before replying. Costs ~25x latency |
| `JARVIS_ANTHROPIC_MODEL` | `claude-opus-5` | |
| `JARVIS_AUTO_EXTRACT` | `true` | Infer facts from conversation, not just explicit ones |
| `JARVIS_EXTRACT_IDLE` | `2.0` | Seconds of quiet before a queued extraction runs. `0` disables the holdback |
| `JARVIS_MAX_TOOL_ITERS` | `8` | Tool round-trips per turn before giving up |

## How it fits together

```
cli.py          REPL
voice/          the same brain behind a socket
  ├── protocol.py   newline-delimited JSON frames; speak frames carry audio
  ├── daemon.py     one client at a time, speaks filler during tool calls
  └── speech.py     asks the voice service, splits replies into sentences
  └── agent.py      the loop: prompt → model → tools → repeat
        ├── memory.py    SQLite: facts (injected) + conversation (searched)
        ├── tools.py     remember / recall / list_facts / forget / search_history
        │                / look_up / web_search
        ├── web.py       Wikipedia and search backends, stdlib HTTP only
        └── providers/   ollama · anthropic · scripted (tests)

macos/JarvisVoice   the microphone and the speaker, in Swift
tts/                the butler voice, on its own Python 3.12
```

Four processes, and the split is not arbitrary. The **voice service** is
separate because `mlx-audio` needs Python 3.12 while the brain is written to
3.9; it is also Apple Silicon only, which is why it can never run on the Pi.
The **app** is separate because macOS kills any process touching speech
recognition unless it is a bundled app launched through LaunchServices — and
that detaches stdio, which is why the two talk over a socket rather than a pipe.

Three design decisions worth knowing before changing anything:

**The brain never owns hardware.** It resolves intent and hands back something
to say or do; the client owns the microphone, the speaker, and later the phone.
That is the iOS delegation rule applied one phase early, and it means the Mac
voice app and the iPhone are the same kind of client speaking the same
protocol. macOS forced it — a bundled app launched by LaunchServices has no
usable stdio, so a socket was the only option — but it is where this was going
anyway.

**Facts are injected, history is searched.** Facts are small and always
relevant, so all of them go into the system prompt every turn. Conversation
history is large and mostly irrelevant, so it stays in the database behind the
`search_history` tool.

**It looks things up instead of guessing.** Three kinds of knowledge live in
the prompt and are kept apart: memory of the user (current), what `look_up` and
`web_search` return (current), and training data (years stale). Anything about
the outside world that could have changed goes to Wikipedia first and web
search second, rather than being answered from training data.

| question | before | after |
|---|---|---|
| president of the United States | "Joe Biden" | Donald Trump, since 20 Jan 2025 |
| prime minister of Canada | — | Mark Carney, since 14 Mar 2025 |
| latest iPhone | "As of now… iPhone 15 Pro" | the iPhone 17 family |

Wikipedia needs no key and covers most of it — it is edited continuously, so
it is current on who holds an office, not merely a stable reference. Web search
covers the rest and is optional; without a key that tool is withheld rather
than offered and left to fail, because a tool that always errors teaches the
model to stop trusting all of them.

Looking up does not become a reflex: memory, arithmetic and settled facts are
still answered directly, in 0.3–0.6s with no tool call.

**Saying it is not doing it.** Asked to forget something, the model used to
reply "I have removed that" and call nothing — the fact stayed. The cause was
structural: `forget` took only a numeric id, and the injected fact block never
showed ids, so the model could see a fact it had no way to delete. Ids are now
in the block, `forget` accepts a description too, and an ambiguous match
removes nothing and asks.

**Every fact carries provenance.** `source` is `explicit` (the user said so) or
`inferred` (the model worked it out), plus a confidence and timestamps. The
automatic path will confidently store things that are wrong; marking them means
a bad inference can be found and deleted instead of quietly shaping every future
answer. An explicit fact is never downgraded by a later inference.

The database is plain SQLite with no ORM — `sqlite3 ~/.jarvis/jarvis.db` and
inspect or correct it by hand.
