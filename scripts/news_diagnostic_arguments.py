"""Argument validation shared by the ordinary news capture and replay modes."""

import argparse
from datetime import date
from pathlib import Path


def parse_arguments(argv=None, *, description=None):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--ticker", required=True, choices=("600895.SH", "600919.SH"))
    parser.add_argument("--transport", required=True, choices=("direct",))
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument(
        "--acceptance-mode", choices=("original-text", "news-content"), default="original-text",
        help="exit-status goal for this capture/replay phase (default: original-text)",
    )
    parser.add_argument("--authorize-one-public-get-and-save", action="store_true")
    args = parser.parse_args(argv)
    if bool(args.replay) == args.authorize_one_public_get_and_save:
        parser.error(
            "choose offline --replay or explicitly authorized one GET with public-response retention"
        )
    try:
        start, end = (date.fromisoformat(value) for value in (args.start, args.end))
        if start.isoformat() != args.start or end.isoformat() != args.end or start > end:
            raise ValueError
    except ValueError:
        parser.error("invalid date window; use ordered YYYY-MM-DD dates")

    return parser, args
