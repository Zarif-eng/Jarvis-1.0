# Jarvis

A self-hosted voice assistant with persistent memory, designed to run across a
phone, a laptop, a desktop, and a Raspberry Pi without any of it leaving the
network. Full design: see the engineering memo.

**Phase 1 — agent core and memory, text only.** No voice, no networking, no
device control. Those come later and depend on this working first.

## Status

| Phase | | |
|---|---|---|
| 1 | Agent core + memory, text only | **done** |
| 2 | Voice loop on one machine | not started |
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
3.3s). One caveat: Ollama serialises requests per model, so a background
extraction can still make a foreground turn queue behind it. Batching
extraction instead of running it per-turn would remove that entirely.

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
| `JARVIS_THINK` | `false` | Let a reasoning model think before replying. Costs ~25x latency |
| `JARVIS_ANTHROPIC_MODEL` | `claude-opus-5` | |
| `JARVIS_AUTO_EXTRACT` | `true` | Infer facts from conversation, not just explicit ones |
| `JARVIS_MAX_TOOL_ITERS` | `8` | Tool round-trips per turn before giving up |

## How it fits together

```
cli.py          REPL
  └── agent.py      the loop: prompt → model → tools → repeat
        ├── memory.py    SQLite: facts (injected) + conversation (searched)
        ├── tools.py     remember / recall / list_facts / forget / search_history
        └── providers/   ollama · anthropic · scripted (tests)
```

Two design decisions worth knowing before changing anything:

**Facts are injected, history is searched.** Facts are small and always
relevant, so all of them go into the system prompt every turn. Conversation
history is large and mostly irrelevant, so it stays in the database behind the
`search_history` tool.

**Every fact carries provenance.** `source` is `explicit` (the user said so) or
`inferred` (the model worked it out), plus a confidence and timestamps. The
automatic path will confidently store things that are wrong; marking them means
a bad inference can be found and deleted instead of quietly shaping every future
answer. An explicit fact is never downgraded by a later inference.

The database is plain SQLite with no ORM — `sqlite3 ~/.jarvis/jarvis.db` and
inspect or correct it by hand.
