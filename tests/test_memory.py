import tempfile
import unittest
from pathlib import Path

from jarvis.memory import Memory


class MemoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "jarvis.db"
        self.memory = Memory(self.path)

    def tearDown(self):
        self.memory.close()
        self.tmp.cleanup()

    def test_remember_and_recall(self):
        fact = self.memory.remember("sister", "Aisha", attrs={"phone": "+14165550142"})
        self.assertEqual(fact.key, "sister")
        self.assertEqual(fact.value, "Aisha")
        self.assertEqual(fact.source, "explicit")

        hits = self.memory.recall("sister")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].value, "Aisha")

    def test_recall_searches_values_and_attrs(self):
        self.memory.remember("sister", "Aisha", attrs={"phone": "+14165550142"})
        self.assertEqual(len(self.memory.recall("aisha")), 1)
        self.assertEqual(len(self.memory.recall("4165550142")), 1)
        self.assertEqual(len(self.memory.recall("nothing here")), 0)

    def test_keys_and_values_are_normalised(self):
        fact = self.memory.remember("  Sister  ", "  Aisha  ")
        self.assertEqual(fact.key, "sister")
        self.assertEqual(fact.value, "Aisha")

    def test_repeat_remember_updates_rather_than_duplicates(self):
        first = self.memory.remember("sister", "Aisha")
        second = self.memory.remember("sister", "Aisha", attrs={"city": "Milton"})
        self.assertEqual(first.id, second.id)
        self.assertEqual(len(self.memory.facts()), 1)
        self.assertEqual(second.attrs["city"], "Milton")

    def test_two_values_for_one_key_both_survive(self):
        # Two sisters is a real case; the store must not collapse them.
        self.memory.remember("sister", "Aisha")
        self.memory.remember("sister", "Mariam")
        self.assertEqual(len(self.memory.recall("sister")), 2)

    def test_inference_does_not_downgrade_an_explicit_fact(self):
        self.memory.remember("sister", "Aisha", source="explicit", confidence=1.0)
        again = self.memory.remember("sister", "Aisha", source="inferred", confidence=0.4)
        self.assertEqual(again.source, "explicit")
        self.assertEqual(again.confidence, 1.0)

    def test_inferred_facts_are_marked_in_the_prompt(self):
        self.memory.remember("employer", "Junior's", source="inferred", confidence=0.55)
        self.assertIn("inferred", self.memory.prompt_block())

    def test_covers_catches_restatements_of_a_known_fact(self):
        # These are the exact duplicates qwen3:8b produced from one sentence.
        self.memory.remember("sister", "Aisha", attrs={"phone": "+14165550142"})
        self.assertTrue(self.memory.covers("Aisha"))
        self.assertTrue(self.memory.covers("aisha"))
        self.assertTrue(self.memory.covers("+1 416 555 0142"))  # differs only in spacing
        self.assertTrue(self.memory.covers("+14165550142"))

    def test_covers_matches_a_fragment_of_a_longer_fact(self):
        self.memory.remember("education", "second year of automotive engineering at McMaster")
        self.assertTrue(self.memory.covers("automotive engineering"))
        self.assertTrue(self.memory.covers("McMaster"))

    def test_covers_catches_a_fuller_restatement_of_a_known_fact(self):
        # qwen3:14b stored "automotive engineering" via the tool, then the
        # extractor offered the longer form of the same fact.
        self.memory.remember("student", "automotive engineering")
        self.assertTrue(
            self.memory.covers("second year of automotive engineering at McMaster")
        )

    def test_covers_lets_genuinely_new_facts_through(self):
        self.memory.remember("sister", "Aisha")
        self.assertFalse(self.memory.covers("Mariam"))
        self.assertFalse(self.memory.covers("Junior's Sports Bar"))

    def test_covers_ignores_short_values_for_substring_matching(self):
        # A two-character value would otherwise collide with almost anything.
        self.memory.remember("employer", "Junior's")
        self.assertFalse(self.memory.covers("un"))

    def test_covers_treats_empty_as_already_known(self):
        self.assertTrue(self.memory.covers(""))
        self.assertTrue(self.memory.covers(None))

    def test_forget_soft_deletes(self):
        fact = self.memory.remember("sister", "Aisha")
        self.assertTrue(self.memory.forget(fact.id))
        self.assertEqual(self.memory.facts(), [])
        self.assertFalse(self.memory.forget(fact.id))

        # Soft delete frees the unique key, so the fact can be re-added.
        again = self.memory.remember("sister", "Aisha")
        self.assertNotEqual(again.id, fact.id)

    def test_rejects_empty_and_bad_input(self):
        with self.assertRaises(ValueError):
            self.memory.remember("", "Aisha")
        with self.assertRaises(ValueError):
            self.memory.remember("sister", "   ")
        with self.assertRaises(ValueError):
            self.memory.remember("sister", "Aisha", source="guessed")

    def test_conversation_log_and_search(self):
        self.memory.log("s1", "user", "Remind me about the CATIA engine project")
        self.memory.log("s1", "assistant", "Noted.")
        self.assertEqual(len(self.memory.history("s1")), 2)

        hits = self.memory.search_history("catia")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["role"], "user")

    def test_several_connections_can_open_the_same_file(self):
        # The background extractor opens its own connection, and eventually
        # the coordinator and its workers will too.
        others = [Memory(self.path) for _ in range(4)]
        try:
            self.memory.remember("sister", "Aisha")
            for other in others:
                self.assertEqual(len(other.recall("sister")), 1)
            others[0].remember("employer", "Junior's")
            self.assertEqual(len(self.memory.facts()), 2)
        finally:
            for other in others:
                other.close()

    def test_facts_survive_a_restart(self):
        self.memory.remember("sister", "Aisha", attrs={"phone": "+14165550142"})
        self.memory.close()

        reopened = Memory(self.path)
        try:
            hits = reopened.recall("sister")
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0].value, "Aisha")
            self.assertEqual(hits[0].attrs["phone"], "+14165550142")
        finally:
            reopened.close()
            self.memory = Memory(self.path)  # so tearDown has something to close


if __name__ == "__main__":
    unittest.main()
