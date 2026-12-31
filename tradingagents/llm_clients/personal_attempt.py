"""Private foreground attempt boundary for the personal Astra pilot.

Only a trusted adapter may bind the two owners and their zero-argument sends.
No URL, request options, process hooks or network permission are supplied here.
"""

from __future__ import annotations

import asyncio
import inspect
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, replace
from threading import current_thread
from urllib.parse import urlsplit
from weakref import ref

from tradingagents.analysis_budget import AnalysisBudgetStopped
from tradingagents.personal_astra_budget import PersonalAstraBudget, _task
from tradingagents.personal_astra_response import Contract
from tradingagents.personal_openai import BASE_URL, limit_reason
from tradingagents.personal_openai_profiles import ASTRA
from tradingagents.run_telemetry import ModelTransportAttempt, RunTelemetryLedger

from .personal_transport import AstraReceipt, astra_receipt


@dataclass(frozen=True, slots=True)
class AstraAttempt:
    """A charged reservation may never reach the physical boundary."""

    ordinal: int
    slot: str
    logical_call_id: str | None = None
    attempt_ordinal: int | None = None
    receipt: AstraReceipt | None = None
    settled: bool = False


def _decision(receipt):
    status = receipt.http_status
    if status == 200 and receipt.assessment is not None:
        if receipt.assessment.status == "complete":
            return None
        if receipt.assessment.status == "conflict":
            return "astra_contract_conflict"
        return "astra_contract_unknown"
    if status == 429:
        return receipt.limit_reason
    return "astra_http_status"


@dataclass(slots=True, repr=False)
class _Exchange:
    ordinal: int
    expected: Contract
    started: float
    failure: str | None = "SendFailed"
    reason: str | None = "astra_transport_failure"


_SENDING = object()


def _bound_senders(client):
    """Only accept exact bound owner methods with the expected call shape."""
    for name, asynchronous in (("send", False), ("asend", True)):
        method = getattr(client, name, None)
        if (not inspect.ismethod(method) or method.__self__ is not client
                or inspect.iscoroutinefunction(method) is not asynchronous
                or inspect.isgeneratorfunction(method) or inspect.isasyncgenfunction(method)):
            raise ValueError("invalid_astra_sender")
        try:
            inspect.signature(method).bind()
        except (TypeError, ValueError):
            raise ValueError("invalid_astra_sender") from None
        yield method


class _AstraAttempts:
    """One run, one ledger. Capture the two send methods at client registration."""

    def __init__(self, config, *, quick_client, deep_client, **budget_options):
        self._run = PersonalAstraBudget(
            config, quick_client=quick_client, deep_client=deep_client, **budget_options
        )
        self._senders = {
            "quick": tuple(_bound_senders(quick_client)),
            "deep": tuple(_bound_senders(deep_client)),
        }
        self._mode = ContextVar("astra_send_mode", default=None)
        self._active = {}
        self._ledger = RunTelemetryLedger()
        self._events: dict[int, AstraAttempt] = {}
        self._responses: list[ref] = []

    def __copy__(self):
        raise TypeError("personal_astra_attempts_are_run_bound")

    def snapshot(self):
        with self._run._budget._lock:
            return deepcopy((tuple(self._events.values()), self._ledger.finalize().model_transport))

    def _reject_reentry(self, operation=None):
        with self._run._budget._lock:
            # A saved context can restore the old mode, even on a new worker.
            if (self._mode.get() is _SENDING or (current_thread(), _task()) in self._active
                    or any(op is operation for op in self._active.values())):
                self._run.close()
                raise AnalysisBudgetStopped("nested_astra_send")

    @contextmanager
    def operation(self, client, *, limit, required_calls=(), asynchronous=False):
        self._reject_reentry()
        if type(asynchronous) is not bool:
            raise ValueError("invalid_astra_mode")
        run = self._run
        with run._budget._lock:
            run._check()
            slot = run._slot(client)
            contract = Contract(ASTRA.effort(slot), limit, required_calls=required_calls)
        with run.operation(client, contract) as operation:
            token = self._mode.set(asynchronous)
            try:
                yield operation
            finally:
                self._mode.reset(token)

    def reserve(self, operation, client):
        self._reject_reentry(operation)
        with self._run._budget._lock:
            permit = self._run.reserve(operation, client)
            self._events[permit.ordinal] = AstraAttempt(permit.ordinal, permit.slot)
            return permit

    def _start(self, operation, client, permit, asynchronous):
        run = self._run
        budget = run._budget
        self._reject_reentry(operation)
        with budget._lock:
            run._check()
            if self._mode.get() is not asynchronous:
                budget.stop("invalid_astra_mode")
            binding = run._binding(operation, client)
            run.consume(operation, client, binding.contract, permit)
            ordinal = binding.ordinal
            event = self._events[ordinal]
            sender = self._senders[binding.slot][asynchronous]
            call_id = None
            try:
                call_id = self._ledger.begin_model_transport_call()
                started = budget._clock()
                run._check()
                index = self._ledger.begin_model_transport_attempt(call_id)
                if index != 0:
                    budget.stop("invalid_astra_attempt")
                self._events[ordinal] = replace(
                    event, logical_call_id=call_id, attempt_ordinal=index
                )
            except BaseException as exc:
                run.close()
                if call_id is not None:
                    with suppress(BaseException):
                        self._ledger.finish_model_transport_call(call_id)
                if not isinstance(exc, Exception):
                    raise
                raise AnalysisBudgetStopped("astra_telemetry_failure") from None
            return sender, _Exchange(ordinal, binding.expected, started)

    def _claim(self, exchange, response):
        # Compare identities only. Never retain response bytes or close another
        # in-flight call's object when an adapter returns a stale response.
        with self._run._budget._lock:
            if any(previous() is response for previous in self._responses):
                exchange.failure = "ReusedResponse"
                exchange.reason = "reused_astra_response"
                raise ValueError("reused_astra_response")
            try:
                self._responses.append(ref(response))
            except TypeError:
                return False
            return True

    def _headers(self, exchange, response, tracked):
        exchange.failure = "ReadFailed"
        ordinal = exchange.ordinal
        status = response.status_code
        if type(status) is not int or not 100 <= status <= 599:
            status = None
        with self._run._budget._lock:
            receipt = AstraReceipt(status, limit_reason=limit_reason(None, None) if status == 429 else None)
            self._events[ordinal] = replace(self._events[ordinal], receipt=receipt)
        if not tracked:
            exchange.failure = "InvalidResponse"
            exchange.reason = "invalid_astra_response"
            return False
        if status is None or 300 <= status < 400:
            exchange.failure = "InvalidStatus" if status is None else "RedirectBlocked"
            exchange.reason = "astra_http_status" if status is None else "model_redirect_forbidden"
            return False
        return True

    def _body(self, exchange, body):
        if type(body) is not bytes:
            return
        ordinal = exchange.ordinal
        with self._run._budget._lock:
            event = self._events[ordinal]
        receipt = astra_receipt(event.receipt.http_status, body, exchange.expected)
        with self._run._budget._lock:
            self._events[ordinal] = replace(event, receipt=receipt)
        exchange.failure = None
        exchange.reason = _decision(receipt)

    def _settle(self, exchange):
        ordinal, failure = exchange.ordinal, exchange.failure
        budget = self._run._budget
        with budget._lock:
            event = self._events[ordinal]
            if event.settled:
                return
            if event.receipt is None:
                event = self._events[ordinal] = replace(event, receipt=AstraReceipt(None))
            status = event.receipt.http_status
            if failure is not None:
                disposition = "terminal_transport_failure"
            elif status >= 400:
                disposition = "status_failure"
            else:
                disposition = "success"
            attempt = ModelTransportAttempt(
                logical_call_id=event.logical_call_id, attempt_ordinal=event.attempt_ordinal,
                configured_max_retries=0, provider_family="openai", model_id=ASTRA.model,
                endpoint_host=urlsplit(BASE_URL).hostname,
                elapsed_seconds=max(0.0, budget._clock() - exchange.started),
                disposition=disposition, http_status=status,
                exception_class=failure,
                exception_family="transport" if failure else None,
            )
            if failure:
                self._ledger.record_model_transport_failure(attempt)
            else:
                self._ledger.record_model_transport_response(attempt)
            # The general ledger defers failure accounting until finish().
            self._ledger.finish_model_transport_call(event.logical_call_id)
            self._events[ordinal] = replace(event, settled=True)

    def _finish(self, exchange):
        try:
            self._settle(exchange)
        except BaseException as exc:
            self._run.close()
            if not isinstance(exc, Exception):
                raise
            raise AnalysisBudgetStopped("astra_telemetry_failure") from None
        try:
            self._run._check()
            if exchange.reason is not None:
                self._run._budget.stop(exchange.reason)
        except AnalysisBudgetStopped as stop:
            raise stop from None

    @contextmanager
    def _sending(self, operation, client, permit, *, asynchronous):
        owner = current_thread(), _task()
        with self._run._budget._lock:
            sender, exchange = self._start(operation, client, permit, asynchronous)
            self._active[owner] = operation
        token = self._mode.set(_SENDING)
        try:
            try:
                yield sender, exchange
            except Exception:
                # Drop dynamic SDK errors before emitting the fixed stop reason.
                exchange.reason = exchange.reason or "astra_transport_failure"
            except BaseException as exc:
                if isinstance(exc, asyncio.CancelledError) and exchange.failure is not None:
                    exchange.failure = "Cancelled"
                self._run.close()
                # Preserve the control signal even if the ledger itself fails.
                with suppress(BaseException):
                    self._settle(exchange)
                raise
            with self._run._budget._lock:
                self._finish(exchange)
        finally:
            self._mode.reset(token)
            with self._run._budget._lock:
                del self._active[owner]

    def send(self, operation, client, permit):
        with self._sending(operation, client, permit, asynchronous=False) as (send, exchange):
            response = send()
            tracked = self._claim(exchange, response)
            try:
                if self._headers(exchange, response, tracked):
                    self._body(exchange, response.read())
            except BaseException:
                with suppress(BaseException):
                    response.close()
                raise
            response.close()
        return response

    async def asend(self, operation, client, permit):
        with self._sending(operation, client, permit, asynchronous=True) as (send, exchange):
            response = await send()
            tracked = self._claim(exchange, response)
            try:
                if self._headers(exchange, response, tracked):
                    self._body(exchange, await response.aread())
            except BaseException:
                with suppress(BaseException):
                    await response.aclose()
                raise
            await response.aclose()
        return response
