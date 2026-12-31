"""Paired Personal Full regression at the model transport boundary."""

import json
from hashlib import sha256

import pytest

from scripts import personal_full
from tests.test_personal_deepseek_policy import install_personal_deepseek_wire
from tests.test_personal_media_pair import CHECKED, export, select  # noqa: F401
from tests.test_personal_preanalysis import (
    SYNTHETIC_BODY,
    TICKER,
    URL,
    article,
    comparable_report,
    write_review,
)
from tradingagents import default_config
from tradingagents.analysis_budget import httpx_transport_modules

CITATION = "MAS-" + CHECKED["body_sha256"]
MARKERS = (CITATION, URL, SYNTHETIC_BODY, "证券之星盘中报道", "MyAgentSearch", "limit_up_touch")


def news_payload(case, visible):
    """Only a responder that actually saw the observation can copy or misattribute it."""
    content = {"report_markdown": "合成记录，已标注资料覆盖。"}
    if not visible or case == "ignore":
        return content
    content["report_markdown"] += CITATION
    source = {"source_ref": CITATION, "source_quote": "触及涨停", "statement": "盘中触及涨停。"}
    if case in ("claim", "both", "namespace"):
        name = "extra.touch" if case == "namespace" else "news.touch"
        content["material_claims"] = [dict(source, claim_id=name)]
    if case in ("note", "both"):
        content["evidence_notes"] = [dict(source, note_id="news.note", kind="coverage")]
    return content


def observe(monkeypatch, route, case, requests):
    leaks = []
    submitted = False

    def wrap(send, family):
        def respond(transport, request):
            nonlocal submitted
            raw = json.dumps(json.loads(request.content), ensure_ascii=False)
            visible = any(marker in raw for marker in MARKERS)
            response = send(transport, request)
            row = requests[-1]
            if visible:
                leaks.append((row["node"], row["phase"]))
            if row["analyst"] != "news" or route not in ("direct", "finalizer"):
                return response
            if route == "finalizer" and row["phase"] == "tools":
                return response
            choice = response.json()
            if case == "namespace" and submitted:
                visible = False
            submitted = True
            message = choice["choices"][0]["message"]
            if route == "direct" and row["phase"] == "tools":
                message.update(content="", tool_calls=[{
                    "id": "direct-news", "type": "function",
                    "function": {"name": "AnalystEvidenceReport", "arguments": json.dumps(news_payload(case, visible))},
                }])
                choice["choices"][0]["finish_reason"] = "tool_calls"
            elif row["phase"] == "finalizer":
                message["content"] = json.dumps(news_payload(case, visible))
            else:
                return response
            return family.Response(200, request=request, json=choice)

        return respond

    for family in httpx_transport_modules():
        cls = family.HTTPTransport
        monkeypatch.setattr(cls, "handle_request", wrap(cls.handle_request, family))
    return leaks


def formal_result(audit):
    # Runs mint new event IDs, retrieval times and a run-specific identity source ID.
    # Compare every evidence field except those bindings, preserving order.
    evidence = audit["evidence_state"]
    for owner in (evidence, evidence["market_snapshot"]):
        for event in owner["physical_attempt_events"]:
            event.pop("attempt_event_id", None)
            event.pop("sequence_id", None)
    for row in evidence["acquisition_outcomes"]:
        row.pop("retrieved_at")
        if row["capability"] == "instrument_identity":
            row.pop("source_id")
    return evidence, audit["trading_decision"], audit["admission_gate"]


def run_full(tmp_path, monkeypatch, capsys, export_packet, route, case, cap):
    monkeypatch.setattr(personal_full, "ROOT", tmp_path)
    monkeypatch.setitem(default_config.DEFAULT_CONFIG, "analysis_max_calls", cap)
    root = tmp_path / "reports" / "personal"
    if case != "missing":
        if export_packet is None:
            write_review(root, [article()])
        else:
            select(root, export_packet(root))
    trace = tmp_path / "transport.txt"
    scenario = route if route not in ("direct", "finalizer") else "synthesis_low_risk"
    requests = install_personal_deepseek_wire(monkeypatch, trace, scenario)
    leaks = observe(monkeypatch, route, case, requests)
    args = ["--ticker", TICKER, "--run", "--tushare-points", "2000"]
    code = personal_full.main(args + (["--skip-analysis-evidence"] if case == "disabled" else []))
    receipt = json.loads(capsys.readouterr().out)
    folder = root / receipt["run_id"]
    assert json.loads((folder / "status.json").read_bytes()) == receipt
    assert not leaks
    sends = trace.read_text().splitlines()
    assert len(sends) == receipt["admitted_attempts"] <= cap
    assert sends.count("model") == len(requests) == receipt["model_attempts"]
    assert len(sends) - len(requests) == receipt["data_attempts"]
    models = [(row["node"], row["phase"], row["model"]) for row in requests]
    usage = code, sends, models, receipt.get("stop_reason"), receipt.get("stop_stage")
    if code == 1:
        assert "analysis_evidence" not in receipt
        if route != "synthesis_budget_stop":
            assert receipt["stop_reason"] == "call_limit_exceeded" and not receipt["report_written"]
            return usage, None, None, None
        assert receipt["research_synthesis_reason"] == "session_stopped"
    else:
        assert receipt["analysis_evidence"]["status"] == (case if case in ("missing", "disabled") else "ready")
    audit = json.loads((folder / "report/decision-audit.json").read_bytes())
    assert not any(m in json.dumps(audit, ensure_ascii=False) for m in MARKERS)
    path = folder / receipt["report_relative_path"]
    data = path.read_bytes()
    report = data.decode()
    included = code != 1 and case not in ("missing", "disabled")
    assert report.count(f"[{CITATION}]({URL})") == int(included)
    assert SYNTHETIC_BODY not in report
    rendered = [event for event in receipt["analyst_output_diagnostics"]["events"]
                if event["observation"] == "reviewed_fact_rendered"]
    assert len(rendered) == int(included)
    if included:
        report, section = report.split("\n\n---\n\n## 独立媒体参考（MyAgentSearch）")
        assert "未参与模型分析" in section and "09:31" in section and CITATION in section
    manifest = json.loads((path.parent / "manifest.json").read_bytes())
    assert sha256(data).hexdigest() == manifest["files"]["complete_report.md"]
    for stage in manifest["advisory_stages"]:
        assert CITATION not in (path.parent / stage).read_text(encoding="utf8")
    if route in ("direct", "finalizer", "synthesis_low_risk"):
        coverage = receipt["decision_coverage"]["source_availability"]
        assert (coverage["covered_count"], coverage["total_count"]) == (13, 14)
        assert code == 0 and audit["trading_decision"]["rating"] == "Hold"
        if route == "synthesis_low_risk":
            assert receipt["research_synthesis_status"] == "research_conclusion"
        else:
            assert receipt["research_synthesis_reason"] == "budget_unavailable"
    elif route == "news_constraint":
        assert code == 3 and audit["trading_decision"] is None
    elif route == "unavailable_news":
        from tests.test_personal_deepseek_policy import NO_NEWS_REPORT
        assert NO_NEWS_REPORT in report and code == 0
    formal = {key: receipt.get(key) for key in (
        "outcome", "rating_status", "decision_coverage", "full_data_acceptance", "verified_inputs",
        "news_content_verified", "research_synthesis_status", "research_synthesis_reason",
    )}
    return usage, formal_result(audit), formal, comparable_report(report)


@pytest.mark.parametrize(("route", "cap"), [("finalizer", 27), ("direct", 26)])
def test_paired_full(tmp_path, monkeypatch, capsys, export, route, cap):  # noqa: F811
    def run(case):
        with monkeypatch.context() as patches:
            return run_full(tmp_path / case, patches, capsys, export, route, case, cap)

    baseline = run("missing")
    assert len(baseline[0][1]) == cap
    for case in ("ignore", "prose", "claim", "note", "both", "namespace", "disabled"):
        assert run(case) == baseline, case


@pytest.mark.parametrize(("route", "cap", "expected"), [
    ("finalizer", 20, 1), ("synthesis_budget_stop", 60, 1),
    ("synthesis_low_risk", 60, 0), ("news_constraint", 60, 3), ("unavailable_news", 60, 0),
])
def test_preserves_existing_outcome(tmp_path, monkeypatch, capsys, export, route, cap, expected):  # noqa: F811
    def run(case):
        with monkeypatch.context() as patches:
            return run_full(tmp_path / case, patches, capsys, export, route, case, cap)

    baseline = run("missing")
    assert baseline[0][0] == expected
    assert run("both") == baseline


def test_local_review_survives_namespace_trap(tmp_path, monkeypatch, capsys):
    """Keep the real Full regression runnable without a separate producer checkout."""
    run_full(tmp_path, monkeypatch, capsys, None, "finalizer", "namespace", 27)
