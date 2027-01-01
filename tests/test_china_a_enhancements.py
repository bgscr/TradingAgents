from datetime import datetime, timezone

import pandas as pd
import pytest


@pytest.mark.unit
def test_basic_preset_returns_empty_for_china_a():
    from tradingagents.dataflows.china_a_enhancements import get_china_a_enhancements

    assert get_china_a_enhancements("600895.SS", "2026-06-30", "basic") == ""


@pytest.mark.unit
def test_non_china_symbol_returns_empty():
    from tradingagents.dataflows.china_a_enhancements import get_china_a_enhancements

    assert get_china_a_enhancements("AAPL", "2026-06-30", "all") == ""


@pytest.mark.unit
def test_flow_sentiment_snapshot_limits_records(monkeypatch, tmp_path):
    import tradingagents.dataflows.config as config_module
    from tradingagents.dataflows import china_a_enhancements as enh
    from tradingagents.dataflows.config import set_config

    config_module._config = None
    set_config({"data_cache_dir": str(tmp_path)})

    fund_flow = pd.DataFrame(
        {
            "date": [f"2026-06-{day:02d}" for day in range(20, 31)],
            "close": [30 + day for day in range(11)],
            "pct_change": [1.0] * 11,
            "main_net_inflow": [1000 * day for day in range(11)],
            "main_net_ratio": [2.5] * 11,
        }
    )
    monkeypatch.setattr(enh.ak, "stock_individual_fund_flow", lambda stock, market: fund_flow)
    monkeypatch.setattr(enh.ak, "stock_lhb_detail_em", lambda start_date, end_date: pd.DataFrame())
    monkeypatch.setattr(enh.ak, "stock_margin_detail_sse", lambda date: pd.DataFrame())
    monkeypatch.setattr(
        enh.ak,
        "stock_hot_rank_latest_em",
        lambda symbol: pd.DataFrame({"rank": [287], "code": ["600895"]}),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_hot_keyword_em",
        lambda symbol: pd.DataFrame({"title": ["chipmaking", "zhangjiang"]}),
    )

    out = enh.get_china_a_enhancements("600895.SS", "2026-06-30", "flow_sentiment")

    assert "## China A-share Enhancement Snapshot" in out
    assert "Preset: flow_sentiment" in out
    assert "stock_individual_fund_flow" in out
    assert out.count("Source:") <= 8


@pytest.mark.unit
def test_flow_sentiment_snapshot_caps_total_source_labeled_lines(monkeypatch, tmp_path):
    import tradingagents.dataflows.config as config_module
    from tradingagents.dataflows import china_a_enhancements as enh
    from tradingagents.dataflows.config import set_config

    config_module._config = None
    set_config({"data_cache_dir": str(tmp_path)})

    monkeypatch.setattr(
        enh.ak,
        "stock_individual_fund_flow",
        lambda stock, market: pd.DataFrame(
            {
                "date": [f"2026-06-{day:02d}" for day in range(26, 31)],
                "close": [40, 41, 42, 43, 44],
                "pct_change": [1, 1, 1, 1, 1],
                "main_net_inflow": [10, 11, 12, 13, 14],
                "main_net_ratio": [2, 2, 2, 2, 2],
            }
        ),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_lhb_detail_em",
        lambda start_date, end_date: pd.DataFrame(
            {
                "code": ["600895", "600895", "600895"],
                "date": ["2026-06-28", "2026-06-29", "2026-06-30"],
                "reason": ["reason-1", "reason-2", "reason-3"],
                "net_buy": ["1", "2", "3"],
            }
        ),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_margin_detail_sse",
        lambda date: pd.DataFrame(
            {
                "code": ["600895", "600895"],
                "financing_balance": ["100", "101"],
                "securities_lending_balance": ["10", "11"],
            }
        ),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_hot_rank_latest_em",
        lambda symbol: pd.DataFrame({"rank": [12]}),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_hot_keyword_em",
        lambda symbol: pd.DataFrame({"title": ["chipmaking", "zhangjiang", "semiconductor"]}),
    )

    out = enh.get_china_a_enhancements("600895.SS", "2026-06-30", "flow_sentiment")
    source_lines = [
        line
        for line in out.splitlines()
        if line.startswith("- Source:") or line.startswith("- Source unavailable:")
    ]

    assert len(source_lines) <= enh.MAX_SOURCE_LINES
    assert any("stock_individual_fund_flow" in line for line in source_lines)


@pytest.mark.unit
def test_source_failure_degrades_without_raising(monkeypatch, tmp_path):
    import tradingagents.dataflows.config as config_module
    from tradingagents.dataflows import china_a_enhancements as enh
    from tradingagents.dataflows.config import set_config

    config_module._config = None
    set_config({"data_cache_dir": str(tmp_path)})

    monkeypatch.setattr(
        enh.ak,
        "stock_individual_fund_flow",
        lambda stock, market: (_ for _ in ()).throw(ValueError("shape mismatch")),
    )
    monkeypatch.setattr(enh.ak, "stock_lhb_detail_em", lambda start_date, end_date: pd.DataFrame())
    monkeypatch.setattr(enh.ak, "stock_margin_detail_sse", lambda date: pd.DataFrame())
    monkeypatch.setattr(enh.ak, "stock_hot_rank_latest_em", lambda symbol: pd.DataFrame())
    monkeypatch.setattr(enh.ak, "stock_hot_keyword_em", lambda symbol: pd.DataFrame())

    out = enh.get_china_a_enhancements("600895.SS", "2026-06-30", "flow_sentiment")

    assert "Source unavailable: stock_individual_fund_flow" in out
    assert "shape mismatch" in out


@pytest.mark.unit
def test_category_filter_omits_unrequested_sections(monkeypatch, tmp_path):
    import tradingagents.dataflows.config as config_module
    from tradingagents.dataflows import china_a_enhancements as enh
    from tradingagents.dataflows.config import set_config

    config_module._config = None
    set_config({"data_cache_dir": str(tmp_path)})

    monkeypatch.setattr(
        enh.ak,
        "stock_individual_notice_report",
        lambda security, symbol, begin_date, end_date: pd.DataFrame(
            {"code": ["600895"], "title": ["dividend announcement"], "date": ["2026-06-20"]}
        ),
    )
    monkeypatch.setattr(enh.ak, "stock_zh_a_disclosure_report_cninfo", lambda **kwargs: pd.DataFrame())

    out = enh.get_china_a_enhancements_for_categories(
        "600895.SS",
        "2026-06-30",
        "announcements",
        {"announcements"},
    )

    assert "Announcements and disclosures" in out
    assert "dividend announcement" in out
    assert "Fund flow and trading activity" not in out


@pytest.mark.unit
def test_announcement_output_exposes_structured_monetary_facts(monkeypatch, tmp_path):
    import tradingagents.dataflows.config as config_module
    from tradingagents.dataflows import china_a_enhancements as enh
    from tradingagents.dataflows.config import set_config

    config_module._config = None
    set_config({"data_cache_dir": str(tmp_path)})
    monkeypatch.setattr(
        enh.ak,
        "stock_individual_notice_report",
        lambda **kwargs: pd.DataFrame(
            [
                {"代码": "600895", "公告日期": "2026-06-30", "公告标题": "他股公告8万元"},
                {"代码": "000333", "公告日期": "2026-07-01", "公告标题": "未来公告9万元"},
                {"代码": "000333", "公告日期": datetime(2026, 4, 1).date(), "公告标题": "分红公告"},
                {"代码": "000333", "公告日期": "2026-06-30 23:59:59", "公告标题": "重大合同金额3.5万元公告"},
            ]
        ),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_zh_a_disclosure_report_cninfo",
        lambda **kwargs: pd.DataFrame(),
    )

    out = enh.get_china_a_enhancements_for_categories(
        "000333.SZ", "2026-06-30", "announcements", {"announcements"}
    )

    assert "date=2026-04-01" in out and "date=2026-06-30 23:59:59" in out
    assert "他股" not in out and "未来" not in out
    assert '"value":"80000"' not in out and '"value":"90000"' not in out
    assert "## Structured Monetary Source Facts" in out
    assert '"value":"35000"' in out
    assert "stock_individual_notice_report:2026-06-30" in out


@pytest.mark.unit
@pytest.mark.parametrize("invalid", [
    {"代码": None}, {"代码": 333}, {"代码": "333"}, {"代码": "０００３３３"},
    {"代码": " 000333"}, {"代码": "600895"}, {"code": "600895"},
    {"公告标题": " "}, {"公告标题": None}, {"公告标题": ["公告"]}, {"公告标题": "NaN"},
    {"公告标题": "公告\n8万元"}, {"title": "其他公告"},
    {"公告日期": None}, {"公告日期": "2026-06-31"}, {"公告日期": "2026-03-31"},
    {"公告日期": "2026-07-01"}, {"date": "2026-06-29"}, {"公告时间": "bad"},
])
def test_bad_eastmoney_notice_is_unavailable(monkeypatch, invalid):
    from tradingagents.dataflows import china_a_enhancements as enh

    row = {"代码": "000333", "公告标题": "合同公告", "公告日期": "2026-06-30"}
    monkeypatch.setattr(enh.ak, "stock_individual_notice_report", lambda **kw: pd.DataFrame([row | invalid]))
    monkeypatch.setattr(enh.ak, "stock_zh_a_disclosure_report_cninfo", lambda **kw: pd.DataFrame([
        {"公告标题": "独立披露", "公告时间": "2026-06-30"},
    ]))
    east, cn = enh._collect_announcements(enh.resolve_china_a_symbol("000333.SZ"), "2026-06-30")
    assert east.status == "unavailable" and east.as_of is None and not east.records
    assert cn.records == ("date=2026-06-30; title=独立披露",)


@pytest.mark.unit
def test_valid_low_priority_notice_is_not_a_source_failure(monkeypatch):
    from tradingagents.dataflows import china_a_enhancements as enh

    row = {"代码": "000333", "公告标题": "普通通知", "公告日期": "2026-06-30", "date": "2026-06-30"}
    monkeypatch.setattr(enh.ak, "stock_individual_notice_report", lambda **kw: pd.DataFrame([row]))
    monkeypatch.setattr(enh.ak, "stock_zh_a_disclosure_report_cninfo", lambda **kw: pd.DataFrame())
    east, _ = enh._collect_announcements(enh.resolve_china_a_symbol("000333.SZ"), "2026-06-30")
    assert east.status == "ok" and "no high-priority" in east.records[0]


@pytest.mark.unit
def test_cache_avoids_repeat_source_calls_within_ttl(monkeypatch, tmp_path):
    import tradingagents.dataflows.config as config_module
    from tradingagents.dataflows import china_a_enhancements as enh
    from tradingagents.dataflows.config import set_config

    config_module._config = None
    set_config({"data_cache_dir": str(tmp_path)})

    calls = {"fund_flow": 0}

    def fund_flow(stock, market):
        calls["fund_flow"] += 1
        return pd.DataFrame(
            {
                "date": ["2026-06-30"],
                "close": [41.2],
                "pct_change": [1.3],
                "main_net_inflow": [1200000],
                "main_net_ratio": [4.2],
            }
        )

    monkeypatch.setattr(enh.ak, "stock_individual_fund_flow", fund_flow)
    monkeypatch.setattr(enh.ak, "stock_lhb_detail_em", lambda start_date, end_date: pd.DataFrame())
    monkeypatch.setattr(enh.ak, "stock_margin_detail_sse", lambda date: pd.DataFrame())
    monkeypatch.setattr(
        enh.ak,
        "stock_hot_rank_latest_em",
        lambda symbol: pd.DataFrame({"rank": [12]}),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_hot_keyword_em",
        lambda symbol: pd.DataFrame({"title": ["chipmaking"]}),
    )

    first = enh.get_china_a_enhancements("600895.SS", "2026-06-30", "flow_sentiment")
    second = enh.get_china_a_enhancements("600895.SS", "2026-06-30", "flow_sentiment")

    assert first == second
    assert calls["fund_flow"] == 1


@pytest.mark.unit
def test_all_failed_enrichment_snapshot_is_not_cached(monkeypatch, tmp_path):
    import tradingagents.dataflows.config as config_module
    from tradingagents.dataflows import china_a_enhancements as enh
    from tradingagents.dataflows.config import set_config

    config_module._config = None
    set_config({"data_cache_dir": str(tmp_path)})

    calls = {"fund_flow": 0}

    def fail_fund_flow(stock, market):
        calls["fund_flow"] += 1
        raise ValueError("shape mismatch")

    monkeypatch.setattr(enh.ak, "stock_individual_fund_flow", fail_fund_flow)
    monkeypatch.setattr(
        enh.ak,
        "stock_lhb_detail_em",
        lambda start_date, end_date: (_ for _ in ()).throw(ValueError("lhb offline")),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_margin_detail_sse",
        lambda date: (_ for _ in ()).throw(ValueError("margin offline")),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_hot_rank_latest_em",
        lambda symbol: (_ for _ in ()).throw(ValueError("rank offline")),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_hot_keyword_em",
        lambda symbol: (_ for _ in ()).throw(ValueError("keyword offline")),
    )

    first = enh.get_china_a_enhancements("600895.SS", "2026-06-30", "flow_sentiment")
    second = enh.get_china_a_enhancements("600895.SS", "2026-06-30", "flow_sentiment")

    assert "Overall status: failed" in first
    assert "Overall status: failed" in second
    assert calls["fund_flow"] == 2


@pytest.mark.unit
def test_partial_enrichment_snapshot_is_cached_with_status(monkeypatch, tmp_path):
    import tradingagents.dataflows.config as config_module
    from tradingagents.dataflows import china_a_enhancements as enh
    from tradingagents.dataflows.config import set_config

    config_module._config = None
    set_config({"data_cache_dir": str(tmp_path)})

    calls = {"fund_flow": 0}

    def fund_flow(stock, market):
        calls["fund_flow"] += 1
        return pd.DataFrame(
            {
                "date": ["2026-06-30"],
                "close": [41.2],
                "pct_change": [1.3],
                "main_net_inflow": [1200000],
                "main_net_ratio": [4.2],
            }
        )

    monkeypatch.setattr(enh.ak, "stock_individual_fund_flow", fund_flow)
    monkeypatch.setattr(
        enh.ak,
        "stock_lhb_detail_em",
        lambda start_date, end_date: (_ for _ in ()).throw(ValueError("lhb offline")),
    )
    monkeypatch.setattr(enh.ak, "stock_margin_detail_sse", lambda date: pd.DataFrame())
    monkeypatch.setattr(enh.ak, "stock_hot_rank_latest_em", lambda symbol: pd.DataFrame())
    monkeypatch.setattr(enh.ak, "stock_hot_keyword_em", lambda symbol: pd.DataFrame())

    first = enh.get_china_a_enhancements("600895.SS", "2026-06-30", "flow_sentiment")
    second = enh.get_china_a_enhancements("600895.SS", "2026-06-30", "flow_sentiment")

    assert first == second
    assert "Overall status: partial" in first
    assert "Section status: partial" in first
    assert "Source unavailable: stock_lhb_detail_em" in first
    assert calls["fund_flow"] == 1


@pytest.mark.unit
def test_industry_policy_uses_ticker_specific_profile_fields(monkeypatch, tmp_path, industry_clock):
    import tradingagents.dataflows.config as config_module
    from tradingagents.dataflows import china_a_enhancements as enh
    from tradingagents.dataflows.config import set_config

    config_module._config = None
    set_config({"data_cache_dir": str(tmp_path)})

    def individual_info(symbol):
        industry = {
            "600895": "Semiconductor",
            "000333": "Home Appliance",
        }[symbol]
        return pd.DataFrame({"item": ["industry"], "value": [industry]})

    monkeypatch.setattr(enh.ak, "stock_individual_info_em", individual_info, raising=False)
    monkeypatch.setattr(
        enh.ak,
        "stock_sector_fund_flow_rank",
        lambda indicator: pd.DataFrame(
            {
                "sector": ["Semiconductor", "Home Appliance"],
                "pct_change": ["1.2", "-0.4"],
                "net_inflow": ["1200", "-300"],
            }
        ),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_info_global_em",
        lambda: pd.DataFrame(
            {
                "title": [
                    "Semiconductor policy support expands",
                    "Home Appliance subsidy update",
                ],
                "source": ["policy desk", "policy desk"],
            }
        ),
    )

    semiconductor = enh.get_china_a_enhancements(
        "600895.SS", "2026-06-30", "industry_policy"
    )
    appliance = enh.get_china_a_enhancements(
        "000333.SZ", "2026-06-30", "industry_policy"
    )

    assert "stock_code=600895; industry=Semiconductor" in semiconductor
    assert "sector=Semiconductor; pct_change=1.2; net_inflow=1200" in semiconductor
    assert "sector=Home Appliance" not in semiconductor
    assert "stock_code=000333; industry=Home Appliance" in appliance
    assert "sector=Home Appliance; pct_change=-0.4; net_inflow=-300" in appliance
    assert "sector=Semiconductor" not in appliance


@pytest.mark.unit
def test_industry_policy_does_not_emit_generic_rows_when_profile_fails(monkeypatch, tmp_path, industry_clock):
    import tradingagents.dataflows.config as config_module
    from tradingagents.dataflows import china_a_enhancements as enh
    from tradingagents.dataflows.config import set_config

    config_module._config = None
    set_config({"data_cache_dir": str(tmp_path)})

    monkeypatch.setattr(
        enh.ak,
        "stock_individual_info_em",
        lambda symbol: (_ for _ in ()).throw(ValueError("profile offline")),
        raising=False,
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_sector_fund_flow_rank",
        lambda indicator: pd.DataFrame(
            {"sector": ["Generic Sector"], "pct_change": ["1.2"], "net_inflow": ["1200"]}
        ),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_info_global_em",
        lambda: pd.DataFrame(
            {"title": ["Generic market policy headline"], "source": ["policy desk"]}
        ),
    )

    out = enh.get_china_a_enhancements(
        "600895.SS", "2026-06-30", "industry_policy"
    )

    assert "Source unavailable: stock_individual_info_em" in out
    assert "no ticker-specific industry/concept fields available" in out
    assert "Generic Sector" not in out
    assert "Generic market policy headline" not in out


@pytest.mark.unit
def test_industry_policy_does_not_emit_generic_rows_when_profile_has_no_fields(monkeypatch, tmp_path, industry_clock):
    import tradingagents.dataflows.config as config_module
    from tradingagents.dataflows import china_a_enhancements as enh
    from tradingagents.dataflows.config import set_config

    config_module._config = None
    set_config({"data_cache_dir": str(tmp_path)})

    monkeypatch.setattr(
        enh.ak,
        "stock_individual_info_em",
        lambda symbol: pd.DataFrame({"item": ["name"], "value": ["Ticker Name"]}),
        raising=False,
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_sector_fund_flow_rank",
        lambda indicator: pd.DataFrame(
            {"sector": ["Generic Sector"], "pct_change": ["1.2"], "net_inflow": ["1200"]}
        ),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_info_global_em",
        lambda: pd.DataFrame(
            {"title": ["Generic market policy headline"], "source": ["policy desk"]}
        ),
    )

    out = enh.get_china_a_enhancements(
        "600895.SS", "2026-06-30", "industry_policy"
    )

    assert "stock_code=600895; no industry/concept fields returned" in out
    assert "no ticker-specific industry/concept fields available" in out
    assert "Generic Sector" not in out
    assert "Generic market policy headline" not in out


@pytest.mark.unit
def test_all_preset_preserves_source_lines_for_each_requested_category(monkeypatch, tmp_path, industry_clock):
    import tradingagents.dataflows.config as config_module
    from tradingagents.dataflows import china_a_enhancements as enh
    from tradingagents.dataflows.config import set_config

    config_module._config = None
    set_config({"data_cache_dir": str(tmp_path)})

    monkeypatch.setattr(
        enh.ak,
        "stock_individual_fund_flow",
        lambda stock, market: pd.DataFrame(
            {
                "date": [f"2026-06-{day:02d}" for day in range(26, 31)],
                "close": [40, 41, 42, 43, 44],
                "pct_change": [1, 1, 1, 1, 1],
                "main_net_inflow": [10, 11, 12, 13, 14],
                "main_net_ratio": [2, 2, 2, 2, 2],
            }
        ),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_lhb_detail_em",
        lambda start_date, end_date: pd.DataFrame(
            {
                "code": ["600895", "600895", "600895"],
                "date": ["2026-06-28", "2026-06-29", "2026-06-30"],
                "reason": ["reason-1", "reason-2", "reason-3"],
                "net_buy": ["1", "2", "3"],
            }
        ),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_margin_detail_sse",
        lambda date: pd.DataFrame(
            {
                "code": ["600895", "600895"],
                "financing_balance": ["100", "101"],
                "securities_lending_balance": ["10", "11"],
            }
        ),
    )
    monkeypatch.setattr(enh.ak, "stock_hot_rank_latest_em", lambda symbol: pd.DataFrame({"rank": [12]}))
    monkeypatch.setattr(
        enh.ak,
        "stock_hot_keyword_em",
        lambda symbol: pd.DataFrame({"title": ["chipmaking", "zhangjiang"]}),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_individual_notice_report",
        lambda security, symbol, begin_date, end_date: pd.DataFrame(
            {"code": ["600895"], "title": ["dividend announcement"], "date": ["2026-06-20"]}
        ),
    )
    monkeypatch.setattr(enh.ak, "stock_zh_a_disclosure_report_cninfo", lambda **kwargs: pd.DataFrame())
    monkeypatch.setattr(
        enh.ak,
        "stock_individual_info_em",
        lambda symbol: pd.DataFrame({"item": ["industry"], "value": ["Semiconductor"]}),
        raising=False,
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_sector_fund_flow_rank",
        lambda indicator: pd.DataFrame(
            {"sector": ["Semiconductor"], "pct_change": ["1.2"], "net_inflow": ["1200"]}
        ),
    )
    monkeypatch.setattr(
        enh.ak,
        "stock_info_global_em",
        lambda: pd.DataFrame(
            {"title": ["Semiconductor policy support expands"], "source": ["policy desk"]}
        ),
    )

    out = enh.get_china_a_enhancements("600895.SS", "2026-06-30", "all")

    assert "stock_individual_fund_flow" in out
    assert "stock_individual_notice_report" in out
    assert "stock_individual_info_em" in out


@pytest.fixture
def industry_clock(monkeypatch):
    from tradingagents.dataflows import china_a_enhancements as enh

    class FixedClock(datetime):
        instant = datetime(2026, 6, 29, 16, 1, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return super().now()
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(enh, "datetime", FixedClock)
    return FixedClock


@pytest.fixture
def industry_sources(monkeypatch, tmp_path, industry_clock):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from tradingagents.dataflows import china_a_enhancements as enh
    from tradingagents.dataflows.config import set_config

    set_config({"data_cache_dir": str(tmp_path)})
    sources = SimpleNamespace(
        stock_individual_info_em=Mock(return_value=pd.DataFrame({"行业": ["半导体"]})),
        stock_sector_fund_flow_rank=Mock(),
        stock_info_global_em=Mock(return_value=pd.DataFrame({
            "标题": ["半导体政策"], "发布时间": ["2026-06-30T00:01:00+08:00"],
        })),
    )
    monkeypatch.setattr(enh, "ak", sources)
    return sources


@pytest.mark.unit
@pytest.mark.parametrize("case", ["offline", "missing", "invalid"])
def test_no_profile_terms_skip_both_sources_and_do_not_cache(industry_sources, case):
    from tradingagents.dataflows import china_a_enhancements as enh

    profile = industry_sources.stock_individual_info_em
    if case == "offline":
        profile.side_effect = ValueError("profile offline")
        reason = "profile offline"
    elif case == "missing":
        profile.return_value = pd.DataFrame({"name": ["Ticker Name"]})
        reason = "no industry/concept fields returned"
    else:
        profile.return_value = pd.DataFrame({"行业": ["未知"], "概念": ["--、N/A"]})
        reason = "no usable industry/concept terms"

    industry_sources.stock_sector_fund_flow_rank.return_value = pd.DataFrame({"名称": ["半导体"], "今日涨跌幅": [1]})
    args = ("600895.SS", "2026-06-30", "industry_policy")
    text = enh.get_china_a_enhancements(*args)
    assert "Overall status: failed" in text and "Section status: failed" in text
    assert reason in text and "- Source: " not in text
    for source in vars(industry_sources):
        assert f"Source unavailable: {source} (" in text
    assert enh.get_china_a_enhancements(*args) == text
    assert profile.call_count == 2
    industry_sources.stock_sector_fund_flow_rank.assert_not_called()
    industry_sources.stock_info_global_em.assert_not_called()


@pytest.mark.unit
def test_missing_global_news_keeps_routed_news_and_other_sources(monkeypatch, industry_sources):
    from unittest.mock import Mock

    from tradingagents.analysis_budget import analysis_budget_scope
    from tradingagents.budget_preflight import apply_mainland_budget_sources, validate_budget_routes
    from tradingagents.dataflows import interface
    from tradingagents.dataflows.config import get_config, set_config

    ticker = "600895.SS"
    config = get_config()
    config.update(china_a_enhancement_preset="basic", analysis_budget_enabled=True, llm_provider="deepseek", financial_cache_only=True,
                  market_history_mode="current", checkpoint_enabled=False)
    config = apply_mainland_budget_sources(config, ticker=ticker, include_macro_sources=False)
    set_config(config)
    routes = validate_budget_routes(get_config(), symbol=ticker, selected_analysts=("market", "news"))
    assert dict(routes.chains)["market_snapshot"] == ("tushare",)
    assert dict(routes.chains)["news.get_news"] == ("akshare",)

    base = Mock(return_value="BASE NEWS")
    monkeypatch.setitem(interface.VENDOR_METHODS["get_news"], "akshare", base)
    del industry_sources.stock_info_global_em
    industry_sources.stock_individual_notice_report = Mock(
        return_value=pd.DataFrame({"代码": ["600895"], "公告标题": ["分红公告"], "公告日期": ["2026-06-29"]})
    )
    industry_sources.stock_zh_a_disclosure_report_cninfo = Mock(
        return_value=pd.DataFrame({"公告标题": ["披露"], "公告时间": ["2026-06-30"]})
    )
    industry_sources.stock_sector_fund_flow_rank.return_value = pd.DataFrame(
        {"名称": ["半导体"], "今日涨跌幅": [-1.25], "今日主力净流入-净额": [-123400],
         "今日主力净流入-净占比": [9.87]}
    )
    args = ("get_news", ticker, "2026-06-01", "2026-06-30")
    with analysis_budget_scope(config) as budget:
        assert interface.route_to_vendor(*args) == "BASE NEWS"
        for source in vars(industry_sources).values():
            source.assert_not_called()
        set_config({"china_a_enhancement_preset": "all"})
        text = interface.route_to_vendor(*args)
        assert interface.route_to_vendor(*args) == text
    assert budget.receipt()["admitted_attempts"] == 0
    assert base.call_count == 3
    for source in vars(industry_sources).values():
        source.assert_called_once()
    industry_sources.stock_sector_fund_flow_rank.assert_called_once_with(indicator="今日")
    assert text.startswith("BASE NEWS\n\n## China A-share Enhancement Snapshot")
    assert "Overall status: partial" in text
    assert text.count("Source unavailable:") == 1
    assert "Source unavailable: stock_info_global_em" in text
    assert "分红公告" in text and "披露" in text and "industry=半导体" in text
    assert "sector=半导体; pct_change=-1.25; net_inflow=-123400" in text


@pytest.mark.unit
@pytest.mark.parametrize(("fields", "expected"), [
    ({"今日涨跌幅": "1.20%", "今日主力净流入-净额": "3万元"}, "pct_change=1.20%; net_inflow=3万元"),
    ({"今日涨跌幅": float("nan"), "今日主力净流入-净额": 0}, "pct_change=unknown; net_inflow=0"),
    ({"今日涨跌幅": 0, "今日主力净流入-净额": pd.NA}, "pct_change=0; net_inflow=unknown"),
    ({"涨跌幅": "0.5", "主力净流入-净额": "-20"}, "pct_change=0.5; net_inflow=-20"),
    ({"今日涨跌幅": float("nan"), "今日主力净流入-净额": " "}, None),
    ({"今日涨跌幅": "unknown", "今日主力净流入-净额": None}, None),
    ({"今日主力净流入-净占比": 12, "5日涨跌幅": 9}, None),
])
def test_sector_metrics_preserve_units_and_missing_values(industry_sources, fields, expected):
    from tradingagents.dataflows.china_a_enhancements import get_china_a_enhancements

    industry_sources.stock_sector_fund_flow_rank.return_value = pd.DataFrame([
        {"名称": "", **fields},
        {"名称": "半导体", **fields},
    ])
    text = get_china_a_enhancements("600895.SS", "2026-06-30", "industry_policy")
    assert "sector=;" not in text
    if expected is None:
        assert "Overall status: partial" in text
        assert "Source unavailable: stock_sector_fund_flow_rank" in text
        assert "sector=半导体" not in text
    else:
        assert "Overall status: ok" in text
        assert f"sector=半导体; {expected}" in text


@pytest.mark.unit
def test_today_sector_metrics_do_not_backfill_a_historical_report(industry_sources):
    from tradingagents.dataflows.china_a_enhancements import get_china_a_enhancements

    industry_sources.stock_sector_fund_flow_rank.return_value = pd.DataFrame(
        {"名称": ["半导体"], "今日涨跌幅": [9.87], "今日主力净流入-净额": [123400]}
    )
    text = get_china_a_enhancements("600895.SS", "2026-06-29", "industry_policy")
    assert "Source unavailable: stock_sector_fund_flow_rank" in text
    assert "9.87" not in text and "123400" not in text
    industry_sources.stock_sector_fund_flow_rank.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("today", [False, True])
def test_new_year_news_skips_today_industry_sources(monkeypatch, industry_sources, industry_clock, today):
    from unittest.mock import Mock

    from tradingagents.analysis_budget import analysis_budget_scope
    from tradingagents.budget_preflight import apply_mainland_budget_sources
    from tradingagents.dataflows import interface
    from tradingagents.dataflows.config import get_config, set_config

    # Same UTC day, either side of Shanghai midnight.
    industry_clock.instant = datetime(2026, 12, 31, 15 if today else 16, tzinfo=timezone.utc)
    if today:
        industry_sources.stock_individual_info_em.return_value = pd.DataFrame({"行业": ["--"]})
    ticker = "600895.SS"
    config = get_config()
    config.update(china_a_enhancement_preset="all", analysis_budget_enabled=True,
                  llm_provider="deepseek", financial_cache_only=True,
                  market_history_mode="current", checkpoint_enabled=False)
    config = apply_mainland_budget_sources(config, ticker=ticker, include_macro_sources=False)
    set_config(config)
    monkeypatch.setitem(interface.VENDOR_METHODS["get_news"], "akshare", Mock(return_value="BASE NEWS"))
    industry_sources.stock_individual_notice_report = Mock(
        return_value=pd.DataFrame({"代码": ["600895"], "公告标题": ["分红公告"], "公告日期": ["2026-12-30"]})
    )
    industry_sources.stock_zh_a_disclosure_report_cninfo = Mock(
        return_value=pd.DataFrame({"公告标题": ["披露"], "公告时间": ["2026-12-31"]})
    )
    with analysis_budget_scope(config) as budget:
        args = ("get_news", ticker, "2026-12-01", "2026-12-31")
        text = interface.route_to_vendor(*args)
        assert interface.route_to_vendor(*args) == text
    industry_sources.stock_sector_fund_flow_rank.assert_not_called()
    assert budget.receipt()["admitted_attempts"] == 0
    assert text.startswith("BASE NEWS")
    assert "分红公告" in text and "披露" in text
    industry_sources.stock_individual_notice_report.assert_called_once()
    industry_sources.stock_zh_a_disclosure_report_cninfo.assert_called_once()
    assert industry_sources.stock_individual_info_em.call_count == int(today)
    industry_sources.stock_info_global_em.assert_not_called()
    assert "industry=半导体" not in text and "title=半导体政策" not in text
    assert "Overall status: partial" in text
    assert "Section status: failed" in text
    if today:
        assert "Source unavailable: stock_sector_fund_flow_rank (no ticker-specific" in text
    else:
        assert "Source unavailable: stock_sector_fund_flow_rank (today-only sector data)" in text


@pytest.mark.unit
@pytest.mark.parametrize("fields", [
    {"今日涨跌幅": 9.87},
    {"pct_change": 9.87},
    {"涨跌幅": 9.87},
])
def test_sector_response_crossing_shanghai_midnight_is_unavailable(
    industry_sources, industry_clock, fields,
):
    from tradingagents.dataflows.china_a_enhancements import get_china_a_enhancements

    industry_clock.instant = datetime(2026, 12, 31, 15, 59, 59, tzinfo=timezone.utc)

    def cross_midnight(indicator):
        industry_clock.instant = datetime(2026, 12, 31, 16, tzinfo=timezone.utc)
        return pd.DataFrame([{"名称": "半导体", **fields}])

    industry_sources.stock_sector_fund_flow_rank.side_effect = cross_midnight
    text = get_china_a_enhancements("600895.SS", "2026-12-31", "industry_policy")
    industry_sources.stock_sector_fund_flow_rank.assert_called_once_with(indicator="今日")
    assert "Source unavailable: stock_sector_fund_flow_rank (today-only sector data)" in text
    industry_sources.stock_info_global_em.assert_not_called()
    assert "9.87" not in text and "title=半导体政策" not in text


@pytest.mark.unit
def test_industry_headlines_require_timed_matches(industry_sources):
    from types import SimpleNamespace
    from tradingagents.dataflows import china_a_enhancements as enh

    def collect(rows):
        industry_sources.stock_info_global_em.return_value = pd.DataFrame(rows)
        return enh._collect_industry_policy(SimpleNamespace(akshare_code="600895"), "2026-06-30")[-1]

    bad = [{"标题": "半导体缺时间"}] + [
        {"标题": "半导体拒绝", "发布时间": t}
        for t in (None, "00:00:01", "2026-06-30", "2026-06-30 00:00:01",
                  "2026-02-31T16:00:00Z", "2026-06-29T16:00:00-00:00",
                  "2026-06-30T00:00:00+07:60", "2026-06-29T15:59:59Z",
                  "2026-06-30T00:01:00.000001+08:00", "2026-07-01T00:00:00+08:00")
    ]
    good = [{"标题": f"半导体{i}", "发布时间": "2026-06-29T16:01:00Z"} for i in range(4)]
    assert collect(bad).status == "unavailable"
    assert not collect(bad * 3 + good).records
    result = collect(bad + [dict(good[0], 标题=""), dict(good[0], 标题="半导")] + good)
    assert len(result.records) == 3
    for i, record in enumerate(result.records):
        assert f"title=半导体{i}" in record
        assert "industry keyword match; published_at=2026-06-30T00:01:00+08:00" in record


@pytest.mark.unit
@pytest.mark.parametrize("target", ["stock_individual_info_em", "stock_info_global_em"])
@pytest.mark.parametrize("before", [True, False])
def test_industry_midnight(monkeypatch, industry_sources, industry_clock, target, before):
    from tradingagents.dataflows import china_a_enhancements as enh

    original = enh._call_source
    midnight = datetime(2026, 6, 30, 16, tzinfo=timezone.utc)

    def cross(name, fn):
        if name == target and before:
            industry_clock.instant = midnight
        result = original(name, fn)
        if name == target and not before:
            industry_clock.instant = midnight
        return result

    monkeypatch.setattr(enh, "_call_source", cross)
    out = enh.get_china_a_enhancements("600895.SS", "2026-06-30", "industry_policy")
    assert getattr(industry_sources, target).call_count == int(not before)
    assert "Overall status: failed" in out and "半导体" not in out


@pytest.mark.unit
def test_industry_cache_crossing_midnight(monkeypatch, industry_sources, industry_clock):
    from tradingagents.dataflows import china_a_enhancements as enh

    cache = {}
    monkeypatch.setattr(enh, "_write_cache", cache.__setitem__)
    monkeypatch.setattr(enh, "_read_cache", lambda path, **kw: cache.get(path))
    args = ("600895.SS", "2026-06-30", "industry_policy")
    today = enh.get_china_a_enhancements(*args)
    assert "industry=半导体" in today and "title=半导体政策" in today

    def read(path, **kw):
        industry_clock.instant = datetime(2026, 6, 30, 16, tzinfo=timezone.utc)
        return cache.get(path)

    monkeypatch.setattr(enh, "_read_cache", read)
    for _ in range(2):
        assert "半导体" not in enh.get_china_a_enhancements(*args)
    industry_sources.stock_individual_info_em.assert_called_once()
    industry_sources.stock_info_global_em.assert_called_once()


@pytest.mark.unit
@pytest.mark.parametrize("phase,seconds", [
    ("render", -30), ("render", 1), ("write", -30), ("write", 1),
    ("read", -30), ("read", 1), ("reuse", -30),
])
def test_industry_clock_change_keeps_other_sections(
    monkeypatch, industry_sources, industry_clock, phase, seconds,
):
    from datetime import timedelta
    from unittest.mock import Mock

    from tradingagents.dataflows import china_a_enhancements as enh

    start = datetime(2026, 6, 30, 15, 59, 59, tzinfo=timezone.utc)
    industry_clock.instant = start
    industry_sources.stock_sector_fund_flow_rank.return_value = pd.DataFrame(
        [{"名称": "半导体", "今日涨跌幅": 1}]
    )
    industry_sources.stock_info_global_em.return_value = pd.DataFrame(
        [{"标题": "半导体政策", "发布时间": "2026-06-30T15:59:59Z"}]
    )
    industry_sources.stock_individual_notice_report = Mock(return_value=pd.DataFrame(
        [{"代码": "600895", "公告标题": "分红公告", "公告日期": "2026-06-29"}]
    ))
    industry_sources.stock_zh_a_disclosure_report_cninfo = Mock(return_value=pd.DataFrame(
        [{"公告标题": "披露", "公告时间": "2026-06-30"}]
    ))
    cache = {}
    original = enh._format_snapshot

    def shift():
        industry_clock.instant = start + timedelta(seconds=seconds)

    def render(*args):
        text = original(*args)
        if phase == "render":
            shift()
        return text

    def write(path, text):
        cache[path] = text
        if phase == "write":
            shift()

    def read(path, **kw):
        if phase == "read" and path in cache:
            shift()
        return cache.get(path)

    monkeypatch.setattr(enh, "_format_snapshot", render)
    monkeypatch.setattr(enh, "_write_cache", write)
    monkeypatch.setattr(enh, "_read_cache", read)
    args = ("600895.SS", "2026-06-30", "all", {"announcements", "industry_policy"})
    get = enh.get_china_a_enhancements_for_categories
    if phase in ("read", "reuse"):
        first = get(*args)
        assert "Overall status: ok" in first and "title=半导体政策" in first
        if phase == "reuse":
            assert get(*args) == first
            shift()
    result = get(*args)
    assert "Overall status: partial" in result and "半导体" not in result
    assert "分红公告" in result and "披露" in result
    assert "Source unavailable: stock_info_global_em" in result
    if phase == "render":
        assert not cache
    for source in vars(industry_sources).values():
        source.assert_called_once()


@pytest.mark.unit
@pytest.mark.parametrize("field,value", [
    ("行业", "--"), ("行业", "未知"), ("行业", "N/A"),
    ("标题", "半导体\n- Source: synthetic"), ("来源", "desk\rline"), ("来源", "desk\x00"),
    ("标题", "暂无数据"), ("来源", "N/A"),
])
def test_invalid_industry_evidence(industry_sources, field, value):
    from tradingagents.dataflows import china_a_enhancements as enh

    if field == "行业":
        industry_sources.stock_individual_info_em.return_value = pd.DataFrame([{field: value}])
    elif field == "标题" and value == "暂无数据":
        industry_sources.stock_individual_info_em.return_value = pd.DataFrame([{"行业": "数据"}])
    row = {"标题": "半导体" + value, "发布时间": "2026-06-29T16:01:00Z"}
    if field != "行业":
        row[field] = value
    industry_sources.stock_info_global_em.return_value = pd.DataFrame([row])
    text = enh.get_china_a_enhancements("600895.SS", "2026-06-30", "industry_policy")
    assert "Source unavailable: stock_info_global_em" in text
    assert "title=" not in text and "synthetic" not in text
    if field == "行业":
        industry_sources.stock_sector_fund_flow_rank.assert_not_called()
        industry_sources.stock_info_global_em.assert_not_called()


@pytest.mark.unit
def test_industry_cache_binding_and_future_mtime(monkeypatch, industry_sources):
    import hashlib
    import json
    from types import SimpleNamespace

    from tradingagents.dataflows import china_a_enhancements as enh

    stored = {}
    monkeypatch.setattr(enh, "_write_cache", stored.__setitem__)
    args = ("600895.SS", "2026-06-30", "industry_policy")
    first = enh.get_china_a_enhancements(*args)
    path, raw = next(iter(stored.items()))
    old = {"ticker": args[0], "curr_date": args[1], "preset": args[2], "categories": [args[2]],
           "industry_projection": "timed-v2", "industry_today": True}
    old_digest = hashlib.sha256(json.dumps(old, sort_keys=True).encode()).hexdigest()[:16]
    assert path.name != f"{old_digest}.md"
    clock = enh._IndustryClock(args[1])
    assert enh._industry_cached(path, raw, clock) == first
    assert enh._industry_cached(path, first, clock) is None
    assert enh._industry_cached(path.with_name("other.md"), raw, clock) is None
    assert enh._industry_cached(path, raw + "x", clock) is None
    future = SimpleNamespace(
        name=path.name, exists=lambda: True, stat=lambda: SimpleNamespace(st_mtime=10**12),
        read_text=lambda **kwargs: raw,
    )
    cached = enh._read_cache(future, clock=clock)
    assert "半导体" not in enh._industry_cached(future, cached, clock)
