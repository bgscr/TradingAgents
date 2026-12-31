"""Offline reservations for personal Astra Full. No transport or launcher integration."""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from itertools import count

from .analysis_budget import (
    PERSONAL_STANDARD_OUTPUT_TOKENS,
    AnalysisBudget,
    AnalysisBudgetStopped,
    _inspect_budget_config,
    _valid_timeout,
    active_budget,
    coerce_output_token_limit,
)
from .full_session_ledger import finance, owner
from .personal_astra_response import Contract
from .personal_openai import bound_route, selected_profile
from .personal_openai_profiles import ASTRA, requested

# Same ceilings as the personal preparation session and non-Flash graph.
_MAX_CALLS = 60
_MAX_SECONDS = 1200


def _budget(config, session_max_calls, preparation_attempts, started, clock, wall_clock):
    config = dict(config)
    if not requested(config) or selected_profile(config) is not ASTRA or not bound_route(config):
        raise ValueError("personal_openai_configuration_required")
    markets = config.get("market_data_vendors")
    mainland = markets.get("cn_a") if type(markets) is dict else None
    if (
        type(mainland) is not dict or mainland.get("core_stock_apis") != "tushare"
        or config.get("analysis_budget_enabled") is not True
        or config.get("checkpoint_enabled", False) is not False
        or config.get("checkpoint_data_dir") is not None
        or config.get("personal_flash_role_limits", False) is not False
        or config.get("openai_reasoning_effort") is not None
        or config.get("financial_cache_only") is not True
        or config.get("market_history_current_force_refresh", False) is not False
        or config.get("tushare_financial_force_refresh", False) is not False
        or config.get("bounded_moneyflow_enabled", False) is not False
        or config.get("bounded_margin_date") is not None
        or config.get("evidence_gate_mode") != "enforce"
        or config.get("analysis_disable_alpha_vantage") is not True
        or config.get("analysis_skip_optional_fundamentals") is not True
        or any(
            type(config.get(key)) is not int or config[key] != value
            for key, value in (("llm_max_retries", 0), ("max_debate_rounds", 1), ("max_risk_discuss_rounds", 1))
        )
        or _inspect_budget_config(config, personal_astra=True)
    ):
        raise ValueError("invalid_personal_astra_policy")

    vendors = config.get("analysis_allowed_data_vendors")
    limit = coerce_output_token_limit(config.get("llm_max_output_tokens"))
    calls = config.get("analysis_max_calls")
    seconds = config.get("analysis_timeout_seconds")
    if (
        not vendors or "tushare" not in vendors or set(vendors) - {"tushare", "akshare"}
        or limit is None or limit > PERSONAL_STANDARD_OUTPUT_TOKENS
        or type(calls) is not int or type(seconds) is not int
        or type(session_max_calls) is not int or session_max_calls < 1
        or type(preparation_attempts) is not int or preparation_attempts < 0
        or type(started) is not tuple or len(started) != 2
        or not all(_valid_timeout(value) for value in started)
    ):
        raise ValueError("invalid_personal_astra_limits")

    # The launcher may already have subtracted preparation from analysis_max_calls.
    remaining = min(calls, min(session_max_calls, _MAX_CALLS) - preparation_attempts)
    if remaining < 1:
        raise ValueError("personal_attempt_limit")
    duration = min(seconds, _MAX_SECONDS)
    wall, monotonic = (start + duration for start in started)
    return AnalysisBudget(
        remaining, duration, clock=clock, wall_clock=wall_clock,
        session_deadline_epoch=min(wall, config.get("analysis_session_deadline_epoch") or wall),
        session_monotonic_deadline=min(
            monotonic, config.get("analysis_session_monotonic_deadline") or monotonic
        ),
        max_output_tokens=limit, disable_alpha_vantage=True,
        allowed_data_vendors=vendors, skip_optional_fundamentals=True,
    )


@dataclass(frozen=True, slots=True, eq=False)
class AstraPermit:
    """Run-local reservation identity. Neither issue nor consumption asserts delivery."""

    ordinal: int
    slot: str
    contract: Contract = field(repr=False)


def _task():
    try:
        return asyncio.current_task()
    except RuntimeError:  # Synchronous client outside a running loop.
        return None


@dataclass(slots=True, eq=False)
class _Binding:
    run: PersonalAstraBudget
    client: object
    slot: str
    contract: Contract
    expected: Contract
    operation: object = field(default_factory=object)
    thread: threading.Thread = field(default_factory=threading.current_thread)
    task: asyncio.Task | None = field(default_factory=_task)
    ordinal: int | None = None
    permit: AstraPermit | None = None
    closed: bool = False


_CURRENT: ContextVar[_Binding | None] = ContextVar("personal_astra_operation", default=None)


class PersonalAstraBudget:
    """One prepared run. The trusted caller supplies distinct client identities up front.

    Scope one operation around the entire logical call, including SDK callbacks.
    This object never installs a process budget or sets the transport admission flag.
    """

    def __init__(self, config, *, quick_client, deep_client, session_max_calls,
                 preparation_attempts, started, clock=time.monotonic, wall_clock=time.time):
        if quick_client is None or deep_client is None or quick_client is deep_client:
            raise ValueError("distinct_astra_clients_required")
        self._quick = quick_client
        self._deep = deep_client
        self._budget = _budget(config, session_max_calls, preparation_attempts, started, clock, wall_clock)
        self._ordinals = count(1)
        self._closed = False
        self._check()

    def __copy__(self):
        raise TypeError("personal_astra_budget_is_run_bound")

    def _check(self):
        budget = self._budget
        if (budget._checkpoint_required or budget._journal is not None
                or budget._persisted or budget._checkpoint_finished):
            # stop() would write into a foreign checkpoint journal.
            self._closed = True
            raise AnalysisBudgetStopped("incompatible_astra_budget")
        if self._closed:
            budget.stop("inactive_transport")
        if (owner() is not None or finance.get() is not False
                or active_budget() is not None or budget._preparing):
            budget.stop("incompatible_astra_budget")
        return budget.check()

    def close(self):
        with self._budget._lock:
            self._closed = True

    def _slot(self, client):
        if client is self._quick:
            return "quick"
        if client is self._deep:
            return "deep"
        self._budget.stop("uncovered_model_transport")

    @contextmanager
    def operation(self, client, contract: Contract):
        """Bind a trusted foreground expectation before any request is serialized."""
        with self._budget._lock:
            self._check()
            slot = self._slot(client)
            if (
                type(contract) is not Contract
                or type(contract.effort) is not str or contract.effort != ASTRA.effort(slot)
                or contract.background is not False or contract.supervised_business is not False
                or type(contract.limit) is not int or not 0 < contract.limit <= self._budget.max_output_tokens
            ):
                self._budget.stop("invalid_astra_contract")
            binding = _Binding(self, client, slot, contract, replace(contract))
            token = _CURRENT.set(binding)
        try:
            yield binding.operation
        finally:
            with self._budget._lock:
                binding.closed = True
                _CURRENT.reset(token)

    def _binding(self, operation, client):
        binding = _CURRENT.get()
        if (
            binding is None or binding.closed or binding.run is not self
            or binding.operation is not operation or binding.client is not client
            or binding.thread is not threading.current_thread() or binding.task is not _task()
            or binding.contract != binding.expected
            or binding.contract.background is not False or binding.contract.supervised_business is not False
            or type(binding.contract.limit) is not int or type(binding.contract.effort) is not str
        ):
            self._budget.stop("invalid_astra_operation")
        return binding

    def reserve(self, operation, client) -> AstraPermit:
        """Charge once, under the shared model/data lock. Never infer an ID from totals."""
        with self._budget._lock:
            self._check()
            binding = self._binding(operation, client)
            if binding.permit is not None:
                self._budget.stop("duplicate_astra_reservation")
            # Personal runs exclude the separate Full ledger. Its reserve() can
            # reject after a local increment, so never enter the mixed path.
            self._budget._admit_stage("model")
            self._check()
            binding.ordinal = next(self._ordinals)
            binding.permit = AstraPermit(binding.ordinal, binding.slot, binding.contract)
            return binding.permit

    def consume(self, operation, client, contract: Contract, permit: AstraPermit) -> float:
        """Invalidate the reservation and return remaining time. No request is sent."""
        with self._budget._lock:
            remaining = self._check()
            binding = self._binding(operation, client)
            if (
                type(permit) is not AstraPermit or permit is not binding.permit
                or type(permit.ordinal) is not int or permit.ordinal != binding.ordinal
                or type(permit.slot) is not str or permit.slot != binding.slot
                or permit.contract is not binding.contract or contract is not binding.contract
            ):
                self._budget.stop("invalid_astra_permit")
            binding.closed = True
            return remaining
