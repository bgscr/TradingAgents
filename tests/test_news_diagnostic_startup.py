"""Installed production parser and actual isolated CLI, synthetic input only."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.diagnostic_runtime import safe_environment
from tests.test_news_diagnostic import synthetic_get

SOURCE = Path(__file__).resolve().parents[1]


def _run_cli(tmp_path, flags, replay, ticker="600895.SH", *, start="2026-10-05", end="2026-10-12"):
    # Negative cases lacking -B must not write bytecode into the source/runtime.
    cache_flags = [] if "-B" in flags else ["-X", f"pycache_prefix={tmp_path / 'bytecode'}"]
    return subprocess.run(
        [sys.executable, *flags, *cache_flags,
         str(SOURCE / "scripts/diagnose_public_news.py"),
         "--output", str(tmp_path / "output"), "--replay", str(replay),
         "--start", start, "--end", end, "--ticker", ticker, "--transport", "direct"],
        cwd=tmp_path, env=safe_environment(tmp_path), capture_output=True, text=True,
        timeout=60, check=False,
    )


@pytest.mark.parametrize("flags", [[], ["-S", "-B"], ["-I", "-B"], ["-I", "-S"]],
                         ids=["ordinary", "missing-I", "missing-S", "missing-B"])
def test_real_cli_requires_isolated_startup_before_output(tmp_path, flags):
    result = _run_cli(tmp_path, flags, tmp_path / "missing-input")
    assert result.returncode == 2
    assert "use Python -I -S -B" in result.stderr
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("ticker,callback_matches", [
    ("600895.SH", True), ("600919.SH", True), ("600919.SH", False),
])
def test_real_isolated_cli_replays_current_parser_with_offline_guard(tmp_path, ticker, callback_matches):
    from tradingagents import news_diagnostic as diagnostic

    source = tmp_path / "input"
    source.mkdir()
    synthetic = synthetic_get(symbol=ticker[:6])

    def get(url, *, params, **kwargs):
        response = synthetic(url, params=params, **kwargs)
        if not callback_matches:
            response.content = response.content.replace(params["cb"].encode(), b"syntheticOtherCallback", 1)
        response.content = b"\xef\xbb\xbf \r\n" + response.content + b"; \r\n"
        return response

    captured = diagnostic.capture(source, transport="direct", ticker=ticker, get=get, start="2026-10-05", end="2026-10-12",
    )
    assert captured["capture_passed"]
    receipt = (source / "capture.json").read_bytes()
    original = (source / "public-response.bin").read_bytes()
    result = _run_cli(tmp_path, ["-I", "-S", "-B"], source, ticker=ticker)
    assert result.returncode == 0, result.stderr
    replay = json.loads((tmp_path / "output/result.json").read_text(encoding="utf-8"))
    summary = json.loads(result.stdout)
    assert summary["callback_matches"] is callback_matches
    assert replay["callback_matches"] is callback_matches
    assert "syntheticOtherCallback" not in result.stdout
    assert replay["acceptance_passed"]
    assert replay["ticker"] == ticker and replay["same_ticker"]
    assert replay["same_source_bindings"] and replay["same_adapter_frame_sha256"] and replay["same_artifact_sha256"]
    assert replay["guard_counts"]["credentials"] == 0
    assert replay["guard_counts"]["outside_write"] == 0
    assert replay["guard_counts"]["subprocess"] == 0
    # urllib3 may probe local IPv6 support on import; the real guard rejects it.
    assert all(event == {"event": "socket.bind", "module": "connection.py", "function": "_has_ipv6"}
               for event in replay["blocked_network"])
    reservation = json.loads((tmp_path / "output/reservation.json").read_text())
    assert reservation["physical_request_limit"] == 0
    assert reservation["live"] is False
    assert reservation["ticker"] == ticker
    assert reservation["symbol"] == ticker[:6]
    assert reservation["window"] == {"start": "2026-10-05", "end": "2026-10-12"}
    assert (source / "capture.json").read_bytes() == receipt
    assert (source / "public-response.bin").read_bytes() == original
    assert (tmp_path / "output/public-response.bin").read_bytes() == original


def test_installed_parser_does_not_accept_discarded_metadata_projection(tmp_path):
    from tradingagents import news_diagnostic as diagnostic

    result = diagnostic.capture(tmp_path, transport="direct", ticker="600895.SH", get=synthetic_get(extra={"message": "synthetic metadata"}),
        start="2026-10-05", end="2026-10-12",
    )
    assert result["source_bindings"] == diagnostic._source_bindings()
    assert result["checks"]["retention"]["reason"] == "unknown_envelope_fields"
    assert result["checks"]["parser"]["status"] == "not_started"
    assert result["checks"]["production"]["status"] == "failed"
    assert not result.get("artifact_sha256")
    assert not result["body_saved"] and not result["capture_passed"]
    assert not result["projection_saved"]
    assert not (tmp_path / "public-projection.txt").exists()
    assert not diagnostic.replay(tmp_path, transport="direct", ticker="600895.SH", start="2026-10-05", end="2026-10-12")["acceptance_passed"]


@pytest.mark.parametrize("change", ["ticker", "transport", "window", "body", "response_sha256", "projection"])
def test_offline_cli_rejects_wrong_scope_or_bytes(tmp_path, change):
    from tradingagents import news_diagnostic as diagnostic

    source = tmp_path / "input"
    source.mkdir()
    captured = diagnostic.capture(
        source, ticker="600895.SH", transport="direct", start="2026-10-05", end="2026-10-12",
        get=synthetic_get(symbol="600895"),
    )
    assert captured["capture_passed"]
    if change == "body":
        with (source / "public-response.bin").open("ab") as handle:
            handle.write(b" ")
    elif change != "ticker":
        if change == "window":
            captured["window"]["start"] = "2026-10-06"
        elif change == "response_sha256":
            captured["response_sha256"] = "0" * 64
        elif change == "transport":
            captured["transport"] = "other"
        else:
            captured.update(body_saved=False, projection_saved=True)
        (source / "capture.json").write_text(json.dumps(captured), encoding="utf-8")
    original = (source / "public-response.bin").read_bytes()
    ticker = "600919.SH" if change == "ticker" else "600895.SH"
    result = _run_cli(tmp_path, ["-I", "-S", "-B"], source, ticker=ticker)
    if change in {"body", "response_sha256"}:
        assert result.returncode == 1
        replay = json.loads((tmp_path / "output/result.json").read_bytes())
        assert replay["checks"]["replay"]["reason"] == "retained_body_digest_mismatch"
        assert not replay["acceptance"]["passed"]
    else:
        assert result.returncode == 2
    assert not (tmp_path / "output/public-response.bin").exists()
    assert not (tmp_path / "output/capture.json").exists()
    assert (source / "public-response.bin").read_bytes() == original


@pytest.mark.parametrize(("start", "end"), [
    ("2026-02-30", "2026-03-02"),
    ("2026-10-05", "20261012"),
    ("2026-10-12", "2026-10-05"),
], ids=["impossible-date", "noncanonical-end", "reversed"])
def test_invalid_replay_window_leaves_no_output(tmp_path, start, end):
    from tradingagents import news_diagnostic as diagnostic

    source = tmp_path / "input"
    source.mkdir()
    captured = diagnostic.capture(
        source, ticker="600895.SH", transport="direct", start="2026-10-05", end="2026-10-12",
        get=synthetic_get(symbol="600895"),
    )
    assert captured["capture_passed"]
    captured["window"] = {"start": start, "end": end}
    receipt = json.dumps(captured).encode("utf-8")
    (source / "capture.json").write_bytes(receipt)
    body = (source / "public-response.bin").read_bytes()

    result = _run_cli(tmp_path, ["-I", "-S", "-B"], source, start=start, end=end)
    assert result.returncode == 2
    assert "invalid date window" in result.stderr
    assert not (tmp_path / "output").exists()
    assert (source / "capture.json").read_bytes() == receipt
    assert (source / "public-response.bin").read_bytes() == body
