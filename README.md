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

qwen3:8b on a MacBook Pro M3 (16 GB), Ollama, warm model. Replaces the
estimates in the design memo.

| | thinking on | thinking off |
|---|---|---|
| Answer from stored facts, no tool call | 47.0s | **1.8s** |
| Turn that writes a fact (two round trips) | 40.0s | 6–10s |
| Model load, first call | 23.4s | 0.8s |

Reasoning models think before every reply, including "who is my sister."
`JARVIS_THINK` is therefore **off by default** — it was costing 25x for no
gain on assistant-shaped work. With it off, a straight recall lands inside the
2.35s budget the design targets.

Automatic extraction roughly doubles turn latency (22.4s → 48.3s measured with
thinking on), because it is a second model call in the reply path. It is still
on by default; moving it out of the critical path is an open design question.

**Known limitation at 8B.** qwen3:8b confuses perspective — asked "who is my
sister" it answers "My sister is Aisha." An explicit instruction in the system
prompt does not reliably fix it. Re-test on the 14B before treating this as
solved.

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
