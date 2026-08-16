"""Live smoke test against a real model.

Exercises what the unit tests cannot: the provider wire format, a real
tool-calling round trip, and automatic fact extraction. Reports per-turn
latency, which is the number phase 2 has to live within.

    ./.venv/bin/python smoke_test.py [ollama|anthropic]

Writes smoke_result.txt alongside printing to the terminal.
"""

import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from jarvis.agent import Agent
from jarvis.config import Config
from jarvis.extraction import BackgroundExtractor
from jarvis.memory import Memory
from jarvis.providers import ProviderError, build

OUT = Path(__file__).parent / "smoke_result.txt"
lines = []
timings = []


def say(text=""):
    print(text)
    lines.append(str(text))


def section(title):
    say()
    say("=" * 62)
    say(title)
    say("=" * 62)


def turn(agent, text, label):
    """Run one turn, printing it and recording how long it took."""
    say("you>    {}".format(text))
    started = time.monotonic()
    reply = agent.turn(text)
    elapsed = time.monotonic() - started
    timings.append((label, elapsed))
    say("jarvis> {}".format(reply))
    say("        [{:.1f}s, tools: {}]".format(elapsed, agent.last_tool_calls or "none"))
    return reply


def main():
    home = Path(tempfile.mkdtemp(prefix="jarvis-smoke-"))
    db = home / "jarvis.db"

    config = Config()
    config.home = home
    if len(sys.argv) > 1:
        config.provider = sys.argv[1]

    model = config.anthropic_model if config.provider == "anthropic" else config.ollama_model
    say("provider:     {}".format(config.provider))
    say("model:        {}".format(model))
    say("auto_extract: {}".format(config.auto_extract))

    try:
        provider = build(config)
    except ProviderError as exc:
        say("FAILED to build provider: {}".format(exc))
        return 2

    extractor = BackgroundExtractor(provider, db) if config.auto_extract else None

    try:
        # --- warm-up: first call pays model load, don't time it -----------
        section("0. WARM-UP  (model load, not counted)")
        memory = Memory(db)
        agent = Agent(memory, provider, config, extractor=extractor)
        started = time.monotonic()
        agent.turn("Good evening.")
        say("loaded in {:.1f}s".format(time.monotonic() - started))
        memory.close()

        # --- 1. stating a fact should trigger the remember tool -----------
        section("1. STATE A FACT  (expect: remember tool call)")
        memory = Memory(db)
        agent = Agent(memory, provider, config, extractor=extractor)
        turn(agent, "My sister is Aisha, her number is +1 416 555 0142.", "state fact")
        memory.close()

        # --- 2. fresh process, resolve the reference ----------------------
        section("2. RESTART, THEN RESOLVE  (expect: 'Aisha' in the answer)")
        memory = Memory(db)
        agent = Agent(memory, provider, config, extractor=extractor)
        say("--- facts injected into the system prompt ---")
        say(memory.prompt_block())
        say()
        reply = turn(agent, "Who is my sister, and what is her number?", "resolve")
        say()
        say("GATE: {}".format("PASS" if "aisha" in reply.lower() else "FAIL"))
        memory.close()

        # --- 3. automatic extraction --------------------------------------
        section("3. AUTO-EXTRACTION  (expect: at most one new inferred fact)")
        memory = Memory(db)
        agent = Agent(memory, provider, config, extractor=extractor)
        turn(agent, "I'm in my second year of automotive engineering at McMaster.",
             "extract on")
        memory.close()

        # --- 4. same shape, extraction off, for comparison -----------------
        section("4. SAME TURN WITH EXTRACTION OFF  (latency comparison)")
        bare = Config()
        bare.home = home
        bare.provider = config.provider
        bare.auto_extract = False
        memory = Memory(db)
        agent = Agent(memory, provider, bare, extractor=None)
        turn(agent, "I work part time as a chef at Junior's Sports Bar.", "extract off")
        memory.close()

    except Exception:
        say("EXCEPTION:")
        say(traceback.format_exc())
        return 1

    # --- final state ------------------------------------------------------
    if extractor is not None:
        started = time.monotonic()
        extractor.drain()
        say("\n[background extraction caught up in {:.1f}s after the last reply]"
            .format(time.monotonic() - started))
        extractor.close()

    section("FINAL FACT TABLE")
    memory = Memory(db)
    try:
        facts = memory.facts()
        if not facts:
            say("(empty)")
        for fact in facts:
            say("[{}] {:<12} {:<45} {:<9} conf={:.2f}".format(
                fact.id, fact.key, fact.value[:45], fact.source, fact.confidence))
        say()
        say("{} facts from 4 statements".format(len(facts)))
    finally:
        memory.close()

    section("LATENCY")
    for label, elapsed in timings:
        say("{:<14} {:>6.1f}s".format(label, elapsed))

    shutil.rmtree(home, ignore_errors=True)
    return 0


if __name__ == "__main__":
    code = main()
    OUT.write_text("\n".join(lines) + "\n")
    print("\nwritten to {}".format(OUT))
    sys.exit(code)
