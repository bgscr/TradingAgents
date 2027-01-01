"""Single-stock offline contract for the detached research appendix."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from tests import personal_appendix_pilot as pilot
from tests.test_personal_media_replay import no_rating_audit
from tradingagents.report_exports import publish_report_export
from tradingagents.report_storage import ReportStore
from tradingagents.terminal_contract import canonical_json_bytes


@pytest.fixture
def core(tmp_path):
    folder = tmp_path / ("1" * 32)
    receipt = {
        "run_id": folder.name,
        "ticker": "600895.SS",
        "exchange_session": "2026-11-27",
        "status": "completed",
        "usage_final": True,
        "report_written": True,
    }
    run = {
        "run_id": "run-" + "2" * 64,
        "ticker": receipt["ticker"],
        "trade_date": receipt["exchange_session"],
    }
    audit = {**no_rating_audit(), "run": run}
    receipt.update(outcome="analysis_outcome", rating_status="no_rating",
                   decision_coverage=audit["terminal"]["coverage"])
    audit_hash = pilot.digest(canonical_json_bytes(audit))
    identity = SimpleNamespace(run_id=run["run_id"], audit_digest=audit_hash)
    with ReportStore(folder / "report") as store:
        store.write_bytes(
            "decision-audit.json", canonical_json_bytes({**audit, "audit_sha256": audit_hash})
        )
        report = publish_report_export(
            store, identity, "English", {"complete_report.md": "fixture"}, ()
        )
    receipt["report_relative_path"] = report.relative_to(folder).as_posix()
    (folder / "status.json").write_bytes(canonical_json_bytes(receipt))
    return folder


def sample(folder):
    receipt, binding = pilot.read_core(folder)
    day = datetime.fromisoformat(receipt["exchange_session"]).replace(
        hour=10, tzinfo=ZoneInfo("Asia/Shanghai")
    )
    body = "A synthetic issuer announcement with a complete fixture body."
    return binding, {
        "ticker": receipt["ticker"],
        "published_at": day,
        "available_at": day,
        "kind": "article_body",
        "source": "synthetic-fixture",
        "body": body,
        "body_sha256": pilot.digest(body.encode()),
    }


def core_bytes(folder):
    return {
        p.relative_to(folder): p.read_bytes() for p in (folder / "report").rglob("*") if p.is_file()
    }


def assert_off_on_retry(folder):
    before = core_bytes(folder)
    raw = (folder / "status.json").read_bytes()
    binding, article = sample(folder)
    pilot.publish(folder, binding)
    assert (folder / "status.json").read_bytes() == raw
    assert not (folder / "appendices").exists()
    pilot.publish(folder, binding, article)
    receipt = json.loads((folder / "status.json").read_bytes())
    pointer = receipt.pop("synthetic_appendix")
    assert receipt == json.loads(raw)
    manifest_path = folder / pointer["manifest"]
    manifest = json.loads(manifest_path.read_bytes())
    assert pointer["sha256"] == pilot.digest(manifest_path.read_bytes())
    assert manifest["core"] == binding
    assert manifest["files"]["appendix.md"] == pilot.digest(
        (manifest_path.parent / "appendix.md").read_bytes()
    )
    files = {
        p: (p.read_bytes(), p.stat().st_mtime_ns)
        for p in [folder / "status.json", manifest_path, manifest_path.parent / "appendix.md"]
    }
    pilot.publish(folder, binding, article)
    assert list((folder / "appendices").iterdir()) == [manifest_path.parent]
    assert all((p.read_bytes(), p.stat().st_mtime_ns) == seen for p, seen in files.items())
    assert core_bytes(folder) == before


def test_disabled_enabled_and_replay(core):
    assert_off_on_retry(core)


@pytest.mark.parametrize(
    "field",
    [
        "personal_run_id",
        "run_id",
        "export_id",
        "audit_sha256",
        "content_id",
        "ticker",
        "index",
        "future",
        "late_observation",
        "naive",
        "body_hash",
        "empty_body",
        "core_bytes",
        "pending",
    ],
)
def test_unbound_material_never_published(core, field):
    binding, article = sample(core)
    if field in binding:
        binding[field] = "different"
    elif field == "ticker":
        article[field] = "000001.SZ"
    elif field == "index":
        article["kind"] = "index"
    elif field in ("future", "late_observation"):
        article["available_at"] += timedelta(days=1)
        if field == "future":
            article["published_at"] = article["available_at"]
    elif field == "naive":
        article["published_at"] = article["published_at"].replace(tzinfo=None)
    elif field == "empty_body":
        article["body"] = " "
        article["body_sha256"] = pilot.digest(b" ")
    elif field == "body_hash":
        article["body_sha256"] = "0" * 64
    elif field == "core_bytes":
        next((core / "report").rglob("complete_report.md")).write_text("changed", encoding="utf8")
    else:
        p = core / "status.json"
        p.write_bytes(canonical_json_bytes({**json.loads(p.read_bytes()), "usage_final": False}))
    before = (core / "status.json").read_bytes()
    with pytest.raises(ValueError):
        pilot.publish(core, binding, article)
    assert (core / "status.json").read_bytes() == before
    assert not (core / "appendices").exists()


@pytest.mark.parametrize("point", ["staging", "receipt"])
def test_interrupted_appendix_recovers_without_republishing_core(core, monkeypatch, point):
    binding, article = sample(core)
    before, receipt = core_bytes(core), (core / "status.json").read_bytes()

    def interrupt(*args):
        raise InterruptedError("fixture")

    with monkeypatch.context() as m:
        if point == "staging":
            m.setattr(Path, "rename", interrupt)
        else:
            m.setattr(pilot, "write_local", interrupt)
        with pytest.raises(InterruptedError):
            pilot.publish(core, binding, article)
    assert (core / "status.json").read_bytes() == receipt
    target = core / "appendices/synthetic-v1/manifest.json"
    existing = target.stat().st_mtime_ns if target.is_file() else None
    assert (existing is not None) == (point == "receipt")
    pilot.publish(core, binding, article)
    if existing is not None:
        assert target.stat().st_mtime_ns == existing
    assert len(list(target.parent.parent.iterdir())) == 1
    assert core_bytes(core) == before


def test_conflicting_replay_preserves_first_appendix(core):
    binding, article = sample(core)
    pilot.publish(core, binding, article)
    raw = (core / "status.json").read_bytes()
    article["body"] += " Different revision."
    article["body_sha256"] = pilot.digest(article["body"].encode())
    with pytest.raises(ValueError, match="conflicting_appendix"):
        pilot.publish(core, binding, article)
    assert (core / "status.json").read_bytes() == raw


def test_same_personal_entry_seals_before_synthetic_appendix(tmp_path_factory, monkeypatch, capsys):
    tmp_path = tmp_path_factory.mktemp("pa")  # Keep the Windows artifact-store paths short.
    from scripts import personal_full, personal_graph
    from tests.test_personal_deepseek_policy import install_personal_deepseek_wire

    monkeypatch.setattr(personal_full, "ROOT", tmp_path)
    install_personal_deepseek_wire(
        monkeypatch, tmp_path / "synthetic-transport.txt", "synthesis_low_risk"
    )
    run_core = personal_graph.run

    def with_fixture_appendix(*args, **kwargs):
        completed = run_core(*args, **kwargs)
        folder = tmp_path / "reports/personal" / completed["run_id"]
        assert json.loads((folder / "status.json").read_bytes()) == completed
        assert_off_on_retry(folder)
        return json.loads((folder / "status.json").read_bytes())

    monkeypatch.setattr(personal_graph, "run", with_fixture_appendix)
    code = personal_full.main(["--ticker", "600895.SH", "--run", "--tushare-points", "2000"])
    result = json.loads(capsys.readouterr().out)
    assert code == 0 and result["usage_final"] is True
    assert "synthetic_appendix" in result


@pytest.mark.parametrize(
    ("published", "available", "eligible"),
    [
        ("2026-11-05T10:00:00", "2026-11-26T12:00:00", False),
        ("2026-11-19T23:59:59", "2026-11-26T12:00:00", False),
        ("2026-11-20T00:00:00", "2026-11-26T12:00:00", True),
        ("2026-11-26T10:00:00", "2026-11-26T12:00:00", True),
        ("2026-11-27T15:00:00", "2026-11-27T15:00:00", True),
        ("2026-11-27T15:00:01", "2026-11-27T15:00:01", False),
    ],
    ids=["nov05", "before-start", "at-start", "nov26", "at-close", "after-close"],
)
def test_material_publication_window(core, published, available, eligible):
    receipt_path = core / "status.json"
    original = receipt_path.read_bytes()
    receipt_mtime = receipt_path.stat().st_mtime_ns
    assert json.loads(original)["exchange_session"] == "2026-11-27"
    core_before = core_bytes(core)
    binding, article = sample(core)
    shanghai = ZoneInfo("Asia/Shanghai")
    article["published_at"] = datetime.fromisoformat(published).replace(tzinfo=shanghai)
    article["available_at"] = datetime.fromisoformat(available).replace(tzinfo=shanghai)

    if eligible:
        pilot.publish(core, binding, article)
        receipt = json.loads(receipt_path.read_bytes())
        pointer = receipt.pop("synthetic_appendix")
        assert receipt == json.loads(original)
        manifest_path = core / pointer["manifest"]
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes)
        assert pilot.digest(manifest_bytes) == pointer["sha256"]
        assert manifest["core"] == binding
        assert manifest["published_at"] == article["published_at"].isoformat()
        assert manifest["available_at"] == article["available_at"].isoformat()
        assert manifest["body_sha256"] == article["body_sha256"]
        assert manifest["files"]["appendix.md"] == pilot.digest(
            (manifest_path.parent / "appendix.md").read_bytes()
        )
    else:
        with pytest.raises(ValueError, match="^material_time$"):
            pilot.publish(core, binding, article)
        assert receipt_path.read_bytes() == original
        assert receipt_path.stat().st_mtime_ns == receipt_mtime
        assert not (core / "appendices").exists()
    assert core_bytes(core) == core_before
