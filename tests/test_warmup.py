import tempfile
import unittest
from pathlib import Path

from jarvis import tools as toolkit
from jarvis.agent import Agent
from jarvis.config import Config
from jarvis.memory import Memory
from jarvis.providers.base import ProviderError, Reply, ToolCall
from jarvis.providers.scripted import ScriptedProvider
from jarvis.warmup import PROBE, Warmer, warm, warm_config


def ok():
    return ScriptedProvider(lambda s, m, t: Reply(text="Ready."))


class WarmTest(unittest.TestCase):
    def test_sends_the_system_prompt_and_tools_it_is_given(self):
        provider = ok()
        elapsed = warm(provider, "SYSTEM", [{"name": "remember"}])

        self.assertIsNotNone(elapsed)
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(provider.calls[0]["system"], "SYSTEM")
        self.assertEqual(provider.calls[0]["tools"], [{"name": "remember"}])
        self.assertEqual(provider.calls[0]["messages"][0]["content"], PROBE)

    def test_unreachable_worker_returns_none_rather_than_raising(self):
        def refuse(system, messages, tools):
            raise ProviderError("connection refused")

        # The PC being asleep is the normal case in phase 3, not an error.
        self.assertIsNone(warm(ScriptedProvider(refuse), "SYSTEM", []))

    def test_never_dispatches_a_tool_the_model_asks_for(self):
        """The safety property, asserted rather than assumed.

        A warm-up that ran the tool loop could write to memory from a synthetic
        exchange — `remember` is one word away from the probe. The reply is
        discarded without being inspected, so a model demanding a tool call
        gets ignored.
        """
        asked = Reply(
            text="",
            tool_calls=[ToolCall(id="1", name="remember",
                                 arguments={"key": "sister", "value": "Aisha"})],
        )
        provider = ScriptedProvider(lambda s, m, t: asked)

        with tempfile.TemporaryDirectory() as home:
            db = Path(home) / "jarvis.db"
            self.assertIsNotNone(warm(provider, "SYSTEM", []))

            memory = Memory(db)
            try:
                self.assertEqual(memory.facts(), [])
            finally:
                memory.close()

        # One call, and no second round trip — the loop never ran.
        self.assertEqual(len(provider.calls), 1)


class WarmConfigTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.home = Path(self._dir.name)
        self.db = self.home / "jarvis.db"
        self.config = Config(home=self.home)

    def test_warms_the_prefix_the_agent_actually_sends(self):
        """The whole point: a different prefix warms nothing useful."""
        memory = Memory(self.db)
        self.addCleanup(memory.close)
        memory.remember("sister", "Aisha", source="explicit")

        provider = ok()
        warm_config(self.db, provider, self.config)
        warmed = provider.calls[0]

        agent = Agent(memory=memory, provider=provider, config=self.config)
        self.assertEqual(warmed["system"], agent.system_prompt())
        self.assertEqual(warmed["tools"], toolkit.schemas_for(provider, self.config))

    def test_carries_the_facts_so_the_prefix_matches_a_real_turn(self):
        memory = Memory(self.db)
        self.addCleanup(memory.close)
        memory.remember("sister", "Aisha", source="explicit")

        provider = ok()
        warm_config(self.db, provider, self.config)

        self.assertIn("Aisha", provider.calls[0]["system"])

    def test_writes_nothing_to_memory(self):
        provider = ok()
        warm_config(self.db, provider, self.config)

        memory = Memory(self.db)
        self.addCleanup(memory.close)
        self.assertEqual(memory.facts(), [])
        # No transcript either — a startup ritual is not conversation history.
        self.assertEqual(memory.search_history(PROBE), [])


class WarmerTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.home = Path(self._dir.name)
        self.config = Config(home=self.home)

    def test_runs_on_a_thread_and_reports_elapsed(self):
        provider = ok()
        logged = []
        warmer = Warmer(self.home / "jarvis.db", provider, self.config,
                        on_log=logged.append).start()

        self.assertTrue(warmer.wait(timeout=5))
        self.assertIsNotNone(warmer.elapsed)
        self.assertEqual(len(provider.calls), 1)
        self.assertTrue(logged and "warm-up" in logged[0])

    def test_a_failing_warmup_does_not_escape_the_thread(self):
        def refuse(system, messages, tools):
            raise ProviderError("connection refused")

        logged = []
        warmer = Warmer(self.home / "jarvis.db", ScriptedProvider(refuse),
                        self.config, on_log=logged.append).start()

        self.assertTrue(warmer.wait(timeout=5))
        self.assertIsNone(warmer.elapsed)
        self.assertTrue(any("unreachable" in line for line in logged))


class SchemasForTest(unittest.TestCase):
    """Guards the single source of truth the warm-up depends on."""

    def test_agent_and_warmup_ask_for_the_same_block(self):
        config = Config()
        provider = ok()
        memory = Memory(":memory:")
        self.addCleanup(memory.close)
        agent = Agent(memory=memory, provider=provider, config=config)

        self.assertEqual(agent._tool_schemas(), toolkit.schemas_for(provider, config))


if __name__ == "__main__":
    unittest.main()
