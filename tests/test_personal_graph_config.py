"""Run Personal Full twice in one interpreter with all transports simulated."""

import json
import time
from copy import deepcopy

import pytest

from scripts import personal_full, personal_graph
from tests import test_budget_readiness
from tests.test_personal_bootstrap import install_graph_boundary
from tests.test_personal_deepseek_policy import install_personal_deepseek_wire
from tests.test_personal_full import identity_profile
from tradingagents import default_config, personal_research_conclusion
from tradingagents.analysis_budget import active_budget
from tradingagents.asset_configuration import RunAssetConfigurationError
from tradingagents.dataflows import config as dataflows
from tradingagents.dataflows.current_tushare_statements import CurrentTushareStatements
from tradingagents.dataflows.financial_dispatch import (
    FinancialDispatchCheckpointError,
    FinancialDispatchCheckpointFailureReason,
    FinancialToolDispatcher,
)
from tradingagents.graph import trading_graph

config = test_budget_readiness.config


@pytest.mark.parametrize("tickers", [("600895.SH", "600919.SH"), ("600919.SH", "600895.SH")])
def test_serial_personal_runs_keep_their_own_asset(tmp_path, monkeypatch, capsys, tickers):
    monkeypatch.setattr(
        default_config, "DEFAULT_CONFIG", dict(default_config.DEFAULT_CONFIG, analysis_max_calls=60)
    )
    before = dataflows.get_config()
    runs = set()
    for ticker in tickers:
        symbol = ticker.replace(".SH", ".SS")
        root = tmp_path / ticker
        trace = tmp_path / f"{ticker}.txt"
        monkeypatch.setattr(personal_full, "ROOT", root)
        install_graph_boundary(monkeypatch, symbol, trace)
        code = personal_full.main(["--ticker", ticker, "--run", "--tushare-points", "2000"])
        receipt = json.loads(capsys.readouterr().out)
        assert code in (0, 3) and receipt["report_written"]
        assert receipt["ticker"] == symbol
        assert 0 < receipt["model_attempts"] == trace.read_text().splitlines().count("model")
        folder = root / "reports" / "personal" / receipt["run_id"]
        assert json.loads((folder / "status.json").read_bytes()) == receipt
        assert symbol in (folder / receipt["report_relative_path"]).read_text("utf-8")
        runs.add(receipt["run_id"])
        assert active_budget() is None
        assert dataflows.get_config() == before
    assert len(runs) == 2


@pytest.mark.parametrize("failure", [RuntimeError, KeyboardInterrupt])
def test_constructor_exit_restores_previous_config(tmp_path, monkeypatch, config, failure):
    symbol = "600895.SS"
    identity_profile(tmp_path, config, symbol, "XSHG")
    settings = personal_graph.configured(config, symbol)
    settings["personal_verified_inputs"] = {}
    dataflows.set_config({"tool_vendors": {"custom": "previous"}})
    before = dataflows.get_config()
    seen = []

    def fail_client(**kwargs):
        seen.append(dataflows.get_config()["asset_configuration_signature"])
        raise failure

    monkeypatch.setattr(trading_graph, "create_llm_client", fail_client)
    args = (settings, symbol, "2024-02-29", tmp_path, (time.time(), time.monotonic()))
    if failure is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            personal_graph.run(*args)
    else:
        assert personal_graph.run(*args)["status"] == "failed"
    assert len(seen) == 1
    assert active_budget() is None
    assert dataflows.get_config() == before


def test_explicit_wrong_signature_still_stops_before_clients(tmp_path, monkeypatch, config):
    symbol = "600895.SS"
    identity_profile(tmp_path, config, symbol, "XSHG")
    settings = personal_graph.configured(config, symbol)
    settings["asset_configuration_signature"] = "asset-config:v1:" + "0" * 64
    settings.update(personal_mode="full", personal_verified_inputs={})
    before = dataflows.get_config()
    constructor = trading_graph.TradingAgentsGraph
    refusals = []

    def observe_constructor(**kwargs):
        try:
            return constructor(**kwargs)
        except RunAssetConfigurationError as exc:
            refusals.append(exc.diagnostic_code)
            raise

    monkeypatch.setattr(trading_graph, "TradingAgentsGraph", observe_constructor)
    monkeypatch.setattr(
        trading_graph, "create_llm_client", lambda **kw: pytest.fail("unexpected client")
    )
    receipt = personal_graph.run(
        settings, symbol, "2024-02-29", tmp_path, (time.time(), time.monotonic())
    )
    assert receipt["status"] == "failed" and not receipt["report_written"]
    assert receipt["failure_diagnostics"]["last_entered_stage"] == "graph_setup"
    assert refusals == ["asset_configuration_signature_mismatch"]
    assert dataflows.get_config() == before


@pytest.mark.parametrize("case", ["decision", "no_rating", "wrong_chain"])
def test_synthesis_stop_revalidates_this_runs_ledger(tmp_path, monkeypatch, capsys, case):
    monkeypatch.setattr(personal_full, "ROOT", tmp_path)
    monkeypatch.setitem(default_config.DEFAULT_CONFIG, "analysis_max_calls", 60)
    before = dataflows.get_config()
    trace = tmp_path / "transport.txt"
    scenario = "news_constraint" if case == "no_rating" else "synthesis_budget_stop"
    requests = install_personal_deepseek_wire(monkeypatch, trace, scenario)
    if case == "no_rating":
        # An unrated graph normally skips the synthesis model. Stop at that boundary.
        def stop(state, *args, **kwargs):
            assert state.get("trading_decision") is None
            active_budget().stop("deadline_exceeded")

        monkeypatch.setattr(personal_research_conclusion, "synthesize_personal_research", stop)

    exports = []
    rejections = []
    save = trading_graph.TradingAgentsGraph.save_reports

    def forbidden(*args, **kwargs):
        pytest.fail("recovery attempted financial work")

    def observe(graph, state, ticker, path):
        assert dataflows.get_config() == graph.config
        assert active_budget().receipt()["stop_reason"] == "deadline_exceeded"
        exports.append(trace.read_bytes())
        if case == "wrong_chain":
            ledger = deepcopy(state["financial_dispatch_ledger"])
            ledger["provider_chain_identities"][0]["provider_chain_identity"] = (
                "financial-provider-chain:v1:" + "0" * 64
            )
            state = dict(state, financial_dispatch_ledger=ledger)
        with monkeypatch.context() as guard:
            guard.setattr(FinancialToolDispatcher, "dispatch", forbidden)
            guard.setattr(CurrentTushareStatements, "__call__", forbidden)
            try:
                return save(graph, state, ticker, path)
            except FinancialDispatchCheckpointError as exc:
                rejections.append(exc.reason)
                raise

    monkeypatch.setattr(trading_graph.TradingAgentsGraph, "save_reports", observe)
    assert personal_full.main(["--ticker", "600895.SH", "--run", "--tushare-points", "2000"]) == 1
    receipt = json.loads(capsys.readouterr().out)
    folder = tmp_path / "reports" / "personal" / receipt["run_id"]
    assert json.loads((folder / "status.json").read_bytes()) == receipt
    assert receipt["status"] == "failed" and receipt["usage_final"]
    assert (receipt["stop_reason"], receipt["stop_stage"]) == ("deadline_exceeded", "research_synthesis")
    assert receipt["research_synthesis_reason"] == "session_stopped"
    assert "analysis_evidence" not in receipt and "supplement_attempts" not in receipt
    assert exports == [trace.read_bytes()]
    assert receipt["admitted_attempts"] == len(exports[0].splitlines())
    assert receipt["model_attempts"] == len(requests) == (8 if case == "no_rating" else 15)
    assert receipt["data_attempts"] == 13 and receipt["financial_attempts"] == 3
    assert active_budget() is None and dataflows.get_config() == before

    [original] = folder.rglob("decision-audit-*.json")
    exported = folder / "report/decision-audit.json"
    if case == "wrong_chain":
        assert rejections == [FinancialDispatchCheckpointFailureReason.PROVIDER_CHAIN_MISMATCH]
        assert not receipt["report_written"] and receipt["rating_status"] == "unavailable"
        assert not exported.exists() and not list(folder.rglob("complete_report.md"))
        return
    assert not rejections and receipt["report_written"]
    assert (folder / receipt["report_relative_path"]).is_file()
    assert exported.read_bytes() == original.read_bytes()
    audit = json.loads(original.read_bytes())
    assert receipt["decision_coverage"] == audit["terminal"]["coverage"]
    if case == "no_rating":
        assert receipt["rating_status"] == "no_rating" and audit["trading_decision"] is None
    else:
        assert receipt["rating_status"] == "validated_decision"
        assert audit["trading_decision"]["rating"] == "Hold"
