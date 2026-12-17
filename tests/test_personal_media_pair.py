"""Exercise the pinned Reader exporter and the normal Windows Full entry with synthetic transports."""
import json
import os
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest

from scripts.personal_analysis_news import EXPORTER_SHA256, READER_SHA256, read_for_analysis
from tests.test_personal_preanalysis import SESSION, SYNTHETIC_BODY, TICKER, URL
from tests.test_personal_supplement_cli import windows_full_launcher  # noqa: F401

# Synthetic wire bytes. The Reader header has a deliberately different date from the publisher.
RESPONSE = (
    f"Title: 合成盘中消息\n\nURL Source: {URL}\n\nPublished Time: 2024-03-01T12:00:00Z\n\n"
    "Markdown Content:\n合成盘中消息\n\n2024-02-29 09:32:00 来源：证券之星\n\n"
    "09点31分张江高科（600895）触及涨停板。\n"
).encode()
# Independently entered original-page and collection-receipt fixture, never parsed from the candidate.
CHECKED = {
    "publisher": "stockstar", "ticker": "600895.SH", "kind": "limit_up_touch",
    "url": "https://stock.stockstar.com/RB2024022900000001.shtml",
    "published_local": "2024-02-29 09:32:00", "publication_zone": "Asia/Shanghai",
    "body_sha256": "939fd53f34dde86b22dbec7c27eb3bb70c933442ee16d97d0f59d2f997397d2b", "reader_response_sha256": "f1a4ee83700023e43be183aace15a6614b0f4d0c15652941a5c7cece8bc278e6",
    "acquired_at": "2024-02-29T10:00:00+08:00",
}
# A separate interpreter runs the checkout's library and installed dependencies. The parent
# passes one synthetic Reader response on stdin. The child has no networking or subprocesses.
PRODUCER = """
import os,sys
from pathlib import Path
from datetime import datetime
def offline(event,args):
    if event.startswith(('socket.', 'http.client.', 'urllib.')) or event in ('subprocess.Popen','os.system'):
        raise AssertionError('offline fixture')
sys.addaudithook(offline)
checkout=Path.cwd()
sys.path[:0]=[str(checkout),str(Path(sys.executable).parents[1]/'Lib/site-packages')]
from agent_reach.media_capture import export_news
root,ticker,session,url,at,mode=sys.argv[1:]
raw=sys.stdin.buffer.read()
calls=[]
def transport(request, *, timeout, max_bytes):
    calls.append(request.full_url)
    assert calls==['https://r.jina.ai/'+url] and 0<timeout<=4 and len(raw)<=max_bytes<=65536
    if mode=='unavailable':
        raise OSError('synthetic transport unavailable')
    return raw
def clock():
    assert len(calls)==1
    return datetime.fromisoformat(at)
try:
    pin=export_news(Path(root), ticker, session, url, transport=transport, clock=clock)
except (OSError, ValueError, TimeoutError) as exc:
    print('refused',len(calls))
    sys.exit(3)
assert len(calls)==1
print(pin)
"""


@pytest.fixture
def export():
    checkout = os.environ.get("MYAGENTSEARCH_OFFLINE_CHECKOUT")
    if not checkout:
        pytest.skip("set MYAGENTSEARCH_OFFLINE_CHECKOUT for the cross-repository test")
    checkout = Path(checkout).resolve(strict=True)
    python = Path(os.environ["MYAGENTSEARCH_OFFLINE_PYTHON"]).resolve(strict=True)
    for name, pin in (("channels/web.py", READER_SHA256), ("media_capture.py", EXPORTER_SHA256)):
        assert sha256((checkout / "agent_reach" / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest() == pin

    def run(root, *, at=CHECKED["acquired_at"], mode="ok", ticker=TICKER):
        root.mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "PATHEXT"}}
        env.update(HOME=str(root), USERPROFILE=str(root), TEMP=str(root), TMP=str(root))
        proc = subprocess.run(
            [str(python), "-I", "-S", "-B", "-c", PRODUCER, str(root), ticker, SESSION, URL, at, mode],
            cwd=checkout, env=env, input=RESPONSE, capture_output=True, timeout=12,
        )
        assert proc.returncode in (0, 3), proc.stderr[-400:]
        result = proc.stdout.decode().strip()
        if proc.returncode == 3:
            assert not (root / ".myagentsearch/captures").exists()
            return result
        raw = (root / ".myagentsearch/captures" / (result + ".json")).read_bytes()
        assert sha256(raw).hexdigest() == result
        assert json.loads(raw)["reader_response_sha256"] == CHECKED["reader_response_sha256"]
        assert not (root / ".myagentsearch-reviews").exists()
        return result
    return run


def select(root, pin, *, checked=None, reviewed="2024-02-29T10:01:00+08:00", legacy=False):
    document = {
        "contract": "personal-analysis-news-review.v2", "ticker": TICKER, "session": SESSION,
        "reviewed_at": reviewed, "packet_sha256": pin, "checked": CHECKED if checked is None else checked,
    }
    if legacy:
        document.pop("checked")
        document["contract"] = "personal-analysis-news-review.v1"
    folder = root / ".myagentsearch-reviews" / TICKER / SESSION
    folder.mkdir(parents=True)
    with (folder / "news.json").open("x", encoding="utf8") as target:
        json.dump(document, target)


def lookup(root, ticker=TICKER):
    return read_for_analysis(root, ticker, SESSION, enabled=True, needs_news_body=True, deadline=float("inf"))


def test_paired_selection_boundaries(export, tmp_path):
    assert export(tmp_path / "wrong-stock", ticker="600000.SH") == "refused 0"
    # The consumer skips unsupported tickers before looking at either inbox.
    assert lookup(tmp_path / "does-not-exist", "600000.SH") == ({"status": "not_applicable"}, "")
    late = tmp_path / "post-close-collection"
    pin = export(late, at="2024-02-29T15:00:01+08:00")
    select(late, pin, checked={**CHECKED, "acquired_at": "2024-02-29T15:00:01+08:00"},
           reviewed="2024-02-29T15:00:02+08:00")
    assert lookup(late) == ({"status": "outside_window"}, "")
    for label, edit, expected in (
        ("same-stock-other-item", {"url": URL.replace("00000001.", "00000002.")}, "review_mismatch"),
        ("wrong-body", {"body_sha256": "a"*64}, "review_mismatch"),
        ("wrong-wire", {"reader_response_sha256": "0"*64}, "review_mismatch"),
        ("wrong-acquisition", {"acquired_at": "2024-02-29T09:59:00+08:00"}, "review_mismatch"),
        ("late-review", {}, "outside_window"), ("tampered", {}, "invalid"), ("legacy", {}, "invalid"),
    ):
        root = tmp_path / label
        pin = export(root)
        assert lookup(root) == ({"status": "missing"}, "")
        select(root, pin, checked={**CHECKED, **edit}, legacy=label == "legacy",
               reviewed="2024-02-29T15:00:01+08:00" if label == "late-review" else "2024-02-29T10:01:00+08:00")
        if label == "tampered":
            with (root / ".myagentsearch/captures" / (pin + ".json")).open("ab") as out:
                out.write(b" ")
        assert lookup(root) == ({"status": expected}, "")


@pytest.mark.parametrize("changes", [
    {"reader_revision": "0" * 64}, {"exporter_sha256": "0" * 64},
    {"ticker": "600000.SH"}, {"session": "2024-02-28"},
])
def test_review_cannot_expand_capture_scope(export, tmp_path, changes):
    pin = export(tmp_path)
    inbox = tmp_path / ".myagentsearch/captures"
    candidate = json.loads((inbox / (pin + ".json")).read_bytes())
    # Even a reviewer who selects the altered packet cannot relax the consumer's own pins or scope.
    candidate.update(changes)
    raw = json.dumps(candidate, separators=(",", ":")).encode()
    altered = sha256(raw).hexdigest()
    (inbox / (altered + ".json")).write_bytes(raw)
    select(tmp_path, altered)
    expected = "wrong_security" if "ticker" in changes else "outside_window" if "session" in changes else "invalid"
    assert lookup(tmp_path) == ({"status": expected}, "")


def test_paired_windows_full(export, windows_full_launcher):  # noqa: F811
    launch, env, trace = windows_full_launcher
    env["FIXTURE_ANALYSIS_NEWS"] = "ordinary-finalizer"
    citation = "MAS-" + CHECKED["body_sha256"]

    def run(case):
        def prepare(project):
            root = project / "reports/personal"
            pin = export(root, mode="unavailable" if case == "unavailable" else "ok")
            if case == "approved":
                select(root, pin)
            elif case == "unavailable":
                assert pin == "refused 1"
            return ()
        start = len(trace.read_bytes()) if trace.is_file() else 0
        receipt, report, decision = launch(prepare=prepare, return_report=True)
        events = trace.read_bytes()[start:].decode().splitlines()
        assert "personal:public_news" in events and receipt["enhancements"]["news"] == "verified"
        assert receipt["news_evidence_scope"] == "publication_index_only" and receipt["news_content_verified"] is False
        evidence = receipt["analysis_evidence"]
        if case == "approved":
            assert evidence["status"] == "ready" and evidence["citation"] == citation
            assert f"[{citation}]({URL})" in report and SYNTHETIC_BODY not in report
            assert events.count("fixture-news:tools") == events.count("fixture-news:finalizer") == 1
        else:
            assert evidence == {"status": "missing"} and citation not in report
            assert "fixture-news:tools" not in events and "fixture-news:finalizer" not in events
        assert citation not in json.dumps(decision)
        return (decision["rating"], receipt["outcome"], receipt["decision_coverage"], receipt["rating_status"],
                receipt["news_content_verified"], receipt["verified_inputs"], receipt["full_data_acceptance"])

    baseline = run("unavailable")
    assert run("candidate-only") == baseline
    assert run("approved") == baseline
