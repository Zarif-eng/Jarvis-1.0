"""The wire protocol between the brain and a voice client.

Newline-delimited JSON over a loopback TCP socket.

Why a socket rather than a subprocess pipe: macOS kills any process that
touches speech recognition unless TCC can attribute the request to a bundled,
signed application launched through LaunchServices — a bare binary is
SIGABRT'd even with an embedded Info.plist and an ad-hoc signature. But
LaunchServices detaches stdio, so there is no stdin/stdout to talk over. A
socket is what is left. See macos/README.md for the evidence.

That constraint pushed us somewhere better. The split it forces — brain on one
side, microphone and speaker on the other — is the split the whole system is
built around anyway: the brain resolves intent and hands the client something
to do, and the client owns the audio hardware. The Mac voice app and the
iPhone are then the same kind of client speaking the same protocol, which is
the point of the iOS delegation rule.

    client -> brain     hello  utterance  bye
    brain  -> client    ready  speak  timing  error

Every frame is one JSON object on one line. `speak` carries `final`: a
non-final frame is filler said while the brain is still working (a tool call
in flight), and the final frame is the answer.
"""

import json

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
PROTOCOL_VERSION = 1

# Said as soon as the model asks for a tool. A tool call means a second model
# round trip, which is what puts the phase 2 latency gate out of reach; filling
# the silence keeps time-to-first-audio short even when the answer is not.
FILLER = "One moment."


class ProtocolError(ValueError):
    """A frame that is not understood."""


def encode(message):
    """One frame, newline-terminated, ready to write to a socket."""
    return (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")


def decode(line):
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    line = line.strip()
    if not line:
        raise ProtocolError("empty frame")
    try:
        message = json.loads(line)
    except ValueError as exc:
        raise ProtocolError("not JSON: {}".format(exc))
    if not isinstance(message, dict):
        raise ProtocolError("frame is not an object")
    if not message.get("type"):
        raise ProtocolError("frame has no type")
    return message


# ---- client -> brain ----------------------------------------------------


def hello(client="unknown", token=None):
    """Announce a client. `token` is the shared secret when one is configured.

    Sent in the clear, which is fine and deliberate: the transport is either
    loopback or Tailscale, both already encrypted, and the point of the token
    is not confidentiality but distinguishing this user's clients from anything
    else that can open the socket.
    """
    message = {"type": "hello", "client": client, "version": PROTOCOL_VERSION}
    if token:
        message["token"] = token
    return message


def utterance(text, endpoint_ms=None):
    """A finished spoken turn. `endpoint_ms` is the client's epoch-millisecond
    reading of when the speaker stopped talking — the instant the phase 2 gate
    starts counting from."""
    message = {"type": "utterance", "text": text}
    if endpoint_ms is not None:
        message["endpoint_ms"] = endpoint_ms
    return message


def bye():
    return {"type": "bye"}


# ---- brain -> client ----------------------------------------------------


# Words the recogniser has no reason to know but this assistant hears
# constantly. Everything person- or place-specific comes from memory instead —
# see Memory.vocabulary() — so this stays short and generic: the wake word, and
# the vocabulary Jarvis uses to talk about itself.
BASE_VOCABULARY = [
    "Jarvis",
    "Claude", "Opus", "Sonnet", "Haiku", "Fable", "Anthropic",
    "Ollama", "Qwen", "Tailscale", "Raspberry Pi", "Wake-on-LAN",
    "McMaster", "CATIA", "SolidWorks",
]


def ready(session, model, vocabulary=None):
    """`vocabulary` is fed to the client's speech recogniser as contextual
    strings. Biasing recognition towards names the user actually uses is worth
    more than any amount of downstream repair."""
    message = {"type": "ready", "session": session, "model": model,
               "version": PROTOCOL_VERSION}
    if vocabulary:
        message["vocabulary"] = list(vocabulary)
    return message


def speak(text, final=True, audio=None, audio_format="wav"):
    """Something for the client to say.

    `audio` is base64 WAV synthesised by the voice service. When present the
    client plays it and does not synthesise; the text rides along anyway, for
    display and so a client that cannot decode the audio still has something to
    fall back on. When absent — the service is down, or this is a client that
    would rather use its own voice — the client synthesises the text itself.

    The audio is carried in the frame rather than fetched separately so that a
    client needs exactly one connection. The iPhone should not have to know
    where the voice service lives, or be on the same network as it.
    """
    message = {"type": "speak", "text": text, "final": bool(final)}
    if audio:
        message["audio"] = audio
        message["audio_format"] = audio_format
    return message


def timing(**stages):
    """Per-stage milliseconds for one turn. Keys are stage names; the gate
    cares about `endpoint_to_first_audio_ms`."""
    message = {"type": "timing"}
    message.update(stages)
    return message


def error(text):
    return {"type": "error", "text": text}


def denied(reason="authentication required"):
    """Refuse a client, then hang up. Distinct from `error`, which is for a bad
    frame in an otherwise legitimate session."""
    return {"type": "denied", "reason": reason}
