"""Terminal REPL — the phase 1 interface.

No voice, no network, no device control. Just the brain and its memory, so
the parts that everything else depends on can be proven before anything is
built on top of them.
"""

import argparse
import sys

from .agent import Agent
from .config import Config
from .extraction import BackgroundExtractor
from .memory import Memory
from .providers import ProviderError, build

BANNER = """Jarvis 0.1.0 — text only, {provider}:{model}
Memory: {db}
Commands: /facts  /forget <id>  /session  /help  /quit
"""

HELP = """/facts          list everything Jarvis has stored
/forget <id>    delete a stored fact by id
/session        show the current session id
/help           this
/quit           exit
"""


SUBCOMMANDS = {
    "pip": ("install", "uninstall", "list", "freeze", "show"),
    "pip3": ("install", "uninstall", "list", "freeze", "show"),
    "brew": ("install", "uninstall", "update", "upgrade", "tap", "services"),
    "npm": ("install", "run", "start", "test", "ci"),
    "ollama": ("run", "pull", "serve", "rm", "ps"),
    "git": ("clone", "commit", "push", "pull", "status", "checkout", "add",
            "rebase", "merge", "diff", "init", "branch"),
}


def _looks_like_shell(line):
    """Catch a shell command pasted into the REPL by mistake.

    Easy to do — the prompt looks like a terminal — and without this the line
    goes to the model as a chat message, costing a call and answering nothing.

    A bare command word is not enough to judge on: "python is a good language"
    is speech, not a command. Every rule here needs a structural signal too —
    a path, a flag, an assignment.
    """
    if line.startswith(("./", "/Users/", "~/")) or "&&" in line:
        return True

    parts = line.split(maxsplit=1)
    if not parts:
        return False
    head = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""

    if head == "sudo":
        return True
    # A tool name alone means nothing — "brew some coffee", "git is confusing".
    # It only reads as a command when a real subcommand follows.
    subcommand = rest.split(maxsplit=1)[0].lower() if rest else ""
    if subcommand and subcommand in SUBCOMMANDS.get(head, ()):
        return True
    if head == "cd" and ("/" in rest or rest.startswith("~")):
        return True
    if head == "export" and "=" in rest:
        return True
    if head in ("python", "python3") and (rest.startswith("-m ") or ".py" in rest):
        return True
    return False


def _print_facts(memory):
    facts = memory.facts()
    if not facts:
        print("  (nothing stored yet)")
        return
    for fact in facts:
        print("  [{}] {}".format(fact.id, fact.render()))


def _handle_command(line, memory, agent):
    """Returns True if the REPL should keep running, False to exit."""
    parts = line.split()
    command = parts[0].lower()

    if command in ("/quit", "/exit"):
        return False
    if command == "/help":
        print(HELP)
    elif command == "/facts":
        _print_facts(memory)
    elif command == "/session":
        print("  {}".format(agent.session_id))
    elif command == "/forget":
        if len(parts) < 2 or not parts[1].isdigit():
            print("  usage: /forget <id>")
        elif memory.forget(int(parts[1])):
            print("  removed fact {}".format(parts[1]))
        else:
            print("  no active fact with id {}".format(parts[1]))
    else:
        print("  unknown command — try /help")
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(prog="jarvis", description="Jarvis, text only.")
    parser.add_argument("--provider", help="ollama (default) or anthropic")
    parser.add_argument("--model", help="model name for the chosen provider")
    parser.add_argument("--no-extract", action="store_true",
                        help="disable automatic fact extraction")
    parser.add_argument("message", nargs="*",
                        help="send a single message and exit instead of opening a REPL")
    args = parser.parse_args(argv)

    config = Config()
    if args.provider:
        config.provider = args.provider
    if args.model:
        if config.provider == "anthropic":
            config.anthropic_model = args.model
        else:
            config.ollama_model = args.model
    if args.no_extract:
        config.auto_extract = False
    config.ensure_home()

    try:
        provider = build(config)
    except ProviderError as exc:
        print("error: {}".format(exc), file=sys.stderr)
        return 2

    memory = Memory(config.db_path)
    extractor = (
        BackgroundExtractor(provider, config.db_path,
                            idle_seconds=config.extract_idle_seconds)
        if config.auto_extract else None
    )
    agent = Agent(memory=memory, provider=provider, config=config, extractor=extractor)

    model = config.anthropic_model if config.provider == "anthropic" else config.ollama_model

    def shutdown():
        if extractor is not None:
            # Let queued extraction finish rather than dropping it on exit.
            extractor.drain()
            extractor.close()
        memory.close()

    if args.message:
        try:
            print(agent.turn(" ".join(args.message)))
        except ProviderError as exc:
            print("error: {}".format(exc), file=sys.stderr)
            return 1
        finally:
            shutdown()
        return 0

    print(BANNER.format(provider=config.provider, model=model, db=config.db_path))

    try:
        while True:
            try:
                line = input("you> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break

            if not line:
                continue
            if line.startswith("/"):
                if not _handle_command(line, memory, agent):
                    break
                continue
            if _looks_like_shell(line):
                print("  that looks like a shell command — you're inside Jarvis.")
                print("  /quit to get back to your terminal.\n")
                continue

            try:
                print("jarvis> {}\n".format(agent.turn(line)))
            except ProviderError as exc:
                print("error: {}\n".format(exc), file=sys.stderr)
            except Exception as exc:  # never let one bad turn end the session
                print("error: {}: {}\n".format(type(exc).__name__, exc), file=sys.stderr)
    finally:
        shutdown()

    return 0


if __name__ == "__main__":
    sys.exit(main())
