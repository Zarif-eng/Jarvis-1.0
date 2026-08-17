import tempfile
import threading
import time
import unittest
from pathlib import Path

from jarvis.extraction import (
    MAX_INFERRED_CONFIDENCE,
    looks_like_a_secret,
    BackgroundExtractor,
    SyncExtractor,
    extract_facts,
    parse_facts,
)
from jarvis.memory import Memory
from jarvis.providers.base import Reply
from jarvis.providers.scripted import ScriptedProvider


def returning(json_text):
    return ScriptedProvider(lambda s, m, t: Reply(text=json_text))


class ParseFactsTest(unittest.TestCase):
    def test_extracts_array(self):
        parsed = parse_facts('[{"key": "sister", "value": "Aisha", "confidence": 0.9}]')
        self.assertEqual(parsed[0]["key"], "sister")

    def test_tolerates_surrounding_chatter(self):
        parsed = parse_facts('Sure! [{"key": "city", "value": "Cambridge"}] Hope that helps.')
        self.assertEqual(parsed[0]["value"], "Cambridge")

    def test_bad_input_yields_nothing(self):
        for bad in ["", "no json here", "[not json]", '{"key": "a"}', "[1, 2, 3]"]:
            self.assertEqual(parse_facts(bad), [])

    def test_incomplete_items_are_dropped(self):
        parsed = parse_facts('[{"key": "sister"}, {"key": "brother", "value": "Ateeb"}]')
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["value"], "Ateeb")


class ExtractFactsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "jarvis.db"
        self.memory = Memory(self.path)

    def tearDown(self):
        self.memory.close()
        self.tmp.cleanup()

    def test_self_reported_confidence_is_capped(self):
        # Models return 1.0 for everything; an inference must never read as
        # settled fact.
        provider = returning('[{"key": "employer", "value": "Junior\'s", "confidence": 1.0}]')
        extract_facts(provider, self.memory, "u", "a")
        fact = self.memory.recall("employer")[0]
        self.assertEqual(fact.source, "inferred")
        self.assertLessEqual(fact.confidence, MAX_INFERRED_CONFIDENCE)

    def test_restatements_of_existing_facts_are_dropped(self):
        # The exact duplicate storm qwen3:8b produced from one sentence.
        self.memory.remember("sister", "Aisha", attrs={"phone": "+14165550142"})
        provider = returning(
            '[{"key": "sister_name", "value": "aisha"},'
            ' {"key": "sister_number", "value": "+1 416 555 0142"}]'
        )
        extract_facts(provider, self.memory, "u", "a")
        self.assertEqual(len(self.memory.facts()), 1)

    def test_genuinely_new_facts_still_land(self):
        self.memory.remember("sister", "Aisha")
        provider = returning('[{"key": "employer", "value": "Junior\'s Sports Bar"}]')
        extract_facts(provider, self.memory, "u", "a")
        self.assertEqual(len(self.memory.facts()), 2)

    def test_sync_extractor_swallows_failures(self):
        def boom(system, messages, tools):
            raise RuntimeError("model exploded")

        extractor = SyncExtractor(ScriptedProvider(boom), self.memory)
        self.assertEqual(extractor.submit("u", "a"), [])
        self.assertEqual(self.memory.facts(), [])


class BackgroundExtractorTest(unittest.TestCase):
    """The point of the worker is that submit() returns before the model does."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "jarvis.db"
        self.memory = Memory(self.path)

    def tearDown(self):
        self.memory.close()
        self.tmp.cleanup()

    def test_submit_does_not_wait_for_the_model(self):
        release = threading.Event()

        def blocked(system, messages, tools):
            release.wait(timeout=5)
            return Reply(text='[{"key": "employer", "value": "Junior\'s Sports Bar"}]')

        extractor = BackgroundExtractor(ScriptedProvider(blocked), self.path)
        try:
            extractor.submit("u", "a")
            # The model call is still blocked, so nothing can have been written.
            self.assertEqual(self.memory.facts(), [])

            release.set()
            extractor.drain()

            # Written by the worker's own connection; read back on ours.
            reopened = Memory(self.path)
            try:
                self.assertEqual(len(reopened.facts()), 1)
                self.assertEqual(reopened.facts()[0].source, "inferred")
            finally:
                reopened.close()
        finally:
            extractor.close()

    def test_a_failing_extraction_does_not_kill_the_worker(self):
        state = {"first": True}

        def flaky(system, messages, tools):
            if state["first"]:
                state["first"] = False
                raise RuntimeError("transient")
            return Reply(text='[{"key": "city", "value": "Cambridge"}]')

        extractor = BackgroundExtractor(ScriptedProvider(flaky), self.path)
        try:
            extractor.submit("u", "a")   # raises inside the worker
            extractor.submit("u2", "a2")  # must still be processed
            extractor.drain()

            reopened = Memory(self.path)
            try:
                self.assertEqual([f.value for f in reopened.facts()], ["Cambridge"])
            finally:
                reopened.close()
        finally:
            extractor.close()


class ExtractionHoldbackTest(unittest.TestCase):
    """Extraction waits for a gap in the conversation.

    A worker thread stops extraction blocking the reply it follows. It does not
    stop extraction blocking the *next* reply, because Ollama serialises
    requests per model — the turn queues behind the extraction instead of
    running beside it. Measured over the voice socket, that turned a 1.19s
    recall into 3.94s and put the phase 2 gate out of reach.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "jarvis.db"

    def tearDown(self):
        self.tmp.cleanup()

    def extractor_that_signals(self, started, idle_seconds):
        def provider_fn(system, messages, tools):
            started.set()
            return Reply(text='[{"key": "city", "value": "Hamilton"}]')

        return BackgroundExtractor(
            ScriptedProvider(provider_fn), self.path, idle_seconds=idle_seconds
        )

    def test_holds_until_the_conversation_goes_quiet(self):
        started = threading.Event()
        extractor = self.extractor_that_signals(started, idle_seconds=0.5)
        try:
            extractor.submit("u", "a")
            # The gap has not elapsed, so the model must not have been touched.
            self.assertFalse(started.wait(timeout=0.2))
            # And then it runs on its own, with no prompting.
            self.assertTrue(started.wait(timeout=5))
        finally:
            extractor.close()

    def test_each_new_turn_pushes_it_back(self):
        """Otherwise a steady conversation would still get an extraction
        landing in the middle of it."""
        started = threading.Event()
        extractor = self.extractor_that_signals(started, idle_seconds=0.6)
        try:
            extractor.submit("u", "a")
            for _ in range(3):
                time.sleep(0.25)
                extractor.submit("another turn", "another reply")
                self.assertFalse(started.is_set())
            self.assertTrue(started.wait(timeout=5))
        finally:
            extractor.close()

    def test_drain_does_not_wait_for_quiet(self):
        """Shutdown must not be held hostage by the holdback."""
        started = threading.Event()
        extractor = self.extractor_that_signals(started, idle_seconds=30)
        try:
            extractor.submit("u", "a")
            began = time.monotonic()
            extractor.drain()
            self.assertLess(time.monotonic() - began, 10)
            self.assertTrue(started.is_set())

            reopened = Memory(self.path)
            try:
                self.assertEqual([f.value for f in reopened.facts()], ["Hamilton"])
            finally:
                reopened.close()
        finally:
            extractor.close()

    def test_holdback_can_be_switched_off(self):
        started = threading.Event()
        extractor = self.extractor_that_signals(started, idle_seconds=0)
        try:
            extractor.submit("u", "a")
            self.assertTrue(started.wait(timeout=5))
        finally:
            extractor.close()


class SecretFilterTest(unittest.TestCase):
    """Memory is injected into every prompt, so a captured credential would be
    read out to every model call thereafter — including a hosted one — and stay
    invisible until someone read the database by hand. A real database ended up
    holding a fact called `jarvis_search_key`; the prompt already forbade it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "jarvis.db"
        self.memory = Memory(self.path)

    def tearDown(self):
        self.memory.close()
        self.tmp.cleanup()

    def test_catches_credentials(self):
        for key, value in [
            ("jarvis_search_key", "tvly-paste-your-key-here"),
            ("api_key", "anything at all"),
            ("password", "hunter2"),
            ("note", "my token is ghp_abcdefghijklmnop"),
            ("thing", "sk-abcdefghijklmnopqrstuvwxyz012345"),
        ]:
            self.assertTrue(looks_like_a_secret(key, value), (key, value))

    def test_leaves_ordinary_facts_alone(self):
        for key, value in [
            ("sister", "Aisha"),
            ("employer", "Junior's Sports Bar"),
            ("car", "2012 Honda Civic"),
            ("education", "second year automotive engineering at McMaster"),
        ]:
            self.assertFalse(looks_like_a_secret(key, value), (key, value))

    def test_a_secret_is_never_written(self):
        provider = returning(
            '[{"key": "api_key", "value": "tvly-dev-abcdef123456", "confidence": 0.9}]'
        )
        written = extract_facts(provider, self.memory, "my key is x", "noted")
        self.assertEqual(written, [])
        self.assertEqual(self.memory.facts(), [])


if __name__ == "__main__":
    unittest.main()
