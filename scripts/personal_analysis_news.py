"""Read one independently reviewed, point-in-time media fact for Personal Full news analysis."""

import json
import re
import time
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Thread

from scripts.personal_announcement_attempt import PRODUCER_COMMIT, announcement_timestamp
from scripts.personal_evidence import digest, symbol, window
from scripts.personal_full import local_path
from scripts.personal_media_replay import project_event
from tradingagents.dataflows.bank_identity_snapshot import decode_json
from tradingagents.report_storage import ReportStore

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
    prompt: str
    link: str
    event_minute: str

    @property
    def commentary(self) -> str:
        return f"证券之星盘中报道 {self.event_minute} 触及涨停。{self.link}"


def _read(root, ticker, session):
    # The review is selected in an operator-owned location independent of the capture inbox.
    # Its digest binds the exact file; it is not a publisher signature.
    if not local_path(root).is_dir():
        return {"status": "missing"}, ""
    with ReportStore(root) as store:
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
    fact = {
        "ticker": ticker, "session": session, "kind": doc["kind"], "event_minute": doc["event_minute"],
        "publisher": doc["publisher"], "url": doc["url"], "published_local": doc["published_local"],
        "publication_zone": doc["publication_zone"], "acquired_at": acquired["value"],
        "reviewed_at": review["reviewed_at"], "citation": citation,
    }
    prompt = (
        "Reviewed MyAgentSearch media observation for news report commentary. Describe the intraday "
        "touch with its source and citation if relevant. Preserve the issuer-news coverage limitation. "
        "This is media reporting, not issuer disclosure or a closing price. Keep it out of "
        "material_claims, evidence_notes, the authorized source-ref catalog and rating premises.\n"
        + json.dumps(fact, ensure_ascii=True, separators=(",", ":"))
    )
    observation = ReviewedNews(prompt, f"[{citation}]({doc['url']})", doc["event_minute"])
    return {"status": "ready", "citation": citation, "packet_sha256": pin}, observation


def read_for_analysis(root, ticker, session, *, enabled, needs_news_body, deadline):
    if not enabled:
        return {"status": "disabled"}, ""
    if not needs_news_body or ticker not in ("600895.SS", "600895.SH"):
        return {"status": "not_applicable"}, ""
    until = min(deadline, time.monotonic() + READ_SECONDS)
    if until <= time.monotonic():
        return {"status": "timeout"}, ""
    future = Future()

    def local_read():
        try:
            future.set_result(_read(root, symbol(ticker), session))
        except TimeoutError:
            future.set_result(({"status": "timeout"}, ""))
        except Exception:
            # Untrusted inputs, including error text, stay outside the graph and receipt.
            future.set_result(({"status": "invalid"}, ""))

    try:
        # A stalled fixed-disk read cannot stall the graph. The worker only reads existing files
        # and never publishes or changes run state, even if it finishes after the timeout.
        Thread(target=local_read, name="personal-reviewed-news", daemon=True).start()
        result = future.result(timeout=max(0, until - time.monotonic()))
        if time.monotonic() < until:
            return result
    except TimeoutError:
        pass
    except RuntimeError:
        return {"status": "unavailable"}, ""
    return {"status": "timeout"}, ""
