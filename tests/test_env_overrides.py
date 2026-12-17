"""Tests for TRADINGAGENTS_* env-var overlay onto DEFAULT_CONFIG."""

from __future__ import annotations

import importlib

import pytest

import tradingagents.default_config as default_config_module


def _reload_with_env(monkeypatch, **overrides):
    """Set/clear env vars then reload default_config to re-evaluate DEFAULT_CONFIG."""
    for key in list(default_config_module._ENV_OVERRIDES):
        monkeypatch.delenv(key, raising=False)
    for key, val in overrides.items():
        monkeypatch.setenv(key, val)
    return importlib.reload(default_config_module)


def test_no_env_uses_built_in_defaults(monkeypatch):
    dc = _reload_with_env(monkeypatch)
    assert dc.DEFAULT_CONFIG["llm_provider"] == "openai"
    assert dc.DEFAULT_CONFIG["deep_think_llm"] == "gpt-6.3-astra"
    assert dc.DEFAULT_CONFIG["quick_think_llm"] == "gpt-6.3-astra"
    assert dc.DEFAULT_CONFIG["backend_url"] is None
    assert dc.DEFAULT_CONFIG["max_debate_rounds"] == 1
    assert dc.DEFAULT_CONFIG["checkpoint_enabled"] is False


def test_string_overrides(monkeypatch):
    dc = _reload_with_env(
        monkeypatch,
        TRADINGAGENTS_LLM_PROVIDER="google",
        TRADINGAGENTS_DEEP_THINK_LLM="gemini-3-pro-preview",
        TRADINGAGENTS_QUICK_THINK_LLM="gemini-3-flash-preview",
        TRADINGAGENTS_LLM_BACKEND_URL="https://example.invalid/v1",
        TRADINGAGENTS_OUTPUT_LANGUAGE="Chinese",
    )
    assert dc.DEFAULT_CONFIG["llm_provider"] == "google"
    assert dc.DEFAULT_CONFIG["deep_think_llm"] == "gemini-3-pro-preview"
    assert dc.DEFAULT_CONFIG["quick_think_llm"] == "gemini-3-flash-preview"
    assert dc.DEFAULT_CONFIG["backend_url"] == "https://example.invalid/v1"
    assert dc.DEFAULT_CONFIG["output_language"] == "Chinese"


def test_capability_routing_overrides_keep_tushare_token_out_of_config(monkeypatch):
    dc = _reload_with_env(
        monkeypatch,
        TRADINGAGENTS_MAINLAND_CAPABILITY_ROUTING_MODE="qualified_v1",
        TRADINGAGENTS_TUSHARE_ENABLED_CAPABILITIES="statements,name_events",
        TRADINGAGENTS_TUSHARE_QUALIFICATION_PROFILE="cn-a-2000-20260729-v1",
        TRADINGAGENTS_TUSHARE_ACCOUNT_SCOPE_LABEL="personal-research-primary",
        TRADINGAGENTS_TUSHARE_CALLS_PER_MINUTE="40",
        TRADINGAGENTS_TUSHARE_OPERATOR_SAFETY_CEILING_CALLS_PER_MINUTE="30",
    )

    assert dc.DEFAULT_CONFIG["mainland_capability_routing_mode"] == "qualified_v1"
    assert dc.DEFAULT_CONFIG["tushare_enabled_capabilities"] == (
        "statements,name_events"
    )
    assert dc.DEFAULT_CONFIG["tushare_calls_per_minute"] == 40
    assert dc.DEFAULT_CONFIG[
        "tushare_operator_safety_ceiling_calls_per_minute"
    ] == 30
    assert "tushare_token" not in dc.DEFAULT_CONFIG


def test_crypto_identity_registry_overrides_are_separate(monkeypatch):
    dc = _reload_with_env(
        monkeypatch,
        TRADINGAGENTS_CRYPTO_IDENTITY_REGISTRY_PATH="crypto-registry.json",
        TRADINGAGENTS_CRYPTO_IDENTITY_REGISTRY_SHA256="a" * 64,
    )

    assert dc.DEFAULT_CONFIG["crypto_identity_registry_path"] == (
        "crypto-registry.json"
    )
    assert dc.DEFAULT_CONFIG["crypto_identity_registry_sha256"] == "a" * 64
    assert dc.DEFAULT_CONFIG["instrument_identity_registry_path"] is None
    assert dc.DEFAULT_CONFIG["instrument_identity_registry_sha256"] is None
    assert dc.DEFAULT_CONFIG["market_data_vendors"]["cn_a"][
        "core_stock_apis"
    ] == "akshare,baostock,yfinance"


@pytest.mark.parametrize(
    ("override", "configured_key", "missing_key"),
    (
        (
            {"TRADINGAGENTS_CRYPTO_IDENTITY_REGISTRY_PATH": "custom.json"},
            "crypto_identity_registry_path",
            "crypto_identity_registry_sha256",
        ),
        (
            {"TRADINGAGENTS_CRYPTO_IDENTITY_REGISTRY_SHA256": "b" * 64},
            "crypto_identity_registry_sha256",
            "crypto_identity_registry_path",
        ),
    ),
)
def test_partial_crypto_registry_environment_override_does_not_mix_pins(
    monkeypatch,
    override,
    configured_key,
    missing_key,
):
    try:
        dc = _reload_with_env(monkeypatch, **override)

        assert dc.DEFAULT_CONFIG[configured_key] == next(iter(override.values()))
        assert dc.DEFAULT_CONFIG[missing_key] is None
    finally:
        for key in override:
            monkeypatch.delenv(key, raising=False)
        importlib.reload(default_config_module)


def test_int_coercion(monkeypatch):
    dc = _reload_with_env(
        monkeypatch,
        TRADINGAGENTS_MAX_DEBATE_ROUNDS="3",
        TRADINGAGENTS_MAX_RISK_ROUNDS="2",
    )
    assert dc.DEFAULT_CONFIG["max_debate_rounds"] == 3
    assert isinstance(dc.DEFAULT_CONFIG["max_debate_rounds"], int)
    assert dc.DEFAULT_CONFIG["max_risk_discuss_rounds"] == 2
    assert isinstance(dc.DEFAULT_CONFIG["max_risk_discuss_rounds"], int)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("true", True), ("True", True), ("1", True), ("yes", True), ("on", True),
        ("false", False), ("False", False), ("0", False), ("no", False), ("off", False),
    ],
)
def test_bool_coercion(monkeypatch, raw, expected):
    dc = _reload_with_env(monkeypatch, TRADINGAGENTS_CHECKPOINT_ENABLED=raw)
    assert dc.DEFAULT_CONFIG["checkpoint_enabled"] is expected


def test_reasoning_thinking_overrides(monkeypatch):
    """The provider reasoning/thinking knobs are env-configurable (non-interactive runs)."""
    dc = _reload_with_env(
        monkeypatch,
        TRADINGAGENTS_OPENAI_REASONING_EFFORT="high",
        TRADINGAGENTS_GOOGLE_THINKING_LEVEL="minimal",
        TRADINGAGENTS_ANTHROPIC_EFFORT="low",
    )
    assert dc.DEFAULT_CONFIG["openai_reasoning_effort"] == "high"
    assert dc.DEFAULT_CONFIG["google_thinking_level"] == "minimal"
    assert dc.DEFAULT_CONFIG["anthropic_effort"] == "low"


def test_reasoning_effort_defaults_to_none(monkeypatch):
    """Unset reasoning/thinking knobs stay None so each provider uses its own default."""
    dc = _reload_with_env(monkeypatch)
    assert dc.DEFAULT_CONFIG["openai_reasoning_effort"] is None
    assert dc.DEFAULT_CONFIG["google_thinking_level"] is None
    assert dc.DEFAULT_CONFIG["anthropic_effort"] is None


def test_empty_env_value_is_passthrough(monkeypatch):
    """Empty TRADINGAGENTS_* values must not clobber the built-in default."""
    dc = _reload_with_env(
        monkeypatch,
        TRADINGAGENTS_LLM_PROVIDER="",
        TRADINGAGENTS_MAX_DEBATE_ROUNDS="",
    )
    assert dc.DEFAULT_CONFIG["llm_provider"] == "openai"
    assert dc.DEFAULT_CONFIG["max_debate_rounds"] == 1


def test_invalid_int_raises(monkeypatch):
    """Garbage int values should surface a ValueError at import, not silently misconfigure."""
    monkeypatch.setenv("TRADINGAGENTS_MAX_DEBATE_ROUNDS", "not-a-number")
    with pytest.raises(ValueError, match="TRADINGAGENTS_MAX_DEBATE_ROUNDS"):
        importlib.reload(default_config_module)
    # Restore module state for subsequent tests in this process
    monkeypatch.delenv("TRADINGAGENTS_MAX_DEBATE_ROUNDS", raising=False)
    importlib.reload(default_config_module)


@pytest.mark.parametrize("bad", ["treu", "flase", "maybe", "2", "enabled"])
def test_invalid_bool_raises(monkeypatch, bad):
    """A misspelled boolean must fail loudly (like ints) instead of silently False."""
    monkeypatch.setenv("TRADINGAGENTS_CHECKPOINT_ENABLED", bad)
    with pytest.raises(ValueError, match="TRADINGAGENTS_CHECKPOINT_ENABLED"):
        importlib.reload(default_config_module)
    monkeypatch.delenv("TRADINGAGENTS_CHECKPOINT_ENABLED", raising=False)
    importlib.reload(default_config_module)


def test_unknown_env_var_is_ignored(monkeypatch):
    """Env vars outside _ENV_OVERRIDES must not bleed into DEFAULT_CONFIG."""
    dc = _reload_with_env(
        monkeypatch,
        TRADINGAGENTS_NONEXISTENT_KEY="oops",
    )
    assert "nonexistent_key" not in dc.DEFAULT_CONFIG
