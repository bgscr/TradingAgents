"""Post-publication, bounded evidence discovery for Personal Full (RFC 16)."""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import personal_announcement_attempt as announcement
from scripts.personal_bootstrap import write_local
from scripts.personal_evidence import (
    MAX_CANDIDATES,
    REVISION,
    TOKEN,
    InvalidEvidence,
    digest,
    summarize,
    symbol,
    verify,
    window,
)
from scripts.personal_full import local_path
from tradingagents.dataflows.bank_identity_snapshot import decode_json
from tradingagents.report_storage import ReportStore

RELATIVE = "appendices/supplement-evidence-v1"
MAX_PACKET_BYTES = 256 * 1024
SUPPLEMENT_SECONDS = 4
RESERVE_SECONDS = 1


def _no_deadline():
    """Standalone replay and protocol checks have no Full session clock."""


def _read(store, path, maximum, check_time):
    check_time()
    raw = store.read_bytes(path, maximum=maximum)
    check_time()
    return raw


@dataclass(frozen=True)
class DiscoveryRequest:
    run_id: str
    ticker: str
    session: str
    start: str
    cutoff: str
    check_time: Callable[[], None] = field(default=_no_deadline, repr=False, compare=False)
    recovering: bool = False

    def read(self, store, path, *, maximum):
        return _read(store, path, maximum, self.check_time)


def candidate_ids(value):
    if not (
        type(value) is list
        and len(value) <= MAX_CANDIDATES
        and all(type(i) is str and TOKEN.fullmatch(i) for i in value)
        and len(set(value)) == len(value)
    ):
        raise ValueError("candidate_set")
    return value


def discover(request, root):
    """Read-only file boundary for a separately supplied, pinned candidate producer."""
    path = f".myagentsearch/{request.ticker}/{request.session}/candidates.json"
    with ReportStore(root) as store:
        raw = request.read(store, path, maximum=8192)
    if raw is None:
        raise FileNotFoundError
    feed = decode_json(raw)
    if not (
        type(feed) is dict
        and set(feed)
        == {"contract", "revision", "ticker", "session", "start", "cutoff", "candidates"}
        and feed["contract"] == "myagentsearch-candidates.v1"
        and feed["revision"] == REVISION
        and symbol(feed["ticker"]) == request.ticker
        and feed["session"] == request.session
        and (feed["start"], feed["cutoff"]) == (request.start, request.cutoff)
    ):
        raise ValueError("candidate_binding")
    return candidate_ids(feed["candidates"]), digest(raw)


def _valid_measure(measure):
    if type(measure) is not dict or set(measure) != {"covered_count", "total_count", "ratio"}:
        return False
    covered, total, ratio = measure["covered_count"], measure["total_count"], measure["ratio"]
    return (
        type(covered) is int and type(total) is int and 0 <= covered <= total
        and type(ratio) is float and 0.0 <= ratio <= 1.0
        and abs(ratio - (covered / total if total else 0.0)) <= 1e-12
    )


def _terminal_matches(audit, receipt, encode):
    # Archival replay must stay independent of the graph and its model dependencies.
    terminal = audit.get("terminal")
    if not (
        audit.get("schema_version") == "4.0" and type(terminal) is dict
        and terminal.get("contract_version") == "1.0"
        and terminal.get("lifecycle_status") == receipt["status"]
        and terminal.get("active_phase", False) is None
        and terminal.get("operational_error_category", False) is None
        and terminal.get("terminal_outcome_kind") == receipt.get("outcome")
        and type(terminal.get("output_sha256")) is str
        and re.fullmatch("[0-9a-f]{64}", terminal["output_sha256"])
    ):
        return False
    coverage = terminal.get("coverage")
    if not (
        type(coverage) is dict
        and set(coverage) == {"source_availability", "validated_facts", "decision_assertions"}
        and all(_valid_measure(m) for m in coverage.values())
        and encode(coverage) == encode(receipt.get("decision_coverage"))
    ):
        return False
    decision = audit.get("trading_decision", False)
    analysis = audit.get("analysis_outcome_contract", False)
    integrity = terminal.get("evidence_integrity_status")
    if receipt.get("outcome") == "trading_decision":
        gate = audit.get("decision_gate")
        return (
            receipt.get("rating_status") == "validated_decision"
            and type(decision) is dict and analysis is None
            and decision.get("rating") in ("Buy", "Overweight", "Hold", "Underweight", "Sell")
            and type(decision.get("decision_id")) is str and bool(decision["decision_id"])
            and terminal.get("trading_decision_id") == decision["decision_id"]
            and terminal.get("analysis_outcome_sha256", False) is None
            and integrity == decision.get("integrity_status") in ("decision_ready", "degraded")
            and type(gate) is dict
            and set(gate) == {"permitted", "readiness", "diagnostic_codes"}
            and gate["permitted"] is True
            and gate["readiness"] == integrity
            and gate["diagnostic_codes"] == []
            and coverage["decision_assertions"]["ratio"] == 1.0
        )
    return (
        receipt.get("outcome") == "analysis_outcome" and receipt.get("rating_status") == "no_rating"
        and decision is None and type(analysis) is dict
        and terminal.get("trading_decision_id", False) is None
        and type(terminal.get("analysis_outcome_sha256")) is str
        and re.fullmatch("[0-9a-f]{64}", terminal["analysis_outcome_sha256"]) is not None
        and integrity == analysis.get("readiness") in ("insufficient", "conflicted")
        and terminal["output_sha256"] == digest(encode(analysis))
        and coverage["decision_assertions"]["covered_count"] == 0
    )


def core_binding(store, receipt, *, finite_json_only=False, check_time=_no_deadline):
    if finite_json_only:
        from tradingagents.dataflows.bank_identity_snapshot import (
            json_bytes as canonical_json_bytes,
        )
    else:
        from tradingagents.terminal_contract import canonical_json_bytes

    if not (
        receipt["run_id"] == store.root.name
        and receipt["status"] == "completed"
        and receipt["report_written"] is True
        and receipt["usage_final"] is True
        and (sealed := decode_json(_read(store, "status.json", 256 * 1024, check_time))) == receipt
        and canonical_json_bytes(sealed) == canonical_json_bytes(receipt)
    ):
        raise ValueError("unsealed_core")
    report = receipt["report_relative_path"]
    match = re.fullmatch(r"(report/report_exports/([0-9a-f]{32})/)complete_report\.md", report)
    if not match:
        raise ValueError("export_path")
    manifest = decode_json(_read(store, match[1] + "manifest.json", 128 * 1024, check_time))
    audit = decode_json(_read(store, "report/decision-audit.json", 8 * 1024 * 1024, check_time))
    checksum = digest(_read(store, report, 4 * 1024 * 1024, check_time))
    content_id, export_id = manifest.pop("content_id"), manifest.pop("export_id")
    audit_hash = audit.pop("audit_sha256")
    if not (
        manifest["contract_version"] == "report-export-v2"
        and export_id == match[2]
        and digest(canonical_json_bytes(manifest)) == content_id
        and digest(canonical_json_bytes(audit)) == audit_hash == manifest["audit_sha256"]
        and audit["run"]["run_id"] == manifest["run_id"]
        and audit["run"]["ticker"] == receipt["ticker"]
        and audit["run"]["trade_date"] == receipt["exchange_session"]
        and checksum == manifest["files"]["complete_report.md"]
    ):
        raise ValueError("export_binding")
    if not _terminal_matches(audit, receipt, canonical_json_bytes):
        raise ValueError("terminal_binding")
    return {
        "personal_run_id": store.root.name,
        "run_id": manifest["run_id"],
        "export_id": export_id,
        "content_id": content_id,
        "audit_sha256": audit_hash,
        "report_sha256": checksum,
    }


def pinned_packet(root, directory, checksum, *, check_time=_no_deadline):
    if not re.fullmatch("[0-9a-f]{64}", checksum):
        raise ValueError("packet_digest")
    # Open an existing fixed child of the current personal report root. No path from the packet.
    check_time()
    with ReportStore(root) as store:
        raw = _read(store, f"{directory}/{checksum}.json", MAX_PACKET_BYTES, check_time)
    if raw is None or digest(raw) != checksum:
        raise ValueError("packet_digest")
    return decode_json(raw)


def reviewed_packet(root, checksum, request):
    packet = pinned_packet(root, ".supplement-replay", checksum, check_time=request.check_time)
    if not (
        type(packet) is dict
        and set(packet) == {"contract", "revision", "ticker", "session", "candidates", "originals"}
        and packet["contract"] == "myagentsearch-replay.v1"
        and packet["revision"] == REVISION
        and symbol(packet["ticker"]) == request.ticker
        and packet["session"] == request.session
    ):
        raise ValueError("packet_binding")
    ids, originals = candidate_ids(packet["candidates"]), packet["originals"]
    if type(originals) is not dict or not set(originals) <= set(ids):
        raise ValueError("candidate_set")
    return ids, originals


def reviewed_originals(root, checksum, request, attempt, selected):
    if not checksum:
        return {}
    packet = pinned_packet(root, ".supplement-originals", checksum, check_time=request.check_time)
    fields = {"contract", "ticker", "session", "originals"}
    contract = "personal-reviewed-originals.v1"
    if attempt is not None:
        fields.add("attempt")
        contract = "personal-reviewed-originals.v2"
    if not (
        type(packet) is dict
        and set(packet) == fields
        and packet["contract"] == contract
        and packet.get("attempt") == attempt
        and symbol(packet["ticker"]) == request.ticker
        and packet["session"] == request.session
        and type(packet["originals"]) is dict
        and len(packet["originals"]) <= MAX_CANDIDATES
        and (attempt is None or set(packet["originals"]).issubset(selected))
    ):
        raise ValueError("original_binding")
    return packet["originals"]


def collect(root, request, replay_sha256, originals_sha256, *, ticket=None):
    details = {}
    catalog_times = {}
    attempt = None
    if replay_sha256:
        ids, originals = reviewed_packet(root, replay_sha256, request)
        discovery_sha256 = replay_sha256
    else:
        if ticket is None:
            ids, discovery_sha256 = discover(request, root)
        else:
            result, catalog_times, response_sha256 = announcement.read_attempt(
                root, request, ticket
            )
            attempt = result["attempt"]
            ids, discovery_sha256 = result["candidates"], ticket.split(".")[1]
            details = {
                "attempt": attempt,
                "discovery_sha256": discovery_sha256,
                "source_sha256": result["source_sha256"],
                "producer_mode": result["mode"],
                "producer_status": result["status"],
                "candidate_count": len(ids),
                "locators_sha256": result["locators_sha256"],
                "source_response_sha256": response_sha256,
            }
            if result["status"] != "ok":
                return {**details, "status": result["status"]}
        request.check_time()
        originals = reviewed_originals(root, originals_sha256, request, attempt, ids)
    records, rejected = [], []
    bounds = window(request.session)
    for identifier in ids:
        request.check_time()
        try:
            if attempt and identifier not in originals:
                raise InvalidEvidence("reviewed_original_missing")
            original = originals.get(identifier)
            record = (
                announcement.verified_original(
                    identifier, original, request.ticker, bounds, catalog_times[identifier]
                )
                if attempt
                else verify(original, request.ticker, bounds)
            )
            records.append(record)
        except InvalidEvidence as exc:
            rejected.append({"candidate": identifier, "reason": str(exc)})
    return {
        **details,
        **summarize(records, rejected),
        "candidate_count": len(ids),
        "discovery_sha256": discovery_sha256,
    }


def plain_text(appendix, *, legacy_comparisons=False):
    lines = [
        "Personal Full 补充证据",
        "来源和时间取自单独审核的本地材料。本附录不参与评级。",
        f"状态  {appendix['status']}",
        f"证券  {appendix['ticker']}    会话  {appendix['session']}",
        f"核验方式  {appendix['mode']}",
        f"核心报告 SHA-256  {appendix['core']['report_sha256']}",
    ]
    if appendix["mode"] == "offline_announcement_attempt":
        lines.append("断网合成公告目录测试；本次未执行官方公告获取。")
        if appendix.get("producer_status") == "ok":
            lines.append(f"候选数  {appendix['candidate_count']}    已核验原文组数  {len(appendix['documents'])}")
    for doc in appendix["documents"]:
        lines.extend(
            [
                "",
                f"{doc['publisher']}  {doc['document_id']}  {doc['kind']}",
                doc["url"],
                f"发布  {doc['published_at']}    可得  {doc['available_at']}",
                f"正文 SHA-256  {doc['body_sha256']}",
                "原文摘录  " + doc["excerpt"],
                f"关联转载或版本数  {len(doc['related_captures'])}",
            ]
        )
        if appendix["mode"] == "offline_announcement_attempt":
            lines.append(f"版本  {doc['version']}    取得  {doc['retrieved_at']}")
    for pair in appendix["comparisons"]:
        lines.extend(["", f"{pair['status']}  {pair['event']}  {pair['metric']}"])
        if legacy_comparisons:
            lines.extend(f"{s['value']}  {s['url']}" for s in pair["sources"])
            continue
        lines.append("来源独立性  " + ("独立" if pair["independent"] else "非独立"))
        lines.extend(
            f"{s['value']}  {s['url']}  正文 SHA-256  {s['body_sha256']}" for s in pair["sources"]
        )
    for rejection in appendix["rejected"]:
        lines.append(f"排除  {rejection['candidate']}  {rejection['reason']}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _pointer(appendix, raw):
    return {
        "status": appendix["status"],
        "path": f"{RELATIVE}/evidence.json",
        "text_path": f"{RELATIVE}/appendix.txt",
        "sha256": digest(raw),
    }


def publish(folder, receipt, appendix, check_time, *, prior=None):
    from tradingagents.terminal_contract import canonical_json_bytes

    rendered = plain_text(appendix)
    if prior is not None and appendix["comparisons"]:
        # Reproduce old bytes for verification only, including interrupted receipt updates.
        legacy = plain_text(appendix, legacy_comparisons=True)
        if prior.get("files") == {"appendix.txt": digest(legacy)}:
            rendered = legacy
    raw = canonical_json_bytes({**appendix, "files": {"appendix.txt": digest(rendered)}})
    expected = {"evidence.json": raw, "appendix.txt": rendered}
    pointer = _pointer(appendix, raw)
    if "supplement_evidence" in receipt and receipt["supplement_evidence"] != pointer:
        raise ValueError("conflicting_appendix")
    check_time()
    with ReportStore(folder) as owner:
        exists = owner.inspect(RELATIVE) is not None
        check_time()
        owner.directory("appendices")
    if not exists and prior is None:
        # The published pilot uses a same-volume directory rename under the run's single writer.
        # Windows requires our deny-write directory handles to close before this operation.
        with TemporaryDirectory(dir=local_path(folder / "appendices")) as work:
            stage = Path(work) / "ready"
            with ReportStore(stage) as staged:
                for name, data in expected.items():
                    check_time()
                    staged.write_bytes(name, data)
                check_time()
            destination = local_path(folder / RELATIVE)
            check_time()
            stage.rename(destination)
    check_time()
    with ReportStore(folder) as owner:
        for name, data in expected.items():
            if _read(owner, f"{RELATIVE}/{name}", MAX_PACKET_BYTES, check_time) != data:
                raise ValueError("conflicting_appendix")
    if "supplement_evidence" not in receipt:
        updated = canonical_json_bytes({**receipt, "supplement_evidence": pointer})
        check_time()
        write_local(folder / "status.json", updated)
    return pointer


def _previous_appendix(store, receipt, ticket, check_time):
    # A rename can succeed before the status update. Never acquire a new
    # ticket for an existing appendix, even if the receipt wasn't updated.
    check_time()
    if store.inspect(RELATIVE) is None:
        if "supplement_evidence" in receipt:
            raise ValueError("missing_appendix")
        return None
    raw = _read(store, f"{RELATIVE}/evidence.json", MAX_PACKET_BYTES, check_time)
    prior = decode_json(raw)
    if "supplement_evidence" in receipt and receipt["supplement_evidence"] != _pointer(prior, raw):
        raise ValueError("conflicting_appendix")
    if ticket and ticket.split(".") != [
        prior.get("selected_attempt"), prior.get("selected_result_sha256")
    ]:
        raise ValueError("conflicting_appendix")
    return prior


def attach(
    root,
    receipt,
    replay_sha256,
    *,
    originals_sha256=None,
    ticket=None,
    maximum,
    deadline,
    wall_deadline,
):
    """Single writer, after the original terminal receipt is durable and credentials scope closed."""
    limit = min(deadline - RESERVE_SECONDS, time.monotonic() + SUPPLEMENT_SECONDS)
    wall_limit = min(wall_deadline - RESERVE_SECONDS, time.time() + SUPPLEMENT_SECONDS)

    def check_time():
        if time.monotonic() >= limit or time.time() >= wall_limit:
            raise TimeoutError

    def discovery_time():
        # Leave one second inside the supplement allocation to publish a timed-out discovery.
        if (
            time.monotonic() >= limit - RESERVE_SECONDS
            or time.time() >= wall_limit - RESERVE_SECONDS
        ):
            raise TimeoutError

    try:
        if not re.fullmatch("[0-9a-f]{32}", receipt["run_id"]):
            raise ValueError("run_id")
        check_time()
        folder = root / receipt["run_id"]
        with ReportStore(folder) as store:
            core = core_binding(store, receipt, check_time=check_time)
            prior = _previous_appendix(store, receipt, ticket, check_time)
            check_time()
        session = receipt["exchange_session"]
        start, close = window(session)
        request = DiscoveryRequest(
            folder.name, symbol(receipt["ticker"]), session, start.isoformat(), close.isoformat(),
            check_time=discovery_time, recovering=prior is not None,
        )
        check_time()
        attempts = receipt.get("admitted_attempts")
        # Recover a local timeout without replaying discovery. Producer
        # timeouts have a separate provenance and an existing claim.
        if prior is not None and prior["status"] == "timeout" and "producer_status" not in prior:
            result = {"status": "timeout"}
        elif type(attempts) is not int or not 0 <= attempts < maximum:
            result = {"status": "budget_exhausted"}
        else:
            try:
                discovery_time()
                result = collect(root, request, replay_sha256, originals_sha256, ticket=ticket)
                discovery_time()
            except TimeoutError:
                result = {"status": "timeout"}
            except PermissionError:
                result = {"status": "permission_denied"}
            except ConnectionError:
                result = {"status": "disconnected"}
            except FileNotFoundError:
                result = {"status": "unavailable"}
            except (ValueError, TypeError, OSError, RecursionError) as exc:
                result = {"status": "unverifiable"}
                if (
                    ticket
                    and len(exc.args) == 1
                    and isinstance(exc.args[0], str)
                    and exc.args[0] in announcement.REJECTION_CODES
                ):
                    result["reason"] = exc.args[0]
        appendix = {
            "contract": "supplement-evidence.v1",
            "core": core,
            "ticker": request.ticker,
            "session": session,
            "start": request.start,
            "cutoff": request.cutoff,
            "adapter_revision": announcement.PRODUCER_COMMIT if ticket else REVISION,
            "mode": "offline_announcement_attempt"
            if ticket
            else "reviewed_replay"
            if replay_sha256
            else "candidate_file",
            "packet_sha256": replay_sha256,
            "originals_sha256": originals_sha256,
            "external_requests": 0,
            "documents": [],
            "comparisons": [],
            "rejected": [],
            **result,
        }
        if ticket and (selected := announcement.TICKET.fullmatch(ticket)):
            # Preserve which inputs the caller selected, even when their contents fail verification.
            appendix["selected_attempt"], appendix["selected_result_sha256"] = selected.groups()
        check_time()
        return publish(folder, receipt, appendix, check_time, prior=prior)
    except TimeoutError:
        return {"status": "timeout"}
    except Exception:
        # Core status and exit code survive storage, parser and adapter faults. No exception text.
        return {"status": "unverifiable"}
