"""Offline physical-boundary tests; all responses and credentials are fixed fakes."""
# ruff: noqa: SIM117 -- keep terminal exception scopes distinct from run scopes.

import inspect
import io
import socket
import ssl
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
from importlib import import_module
from importlib.util import find_spec

import httpx
import pytest
import requests
from openai import OpenAI
from urllib3.response import HTTPResponse

from tradingagents.analysis_budget import (
    AnalysisBudget,
    AnalysisBudgetStopped,
    active_budget,
    analysis_budget_scope,
    require_data_vendor,
    validate_budget_config,
)
from tradingagents.dataflows.current_statement_cache import (
    CurrentStatementCache,
    StatementCacheScope,
)

HTTPX_FAMILIES = tuple(name for name in ("httpx", "httpx2") if find_spec(name) is not None)


def httpx_families():
    # Discover independently of the production compatibility helper.
    return tuple(import_module(name) for name in HTTPX_FAMILIES)


def clear_model_client_cache():
    from langchain_openai.chat_models import _client_utils

    _client_utils._cached_sync_httpx_client.cache_clear()
    # Some releases construct a new async client for every model.
    cached_async = getattr(_client_utils, "_cached_async_httpx_client", None)
    if cached_async is not None:
        cached_async.cache_clear()


@pytest.mark.parametrize("async_cached", [True, False])
def test_fixture_clears_only_clients_cached_by_the_sdk(monkeypatch, async_cached):
    from langchain_openai.chat_models import _client_utils

    sync_client = lru_cache(maxsize=1)(object)
    async_client = lru_cache(maxsize=1)(object)
    sync_client()
    monkeypatch.setattr(_client_utils, "_cached_sync_httpx_client", sync_client)
    if async_cached:
        async_client()
        monkeypatch.setattr(_client_utils, "_cached_async_httpx_client", async_client, raising=False)
    else:
        monkeypatch.delattr(_client_utils, "_cached_async_httpx_client", raising=False)

    clear_model_client_cache()
    assert sync_client.cache_info().currsize == 0
    assert async_client.cache_info().currsize == 0


class OfflineNetworkAttempt(BaseException):
    """A missing fake must escape provider retry handlers before any network I/O."""


class OfflineHTTPPool:
    """Lifecycle-only pool; provider replies are installed on the real transport class."""

    def __init__(self, retries):
        self._retries = retries
        self.closed = False

    def close(self):
        self.closed = True

    async def aclose(self):
        self.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.close()


def install_network_denial(monkeypatch):
    def denied(*args, **kwargs):
        raise OfflineNetworkAttempt("unmocked network operation")

    async def async_denied(*args, **kwargs):
        denied()

    def fake_constructor(original):
        signature = inspect.signature(original)

        def initialize(transport, *args, **kwargs):
            bound = signature.bind(transport, *args, **kwargs)
            bound.apply_defaults()
            transport._pool = OfflineHTTPPool(bound.arguments["retries"])

        return initialize

    def exit_pool(transport, *exc):
        transport._pool.__exit__(*exc)

    async def exit_async_pool(transport, *exc):
        await transport._pool.__aexit__(*exc)

    # Preserve exact HTTPTransport identity and retry configuration for admission.
    # The fake wire needs no real TLS pool or native trust-store initialization.
    for module in httpx_families():
        for transport in (module.HTTPTransport, module.AsyncHTTPTransport):
            monkeypatch.setattr(transport, "__init__", fake_constructor(transport.__init__))
        monkeypatch.setattr(module.HTTPTransport, "handle_request", denied)
        monkeypatch.setattr(module.AsyncHTTPTransport, "handle_async_request", async_denied)
        monkeypatch.setattr(module.HTTPTransport, "__exit__", exit_pool)
        monkeypatch.setattr(module.AsyncHTTPTransport, "__aexit__", exit_async_pool)

    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        monkeypatch.setattr(socket, name, denied)
    for owner in (socket.socket, ssl.SSLSocket):
        for name in ("connect", "connect_ex", "send", "sendall", "sendto", "sendmsg", "write"):
            if hasattr(owner, name):
                monkeypatch.setattr(owner, name, denied)
    from curl_cffi import AsyncCurl, Curl

    monkeypatch.setattr(Curl, "perform", denied)
    monkeypatch.setattr(AsyncCurl, "add_handle", denied)


@pytest.fixture(autouse=True)
def deny_unmocked_network(monkeypatch):
    install_network_denial(monkeypatch)


@pytest.fixture(params=HTTPX_FAMILIES)
def http_module(request):
    return import_module(request.param)


def config(**overrides):
    return {
        "analysis_budget_enabled": True,
        "analysis_max_calls": 3,
        "analysis_timeout_seconds": 60,
        "llm_provider": "deepseek",
        "market_history_mode": "current",
        "mainland_capability_routing_mode": "legacy",
        "checkpoint_enabled": False,
        **overrides,
    }


@pytest.mark.parametrize("enabled", [False, True], ids=["budget-off", "budget-on"])
@pytest.mark.parametrize("cancel", [False, True], ids=["select", "cancel"])
def test_cli_menu_announcements_contract(monkeypatch, enabled, cancel):
    """Run the real menu and announcement renderer before any analysis starts."""
    from types import SimpleNamespace

    from rich.console import Console

    import cli.main as main
    import cli.utils as utils

    fetch_calls, network_calls, prompts = [], [], []
    output = io.StringIO()

    def offline_announcements():
        fetch_calls.append("fetch")
        return {"announcements": ["Synthetic startup notice"], "require_attention": False}

    def unexpected_network(*args, **kwargs):
        network_calls.append("request")
        raise OfflineNetworkAttempt("menu must not make a real announcement request")

    def ticker_prompt(message, **kwargs):
        prompts.append("ticker")
        assert message.startswith("Enter ticker symbol")
        return SimpleNamespace(ask=lambda: None if cancel else "SPY")

    def analyst_prompt(message, **kwargs):
        prompts.append("analysts")
        assert message == "Select Your [Analysts Team]:"
        assert len(kwargs["choices"]) == 4
        return SimpleNamespace(ask=lambda: [value for _, value in utils.ANALYST_ORDER])

    monkeypatch.setattr(main, "fetch_announcements", offline_announcements)
    monkeypatch.setattr(requests, "get", unexpected_network)
    monkeypatch.setattr(main, "console", Console(file=output, color_system=None, width=160))
    monkeypatch.setattr(utils.questionary, "text", ticker_prompt)
    monkeypatch.setattr(utils.questionary, "checkbox", analyst_prompt)
    monkeypatch.setattr(main.typer, "prompt", lambda *args, **kwargs: "2026-10-16")
    monkeypatch.setattr(main, "_analysis_date_limit", lambda *_: (date(2026, 10, 17), "local"))
    settings = {
        "output_language": "Chinese", "max_debate_rounds": 1, "max_risk_discuss_rounds": 1,
        "llm_provider": "deepseek", "backend_url": "https://api.deepseek.com",
        "quick_think_llm": "deepseek-flash", "deep_think_llm": "deepseek-v4-pro",
    }
    monkeypatch.setattr(main, "DEFAULT_CONFIG", {
        **main.DEFAULT_CONFIG, **settings, "analysis_budget_enabled": enabled,
    })
    for name in (
        "TRADINGAGENTS_OUTPUT_LANGUAGE", "TRADINGAGENTS_MAX_DEBATE_ROUNDS",
        "TRADINGAGENTS_MAX_RISK_ROUNDS", "TRADINGAGENTS_LLM_PROVIDER",
        "TRADINGAGENTS_QUICK_THINK_LLM", "TRADINGAGENTS_DEEP_THINK_LLM",
    ):
        monkeypatch.setenv(name, "configured-by-test")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")

    if cancel:
        with pytest.raises(SystemExit) as stopped:
            main.get_user_selections()
        assert stopped.value.code == 1
        assert prompts == ["ticker"]
    else:
        selections = main.get_user_selections()
        assert prompts == ["ticker", "analysts"]
        assert selections["ticker"] == "SPY"
        assert selections["analysis_date"] == "2026-10-16"
        assert selections["output_language"] == "Chinese"
        assert selections["research_depth"] == 1
        assert selections["shallow_thinker"] == "deepseek-flash"
        assert selections["deep_thinker"] == "deepseek-v4-pro"
        assert [item.value for item in selections["analysts"]] == [
            "market", "social", "news", "fundamentals",
        ]
    assert fetch_calls == ([] if enabled else ["fetch"])
    assert network_calls == []
    assert ("Synthetic startup notice" in output.getvalue()) is not enabled


def model_client(module=httpx):
    client = module.Client(trust_env=False)
    client._tradingagents_budget_provider = "deepseek"
    return client


def data_get(url):
    with requests.Session() as session:
        session.trust_env = False
        return session.get(url)


def fake_httpx(monkeypatch, statuses=(200,)):
    calls = []

    for module in httpx_families():
        def send(_transport, request, family=module):
            calls.append(request)
            status = statuses[min(len(calls) - 1, len(statuses) - 1)]
            return family.Response(status, request=request, headers={"retry-after-ms": "1"},
                                   json={"id": "fake", "choices": [{"index": 0, "message": {
                                       "role": "assistant", "content": "fake"}, "finish_reason": "stop"}]})

        monkeypatch.setattr(module.HTTPTransport, "handle_request", send)
    return calls


def fake_requests(monkeypatch, statuses=(200,)):
    from urllib3.connectionpool import HTTPConnectionPool

    calls = []

    def send(_pool, method, url, *args, **kwargs):
        calls.append((method, url))
        status = statuses[min(len(calls) - 1, len(statuses) - 1)]
        return HTTPResponse(body=io.BytesIO(b"fake"), status=status,
                            headers={"location": "https://fake.invalid/redirect"} if status == 302 else {})

    monkeypatch.setattr(HTTPConnectionPool, "urlopen", send)
    return calls


def test_mixed_physical_sends_share_exact_limit(monkeypatch):
    models, data = fake_httpx(monkeypatch), fake_requests(monkeypatch)
    with pytest.raises(AnalysisBudgetStopped, match="call_limit_exceeded"):
        with analysis_budget_scope(config()) as budget, model_client() as client:
            client.post("https://fake.invalid/model")
            data_get("https://fake.invalid/data")
            client.post("https://fake.invalid/repair")
            data_get("https://fake.invalid/excess")
    assert (len(models), len(data)) == (2, 1)
    assert budget.receipt()["admitted_attempts"] == 3
    assert active_budget() is None


def test_sdk_retries_are_physical_and_stop_signal_is_not_retried(monkeypatch):
    calls = fake_httpx(monkeypatch, (500,))
    with model_client() as http:
        client = OpenAI(api_key="test", organization="", project="", max_retries=4,
                        http_client=http, base_url="https://fake.invalid")
        with pytest.raises(AnalysisBudgetStopped, match="call_limit_exceeded"):
            with analysis_budget_scope(config(analysis_max_calls=2)) as budget:
                client.chat.completions.create(model="fake", messages=[{"role": "user", "content": "fake"}])
    assert len(calls) == 2
    assert budget.receipt()["model_attempts"] == 2


def test_structured_repair_and_freetext_fallback_use_same_limit(monkeypatch):
    from tradingagents.agents.utils.structured import invoke_required_structured

    calls = fake_httpx(monkeypatch)
    with model_client() as client:
        class Structured:
            def invoke(self, prompt):
                client.post("https://fake.invalid/structured")
                return {"parsed": None, "parsing_error": None, "raw": None}

        with analysis_budget_scope(config(analysis_max_calls=2)) as budget:
            result = invoke_required_structured(Structured(), "fake", "fake")
            assert result.attempts == 2
        assert budget.receipt()["model_attempts"] == len(calls) == 2
        with pytest.raises(AnalysisBudgetStopped, match="call_limit_exceeded"):
            with analysis_budget_scope(config(analysis_max_calls=1)):
                invoke_required_structured(Structured(), "fake", "fake")
    assert len(calls) == 3


def test_concurrent_physical_sends_admit_only_limit(monkeypatch):
    calls = fake_httpx(monkeypatch)
    with pytest.raises(AnalysisBudgetStopped), analysis_budget_scope(config(analysis_max_calls=5)) as budget:
        with model_client() as client, ThreadPoolExecutor(max_workers=12) as executor:
            def send(_):
                try:
                    client.post("https://fake.invalid/model")
                except AnalysisBudgetStopped:
                    return False
                return True

            results = list(executor.map(send, range(30)))
        assert sum(results) <= 5
        assert len(calls) == budget.receipt()["admitted_attempts"] == 5
        # A caught terminal signal must also terminate the outer scope.
        with pytest.raises(AnalysisBudgetStopped):
            budget.check()


def test_redirects_each_consume_send(monkeypatch):
    calls = fake_requests(monkeypatch, (302, 200))
    with pytest.raises(AnalysisBudgetStopped):
        with analysis_budget_scope(config(analysis_max_calls=1)):
            data_get("https://fake.invalid/start")
    assert len(calls) == 1


def test_deadline_prevents_send_and_late_result(monkeypatch):
    calls = fake_httpx(monkeypatch)
    with pytest.raises(AnalysisBudgetStopped, match="deadline_exceeded"):
        with analysis_budget_scope(config()) as budget, model_client() as client:
            budget._started -= 61
            client.get("https://fake.invalid")
    assert calls == []

    def late(_transport, request):
        active_budget()._started -= 61
        return httpx.Response(200, json={}, request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", late)
    with pytest.raises(AnalysisBudgetStopped, match="deadline_exceeded"):
        with analysis_budget_scope(config()) as budget, model_client() as client:
            client.get("https://fake.invalid")
    assert budget.receipt()["admitted_attempts"] == 1


def test_deadline_timeout_is_clamped(monkeypatch):
    calls = fake_httpx(monkeypatch)
    with analysis_budget_scope(config(analysis_timeout_seconds=2)), model_client() as client:
        client.get("https://fake.invalid", timeout=100)
    assert all(0 < value <= 2 for value in calls[0].extensions["timeout"].values())


def test_async_actual_send_and_limit(monkeypatch, http_module):
    import sniffio

    calls = []
    pools = []

    async def send(_transport, request):
        calls.append(request)
        return http_module.Response(200, json={}, request=request)

    monkeypatch.setattr(http_module.AsyncHTTPTransport, "handle_async_request", send)

    async def run():
        async with http_module.AsyncClient(trust_env=False) as client:
            pools.append(client._transport._pool)
            client._tradingagents_budget_provider = "deepseek"
            scope = analysis_budget_scope(config(analysis_max_calls=1))
            budget = scope.__enter__()
            try:
                assert (await client.get("https://fake.invalid")).status_code == 200
                assert budget.receipt()["model_attempts"] == len(calls) == 1
                with pytest.raises(AnalysisBudgetStopped, match="call_limit_exceeded"):
                    await client.get("https://fake.invalid")
            finally:
                with pytest.raises(AnalysisBudgetStopped, match="call_limit_exceeded"):
                    scope.__exit__(None, None, None)

    # Fake async transport completes inline: no real Windows socketpair/loop.
    coroutine = run()
    token = sniffio.current_async_library_cvar.set("asyncio")
    try:
        with pytest.raises(StopIteration):
            coroutine.send(None)
    finally:
        coroutine.close()
        sniffio.current_async_library_cvar.reset(token)
    assert len(calls) == 1
    assert len(pools) == 1 and pools[0].closed


@pytest.mark.parametrize("kind", ["httpx", "native", "socket", "vendor", "adapter"])
def test_uncovered_transports_stop_before_send(kind):
    with pytest.raises(AnalysisBudgetStopped, match="uncovered"):
        with analysis_budget_scope(config()):
            if kind == "httpx":
                with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("sent"))) as client:
                    client.get("https://fake.invalid")
            elif kind == "native":
                from curl_cffi import Curl
                curl = Curl()
                try:
                    curl.perform()
                finally:
                    curl.close()
            elif kind == "socket":
                with socket.socket() as sock:
                    sock.connect(("127.0.0.1", 1))
            elif kind == "vendor":
                require_data_vendor("baostock")
            else:
                with requests.Session() as session:
                    session.trust_env = False
                    session.mount("https://", requests.adapters.HTTPAdapter(max_retries=3))
                    session.get("https://fake.invalid")


def test_disabled_retains_unlimited_transport_and_restores_hooks(monkeypatch, http_module):
    calls = fake_httpx(monkeypatch)
    original = http_module.Client._send_single_request
    with analysis_budget_scope({}) as budget, model_client(http_module) as client:
        for _ in range(5):
            client.get("https://fake.invalid")
    assert budget is None and len(calls) == 5
    assert original is http_module.Client._send_single_request


@pytest.mark.parametrize("overrides", [
    {"analysis_max_calls": True}, {"analysis_max_calls": 0},
    {"analysis_timeout_seconds": float("nan")}, {"analysis_timeout_seconds": -1},
    {"llm_provider": "openai"}, {"checkpoint_enabled": "true"},
    {"financial_cache_only": True}, {"analysis_budget_enabled": "false"},
])
def test_invalid_configuration_rejected(overrides):
    with pytest.raises(ValueError):
        validate_budget_config(config(**overrides))


def test_latched_stop_and_concurrent_run_do_not_reset_budget():
    with analysis_budget_scope(config()) as first:
        with pytest.raises(AnalysisBudgetStopped, match="concurrent_analysis"):
            with analysis_budget_scope(config()):
                pytest.fail("nested budget")
        assert active_budget() is first
        first.check()
    clock = [1.0]
    budget = AnalysisBudget(1, 1, clock=lambda: clock[0])
    budget.admit("data")
    clock[0] += 2
    with pytest.raises(AnalysisBudgetStopped, match="deadline"):
        budget.check()


@pytest.mark.parametrize("first,second", [(False, True), (True, False), (True, True)])
def test_process_exclusivity_in_both_start_orders(first, second):
    with analysis_budget_scope(config(analysis_budget_enabled=first)):
        with pytest.raises(AnalysisBudgetStopped, match="concurrent_analysis"), analysis_budget_scope(
            config(analysis_budget_enabled=second)
        ):
            pytest.fail("overlapping run admitted")


def test_freetext_fallback_counts_physical_send(monkeypatch):
    from types import SimpleNamespace

    from tradingagents.agents.utils.structured import invoke_structured_or_freetext

    calls = fake_httpx(monkeypatch)
    with model_client() as client:
        class Structured:
            def invoke(self, prompt):
                client.post("https://fake.invalid/structured")
                return None

        class Plain:
            def invoke(self, prompt):
                client.post("https://fake.invalid/fallback")
                return SimpleNamespace(content="fake")

        with analysis_budget_scope(config(analysis_max_calls=2)):
            assert invoke_structured_or_freetext(Structured(), Plain(), "fake", str, "fake") == "fake"
        with pytest.raises(AnalysisBudgetStopped), analysis_budget_scope(config(analysis_max_calls=1)):
            invoke_structured_or_freetext(Structured(), Plain(), "fake", str, "fake")
    assert len(calls) == 3


def test_only_existing_loop_wakeup_socket_is_exempt(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    writes = []
    with socket.socket() as internal, socket.socket() as unrelated:
        monkeypatch.setattr(socket.socket, "send", lambda sock, value: writes.append(sock) or len(value))
        monkeypatch.setattr(asyncio, "get_running_loop", lambda: SimpleNamespace(_ssock=internal, _csock=internal))
        with pytest.raises(AnalysisBudgetStopped), analysis_budget_scope(config()) as budget:
            assert internal.send(b"wake") == 4
            unrelated.send(b"external")
    assert writes == [internal]
    assert budget.receipt()["admitted_attempts"] == 0


def test_sleep_is_clamped_and_deadline_latched(monkeypatch):
    import time

    delays = []

    def elapsed(delay):
        delays.append(delay)
        active_budget()._started -= 61

    monkeypatch.setattr(time, "sleep", elapsed)
    with pytest.raises(AnalysisBudgetStopped, match="deadline"), analysis_budget_scope(config()):
        time.sleep(600)
    assert len(delays) == 1 and 0 < delays[0] <= 60


def test_deepseek_factory_client_is_instrumented(monkeypatch):
    import os

    from tradingagents.dataflows.market_snapshot import authoritative_snapshot_run
    from tradingagents.llm_clients.openai_client import OpenAIClient

    calls = fake_httpx(monkeypatch)
    clear_model_client_cache()
    # A fixed synthetic mapping, never the caller's environment.
    monkeypatch.setattr(os, "environ", {"DEEPSEEK_API_KEY": "test", "NO_PROXY": "*"})
    llm = OpenAIClient("deepseek-chat", provider="deepseek", max_retries=0).get_llm()
    try:
        with authoritative_snapshot_run() as snapshot:
            scope = analysis_budget_scope(config(analysis_max_calls=1))
            budget = scope.__enter__()
            try:
                assert llm.invoke("fake").content == "fake"
                assert len(calls) == budget.receipt()["model_attempts"] == 1
                with pytest.raises(AnalysisBudgetStopped, match="call_limit_exceeded"):
                    llm.invoke("fake")
            finally:
                with pytest.raises(AnalysisBudgetStopped, match="call_limit_exceeded"):
                    scope.__exit__(None, None, None)
        assert snapshot.telemetry_ledger.finalize().model_transport.summary.physical_attempts == 1
        assert budget.receipt()["stop_reason"] == "call_limit_exceeded"
    finally:
        llm.root_client.close()
        clear_model_client_cache()
    assert len(calls) == 1


def test_sync_family_limit_timeout_and_hook_restoration(monkeypatch, http_module):
    calls = fake_httpx(monkeypatch)
    original_sync = http_module.Client._send_single_request
    original_async = http_module.AsyncClient._send_single_request
    scope = analysis_budget_scope(config(analysis_max_calls=1, analysis_timeout_seconds=2))
    budget = scope.__enter__()
    try:
        with model_client(http_module) as client:
            assert client.get("https://fake.invalid", timeout=100).status_code == 200
            assert budget.receipt()["model_attempts"] == len(calls) == 1
            with pytest.raises(AnalysisBudgetStopped, match="call_limit_exceeded"):
                client.get("https://fake.invalid")
    finally:
        with pytest.raises(AnalysisBudgetStopped, match="call_limit_exceeded"):
            scope.__exit__(None, None, None)
    assert budget.receipt()["model_attempts"] == len(calls) == 1
    assert all(0 < value <= 2 for value in calls[0].extensions["timeout"].values())
    assert http_module.Client._send_single_request is original_sync
    assert http_module.AsyncClient._send_single_request is original_async
    with pytest.raises(AnalysisBudgetStopped, match="uncovered_httpx_transport"):
        with analysis_budget_scope(config()):
            with http_module.Client(transport=http_module.HTTPTransport(retries=1), trust_env=False) as retry_client:
                retry_client._tradingagents_budget_provider = "deepseek"
                retry_client.get("https://fake.invalid")
    assert len(calls) == 1


@pytest.mark.parametrize("enabled", [False, True])
def test_missing_http_fake_is_denied_before_dns(enabled, http_module):
    with analysis_budget_scope(config(analysis_budget_enabled=enabled)), model_client(http_module) as client:
        with pytest.raises(OfflineNetworkAttempt, match="unmocked network"):
            client.get("https://fake.invalid")


def test_transport_exception_families(http_module):
    from tradingagents.llm_clients.openai_client import _transport_exception_family

    for exception, expected in (
        (http_module.RemoteProtocolError("synthetic"), "remote_protocol"),
        (http_module.ReadTimeout("synthetic"), "timeout"),
        (http_module.ConnectError("synthetic"), "connection"),
        (http_module.ReadError("synthetic"), "transport"),
        (ValueError("synthetic"), "client"),
    ):
        assert _transport_exception_family(exception) == expected


@pytest.mark.parametrize("enabled", [False, True])
def test_factory_async_client_records_exact_physical_attempt(monkeypatch, enabled):
    import inspect
    import os

    import sniffio

    from tradingagents.dataflows.market_snapshot import authoritative_snapshot_run
    from tradingagents.llm_clients.openai_client import OpenAIClient

    calls = []

    for module in httpx_families():
        async def send(_transport, request, family=module):
            calls.append(request)
            return family.Response(200, json={"synthetic": True}, request=request)

        monkeypatch.setattr(module.AsyncHTTPTransport, "handle_async_request", send)
    monkeypatch.setattr(os, "environ", {"DEEPSEEK_API_KEY": "test", "NO_PROXY": "*"})
    clear_model_client_cache()
    llm = OpenAIClient("deepseek-chat", provider="deepseek", max_retries=0).get_llm()

    async def run():
        try:
            client = llm.root_async_client._client
            assert inspect.iscoroutinefunction(client.send)
            assert all(inspect.iscoroutinefunction(hook) for hook in client.event_hooks["response"])
            with authoritative_snapshot_run() as snapshot:
                activation = llm._activate_model_transport_call()
                assert activation is not None
                try:
                    with analysis_budget_scope(config(analysis_budget_enabled=enabled)) as budget:
                        response = await client.post("https://fake.invalid")
                        assert response.status_code == 200
                finally:
                    llm._deactivate_model_transport_call(activation)
            assert snapshot.telemetry_ledger.finalize().model_transport.summary.physical_attempts == 1
            assert len(calls) == 1
            if enabled:
                assert budget.receipt()["model_attempts"] == 1
            else:
                assert budget is None
        finally:
            await llm.root_async_client.close()
            assert client.is_closed and client._transport._pool.closed

    coroutine = run()
    token = sniffio.current_async_library_cvar.set("asyncio")
    try:
        with pytest.raises(StopIteration):
            coroutine.send(None)
    finally:
        try:
            coroutine.close()
        finally:
            sniffio.current_async_library_cvar.reset(token)
            try:
                llm.root_client.close()
            finally:
                clear_model_client_cache()


def test_explicit_financial_https_stops_before_second_post(monkeypatch):
    import json

    from tradingagents import tushare_financial_https as financial

    calls = []

    class Response:
        status = 200

        def read(self, limit):
            return json.dumps({"code": 0, "data": {"fields": ["ts_code", "ann_date", "end_date"],
                "items": [], "has_more": False, "total": 0}}).encode()

    class Connection:
        def __init__(self, *args, **kwargs):
            self.timeout = kwargs["timeout"]

        def request(self, method, path, **kwargs):
            calls.append((method, path))

        def getresponse(self):
            return Response()

        def close(self):
            pass

    monkeypatch.setattr(financial.http.client, "HTTPSConnection", Connection)
    client = financial._Client("https://api.waditu.com/dataapi", "test")
    with pytest.raises(AnalysisBudgetStopped), analysis_budget_scope(config(analysis_max_calls=1)) as budget:
        for _ in range(2):
            client.query("income", ts_code="600895.SH", start_date="20200101", end_date="20261016", report_type="1")
    assert calls == [("POST", "/dataapi/income")]
    assert budget.receipt()["data_attempts"] == 1


def test_routed_fallback_is_rejected_before_uncovered_vendor(monkeypatch):
    from tradingagents.dataflows import interface

    calls = fake_requests(monkeypatch)

    def first(*args, **kwargs):
        data_get("https://fake.invalid/data")
        raise ValueError("fake source failure")

    monkeypatch.setattr(interface, "get_vendor", lambda *args: "akshare,yfinance")
    monkeypatch.setitem(interface.VENDOR_METHODS, "get_news", {
        "akshare": first, "yfinance": lambda *a, **k: pytest.fail("unsupported fallback sent"),
    })
    with pytest.raises(AnalysisBudgetStopped, match="uncovered_data_vendor"), analysis_budget_scope(config()) as budget:
        interface.route_to_vendor("get_news", "600895.SS", "2026-10-15", "2026-10-16")
    assert len(calls) == budget.receipt()["data_attempts"] == 1


def test_cli_status_retains_safe_budget_receipt(tmp_path):
    import json

    from cli.main import _update_run_status, _write_run_status

    path = tmp_path / "run_status.json"
    _write_run_status(path, {})
    budget = AnalysisBudget(1, 60)
    budget.admit("model")
    with pytest.raises(AnalysisBudgetStopped):
        budget.admit("data")
    _update_run_status({"status_file": path, "analysis_budget": budget}, status="failed")
    receipt = json.loads(path.read_text(encoding="utf-8"))["analysis_budget"]
    assert receipt["admitted_attempts"] == 1
    assert receipt["stop_reason"] == "call_limit_exceeded"
    assert receipt["financial_cache_hits"] == []


def test_programmatic_propagate_owns_budget_and_failure_receipt(monkeypatch):
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    calls = fake_httpx(monkeypatch)
    graph = TradingAgentsGraph.__new__(TradingAgentsGraph)
    graph.config = config(analysis_max_calls=1)
    graph.asset_type = "stock"
    graph.asset_configuration = None
    monkeypatch.setattr(graph, "_configure_asset_type", lambda _: None)
    monkeypatch.setattr(graph, "interrupt_qualified_routing_runtime", lambda: None)
    monkeypatch.setattr(graph, "close_qualified_routing_runtime", lambda: None)

    def run(*args, **kwargs):
        with model_client() as client:
            client.get("https://fake.invalid/first")
            client.get("https://fake.invalid/excess")

    monkeypatch.setattr(graph, "_run_graph", run)
    with pytest.raises(AnalysisBudgetStopped):
        graph.propagate("600895.SS", "2026-10-16")
    assert len(calls) == graph.last_analysis_budget["admitted_attempts"] == 1


def test_new_environment_flags_cannot_silently_disable_on_typo(monkeypatch):
    import os

    from tradingagents.default_config import _apply_env_overrides

    monkeypatch.setattr(os, "environ", {"TRADINGAGENTS_ANALYSIS_BUDGET_ENABLED": "tru"})
    with pytest.raises(ValueError):
        _apply_env_overrides(config())


@pytest.mark.parametrize("change", ["same", "missing", "stale", "changed"])
def test_rehydrated_financial_ledger_revalidates_original_cache(tmp_path, monkeypatch, change):
    import sqlite3

    from tests.test_current_tushare_statements import (
        TOOLS,
        current_statements,
        dispatcher,
        request,
        runtime_config,
        statement_rows,
    )

    settings = runtime_config(tmp_path)
    settings["tushare_financial_https_endpoint"] = "https://api.tushare.pro"

    class Client:
        def query(self, endpoint, **params):
            return statement_rows(endpoint)

    monkeypatch.setattr(current_statements, "create_financial_statement_client", lambda _: Client())
    seed = dispatcher(settings)
    for tool in TOOLS:
        assert seed.dispatch(request(tool)).artifact is not None
    settings["financial_cache_only"] = True
    settings.update(config())
    monkeypatch.setattr(current_statements, "create_financial_statement_client", lambda _: pytest.fail("network refresh"))
    with analysis_budget_scope(settings) as budget:
        first = dispatcher(settings)
        original = first.dispatch(request("get_balance_sheet"))
        assert original.artifact is not None
        ledger = first.checkpoint_ledger()
    assert budget.receipt()["admitted_attempts"] == 0
    assert len(budget.receipt()["financial_cache_hits"]) == 1
    path = tmp_path / "cache" / "current-financial-statements.sqlite3"
    # Mutate only this test's fake database to simulate expiry/removal/revision.
    with sqlite3.connect(path) as connection:
        if change == "missing":
            connection.execute("DELETE FROM active_windows")
        elif change in {"stale", "changed"}:
            observed = datetime.now(timezone.utc) - timedelta(days=2 if change == "stale" else 0, seconds=5)
            connection.execute("UPDATE observations SET checked_at=?", (observed.isoformat(),))
    before = sha256(path.read_bytes()).hexdigest()
    if change == "same":
        with analysis_budget_scope(settings) as budget:
            restored = dispatcher(settings, checkpoint_ledger=ledger)
            assert restored.dispatch(request("get_balance_sheet")).value == original.value
        assert len(budget.receipt()["financial_cache_hits"]) == 1
    else:
        with pytest.raises(AnalysisBudgetStopped, match="financial_cache"), analysis_budget_scope(settings):
            restored = dispatcher(settings, checkpoint_ledger=ledger)
            restored.dispatch(request("get_balance_sheet"))
    assert sha256(path.read_bytes()).hexdigest() == before


SCOPE = StatementCacheScope("fake", "identity", "income", "transport", "v1")
START, END = date(2020, 1, 1), date(2026, 10, 16)


@pytest.mark.parametrize("age,tail,reason", [
    (timedelta(days=2), False, "stale"),
    (timedelta(0), True, "missing"),
    (timedelta(days=-1), False, "stale"),
])
def test_cache_only_real_clock_and_window_stop_without_refresh(tmp_path, age, tail, reason):
    path = tmp_path / "fake.sqlite3"
    CurrentStatementCache(path).read_through(
        SCOPE, START, END, datetime.now(timezone.utc) - age, lambda *_: b'{"fake":1}')
    before = sha256(path.read_bytes()).hexdigest()
    with pytest.raises(AnalysisBudgetStopped, match=reason):
        CurrentStatementCache(path, read_only=True).read_through(
            SCOPE, START, END + timedelta(days=int(tail)),
            # Deliberately old, caller-supplied time cannot keep a cache fresh.
            datetime(2026, 10, 15, tzinfo=timezone.utc), lambda *_: pytest.fail("refresh"))
    assert sha256(path.read_bytes()).hexdigest() == before


def test_absent_cache_only_does_not_create_directory(tmp_path):
    path = tmp_path / "absent" / "fake.sqlite3"
    with pytest.raises(AnalysisBudgetStopped):
        CurrentStatementCache(path, read_only=True).read_through(
            SCOPE, START, END, datetime.now(timezone.utc), lambda *_: pytest.fail("refresh"))
    assert not path.parent.exists()


def test_cache_only_preserves_bytes_and_original_timestamps(tmp_path):
    path = tmp_path / "fake.sqlite3"
    now = datetime.now(timezone.utc)
    original = CurrentStatementCache(path).read_through(SCOPE, START, END, now, lambda *_: b"[]")
    before = sha256(path.read_bytes()).hexdigest()
    result = CurrentStatementCache(path, read_only=True).read_through(
        SCOPE, START, END, now - timedelta(days=100), lambda *_: pytest.fail("refresh"))
    assert result.chunks == original.chunks
    assert result.fetched_ranges == ()
    assert sha256(path.read_bytes()).hexdigest() == before
