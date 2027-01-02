"""Personal Full boundaries, with all external inputs simulated."""

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import personal_full as personal, personal_graph
from tests import test_budget_readiness, test_tushare_current_incremental
from tests.test_personal_bootstrap import PERSONAL_LLM_ENV, clear_personal_llm_env

config = test_budget_readiness.config
rig = test_tushare_current_incremental.rig


@pytest.mark.parametrize(
    "ticker,canonical", [("600895.SH", "600895.SS"), ("000001.SZ", "000001.SZ")]
)
def test_clean_cli_without_config(tmp_path, ticker, canonical):
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "USERPROFILE"}
    }
    from shutil import copyfile

    root = tmp_path
    source = Path(__file__).resolve().parents[1]
    for name in (
        "cli/__init__.py",
        "cli/_personal_local.py",
        "scripts/personal_full.py",
        "scripts/personal_graph.py",
        "scripts/personal_bootstrap.py",
        "scripts/personal_observations.py",
        "scripts/project_credentials.py",
        "tradingagents/__init__.py",
        "tradingagents/default_config.py",
        "tradingagents/dataflows/__init__.py",
        "tradingagents/dataflows/symbol_utils.py",
        "tradingagents/dataflows/crypto_universe.py",
        "tradingagents/dataflows/errors.py",
    ):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        copyfile(source / name, root / name)
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(root / "scripts/personal_full.py"),
            "--ticker",
            ticker,
            "--check-only",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        timeout=25,
    )
    receipt = json.loads(result.stdout)
    assert result.returncode == 2
    assert receipt["ticker"] == canonical and len(receipt["analysts"]) == 4
    assert receipt["missing_credentials"] == ["TUSHARE_TOKEN", "DEEPSEEK_API_KEY"]
    assert receipt["cache_issue"] == "market_cache_missing"
    assert receipt["preflight_ready"] is False


def test_market_boundaries(tmp_path):
    from datetime import date, timedelta, timezone
    from types import SimpleNamespace

    from tradingagents.market_history.calendar import MarketSession, MarketSessionStatus

    now = datetime.fromisoformat("2026-11-27T14:00:00+08:00")
    days = [date(2026, 11, 26), date(2026, 11, 27)]
    calendar = SimpleNamespace(
        timezone_name="Asia/Shanghai",
        observed_at=now,
        sessions=tuple(MarketSession(d, MarketSessionStatus.OPEN) for d in days),
    )
    assert personal.selected_session(calendar, now) == days[0]
    assert personal.selected_session(calendar, now + timedelta(hours=2)) == days[1]
    with pytest.raises(ValueError, match="calendar_not_current"):
        personal.selected_session(calendar, now + timedelta(days=1))
    calendar.sessions = calendar.sessions[:1]
    with pytest.raises(ValueError, match="calendar_coverage_missing"):
        personal.selected_session(calendar, now)
    for value in ["NVDA", "510500.SH", "123456.SZ", "600895.SZ", "../../600895.SH"]:
        with pytest.raises(ValueError, match="unsupported_equity"):
            personal.check(value, {}, {}, datetime.now(timezone.utc))


def test_stock_close_requires_matching_current_payload(tmp_path, rig):
    from datetime import timedelta
    from types import SimpleNamespace

    from tests.test_tushare_current_incremental import DAYS, NOW, SYMBOL
    from tradingagents.budget_readiness import _readonly_history
    from tradingagents.dataflows.config import get_config
    from tradingagents.market_history.calendar import MarketSession, MarketSessionStatus

    _, load, calls, *_ = rig
    day = DAYS[-1]
    load(day, day)
    calendar = SimpleNamespace(
        timezone_name="Asia/Shanghai", sessions=[MarketSession(day, MarketSessionStatus.OPEN)]
    )
    count = len(calls)
    with _readonly_history(get_config()) as store:
        assert personal.cached_close(store, SYMBOL, calendar, day, NOW, 86400)
        assert not personal.cached_close(store, "000001.SZ", calendar, day, NOW, 86400)
        assert not personal.cached_close(
            store, SYMBOL, calendar, day, NOW + timedelta(days=2), 86400
        )
    assert len(calls) == count


def test_scrapers_and_children_disabled_at_source(monkeypatch):
    from requests import Request, RequestException, Session

    from tradingagents.agents.analysts import sentiment_analyst
    from tradingagents.dataflows import interface

    with personal_graph.personal_sources():
        assert "未采集" in sentiment_analyst.get_china_a_local_sentiment("600895.SH", "", "")
        assert (
            interface.get_china_a_enhancements_for_categories(
                "600895.SH", "", "basic", {"flow_sentiment"}
            )
            == ""
        )
        with pytest.raises(RequestException, match="optional_source_disabled"):
            Session().send(Request("GET", "https://example.invalid").prepare())
        with pytest.raises(PermissionError, match="external_helper_disabled"):
            subprocess.Popen(["unavailable-example"])


def test_local_payload_members_and_owner_are_checked_before_resolution(tmp_path, config):
    from tradingagents.market_history.store import MarketHistoryStore

    payload = Path(config["market_history_payload_root"])
    payload.mkdir()
    original = tmp_path / "ordinary-fixture.txt"
    original.write_text("synthetic", encoding="utf-8")
    os.link(original, payload / ".market-history-database-owner")
    with pytest.raises(ValueError, match="linked_local_path"):
        personal.check_store_paths(config)
    os.link(original, payload / "member")
    with personal_graph.local_payloads(), pytest.raises(ValueError, match="linked_local_path"):
        MarketHistoryStore._checked_path(payload, Path("member"))


def test_project_credentials_use_one_local_source(tmp_path, monkeypatch):
    from scripts.project_credentials import ProjectCredentialError

    monkeypatch.setattr(personal, "ROOT", tmp_path)
    for key in personal.KEYS:
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(
        "TUSHARE_TOKEN=example-one\nDEEPSEEK_API_KEY=example-two\n", encoding="ascii"
    )
    assert all(personal.credentials().values())
    with (tmp_path / ".env").open("a", encoding="ascii") as stream:
        stream.write("TUSHARE_TOKEN=example-three\n")
    with pytest.raises(ProjectCredentialError, match="duplicate_key"):
        personal.credentials()


@pytest.fixture
def entry_preferences(monkeypatch):
    values, reads = {}, []

    def get(name, default=None):
        assert name in PERSONAL_LLM_ENV
        reads.append(name)
        return values.get(name, default)

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected path, credential or research access")

    monkeypatch.setattr(personal, "os", SimpleNamespace(environ=SimpleNamespace(get=get)))
    monkeypatch.setattr(personal, "local_path", forbidden)
    monkeypatch.setattr(personal, "credentials", forbidden)
    monkeypatch.setattr(personal_graph, "run", forbidden)
    return values, reads


@pytest.mark.parametrize("mode", ["--check-only", "--run"])
@pytest.mark.parametrize("extra", [
    (), ("--basic",), ("--prepared-data",), ("--basic", "--prepared-data"),
    ("--supplement-evidence", "--supplement-replay-sha256", "a" * 64),
    ("--fetch-eastmoney-ratio", "--tushare-points", "5000"),
])
@pytest.mark.parametrize(("selection", "blocked"), [
    ({}, False),
    (dict.fromkeys(PERSONAL_LLM_ENV, ""), False),
    ({"TRADINGAGENTS_QUICK_THINK_LLM": "deepseek-flash"}, False),
    ({"TRADINGAGENTS_LLM_PROVIDER": "DeepSeek",
      "TRADINGAGENTS_LLM_BACKEND_URL": "https://api.deepseek.com"}, False),
    ({"TRADINGAGENTS_LLM_PROVIDER": "deepseek",
      "TRADINGAGENTS_LLM_BACKEND_URL": "https://api.deepseek.com/v1",
      "TRADINGAGENTS_QUICK_THINK_LLM": "deepseek-v4-flash",
      "TRADINGAGENTS_DEEP_THINK_LLM": "deepseek-v4-pro"}, False),
    ({"TRADINGAGENTS_LLM_PROVIDER": "OpenAI"}, True),
    ({"TRADINGAGENTS_LLM_PROVIDER": "openai",
      "TRADINGAGENTS_QUICK_THINK_LLM": "deepseek-v4-flash"}, True),
    ({"TRADINGAGENTS_QUICK_THINK_LLM": "gpt-6.3-astra"}, True),
    ({"TRADINGAGENTS_LLM_PROVIDER": "deepseek",
      "TRADINGAGENTS_DEEP_THINK_LLM": "gpt-6.2-sol"}, True),
    ({"TRADINGAGENTS_LLM_BACKEND_URL": "https://api.openai.com/v1"}, True),
    ({"TRADINGAGENTS_LLM_PROVIDER": "deepseek",
      "TRADINGAGENTS_LLM_BACKEND_URL": "https://api.deepseek.com.invalid/private-marker"}, True),
    ({"TRADINGAGENTS_LLM_BACKEND_URL": "https://api.deepseek.com/v1/"}, True),
    ({"TRADINGAGENTS_LLM_PROVIDER": "synthetic-private-marker"}, True),
])
def test_personal_llm_selection(monkeypatch, capsys, entry_preferences, mode, extra, selection, blocked):
    values, _ = entry_preferences
    values.update(selection)
    args = ["--ticker", "600895.SH", mode, *extra]
    if not blocked:
        class ReachedLocalPreflight(Exception):
            pass

        def first_path(_):
            raise ReachedLocalPreflight

        monkeypatch.setattr(personal, "local_path", first_path)
        with pytest.raises(ReachedLocalPreflight):
            personal.main(args)
        return

    assert personal.main(args) == 2
    output = capsys.readouterr()
    assert output.err == ""
    assert output.out == json.dumps({
        "status": "not_started", "error": "personal_llm_selection_unsupported",
        "preflight_ready": False, "report_written": False, "rating_status": "not_run",
        "admitted_attempts": 0, "data_attempts": 0, "financial_attempts": 0, "model_attempts": 0,
    }) + "\n"


@pytest.mark.parametrize("mode", ["--check-only", "--run"])
def test_points_precede_llm_selection(capsys, entry_preferences, mode):
    values, reads = entry_preferences
    values["TRADINGAGENTS_LLM_PROVIDER"] = "openai"
    args = ["--ticker", "600895.SH", mode, "--fetch-eastmoney-ratio"]
    with pytest.raises(SystemExit) as exc:
        personal.main([*args, "--tushare-points", "-1"])
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert not output.out and "--tushare-points must be nonnegative" in output.err
    for extra in ([], ["--tushare-points", "4999"]):
        assert personal.main([*args, *extra]) == 2
        output = capsys.readouterr()
        assert not output.err
        assert json.loads(output.out)["error"] == "moneyflow_dc_points_requirement"
    assert not reads


def test_archival_replay_ignores_llm_selection(monkeypatch, capsys, entry_preferences):
    values, reads = entry_preferences
    values["TRADINGAGENTS_LLM_PROVIDER"] = "openai"

    def replay(root, ticker, run_id, digest):
        assert (ticker, run_id, digest) == ("600895.SH", "a" * 32, "b" * 64)
        return {"status": "synthetic_replay"}

    monkeypatch.setitem(sys.modules, "scripts.personal_media_replay", SimpleNamespace(replay=replay))
    assert personal.main([
        "--ticker", "600895.SH", "--replay-archival-media",
        "--media-run-id", "a" * 32, "--media-packet-sha256", "b" * 64,
    ]) == 0
    output = capsys.readouterr()
    assert not output.err and json.loads(output.out) == {"status": "synthetic_replay"}
    assert not reads


def test_refuse_unconfigured_provider_before_graph():
    with pytest.raises(ValueError, match="deepseek_configuration_required"):
        personal_graph.prepare({"llm_provider": "other"}, "600895.SS", "2026-11-26")
    with pytest.raises(ValueError, match="deepseek_model_selection_required"):
        personal_graph.prepare({"llm_provider": "deepseek"}, "000001.SZ", "2026-11-26")


@pytest.mark.parametrize(
    "stop_at,error,expected_reason,expected_stage",
    [
        ("deadline", "deadline_exceeded", "deadline_exceeded", "graph_setup"),
        (
            "construction",
            "preparation_network_forbidden",
            "preparation_network_forbidden",
            "graph_setup",
        ),
        ("propagate", "deadline_exceeded", "deadline_exceeded", "graph_execution"),
        ("propagate", "call_limit_exceeded", "call_limit_exceeded", "graph_execution"),
        (
            "propagate",
            "uncovered_data_transport_settings",
            "uncovered_data_transport_settings",
            "graph_execution",
        ),
        ("propagate", "financial_cache_stale", "financial_cache_stale", "graph_execution"),
        ("propagate", "unreviewed", "unknown", "graph_execution"),
        ("publication", "deadline_exceeded", "deadline_exceeded", "report_publication"),
        ("propagate", None, None, None),
    ],
)
def test_personal_graph_failure_receipt(
    tmp_path, monkeypatch, capsys, stop_at, error, expected_reason, expected_stage
):
    from tradingagents.analysis_budget import AnalysisBudgetStopped
    from tradingagents.graph import trading_graph
    from tradingagents.terminal_contract import TerminalContract

    private_details = "fixture-token fixture-private-path fixture-provider-response"

    def stop():
        print(private_details, file=sys.stderr)
        cause = RuntimeError(private_details)
        if error is None:
            raise cause
        reason = private_details if error == "unreviewed" else error
        raise AnalysisBudgetStopped(reason) from cause

    class FixtureGraph:
        def __init__(self, **kwargs):
            if stop_at == "construction":
                stop()
            self.graph = SimpleNamespace(with_config=lambda **kwargs: self.graph)
            self.last_analysis_budget = {
                "admitted_attempts": 10,
                "data_attempts": 10,
                "model_attempts": 0,
            }

        def propagate(self, ticker, day):
            if stop_at == "propagate":
                stop()
            return {"terminal_contract": {}}, None

        def save_reports(self, state, ticker, output):
            stop()

    monkeypatch.setattr(trading_graph, "TradingAgentsGraph", FixtureGraph)
    if stop_at == "publication":
        monkeypatch.setattr(TerminalContract, "model_validate", lambda _: None)
    elapsed = 120 if stop_at == "deadline" else 0
    receipt = personal_graph.run(
        {
            "analysis_timeout_seconds": 60,
            "analysis_budget_enabled": True,
            "personal_verified_inputs": {},
        },
        "600895.SS",
        "2026-11-26",
        tmp_path,
        (time.time() - elapsed, time.monotonic() - elapsed),
    )

    path = tmp_path / receipt["run_id"] / "status.json"
    raw = path.read_text(encoding="utf-8")
    assert json.loads(raw) == receipt
    assert receipt["status"] == "failed" and receipt["report_written"] is False
    assert receipt["rating_status"] == "unavailable"
    assert list(path.parent.iterdir()) == [path]
    if error is None:
        assert receipt["error"] == "research_or_publication_failed"
        assert "stop_reason" not in receipt and "stop_stage" not in receipt
    else:
        assert receipt["error"] == "research_budget_or_transport_stopped"
        assert receipt["stop_reason"] == expected_reason
        assert receipt["stop_stage"] == expected_stage
    assert "failure_diagnostics" not in receipt  # No Personal Full callbacks in this fixture.
    if stop_at in ("propagate", "publication"):
        assert receipt["admitted_attempts"] == receipt["data_attempts"] == 10
        assert receipt["model_attempts"] == 0
    for marker in private_details.split():
        assert marker not in raw
    assert capsys.readouterr() == ("", "")


def identity_profile(tmp_path, config, symbol, venue):
    from hashlib import sha256

    registry = {
        "schema_version": "1.0",
        "registry_id": "synthetic",
        "rows": [
            {
                "canonical_symbol": symbol,
                "venue": venue,
                "instrument_kind": "equity",
                "currency": "CNY",
                "provenance": {
                    "provider": "synthetic",
                    "source_ref": "synthetic:registry",
                    "retrieved_at": "2024-01-01T00:00:00Z",
                },
            }
        ],
    }
    path = tmp_path / "registry.json"
    path.write_bytes(json.dumps(registry).encode())
    config.update(
        instrument_identity_registry_path=str(path),
        instrument_identity_registry_sha256=sha256(path.read_bytes()).hexdigest(),
        llm_provider="deepseek",
        deep_think_llm="deepseek-example",
        quick_think_llm="deepseek-example",
        backend_url=None,
        market_data_vendors={"cn_a": {"core_stock_apis": "tushare"}},
    )


def synthetic_account(config):
    from datetime import timedelta, timezone

    from tradingagents.market_history.config import (
        MarketHistoryConfig,
        provider_request_authority_config,
    )
    from tradingagents.market_history.coordinator import (
        ProviderRequestCoordinator,
        upstream_service_identity_for_provider,
    )
    from tradingagents.market_history.store import MarketHistoryStore

    authority = provider_request_authority_config(MarketHistoryConfig.from_mapping(config))
    with MarketHistoryStore.open(authority) as store:
        coordinator = ProviderRequestCoordinator(store)
        service, name = upstream_service_identity_for_provider("tushare")
        coordinator.register_upstream_service(service, name)
        coordinator.configure_operator_ceiling(
            upstream_service_id=service,
            minimum_interval=timedelta(seconds=3),
            allow_prewarming=False,
            configured_at=datetime.now(timezone.utc),
        )


def synthetic_market(config, symbol, venue, first, day, observed, through=None):
    from dataclasses import replace
    from datetime import timedelta

    import pandas as pd

    from tests.test_tushare_sse_prepared_calendar import publication, rows
    from tradingagents.dataflows import tushare_market_history as market
    from tradingagents.market_history.config import MarketHistoryConfig
    from tradingagents.market_history.current_incremental import load_current_history
    from tradingagents.market_history.store import MarketHistoryStore

    exchange = {"XSHG": "SSE", "XSHE": "SZSE"}[venue]
    through = through or day
    values = rows(first, through, exchange)
    for row in values:
        instant = datetime.strptime(row["cal_date"], "%Y%m%d")
        row["pretrade_date"] = (instant - timedelta(days=1)).strftime("%Y%m%d")
    from tradingagents.market_history.current_cache import bind_prepared_publication

    calendar, _ = publication(values, start=first, end=through, symbol=symbol)
    calendar = bind_prepared_publication(calendar, exchange)
    code = symbol.replace(".SS", ".SH")
    binding, instrument = market.history_binding(symbol)
    base = {"ts_code": code, "trade_date": day.strftime("%Y%m%d")}
    candidate = market._candidate(
        pd.DataFrame([dict(base, open="11", high="13", low="10", close="12", vol="10")]),
        pd.DataFrame([dict(base, adj_factor="1")]),
        pd.DataFrame(),
        pd.DataFrame([row for row in values if row["cal_date"] == base["trade_date"]]),
        binding=binding,
        instrument=instrument,
        ts_code=code,
        exchange=exchange,
        start=day,
        end=day,
        observed_at=observed,
    )
    with MarketHistoryStore.open(MarketHistoryConfig.from_mapping(config)) as store:
        store.publish_session_calendar(replace(calendar, observed_at=observed))
        load_current_history(
            store,
            symbol,
            str(day),
            str(day),
            acquire=lambda *_: candidate,
            acquire_calendar=lambda *_: pytest.fail("unexpected calendar acquisition"),
            now=observed,
        )


def test_verified_profile_requires_real_cache_coverage(tmp_path, config):
    from tests.test_budget_readiness import END, SYMBOL, publish_calendar, publish_statements
    from tradingagents.budget_readiness import BudgetReadinessError, _financial_identity

    identity_profile(tmp_path, config, SYMBOL, "XSHG")
    publish_calendar(config)
    with pytest.raises(BudgetReadinessError):
        personal_graph.prepare(config, SYMBOL, str(END))
    publish_statements(config, _financial_identity(config, SYMBOL, None))
    with pytest.raises(ValueError, match="personal_account_policy_required"):
        personal_graph.prepare(config, SYMBOL, str(END))
    synthetic_account(config)
    ready = personal_graph.prepare(config, SYMBOL, str(END))
    assert ready["financial_cache_only"] is True and ready["llm_max_retries"] == 0
    assert ready["analysis_max_calls"] <= 60 and ready["analysis_timeout_seconds"] <= 1200
    assert ready["evidence_gate_mode"] == "enforce"


@pytest.mark.parametrize("symbol,venue", [("600895.SS", "XSHG"), ("000001.SZ", "XSHE")])
def test_real_personal_graph_to_chinese_report(
    tmp_path, monkeypatch, capsys, config, symbol, venue
):
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected network or child-process attempt")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    from langchain_core.callbacks import BaseCallbackHandler

    from tests.test_budget_readiness import END, START, publish_statements
    from tests.test_decision_graph_v2 import HORIZON, _FixtureBoundaryLLM, _permitted_policy_case
    from tradingagents import default_config
    from tradingagents.agents.analysts import sentiment_analyst as sentiment
    from tradingagents.agents.schemas import SentimentReport
    from tradingagents.analysis_budget import active_budget
    from tradingagents.budget_readiness import _financial_identity
    from tradingagents.dataflows import config as active_config
    from tradingagents.dataflows.acquisition import AcquisitionResult
    from tradingagents.graph import trading_graph

    date = str(END)
    identity_profile(tmp_path, config, symbol, venue)
    observed = datetime.fromisoformat(date + "T16:30:00+08:00")
    synthetic_market(config, symbol, venue, START, END, observed)
    publish_statements(config, _financial_identity(config, symbol, None), empty=True)
    synthetic_account(config)
    monkeypatch.setattr(default_config, "DEFAULT_CONFIG", config)
    monkeypatch.setattr(active_config, "_config", config)
    clear_personal_llm_env(monkeypatch)
    for key in personal.TRANSPORT_OVERRIDES:
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(key.lower(), raising=False)
    policy, _, selection, evidence = _permitted_policy_case(
        symbol=symbol, venue=venue, currency="CNY", trade_date=date
    )

    class Model(_FixtureBoundaryLLM):
        def invoke(self, prompt):
            from langchain_core.messages import AIMessage

            return AIMessage(content="合成研究讨论，仅用于本地回归。")

        def bind_tools(self, tools):
            from langchain_core.messages import AIMessage
            from langchain_core.runnables import RunnableLambda

            return RunnableLambda(
                lambda _: AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "AnalystEvidenceReport",
                            "id": "synthetic-analyst",
                            "type": "tool_call",
                            "args": {
                                "report_markdown": "合成分析记录：已标明资料覆盖范围。",
                                "material_claims": [],
                            },
                        }
                    ],
                )
            )

        def with_structured_output(self, schema, **kwargs):
            if schema is SentimentReport:
                return SimpleNamespace(
                    invoke=lambda prompt: SentimentReport(
                        overall_band="Neutral",
                        overall_score=5,
                        confidence="low",
                        narrative="合成情绪资料不足。",
                    )
                )
            return super().with_structured_output(schema, **kwargs)

    monkeypatch.setattr(
        sentiment, "acquire_news", lambda *a, **kw: AcquisitionResult(None, None, ())
    )
    visited = set()

    class Trace(BaseCallbackHandler):
        def on_chain_start(self, serialized, inputs, *, metadata=None, **kwargs):
            visited.add((metadata or {}).get("langgraph_node"))

    class FixtureGraph(trading_graph.TradingAgentsGraph):
        def __init__(self, *, selected_analysts, config, instrument_symbol):
            assert selected_analysts == personal_graph.ANALYSTS and instrument_symbol == symbol
            assert active_budget() is not None
            super().__init__(
                selected_analysts=selected_analysts,
                config=config,
                instrument_symbol=symbol,
                decision_policy=policy,
                decision_horizon=HORIZON,
            )
            self.graph = self.graph.with_config(callbacks=[Trace()])

        def resolve_evidence_state(self, ticker, trade_date):
            assert (ticker, trade_date) == (symbol, date)
            return evidence

    monkeypatch.setattr(
        trading_graph,
        "create_llm_client",
        lambda **kw: SimpleNamespace(get_llm=lambda: Model(selection)),
    )
    monkeypatch.setattr(trading_graph, "TradingAgentsGraph", FixtureGraph)
    monkeypatch.setattr(personal, "ROOT", tmp_path)

    class MarketClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return observed.astimezone(tz)

    monkeypatch.setattr(personal, "datetime", MarketClock)
    for key in personal.KEYS:
        monkeypatch.setenv(key, "synthetic-example")
    assert personal.main(["--ticker", symbol, "--check-only", "--prepared-data"]) == 0
    preflight = json.loads(capsys.readouterr().out)
    assert preflight["stock_close_verified"] and preflight["exchange_session"] == date
    assert personal.main(["--ticker", symbol, "--run", "--prepared-data"]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["outcome"] == "trading_decision" and receipt["report_written"] is True
    assert (
        receipt["admitted_attempts"] == receipt["model_attempts"] == receipt["data_attempts"] == 0
    )
    assert {
        "Market Analyst",
        "Sentiment Analyst",
        "News Analyst",
        "Fundamentals Analyst",
        "Bull Researcher",
        "Bear Researcher",
        "Research Manager",
        "Trader",
        "Aggressive Analyst",
        "Conservative Analyst",
        "Neutral Analyst",
        "Portfolio Manager",
        "Decision Gate",
    } <= visited, visited
    published = (
        tmp_path / "reports" / "personal" / receipt["run_id"] / receipt["report_relative_path"]
    )
    report = published.read_text(encoding="utf-8")
    assert symbol in report and "决" in report and "合成分析记录" in report
    assert receipt == json.loads(
        (tmp_path / "reports" / "personal" / receipt["run_id"] / "status.json").read_text(
            encoding="utf-8"
        )
    )


@pytest.mark.parametrize(
    "failure,stage,category,last_completed,last_failed",
    [
        ("manager", "graph_execution", "unknown", "bear", "research_manager"),
        ("between_roles", "graph_execution", "unknown", "bear", None),
        ("publication", "report_publication", "os_error", "research_manager", None),
        ("budget_manager", "graph_execution", "budget_stopped", "bear", "research_manager"),
        ("budget_between", "graph_execution", "budget_stopped", "bear", None),
        ("budget_before", "graph_execution", "budget_stopped", None, None),
    ],
)
def test_personal_full_failure_progress(
    tmp_path, monkeypatch, capsys, failure, stage, category, last_completed, last_failed
):
    from langgraph.graph import END, START, StateGraph
    from tradingagents.analysis_budget import AnalysisBudgetStopped
    from tradingagents.graph import trading_graph
    from tradingagents.terminal_contract import TerminalContract

    private = "synthetic-private-body synthetic-provider-error"
    observed = []

    def bear(value):
        observed.append("bear")
        return value

    def manager(value):
        observed.append("research_manager")
        if failure == "manager":
            raise RuntimeError(private)
        if failure == "budget_manager":
            raise AnalysisBudgetStopped("call_limit_exceeded")
        return value

    class FixtureGraph:
        deep_thinking_llm = None

        def __init__(self, **kwargs):
            workflow = StateGraph(str)
            workflow.add_node("Bear Researcher", bear)
            workflow.add_edge(START, "Bear Researcher")
            if failure in ("between_roles", "budget_between"):
                workflow.add_edge("Bear Researcher", END)
            else:
                workflow.add_node("Research Manager", manager)
                workflow.add_edge("Bear Researcher", "Research Manager")
                workflow.add_edge("Research Manager", END)
            self.graph = workflow.compile()

        def _run_graph(self):
            if failure == "budget_before":
                raise AnalysisBudgetStopped("call_limit_exceeded")
            self.graph.invoke(private)
            if failure == "budget_between":
                raise AnalysisBudgetStopped("call_limit_exceeded")
            if failure == "between_roles":
                raise RuntimeError(private)
            empty = {"covered_count": 0, "total_count": 0, "ratio": 0.0}
            terminal = TerminalContract.model_validate({
                "lifecycle_status": "completed", "terminal_outcome_kind": "analysis_outcome",
                "analysis_outcome_sha256": "0" * 64, "evidence_integrity_status": "insufficient",
                "coverage": dict.fromkeys(("source_availability", "validated_facts", "decision_assertions"), empty),
            })
            return {"terminal_contract": terminal.model_dump(mode="json")}, None

        def propagate(self, ticker, day):
            try:
                return self._run_graph()
            finally:
                self.last_analysis_budget = {"admitted_attempts": 0, "data_attempts": 0, "model_attempts": 0}

        def save_reports(self, state, ticker, output):
            observed.append("publication")
            raise OSError(private)

    monkeypatch.setattr(trading_graph, "TradingAgentsGraph", FixtureGraph)
    receipt = personal_graph.run(
        {"personal_mode": "full", "personal_verified_inputs": {}, "analysis_timeout_seconds": 60,
         "analysis_budget_enabled": True}, "600895.SS", "2026-11-26", tmp_path,
        (time.time(), time.monotonic()),
    )
    expected = {"last_entered_stage": stage, "category": category}
    if last_completed:
        expected["last_completed_role_node"] = last_completed
    if last_failed:
        expected["last_failed_role_node"] = last_failed
    calls = ["bear"] if failure in ("between_roles", "budget_between") else ["bear", "research_manager"]
    if failure == "budget_before":
        calls = []
    assert observed == calls + (["publication"] if failure == "publication" else [])
    assert receipt["failure_diagnostics"] == expected
    if category == "budget_stopped":
        assert receipt["error"] == "research_budget_or_transport_stopped"
        assert receipt["stop_reason"] == "call_limit_exceeded" and receipt["stop_stage"] == stage
    else:
        assert receipt["error"] == "research_or_publication_failed"
    assert receipt["status"] == "failed"
    assert receipt["rating_status"] == "unavailable" and not receipt["report_written"]
    assert receipt["usage_final"] is True
    assert receipt["admitted_attempts"] == receipt["model_attempts"] == receipt["data_attempts"] == 0
    folder = tmp_path / receipt["run_id"]
    path = folder / "status.json"
    assert list(folder.iterdir()) == [path]
    raw = path.read_text(encoding="utf-8")
    assert json.loads(raw) == receipt and all(word not in raw for word in private.split())
    assert capsys.readouterr() == ("", "")
