"""Offline RFC 16 experiment. The only caller is the synthetic acceptance harness."""

import json
import re
from datetime import datetime, time, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from scripts.personal_bootstrap import write_local
from tradingagents.report_storage import ReportStore
from tradingagents.terminal_contract import canonical_json_bytes


def digest(data):
    return sha256(data).hexdigest()


def read_core(folder):
    """Resolve the one export named by the terminal receipt; never select by directory order."""
    with ReportStore(folder) as store:
        receipt = json.loads(store.read_bytes("status.json"))
        if not (
            receipt.get("status") == "completed"
            and receipt.get("usage_final") is True
            and receipt.get("report_written") is True
            and receipt.get("run_id") == folder.name
        ):
            raise ValueError("core_not_final")
        match = re.fullmatch(
            r"report/report_exports/([0-9a-f]{32})/complete_report\.md",
            receipt["report_relative_path"],
        )
        if not match or not re.fullmatch("[0-9a-f]{32}", folder.name):
            raise ValueError("core_path")
        prefix = f"report/report_exports/{match[1]}/"
        export = json.loads(store.read_bytes(prefix + "manifest.json"))
        audit = json.loads(store.read_bytes("report/decision-audit.json"))
        audit_hash = audit.pop("audit_sha256")
        export_id, content_id = export.pop("export_id"), export.pop("content_id")
        if not (
            export["contract_version"] == "report-export-v2"
            and export_id == match[1]
            and digest(canonical_json_bytes(export)) == content_id
            and audit_hash == export["audit_sha256"] == digest(canonical_json_bytes(audit))
            and audit["run"]["run_id"] == export["run_id"]
            and audit["run"]["ticker"] == receipt["ticker"]
            and audit["run"]["trade_date"] == receipt["exchange_session"]
            and "complete_report.md" in export["files"]
        ):
            raise ValueError("core_binding")
        for relative, checksum in export["files"].items():
            if not re.fullmatch(r"(?:[\w-]+/)*[\w-]+\.md", relative, flags=re.ASCII):
                raise ValueError("core_path")
            data = store.read_bytes(prefix + relative)
            if data is None or digest(data) != checksum:
                raise ValueError("core_file")
    binding = {
        "personal_run_id": folder.name,
        "run_id": export["run_id"],
        "audit_sha256": audit_hash,
        "export_id": export_id,
        "content_id": content_id,
    }
    return receipt, binding


def publish(folder, expected_binding, article=None):
    """Attach one fixture article to a completed synthetic run under its single writer."""
    if article is None:
        return
    receipt, binding = read_core(folder)
    if binding != expected_binding or article["ticker"] != receipt["ticker"]:
        raise ValueError("material_binding")
    close = datetime.combine(
        datetime.fromisoformat(receipt["exchange_session"]).date(),
        time(15),
        ZoneInfo("Asia/Shanghai"),
    )
    start = datetime.combine(close.date() - timedelta(days=7), time.min, close.tzinfo)
    published, available = article["published_at"], article["available_at"]
    if not (
        published.utcoffset() is not None
        and available.utcoffset() is not None
        and start <= published <= available <= close
    ):
        raise ValueError("material_time")
    if (
        article["source"] != "synthetic-fixture"
        or article["kind"] != "article_body"
        or not article["body"].strip()
        or digest(article["body"].encode()) != article["body_sha256"]
    ):
        raise ValueError("material_body")
    body = (
        "# Synthetic research appendix\n\nSynthetic fixture only. Excluded from the core decision.\n\n"
        + article["body"]
        + "\n"
    ).encode()
    manifest = canonical_json_bytes(
        {
            "contract": "synthetic-appendix-v1",
            "core": binding,
            "ticker": receipt["ticker"],
            "session": receipt["exchange_session"],
            "source": article["source"],
            "kind": article["kind"],
            "published_at": published.isoformat(),
            "available_at": available.isoformat(),
            "body_sha256": article["body_sha256"],
            "files": {"appendix.md": digest(body)},
        }
    )
    expected = {"appendix.md": body, "manifest.json": manifest}
    parent = folder / "appendices"
    target = parent / "synthetic-v1"
    pointer = {"manifest": "appendices/synthetic-v1/manifest.json", "sha256": digest(manifest)}
    if "synthetic_appendix" in receipt and receipt["synthetic_appendix"] != pointer:
        raise ValueError("conflicting_appendix")
    if not target.exists():
        parent.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=parent) as work:
            staged = Path(work) / "ready"
            with ReportStore(staged) as store:
                for name, data in expected.items():
                    store.write_bytes(name, data)
            staged.rename(target)
    with ReportStore(target) as store:
        if any(store.read_bytes(name) != data for name, data in expected.items()):
            raise ValueError("conflicting_appendix")
    if "synthetic_appendix" not in receipt:
        write_local(
            folder / "status.json", canonical_json_bytes({**receipt, "synthetic_appendix": pointer})
        )
