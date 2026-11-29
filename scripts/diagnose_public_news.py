"""Capture one authorized public news response, or replay a retained response offline."""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from datetime import date
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "scripts"))
from diagnostic_runtime import install  # noqa: E402


def _input_identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_nlink, info.st_mode


def _read_replay_input(root, name):
    """Validate original input before copying; never resolve away a reparse root."""
    if name not in {"capture.json", "public-response.bin"} or ".." in root.parts:
        raise ValueError("invalid retained input")
    path = root / name
    root_info = root.lstat()
    before = path.lstat()
    if any(stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024
           for info in (root_info, before)):
        raise ValueError("linked retained input")
    if (not stat.S_ISDIR(root_info.st_mode) or not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1 or before.st_size > 1024 * 1024):
        raise ValueError("invalid retained input")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if (_input_identity(os.fstat(stream.fileno())) != _input_identity(before)
                or _input_identity(root.lstat()) != _input_identity(root_info)):
            raise ValueError("changed retained input")
        data = stream.read(1024 * 1024 + 1)
        if (len(data) > 1024 * 1024
                or _input_identity(os.fstat(stream.fileno())) != _input_identity(before)
                or _input_identity(path.lstat()) != _input_identity(before)
                or _input_identity(root.lstat()) != _input_identity(root_info)):
            raise ValueError("changed retained input")
    return data


def _content_source_passed(source, kind):
    if not isinstance(source, dict) or kind not in {"exact_text", "validated_projection"}:
        return False
    retention, saved = (
        ("retention", "body_saved") if kind == "exact_text" else ("projection", "projection_saved")
    )
    checks = source.get("checks")
    return source.get(saved) is True and isinstance(checks, dict) and all(
        isinstance(checks.get(name), dict) and checks[name].get("status") == "passed"
        for name in ("network", "http", "decode", "sdk", "production", "receipt", retention)
    )


def _acceptance(result, mode, captured=None):
    if result["mode"] == "capture":
        original = result["capture_passed"]
        content = bool(result.get("sdk_frame_sha256")) and (
            original or result["projection_saved"]
        )
        kind = "exact_text" if result["body_saved"] else "validated_projection"
        source_passed = _content_source_passed(result, kind)
    else:
        original = result["acceptance_passed"]
        from tradingagents.news_diagnostic import source_capture_passed

        content = original and result.get("same_adapter_frame_sha256") is True
        source_passed = result.get("replay_kind") == "exact_bytes" and source_capture_passed(captured)
    content = content and source_passed
    goals = {"original-text": original, "news-content": content}
    return {"mode": mode, "passed": goals[mode], "goals": goals, "content_source_passed": source_passed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--ticker", choices=("600895.SH", "600919.SH"), help="explicit replay target")
    parser.add_argument("--transport", choices=("direct",), help="recorded replay transport")
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument(
        "--acceptance-mode", choices=("original-text", "news-content"), default="original-text",
        help="exit-status goal for this capture/replay phase (default: original-text)",
    )
    parser.add_argument("--authorize-one-public-get-and-save", action="store_true")
    args = parser.parse_args()
    if bool(args.replay) == args.authorize_one_public_get_and_save:
        parser.error(
            "choose offline --replay or explicitly authorized one GET with public-response retention"
        )
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        parser.error("use Python -I -S -B")
    if args.replay and (args.ticker is None or args.transport is None):
        parser.error("replay requires --ticker and --transport")
    if not args.replay and (args.ticker is not None or args.transport is not None):
        parser.error("--ticker and --transport apply only to replay")
    if args.replay:
        try:
            start, end = (date.fromisoformat(value) for value in (args.start, args.end))
            if start.isoformat() != args.start or end.isoformat() != args.end or start > end:
                raise ValueError
        except ValueError:
            parser.error("invalid date window; use ordered YYYY-MM-DD dates")

        from personal_full import local_path

        try:
            local_path(args.output.absolute())
            local_path(args.replay.absolute())
        except (ValueError, OSError):
            parser.error("replay requires ordinary local paths")
    root = args.output.resolve()
    if root.exists() or root.is_relative_to(SOURCE):
        parser.error("fresh isolated directory outside source required")
    root.mkdir()
    # Copy only the two named retained public diagnostic files before the worker
    # guard. Never read arbitrary source directories/configuration or credentials.
    captured = None
    if args.replay:
        try:
            receipt = _read_replay_input(args.replay.absolute(), "capture.json")
            captured = json.loads(receipt)
        except (OSError, ValueError, UnicodeError):
            parser.error("invalid capture receipt")
        if not isinstance(captured, dict) or captured.get("contract") != "news-production-diagnostic-v4":
            parser.error("unsupported capture contract")
        if captured.get("ticker") != args.ticker or captured.get("transport") != args.transport:
            parser.error("capture scope does not match replay")
        if captured.get("window") != {"start": args.start, "end": args.end}:
            parser.error("capture window does not match replay")
        if captured.get("body_saved") is not True:
            parser.error("capture has no retained original response bytes")
        try:
            body = _read_replay_input(args.replay.absolute(), "public-response.bin")
        except (OSError, ValueError):
            parser.error("invalid retained response file")
    (root / "reservation.json").write_text(
        json.dumps(
            {
                "live": args.authorize_one_public_get_and_save,
                "acceptance_mode": args.acceptance_mode,
                "physical_request_limit": 1 if not args.replay else 0,
                "redirects": 0,
                "retries": 0,
                "symbol": args.ticker[:6] if args.replay else "600895",
                **({"ticker": args.ticker, "transport": args.transport,
                    "window": {"start": args.start, "end": args.end}} if args.replay else {}),
                "page": 1,
                "page_size": 10,
                "endpoint": "https://search-api-web.eastmoney.com/search/jsonp",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    counts, blocked_network = install(root, SOURCE, offline=bool(args.replay))
    from tradingagents import news_diagnostic

    if args.replay:
        retained = {"capture.json": receipt, news_diagnostic.BODY_NAME: body}
        result = news_diagnostic._replay(
            root, retained.__getitem__, start=args.start, end=args.end, ticker=args.ticker, transport=args.transport,
        )
        if result["acceptance_passed"]:
            with (root / news_diagnostic.BODY_NAME).open("xb") as handle:
                handle.write(body)
    else:
        from curl_cffi import requests

        # Use the SDK's transport, params, fixed timestamp, static headers and
        # Response.text decoding. The diagnostic only tightens timeout/redirects.
        result = news_diagnostic.capture(root, get=requests.get, start=args.start, end=args.end)
    result["guard_counts"] = counts
    result["blocked_network"] = blocked_network
    result["acceptance"] = _acceptance(result, args.acceptance_mode, captured)
    (root / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({
        "stage": result["stage"], "body_saved": result["body_saved"],
        "capture_passed": result["capture_passed"],
        "acceptance_passed": result["acceptance_passed"], "checks": result["checks"],
        "projection_saved": result["projection_saved"],
        "projection_replay_passed": result["projection_replay_passed"],
        "replay_kind": result.get("replay_kind"),
        **({"callback_matches": result.get("callback_matches")} if args.replay else {}),
        "acceptance": result["acceptance"],
    }))
    return 0 if result["acceptance"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
