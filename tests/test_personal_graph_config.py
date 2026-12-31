"""Run Personal Full twice in one interpreter with all transports simulated."""

import json
import time

import pytest

from scripts import personal_full, personal_graph
from tests import test_budget_readiness
from tests.test_personal_bootstrap import install_graph_boundary
from tests.test_personal_full import identity_profile
from tradingagents import default_config
from tradingagents.analysis_budget import active_budget
from tradingagents.asset_configuration import RunAssetConfigurationError
from tradingagents.dataflows import config as dataflows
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
