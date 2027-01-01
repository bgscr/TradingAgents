"""Personal CLI with the real DeepSeek SDK and synthetic HTTP/data boundaries."""

import gzip
import json
import re
from collections import Counter
from csv import reader
from hashlib import sha256

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables.config import ensure_config

from scripts import personal_bootstrap, personal_full
from tests.test_financial_acceptance_scope import sample_rows
from tests.test_personal_bootstrap import install_graph_boundary
from tradingagents.agents.analysts.submission import (
    _personal_statement_prompt,
    collected_personal_statements,
    finalize_observed_unavailable_news,
)
from tradingagents.analysis_budget import httpx_transport_modules
from tradingagents.dataflows.financial_dispatch import FinancialToolMessageAuditEnvelope
from tradingagents.evidence import (
    SourceAcquisitionAvailable,
    ToolExecutionEvidenceEnvelope,
    make_source_acquisition_outcome,
    stable_acquisition_source_ref,
)
from tradingagents.personal_research_conclusion import (
    PersonalResearchConclusion,
    PersonalTraderArgument,
    _stages,
    render_personal_research_conclusion,
)
from tradingagents.run_diagnostics import (
    personal_bear_response_scope,
    record_personal_bear_response,
)

REASONING = "fixture-private-reasoning-never-persist"
PARTIAL = "fixture-partial-report-never-publish"
NO_NEWS_REPORT = "本次查询未取得可核验的发行人新闻正文。覆盖不足，无法判断期间是否发生发行人事件。"
PRIVATE_FIELD = "fixture-unknown-private-field"
FINANCIAL_LIMITATION = "现金流资料缺失，无法形成现金流主张。"
STATEMENT_TOOLS = {"get_balance_sheet", "get_income_statement", "get_cashflow"}
ANALYSTS = {"market", "sentiment", "news", "fundamentals"}
DAY = "2024-02-29"
SYNTHESIS_CASES = {
    "synthesis_low_risk", "synthesis_high_risk", "synthesis_wrong_market", "synthesis_wrong_financial",
    "synthesis_missing_role", "synthesis_bear_length", "synthesis_bull_length", "synthesis_label_only_roles", "synthesis_truncated",
    "synthesis_budget_stop",
    "synthesis_wrong_instrument", "synthesis_foreign_result", "synthesis_no_budget", "synthesis_spoof_rating",
}
SYNTHESIS_ROLES = {"bull", "bear", "manager", "trader", "aggressive", "conservative", "neutral"}
LABEL_ONLY_ROLES = ("bull", "conservative", "neutral")
BEAR_CONCERNS = {
    "synthesis_low_risk": "盈利覆盖资金成本，关注短期波动。",
    "synthesis_high_risk": "负债结构与贷款质量仍缺核验，限制风险判断。",
}
MARKET_EXTRA_FIELDS = {
    "market_wrong_value": {"statement": "fixture unsupported price 98765"},
    "market_wrong_date": {"effective_date": "2024-02-28"},
    "market_wrong_basis": {"adjustment_basis": "raw"},
    "market_wrong_window": {"window": 10},
}
MARKET_SOURCE_MISMATCHES = {
    "market_wrong_snapshot": ("- Adjustment basis: qfq", "- Adjustment basis: raw"),
    "market_wrong_snapshot_date": (f"- Latest trading row used: {DAY}", "- Latest trading row used: 2024-02-28"),
    "market_wrong_source_value": ("| Close | 12.00 |", "| Close | 98765.00 |"),
}


def _statement_claims(prompt):
    fields = {
        "Balance Sheet": "total_assets",
        "Income Statement": "total_revenue",
        "Cash Flow": "n_cashflow_act",
    }
    for title, table in re.findall(
        r"^# ([^\n]+) data for [^\n]+ \((?:annual|quarterly)\)\n(.*?)(?=\n# |\n\n|\Z)",
        prompt,
        re.MULTILINE | re.DOTALL,
    ):
        for content in table.splitlines():
            evidence_id, _, line = content.partition(" | ")
            if not evidence_id.startswith("R") or not line.startswith("2022-12-31,"):
                continue
            row = next(reader([line]))
            if row[5] == fields[title]:
                yield {"evidence_id": evidence_id}
                break


def _fundamental_wire_schema(prompt):
    _, found, raw = prompt.rpartition("\nJSON Schema:\n")
    schema = json.loads(raw) if found else {}
    fields = {"report_markdown", "material_claims", "evidence_notes"}
    citation = {"evidence_id"}
    return (
        "matching PersonalFundamentalsReport" in prompt
        and schema.get("additionalProperties") is False
        and set(schema.get("required", ())) == set(schema.get("properties", {})) == fields
        and schema["properties"]["report_markdown"]["maxLength"] == 480
        and schema["properties"]["material_claims"]["maxItems"] == 6
        and schema["properties"]["evidence_notes"]["maxItems"] == 3
        and {frozenset(entry["required"]) for entry in schema["$defs"].values()}
        == {frozenset(citation), frozenset({*citation, "statement", "kind"})}
        and all(
            entry["additionalProperties"] is False
            and set(entry["properties"]) == set(entry["required"])
            for entry in schema["$defs"].values()
        )
    )


ROLE_ARGUMENT = "息差改善仍需观察贷款质量。"
TRADER_SIZING = "先建小仓。\n\n**Reasoning**: 波动下降后再逐步调整。"
ROLE_MESSAGES = {
    "space": ("bull", " \n\t", None),
    "repeated_label": ("bull", "Bull Analyst: \nBull Analyst:", None),
    "heading": ("neutral", "### 中立风险分析师", None),
    "empty_list": ("bull", [], None),
    "empty_block": ("bull", [{"type": "text", "text": "  "}], None),
    "nontext_block": ("aggressive", [{"type": "reasoning", "reasoning": REASONING}], None),
    "chinese": ("bull", ROLE_ARGUMENT, ROLE_ARGUMENT),
    "bull_empty_length": ("bull", None, None),
    "neutral_empty_length": ("neutral", None, None),
    "neutral_chinese": ("neutral", ROLE_ARGUMENT, ROLE_ARGUMENT),
    "conservative_empty": ("conservative", None, None),
    "mixed_blocks": ("neutral", [{"type": "reasoning", "reasoning": REASONING},
                                 {"type": "text", "text": ROLE_ARGUMENT}], ROLE_ARGUMENT),
    "manager_template": ("manager", {"recommendation": "Buy", "rationale": " ", "strategic_actions": ""}, None),
    "trader_template": ("trader", {"action": "Hold", "reasoning": " ", "entry_price": 10}, None),
    "trader_empty_sizing": ("trader", {"action": "Hold", "reasoning": "", "position_sizing": TRADER_SIZING}, None),
    "trader_space_sizing": ("trader", {"action": "Hold", "reasoning": " \n\t", "position_sizing": TRADER_SIZING}, None),
    "trader_body_sizing": ("trader", {"action": "Hold", "reasoning": "### 风险\n" + ROLE_ARGUMENT,
                                      "position_sizing": TRADER_SIZING}, ROLE_ARGUMENT),
    "trader_fallback_sizing": ("trader", "**Position Sizing**: 分批建仓。\n控制每笔仓位。", None),
    "trader_fallback_body": ("trader", "**Reasoning**:\n### 风险\n" + ROLE_ARGUMENT, ROLE_ARGUMENT),
    "trader_fallback_action": ("trader", "**Action**: Hold\n\n" + ROLE_ARGUMENT, ROLE_ARGUMENT),
    "trader_fallback_inline": ("trader", "**Action**: Hold — " + ROLE_ARGUMENT, ROLE_ARGUMENT),
    "trader_fallback_scalar_section": (
        "trader", "**Action**: Hold\n\n**Position Sizing**: 5%\n\n---\n\n" + ROLE_ARGUMENT, ROLE_ARGUMENT,
    ),
    "trader_fallback_scalar_continuation": ("trader", "**Position Sizing**: 5%\n分两次补足。", None),
    "trader_fallback_scalar_ambiguous": ("trader", "**Position Sizing**: 5%\n\n分两次补足。", None),
    "trader_fallback_sizing_reasoning": (
        "trader", "Position Sizing: 分批建仓。\nReasoning: " + ROLE_ARGUMENT, ROLE_ARGUMENT,
    ),
}


def install_personal_deepseek_wire(monkeypatch, transport_trace, scenario, wire_trace=None, *, role_case=None, news_probe=None,
                                   news_reply="valid", ticker="600895.SS"):
    """Replace only data and the HTTP send boundary, and retain selected wire fields."""
    from tradingagents.graph import trading_graph

    assert ticker in {"600895.SS", "600919.SS"}
    factory = trading_graph.create_llm_client
    install_graph_boundary(monkeypatch, ticker, transport_trace)
    monkeypatch.setattr(trading_graph, "create_llm_client", factory)
    post = personal_bootstrap.post

    def statement_post(token, endpoint, params, fields, remaining, admit):
        response = post(token, endpoint, params, fields, remaining, admit)
        if endpoint in personal_bootstrap.FINANCE:
            frame = sample_rows(endpoint, ticker.replace(".SS", ".SH"))
            frame["ann_date"] = frame["f_ann_date"] = ["20230420", "20230820"]
            frame["end_date"] = ["20221231", "20230630"]
            if scenario == "fundamentals_coverage_gap" and endpoint == "cashflow":
                frame = frame.iloc[:0]
            response["data"].update(fields=list(frame.columns), items=frame.values.tolist())
        return response

    monkeypatch.setattr(personal_bootstrap, "post", statement_post)
    if scenario in {"synthesis_wrong_instrument", "synthesis_foreign_result", "synthesis_no_budget"}:
        from dataclasses import replace

        from tradingagents import personal_research_conclusion
        from tradingagents.analysis_budget import active_budget

        synthesize = personal_research_conclusion.synthesize_personal_research

        def test_synthesis_boundary(state, llm, **kwargs):
            if scenario == "synthesis_wrong_instrument":
                return synthesize(dict(state, company_of_interest="000001.SZ"), llm, **kwargs)
            if scenario == "synthesis_foreign_result":
                return replace(synthesize(state, llm, **kwargs), audit_digest="f" * 64)
            budget = active_budget()
            maximum = budget.max_calls
            budget.max_calls = budget.receipt()["admitted_attempts"]
            try:
                return synthesize(state, llm, **kwargs)
            finally:
                budget.max_calls = maximum

        monkeypatch.setattr(personal_research_conclusion, "synthesize_personal_research", test_synthesis_boundary)
    if scenario in MARKET_SOURCE_MISMATCHES:
        from tradingagents.agents.utils import market_data_validation_tools

        render = market_data_validation_tools.build_verified_market_snapshot
        monkeypatch.setattr(
            market_data_validation_tools,
            "build_verified_market_snapshot",
            lambda *args: render(*args).replace(*MARKET_SOURCE_MISMATCHES[scenario]),
        )
    if scenario == "fundamentals_metadata":
        from tradingagents.dataflows import current_tushare_statements

        render = current_tushare_statements._render

        def render_large_statement(*args):
            title, _, body = render(*args).partition("\n")
            # Exercise the retention cutoff with otherwise unchanged, real CSV rows.
            return title + "\n# Synthetic comparison-size fixture " + "x" * 16_384 + "\n" + body

        monkeypatch.setattr(current_tushare_statements, "_render", render_large_statement)
    if scenario == "unavailable_news":
        from scripts import personal_observations

        def unavailable_page(request_ticker, day, remaining, admit):
            assert (request_ticker, day) == (ticker, DAY)
            remaining()
            admit()
            with transport_trace.open("a", encoding="utf8") as out:
                out.write("personal:public_news_unavailable\n")
            raise OSError("synthetic issuer news transport failure")

        monkeypatch.setattr(personal_observations, "get_page", unavailable_page)
    selected_role, wire_content, expected_text = ROLE_MESSAGES.get(role_case, (None, None, None))
    requests = []

    def send(request, family):
        assert (
            request.method == "POST"
            and str(request.url) == "https://api.deepseek.com/v1/chat/completions"
        )
        assert request.headers.get("authorization") == "Bearer synthetic-example"
        body = json.loads(request.content)
        scoped = body.get("thinking") == {"type": "disabled"}
        names = {tool["function"]["name"] for tool in body.get("tools", [])}
        tool_result = any(msg["role"] == "tool" for msg in body["messages"])
        finish = "stop"
        message = {"role": "assistant", "content": "合成讨论。", "reasoning_content": REASONING}
        analyst = None
        phase = "debate_or_risk"
        completion_tokens = 12
        reasoning_tokens = 0
        verified_statement_prompt = None
        verified_market_prompt = None
        verified_synthesis_prompt = None
        statement_output_chars = None

        def tool(name, args):
            calls = message.setdefault("tool_calls", [])
            message["content"] = ""
            calls.append(
                {
                    "id": f"fixture-{len(requests)}-{len(calls)}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            )
            return "tool_calls"

        if "get_verified_market_snapshot" in names:
            analyst, phase = "market", "tools"
            if scenario == "length_tools":
                finish, message["content"] = "length", PARTIAL
            elif not tool_result and scoped and scenario == "fundamentals_metadata":
                finish = tool("get_stock_data", {
                    "symbol": ticker, "start_date": "2023-11-30", "end_date": DAY,
                })
            elif scoped and scenario == "fundamentals_metadata" and not any(
                msg["role"] == "tool" and "## close_50_sma values" in (msg.get("content") or "")
                for msg in body["messages"]
            ):
                finish = tool("get_indicators", {
                    "symbol": ticker, "indicator": "close_50_sma", "curr_date": DAY,
                    "look_back_days": 20,
                })
            elif not tool_result or scoped:
                finish = tool(
                    "get_verified_market_snapshot", {"symbol": ticker, "curr_date": DAY}
                )
        elif "get_news" in names:
            analyst, phase = "news", "tools"
            if news_probe is not None:
                news_probe(body["messages"], phase, transport_trace)
            if scenario == "unavailable_news":
                if not tool_result:
                    finish = tool(
                        "get_news",
                        {"ticker": ticker, "start_date": "2024-02-22", "end_date": DAY},
                    )
                else:
                    assert any(
                        msg["role"] == "tool"
                        and "DATA_UNAVAILABLE: news acquisition unavailable" in msg["content"]
                        for msg in body["messages"]
                    )
        elif "get_balance_sheet" in names:
            analyst, phase = "fundamentals", "tools"
            if scoped:
                if tool_result or scenario == "fundamentals_length":
                    finish, message["content"], completion_tokens = "length", PARTIAL, 4096
                elif scenario != "fundamentals_missing":
                    for name in sorted(STATEMENT_TOOLS):
                        finish = tool(
                            name, {"ticker": ticker, "curr_date": DAY, "freq": "quarterly"}
                        )
                    for name in sorted(STATEMENT_TOOLS):
                        finish = tool(
                            name, {"ticker": ticker, "curr_date": DAY, "freq": "annual"}
                        )
        elif body.get("response_format") == {"type": "json_object"}:
            phase = "finalizer"
            prompt = "\n".join(msg.get("content") or "" for msg in body["messages"])
            match = re.search(r"Finalize the (market|news|fundamentals) analyst", prompt)
            if "matching PersonalResearchSubmission" in prompt:
                phase = "research_synthesis"
                raw = prompt.split("Evidence and commentary JSON:\n", 1)[1]
                inputs, _ = json.JSONDecoder().raw_decode(raw)
                stages = inputs["stages"]
                assert stages.keys() == SYNTHESIS_ROLES
                assert all(row["role"] == role and row["text"].strip() for role, row in stages.items())
                market = inputs["market"]
                financial = inputs["financial"]
                assert len(market) == 1 and "market.close_return_20d" in next(iter(market.values()))
                assert "2022-12-31" in next(iter(financial.values()))
                if scenario in SYNTHESIS_CASES:
                    for role in SYNTHESIS_ROLES - {"bear"}:
                        if role != selected_role:
                            assert f"fixture-{role}-perspective" in stages[role]["text"]
                        elif expected_text is not None:
                            assert expected_text in stages[role]["text"]
                            assert REASONING not in stages[role]["text"] and "'type':" not in stages[role]["text"]
                    assert BEAR_CONCERNS.get(scenario, BEAR_CONCERNS["synthesis_low_risk"]) in stages["bear"]["text"]
                cautious = BEAR_CONCERNS["synthesis_high_risk"] in stages["bear"]["text"]
                market_id, financial_id = next(iter(market)), next(iter(financial))
                verified_synthesis_prompt = {
                    "roles": sorted(stages),
                    "market_values": sorted(market.values()),
                    "financial_values": sorted(financial.values()),
                    "bear_concern": "strong" if cautious else "limited",
                }
                content = {
                    "view": "cautious" if cautious else "constructive",
                    "support": "bull", "opposition": "bear", "stages": sorted(stages),
                    "market_fact": "synthetic-unknown-market" if scenario == "synthesis_wrong_market" else market_id,
                    "financial_fact": "synthetic-unknown-financial" if scenario == "synthesis_wrong_financial" else financial_id,
                    "tradeoff": "贷款质量仍待观察。" if cautious else "资金成本压力可控。",
                }
                if scenario == "synthesis_truncated":
                    finish, content["tradeoff"] = "length", PARTIAL
                if scenario == "synthesis_spoof_rating":
                    content["rating"] = "Buy"
                message["content"] = json.dumps(content)
            elif match:
                analyst = match[1]
                content = {
                    "report_markdown": "合成记录，已标注资料覆盖。",
                    "material_claims": [],
                    "evidence_notes": [],
                }
                if analyst == "market" and scoped:
                    _, _, raw_schema = prompt.rpartition("\nJSON Schema:\n")
                    schema = json.loads(raw_schema) if raw_schema else {}
                    definitions = schema.get("$defs", {})
                    citation = definitions.get("_PersonalMarketCitation", {})
                    verified_market_prompt = {
                        "closed_citation": citation.get("additionalProperties") is False
                        and set(citation.get("properties", {})) == {"evidence_id"},
                        "market_rows": all(text in prompt for text in (
                            f"M01 | Close on {DAY}: 12.00 CNY (qfq)",
                            f"M07 | 50-day SMA on {DAY}: 12.00",
                            "Exact quote: | close_50_sma | 12.00 |",
                        )),
                        "no_unbound_bollinger": "Exact quote: | boll |" not in prompt,
                        "advisory_context": scenario != "fundamentals_metadata" or all(
                            text in prompt for text in (
                                "Collected market context for commentary and evidence notes only.",
                                "from 2023-11-30 to 2024-02-29",
                                "## close_50_sma values",
                            )
                        ),
                    }
                    content["material_claims"] = [
                        {"evidence_id": "M01"}, {"evidence_id": "M07"}
                    ]
                    if scenario in MARKET_EXTRA_FIELDS:
                        content["material_claims"][0].update(MARKET_EXTRA_FIELDS[scenario])
                    if scenario == "market_unbound_indicator":
                        content["material_claims"][0]["evidence_id"] = "M99"
                if analyst == "news" and scenario == "incomplete":
                    content = {
                        "material_claims": [
                            {
                                "claim_id": "news.synthetic",
                                "statement": "测试",
                                "source_ref": "fixture-ref",
                            }
                        ],
                        PRIVATE_FIELD: PARTIAL,
                    }
                if analyst == "news" and scenario == "news_constraint":
                    content["material_claims"] = [
                        {
                            "claim_id": "wrong.namespace",
                            "statement": "测试",
                            "source_ref": "fixture-ref",
                            "source_quote": "测试",
                        }
                    ]
                if analyst == "news" and scenario == "news_false_claim":
                    content["material_claims"] = [
                        {
                            "claim_id": "news.false",
                            "statement": "发行人有一项公告。",
                            "source_ref": "fixture-unsupported-ref",
                            "source_quote": "不存在的引用",
                        }
                    ]
                if analyst == "news" and scenario == "length_finalizer":
                    finish, content = "length", {"report_markdown": PARTIAL}
                if analyst == "news" and scenario == "unavailable_news":
                    content["report_markdown"] = NO_NEWS_REPORT
                if analyst == "news" and news_probe is not None:
                    content["report_markdown"] += news_probe(body["messages"], phase, transport_trace)
                    if news_reply == "invalid":
                        content = {"report_markdown": ["synthetic malformed structure"]}
                    elif news_reply == "timeout":
                        raise family.ReadTimeout("synthetic transport timeout", request=request)
                if analyst == "fundamentals" and scoped:
                    wire_schema = _fundamental_wire_schema(prompt)
                    verified_statement_prompt = {
                        "wire_schema": wire_schema,
                        "fields": all(
                            field in prompt
                            for field in (
                                "report_markdown",
                                "material_claims",
                                "evidence_notes",
                                "evidence_id",
                            )
                        ),
                        "date_and_currency": all(
                            value in prompt for value in ("2022-12-31", "2023-04-20", "CNY")
                        ),
                        "quarterly": all(
                            f"{title} data for {ticker} (quarterly)" in prompt
                            for title in ("Balance Sheet", "Income Statement")
                        ),
                        "cashflow": (
                            f"get_cashflow (quarterly) through {DAY}: empty_frame." in prompt
                            if scenario == "fundamentals_coverage_gap"
                            else f"Cash Flow data for {ticker} (quarterly)" in prompt
                        ),
                        "annual": all(
                            f"{title} data for {ticker} (annual)" in prompt
                            for title in ("Balance Sheet", "Income Statement")
                        ),
                        "no_draft": "Unvalidated prose draft" not in prompt,
                    }
                    if wire_schema and scenario in SYNTHESIS_CASES | {
                        "fundamentals_metadata",
                        "fundamentals_invalid_payload",
                        "fundamentals_coverage_gap",
                        "fundamentals_wrong_evidence",
                        "fundamentals_false_value",
                        "fundamentals_excess_claims",
                    }:
                        claims = list(_statement_claims(prompt))
                        if scenario == "fundamentals_invalid_payload":
                            del claims[0]["evidence_id"]
                            claims[0][PRIVATE_FIELD] = PARTIAL
                            completion_tokens = (
                                2710 if "Previous structured attempt" not in prompt else 2978
                            )
                        if scenario == "fundamentals_wrong_evidence":
                            claims[0]["evidence_id"] = "R999"
                        if scenario == "fundamentals_false_value":
                            claims[0]["statement"] = "Reported value was 12.35 亿元."
                        if scenario == "fundamentals_excess_claims":
                            claims.append(claims[0].copy())
                        if scenario == "fundamentals_coverage_gap":
                            content["report_markdown"] = FINANCIAL_LIMITATION
                        content["material_claims"] = claims
                        if scenario == "fundamentals_metadata":
                            exact_rows = dict(
                                re.findall(r"^(R[0-9]{3}) \| (.+)$", prompt, re.MULTILINE)
                            )
                            expanded = dict(
                                content,
                                material_claims=[
                                    {
                                        "statement": "Exact amount and period from the statement row.",
                                        "source_ref": "financial-request:v1:" + "0" * 64,
                                        "source_quote": exact_rows[claim["evidence_id"]],
                                    }
                                    for claim in claims
                                ],
                            )
                            statement_output_chars = [
                                len(json.dumps(item)) for item in (content, expanded)
                            ]
                    if scenario == "fundamentals_large_report":
                        content["report_markdown"] = "测" * 481
                message["content"] = json.dumps(content)
                if analyst == "fundamentals":
                    if scenario == "fundamentals_partial_json":
                        message["content"] = message["content"][:-1]
                    if scenario == "fundamentals_duplicate_json":
                        message["content"] = message["content"][:-1] + ', "evidence_notes": []}'
                    if scenario == "fundamentals_finalizer_length":
                        finish, completion_tokens = "length", 4096
            else:
                assert "matching SentimentReport" in prompt
                analyst = "sentiment"
                message["content"] = json.dumps(
                    {
                        "overall_band": "Neutral",
                        "overall_score": 5,
                        "confidence": "low",
                        "narrative": "合成情绪材料。",
                        "material_claims": [],
                    }
                )
        elif "ResearchPlan" in names:
            phase = "research_plan"
            finish = tool(
                "ResearchPlan",
                wire_content if selected_role == "manager" else
                {"recommendation": "Buy", "rationale": "fixture-manager-perspective", "strategic_actions": "fixture"},
            )
        elif "TraderProposal" in names:
            phase = "trader"
            if not (role_case or "").startswith("trader_fallback_"):
                finish = tool("TraderProposal", wire_content if selected_role == "trader" else
                              {"action": "Buy", "reasoning": "fixture-trader-perspective"})
        elif scenario in SYNTHESIS_CASES:
            prompt = body["messages"][0].get("content") or ""
            if (role_case or "").startswith("trader_fallback_") and "You are a trading agent" in prompt:
                phase, message["content"] = "trader_fallback", wire_content
            elif "You are a Bear Analyst" in prompt:
                phase = "bear_researcher"
                if scenario == "synthesis_bear_length":
                    finish, message["content"], completion_tokens, reasoning_tokens = "length", None, 4096, 4096
                elif scenario == "synthesis_missing_role":
                    message["content"] = ""
                else:
                    message["content"] = BEAR_CONCERNS.get(scenario, BEAR_CONCERNS["synthesis_low_risk"])
            else:
                for name in ("Bull", "Aggressive", "Conservative", "Neutral"):
                    if re.search(r"^(?:You are (?:a |the )?|As the )" + name + r"\b", prompt, re.IGNORECASE):
                        role = name.lower()
                        message["content"] = (
                            "" if scenario == "synthesis_label_only_roles" and role in LABEL_ONLY_ROLES
                            else f"fixture-{role}-perspective"
                        )
                        if role == selected_role:
                            message["content"] = wire_content
                            if role_case == "conservative_empty":
                                finish, completion_tokens, reasoning_tokens = "length", 41, 37
                            elif role_case in {"bull_empty_length", "neutral_empty_length"}:
                                finish, completion_tokens, reasoning_tokens = "length", 4096, 4096
                        if role == "bull" and scenario == "synthesis_bull_length":
                            finish, message["content"], completion_tokens, reasoning_tokens = "length", None, 1024, 900
                        break

        if role_case and role_case.startswith("trader_fallback_"):
            sizing_instructions = [
                msg for msg in body["messages"] if "End that field with a blank line," in (msg.get("content") or "")
            ]
            assert len(sizing_instructions) == int(phase == "trader_fallback")
            if sizing_instructions:
                assert "top-level Reasoning:" in sizing_instructions[0]["content"]
                assert "--- on its own line" in sizing_instructions[0]["content"]
        observation = {
            "node": ensure_config()["metadata"].get("langgraph_node"),
            "analyst": analyst,
            "phase": phase,
            "bull_request": any(
                isinstance(msg.get("content"), str) and msg["content"].startswith("You are a Bull Analyst ")
                for msg in body["messages"]
            ),
            "long_argument": next((
                role for role, prefix in (
                    ("bear", "You are a Bear Analyst "), ("conservative", "As the Conservative Risk Analyst,"),
                    ("neutral", "As the Neutral Risk Analyst,"),
                ) if body["messages"][0]["content"].startswith(prefix)
            ), None),
            "neutral_request": any(
                isinstance(msg.get("content"), str) and msg["content"].startswith("As the Neutral Risk Analyst,")
                for msg in body["messages"]
            ),
            "model": body["model"],
            "thinking": body.get("thinking"),
            "has_thinking": "thinking" in body,
            "reasoning_effort": body.get("reasoning_effort"),
            "has_reasoning_effort": "reasoning_effort" in body,
            "max_tokens": body.get("max_tokens"),
            "alternate_cap": "max_completion_tokens" in body,
            "unmerged_extra_body": "extra_body" in body,
            "has_tool_choice": "tool_choice" in body,
            "tool_result": tool_result,
            "has_report_tool": "AnalystEvidenceReport" in names,
            "verified_statement_prompt": verified_statement_prompt,
            "verified_market_prompt": verified_market_prompt,
            "verified_synthesis_prompt": verified_synthesis_prompt,
            "statement_output_chars": statement_output_chars,
            "replayed_reasoning": any("reasoning_content" in msg for msg in body["messages"]),
            "sdk_retry": request.headers.get("x-stainless-retry-count"),
        }
        requests.append(observation)
        with transport_trace.open("a", encoding="utf8") as out:
            out.write("model\n")
        if wire_trace is not None:
            with wire_trace.open("a", encoding="utf8") as out:
                out.write(json.dumps(observation) + "\n")
        if scenario == "synthesis_budget_stop" and phase == "research_synthesis":
            from tradingagents.analysis_budget import active_budget

            active_budget().stop("deadline_exceeded")
        usage = {
            "prompt_tokens": 10,
            "completion_tokens": completion_tokens,
            "total_tokens": 10 + completion_tokens,
            "completion_tokens_details": {"reasoning_tokens": reasoning_tokens},
        }
        if scenario == "synthesis_missing_role" and phase == "bear_researcher":
            usage = {"prompt_tokens": 10}
        return family.Response(
            200,
            request=request,
            json={
                "id": "fixture-completion",
                "object": "chat.completion",
                "created": 1,
                "model": body["model"],
                "choices": [{"index": 0, "finish_reason": finish, "message": message}],
                "usage": usage,
            },
        )

    for family in httpx_transport_modules():
        monkeypatch.setattr(
            family.HTTPTransport,
            "handle_request",
            lambda self, request, module=family: send(request, module),
        )
    return requests


def assert_wire_policy(requests, *, full, quick, effort, limit):
    assert requests
    assert all(
        request["max_tokens"] == min(limit or 8192, (
            8192 if full and quick == "deepseek-v4-flash" and request["long_argument"] else 4096
        ))
        and not request["alternate_cap"]
        and not request["unmerged_extra_body"]
        for request in requests
    )
    assert all(request["sdk_retry"] == "0" for request in requests)
    analysts = [request for request in requests if request["analyst"]]
    assert {request["analyst"] for request in analysts} == ANALYSTS
    assert all(request["model"] == quick and not request["has_tool_choice"] for request in analysts)
    for request in requests:
        visible_argument = (request["bull_request"] or request["neutral_request"]) and quick == "deepseek-v4-flash"
        if full and (request["analyst"] or (visible_argument and effort is None)):
            assert request["thinking"] == {"type": "disabled"}
            assert not request["has_reasoning_effort"] and not request["replayed_reasoning"]
        else:
            assert not request["has_thinking"] and request["reasoning_effort"] == effort
            assert request["has_reasoning_effort"] is (effort is not None)
    market_followups = [r for r in analysts if r["analyst"] == "market" and r["tool_result"]]
    if not full:
        assert len(market_followups) == 1 and market_followups[0]["replayed_reasoning"]


def assert_unavailable_news_outcome(receipt, run_dir, attempts):
    assert attempts.count("personal:public_news_unavailable") == 1
    assert "personal:public_news" not in attempts
    assert receipt["enhancements"]["news"] == "unavailable"
    assert receipt["source_evidence"]["news"] == {
        "status": "unavailable",
        "returned_to_news_tool": False,
    }
    assert receipt["news_content_verified"] is False
    events = receipt["analyst_output_diagnostics"]["events"]
    assert [
        e["observation"] for e in events if e["analyst"] == "news" and e["stage"] == "finalizer"
    ] == ["deterministic_unavailable_news"]
    assert NO_NEWS_REPORT in (run_dir / receipt["report_relative_path"]).read_text(encoding="utf8")

    audit = json.loads((run_dir / "report" / "decision-audit.json").read_text(encoding="utf8"))
    evidence = audit["evidence_state"]
    capabilities = {"get_news", "sentiment_news"}
    outcomes = [
        row for row in evidence["acquisition_outcomes"] if row["capability"] in capabilities
    ]
    assert {row["capability"] for row in outcomes} == capabilities
    assert all(row["outcome"] == "unavailable" and not row.get("artifact_ref") for row in outcomes)
    unavailable_ids = {row["source_id"] for row in outcomes}
    assert all(claim["analyst"] != "news" for claim in evidence["material_claims"])
    assert all(fact["source_id"] not in unavailable_ids for fact in evidence["source_facts"])
    assert audit["admission_gate"]["admitted"] is True
    assert audit["admission_gate"]["readiness"] == "degraded"
    assert "optional_evidence_unavailable" in audit["admission_gate"]["diagnostic_codes"]


def assert_personal_financial_outcome(receipt, run_dir, scenario):
    events = receipt["analyst_output_diagnostics"]["events"]
    finalizers = [e for e in events if e["analyst"] == "fundamentals" and e["stage"] == "finalizer"]
    if scenario == "fundamentals_invalid_payload":
        assert [
            (e["observation"], e["validation_kind"], e["validation_fields"], e["completion_tokens"])
            for e in finalizers
        ] == [
            ("schema_validation", "schema_validation", ["material_claims[].evidence_id"], n)
            for n in (2710, 2978)
        ]
        return
    if scenario == "fundamentals_wrong_evidence":
        assert [(e["observation"], e["validation_kind"]) for e in finalizers] == [
            ("validation_error", "unknown_evidence_id")
        ] * 2
        return
    if scenario == "fundamentals_false_value":
        assert [(e["validation_kind"], e["validation_fields"]) for e in finalizers] == [
            ("schema_validation", ["material_claims[].statement"])
        ] * 2
        assert "12.35" not in (run_dir / receipt["report_relative_path"]).read_text(encoding="utf8")
        audit = json.loads((run_dir / "report" / "decision-audit.json").read_text(encoding="utf8"))
        assert all(
            not row["claim_id"].startswith("fundamentals.")
            for row in audit["evidence_state"]["claim_validations"]
        )
        return
    if scenario in {"fundamentals_large_report", "fundamentals_excess_claims"}:
        field = "report_markdown" if scenario == "fundamentals_large_report" else "material_claims"
        assert [(e["validation_kind"], e["validation_fields"]) for e in finalizers] == [
            ("schema_validation", [field])
        ] * 2
        return
    if scenario in {"fundamentals_partial_json", "fundamentals_duplicate_json"}:
        assert [(e["observation"], e["validation_kind"]) for e in finalizers] == [
            ("json_syntax", "json_syntax")
        ] * 2
        assert all("validation_fields" not in e for e in finalizers)
        return
    if scenario == "fundamentals_finalizer_length":
        assert [e["observation"] for e in finalizers] == ["sdk_length_finish_reason_error"]
        assert finalizers[0]["completion_tokens"] == 4096 and "validation_kind" not in finalizers[0]
        return
    if scenario not in {
        "fundamentals_metadata",
        "fundamentals_coverage_gap",
    }:
        return
    assert [e["observation"] for e in finalizers] == ["success"]
    audit = json.loads((run_dir / "report" / "decision-audit.json").read_text(encoding="utf8"))
    evidence = audit["evidence_state"]
    financial_claims = [
        row for row in evidence["material_claims"] if row["analyst"] == "fundamentals"
    ]
    expected_count = 4 if scenario == "fundamentals_coverage_gap" else 6
    assert [row["claim_id"] for row in financial_claims] == [
        f"fundamentals.claim-{n}" for n in range(1, expected_count + 1)
    ]
    validations = {row["claim_id"]: row for row in evidence["claim_validations"]}
    for claim in financial_claims:
        row = validations[claim["claim_id"]]
        assert row["status"] == "supported" and len(row["fact_ids"]) == 1
        if scenario == "fundamentals_metadata":
            comparison = row["comparison_evidence"]
            assert comparison["status"] == "unavailable"
            assert comparison["unavailable_reason"] == "input_limit" and comparison["checks"] == []
    financial_facts = [row for row in evidence["source_facts"] if row.get("financial_context")]
    assert len(financial_facts) == expected_count
    amounts = {"total_assets": "1000", "operating_revenue": "900", "cash_from_operations": "160"}
    groups = set()
    for fact in financial_facts:
        context = fact["financial_context"]
        digest = fact["artifact_ref"].removeprefix("artifact=sha256:")
        path = run_dir / "report" / "evidence_artifacts" / "sha256" / digest[:2] / f"{digest}.utf8.gz"
        raw = gzip.decompress(path.read_bytes())
        assert sha256(raw).hexdigest() == digest
        source = raw.decode("utf8")
        if scenario == "fundamentals_metadata":
            assert len(source) > 16_384
        row = next(reader([source[fact["source_span_start"]:fact["source_span_end"]]], strict=True))
        assert row[8:11] == [context["field"], amounts[context["field"]], "CNY_BASE_UNIT"]
        assert context["unit"] == "CNY" and context["scale"] == "1"
        assert context["period_end"] == "2022-12-31"
        assert context["period_basis"] == (
            "period_end_balance" if context["field"] == "total_assets" else "cumulative_report_type_1"
        )
        groups.add((context["field"], source.splitlines()[0].rsplit("(", 1)[-1].rstrip(")")))
    covered = set(amounts) if expected_count == 6 else {"total_assets", "operating_revenue"}
    assert groups == {(field, frequency) for field in covered for frequency in ("annual", "quarterly")}
    assert all(row["financial_context"]["decision_qualified"] is False for row in financial_facts)
    directional_facts = {row["fact_id"] for row in audit["validated_decision_context"]["facts"]}
    assert directional_facts.isdisjoint(row["fact_id"] for row in financial_facts)
    assert audit["admission_gate"]["admitted"] is True
    report = (run_dir / receipt["report_relative_path"]).read_text(encoding="utf8")
    if scenario == "fundamentals_metadata":
        for marker in (
            "total_assets | 1000 CNY",
            "operating_revenue | 900 CNY",
            "cash_from_operations | 160 CNY",
            "period_end=2022-12-31",
            "ann_date=2023-04-20",
            "retrieved_at=2024-02-29",
            "observed_at=2024-02-29",
        ):
            assert marker in report, marker
    if scenario == "fundamentals_coverage_gap":
        assert FINANCIAL_LIMITATION in report
        cashflow = [
            row
            for row in audit["financial_dispatch"]["requests"]
            if row["tool_name"] == "get_cashflow"
        ]
        assert len(cashflow) == 2 and all(row["artifact_sha256"] is None for row in cashflow)


@pytest.mark.parametrize(
    "scenario,full,quick,effort,limit",
    [
        ("success", True, "deepseek-v4-flash", None, 4096),
        ("synthesis_low_risk", True, "deepseek-v4-flash", None, None),
        ("synthesis_low_risk", True, "deepseek-v4-flash", None, 6144),
        ("synthesis_low_risk", True, "deepseek-v4-flash", None, 12288),
        ("success", False, "deepseek-v4-flash", None, 12288),
        ("success", True, "deepseek-flash", "high", 12288),
        ("success", True, "deepseek-flash", "high", 2048),
        ("success", False, "deepseek-v4-flash", None, 4096),
        ("length_tools", True, "deepseek-v4-flash", None, 4096),
        ("length_finalizer", True, "deepseek-v4-flash", None, 4096),
        ("incomplete", True, "deepseek-v4-flash", None, 4096),
        ("news_constraint", True, "deepseek-v4-flash", None, 4096),
        ("incomplete", False, "deepseek-v4-flash", None, 4096),
        ("news_false_claim", True, "deepseek-v4-flash", None, 4096),
        ("unavailable_news", True, "deepseek-v4-flash", None, 4096),
        ("fundamentals_length", True, "deepseek-v4-flash", None, 4096),
        ("fundamentals_missing", True, "deepseek-v4-flash", None, 4096),
        ("fundamentals_invalid_payload", True, "deepseek-v4-flash", None, 4096),
        ("fundamentals_partial_json", True, "deepseek-v4-flash", None, 4096),
        ("fundamentals_duplicate_json", True, "deepseek-v4-flash", None, 4096),
        ("fundamentals_finalizer_length", True, "deepseek-v4-flash", None, 4096),
        ("fundamentals_metadata", True, "deepseek-v4-flash", None, 4096),
        ("fundamentals_coverage_gap", True, "deepseek-v4-flash", None, 4096),
        ("fundamentals_wrong_evidence", True, "deepseek-v4-flash", None, 4096),
        ("fundamentals_false_value", True, "deepseek-v4-flash", None, 4096),
        ("fundamentals_large_report", True, "deepseek-v4-flash", None, 4096),
        ("fundamentals_excess_claims", True, "deepseek-v4-flash", None, 4096),
        *(
            (scenario, True, "deepseek-v4-flash", None, 4096)
            for scenario in (*MARKET_EXTRA_FIELDS, "market_unbound_indicator", *MARKET_SOURCE_MISMATCHES)
        ),
        *((scenario, True, "deepseek-v4-flash", None, 4096) for scenario in sorted(SYNTHESIS_CASES)),
    ],
)
def test_personal_entry_deepseek_wire(
    tmp_path, monkeypatch, capsys, caplog, scenario, full, quick, effort, limit
):
    from tradingagents import default_config

    monkeypatch.setattr(personal_full, "ROOT", tmp_path)
    monkeypatch.setattr(
        default_config,
        "DEFAULT_CONFIG",
        dict(
            default_config.DEFAULT_CONFIG,
            analysis_max_calls=60,
            llm_max_output_tokens=limit,
            deepseek_reasoning_effort=effort,
        ),
    )
    trace = tmp_path / "synthetic-transport.txt"
    requests = install_personal_deepseek_wire(monkeypatch, trace, scenario)
    monkeypatch.setenv("TRADINGAGENTS_QUICK_THINK_LLM", quick)
    args = ["--ticker", "600895.SH", "--run", "--tushare-points", "2000"]
    code = personal_full.main(args if full else [*args, "--basic"])
    output = capsys.readouterr()
    receipt = json.loads(output.out)
    valid_submission = scenario in SYNTHESIS_CASES | {
        "success",
        "unavailable_news",
        "news_false_claim",
        "fundamentals_metadata",
        "fundamentals_coverage_gap",
    }
    stopped = scenario == "synthesis_budget_stop"
    assert code == (1 if stopped else 0 if valid_submission else 3), receipt.get("error")
    assert receipt["status"] == ("failed" if stopped else "completed")
    assert receipt["report_written"] and receipt["usage_final"]
    assert (
        receipt["model_attempts"] == len(requests) == trace.read_text().splitlines().count("model")
    )
    assert receipt["admitted_attempts"] == len(trace.read_text().splitlines()) <= 60
    assert receipt["financial_attempts"] == 3
    if not full:
        assert "bull_response_diagnostics" not in receipt
        assert "bear_response_diagnostics" not in receipt
        assert "risk_response_diagnostics" not in receipt
    assert_wire_policy(requests, full=full, quick=quick, effort=effort, limit=limit)
    if scenario == "synthesis_low_risk":
        assert sorted(r["long_argument"] for r in requests if r["long_argument"]) == ["bear", "conservative", "neutral"]
    order = Counter((row["analyst"], row["phase"]) for row in requests)
    assert order["market", "tools"] == (3 if scenario == "fundamentals_metadata" else 2 if not full else 1)
    assert order["news", "finalizer"] == {
        "unavailable_news": 0,
        "incomplete": 2,
        "news_constraint": 2,
    }.get(scenario, 1)
    assert order["market", "finalizer"] == (
        0 if scenario in {"length_tools", *MARKET_SOURCE_MISMATCHES}
        else 2 if scenario in {*MARKET_EXTRA_FIELDS, "market_unbound_indicator"}
        else 1
    )
    assert order["fundamentals", "tools"] == 1
    assert order["fundamentals", "finalizer"] == {
        "fundamentals_length": 0,
        "fundamentals_missing": 0,
        "fundamentals_invalid_payload": 2,
        "fundamentals_partial_json": 2,
        "fundamentals_duplicate_json": 2,
        "fundamentals_wrong_evidence": 2,
        "fundamentals_false_value": 2,
        "fundamentals_large_report": 2,
        "fundamentals_excess_claims": 2,
    }.get(scenario, 1)
    assert all(
        row["has_report_tool"] is (not full)
        for row in requests
        if row["analyst"] in {"fundamentals", "market"} and row["phase"] == "tools"
    )
    for row in requests:
        if row["verified_statement_prompt"] is not None:
            assert all(row["verified_statement_prompt"].values()), row["verified_statement_prompt"]
        if row["verified_market_prompt"] is not None:
            assert all(row["verified_market_prompt"].values()), row["verified_market_prompt"]
        if row["statement_output_chars"] is not None:
            compact, expanded = row["statement_output_chars"]
            assert 0 < compact * 2 < expanded
    count_after_admission = sum(row["analyst"] is None for row in requests)
    assert bool(count_after_admission) is valid_submission
    if valid_submission:
        assert receipt["rating_status"] == "validated_decision"
        assert any(
            r["model"] == "deepseek-v4-pro" and r["phase"] == "research_plan" for r in requests
        )
        assert any(r["model"] == quick and r["phase"] == "debate_or_risk" for r in requests)
    else:
        assert receipt["rating_status"] == "no_rating"
    folder = tmp_path / "reports" / "personal" / receipt["run_id"]
    raw = (folder / "status.json").read_text(encoding="utf8")
    report_path = folder / receipt["report_relative_path"]
    report = report_path.read_text(encoding="utf8")
    assert json.loads(raw) == receipt
    if full:
        assert_personal_research_outcome(receipt, folder, scenario, requests)
    else:
        assert "research_synthesis_status" not in receipt
    assert all(
        token not in block
        for token in (REASONING, PARTIAL, PRIVATE_FIELD, "synthetic-example")
        for block in (output.out, output.err, caplog.text, raw, report)
    )
    if not valid_submission:
        assert "admission_blocked" in report and "required_evidence_unavailable" in report
    if scenario == "unavailable_news":
        assert order["news", "tools"] == 1
        assert_unavailable_news_outcome(receipt, folder, trace.read_text().splitlines())
    if scenario in {"incomplete", "news_constraint"}:
        events = receipt["analyst_output_diagnostics"]["events"]
        news = [
            event
            for event in events
            if event["analyst"] == "news" and event["stage"] == "finalizer"
        ]
        validation = (
            {
                "validation_kind": "schema_validation",
                "validation_fields": ["material_claims[].source_quote", "report_markdown"],
            }
            if scenario == "incomplete"
            else {"validation_kind": "claim_namespace"}
        )
        assert len(news) == 2 and all(
            {k: v for k, v in e.items() if k.startswith("validation_")}
            == (validation if full else {})
            for e in news
        )
    if scenario == "news_false_claim":
        audit = json.loads((folder / "report" / "decision-audit.json").read_text(encoding="utf8"))
        assert any(
            row["status"] == "unsupported" for row in audit["evidence_state"]["claim_validations"]
        )
    if scenario.startswith("fundamentals_"):
        assert_personal_financial_outcome(receipt, folder, scenario)
    if full and (valid_submission or scenario.startswith("market_")):
        assert_personal_market_outcome(receipt, folder, scenario)
    if scenario in {"length_tools", "length_finalizer", "fundamentals_length"}:
        analyst, stage, observation = {
            "length_tools": ("market", "initial_response", "raw_finish_reason_length"),
            "length_finalizer": ("news", "finalizer", "sdk_length_finish_reason_error"),
            "fundamentals_length": ("fundamentals", "initial_response", "raw_finish_reason_length"),
        }[scenario]
        assert "analyst_output_limit" in report
        assert {
            "analyst": analyst,
            "stage": stage,
            "observation": observation,
            "completion_tokens": 4096 if scenario == "fundamentals_length" else 12,
            "reasoning_tokens": 0,
        } in receipt["analyst_output_diagnostics"]["events"]


def assert_personal_research_outcome(receipt, folder, scenario, requests):
    report_path = folder / receipt["report_relative_path"]
    report = report_path.read_text(encoding="utf8")
    subject = report_path.parent / "2_research" / "conclusion.md"
    section = subject.read_text(encoding="utf8")
    manifest = json.loads((report_path.parent / "manifest.json").read_text(encoding="utf8"))
    assert section in report and "2_research/conclusion.md" in manifest["advisory_stages"]
    audit = json.loads((folder / "report" / "decision-audit.json").read_text(encoding="utf8"))
    assert not any(key.startswith("personal_research_conclusion") for key in audit)
    assert "bull_response_diagnostics" not in audit
    assert "bear_response_diagnostics" not in audit
    calls = [row for row in requests if row["phase"] == "research_synthesis"]
    expected = {
        "synthesis_wrong_market": "invalid_reference",
        "synthesis_wrong_financial": "invalid_reference",
        "synthesis_missing_role": "missing_role",
        "synthesis_bear_length": "missing_role",
        "synthesis_bull_length": "missing_role",
        "synthesis_label_only_roles": "missing_role",
        "synthesis_truncated": "submission_incomplete",
        "synthesis_budget_stop": "session_stopped",
        "synthesis_wrong_instrument": "missing_validated_evidence",
        "synthesis_foreign_result": "invalid_reference",
        "synthesis_no_budget": "budget_unavailable",
        "synthesis_spoof_rating": "submission_incomplete",
    }
    has_conclusion = scenario in {
        "fundamentals_metadata", "fundamentals_coverage_gap", "synthesis_low_risk", "synthesis_high_risk",
    }
    assert len(calls) == int(
        has_conclusion or expected.get(scenario) in {"invalid_reference", "submission_incomplete", "session_stopped"}
    )
    assert all(row["model"] == "deepseek-v4-pro" and not row["has_tool_choice"] for row in calls)
    assert receipt["research_synthesis_status"] == ("research_conclusion" if has_conclusion else "no_conclusion")
    if has_conclusion:
        assert "research_synthesis_reason" not in receipt and "无综合结论" not in section
        view = "偏谨慎" if scenario == "synthesis_high_risk" else "偏积极"
        assert f"研究观点：{view}" in section and "综合研究仅供参考" in section
        assert all(label in section for label in ("多头", "空头", "研究经理", "交易员", "激进", "保守", "中立"))
        assert r"market.close\_return\_20d" in section and "财报参考观测" in section
    else:
        assert receipt["research_synthesis_reason"] == expected.get(scenario, "missing_validated_evidence")
        assert "无综合结论" in section and "研究观点：" not in section
    if scenario in SYNTHESIS_CASES:
        decision = audit["trading_decision"]
        assert decision["rating"] == "Hold" and len(decision["facts"]) == 1
        assert [row["rule_id"] for row in decision["assertions"]] == ["market.return_20d.hold"]
        assert "synthetic-unknown" not in report and PARTIAL not in section
    bear_label_only = scenario in {"synthesis_missing_role", "synthesis_bear_length"}
    if scenario in SYNTHESIS_CASES:
        assert sum(row["phase"] == "bear_researcher" for row in requests) == 1
        length = scenario == "synthesis_bear_length"
        expected_bear = {
            "content_presence": "empty" if bear_label_only else "present",
            "finish_reason": "length" if length else "stop",
        }
        if scenario != "synthesis_missing_role":
            expected_bear.update(
                completion_tokens=4096 if length else 12,
                reasoning_tokens=4096 if length else 0,
            )
        assert receipt["bear_response_diagnostics"] == expected_bear
        bull_length = scenario == "synthesis_bull_length"
        assert receipt["bull_response_diagnostics"] == {
            "role": "bull",
            "content_presence": "empty" if bull_length or scenario == "synthesis_label_only_roles" else "present",
            "finish_reason": "length" if bull_length else "stop",
            "completion_tokens": 1024 if bull_length else 12,
            "reasoning_tokens": 900 if bull_length else 0,
        }
        assert REASONING not in json.dumps(receipt)
    if bear_label_only or scenario in {"synthesis_bull_length", "synthesis_label_only_roles"}:
        absent = {"synthesis_bull_length": ("bull",), "synthesis_label_only_roles": LABEL_ONLY_ROLES}.get(
            scenario, ("bear",)
        )
        assert receipt.get("research_synthesis_role_diagnostics") == [
            {"role": role, "reason": "label_only"} for role in absent
        ]
        assert section.count("只有角色标签") == len(absent)
        assert all(f"`{role}`" in section for role in absent)
        assert "fixture-" not in section
    else:
        assert "research_synthesis_role_diagnostics" not in receipt
    if scenario == "synthesis_budget_stop":
        assert (receipt["error"], receipt["stop_reason"], receipt["stop_stage"]) == (
            "research_budget_or_transport_stopped", "deadline_exceeded", "research_synthesis",
        )
        assert "supplement_attempts" not in receipt


def test_personal_bull_response_excludes_unknown_metadata_and_foreign_calls():
    from uuid import uuid4

    from langchain_core.outputs import ChatGeneration, LLMResult

    from scripts.personal_bull_response import PersonalBullResponse

    handler = PersonalBullResponse()
    bull, bear = uuid4(), uuid4()
    message = AIMessage(
        content=PARTIAL, additional_kwargs={"reasoning_content": REASONING},
        response_metadata={"finish_reason": PRIVATE_FIELD, "token_usage": {"completion_tokens": True}},
    )
    result = LLMResult(generations=[[ChatGeneration(message=message)]])
    handler.on_chat_model_start({}, [], run_id=bull, metadata={"langgraph_node": "Bull Researcher"})
    handler.on_chat_model_start({}, [], run_id=bear, metadata={"langgraph_node": "Bear Researcher"})
    handler.on_llm_end(result, run_id=bear)
    assert not handler.observation
    handler.on_llm_end(result, run_id=bull)
    assert handler.observation == {"role": "bull", "content_presence": "present"}


def test_personal_risk_responses_bind_first_start_and_matching_end_per_role():
    from uuid import uuid4

    from langchain_core.outputs import ChatGeneration, LLMResult

    from scripts.personal_bull_response import PersonalRiskResponses

    handler = PersonalRiskResponses()

    def start(node):
        call = uuid4()
        handler.on_chat_model_start({}, [], run_id=call, metadata={"langgraph_node": node})
        return call

    def end(call, content, **metadata):
        message = AIMessage(content=content, response_metadata=metadata, additional_kwargs={"reasoning_content": REASONING})
        handler.on_llm_end(LLMResult(generations=[[ChatGeneration(message=message)]]), run_id=call)

    aggressive = start("Aggressive Analyst")
    conservative = start("Conservative Analyst")
    neutral = start("Neutral Analyst")
    end(start("Conservative Analyst"), PARTIAL)
    end(start("Bull Researcher"), PARTIAL)
    end(uuid4(), PARTIAL)
    assert handler.observations == {}
    handler.on_llm_error(ValueError(PRIVATE_FIELD), run_id=aggressive)
    end(aggressive, PARTIAL)
    end(start("Aggressive Analyst"), PARTIAL)
    end(neutral, [{"type": "text", "text": PARTIAL}], finish_reason=PRIVATE_FIELD,
        token_usage={"completion_tokens": 1 << 31, "completion_tokens_details": {"reasoning_tokens": 7}})
    end(conservative, " \t", finish_reason="stop")
    end(conservative, PARTIAL, finish_reason="length")
    assert handler.observations == {
        "neutral": {"content_presence": "unknown"},
        "conservative": {"content_presence": "empty", "finish_reason": "stop"},
    }
    assert not handler.pending


def test_personal_bear_response_projection_bounds_metadata_and_retains_one_observation():
    response = AIMessage(
        content=" \n",
        response_metadata={
            "finish_reason": PRIVATE_FIELD,
            "token_usage": {"completion_tokens": 1 << 31, "completion_tokens_details": {"reasoning_tokens": 1}},
        },
        additional_kwargs={"reasoning_content": REASONING},
    )
    record_personal_bear_response(response)
    with personal_bear_response_scope(False) as disabled:
        record_personal_bear_response(response)
        assert disabled is None
    with personal_bear_response_scope(True) as observed:
        record_personal_bear_response(response)
        record_personal_bear_response(AIMessage(content="fixture-private-body"))
    assert observed == {"content_presence": "empty"}
    with personal_bear_response_scope(True) as observed:
        record_personal_bear_response(AIMessage(content=[{"type": "text", "text": PRIVATE_FIELD}]))
    assert observed == {"content_presence": "unknown"}
    with personal_bear_response_scope(True) as observed:
        record_personal_bear_response(AIMessage(
            content="",
            response_metadata={
                "token_usage": {"completion_tokens": 0, "completion_tokens_details": {"reasoning_tokens": 0}},
            },
        ))
    assert observed == {"content_presence": "empty", "completion_tokens": 0, "reasoning_tokens": 0}


def assert_personal_market_outcome(receipt, folder, scenario):
    report_path = folder / receipt["report_relative_path"]
    report = report_path.read_text(encoding="utf8")
    audit = json.loads((folder / "report" / "decision-audit.json").read_text(encoding="utf8"))
    market_claims = [
        claim for claim in audit["evidence_state"]["claim_validations"]
        if claim["claim_id"].startswith("market.")
    ]
    events = [
        event for event in receipt["analyst_output_diagnostics"]["events"]
        if event["analyst"] == "market" and event["stage"] == "finalizer"
    ]
    if scenario.startswith("market_"):
        assert not market_claims and audit["admission_gate"]["admitted"] is False
        if scenario in MARKET_SOURCE_MISMATCHES:
            assert not events
        else:
            observation = "validation_error" if scenario == "market_unbound_indicator" else "schema_validation"
            assert [event["observation"] for event in events] == [observation, observation]
        assert "98765" not in report
        return
    assert [event["observation"] for event in events] == ["success"]
    assert {claim["claim_id"]: claim["status"] for claim in market_claims} == {
        "market.M01": "supported", "market.M07": "supported",
    }
    for claim in market_claims:
        assert len(claim["fact_ids"]) == 1
    assert "Close on 2024-02-29: 12.00 CNY (qfq)" in report
    assert "50-day SMA on 2024-02-29: 12.00 CNY (qfq)" in report
    assert audit["admission_gate"]["admitted"] is True


@pytest.mark.parametrize(("text", "usable"), [
    ("Position Sizing: 0.05\r\n\r\n---\r\n\r\n2024年息差收窄。", True),
    ("Position Sizing: 5%\n\n---\n\n“息差收窄”只是一种可能。", True),
    ("Position Sizing: 5%\n\n----\n\n" + ROLE_ARGUMENT, False),
    ("Position Sizing: 5%\n\n---\n\nReasoning:", False),
    ("Position Sizing: 5%\n\n---\n\nHold。", False),
    ("Position Sizing: 5%\n\n---\n\nHold!\n\nReasoning:", False),
    ("Position Sizing: 5%\n\n---\n\n5.0%", False),
    ("Position Sizing: 5%\n追加一笔。\n\n---\n\n再逐步减仓。", False),
    ("Position Sizing: 分批建仓。\n\n---\n\n再逐步减仓。", False),
    ("Position Sizing: 5%\n---\n\n再逐步减仓。", False),  # Setext heading
    ("Position Sizing: 5%\n\n---\n\n  再逐步减仓。", False),
    ("Position Sizing: 5%\n\n---\n\n- 再逐步减仓。", False),
    ("Position Sizing: 5%\n\n---\n\n1. 再逐步减仓。", False),
])
def test_trader_freetext_sizing_section(text, usable):
    from tradingagents.personal_research_conclusion import _has_role_argument

    assert _has_role_argument("trader", text, trader_freetext=True) is usable


def test_sizing_instructions_limited_to_personal_full_trader():
    from unittest.mock import Mock

    from tradingagents.agents.analysts.submission import personal_full_prompt_scope
    from tradingagents.agents.utils.structured import invoke_structured_or_freetext

    prompt = [{"role": "user", "content": "synthetic"}]
    for personal, role in ((False, "Trader"), (True, "Research Manager")):
        plain = Mock()
        with personal_full_prompt_scope(personal):
            invoke_structured_or_freetext(None, plain, prompt, str, role)
        plain.invoke.assert_called_once_with(prompt)


@pytest.mark.parametrize("case", ROLE_MESSAGES)
def test_personal_synthesis_requires_role_argument(case, tmp_path, monkeypatch, capsys):
    from tradingagents import default_config

    role, _, expected = ROLE_MESSAGES[case]
    monkeypatch.setattr(personal_full, "ROOT", tmp_path)
    monkeypatch.setattr(default_config, "DEFAULT_CONFIG", dict(default_config.DEFAULT_CONFIG, analysis_max_calls=60))
    trace = tmp_path / "synthetic-transport.txt"
    requests = install_personal_deepseek_wire(monkeypatch, trace, "synthesis_low_risk", role_case=case)
    assert personal_full.main(["--ticker", "600895.SH", "--run", "--tushare-points", "2000"]) == 0
    receipt = json.loads(capsys.readouterr().out)
    folder = tmp_path / "reports/personal" / receipt["run_id"]
    assert json.loads((folder / "status.json").read_bytes()) == receipt
    assert receipt["report_written"] and (folder / receipt["report_relative_path"]).is_file()
    assert receipt["usage_final"] and receipt["admitted_attempts"] == len(trace.read_text().splitlines()) <= 60
    assert receipt["rating_status"] == "validated_decision"
    audit = json.loads((folder / "report/decision-audit.json").read_bytes())
    assert audit["trading_decision"]["rating"] == "Hold"
    if case in {"chinese", "bull_empty_length"}:
        bull, = [row for row in requests if row["bull_request"]]
        assert bull["model"] == "deepseek-v4-flash" and bull["thinking"] == {"type": "disabled"}
        assert bull["max_tokens"] == 4096 and not bull["has_reasoning_effort"] and bull["sdk_retry"] == "0"
        if case == "bull_empty_length":
            assert receipt["bull_response_diagnostics"] == {
                "role": "bull", "content_presence": "empty", "finish_reason": "length",
                "completion_tokens": 4096, "reasoning_tokens": 4096,
            }
    if case in {"neutral_chinese", "neutral_empty_length"}:
        neutral, = [row for row in requests if row["neutral_request"]]
        assert neutral["model"] == "deepseek-v4-flash" and neutral["thinking"] == {"type": "disabled"}
        assert not neutral["has_reasoning_effort"] and neutral["max_tokens"] == 8192 and neutral["sdk_retry"] == "0"
        if case == "neutral_empty_length":
            assert receipt["risk_response_diagnostics"]["roles"]["neutral"] == {
                "content_presence": "empty", "finish_reason": "length", "completion_tokens": 4096, "reasoning_tokens": 4096,
            }
            assert receipt["research_synthesis_role_diagnostics"] == [{"role": "neutral", "reason": "label_only"}]
    if case in {"chinese", "conservative_empty"}:
        roles = {
            risk: {"content_presence": "present", "finish_reason": "stop", "completion_tokens": 12, "reasoning_tokens": 0}
            for risk in ("aggressive", "conservative", "neutral")
        }
        if case == "conservative_empty":
            roles["conservative"] = {
                "content_presence": "empty", "finish_reason": "length", "completion_tokens": 41, "reasoning_tokens": 37,
            }
        assert receipt["risk_response_diagnostics"] == {"scope": "first_call_per_role", "roles": roles}
        assert "risk_response_diagnostics" not in audit
    if role == "trader":
        assert sum(row["phase"] == "trader" for row in requests) == 1
        assert sum(row["phase"] == "trader_fallback" for row in requests) == int(case.startswith("trader_fallback_"))
        if case.startswith("trader_fallback_"):
            report = next((folder / "report").rglob("trader.md")).read_text(encoding="utf8")
            assert ROLE_MESSAGES[case][1] in report
        if case in {"trader_empty_sizing", "trader_space_sizing", "trader_body_sizing"}:
            from tradingagents.agents.schemas import TraderProposal, render_trader_proposal

            plan = render_trader_proposal(TraderProposal(**ROLE_MESSAGES[case][1]))
            report = next((folder / "report").rglob("trader.md")).read_text(encoding="utf8")
            assert plan in report
            assert TRADER_SIZING not in json.dumps(receipt, ensure_ascii=False)
    assert sum(row["phase"] == "research_synthesis" for row in requests) == int(expected is not None)
    if expected is None:
        assert receipt["research_synthesis_reason"] == "missing_role"
        assert [issue["role"] for issue in receipt["research_synthesis_role_diagnostics"]] == [role]
        if role == "trader":
            assert receipt["research_synthesis_role_diagnostics"] == [{"role": "trader", "reason": "label_only"}]
    else:
        assert receipt["research_synthesis_status"] == "research_conclusion"
    assert REASONING not in json.dumps(receipt)


def test_structured_trader_observation_requires_matching_node_run_and_plan():
    from tradingagents.agents.schemas import TraderProposal, render_trader_proposal

    obs = PersonalTraderArgument()
    proposal = TraderProposal(action="Hold", reasoning=ROLE_ARGUMENT, position_sizing=TRADER_SIZING)
    plan = render_trader_proposal(proposal)
    state = {"run_id": "first", "trader_advisory_direction": {}, "trader_investment_plan": plan}

    def reason(**updates):
        _, issues = _stages(dict(state, **updates), obs)
        return next((issue.reason for issue in issues if issue.role == "trader"), None)

    obs.on_chain_start({}, state, run_id="node", name="Trader", metadata={"langgraph_node": "Trader"})
    obs.on_chain_end(proposal, run_id="unrelated", parent_run_id="other-node")
    assert reason() == "invalid_state"
    obs.on_chain_end(proposal, run_id="parser", parent_run_id="node")
    obs.on_chain_end({}, run_id="node")
    assert reason() is None
    assert reason(run_id="second") == reason(trader_investment_plan=plan + "!") == "invalid_state"
    obs.on_chain_start({}, dict(state, run_id="second"), run_id="next", name="Trader", metadata={"langgraph_node": "Trader"})
    assert reason(run_id="second") == "invalid_state"


@pytest.mark.parametrize(("body", "usable"), [
    ("Bull Analyst: **Bull Analyst:**\n多头研究员：", False),
    ("Bull Analyst: 多头研究员\n===", False),
    ("Bull Analyst: *Bull Analyst:*", False),
    ("Bull Analyst: > ### 多头研究员", False),
    ("Bull Analyst: - **Bull Analyst:**", False),
    ("Bull Analyst: ### Bull Analyst ###", False),
    ("Bull Analyst: > **Rationale:**", False),
    ("Bull Analyst: 息差收窄将压低盈利。", True),
    ("Bull Analyst: ### 息差收窄将压低盈利。", True),
    ("Bull Analyst: 息差收窄将压低盈利。\n===", True),
    ("Bull Analyst: ### 估值\n\n**息差改善仍需观察贷款质量。**", True),
    ("Bull Analyst: Bull Analyst: 贷款质量改善。", True),
])
def test_rendered_role_headings_preserve_the_original_argument(body, usable):
    stages, issues = _stages({"investment_debate_state": {"bull_history": body}})
    if usable:
        assert stages["bull"]["text"] == body
    else:
        assert "bull" not in stages
        assert (issues[0].role, issues[0].reason) == ("bull", "label_only")


@pytest.mark.parametrize(("role", "field", "body", "usable"), [
    ("manager", "investment_plan", "**Rationale**: *Rationale:*", False),
    ("trader", "trader_investment_plan", "**Reasoning**: > **Reasoning:**", False),
    ("trader", "trader_investment_plan", "**Position Sizing**: 5%", False),
    ("manager", "investment_plan", "**Strategic Actions**: 若息差继续收窄，应降低敞口。", True),
    ("trader", "trader_investment_plan", "**Reasoning**: ### 息差收窄将压低盈利。", True),
])
def test_role_template_echo_requires_a_body(role, field, body, usable):
    stages, issues = _stages({field: body})
    if usable:
        assert stages[role]["text"] == body
    else:
        assert (role, "label_only") in [(issue.role, issue.reason) for issue in issues]


def test_research_role_diagnostics_distinguish_blank_body_and_state():
    state = {
        "investment_debate_state": {"bull_history": "Bull Analyst: ", "bear_history": "fixture-bear-valid"},
        "investment_plan": " \t\n",
        "trader_investment_plan": "fixture-trader-valid",
        "risk_debate_state": {
            "aggressive_history": "fixture-aggressive-valid",
            "conservative_history": {"content": "fixture-invalid-state-private"},
        },
    }
    stages, issues = _stages(state)
    assert [issue.model_dump() for issue in issues] == [
        {"role": "bull", "reason": "label_only"},
        {"role": "manager", "reason": "blank_body"},
        {"role": "conservative", "reason": "invalid_state"},
        {"role": "neutral", "reason": "missing_state"},
    ]
    assert list(stages) == ["bear", "trader", "aggressive"]
    conclusion = PersonalResearchConclusion.for_state(state, reason="missing_role", role_diagnostics=issues)
    for language, labels in (
        ("zh-CN", ("只有角色标签", "正文为空白", "阶段状态无效", "阶段状态缺失")),
        ("English", ("Role label only", "Blank stage text", "Invalid stage state", "Missing stage state")),
    ):
        report = render_personal_research_conclusion(conclusion, language)
        assert all(label in report for label in labels)
        assert "fixture-" not in report and "Bull Analyst:" not in report


@pytest.mark.parametrize(
    ("investment", "reason"), [({}, "missing_state"), ({"investment_debate_state": None}, "invalid_state")],
)
def test_research_role_diagnostics_scope_missing_or_invalid_group(investment, reason):
    state = {
        **investment,
        "investment_plan": "manager body",
        "trader_investment_plan": "trader body",
        "risk_debate_state": {
            "aggressive_history": "aggressive body",
            "conservative_history": "conservative body",
            "neutral_history": "neutral body",
        },
    }
    stages, issues = _stages(state)
    assert list(stages) == ["manager", "trader", "aggressive", "conservative", "neutral"]
    assert [(issue.role, issue.reason) for issue in issues] == [("bull", reason), ("bear", reason)]


def test_research_role_diagnostics_does_not_ascribe_unrecognized_labels():
    state = {
        "investment_debate_state": {"bull_history": "Bear Analyst:", "bear_history": "Bear Analyst:"},
        "investment_plan": "Questions for the Credit Analyst:",
    }
    stages, issues = _stages(state)
    assert not stages
    assert [(issue.role, issue.reason) for issue in issues[:3]] == [
        ("bull", "invalid_state"), ("bear", "label_only"), ("manager", "invalid_state"),
    ]


def _news_tool_messages(variant):
    ticker = "600895.SS"
    args = {"ticker": ticker, "start_date": "2024-02-22", "end_date": DAY}
    source_ref = stable_acquisition_source_ref(
        "news",
        ticker,
        "2024-02-23" if variant == "stale_ref" else args["start_date"],
        DAY,
    )
    call = {"name": "get_news", "args": args, "id": "news-test", "type": "tool_call"}
    calls = [call]
    if variant == "duplicate_id":
        calls.append(call.copy())
    if variant == "pending":
        calls.append(dict(call, id="pending"))
    content = (
        "Dated synthetic issuer observation." if variant == "available" else "DATA_UNAVAILABLE"
    )
    outcome = make_source_acquisition_outcome(
        provider="fixture",
        capability="get_news",
        attempt=1,
        retrieved_at=f"{DAY}T08:15:00+00:00",
        source_ref=source_ref,
        tool_call_id="news-test",
        tool_name="get_news",
        content=content,
        status="success" if variant == "available" else "unavailable",
    )
    artifact = ToolExecutionEvidenceEnvelope(
        tool_call_id="news-test",
        tool_name="get_news",
        source_ref=source_ref,
        capability="get_news",
        acquisition_outcomes=(outcome,),
        selected_artifact=outcome.artifact
        if isinstance(outcome, SourceAcquisitionAvailable)
        else None,
    ).model_dump(mode="json")
    if variant == "malformed":
        artifact[PRIVATE_FIELD] = PARTIAL
    return [
        AIMessage(content="", tool_calls=calls),
        ToolMessage(content=content, tool_call_id="news-test", name="get_news", artifact=artifact),
    ]


@pytest.mark.parametrize("variant", ["stale_ref", "duplicate_id", "pending", "malformed", "available"])
def test_news_shortcut_requires_an_exact_unavailable_tool_result(variant):
    assert finalize_observed_unavailable_news(_news_tool_messages(variant), "600895.SS", DAY) is None


@pytest.mark.parametrize("observation", ["MAS-" + "e" * 64, "盘中触及涨停。"])
def test_normal_finalizer_uses_company_news_without_auxiliary_media(observation):
    from tradingagents.agents.analysts.submission import (
        personal_full_prompt_scope,
        process_analyst_response,
    )
    from tradingagents.evidence import AnalystEvidenceReport

    ticker = "600895.SS"
    messages = _news_tool_messages("available")
    prompts = []

    class Finalizer:
        def invoke(self, prompt):
            prompts.append(prompt)
            assert "Dated synthetic issuer observation." in prompt
            if observation in prompt:
                # Even a genuine quote and source ID cannot establish this unrelated paraphrase.
                return AnalystEvidenceReport(report_markdown="错误转述", material_claims=[{
                    "claim_id": "news.borrowed",
                    "statement": "盘中触及涨停。",
                    "source_ref": messages[-1].artifact["source_ref"],
                    "source_quote": messages[-1].content,
                }])
            return AnalystEvidenceReport(report_markdown="合成定稿")

    with personal_full_prompt_scope(True):
        assert finalize_observed_unavailable_news(messages, ticker, DAY) is None
        output = process_analyst_response(
            AIMessage(content="合成初稿"), finalizer=Finalizer(), analyst="news", ticker=ticker, trade_date=DAY,
            messages=messages, auxiliary_context=observation, personal_news_policy=True,
        )
    assert len(prompts) == 1 and output.report == "合成定稿" and not output.claims and not output.notes


def test_financial_collection_retains_frequencies_and_excludes_unbindable_text():
    ticker = "600895.SS"
    middle = "2021-12-31,2022-04-28,CNY,reported,1.0000"
    long_statement = "A" * 2_050 + "\n" + middle + "\n" + "B" * 2_050
    calls, results = [], []
    plans = [(name, "quarterly") for name in sorted(STATEMENT_TOOLS)] + [("get_cashflow", "annual")]
    for index, (name, frequency) in enumerate(plans):
        call_id = f"statement-{index}"
        ref = f"financial-request:v1:{index:064x}"
        gap = frequency == "annual"
        calls.append(
            {
                "name": name,
                "args": {"ticker": ticker, "curr_date": DAY, "freq": frequency},
                "id": call_id,
                "type": "tool_call",
            }
        )
        content = PARTIAL if gap else long_statement
        outcome = make_source_acquisition_outcome(
            provider="fixture",
            capability="company_financials",
            attempt=1,
            retrieved_at=f"{DAY}T08:15:00+00:00",
            source_ref=ref,
            tool_call_id=call_id,
            tool_name=name,
            content=content,
            status="unavailable" if gap else "success",
        )
        artifact = FinancialToolMessageAuditEnvelope(
            tool_call_id=call_id,
            tool_name=name,
            request_ref=ref,
            disposition="executed",
            artifact_sha256=outcome.artifact.artifact_sha256
            if isinstance(outcome, SourceAcquisitionAvailable)
            else None,
            acquisition_outcomes=(outcome,),
        ).model_dump(mode="json")
        results.append(
            ToolMessage(content=content, name=name, tool_call_id=call_id, artifact=artifact)
        )
    messages = [AIMessage(content="", tool_calls=calls), *results]
    assert not collected_personal_statements(messages[:-1], ticker, DAY)
    assert collected_personal_statements(messages, ticker, DAY)
    repeat_call = dict(calls[0], id="repeat")
    repeat_result = results[0].model_copy(
        update={
            "tool_call_id": "repeat",
            "artifact": dict(
                results[0].artifact, tool_call_id="repeat", disposition="duplicate_suppressed"
            ),
        }
    )
    repeated = [AIMessage(content="", tool_calls=[*calls, repeat_call]), *results, repeat_result]
    assert collected_personal_statements(repeated, ticker, DAY)
    unmatched = [
        AIMessage(content="", tool_calls=[*calls[1:], repeat_call]),
        *results[1:],
        repeat_result,
    ]
    assert not collected_personal_statements(unmatched, ticker, DAY)
    wrong_window = dict(repeat_call, args=dict(repeat_call["args"], freq="annual"))
    mismatched = [AIMessage(content="", tool_calls=[*calls, wrong_window]), *results, repeat_result]
    assert not collected_personal_statements(mismatched, ticker, DAY)
    prompt, catalog = _personal_statement_prompt(repeated, ticker, DAY)
    assert middle not in prompt and not catalog
    assert f"get_cashflow (annual) through {DAY}" in prompt and PARTIAL not in prompt


def test_bank_statement_excerpts_keep_core_data_and_expose_gaps_without_handles():
    from tradingagents.agents.analysts.statement_excerpts import statement_excerpts
    from tradingagents.financial_observations import (
        CURRENT_OBSERVATION_MARKER,
        CURRENT_STATEMENT_COLUMNS,
    )

    stamp = f"{DAY}T08:30:00+00:00"

    def row(period, announced, field, provider_field="", value=""):
        unit = "CNY_BASE_UNIT" if value else ""
        return ",".join(
            (
                period,
                announced,
                announced,
                stamp,
                stamp,
                provider_field,
                value,
                unit,
                field,
                value,
                unit,
                "financial-provider-artifact:v1:" + "0" * 64,
                "reported" if value else "missing",
            )
        )

    income = row("2023-06-30", "2023-08-20", "interest_income", "int_income", "7")
    expense = row("2023-06-30", "2023-08-20", "interest_expense", "int_exp", "5")
    latest_gap = row("2023-06-30", "2023-08-20", "net_income")
    earlier_profit = row("2022-12-31", "2023-04-20", "net_income", "n_income_attr_p", "2")
    future = row("2023-12-31", "2024-03-01", "interest_income", "int_income", "9")
    current = "# CURRENT-only; source=tushare; not strict PIT evidence."
    raw = "\n".join(
        (
            "# Income Statement data for 600895.SS (quarterly)",
            current,
            CURRENT_OBSERVATION_MARKER,
            ",".join(CURRENT_STATEMENT_COLUMNS),
            income,
            expense,
            latest_gap,
            earlier_profit,
            future,
        )
    )
    args = {
        "tool_name": "get_income_statement",
        "frequency": "quarterly",
        "ticker": "600895.SS",
        "trade_date": DAY,
        "source_ref": "fixture",
        "tool_call_id": "fixture",
    }
    rows, notes, gaps = statement_excerpts(
        raw, artifact_sha256=sha256(raw.encode()).hexdigest(), **args
    )
    assert [quote for quote, _ in rows] == [income, expense, earlier_profit]
    assert [(row.field, row.value, row.period_end) for _, row in rows] == [
        ("interest_income", "7", "2023-06-30"),
        ("interest_expense", "5", "2023-06-30"),
        ("net_income", "2", "2022-12-31"),
    ]
    assert all(row.unit == "CNY" and row.period_basis == "cumulative_report_type_1" for _, row in rows)
    assert notes == [current] and gaps == ["2023-06-30 net_income: missing"]
    assert statement_excerpts(raw, artifact_sha256="0" * 64, **args) == ([], [], [])


def test_personal_financial_unknown_validation_is_explicit_and_private(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from tests.test_personal_analyst_output_receipt import _run_receipt
    from tradingagents.agents.utils.structured import invoke_required_structured

    def reject(_):
        raise ValueError(PARTIAL)

    def exercise():
        result = invoke_required_structured(
            SimpleNamespace(invoke=reject),
            "synthetic",
            "Fundamentals Analyst",
            max_attempts=1,
            personal_validation_details=True,
        )
        assert result.value is None and result.reason == "validation_error"

    observations = _run_receipt(tmp_path, monkeypatch, exercise)
    assert observations == {
        "events": [
            {
                "analyst": "fundamentals",
                "stage": "finalizer",
                "observation": "validation_error",
                "validation_kind": "validation_unspecified",
            }
        ],
        "dropped_events": 0,
    }
    receipt = next(tmp_path.glob("*/status.json")).read_text(encoding="utf8")
    assert PARTIAL not in receipt


def test_personal_financial_content_cannot_supply_assembly_metadata():
    from pydantic import ValidationError

    from tradingagents.agents.analysts.submission import (
        _normalize_personal_fundamentals,
        _StatementEvidence,
    )
    from tradingagents.evidence import EVIDENCE_CONTRACT_VERSION, unsupported_numeric_claim_tokens
    from tradingagents.financial_observations import FinancialObservation

    citation = {"evidence_id": "R001"}
    observation = FinancialObservation(
        observation_id="finobs:" + "0" * 64,
        symbol="600895.SS",
        tool_name="get_cashflow",
        frequency="quarterly",
        field="cash_from_operations",
        provider_field="n_cashflow_act",
        value="1234567890",
        original_value="1234567890",
        original_unit="CNY_BASE_UNIT",
        period_end="2023-06-30",
        ann_date="2023-08-20",
        f_ann_date="2023-08-20",
        period_basis="cumulative_report_type_1",
        provider_artifact_identity="fixture-artifact",
    )
    quote = "2023-06-30,cash_from_operations,1234567890,CNY_BASE_UNIT"
    catalog = {
        "R001": _StatementEvidence("fixture-ref", quote, observation),
        "N001": _StatementEvidence("fixture-ref", "Exact note."),
    }
    payload = {
        "report_markdown": "Synthetic report.",
        "material_claims": [citation],
        "evidence_notes": [
            {"statement": "Synthetic coverage limitation.", "kind": "coverage", "evidence_id": "N001"}
        ],
    }
    _, (claim,), (note,) = _normalize_personal_fundamentals(payload, catalog)
    assert (claim.claim_id, note.note_id) == ("fundamentals.claim-1", "fundamentals.note-1")
    assert claim.contract_version == note.contract_version == EVIDENCE_CONTRACT_VERSION
    assert note.source_ref == claim.source_refs[0] == "fixture-ref"
    assert note.source_quote == "Exact note." and claim.source_quote == quote
    assert claim.statement == (
        "cash_from_operations: 1234567890 CNY "
        "(cumulative from fiscal year start through 2023-06-30; quarterly source)."
    )
    assert note.binding_status == "unverified" and note.decision_qualified is False
    with pytest.raises(ValidationError):
        _normalize_personal_fundamentals(
            dict(payload, contract_version=EVIDENCE_CONTRACT_VERSION), catalog
        )
    with pytest.raises(ValidationError):
        _normalize_personal_fundamentals(
            dict(payload, material_claims=[dict(citation, claim_id="fundamentals.fake")]), catalog
        )
    with pytest.raises(ValidationError):
        _normalize_personal_fundamentals(
            {k: v for k, v in payload.items() if k != "evidence_notes"}, catalog
        )
    with pytest.raises(ValidationError):
        _normalize_personal_fundamentals(
            dict(payload, evidence_notes=payload["evidence_notes"] * 4), catalog
        )
    with pytest.raises(ValidationError):
        _normalize_personal_fundamentals(
            dict(payload, evidence_notes=[dict(payload["evidence_notes"][0], statement="x" * 97)]),
            catalog,
        )
    with pytest.raises(ValidationError):
        _normalize_personal_fundamentals(
            dict(payload, material_claims=[dict(citation, evidence_id="N001")]), catalog
        )

    assert unsupported_numeric_claim_tokens((claim,), (quote,)) == ()
    restated = claim.model_copy(update={"statement": "2023-06-30 cash_from_operations 12.35 亿元。"})
    assert unsupported_numeric_claim_tokens((restated,), (quote,)) == ("12.35",)
    for extra in ({"statement": restated.statement}, {"amount": "12.35"}, {"source_quote": "wrong"}):
        with pytest.raises(ValidationError):
            _normalize_personal_fundamentals(
                dict(payload, material_claims=[dict(citation, **extra)]), catalog
            )


def test_analyst_policy_does_not_change_legacy_deepseek_or_openai_payloads():
    from langchain_core.messages import HumanMessage

    from tradingagents.llm_clients.openai_client import (
        DeepSeekChatOpenAI,
        NormalizedChatOpenAI,
        deepseek_analyst_non_thinking,
    )

    for client in (
        DeepSeekChatOpenAI(model="deepseek-reasoner", api_key="synthetic-example"),
        NormalizedChatOpenAI(model="gpt-4o", api_key="synthetic-example"),
    ):
        messages = [HumanMessage(content="Synthetic analyst input")]
        baseline = client._get_request_payload(messages)
        with deepseek_analyst_non_thinking():
            assert client._get_request_payload(messages) == baseline


@pytest.mark.parametrize(("model", "effort", "node", "full"), [
    ("deepseek-v4-flash", None, "Bull Researcher", False),
    ("deepseek-v4-flash", None, "Bear Researcher", True),
    ("deepseek-v4-flash", "high", "Bull Researcher", True),
    ("deepseek-v4-pro", None, "Bull Researcher", True),
    ("deepseek-flash", None, "Bull Researcher", True),
    ("deepseek-v4-flash", None, None, True),
    ("deepseek-v4-flash", None, "Neutral Analyst", False),
    ("deepseek-v4-flash", "high", "Neutral Analyst", True),
    ("deepseek-v4-pro", None, "Neutral Analyst", True),
    ("deepseek-v4-flash", None, "Conservative Analyst", True),
    ("deepseek-v4-flash", None, "Aggressive Analyst", True),
])
def test_visible_argument_policy_preserves_other_payloads(model, effort, node, full):
    from langchain_core.runnables import RunnableLambda

    from tradingagents.agents.analysts.submission import personal_full_prompt_scope
    from tradingagents.llm_clients.openai_client import DeepSeekChatOpenAI

    client = DeepSeekChatOpenAI(model=model, reasoning_effort=effort, max_tokens=2048, api_key="synthetic-example")
    build = RunnableLambda(lambda text: client._get_request_payload(text))
    before = build.invoke("synthetic")
    with personal_full_prompt_scope(full):
        actual = build.invoke("synthetic", config={"metadata": {"langgraph_node": node}})
    assert actual == before


@pytest.mark.parametrize("overrides", [
    {"reasoning_effort": "high"},
    {"extra_body": {"thinking": {"type": "enabled"}}},
    {"extra_body": {"reasoning_effort": "low"}},
])
def test_neutral_policy_preserves_explicit_request_options(overrides):
    from langchain_core.runnables import RunnableLambda

    from tradingagents.agents.analysts.submission import personal_full_prompt_scope
    from tradingagents.llm_clients.openai_client import DeepSeekChatOpenAI

    client = DeepSeekChatOpenAI(model="deepseek-v4-flash", max_tokens=2048, api_key="synthetic-example")
    build = RunnableLambda(lambda text: client._get_request_payload(text, **overrides))
    expected = build.invoke("synthetic")
    with personal_full_prompt_scope(True):
        assert build.invoke("synthetic", config={"metadata": {"langgraph_node": "Neutral Analyst"}}) == expected
