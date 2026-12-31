"""Offline personal Astra admission contracts, using only synthetic clients and clocks."""

import asyncio
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import copy
from dataclasses import FrozenInstanceError, replace
from threading import Barrier
from unittest.mock import Mock, patch

from tradingagents.analysis_budget import (
    AnalysisBudget,
    AnalysisBudgetStopped,
    active_budget,
    analysis_budget_scope,
    inspect_budget_config,
    transport_is_admitted,
    validate_budget_config,
)
from tradingagents.full_session_ledger import bind, finance
from tradingagents.personal_astra_budget import PersonalAstraBudget
from tradingagents.personal_astra_response import Contract
from tradingagents.personal_openai import BASE_URL, SOL
from tradingagents.personal_openai_profiles import ASTRA


def policy(**changes):
    config = {
        "personal_openai_astra": True,
        "llm_provider": "openai",
        "quick_think_llm": ASTRA.model,
        "deep_think_llm": ASTRA.model,
        "backend_url": BASE_URL,
        "personal_mode": "full",
        "data_usage_mode": "personal_research",
        "analysis_budget_enabled": True,
        "analysis_max_calls": 6,
        "analysis_timeout_seconds": 90,
        "analysis_disable_alpha_vantage": True,
        "analysis_allowed_data_vendors": ["tushare", "akshare"],
        "analysis_skip_optional_fundamentals": True,
        "market_history_mode": "current",
        "market_data_vendors": {"cn_a": {"core_stock_apis": "tushare"}},
        "mainland_capability_routing_mode": "legacy",
        "financial_cache_only": True,
        "tool_vendors": {
            "get_balance_sheet": "tushare",
            "get_income_statement": "tushare",
            "get_cashflow": "tushare",
        },
        "evidence_gate_mode": "enforce",
        "llm_max_retries": 0,
        "max_debate_rounds": 1,
        "max_risk_discuss_rounds": 1,
        "llm_max_output_tokens": 4096,
    }
    config.update(changes)
    return config


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.quick, self.deep = object(), object()
        self.wall, self.mono = 1010, 110
        self.contract = Contract(ASTRA.quick, 256)

    def budget(self, config=None, **overrides):
        options = {
            "quick_client": self.quick,
            "deep_client": self.deep,
            "session_max_calls": 8,
            "preparation_attempts": 2,
            "started": (1000, 100),
            "clock": lambda: self.mono,
            "wall_clock": lambda: self.wall,
        }
        options.update(overrides)
        return PersonalAstraBudget(policy() if config is None else config, **options)

    def claim(self, run):
        with run.operation(self.quick, self.contract) as op:
            permit = run.reserve(op, self.quick)
            run.consume(op, self.quick, self.contract, permit)
            return permit.ordinal

    def test_general_guard_still_denies_personal_and_generic_openai(self):
        for personal in (True, False):
            config = policy(personal_openai_astra=personal)
            issues = inspect_budget_config(config)
            self.assertIn(("llm_provider", "requires_deepseek"), issues)
            self.assertIn(("llm_max_output_tokens", "requires_deepseek"), issues)
            with self.assertRaises(ValueError), analysis_budget_scope(config):
                self.fail("unexpected transport scope")
        validate_budget_config(policy(personal_openai_astra=False, llm_provider="deepseek"))
        self.assertIsNone(active_budget())

    def test_route_is_explicit_exclusive_and_exact(self):
        for changes in (
            {"personal_openai_astra": False}, {"personal_openai_astra": 1},
            {"personal_openai_sol": True}, {"personal_openai_sol": None},
            {"personal_openai_astra": False, "personal_openai_sol": True,
             "quick_think_llm": SOL.model, "deep_think_llm": SOL.model},
            {"quick_think_llm": SOL.model}, {"deep_think_llm": SOL.model},
            {"llm_provider": "deepseek"}, {"data_usage_mode": "production"},
            {"personal_mode": "basic"}, {"backend_url": None},
            {"backend_url": BASE_URL + "/"}, {"backend_url": "http://api.openai.com/v1"},
            {"backend_url": "https://api.openai.com.invalid/v1"},
            {"backend_url": BASE_URL + "?private=marker"},
            {"analysis_budget_enabled": 1}, {"analysis_budget_enabled": False},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError) as error:
                self.budget(policy(**changes))
            self.assertNotIn("marker", str(error.exception))

    def test_existing_guards_cannot_be_disabled(self):
        for changes in (
            {"analysis_max_calls": True}, {"analysis_timeout_seconds": 0},
            {"analysis_session_deadline_epoch": 1200},
            {"analysis_session_deadline_epoch": float("nan"), "analysis_session_monotonic_deadline": 200},
            {"checkpoint_enabled": True}, {"checkpoint_data_dir": "/tmp/checkpoints"},
            {"llm_max_output_tokens": 4097}, {"llm_max_output_tokens": None},
            {"llm_max_retries": 1}, {"llm_max_retries": False},
            {"max_debate_rounds": 2}, {"max_risk_discuss_rounds": 2},
            {"openai_reasoning_effort": "high"}, {"deepseek_reasoning_effort": "high"},
            {"personal_flash_role_limits": True}, {"market_history_mode": "shadow"},
            {"mainland_capability_routing_mode": "other"}, {"financial_cache_only": False},
            {"tushare_financial_force_refresh": True}, {"market_history_current_force_refresh": True},
            {"bounded_moneyflow_enabled": True}, {"bounded_margin_date": "2026-01-01"},
            {"analysis_disable_alpha_vantage": False}, {"analysis_skip_optional_fundamentals": False},
            {"analysis_allowed_data_vendors": ["tushare", "fred"]}, {"tool_vendors": {}},
            {"evidence_gate_mode": "shadow"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.budget(policy(**changes))

    def test_core_source_must_be_explicitly_tushare(self):
        config = policy()
        del config["market_data_vendors"]
        with self.assertRaises(ValueError):
            self.budget(config)
        for markets in (None, [], {}, {"cn_a": []}, {"cn_a": {}}, {"cn_a": {"core_stock_apis": "akshare"}}):
            with self.subTest(markets=markets), self.assertRaises(ValueError):
                self.budget(policy(market_data_vendors=markets))

    def test_original_cap_and_remaining_quota_never_refilled_or_double_debited(self):
        for maximum, used, incoming, available in ((8, 2, 6, 6), (8, 2, 3, 3), (7, 2, 8, 5), (80, 58, 80, 2)):
            run = self.budget(policy(analysis_max_calls=incoming),
                              session_max_calls=maximum, preparation_attempts=used)
            for number in range(1, available + 1):
                self.assertEqual(self.claim(run), number)
            with self.assertRaisesRegex(AnalysisBudgetStopped, "call_limit_exceeded"):
                self.claim(run)
        for options in ({"preparation_attempts": 8}, {"preparation_attempts": -1},
                        {"preparation_attempts": False}, {"session_max_calls": 0},
                        {"started": (1000, None)}, {"quick_client": self.deep}, {"deep_client": None}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.budget(**options)

    def test_each_original_clock_stops_consumption_without_refund(self):
        for name, deadline in (("wall", 1090), ("mono", 190)):
            self.wall, self.mono = 1010, 110
            run = self.budget()
            with run.operation(self.quick, self.contract) as op:
                permit = run.reserve(op, self.quick)
                setattr(self, name, deadline)
                with self.assertRaisesRegex(AnalysisBudgetStopped, "deadline_exceeded"):
                    run.consume(op, self.quick, self.contract, permit)
            self.assertEqual(run._budget.receipt()["model_attempts"], 1)
            setattr(self, name, deadline - 1)
            with self.assertRaisesRegex(AnalysisBudgetStopped, "deadline_exceeded"):
                self.claim(run)

    def test_respects_shorter_paired_deadline_and_absolute_ceiling(self):
        tight = policy(analysis_session_deadline_epoch=1015, analysis_session_monotonic_deadline=120)
        for config, remaining in ((tight, 5), (policy(analysis_timeout_seconds=2000), 1190)):
            run = self.budget(config)
            with run.operation(self.quick, self.contract) as op:
                permit = run.reserve(op, self.quick)
                self.assertEqual(run.consume(op, self.quick, self.contract, permit), remaining)

    def test_local_admission_can_precede_owner_rejection(self):
        ledger = Mock()
        ledger.reserve.side_effect = AnalysisBudgetStopped("owner_closed")
        budget = AnalysisBudget(1, 60)
        with bind(ledger), self.assertRaisesRegex(AnalysisBudgetStopped, "owner_closed"):
            budget.admit("model")
        self.assertEqual(budget.receipt()["model_attempts"], 1)
        self.assertFalse(transport_is_admitted())

    def test_owner_and_financial_context_never_mix(self):
        ledger = Mock()
        with bind(ledger), self.assertRaises(AnalysisBudgetStopped):
            self.budget()
        run = self.budget()
        with run.operation(self.quick, self.contract) as op, bind(ledger), self.assertRaises(AnalysisBudgetStopped):
            run.reserve(op, self.quick)
        ledger.reserve.assert_not_called()
        self.assertEqual(run._budget.receipt()["model_attempts"], 0)
        run = self.budget()
        with run.operation(self.quick, self.contract) as op:
            permit = run.reserve(op, self.quick)
            token = finance.set(True)
            try:
                with self.assertRaises(AnalysisBudgetStopped):
                    run.consume(op, self.quick, self.contract, permit)
            finally:
                finance.reset(token)

    def test_rejection_after_local_charge_never_issues_a_permit(self):
        run = self.budget()
        charge = run._budget._admit_stage
        token = finance.set(False)

        def enter_finance(kind):
            remaining = charge(kind)
            finance.set(True)
            return remaining

        try:
            with run.operation(self.quick, self.contract) as op, patch.object(
                run._budget, "_admit_stage", enter_finance
            ), self.assertRaisesRegex(AnalysisBudgetStopped, "incompatible_astra_budget"):
                run.reserve(op, self.quick)
        finally:
            finance.reset(token)
        self.assertEqual(run._budget.receipt()["model_attempts"], 1)
        with self.assertRaisesRegex(AnalysisBudgetStopped, "incompatible_astra_budget"):
            self.claim(run)

    def test_client_identity_governs_foreground_contract(self):
        for client, contract in (
            (object(), self.contract), (self.deep, self.contract),
            (self.quick, Contract(ASTRA.deep, 256)), (self.quick, Contract(ASTRA.quick, 257)),
            (self.quick, replace(self.contract, background=True)),
            (self.quick, replace(self.contract, supervised_business=True)), (self.quick, None),
        ):
            run = self.budget(policy(llm_max_output_tokens=256))
            with self.assertRaises(AnalysisBudgetStopped), run.operation(client, contract):
                self.fail("unexpected operation")
            self.assertEqual(run._budget.receipt()["model_attempts"], 0)

    def test_wrong_client_cannot_reserve_on_an_existing_operation(self):
        run = self.budget()
        with run.operation(self.quick, self.contract) as op, self.assertRaises(AnalysisBudgetStopped):
            run.reserve(op, self.deep)
        self.assertEqual(run._budget.receipt()["model_attempts"], 0)

    def test_single_use_and_no_transport_authority(self):
        run = self.budget()
        deep = Contract(ASTRA.deep, 4096, required_calls=("synthetic_tool",))
        with run.operation(self.deep, deep) as op:
            permit = run.reserve(op, self.deep)
            self.assertEqual((permit.slot, permit.ordinal), ("deep", 1))
            self.assertIs(permit.contract, deep)
            self.assertNotIn("synthetic_tool", repr(permit))
            with self.assertRaises(FrozenInstanceError):
                permit.ordinal = 2
            self.assertEqual(run.consume(op, self.deep, deep, permit), 80)
            self.assertFalse(transport_is_admitted())
            self.assertIsNone(active_budget())
            with self.assertRaises(AnalysisBudgetStopped):
                run.consume(op, self.deep, deep, permit)

    def test_duplicate_issue_and_wrong_bindings_stop_the_run(self):
        for change in ("duplicate", "operation", "client", "contract", "copy", "other_run", "closed"):
            run = self.budget()
            with self.subTest(change=change), run.operation(self.quick, self.contract) as op:
                permit = run.reserve(op, self.quick)
                if change == "closed":
                    run.close()
                with self.assertRaises(AnalysisBudgetStopped):
                    if change == "duplicate":
                        run.reserve(op, self.quick)
                    else:
                        target = self.budget() if change == "other_run" else run
                        target.consume(
                            object() if change == "operation" else op,
                            self.deep if change == "client" else self.quick,
                            replace(self.contract) if change == "contract" else self.contract,
                            replace(permit) if change == "copy" else permit,
                        )
                self.assertEqual(run._budget.receipt()["model_attempts"], 1)

    def test_cannot_clone_the_run_or_reuse_its_closed_state(self):
        run = self.budget()
        with self.assertRaises(TypeError):
            copy(run)
        run.close()
        with self.assertRaises(AnalysisBudgetStopped):
            self.claim(run)

    def test_nested_same_slot_operations_cannot_exchange_permits(self):
        run = self.budget()
        with run.operation(self.quick, self.contract) as outer:
            first = run.reserve(outer, self.quick)
            with run.operation(self.quick, self.contract) as inner:
                second = run.reserve(inner, self.quick)
                self.assertNotEqual(first.ordinal, second.ordinal)
                with self.assertRaises(AnalysisBudgetStopped):
                    run.consume(inner, self.quick, self.contract, first)

    def test_contract_snapshot_survives_out_of_band_mutation(self):
        run = self.budget()
        with run.operation(self.quick, self.contract) as op:
            permit = run.reserve(op, self.quick)
            object.__setattr__(self.contract, "limit", 4096)
            with self.assertRaises(AnalysisBudgetStopped):
                run.consume(op, self.quick, self.contract, permit)

    def test_checkpoint_cannot_be_attached_after_issue(self):
        run = self.budget()
        with run.operation(self.quick, self.contract) as op:
            permit = run.reserve(op, self.quick)
            run._budget._journal = object()
            with self.assertRaisesRegex(AnalysisBudgetStopped, "incompatible_astra_budget"):
                run.consume(op, self.quick, self.contract, permit)

    def test_abandoned_reservation_stays_spent_and_copied_context_expires(self):
        run = self.budget()
        with run.operation(self.quick, self.contract) as op:
            permit = run.reserve(op, self.quick)
            saved = copy_context()
        run._budget.admit("data")
        self.assertEqual(self.claim(run), 2)
        self.assertEqual(run._budget.receipt()["admitted_attempts"], 3)
        with self.assertRaises(AnalysisBudgetStopped):
            saved.run(run.consume, op, self.quick, self.contract, permit)

    def test_copied_context_cannot_move_permit_to_another_thread(self):
        run = self.budget()
        with run.operation(self.quick, self.contract) as op, ThreadPoolExecutor(1) as pool:
            permit = run.reserve(op, self.quick)
            attempt = pool.submit(copy_context().run, run.consume, op, self.quick, self.contract, permit)
            with self.assertRaises(AnalysisBudgetStopped):
                attempt.result()

    def test_inherited_async_context_cannot_authorize_child_task(self):
        async def attempt():
            run = self.budget()
            self.assertEqual(self.claim(run), 1)
            with run.operation(self.quick, self.contract) as op:
                permit = run.reserve(op, self.quick)

                async def child():
                    run.consume(op, self.quick, self.contract, permit)

                with self.assertRaises(AnalysisBudgetStopped):
                    await asyncio.create_task(child())

        asyncio.run(attempt())

    def test_simultaneous_operations_have_distinct_ordinals(self):
        run = self.budget()
        barrier = Barrier(4)

        def attempt():
            with run.operation(self.quick, self.contract) as op:
                barrier.wait(timeout=5)
                permit = run.reserve(op, self.quick)
                barrier.wait(timeout=5)
                run.consume(op, self.quick, self.contract, permit)
                return permit.ordinal

        with ThreadPoolExecutor(4) as pool:
            futures = [pool.submit(attempt) for _ in range(4)]
            self.assertEqual(sorted(future.result() for future in futures), [1, 2, 3, 4])
