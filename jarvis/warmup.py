"""Pre-warm a worker so the first real turn is not the slow one.

`JARVIS_KEEP_ALIVE` keeps the weights in VRAM, and that is not the same thing
as keeping the model warm. After a restart the weights can be resident and the
first tool-calling turn still measured 4.01-4.25s against a ~1.0s steady state,
because that request was the first to prefill the real system prompt and the
tool schemas. Those two are the large fixed prefix of every request, and
whichever request arrives first pays for all of them.

So the warm-up has to be *representative*. It sends the same system prompt and
the same tool schemas the real turns send, or it warms a prefix nothing else
uses and buys almost nothing. A bare "hi" with no tools attached is the version
that does not work, and it was tried: the 14B still spent 4.01s on the next
turn afterwards.

    python -m jarvis.warmup            # measure it by hand

Three things it deliberately does not do:

  * **It does not go through `Agent.turn()`.** A turn writes the exchange to
    the message log, appends to the conversation, and hands the pair to the
    extractor. A startup ritual has no business in the user's history, and an
    extraction over a synthetic exchange would invent facts about him.
  * **It never dispatches a tool.** The reply is discarded without being
    inspected, so the model is free to ask for `remember` and nothing acts on
    it. That is a property of the code, not of the probe text — relying on the
    prompt to avoid a tool call would be the same mistake as bugs 16 and 22.
  * **It does not care whether it succeeds.** The commonest reason to fail is
    the worker being asleep, which in phase 3 is its normal state rather than
    an error. Nothing propagates and the daemon serves either way.

Startup only, not on a timer. Re-warming just inside the 30m keep-alive window
would hold the model resident forever, which is exactly what
`JARVIS_KEEP_ALIVE=-1` already offers and was deliberately not chosen: it parks
~9.6GB on the PC's 16GB card indefinitely, on a machine that also plays games.
"""

import threading
import time

from . import tools as toolkit
from .agent import Agent
from .memory import Memory

# Short, and cheap to answer. What it asks barely matters — prefill happens
# before the model decides what to say, so the prefix is warmed either way —
# but a long probe would make the model generate a long reply and the warm-up
# would take longer than the turn it is trying to save.
PROBE = "Say ready."


def warm(provider, system, tools, probe=PROBE):
    """Send one representative request and throw the answer away.

    Returns seconds spent, or None if the worker could not be reached.
    """
    started = time.monotonic()
    try:
        # The Reply is not bound to a name on purpose: there is nothing to
        # inspect here, and anything that looked at .tool_calls would be one
        # edit away from dispatching them.
        provider.chat(
            system=system,
            messages=[{"role": "user", "content": probe}],
            tools=tools,
        )
    except Exception:
        return None
    return time.monotonic() - started


def warm_config(db_path, provider, config, probe=PROBE):
    """Build the real prompt and tool block, then warm with them.

    Opens its own `Memory`, because this is called on the warm-up thread and
    SQLite connections here are thread-affine (`threadsafety == 1`) — the same
    rule `BackgroundExtractor` and `VoiceDaemon` already follow. The Agent it
    builds is inert: it exists to be asked for its system prompt, so that the
    prompt warmed is the one the daemon will send rather than a copy of it.
    """
    memory = Memory(db_path)
    try:
        agent = Agent(memory=memory, provider=provider, config=config)
        system = agent.system_prompt()
    finally:
        memory.close()
    return warm(provider, system, toolkit.schemas_for(provider, config))


class Warmer:
    """Runs the warm-up on its own thread so the daemon serves immediately.

    Binding is not delayed by this. A client that connects mid-warm-up is
    accepted normally; its first turn queues behind the warm-up because Ollama
    serialises per model, and unlike the extraction in bug 11 that wait is not
    wasted — the turn was going to pay the prefill itself. The honest caveat is
    the narrow window: a turn arriving a moment after startup waits for the
    whole warm-up and then runs warm, which is slightly worse than having run
    cold alone. Over any realistic gap between starting the daemon and speaking
    to it, it is a clear win.
    """

    def __init__(self, db_path, provider, config, on_log=None, probe=PROBE):
        self.db_path = db_path
        self.provider = provider
        self.config = config
        self.on_log = on_log
        self.probe = probe
        self.elapsed = None
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def _log(self, message):
        if self.on_log is not None:
            try:
                self.on_log(message)
            except Exception:
                pass

    def _run(self):
        try:
            self.elapsed = warm_config(
                self.db_path, self.provider, self.config, probe=self.probe
            )
        except Exception:
            # A failed warm-up is a slow first turn, never a dead daemon.
            self.elapsed = None
        finally:
            self._done.set()
        if self.elapsed is None:
            self._log("warm-up: worker unreachable — first turn will be cold")
        else:
            self._log("warm-up: {:.2f}s".format(self.elapsed))

    def wait(self, timeout=None):
        """Block until the warm-up finishes. For tests and the CLI."""
        return self._done.wait(timeout)


def main(argv=None):
    import argparse
    import sys

    from .config import Config
    from .providers import ProviderError, build

    parser = argparse.ArgumentParser(
        prog="jarvis.warmup",
        description="Send one representative request to warm a worker.",
    )
    parser.add_argument("--model", help="override JARVIS_MODEL")
    parser.add_argument("--repeat", type=int, default=1,
                        help="warm this many times; the second figure is the "
                             "warm baseline the first is being measured against")
    args = parser.parse_args(argv)

    config = Config()
    if args.model:
        config.ollama_model = args.model
    config.ensure_home()

    try:
        provider = build(config)
    except ProviderError as exc:
        print("error: {}".format(exc), file=sys.stderr)
        return 2

    print("Warming {} at {}".format(config.ollama_model, config.ollama_host))
    for i in range(max(1, args.repeat)):
        elapsed = warm_config(config.db_path, provider, config)
        if elapsed is None:
            print("  {}: unreachable".format(i + 1))
            return 1
        print("  {}: {:.2f}s".format(i + 1, elapsed))
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main())
