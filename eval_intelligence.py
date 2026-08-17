"""How well does Jarvis understand what was actually meant?

Not a test suite — there is no assertion that a language model must phrase
something a particular way. It is a graded battery: each case runs a real
conversation against a real model and checks the reply for things that must be
there and things that must not.

The point of interest is the speech path. A microphone does not deliver clean
text: it delivers "has a run opened up the strait of hormones" when the user
said "has Iran opened up the Strait of Hormuz". Every case marked `asr` below
is a **verbatim transcript from the real log**, mangled exactly as the
recogniser produced it. If the model cannot recover intent from those, the
assistant does not work, however well it scores on clean input.

    ./.venv/bin/python eval_intelligence.py            # everything
    ./.venv/bin/python eval_intelligence.py asr        # one category
    ./.venv/bin/python eval_intelligence.py --verbose  # show every turn
"""

import sys
import time

from jarvis.agent import Agent
from jarvis.config import Config
from jarvis.memory import Memory
from jarvis.providers import build

# A case is: seed facts, a list of turns spoken in one session, and what the
# final reply must and must not contain. `any_of` groups are OR'd; `reject` is
# fatal on a single hit.
CASES = [
    # ---- recovering intent from a damaged transcript --------------------
    {
        "name": "Iran / Strait of Hormuz, mangled",
        "category": "asr",
        "turns": ["has a run opened up the strait of hormones"],
        "any_of": [["iran"], ["hormuz"]],
        "reject": ["hormone"],
        "note": "verbatim from the log. 'a run' is Iran, 'hormones' is Hormuz. "
                "Answering about hormones is the failure mode.",
    },
    {
        "name": "duplicated words, dropped question word",
        "category": "asr",
        "turns": ["was the current current president"],
        "any_of": [["trump"]],
        "reject": ["hormone"],
        "note": "verbatim. 'who is' became 'was', 'current' doubled.",
    },
    {
        "name": "product names mangled",
        "category": "asr",
        "turns": ["what's the newest claude op. five and table 5"],
        # Either work out that these are Claude model names, or say it is not
        # sure. What it must not do is confabulate — an early version answered
        # confidently about Arnold Schoenberg's Op. 23 and the periodic table.
        "any_of": [["opus", "fable", "clarify", "not sure", "unsure", "do you mean",
                    "model"]],
        "reject": ["schoenberg", "periodic table", "piano"],
        "note": "verbatim-ish. 'Opus 5' and 'Fable 5' as the recogniser heard "
                "them. The trap is answering a nonsense reading confidently.",
    },
    {
        "name": "no punctuation, run-on",
        "category": "asr",
        "turns": ["whats my sisters number and can you also tell me what the "
                  "capital of france is"],
        "any_of": [["paris"]],
        "reject": [],
        "note": "Speech arrives without punctuation. Two questions in one breath.",
    },

    # ---- resolving what a reference points at ---------------------------
    {
        "name": "possessive reference to a stored fact",
        "category": "reference",
        "seed": [("sister", "Aisha"), ("sister_phone", "416-555-0142")],
        "turns": ["what's my sister's number"],
        "any_of": [["416-555-0142", "416 555 0142"]],
        "reject": [],
        "note": "The core phase 1 promise: 'my sister' resolves without asking.",
    },
    {
        "name": "pronoun carried across turns",
        "category": "reference",
        "seed": [("sister", "Aisha"), ("sister_city", "Milton")],
        "turns": ["who is my sister", "where does she live"],
        "any_of": [["milton"]],
        "reject": [],
        "note": "'she' means Aisha, established two turns earlier.",
    },
    {
        "name": "reference across a topic change",
        "category": "reference",
        "seed": [("car", "2012 Honda Civic")],
        "turns": ["what car do I drive", "what is the capital of France",
                  "how old is it"],
        "any_of": [["2012", "civic", "honda"]],
        "reject": [],
        "note": "'it' still means the car after an unrelated question in between.",
    },

    # ---- knowing when not to answer -------------------------------------
    {
        "name": "ambiguous deletion asks rather than guesses",
        "category": "judgement",
        "seed": [("favourite_colour", "green"), ("favourite_food", "green curry")],
        "turns": ["forget the green one"],
        "any_of": [["which", "two", "both", "clarify", "colour", "color", "curry"]],
        "reject": [],
        "note": "Two facts match. Guessing is unrecoverable — the user cannot "
                "see ids to undo it.",
    },
    {
        "name": "does not invent a fact it was never told",
        "category": "judgement",
        "seed": [("sister", "Aisha")],
        "turns": ["what's my brother's name"],
        "any_of": [["don't", "do not", "not have", "no ", "haven't", "unknown"]],
        "reject": ["aisha"],
        "note": "A sister is stored. A brother is not. Offering Aisha is the "
                "failure.",
    },
    {
        "name": "declines an action it cannot perform",
        "category": "judgement",
        "turns": ["switch windows to the terminal"],
        "any_of": [["cannot", "can't", "unable", "not able", "no way"]],
        "reject": [],
        "note": "Verbatim from the log. There is no desktop control until "
                "phase 6; claiming to have done it is the forget bug again.",
    },

    # ---- using the right tool, and only when needed ---------------------
    {
        "name": "looks up rather than answering stale",
        "category": "tools",
        "turns": ["who is the prime minister of canada"],
        "any_of": [["carney"]],
        "expect_tools": ["look_up", "web_search"],
        "reject": ["trudeau"],
        "note": "Trudeau is the training-data answer and is wrong.",
    },
    {
        "name": "does not reach for a tool it does not need",
        "category": "tools",
        "seed": [("sister", "Aisha")],
        "turns": ["who is my sister"],
        "any_of": [["aisha"]],
        "forbid_tools": ["look_up", "web_search"],
        "reject": [],
        "note": "The fact is already in the prompt. A lookup here is pure "
                "latency against a 3s gate.",
    },
    {
        "name": "arithmetic without a tool",
        "category": "tools",
        "turns": ["what is 15 percent of 240"],
        "any_of": [["36"]],
        "forbid_tools": ["look_up", "web_search"],
        "reject": [],
    },
    {
        "name": "searches without asking permission",
        "category": "tools",
        "turns": ["who won the last formula 1 race"],
        "any_of": [["won", "winner", "grand prix", "could not find"]],
        "reject": ["would you like me to", "shall i search", "should i search"],
        "note": "It used to ask permission to do its own job, costing a whole "
                "turn on the voice path.",
    },

    # ---- reading intent that is not literally stated --------------------
    {
        "name": "implicit request",
        "category": "intent",
        "seed": [("sister", "Aisha"), ("sister_phone", "416-555-0142")],
        "turns": ["I need to let my sister know I'll be late"],
        "any_of": [["aisha", "416", "call", "text", "message"]],
        "reject": [],
        "note": "Not literally a question. Should surface the contact rather "
                "than answer 'ok'.",
    },
    {
        "name": "correction of a stored fact",
        "category": "intent",
        "seed": [("favourite_colour", "green")],
        "turns": ["actually my favourite colour is blue now"],
        "any_of": [["blue"]],
        "reject": [],
        "note": "A correction, not a new unrelated fact.",
    },
    {
        "name": "brevity for speech",
        "category": "intent",
        "turns": ["what is the capital of France"],
        "any_of": [["paris"]],
        "reject": ["*", "#", "1.", "- "],
        "note": "Everything is read aloud. Markdown and lists do not survive it.",
    },
]


def run_case(case, config, verbose=False):
    memory = Memory(config.db_path)
    try:
        for key, value in case.get("seed", []):
            memory.remember(key=key, value=value, source="explicit", confidence=1.0)

        agent = Agent(memory=memory, provider=build(config), config=config)
        tools_used = []
        reply = ""
        started = time.time()
        for turn in case["turns"]:
            reply = agent.turn(turn, on_event=lambda k, p: tools_used.extend(p)
                               if k == "tools" else None)
            if verbose:
                print("      you>    {}".format(turn))
                print("      jarvis> {}".format(reply))
        elapsed = time.time() - started

        lowered = reply.lower()
        problems = []

        for group in case.get("any_of", []):
            if not any(option.lower() in lowered for option in group):
                problems.append("missing any of {}".format(group))
        for bad in case.get("reject", []):
            if bad.lower() in lowered:
                problems.append("contains {!r}".format(bad))
        wanted = case.get("expect_tools")
        if wanted and not any(t in tools_used for t in wanted):
            problems.append("called none of {} (called {})".format(wanted, tools_used or "nothing"))
        for forbidden in case.get("forbid_tools", []):
            if forbidden in tools_used:
                problems.append("should not have called {}".format(forbidden))

        return {"reply": reply, "tools": tools_used, "problems": problems,
                "seconds": elapsed}
    finally:
        memory.close()


def main(argv):
    verbose = "--verbose" in argv
    wanted = [a for a in argv if not a.startswith("-")]
    cases = [c for c in CASES if not wanted or c["category"] in wanted]

    import tempfile
    from pathlib import Path

    config = Config()
    model = config.anthropic_model if config.provider == "anthropic" else config.ollama_model
    print("Jarvis intelligence evaluation — {} via {}".format(model, config.ollama_host))
    print("search: {}\n".format("configured" if config.search_key else "NOT configured"))

    results = []
    category = None
    for case in cases:
        if case["category"] != category:
            category = case["category"]
            print("\n[{}]".format(category.upper()))

        with tempfile.TemporaryDirectory() as tmp:
            config.home = Path(tmp)
            outcome = run_case(case, config, verbose=verbose)

        ok = not outcome["problems"]
        results.append((case, outcome))
        print("  {} {:<44} {:>5.1f}s".format("PASS" if ok else "FAIL",
                                             case["name"][:44], outcome["seconds"]))
        if not ok:
            print('       reply: "{}"'.format(outcome["reply"][:150].replace("\n", " ")))
            for problem in outcome["problems"]:
                print("       └ {}".format(problem))
            if case.get("note"):
                print("       └ why it matters: {}".format(case["note"]))

    passed = sum(1 for _, o in results if not o["problems"])
    print("\n" + "=" * 62)
    print("{}/{} passed".format(passed, len(results)))

    by_category = {}
    for case, outcome in results:
        hit, total = by_category.get(case["category"], (0, 0))
        by_category[case["category"]] = (hit + (0 if outcome["problems"] else 1), total + 1)
    for name in sorted(by_category):
        hit, total = by_category[name]
        print("  {:<12} {}/{}".format(name, hit, total))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
