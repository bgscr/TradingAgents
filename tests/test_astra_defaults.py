"""General OpenAI defaults, checked at the serialized HTTP request boundary."""

import asyncio
import json
import platform
import socket
import subprocess
import sys
from contextlib import closing
from importlib import import_module
from importlib.util import find_spec

import pytest

from tradingagents.analysis_budget import validate_budget_config
from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.llm_clients.model_catalog import get_model_options
from tradingagents.llm_clients.openai_client import OpenAIClient

MODEL = "gpt-6.3-astra"
_HTTP_FAMILIES = tuple(import_module(name) for name in ("httpx", "httpx2") if find_spec(name))


class _OfflineAttempt(BaseException):
    """Escape provider retry handlers if a fake is missing."""


def _deny_io(*args, **kwargs):
    raise _OfflineAttempt("Astra tests forbid network and subprocesses")


def _deny_transport(*args, **kwargs):
    raise _OfflineAttempt("unmocked HTTP transport")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    # Windows may need a loopback connect to create asyncio's wakeup socketpair.
    # Build it first so we never have to allow arbitrary loopback connections.
    with closing(asyncio.new_event_loop()) as loop:
        for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
            monkeypatch.setattr(socket, name, _deny_io)
        for name in ("connect", "connect_ex", "sendto", "sendmsg"):
            if hasattr(socket.socket, name):
                monkeypatch.setattr(socket.socket, name, _deny_io)
        # The SDK's platform header can spawn uname. Keep even that probe in-process.
        monkeypatch.setattr(platform, "platform", lambda: platform.system())
        # A fresh interpreter could lose the patches. These tests need no children.
        monkeypatch.setattr(subprocess, "Popen", _deny_io)
        for family in _HTTP_FAMILIES:
            monkeypatch.setattr(family.HTTPTransport, "handle_request", _deny_transport)
            monkeypatch.setattr(family.AsyncHTTPTransport, "handle_async_request", _deny_transport)
        yield loop


def _mock_transport(monkeypatch, receive, *, asynchronous=False, base="https://api.openai.com/v1"):
    # Both families can be installed. Match the response to the actual transport.
    for family in _HTTP_FAMILIES:
        def handle(transport, request, *, http=family):
            assert request.method == "POST"
            assert str(request.url) == f"{base}/responses"
            return http.Response(200, json=receive(request))

        async def async_handle(transport, request, *, send=handle):
            return send(transport, request)

        if asynchronous:
            monkeypatch.setattr(family.AsyncHTTPTransport, "handle_async_request", async_handle)
        else:
            monkeypatch.setattr(family.HTTPTransport, "handle_request", handle)


def test_missing_fake_is_blocked_before_dns(offline):
    async def attempt(http, req):
        async with http.AsyncHTTPTransport() as transport:
            await transport.handle_async_request(req)

    for family in _HTTP_FAMILIES:
        request = family.Request("POST", "https://unmocked.invalid/")
        with family.HTTPTransport() as transport, pytest.raises(_OfflineAttempt, match="unmocked HTTP transport"):
            transport.handle_request(request)

        with pytest.raises(_OfflineAttempt, match="unmocked HTTP transport"):
            offline.run_until_complete(attempt(family, request))


def test_network_and_child_fallbacks_are_blocked():
    with pytest.raises(_OfflineAttempt):
        socket.getaddrinfo(None, None)
    for connect in (socket.socket.connect, socket.socket.connect_ex):
        with pytest.raises(_OfflineAttempt):
            connect(None, ("192.0.2.1", 443))
    with pytest.raises(_OfflineAttempt):
        subprocess.run([sys.executable, "-I", "-S", "-c", "pass"], env={}, check=True)


@pytest.fixture
def native(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic")
    for name in ("OPENAI_API_BASE", "OPENAI_BASE_URL", "OPENAI_PROXY"):
        monkeypatch.delenv(name, raising=False)
    return dict(
        DEFAULT_CONFIG, llm_provider="openai", backend_url=None,
        quick_think_llm=MODEL, deep_think_llm=MODEL, openai_reasoning_effort=None,
        llm_max_output_tokens=None, llm_max_retries=None, temperature=None,
        analysis_budget_enabled=False, results_dir=str(tmp_path / "results"),
        data_cache_dir=str(tmp_path / "cache"), memory_log_path=str(tmp_path / "memory.md"),
    )


@pytest.mark.parametrize("lane,legacy", [("quick", "gpt-5.4-mini"), ("deep", "gpt-5.5")])
def test_menu_defaults(lane, legacy):
    options = [model for _, model in get_model_options("openai", lane)]
    assert options[0] == MODEL
    assert legacy in options


@pytest.mark.parametrize("base", [None, "https://eu.api.openai.com/v1"])
@pytest.mark.parametrize("override,limit", [(None, None), ("low", 4096)])
def test_native_pair_on_wire(native, monkeypatch, base, override, limit):
    sent = []

    def receive(request):
        sent.append(json.loads(request.content))
        return {
            "id": "resp_test", "object": "response", "created_at": 1,
            "model": MODEL, "status": "completed", "service_tier": "default",
            "output": [{"id": "msg_test", "type": "message", "role": "assistant",
                        "status": "completed", "content": [
                            {"type": "output_text", "text": "OK", "annotations": []}
                        ]}],
        }

    _mock_transport(monkeypatch, receive, base=base or "https://api.openai.com/v1")
    native.update(backend_url=base, openai_reasoning_effort=override, llm_max_output_tokens=limit)
    graph = TradingAgentsGraph(config=native, selected_analysts=["market"])
    for client in (graph.quick_thinking_llm, graph.deep_thinking_llm):
        assert client.root_client.max_retries == 0
        assert client.invoke("Reply only OK.").content == "OK"

    assert len(sent) == 2
    for body, effort in zip(sent, ("medium", "high"), strict=True):
        assert body["model"] == MODEL
        assert body["service_tier"] == "default"
        assert body["reasoning"]["effort"] == (override or effort)
        assert body["max_output_tokens"] == (limit or 8192)
        assert body["store"] is False
        assert "reasoning.encrypted_content" in body["include"]
        assert body.keys().isdisjoint({"reasoning_effort", "max_tokens", "max_completion_tokens", "temperature"})


def test_regional_non_astra_on_wire(native, monkeypatch):
    base = "https://eu.api.openai.com/v1"
    model = "gpt-5.5"
    sent = []

    def receive(request):
        sent.append(json.loads(request.content))
        return dict(_response([_text_item("completed")]), model=model)

    _mock_transport(monkeypatch, receive, base=base)
    client = OpenAIClient(model, base_url=base, provider="openai").get_llm()
    client.invoke("Synthetic request")
    assert len(sent) == 1
    assert sent[0]["model"] == model
    assert "input" in sent[0]
    assert "max_output_tokens" not in sent[0]


@pytest.mark.parametrize("limit", [0, 1, 128000, 128001])
def test_regional_output_limits(native, limit):
    native.update(backend_url="https://eu.api.openai.com/v1", llm_max_output_tokens=limit)
    if 1 <= limit <= 128000:
        validate_budget_config(native)
    else:
        with pytest.raises(ValueError, match="llm_max_output_tokens"):
            validate_budget_config(native)


@pytest.mark.parametrize("change", [
    {"llm_max_output_tokens": 128001},
    {"analysis_budget_enabled": True},
    {"deep_think_llm": "gpt-5.5"},
    {"backend_url": "https://gateway.invalid/v1"},
])
def test_shared_cap_rejects_unsupported_routes(native, change):
    native.update(llm_max_output_tokens=1024)
    native.update(change)
    with pytest.raises(ValueError):
        validate_budget_config(native)


def test_compatible_endpoint_uses_no_native_astra_options(native):
    llm = OpenAIClient(MODEL, base_url="https://gateway.invalid/v1", provider="openai").get_llm()
    assert llm.use_responses_api is False
    assert llm.service_tier is None
    assert llm.reasoning_effort is None


def test_mixed_pair_and_explicit_retry_limit(native):
    native.update(quick_think_llm="gpt-5.4-mini", llm_max_retries=1)
    graph = TradingAgentsGraph(config=native, selected_analysts=["market"])
    assert graph.quick_thinking_llm.model_name == "gpt-5.4-mini"
    assert graph.quick_thinking_llm.service_tier is None
    assert graph.deep_thinking_llm.reasoning_effort == "high"
    assert graph.deep_thinking_llm.root_client.max_retries == 1


def _call(name, suffix):
    return {"type": "function_call", "name": name, "id": f"fc_{suffix}",
            "call_id": f"call_{suffix}", "arguments": "{}", "status": "completed"}


def _response(output, status="completed"):
    body = {"id": "resp_test", "object": "response", "created_at": 1,
            "model": MODEL, "status": status, "output": output}
    if status == "incomplete":
        body["incomplete_details"] = {"reason": "max_output_tokens"}
    return body


@pytest.mark.parametrize("status", ["incomplete", "failed", None])
def test_unfinished_response_never_dispatches_a_parseable_call(native, monkeypatch, status):
    attempts = []

    def receive(request):
        attempts.append(request.method)
        return _response([_call("example", "one")], status)

    _mock_transport(monkeypatch, receive)
    client = OpenAIClient(MODEL, provider="openai").get_llm()
    with pytest.raises(RuntimeError, match="openai_response_incomplete"):
        client.invoke("Synthetic request")
    assert attempts == ["POST"]


@pytest.mark.parametrize("field", ["call", "incomplete_details"])
def test_completed_envelope_cannot_hide_truncation(native, monkeypatch, field):
    def receive(request):
        body = _response([_call("example", "one")])
        if field == "call":
            body["output"][0]["status"] = "incomplete"
        else:
            body["incomplete_details"] = {"reason": "max_output_tokens"}
        return body

    _mock_transport(monkeypatch, receive)
    with pytest.raises(RuntimeError, match="openai_response_incomplete"):
        OpenAIClient(MODEL, provider="openai").get_llm().invoke("Synthetic request")


def test_tool_history_respects_analyst_filter_and_preserves_reasoning(native, monkeypatch):
    from langchain_core.messages import HumanMessage, ToolMessage

    from tradingagents.agents.analysts.submission import process_analyst_response

    sent = []

    def receive(request):
        sent.append(json.loads(request.content))
        if len(sent) == 1:
            return _response([
                {"type": "reasoning", "id": "rs_test", "summary": [], "encrypted_content": "synthetic"},
                _call("example", "data"), _call("AnalystEvidenceReport", "report"),
            ])
        return _response([{"type": "message", "id": "msg_test", "role": "assistant",
                           "status": "completed", "content": [
                               {"type": "output_text", "text": "OK", "annotations": []}
                           ]}])

    _mock_transport(monkeypatch, receive)
    llm = OpenAIClient(MODEL, provider="openai").get_llm()
    prompt = HumanMessage("Synthetic request")
    response = llm.invoke([prompt])
    kept = process_analyst_response(
        response, finalizer=None, analyst="market", ticker="SPY",
        trade_date="2026-01-09", messages=[prompt],
    ).message
    assert [call["id"] for call in kept.tool_calls] == ["call_data"]
    assert llm.invoke([prompt, kept, ToolMessage("synthetic", tool_call_id="call_data")]).content == "OK"
    assert len(sent) == 2
    items = sent[1]["input"]
    assert [item.get("type") for item in items[-3:]] == ["reasoning", "function_call", "function_call_output"]
    assert items[-3]["encrypted_content"] == "synthetic"
    assert [item["call_id"] for item in items if "call_id" in item] == ["call_data", "call_data"]
    assert len(response.tool_calls) == 2


def test_effort_prompt_distinguishes_cancel_from_lane_defaults(monkeypatch):
    from types import SimpleNamespace

    from cli import utils

    def select(*args, choices, **kwargs):
        return SimpleNamespace(ask=lambda: choices[0].value)

    monkeypatch.setattr(utils.questionary, "select", select)
    assert utils.ask_openai_reasoning_effort(split_effort=True) is None
    assert utils.ask_openai_reasoning_effort() == "medium"
    monkeypatch.setattr(utils.questionary, "select", lambda *a, **kw: SimpleNamespace(ask=lambda: None))
    with pytest.raises(SystemExit):
        utils.ask_openai_reasoning_effort(split_effort=True)


def test_standalone_config_matches_model(monkeypatch):
    import builtins
    import runpy
    from pathlib import Path

    from tradingagents.llm_clients import astra

    original_import = builtins.__import__

    def isolated(name, *args, **kwargs):
        if name.split(".")[0] == "tradingagents":
            raise ImportError("standalone configuration cannot import the package")
        return original_import(name, *args, **kwargs)

    monkeypatch.setenv("TRADINGAGENTS_OFFLINE_TEST_DISABLE_LOCAL_PROFILE", "1")
    monkeypatch.setattr(builtins, "__import__", isolated)
    config = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tradingagents/default_config.py"))
    assert config["OPENAI_DEFAULT_MODEL"] == astra.MODEL == MODEL


def _text_item(status):
    return {
        "type": "message", "id": "msg_test", "role": "assistant",
        "content": [{"type": "output_text", "text": "X", "annotations": []}],
        **({"status": status} if status is not None else {}),
    }


@pytest.mark.parametrize("status", ["completed", "incomplete", "in_progress", None])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_message_status_before_text_conversion(native, monkeypatch, offline, status, asynchronous):
    attempts = []

    def receive(request):
        attempts.append(request.method)
        return _response([_text_item(status)])

    _mock_transport(monkeypatch, receive, asynchronous=asynchronous)
    llm = OpenAIClient(MODEL, provider="openai").get_llm()

    def invoke():
        if asynchronous:
            return offline.run_until_complete(llm.ainvoke("Synthetic request"))
        return llm.invoke("Synthetic request")

    if status == "completed":
        assert "X" in str(invoke().content)
    else:
        with pytest.raises(RuntimeError, match="openai_response_incomplete"):
            invoke()
    assert attempts == ["POST"]


@pytest.mark.parametrize("has_text", [False, True])
def test_invalid_report_draft_only_includes_visible_text(native, monkeypatch, has_text):
    from langchain_core.messages import HumanMessage

    from tradingagents.agents.analysts import submission

    report = _call("AnalystEvidenceReport", "bad_report")
    report["arguments"] = json.dumps({"unexpected": "synthetic_tool_payload"})
    output = [
        {"type": "reasoning", "id": "rs_test", "summary": [], "encrypted_content": "synthetic_marker"},
    ]
    if has_text:
        output.append(_text_item("completed"))
    output.append(report)
    attempts = []

    def receive(request):
        attempts.append(request.method)
        return _response(output)

    class DraftChecked(Exception):
        pass

    def check_draft(finalizer, prompt, *args, **kwargs):
        assert prompt.endswith("\nX" if has_text else "\n[empty draft]")
        for marker in ("synthetic_marker", "synthetic_tool_payload", "rs_test", "call_bad_report", "fc_bad_report"):
            assert marker not in prompt
        raise DraftChecked

    _mock_transport(monkeypatch, receive)
    monkeypatch.setattr(submission, "invoke_required_structured", check_draft)
    question = HumanMessage("Synthetic request")
    response = OpenAIClient(MODEL, provider="openai").get_llm().invoke([question])
    original = response.model_copy(deep=True)
    with pytest.raises(DraftChecked):
        submission.process_analyst_response(
            response, finalizer=object(), analyst="market", ticker="SPY",
            trade_date="2026-01-09", messages=[question],
        )
    assert response == original
    assert attempts == ["POST"]
