"""Local inference via Ollama.

Deliberately dependency-free: the local path is the default path, and it
should not need anything pip can fail to install on a Pi or a fresh Windows
box. Ollama speaks an OpenAI-shaped tool-calling API over plain HTTP.
"""

import json
import urllib.error
import urllib.request
from typing import Any, Dict, List

from .base import Provider, ProviderError, Reply, ToolCall


def _parse_keep_alive(value):
    """Ollama takes either a duration string ("30m") or a number of seconds,
    where -1 means never unload. It rejects "-1" as a string, so anything
    numeric is sent as a number and everything else is passed through."""
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value  # a duration string like "30m" or "24h"
    return int(number) if number == int(number) else number


def _to_ollama(messages):
    out = []
    for m in messages:
        role = m["role"]
        if role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_name": m.get("name", ""),
                    "content": m.get("content", ""),
                }
            )
            continue

        entry = {"role": role, "content": m.get("content") or ""}
        calls = m.get("tool_calls") or []
        if calls:
            entry["tool_calls"] = [
                {"function": {"name": c.name, "arguments": c.arguments}} for c in calls
            ]
        out.append(entry)
    return out


class OllamaProvider(Provider):
    name = "ollama"

    def __init__(self, host, model, timeout=180, think=False, keep_alive=None):
        self.host = host.rstrip("/")
        self.model = model
        self.timeout = timeout
        # Reasoning models think before every reply, including trivial ones.
        # For an assistant whose answers get spoken, that latency is the whole
        # experience, so it is off unless deliberately switched on.
        self.think = think
        # How long the worker keeps the model in VRAM. None leaves Ollama's own
        # default (5m) alone.
        self.keep_alive = _parse_keep_alive(keep_alive)

    def chat(self, system, messages, tools):
        payload = {
            "model": self.model,
            "stream": False,
            "think": self.think,
            "messages": [{"role": "system", "content": system}] + _to_ollama(messages),
        }
        if tools:
            payload["tools"] = tools
        if self.keep_alive is not None:
            payload["keep_alive"] = self.keep_alive

        request = urllib.request.Request(
            self.host + "/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            raise ProviderError("Ollama returned {}: {}".format(exc.code, detail))
        except urllib.error.URLError as exc:
            raise ProviderError(
                "Cannot reach Ollama at {} ({}). Is it running?".format(self.host, exc.reason)
            )

        message = body.get("message") or {}
        calls = []
        for index, raw in enumerate(message.get("tool_calls") or []):
            fn = raw.get("function") or {}
            args = fn.get("arguments")
            # Ollama usually returns a dict; some builds return a JSON string.
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            calls.append(
                ToolCall(
                    id=raw.get("id") or "call_{}".format(index),
                    name=fn.get("name", ""),
                    arguments=args if isinstance(args, dict) else {},
                )
            )

        return Reply(text=message.get("content") or "", tool_calls=calls)
