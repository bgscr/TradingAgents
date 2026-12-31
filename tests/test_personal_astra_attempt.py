"""Synthetic send boundaries only. No SDK, HTTP client, or launch authority."""

import asyncio
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import asdict, replace
from functools import partial
from unittest.mock import patch

from tests.test_personal_astra_budget import policy
from tests.test_personal_openai import MARKER, synthetic_body
from tradingagents.analysis_budget import AnalysisBudgetStopped, active_budget, transport_is_admitted
from tradingagents.llm_clients.personal_attempt import _AstraAttempts
from tradingagents.personal_openai_profiles import ASTRA


class Interrupted(BaseException):
    pass


class Response:
    def __init__(self, status=200, body=None, *, read=None, close=None):
        self.status_code = status
        self.headers = {"x-request-id": MARKER}
        self.body = synthetic_body() if body is None else body
        self.on_read = read
        self.on_close = close
        self.reads = self.closes = 0

    def read(self):
        self.reads += 1
        if self.on_read:
            self.on_read()
        return self.body

    async def aread(self):
        return self.read()

    def close(self):
        self.closes += 1
        if self.on_close:
            self.on_close()

    async def aclose(self):
        self.close()


class Sender:
    def __init__(self):
        self.calls = []
        self.reply = Response

    def send(self):
        self.calls.append("sync")
        return self.reply()

    async def asend(self):
        self.calls.append("async")
        return self.reply()


def fail(exc):
    def raise_it():
        raise exc
    return raise_it


class AttemptTests(unittest.TestCase):
    def prepare(self, quick=None):
        self.quick, self.deep = quick or Sender(), Sender()
        self.now = 110
        self.run = _AstraAttempts(
            policy(), quick_client=self.quick, deep_client=self.deep,
            session_max_calls=8, preparation_attempts=2, started=(1000, 100),
            clock=lambda: self.now, wall_clock=lambda: self.now + 900,
        )
        self.budget = self.run._run._budget

    def invoke(self, asynchronous=False, client=None):
        client = client or self.quick
        if asynchronous:
            async def execute():
                with self.run.operation(client, limit=256, asynchronous=True) as op:
                    permit = self.run.reserve(op, client)
                    return await self.run.asend(op, client, permit)
            return asyncio.run(execute())
        with self.run.operation(client, limit=256) as op:
            return self.run.send(op, client, self.run.reserve(op, client))

    def settled(self, status, disposition):
        events, physical = self.run.snapshot()
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertTrue(event.settled)
        self.assertEqual(physical.summary.physical_attempts, 1)
        self.assertEqual(physical.summary.retries_observed, 0)
        attempt, = physical.attempts
        self.assertEqual((event.logical_call_id, event.attempt_ordinal), (attempt.logical_call_id, 0))
        self.assertEqual((attempt.disposition, attempt.http_status), (disposition, status))
        self.assertIsNone(attempt.provider_request_id)
        self.assertEqual(event.receipt.http_status, status)
        for item in (repr(events), json.dumps(asdict(event)), physical.model_dump_json()):
            self.assertNotIn(MARKER, item)
        return event.receipt

    def test_prebound_sends_observe_start_then_status_then_complete_body(self):
        def observe_start():
            event, = self.run.snapshot()[0]
            self.assertEqual((event.ordinal, event.attempt_ordinal), (1, 0))
            self.assertIsNone(event.receipt)
            self.assertFalse(event.settled)
            self.assertIsNone(active_budget())
            self.assertFalse(transport_is_admitted())
            return Response(read=observe_read)

        def observe_read():
            event, = self.run.snapshot()[0]
            self.assertEqual(event.receipt.http_status, 200)
            self.assertIsNone(event.receipt.assessment)
            self.assertFalse(event.settled)

        for asynchronous in (False, True):
            self.prepare()
            self.quick.reply = observe_start
            self.quick.send = self.quick.asend = fail(AssertionError("replaced sender"))
            response = self.invoke(asynchronous)
            self.assertEqual((response.reads, response.closes), (1, 1))
            self.assertEqual(self.quick.calls, ["async" if asynchronous else "sync"])
            self.assertEqual(self.budget.receipt()["model_attempts"], 1)
            receipt = self.settled(200, "success")
            self.assertEqual(receipt.assessment.status, "complete")
            self.assertEqual(receipt.assessment.usage.cached_tokens, 0)

    def test_no_physical_record_for_expired_or_abandoned_reservations(self):
        self.prepare()
        for expire in (False, True):
            with self.run.operation(self.quick, limit=256) as op:
                permit = self.run.reserve(op, self.quick)
                if expire:
                    self.now = 190
                    with self.assertRaisesRegex(AnalysisBudgetStopped, "deadline_exceeded"):
                        self.run.send(op, self.quick, permit)
        events, physical = self.run.snapshot()
        self.assertEqual(self.budget.receipt()["model_attempts"], 2)
        self.assertEqual([e.ordinal for e in events], [1, 2])
        for event in events:
            self.assertIsNone(event.logical_call_id)
            self.assertIsNone(event.attempt_ordinal)
            self.assertIsNone(event.receipt)
        self.assertEqual(physical.summary.physical_attempts, 0)
        self.assertFalse(self.quick.calls)

    def test_http_failures_settle_before_stop_without_follow_or_retry(self):
        for asynchronous in (False, True):
            for status, reason in (
                (301, "model_redirect_forbidden"), (307, "model_redirect_forbidden"),
                (401, "astra_http_status"), (503, "astra_http_status"),
                (429, "openai_insufficient_quota"), (201, "astra_http_status"),
            ):
                self.prepare()
                response = Response(status, json.dumps({"error": {
                    "code": "insufficient_quota", "message": MARKER,
                }}).encode())
                self.quick.reply = lambda response=response: response
                observed = []
                original = self.budget.stop
                def stop(code, observed=observed, original=original):
                    observed.append(self.run.snapshot())
                    original(code)
                with patch.object(self.budget, "stop", stop), self.assertRaisesRegex(
                    AnalysisBudgetStopped, reason
                ):
                    self.invoke(asynchronous)
                self.assertEqual(len(observed), 1)
                self.assertEqual(observed[0], self.run.snapshot())
                self.assertEqual(len(self.quick.calls), 1)
                redirect = 300 <= status < 400
                self.assertEqual((response.reads, response.closes), (int(not redirect), 1))
                kind = "status_failure" if status >= 400 else "success"
                receipt = self.settled(status, "terminal_transport_failure" if redirect else kind)
                self.assertIsNone(receipt.assessment)
                self.assertEqual(receipt.limit_reason, reason if status == 429 else None)

    def test_contract_conflict_and_invalid_body_preserve_transport_and_unknown_counts(self):
        body = synthetic_body(store=True, usage={"input_tokens": False, "input_tokens_details": {"cached_tokens": 0}})
        for asynchronous in (False, True):
            for data, expected in ((body, "conflict"), (b"", "unknown")):
                self.prepare()
                self.quick.reply = lambda data=data: Response(body=data)
                with self.assertRaisesRegex(AnalysisBudgetStopped, "astra_contract_" + expected):
                    self.invoke(asynchronous)
                assessment = self.settled(200, "success").assessment
                self.assertEqual(assessment.status, expected)
                if expected == "conflict":
                    self.assertIsNone(assessment.usage.input_tokens)
                    self.assertIsNone(assessment.usage.total_tokens)
                    self.assertEqual(assessment.usage.cached_tokens, 0)
                else:
                    self.assertIsNone(assessment.usage)

    def test_transport_and_body_failures_never_erase_observed_status(self):
        for asynchronous in (False, True):
            for status in (None, 200, 429, 503):
                for error in (ValueError(MARKER), Interrupted(MARKER), asyncio.CancelledError()):
                    self.prepare()
                    if status is None:
                        self.quick.reply = fail(error)
                    else:
                        self.quick.reply = lambda status=status, error=error: Response(
                            status, read=fail(error), close=fail(RuntimeError(MARKER))
                        )
                    ordinary = isinstance(error, Exception)
                    with self.assertRaises(AnalysisBudgetStopped if ordinary else type(error)) as caught:
                        self.invoke(asynchronous)
                    if ordinary:
                        self.assertNotIn(MARKER, str(caught.exception))
                    else:
                        self.assertIs(caught.exception, error)
                    receipt = self.settled(status, "terminal_transport_failure")
                    self.assertIsNone(receipt.assessment)
                    if status == 429:
                        self.assertEqual(receipt.limit_reason, "openai_limit_unknown")
                    self.assertEqual(len(self.quick.calls), 1)
                    with self.assertRaises(AnalysisBudgetStopped):
                        self.invoke(asynchronous)
                    self.assertEqual(len(self.quick.calls), 1)

    def test_return_deadline_is_checked_after_both_records_are_visible(self):
        for asynchronous in (False, True):
            self.prepare()
            self.quick.reply = lambda: Response(read=lambda: setattr(self, "now", 190))
            observed = []
            original = self.budget.stop
            def stop(code, observed=observed, original=original):
                observed.append(self.run.snapshot())
                original(code)
            with patch.object(self.budget, "stop", stop), self.assertRaisesRegex(
                AnalysisBudgetStopped, "deadline_exceeded"
            ):
                self.invoke(asynchronous)
            self.assertEqual(observed, [self.run.snapshot()])
            self.assertEqual(self.settled(200, "success").assessment.usage.input_tokens, 1025)

    def test_client_operation_and_permit_fields_cannot_be_swapped(self):
        for change in ("operation", "client", "copy", "slot", "ordinal", "contract"):
            self.prepare()
            with self.run.operation(self.quick, limit=256) as op:
                first = self.run.reserve(op, self.quick)
                with self.run.operation(self.quick, limit=256) as inner:
                    second = self.run.reserve(inner, self.quick)
                    if change == "slot":
                        object.__setattr__(second, "slot", "deep")
                    if change == "ordinal":
                        object.__setattr__(second, "ordinal", 1)
                    if change == "contract":
                        object.__setattr__(second, "contract", replace(second.contract))
                    with self.assertRaises(AnalysisBudgetStopped):
                        self.run.send(inner, self.deep if change == "client" else self.quick,
                                      first if change == "operation" else replace(second) if change == "copy" else second)
            self.assertFalse(self.quick.calls or self.deep.calls)
            self.assertEqual(self.run.snapshot()[1].summary.physical_attempts, 0)

    def test_one_operation_cannot_send_twice(self):
        self.prepare()
        with self.run.operation(self.quick, limit=256) as op:
            permit = self.run.reserve(op, self.quick)
            self.run.send(op, self.quick, permit)
            with self.assertRaises(AnalysisBudgetStopped):
                self.run.send(op, self.quick, permit)
        self.assertEqual(len(self.quick.calls), 1)
        self.settled(200, "success")

    def test_same_client_reverse_order_does_not_use_last_reservation(self):
        async def run():
            started, unblock = asyncio.Event(), asyncio.Event()
            class Interleaved(Sender):
                async def asend(self):
                    if not started.is_set():
                        started.set()
                        await asyncio.wait_for(unblock.wait(), 2)
                        return Response()
                    unblock.set()
                    return Response(body=synthetic_body(usage={
                        "input_tokens": 2048, "output_tokens": 2, "total_tokens": 2050,
                        "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
                    }))
            self.prepare(Interleaved())
            async def one():
                with self.run.operation(self.quick, limit=256, asynchronous=True) as op:
                    await self.run.asend(op, self.quick, self.run.reserve(op, self.quick))
            first = asyncio.create_task(one())
            await asyncio.wait_for(started.wait(), 2)
            await one()
            await first
        asyncio.run(run())
        events, physical = self.run.snapshot()
        self.assertEqual([e.receipt.assessment.usage.input_tokens for e in events], [1025, 2048])
        self.assertEqual([e.logical_call_id for e in events], [a.logical_call_id for a in reversed(physical.attempts)])
        self.assertEqual(physical.summary.physical_attempts, 2)

    def test_snapshot_is_detached_from_private_state(self):
        self.prepare()
        with self.run.operation(self.deep, limit=256) as op:
            permit = self.run.reserve(op, self.deep)
            object.__setattr__(self.run.snapshot()[0][0], "ordinal", 9)
            self.deep.reply = lambda: Response(body=synthetic_body(reasoning={"effort": ASTRA.deep}))
            self.run.send(op, self.deep, permit)
        records, physical = self.run.snapshot()
        self.assertEqual([e.ordinal for e in records], [1])
        object.__setattr__(records[0].receipt, "http_status", 401)
        object.__setattr__(physical.attempts[0], "http_status", 401)
        self.settled(200, "success")

    def test_unusable_sender_is_rejected_before_registration(self):
        sender = Sender()
        sender.asend = None
        with self.assertRaises(ValueError):
            self.prepare(sender)

    def test_observer_start_failure_does_not_authorize_send_or_expose_details(self):
        self.prepare()
        with patch.object(self.run._ledger, "begin_model_transport_attempt", side_effect=RuntimeError(MARKER)):
            with self.assertRaises(AnalysisBudgetStopped) as caught:
                self.invoke()
        self.assertNotIn(MARKER, str(caught.exception))
        self.assertFalse(self.quick.calls)
        self.assertEqual(self.run.snapshot()[1].summary.physical_attempts, 0)
        with self.assertRaises(AnalysisBudgetStopped):
            self.invoke()

    def test_reentrant_send_cannot_stop_a_running_attempt_before_settlement(self):
        self.prepare()
        with self.run.operation(self.quick, limit=256) as op:
            permit = self.run.reserve(op, self.quick)
            self.quick.reply = lambda: self.run.send(op, self.quick, permit)
            original = self.budget.stop
            snapshots = []
            def stop(reason):
                snapshots.append(self.run.snapshot())
                original(reason)
            with patch.object(self.budget, "stop", stop), self.assertRaises(AnalysisBudgetStopped):
                self.run.send(op, self.quick, permit)
        self.assertTrue(all(item == self.run.snapshot() for item in snapshots))
        self.assertEqual(len(self.quick.calls), 1)
        self.settled(None, "terminal_transport_failure")

    def test_observer_failure_does_not_mask_cancellation(self):
        self.prepare()
        cancellation = asyncio.CancelledError()
        self.quick.reply = lambda: Response(read=fail(cancellation))
        with patch.object(self.run._ledger, "record_model_transport_failure", side_effect=RuntimeError(MARKER)):
            with self.assertRaises(asyncio.CancelledError) as caught:
                self.invoke(True)
        self.assertIs(caught.exception, cancellation)
        event, = self.run.snapshot()[0]
        self.assertEqual(event.receipt.http_status, 200)
        self.assertFalse(event.settled)
        with self.assertRaises(AnalysisBudgetStopped):
            self.invoke()

    def test_real_task_cancellation_during_read(self):
        async def run():
            reading = asyncio.Event()
            class Stalled(Response):
                async def aread(self):
                    reading.set()
                    await asyncio.Event().wait()

            self.prepare()
            response = Stalled()
            self.quick.reply = lambda response=response: response
            async def one():
                with self.run.operation(self.quick, limit=256, asynchronous=True) as op:
                    await self.run.asend(op, self.quick, self.run.reserve(op, self.quick))

            task = asyncio.create_task(one())
            await asyncio.wait_for(reading.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(response.closes, 1)
            self.settled(200, "terminal_transport_failure")

        asyncio.run(run())

    def test_reused_response_cannot_be_charged_with_previous_usage(self):
        self.prepare()
        cached = Response()
        self.quick.reply = lambda: cached
        self.invoke()
        with self.assertRaisesRegex(AnalysisBudgetStopped, "reused_astra_response"):
            self.invoke(True)
        events, physical = self.run.snapshot()
        self.assertEqual(cached.reads, 1)
        self.assertEqual(events[0].receipt.assessment.usage.input_tokens, 1025)
        self.assertIsNone(events[1].receipt.http_status)
        self.assertIsNone(events[1].receipt.assessment)
        self.assertEqual(physical.summary.terminal_failures, 1)
        self.assertEqual(physical.summary.physical_attempts, 2)

    def test_wrong_direction_never_enters_sender(self):
        self.prepare()
        with self.run.operation(self.quick, limit=256, asynchronous=True) as op:
            permit = self.run.reserve(op, self.quick)
            with self.assertRaisesRegex(AnalysisBudgetStopped, "invalid_astra_mode"):
                self.run.send(op, self.quick, permit)
        self.assertFalse(self.quick.calls)
        self.assertEqual(self.run.snapshot()[1].summary.physical_attempts, 0)

    def test_late_contract_mutation_does_not_reclassify_the_body(self):
        self.prepare()
        with self.run.operation(self.quick, limit=256) as op:
            permit = self.run.reserve(op, self.quick)
            self.quick.reply = lambda: Response(read=lambda: object.__setattr__(permit.contract, "limit", 1))
            self.run.send(op, self.quick, permit)
        self.assertEqual(self.settled(200, "success").assessment.status, "complete")

    def test_envelope_pass_does_not_attest_to_business_parsing(self):
        self.prepare()
        raw = self.invoke()
        self.assertNotIn("status", json.loads(raw.body)["output"][0])
        # Later SDK/message validation can fail independently of this complete envelope.
        self.assertEqual(self.settled(200, "success").assessment.status, "complete")

    def test_interrupted_settlement_never_allows_a_second_attempt(self):
        self.prepare()
        with patch.object(self.run._ledger, "record_model_transport_response", side_effect=RuntimeError(MARKER)):
            with self.assertRaisesRegex(AnalysisBudgetStopped, "astra_telemetry_failure"):
                self.invoke()
        event, = self.run.snapshot()[0]
        self.assertFalse(event.settled)
        self.assertEqual(event.receipt.assessment.usage.input_tokens, 1025)
        with self.assertRaises(AnalysisBudgetStopped):
            self.invoke()
        self.assertEqual(self.quick.calls, ["sync"])

    def test_saved_context_cannot_reenter_during_send(self):
        def direct(callback, *args):
            return callback(*args)

        with ThreadPoolExecutor(1) as pool:
            def worker(callback, *args):
                return pool.submit(callback, *args).result(timeout=2)

            for invoke in (direct, worker):
                self.prepare()
                with self.run.operation(self.quick, limit=256) as op:
                    permit = self.run.reserve(op, self.quick)
                    previous = copy_context()
                    self.quick.reply = partial(invoke, previous.run, self.run.send, op, self.quick, permit)
                    with patch.object(self.budget, "stop", wraps=self.budget.stop) as stop:
                        with self.assertRaisesRegex(AnalysisBudgetStopped, "nested_astra_send"):
                            self.run.send(op, self.quick, permit)
                    stop.assert_not_called()
                self.assertEqual(len(self.quick.calls), 1)
                self.settled(None, "terminal_transport_failure")

    def test_untrackable_response_keeps_status_and_closes_without_read(self):
        class Untrackable:
            __slots__ = ("closed",)
            status_code = 200

            def close(self):
                self.closed = True

        self.prepare()
        response = Untrackable()
        self.quick.reply = lambda: response
        with self.assertRaisesRegex(AnalysisBudgetStopped, "invalid_astra_response"):
            self.invoke()
        self.assertTrue(response.closed)
        self.settled(200, "terminal_transport_failure")

    def test_tool_envelope_projection_does_not_retain_tool_parameters(self):
        self.prepare()
        body = synthetic_body(output=[{
            "type": "function_call", "name": "synthetic", "status": "completed",
            "call_id": MARKER, "arguments": json.dumps({"private": MARKER}),
        }])
        self.quick.reply = lambda: Response(body=body)
        with self.run.operation(self.quick, limit=256, required_calls=("synthetic",)) as op:
            self.run.send(op, self.quick, self.run.reserve(op, self.quick))
        self.assertEqual(self.settled(200, "success").assessment.status, "complete")
