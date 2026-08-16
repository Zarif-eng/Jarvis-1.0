"""The provider interface.

The agent loop talks only to this. Swapping a local Ollama model for a hosted
one — or routing a request to a different worker on the mesh — is a matter of
constructing a different Provider, not of touching the loop.

Internal message shape (converted per provider):

    {"role": "user",      "content": "..."}
    {"role": "assistant", "content": "...", "tool_calls": [ToolCall, ...]}
    {"role": "tool",      "tool_call_id": "...", "name": "...", "content": "...",
     "is_error": False}
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Reply:
    text: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)

    @property
    def wants_tools(self):
        return bool(self.tool_calls)


class ProviderError(RuntimeError):
    """Raised when a backend is unreachable or rejects the request."""


class Provider:
    name = "base"

    def chat(self, system, messages, tools):
        raise NotImplementedError
