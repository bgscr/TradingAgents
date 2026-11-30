"""Windows end-to-end Personal Full evidence tests with synthetic provider/model transports."""

import json
import os
import shutil
import subprocess
import venv
from hashlib import sha256
from itertools import count
from pathlib import Path

import pytest


def original(identifier, *, issuer=True, meeting="2024-03-12"):
    publisher = "issuer:600895.SH" if issuer else "sse"
    body = f"证券代码：600895。合成公告，{publisher} 披露 2024年年度股东大会会议日期：{meeting}。"
    return {
        "ticker": "600895.SH",
        "kind": "announcement",
        "publisher": publisher,
        "document_id": identifier,
        "url": f"https://www.sse.com.cn/disclosure/notice/{identifier}.pdf",
        "published_at": "2024-02-28T09:00:00+08:00",
        "available_at": "2024-02-28T09:01:00+08:00",
        "retrieved_at": "2024-02-28T09:02:00+08:00",
        "body": body,
        "body_sha256": sha256(body.encode()).hexdigest(),
        "comparison": {"event": "agm-2024", "metric": "meeting_date", "value": meeting},
    }


def write_inputs(project, documents, *, replay):
    packet = {
        "contract": "myagentsearch-replay.v1",
        "revision": "bd64360044bdbca6f2a16c2aa30c71ba810a7ef4",
        "ticker": "600895.SH",
        "session": "2024-02-29",
        "candidates": list(documents),
        "originals": documents,
    }
    root = project / "reports/personal"
    directory = root / ".supplement-replay"
    if not replay:
        directory = root / ".supplement-originals"
        feed = {k: v for k, v in packet.items() if k != "originals"}
        feed.update(
            contract="myagentsearch-candidates.v1",
            start="2024-02-22T00:00:00+08:00",
            cutoff="2024-02-29T15:00:00+08:00",
        )
        target = root / ".myagentsearch/600895.SH/2024-02-29/candidates.json"
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps(feed), encoding="utf8")
        packet = {k: packet[k] for k in ("ticker", "session", "originals")}
        packet["contract"] = "personal-reviewed-originals.v1"
    raw = json.dumps(packet, ensure_ascii=False).encode()
    pin = sha256(raw).hexdigest()
    directory.mkdir(exist_ok=True, parents=True)
    (directory / (pin + ".json")).write_bytes(raw)
    return pin


def snapshot(folder):
    return {
        p.relative_to(folder).as_posix(): sha256(p.read_bytes()).hexdigest()
        for p in (folder / "report").rglob("*")
        if p.is_file()
    }


@pytest.fixture
def windows_full_launcher(tmp_path_factory):
    if os.name != "nt":
        pytest.skip("requires the actual Windows launcher")
    # Leave room for content-addressed report and authority paths on legacy Windows hosts.
    tmp_path = tmp_path_factory.mktemp("ev")
    pwsh = shutil.which("pwsh")
    assert pwsh, "PowerShell 7 required"
    source = Path(__file__).resolve().parents[1]
    runs = count()
    runtime = tmp_path / "fixture-interpreter"
    venv.EnvBuilder(with_pip=False).create(runtime)
    site = runtime / "Lib/site-packages"
    deps = Path(pytest.__file__).resolve().parent.parent
    trace = tmp_path / "synthetic-transports.txt"
    baseline = tmp_path / "sealed-core.json"
    hook = f"""
import os, sys, socket
def offline(*args, **kwargs):
    raise AssertionError("unexpected network")
socket.getaddrinfo = socket.socket.connect = socket.socket.connect_ex = offline
try:
    assert sys.prefix == {str(runtime)!r}
    sys.path[:0] = [{str(source)!r}, {str(deps)!r}]
    import json, pytest
    from pathlib import Path
    from scripts import personal_graph, personal_supplement
    from tests.test_personal_supplement_cli import snapshot
    from tests.test_personal_deepseek_policy import install_personal_deepseek_wire
    patches = pytest.MonkeyPatch()
    observation_path = os.environ.get("FIXTURE_OBSERVATION_PATH")
    observations = {{}}
    configured_maximum = os.environ.get("FIXTURE_SESSION_MAX_CALLS")
    if configured_maximum is not None:
        from tradingagents import default_config
        patches.setitem(default_config.DEFAULT_CONFIG, "analysis_max_calls", int(configured_maximum))
    fixture_symbol = os.environ.get("FIXTURE_TICKER", "600895.SH").replace(".SH", ".SS")
    assert fixture_symbol in {{"600895.SS", "600919.SS"}}
    if fixture_symbol == "600919.SS":
        from tests.test_personal_bank_announcement_pair import observe_bank_statements
        observe_bank_statements(patches, Path({str(trace)!r}))
    probe = None
    scenario = "synthesis_low_risk"
    if os.environ.get("FIXTURE_ANALYSIS_NEWS"):
        from tests.test_personal_preanalysis import observed_news
        probe = observed_news
        if os.environ["FIXTURE_ANALYSIS_NEWS"] != "ordinary-finalizer":
            scenario = "unavailable_news"
    if os.environ.get("FIXTURE_ANALYSIS_STALL"):
        from scripts import personal_analysis_news
        def stall(*args):
            import time
            time.sleep(1.5)
            return {{"status": "missing"}}, ""
        patches.setattr(personal_analysis_news, "_read", stall)
    reply = os.environ.get("FIXTURE_NEWS_REPLY", "valid")
    if observation_path:
        from tradingagents.agents.analysts import news_analyst
        from tradingagents.analysis_budget import active_budget
        from scripts import personal_observations
        shortcut = news_analyst.finalize_observed_unavailable_news
        supplement = personal_observations.supplement
        def observe_shortcut(*args, **kwargs):
            budget = active_budget()
            before = budget.receipt()["admitted_attempts"]
            result = shortcut(*args, **kwargs)
            if result is not None:
                observations["shortcut"] = {{
                    "before": before, "after": budget.receipt()["admitted_attempts"], "max_calls": budget.max_calls,
                }}
            return result
        patches.setattr(news_analyst, "finalize_observed_unavailable_news", observe_shortcut)
        def observe_supplement(config, binding, ticker, day, receipt, *args, **kwargs):
            observations["graph_attempts"] = receipt["admitted_attempts"]
            return supplement(config, binding, ticker, day, receipt, *args, **kwargs)
        patches.setattr(personal_observations, "supplement", observe_supplement)
    requests = install_personal_deepseek_wire(
        patches, Path({str(trace)!r}), scenario, news_probe=probe, news_reply=reply, ticker=fixture_symbol
    )
    run = personal_graph.run
    def capture(config, ticker, day, output_root, started, **kwargs):
        if observation_path:
            preparation = kwargs["preparation"]
            observations["prepared"] = sum(preparation.counts.values())
            observations["session_max"] = preparation.maximum
        receipt = run(config, ticker, day, output_root, started, **kwargs)
        if observation_path:
            observations["model_stages"] = [(row["node"], row["phase"]) for row in requests]
            Path(observation_path).write_text(
                json.dumps(observations, ensure_ascii=False, sort_keys=True), encoding="utf8"
            )
        folder = output_root / receipt["run_id"]
        assert json.loads((folder / "status.json").read_bytes()) == receipt
        Path({str(baseline)!r}).write_text(json.dumps([receipt, snapshot(folder)]), encoding="utf8")
        return receipt
    personal_graph.run = capture
    if os.environ.get("FIXTURE_DISCOVERY") == "timeout":
        def timeout(*args):
            raise TimeoutError("synthetic private transport detail")
        personal_supplement.discover = timeout
except BaseException:
    os._exit(71)
"""
    (site / "evidence_test_hook.py").write_text(hook, encoding="utf8")
    (site / "evidence-test-only.pth").write_text("import evidence_test_hook\n", encoding="ascii")
    home = tmp_path / "home"
    home.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "COMSPEC",
            "PATHEXT",
            "PATH",
            "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE",
        }
    }
    env.update(
        USERPROFILE=str(home),
        HOME=str(home),
        VIRTUAL_ENV=str(runtime),
        PYTHON_DOTENV_DISABLED="1",
        TUSHARE_TOKEN="synthetic-example",
        DEEPSEEK_API_KEY="synthetic-example",
    )

    def launch(
        *flags,
        documents=None,
        replay=False,
        ticker="600895.SH",
        check_only=False,
        prepare=None,
        return_report=False,
        return_audit=False,
        session_max_calls=None,
        return_observation=False,
    ):
        # Each synthetic feed starts at the same clock time. Give each launch an empty store.
        project = tmp_path / str(next(runs))
        assert ticker in {"600895.SH", "600919.SH"}
        (project / "scripts").mkdir(parents=True)
        for name in ("start_personal_research.ps1", "scripts/personal_full.py"):
            shutil.copyfile(source / name, project / name)
        if documents is not None:
            pin = write_inputs(project, documents, replay=replay)
            flags += ("-SupplementReplaySha256" if replay else "-SupplementOriginalsSha256", pin)
        if prepare is not None:
            flags += prepare(project)
        fixture_env = {
            **env,
            "TRADINGAGENTS_PROJECT_ROOT": str(project),
            "FIXTURE_TICKER": ticker,
        }
        observation = project / "budget-observations.json"
        if session_max_calls is not None:
            assert type(session_max_calls) is int and 1 <= session_max_calls <= 60
            fixture_env["FIXTURE_SESSION_MAX_CALLS"] = str(session_max_calls)
        if return_observation:
            fixture_env["FIXTURE_OBSERVATION_PATH"] = str(observation)
        proc = subprocess.run(
            [
                pwsh,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(project / "start_personal_research.ps1"),
                "-Ticker",
                ticker,
                "-CheckOnly" if check_only else "-Run",
                "-TusharePoints",
                "2000",
                *flags,
            ],
            cwd=project,
            env=fixture_env,
            capture_output=True,
            timeout=180,
        )
        assert proc.stdout, (proc.returncode, proc.stderr[-300:])
        receipt = json.loads(proc.stdout)
        if check_only:
            return proc.returncode, receipt
        folder = project / "reports/personal" / receipt["run_id"]
        sealed, checksums = json.loads(baseline.read_text(encoding="utf8"))
        assert sealed == {k: v for k, v in receipt.items() if k != "supplement_evidence"}
        assert snapshot(folder) == checksums
        assert json.loads((folder / "status.json").read_bytes()) == receipt
        if return_observation:
            observation_value = json.loads(observation.read_bytes())
            report = (
                (folder / receipt["report_relative_path"]).read_text(encoding="utf8")
                if receipt.get("report_written") else None
            )
            audit_path = folder / "report/decision-audit.json"
            audit = json.loads(audit_path.read_bytes()) if audit_path.is_file() else None
            return proc.returncode, receipt, report, audit, observation_value
        assert receipt.get("report_written"), (
            receipt.get("stage"),
            receipt.get("failure_diagnostics"),
        )
        assert proc.returncode == (0 if receipt["outcome"] == "trading_decision" else 3)
        if return_report:
            audit = json.loads((folder / "report/decision-audit.json").read_bytes())
            return receipt, (folder / receipt["report_relative_path"]).read_text(encoding="utf8"), (
                audit if return_audit else audit["trading_decision"]
            )
        pointer = receipt.get("supplement_evidence")
        if pointer is None:
            assert not (folder / "appendices").exists()
            return None
        raw = (folder / pointer["path"]).read_bytes()
        assert sha256(raw).hexdigest() == pointer["sha256"]
        appendix = json.loads(raw)
        assert appendix["external_requests"] == 0 and appendix["status"] == pointer["status"]
        assert appendix["core"]["report_sha256"] == checksums[receipt["report_relative_path"]]
        assert (folder / pointer["text_path"]).is_file()
        return appendix

    return launch, env, trace


def test_windows_full_evidence(windows_full_launcher):
    launch, env, trace = windows_full_launcher
    code, stopped = launch("-SupplementEvidence", check_only=True)
    assert code == 2 and "supplement_evidence" not in stopped and not trace.exists()
    assert launch() is None
    issuer = original("issuer")
    enabled = launch("-SupplementEvidence", documents={"issuer": issuer})
    assert enabled["mode"] == "candidate_file"
    assert enabled["status"] == "verified" and enabled["documents"][0]["excerpt"] == issuer["body"]

    docs = {
        "issuer": issuer,
        "reprint": {**issuer, "url": "https://static.cninfo.com.cn/finalpage/2024-02-28/copy.PDF"},
        "exchange": original("exchange", issuer=False, meeting="2024-03-13"),
        "wrong": {**issuer, "ticker": "000001.SZ"},
        "stale": {**issuer, "published_at": "2024-02-05T09:00:00+08:00"},
        "late": {**issuer, "available_at": "2024-02-29T15:00:01+08:00"},
    }
    appendix = launch("-SupplementEvidence", documents=docs, replay=True)
    assert appendix["mode"] == "reviewed_replay"
    assert appendix["status"] == "conflict"
    assert len(appendix["documents"]) == 2 and len(appendix["comparisons"]) == 1
    assert sum(len(d["related_captures"]) for d in appendix["documents"]) == 1
    assert (
        appendix["comparisons"][0]["independent"]
        and appendix["comparisons"][0]["status"] == "conflict"
    )
    assert {d["candidate"]: d["reason"] for d in appendix["rejected"]} == {
        "wrong": "security",
        "stale": "outside_window",
        "late": "outside_window",
    }
    env["FIXTURE_DISCOVERY"] = "timeout"
    assert launch("-SupplementEvidence")["status"] == "timeout"
    assert launch("-SupplementEvidence", "-SkipNews") is None
    assert launch("-SupplementEvidence", "-Basic") is None
