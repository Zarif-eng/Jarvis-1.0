# Jarvis — project handoff

Everything needed to pick this up cold. Written 16 August 2026, end of phase 1.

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
| Windows PC | **Primary worker** | RTX 5060 Ti 16 GB VRAM, Ryzen 5 7600X3D, 32 GB DDR5. LAN `192.168.1.144`. Ollama 0.32.13 bound to `0.0.0.0:11434`, firewall open on private networks. `qwen3:14b` pulled. |
| MacBook Pro M3 | Secondary worker + dev machine | 16 GB unified. LAN `192.168.1.110`. Ollama installed, `qwen3:8b` pulled. |
| iPhone 17 | Client only | Nothing built yet. |
| Raspberry Pi | Coordinator (planned) | Not set up. Will own memory + routing + Wake-on-LAN. |

Both machines are on the same `192.168.1.0/24` network. **There is no Tailscale
yet** — everything is LAN-only and breaks the moment the user leaves the house.

### Environment gotchas that cost time

- **No Homebrew on the Mac.** Ollama was installed from the .dmg. Anything
  needing `brew` has to be sourced another way.
- **System Python is 3.9.6.** All code is written to 3.9 syntax — no `X | Y`
  type unions, use `typing.Optional`/`List`/`Dict`.
- **No Anthropic API key anywhere.** Not in the environment, not in any shell
  profile, no `ant` OAuth profile. The `anthropic` SDK (0.122.0) *is*
  installed in the venv, but the hosted provider has never made a live call.
- The venv is at `./.venv` — always invoke as `./.venv/bin/python`.
- An `ANTHROPIC_API_KEY` exported in the user's interactive terminal is **not**
  inherited by agent-run shells. It would need to be in `~/.zshrc` for that.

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

### Rejected, and why

- A peer-to-peer device mesh — needless distributed-systems complexity.
- Hosting the brain on the phone — iOS forbids background processes, and a
  ~3B on-device model can't do reliable multi-step tool calling.
- Same-subnet discovery — fails the moment the user leaves home.

---

## 4. What is built (phase 1: agent core + memory, text only)

47 tests, all passing. Two commits: `ea75e63` (phase 1), `6c4fc52` (fixes).

```
jarvis/
├── config.py        env-var config; see table below
├── memory.py        Memory, Fact. SQLite: facts + messages tables.
│                    covers() guards automatic extraction against duplicates.
│                    prompt_block() renders facts for the system prompt.
├── tools.py         remember / recall / list_facts / forget / search_history.
│                    Neutral schemas; converted per provider.
├── agent.py         Agent.turn() — the loop. Facts in the system prompt,
│                    volatile context (timestamp) in the user turn.
├── extraction.py    extract_facts(), SyncExtractor (tests),
│                    BackgroundExtractor (worker thread, own DB connection).
│                    MAX_INFERRED_CONFIDENCE = 0.7
├── cli.py           REPL + one-shot. /facts /forget /session /help /quit
└── providers/
    ├── base.py      Provider, Reply, ToolCall, ProviderError
    ├── ollama_provider.py     stdlib HTTP only, zero dependencies
    ├── anthropic_provider.py  the escape hatch — NEVER LIVE-TESTED
    └── scripted.py  deterministic stand-in for tests

tests/  test_memory.py  test_agent.py  test_providers.py  test_extraction.py
smoke_test.py           live end-to-end run against a real model
```

### Configuration

| Variable | Default | |
|---|---|---|
| `JARVIS_HOME` | `~/.jarvis` | Database location |
| `JARVIS_PROVIDER` | `ollama` | `ollama` or `anthropic` |
| `JARVIS_MODEL` | `qwen3:14b` | Ollama model. Use `qwen3:8b` on the Mac |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | |
| `JARVIS_ANTHROPIC_MODEL` | `claude-opus-5` | |
| `JARVIS_AUTO_EXTRACT` | `true` | |
| `JARVIS_THINK` | `false` | Reasoning mode. ~25x latency cost |
| `JARVIS_MAX_TOOL_ITERS` | `8` | |

### Commands

Tests (no model needed):

    cd "~/jarvis"
    ./.venv/bin/python -m unittest discover -s tests -t . -v

Live smoke test against the PC:

    OLLAMA_HOST=http://192.168.1.144:11434 JARVIS_MODEL=qwen3:14b \
      ./.venv/bin/python smoke_test.py ollama

REPL against the PC:

    OLLAMA_HOST=http://192.168.1.144:11434 JARVIS_MODEL=qwen3:14b \
      ./.venv/bin/python -m jarvis.cli

### Phase 1 gate — PASSED

"Who is my sister" answers correctly across a process restart, both from the
injected fact block and through a `recall` tool call. Covered by
`tests/test_agent.py::PhaseOneGateTest` (scripted, deterministic) and verified
live against qwen3:14b.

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

---

## 7. Open issues

- **Ollama serialises requests per model.** Background extraction no longer
  blocks the reply, but it still competes for the one model instance, so a
  foreground turn can queue behind it (a 1.8s recall became 6.2s). Batching
  extraction nightly, or running it on a smaller second model, would remove
  this. Not worth solving until it actually bites.
- **The Anthropic provider has never made a live call.** Its wire-format
  conversion is unit-tested (`tests/test_providers.py`) but unproven end to
  end. Needs an API key.
- **No Tailscale.** Everything is LAN-only. The PC address `192.168.1.144` is
  hardcoded into every command above and will have to be replaced.
- **Phase 2's gate is at risk.** It calls for end-of-speech to first-audio
  under 3s, but the model alone is 2.6–3.1s on a tool-calling turn. Add
  endpointing, speech-to-text, and synthesis and it lands around 4–5s. Either
  add a fast path for simple turns, or revise the gate. Decide before building,
  not after.

---

## 8. What's next

Phases from the design memo, with their pass/fail gates:

| Phase | | Gate | Status |
|---|---|---|---|
| 1 | Agent core + memory, text only | "who is my sister" survives a restart | **done** |
| 2 | Voice loop on one machine | End of speech to first audio, under 3s | next |
| 3 | Pi coordinator, Tailscale, Wake-on-LAN | A request from cellular wakes a sleeping PC and returns an answer | |
| 4 | iPhone via Shortcuts | "Jarvis, call my sister" places the call hands-free | |
| 5 | Native iOS client | Survives an hour backgrounded at acceptable battery cost | |
| 6 | Mac worker + desktop control | Killing the PC mid-session fails over to the Mac invisibly | |

**Immediate decision pending:** start phase 2 (Porcupine wake word → Whisper →
agent → Kokoro), or stand up Tailscale first. Tailscale is ~20 minutes and
means the voice work is tested against the addressing that ships, instead of a
LAN IP that gets ripped out later. It is phase 3 work pulled forward, and it is
load-bearing.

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
