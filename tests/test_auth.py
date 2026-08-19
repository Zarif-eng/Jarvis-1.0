"""The shared secret guarding the voice socket.

On loopback there is nothing to guard: reaching the socket already means having
the machine. Phase 3 step 4 binds the brain off loopback so the phone can reach
it, and at that moment anything on the tailnet can read every fact Jarvis holds
and write new ones it will treat as true. Tailscale ACLs are the primary
control; this is what stands up when an ACL is wrong.
"""

import socket
import tempfile
import threading
import unittest
from pathlib import Path

from jarvis.agent import Agent
from jarvis.config import Config
from jarvis.memory import Memory
from jarvis.providers.base import Reply
from jarvis.providers.scripted import ScriptedProvider
from jarvis.voice import protocol
from jarvis.voice.daemon import VoiceDaemon, _token_ok

TOKEN = "correct-horse-battery-staple"


def stub(system, messages, tools):
    return Reply(text="Understood.")


class TokenCompareTest(unittest.TestCase):
    def test_empty_expectation_accepts_anything(self):
        """Loopback runs with no token and must not start refusing clients."""
        self.assertTrue(_token_ok("", None))
        self.assertTrue(_token_ok("", "anything"))

    def test_matches_only_the_exact_secret(self):
        self.assertTrue(_token_ok(TOKEN, TOKEN))
        for wrong in (None, "", "wrong", TOKEN + "x", TOKEN[:-1], TOKEN.upper()):
            self.assertFalse(_token_ok(TOKEN, wrong), repr(wrong))


class AuthenticatedDaemonTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "jarvis.db"

        def build_agent():
            config = Config()
            config.auto_extract = False
            return Agent(memory=Memory(self.db), provider=ScriptedProvider(stub),
                         config=config)

        self.daemon = VoiceDaemon(build_agent, port=0, model="scripted", token=TOKEN)
        self.port = self.daemon.bind()
        self.thread = threading.Thread(target=self.daemon.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.daemon.close)

    def connect(self):
        client = socket.create_connection((protocol.DEFAULT_HOST, self.port), timeout=5)
        self.addCleanup(client.close)
        return client, client.makefile("rb")

    def test_the_right_token_gets_in(self):
        client, stream = self.connect()
        client.sendall(protocol.encode(protocol.hello("test", token=TOKEN)))
        self.assertEqual(protocol.decode(stream.readline())["type"], "ready")

    def test_the_wrong_token_is_refused_and_hung_up_on(self):
        client, stream = self.connect()
        client.sendall(protocol.encode(protocol.hello("test", token="wrong")))
        self.assertEqual(protocol.decode(stream.readline())["type"], "denied")
        # And the connection closes rather than lingering for another attempt.
        self.assertEqual(stream.readline(), b"")

    def test_no_token_at_all_is_refused(self):
        client, stream = self.connect()
        client.sendall(protocol.encode(protocol.hello("test")))
        self.assertEqual(protocol.decode(stream.readline())["type"], "denied")

    def test_skipping_the_handshake_does_not_bypass_the_check(self):
        """The guard is on the loop, not the hello handler. A client that goes
        straight to `utterance` must not be served."""
        client, stream = self.connect()
        client.sendall(protocol.encode(protocol.utterance("who is my sister")))
        reply = protocol.decode(stream.readline())
        self.assertEqual(reply["type"], "denied")

    def test_a_refused_client_does_not_kill_the_daemon(self):
        first, first_stream = self.connect()
        first.sendall(protocol.encode(protocol.hello("bad", token="wrong")))
        self.assertEqual(protocol.decode(first_stream.readline())["type"], "denied")
        first.close()

        second, second_stream = self.connect()
        second.sendall(protocol.encode(protocol.hello("good", token=TOKEN)))
        self.assertEqual(protocol.decode(second_stream.readline())["type"], "ready")


class UnauthenticatedDaemonTest(unittest.TestCase):
    """With no token configured — the loopback default — nothing changes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = Path(self.tmp.name) / "jarvis.db"

        def build_agent():
            config = Config()
            config.auto_extract = False
            return Agent(memory=Memory(db), provider=ScriptedProvider(stub),
                         config=config)

        self.daemon = VoiceDaemon(build_agent, port=0, model="scripted")
        self.port = self.daemon.bind()
        self.thread = threading.Thread(target=self.daemon.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.daemon.close)

    def test_a_client_with_no_token_is_served(self):
        client = socket.create_connection((protocol.DEFAULT_HOST, self.port), timeout=5)
        self.addCleanup(client.close)
        stream = client.makefile("rb")
        client.sendall(protocol.encode(protocol.hello("test")))
        self.assertEqual(protocol.decode(stream.readline())["type"], "ready")


if __name__ == "__main__":
    unittest.main()
