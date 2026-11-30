"""Optional two-checkout Windows acceptance. Only synthetic catalog and reviewed originals."""

import json
import os
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest

from scripts.personal_announcement_attempt import (
    PRODUCER_COMMIT,
    SOURCE_SHA256,
    read_attempt,
    verified_original,
)
from scripts.personal_supplement import DiscoveryRequest
from tests.test_personal_supplement_cli import windows_full_launcher  # noqa: F401 (fixture)

# Independent, fixed protocol vectors. No call to the producer or consumer ID builder.
IDS = {
    "notice-a": "336f5b5e40ebfa9bc300e435251a09bea8db04cae67b78130082037b87d0127d",
    "notice-b": "1561fc9d7957172055679b1965b5fda44a06f0a45c0a89cd575e666f504186a6",
    "notice-c": "ed2843061d55e33836ee5321d544f02e7101cd5c91b74eb4ef5bd0254a7ac29c",
    "notice-d": "60cd6e5603b909c1639701ab570829ba6a50072ad8629d7b2b886b3fee4594d6",
    "notice-e": "2184f506383848ed6f01303a9afbd150839bf7bea5e9195da4d5b2b4ea259d3d",
}
# This is the normal producer CLI module. Install the transport guard before importing it.
GUARDED_CLI = """
import os, runpy, sys
from pathlib import Path
def offline(event, args):
    if event.startswith("socket.") or event in {"subprocess.Popen", "os.system"}:
        raise RuntimeError("unexpected external transport")
sys.addaudithook(offline)
sys.path[:0] = [os.getcwd(), str(Path(sys.executable).parents[1] / "Lib/site-packages")]
runpy.run_module("agent_reach.cli", run_name="__main__")
"""


def catalog_row(name):
    return {
        "ticker": "600895.SH",
        "publisher": "issuer:600895.SH",
        "document_id": name,
        "version": "rev1",
        "url": f"https://www.sse.com.cn/disclosure/notice/{name}.pdf",
        "published_at": "2024-02-28T09:00:00+08:00",
    }


def reviewed_original(name):
    # Independently supplied by the review fixture. Never derive this from the catalog response.
    body = f"证券代码：600895。合成公告 {name} 的独立审核正文，仅用于离线协议测试。"
    return {
        "ticker": "600895.SS",
        "kind": "announcement",
        "publisher": "issuer:600895.SH",
        "document_id": name,
        "version": "rev1",
        "url": f"https://www.sse.com.cn/disclosure/notice/{name}.pdf",
        "published_at": "2024-02-28T09:00:00+08:00",
        "available_at": "2024-02-28T09:01:00+08:00",
        "retrieved_at": "2024-02-28T09:02:00+08:00",
        "body": body,
        "body_sha256": sha256(body.encode()).hexdigest(),
        "comparison": None,
    }


def require_clean_commit(path, expected):
    def git(*args):
        return subprocess.check_output(
            ["git", "--no-optional-locks", *args], cwd=path, text=True, timeout=10
        ).strip()

    assert expected and git("rev-parse", "HEAD") == expected
    assert git("status", "--porcelain", "--untracked-files=all") == ""


@pytest.fixture
def exporter():
    export = offline_exporter(PRODUCER_COMMIT)
    require_clean_commit(
        Path(__file__).resolve().parents[1], os.environ["TRADINGAGENTS_OFFLINE_COMMIT"]
    )
    return export


def offline_exporter(expected_commit):
    home = os.environ.get("MYAGENTSEARCH_OFFLINE_CHECKOUT")
    if not home:
        pytest.skip("set MYAGENTSEARCH_OFFLINE_CHECKOUT to run the two-checkout acceptance")
    checkout = Path(home).resolve(strict=True)
    python = Path(os.environ["MYAGENTSEARCH_OFFLINE_PYTHON"]).resolve(strict=True)
    require_clean_commit(checkout, expected_commit)
    module = (checkout / "agent_reach/announcement_export.py").read_bytes().replace(b"\r\n", b"\n")
    assert sha256(module).hexdigest() == SOURCE_SHA256

    def export(project, rows, *, ticker="600895.SH", outcome="ok", expected="ok"):
        root = project / "reports/personal"
        root.mkdir(exist_ok=True, parents=True)
        fixture = project / "directory-fixture.json"
        fixture.write_text(
            json.dumps(
                {"contract": "synthetic-sse-directory.v1", "outcome": outcome, "rows": rows}
            ),
            encoding="utf8",
        )
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH"}
        }
        env.update(USERPROFILE=str(project), HOME=str(project), TEMP=str(project), TMP=str(project))
        proc = subprocess.run(
            [
                str(python),
                "-I",
                "-S",
                "-B",
                "-c",
                GUARDED_CLI,
                "announcement-export",
                "--ticker",
                ticker,
                "--session",
                "2024-02-29",
                "--start",
                "2024-02-22T00:00:00+08:00",
                "--cutoff",
                "2024-02-29T15:00:00+08:00",
                "--root",
                str(root),
                "--fixture",
                str(fixture),
            ],
            env=env,
            cwd=checkout,
            capture_output=True,
            timeout=15,
        )
        assert proc.returncode == (0 if expected == "ok" else 3), (
            proc.returncode,
            proc.stderr[-250:],
        )
        receipt = json.loads(proc.stdout)
        assert receipt["status"] == expected
        ticket = receipt["attempt"] + "." + receipt["sha256"]
        path = root / ".myagentsearch/attempts" / receipt["attempt"] / "result.json"
        raw = path.read_bytes()
        assert sha256(raw).hexdigest() == receipt["sha256"]
        return ticket, json.loads(raw), path

    return export


def full_args(project, ticket, records, *, ticker="600895.SH"):
    attempt, _ = ticket.split(".")
    packet = {
        "contract": "personal-reviewed-originals.v2",
        "attempt": attempt,
        "ticker": ticker,
        "session": "2024-02-29",
        "originals": records,
    }
    raw = json.dumps(packet, ensure_ascii=False).encode()
    checksum = sha256(raw).hexdigest()
    folder = project / "reports/personal/.supplement-originals"
    folder.mkdir(exist_ok=True)
    (folder / (checksum + ".json")).write_bytes(raw)
    return "-SupplementTicket", ticket, "-SupplementOriginalsSha256", checksum


def test_paired_windows_cli(exporter, windows_full_launcher):  # noqa: F811
    launch, _, _ = windows_full_launcher

    def valid(project):
        a, b = catalog_row("notice-a"), catalog_row("notice-b")
        stale = {**catalog_row("notice-c"), "published_at": "2024-02-21T23:59:59+08:00"}
        other_stock = {**catalog_row("notice-d"), "ticker": "600000.SH"}
        ticket, result, _ = exporter(project, [a, b, a, stale, other_stock])
        assert sorted(result["candidates"]) == sorted([IDS["notice-a"], IDS["notice-b"]])
        records = {IDS[k]: reviewed_original(k) for k in ("notice-a", "notice-b")}
        return full_args(project, ticket, records)

    def unselected(project):
        exporter(project, [catalog_row("notice-a")])
        return ()

    assert launch(prepare=unselected) is None
    positive = launch("-SupplementEvidence", prepare=valid)
    assert positive["status"] == "verified" and positive["candidate_count"] == 2
    assert (
        positive["adapter_revision"] == PRODUCER_COMMIT
        and positive["source_sha256"] == SOURCE_SHA256
    )
    assert positive["producer_mode"] == "offline_fixture"
    assert {d["document_id"] for d in positive["documents"]} == {"notice-a", "notice-b"}

    def mismatched(project):
        ticket, _, _ = exporter(project, [catalog_row(k) for k in IDS])
        records = {IDS[k]: reviewed_original(k) for k in IDS}
        a, b, c, d, e = IDS.values()
        records[a], records[b] = records[b], records[a]
        records[c]["retrieved_at"] = "2024-02-29T15:00:01+08:00"
        del records[d]["version"]
        records[e]["available_at"] = "2024-02-28T09:21:00+07:80"
        return full_args(project, ticket, records)

    rejected = launch("-SupplementEvidence", prepare=mismatched)
    assert rejected["status"] == "no_data" and rejected["documents"] == []
    assert {item["candidate"]: item["reason"] for item in rejected["rejected"]} == {
        IDS["notice-a"]: "candidate_original_mismatch",
        IDS["notice-b"]: "candidate_original_mismatch",
        IDS["notice-c"]: "outside_window",
        IDS["notice-d"]: "document_version",
        IDS["notice-e"]: "imprecise_time",
    }

    def failed_then_stale(project, *, timeout):
        old_ticket, _, old_path = exporter(project, [catalog_row("notice-a")])
        before = old_path.read_bytes()
        if timeout:
            ticket, result, _ = exporter(project, [], outcome="timeout", expected="timeout")
        else:
            incomplete = catalog_row("notice-a")
            del incomplete["version"]
            ticket, result, _ = exporter(project, [incomplete], expected="invalid_response")
        assert result["candidates"] == [] and old_ticket.split(".")[0] != ticket.split(".")[0]
        assert old_path.read_bytes() == before
        return full_args(project, ticket, {IDS["notice-a"]: reviewed_original("notice-a")})

    for timeout, status in ((True, "timeout"), (False, "invalid_response")):
        appendix = launch(
            "-SupplementEvidence",
            prepare=lambda project, timeout=timeout: failed_then_stale(project, timeout=timeout),
        )
        assert appendix["status"] == status and appendix["candidate_count"] == 0
        assert appendix["documents"] == [] and appendix["producer_status"] == status

    def damaged(project):
        ticket, _, path = exporter(project, [catalog_row("notice-a")])
        (path.parent / "locators.json").write_bytes(b"{}")
        return full_args(project, ticket, {IDS["notice-a"]: reviewed_original("notice-a")})

    damaged_appendix = launch("-SupplementEvidence", prepare=damaged)
    assert damaged_appendix["status"] == "unverifiable" and damaged_appendix["documents"] == []
    assert damaged_appendix["reason"] == "locator_digest"
    assert len(damaged_appendix["selected_attempt"]) == 32
    assert len(damaged_appendix["selected_result_sha256"]) == 64


@pytest.mark.parametrize("version", ["UNKNOWN", "latest", "NuLl", "HEAD"])
def test_review_rejects_unversioned_or_mutable_references(version):
    # Validate the version before relying on any other fields, dates or claimed identifier.
    with pytest.raises(ValueError, match="^document_version$"):
        verified_original(IDS["notice-a"], {"version": version}, "600895.SH", None, None)


def test_ticket_and_locator_integrity(exporter, tmp_path):
    request = DiscoveryRequest(
        "1" * 32,
        "600895.SH",
        "2024-02-29",
        "2024-02-22T00:00:00+08:00",
        "2024-02-29T15:00:00+08:00",
    )
    root = tmp_path / "reports/personal"
    one, result, _ = exporter(tmp_path, [catalog_row("notice-a")])
    empty, empty_result, _ = exporter(tmp_path, [])
    assert empty_result["status"] == "ok" and empty_result["candidates"] == []
    # The old success still exists. Combining its digest with a fresh attempt must fail.
    with pytest.raises(ValueError, match="attempt_digest"):
        read_attempt(root, request, empty.split(".")[0] + "." + one.split(".")[1])
    first, times, _ = read_attempt(root, request, one)
    assert first == result and set(times) == {IDS["notice-a"]}
    assert read_attempt(root, request, one)[0] == result
    other = DiscoveryRequest(
        "2" * 32, request.ticker, request.session, request.start, request.cutoff
    )
    with pytest.raises(ValueError, match="attempt_used"):
        read_attempt(root, other, one)
    broken, _, path = exporter(tmp_path, [catalog_row("notice-b")])
    # Only corrupt this newly generated disposable synthetic input.
    (path.parent / "locators.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="locator_digest"):
        read_attempt(root, request, broken)
