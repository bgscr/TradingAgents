"""Model defaults for native OpenAI Responses in the general graph."""

import os
from collections.abc import Mapping

MODEL = "gpt-6.3-astra"
QUICK_EFFORT = "medium"
DEEP_EFFORT = "high"
DEFAULT_OUTPUT_TOKENS = 8192
MAX_OUTPUT_TOKENS = 128_000


def native_endpoint(url: str | None) -> bool:
    """Never select native Astra settings for a caller's compatible gateway."""
    endpoint = url or os.getenv("OPENAI_API_BASE") or os.getenv("OPENAI_BASE_URL")
    return not endpoint or endpoint.rstrip("/") == "https://api.openai.com/v1"


def supports_output_limit(config: Mapping) -> bool:
    """A shared cap must be supported by both lanes. Keep bounded profiles separate."""
    return (
        str(config.get("llm_provider", "")).lower() == "openai"
        and config.get("quick_think_llm") == config.get("deep_think_llm") == MODEL
        and config.get("analysis_budget_enabled", False) is False
        and native_endpoint(config.get("backend_url"))
    )
