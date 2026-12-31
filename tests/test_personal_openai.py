"""Offline route and receipt contracts. All observations are synthetic."""

import json
import unittest
from dataclasses import asdict, replace
from typing import get_args

from tradingagents.llm_clients.personal_transport import AstraReceipt, astra_receipt
from tradingagents.personal_astra_response import COUNT_LIMIT, Contract, SafeUsage
from tradingagents.personal_openai import (
    BASE_URL,
    LIMIT_STOP_REASONS,
    SOL,
    OpenAILimitTag,
    bound_route,
    limit_reason,
    limit_tag,
    selected_profile,
)
from tradingagents.personal_openai_profiles import ASTRA

MARKER = "SyntheticPrivateValue"
EXPECT = Contract(ASTRA.quick, 256)


def route(mode="astra", model=ASTRA.model):
    return {
        "personal_openai_" + mode: True,
        "quick_think_llm": model,
        "deep_think_llm": model,
        "data_usage_mode": "personal_research",
        "personal_mode": "full",
        "llm_provider": "openai",
        "backend_url": "https://api.openai.com/v1",
    }


class RouteTests(unittest.TestCase):
    def test_explicit_matching_profiles(self):
        self.assertEqual(SOL.model, "gpt-6.2-sol")
        self.assertEqual(SOL.effort(None), "medium")
        for mode, profile in (("sol", SOL), ("astra", ASTRA)):
            config = route(mode, profile.model)
            self.assertIs(selected_profile(config), profile)
            self.assertTrue(bound_route(config))
            self.assertEqual(config, route(mode, profile.model))

    def test_selection_never_inferred_or_coerced(self):
        for value in (False, 1, "true", None, [], {}):
            config = dict(route(), personal_openai_astra=value)
            with self.assertRaises(ValueError):
                selected_profile(config)
            self.assertFalse(bound_route(config))
        self.assertFalse(bound_route(dict(route(), personal_openai_sol=True)))
        self.assertFalse(bound_route(route("sol", ASTRA.model)))
        self.assertFalse(bound_route(route("astra", SOL.model)))

    def test_each_binding_is_required(self):
        for key in route():
            config = route()
            del config[key]
            self.assertFalse(bound_route(config))
            self.assertFalse(bound_route({**config, key: MARKER}))

    def test_only_the_exact_official_https_base_is_accepted(self):
        for url in (
            "http://api.openai.com/v1", "api.openai.com/v1", "https://example.org/v1",
            "https://api.openai.com.example.org/v1", "https://api.openai.com@example.org/v1",
            "https://user@api.openai.com/v1", "https://api.openai.com:443/v1",
            "https://api.openai.com/other/../v1", BASE_URL + "/", BASE_URL + "?query",
            BASE_URL + "#fragment", BASE_URL + "\n", None, [], True,
        ):
            with self.subTest(url=url):
                self.assertFalse(bound_route(dict(route(), backend_url=url)))


class LimitTests(unittest.TestCase):
    def test_named_limits_refine_quota_but_conflicts_remain_unknown(self):
        specific = (
            "api_key_spend_limit_exceeded", "project_spend_limit_exceeded",
            "organization_spend_limit_exceeded", "organization_usage_limit_exceeded",
            "credit_balance_exhausted",
        )
        for tag in specific:
            self.assertEqual(limit_reason(tag, "insufficient_quota"), "openai_" + tag)
            self.assertEqual(limit_reason("rate_limit_error", tag), "openai_limit_unknown")
        self.assertEqual(limit_reason(*specific[:2]), "openai_limit_unknown")
        self.assertEqual(limit_reason("insufficient_quota", None), "openai_insufficient_quota")
        self.assertEqual(limit_reason("requests", "rate_limit_error"), "openai_rate_limited")
        self.assertEqual(limit_reason("tokens", "rate_limit_exceeded"), "openai_rate_limited")
        self.assertEqual(limit_reason("insufficient_quota", "rate_limit_error"), "openai_limit_unknown")

    def test_all_pairs_are_symmetric_and_closed(self):
        values = (*get_args(OpenAILimitTag), None, False, 1, MARKER, [], {})
        for code in values:
            for kind in values:
                result = limit_reason(code, kind)
                self.assertIn(result, LIMIT_STOP_REASONS)
                self.assertEqual(result, limit_reason(kind, code))
        for unknown in (MARKER, [], {}, False):
            self.assertEqual(limit_tag(unknown), "unknown")
            self.assertEqual(limit_reason(unknown, "tokens"), "openai_limit_unknown")


def synthetic_body(**changes):
    doc = {
        "id": "resp_" + MARKER, "object": "response", "model": ASTRA.model,
        "service_tier": ASTRA.service_tier, "status": "completed", "store": False,
        "background": False, "reasoning": {"effort": EXPECT.effort},
        "prompt_cache_options": {"mode": "explicit"},
        "output": [{"type": "message", "content": [{"type": "output_text", "text": MARKER}]}],
        "usage": {
            "input_tokens": 1025, "output_tokens": 10, "total_tokens": 1035,
            "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 3},
        },
    }
    return json.dumps({**doc, **changes}).encode()


class ReceiptTests(unittest.TestCase):
    def test_completed_envelope_retains_only_closed_diagnostics(self):
        row = astra_receipt(200, synthetic_body(), EXPECT)
        self.assertEqual(row.http_status, 200)
        self.assertIsNone(row.limit_reason)
        self.assertEqual(row.assessment.status, "complete")
        self.assertEqual(row.assessment.provider_status, "completed")
        self.assertEqual(row.assessment.usage, SafeUsage(1025, 10, 1035, 3, 0, 0))
        self.assertNotIn(MARKER, json.dumps(asdict(row)))

    def test_http_200_does_not_override_contract_or_invent_counts(self):
        body = synthetic_body(store=True, status=MARKER, usage={
            "input_tokens": False, "output_tokens": -1, "total_tokens": COUNT_LIMIT,
            "input_tokens_details": {"cached_tokens": 0}, "private": MARKER,
        })
        row = astra_receipt(200, body, EXPECT)
        self.assertEqual(row.assessment.status, "conflict")
        self.assertIn("store", row.assessment.conflicts)
        self.assertIsNone(row.assessment.provider_status)
        self.assertEqual(row.assessment.usage, SafeUsage(None, None, None, None, 0, None))
        self.assertNotIn(MARKER, json.dumps(asdict(row)))

    def test_missing_or_malformed_body(self):
        self.assertEqual(astra_receipt(200, None, EXPECT), AstraReceipt(200))
        for body in (b"", b"{", b'{"status":"failed","status":"completed"}'):
            assessment = astra_receipt(200, body, EXPECT).assessment
            self.assertEqual(assessment.status, "unknown")
            self.assertIsNone(assessment.usage)

    def test_only_429_uses_structured_limit_tags(self):
        body = json.dumps({"error": {
            "code": "rate_limit_exceeded", "type": "tokens", "message": MARKER,
        }}).encode()
        self.assertEqual(astra_receipt(429, body, EXPECT),
                         AstraReceipt(429, limit_reason="openai_rate_limited"))
        for status in (100, 201, 302, 401, 500, 599):
            self.assertEqual(astra_receipt(status, body, EXPECT), AstraReceipt(status))
        for body in (
            None, b"[]", b"null", b"{", b'{"error":{"message":"insufficient_quota"}}',
            b'{"error":{"code":"rate_limit_error","code":"insufficient_quota"}}',
            b'{"error":{"type":[],"code":{}}}', b'{"error":{"code":"rate_limit_error","x":NaN}}',
        ):
            self.assertEqual(astra_receipt(429, body, EXPECT),
                             AstraReceipt(429, limit_reason="openai_limit_unknown"))

    def test_missing_or_invalid_status_cannot_attest_to_delivery(self):
        for status in (None, False, 99, 600, "200", 200.0, {}, []):
            self.assertEqual(astra_receipt(status, synthetic_body(), EXPECT), AstraReceipt(None))

    def test_foreground_contract_required(self):
        for contract in (None, replace(EXPECT, background=True)):
            with self.assertRaisesRegex(ValueError, "^foreground_astra_contract_required$"):
                astra_receipt(200, synthetic_body(), contract)
