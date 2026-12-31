"""Pure route and limit checks for the explicitly selected personal OpenAI pilot."""

from collections.abc import Mapping
from typing import Literal, cast, get_args

from .personal_openai_profiles import ASTRA, PersonalProfile, selected_mode

# Exact trust boundary for this pilot. Never infer a URL or normalize an override.
BASE_URL = "https://api.openai.com/v1"
SOL = PersonalProfile("gpt-6.2-sol", "medium", "medium", allow_unslotted=True)


def selected_profile(config: Mapping[str, object]) -> PersonalProfile:
    """Only the two explicit selectors can choose a profile."""
    return ASTRA if selected_mode(config) == "astra" else SOL


def bound_route(config: Mapping[str, object]) -> bool:
    """Check route identity only. This grants no permission to send or fall back."""
    try:
        profile = selected_profile(config)
    except ValueError:
        return False
    expected = {
        "quick_think_llm": profile.model,
        "deep_think_llm": profile.model,
        "data_usage_mode": "personal_research",
        "personal_mode": "full",
        "llm_provider": "openai",
        "backend_url": BASE_URL,
    }
    for key, target in expected.items():
        value = config.get(key)
        if type(value) is not str or value != target:
            return False
    return True


OpenAILimitTag = Literal[
    "credit_balance_exhausted",
    "api_key_spend_limit_exceeded",
    "project_spend_limit_exceeded",
    "organization_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
    "insufficient_quota",
    "rate_limit_exceeded",
    "rate_limit_error",
    "tokens",
    "requests",
    "unknown",
]
_KNOWN_TAGS = frozenset(get_args(OpenAILimitTag))
_SPECIFIC_LIMITS = frozenset({
    "api_key_spend_limit_exceeded",
    "project_spend_limit_exceeded",
    "organization_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
    "credit_balance_exhausted",
})
LIMIT_STOP_REASONS = frozenset({"openai_" + tag for tag in _SPECIFIC_LIMITS} | {
    "openai_insufficient_quota", "openai_rate_limited", "openai_limit_unknown",
})


def limit_tag(value: object) -> OpenAILimitTag:
    if type(value) is str and value in _KNOWN_TAGS:
        return cast(OpenAILimitTag, value)
    return "unknown"


def limit_reason(code: object, error_type: object) -> str:
    """A specific balance or spend limit refines quota. Conflicting signals stay unknown."""
    tags = {limit_tag(code), limit_tag(error_type)}
    specific = tags & _SPECIFIC_LIMITS
    rate = bool(tags & {"rate_limit_exceeded", "rate_limit_error"})
    if len(specific) == 1 and not rate:
        return "openai_" + next(iter(specific))
    if not specific:
        if "insufficient_quota" in tags:
            return "openai_limit_unknown" if rate else "openai_insufficient_quota"
        if rate:
            return "openai_rate_limited"
    return "openai_limit_unknown"
