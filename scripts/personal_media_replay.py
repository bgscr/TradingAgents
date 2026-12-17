"""Replay a separately reviewed Stockstar intraday dispatch after a sealed Personal Full run."""

import re
from datetime import date, datetime, timezone

from scripts.personal_evidence import digest, symbol, timestamp, window
from scripts.personal_full import local_path
from scripts.personal_supplement import core_binding, pinned_packet
from tradingagents.dataflows.bank_identity_snapshot import decode_json, json_bytes
from tradingagents.report_storage import ReportStore

RELATIVE = "appendices/archival-media-v1/evidence.json"
SHA256 = re.compile(r"[0-9a-f]{64}")
ARTICLE_URL = re.compile(r"https://stock\.stockstar\.com/RB([0-9]{8})[0-9]{8}\.shtml")
# The first reviewed event type has one security and one unambiguous sentence shape.
# A title, second subject, page recommendation or extra source prose fails the full match.
TOUCH = re.compile(
    r"(?:证券之星(?P<month>[0-9]{1,2})月(?P<day>[0-9]{1,2})日盘中消息，)?"
    r"(?P<hour>[0-9]{1,2})点(?P<minute>[0-5][0-9])分张江高科（600895）触及涨停板。"
)
ARTICLE_FIELDS = {
    "publisher", "url", "ticker", "kind", "published_local", "publication_zone",
    "acquired", "body", "body_sha256",
}


def acquisition(value, cutoff, now):
    """Preserve the supplied precision. A bare civil date has no asserted clock or offset."""
    if type(value) is not dict or set(value) != {"precision", "value"}:
        raise ValueError("acquisition")
    raw = value["value"]
    if value["precision"] == "date" and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        acquired_day = date.fromisoformat(raw)
        if cutoff.date() < acquired_day <= now.astimezone(cutoff.tzinfo).date():
            return value
    if (
        value["precision"] == "instant"
        and re.search(r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\Z", raw)
        and cutoff < timestamp(raw) <= now
    ):
        return value
    raise ValueError("acquisition")


def project_event(item, ticker, cutoff):
    """Project a reviewed same-session dispatch. Each consumer checks acquisition separately."""
    if (
        type(item) is not dict or set(item) != ARTICLE_FIELDS
        or item["ticker"] != ticker or ticker != "600895.SH"
        or item["publisher"] != "stockstar" or item["kind"] != "limit_up_touch"
        or item["publication_zone"] != "Asia/Shanghai"
    ):
        raise ValueError("article")
    day = cutoff.date()
    url = ARTICLE_URL.fullmatch(item["url"])
    if not url or url[1] != day.strftime("%Y%m%d"):
        raise ValueError("origin")
    clock = item["published_local"]
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", clock):
        raise ValueError("publication")
    # The reviewer supplies the civil zone. No source-supplied offset is inferred or rendered.
    published = datetime.fromisoformat(clock).replace(tzinfo=cutoff.tzinfo)
    if published.date() != day or published > cutoff:
        raise ValueError("publication")
    body = item["body"]
    if type(body) is not str or len(body) > 160 or digest(body.encode("utf-8")) != item["body_sha256"]:
        raise ValueError("body")
    fact = TOUCH.fullmatch(body)
    if not fact or (fact["month"] and (int(fact["month"]), int(fact["day"])) != (day.month, day.day)):
        raise ValueError("event")
    event = published.replace(hour=int(fact["hour"]), minute=int(fact["minute"]), second=0)
    if event > published:
        raise ValueError("event_time")
    # This projection is the entire rendering surface. No source text/title or free-form review data.
    return {
        "kind": "limit_up_touch", "event_minute": event.strftime("%H:%M"),
        "publisher": "stockstar", "url": item["url"], "body_sha256": item["body_sha256"],
        "published_local": clock, "publication_zone": "Asia/Shanghai",
    }


def reviewed_event(item, ticker, cutoff, now):
    document = project_event(item, ticker, cutoff)
    acquired = acquisition(item["acquired"], cutoff, now)
    document["acquired"] = acquired
    if acquired["precision"] == "date":
        document["acquisition_date_comparison_zone"] = cutoff.tzinfo.key
    return document


def render(packet, core, ticker, session, pin):
    if (
        type(packet) is not dict
        or set(packet) != {"contract", "run_id", "report_sha256", "audit_sha256", "ticker", "session", "articles"}
        or packet["contract"] != "personal-reviewed-media.v1"
        or packet["run_id"] != core["personal_run_id"] or packet["ticker"] != ticker
        or packet["session"] != session or packet["report_sha256"] != core["report_sha256"]
        or packet["audit_sha256"] != core["audit_sha256"]
        or type(packet["articles"]) is not list or len(packet["articles"]) != 1
    ):
        raise ValueError("review_binding")
    _, cutoff = window(session)
    # The reviewer selects the representative dispatch before pinning this packet.
    document = reviewed_event(packet["articles"][0], ticker, cutoff, datetime.now(timezone.utc))
    return json_bytes({
        "contract": "archival-media-appendix.v1", "core": core,
        "ticker": ticker, "session": session, "cutoff": cutoff.isoformat(),
        "evidence_scope": "retrospective_media_only", "external_requests": 0,
        "packet_sha256": pin, "documents": [document],
    })


def replay(root, ticker, run_id, pin):
    """Read locally, retain the sealed core handles and exclusively publish the detached file."""
    if not re.fullmatch(r"[0-9a-f]{32}", run_id) or not SHA256.fullmatch(pin):
        raise ValueError("selection")
    ticker = symbol(ticker)
    if ticker != "600895.SH":
        raise ValueError("security")
    folder = local_path(root / run_id)
    if not local_path(folder / "status.json").is_file():
        raise ValueError("missing_run")
    with ReportStore(folder) as owner:
        receipt = decode_json(owner.read_bytes("status.json", maximum=256 * 1024))
        if (
            receipt.get("mode") != "personal_research" or receipt.get("evidence_preset") != "full"
            or ticker != symbol(receipt["ticker"]) or owner.inspect(RELATIVE) is not None
        ):
            raise ValueError("run_scope")
        core = core_binding(owner, receipt, finite_json_only=True)
        if not re.fullmatch(r"run:[0-9a-f]{64}", core["run_id"]):
            raise ValueError("graph_run")
        packet = pinned_packet(root, ".media-replay", pin)
        raw = render(packet, core, ticker, receipt["exchange_session"], pin)
        # CREATE_NEW/O_EXCL and handle-based verification publish exactly our typed bytes.
        # A failed or interrupted earlier write is never overwritten or reported as success.
        owner.write_bytes(RELATIVE, raw)
    return {"status": "archival_media_published", "path": RELATIVE, "sha256": digest(raw)}
