"""The synthetic role sees only the verified projection after the normal Full entry exits."""

import json
import time
from concurrent.futures import CancelledError
from contextvars import ContextVar
from dataclasses import replace
from types import SimpleNamespace

import pytest

from scripts import personal_media_analysis as analysis
from scripts.personal_analysis_news import EXPORTER_SHA256, READER_SHA256
from scripts.personal_evidence import digest
from scripts.personal_supplement import core_binding
from tests.test_personal_media_pair import CHECKED, RESPONSE, export  # noqa: F401
from tests.test_personal_preanalysis import SESSION, SYNTHETIC_BODY, TICKER, URL, article
from tests.test_personal_reviewed_report import CITATION, run_full
from tradingagents.dataflows.bank_identity_snapshot import json_bytes
from tradingagents.report_storage import ReportStore


def local_capture(root):
    """Keep the consumer regression runnable without the paired checkout."""
    raw = json_bytes({
        "contract": "personal-analysis-news-capture.v2", "reader_revision": READER_SHA256,
        "exporter_sha256": EXPORTER_SHA256, "reader_response_sha256": digest(RESPONSE),
        "ticker": TICKER, "session": SESSION, "articles": [article()],
    })
    target = root / ".myagentsearch/captures" / (digest(raw) + ".json")
    target.parent.mkdir(parents=True)
    target.write_bytes(raw)
    return digest(raw)


def freeze(tmp_path, monkeypatch, capsys, producer, route="finalizer", cap=27):
    observed = {}
    original = ReportStore.read_bytes

    def record(store, path, **kwargs):
        raw = original(store, path, **kwargs)
        if str(path).startswith((".myagentsearch/", ".myagentsearch-reviews/")):
            observed[str(path)] = raw
        return raw

    def forbidden(_):
        pytest.fail("the default Full entry invoked the synthetic analyst")

    with monkeypatch.context() as patches:
        patches.setattr(ReportStore, "read_bytes", record)
        patches.setattr(analysis, "_synthetic_analyst", forbidden)
        formal = run_full(tmp_path, patches, capsys, producer, route, "both", cap)

    root = tmp_path / "reports/personal"
    [path] = root.glob("*/status.json")
    status = path.read_bytes()
    receipt = json.loads(status)
    report = path.parent / receipt["report_relative_path"]
    pin = receipt["analysis_evidence"]["packet_sha256"]
    run = analysis.FrozenFull(
        path.parent.name, SESSION, status, report.with_name("manifest.json").read_bytes(),
        report.read_bytes(), (path.parent / "report/decision-audit.json").read_bytes(),
        observed[f".myagentsearch-reviews/{TICKER}/{SESSION}/news.json"],
        observed[f".myagentsearch/captures/{pin}.json"],
    )
    return run, formal


def slot():
    return analysis.SyntheticBudget(time.monotonic() + 10, time.time() + 10)


def compare(run, budget=None):
    return analysis.analyze_synthetic(run, expected_sha256=run.fingerprint(), budget=budget)


def files(root):
    return {path: digest(path.read_bytes()) for path in root.rglob("*") if path.is_file()}


def test_paired_frozen_comparison(tmp_path, monkeypatch, capsys, export):  # noqa: F811
    with monkeypatch.context() as patches:
        baseline = run_full(tmp_path / "control", patches, capsys, export, "direct", "missing", 26)
    run, formal = freeze(tmp_path / "candidate", monkeypatch, capsys, export, "direct", 26)
    assert formal == baseline and len(formal[0][1]) == 26
    prior = files(tmp_path)
    inherited = ContextVar("formal", default=None)
    token = inherited.set("formal-state")
    calls = []
    original = analysis._synthetic_analyst

    def respond(request):
        calls.append((request, inherited.get()))
        return original(request)

    monkeypatch.setattr(analysis, "_synthetic_analyst", respond)
    try:
        assert compare(run)["status"] == "disabled" and not calls
        budget = slot()
        result = compare(run, budget)
        assert compare(run, budget)["status"] == "budget_exhausted"
    finally:
        inherited.reset(token)

    [(raw, state)] = calls
    assert state is None
    assert not any(marker in raw.decode() for marker in (
        SYNTHETIC_BODY, URL, "Hold", "fixture-", "tools", "material_claims", "synthetic-example",
    ))
    request = json.loads(raw)
    assert request["event"] == {
        "kind": "limit_up_touch", "publisher": "stockstar", "event_minute": "09:31", "citation": CITATION,
    }
    assert request["market"]["tradeability"] == "tradeable"
    assert result["status"] == "compared" and result["attempts"] == 1 and not result["external_requests"]
    assert result["comparison"] == {
        "request_sha256": digest(raw), "media_ref": CITATION, "relation": "compatible",
        "market_ref": json.loads(run.audit)["evidence_state"]["market_snapshot"]["snapshot_id"],
        "question": "minute",
    }
    assert all(result["media"][k] == v for k, v in CHECKED.items())
    assert result["media"]["reviewed_at"] == "2024-02-29T10:01:00+08:00"
    assert result["media"]["review_sha256"] == digest(run.review)
    assert result["core"]["report_sha256"] == digest(run.report)
    assert result["core"]["audit_sha256"] == json.loads(run.audit)["audit_sha256"]
    assert "相容" in result["note"] and "不能据此确认触板" in result["note"]
    assert files(tmp_path) == prior


def invalid_decision_bindings(receipt, audit):
    if receipt["outcome"] != "trading_decision":
        return
    terminal = audit["terminal"]
    gate = audit["decision_gate"]
    other = "degraded" if gate["readiness"] == "decision_ready" else "decision_ready"
    yield receipt, dict(audit, terminal=dict(terminal, trading_decision_id="decision:" + "0" * 64))
    yield receipt, {k: v for k, v in audit.items() if k != "decision_gate"}
    for value in (
        None, [], dict(gate, permitted=False), dict(gate, permitted=1),
        dict(gate, readiness=other), dict(gate, readiness="insufficient"),
        dict(gate, diagnostic_codes=["deterministic_gate_rejected"]),
        dict(gate, diagnostic_codes=None), dict(gate, diagnostics=["blocked"]),
        *({k: v for k, v in gate.items() if k != field} for field in gate),
    ):
        yield receipt, dict(audit, decision_gate=value)


def assert_terminal_binding(run, wrong_rating):
    receipt = json.loads(run.status)
    audit = json.loads(run.audit)
    terminal = audit["terminal"]
    coverage = receipt["decision_coverage"]
    source = coverage["source_availability"]
    altered = dict(coverage, source_availability=dict(source, covered_count=float(source["covered_count"])))
    assert coverage == altered
    bogus = dict(coverage, validated_facts={"covered_count": True, "total_count": 1, "ratio": 1.0})
    mistyped = replace(run, status=json_bytes(dict(receipt, usage_final=1)))
    stale = replace(run, audit=json_bytes(dict(audit, decision_gate={})))
    for finite in (False, True):
        core = core_binding(run, receipt, finite_json_only=finite)
        assert core["report_sha256"] == digest(run.report)
        with pytest.raises(ValueError, match="^unsealed_core$"):
            core_binding(mistyped, receipt, finite_json_only=finite)
        with pytest.raises(ValueError, match="^export_binding$"):
            core_binding(stale, receipt, finite_json_only=finite)
        for edit in ({"rating_status": wrong_rating}, {"decision_coverage": altered}, {"decision_coverage": {}}):
            changed = {**receipt, **edit}
            invalid = replace(run, status=json_bytes(changed))
            with pytest.raises(ValueError, match="^terminal_binding$"):
                core_binding(invalid, changed, finite_json_only=finite)
            assert compare(invalid, slot()) == {
                "contract": analysis.CONTRACT, "attempts": 0, "external_requests": 0, "status": "invalid_core",
            }
        for fields, body in (
            ({k: v for k, v in receipt.items() if k != "outcome"}, {"run": audit["run"]}),
            (receipt, dict(audit, schema_version="3.0")),
            (receipt, dict(audit, schema_version="3.1")),
            (receipt, dict(audit, terminal=dict(terminal, contract_version="0.9"))),
            (receipt, dict(audit, terminal=dict(terminal, lifecycle_status="failed"))),
            (receipt, dict(audit, trading_decision=None, analysis_outcome_contract=None)),
            (dict(receipt, decision_coverage=bogus), dict(audit, terminal=dict(terminal, coverage=bogus))),
            *invalid_decision_bindings(receipt, audit),
        ):
            body.pop("audit_sha256", None)
            checksum = digest(json_bytes(body))
            manifest = json.loads(run.manifest)
            export_id = manifest.pop("export_id")
            manifest.pop("content_id")
            manifest["audit_sha256"] = checksum
            invalid = replace(
                run, status=json_bytes(fields), audit=json_bytes(dict(body, audit_sha256=checksum)),
                manifest=json_bytes(dict(manifest, export_id=export_id, content_id=digest(json_bytes(manifest)))),
            )
            with pytest.raises(ValueError, match="^terminal_binding$"):
                core_binding(invalid, fields, finite_json_only=finite)


def test_selection_and_review_fail_closed(tmp_path, monkeypatch, capsys):
    run, formal = freeze(tmp_path, monkeypatch, capsys, local_capture)
    assert formal[0][0] == 0 and len(formal[0][1]) == 27
    assert_terminal_binding(run, "no_rating")
    prior = files(tmp_path)
    budget = slot()
    pin = run.fingerprint()
    review, receipt = json.loads(run.review), json.loads(run.status)
    later = replace(run, review=json_bytes(dict(review, reviewed_at="2024-02-29T10:02:00+08:00")))
    assert analysis.analyze_synthetic(later, expected_sha256=pin, budget=budget)["status"] == "invalid_selection"
    for changed in (
        replace(run, run_id="0"*32), replace(run, session="2024-02-28"),
        replace(run, status=json_bytes(dict(receipt, ticker="600919.SS"))),
        replace(run, status=json_bytes(dict(receipt, usage_final=False))),
        replace(run, report=run.report + b"!"), replace(run, manifest=b"{}"), replace(run, audit=b"{}"),
    ):
        assert compare(changed, budget)["status"] == "invalid_core"
    for edit in (
        {"ticker": "600919.SH"}, {"session": "2024-02-28"},
        {"reviewed_at": "2024-02-29T15:00:01+08:00"},
        {"reviewed_at": "2024-02-29T09:59:00+08:00"},
        {"reviewed_at": "2024-02-29T10:01:00+07:60"},
        {"checked": dict(CHECKED, publisher="other")},
        {"checked": dict(CHECKED, acquired_at="2024-02-29T09:59:00+08:00")},
        {"checked": dict(CHECKED, reader_response_sha256="0"*64)},
    ):
        changed = replace(run, review=json_bytes({**review, **edit}))
        assert compare(changed, budget)["status"] == "invalid_media"
    assert compare(replace(run, capture=run.capture + b"!"), budget)["status"] == "invalid_media"
    assert compare(run, budget)["status"] == "compared"
    assert files(tmp_path) == prior


def test_isolated_failures_preserve_no_rating(tmp_path, monkeypatch, capsys):
    run, formal = freeze(tmp_path, monkeypatch, capsys, local_capture, "news_constraint", 60)
    assert formal[0][0] == 3 and json.loads(run.audit)["trading_decision"] is None
    assert_terminal_binding(run, "validated_decision")
    prior = files(tmp_path)
    original = analysis._synthetic_analyst
    calls = []
    budget = slot()
    budget.cancelled.set()
    assert compare(run, budget)["status"] == "cancelled"
    for expired in (replace(slot(), deadline=0), replace(slot(), wall_deadline=0), replace(slot(), deadline=float("nan"))):
        assert compare(run, expired)["status"] == "timeout"

    def respond(request, changes):
        calls.append(request)
        return json_bytes({**json.loads(original(request)), **changes})

    for edit in (
        {"media_ref": "MAS-" + "0"*64}, {"market_ref": "wrong"},
        {"request_sha256": "0"*64}, {"question": "notice"}, {"relation": "conflict"},
        {"rating": "Buy"}, {"material_claims": []}, {"evidence_notes": []}, {"tool_calls": []},
    ):
        monkeypatch.setattr(analysis, "_synthetic_analyst", lambda req, change=edit: respond(req, change))
        budget = slot()
        count = len(calls)
        failure = compare(run, budget)
        assert failure["status"] == "invalid_response" and failure["attempts"] == 1
        assert "note" not in failure and compare(run, budget)["status"] == "budget_exhausted"
        assert len(calls) == count + 1
    monkeypatch.setattr(analysis, "_synthetic_analyst", lambda req: respond(req, {"question": "close"}))
    result = compare(run, slot())
    assert "收盘时" in result["note"] and "rating" not in result

    def duplicate(request):
        # Last-wins decoding would yield an otherwise valid answer.
        return b'{"relation":"conflict",' + original(request)[1:]

    monkeypatch.setattr(analysis, "_synthetic_analyst", duplicate)
    assert compare(run, slot())["status"] == "invalid_response"
    for bad in (b"!"*1025, b"not JSON"):
        monkeypatch.setattr(analysis, "_synthetic_analyst", lambda _, raw=bad: raw)
        assert compare(run, slot())["status"] == "invalid_response"

    def fail(_):
        raise RuntimeError("sensitive error")

    monkeypatch.setattr(analysis, "_synthetic_analyst", fail)
    failure = compare(run, slot())
    assert failure["status"] == "analyst_failed" and "sensitive" not in str(failure)

    def interrupt(_):
        raise CancelledError

    monkeypatch.setattr(analysis, "_synthetic_analyst", interrupt)
    with pytest.raises(CancelledError):
        compare(run, slot())

    budget = slot()

    def cancel(request):
        budget.cancelled.set()
        return original(request)

    monkeypatch.setattr(analysis, "_synthetic_analyst", cancel)
    assert compare(run, budget)["status"] == "cancelled"
    now = time.time()
    clock = SimpleNamespace(monotonic=time.monotonic, time=lambda: now)
    monkeypatch.setattr(analysis, "time", clock)

    def late(request):
        nonlocal now
        now += 20
        return original(request)

    monkeypatch.setattr(analysis, "_synthetic_analyst", late)
    assert compare(run, slot())["status"] == "timeout"
    assert files(tmp_path) == prior


@pytest.mark.parametrize(("state", "status", "relation"), [
    ("tradeable", "traded", "compatible"), ("suspended", "suspended", "conflict"),
    ("unknown", None, "uncertain"),
])
def test_analyst_session_reasoning(state, status, relation):
    # Model boundary only. Do not invent a rated suspended Full run.
    request = json_bytes({
        "event": {"kind": "limit_up_touch", "citation": CITATION},
        "market": {"tradeability": state, "snapshot_id": "sample"},
    })
    answer = analysis._synthetic_analyst(request)
    market = SimpleNamespace(snapshot_id="sample", current_status_provenance=(
        SimpleNamespace(status=status) if status else None
    ))
    checked = analysis._validated(answer, request, {"citation": CITATION}, market)
    assert checked["relation"] == relation


@pytest.mark.parametrize(("minute", "accepted"), [
    ("09:29", False), ("09:30", True), ("11:30", True), ("12:00", False),
    ("13:00", True), ("15:00", True), ("15:01", False),
])
def test_pilot_window(minute, accepted):
    assert analysis._in_pilot_window(minute) is accepted


@pytest.mark.parametrize(("observed", "retrieved", "created"), [
    (None, "untrusted", "2024-02-29T16:00:00+08:00"),
    (None, "2024-02-29T14:59:59+08:00", "2024-02-29T16:00:00+08:00"),
    ("2024-02-29T15:45:00+08:00", "2024-02-29T15:30:00+08:00", "2024-02-29T16:00:00+08:00"),
    ("2024-02-29T15:30:00+08:00", "2024-02-29T16:00:00+08:00", "2024-02-29T15:45:00+08:00"),
    ("2024-02-29T15:30:00+08:00", "9999-01-01T00:00:00Z", "9999-01-01T00:00:01Z"),
])
def test_reject_market_clock(observed, retrieved, created):
    market = SimpleNamespace(
        retrieved_at=retrieved, effective_trading_date=SESSION,
        current_status_provenance=SimpleNamespace(observed_at=observed) if observed else None,
    )
    with pytest.raises(ValueError):
        analysis._check_market_time(market, created)
