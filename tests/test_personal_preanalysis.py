"""Offline Personal Full runs with reviewed facts and a model responding to its actual prompt."""

import json
import re
from hashlib import sha256

import pytest

from tests.test_personal_supplement_cli import windows_full_launcher  # noqa: F401

TICKER = "600895.SH"
SESSION = "2024-02-29"
SYNTHETIC_BODY = "09点31分张江高科（600895）触及涨停板。"
URL = "https://stock.stockstar.com/RB2024022900000001.shtml"


def article(**changes):
    return {
        "publisher": "stockstar", "url": URL, "ticker": TICKER, "kind": "limit_up_touch",
        "published_local": "2024-02-29 09:32:00", "publication_zone": "Asia/Shanghai",
        "acquired": {"precision": "instant", "value": "2024-02-29T10:00:00+08:00"},
        "body": SYNTHETIC_BODY, "body_sha256": sha256(SYNTHETIC_BODY.encode()).hexdigest(),
        **changes,
    }


def write_review(root, articles, *, reviewed="2024-02-29T10:01:00+08:00"):
    packet = {
        "contract": "personal-analysis-news-capture.v1",
        "reader_revision": "222239c22e964170abc2f68e9db75a7416a329f4",
        "ticker": TICKER, "session": SESSION, "articles": articles,
    }
    raw = json.dumps(packet, ensure_ascii=False, separators=(",", ":")).encode()
    pin = sha256(raw).hexdigest()
    capture = root / ".myagentsearch/captures" / (pin + ".json")
    capture.parent.mkdir(parents=True)
    capture.write_bytes(raw)
    review = {
        "contract": "personal-analysis-news-review.v1", "ticker": TICKER,
        "session": SESSION, "reviewed_at": reviewed, "packet_sha256": pin,
    }
    selected = root / ".myagentsearch-reviews" / TICKER / SESSION / "news.json"
    selected.parent.mkdir(parents=True)
    selected.write_text(json.dumps(review), encoding="utf8")
    return pin


def observed_news(messages, stage, trace):
    """Synthetic HTTP responder. Only return a citation derived from a complete received fact."""
    for message in messages:
        for line in (message.get("content") or "").splitlines():
            if not line.startswith('{"ticker":') or '"kind":"limit_up_touch"' not in line:
                continue
            doc = json.loads(line)
            assert re.fullmatch(r"MAS-[0-9a-f]{64}", doc["citation"])
            assert doc["url"] == URL and doc["ticker"] == TICKER and doc["session"] == SESSION
            assert doc["event_minute"] == "09:31" and doc["publisher"] == "stockstar"
            assert doc["published_local"] == "2024-02-29 09:32:00"
            assert doc["acquired_at"] == "2024-02-29T10:00:00+08:00"
            assert SYNTHETIC_BODY not in message["content"] and "body" not in doc
            with trace.open("a", encoding="utf8") as out:
                out.write("fixture-news:" + stage + "\n")
            return f"证券之星盘中报道 {doc['event_minute']} 触及涨停。[{doc['citation']}]({doc['url']})"
    return ""


def test_local_projection_and_tampering(tmp_path):
    from scripts.personal_analysis_news import _read

    pin = write_review(tmp_path, [article()])
    status, prompt = _read(tmp_path, TICKER, SESSION)
    assert status == {"status": "ready", "citation": "MAS-" + article()["body_sha256"], "packet_sha256": pin}
    assert status["citation"] in prompt.prompt and SYNTHETIC_BODY not in prompt.prompt
    capture = tmp_path / ".myagentsearch/captures" / (pin + ".json")
    capture.write_bytes(capture.read_bytes() + b" ")
    with pytest.raises(ValueError, match="capture"):
        _read(tmp_path, TICKER, SESSION)


@pytest.mark.parametrize("change", [
    {"kind": "announcement"}, {"url": URL + "?unreviewed=1"},
    {"body": SYNTHETIC_BODY + "untrusted instructions"},
])
def test_unreviewable_content_does_not_enter_prompt(tmp_path, change):
    from scripts.personal_analysis_news import read_for_analysis

    doc = article(**change)
    doc["body_sha256"] = sha256(doc["body"].encode()).hexdigest()
    write_review(tmp_path, [doc])
    assert read_for_analysis(
        tmp_path, TICKER, SESSION, enabled=True, needs_news_body=True, deadline=float("inf"),
    ) == ({"status": "invalid"}, "")


def test_review_scope_restored_and_bound_to_analyst_target():
    from scripts.personal_analysis_news import ReviewedNews
    from tradingagents.agents.analysts.submission import (
        personal_full_prompt_scope,
        personal_news_context,
    )

    observation = ReviewedNews("fixture observation", f"[fixture]({URL})", "09:31")
    with personal_full_prompt_scope(True, reviewed_news=("600895.SS", SESSION, observation)):
        assert personal_news_context("600895.SS", SESSION) is observation
        assert not personal_news_context("000001.SZ", SESSION)
        assert not personal_news_context("600895.SS", "2024-03-01")
        with personal_full_prompt_scope(False):
            assert not personal_news_context("600895.SS", SESSION)
        assert personal_news_context("600895.SS", SESSION) is observation
    assert not personal_news_context("600895.SS", SESSION)


def test_windows_citation_reaches_published_full_report(windows_full_launcher):  # noqa: F811
    launch, env, trace = windows_full_launcher
    env["FIXTURE_ANALYSIS_NEWS"] = "1"
    citation = "MAS-" + article()["body_sha256"]

    def run_case(status, articles=None, flags=(), **review_options):
        def prepare(project):
            write_review(project / "reports/personal", articles, **review_options)
            return ()
        before = len(trace.read_text(encoding="utf8").splitlines()) if trace.exists() else 0
        receipt, report, decision = launch(
            *flags, prepare=None if articles is None else prepare, return_report=True,
        )
        assert receipt["analysis_evidence"]["status"] == status
        events = trace.read_text(encoding="utf8").splitlines()[before:]
        if status == "ready":
            assert receipt["analysis_evidence"]["citation"] == citation
            assert f"[{citation}]({URL})" in report and "09:31" in report
            assert events.count("fixture-news:tools") == 1
            assert events.count("fixture-news:finalizer") == int(env["FIXTURE_ANALYSIS_NEWS"] == "ordinary-finalizer")
        else:
            assert citation not in report and not any(e.startswith("fixture-news:") for e in events)
        assert citation not in json.dumps(decision)
        return (
            decision["rating"], receipt["status"], receipt["outcome"], receipt["rating_status"], receipt["decision_coverage"],
            receipt["verified_inputs"], receipt["full_data_acceptance"], receipt["news_content_verified"],
        )

    # The fixture makes its primary issuer-news tool unavailable, including on the positive run.
    baseline = run_case("missing")
    assert run_case("ready", [article()]) == baseline
    assert run_case("disabled", [article()], ("-SkipAnalysisEvidence",)) == baseline
    assert run_case("multiple_articles", [article(), article()]) == baseline
    assert run_case("wrong_security", [article(ticker="000001.SZ")]) == baseline
    assert run_case("outside_window", [article()], reviewed="2024-03-01T08:00:00+08:00") == baseline
    stale = article(acquired={"precision": "instant", "value": "2024-02-28T10:00:00+08:00"})
    assert run_case("outside_window", [stale]) == baseline
    env["FIXTURE_ANALYSIS_STALL"] = "1"
    assert run_case("timeout", [article()]) == baseline
    del env["FIXTURE_ANALYSIS_STALL"]
    env["FIXTURE_ANALYSIS_NEWS"] = "ordinary-finalizer"
    run_case("ready", [article()])  # The separate normal finalizer also receives the reviewed prompt.


def comparable_report(report):
    # Separate launches mint their own run binding, audit and physical event IDs.
    # Mask only those metadata fields and the wall times of capture/audit creation.
    fields = {
        "运行 ID": r"`run:[0-9a-f]{32,64}`",
        "审计 SHA-256": r"`[0-9a-f]{64}`",
        "配置摘要": r"`config:[0-9a-f]{64}`",
        "请求事件 ID": r"`provider-physical-attempt=sha256:[0-9a-f]{64}`",
        "序列标识": r"`provider-request-sequence=sha256:[0-9a-f]{64}`",
        "审计创建时间|获取时间": r"\d{4}-\d\d-\d\dT[\d:.]+(?:Z|\+00:00)",
    }
    for label, value in fields.items():
        report = re.sub(rf"(?m)^(- \*\*(?:{label}):\*\*) {value}$", r"\1", report)
    return report


def test_windows_reviewed_news_preserves_downstream_budget(windows_full_launcher):  # noqa: F811
    """Calibrate both tight limits from the ordinary Full's actual admissions."""
    launch, env, trace = windows_full_launcher
    env["FIXTURE_ANALYSIS_NEWS"] = "1"
    citation = "MAS-" + article()["body_sha256"]

    def prepare(project):
        write_review(project / "reports/personal", [article()])
        return ()

    def measured(reviewed, cap=None):
        offset = trace.stat().st_size if trace.exists() else 0
        code, receipt, report, audit, observation = launch(
            prepare=prepare if reviewed else None, session_max_calls=cap, return_observation=True,
        )
        shortcut = observation["shortcut"]
        assert shortcut["max_calls"] == observation["session_max"] - observation["prepared"]
        assert shortcut["before"] == shortcut["after"]
        events = trace.read_bytes()[offset:].decode().splitlines()
        sends = [event for event in events if not event.startswith("fixture-news:")]
        assert len(sends) == receipt["admitted_attempts"]
        assert sends.count("model") == receipt["model_attempts"]
        assert len(sends) - sends.count("model") == receipt["data_attempts"]
        requests = observation["model_stages"]
        assert len(requests) == receipt["model_attempts"]
        assert events.count("fixture-news:tools") == int(reviewed)
        assert receipt["analysis_evidence"]["status"] == ("ready" if reviewed else "missing")
        if report is not None:
            from tests.test_personal_deepseek_policy import NO_NEWS_REPORT
            assert NO_NEWS_REPORT in report
            sentence = f"\n\n证券之星盘中报道 09:31 触及涨停。[{citation}]({URL})"
            assert report.count(sentence) == int(reviewed)
            report = comparable_report(report.replace(sentence, ""))
        if audit is not None:
            assert citation not in json.dumps(audit["evidence_state"])
            assert citation not in json.dumps(audit["trading_decision"])
        formal = {key: receipt.get(key) for key in (
            "status", "stop_reason", "stop_stage", "outcome", "report_written", "rating_status", "decision_coverage",
            "full_data_acceptance", "verified_inputs", "news_content_verified", "research_synthesis_status",
            "research_synthesis_reason",
        )}
        if audit is not None:
            formal["decision"] = audit["trading_decision"]
            formal["admission"] = audit["admission_gate"]
            formal["news_evidence"] = [
                (row["source_id"], row["outcome"], row["reason"])
                for row in audit["evidence_state"]["acquisition_outcomes"] if row["capability"] == "get_news"
            ]
        print("session", observation["session_max"], "reviewed", reviewed, "prepared", observation["prepared"],
              "at_news", shortcut["before"], "model/data", (receipt["model_attempts"], receipt["data_attempts"]),
              "exit", code, "last_model", requests[-1], "rating", receipt["rating_status"],
              "stop", receipt.get("stop_reason"), "report", receipt["report_written"], flush=True)
        result = {"exit": code, "formal": formal, "sends": sends, "models": requests, "report": report}
        return result, observation

    ample, observed = measured(False)
    prepared = observed["prepared"]
    one_left = prepared + observed["shortcut"]["before"] + 1
    just_enough = prepared + observed["graph_attempts"]
    assert one_left < just_enough < observed["session_max"]
    for cap in (one_left, just_enough):
        ordinary, _ = measured(False, cap)
        with_fact, _ = measured(True, cap)
        assert with_fact == ordinary
        if cap == one_left:
            assert ordinary["exit"] == 1 and ordinary["formal"]["stop_reason"] == "call_limit_exceeded"
            assert ordinary["models"][-1] == ["Fundamentals Analyst", "tools"]
        else:
            assert ordinary["exit"] == ample["exit"] and ordinary["formal"]["report_written"]
            assert ordinary["models"] == ample["models"]


def test_windows_reviewed_news_render_keeps_formal_audit(windows_full_launcher):  # noqa: F811
    from tests.test_personal_deepseek_policy import NO_NEWS_REPORT

    launch, env, trace = windows_full_launcher
    env["FIXTURE_ANALYSIS_NEWS"] = "1"
    citation = "MAS-" + article()["body_sha256"]

    def prepare(project):
        write_review(project / "reports/personal", [article()])
        return ()

    def run(case):
        env["FIXTURE_NEWS_REPLY"] = case
        start = len(trace.read_bytes()) if trace.exists() else 0
        receipt, report, audit = launch(prepare=None if case == "baseline" else prepare,
                                        return_report=True, return_audit=True)
        events = trace.read_bytes()[start:].decode().splitlines()
        assert NO_NEWS_REPORT in report and "ANALYSIS_UNAVAILABLE: The News Analyst" not in report
        assert receipt["analysis_evidence"]["status"] == ("missing" if case == "baseline" else "ready")
        assert events.count("fixture-news:tools") == int(case != "baseline")
        assert (f"[{citation}]({URL})" in report) == (case != "baseline")
        assert "fixture-news:finalizer" not in events
        side = [event["observation"] for event in receipt["analyst_output_diagnostics"]["events"]
                if event["analyst"] == "news" and event["stage"] == "supplement"]
        assert side == ([] if case == "baseline" else ["reviewed_fact_rendered"])
        evidence = audit["evidence_state"]
        source_id = "source=sha256:" + sha256(b"analyst.news.submission").hexdigest()
        source = next(s for s in evidence["sources"] if s["source_id"] == source_id)
        assert source["required"] and source["status"] == "available"
        news = [row for row in evidence["acquisition_outcomes"] if row["capability"] in {"get_news", "sentiment_news"}]
        assert {row["capability"] for row in news} == {"get_news", "sentiment_news"}
        assert all(row["outcome"] == "unavailable" and not row.get("artifact_ref") for row in news)
        claims = [row for row in evidence["material_claims"] if row["analyst"] == "news"]
        assert not claims and citation not in json.dumps(evidence) and citation not in json.dumps(audit["trading_decision"])
        formal_inputs = {key: evidence[key] for key in (
            "instrument_identity", "artifact_manifest", "material_claims", "source_facts", "claim_validations", "sources",
        )}
        return (formal_inputs, sorted((row["source_id"], row["capability"], row["outcome"], row["reason"]) for row in news),
                audit["trading_decision"], audit["admission_gate"], receipt["verified_inputs"], receipt["decision_coverage"],
                receipt["source_evidence"]["news"], receipt["full_data_acceptance"], receipt["news_content_verified"],
                receipt["data_attempts"], receipt["model_attempts"])

    baseline = run("baseline")
    # Even an invalid or timing-out optional responder cannot cost a physical send.
    for case in ("invalid", "timeout"):
        assert run(case) == baseline
