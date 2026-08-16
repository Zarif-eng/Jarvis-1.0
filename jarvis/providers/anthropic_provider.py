"""Hosted inference via the Anthropic API — the deliberate escape hatch.

Used when a request is tagged hard, or when no local worker is awake. Every
call here leaves the network, which is the whole reason it is opt-in rather
than the default.
"""

from pathlib import Path
from typing import Any, Dict, List

from .base import Provider, ProviderError, Reply, ToolCall


def _to_anthropic(messages):
    """Convert internal messages to Anthropic content blocks.

    Tool results must arrive as a single user message containing every
    tool_result block — splitting them across messages trains the model to
    stop making parallel tool calls.
    """
    out = []
    pending = []

    def flush():
        if pending:
            out.append({"role": "user", "content": list(pending)})
            pending.clear()

    for m in messages:
        if m["role"] == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": m.get("tool_call_id", ""),
                "content": m.get("content", ""),
            }
            if m.get("is_error"):
                block["is_error"] = True
            pending.append(block)
            continue

        flush()

        if m["role"] == "assistant":
            blocks = []
            if m.get("content"):
                blocks.append({"type": "text", "text": m["content"]})
            for call in m.get("tool_calls") or []:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": call.id,
                        "name": call.name,
                        "input": call.arguments,
                    }
                )
            if blocks:
                out.append({"role": "assistant", "content": blocks})
        else:
            out.append({"role": "user", "content": m.get("content") or ""})

    flush()
    return out


class AnthropicProvider(Provider):
    name = "anthropic"

    def __init__(self, model="claude-opus-5", max_tokens=8192):
        try:
            import anthropic
        except ImportError:
            raise ProviderError(
                "The 'anthropic' package is not installed. Run: pip install anthropic"
            )
        self._anthropic = anthropic
        self.client = anthropic.Anthropic()

        # Constructing the client does not validate credentials — without this
        # check the failure surfaces as a TypeError from deep inside the SDK on
        # the first request, long after startup. An `ant auth login` profile is
        # also valid, so only complain when there is no credential of any kind.
        has_profile = (Path.home() / ".config" / "anthropic").exists()
        if not (self.client.api_key or self.client.auth_token or has_profile):
            raise ProviderError(
                "No Anthropic credentials found. Set one in the shell you run "
                "Jarvis from:\n"
                "    export ANTHROPIC_API_KEY=sk-ant-...\n"
                "Keys are issued at console.anthropic.com."
            )

        self.model = model
        # Capped well below the model ceiling: these replies get spoken aloud,
        # so a long answer is a bug, not a feature. Thinking is left on —
        # disabling it on Opus 5 can make the model write tool calls into its
        # visible text, where they silently never run.
        self.max_tokens = max_tokens

    def chat(self, system, messages, tools):
        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=system,
                messages=_to_anthropic(messages),
                tools=tools or [],
                thinking={"type": "adaptive"},
                output_config={"effort": "low"},
            )
        except self._anthropic.APIError as exc:
            raise ProviderError("Anthropic API error: {}".format(exc))
        except Exception as exc:
            # Deliberately broad. This is the boundary between our loop and
            # someone else's client library, and nothing it raises should be
            # able to kill the REPL — a bad backend is a message, not a crash.
            raise ProviderError("{}: {}".format(type(exc).__name__, exc))

        if response.stop_reason == "refusal":
            raise ProviderError("Request was declined by the model's safety classifiers.")

        text_parts = []
        calls = []
        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                calls.append(
                    ToolCall(
                        id=block.id,
                        name=block.name,
                        arguments=block.input if isinstance(block.input, dict) else {},
                    )
                )

        return Reply(text="".join(text_parts), tool_calls=calls)
