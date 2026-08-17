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
import time
from typing import Any, Dict, List

from .memory import Memory

# Ceiling on what an inferred fact may claim. Models self-report 1.0 for
# everything, so their confidence is not evidence; nothing worked out by
# inference is allowed to look as certain as something the user stated.
MAX_INFERRED_CONFIDENCE = 0.7

PROMPT = """Read the exchange below and extract any durable facts about the user \
that are worth remembering in future conversations — relationships, contact details, \
preferences, possessions, places, commitments.

Only facts about this person. Not facts about the world. Who leads a country, what a \
company released, the result of a match — none of that belongs here, however durable \
it seems, because this list is injected into every future conversation as things that \
are true of the user. If the assistant looked something up, that is a fact about the \
world and you must not record it.

Never record a password, API key, token or anything that looks like a credential, even \
if the user states it plainly.

Return a JSON array. Each item: {"key": "...", "value": "...", "confidence": 0.0-1.0}. \
Use a short lowercase key. Record each fact once, in its most complete form — do not \
split one fact across several keys. Return [] if there is nothing durable; that is the \
common case, so do not invent facts to fill the array.

Return only the JSON array, nothing else.

User: {user}
Assistant: {assistant}"""

# Credential shapes, for when the prompt above is ignored — which it was: a real
# database ended up holding a fact called `jarvis_search_key`. Memory is
# injected into every prompt, so a key captured here would be read out to every
# model call thereafter, including a hosted one.
SECRET_PATTERNS = (
    r"\b(?:sk|pk|tvly|ghp|gho|xox[baprs]|AKIA|ya29)[-_][A-Za-z0-9\-_]{6,}",
    r"\bBearer\s+[A-Za-z0-9\-_\.]{10,}",
    r"\beyJ[A-Za-z0-9\-_]{10,}\.[A-Za-z0-9\-_]{10,}",  # a JWT
    r"[A-Za-z0-9\-_]{32,}",  # a long opaque blob is a key more often than not
)

SECRET_KEY_WORDS = (
    "password", "passwd", "secret", "api_key", "apikey", "api key",
    "token", "credential", "private_key", "passphrase", "search_key",
)


def looks_like_a_secret(key, value):
    """True if this should never be written to memory.

    Deliberately eager. A missed fact costs nothing — the user can restate it.
    A captured credential is injected into every subsequent prompt and is
    invisible until someone reads the database by hand.
    """
    haystack = "{} {}".format(key or "", value or "").lower()
    if any(word in haystack for word in SECRET_KEY_WORDS):
        return True
    return any(re.search(pattern, value or "") for pattern in SECRET_PATTERNS)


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
        # Never persist a credential, whatever the model decided it was. The
        # prompt already forbids it and the prompt was ignored — a real
        # database ended up with a fact called `jarvis_search_key`.
        if looks_like_a_secret(item["key"], item["value"]):
            continue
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
    """Runs on a worker thread so the reply is never held up by it.

    A worker thread is necessary but not sufficient. Ollama serialises
    requests per model, so extraction does not run *alongside* the next reply —
    it runs in front of it, and the reply waits its turn. Measured over the
    voice socket on qwen3:8b, a recall that takes 1.19s on a quiet model took
    3.94s behind a queued extraction, which is the difference between meeting
    the phase 2 latency gate and missing it.

    So the worker also waits for the conversation to go quiet. Spoken turns
    arrive in bursts with gaps between them, and extraction has no deadline —
    it can have the gaps. Every submission pushes the moment back; shutdown and
    drain() bypass the wait, because by then nobody is waiting on a reply.
    """

    def __init__(self, provider, db_path, idle_seconds=2.0):
        self.provider = provider
        self.db_path = db_path
        self.idle_seconds = idle_seconds
        self._queue = queue.Queue()
        self._last_submit = time.monotonic()
        # Set to stop holding back — shutdown, or a test that wants the work now.
        self._flush = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def submit(self, user_text, assistant_text):
        self._last_submit = time.monotonic()
        self._queue.put((user_text, assistant_text))

    def _wait_for_quiet(self):
        """Hold until nothing has been submitted for idle_seconds."""
        if self.idle_seconds <= 0:
            return
        while not self._flush.is_set():
            remaining = self.idle_seconds - (time.monotonic() - self._last_submit)
            if remaining <= 0:
                return
            # Recomputed after each wait: a turn arriving mid-wait extends it.
            self._flush.wait(timeout=remaining)

    def _run(self):
        memory = Memory(self.db_path)  # this thread's own connection
        try:
            while True:
                item = self._queue.get()
                try:
                    if item is None:
                        return
                    self._wait_for_quiet()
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
        self._flush.set()
        try:
            self._queue.join()
        finally:
            # Leave the holdback in place for whatever comes next.
            self._flush.clear()

    def close(self):
        self._flush.set()
        self._queue.put(None)
        self._thread.join(timeout=10)
