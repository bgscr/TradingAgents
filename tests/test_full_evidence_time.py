"""Synthetic reviewed bulletins and admitted in-memory projections."""
import json
import sys
from hashlib import sha256
from threading import Event
from unittest.mock import Mock

import pytest

from tradingagents.full_publication import _source_verified, collect
from tradingagents.scoped_bulletin import URL, ReviewedBulletin

SOURCE = "stock_info_global_em"
TICKER = "SYNTH"
CUTOFF = "2026-01-08"
OBSERVED = "2026-01-08T10:00:00+08:00"
SHOWN = "2026-01-08T09:00:00+08:00"


def bulletin(*times, observed=OBSERVED, title="match", **overrides):
    rows = [{"title": title, "showTime": t} for t in times]
    raw = json.dumps({"data": {"fastNewsList": rows}}).encode()
    proof = {
        "url": URL, "method": "GET", "http_status": 200, "redirected": False,
        "ticker": TICKER, "sha256": sha256(raw).hexdigest(), "observed_at": observed,
        "profile_terms": ["match"], "profile_as_of": CUTOFF, **overrides,
    }
    return ReviewedBulletin(raw, proof)


def projection(published, *, admitted=True):
    def read(ticker, cutoff, cancel, admit):
        if admitted:
            admit()
        return [{"ticker": ticker, "date": "2026-01-06", "published_at": published, "text": "row"}]

    return read


def check(owner, status):
    budget = Mock()
    budget.admit.return_value = 1
    item = collect({SOURCE: owner}, budget, TICKER, CUTOFF, Event())[SOURCE]
    assert item["status"] == status
    assert _source_verified(SOURCE, item) is (status == "available")
    if status != "available":
        assert item["rows"] == []
    return item["rows"]


@pytest.mark.parametrize("stamp", [
    "2026-01-08T09:00:00+07:60", "2026-01-08T09:00:00+0760",
    "2026-01-07T20:00:00-04:60", "2026-01-07T20:00:00-0460",
    "2026-01-08T09:00:00+07:59:60", "2026-01-08T09:00:00+075960",
    "2026-01-08T09:00:00+07:59:59.0000001", "2026-01-08T09:00:00+24:00",
    "2026-01-08T10:00:00.0000001+08:00", "2026-01-08T02:00:00,0000001Z",
    "20260108T090000+0760", "2026-W02-4T09:00:00+07:59:60",
    "20260108T100000.0000001+0800", "2026W024T100000+080000,0000001",
    "2026-01-08T09:00:00", "2026-01-08T09:00:00+08:00junk",
])
def test_invalid_time_never_verifies(stamp):
    check(bulletin(stamp), "unavailable")
    check(bulletin("2026-01-07T23:00:00+08:00", observed=stamp), "unavailable")
    check(projection(stamp), "unavailable")


@pytest.mark.parametrize("stamp", [
    OBSERVED, "2026-01-08T02:00:00Z", "2026-01-08T07:30:00+0530",
    "2026-01-07T21:00:00-05:00", "2026-01-07T21:00:00-0500",
    "2026-01-08T10:00:00+08:00:00.000001", "2026-01-08T10:00:00+08:00:00.123456000",
    "2026-01-08T09:59:59.123456000+08:00", "2026-01-08T10:00:00+08:00:01",
])
def test_exact_offsets_and_shanghai_day(stamp):
    assert check(bulletin(stamp), "available")[0]["date"] == CUTOFF
    check(bulletin(SHOWN, observed=stamp), "available")
    assert check(projection(stamp), "available")[0]["published_at"] == stamp


@pytest.mark.skipif(sys.version_info < (3, 11), reason="Extended ISO support in fromisoformat")
@pytest.mark.parametrize("stamp", [
    "20260108T100000+08:00", "2026-W02-4T02:00:00Z",
    "2026W024T073000+0530", "2026-01-07T20:59:59-050000,125000",
])
def test_native_iso_forms(stamp):
    check(bulletin(stamp), "available")
    check(bulletin(SHOWN, observed=stamp), "available")
    check(projection(stamp), "available")


def test_fractional_offsets_preserve_the_observation_boundary():
    check(bulletin("2026-01-08T02:00:00-00:00:00.000001"), "unavailable")
    check(bulletin("2026-01-08T02:00:00.000001+00:00:00.000001"), "available")


def test_reviewed_capture_and_display_limits():
    check(bulletin(SHOWN, ticker="OTHER"), "unavailable")
    check(bulletin(SHOWN, sha256="0" * 64), "unavailable")
    check(bulletin(SHOWN, url="wrong"), "unavailable")
    check(bulletin(SHOWN, title="other"), "empty")
    check(bulletin("2026-01-08T02:00:00.000001Z"), "unavailable")
    check(bulletin(SHOWN, observed="2026-01-08T16:00:00Z"), "unavailable")
    previous = check(bulletin("2026-01-07T15:59:59Z"), "available")
    assert previous[0]["date"] == "2026-01-07"
    invalid = "2026-01-08T09:00:00+07:60"
    check(bulletin(SHOWN, SHOWN, SHOWN, invalid), "unavailable")
    assert len(check(bulletin(*([SHOWN] * 30), invalid), "available")) == 3


def test_projection_preserves_admission_and_inclusive_historical_window():
    check(projection(SHOWN, admitted=False), "unavailable")
    check(projection("2026-01-05T15:59:59Z"), "empty")
    check(projection("2026-01-05T16:00:00Z"), "available")
    check(projection("2026-01-07T12:00:00Z"), "available")
    check(projection("2026-01-08T16:00:00Z"), "empty")
