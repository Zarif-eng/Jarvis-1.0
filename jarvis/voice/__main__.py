"""Run the brain as a voice daemon:  python -m jarvis.voice

Pair it with the macOS app under macos/, which owns the microphone and the
speaker. Start this first; the app connects to it.
"""

import argparse
import ipaddress
import sys

from ..agent import Agent
from ..config import Config
from ..extraction import BackgroundExtractor
from ..memory import Memory
from ..providers import ProviderError, build
from ..warmup import Warmer
from . import protocol
from .daemon import VoiceDaemon
from .speech import VoiceService


def _is_loopback(host):
    """True for addresses only this machine can reach."""
    if host in ("localhost", "::1"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        # A hostname we cannot classify. Assume it is reachable and warn.
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="jarvis.voice", description="Jarvis brain, listening for a voice client."
    )
    parser.add_argument("--host", default=protocol.DEFAULT_HOST,
                        help="bind address. Loopback by default; anything else "
                             "exposes an unauthenticated brain — see the warning "
                             "printed on startup")
    parser.add_argument("--port", type=int, default=protocol.DEFAULT_PORT)
    parser.add_argument("--provider", help="ollama (default) or anthropic")
    parser.add_argument("--model", help="model name for the chosen provider")
    parser.add_argument("--no-extract", action="store_true",
                        help="disable automatic fact extraction")
    parser.add_argument("--quiet", action="store_true", help="do not log turns")
    parser.add_argument("--no-voice", action="store_true",
                        help="skip the butler voice; clients synthesise the text")
    parser.add_argument("--no-warmup", action="store_true",
                        help="skip the startup warm-up; the first turn pays the "
                             "prompt and tool-schema prefill itself")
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
    if args.no_warmup:
        config.warmup = False
    config.ensure_home()

    try:
        provider = build(config)
    except ProviderError as exc:
        print("error: {}".format(exc), file=sys.stderr)
        return 2

    model = config.anthropic_model if config.provider == "anthropic" else config.ollama_model

    # Opened on the serving thread, not here — see VoiceDaemon. `owned` gives
    # the shutdown path a handle on whatever the factory created.
    owned = {}

    def build_agent():
        memory = Memory(config.db_path)
        extractor = (
            BackgroundExtractor(provider, config.db_path,
                                idle_seconds=config.extract_idle_seconds)
            if config.auto_extract else None
        )
        owned["memory"] = memory
        owned["extractor"] = extractor
        return Agent(memory=memory, provider=provider, config=config, extractor=extractor)

    def log(message):
        if not args.quiet:
            print("  {}".format(message), flush=True)

    voice = None
    if config.tts_url and not args.no_voice:
        voice = VoiceService(config.tts_url, on_log=log)
        if voice.available():
            print("Voice: {} (butler)".format(config.tts_url))
        else:
            print("Voice: {} unreachable — clients will use their own voice.".format(
                config.tts_url))
            print("       Start it with:  ./tts/.venv/bin/python tts/service.py")
            # Kept rather than dropped: the service may come up later, and the
            # first synthesis attempt will find it.
            voice.reset()

    daemon = VoiceDaemon(build_agent, host=args.host, port=args.port, model=model,
                         on_log=log, voice=voice, token=config.voice_token)

    print("Jarvis voice daemon — {}:{}".format(config.provider, model))
    print("Memory: {}".format(config.db_path))

    # The protocol has no authentication. On loopback that is fine: reaching it
    # already means having the machine. Bound anywhere else — a tailnet, and
    # certainly a LAN — anything that can open the socket can read every fact
    # Jarvis holds and write new ones it will treat as true. Tailscale ACLs are
    # the control; say so rather than letting it happen quietly.
    if not _is_loopback(args.host):
        print()
        if config.voice_token:
            print("  Bound to {} — clients must present JARVIS_VOICE_TOKEN.".format(
                args.host))
            print("  That is defence in depth, not the control: restrict reach")
            print("  with Tailscale ACLs too (see ops/tailscale-acl.hujson).")
        else:
            print("  WARNING: bound to {} — this socket has no authentication.".format(
                args.host))
            print("  Anything that can reach it can read and rewrite memory.")
            print("  Set JARVIS_VOICE_TOKEN, and restrict it with Tailscale ACLs.")
        print()
    try:
        daemon.bind()
    except OSError as exc:
        print("error: cannot bind {}:{} ({})".format(args.host, args.port, exc),
              file=sys.stderr)
        return 2

    # After bind, so a daemon that cannot listen does not go and wake a worker
    # for nothing — and on its own thread, so the socket is accepting while the
    # model prefills. Failure here is logged and ignored: an unreachable worker
    # at startup is the normal state of a sleeping PC, not a reason not to run.
    if config.warmup:
        Warmer(config.db_path, provider, config, on_log=log).start()

    try:
        daemon.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        daemon.close()
        extractor = owned.get("extractor")
        if extractor is not None:
            extractor.drain()
            extractor.close()
        if owned.get("memory") is not None:
            owned["memory"].close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
