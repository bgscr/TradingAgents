"""Offline receipt projection through the Personal Full graph boundary and SQLite history workflow."""

import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from scripts import personal_graph
from tradingagents import analysis_budget as ab, tushare_https as tls
from tradingagents.dataflows import market_snapshot as market
from tradingagents.market_history.config import MarketHistoryConfig
from tradingagents.market_history.store import MarketHistoryStore


@pytest.mark.parametrize(
    "case",
    [
        "wait",
        "initial",
        "denied",
        "entered",
        "cache",
        "normal_wait",
        "unknown",
        "bad_clock",
        "follower",
        "registered_wait",
    ],
)
def test_local_history_request(case, tmp_path, monkeypatch):
    from tradingagents.graph import trading_graph

    runtime = {
        "market_history_mode": "authoritative",
        "data_usage_mode": "personal_research",
        "market_history_database_path": str(tmp_path / "main.db"),
        "market_history_payload_root": str(tmp_path / "payload"),
        "market_history_backup_root": str(tmp_path / "backup"),
        "tushare_calls_per_minute": 1,
    }
    registered = case == "registered_wait"
    if registered:
        from tradingagents.market_history.current_cache import compatibility_diagnostic

        assert compatibility_diagnostic() is None
        runtime["market_history_mode"] = "current"
        monkeypatch.setenv("TUSHARE_TOKEN", "synthetic")
    now = [0.0]
    epoch = datetime(2026, 11, 27, tzinfo=timezone.utc)
    sends, waits = [], []
    budget = ab.AnalysisBudget(20, 100 if case == "normal_wait" else 30, clock=lambda: now[0])

    def clock():
        if case == "bad_clock":
            raise ValueError("synthetic clock detail")
        return now[0]

    from tradingagents.market_history import coordinator as diag

    monkeypatch.setattr(diag, "monotonic", clock)

    def sleep(seconds):
        waits.append(seconds)
        with monkeypatch.context() as local:
            local.setattr(time, "sleep", lambda delay: now.__setitem__(0, now[0] + delay))
            local.setattr(ab, "_ACTIVE", budget)
            with ab._transport_guards():
                time.sleep(seconds)

    monkeypatch.setattr(market, "get_config", lambda: runtime)
    monkeypatch.setattr(market, "_coordinator_now", lambda: epoch + timedelta(seconds=now[0]))
    monkeypatch.setattr(market, "_coordinator_sleep", sleep)

    class MemoryConnection:
        def __init__(self, *args, **kwargs):
            if case in ("denied", "unknown"):
                now[0] = 31

        def request(self, method, path, **kwargs):
            sends.append(path.rsplit("/", 1)[-1])
            self.fields = json.loads(kwargs["body"])["fields"].split(",")

        def getresponse(self):
            if case == "entered":
                now[0] = 31
                raise TimeoutError("synthetic transport detail")
            values = {"ts_code": "600895.SH", "trade_date": "20261125"}
            body = json.dumps(
                {
                    "code": 0,
                    "data": {
                        "fields": self.fields,
                        "items": [[values.get(key, 1) for key in self.fields]],
                    },
                }
            ).encode()
            return SimpleNamespace(status=200, read=lambda limit: body)

        def close(self):
            pass

    monkeypatch.setattr(tls.http.client, "HTTPSConnection", MemoryConnection)

    def send(endpoint):
        from tradingagents.picker.pit_models import Dataset
        from tradingagents.picker.tushare_provider import ENDPOINTS

        fields = (
            ENDPOINTS[Dataset.DAILY].fields
            if endpoint == "daily"
            else "ts_code,trade_date,adj_factor"
        )
        params = {
            "ts_type_name": tls.HTTPS_BASE,
            "ts_code": "600895.SH",
            "limit": 100,
            "offset": 0,
            "end_date": "20261126",
        }
        if endpoint == "daily":
            params["start_date"] = "20261125"
        payload = {"api_name": endpoint, "fields": fields, "token": "synthetic", "params": params}
        with monkeypatch.context() as local:
            local.setattr(ab, "_ACTIVE", budget)
            tls.send_once(tls.HTTPS_BASE + "/" + endpoint, payload, 10)
        return 1

    def loader(*args, physical_workflow, **kwargs):
        if case == "cache":
            return SimpleNamespace(bundle_revision_id="synthetic-cached-revision")

        def workflow(execute):
            if case == "follower":
                pytest.fail("follower unexpectedly ran provider workflow")
            if case in ("wait", "normal_wait", "bad_clock"):
                execute("daily", lambda: send("daily"))
                return execute("adj_factor", lambda: send("adj_factor"))
            return execute(
                "synthetic-private-op" if case == "unknown" else "daily", lambda: send("daily")
            )

        return physical_workflow(workflow)

    provider = market.SnapshotProvider(
        loader, "qfq", history_load=loader, history_uses_physical_workflow=True
    )
    if registered:
        provider = market.SNAPSHOT_PROVIDERS["tushare"]
        assert not provider.history_uses_physical_workflow

    def load():
        if registered:
            with monkeypatch.context() as local:
                local.setattr(ab, "_ACTIVE", budget)
                return market._load_through_provider_coordinator(
                    "tushare", provider, "600895.SS", "2026-11-25", "2026-11-26"
                )
        return market._load_through_provider_coordinator(
            "tushare", provider, "600895.SS", "2026-11-25", "2026-11-26"
        )

    from tradingagents.market_history import coordinator as co

    with MarketHistoryStore.open_provider_request_authority(
        MarketHistoryConfig.from_mapping(runtime)
    ) as store:
        seed = co.ProviderRequestCoordinator(store)
        service, name = co.upstream_service_identity_for_provider("tushare")
        seed.register_upstream_service(service, name)
        seed.configure_operator_ceiling(
            upstream_service_id=service,
            minimum_interval=timedelta(seconds=60),
            allow_prewarming=False,
            configured_at=epoch,
        )
        if case == "initial":
            # A settled prior synthetic operation triggers ordinary first-lease pacing.
            def prior_operation():
                co.record_active_physical_attempt_io()
                return 1

            seed.execute_physical_workflow(
                request_key="previous-history",
                upstream_service_id=service,
                owner_id="prior",
                priority=co.RequestPriority.INTERACTIVE_MAINLAND,
                now=lambda: epoch,
                sleep=sleep,
                lease_duration=timedelta(minutes=10),
                max_physical_operations=1,
                workflow=lambda execute: execute("daily", prior_operation),
            )
        previous = store._connection.execute(
            "SELECT count(*) FROM provider_request_attempts"
        ).fetchone()[0]
        assert previous == int(case == "initial")
    if case == "follower":
        # Another owner already has the lease. The persisted handoff read is represented in memory.
        original = co.ProviderRequestCoordinator.acquire

        def duplicate(self, **kw):
            original(self, **dict(kw, owner_id="synthetic-leader"))
            return original(self, **kw)

        monkeypatch.setattr(co.ProviderRequestCoordinator, "acquire", duplicate)

        def retained(self, **kw):
            assert kw["owner_id"] == "synthetic-leader"
            return SimpleNamespace(value=1, attempt_events=())

        monkeypatch.setattr(co.ProviderRequestCoordinator, "_wait_for_persisted_sequence", retained)

    class Graph:
        def __init__(self, **kwargs):
            self.graph = SimpleNamespace(with_config=lambda **kwargs: self.graph)

        def _run_graph(self):
            raise AssertionError("unused")

        def propagate(self, *args):
            try:
                try:
                    load()
                finally:
                    budget.check()  # Surface any already latched stop after coordinator cleanup.
                budget.stop(
                    "call_limit_exceeded"
                )  # deterministic later stop on cache/success/follower
            finally:
                self.last_analysis_budget = budget.receipt()

    monkeypatch.setattr(trading_graph, "TradingAgentsGraph", Graph)
    receipt = personal_graph.run(
        {"personal_mode": "full", "personal_verified_inputs": {}, "analysis_timeout_seconds": 120},
        "600895.SS",
        "2026-11-26",
        tmp_path / "out",
        (time.time(), time.monotonic()),
    )
    conf = MarketHistoryConfig.from_mapping(runtime)
    with MarketHistoryStore.open_provider_request_authority(conf) as store:
        events = store._connection.execute(
            "SELECT count(*) FROM provider_request_attempts"
        ).fetchone()[0]
    events -= previous
    expect_events = {
        "cache": 0,
        "follower": 0,
        "initial": 0,
        "denied": 1,
        "unknown": 1,
        "entered": 1,
        "registered_wait": 1,
        "normal_wait": 2,
        "wait": 1,
        "bad_clock": 1,
    }[case]
    expected_sends = {
        "registered_wait": ["daily"],
        "entered": ["daily"],
        "normal_wait": ["daily", "adj_factor"],
        "bad_clock": ["daily"],
        "wait": ["daily"],
    }.get(case, [])
    assert sends == expected_sends
    assert events == expect_events
    assert receipt["admitted_attempts"] == receipt["data_attempts"] == len(sends)
    assert receipt["stop_reason"] == (
        "call_limit_exceeded"
        if case in ("cache", "normal_wait", "follower")
        else "deadline_exceeded"
    )
    assert receipt["failure_diagnostics"] == {
        "category": "budget_stopped",
        "last_entered_stage": "graph_execution",
    }
    assert receipt["usage_final"] and not receipt["report_written"]
    assert (
        json.loads((tmp_path / "out" / receipt["run_id"] / "status.json").read_bytes()) == receipt
    )
    observation = receipt.get("last_market_history_request")
    if case in ("cache", "follower"):
        assert observation is None
        return
    op = (
        "unknown"
        if case in ("initial", "unknown")
        else "adj_factor"
        if case in ("wait", "registered_wait", "normal_wait", "bad_clock")
        else "daily"
    )
    phase = (
        "planned"
        if case in ("wait", "registered_wait", "initial", "bad_clock")
        else "pre_transport"
        if case in ("unknown", "denied")
        else "transport_entered"
    )
    expected = {"operation": op, "phase": phase}
    if case in ("wait", "registered_wait", "initial", "bad_clock", "normal_wait"):
        assert waits == [60.0]
        expected["last_wait_planned_ms"] = 60000
        if case != "bad_clock":
            expected["last_wait_elapsed_ms"] = 60000 if case == "normal_wait" else 30000
    assert observation == expected


@pytest.mark.parametrize("enabled", [False, True])
def test_nested_graph_cannot_modify_outer_operation(enabled):
    from tradingagents.market_history import coordinator as diag

    owner = object()
    with (
        diag.capture_history_requests(True) as outer,
        diag.history_request_workflow(owner),
        diag.history_request_operation(owner, "daily"),
    ):
        diag.history_pre_transport(owner)
        with diag.capture_history_requests(enabled) as inner:
            diag.history_pre_transport(owner)
            diag.history_transport_entered("daily")
            assert not inner
        assert outer["last"] == {"operation": "daily", "phase": "pre_transport"}
        diag.history_transport_entered("daily")
        assert outer["last"]["phase"] == "transport_entered"
