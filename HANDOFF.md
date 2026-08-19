# Jarvis — project handoff

Everything needed to pick this up cold. Last revised 18 August 2026.
**Next up: phase 3 — Raspberry Pi coordinator and Wake-on-LAN.**

---

## 0. Start here

### Before touching anything

**Everything is committed and merged to `main`.** There is no remote — this
repo has never been pushed anywhere, so `main` on this MacBook is the only copy
of all of it. Confirm the tree is clean before starting:

    cd "~/jarvis" && git status --short && git log --oneline -5

Deliberately no commit hash or test count here: both go stale within a commit
or two, and a handoff that lies about small things gets distrusted on the large
ones. Run the checks below and read the real numbers.

`phase-2-voice` is a leftover branch fully contained in `main` and can be
deleted (`git branch -d phase-2-voice`).

**"Aisha" is a test fixture, not a real person.** It appears throughout the
tests, the docs and the eval as the canonical example, and the user has
confirmed he has no sister by that name. Do not treat it as a fact about him,
and do not seed it into the real database at `~/.jarvis/jarvis.db`.

That database was cleared on 17 August: all four facts in it were wrong — an
inferred fact built from mangled speech, a *world* fact (`prime_minister_canada:
Mark Carney`) filed as a fact about the user, a captured credential
(`jarvis_search_key`), and the fictional sister. They are soft-deleted, so
`select * from facts` still shows them with `active = 0`.

### Know that it still works before you start

Three checks, in ascending cost. Run them now to establish a baseline, and
again after anything substantial. If a number moves, you did it.

    # 1. the whole suite, ~2s, no model, microphone or voice service needed
    ./.venv/bin/python -m unittest discover -s tests -t .

    # 2. latency — needs the PC awake. Run twice: the first run pays
    #    cold-start prefill and legitimately fails. Pass --gate 6 when the
    #    voice service is running, --no-voice to measure the brain alone
    ./.venv/bin/python -m jarvis.voice &
    ./.venv/bin/python voice_smoke_test.py

    # 3. reasoning quality — 16-17/17, moves by a case between runs
    ./.venv/bin/python eval_intelligence.py

**Check the machine before trusting any latency number.** Two things silently
corrupted a whole afternoon of measurement:

    sysctl vm.swapusage                       # 14/15 GB used means thrashing
    /Applications/Tailscale.app/Contents/MacOS/Tailscale status | grep desktop

The Mac has 16 GB and, with a browser open, sits at nearly full swap; under
that pressure the voice model gets paged to disk and everything measures 3-5x
slow. And a PC that has gone to sleep reports `offline, last seen Nm ago` —
turns then fail with `RemoteDisconnected` or a timeout, which looks like a code
bug and is not. Check both before believing a regression.

**Run the eval after any change to the persona in `agent.py`.** Most of that
prompt is scar tissue from a specific bug, and the guard tests in
`tests/test_agent.py::PersonaGuardTest` deliberately fail if a rule is deleted.
That is not the tests being brittle — it is them doing their job. Read the
docstring before "fixing" one.

### What phase 3 is

| | |
|---|---|
| **Gate** | A request from cellular wakes a sleeping PC and returns an answer |
| **Blocked on** | The Pi (not set up at all) for the build; an **Ethernet cable at the PC** for the gate |
| **Already done** | Tailscale, across Mac, PC and iPhone. That was phase 3 work pulled forward |
| **Untested** | Wake-on-LAN — and it cannot be tested until the PC is wired. See below |

Build order is unaffected: steps 1, 2, 4 and 5 need no Wake-on-LAN. Only the
gate does.

### The one architectural thing to get right

**Wake-on-LAN is a layer 2 broadcast and does not cross Tailscale.** A magic
packet is an Ethernet frame broadcast to the local segment; it is not routable
and a tailnet will not carry it. This is *why the coordinator has to be a
physical box on the same LAN as the PC*, and why the Pi cannot be replaced by
something in the cloud.

The division that falls out of that:

    iPhone ──(Tailscale, from anywhere)──► Pi ──(LAN broadcast)──► wakes PC
                                            │
                                            └──(Tailscale)──► PC runs inference

Tailscale gets the *request* to the Pi from anywhere. The LAN gets the *magic
packet* to the PC. Neither substitutes for the other. Verify Wake-on-LAN early
— before building any routing logic on the assumption that it works.

**The PC is on wifi, and that blocks Wake-on-LAN.** Wake over wireless
(WoWLAN) is a laptop feature; desktop wifi cards generally power down entirely
in S3 and are not listening for a magic packet. Ethernet NICs keep a trickle of
power for exactly this. So the Ethernet cable — expected within a couple of
weeks of 17 August — **is for the PC, not the Pi**, and phase 3's gate cannot
be met until it arrives.

**Decided:** leave the PC awake until then. Everything else in phase 3 — the
Pi, Tailscale, the coordinator, routing — is independent of Wake-on-LAN and can
be built and tested meanwhile. Only the gate waits.

    aa:bb:cc:dd:ee:ff      the PC's **wifi** MAC (192.168.1.150)

**Do not send a magic packet to that address once the PC is wired.** It was
resolved by ARP over wifi, so it belongs to the wireless adapter; plugging in
Ethernet gives the PC a different MAC and this one goes nowhere. The failure
looks like "Wake-on-LAN is broken" rather than "wrong address". Capture the
wired MAC when the cable arrives:

    Get-NetAdapter | Format-Table Name, InterfaceDescription, MacAddress, Status

---

## 1. What this is

A self-hosted voice assistant with persistent memory, spanning an iPhone, a
MacBook, a Windows PC, and a Raspberry Pi. Inspired by Jarvis from Iron Man:
wake word, natural conversation, memory of who people are, and control of the
user's devices.

**Full design memo (published artifact):**
https://claude.ai/code/artifact/e6f85cbb-4778-4432-835a-13ca1713ec7a

The memo covers topology, request lifecycle, the iOS delegation rule, the
memory model, hardware/model assignment, build phases, risks, and the
instrumentation plan. Read it before changing architecture.

**Repository:** `~/jarvis` (git, local only, no remote)

---

## 2. Hardware and network

| Device | Role | Details |
|---|---|---|
| Windows PC | **Primary worker** | RTX 5060 Ti 16 GB VRAM, Ryzen 5 7600X3D, 32 GB DDR5. Ollama 0.32.13, `qwen3:14b` pulled. LAN address moved `.144` → `.150`; use the Tailscale name, never the LAN IP. |
| MacBook Pro M3 | Secondary worker + dev machine | 16 GB unified. Ollama installed, `qwen3:8b` pulled. |
| iPhone 17 | Client only | Nothing built yet. |
| Raspberry Pi | Coordinator — **phase 3, not set up** | **Pi 3 Model B+**: 1.4GHz Cortex-A53 (64-bit capable), 1 GB RAM, gigabit Ethernet over USB 2.0, **micro-USB power** (not USB-C) and **full-size HDMI** (not micro) — both are Pi 4 conventions and both catch people out. 1 GB is ample: the coordinator routes, holds a 28 KB SQLite file and runs Tailscale; it never runs inference or synthesis. Needs 5V **2.5A** — undervoltage shows up as intermittent instability, not a clean failure. Ethernet is preferred for the coordinator but is not the blocker — **the PC being on wifi is**. See section 0: a desktop wifi card does not listen for magic packets in sleep, so the cable is needed at the PC end before Wake-on-LAN can work at all. |

**Tailscale is up** across all three devices as of 16 August. Use these names,
never LAN addresses:

| device | tailnet name | tailnet IP |
|---|---|---|
| MacBook Pro | `laptop` | 100.100.100.1 |
| Windows PC | `workstation` | 100.100.100.2 |
| iPhone | `phone` | 100.100.100.3 |

    OLLAMA_HOST=http://workstation:11434

The CLI is not on `PATH` — it lives at
`/Applications/Tailscale.app/Contents/MacOS/Tailscale`.

Connections are direct, not relayed (`tailscale ping` reports
`via 192.168.1.150:41641`), so there is no DERP latency penalty at home.

**It also solved the firewall problem without touching it.** The PC's Windows
Firewall had flipped to the Public profile and was filtering everything
including 11434, but Tailscale traffic arrives on its own interface and
sidesteps that entirely. Ollama was reachable by tailnet name immediately, with
no Windows-side change. The LAN path is presumably still blocked and nobody
needs to care.

### The LAN broke twice in one afternoon, two different ways

Worth reading before trusting any address in this file.

**The PC's DHCP lease moved**, from `.144` to `.150`. Every phase 1
measurement against the 14B came from the old hardcoded address and stopped
working with no code change.

**Then the Windows Firewall profile flipped to Public**, which is what a
Windows box does when the network it is on changes underneath it. The
firewall rule for Ollama was scoped to Private and quietly stopped applying.

Two diagnostic traps here, both of which cost time:

- **This LAN is a `/22`, not a `/24`.** The netmask is `255.255.252.0`, so it
  spans `192.168.1.0`–`192.168.1.255`. A sweep of `192.168.1.1-254` covers a
  quarter of it and proves much less than it appears to.
- **Ping is not a liveness test for a Windows host.** It blocks ICMP echo by
  default. Use ARP instead — it answers at layer 2 regardless:

      arp -n 192.168.1.150

  A resolved MAC means the machine is up and on the segment, whatever ping
  says. All ports filtered *including* 135/139/445 means the firewall profile
  is Public, not that the host is missing.

This is what the mesh is for. Both failures disappear behind a stable Tailscale
name and its own transport.

### Environment gotchas that cost time

- **No Homebrew on the Mac.** Ollama was installed from the .dmg. Anything
  needing `brew` has to be sourced another way.
- **System Python is 3.9.6.** All code is written to 3.9 syntax — no `X | Y`
  type unions, use `typing.Optional`/`List`/`Dict`.
- **No Anthropic API key anywhere.** Not in the environment, not in any shell
  profile, no `ant` OAuth profile. The `anthropic` SDK (0.122.0) *is*
  installed in the venv, but the hosted provider has never made a live call.
- The venv is at `./.venv` — always invoke as `./.venv/bin/python`.
- A variable exported in the user's interactive terminal is **not** inherited
  by agent-run shells. It has to be in **`~/.zshenv`** — not `~/.zshrc`, which
  only interactive shells read, so a value placed there is invisible to
  scripts, LaunchAgents and agent-run shells. This was got wrong once already.
- **pip does reach PyPI**, and wheels install fine — `sounddevice` ships a
  universal2 wheel with PortAudio bundled, so audio capture never needed brew.
  In the end nothing was pip-installed for phase 2 at all.
- **`swiftc` and the macOS SDK are present** (Command Line Tools, SDK 27.0),
  so Swift, AVFoundation and Speech.framework are available with no Xcode.
- **No `timeout` command** on this Mac — it is GNU coreutils, not BSD.

---

## 3. Decisions locked in

- **Topology:** Tailscale mesh. Pi = always-on coordinator, owns memory
  (SQLite) and routes requests, never runs inference. PC = primary inference
  worker, woken by the Pi via Wake-on-LAN. Mac = secondary worker. iPhone =
  client only.
- **Local models by default**, hosted API as a deliberate escape hatch.
- **iOS delegation rule:** the brain never acts on the phone. It resolves
  intent (`sister → Aisha → number`) and returns an *action* the phone
  executes via Shortcuts. Every new phone capability is one Shortcut, not an
  agent change.
- **Memory splits two ways:** facts are small and injected into every prompt;
  conversation history is large and reached through a search tool.
- **Fact provenance:** every fact carries `source` (`explicit` | `inferred`),
  confidence, and timestamps. Explicit is never downgraded by a later
  inference. Soft deletes keep bad inferences auditable.
- **iOS triggers chosen:** "Hey Siri, Jarvis" Shortcut, Action Button, AirPods
  squeeze, and an always-listening foreground app.
- **Both automatic and explicit** fact capture.
- **Output is the butler voice, and it cost the gate.** A Qwen3-TTS clone of
  Kokoro's `bm_lewis`, 4-bit, run as a service under `tts/`. Synthesis is
  3.5–3.8s a sentence against Apple's ~0.05s, so the 3s gate was **revised to
  ~5s deliberately** rather than quietly dropped. Apple's voices were rejected
  by ear across the whole default tier; Piper (0.25s, genuinely good) was the
  fast alternative and was turned down for the same reason. Siri's voices are
  walled off from third-party apps entirely — 181 voices are visible to an app
  and none of them is Siri.
- **Synthesis is central, not per-device.** Audio travels in the protocol and
  the client just plays it, so there is one voice everywhere and a phone never
  runs a 1.7B model. `JARVIS_TTS_URL` points anywhere, which is what would let
  synthesis move to the PC's GPU later without touching the clients.
- **Input is Apple-native** — `SFSpeechRecognizer` rather than Whisper. It
  streams partial transcripts *while* the user speaks, so almost nothing is
  left to transcribe when they stop, and phase 5's iOS client uses the same
  framework. Whisper would only begin once the utterance was over, which is
  most of the latency budget. Recognition is biased towards known names; see
  "Hearing names" below.
- **The brain owns no hardware.** It returns something to say or do; the client
  owns the microphone and speaker. The iOS delegation rule, applied one phase
  early — the Mac app and the iPhone are the same kind of client on the same
  protocol.

### Rejected, and why

- A peer-to-peer device mesh — needless distributed-systems complexity.
- Hosting the brain on the phone — iOS forbids background processes, and a
  ~3B on-device model can't do reliable multi-step tool calling.
- Same-subnet discovery — fails the moment the user leaves home.
- Whisper + Kokoro for phase 2 — see above.
- Porcupine for the wake word. It needs a Picovoice account and an access key,
  and the recogniser is already running continuously, so matching "jarvis" in
  the transcript costs nothing extra. Revisit only if false triggers become a
  problem — a dedicated wake-word engine is much better at rejecting them.
- Barge-in (interrupting Jarvis mid-sentence). Needs acoustic echo
  cancellation to do properly; without it he transcribes his own voice. The
  microphone is simply closed while he speaks.

---

## 4. What is built (phases 1 and 2)

119 tests, all passing, in about 2 seconds. No model, microphone or voice
service needed —
a scripted provider stands in for the model and the socket is driven directly.

```
jarvis/
├── config.py        env-var config; see table below
├── memory.py        Memory, Fact. SQLite: facts + messages tables.
│                    covers() guards automatic extraction against duplicates.
│                    prompt_block() renders facts *with ids* — the model cannot
│                    delete what it cannot name. vocabulary() feeds the
│                    recogniser, explicit facts only.
├── tools.py         remember / recall / list_facts / forget / search_history
│                    / look_up / web_search. Neutral schemas; converted per
│                    provider. available() withholds web_search without a key.
│                    schemas_for() is the one place the per-provider format is
│                    chosen — the agent and the warm-up must send the same block
├── web.py           Wikipedia (no key) and search backends (tavily / ollama /
│                    brave), stdlib HTTP only. Fetched text is labelled as
│                    third-party content, never as instruction.
├── agent.py         Agent.turn() — the loop. Facts in the system prompt,
│                    volatile context (timestamp) in the user turn.
├── warmup.py        one representative request at startup so the first real
│                    turn does not pay the prompt + tool-schema prefill.
│                    Never dispatches a tool, never writes to memory
├── wake.py          Wake-on-LAN. Magic packet, stdlib only, no privileges.
│                    Derives the subnet broadcast rather than guessing it —
│                    this LAN is a /22
├── extraction.py    extract_facts(), SyncExtractor (tests),
│                    BackgroundExtractor (worker thread, own DB connection).
│                    MAX_INFERRED_CONFIDENCE = 0.7
├── cli.py           REPL + one-shot. /facts /forget /session /help /quit
├── voice/           phase 2 — the same brain behind a socket
│   ├── protocol.py  newline-delimited JSON frames; FILLER lives here.
│   │                speak frames carry base64 WAV so any client can play it
│   ├── daemon.py    one client at a time; takes an agent *factory*, not an
│   │                Agent, and builds it on the serving thread
│   ├── speech.py    asks the voice service; splits replies into sentences so
│   │                the first is spoken while the rest is still being made
│   └── __main__.py  python -m jarvis.voice
└── providers/
    ├── base.py      Provider, Reply, ToolCall, ProviderError
    ├── ollama_provider.py     stdlib HTTP only, zero dependencies
    ├── anthropic_provider.py  the escape hatch — NEVER LIVE-TESTED
    └── scripted.py  deterministic stand-in for tests

tts/                 the butler voice, on its own Python 3.12
├── service.py       HTTP; model resident and warmed at startup
├── reference.wav    **this file is the voice** — lose it and it is gone
└── .venv/           mlx-audio; gitignored, ~394MB

macos/JarvisVoice/   the microphone and the speaker, in Swift
├── Sources/
│   ├── Listener.swift     AVAudioEngine + SFSpeechRecognizer, endpointing
│   ├── Speaker.swift      AVSpeechSynthesizer; didStart is the gate's clock
│   ├── BrainClient.swift  NWConnection, reframes the TCP stream on newlines
│   ├── VoiceLoop.swift    wake word, state machine, turn dispatch
│   └── main.swift         AppKit status window
├── Info.plist       the two usage descriptions TCC demands
└── build.sh         compile, bundle, ad-hoc sign

tests/  test_memory.py  test_agent.py  test_providers.py  test_extraction.py
        test_voice.py  test_warmup.py
smoke_test.py           live end-to-end run against a real model
voice_smoke_test.py     drives the socket with a real model, reports the gate
eval_intelligence.py    graded reasoning battery; ASR cases are real transcripts
```

The agent loop gained one optional argument: `Agent.turn(text, on_event=None)`.
It fires `("tools", [names])` before dispatching a tool call, which is how the
daemon knows to start talking before the turn is finished. Every existing
caller passes nothing and is unaffected.

### Configuration

| Variable | Default | |
|---|---|---|
| `JARVIS_HOME` | `~/.jarvis` | Database location |
| `JARVIS_PROVIDER` | `ollama` | `ollama` or `anthropic` |
| `JARVIS_MODEL` | `qwen3:14b` | Ollama model. Use `qwen3:8b` on the Mac |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | |
| `JARVIS_KEEP_ALIVE` | `30m` | VRAM residency. `-1` never unloads; empty leaves Ollama's 5m default |
| `JARVIS_ANTHROPIC_MODEL` | `claude-opus-5` | |
| `JARVIS_AUTO_EXTRACT` | `true` | |
| `JARVIS_EXTRACT_IDLE` | `2.0` | Seconds of quiet before a queued extraction runs. `0` disables |
| `JARVIS_THINK` | `false` | Reasoning mode. ~25x latency cost |
| `JARVIS_MAX_TOOL_ITERS` | `8` | |
| `JARVIS_WARMUP` | `true` | Representative request at startup, so the first turn does not pay the prefill. `--no-warmup` on the daemon |
| `JARVIS_TTS_URL` | `http://127.0.0.1:8770` | The voice service. Empty, or `--no-voice`, and clients synthesise the text |
| `JARVIS_SEARCH_PROVIDER` | `tavily` | `tavily`, `ollama` or `brave` |
| `JARVIS_SEARCH_KEY` | *(from `~/.zshenv`)* | Without it `web_search` is withheld. Wikipedia works regardless |

**`~/.zshenv` holds the live configuration** — the Tavily key, `OLLAMA_HOST`
pointed at `workstation`, and `JARVIS_MODEL=qwen3:14b`. So
`./.venv/bin/python -m jarvis.voice` with no environment set does the right
thing on this Mac.

It is in `.zshenv` and not `.zshrc` deliberately: **`.zshrc` is read only by
interactive shells**, so a key placed there is invisible to scripts,
LaunchAgents and agent-run shells. That matters for phase 3, when the brain
runs as a service. The file is `chmod 600` and contains a real credential —
never commit it, never echo it into the repo.

### Commands

Tests (no model needed):

    cd "~/jarvis"
    ./.venv/bin/python -m unittest discover -s tests -t . -v

Live smoke test against the PC:

    OLLAMA_HOST=http://<pc-tailscale-name>:11434 JARVIS_MODEL=qwen3:14b \
      ./.venv/bin/python smoke_test.py ollama

REPL against the PC:

    OLLAMA_HOST=http://<pc-tailscale-name>:11434 JARVIS_MODEL=qwen3:14b \
      ./.venv/bin/python -m jarvis.cli

Nothing in the code hardcodes an address — `OLLAMA_HOST` and the app's
`--host` flag are the only two places one appears. Only the docs needed
changing when `.144` died.

### Voice

Build the app once, then start the brain and launch the app:

    ./macos/JarvisVoice/build.sh
    ./.venv/bin/python -m jarvis.voice
    open -a macos/JarvisVoice/build/JarvisVoice.app

**Launch it with `open`, never by running the binary** — the binary is killed
by TCC. The reason and the full evidence table are in `macos/README.md`; it is
the single most expensive thing discovered this phase.

Measure the brain half without a microphone:

    ./.venv/bin/python voice_smoke_test.py

### Phase 1 gate — PASSED

"Who is my sister" answers correctly across a process restart, both from the
injected fact block and through a `recall` tool call. Covered by
`tests/test_agent.py::PhaseOneGateTest` (scripted, deterministic) and verified
live against qwen3:14b.

### Intelligence — measured, 16–17/17

`eval_intelligence.py` is a graded battery, not a test suite: it runs real
conversations against a real model and checks replies for what must and must
not be there. Run it after any prompt change.

    ./.venv/bin/python eval_intelligence.py            # everything
    ./.venv/bin/python eval_intelligence.py asr        # one category
    ./.venv/bin/python eval_intelligence.py --verbose  # show every turn

| category | score | what it covers |
|---|---|---|
| reference | 3/3 | "my sister", "she", "it" across a topic change |
| judgement | 3/3 | ambiguity, refusing to invent, declining what it cannot do |
| tools | 4/4 | looks up when stale, does *not* look up when it knows |
| intent | 3/3 | implicit requests, corrections, brevity for speech |
| asr | 3–4/4 | recovering meaning from a damaged transcript |

**The ASR cases are verbatim from the real log**, mangled exactly as the
recogniser produced them — that is the point. Clean input is not what the model
gets.

Scores move by a case between identical runs. Treat a single run as noise and a
category dropping by more than one as a signal.

### Hearing names: contextual biasing

Proper nouns were the weak point — "Fable 5" came back as "table 5", and asked
about it the model answered confidently about Schoenberg's Op. 23 and the
periodic table. Fixed at both ends:

**At the source.** `SFSpeechRecognizer` accepts `contextualStrings`, which bias
recognition towards expected vocabulary. The brain sends them in the `ready`
frame: `protocol.BASE_VOCABULARY` (the wake word and the terms Jarvis uses to
talk about itself) plus `Memory.vocabulary()` — every proper noun the user has
stored. So memory improves hearing, and telling Jarvis about a person makes
their name easier to catch from the next connection on.

**Explicit facts only, and this matters.** Inferred facts are extracted from
conversation that came through the same recogniser, so they carry its errors —
the real database held `Sotera` and `Op.5`, mishearings of Sonnet and Opus 5
that the extractor wrote down as though they were things. Biasing towards those
would close a feedback loop: mishear a word, store it, teach the recogniser to
prefer the mistake, mishear it more confidently. Only what the user deliberately
stated is allowed to shape hearing.

**Downstream.** Biasing cannot cover every name in the world, so the persona
also forbids forcing an unfamiliar name onto the nearest thing that sounds like
it — look it up, ask which was meant, or say so. It now answers "Could you
clarify what you meant by Claude Op. 5?" instead of inventing Schoenberg.

### Phase 2 gate — PASSED at 3s, then deliberately revised to ~5s

The gate was met: **2005, 2340, 2271 and 2192 ms** end to end, measured with a
real voice through Apple's synthesiser, against a 3s target.

It was then given up on purpose. The butler voice synthesises at 3.5–3.8s a
sentence where Apple's costs ~0.05s, and no configuration is both natural and
fast — so the target moved to ~5s rather than the voice being dropped. Recorded
here so nobody later reads a passing 5s run as the original claim.

**Measured with the butler voice**, warm, 4/4 against the revised target:
**3.81, 3.85, 4.58 and 4.62s** to first audio, through the brain and the voice
service. Taken with the Mac at 14.9/15.4 GB swap, so pessimistic rather than
best case.

That is everything but the microphone. The 0.9s endpointing wait sits on top,
putting end of speech to first audio near **4.7–5.5s**. The one piece still
unmeasured is a run with a real voice through the app — say a few things and
read `grep "first audio" ~/.jarvis/voice.log`.

The brain-half figures below predate the voice change and are still valid for
the brain: 4/4 locally and against the PC over Tailscale, warm, extraction on.

| turn | M3 / qwen3:8b | PC / qwen3:14b over Tailscale | |
|---|---|---|---|
| "my sister is Aisha" | 2.26s | **1.02s** | one tool call |
| "who is my sister" | 1.18s | **0.40s** | no tool call |
| "good morning" | 0.83s | **0.62s** | |
| "what is the capital of France" | 0.66s | **0.38s** | |

The PC on the larger model, across an encrypted overlay, beats the MacBook on
the smaller one locally by 2–3x. Same conclusion as phase 1, now with the
network hop being Tailscale rather than a bare LAN.

Reproduce with `voice_smoke_test.py`, which prints PASS/FAIL per turn against
the 3s target and exits non-zero if any turn misses.

Two caveats, stated plainly:

- These are the **brain only**. Measured end to end with a real voice, the
  same turns came out at **2005, 2340, 2271 and 2192 ms** — all inside the
  gate. The app itself costs ~20ms; the rest is the 0.9s endpointing wait plus
  the model. Logged on every turn in `~/.jarvis/voice.log`.
- The first turn against a cold model pays the load (~8s on the 8B, ~10s on
  the 14B) and misses the gate outright. `JARVIS_KEEP_ALIVE` (default 30m)
  stops the weights unloading between conversations, but **that is not
  sufficient on its own** — see below.
- **Warming the weights is not warming the model.** After a `"hi"` warm-up the
  14B still spent 4.01s on its first tool-calling turn, because that request
  was the first to prefill the real system prompt and tool schemas; the same
  turn measured 1.02s on the next run. Any pre-warm has to send a
  representative request, tools included, or it buys almost nothing.

---

## 5. Measured

Warm model, thinking off, extraction in the background. These replace the
estimates in the design memo.

| Turn | M3 / qwen3:8b (local) | PC / qwen3:14b (over LAN) |
|---|---|---|
| Resolve a stored fact (one tool call) | 6.2s | **2.9–3.1s** |
| State a fact (one tool call) | 11.7s | **2.6s** |
| With background extraction running | 12.2s | 3.3s |
| No tool call at all | 1.8s | not measured |
| Model load, first call | 0.8s (8B) | ~20s (14B) |

The PC is faster on the larger model *across the network* than the MacBook is
locally. The network hop costs far less than the M3's lack of a real GPU.

Findings worth keeping:

- **Reasoning models think before every reply.** Disabling it cut a recall
  from 47.0s to 1.8s. `JARVIS_THINK=false` by default.
- **Extraction in the reply path doubled latency** (22.4s → 48.3s). On a
  worker thread the cost disappears (3.0s vs 3.3s).
- **Model size matters beyond speed.** See the perspective bug below.

### Phase 2 additions

**Time to first token is 0.31s** on the 8B, against 1.47–2.00s for a complete
reply. Streaming the reply into synthesis sentence by sentence is therefore
worth having, but less than that gap suggests: the persona answers in one or
two sentences, so the first sentence often *is* the whole reply. Not built —
the filler solved the case that actually threatened the gate.

**Most turns need no tool call at all.** "Who is my sister" is answered from
the injected fact block. The phase 1 note that a tool-calling turn costs
2.6–3.1s is true but describes the exception; it was the basis for believing
the phase 2 gate was out of reach, and that belief was wrong.

**A worker thread did not make extraction free.** Ollama serialises per model,
so extraction runs *in front of* the next reply rather than beside it:

| "who is my sister", warm 8B, over the socket | first audio |
|---|---|
| extraction off | 1.19s |
| extraction on, before the fix | 3.94s |
| extraction on, after the fix | **1.18s** |

The fix is `JARVIS_EXTRACT_IDLE` — hold queued extraction until the
conversation has been quiet for 2s. Spoken turns arrive in bursts and
extraction has no deadline, so it takes the gaps. `drain()` and shutdown
bypass the holdback.

---

## 6. Bugs found and fixed

Each was found by running the thing for real, not by reading the code.

| # | Bug | Fix |
|---|---|---|
| 1 | Missing Anthropic credentials surfaced as a raw `TypeError` from inside the SDK and **crashed the whole REPL** | Credential check at construction; broad exception catch at the provider boundary so nothing kills the session |
| 2 | Automatic extraction produced **8 facts from 2 sentences** — one fact restated under four keys. Prompt grows unboundedly since all facts are injected | `Memory.covers()` — skip values an existing fact already contains |
| 3 | Inferred facts all had `confidence=1.00`; models self-report 1.0 for everything, defeating provenance | Cap inferred confidence at 0.7 |
| 4 | Replies volunteered unrelated facts from the list | System prompt: "Answer only what was asked" |
| 5 | `covers()` only checked one direction, so a *fuller* restatement of a known fact still landed | Containment now counts both ways |
| 6 | Concurrent connections raced on the WAL pragma → `database is locked`. SQLite won't switch journal mode while another connection holds the file; a busy timeout does **not** help. Worked before only by accident of ordering — would have broken when the coordinator and a worker shared a database | First connection sets it, the rest inherit it |
| 7 | `strftime("%-d")` is not portable to Windows — the primary worker | Build the timestamp field by field |
| 8 | Shell commands pasted into the REPL were sent to the model as chat | `_looks_like_shell()`; needs a structural signal, not just a command word ("python is a good language" is speech) |
| 9 | **qwen3:8b confuses perspective** — answers "*My* sister is Aisha". An explicit system-prompt instruction does not fix it | Not fixed in code. qwen3:14b gets it right with no prompt changes. Treat 8B as a dev fallback only |
| 10 | **A CLI binary touching speech recognition is SIGABRT'd by TCC.** Survives neither an embedded `__TEXT,__info_plist` nor ad-hoc re-signing nor living inside a bundle if the executable is invoked directly. Cause is responsible-process attribution: a shell-launched binary inherits its parent's identity, and the shell has no usage description | Ship a signed `.app` and launch it through LaunchServices (`open -a`). Full evidence table in `macos/README.md`. This also removed stdio as an option and is why the brain and client talk over a socket |
| 11 | **Background extraction queued in front of the next reply**, not beside it — Ollama serialises per model. A 1.19s recall became 3.94s, missing the phase 2 gate. Was a known open issue deferred as "not worth solving until it bites" | `JARVIS_EXTRACT_IDLE`: hold extraction until the conversation is quiet. Back to 1.18s |
| 12 | **A daemon serving on a worker thread cannot use a Memory built on another.** `sqlite3.threadsafety` is 1 here (`THREADSAFE=2`), so the connection is thread-affine and it raises rather than working by luck. Surfaced as a socket timeout, not an error | `VoiceDaemon` takes an agent *factory* and calls it on the serving thread, the same rule `BackgroundExtractor` already followed. Passing a built Agent now raises `TypeError` immediately instead of failing later and quietly |
| 13 | **Stopping the daemon waited on the client to hang up.** Closing the listening socket does not disturb a connection already being served, and that thread is parked in a blocking read — every test paid a 2s join timeout | `close()` also `shutdown()`s the live client socket. Suite went from 14.2s back to 0.1s |
| 14 | **The app would not connect to the brain until microphone permission was answered.** The connection was inside the authorisation callback, so an unnoticed dialog looked like a broken socket | Connect first, ask for permission separately. Two independent failures now look like two |
| 15 | **A second client sat silently in the accept queue** until it timed out. One conversation at a time is deliberate, but "busy" and "down" looked identical — the smoke test hung for five minutes because the app was still running | The daemon watches the listening socket alongside the live one, accepts the extra connection and refuses it in words. Framing is now done by hand rather than with `makefile().readline()`, whose private buffer can hold a whole frame that `select()` cannot see |
| 16 | **Jarvis claimed to delete facts it had not deleted.** Asked "forget what I said" it replied "I have removed the previous information from my records" and called no tool; the fact was still there. Root cause was structural, not the model being sloppy — `forget` took only `fact_id`, and `prompt_block()` never showed ids, so the model could see a fact and had no way to delete it. Rather than calling `list_facts` to find out, it improvised | Ids now appear in the fact block; `forget` also accepts `match` (a description), removing nothing when it is ambiguous or matches nothing; persona forbids claiming an action no tool performed. 0/3 → 3/3 on the exact phrase that failed |
| 17 | **False claims of currency.** "As of now, the latest iPhone model is the iPhone 15 Pro" — said in August 2026, to a user holding an iPhone 17, immediately after correctly stating the date. The staleness is unavoidable; presenting it as current is not | Persona separates memory (current, reliable) from training data (frozen, uncheckable), and bans "as of now" / "currently" / "the latest" about the outside world. It now declines and points to a live source. Verified not to over-correct: memory, stable facts, arithmetic and domain questions are all still answered |
| 18 | **Wikipedia's answer was being truncated off.** Reference articles open with definition and history and leave "X is the current holder" until the end of the lead, so a character cap removes exactly the sentence a time-sensitive question wanted. At 1,200 chars it explained what the US presidency *is*; at 2,600 it still missed the president by ~300 chars | Cap raised to 4,000, enough for a whole lead (measured: presidency 2,991, Apple 2,787, PM of Canada 1,546), plus a persona line telling it to read to the end because the answer is usually there |
| 19 | **It asked permission to search instead of searching.** Wikipedia returned a real but unhelpful article — asked who won the last race it got the article on Formula One — and the model replied "would you like me to perform a web search?", turning its own job into a question. On the voice path that wastes an entire turn. A system-prompt rule did not stop it | The instruction now rides in the `look_up` *result*, immediately above where the model is deciding: "If the above does not answer the question, call web_search now. Do not ask the user." Same lesson as bug 16 — put it where the decision is made, not in the preamble |
| 20 | **It claimed to have performed a device action it has no tool for.** Asked "switch windows to the terminal" — verbatim from the log — it answered "Switching to the terminal." It has no desktop control at all until phase 6. Same disease as bug 16, in a new domain: the memory rule was written narrowly and did not generalise | The rule now covers the world, not just memory: it cannot open or switch applications, send messages, place calls, set timers or play music, and must say so. Now answers "I cannot switch windows or control your computer" |
| 23 | **A shortened voice reference sounds identical and then breaks.** Trimming the 20s reference cut a first sentence from 3.65s to 1.69s and was indistinguishable on the sentence it was tested with. Across varied phonetic content it fell apart: pitch spread went 4.7Hz → 13.3Hz → 30.4Hz as the reference shrank, and the 10s and 2s references intermittently *ran away*, spending up to **188 seconds** on one sentence | Keep the full 20s reference; it is the only configuration that is reliably the same person. Also `max_tokens` is now capped proportional to text length, because an assistant that can hang for three minutes is broken regardless. The general lesson: one sample is not evidence for a voice — vary the phonetics |
| 24 | **The machine corrupted the measurements, twice.** An end-to-end run came back at 8.9–13.6s against a projected 4.5s, and the brain alone had apparently regressed 7x. Neither was real: the Mac was at 14/15 GB swap so the voice model was paged to disk, and the PC had fallen asleep mid-run (`offline, last seen 2m ago`), so turns failed with `RemoteDisconnected` | No code change. Check `sysctl vm.swapusage` and `tailscale status` before believing any latency regression — both are in the start-here checklist now |
| 22 | **The extractor stored things that are not facts about the user** — including a credential. A real database held `jarvis_search_key: tvly-paste-your-key-here` (the placeholder out of a chat message) and `prime_minister_canada: Mark Carney` (a *lookup result*, filed as a fact about the user). Memory is injected into every prompt, so a captured key would have been read out to every subsequent model call, hosted ones included, and stayed invisible until someone read the database by hand | Prompt now says facts about the *person* only, never the world, and never credentials. Because the prompt was already being ignored, `looks_like_a_secret()` also drops them in code — eager by design: a missed fact costs nothing, a captured key does not |
| 21 | **It gave up on a damaged transcript instead of reading through it.** "has a run opened up the strait of hormones" — really "has Iran opened up the Strait of Hormuz" — got "I do not understand the query" | The persona now states that input comes from speech recognition and is often wrong on names and places, with the real examples, and that guessing sensibly beats refusing. It now recovers both the strait and Iran. Proper nouns it has never seen are still a weakness — see the intelligence section |

---

## 7. Open issues

- **The Tavily key lives only in the environment.** It is not in the repo and
  must not be — `JARVIS_SEARCH_KEY`, set in the shell that starts the brain.
  Free tier, 1,000 credits/month, no card attached, so the worst case if it
  leaks is quota abuse rather than a bill. Providers implemented: `tavily`,
  `ollama`, `brave`. **Brave's card-free tier was withdrawn** and now requires
  a card with no spending cap — checked August 2026, do not reach for it from
  memory.
- ~~**The voice protocol has no authentication**~~ — **fixed**, 18 August.
  `JARVIS_VOICE_TOKEN` is a shared secret a client presents in its `hello`
  frame; an empty value disables the check, which is right on loopback and
  keeps the current setup working unchanged. Compared with
  `hmac.compare_digest`, because a plain `==` leaks the matching prefix through
  timing. The guard sits on the read loop rather than the hello handler — a
  client that skipped the handshake and went straight to `utterance` would
  otherwise be served without ever presenting one. A refused client is told
  why and hung up on, since a wrong secret is far more often a misconfiguration
  than an attack, and silence would send its owner hunting a network fault.
  The macOS app reads the same variable from its environment.

  **This is defence in depth, not the control.** Tailscale ACLs are the
  control, and the draft policy is `ops/tailscale-acl.hujson`, still unapplied.
  The token is what stands up when an ACL is wrong.
- ~~The end-to-end voice latency has never been measured~~ — **measured**, with
  a real voice: 2005, 2340, 2271, 2192 ms end of speech to first audio, all
  inside the 3s gate. The app adds only ~20ms over the brain's own figure, and
  the 0.9s endpointing wait is already inside those numbers. Read them out of
  `~/.jarvis/voice.log` (`grep "first audio"`).
- **The Anthropic provider has never made a live call.** Its wire-format
  conversion is unit-tested (`tests/test_providers.py`) but unproven end to
  end. Needs an API key.
- ~~**Cold-start still misses the gate**~~ — **built and measured**, 17 August.
  `jarvis/warmup.py` sends one representative request at daemon startup: the
  real system prompt and the real tool schemas, which are the fixed prefix
  every turn pays to prefill. Measured against the PC on qwen3:14b, weights
  evicted before each run so the model was genuinely cold:

  | first tool-calling turn | |
  |---|---|
  | cold, no warm-up | 12.15s then 5.29s |
  | with warm-up | **1.92s, 1.96s** |

  Re-measured independently on 18 August, weights evicted the same way:
  **4.30s → 0.95s**, a FAIL on the 3s gate turned into a PASS, with the
  warm-up itself costing 3.83s off the reply path. Different absolute
  numbers, same effect — which is the point of measuring it twice.

  −64% on the best cold run, and the variance collapses — the cold pair spans
  7s, the warmed pair 40ms. **The total wall clock is unchanged** (3.6–3.8s of
  warm-up plus a ~1.9s turn); what moved is *who waits for it*. The prefill is
  now paid at startup with nobody listening instead of by the first sentence
  spoken. Against the ~5s butler gate that is the difference between a first
  turn at roughly 9s (5.3s brain + ~3.6s synthesis) and one at the gate.

  `JARVIS_WARMUP=false` or `--no-warmup` turns it off, which is how the cold
  number above was taken. Startup only, deliberately not on a timer: re-warming
  inside the 30m keep-alive window is just `JARVIS_KEEP_ALIVE=-1` with extra
  steps, and that was already turned down for parking ~9.6GB on a gaming PC.
- **The microphone transcribes the entire room, continuously.** The real log is
  mostly background video and other people's conversation — hundreds of lines
  of Brawl Stars commentary, a Michael Jackson documentary, adverts. None of it
  reached the model, because the wake word filtered it, but that means **the
  wake word is the only thing standing between ambient audio and the agent**,
  and it is a substring match with no rejection model. "Don't Jarvis" triggered
  a turn. Three consequences, all real:
  - **Privacy.** Everything said near the Mac is being transcribed. On device,
    never sent anywhere, and never stored — but it is happening, and it should
    be a deliberate choice rather than a surprise.
  - **Battery and CPU**, which is the phase 5 concern on a phone.
  - **False triggers**, which stop being cosmetic in phase 4 when the agent can
    place calls. Any outbound or destructive action needs confirmation.

  **Decided 18 August: accepted for now.** The eventual fix is a setting that
  swaps the wake word for a hotkey or the Action Button, rather than always
  listening — not a bug fix but a mode the user chooses. Note barge-in made
  this slightly worse: the microphone now stays open during replies too.
- **Barge-in — built, not yet confirmed at runtime.** The microphone now stays
  open while Jarvis speaks and his own voice is subtracted from what the
  recogniser hears, using macOS `setVoiceProcessingEnabled` on both the input
  and output nodes. Two things are deliberate: echo cancellation is *asked for,
  never assumed* — `Listener.canHearOverSpeech` records whether it actually
  enabled, and if it did not the microphone is closed during speech exactly as
  before — and a single stray word does not count as an interruption
  (`isDeliberateInterruption`), because cutting him off for a cough is worse
  than making the user say one more word.

  **Unverified:** the capability was confirmed available on this machine with a
  standalone probe, and the integration compiles, but the runtime path has not
  executed — the app was waiting on a TCC consent dialog when it was last
  launched. Grant the prompts, then check for `echo cancellation on` in
  `~/.jarvis/voice.log` and try talking over a long answer. Note that
  rebuilding re-signs the bundle and can make TCC prompt again.
- **Reply streaming is not built.** Time to first token is 0.31s against
  1.5–2.0s for a whole reply, so streaming into synthesis would help on longer
  answers. The protocol already carries `final` on `speak` frames for it.

---

## 8. What's next

Phases from the design memo, with their pass/fail gates:

| Phase | | Gate | Status |
|---|---|---|---|
| 1 | Agent core + memory, text only | "who is my sister" survives a restart | **done** |
| 2 | Voice loop on one machine | End of speech to first audio, under 3s — **revised to ~5s** for the butler voice | **done**; 2.0–2.3s measured on the original target, butler figure still projected |
| 3 | Pi coordinator, Tailscale, Wake-on-LAN | A request from cellular wakes a sleeping PC and returns an answer | next |
| 4 | iPhone via Shortcuts | "Jarvis, call my sister" places the call hands-free | |
| 5 | Native iOS client | Survives an hour backgrounded at acceptable battery cost | |
| 6 | Mac worker + desktop control | Killing the PC mid-session fails over to the Mac invisibly | |

### Before phase 3: one five-minute job

The socket half is measured (3.81–4.62s with the butler voice; see the gate
section). What is left is a run with a **real voice through the microphone**,
which is the only part that exercises endpointing. Say four or five things to
the app, then:

    grep "first audio" ~/.jarvis/voice.log

Expect roughly 4.7–5.5s. If it comes back much worse, check swap first.

### Phase 3, in the order that de-risks it

Everything before step 4 is hardware and networking with no code. Resist
writing the coordinator until Wake-on-LAN is proven, because if it does not
work the design changes.

**0. Hardware.** A Pi 3 B+ needs: a 16–32 GB Class 10 / A1 microSD, a **5V 2.5A
micro-USB** supply, and an Ethernet cable. The MacBook has a built-in SD reader,
so no card reader is required — just the microSD-to-SD adapter that usually
ships with the card. A monitor is optional if you configure the card headless,
and the Pi 3 takes **full-size HDMI** if you do want one. A case and heatsink
are worth it for something running continuously.

**1. Flash and network the Pi.**
Raspberry Pi OS Lite 64-bit, headless. In Raspberry Pi Imager's settings, set
the hostname, enable SSH, and give it the wifi credentials *before* writing the
card — otherwise it needs a monitor and keyboard. Prefer **Ethernet** if the Pi
can reach the router by cable: the coordinator is the always-on component, and
Wake-on-LAN depends on it sharing a broadcast domain with the PC.

**Checked 17 August 2026, because both of these were stale here:**

- **Pi OS is Trixie now** (Debian 13, released 18 Jun 2026, kernel 6.18, 501 MB
  for Lite 64-bit). Bookworm has moved to Legacy. Trixie ships Python 3.13,
  which is fine — the code is 3.9 syntax and runs on anything newer. It also
  enforces PEP 668, so `pip install` outside a venv is refused; the brain needs
  its own venv on the Pi exactly as it has one on the Mac.
- **Imager's OS customisation has a live bug**
  ([#1439](https://github.com/raspberrypi/rpi-imager/issues/1439), open): on
  2.0.3 and 2.0.6, flashes *after the first* silently applied only the
  hostname. User account and SSH settings were dropped; wifi survived. For a
  headless Pi that is the worst possible failure — it boots, joins wifi, and
  cannot be logged into. **Use 2.0.11.1 or newer** (2.0.11, 14 Aug, fixed
  credential handling and added a check that the customisation files landed).

Either way, do not trust it: **read the boot partition before ejecting the
card.** The Mac mounts it as `/Volumes/bootfs`, and the first-boot config is
plain text sitting on it —

    ls /Volumes/bootfs
    cat /Volumes/bootfs/custom.toml       # rpi-preseed, current format
    cat /Volumes/bootfs/user-data         # cloud-init, if that was used
    cat /Volumes/bootfs/firstrun.sh       # older format

Confirm the hostname, the username, the SSH public key and the wifi SSID are
actually in there. Thirty seconds against an unrecoverable Pi.

Prefer **public-key SSH only**. The key for this is already generated:
`~/.ssh/jarvis_pi` on the Mac, public half in `~/.ssh/jarvis_pi.pub`.

Confirm before continuing: `ssh -i ~/.ssh/jarvis_pi <user>@<pi-hostname>.local`
works, and `python3 --version` is 3.9 or newer.

**2. Put the Pi on the tailnet.**

    curl -fsSL https://tailscale.com/install.sh | sh
    sudo tailscale up

That prints a login URL for the user to approve — an account action, not one to
automate. Then confirm from the Mac that the name resolves, and **add the Pi to
the tailnet table in section 2**.

Consider `sudo tailscale up --ssh` so the Pi is reachable from anywhere, and
enable key expiry exemption for it — a coordinator whose key expires while the
user is away is a coordinator that is down.

**3. Prove Wake-on-LAN — deferred until the PC is wired.**

This was meant to come first because it can kill the design. It cannot be run
yet: the PC is on wifi and desktop wifi cards do not wake from sleep. Until the
cable arrives the PC stays awake, and steps 4 and 5 proceed without it.

When the cable is in, do this *before* building anything on top of it. It does
not need the Pi — `jarvis/wake.py` sends the packet from anywhere on the
segment, so it can be settled from the Mac:

    ./.venv/bin/python -m jarvis.wake --status workstation
    ./.venv/bin/python -m jarvis.wake aa:bb:cc:dd:ee:ff --host workstation

**Wifi is very probably fine**, contrary to the usual advice, and there is
evidence for it: the PC's MAC was resolved by ARP *from the Mac over wifi*, and
ARP is a broadcast. If broadcast frames already cross from wifi to the PC, a
magic packet will too. Ethernet is still preferable for an always-on
coordinator, but a missing cable is not a reason to delay this test.

On the PC: enable Wake-on-LAN in the BIOS/UEFI, then in Windows under Device
Manager ▸ the network adapter ▸ Power Management, allow the device to wake the
computer and permit only a magic packet. Windows **Fast Startup** must be off —
it hibernates rather than sleeps, and a hibernated NIC does not listen.

Then sleep the PC and try it for real, from the Mac:

    ./.venv/bin/python -m jarvis.wake aa:bb:cc:dd:ee:ff --host workstation

That waits for the machine to answer rather than reporting success the moment
the packet leaves — nothing acknowledges a magic packet, so "sent" means
nothing on its own. Verify the wake survives: (a) a short
sleep, (b) an overnight sleep — some NICs drop power after a while, which is
the failure that only shows up in real use, and (c) a full power cycle of the
PC, since some BIOS settings do not persist.

If Wake-on-LAN cannot be made to work, say so and stop rather than building
around it. The fallbacks are worse and should be a deliberate decision: leave
the PC always on, or let the Mac be the primary worker when the PC is asleep.

**4. Move the brain to the Pi.**

The Pi runs `jarvis.voice`, owns the memory database, and calls `OLLAMA_HOST`
on the PC. It never runs inference — a Pi cannot, and it does not need to.

**The voice service does not move with it.** `mlx-audio` is Apple Silicon only,
so synthesis stays on the Mac while the brain sits on the Pi, and the Pi
fetches audio over the tailnet via `JARVIS_TTS_URL`. That is a worker, exactly
like Ollama on the PC — the coordinator routes to both and computes neither.
Two consequences worth deciding on rather than discovering:

- Audio crosses the network per sentence (a few hundred KB). Fine on a tailnet,
  and it is why the client needs only one connection.
- **The Mac must be awake for Jarvis to have its voice.** If that is
  unacceptable, the answer is to move synthesis to the PC — Qwen3-TTS has
  PyTorch builds that run on the RTX 5060 Ti, and `JARVIS_TTS_URL` already
  points anywhere. That is also the better long-term home: a 16 GB Mac holding
  the voice model alongside a browser was measurably tight.

Two things to get right, both of which are already flagged as open issues:

- **The database moves.** It currently lives at `~/.jarvis/jarvis.db` on the
  Mac and holds real facts. Copy it, do not recreate it. Take a backup first
  — and note the memory currently contains inferred facts derived from
  mangled speech (`Sotera`, `Op.5`), which are worth deleting on the way.
- **The socket gets authentication, or Tailscale ACLs do.** The daemon has
  none. On loopback that was fine. Bound to the tailnet so the phone can reach
  it, anything on the tailnet can read every fact and write new ones. The
  daemon prints a warning when bound off-loopback; that is a signpost, not a
  control. **Do the ACLs.**

**5. Route.**
The coordinator picks a worker: PC if awake, wake it if asleep, Mac as fallback.
The provider interface already makes this a construction choice rather than a
change to the loop — `providers/__init__.py::build()` is where it goes.

**6. The gate.** A request from cellular — wifi off on the iPhone — wakes a
sleeping PC and returns an answer.

Also worth doing, none of them blocking:

- **Test from cellular** even before the Pi. The tailnet has only ever been
  used with every device on the same wifi; turn wifi off on the iPhone and
  confirm it still reaches `workstation`. That is the claim Tailscale is
  here to make and it is unverified.
- **Tailscale ACLs** — drafted at `ops/tailscale-acl.hujson`; apply once the
  Pi has joined and its tailnet address can replace the placeholder.

### Do not undo these without reading why

Each of these looks like something worth tidying up. Each is load-bearing and
was paid for with a real bug — the reasoning is in the code comment beside it.

| Looks wrong | Why it is that way |
|---|---|
| The voice reference is a whole 20 seconds | Shorter is much faster and sounds identical on one sentence, then intermittently hangs for three minutes and stops being the same person. Bug 23 |
| TTS is a separate process with its own venv | `mlx-audio` needs Python 3.12; the brain is written to 3.9 because macOS ships 3.9 and there is no Homebrew. They cannot share an interpreter |
| `VoiceDaemon` takes an agent *factory*, not an `Agent` | SQLite connections are thread-affine here (`threadsafety == 1`). Passing an Agent works until someone serves from a thread, then fails as a socket timeout rather than an error. Bug 12 |
| The macOS app must be launched with `open`, never by running the binary | TCC kills it otherwise, and no amount of signing helps. It is also why the brain and client talk over a socket at all. Bug 10, and `macos/README.md` |
| `Listener` carries a `generation` counter | Cancelling a recognition task delivers its error asynchronously; without the counter, a stale handler restarts the live task and the loop goes permanently deaf after one turn |
| The persona is long and repetitive | Almost every paragraph is a fixed bug — claimed deletions, false currency, claimed device actions, ASR recovery, proper nouns. `PersonaGuardTest` fails on purpose if one is removed |
| `Memory.vocabulary()` uses explicit facts only | Inferred facts came through the same recogniser and carry its errors. Biasing recognition towards them closes a feedback loop that entrenches mishearings |
| Extraction waits for a quiet conversation | Ollama serialises per model, so extraction runs *in front of* the next reply. Removing the holdback triples worst-case latency. Bug 11 |
| Wikipedia extracts are capped at 4,000 chars, not less | The answer to "who currently holds this" sits at the *end* of a lead. Smaller caps cut it off and produce a confident answer about the wrong thing. Bug 18 |
| `look_up` results end with "call web_search now" | A system-prompt rule did not stop the model asking permission to search. The instruction has to sit where the decision is made. Bug 19 |

### Known traps waiting in later phases

- **iOS background listening is the weakest link.** Holding an audio session
  stops the phone sleeping deeply; the battery cost is real. Gate
  always-listening to charging or home wifi and lean on the Action Button and
  AirPods squeeze elsewhere.
- **Sideloaded iOS builds expire every 7 days** on a free Apple developer
  account. A paid account ($99/yr) extends it to a year.
- **Wake-on-LAN is fragile** — depends on BIOS settings, NIC power state, and
  the machine sleeping rather than hibernating. Verify early in phase 3; the
  whole away-from-home story rests on it.
- **False wake-word triggers** on a device that can place calls are worse than
  annoying. Any outbound or destructive action needs confirmation.
