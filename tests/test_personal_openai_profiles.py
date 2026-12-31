"""Offline selection and client-slot contracts, independent of any provider SDK."""

import pytest

from tradingagents.personal_openai_profiles import ASTRA, PersonalProfile, requested, selected_mode


@pytest.mark.parametrize("mode", ["sol", "astra"])
def test_only_explicit_boolean_selects_a_mode(mode):
    config = {"personal_openai_" + mode: True}
    assert requested(config)
    assert selected_mode(config) == mode
    assert config == {"personal_openai_" + mode: True}


@pytest.mark.parametrize("value", [None, 0, 1, "true", "", [], {}])
@pytest.mark.parametrize("mode", ["sol", "astra"])
def test_malformed_selection_cannot_fall_through(value, mode):
    config = {"personal_openai_" + mode: value}
    assert requested(config)
    with pytest.raises(ValueError, match="^personal_openai_configuration_required$"):
        selected_mode(config)


def test_neither_model_names_nor_effort_can_enable_an_opt_in():
    config = {"quick_think_llm": ASTRA.model, "openai_reasoning_effort": "high"}
    assert not requested(config)
    with pytest.raises(ValueError):
        selected_mode(config)
    config.update(personal_openai_sol=False, personal_openai_astra=False)
    assert not requested(config)
    config.update(personal_openai_sol=True, personal_openai_astra=True)
    assert requested(config)
    with pytest.raises(ValueError):
        selected_mode(config)


def test_standard_astra_and_legacy_unslotted_profile():
    assert ASTRA.model == "gpt-6.3-astra"
    assert ASTRA.service_tier == "default"
    assert (ASTRA.effort("quick"), ASTRA.effort("deep")) == ("medium", "high")
    legacy = PersonalProfile("existing", "medium", "medium", allow_unslotted=True)
    assert legacy.effort(None) == legacy.effort("quick") == legacy.effort("deep")
    assert legacy.service_tier is None


@pytest.mark.parametrize("slot", [None, "", "high", "Quick", "research", 1, False])
def test_astra_rejects_absent_or_unknown_slots(slot):
    with pytest.raises(ValueError, match="^personal_openai_configuration_required$"):
        ASTRA.effort(slot)
