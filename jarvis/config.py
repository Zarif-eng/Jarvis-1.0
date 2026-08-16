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

    # Reasoning models (qwen3, deepseek-r1) think before every reply. Measured
    # at roughly 2x turn latency on qwen3:8b for no gain on assistant-shaped
    # work, so it is off by default.
    ollama_think: bool = _env_bool("JARVIS_THINK", False)

    anthropic_model: str = os.environ.get("JARVIS_ANTHROPIC_MODEL", "claude-opus-5")

    # Write facts the model infers from conversation, not just explicit
    # "Jarvis, remember..." commands. Inferred facts are tagged so a bad
    # inference can be found and deleted rather than silently persisting.
    auto_extract: bool = _env_bool("JARVIS_AUTO_EXTRACT", True)

    # Ceiling on tool round-trips in a single turn, so a confused model
    # can't loop forever.
    max_tool_iterations: int = int(os.environ.get("JARVIS_MAX_TOOL_ITERS", "8"))

    @property
    def db_path(self):
        return self.home / "jarvis.db"

    def ensure_home(self):
        self.home.mkdir(parents=True, exist_ok=True)
        return self.home
