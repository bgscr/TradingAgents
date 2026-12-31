"""Read a single, explicitly selected offline announcement discovery attempt."""

import json
import os
import re

from scripts.personal_evidence import (
    MAX_CANDIDATES,
    SOURCE,
    TOKEN,
    InvalidEvidence,
    digest,
    symbol,
    timestamp,
    verify,
)
from tradingagents.dataflows.bank_identity_snapshot import decode_json
from tradingagents.report_storage import ReportStore

# Reviewed together on the local producer branch. The source fingerprint is part of the
# interchange format, not a signature or proof of which executable issued a file.
PRODUCER_COMMIT = "222239c22e964170abc2f68e9db75a7416a329f4"
SOURCE_SHA256 = "1f25d3a2d83b04e467ba875c040e7c68eab81932adca45588887ca9a34d5dd78"
TICKET = re.compile(r"([0-9a-f]{32})\.([0-9a-f]{64})")
TERMINALS = {"ok", "timeout", "unavailable", "invalid_response", "budget_exhausted"}
NON_VERSIONS = {
    "current", "head", "latest", "n-a", "na", "none", "null",
    "unavailable", "undefined", "unknown", "unspecified", "unversioned",
}
REJECTION_CODES = {
    "attempt_ticket", "attempt_digest", "attempt_scope", "attempt_candidates", "attempt_used",
    "failed_locators", "locator_digest", "locator_scope", "locator_identity", "locator_time",
    "packet_digest", "original_binding", "imprecise_time", "security",
}
KEYS = {
    "contract",
    "attempt",
    "source_sha256",
    "ticker",
    "session",
    "start",
    "cutoff",
    "status",
    "candidates",
    "mode",
    "external_requests",
    "locators_sha256",
}


def valid_version(value):
    return isinstance(value, str) and TOKEN.fullmatch(value) and value.casefold() not in NON_VERSIONS


# Keep the announcement API and the v1 reviewer on a single strict parser.
announcement_timestamp = timestamp


def candidate_id(ticker, record):
    identity = [
        "announcement-id.v1",
        symbol(ticker),
        record["publisher"],
        record["document_id"],
        record["version"],
        record["url"],
    ]
    encoded = json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return digest(encoded)


def checked_locators(store, result, request):
    checksum = result["locators_sha256"]
    if result["status"] != "ok":
        if checksum is not None:
            raise ValueError("failed_locators")
        return {}, None
    if not isinstance(checksum, str) or not re.fullmatch("[0-9a-f]{64}", checksum):
        raise ValueError("locator_digest")
    raw = request.read(
        store, f".myagentsearch/attempts/{result['attempt']}/locators.json", maximum=16 * 1024
    )
    if raw is None or digest(raw) != checksum:
        raise ValueError("locator_digest")
    packet = decode_json(raw)
    if not (
        type(packet) is dict
        and set(packet) == {"contract", "attempt", "source_response_sha256", "locators"}
        and packet["contract"] == "announcement-locators.v1"
        and packet["attempt"] == result["attempt"]
        and isinstance(packet["source_response_sha256"], str)
        and re.fullmatch("[0-9a-f]{64}", packet["source_response_sha256"])
        and type(packet["locators"]) is dict
        and set(packet["locators"]) == set(result["candidates"])
    ):
        raise ValueError("locator_scope")
    start, cutoff = timestamp(request.start), timestamp(request.cutoff)
    times = {}
    for key, item in packet["locators"].items():
        if not (
            isinstance(item, dict)
            and set(item)
            == {"ticker", "publisher", "document_id", "version", "url", "published_at"}
            and all(isinstance(v, str) for v in item.values())
            and symbol(item["ticker"]) == request.ticker
            and item["publisher"] in ("issuer:" + request.ticker, "sse")
            and TOKEN.fullmatch(item["document_id"])
            and valid_version(item["version"])
            and len(item["url"]) <= 512
            and item["url"].startswith("https://www.sse.com.cn/disclosure/")
            and SOURCE.fullmatch(item["url"])
            and candidate_id(request.ticker, item) == key
        ):
            raise ValueError("locator_identity")
        times[key] = announcement_timestamp(item["published_at"])
        if not start <= times[key] <= cutoff:
            raise ValueError("locator_time")
    return times, packet["source_response_sha256"]


def read_attempt(root, request, ticket):
    match = TICKET.fullmatch(ticket)
    if not match:
        raise ValueError("attempt_ticket")
    attempt, checksum = match.groups()
    with ReportStore(root) as store:
        raw = request.read(store, f".myagentsearch/attempts/{attempt}/result.json", maximum=8192)
        if raw is None or digest(raw) != checksum:
            raise ValueError("attempt_digest")
        result = decode_json(raw)
        if not (
            type(result) is dict
            and set(result) == KEYS
            and result["contract"] == "myagentsearch-attempt.v2"
            and result["attempt"] == attempt
            and result["source_sha256"] == SOURCE_SHA256
            and result["ticker"] == request.ticker
            and result["ticker"].endswith(".SH")
            and (result["session"], result["start"], result["cutoff"])
            == (request.session, request.start, request.cutoff)
            and type(result["external_requests"]) is int
            and result["external_requests"] == 0
            and result["mode"] in ("offline_fixture", "disabled")
            and result["status"] in TERMINALS
            and (result["mode"] != "disabled" or result["status"] != "ok")
        ):
            raise ValueError("attempt_scope")
        ids = result["candidates"]
        if not (
            type(ids) is list
            and len(ids) <= MAX_CANDIDATES
            and all(isinstance(i, str) and re.fullmatch("[0-9a-f]{64}", i) for i in ids)
            and len(set(ids)) == len(ids)
            and (not ids or result["status"] == "ok")
        ):
            raise ValueError("attempt_candidates")

        times, response_sha256 = checked_locators(store, result, request)

        # The Full run owns this claim. A second run must consume its own producer ticket.
        # Exclusive create is also the arbiter when two Full runs arrive concurrently.
        claim = f".supplement-claims/{attempt}.json"
        owner = json.dumps([request.run_id, checksum], separators=(",", ":")).encode("ascii")
        recorded = request.read(store, claim, maximum=256)
        if recorded is None and not request.recovering:
            # Pin the parent first. Creating it can itself exhaust the discovery budget.
            store.directory(".supplement-claims")
            request.check_time()
            try:
                store.write_bytes(claim, owner)
            except FileExistsError:
                recorded = request.read(store, claim, maximum=256)
                if recorded != owner:
                    raise ValueError("attempt_used") from None
        elif recorded != owner:
            raise ValueError("attempt_used")
        if os.name == "posix":
            # Retain ReportStore's pinned descriptors, also on an idempotent retry.
            os.fsync(store.directory(".supplement-claims", create=False))
            os.fsync(store.directory())
        request.check_time()
    return result, times, response_sha256


def verified_original(identifier, original, ticker, bounds, catalog_publication):
    if not isinstance(original, dict) or not valid_version(original.get("version")):
        raise InvalidEvidence("document_version")
    document = verify(
        {k: v for k, v in original.items() if k != "version"},
        ticker,
        bounds,
        parse_time=announcement_timestamp,
    )
    if document["kind"] != "announcement" or not document["url"].startswith(
        "https://www.sse.com.cn/disclosure/"
    ):
        raise InvalidEvidence("announcement_source")
    if candidate_id(ticker, original) != identifier:
        raise InvalidEvidence("candidate_original_mismatch")
    if timestamp(document["published_at"]) != catalog_publication:
        raise InvalidEvidence("catalog_publication_mismatch")
    return {**document, "candidate_id": identifier, "version": original["version"]}
