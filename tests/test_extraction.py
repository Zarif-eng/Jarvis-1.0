import tempfile
import threading
import unittest
from pathlib import Path

from jarvis.extraction import (
    MAX_INFERRED_CONFIDENCE,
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


if __name__ == "__main__":
    unittest.main()
