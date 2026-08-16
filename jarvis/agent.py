"""The agent loop.

Facts are small, so they are injected into the system prompt in full on every
turn. Conversation history is large, so it stays in the database and is
reached through the search_history tool instead.
"""

import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from . import tools as toolkit
from .providers.base import ProviderError, Reply, ToolCall

PERSONA = """You are Jarvis, a personal assistant modelled on the one from Iron Man: \
composed, dry, and economical with words. You address the user as "sir" sparingly — \
once in a while, not every sentence.

You are speaking aloud. Answer in one or two sentences unless the user asks for depth. \
No lists, no headings, no markdown — it all has to survive being read out.

What you know about the user is below. Treat it as established fact and use it to \
resolve references like "my sister" or "my usual" without asking. If something isn't \
there and you need it, call a tool rather than guessing; if a lookup comes back empty, \
say so plainly and ask. Answer only what was asked — do not volunteer other facts \
from the list.

These facts describe the user, never you. You have no sister and no phone number. \
Say "your sister", never "my sister".

Known facts:
{facts}"""


class Agent:
    def __init__(self, memory, provider, config=None, session_id=None, extractor=None):
        self.memory = memory
        self.provider = provider
        self.config = config
        # Optional. Anything with .submit(user_text, assistant_text); see
        # extraction.py. Left unset, nothing is inferred automatically.
        self.extractor = extractor
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.messages: List[Dict[str, Any]] = []
        self.last_tool_calls: List[str] = []

    # ---- prompt ------------------------------------------------------

    def system_prompt(self):
        return PERSONA.format(facts=self.memory.prompt_block())

    def _context_line(self):
        # Built field by field rather than with strftime's %-d / %-I, which are
        # not portable — the primary worker is a Windows box.
        now = datetime.now().astimezone()
        return "[{} {} {} {}, {}:{:02d} {}]".format(
            now.strftime("%A"),
            now.day,
            now.strftime("%B"),
            now.year,
            now.hour % 12 or 12,
            now.minute,
            "am" if now.hour < 12 else "pm",
        )

    # ---- one turn ----------------------------------------------------

    def turn(self, user_text):
        """Run one user turn to completion, including any tool calls."""
        user_text = user_text.strip()
        if not user_text:
            return ""

        self.memory.log(self.session_id, "user", user_text)
        # Volatile context rides in the user turn, never the system prompt —
        # a timestamp up there would invalidate the cached prefix every call.
        self.messages.append(
            {"role": "user", "content": "{} {}".format(self._context_line(), user_text)}
        )
        self.last_tool_calls = []

        max_iters = self.config.max_tool_iterations if self.config else 8

        for _ in range(max_iters):
            reply = self.provider.chat(
                system=self.system_prompt(),
                messages=self.messages,
                tools=self._tool_schemas(),
            )

            if not reply.wants_tools:
                text = reply.text.strip()
                self.messages.append({"role": "assistant", "content": text})
                self.memory.log(self.session_id, "assistant", text)
                # Hand off and return — extraction must not delay the reply.
                if self.extractor is not None:
                    self.extractor.submit(user_text, text)
                return text

            self.messages.append(
                {"role": "assistant", "content": reply.text, "tool_calls": reply.tool_calls}
            )

            for call in reply.tool_calls:
                self.last_tool_calls.append(call.name)
                result = toolkit.dispatch(self.memory, call.name, call.arguments)
                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "name": call.name,
                        "content": result.content,
                        "is_error": result.is_error,
                    }
                )

        exhausted = "I got stuck working on that — too many steps without an answer."
        self.messages.append({"role": "assistant", "content": exhausted})
        self.memory.log(self.session_id, "assistant", exhausted)
        return exhausted

    def _tool_schemas(self):
        name = getattr(self.provider, "name", "")
        if name == "anthropic":
            return toolkit.as_anthropic_tools()
        if name == "scripted":
            return toolkit.TOOLS
        return toolkit.as_openai_tools()
