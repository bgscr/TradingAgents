"""One metadata-only observation for the ordinary personal Full bull researcher."""

from collections.abc import Mapping

from langchain_core.callbacks import BaseCallbackHandler

from tradingagents.agents.utils.structured import (
    bounded_analyst_output_usage,
    safe_output_diagnostics,
)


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
        if len(response.generations) != 1 or len(response.generations[0]) != 1:
            return
        message = getattr(response.generations[0][0], "message", None)
        if message is None:
            return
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
        self.observation.update(role="bull", content_presence=presence, **bounded_analyst_output_usage(safe))
        if "finish_reason" in safe:
            self.observation["finish_reason"] = safe["finish_reason"]
