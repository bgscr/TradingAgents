"""Pure scope checks shared by ordinary capture and exact-byte replay."""

from pathlib import Path

import pytest

from scripts.news_diagnostic_arguments import parse_arguments


def arguments(mode, ticker="600895.SH", transport="direct", start="2026-10-05", end="2026-10-12"):
    values = ["--output", "new-output", "--start", start, "--end", end]
    if ticker is not None:
        values.extend(["--ticker", ticker])
    if transport is not None:
        values.extend(["--transport", transport])
    return values + mode


CAPTURE = ["--authorize-one-public-get-and-save"]
REPLAY = ["--replay", "retained"]


@pytest.mark.parametrize("mode", [CAPTURE, REPLAY])
@pytest.mark.parametrize("ticker", ["600895.SH", "600919.SH"])
@pytest.mark.parametrize("end", ["2026-10-05", "2026-10-12"])
def test_explicit_scope(mode, ticker, end):
    _, args = parse_arguments(arguments(mode, ticker=ticker, end=end))
    assert (args.ticker, args.transport, args.start, args.end) == (
        ticker, "direct", "2026-10-05", end,
    )
    assert args.replay == (Path("retained") if mode == REPLAY else None)
    assert args.authorize_one_public_get_and_save is (mode == CAPTURE)
    assert args.acceptance_mode == "original-text"


@pytest.mark.parametrize("mode", [CAPTURE, REPLAY])
@pytest.mark.parametrize("fields", [
    {"ticker": None}, {"transport": None}, {"ticker": "601328.SH"},
    {"ticker": "600919"}, {"transport": "proxy"},
    {"start": "20261005"}, {"end": "2026-02-30"}, {"start": "2026-10-13"},
])
def test_missing_or_invalid_scope(mode, fields):
    with pytest.raises(SystemExit) as exc:
        parse_arguments(arguments(mode, **fields))
    assert exc.value.code == 2


@pytest.mark.parametrize("mode", [[], CAPTURE + REPLAY])
def test_exactly_one_mode(mode):
    with pytest.raises(SystemExit) as exc:
        parse_arguments(arguments(mode))
    assert exc.value.code == 2
