"""The voice protocol and daemon, without a model and without a microphone.

Same reasoning as the phase 1 gate: a scripted provider makes the loop
reproducible. A real microphone and a real model are exercised by
smoke_test.py and by the app under macos/, not here.
"""

import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path

from jarvis.agent import Agent
from jarvis.config import Config
from jarvis.memory import Memory
from jarvis.providers.base import Reply, ToolCall
from jarvis.providers.scripted import ScriptedProvider
from jarvis.voice import protocol
from jarvis.voice.daemon import VoiceDaemon


def stub_model(system, messages, tools):
    last = messages[-1]
    if last["role"] == "tool":
        return Reply(text="Your sister is Aisha.")
    text = (last.get("content") or "").lower()
    if "who is my sister" in text:
        return Reply(
            tool_calls=[ToolCall(id="c1", name="recall", arguments={"query": "sister"})]
        )
    return Reply(text="Understood.")


def make_config():
    config = Config()
    config.auto_extract = False
    return config


class ProtocolTest(unittest.TestCase):
    def test_round_trip(self):
        frame = protocol.encode(protocol.utterance("hello", endpoint_ms=123))
        self.assertTrue(frame.endswith(b"\n"))
        message = protocol.decode(frame)
        self.assertEqual(message["type"], "utterance")
        self.assertEqual(message["text"], "hello")
        self.assertEqual(message["endpoint_ms"], 123)

    def test_one_frame_per_line(self):
        # The client reads by line, so an embedded newline would split a frame
        # in half and desynchronise the stream.
        frame = protocol.encode(protocol.speak("first line\nsecond line"))
        self.assertEqual(frame.count(b"\n"), 1)
        self.assertEqual(protocol.decode(frame)["text"], "first line\nsecond line")

    def test_rejects_junk(self):
        for junk in (b"", b"   ", b"not json", b'"a string"', b'{"no":"type"}'):
            with self.assertRaises(protocol.ProtocolError):
                protocol.decode(junk)


class VoiceDaemonTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "jarvis.db"
        self.built = {}

        def build_agent(script=None):
            # On the serving thread: SQLite connections do not cross threads.
            memory = Memory(self.db_path)
            self.built["memory"] = memory
            return Agent(
                memory=memory,
                provider=ScriptedProvider(script if script is not None else stub_model),
                config=make_config(),
            )

        self.build_agent = build_agent
        # Port 0 lets the kernel pick a free one, so tests never collide with a
        # daemon the user happens to be running.
        self.daemon = VoiceDaemon(build_agent, port=0, model="scripted")
        self.port = self.daemon.bind()
        self.thread = threading.Thread(target=self.daemon.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.daemon.close()
        self.thread.join(timeout=2)
        # Deliberately not closing the Memory here: it was opened on the
        # serving thread and closing it from this one raises the same
        # ProgrammingError the factory exists to avoid. The connection goes
        # when the thread's objects are collected; unlinking the file
        # underneath it is fine on this platform.
        self.tmp.cleanup()

    def connect(self):
        client = socket.create_connection((protocol.DEFAULT_HOST, self.port), timeout=5)
        self.addCleanup(client.close)
        return client, client.makefile("rb")

    def exchange(self, client, stream, message, expect):
        """Send one frame, collect `expect` frames back."""
        client.sendall(protocol.encode(message))
        return [protocol.decode(stream.readline()) for _ in range(expect)]

    def test_hello_gets_ready(self):
        client, stream = self.connect()
        (reply,) = self.exchange(client, stream, protocol.hello("test"), 1)
        self.assertEqual(reply["type"], "ready")
        self.assertEqual(reply["model"], "scripted")
        self.assertEqual(reply["version"], protocol.PROTOCOL_VERSION)

    def test_plain_utterance_speaks_once(self):
        client, stream = self.connect()
        frames = self.exchange(client, stream, protocol.utterance("good morning"), 2)
        speak, timing = frames
        self.assertEqual(speak["type"], "speak")
        self.assertTrue(speak["final"])
        self.assertEqual(speak["text"], "Understood.")
        self.assertEqual(timing["type"], "timing")
        self.assertEqual(timing["tools"], [])

    def test_tool_call_fills_the_silence_first(self):
        """The gate is time to first audio. A tool call costs an extra model
        round trip, so the filler has to arrive before the answer does."""
        client, stream = self.connect()
        frames = self.exchange(client, stream, protocol.utterance("who is my sister"), 3)
        filler, answer, timing = frames

        self.assertEqual(filler["type"], "speak")
        self.assertFalse(filler["final"])
        self.assertEqual(filler["text"], protocol.FILLER)

        self.assertEqual(answer["type"], "speak")
        self.assertTrue(answer["final"])
        self.assertEqual(answer["text"], "Your sister is Aisha.")

        self.assertEqual(timing["tools"], ["recall"])
        # First audio must be attributed to the filler, not the answer.
        self.assertLessEqual(
            timing["endpoint_to_first_audio_ms"], timing["endpoint_to_complete_ms"]
        )

    def test_timing_is_measured_from_end_of_speech(self):
        """Not from when the frame arrived. The client's endpoint timestamp is
        the only honest zero for the gate."""
        client, stream = self.connect()
        endpoint = int(__import__("time").time() * 1000) - 5000
        frames = self.exchange(
            client, stream, protocol.utterance("good morning", endpoint_ms=endpoint), 2
        )
        timing = frames[1]
        self.assertGreaterEqual(timing["endpoint_to_first_audio_ms"], 5000)
        self.assertGreaterEqual(timing["transport_in_ms"], 5000)

    def test_empty_utterance_is_an_error_not_a_turn(self):
        client, stream = self.connect()
        (reply,) = self.exchange(client, stream, protocol.utterance("   "), 1)
        self.assertEqual(reply["type"], "error")

    def test_bad_frame_does_not_drop_the_connection(self):
        client, stream = self.connect()
        client.sendall(b"this is not json\n")
        self.assertEqual(protocol.decode(stream.readline())["type"], "error")
        # The session must survive it — a garbled frame mid-conversation should
        # not mean the user has to relaunch the app.
        (reply,) = self.exchange(client, stream, protocol.hello("test"), 1)
        self.assertEqual(reply["type"], "ready")

    def test_provider_failure_is_reported_not_fatal(self):
        # ScriptedProvider raises once its script is exhausted.
        daemon = VoiceDaemon(lambda: self.build_agent(script=[]), port=0, model="scripted")
        port = daemon.bind()
        thread = threading.Thread(target=daemon.serve_forever, daemon=True)
        thread.start()
        try:
            client = socket.create_connection((protocol.DEFAULT_HOST, port), timeout=5)
            stream = client.makefile("rb")
            client.sendall(protocol.encode(protocol.utterance("hello")))
            reply = protocol.decode(stream.readline())
            self.assertEqual(reply["type"], "error")
            # Still serving.
            client.sendall(protocol.encode(protocol.hello("test")))
            self.assertEqual(protocol.decode(stream.readline())["type"], "ready")
            client.close()
        finally:
            daemon.close()
            thread.join(timeout=2)

    def test_a_second_client_is_refused_not_left_hanging(self):
        """One conversation at a time is deliberate, but a second client left
        in the accept queue looks exactly like a brain that is down."""
        first, first_stream = self.connect()
        first.sendall(protocol.encode(protocol.hello("first")))
        self.assertEqual(protocol.decode(first_stream.readline())["type"], "ready")

        second = socket.create_connection((protocol.DEFAULT_HOST, self.port), timeout=5)
        self.addCleanup(second.close)
        second_stream = second.makefile("rb")
        refusal = protocol.decode(second_stream.readline())
        self.assertEqual(refusal["type"], "error")
        self.assertIn("one at a time", refusal["text"])

        # The first conversation is undisturbed by the intruder.
        first.sendall(protocol.encode(protocol.utterance("good morning")))
        self.assertEqual(protocol.decode(first_stream.readline())["text"], "Understood.")

    def test_frames_arriving_together_are_all_handled(self):
        """Two frames in one TCP segment must not leave the second stuck in a
        buffer that select() cannot see."""
        client, stream = self.connect()
        client.sendall(
            protocol.encode(protocol.hello("test"))
            + protocol.encode(protocol.utterance("good morning"))
        )
        self.assertEqual(protocol.decode(stream.readline())["type"], "ready")
        self.assertEqual(protocol.decode(stream.readline())["text"], "Understood.")
        self.assertEqual(protocol.decode(stream.readline())["type"], "timing")

    def test_ready_carries_the_recogniser_vocabulary(self):
        """The client cannot know the user's names — the brain owns memory. So
        the brain sends them, and recognition of them improves."""
        client, stream = self.connect()
        (reply,) = self.exchange(client, stream, protocol.hello("test"), 1)
        vocabulary = reply.get("vocabulary") or []
        self.assertIn("Jarvis", vocabulary)          # the wake word above all
        self.assertIn("Fable", vocabulary)           # heard as "table" before
        self.assertEqual(len(vocabulary), len(set(vocabulary)))

    def test_rejects_a_prebuilt_agent(self):
        """Passing an Agent would work until someone served from a thread, then
        fail as a socket timeout rather than an error worth reading."""
        agent = self.build_agent()
        with self.assertRaises(TypeError):
            VoiceDaemon(agent, port=0)
        agent.memory.close()  # built on this thread, so this one closes it

    def test_client_can_reconnect(self):
        """The app gets relaunched constantly during development; the daemon
        has to outlive its client."""
        for _ in range(3):
            client = socket.create_connection((protocol.DEFAULT_HOST, self.port), timeout=5)
            stream = client.makefile("rb")
            client.sendall(protocol.encode(protocol.hello("test")))
            self.assertEqual(protocol.decode(stream.readline())["type"], "ready")
            client.sendall(protocol.encode(protocol.bye()))
            client.close()


class AgentEventHookTest(unittest.TestCase):
    """The hook the daemon depends on, tested at the agent level."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.memory = Memory(Path(self.tmp.name) / "jarvis.db")

    def tearDown(self):
        self.memory.close()
        self.tmp.cleanup()

    def make_agent(self):
        return Agent(
            memory=self.memory,
            provider=ScriptedProvider(stub_model),
            config=make_config(),
        )

    def test_fires_before_the_answer(self):
        events = []
        agent = self.make_agent()
        reply = agent.turn("who is my sister", on_event=lambda k, p: events.append((k, p)))
        self.assertEqual(events, [("tools", ["recall"])])
        self.assertEqual(reply, "Your sister is Aisha.")

    def test_silent_when_no_tool_is_used(self):
        events = []
        agent = self.make_agent()
        agent.turn("good morning", on_event=lambda k, p: events.append((k, p)))
        self.assertEqual(events, [])

    def test_hook_is_optional(self):
        # Every existing caller passes nothing.
        self.assertEqual(self.make_agent().turn("good morning"), "Understood.")


if __name__ == "__main__":
    unittest.main()
