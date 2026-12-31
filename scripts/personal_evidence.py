"""Validate reviewed original-text captures for the detached Personal Full appendix."""

import re
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from itertools import combinations
from zoneinfo import ZoneInfo

REVISION = "bd64360044bdbca6f2a16c2aa30c71ba810a7ef4"
MAX_CANDIDATES = 12
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", re.ASCII)
# datetime.fromisoformat silently carries overflowed offset minutes into the hour.
TIME = re.compile(
    r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?"
    r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
    re.ASCII,
)
# Exact HTTPS origins and paths. Display references only, never fetch these URLs.
SOURCE = re.compile(
    r"https://(?:(?P<sse>www\.sse\.com\.cn)/disclosure/"
    r"|(?P<szse>www\.szse\.cn)/disclosure/|(?P<cninfo>static\.cninfo\.com\.cn)/finalpage/)"
    r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:pdf|PDF|html|htm)"
)
FIELDS = {
    "ticker",
    "kind",
    "publisher",
    "document_id",
    "url",
    "published_at",
    "available_at",
    "retrieved_at",
    "body",
    "body_sha256",
    "comparison",
}


class InvalidEvidence(ValueError):
    """Contains only a fixed reason code from this module."""


def digest(raw):
    return sha256(raw).hexdigest()


def symbol(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{6}\.(SH|SS|SZ)", value):
        return value.replace(".SS", ".SH")
    raise InvalidEvidence("security")


def window(session):
    day = date.fromisoformat(session)
    zone = ZoneInfo("Asia/Shanghai")
    return datetime.combine(day - timedelta(days=7), time.min, zone), datetime.combine(
        day, time(15), zone
    )


def timestamp(value):
    if not isinstance(value, str) or not TIME.fullmatch(value) or value.endswith("-00:00"):
        raise InvalidEvidence("imprecise_time")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise InvalidEvidence("imprecise_time") from None


def checked_comparison(claim, body):
    if claim is None:
        return None
    if not isinstance(claim, dict) or set(claim) != {"event", "metric", "value"}:
        raise InvalidEvidence("comparison")
    value = claim["value"]
    if not (
        claim["metric"] == "meeting_date"
        and isinstance(claim["event"], str)
        and re.fullmatch(r"agm-[0-9]{4}", claim["event"])
        and isinstance(value, str)
        and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)
        and re.findall(
            r"([0-9]{4})年年度股东大会[，, ]*会议日期：([0-9]{4}-[0-9]{2}-[0-9]{2})", body
        )
        == [(claim["event"][4:], value)]
    ):
        raise InvalidEvidence("comparison")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise InvalidEvidence("comparison") from None
    return claim


def verify(original, ticker, bounds, *, parse_time=timestamp):
    if type(original) is not dict or set(original) != FIELDS:
        raise InvalidEvidence("original_schema")
    ticker = symbol(ticker)
    if symbol(original["ticker"]) != ticker:
        raise InvalidEvidence("security")
    if original["kind"] not in ("article_body", "announcement"):
        raise InvalidEvidence("kind")
    link = original["url"]
    origin = SOURCE.fullmatch(link) if isinstance(link, str) and len(link) <= 512 else None
    exchange = "sse" if ticker.endswith(".SH") else "szse"
    publisher = original["publisher"]
    if (
        not origin
        or origin.lastgroup not in (exchange, "cninfo")
        or not (publisher == "issuer:" + ticker or publisher == exchange == origin.lastgroup)
    ):
        raise InvalidEvidence("source")
    if not isinstance(original["document_id"], str) or not TOKEN.fullmatch(original["document_id"]):
        raise InvalidEvidence("document_id")
    published, available, retrieved = (
        parse_time(original[field]) for field in ("published_at", "available_at", "retrieved_at")
    )
    start, cutoff = bounds
    if not start <= published <= available <= retrieved <= cutoff:
        raise InvalidEvidence("outside_window")
    body = original["body"]
    if not isinstance(body, str) or not 16 <= len(body.strip()) <= 8192:
        raise InvalidEvidence("body")
    labels = re.findall(
        r"(?:证券|股票)代码[：:]\s*([0-9]{6}(?:\.[A-Za-z]+)?)(?![0-9A-Za-z.])", body
    )
    if not labels or any(
        label.replace(".SS", ".SH") not in (ticker, ticker[:6]) for label in labels
    ):
        raise InvalidEvidence("security")
    try:
        checksum = digest(body.encode("utf-8"))
    except UnicodeError:
        raise InvalidEvidence("body") from None
    if checksum != original["body_sha256"]:
        raise InvalidEvidence("body_digest")
    claim = checked_comparison(original["comparison"], body)
    return {
        **{
            k: original[k]
            for k in (
                "kind",
                "publisher",
                "document_id",
                "url",
                "published_at",
                "available_at",
                "retrieved_at",
                "body_sha256",
            )
        },
        "ticker": ticker,
        "excerpt": " ".join("".join(c if c.isprintable() else " " for c in body).split())[:240],
        "comparison": claim,
    }


def related(left, right):
    return (
        left["body_sha256"] == right["body_sha256"]
        or left["url"] == right["url"]
        or (left["publisher"], left["document_id"]) == (right["publisher"], right["document_id"])
    )


def summarize(records, rejected):
    # Build connected components first. A third mirror can link two earlier records.
    groups = []
    for record in records:
        matches = [g for g in groups if any(related(item, record) for item in g)]
        for group in matches:
            groups.remove(group)
        groups.append([item for group in matches for item in group] + [record])

    documents = []
    comparisons = []
    claims = []
    publishers = []
    for index, group in enumerate(groups):
        primary, *copies = group
        documents.append({**primary, "related_captures": copies})
        publishers.append({record["publisher"] for record in group})
        observed = set()
        for record in group:
            claim = record["comparison"]
            if claim is not None:
                key = (claim["event"], claim["metric"], claim["value"])
                if key not in observed:
                    claims.append((index, record))
                    observed.add(key)
    for (i, a), (j, b) in combinations(claims, 2):
        x, y = a["comparison"], b["comparison"]
        if (x["event"], x["metric"]) != (y["event"], y["metric"]):
            continue
        independent = i != j and publishers[i].isdisjoint(publishers[j])
        if x["value"] == y["value"] and not independent:
            continue
        result = "consistent" if x["value"] == y["value"] else "conflict"
        comparisons.append(
            {
                "event": x["event"],
                "metric": x["metric"],
                "status": result,
                "independent": independent,
                "sources": [
                    {
                        "url": r["url"],
                        "body_sha256": r["body_sha256"],
                        "value": r["comparison"]["value"],
                    }
                    for r in (a, b)
                ],
            }
        )
    if any(item["status"] == "conflict" for item in comparisons):
        status = "conflict"
    elif not documents:
        status = "no_data"
    else:
        status = "partial" if rejected else "verified"
    return {
        "status": status,
        "documents": documents,
        "comparisons": comparisons,
        "rejected": rejected,
    }
