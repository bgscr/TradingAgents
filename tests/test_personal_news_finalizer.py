"""Run-control and accounting boundaries of the optional Personal Full news finalizer."""
import asyncio
from concurrent.futures import CancelledError

import pytest
from langgraph.errors import GraphInterrupt, NodeCancelledError, NodeTimeoutError

from scripts.personal_analysis_news import ReviewedNews
from tests.test_personal_deepseek_policy import DAY, NO_NEWS_REPORT, _news_tool_messages
from tradingagents import analysis_budget
from tradingagents.agents.analysts.submission import finalize_observed_unavailable_news
from tradingagents.analysis_budget import AnalysisBudget, AnalysisBudgetStopped, admitted_transport
from tradingagents.evidence import AnalystEvidenceReport

OBSERVATION = ReviewedNews(
    "Synthetic reviewed fact", "[MAS-" + "7" * 64 + "](https://stock.stockstar.com/RB2024022900000001.shtml)", "09:31",
)


def resolve(finalizer, *, observation=OBSERVATION):
    return finalize_observed_unavailable_news(
        _news_tool_messages("unavailable"), "600895.SS", DAY, reviewed_news=observation, finalizer=finalizer,
    )


@pytest.mark.parametrize("reply", ["link", "unrelated", "misbound", "claims", "empty", "timeout"])
def test_optional_selection_preserves_formal_source(monkeypatch, reply):
    budget = AnalysisBudget(4, 30)
    monkeypatch.setattr(analysis_budget, "_ACTIVE", budget)
    baseline = resolve(None, observation=None)
    calls = []

    class Finalizer:
        def invoke(self, prompt):
            assert OBSERVATION.link in prompt
            calls.append(1)
            with admitted_transport("model"):
                if reply == "timeout":
                    raise TimeoutError("synthetic private detail")
                if reply == "empty":
                    return None
                payload = {"report_markdown": OBSERVATION.link}
                if reply == "unrelated":
                    payload["report_markdown"] += "\nUnreviewed interpretation."
                if reply == "misbound":
                    payload["report_markdown"] = OBSERVATION.link.replace("00000001.", "00000002.")
                if reply == "claims":
                    payload["material_claims"] = [{
                        "claim_id": "news.fixture", "statement": "unreviewed", "source_ref": "fixture",
                        "source_quote": "fixture",
                    }]
                return AnalystEvidenceReport(**payload)

    result = resolve(Finalizer())
    assert len(calls) == 1 and budget.receipt()["model_attempts"] == 1
    assert result.report == result.message.content
    assert result.report == NO_NEWS_REPORT + ("\n\n" + OBSERVATION.commentary if reply == "link" else "")
    assert (result.submission_source, result.claims, result.notes) == (
        baseline.submission_source, baseline.claims, baseline.notes,
    )


@pytest.mark.parametrize("owned", [True, False])
def test_exhausted_or_absent_budget_skips_model(monkeypatch, owned):
    budget = AnalysisBudget(1, 30)
    budget.admit("data")
    before = budget.receipt()
    monkeypatch.setattr(analysis_budget, "_ACTIVE", budget if owned else None)

    class Unexpected:
        def invoke(self, prompt):
            pytest.fail("optional model invoked")

    assert resolve(Unexpected()).report == NO_NEWS_REPORT
    assert budget.receipt() == before


@pytest.mark.parametrize("stop", [
    AnalysisBudgetStopped, asyncio.CancelledError, CancelledError, GraphInterrupt, NodeCancelledError, NodeTimeoutError,
])
@pytest.mark.parametrize("delivery", ["raised", "enveloped", "enveloped-with-valid-result"])
def test_run_control_propagates_with_counted_attempt(monkeypatch, stop, delivery):
    budget = AnalysisBudget(4, 30)
    monkeypatch.setattr(analysis_budget, "_ACTIVE", budget)

    class Stopped:
        def invoke(self, prompt):
            with admitted_transport("model"):
                error = (stop("news", 2, kind="run", run_timeout=2) if stop is NodeTimeoutError
                         else stop("synthetic interruption"))
                if delivery == "raised":
                    raise error
                parsed = AnalystEvidenceReport(report_markdown=OBSERVATION.link) if delivery.endswith("valid-result") else None
                return {"raw": None, "parsed": parsed, "parsing_error": error}

    with pytest.raises(stop):
        resolve(Stopped())
    assert budget.receipt()["model_attempts"] == 1


def test_local_timeout_at_shared_deadline_propagates(monkeypatch):
    clock = [100.0]
    budget = AnalysisBudget(4, 30, clock=lambda: clock[0], wall_clock=lambda: clock[0],
                            session_deadline_epoch=102, session_monotonic_deadline=102)
    monkeypatch.setattr(analysis_budget, "_ACTIVE", budget)

    class TimeoutAtDeadline:
        def invoke(self, prompt):
            with admitted_transport("model"):
                clock[0] += 2
                raise TimeoutError("ordinary transport expiry at shared deadline")

    with pytest.raises(AnalysisBudgetStopped, match="deadline_exceeded"):
        resolve(TimeoutAtDeadline())
    assert budget.receipt()["model_attempts"] == 1 and budget.receipt()["stop_reason"] == "deadline_exceeded"
