import tempfile
import unittest
from pathlib import Path

from jarvis.agent import Agent
from jarvis.config import Config
from jarvis.memory import Memory
from jarvis.providers.base import Reply, ToolCall
from jarvis.providers.scripted import ScriptedProvider


def stub_model(system, messages, tools):
    """A stand-in for the language model.

    Routes on the last message the way a real model would, so the loop, tool
    dispatch, and memory are all exercised without needing one running.
    """
    last = messages[-1]

    if last["role"] == "tool":
        return Reply(text="Tool said: {}".format(last["content"]))

    text = (last.get("content") or "").lower()

    if "my sister is" in text:
        name = last["content"].strip().split()[-1].rstrip(".")
        return Reply(
            tool_calls=[
                ToolCall(id="c1", name="remember", arguments={"key": "sister", "value": name})
            ]
        )
    if "who is my sister" in text:
        return Reply(
            tool_calls=[ToolCall(id="c2", name="recall", arguments={"query": "sister"})]
        )
    if "break something" in text:
        return Reply(
            tool_calls=[ToolCall(id="c3", name="forget", arguments={"fact_id": 9999})]
        )
    return Reply(text="Understood.")


def make_config():
    # Extraction off: it would add a second, unscripted provider call per turn.
    config = Config()
    config.auto_extract = False
    return config


class AgentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "jarvis.db"
        self.memory = Memory(self.path)
        self.agent = Agent(
            memory=self.memory,
            provider=ScriptedProvider(stub_model),
            config=make_config(),
        )

    def tearDown(self):
        self.memory.close()
        self.tmp.cleanup()

    def test_plain_reply_needs_no_tools(self):
        self.assertEqual(self.agent.turn("Good morning"), "Understood.")
        self.assertEqual(self.agent.last_tool_calls, [])

    def test_stating_a_fact_stores_it(self):
        self.agent.turn("My sister is Aisha")
        self.assertEqual(self.agent.last_tool_calls, ["remember"])
        hits = self.memory.recall("sister")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].value, "Aisha")

    def test_facts_are_injected_into_the_system_prompt(self):
        self.memory.remember("sister", "Aisha")
        prompt = self.agent.system_prompt()
        self.assertIn("sister", prompt)
        self.assertIn("Aisha", prompt)

    def test_empty_memory_renders_without_crashing(self):
        self.assertIn("nothing recorded yet", self.agent.system_prompt())

    def test_volatile_context_stays_out_of_the_system_prompt(self):
        self.agent.turn("Good morning")
        self.assertNotIn("20", self.agent.system_prompt().split("Known facts:")[0])
        self.assertIn("[", self.agent.messages[0]["content"])

    def test_tool_errors_come_back_as_error_results(self):
        self.agent.turn("break something")
        tool_msg = [m for m in self.agent.messages if m["role"] == "tool"][-1]
        self.assertTrue(tool_msg["is_error"])
        self.assertIn("No active fact", tool_msg["content"])

    def test_runaway_tool_loop_is_capped(self):
        looping = ScriptedProvider(
            lambda s, m, t: Reply(
                tool_calls=[ToolCall(id="x", name="list_facts", arguments={})]
            )
        )
        config = make_config()
        config.max_tool_iterations = 3
        agent = Agent(memory=self.memory, provider=looping, config=config)
        self.assertIn("stuck", agent.turn("loop forever"))
        self.assertEqual(len(agent.last_tool_calls), 3)

    def test_conversation_is_logged(self):
        self.agent.turn("Good morning")
        history = self.memory.history(self.agent.session_id)
        self.assertEqual([m["role"] for m in history], ["user", "assistant"])
        # The raw text is logged, not the timestamped version sent to the model.
        self.assertEqual(history[0]["content"], "Good morning")


class PhaseOneGateTest(unittest.TestCase):
    """The phase 1 gate: 'who is my sister' answers correctly across a restart."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "jarvis.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_gate(self):
        # Session one: tell Jarvis, then shut it down completely.
        memory = Memory(self.path)
        agent = Agent(memory, ScriptedProvider(stub_model), make_config())
        agent.turn("My sister is Aisha")
        memory.close()
        del agent, memory

        # Session two: a new process would look exactly like this.
        memory = Memory(self.path)
        agent = Agent(memory, ScriptedProvider(stub_model), make_config())
        try:
            # The fact is in the prompt, so the model can answer with no tool call.
            self.assertIn("Aisha", agent.system_prompt())

            # And the lookup path independently returns it.
            answer = agent.turn("Who is my sister?")
            self.assertEqual(agent.last_tool_calls, ["recall"])
            self.assertIn("Aisha", answer)
        finally:
            memory.close()


if __name__ == "__main__":
    unittest.main()
