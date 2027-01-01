"""Replay one independently reviewed vendor bulletin page, limited to the collector's first 30."""
import json
import re
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from zoneinfo import ZoneInfo

URL = ("https://np-weblist.eastmoney.com/comm/web/getFastNewsList?client=web&biz=web_724"
       "&fastColumn=102&sortEnd=&pageSize=200&req_trace=1710315450384")

# Only constrain the offset and precision. Leave calendar and clock syntax to Python.
_EVIDENCE_OFFSET = re.compile(r"(?:Z|[+-]\d{2}(?::?[0-5]\d){0,2}(?:[.,](\d+))?)\Z", re.ASCII)


def parse_evidence_time(value: str) -> datetime:
    """Reject offset overflow and nonzero digits that fromisoformat would discard."""
    offset = _EVIDENCE_OFFSET.search(value) if isinstance(value, str) else None
    if not offset or re.search(r"[.,][0-9]{6}0*[1-9]", value):
        raise ValueError("invalid_evidence_time")
    # Python 3.10 needs extended offsets and at most six fractional digits.
    zone = offset.group()
    if zone == "Z":
        zone = "+00:00"
    elif len(zone) == 5 and zone[1:].isdigit():
        zone = zone[:3] + ":" + zone[3:]
    stamp = re.sub(r"([.,][0-9]{6})0+", r"\1", value[:offset.start()] + zone)
    parsed = datetime.fromisoformat(stamp)
    # CPython folds offsets below one second into UTC, even for an exact microsecond.
    if offset[1] and parsed.utcoffset() == timedelta(0):
        delta = timedelta(microseconds=int(offset[1][:6].ljust(6, "0")))
        return parsed.replace(tzinfo=timezone(-delta if zone.startswith("-") else delta))
    return parsed


def project(raw, *, reviewed_capture, ticker, cutoff):
    # The caller must supply reviewed capture and instrument-profile metadata independently.
    proof=reviewed_capture
    digest=sha256(raw).hexdigest()
    if (proof["url"]!=URL or proof["method"]!="GET" or proof["http_status"]!=200
        or proof["redirected"] is not False or proof["ticker"]!=ticker or digest!=proof["sha256"]):
        raise ValueError("unbound_capture")
    day=date.fromisoformat(cutoff)
    observed=parse_evidence_time(proof["observed_at"])
    terms=proof["profile_terms"]
    if (observed.utcoffset() is None or observed.astimezone(ZoneInfo("Asia/Shanghai")).date()!=day
        or proof["profile_as_of"]!=cutoff or not isinstance(terms,list) or not terms
        or any(not isinstance(term,str) or not term.strip() for term in terms)):
        raise ValueError("unbound_profile_or_observation")
    rows=json.loads(raw)["data"]["fastNewsList"]
    if not isinstance(rows,list) or len(rows)>200:
        raise ValueError("invalid_bulletin_page")
    selected=[]
    for row in rows[:30]:
        title=row["title"]
        if not isinstance(title,str) or not title.strip():
            raise ValueError("invalid_headline")
        if not any(term in title for term in terms):
            continue
        shown=parse_evidence_time(row["showTime"])
        if shown.utcoffset() is None or shown>observed:
            raise ValueError("unverified_display_time")
        if len(selected)<3:
            selected.append(dict(date=shown.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat(),text=title))
    return dict(category="industry_policy",status="available" if selected else "empty",rows=selected,
                coverage="东方财富当次快讯前30条按行业词匹配，最多展示3条；无官方政策原文核验",
                snapshot_sha256=digest,observed_at=proof["observed_at"],inspected=min(len(rows),30))

class ReviewedBulletin:
    def __init__(self, raw, metadata):
        self.raw=bytes(raw)
        self.metadata=json.dumps(metadata)
    def read(self,ticker,cutoff):
        return project(self.raw,reviewed_capture=json.loads(self.metadata),ticker=ticker,cutoff=cutoff)
