"""Run-control and accounting boundaries for reviewed Personal Full news."""
import asyncio
from concurrent.futures import CancelledError

import pytest
from langgraph import errors as graph_errors

from scripts.personal_analysis_news import ReviewedNews
from tests.test_personal_deepseek_policy import DAY, NO_NEWS_REPORT, _news_tool_messages
from tradingagents import analysis_budget
from tradingagents.agents.analysts.submission import finalize_observed_unavailable_news
from tradingagents.agents.utils.structured import invoke_required_structured
from tradingagents.analysis_budget import AnalysisBudget, AnalysisBudgetStopped, admitted_transport
from tradingagents.evidence import AnalystEvidenceReport
from tradingagents.full_session_ledger import Ledger, bind

OBSERVATION = ReviewedNews(
    "Synthetic reviewed fact", "[MAS-" + "7" * 64 + "](https://stock.stockstar.com/RB2024022900000001.shtml)", "09:31",
)


def resolve(observation):
    return finalize_observed_unavailable_news(
        _news_tool_messages("unavailable"), "600895.SS", DAY, reviewed_news=observation,
    )


@pytest.mark.parametrize(("stage_max", "session_max"), [(2, 4), (4, 2), (2, 2)])
def test_reviewed_fact_preserves_last_required_admission(monkeypatch, tmp_path, stage_max, session_max):
    # The durable owner is used by a separate bounded Full route. Exercise its
    # admission seam directly; Personal Full owns an independent bootstrap session.
    def run(name, observation):
        budget = AnalysisBudget(stage_max, 30)
        monkeypatch.setattr(analysis_budget, "_ACTIVE", budget)
        owner = Ledger(tmp_path / name, "synthetic", {"session_max_calls": session_max})
        with bind(owner):
            with admitted_transport("data"):
                pass
            owner.phase = "analysis"
            result = resolve(observation)
            assert budget.receipt()["model_attempts"] == 0
            with admitted_transport("model"):
                pass
        events = [(phase, kind) for _, phase, kind, _, _ in owner.snapshot()["events"]]
        assert events == [("preparation", "data"), ("analysis", "model")]
        assert budget.receipt()["admitted_attempts"] == 2
        return result

    baseline = run("ordinary", None)
    reviewed = run("reviewed", OBSERVATION)
    assert baseline.report == NO_NEWS_REPORT
    assert reviewed.report == reviewed.message.content == baseline.report + "\n\n" + OBSERVATION.commentary
    assert (reviewed.submission_source, reviewed.claims, reviewed.notes) == (
        baseline.submission_source, baseline.claims, baseline.notes,
    )


_STOP_SIGNALS = [
    AnalysisBudgetStopped, asyncio.CancelledError, CancelledError,
    graph_errors.GraphBubbleUp, graph_errors.GraphInterrupt, graph_errors.NodeTimeoutError,
]
if hasattr(graph_errors, "NodeCancelledError"):
    _STOP_SIGNALS.append(graph_errors.NodeCancelledError)


@pytest.mark.parametrize("stop", _STOP_SIGNALS)
@pytest.mark.parametrize("delivery", ["raised", "enveloped", "enveloped-with-valid-result"])
def test_structured_run_control_propagates_with_counted_attempt(monkeypatch, stop, delivery):
    budget = AnalysisBudget(4, 30)
    monkeypatch.setattr(analysis_budget, "_ACTIVE", budget)

    error = (stop("news", 2, kind="run", run_timeout=2) if stop is graph_errors.NodeTimeoutError
             else stop("synthetic interruption"))
    calls = []

    class Stopped:
        def invoke(self, prompt):
            calls.append(prompt)
            with admitted_transport("model"):
                if delivery == "raised":
                    raise error
                parsed = AnalystEvidenceReport(report_markdown=OBSERVATION.link) if delivery.endswith("valid-result") else None
                return {"raw": None, "parsed": parsed, "parsing_error": error}

    with pytest.raises(stop) as caught:
        invoke_required_structured(Stopped(), "synthetic", "News Analyst")
    assert caught.value is error
    assert calls == ["synthetic"]  # No repair, even with the default two-attempt budget.
    assert budget.receipt()["model_attempts"] == 1


@pytest.mark.parametrize("delivery", ["raised", "enveloped"])
def test_structured_parse_error_allows_one_repair(monkeypatch, delivery):
    budget = AnalysisBudget(4, 30)
    monkeypatch.setattr(analysis_budget, "_ACTIVE", budget)

    class Malformed:
        def invoke(self, prompt):
            with admitted_transport("model"):
                error = ValueError("synthetic parse failure")
                if delivery == "raised":
                    raise error
                return {"raw": None, "parsed": None, "parsing_error": error}

    result = invoke_required_structured(Malformed(), "synthetic", "News Analyst")
    assert result.value is None and result.reason == "validation_error"
    assert result.attempts == budget.receipt()["model_attempts"] == 2


def test_expired_shared_deadline_propagates_before_render(monkeypatch):
    clock = [100.0]
    budget = AnalysisBudget(4, 30, clock=lambda: clock[0], wall_clock=lambda: clock[0],
                            session_deadline_epoch=102, session_monotonic_deadline=102)
    monkeypatch.setattr(analysis_budget, "_ACTIVE", budget)
    with admitted_transport("data"):
        pass
    clock[0] += 2
    with pytest.raises(AnalysisBudgetStopped, match="deadline_exceeded"):
        resolve(OBSERVATION)
    assert budget.receipt()["model_attempts"] == 0 and budget.receipt()["data_attempts"] == 1
    assert budget.receipt()["stop_reason"] == "deadline_exceeded"
