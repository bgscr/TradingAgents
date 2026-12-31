"""Offline file exchange between a candidate producer and the independent original reviewer."""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import personal_supplement as evidence
from scripts.personal_evidence import REVISION, digest
from tests.test_announcement_pair import IDS, catalog_row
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


@pytest.mark.parametrize("field", ["published_at", "available_at", "retrieved_at"])
@pytest.mark.parametrize("offset", ["+07:60", "-00:60", "+24:00", "-24:00", "-00:00"])
def test_invalid_offset_never_verifies(exchange, field, offset):
    folder, receipt, _, _, originals = exchange
    doc = originals["originals"]["original"]
    doc[field] = doc[field][:-6] + offset
    pin = packet(folder.parent, ".supplement-originals/DIGEST.json", originals)
    pointer = attach(folder, receipt, pin)
    assert pointer["status"] == "no_data"
    result = json.loads((folder / pointer["path"]).read_bytes())
    assert result["documents"] == []
    assert result["rejected"] == [{"candidate": "original", "reason": "imprecise_time"}]


def test_equivalent_precise_offsets(exchange):
    folder, receipt, _, _, originals = exchange
    originals["originals"]["original"].update(
        published_at="2026-11-26T07:45:00.123456+05:45",
        available_at="2026-11-25T22:31:00-03:30",
        retrieved_at="2026-11-26T02:02:00Z",
    )
    pin = packet(folder.parent, ".supplement-originals/DIGEST.json", originals)
    assert attach(folder, receipt, pin)["status"] == "verified"


def ticket_for(root, feed):
    attempt = "a" * 32
    name = f".myagentsearch/attempts/{attempt}/"
    row = dict(catalog_row("notice-a"), published_at="2026-11-26T10:00:00+08:00")
    locator = {
        "contract": "announcement-locators.v1",
        "attempt": attempt,
        "source_response_sha256": "b" * 64,
        "locators": {IDS["notice-a"]: row},
    }
    result = {
        **feed,
        "contract": "myagentsearch-attempt.v2",
        "attempt": attempt,
        "source_sha256": evidence.announcement.SOURCE_SHA256,
        "mode": "offline_fixture",
        "status": "ok",
        "external_requests": 0,
        "candidates": list(locator["locators"]),
        "locators_sha256": packet(root, name + "locators.json", locator),
    }
    del result["revision"]
    checksum = packet(root, name + "result.json", result)
    return attempt + "." + checksum, f".supplement-claims/{attempt}.json"


@pytest.mark.parametrize("clock", ["monotonic", "time"])
@pytest.mark.parametrize(
    ("step", "delay"),
    [
        ("candidates.json", 3.1),
        ("result.json", 3),
        ("locators.json", 5),
        ("claim_read", 3),
        ("claim_directory", 3),
        ("collision", 3),
        ("claimed", 5),
    ],
)
def test_timeout_stops_discovery(exchange, monkeypatch, clock, step, delay):
    folder, receipt, _, feed, originals = exchange
    root = folder.parent
    ticket, claim = ticket_for(root, feed)
    pin = packet(root, ".supplement-originals/DIGEST.json", originals)
    sealed = (folder / "status.json").read_bytes()
    before = core_bytes(folder)
    clocks = {"monotonic": 0, "time": 0}
    monkeypatch.setattr(evidence, "time", SimpleNamespace(
        monotonic=lambda: clocks["monotonic"], time=lambda: clocks["time"]
    ))
    late = []
    store = evidence.ReportStore
    read, write, directory = store.read_bytes, store.write_bytes, store.directory

    def advance(at):
        if at == step:
            clocks[clock] = delay

    def read_file(owner, path, **kwargs):
        if clocks[clock] and path.startswith((".myagentsearch/", ".supplement-")):
            late.append(path)
        data = read(owner, path, **kwargs)
        advance("claim_read" if path == claim else Path(path).name)
        return data

    def open_directory(owner, relative=(), *, create=True):
        handle = directory(owner, relative, create=create)
        if create and relative in (".supplement-claims", (".supplement-claims",)):
            advance("claim_directory")
        return handle

    def write_file(owner, path, data):
        if path == claim and step == "collision":
            (root / claim).parent.mkdir(exist_ok=True)
            (root / claim).write_bytes(b"other")
            advance("collision")
            raise FileExistsError
        write(owner, path, data)
        if path == claim:
            advance("claimed")

    monkeypatch.setattr(store, "read_bytes", read_file)
    monkeypatch.setattr(store, "directory", open_directory)
    monkeypatch.setattr(store, "write_bytes", write_file)
    pointer = evidence.attach(
        root, receipt, None, originals_sha256=pin,
        ticket=None if step == "candidates.json" else ticket,
        maximum=60, deadline=60, wall_deadline=60,
    )
    assert clocks[clock] == delay
    assert pointer["status"] == "timeout"
    assert not late
    assert core_bytes(folder) == before
    if step == "collision":
        assert (root / claim).read_bytes() == b"other"
    elif step == "claimed":
        assert json.loads((root / claim).read_bytes()) == [receipt["run_id"], ticket.split(".")[1]]
    else:
        assert not (root / claim).exists()
    if delay >= 4:
        assert (folder / "status.json").read_bytes() == sealed
        assert not (folder / evidence.RELATIVE).exists()
    else:
        saved = json.loads((folder / "status.json").read_bytes())
        assert saved.pop("supplement_evidence") == pointer and saved == receipt
        appendix = json.loads((folder / pointer["path"]).read_bytes())
        assert appendix["external_requests"] == 0 and appendix["documents"] == []


@pytest.mark.parametrize("interrupted", [False, True])
@pytest.mark.parametrize("damaged", [False, True])
def test_timeout_recovery_does_not_consume_ticket(exchange, monkeypatch, interrupted, damaged):
    folder, receipt, _, feed, originals = exchange
    root = folder.parent
    ticket, claim = ticket_for(root, feed)
    pin = packet(root, ".supplement-originals/DIGEST.json", originals)

    def attach_ticket():
        return evidence.attach(
            root, receipt, None, ticket=ticket, originals_sha256=pin, maximum=60,
            deadline=time.monotonic() + 60, wall_deadline=time.time() + 60,
        )

    def timeout(*args):
        raise TimeoutError

    with monkeypatch.context() as patch:
        patch.setattr(evidence.announcement, "checked_locators", timeout)
        if interrupted:
            patch.setattr(evidence, "write_local", timeout)
        assert attach_ticket()["status"] == "timeout"
    assert not (root / claim).exists()
    receipt = json.loads((folder / "status.json").read_bytes())
    assert ("supplement_evidence" in receipt) != interrupted
    if damaged:
        path = folder / evidence.RELATIVE / "evidence.json"
        altered = {**json.loads(path.read_bytes()), "producer_status": "ok"}
        path.write_text(json.dumps(altered), encoding="utf8")
    reads = []
    read = evidence.ReportStore.read_bytes

    def observe(store, path, **kwargs):
        if path.startswith((".myagentsearch/", ".supplement-")):
            reads.append(path)
        return read(store, path, **kwargs)

    monkeypatch.setattr(evidence.ReportStore, "read_bytes", observe)
    pointer = attach_ticket()
    assert not (root / claim).exists()
    if damaged:
        assert pointer == {"status": "unverifiable"}
        assert not any(name.startswith(".supplement-originals/") for name in reads)
        assert interrupted or not reads
        assert json.loads((folder / "status.json").read_bytes()) == receipt
        return
    assert not reads
    assert pointer["status"] == "timeout"
    assert json.loads((folder / "status.json").read_bytes())["supplement_evidence"] == pointer
