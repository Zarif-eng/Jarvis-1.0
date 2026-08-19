"""Runtime configuration, resolved from environment variables."""

import os
from dataclasses import dataclass
from pathlib import Path


def _env_bool(name, default):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    # Where memory lives. On the Pi this is the single durable copy for the mesh.
    home: Path = Path(os.environ.get("JARVIS_HOME", str(Path.home() / ".jarvis")))

    # "ollama" (local, the default), "anthropic" (escape hatch), "scripted" (tests).
    provider: str = os.environ.get("JARVIS_PROVIDER", "ollama")

    ollama_host: str = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
    ollama_model: str = os.environ.get("JARVIS_MODEL", "qwen3:14b")

    # How long a worker holds the model in VRAM after a request. Ollama's own
    # default is 5m, which a conversation with gaps in it will fall through —
    # and reloading the 14B costs ~10s, well outside the voice latency gate.
    #
    # Set per request rather than on the server, so it travels with the code
    # and applies to every worker without Windows-side configuration.
    #
    # "-1" never unloads, which is what an always-available assistant wants,
    # but it parks ~9.6GB on the PC's 16GB card indefinitely — inconvenient on
    # a machine that also plays games. 30m keeps a conversation warm and gives
    # the GPU back afterwards.
    ollama_keep_alive: str = os.environ.get("JARVIS_KEEP_ALIVE", "30m")

    # Reasoning models (qwen3, deepseek-r1) think before every reply. Measured
    # at roughly 2x turn latency on qwen3:8b for no gain on assistant-shaped
    # work, so it is off by default.
    ollama_think: bool = _env_bool("JARVIS_THINK", False)

    anthropic_model: str = os.environ.get("JARVIS_ANTHROPIC_MODEL", "claude-opus-5")

    # Write facts the model infers from conversation, not just explicit
    # "Jarvis, remember..." commands. Inferred facts are tagged so a bad
    # inference can be found and deleted rather than silently persisting.
    auto_extract: bool = _env_bool("JARVIS_AUTO_EXTRACT", True)

    # How long the conversation must be quiet before a queued extraction is
    # allowed to run. Ollama serialises per model, so extraction competes with
    # the next reply rather than overlapping it; waiting for a gap keeps that
    # cost off turns the user is waiting on. 0 disables the holdback.
    extract_idle_seconds: float = float(os.environ.get("JARVIS_EXTRACT_IDLE", "2.0"))

    # Wikipedia needs no key and is always available. Web search is the
    # fallback for what Wikipedia does not cover; without a key the tool is
    # withheld rather than offered and left to fail.
    search_provider: str = os.environ.get("JARVIS_SEARCH_PROVIDER", "tavily")
    search_key: str = os.environ.get("JARVIS_SEARCH_KEY", "")

    # The butler voice, synthesised centrally and sent to whichever client is
    # listening — see tts/service.py. Empty disables it and each client uses
    # its own synthesiser instead, which is what happened before this existed.
    tts_url: str = os.environ.get("JARVIS_TTS_URL", "http://127.0.0.1:8770")

    # Shared secret a voice client must present. Empty means no check, which
    # is correct on loopback — reaching the socket already means having the
    # machine. It stops being correct in phase 3, when the brain binds off
    # loopback so the phone can reach it and anything on the tailnet can then
    # read every fact and write new ones. Tailscale ACLs are the primary
    # control; this is defence in depth for when an ACL is wrong.
    voice_token: str = os.environ.get("JARVIS_VOICE_TOKEN", "")

    # Ceiling on tool round-trips in a single turn, so a confused model
    # can't loop forever.
    max_tool_iterations: int = int(os.environ.get("JARVIS_MAX_TOOL_ITERS", "8"))

    # Send one representative request at startup so the first real turn is not
    # the one that pays to prefill the system prompt and tool schemas. Distinct
    # from keep_alive, which holds the weights and does nothing for the prompt:
    # a restart with resident weights still measured 4.01-4.25s on its first
    # tool-calling turn. See warmup.py. Off is for tests and for measuring the
    # cold number on purpose.
    warmup: bool = _env_bool("JARVIS_WARMUP", True)

    @property
    def db_path(self):
        return self.home / "jarvis.db"

    def ensure_home(self):
        self.home.mkdir(parents=True, exist_ok=True)
        return self.home
