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
    assert status["citation"] in prompt and SYNTHETIC_BODY not in prompt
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
    from tradingagents.agents.analysts.submission import (
        personal_full_prompt_scope,
        personal_news_context,
    )

    with personal_full_prompt_scope(True, reviewed_news=("600895.SS", SESSION, "fixture observation")):
        assert personal_news_context("600895.SS", SESSION) == "fixture observation"
        assert not personal_news_context("000001.SZ", SESSION)
        assert not personal_news_context("600895.SS", "2024-03-01")
        with personal_full_prompt_scope(False):
            assert not personal_news_context("600895.SS", SESSION)
        assert personal_news_context("600895.SS", SESSION) == "fixture observation"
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
            assert events.count("fixture-news:tools") == events.count("fixture-news:finalizer") == 1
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
