"""Tests for Brain.generate_response behaviour."""
import unittest
from unittest.mock import MagicMock, patch

import config


def _make_brain_with_mock_llm(llm_mock):
    """Return a Brain instance whose internal llm is replaced by *llm_mock*."""
    from modules import brain as brain_mod
    with patch.object(brain_mod, "LLM_AVAILABLE", True):
        with patch.object(brain_mod.Brain, "check_connection", return_value=True):
            b = brain_mod.Brain()
            b.llm = llm_mock
    return b


class TestGenerateResponseStopTokens(unittest.TestCase):
    """Ensure generate_response does not include '\\n' in stop tokens."""

    def _captured_stop_tokens(self):
        """Run generate_response and return the stop list passed to self.llm."""
        llm_mock = MagicMock()
        llm_mock.create_chat_completion.return_value = {
            "choices": [{"message": {"content": "Line one.\nLine two.\nLine three."}}]
        }

        brain = _make_brain_with_mock_llm(llm_mock)
        brain.generate_response("Hello")

        _args, kwargs = llm_mock.create_chat_completion.call_args
        return kwargs.get("stop")

    def test_newline_not_in_stop_tokens(self):
        stop = self._captured_stop_tokens()
        self.assertIsNone(stop, "stop should be None by default so Ollama uses native model stop tokens")


class TestSystemPromptNotBrief(unittest.TestCase):
    """Ensure the bot system prompt defines persona instructions."""

    def test_system_prompt_contains_persona(self):
        prompt_lower = config.SYSTEM_PROMPT.lower()
        self.assertIn("obama", prompt_lower)
        self.assertTrue("hovimestari" in prompt_lower or "butler" in prompt_lower)



class TestShutupKeywords(unittest.TestCase):
    """Ensure SHUTUP_KEYWORDS is defined in config."""

    def test_shutup_keywords_exist(self):
        self.assertTrue(
            hasattr(config, 'SHUTUP_KEYWORDS'),
            "config must define SHUTUP_KEYWORDS"
        )
        self.assertIsInstance(config.SHUTUP_KEYWORDS, list)
        self.assertGreater(len(config.SHUTUP_KEYWORDS), 0)

    def test_shutup_keywords_contains_shut_up(self):
        self.assertIn("shut up", config.SHUTUP_KEYWORDS)


class TestOllamaRequestHandling(unittest.TestCase):
    """Ensure Brain sends proper Ollama payloads, cleans think tags, and protects history."""

    def test_ollama_payload_includes_sampling_and_think_buffer(self):
        brain = _make_brain_with_mock_llm(True)
        with patch.object(config, "OLLAMA_THINK", ""):
            with patch.object(config, "LLM_DISABLE_THINKING", False):
                with patch.object(config, "OLLAMA_THINK_BUFFER", 1024):
                    payload = brain._build_ollama_payload(
                        messages=[{"role": "user", "content": "hi"}],
                        max_tokens=512,
                    )
        self.assertNotIn("think", payload)
        opts = payload["options"]
        self.assertEqual(opts["num_predict"], 1536)
        self.assertGreaterEqual(opts["num_ctx"], 4096)
        self.assertIn("repeat_penalty", opts)
        self.assertIn("repeat_last_n", opts)
        self.assertIn("top_p", opts)
        self.assertIn("top_k", opts)

    def test_ollama_payload_disable_thinking_sets_think_false(self):
        brain = _make_brain_with_mock_llm(True)
        payload = brain._build_ollama_payload(
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=400,
            disable_thinking=True,
        )
        self.assertIs(payload.get("think"), False)
        self.assertEqual(payload["options"]["num_predict"], 400)

    def test_ollama_400_retries_without_think_param(self):
        brain = _make_brain_with_mock_llm(True)
        bad_resp = MagicMock(status_code=400)
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {"message": {"content": "Hello there!"}}
        brain.session = MagicMock()
        brain.session.post.side_effect = [bad_resp, ok_resp]

        out = brain._chat_completion(
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=100,
            disable_thinking=True,
        )
        self.assertEqual(out["choices"][0]["message"]["content"], "Hello there!")
        self.assertEqual(brain.session.post.call_count, 2)
        first_payload = brain.session.post.call_args_list[0].kwargs["json"]
        second_payload = brain.session.post.call_args_list[1].kwargs["json"]
        self.assertIs(first_payload.get("think"), False)
        self.assertNotIn("think", second_payload)
        self.assertFalse(brain._think_param_supported)

    def test_strip_thinking_handles_blocks_and_stray_close_tag(self):
        from modules.brain import strip_thinking
        self.assertEqual(
            strip_thinking("<think>internal thoughts</think>Hello sir."),
            "Hello sir.",
        )
        # Stray </think> emitted by LFM3 under think=false must not duplicate output
        self.assertEqual(
            strip_thinking("Draft answer.</think>Final clean answer."),
            "Final clean answer.",
        )
        self.assertEqual(
            strip_thinking("Only answer.</think>"),
            "Only answer.",
        )

    def test_empty_and_error_responses_do_not_pollute_history(self):
        llm_mock = MagicMock()
        llm_mock.create_chat_completion.return_value = {
            "choices": [{"message": {"content": ""}}]
        }
        brain = _make_brain_with_mock_llm(llm_mock)
        brain.memory_enabled = True
        brain.reset_memory()

        res = brain.generate_response("Hello")
        self.assertEqual(res, "")
        self.assertEqual(brain.history, [])

        brain._update_history("Hello", "Thinking error: timeout")
        self.assertEqual(brain.history, [])

        brain._update_history("Hello", "Good evening, sir.")
        self.assertEqual(len(brain.history), 2)

    def test_stream_cleans_stray_think_and_skips_empty_history(self):
        brain = _make_brain_with_mock_llm(True)
        brain.memory_enabled = True
        brain.reset_memory()
        mock_resp = MagicMock(status_code=200)
        mock_resp.iter_lines.return_value = [
            b'{"message":{"content":"Repeat draft"}}',
            b'{"message":{"content":"</think>"}}',
            b'{"message":{"content":"Clean reply."}}',
        ]
        brain.session = MagicMock()
        brain.session.post.return_value = mock_resp

        result = "".join(brain.generate_response_stream("User Joe says: hi"))
        self.assertEqual(result, "Clean reply.")
        self.assertEqual(len(brain.history), 2)
        self.assertEqual(brain.history[1]["content"], "Clean reply.")

    def test_parse_recommendation_inline_headers_and_trailing_notes(self):
        brain = _make_brain_with_mock_llm(True)
        raw = (
            "[INTENT] GENRE_MOOD\n"
            "[VIBE] Laid-back acoustic rock.\n"
            "[RECOMMENDATIONS]\n"
            "1. Fleet Foxes - Helplessness Blues\n"
            "2. Bon Iver - Holocene\n\n"
            "Note: Here is a revised list:\n"
            "1. Fake - Extra\n"
        )
        intent, vibe, recs = brain.parse_recommendation_output(raw)
        self.assertEqual(intent, "GENRE_MOOD")
        self.assertEqual(vibe, "Laid-back acoustic rock.")
        self.assertEqual(recs, ["Fleet Foxes - Helplessness Blues", "Bon Iver - Holocene"])


if __name__ == "__main__":
    unittest.main()
