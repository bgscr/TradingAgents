from unittest import TestCase
from unittest.mock import Mock

from tradingagents.agents.utils.structured import invoke_structured_or_freetext


class StructuredFallbackLoggingTest(TestCase):
    def test_warning_omits_provider_message(self):
        sentinel = "SYNTHETIC_PROVIDER_PAYLOAD"
        structured, plain = Mock(), Mock()
        structured.invoke.side_effect = RuntimeError(sentinel)
        plain.invoke.return_value.content = "fallback"

        with self.assertLogs("tradingagents.agents.utils.structured", "WARNING") as logs:
            result = invoke_structured_or_freetext(structured, plain, "prompt", str, "Analyst")

        structured.invoke.assert_called_once_with("prompt")
        plain.invoke.assert_called_once_with("prompt")
        self.assertEqual(result, "fallback")
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn(sentinel, logs.output[0])
        self.assertIn("Analyst: structured-output invocation failed (RuntimeError)", logs.output[0])
        self.assertIn("retrying once as free text", logs.output[0])
