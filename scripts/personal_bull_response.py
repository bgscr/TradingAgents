"""Metadata-only response observations for ordinary personal Full debate nodes."""

from collections.abc import Mapping

from langchain_core.callbacks import BaseCallbackHandler

from tradingagents.agents.utils.structured import (
    bounded_analyst_output_usage,
    safe_output_diagnostics,
)

_RISK_ROLES = {
    "Aggressive Analyst": "aggressive",
    "Conservative Analyst": "conservative",
    "Neutral Analyst": "neutral",
}


def _response_fields(response):
    if len(response.generations) != 1 or len(response.generations[0]) != 1:
        return {}
    message = getattr(response.generations[0][0], "message", None)
    if message is None:
        return {}
    content = message.content
    presence = "unknown"
    if type(content) is str:
        presence = "present" if content.strip() else "empty"
    metadata = message.response_metadata
    # Normalized usage_metadata can substitute zeros for absent provider counters.
    usage = metadata.get("token_usage")
    usage = usage if isinstance(usage, Mapping) else {}
    details = usage.get("completion_tokens_details")
    details = details if isinstance(details, Mapping) else {}
    safe = safe_output_diagnostics({
        "finish_reason": metadata.get("finish_reason"),
        "completion_tokens": usage.get("completion_tokens"),
        "reasoning_tokens": details.get("reasoning_tokens"),
    })
    fields = {"content_presence": presence, **bounded_analyst_output_usage(safe)}
    if "finish_reason" in safe:
        fields["finish_reason"] = safe["finish_reason"]
    return fields


class PersonalRoleProgress(BaseCallbackHandler):
    """Observe serial debate node callbacks without retaining their inputs or outputs."""

    roles = {
        "Bull Researcher": "bull", "Bear Researcher": "bear", "Research Manager": "research_manager",
        "Trader": "trader", **_RISK_ROLES, "Portfolio Manager": "portfolio_manager",
    }

    def __init__(self):
        self.pending = None
        self.observation = {}

    def on_chain_start(self, serialized, inputs, *, run_id, name=None, metadata=None, tags=None, **kwargs):
        metadata = metadata or {}
        step = metadata.get("langgraph_step")
        if (
            self.pending is None and isinstance(name, str) and name in self.roles
            and metadata.get("langgraph_node") == name and type(step) is int
            and f"graph:step:{step}" in (tags or ())
        ):
            self.pending = (run_id, self.roles[name])

    def _finish(self, run_id, field):
        if self.pending is not None and self.pending[0] == run_id:
            self.observation[field] = self.pending[1]
            self.pending = None

    def on_chain_end(self, outputs, *, run_id, **kwargs):
        self._finish(run_id, "last_completed_role_node")

    def on_chain_error(self, error, *, run_id, **kwargs):
        self._finish(run_id, "last_failed_role_node")


class PersonalBullResponse(BaseCallbackHandler):
    def __init__(self):
        self.pending = None
        self.observation = {}

    def on_chat_model_start(self, serialized, messages, *, run_id, metadata=None, **kwargs):
        if not self.observation and (metadata or {}).get("langgraph_node") == "Bull Researcher":
            self.pending = run_id

    def on_llm_end(self, response, *, run_id, **kwargs):
        if self.pending is None or run_id != self.pending:
            return
        self.pending = None
        if fields := _response_fields(response):
            self.observation.update(role="bull", **fields)


class PersonalRiskResponses(BaseCallbackHandler):
    """Observe only the first chat-model call started by each selected risk node."""

    def __init__(self):
        self.started = set()
        self.pending = {}
        self.observations = {}

    def on_chat_model_start(self, serialized, messages, *, run_id, metadata=None, **kwargs):
        node = (metadata or {}).get("langgraph_node")
        role = _RISK_ROLES.get(node) if isinstance(node, str) else None
        if role is not None and role not in self.started:
            self.started.add(role)
            self.pending[run_id] = role

    def on_llm_end(self, response, *, run_id, **kwargs):
        role = self.pending.pop(run_id, None)
        if role is not None and (fields := _response_fields(response)):
            self.observations[role] = fields

    def on_llm_error(self, error, *, run_id, **kwargs):
        self.pending.pop(run_id, None)
