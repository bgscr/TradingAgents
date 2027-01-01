"""Synthetic responses only. No provider SDK, requests, credentials or report files."""

import json
import unittest
from dataclasses import FrozenInstanceError, asdict, replace

from tradingagents.personal_astra_response import Contract, SafeUsage, assess
from tradingagents.personal_openai_profiles import ASTRA

QUICK = Contract(ASTRA.quick, 256)
SENSITIVE = "PrivateSyntheticMarker"
RID = "resp_" + SENSITIVE


def envelope(inputs=1025):
    return {
        "id": RID,
        "object": "response",
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": SENSITIVE}]}],
        "model": ASTRA.model,
        "service_tier": ASTRA.service_tier,
        "store": False,
        "background": False,
        "reasoning": {"effort": ASTRA.quick},
        "prompt_cache_options": {"mode": "explicit"},
        "usage": {
            "input_tokens": inputs,
            "output_tokens": 17,
            "total_tokens": inputs + 17,
            "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 15},
        },
    }


def classify(doc, contract=QUICK, lookup=None):
    return assess(json.dumps(doc).encode(), contract, lookup)


def tool_call(**changes):
    return {
        "type": "function_call",
        "status": "completed",
        "call_id": SENSITIVE,
        "name": "first",
        "arguments": "{}",
        **changes,
    }


class ResponseTests(unittest.TestCase):
    def test_complete_body_is_only_an_envelope_decision(self):
        result = classify(envelope())
        self.assertEqual((result.provider_status, result.status), ("completed", "complete"))
        self.assertEqual(result.reasons, ())
        self.assertEqual(result.usage, SafeUsage(1025, 17, 1042, 15, 0, 0))
        self.assertEqual(
            set(asdict(result)), {"status", "conflicts", "unknowns", "provider_status", "usage"}
        )
        with self.assertRaises(FrozenInstanceError):
            result.usage.total_tokens = 0

    def test_short_input_boundary_is_unknown_not_conflict(self):
        for inputs in (1, 1023, 1024):
            with self.subTest(inputs=inputs):
                result = classify(envelope(inputs))
                self.assertEqual(result.status, "unknown")
                self.assertEqual(result.unknowns, ("usage_counts",))
                self.assertEqual(result.conflicts, ())
        self.assertEqual(classify(envelope(1025)).status, "complete")

    def test_body_cannot_enable_supervised_business_exception(self):
        doc = envelope(32)
        doc["supervised_business"] = True
        self.assertEqual(classify(doc).status, "unknown")
        trusted = replace(QUICK, supervised_business=True)
        self.assertEqual(classify(doc, trusted).status, "complete")
        doc["store"] = True
        self.assertEqual(classify(doc, trusted).status, "conflict")

    def test_conflict_preserves_unknowns_and_partial_usage(self):
        doc = envelope(32)
        doc["service_tier"] = "priority"
        doc["usage"]["input_tokens_details"]["cache_write_tokens"] = 1
        result = classify(doc)
        self.assertEqual(result.status, "conflict")
        self.assertEqual(result.provider_status, "completed")
        self.assertEqual(result.conflicts, ("service_tier", "cache_write_tokens"))
        self.assertEqual(result.unknowns, ("usage_counts",))
        self.assertEqual(result.reasons, result.conflicts + result.unknowns)
        self.assertEqual(result.usage.cache_write_tokens, 1)

    def test_explicit_mismatch(self):
        for key, value, reason in (
            ("stream", True, "stream"),
            ("model", "different", "model"),
            ("store", True, "store"),
            ("background", True, "background"),
            ("object", "other", "object"),
            ("refusal", SENSITIVE, "refusal"),
            ("reasoning", {"effort": ASTRA.deep}, "effort"),
            ("completion_window", "2h", "completion_window"),
            ("background_options", {"completion_window": "2h"}, "background_options"),
        ):
            with self.subTest(field=key):
                self.assertEqual(classify({**envelope(), key: value}).conflicts, (reason,))
        deep = replace(QUICK, effort=ASTRA.deep)
        self.assertEqual(classify(envelope(), deep).conflicts, ("effort",))

    def test_missing_or_ambiguous_properties_remain_unknown(self):
        for field, value, reason in (
            ("model", ASTRA.model + "-2026-12-31", "model"),
            ("store", 0, "store"),
            ("service_tier", None, "service_tier"),
            ("previous_response_id", None, "previous_response_id"),
            ("conversation", None, "conversation"),
            ("prompt_cache_key", None, "prompt_cache_key"),
            ("prompt_cache_retention", None, "prompt_cache_retention"),
            ("prompt_cache_options", None, "options"),
            ("reasoning", None, "effort"),
            ("id", "invalid", "id"),
            ("output", [], "completion"),
        ):
            with self.subTest(field=field):
                result = classify({**envelope(), field: value})
                self.assertEqual(result.status, "unknown")
                self.assertIn(reason, result.unknowns)

    def test_cache_policy(self):
        for field, value, status in (
            ("mode", "implicit", "conflict"),
            ("ttl", "12h", "conflict"),
            ("ttl", "30m", "unknown"),
            ("prewarm", True, "conflict"),
            ("comparison_response_id", RID, "conflict"),
        ):
            with self.subTest(field=field, value=value):
                doc = envelope()
                doc["prompt_cache_options"][field] = value
                result = classify(doc)
                self.assertEqual(result.status, status)
                self.assertIn(field, result.reasons)

    def test_cache_details_remain_strict(self):
        for key in ("cached_tokens", "cache_write_tokens"):
            doc = envelope()
            details = doc["usage"]["input_tokens_details"]
            details[key] = 1
            self.assertEqual(classify(doc).conflicts, (key,))
            del details[key]
            result = classify(doc)
            self.assertEqual(result.unknowns, (key,))
            self.assertIsNone(getattr(result.usage, key))
        doc = envelope()
        doc["usage"]["input_tokens_details"]["cache_write_tokens_details"] = {
            "ttl_30m_tokens": 0, "ttl_12h_tokens": 0
        }
        self.assertEqual(classify(doc).unknowns, ("usage_shape",))

    def test_inconsistent_usage_never_fabricates_counts(self):
        for value in (True, -1, 1.5, 1_000_000, None, SENSITIVE):
            with self.subTest(kind=type(value).__name__):
                doc = envelope()
                doc["usage"]["total_tokens"] = value
                doc["usage"]["output_tokens_details"]["reasoning_tokens"] = value
                result = classify(doc)
                self.assertIn("usage_counts", result.unknowns)
                self.assertIsNone(result.usage.total_tokens)
                self.assertIsNone(result.usage.reasoning_tokens)
                self.assertEqual(result.usage.input_tokens, 1025)
        self.assertIn("usage_counts", classify(envelope(), replace(QUICK, limit=16)).unknowns)
        self.assertIsNone(classify({**envelope(), "usage": None}).usage)
        doc = envelope()
        doc["usage"]["total_tokens"] = 20
        self.assertEqual(classify(doc).unknowns, ("usage_counts",))

    def test_reasoning_count_is_checked_independently(self):
        for value in (True, -1, 1.5, 18, 1_000_000, SENSITIVE):
            with self.subTest(value=value):
                doc = envelope()
                doc["usage"]["output_tokens_details"]["reasoning_tokens"] = value
                result = classify(doc)
                self.assertEqual((result.status, result.unknowns), ("unknown", ("usage_counts",)))
                self.assertEqual(result.usage.total_tokens, 1042)
        for value in (None, 0, 17):
            doc = envelope()
            doc["usage"]["output_tokens_details"]["reasoning_tokens"] = value
            result = classify(doc)
            self.assertEqual(result.status, "complete")
            self.assertEqual(result.usage.reasoning_tokens, value)

    def test_unknown_provider_status_and_private_content_are_not_echoed(self):
        doc = envelope()
        doc.update(status=SENSITIVE, error={"message": SENSITIVE}, refusal=SENSITIVE)
        doc["metadata"] = {"cache_" + SENSITIVE: {"value": SENSITIVE}}
        doc["prompt_cache_options"][SENSITIVE] = SENSITIVE
        doc["usage"]["input_tokens_details"]["cached_tokens"] = SENSITIVE
        result = classify(doc)
        self.assertIsNone(result.provider_status)
        self.assertIn("unexpected_state", result.conflicts)
        self.assertIn("options_shape", result.unknowns)
        self.assertNotIn(SENSITIVE, json.dumps(asdict(result)))
        self.assertNotIn(SENSITIVE, repr(result))

    def test_completed_is_distinct_from_pending_and_failed(self):
        for status in ("failed", "incomplete", "cancelled"):
            result = classify({**envelope(), "status": status})
            self.assertEqual(result.provider_status, status)
            self.assertEqual(result.status, "unknown")
        background = replace(QUICK, background=True)
        waiting = dict(envelope(), background=True, status="queued", output=[], usage=None)
        self.assertEqual(classify(waiting, background).status, "pending")
        self.assertIn("pending_shape", classify(dict(waiting, output=[{}]), background).unknowns)
        self.assertEqual(classify(waiting).status, "conflict")
        path = b"/v1/responses/" + RID.encode()
        self.assertEqual(classify(waiting, background, path).status, "pending")
        self.assertIn("lookup_id", classify(waiting, background, path + b"x").conflicts)

    def test_malformed_and_duplicate_json_are_rejected_without_leaks(self):
        for raw in (
            b"\xff", b"[]", b"null", b"{", b'{"a":NaN}', b'{"a":Infinity}',
            b'{"status":"completed","status":"failed"}',
            b'{"usage":{"input_tokens":0,"input_tokens":1}}',
            b"[" * 1500 + b"]" * 1500,
        ):
            result = assess(raw, QUICK)
            self.assertEqual(result.unknowns, ("invalid_json",))
            self.assertIsNone(result.usage)
            self.assertIsNone(result.provider_status)

    def test_required_function_calls_remain_bound(self):
        required = replace(QUICK, required_calls=("first", "second"))
        calls = [
            dict(type="function_call", status="completed", call_id=name, name=name, arguments="{}")
            for name in required.required_calls
        ]
        doc = dict(envelope(), output=calls)
        self.assertEqual(classify(doc, required).status, "complete")
        for modified in (
            {"call_id": "first"}, {"arguments": "[]"}, {"name": "other"}, {"status": "incomplete"}
        ):
            doc["output"] = [calls[0], {**calls[1], **modified}]
            self.assertIn("tool_envelope", classify(doc, required).unknowns)
        encrypted = dict(type="reasoning", id=RID, summary=[], encrypted_content=SENSITIVE)
        doc["output"] = [encrypted, *calls]
        self.assertEqual(classify(doc, required).status, "complete")
        encrypted["summary"] = [SENSITIVE]
        self.assertIn("tool_envelope", classify(doc, required).unknowns)

    def test_nested_arguments_do_not_erase_storage_conflict(self):
        required = replace(QUICK, required_calls=("first",))
        doc = dict(envelope(), store=True, output=[tool_call(arguments="{" + SENSITIVE)])
        result = classify(doc, required)
        self.assertEqual(result.status, "conflict")
        self.assertEqual(result.conflicts, ("store",))
        self.assertEqual(result.unknowns, ("tool_envelope",))
        self.assertEqual(result.usage, SafeUsage(1025, 17, 1042, 15, 0, 0))
        self.assertNotIn(SENSITIVE, json.dumps(asdict(result)))

    def test_unhashable_tool_name_does_not_erase_tier_or_usage_checks(self):
        required = replace(QUICK, required_calls=("first",))
        doc = dict(envelope(32), service_tier="priority", output=[tool_call(name=[SENSITIVE])])
        result = classify(doc, required)
        self.assertEqual(result.status, "conflict")
        self.assertEqual(result.conflicts, ("service_tier",))
        self.assertEqual(result.unknowns, ("tool_envelope", "usage_counts"))
        self.assertEqual(result.usage.input_tokens, 32)
        self.assertNotIn(SENSITIVE, repr(result))

    def test_malformed_tool_alone_cannot_pass_or_expose_private_content(self):
        required = replace(QUICK, required_calls=("first",))
        for changes in (
            {"arguments": "{"}, {"arguments": '{"a":1,"a":2}'}, {"arguments": '{"x":NaN}'},
            {"arguments": "[" * 1500 + "]" * 1500}, {"arguments": {SENSITIVE: 1}},
            {"name": [SENSITIVE]}, {"name": {SENSITIVE: 1}}, {"name": " "},
            {"call_id": [SENSITIVE]}, {"call_id": " "},
        ):
            with self.subTest(field=next(iter(changes))):
                result = classify(dict(envelope(), output=[tool_call(**changes)]), required)
                self.assertEqual((result.status, result.conflicts), ("unknown", ()))
                self.assertEqual(result.unknowns, ("tool_envelope",))
                self.assertEqual(result.provider_status, "completed")
                self.assertEqual(result.usage.total_tokens, 1042)
                self.assertNotIn(SENSITIVE, json.dumps(asdict(result)))

    def test_valid_arguments_are_accepted_without_echoing_their_content(self):
        required = replace(QUICK, required_calls=("first",))
        call = tool_call(arguments=json.dumps({"field": SENSITIVE}))
        result = classify(dict(envelope(), output=[call]), required)
        self.assertEqual((result.status, result.reasons), ("complete", ()))
        self.assertNotIn(SENSITIVE, repr(result))

    def test_expected_settings_must_be_unambiguous(self):
        for changes in (
            {"limit": True}, {"limit": 0}, {"limit": 12_289}, {"effort": "unknown"},
            {"background": 1}, {"supervised_business": "yes"}, {"required_calls": ("a", "a")},
        ):
            with self.assertRaises(ValueError):
                replace(QUICK, **changes)
