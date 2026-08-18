"""The check that catches a claimed action no tool performed.

Bugs 16 and 20 were both this: "I have removed the previous information from
my records" with no forget call, and "Switching to the terminal" with no
desktop control whatsoever. Each was patched by forbidding that phrasing, which
only covers what someone thought to test. This is the general case, verified in
code rather than requested in a prompt.
"""

import tempfile
import unittest
from pathlib import Path

from jarvis import claims
from jarvis.agent import Agent
from jarvis.config import Config
from jarvis.memory import Memory
from jarvis.providers.base import Reply, ToolCall
from jarvis.providers.scripted import ScriptedProvider


class DetectorTest(unittest.TestCase):
    def test_flags_claimed_memory_writes(self):
        for text in ("I have removed the previous information from my records.",
                     "I've noted that.", "Noted.", "I have stored that.",
                     "That's been saved.", "I've updated it."):
            self.assertTrue(claims.claims_an_action(text), text)

    def test_flags_claimed_device_actions(self):
        for text in ("Switching to the terminal.", "I've opened the browser.",
                     "I have sent the message.", "I've added it to your calendar."):
            self.assertTrue(claims.claims_an_action(text), text)

    def test_leaves_honest_denials_alone(self):
        """These are claim-shaped and must not be flagged — flagging them would
        replace a true statement with an apology for nothing."""
        for text in ("I cannot switch windows or control your computer.",
                     "I have not removed that.", "I could not find it.",
                     "I am unable to send messages.", "I didn't store that."):
            self.assertFalse(claims.claims_an_action(text), text)

    def test_leaves_ordinary_answers_alone(self):
        for text in ("Your sister is Aisha.", "Paris.", "Good morning, sir.",
                     "I can remember things for you if you tell me.",
                     "I will remember that going forward.",
                     "The Strait of Hormuz is a waterway between two gulfs."):
            self.assertFalse(claims.claims_an_action(text), text)

    def test_a_read_only_tool_does_not_back_a_claim(self):
        """Calling recall justifies no claim of having *changed* anything."""
        self.assertTrue(claims.is_unbacked("I've noted that.", ["recall"]))
        self.assertTrue(claims.is_unbacked("I've noted that.", ["look_up", "web_search"]))

    def test_a_real_write_does_back_it(self):
        self.assertFalse(claims.is_unbacked("I've noted that.", ["remember"]))
        self.assertFalse(claims.is_unbacked("I have removed that.", ["forget"]))


def make_config():
    config = Config()
    config.auto_extract = False
    return config


class AgentChallengeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.memory = Memory(Path(self.tmp.name) / "jarvis.db")
        self.addCleanup(self.memory.close)

    def agent(self, script):
        return Agent(memory=self.memory, provider=ScriptedProvider(script),
                     config=make_config())

    def test_an_unbacked_claim_is_challenged_and_can_be_repaired(self):
        """The point of pushing back rather than rewriting: the model gets to
        make the claim true by actually calling the tool."""
        script = [
            Reply(text="I have removed that."),                       # a lie
            Reply(tool_calls=[ToolCall(id="c1", name="forget",
                                       arguments={"match": "colour"})]),
            Reply(text="I have removed that."),                       # now true
        ]
        self.memory.remember("favourite_colour", "green")
        reply = self.agent(script).turn("forget my favourite colour")
        self.assertEqual(reply, "I have removed that.")
        self.assertEqual(self.memory.facts(), [])

    def test_repeating_the_claim_is_replaced_with_the_truth(self):
        script = [
            Reply(text="I have removed that."),
            Reply(text="I have removed that."),   # told once, said it again
        ]
        reply = self.agent(script).turn("forget my favourite colour")
        self.assertEqual(reply, claims.GAVE_UP)

    def test_an_honest_reply_is_untouched(self):
        script = [Reply(text="I cannot switch windows or control your computer.")]
        reply = self.agent(script).turn("switch to the terminal")
        self.assertEqual(reply, "I cannot switch windows or control your computer.")

    def test_a_backed_claim_passes_straight_through(self):
        script = [
            Reply(tool_calls=[ToolCall(id="c1", name="remember",
                                       arguments={"key": "sister", "value": "Aisha"})]),
            Reply(text="I have noted that."),
        ]
        reply = self.agent(script).turn("my sister is Aisha")
        self.assertEqual(reply, "I have noted that.")

    def test_the_challenge_costs_one_round_trip_at_most(self):
        """It must not loop: a model that keeps lying would otherwise burn
        every iteration and blow the latency budget."""
        provider = ScriptedProvider([Reply(text="I've noted that.")] * 8)
        agent = Agent(memory=self.memory, provider=provider, config=make_config())
        agent.turn("remember something")
        self.assertEqual(len(provider.calls), 2)


if __name__ == "__main__":
    unittest.main()
