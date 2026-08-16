"""Automatic fact extraction, kept off the reply path.

Extraction is a second model call. Measured on qwen3:8b it roughly doubles
turn latency, which for something whose answers get spoken aloud is the whole
experience. So the reply goes out first and the extraction runs behind it.

The background worker owns its own SQLite connection — connections are not
safe to share across threads, and WAL mode makes a second one cheap.
"""

import json
import queue
import re
import threading
from typing import Any, Dict, List

from .memory import Memory

# Ceiling on what an inferred fact may claim. Models self-report 1.0 for
# everything, so their confidence is not evidence; nothing worked out by
# inference is allowed to look as certain as something the user stated.
MAX_INFERRED_CONFIDENCE = 0.7

PROMPT = """Read the exchange below and extract any durable facts about the user \
that are worth remembering in future conversations — relationships, contact details, \
preferences, possessions, places, commitments.

Return a JSON array. Each item: {"key": "...", "value": "...", "confidence": 0.0-1.0}. \
Use a short lowercase key. Record each fact once, in its most complete form — do not \
split one fact across several keys. Return [] if there is nothing durable; that is the \
common case, so do not invent facts to fill the array.

Return only the JSON array, nothing else.

User: {user}
Assistant: {assistant}"""


def parse_facts(text):
    """Pull a JSON array of facts out of a model reply, tolerating chatter."""
    if not text:
        return []
    match = re.search(r"\[.*\]", text, re.DOTALL)
    if not match:
        return []
    try:
        parsed = json.loads(match.group(0))
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []

    out = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key", "")).strip()
        value = str(item.get("value", "")).strip()
        if key and value:
            out.append({"key": key, "value": value, "confidence": item.get("confidence", 0.6)})
    return out


def extract_facts(provider, memory, user_text, assistant_text):
    """One extraction pass. Returns the facts actually written."""
    reply = provider.chat(
        system="You extract durable facts. You reply with JSON and nothing else.",
        messages=[
            {
                "role": "user",
                "content": PROMPT.replace("{user}", user_text).replace(
                    "{assistant}", assistant_text
                ),
            }
        ],
        tools=[],
    )

    written = []
    for item in parse_facts(reply.text):
        # Skip anything an existing fact already covers. Given the chance, an
        # extractor will restate one sentence under four different keys.
        if memory.covers(item["value"]):
            continue
        written.append(
            memory.remember(
                key=item["key"],
                value=item["value"],
                source="inferred",
                confidence=min(float(item.get("confidence", 0.6)), MAX_INFERRED_CONFIDENCE),
            )
        )
    return written


class SyncExtractor:
    """Runs inline. Used by tests, where a thread would mean flakiness."""

    def __init__(self, provider, memory):
        self.provider = provider
        self.memory = memory

    def submit(self, user_text, assistant_text):
        try:
            return extract_facts(self.provider, self.memory, user_text, assistant_text)
        except Exception:
            return []

    def drain(self, timeout=None):
        pass

    def close(self):
        pass


class BackgroundExtractor:
    """Runs on a worker thread so the reply is never held up by it."""

    def __init__(self, provider, db_path):
        self.provider = provider
        self.db_path = db_path
        self._queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def submit(self, user_text, assistant_text):
        self._queue.put((user_text, assistant_text))

    def _run(self):
        memory = Memory(self.db_path)  # this thread's own connection
        try:
            while True:
                item = self._queue.get()
                try:
                    if item is None:
                        return
                    extract_facts(self.provider, memory, item[0], item[1])
                except Exception:
                    # A missed fact is a small loss; a crashed worker thread
                    # would silently stop all future extraction.
                    pass
                finally:
                    self._queue.task_done()
        finally:
            memory.close()

    def drain(self, timeout=None):
        """Block until queued work is done. For shutdown and for tests."""
        self._queue.join()

    def close(self):
        self._queue.put(None)
        self._thread.join(timeout=10)
