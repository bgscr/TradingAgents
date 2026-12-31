"""Synthetic-only, in-memory analyst for a frozen Personal Full export. No live adapter."""

import math
import re
import time
from concurrent.futures import CancelledError
from contextvars import Context
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import PurePosixPath
from threading import Event, Lock

from scripts.personal_analysis_news import PILOT, read_reviewed_news
from scripts.personal_evidence import digest, symbol, timestamp, window
from scripts.personal_supplement import core_binding
from tradingagents.dataflows.bank_identity_snapshot import decode_json, json_bytes
from tradingagents.evidence_artifacts import AuditMarketSnapshot

CONTRACT = "personal-synthetic-media-analysis.v1"
MAX_RESPONSE_BYTES = 1024
MAX_LOCAL_SECONDS = 1.0
EVENT_WINDOWS = (("09:30", "11:30"), ("13:00", "15:00"))
SNAPSHOT = re.compile("snapshot:v2:[0-9a-f]{64}")
QUESTIONS = {
    "minute": "该分钟的逐笔成交价是否达到当日适用的涨停价？",
    "close": "收盘时的成交价与适用涨停价有何差异？",
    "notice": "交易所公告的停牌范围是否覆盖报道时点？",
    "status": "交易所当日的交易状态记录是否可核实？",
}
OBSERVATIONS = {
    "compatible": "当日有交易，与盘中报道相容。",
    "conflict": "同日停牌记录与盘中触板报道冲突。需复核停牌范围、原文标的及日期。",
    "uncertain": "缺少经核验的当日交易状态。需先核对该交易日的交易状态。",
}


@dataclass(frozen=True)
class FrozenFull:
    """The fixture owner pins these exact bytes at handoff, including both original reads."""

    run_id: str
    session: str
    status: bytes
    manifest: bytes
    report: bytes
    audit: bytes
    review: bytes
    capture: bytes

    @property
    def root(self):
        return PurePosixPath(self.run_id)

    def fingerprint(self):
        values = (self.status, self.manifest, self.report, self.audit, self.review, self.capture)
        limits = (256 * 1024, 128 * 1024, 4 * 1024**2, 8 * 1024**2, 1024, 8192)
        if not (
            re.fullmatch("[0-9a-f]{32}", self.run_id)
            and re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", self.session)
            and all(type(v) is bytes and 0 < len(v) <= n for v, n in zip(values, limits, strict=True))
        ):
            raise ValueError("selection")
        return digest(json_bytes([CONTRACT, self.run_id, self.session, *map(digest, values)]))

    def read_bytes(self, path, *, maximum):
        # Both existing validators retain their own path, digest and size checks.
        folder = f"report/report_exports/{decode_json(self.manifest)['export_id']}/"
        raw = {
            "status.json": self.status,
            "report/decision-audit.json": self.audit,
            folder + "manifest.json": self.manifest,
            folder + "complete_report.md": self.report,
            f".myagentsearch-reviews/{PILOT}/{self.session}/news.json": self.review,
            f".myagentsearch/captures/{digest(self.capture)}.json": self.capture,
        }[path]
        if len(raw) > maximum:
            raise ValueError("oversize")
        return raw


@dataclass(frozen=True)
class SyntheticBudget:
    """One non-renewable local inference slot. No transport or Full budget is available."""

    deadline: float
    wall_deadline: float
    cancelled: Event = field(default_factory=Event)
    _slot: Lock = field(default_factory=Lock, init=False, repr=False)

    def stopped(self, local_deadline):
        if self.cancelled.is_set():
            return "cancelled"
        if not (
            math.isfinite(self.deadline) and math.isfinite(self.wall_deadline)
            and time.monotonic() < min(local_deadline, self.deadline)
            and time.time() < self.wall_deadline
        ):
            return "timeout"
        return None


def _check_market_time(market, created_at):
    # Daily data can arrive after the media cutoff. It must exist by audit creation.
    retrieved = timestamp(market.retrieved_at)
    _, close = window(market.effective_trading_date)
    provenance = market.current_status_provenance
    observed = timestamp(provenance.observed_at) if provenance else retrieved
    if not close <= observed <= retrieved <= timestamp(created_at) <= datetime.now(timezone.utc):
        raise ValueError("market_clock")


def _in_pilot_window(minute):
    # project_event has already normalized the event to a Shanghai HH:MM value.
    return any(start <= minute <= end for start, end in EVENT_WINDOWS)


def _market(run, receipt):
    core = core_binding(run, receipt, finite_json_only=True)
    audit = decode_json(run.audit)
    terminal = audit["terminal"]
    market = AuditMarketSnapshot.model_validate_json(json_bytes(audit["evidence_state"]["market_snapshot"]))
    if not (
        receipt["mode"] == "personal_research" and receipt["evidence_preset"] == "full"
        and receipt["news_content_verified"] is False
        and symbol(receipt["ticker"]) == symbol(market.symbol) == PILOT
        and receipt["exchange_session"] == market.requested_date == market.effective_trading_date == run.session
        and audit["schema_version"] == "4.0" and terminal["lifecycle_status"] == "completed"
        and terminal["terminal_outcome_kind"] == receipt["outcome"] in ("trading_decision", "analysis_outcome")
        and market.provider == "tushare" and market.snapshot_id_version == "v2"
        and SNAPSHOT.fullmatch(market.snapshot_id)
        and market.snapshot_id == "snapshot:v2:" + market.pin_membership_digest
        and re.fullmatch("run:[0-9a-f]{64}", core["run_id"])
    ):
        raise ValueError("market_binding")
    _check_market_time(market, audit["created_at"])
    if market.current_tradeability == "suspended" and (
        receipt["outcome"] != "analysis_outcome" or audit["trading_decision"] is not None
    ):
        raise ValueError("suspended_decision")
    return core, market


def _media(run, receipt):
    selected, observation = read_reviewed_news(run, PILOT, run.session)
    review = decode_json(run.review)
    if not (
        review["contract"] == "personal-analysis-news-review.v2"
        and selected["status"] == "ready" and selected == receipt["analysis_evidence"]
        and _in_pilot_window(observation.event_minute)
        and receipt["analyst_output_diagnostics"]["events"].count(
            {"analyst": "news", "stage": "supplement", "observation": "reviewed_fact_rendered"}
        ) == 1
    ):
        raise ValueError("review_binding")
    section = observation.section_for(PILOT, run.session).encode()
    if not section or not run.report.endswith(section) or run.report.count(observation.link.encode()) != 1:
        raise ValueError("render_binding")
    return {
        **review["checked"], "event_minute": observation.event_minute,
        "reviewed_at": review["reviewed_at"], "review_sha256": digest(run.review),
        "packet_sha256": selected["packet_sha256"], "citation": selected["citation"],
    }


def _synthetic_analyst(request):
    """A local model double reasons only about what the session status can establish."""
    context = decode_json(request)
    event, market = context["event"], context["market"]
    if event["kind"] != "limit_up_touch":
        raise ValueError("unsupported_event")
    relation, question = "uncertain", "status"
    if market["tradeability"] == "suspended":
        relation, question = "conflict", "notice"
    elif market["tradeability"] == "tradeable":
        relation, question = "compatible", "minute"
    return json_bytes({
        "request_sha256": digest(request), "media_ref": event["citation"],
        "market_ref": market["snapshot_id"], "relation": relation, "question": question,
    })


def _validated(raw, request, media, market):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_RESPONSE_BYTES:
        raise ValueError("size")
    answer = decode_json(raw)
    status = market.current_status_provenance
    relation, allowed = {
        "traded": ("compatible", ("minute", "close")),
        "suspended": ("conflict", ("notice",)),
        None: ("uncertain", ("status",)),
    }[status.status if status else None]
    if type(answer) is not dict or answer.get("question") not in allowed:
        raise ValueError("question")
    if answer != {
        "request_sha256": digest(request), "media_ref": media["citation"],
        "market_ref": market.snapshot_id, "relation": relation, "question": answer["question"],
    }:
        raise ValueError("invalid_comparison")
    return answer


def analyze_synthetic(run: FrozenFull, *, expected_sha256: str, budget: SyntheticBudget | None = None):
    """Return detached research only. Never called by Full, even for eligible reports."""
    result = {"contract": CONTRACT, "attempts": 0, "external_requests": 0}
    if budget is None:
        return dict(result, status="disabled")
    until = time.monotonic() + MAX_LOCAL_SECONDS
    failure = "invalid_selection"
    try:
        if stopped := budget.stopped(until):
            return dict(result, status=stopped)
        if type(run) is not FrozenFull or run.fingerprint() != expected_sha256:
            return dict(result, status=failure)
        failure = "invalid_core"
        receipt = decode_json(run.status)
        core, market = _market(run, receipt)
        failure = "invalid_media"
        media = _media(run, receipt)
        request = json_bytes({
            "role": "Compare only the same-day trading status. Select one follow-up question.",
            "relations": list(OBSERVATIONS), "questions": QUESTIONS,
            "selection_sha256": expected_sha256, "ticker": PILOT, "session": run.session,
            "market": {"provider": market.provider, "snapshot_id": market.snapshot_id,
                       "tradeability": market.current_tradeability},
            "event": {k: media[k] for k in ("publisher", "kind", "event_minute", "citation")},
        })
        if stopped := budget.stopped(until):
            return dict(result, status=stopped)
        if not budget._slot.acquire(blocking=False):
            return dict(result, status="budget_exhausted")
        result["attempts"] = 1
        failure = "analyst_failed"
        raw = Context().run(_synthetic_analyst, request)
        if stopped := budget.stopped(until):
            return dict(result, status=stopped)
        failure = "invalid_response"
        answer = _validated(raw, request, media, market)
        note = (
            f"合成研究参考 · {PILOT} {run.session} 证券之星报道 {media['event_minute']} 触及涨停。"
            + OBSERVATIONS[answer["relation"]]
            + QUESTIONS[answer["question"]]
            + "仅对照当日交易状态，不能据此确认触板或收盘封板，也无法验证或改变正式评级。"
        )
        if stopped := budget.stopped(until):
            return dict(result, status=stopped)
        return dict(
            result, status="compared", selection_sha256=expected_sha256, core=core, media=media,
            session=run.session, comparison=answer, note=note,
            market={"provider": market.provider, "retrieved_at": market.retrieved_at,
                    "tradeability": market.current_tradeability, "snapshot_id": market.snapshot_id},
        )
    except CancelledError:
        raise
    except TimeoutError:
        return dict(result, status="timeout")
    except Exception:
        # Preserve control signals and never surface arbitrary model, source or exception text.
        return dict(result, status=failure)
