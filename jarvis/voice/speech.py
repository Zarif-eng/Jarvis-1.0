"""Turning a reply into audio, for whichever client is listening.

The brain does not synthesise — it asks the voice service (see tts/service.py,
which runs on its own Python 3.12 because mlx-audio requires it) and forwards
the audio to the client. The client plays what it is given and owns no voice of
its own, which is what puts the same butler on the Mac today and the iPhone
later without either of them running a 1.7B model.

Replies are split into sentences and synthesised one at a time. Synthesis costs
roughly 3.5s for a first sentence, so waiting for a whole three-sentence answer
would mean ten seconds of silence; sentence by sentence, the user hears the
first one while the rest is still being made.

If the service is unreachable the text is passed through unsynthesised and the
client falls back to its own synthesiser. A worse voice is much better than a
mute assistant.
"""

import json
import re
import urllib.error
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8770"

# Generous: a first sentence measures 3.4-3.8s, and a long one with the model
# briefly contended can run past ten.
TIMEOUT_SECONDS = 45

_SENTENCE = re.compile(r"(?<=[.!?])\s+")

# Below this a "sentence" is not worth a round trip of its own — "Yes." or
# "Paris." get folded into whatever follows, or spoken alone if nothing does.
MIN_SENTENCE_CHARS = 12


def sentences(text):
    """Split a reply for streaming.

    Very short fragments are merged forward: synthesising "Yes." on its own
    costs a full round trip to produce half a second of audio, and the seam
    between two clips is audible.
    """
    text = (text or "").strip()
    if not text:
        return []

    parts = [p.strip() for p in _SENTENCE.split(text) if p.strip()]
    if not parts:
        return [text]

    merged = []
    for part in parts:
        if merged and len(merged[-1]) < MIN_SENTENCE_CHARS:
            merged[-1] = merged[-1] + " " + part
        else:
            merged.append(part)
    return merged


class VoiceUnavailable(RuntimeError):
    """The voice service could not be reached."""


class VoiceService:
    """Client for the synthesis service."""

    def __init__(self, url=DEFAULT_URL, timeout=TIMEOUT_SECONDS, on_log=None):
        self.url = (url or DEFAULT_URL).rstrip("/")
        self.timeout = timeout
        self.on_log = on_log or (lambda message: None)
        # Set on the first failure so a dead service costs one timeout per
        # session rather than one per sentence — a turn with three sentences
        # would otherwise stall for over two minutes before falling back.
        self._unavailable = False

    def available(self):
        if self._unavailable:
            return False
        try:
            request = urllib.request.Request(self.url + "/health")
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status == 200
        except Exception:
            return False

    def reset(self):
        """Try the service again after it was marked unavailable."""
        self._unavailable = False

    def wav(self, text):
        """Synthesise one sentence. Raises VoiceUnavailable rather than
        returning nothing, so the caller can fall back deliberately."""
        if self._unavailable:
            raise VoiceUnavailable("voice service previously unreachable")

        payload = json.dumps({"text": text}).encode("utf-8")
        request = urllib.request.Request(
            self.url + "/speak",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            # The service answered, so it is up; this utterance simply failed.
            detail = exc.read().decode("utf-8", "replace")[:200]
            raise VoiceUnavailable("voice service rejected it: {}".format(detail))
        except Exception as exc:
            self._unavailable = True
            self.on_log("voice service unreachable ({}); falling back to the "
                        "client's own voice".format(exc))
            raise VoiceUnavailable(str(exc))
