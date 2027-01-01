"""Synthetic inputs, CLI harness and bounded v4 receipt metadata."""

import hashlib
import json
import sys
from types import SimpleNamespace


def synthetic_get(*, extra=None, dates=None, mutate=None, symbol=None):
    """Code-defined public fixture, never a reconstruction of a live response."""
    def get(url, *, params, **kwargs):
        rows = [
            {
                "date": date,
                "mediaName": "Synthetic public fixture",
                "code": "202610100000",
                "title": f"{symbol} Synthetic title" if symbol else "Synthetic title",
                "content": "Synthetic content",
            }
            for date in (
                dates if dates is not None else
                ("2026-10-01 12:00:00", "2026-10-10 12:00:00", "invalid-date")
            )
        ]
        value = {"result": {"cmsArticleWebOld": rows}, **(extra or {})}
        if mutate:
            mutate(value)
        text = params["cb"] + "(" + json.dumps(value) + ")"
        return SimpleNamespace(status_code=200, text=text, content=text.encode(), headers={}, close=lambda: None)
    return get


def test_structure_summary_is_bounded_and_never_copies_unknown_names_or_values(tmp_path):
    from tradingagents import news_diagnostic as diagnostic

    unknown = {f"PRIVATE-NAME-{i}": {"token": "PRIVATE-VALUE"} for i in range(99)}
    get = synthetic_get(
        symbol="600895", extra={"message": "PRIVATE-VALUE", **unknown},
        mutate=lambda payload: payload["result"].update(unknown),
    )
    result = diagnostic.capture(
        tmp_path, get=get, ticker="600895.SH", transport="direct",
        start="2026-10-05", end="2026-10-12",
    )
    assert result["request_count"] == 1
    assert result["stage"] == "retention"
    assert result["checks"]["retention"]["reason"] == "unknown_envelope_fields"
    assert result["checks"]["parser"]["status"] == "not_started"
    assert result["body_saved"] is result["projection_saved"] is result["capture_passed"] is False
    assert not (tmp_path / "public-response.bin").exists()
    assert not (tmp_path / "public-projection.txt").exists()

    receipt = (tmp_path / "capture.json").read_text(encoding="utf-8")
    assert "PRIVATE-NAME" not in receipt
    assert "PRIVATE-VALUE" not in receipt
    structure = json.loads(receipt)["structure"]
    assert structure == result["structure"]
    assert any(field.get("name") == "message" and field["type"] == "string"
               for field in structure["envelope"]["fields"])
    digest = hashlib.sha256(b"PRIVATE-NAME-0").hexdigest()
    for scope, count in (("envelope", 101), ("result", 100)):
        summary = structure[scope]
        assert summary["field_count"] == count
        assert len(summary["fields"]) == 32
        assert summary["truncated"] is True
        assert any(field.get("name_sha256") == digest and field["type"] == "object"
                   for field in summary["fields"])


def _news_cli(monkeypatch, output, *, replay=None, mode=None):
    from scripts import diagnose_public_news as cli

    args = ["diagnose_public_news.py", "--output", str(output),
            "--ticker", "600895.SH", "--transport", "direct",
            "--start", "2026-10-05", "--end", "2026-10-12"]
    args += ["--replay", str(replay)] if replay else ["--authorize-one-public-get-and-save"]
    if mode is not None:
        args += ["--acceptance-mode", mode]
    # Acceptance logic is a unit seam: control only this module's view of the
    # runtime. Real interpreter flags/guard are tested in a separate subprocess.
    with monkeypatch.context() as patch:
        patch.setattr(cli, "sys", SimpleNamespace(
            flags=SimpleNamespace(isolated=1, no_site=1), dont_write_bytecode=True,
        ))
        patch.setattr(cli, "install", lambda *a, **k: ({}, []))
        patch.setattr(sys, "argv", args)
        code = cli.main()
    result = json.loads((output / "result.json").read_text(encoding="utf-8"))
    # Both capture and replay must publish the guard results supplied by install().
    assert result["guard_counts"] == {}
    assert result["blocked_network"] == []
    return code, result
