"""The brain, listening on a socket for a voice client.

One client at a time, deliberately. Two microphones feeding one agent would
interleave into a single conversation history and produce nonsense, and the
Agent's message list is not thread-safe. A second connection waits in the
kernel's accept queue until the first hangs up.

The daemon owns nothing the REPL does not — same Agent, same Memory, same
provider. It is a second front end, not a second brain.
"""

import base64
import hmac
import select
import socket
import time
from typing import Optional

from . import protocol, speech

# Trailing silence is the client's job to detect, but the brain still needs a
# ceiling: a client that connects and says nothing should not hold the socket
# open forever.
IDLE_TIMEOUT_SECONDS = 3600


def _now_ms():
    return int(time.time() * 1000)


def _token_ok(expected, presented):
    """Constant-time comparison.

    A plain `==` leaks the length of the matching prefix through timing, which
    over a network is enough to recover a secret one character at a time. The
    cost of doing it properly is one import.
    """
    if not expected:
        return True
    return hmac.compare_digest(str(expected), str(presented or ""))


class VoiceDaemon:
    """Wraps an Agent in the voice protocol.

    Takes a *factory* rather than a built Agent, and calls it on the thread
    that serves. SQLite connections are thread-affine — this build reports
    `sqlite3.threadsafety == 1` (THREADSAFE=2), so a connection opened on one
    thread and used from another raises rather than working by luck. Binding
    happens on the calling thread (a socket does not care) so the caller can
    read back the port before serving starts.

    It is the same rule BackgroundExtractor already follows: whoever runs on a
    thread opens their own connection there.
    """

    def __init__(self, agent_factory, host=protocol.DEFAULT_HOST,
                 port=protocol.DEFAULT_PORT, model="unknown", on_log=None,
                 voice=None, token=""):
        # Accepting an Agent directly would work right up until someone served
        # from a thread, then fail as a timeout rather than an error.
        if not callable(agent_factory):
            raise TypeError(
                "VoiceDaemon takes a factory that builds an Agent, not an Agent — "
                "it must be constructed on the serving thread"
            )
        self._agent_factory = agent_factory
        self.agent = None
        # Optional VoiceService. Without one the client synthesises the text
        # itself, which is how this worked before the butler voice existed.
        self.voice = voice
        # Shared secret. Empty disables the check, which is right on loopback.
        self.token = token or ""
        self.host = host
        self.port = port
        self.model = model
        self.on_log = on_log or (lambda message: None)
        self._server: Optional[socket.socket] = None
        self._client: Optional[socket.socket] = None
        self._stopping = False

    # ---- lifecycle ---------------------------------------------------

    def bind(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((self.host, self.port))
        server.listen(4)
        self._server = server
        return server.getsockname()[1]

    def close(self):
        self._stopping = True
        if self._server is not None:
            try:
                self._server.close()
            except OSError:
                pass
            self._server = None
        # Closing the listener does not disturb a client already being served,
        # and that thread is parked in a blocking read. Shut the connection
        # down so it unblocks now rather than whenever the client hangs up.
        client = self._client
        if client is not None:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def serve_forever(self):
        if self._server is None:
            self.bind()
        # Built here, not in __init__ — this is the thread that will use it.
        if self.agent is None:
            self.agent = self._agent_factory()
        self.on_log("listening on {}:{}".format(self.host, self.port))
        while not self._stopping:
            try:
                client, address = self._server.accept()
            except OSError:
                if self._stopping:
                    break
                raise
            self.on_log("client connected from {}".format(address[0]))
            self._client = client
            try:
                self.serve_client(client)
            except Exception as exc:  # one bad client must not kill the daemon
                self.on_log("client error: {}: {}".format(type(exc).__name__, exc))
            finally:
                self._client = None
                try:
                    client.close()
                except OSError:
                    pass
                self.on_log("client disconnected")

    # ---- one connection ----------------------------------------------

    def serve_client(self, client):
        client.settimeout(IDLE_TIMEOUT_SECONDS)

        def send(message):
            client.sendall(protocol.encode(message))

        # Framing is done by hand rather than with makefile().readline() so the
        # listening socket can be watched at the same time: a reader with its
        # own buffer can hold a complete frame that select() cannot see, and
        # the loop would block with data already in hand.
        buffer = b""
        # Nothing but `hello` is served until the client proves itself. The
        # check guards the loop rather than the hello handler: a client that
        # skipped the handshake and went straight to `utterance` would
        # otherwise be served without ever presenting a token.
        authenticated = not self.token
        while True:
            readable, _, _ = select.select(self._watched_sockets(client), [], [])

            if self._server is not None and self._server in readable:
                self._turn_away_extra_client()

            if client not in readable:
                continue

            chunk = client.recv(65536)
            if not chunk:
                break  # client hung up
            buffer += chunk

            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    message = protocol.decode(line)
                except protocol.ProtocolError as exc:
                    send(protocol.error("bad frame: {}".format(exc)))
                    continue

                kind = message.get("type")

                if not authenticated:
                    if kind == "hello" and _token_ok(self.token, message.get("token")):
                        authenticated = True
                    else:
                        # Say why, then hang up. A client with the wrong secret
                        # is misconfigured far more often than hostile, and
                        # silence would send its owner hunting a network fault.
                        self.on_log("refused {}: bad or missing token".format(
                            message.get("client", "?")))
                        send(protocol.denied())
                        return

                if kind == "hello":
                    self.on_log("hello from {}".format(message.get("client", "?")))
                    send(protocol.ready(self.agent.session_id, self.model,
                                        vocabulary=self._vocabulary()))
                elif kind == "utterance":
                    self._handle_utterance(message, send)
                elif kind == "bye":
                    return
                else:
                    send(protocol.error("unknown frame type: {}".format(kind)))

    def _watched_sockets(self, client):
        if self._server is None:
            return [client]
        return [client, self._server]

    def _turn_away_extra_client(self):
        """Say no, out loud.

        One conversation at a time is deliberate — two microphones feeding one
        agent interleave into a single history and produce nonsense. But left
        in the accept queue a second client just hangs, which reads as the
        brain being down rather than busy. Cost an afternoon once already.
        """
        try:
            extra, _ = self._server.accept()
        except OSError:
            return
        try:
            extra.sendall(protocol.encode(protocol.error(
                "another client is already connected — only one at a time")))
        except OSError:
            pass
        finally:
            try:
                extra.close()
            except OSError:
                pass
        self.on_log("refused a second client")

    def _vocabulary(self):
        """Base terms plus every name in memory, for the client's recogniser.

        Sent on connect. Facts learned mid-session are not pushed — reconnect
        picks them up, and the app reconnects constantly anyway.
        """
        words = list(protocol.BASE_VOCABULARY)
        try:
            known = self.agent.memory.vocabulary()
        except Exception as exc:  # never let this break a connection
            self.on_log("vocabulary unavailable: {}".format(exc))
            return words
        for word in known:
            if word.lower() not in {w.lower() for w in words}:
                words.append(word)
        self.on_log("vocabulary: {} phrases".format(len(words)))
        return words

    def _handle_utterance(self, message, send):
        text = (message.get("text") or "").strip()
        if not text:
            send(protocol.error("empty utterance"))
            return

        # The clock starts when the speaker stopped talking, not when the frame
        # arrived — the gate is measured from end of speech.
        endpoint_ms = message.get("endpoint_ms") or _now_ms()
        received_ms = _now_ms()
        first_audio_ms = [None]

        def speak(reply_text, final):
            """Say something, synthesised if a voice service is configured.

            A reply is split into sentences and each is sent as it is ready, so
            the user hears the first one while the rest is still being made —
            synthesis costs ~3.5s a sentence, and waiting for a whole answer
            would mean ten seconds of silence.
            """
            reply_text = (reply_text or "").strip()
            if not reply_text:
                return

            if self.voice is None:
                if first_audio_ms[0] is None:
                    first_audio_ms[0] = _now_ms()
                send(protocol.speak(reply_text, final=final))
                return

            chunks = speech.sentences(reply_text)
            for index, chunk in enumerate(chunks):
                last = final and index == len(chunks) - 1
                audio = None
                try:
                    audio = base64.b64encode(self.voice.wav(chunk)).decode("ascii")
                except speech.VoiceUnavailable as exc:
                    # Fall through with no audio: the client uses its own
                    # voice. A worse voice beats a mute assistant.
                    self.on_log("synthesis failed, sending text: {}".format(exc))
                if first_audio_ms[0] is None:
                    first_audio_ms[0] = _now_ms()
                send(protocol.speak(chunk, final=last, audio=audio))

        def on_event(kind, payload):
            # A tool call costs a whole extra model round trip. Say something
            # now so the pause is filled rather than dead.
            if kind == "tools" and first_audio_ms[0] is None:
                self.on_log("tools: {}".format(", ".join(payload)))
                speak(protocol.FILLER, final=False)

        self.on_log('heard: "{}"'.format(text))
        started = _now_ms()
        try:
            reply = self.agent.turn(text, on_event=on_event)
        except Exception as exc:
            self.on_log("turn failed: {}: {}".format(type(exc).__name__, exc))
            send(protocol.error("{}: {}".format(type(exc).__name__, exc)))
            return

        speak(reply, final=True)
        finished = _now_ms()
        self.on_log('said: "{}"'.format(reply))

        send(protocol.timing(
            # The gate.
            endpoint_to_first_audio_ms=first_audio_ms[0] - endpoint_ms,
            endpoint_to_complete_ms=finished - endpoint_ms,
            # Split so a regression can be attributed rather than guessed at.
            transport_in_ms=received_ms - endpoint_ms,
            model_ms=finished - started,
            tools=list(self.agent.last_tool_calls),
        ))
