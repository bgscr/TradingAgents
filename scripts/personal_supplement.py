"""Post-publication, bounded evidence discovery for Personal Full (RFC 16)."""

import re
import time
from dataclasses import dataclass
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


@dataclass(frozen=True)
class DiscoveryRequest:
    run_id: str
    ticker: str
    session: str
    start: str
    cutoff: str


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
        raw = store.read_bytes(path, maximum=8192)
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


def core_binding(store, receipt, *, finite_json_only=False):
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
        and decode_json(store.read_bytes("status.json", maximum=256 * 1024)) == receipt
    ):
        raise ValueError("unsealed_core")
    report = receipt["report_relative_path"]
    match = re.fullmatch(r"(report/report_exports/([0-9a-f]{32})/)complete_report\.md", report)
    if not match:
        raise ValueError("export_path")
    manifest = decode_json(store.read_bytes(match[1] + "manifest.json", maximum=128 * 1024))
    audit = decode_json(store.read_bytes("report/decision-audit.json", maximum=8 * 1024 * 1024))
    checksum = digest(store.read_bytes(report, maximum=4 * 1024 * 1024))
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
    return {
        "personal_run_id": store.root.name,
        "run_id": manifest["run_id"],
        "export_id": export_id,
        "content_id": content_id,
        "audit_sha256": audit_hash,
        "report_sha256": checksum,
    }


def pinned_packet(root, directory, checksum):
    if not re.fullmatch("[0-9a-f]{64}", checksum):
        raise ValueError("packet_digest")
    # Open an existing fixed child of the current personal report root. No path from the packet.
    with ReportStore(root) as store:
        raw = store.read_bytes(f"{directory}/{checksum}.json", maximum=MAX_PACKET_BYTES)
    if raw is None or digest(raw) != checksum:
        raise ValueError("packet_digest")
    return decode_json(raw)


def reviewed_packet(root, checksum, request):
    packet = pinned_packet(root, ".supplement-replay", checksum)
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
    packet = pinned_packet(root, ".supplement-originals", checksum)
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


def collect(root, request, replay_sha256, originals_sha256, check_time, *, ticket=None):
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
        originals = reviewed_originals(root, originals_sha256, request, attempt, ids)
    records, rejected = [], []
    bounds = window(request.session)
    for identifier in ids:
        check_time()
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


def plain_text(appendix):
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
        lines.extend(f"{s['value']}  {s['url']}" for s in pair["sources"])
    for rejection in appendix["rejected"]:
        lines.append(f"排除  {rejection['candidate']}  {rejection['reason']}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def publish(folder, receipt, appendix, check_time):
    from tradingagents.terminal_contract import canonical_json_bytes

    rendered = plain_text(appendix)
    raw = canonical_json_bytes({**appendix, "files": {"appendix.txt": digest(rendered)}})
    expected = {"evidence.json": raw, "appendix.txt": rendered}
    pointer = {
        "status": appendix["status"],
        "path": f"{RELATIVE}/evidence.json",
        "text_path": f"{RELATIVE}/appendix.txt",
        "sha256": digest(raw),
    }
    if "supplement_evidence" in receipt and receipt["supplement_evidence"] != pointer:
        raise ValueError("conflicting_appendix")
    with ReportStore(folder) as owner:
        exists = owner.inspect(RELATIVE) is not None
        owner.directory("appendices")
    if not exists:
        # The published pilot uses a same-volume directory rename under the run's single writer.
        # Windows requires our deny-write directory handles to close before this operation.
        with TemporaryDirectory(dir=local_path(folder / "appendices")) as work:
            stage = Path(work) / "ready"
            with ReportStore(stage) as staged:
                for name, data in expected.items():
                    staged.write_bytes(name, data)
            check_time()
            stage.rename(local_path(folder / RELATIVE))
    with ReportStore(folder) as owner:
        for name, data in expected.items():
            if owner.read_bytes(f"{RELATIVE}/{name}", maximum=MAX_PACKET_BYTES) != data:
                raise ValueError("conflicting_appendix")
    if "supplement_evidence" not in receipt:
        check_time()
        write_local(
            folder / "status.json",
            canonical_json_bytes({**receipt, "supplement_evidence": pointer}),
        )
    return pointer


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
    limit = min(deadline - 1, time.monotonic() + 4)
    wall_limit = wall_deadline - 1

    def check_time():
        if time.monotonic() >= limit or time.time() >= wall_limit:
            raise TimeoutError

    def discovery_time():
        # Leave one second inside the supplement allocation to publish a timed-out discovery.
        if time.monotonic() >= limit - 1 or time.time() >= wall_limit - 1:
            raise TimeoutError

    try:
        if not re.fullmatch("[0-9a-f]{32}", receipt["run_id"]):
            raise ValueError("run_id")
        check_time()
        folder = root / receipt["run_id"]
        with ReportStore(folder) as store:
            core = core_binding(store, receipt)
        session = receipt["exchange_session"]
        start, close = window(session)
        request = DiscoveryRequest(
            folder.name, symbol(receipt["ticker"]), session, start.isoformat(), close.isoformat()
        )
        check_time()
        attempts = receipt.get("admitted_attempts")
        if type(attempts) is not int or not 0 <= attempts < maximum:
            result = {"status": "budget_exhausted"}
        else:
            try:
                discovery_time()
                result = collect(
                    root, request, replay_sha256, originals_sha256, discovery_time, ticket=ticket
                )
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
        return publish(folder, receipt, appendix, check_time)
    except TimeoutError:
        return {"status": "timeout"}
    except Exception:
        # Core status and exit code survive storage, parser and adapter faults. No exception text.
        return {"status": "unverifiable"}
