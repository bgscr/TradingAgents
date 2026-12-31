"""Explicit model choices for personal research. No routing or credential access."""

from collections.abc import Mapping
from typing import Literal, NamedTuple


class PersonalProfile(NamedTuple):
    model: str
    quick: str
    deep: str
    service_tier: Literal["default"] | None = None
    allow_unslotted: bool = False

    def effort(self, slot: str | None) -> str:
        """Astra requires the graph to identify the client responsible for the call."""
        if slot is None and self.allow_unslotted:
            return self.quick
        if type(slot) is str:
            if slot == "quick":
                return self.quick
            if slot == "deep":
                return self.deep
        raise ValueError("personal_openai_configuration_required")


ASTRA = PersonalProfile("gpt-6.3-astra", "medium", "high", service_tier="default")


def requested(config: Mapping[str, object]) -> bool:
    """Malformed selectors must reach validation instead of falling through to defaults."""
    return any(
        config.get(key, False) is not False
        for key in ("personal_openai_sol", "personal_openai_astra")
    )


def selected_mode(config: Mapping[str, object]) -> Literal["sol", "astra"]:
    sol = config.get("personal_openai_sol", False)
    astra = config.get("personal_openai_astra", False)
    if sol is True and astra is False:
        return "sol"
    if astra is True and sol is False:
        return "astra"
    raise ValueError("personal_openai_configuration_required")
