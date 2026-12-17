"""Synthetic 600919 issuer notices through MyAgentSearch and the Windows Personal Full entry."""
import json
from hashlib import sha256

from tests.test_announcement_pair import catalog_row, full_args, offline_exporter
from tests.test_personal_preanalysis import article, comparable_report, write_review
from tests.test_personal_supplement_cli import windows_full_launcher  # noqa: F401

TICKER = "600919.SH"
SESSION = "2024-02-29"
PRODUCER = "2f92a4246a4ac44cc09602765650bada41989996"
# Independent protocol vectors for this ticker and these invented document identities.
IDS = {
    "bank-notice": "3927d76245751f0de905b70bc9d0b0f99e80404de3066e316d2e38324010481a",
    "bank-copy": "0748478204bc1b4f54dd355e20878187ba2b362e30d47bcf0a263267770619a7",
    "swap": "418b19b895fd709ef99da13f3884f8cc8fe686bab641967e23149b6cc75b600b",
    "late": "ec5c717d0d8e66d374d4d6b035357b87ad9027b00a5862ca7f6895d42775c3aa",
    "publisher": "2b61eb89be0520d1fd22cc6ed28d81066e4b33b63b25272d598def0b3ba5af57",
    "other-version": "a2ddb7b27d2bfd6040af60e6b8de34973ee152ebf9f52927306c9b0f99540a4e",
}
BODY = "证券代码：600919。合成公告。2023年年度股东大会会议日期：2024-03-12。"


def notice_row(name):
    return {**catalog_row(name), "ticker": TICKER, "publisher": "sse" if name == "bank-copy" else "issuer:600919.SH"}


def reviewed(name):
    # Independently supplied original and receipt; the catalog never supplies body or acquisition time.
    return {
        "kind": "announcement", "ticker": TICKER, "publisher": "sse" if name == "bank-copy" else "issuer:600919.SH",
        "document_id": name, "version": "rev1", "url": f"https://www.sse.com.cn/disclosure/notice/{name}.pdf",
        "published_at": "2024-02-28T09:00:00+08:00", "available_at": "2024-02-28T09:18:00+08:00",
        "retrieved_at": "2024-02-28T09:21:00+08:00", "body": BODY, "body_sha256": sha256(BODY.encode()).hexdigest(),
        "comparison": {"event": "agm-2023", "metric": "meeting_date", "value": "2024-03-12"},
    }


def observe_bank_statements(patches, trace):
    """Inspect the actual tool renderer. Do not provide or modify its result."""
    from tradingagents.dataflows import current_tushare_statements

    render = current_tushare_statements._render

    def observed(symbol, request, selected, result, rejected):
        text = render(symbol, request, selected, result, rejected)
        types = {row.period_identity.company_type.value for row in selected}
        labels = text.splitlines()
        if (symbol == "600919.SS" and types == {"bank"} and "# company_types=bank" in labels
                and any(line.startswith("# bank_unavailable_metrics=net_interest_margin,") for line in labels)):
            with trace.open("a", encoding="utf8") as out:
                print(f"fixture-bank:{request.tool_name}/{request.frequency.value}", file=out)
        return text

    patches.setattr(current_tushare_statements, "_render", observed)


def test_bank_announcement_pair(windows_full_launcher):  # noqa: F811
    export = offline_exporter(PRODUCER)
    launch, env, trace = windows_full_launcher
    env["FIXTURE_ANALYSIS_NEWS"] = "1"
    control = None

    def run(case, rows=(), originals=None):
        nonlocal control
        def prepare(project):
            nonlocal folder
            folder = project / "reports/personal"
            # Same valid 600895 media case in every run; 600919 must not select it.
            write_review(folder, [article()])
            if case == "baseline":
                return ()
            outcome = "timeout" if case == "timeout" else "ok"
            ticket, result, _ = export(project, list(rows), ticker=TICKER, outcome=outcome, expected=outcome)
            assert result["ticker"] == TICKER and result["session"] == SESSION
            assert result["external_requests"] == 0 and result["mode"] == "offline_fixture"
            return full_args(project, ticket, originals or {}, ticker=TICKER)

        folder = None
        start = trace.stat().st_size if trace.exists() else 0
        receipt, report, audit = launch(
            *(("-SupplementEvidence",) if case != "baseline" else ()),
            ticker=TICKER, prepare=prepare, return_report=True, return_audit=True,
        )
        observed = trace.read_bytes()[start:].decode().splitlines()
        bank_tools = {e for e in observed if e.startswith("fixture-bank:")}
        assert bank_tools == {f"fixture-bank:{name}/{frequency}"
                              for name in ("get_balance_sheet", "get_income_statement", "get_cashflow")
                              for frequency in ("annual", "quarterly")}
        events = [e for e in observed if not e.startswith("fixture-bank:")]
        assert receipt["ticker"] == "600919.SS" and receipt["exchange_session"] == SESSION
        assert receipt["analysis_evidence"] == {"status": "not_applicable"}
        assert all(not event.startswith("fixture-news:") for event in events)
        assert receipt["model_attempts"] == events.count("model")
        assert receipt["admitted_attempts"] == len(events) == receipt["data_attempts"] + receipt["model_attempts"]
        assert BODY not in report and "disclosure/notice/bank-" not in report and "MAS-" not in report
        assert "disclosure/notice/bank-" not in json.dumps(audit, ensure_ascii=False)
        formal = {key: receipt[key] for key in (
            "status", "outcome", "rating_status", "decision_coverage", "full_data_acceptance", "verified_inputs",
            "news_content_verified", "source_evidence", "admitted_attempts", "model_attempts", "data_attempts",
        )}
        result = (formal, audit["trading_decision"], audit["admission_gate"], events, comparable_report(report))
        if case == "baseline":
            assert "supplement_evidence" not in receipt
            control = result
            return
        assert result == control
        run_dir = folder / receipt["run_id"]
        pointer = receipt["supplement_evidence"]
        raw = (run_dir / pointer["path"]).read_bytes()
        assert sha256(raw).hexdigest() == pointer["sha256"]
        doc = json.loads(raw)
        assert doc["core"]["report_sha256"] == sha256((run_dir / receipt["report_relative_path"]).read_bytes()).hexdigest()
        assert doc["ticker"] == TICKER and doc["session"] == SESSION and doc["external_requests"] == 0
        assert doc["producer_status"] == ("timeout" if case == "timeout" else "ok")
        return doc, (run_dir / pointer["text_path"]).read_text(encoding="utf8")

    run("baseline")
    row = notice_row("bank-notice")
    mirror = notice_row("bank-copy")
    records = {IDS[n]: reviewed(n) for n in ("bank-notice", "bank-copy")}
    good, display = run("available", [row, row, mirror, catalog_row("foreign"), {
        **notice_row("future"), "published_at": "2024-02-29T15:00:01+08:00",
    }], records)
    assert good["status"] == "verified" and good["candidate_count"] == 2 and len(good["documents"]) == 1
    doc, = good["documents"]
    copy, = doc["related_captures"]
    assert good["comparisons"] == [] and good["rejected"] == []
    assert {item["candidate_id"] for item in (doc, copy)} == set(records)
    for item in (doc, copy):
        original = records[item["candidate_id"]]
        for field in ("ticker", "publisher", "document_id", "version", "url", "published_at", "available_at",
                      "retrieved_at", "body_sha256", "comparison"):
            assert item[field] == original[field]
    assert "候选数  2" in display and "已核验原文组数  1" in display
    assert "版本  rev1" in display and "取得  2024-02-28T09:21:00+08:00" in display

    empty, _ = run("empty")
    assert empty["status"] == "no_data" and empty["candidate_count"] == 0 and not empty["documents"]
    unreviewed, _ = run("candidate_only", [row])
    assert unreviewed["candidate_count"] == 1 and unreviewed["status"] == "no_data"
    assert unreviewed["rejected"] == [{"candidate": IDS["bank-notice"], "reason": "reviewed_original_missing"}]
    edits = {
        "swap": {"ticker": "600895.SH"},
        "late": {"available_at": "2024-02-29T15:00:01+08:00", "retrieved_at": "2024-02-29T15:00:02+08:00"},
        "publisher": {"publisher": "issuer:600895.SH"},
        "other-version": {"version": "rev2"},
    }
    bad, _ = run("rejected", [notice_row(n) for n in edits], {IDS[n]: {**reviewed(n), **v} for n, v in edits.items()})
    assert bad["status"] == "no_data" and not bad["documents"]
    assert {r["candidate"]: r["reason"] for r in bad["rejected"]} == {
        IDS["swap"]: "security", IDS["late"]: "outside_window", IDS["publisher"]: "source",
        IDS["other-version"]: "candidate_original_mismatch",
    }
    failed, _ = run("timeout")
    assert failed["status"] == "timeout" and failed["candidate_count"] == 0 and not failed["documents"]
