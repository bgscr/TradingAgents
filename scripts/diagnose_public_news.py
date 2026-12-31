"""Capture one authorized public news response, or replay a retained response offline."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "scripts"))
from diagnostic_runtime import install  # noqa: E402
from news_diagnostic_arguments import parse_arguments  # noqa: E402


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


def _content_source_passed(source):
    """Require a successful v4 capture with exact bytes and adapter evidence."""
    from tradingagents.news_diagnostic import source_capture_passed

    if not source_capture_passed(source) or source.get("mode") != "capture":
        return False
    if source.get("capture_passed") is not True or source.get("projection_saved") is not False:
        return False
    if source.get("qualification_authority") is not False:
        return False
    for field in ("response_sha256", "request_fingerprint", "artifact_sha256", "adapter_frame_sha256"):
        digest = source.get(field)
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            return False
    return source.get("saved_body_sha256") == source["response_sha256"]


def _acceptance(result, mode, captured=None):
    if result.get("mode") == "capture":
        original = result.get("capture_passed") is True
        source_passed = _content_source_passed(result)
        content = original and source_passed
    elif result.get("mode") == "replay":
        original = result.get("acceptance_passed") is True
        source_passed = result.get("replay_kind") == "exact_bytes" and _content_source_passed(captured)
        content = original and source_passed and result.get("same_adapter_frame_sha256") is True
    else:
        original = source_passed = content = False
    goals = {"original-text": original, "news-content": content}
    return {"mode": mode, "passed": goals[mode], "goals": goals, "content_source_passed": source_passed}


def main():
    parser, args = parse_arguments(description=__doc__)
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        parser.error("use Python -I -S -B")
    if args.replay:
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
                "symbol": args.ticker[:6],
                "ticker": args.ticker,
                "transport": args.transport,
                "window": {"start": args.start, "end": args.end},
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

        result = news_diagnostic.capture(
            root, get=requests.get, start=args.start, end=args.end,
            ticker=args.ticker, transport=args.transport,
        )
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
