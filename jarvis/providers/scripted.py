"""A deterministic provider for tests.

Lets the agent loop, tool dispatch, and memory be exercised end to end
without a model — which is what makes the phase 1 gate reproducible in CI
rather than a thing you eyeball once.
"""

from typing import Callable, List, Union

from .base import Provider, ProviderError, Reply


class ScriptedProvider(Provider):
    name = "scripted"

    def __init__(self, script):
        """`script` is either a list of Replies, returned in order, or a
        callable (system, messages, tools) -> Reply."""
        self.script = script
        self.calls = []
        self._index = 0

    def chat(self, system, messages, tools):
        self.calls.append({"system": system, "messages": list(messages), "tools": tools})

        if callable(self.script):
            return self.script(system, messages, tools)

        if self._index >= len(self.script):
            raise ProviderError(
                "ScriptedProvider ran out of replies after {} calls".format(self._index)
            )
        reply = self.script[self._index]
        self._index += 1
        return reply
