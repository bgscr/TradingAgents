"""Offline provider-boundary contracts. Request only synthetic Responses."""

import json

import pytest
import requests

from tradingagents.dataflows import (
    alpha_vantage_common as av,
    alpha_vantage_fundamentals as fundamentals,
    alpha_vantage_indicator as indicators,
    alpha_vantage_news as news,
    alpha_vantage_stock as stock,
    fred,
)

DAY = "2026-10-16"
DETAIL = "synthetic provider detail"


def response(status, text):
    result = requests.Response()
    result.status_code = status
    result.url = "https://fixture.invalid/synthetic"
    result.reason = DETAIL
    result._content = text.encode()
    return result


@pytest.fixture
def wire(monkeypatch):
    calls = []
    monkeypatch.setattr(av, "get_api_key", lambda: "fixture")
    monkeypatch.setattr(fred, "get_api_key", lambda: "fixture")

    def install(reply):
        def get(*args, **kwargs):
            calls.append(kwargs["timeout"])
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(requests, "get", get)
        return calls

    return install


@pytest.mark.parametrize("call", [
    lambda: fred.get_macro_data("cpi", DAY),
    lambda: news.get_news("ABC", DAY, DAY),
])
@pytest.mark.parametrize("status", [400, 401, 403, 429, 503])
def test_http_error_exposes_only_status(call, status, wire):
    calls = wire(response(status, json.dumps({"error_message": DETAIL})))
    with pytest.raises(RuntimeError) as error:
        call()
    assert str(error.value) == f"vendor_http_{status}"
    assert error.value.status_code == status and error.value.__context__ is None
    assert calls == [30]


@pytest.mark.parametrize("call", [
    lambda: fred.get_macro_data("cpi", DAY),
    lambda: news.get_news("ABC", DAY, DAY),
])
def test_transport_error_has_no_original_exception(call, wire):
    calls = wire(requests.ConnectionError(DETAIL))
    with pytest.raises(RuntimeError, match="^vendor_transport_error$") as error:
        call()
    assert error.value.__context__ is None and calls == [30]


@pytest.mark.parametrize("body,error,category", [
    ({"Information": "rate limit " + DETAIL}, av.AlphaVantageRateLimitError, "rate_limited"),
    ({"Note": "subscription " + DETAIL}, av.AlphaVantageEntitlementError, "permission_denied"),
    ({"Information": "invalid api key " + DETAIL}, av.AlphaVantageNotConfiguredError, "authentication_failed"),
    ({"Error Message": DETAIL}, ValueError, "provider_error"),
    ({"error": DETAIL}, ValueError, "provider_error"),
    ({"Note": DETAIL}, ValueError, "provider_notice"),
    ({"Information": [DETAIL]}, ValueError, "provider_notice"),
    ({"unrecognized": DETAIL}, ValueError, "invalid_response"),
])
def test_news_error_envelopes(body, error, category, wire):
    wire(response(200, json.dumps(body)))
    with pytest.raises(error) as caught:
        news.get_global_news(DAY, 7, 1)
    assert str(caught.value) == "Alpha Vantage: " + category


@pytest.mark.parametrize("body", [DETAIL, "{", "null", json.dumps({"error_code": 400, "error_message": DETAIL})])
def test_fred_invalid_payload(body, wire):
    wire(response(200, body))
    with pytest.raises(ValueError, match="^FRED: invalid_response$") as error:
        fred.get_macro_data("cpi", DAY)
    assert error.value.__context__ is None


@pytest.mark.parametrize("call,payload", [
    (lambda: news.get_news("ABC", DAY, DAY), {"items": "1", "feed": [{"title": "Note", "summary": "subscription"}]}),
    (lambda: fundamentals.get_fundamentals("ABC"), {"Symbol": "ABC", "Description": "Information about a subscription"}),
    (lambda: news.get_insider_transactions("ABC"), {"data": [{"transaction_date": DAY}]}),
    (lambda: fundamentals.get_balance_sheet("ABC"), {"annualReports": [], "quarterlyReports": []}),
])
def test_json_data_passes_unchanged(call, payload, wire):
    text = json.dumps(payload, indent=2)
    wire(response(200, text))
    assert call() == text


@pytest.mark.parametrize("endpoint,valid_payload", [
    ("NEWS_SENTIMENT", {"feed": []}),
    ("INSIDER_TRANSACTIONS", {"data": []}),
    ("OVERVIEW", {"Symbol": "ABC"}),
    ("BALANCE_SHEET", {"annualReports": []}),
    ("CASH_FLOW", {"quarterlyReports": []}),
    ("INCOME_STATEMENT", {"annualReports": []}),
])
def test_declared_json_shape(endpoint, valid_payload, wire):
    wire(response(200, "{}"))
    with pytest.raises(ValueError, match="^Alpha Vantage: invalid_response$"):
        av._make_api_request(endpoint, {})

    text = json.dumps({**valid_payload, "extra": "fixture"}, indent=2)
    wire(response(200, text))
    assert av._make_api_request(endpoint, {}) == text


@pytest.mark.parametrize("body,expected", [
    ("time,RSI\n2026-10-16,43.5", "2026-10-16: 43.5"),
    ("time,other\n2026-10-16,43.5", "Error: Alpha Vantage invalid_indicator_columns"),
    (DETAIL, "Error: Alpha Vantage indicator_unavailable"),
])
def test_direct_indicator(body, expected, wire, capsys):
    wire(response(200, body))
    assert expected in indicators.get_indicator("ABC", "rsi", DAY, 5)
    assert capsys.readouterr() == ("", "")


def test_direct_indicator_exception(wire, capsys):
    wire(requests.Timeout(DETAIL))
    assert indicators.get_indicator("ABC", "rsi", DAY, 5) == "Error: Alpha Vantage indicator_unavailable"
    assert capsys.readouterr() == ("", "")


def test_stock_valid_csv(wire):
    wire(response(200, "timestamp,close\n2026-10-16,1.25\n"))
    assert "2026-10-16,1.25" in stock.get_stock("ABC", DAY, DAY)


def test_stock_invalid_csv(wire, capsys):
    wire(response(200, "timestamp,close\nsynthetic-invalid-date,1\n"))
    with pytest.raises(ValueError, match="^Alpha Vantage: invalid_csv$"):
        stock.get_stock("ABC", DAY, DAY)
    assert capsys.readouterr() == ("", "")


def test_fred_failure_through_analyst_tool_and_log(monkeypatch, caplog):
    from copy import deepcopy
    from io import BytesIO

    from urllib3.response import HTTPResponse

    from tests.test_analysis_budget import config, install_network_denial
    from tests.test_budget_data import fake_wire, invoke_tool_graph
    from tradingagents.agents.utils.agent_utils import get_macro_indicators
    from tradingagents.analysis_budget import analysis_budget_scope
    from tradingagents.dataflows import config as runtime

    install_network_denial(monkeypatch)
    monkeypatch.setattr(runtime, "_config", deepcopy(runtime.get_config()))
    runtime.set_config({"tool_vendors": {"get_macro_indicators": "fred"}})
    monkeypatch.setenv("FRED_API_KEY", "synthetic-only")
    monkeypatch.setenv("NO_PROXY", "*")

    def unavailable(*_):
        return HTTPResponse(body=BytesIO(DETAIL.encode()), status=400, preload_content=False)

    sends = fake_wire(monkeypatch, unavailable)
    with analysis_budget_scope(config()) as budget:
        content = invoke_tool_graph(get_macro_indicators, {"indicator": "cpi", "curr_date": DAY})
    assert "DATA_UNAVAILABLE" in content and "vendor_http_400" in content
    assert "vendor_http_400" in caplog.text
    assert all(s not in content + caplog.text for s in (DETAIL, "synthetic-only", "?api_key="))
    assert budget.receipt()["data_attempts"] == len(sends) == 1


@pytest.mark.parametrize("reply,expected", [
    (response(200, "time,RSI\n2026-10-16,43.5"), "2026-10-16: 43.5"),
    (response(503, DETAIL), "Error: Alpha Vantage indicator_unavailable"),
])
def test_indicator_analyst_tool(reply, expected, wire, monkeypatch, capsys):
    from copy import deepcopy

    from tradingagents.agents.utils.agent_utils import get_indicators
    from tradingagents.dataflows import config as runtime

    monkeypatch.setattr(runtime, "_config", deepcopy(runtime.get_config()))
    runtime.set_config({"tool_vendors": {"get_indicators": "alpha_vantage"}})
    calls = wire(reply)
    text = get_indicators.invoke({"symbol": "ABC", "indicator": "rsi", "curr_date": DAY})
    assert expected in text and DETAIL not in text and "fixture.invalid" not in text
    assert calls == [30] and capsys.readouterr() == ("", "")


@pytest.mark.parametrize("payload,reason", [
    ({"items": "0", "feed": []}, "no_data"),
    ({"feed": [], "Information": "rate limit " + DETAIL}, "rate_limited"),
    ({"feed": [], "Error Message": DETAIL}, "provider_error"),
])
def test_alpha_stock_news_falls_back_and_keeps_the_run_circuit(monkeypatch, wire, payload, reason):
    from tradingagents.agents.utils.news_data_tools import get_news
    from tradingagents.dataflows import config, interface
    from tradingagents.dataflows.market_snapshot import authoritative_snapshot_run

    monkeypatch.setattr(config, "_config", config.preview_config({"tool_vendors": {"get_news": "alpha_vantage,second"}}))
    calls = wire(response(200, json.dumps(payload, indent=2)))
    fallback = []

    def second(*args):
        fallback.append(args)
        return "Secondary coverage"

    monkeypatch.setitem(interface.VENDOR_METHODS["get_news"], "second", second)
    with authoritative_snapshot_run():
        for call_id, expected in (("news-1", reason), ("news-2", "circuit_open")):
            message = get_news.invoke({
                "type": "tool_call", "name": "get_news", "id": call_id,
                "args": {"ticker": "ABC", "start_date": DAY, "end_date": DAY, "state": {}},
            })
            assert message.content == "Secondary coverage"
            assert message.tool_call_id == call_id
            first, selected = message.artifact["acquisition_outcomes"]
            assert first["provider"] == "alpha_vantage" and first["reason"] == expected
            assert selected["provider"] == "second"
            assert message.artifact["selected_artifact"]["raw_text"] == message.content
            assert DETAIL not in json.dumps(message.artifact)
    assert calls == [30] and fallback == [("ABC", DAY, DAY)] * 2


@pytest.mark.parametrize("feed", [[], [{"title": "Synthetic article"}]])
def test_alpha_stock_news_only_selects_nonempty_feed(monkeypatch, wire, feed):
    from tradingagents.agents.utils.news_data_tools import acquire_news
    from tradingagents.dataflows import config

    text = json.dumps({"feed": feed}, indent=2)
    calls = wire(response(200, text))
    monkeypatch.setattr(config, "_config", config.preview_config({"tool_vendors": {"get_news": "alpha_vantage"}}))
    result = acquire_news("ABC", DAY, DAY, tool_call_id="only", source_ref="news:ABC", capability="get_news")
    outcome, = result.outcomes
    assert calls == [30] and outcome.provider == "alpha_vantage"
    if feed:
        assert result.value == result.artifact.raw_text == text
    else:
        assert result.value is None and result.artifact is None
        assert outcome.reason.value == "no_data" and not outcome.retryable


def test_alpha_empty_feed_falls_back_on_plain_stock_news_path(monkeypatch, wire):
    from tradingagents.agents.utils.news_data_tools import get_news_legacy
    from tradingagents.dataflows import config, interface

    monkeypatch.setattr(config, "_config", config.preview_config({"tool_vendors": {"get_news": "alpha_vantage,second"}}))
    monkeypatch.setitem(interface.VENDOR_METHODS["get_news"], "second", lambda *args: "Secondary coverage")
    calls = wire(response(200, '{"feed":[]}'))
    assert get_news_legacy("ABC", DAY, DAY) == "Secondary coverage"
    assert calls == [30]


@pytest.mark.parametrize("feed", [[], [{"title": "Synthetic article"}]])
def test_global_news_falls_back_only_on_empty_feed(monkeypatch, wire, feed):
    from tradingagents.agents.utils.news_data_tools import get_global_news
    from tradingagents.dataflows import config, interface

    config.set_config({"tool_vendors": {"get_global_news": "alpha_vantage,yfinance"}})
    text = json.dumps({"items": str(len(feed)), "feed": feed}, indent=2)
    calls = wire(response(200, text))
    fallback = []

    def secondary(*args):
        fallback.append(args)
        return "Secondary coverage"

    monkeypatch.setitem(interface.VENDOR_METHODS["get_global_news"], "yfinance", secondary)
    content = get_global_news.invoke({"curr_date": DAY})
    assert content == (text if feed else "Secondary coverage")
    assert fallback == ([] if feed else [(DAY, None, None)])
    assert calls == [30]


def test_global_news_empty_without_configured_fallback(monkeypatch, wire):
    from tradingagents.agents.utils.news_data_tools import get_global_news
    from tradingagents.dataflows import config, interface

    config.set_config({"tool_vendors": {"get_global_news": "alpha_vantage"}})
    monkeypatch.setitem(interface.VENDOR_METHODS["get_global_news"], "yfinance",
                        lambda *args: pytest.fail("unconfigured fallback"))
    calls = wire(response(200, '{"items":"0","feed":[]}'))
    message = get_global_news.invoke({
        "type": "tool_call", "name": "get_global_news", "id": "global-1",
        "args": {"curr_date": DAY},
    })
    assert message.content.startswith("NO_DATA_AVAILABLE:")
    assert "empty news feed" in message.content
    assert message.artifact is None
    assert calls == [30]
