"""Read one independently reviewed, point-in-time media fact for the Personal Full report."""

import re
import time
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Thread

from scripts.personal_announcement_attempt import PRODUCER_COMMIT, announcement_timestamp
from scripts.personal_evidence import digest, symbol, window
from scripts.personal_full import local_path
from scripts.personal_media_replay import ARTICLE_URL, project_event
from tradingagents.dataflows.bank_identity_snapshot import decode_json
from tradingagents.report_storage import ReportStore

PILOT = "600895.SH"
READ_SECONDS = 0.5
PIN = re.compile("[0-9a-f]{64}")
# Reviewed LF-normalized source bytes, not credentials or publisher signatures.
READER_SHA256 = "3cc2409eaf3fd87a974f873e90bfd0b668682a06baf13d76833b85224e72203b"
EXPORTER_SHA256 = "3637698774d95dc9bc3a78c4d73e15468194e9c4a4d11023ec8bd995c915974f"
REVIEW_FIELDS = {"contract", "ticker", "session", "reviewed_at", "packet_sha256"}
CAPTURE_FIELDS = {"contract", "reader_revision", "ticker", "session", "articles"}
ORIGINAL_FIELDS = ("publisher", "url", "ticker", "kind", "published_local", "publication_zone", "body_sha256")


@dataclass(frozen=True)
class ReviewedNews:
    ticker: str
    session: str
    event_minute: str
    url: str
    body_sha256: str

    @property
    def link(self):
        return f"[MAS-{self.body_sha256}]({self.url})"

    def section_for(self, ticker, session):
        # Keep the rendering surface closed even for a misbound reference.
        origin = ARTICLE_URL.fullmatch(self.url)
        if not (
            self.ticker == symbol(ticker) == PILOT and self.session == session
            and origin and origin[1] == session.replace("-", "")
            and PIN.fullmatch(self.body_sha256)
            and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", self.event_minute)
        ):
            return ""
        return (
            "\n\n---\n\n## 独立媒体参考（MyAgentSearch）\n\n"
            "以下报道经独立审核，仅供读者参考。发行人新闻正文仍缺失。"
            "本段未参与模型分析、正式证据覆盖计算或评级。\n\n"
            f"证券之星盘中报道 {self.event_minute} 触及涨停。{self.link}\n"
        )


def _read(root, ticker, session):
    # The review is selected in an operator-owned location independent of the capture inbox.
    # Its digest binds the exact file; it is not a publisher signature.
    if not local_path(root).is_dir():
        return {"status": "missing"}, ""
    with ReportStore(root) as store:
        return read_reviewed_news(store, ticker, session)


def read_reviewed_news(store, ticker, session):
    """Apply the same review contract to the local reader and a frozen byte selection."""
    raw = store.read_bytes(f".myagentsearch-reviews/{ticker}/{session}/news.json", maximum=1024)
    if raw is None:
        return {"status": "missing"}, ""
    review = decode_json(raw)
    if type(review) is not dict or review.get("contract") not in (
        "personal-analysis-news-review.v1", "personal-analysis-news-review.v2",
    ):
        raise ValueError("review")
    paired = review["contract"] == "personal-analysis-news-review.v2"
    if set(review) != (REVIEW_FIELDS | {"checked"} if paired else REVIEW_FIELDS) or not PIN.fullmatch(
        review["packet_sha256"]
    ):
        raise ValueError("review")
    if review["ticker"] != ticker:
        return {"status": "wrong_security"}, ""
    if review["session"] != session:
        return {"status": "outside_window"}, ""
    pin = review["packet_sha256"]
    raw = store.read_bytes(f".myagentsearch/captures/{pin}.json", maximum=8192)
    if raw is None or digest(raw) != pin:
        raise ValueError("capture")
    packet = decode_json(raw)
    if type(packet) is not dict or type(packet.get("articles")) is not list:
        raise ValueError("capture")
    if paired:
        if not (
            set(packet) == CAPTURE_FIELDS | {"exporter_sha256", "reader_response_sha256"}
            and packet["contract"] == "personal-analysis-news-capture.v2"
            and packet["reader_revision"] == READER_SHA256 and packet["exporter_sha256"] == EXPORTER_SHA256
            and PIN.fullmatch(packet["reader_response_sha256"])
        ):
            raise ValueError("capture")
    elif not (
        set(packet) == CAPTURE_FIELDS and packet["contract"] == "personal-analysis-news-capture.v1"
        and packet["reader_revision"] == PRODUCER_COMMIT
    ):
        raise ValueError("capture")
    if packet["ticker"] != ticker:
        return {"status": "wrong_security"}, ""
    if packet["session"] != session:
        return {"status": "outside_window"}, ""
    if len(packet["articles"]) != 1:
        return {"status": "multiple_articles" if packet["articles"] else "no_evidence"}, ""
    article = packet["articles"][0]
    if not isinstance(article, dict) or article.get("ticker") != ticker:
        return {"status": "wrong_security"}, ""
    _, cutoff = window(session)
    reviewed = announcement_timestamp(review["reviewed_at"])
    acquired = article.get("acquired")
    if not (
        type(acquired) is dict and set(acquired) == {"precision", "value"}
        and acquired["precision"] == "instant"
    ):
        return {"status": "outside_window"}, ""
    retrieved = announcement_timestamp(acquired["value"])
    if retrieved.astimezone(cutoff.tzinfo).date() != cutoff.date() or not (
        retrieved <= reviewed <= min(cutoff, datetime.now(timezone.utc))
    ):
        return {"status": "outside_window"}, ""
    # Shared projection checks the exact origin, symbol, displayed date, body hash and grammar.
    doc = project_event(article, ticker, cutoff)
    published = datetime.fromisoformat(doc["published_local"]).replace(tzinfo=cutoff.tzinfo)
    if published > retrieved:
        return {"status": "outside_window"}, ""
    if paired:
        # The reviewer checks the original and the collection receipt independently.
        # Comparing the selection digest alone cannot detect a same-ticker article swap.
        comparison = {key: article[key] for key in ORIGINAL_FIELDS}
        comparison.update(acquired_at=acquired["value"], reader_response_sha256=packet["reader_response_sha256"])
        if review["checked"] != comparison:
            return {"status": "review_mismatch"}, ""
    citation = "MAS-" + doc["body_sha256"]
    observation = ReviewedNews(ticker, session, doc["event_minute"], doc["url"], doc["body_sha256"])
    return {"status": "ready", "citation": citation, "packet_sha256": pin}, observation


def start_report_read(root, ticker, session, *, enabled, needs_news_body, deadline):
    """Read in parallel with analysis. The graph never receives or waits for this future."""
    future = Future()
    until = min(deadline, time.monotonic() + READ_SECONDS)

    def local_read():
        try:
            result = _read(root, symbol(ticker), session)
        except TimeoutError:
            result = ({"status": "timeout"}, "")
        except Exception:
            # Never publish untrusted input or exception text.
            result = ({"status": "invalid"}, "")
        future.set_result(result if time.monotonic() < until else ({"status": "timeout"}, ""))

    if not enabled:
        future.set_result(({"status": "disabled"}, ""))
    elif not needs_news_body or ticker not in (PILOT, PILOT.replace(".SH", ".SS")):
        future.set_result(({"status": "not_applicable"}, ""))
    elif until <= time.monotonic():
        future.set_result(({"status": "timeout"}, ""))
    else:
        try:
            Thread(target=local_read, name="personal-reviewed-news", daemon=True).start()
        except RuntimeError:
            future.set_result(({"status": "unavailable"}, ""))
    return future


def report_reference(future, *, deadline, wall_deadline):
    """Take a nonblocking snapshot once. Late results cannot alter the published report."""
    if not future.done() or time.monotonic() >= deadline or time.time() >= wall_deadline:
        return {"status": "timeout"}, ""
    return future.result()
