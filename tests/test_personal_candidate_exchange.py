"""Offline file exchange between a candidate producer and the independent original reviewer."""

import json
import time
from pathlib import Path

import pytest

from scripts import personal_supplement as evidence
from scripts.personal_evidence import REVISION, digest
from tests.test_personal_appendix_pilot import core, core_bytes  # noqa: F401 (pytest fixture)


def packet(root, name, value):
    raw = json.dumps(value, ensure_ascii=False).encode()
    path = root / name.replace("DIGEST", digest(raw))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return digest(raw)


@pytest.fixture
def exchange(core):  # noqa: F811
    receipt = json.loads((core / "status.json").read_bytes())
    receipt.update(admitted_attempts=8, rating_status="fixture", full_data_acceptance=False)
    (core / "status.json").write_text(json.dumps(receipt), encoding="utf8")
    feed = {
        "contract": "myagentsearch-candidates.v1",
        "revision": REVISION,
        "ticker": "600895.SH",
        "session": "2026-11-27",
        "start": "2026-11-20T00:00:00+08:00",
        "cutoff": "2026-11-27T15:00:00+08:00",
        "candidates": ["original"],
    }
    name = ".myagentsearch/600895.SH/2026-11-27/candidates.json"
    packet(core.parent, name, feed)
    body = "证券代码：600895。合成公告正文。此项材料仅用于验证离线候选文件协议。"
    document = {
        "ticker": "600895.SS",
        "document_id": "original",
        "kind": "announcement",
        "publisher": "issuer:600895.SH",
        "url": "https://static.cninfo.com.cn/finalpage/2026-11-26/doc.PDF",
        "published_at": "2026-11-26T10:00:00+08:00",
        "available_at": "2026-11-26T10:01:00+08:00",
        "retrieved_at": "2026-11-26T10:02:00+08:00",
        "body": body,
        "body_sha256": digest(body.encode()),
        "comparison": None,
    }
    originals = {
        "contract": "personal-reviewed-originals.v1",
        "ticker": "600895.SH",
        "session": "2026-11-27",
        "originals": {"original": document},
    }
    return core, receipt, name, feed, originals


def attach(folder, receipt, checksum=None, maximum=60):
    return evidence.attach(
        folder.parent,
        receipt,
        None,
        originals_sha256=checksum,
        maximum=maximum,
        deadline=time.monotonic() + 60,
        wall_deadline=time.time() + 60,
    )


@pytest.mark.parametrize(
    ("case", "status"),
    [
        ("ok", "verified"),
        ("no-review", "no_data"),
        ("wrong-pin", "unverifiable"),
        ("over-limit", "unverifiable"),
        ("candidate-body", "unverifiable"),
        ("wrong-revision", "unverifiable"),
        ("tampered-core", "unverifiable"),
        ("wrong-digest", "no_data"),
        ("wrong-scope", "unverifiable"),
        ("peer-mentioned", "no_data"),
        ("different-event", "no_data"),
        ("ambiguous-time", "no_data"),
        ("unapproved-url", "no_data"),
        ("capacity", "budget_exhausted"),
        ("elapsed", "timeout"),
        ("permission", "permission_denied"),
        ("disconnected", "disconnected"),
    ],
)
def test_scoped_discovery(exchange, monkeypatch, case, status):
    folder, receipt, name, feed, originals = exchange
    root = folder.parent
    doc = originals["originals"]["original"]
    if case == "over-limit":
        feed["candidates"] = [str(i) for i in range(13)]
    elif case == "candidate-body":
        feed["originals"] = {"original": doc}
    elif case == "wrong-revision":
        feed["revision"] = "0" * 40
    elif case == "wrong-digest":
        doc["body_sha256"] = "0" * 64
    elif case == "peer-mentioned":
        doc["body"] = "证券代码：000001。合成文章只把 600895 作为对照。"
        doc["body_sha256"] = digest(doc["body"].encode())
    elif case == "different-event":
        doc["comparison"] = {"metric": "meeting_date", "event": "agm-2026", "value": "2026-12-07"}
        doc["body"] += "2025年年度股东大会会议日期：2026-12-07。"
        doc["body_sha256"] = digest(doc["body"].encode())
    elif case == "wrong-scope":
        originals["session"] = "2026-11-26"
    elif case == "ambiguous-time":
        doc["available_at"] = "2026-11-26"
    elif case == "unapproved-url":
        doc["url"] = "https://www.sse.com.cn@127.0.0.1/disclosure/x.pdf"
    elif case == "tampered-core":
        (folder / receipt["report_relative_path"]).write_text("changed", encoding="utf8")
    elif case == "elapsed":
        clock = [time.monotonic()]
        read_candidates = evidence.discover

        def slow_discovery(request, root):
            result = read_candidates(request, root)
            clock[0] += 3.1
            return result

        monkeypatch.setattr(time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(evidence, "discover", slow_discovery)
    elif case in ("permission", "disconnected"):

        def fail(*args):
            raise (PermissionError if case == "permission" else ConnectionError)(
                "private upstream details"
            )

        monkeypatch.setattr(evidence, "discover", fail)
    packet(root, name, feed)
    pin = packet(root, ".supplement-originals/DIGEST.json", originals)
    if case == "wrong-pin":
        pin = "0" * 64
    if case == "no-review":
        pin = None
    before = core_bytes(folder)
    pointer = attach(folder, receipt, pin, 8 if case == "capacity" else 60)
    assert pointer["status"] == status
    assert core_bytes(folder) == before
    saved = json.loads((folder / "status.json").read_bytes())
    if case == "tampered-core":
        assert saved == receipt and not (folder / "appendices").exists()
        return
    assert saved.pop("supplement_evidence") == pointer and saved == receipt
    raw = (folder / pointer["path"]).read_bytes()
    assert digest(raw) == pointer["sha256"] and b"private upstream" not in raw
    appendix = json.loads(raw)
    assert appendix["external_requests"] == 0
    assert appendix["files"]["appendix.txt"] == digest((folder / pointer["text_path"]).read_bytes())
    assert appendix["core"]["report_sha256"] == digest(
        before[Path(receipt["report_relative_path"])]
    )
    if case == "ok":
        assert appendix["documents"][0]["excerpt"] == doc["body"]
        saved["supplement_evidence"] = pointer
        path = folder / pointer["path"]
        modified = path.stat().st_mtime_ns
        assert attach(folder, saved, pin) == pointer
        assert path.stat().st_mtime_ns == modified


def test_interrupted_receipt_reuses_published_appendix(exchange, monkeypatch):
    folder, receipt, _, _, originals = exchange
    checksum = packet(folder.parent, ".supplement-originals/DIGEST.json", originals)
    sealed = (folder / "status.json").read_bytes()
    before = core_bytes(folder)

    def interrupt(*args):
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(evidence, "write_local", interrupt)
        assert attach(folder, receipt, checksum) == {"status": "unverifiable"}
    assert (folder / "status.json").read_bytes() == sealed
    artifact = folder / evidence.RELATIVE / "evidence.json"
    published = artifact.stat().st_mtime_ns
    restored = attach(folder, receipt, checksum)
    assert restored["status"] == "verified" and artifact.stat().st_mtime_ns == published
    assert core_bytes(folder) == before
