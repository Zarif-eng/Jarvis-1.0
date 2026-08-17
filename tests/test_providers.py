"""Wire-format conversion tests.

These run without any SDK or credentials — they check the shape we hand to
each backend, which is where a silent protocol bug would otherwise sit until
the first live call.
"""

import json
import unittest
import urllib.error
from unittest import mock

from jarvis.cli import _looks_like_shell
from jarvis.providers.anthropic_provider import _to_anthropic
from jarvis.providers.base import ProviderError, ToolCall
from jarvis.providers.ollama_provider import OllamaProvider
from jarvis.providers.ollama_provider import _to_ollama


class ToAnthropicTest(unittest.TestCase):
    def test_plain_exchange(self):
        out = _to_anthropic(
            [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"}]
        )
        self.assertEqual(out[0], {"role": "user", "content": "hello"})
        self.assertEqual(out[1]["role"], "assistant")
        self.assertEqual(out[1]["content"], [{"type": "text", "text": "hi"}])

    def test_tool_call_becomes_tool_use_block(self):
        out = _to_anthropic(
            [
                {"role": "user", "content": "my sister is Aisha"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        ToolCall(id="tu_1", name="remember", arguments={"key": "sister"})
                    ],
                },
            ]
        )
        block = out[1]["content"][0]
        self.assertEqual(block["type"], "tool_use")
        self.assertEqual(block["id"], "tu_1")
        self.assertEqual(block["input"], {"key": "sister"})

    def test_empty_assistant_text_emits_no_text_block(self):
        # The API rejects empty text blocks.
        out = _to_anthropic(
            [
                {"role": "user", "content": "x"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [ToolCall(id="t", name="recall", arguments={})],
                },
            ]
        )
        self.assertTrue(all(b["type"] != "text" for b in out[1]["content"]))

    def test_parallel_tool_results_share_one_user_message(self):
        # Splitting these across messages trains the model out of parallel calls.
        out = _to_anthropic(
            [
                {"role": "user", "content": "x"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        ToolCall(id="a", name="recall", arguments={}),
                        ToolCall(id="b", name="list_facts", arguments={}),
                    ],
                },
                {"role": "tool", "tool_call_id": "a", "name": "recall", "content": "one"},
                {"role": "tool", "tool_call_id": "b", "name": "list_facts", "content": "two"},
            ]
        )
        results = [m for m in out if m["role"] == "user" and isinstance(m["content"], list)]
        self.assertEqual(len(results), 1)
        self.assertEqual(len(results[0]["content"]), 2)
        self.assertEqual([b["tool_use_id"] for b in results[0]["content"]], ["a", "b"])

    def test_error_flag_is_forwarded(self):
        out = _to_anthropic(
            [
                {"role": "user", "content": "x"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [ToolCall(id="a", name="forget", arguments={})],
                },
                {
                    "role": "tool",
                    "tool_call_id": "a",
                    "name": "forget",
                    "content": "no such fact",
                    "is_error": True,
                },
            ]
        )
        block = out[-1]["content"][0]
        self.assertTrue(block["is_error"])

    def test_first_message_is_always_user(self):
        out = _to_anthropic([{"role": "user", "content": "hello"}])
        self.assertEqual(out[0]["role"], "user")


class ToOllamaTest(unittest.TestCase):
    def test_tool_result_carries_the_tool_name(self):
        out = _to_ollama(
            [{"role": "tool", "tool_call_id": "a", "name": "recall", "content": "found"}]
        )
        self.assertEqual(out[0]["role"], "tool")
        self.assertEqual(out[0]["tool_name"], "recall")
        self.assertEqual(out[0]["content"], "found")

    def test_tool_calls_use_openai_function_shape(self):
        out = _to_ollama(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        ToolCall(id="x", name="remember", arguments={"key": "sister"})
                    ],
                }
            ]
        )
        fn = out[0]["tool_calls"][0]["function"]
        self.assertEqual(fn["name"], "remember")
        self.assertEqual(fn["arguments"], {"key": "sister"})


class ShellDetectionTest(unittest.TestCase):
    def test_flags_shell_commands(self):
        for line in [
            "cd ~/jarvis",
            "./.venv/bin/python smoke_test.py",
            "pip install anthropic",
            "~/jarvis/.venv/bin/python3 -m pip install --upgrade pip",
            "export ANTHROPIC_API_KEY=x",
        ]:
            self.assertTrue(_looks_like_shell(line), line)

    def test_leaves_ordinary_speech_alone(self):
        # A command word alone is not evidence — these are all things someone
        # might plausibly say out loud to an assistant.
        for line in [
            "who is my sister",
            "python is a good language, remind me to learn it",
            "cdt scan results came back",
            "git is confusing, explain rebasing",
            "export figures for the report",
            "cd rates are down this quarter",
            "ls",
        ]:
            self.assertFalse(_looks_like_shell(line), line)


if __name__ == "__main__":
    unittest.main()


class OllamaKeepAliveTest(unittest.TestCase):
    """Reloading the 14B costs ~10s, well outside the voice gate, and Ollama's
    own default unloads after 5m — which a conversation with gaps falls
    through. Sent per request so it needs no server-side configuration."""

    def payload_for(self, **kwargs):
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            raise urllib.error.URLError("stop here — the payload is what matters")

        provider = OllamaProvider(host="http://x", model="m", **kwargs)
        with mock.patch("urllib.request.urlopen", fake_urlopen):
            with self.assertRaises(ProviderError):
                provider.chat(system="s", messages=[{"role": "user", "content": "hi"}],
                              tools=[])
        return captured["payload"]

    def test_duration_strings_pass_through(self):
        self.assertEqual(self.payload_for(keep_alive="30m")["keep_alive"], "30m")

    def test_minus_one_is_sent_as_a_number(self):
        # Ollama rejects the string "-1"; only the number means "never unload".
        payload = self.payload_for(keep_alive="-1")
        self.assertEqual(payload["keep_alive"], -1)
        self.assertIsInstance(payload["keep_alive"], int)

    def test_absent_by_default_so_ollama_keeps_its_own(self):
        self.assertNotIn("keep_alive", self.payload_for())
        self.assertNotIn("keep_alive", self.payload_for(keep_alive=""))
