"""Jarvis — a self-hosted voice assistant with persistent memory.

Phase 1: agent core and memory, text only.
"""

from .agent import Agent
from .config import Config
from .memory import Fact, Memory

__version__ = "0.1.0"
__all__ = ["Agent", "Config", "Fact", "Memory"]
