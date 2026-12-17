import datetime
import importlib
import json
import os
import re
import time
from collections import deque
from collections.abc import Callable, Mapping
from contextlib import ExitStack, nullcontext, suppress
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import typer
from rich.align import Align
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.rule import Rule

from cli.announcements import display_announcements, fetch_announcements
from cli.config import announcements_enabled
from cli.console_encoding import configure_utf8_stdio
from cli.run_display import create_run_display
from cli.run_progress import StateProgressTracker, message_key
from cli.runtime_artifacts import (
    ActiveRuntimeArtifactRunError,
    RuntimeArtifactWriter,
    collect_runtime_artifacts,
    persist_runtime_artifact,
)
from cli.stats_handler import StatsCallbackHandler
from cli.utils import (
    ask_anthropic_effort,
    ask_gemini_thinking_config,
    ask_glm_region,
    ask_minimax_region,
    ask_openai_reasoning_effort,
    ask_output_language,
    ask_qwen_region,
    confirm_ollama_endpoint,
    detect_asset_type,
    ensure_api_key,
    get_ticker,
    prompt_openai_compatible_url,
    resolve_backend_url,
    select_analysts,
    select_deep_thinking_agent,
    select_llm_provider,
    select_research_depth,
    select_shallow_thinking_agent,
)
from tradingagents.analysis_budget import checkpoint_storage_directory
from tradingagents.asset_configuration import (
    RunAssetConfigurationError,
    resolve_run_asset_configuration,
)
from tradingagents.capability_routing import (
    MainlandCapabilityRoutingDisposition,
    MainlandCapabilityRoutingFailure,
    MainlandCapabilityRoutingFailureReason,
    MainlandCapabilityRoutingPlan,
    MainlandCapabilityRoutingPreflightError,
    TushareCapability,
    capability_routing_configuration_is_explicit,
    is_mainland_equity_configuration,
    mainland_capability_routing_failure,
    preflight_mainland_capability_routing,
    prepare_mainland_temporal_capability_routing_plan,
)
from tradingagents.dataflows.market_snapshot import authoritative_snapshot_run
from tradingagents.dataflows.symbol_utils import resolve_mainland_instrument
from tradingagents.default_config import DEFAULT_CONFIG, require_runtime_profile_loading
from tradingagents.evidence import (
    EvidencePreflightResult,
    EvidenceState,
    SourceAcquisitionAvailable,
    SourceArtifact,
    analysis_outcome_publication,
    asset_configuration_failure_evidence,
    stable_acquisition_source_ref,
)
from tradingagents.graph.analyst_execution import (
    AnalystWallTimeTracker,
    build_analyst_execution_plan,
    get_initial_analyst_node,
)
from tradingagents.graph.evidence_gate import create_preflight_gate_node
from tradingagents.graph.financial_tools import QualifiedFinancialRoutingComposition
from tradingagents.graph.propagation import Propagator
from tradingagents.graph.trading_graph import CheckpointSession, TradingAgentsGraph
from tradingagents.qualified_routing_composition import (
    PRODUCTION_QUALIFIED_ROUTING_FACTORY_CONTRACT_VERSION,
    ProductionQualifiedCalendarPreflightReceipt,
    RegisteredProductionQualifiedRoutingComposition,
    build_production_qualified_routing_composition_blueprint,
    build_registered_production_qualified_routing_composition,
    preflight_production_qualified_calendar_reader,
    production_qualified_routing_dependency_availability,
    production_qualified_routing_provider_source_coverage,
)
from tradingagents.recorded_replay import (
    DEFAULT_RECORDED_FIXTURE_MANIFEST,
    load_recorded_run_fixtures,
    replay_recorded_run,
)
from tradingagents.reporting import write_report_tree
from tradingagents.strategy_registry import create_production_decision_policy
from tradingagents.terminal_contract import configuration_digest

configure_utf8_stdio()
console = Console()

app = typer.Typer(
    name="TradingAgents",
    help="TradingAgents CLI: Multi-Agents LLM Financial Trading Framework",
    add_completion=True,  # Enable shell completion
    invoke_without_command=True,
    no_args_is_help=False,
)


CHINA_A_ENHANCEMENT_PRESETS = {
    "basic": "Basic - current behavior, no extra China A-share enhancement",
    "flow_sentiment": "Flow and sentiment - fund flow, Dragon-Tiger, margin, heat",
    "announcements": "Announcements - disclosures, dividends, buybacks, major events",
    "industry_policy": "Industry and policy - sector, concept, policy context",
    "all": "All enhancements - flow, announcements, industry, and policy context",
}

CHINA_A_ENHANCEMENT_ALIASES = {
    "1": "basic",
    "2": "flow_sentiment",
    "3": "announcements",
    "4": "industry_policy",
    "5": "all",
}

CHINA_A_B_SHARE_PREFIXES = ("900", "200")

_ERROR_DIAGNOSTICS_CONTRACT_VERSION = "1.0"
_MAX_ERROR_CHAIN_ENTRIES = 8
_MAX_ERROR_MESSAGE_CHARS = 500
_ERROR_URL_RE = re.compile(
    r"\b[a-z][a-z0-9+.-]*://[^\s<>'\"]+",
    re.IGNORECASE,
)
_ERROR_SECRET_ENV_RE = re.compile(
    r"(?:^|_)(?:API_?KEY|KEY|TOKEN|SECRET|PASSWORD|PASSWD|AUTHORIZATION|AUTH|"
    r"COOKIE|CREDENTIALS?|PRIVATE_KEY)(?:$|_)",
    re.IGNORECASE,
)
_ERROR_SECRET_HEADER_RE = re.compile(
    r"\b(authorization|proxy-authorization|cookie|set-cookie)\s*([:=])\s*[^\r\n]+",
    re.IGNORECASE,
)
_ERROR_BEARER_TOKEN_RE = re.compile(
    r"\b(bearer|basic)\s+[a-z0-9._~+/=-]+",
    re.IGNORECASE,
)
_QUALIFIED_ROUTING_FACTORY_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$"
)
_QUALIFIED_ROUTING_FACTORY_CONFIG_KEY = (
    "_qualified_routing_composition_factory"
)


@dataclass(frozen=True, slots=True)
class QualifiedRoutingCompositionFactoryRegistration:
    """One immutable host-owned built-in composition factory registration."""

    identity: str
    factory: Callable[..., object]


BUILTIN_QUALIFIED_ROUTING_COMPOSITION_FACTORY = (
    QualifiedRoutingCompositionFactoryRegistration(
        identity=PRODUCTION_QUALIFIED_ROUTING_FACTORY_CONTRACT_VERSION,
        factory=build_registered_production_qualified_routing_composition,
    )
)

_UNSAFE_QUALIFIED_ROUTING_CONFIG_VALUE = object()
_UNSAFE_QUALIFIED_ROUTING_CONFIG_KEY_MARKERS = (
    "credential",
    "password",
    "passwd",
    "payload",
    "raw_error",
    "raw_provider_error",
    "raw_exception",
    "authorization",
    "cookie",
    "secret",
    "token",
    "api_key",
    "apikey",
)


def _unsafe_qualified_routing_config_key(key: object) -> bool:
    try:
        normalized_key = str(key).strip().casefold().replace("-", "_")
    except Exception:
        return True
    return any(
        marker in normalized_key
        for marker in _UNSAFE_QUALIFIED_ROUTING_CONFIG_KEY_MARKERS
    )


def _safe_qualified_routing_config_value(
    value: object,
    *,
    seen: frozenset[int] = frozenset(),
) -> object:
    if isinstance(value, BaseException | bytes | bytearray | memoryview):
        return _UNSAFE_QUALIFIED_ROUTING_CONFIG_VALUE
    if isinstance(value, str):
        if (
            ("?" in value and "://" in value)
            or _ERROR_BEARER_TOKEN_RE.search(value) is not None
        ):
            return _UNSAFE_QUALIFIED_ROUTING_CONFIG_VALUE
        return value
    if isinstance(value, Mapping):
        identity = id(value)
        if identity in seen:
            return _UNSAFE_QUALIFIED_ROUTING_CONFIG_VALUE
        nested_seen = seen | {identity}
        try:
            items = tuple(value.items())
        except Exception:
            return _UNSAFE_QUALIFIED_ROUTING_CONFIG_VALUE
        projected: dict[object, object] = {}
        for key, nested_value in items:
            if _unsafe_qualified_routing_config_key(key):
                continue
            safe_value = _safe_qualified_routing_config_value(
                nested_value,
                seen=nested_seen,
            )
            if safe_value is not _UNSAFE_QUALIFIED_ROUTING_CONFIG_VALUE:
                projected[key] = safe_value
        if items and not projected:
            return _UNSAFE_QUALIFIED_ROUTING_CONFIG_VALUE
        return projected
    if isinstance(value, (list, tuple, set, frozenset)):
        identity = id(value)
        if identity in seen:
            return _UNSAFE_QUALIFIED_ROUTING_CONFIG_VALUE
        nested_seen = seen | {identity}
        try:
            projected_items = tuple(
                safe_value
                for item in value
                for safe_value in (
                    _safe_qualified_routing_config_value(item, seen=nested_seen),
                )
                if safe_value is not _UNSAFE_QUALIFIED_ROUTING_CONFIG_VALUE
            )
            if isinstance(value, list):
                return list(projected_items)
            if isinstance(value, set):
                return set(projected_items)
            if isinstance(value, frozenset):
                return frozenset(projected_items)
            return projected_items
        except Exception:
            return _UNSAFE_QUALIFIED_ROUTING_CONFIG_VALUE
    if value is None or isinstance(value, (bool, int, float, Path)):
        return value
    return _UNSAFE_QUALIFIED_ROUTING_CONFIG_VALUE


def _safe_qualified_routing_operator_config(
    config: dict[str, Any],
) -> dict[str, Any]:
    """Project operator configuration without references or unsafe material."""

    safe_config: dict[str, Any] = {}
    for key, value in config.items():
        if (
            key == _QUALIFIED_ROUTING_FACTORY_CONFIG_KEY
            or _unsafe_qualified_routing_config_key(key)
        ):
            continue
        safe_value = _safe_qualified_routing_config_value(value)
        if safe_value is not _UNSAFE_QUALIFIED_ROUTING_CONFIG_VALUE:
            safe_config[key] = safe_value
    return safe_config


def _qualified_routing_factory_failure(
    reason: MainlandCapabilityRoutingFailureReason,
) -> None:
    raise MainlandCapabilityRoutingPreflightError(
        mainland_capability_routing_failure(reason)
    ) from None


def _validate_qualified_routing_composition_output(
    composition: object,
    *,
    plan: MainlandCapabilityRoutingPlan,
    expected_blueprint: object | None = None,
) -> object:
    try:
        if isinstance(
            composition,
            RegisteredProductionQualifiedRoutingComposition,
        ):
            valid = (
                composition.blueprint.routing_plan.plan_signature
                == plan.plan_signature
                and composition.blueprint.enabled_capabilities
                == plan.enabled_tushare_capabilities
                and (
                    expected_blueprint is None
                    or composition.blueprint is expected_blueprint
                )
            )
        elif isinstance(composition, QualifiedFinancialRoutingComposition):
            enabled = set(plan.enabled_tushare_capabilities)
            valid = (
                composition.router.routing_plan.plan_signature
                == plan.plan_signature
                and (
                    TushareCapability.STATEMENTS not in enabled
                    or composition.statement_request_factory is not None
                )
                and (
                    TushareCapability.FINANCIAL_INDICATORS not in enabled
                    or composition.indicator_request_factory is not None
                )
            )
        else:
            valid = False
    except Exception:
        valid = False
    if not valid:
        _qualified_routing_factory_failure(
            MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_FACTORY_OUTPUT_INVALID
        )
    return composition
_ERROR_SECRET_FIELD_RE = re.compile(
    r"(?<![\w-])"
    r"(?P<prefix>(?P<key_quote>[\"']?)(?:"
    r"(?i:(?:[a-z0-9]+[_-])*(?:api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"token|password|passwd|client[_-]?secret|secret|credentials?|authorization|"
    r"cookie|set-cookie|key))|"
    r"[A-Za-z0-9]*(?:ApiKey|APIKey|AccessToken|RefreshToken|Token|Password|Passwd|"
    r"ClientSecret|Secret|Credentials?|Authorization|Cookie|Key)"
    r")(?P=key_quote)\s*[:=]\s*)",
)


def is_mainland_ticker(ticker: str) -> bool:
    instrument = resolve_mainland_instrument(ticker)
    if instrument is None:
        return False
    return not instrument.akshare_code.startswith(CHINA_A_B_SHARE_PREFIXES)


def is_china_a_ticker(ticker: str) -> bool:
    """Return whether company-only China equity enhancements apply."""
    instrument = resolve_mainland_instrument(ticker)
    return (
        instrument is not None
        and instrument.instrument_kind == "equity"
        and is_mainland_ticker(ticker)
    )


def select_china_a_enhancement_preset() -> str:
    console.print("[bold]China A-share enhancement preset[/bold]")
    for idx, (value, label) in enumerate(CHINA_A_ENHANCEMENT_PRESETS.items(), start=1):
        console.print(f"  {idx}. {value} - {label}")

    while True:
        raw = typer.prompt(
            "Select preset",
            default="1",
        ).strip().lower()
        choice = CHINA_A_ENHANCEMENT_ALIASES.get(raw, raw)
        if choice in CHINA_A_ENHANCEMENT_PRESETS:
            return choice
        console.print(
            "[red]Invalid preset. Choose 1-5 or one of: "
            + ", ".join(CHINA_A_ENHANCEMENT_PRESETS)
            + "[/red]"
        )


# Create a deque to store recent messages with a maximum length
class MessageBuffer:
    # Fixed teams that always run (not user-selectable)
    FIXED_AGENTS = {
        "Research Team": ["Bull Researcher", "Bear Researcher", "Research Manager"],
        "Trading Team": ["Trader"],
        "Risk Management": ["Aggressive Analyst", "Neutral Analyst", "Conservative Analyst"],
        "Portfolio Management": ["Portfolio Manager"],
    }

    # Analyst name mapping
    ANALYST_MAPPING = {
        "market": "Market Analyst",
        "social": "Sentiment Analyst",
        "news": "News Analyst",
        "fundamentals": "Fundamentals Analyst",
    }

    # Report section mapping: section -> (analyst_key for filtering, finalizing_agent)
    # analyst_key: which analyst selection controls this section (None = always included)
    # finalizing_agent: which agent must be "completed" for this report to count as done
    REPORT_SECTIONS = {
        "market_report": ("market", "Market Analyst"),
        "sentiment_report": ("social", "Sentiment Analyst"),
        "news_report": ("news", "News Analyst"),
        "fundamentals_report": ("fundamentals", "Fundamentals Analyst"),
        "investment_plan": (None, "Research Manager"),
        "trader_investment_plan": (None, "Trader"),
        "final_trade_decision": (None, "Portfolio Manager"),
        "analysis_outcome": (None, "Portfolio Manager"),
    }

    def __init__(self, max_length=100):
        self.messages = deque(maxlen=max_length)
        self.tool_calls = deque(maxlen=max_length)
        self.current_report = None
        self.final_report = None  # Store the complete final report
        self.agent_status = {}
        self.current_agent = None
        self.report_sections = {}
        self.analyst_submissions = {}
        self.selected_analysts = []
        self._processed_message_ids = set()

    def init_for_analysis(self, selected_analysts):
        """Initialize agent status and report sections based on selected analysts.

        Args:
            selected_analysts: List of analyst type strings (e.g., ["market", "news"])
        """
        self.selected_analysts = [a.lower() for a in selected_analysts]

        # Build agent_status dynamically
        self.agent_status = {}

        # Add selected analysts
        for analyst_key in self.selected_analysts:
            if analyst_key in self.ANALYST_MAPPING:
                self.agent_status[self.ANALYST_MAPPING[analyst_key]] = "pending"

        # Add fixed teams
        for team_agents in self.FIXED_AGENTS.values():
            for agent in team_agents:
                self.agent_status[agent] = "pending"

        # Build report_sections dynamically
        self.report_sections = {}
        self.analyst_submissions = {}
        for section, (analyst_key, _) in self.REPORT_SECTIONS.items():
            if analyst_key is None or analyst_key in self.selected_analysts:
                self.report_sections[section] = None

        # Reset other state
        self.current_report = None
        self.final_report = None
        self.current_agent = None
        self.messages.clear()
        self.tool_calls.clear()
        self._processed_message_ids.clear()

    def get_completed_reports_count(self):
        """Count reports that are finalized (their finalizing agent is completed).

        A report is considered complete when:
        1. The report section has content (not None), AND
        2. The agent responsible for finalizing that report has status "completed"

        This prevents interim updates (like debate rounds) from counting as completed.
        """
        count = 0
        for section in self.report_sections:
            if section not in self.REPORT_SECTIONS:
                continue
            _, finalizing_agent = self.REPORT_SECTIONS[section]
            # Report is complete if it has content AND its finalizing agent is done
            has_content = self.report_sections.get(section) is not None
            agent_done = self.agent_status.get(finalizing_agent) == "completed"
            if has_content and agent_done:
                count += 1
        return count

    def add_message(self, message_type, content):
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        self.messages.append((timestamp, message_type, content))

    def add_tool_call(self, tool_name, args):
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        self.tool_calls.append((timestamp, tool_name, args))

    def update_agent_status(self, agent, status):
        if agent in self.agent_status:
            self.agent_status[agent] = status
            self.current_agent = agent

    def update_report_section(self, section_name, content) -> bool:
        if section_name not in self.report_sections:
            return False
        if self.report_sections[section_name] == content:
            return False
        self.report_sections[section_name] = content
        self._update_current_report()
        return True

    def _update_current_report(self):
        # For the panel display, only show the most recently updated section
        latest_section = None
        latest_content = None

        # Find the most recently updated section
        for section, content in self.report_sections.items():
            if content is not None:
                latest_section = section
                latest_content = content

        if latest_section and latest_content:
            # Format the current section for display
            section_titles = {
                "market_report": "Market Analysis",
                "sentiment_report": "Social Sentiment",
                "news_report": "News Analysis",
                "fundamentals_report": "Fundamentals Analysis",
                "investment_plan": "Research Advisory Commentary",
                "trader_investment_plan": "Trader Advisory Commentary",
                "final_trade_decision": "Portfolio Management Decision",
                "analysis_outcome": "Analysis Outcome",
            }
            self.current_report = (
                f"### {section_titles[latest_section]}\n{latest_content}"
            )

        # Update the final complete report
        self._update_final_report()

    def _update_final_report(self):
        report_parts = []

        # Analyst Team Reports - use .get() to handle missing sections
        analyst_sections = ["market_report", "sentiment_report", "news_report", "fundamentals_report"]
        if any(self.report_sections.get(section) for section in analyst_sections):
            report_parts.append("## Analyst Team Reports")
            if self.report_sections.get("market_report"):
                report_parts.append(
                    f"### Market Analysis\n{self.report_sections['market_report']}"
                )
            if self.report_sections.get("sentiment_report"):
                report_parts.append(
                    f"### Social Sentiment\n{self.report_sections['sentiment_report']}"
                )
            if self.report_sections.get("news_report"):
                report_parts.append(
                    f"### News Analysis\n{self.report_sections['news_report']}"
                )
            if self.report_sections.get("fundamentals_report"):
                report_parts.append(
                    f"### Fundamentals Analysis\n{self.report_sections['fundamentals_report']}"
                )

        # Research Team Reports
        if self.report_sections.get("investment_plan"):
            report_parts.append("## Research Advisory Commentary")
            report_parts.append(f"{self.report_sections['investment_plan']}")

        # Trading Team Reports
        if self.report_sections.get("trader_investment_plan"):
            report_parts.append("## Trader Advisory Commentary")
            report_parts.append(f"{self.report_sections['trader_investment_plan']}")

        # Analysis outcome or Portfolio Management Decision
        if self.report_sections.get("analysis_outcome"):
            report_parts.append("## Analysis Outcome")
            report_parts.append(f"{self.report_sections['analysis_outcome']}")
        elif self.report_sections.get("final_trade_decision"):
            report_parts.append("## Portfolio Management Decision")
            report_parts.append(f"{self.report_sections['final_trade_decision']}")

        self.final_report = "\n\n".join(report_parts) if report_parts else None


message_buffer = MessageBuffer()




def get_user_selections():
    """Get all user selections before starting the analysis display."""
    require_runtime_profile_loading()
    if os.environ.get("TRADINGAGENTS_PROTECTION_CONTEXT"):
        from tradingagents.runtime_protection_handoff import validate_protected_configuration

        validate_protected_configuration(DEFAULT_CONFIG, phase="step4")
    # Display ASCII art welcome message
    with open(Path(__file__).parent / "static" / "welcome.txt", encoding="utf-8") as f:
        welcome_ascii = f.read()

    # Create welcome box content
    welcome_content = f"{welcome_ascii}\n"
    welcome_content += "[bold green]TradingAgents: Multi-Agents LLM Financial Trading Framework - CLI[/bold green]\n\n"
    welcome_content += "[bold]Workflow Steps:[/bold]\n"
    welcome_content += "I. Analyst Team → II. Research Team → III. Trader → IV. Risk Management → V. Portfolio Management\n\n"
    welcome_content += (
        "[dim]Built by [Tauric Research](https://github.com/TauricResearch)[/dim]"
    )

    # Create and center the welcome box
    welcome_box = Panel(
        welcome_content,
        border_style="green",
        padding=(1, 2),
        title="Welcome to TradingAgents",
        subtitle="Multi-Agents LLM Financial Trading Framework",
    )
    console.print(Align.center(welcome_box))
    console.print()
    console.print()  # Add vertical space before announcements

    # Fetch and display announcements (silent on failure)
    announcements = (
        {"announcements": [], "require_attention": False}
        if DEFAULT_CONFIG.get("analysis_budget_enabled", False)
        else fetch_announcements()
    )
    display_announcements(console, announcements)

    # Create a boxed questionnaire for each step
    def create_question_box(title, prompt, default=None):
        box_content = f"[bold]{title}[/bold]\n"
        box_content += f"[dim]{prompt}[/dim]"
        if default:
            box_content += f"\n[dim]Default: {default}[/dim]"
        return Panel(box_content, border_style="blue", padding=(1, 2))

    def thinking_value_or_prompt(env_var, config_key, label, box_title, box_body, prompt_fn):
        """Return the env-configured reasoning/thinking value, or prompt for it.

        When ``env_var`` is set the interactive choice is skipped and the value
        the env overlay placed on DEFAULT_CONFIG is used — mirroring the
        env-precedence rule applied to the other selection steps.
        """
        if os.environ.get(env_var):
            value = DEFAULT_CONFIG[config_key]
            console.print(f"[green]✓ {label} from environment:[/green] {value}")
            return value
        console.print(create_question_box(box_title, box_body))
        return prompt_fn()

    # Step 1: Ticker symbol
    console.print(
        create_question_box(
            "Step 1: Ticker Symbol",
            "Enter the ticker, with exchange suffix when needed (e.g. SPY, 0700.HK, BTC-USD)",
            "SPY",
        )
    )
    selected_ticker = get_ticker()
    asset_type = detect_asset_type(selected_ticker)
    china_a_enhancement_preset = "basic"
    if is_china_a_ticker(selected_ticker):
        console.print(
            create_question_box(
                "Step 1b: China A-share Enhancements",
                "Select additional mainland China data sources for this run",
                "basic",
            )
        )
        china_a_enhancement_preset = select_china_a_enhancement_preset()
    # Only announce when it's not the default stock path, to avoid printing
    # "stock" on every run.
    if asset_type.value != "stock":
        console.print(
            f"[green]Detected asset type:[/green] {asset_type.value}"
        )

    # Step 2: Analysis date
    default_date = _analysis_date_limit(selected_ticker)[0].strftime("%Y-%m-%d")
    console.print(
        create_question_box(
            "Step 2: Analysis Date",
            "Enter the analysis date (YYYY-MM-DD)",
            default_date,
        )
    )
    analysis_date = get_analysis_date(selected_ticker)

    # Step 3: Output language (skipped when set via TRADINGAGENTS_OUTPUT_LANGUAGE)
    if os.environ.get("TRADINGAGENTS_OUTPUT_LANGUAGE"):
        output_language = DEFAULT_CONFIG["output_language"]
        console.print(
            f"[green]✓ Output language from environment:[/green] {output_language}"
        )
    else:
        console.print(
            create_question_box(
                "Step 3: Output Language",
                "Select the language for analyst reports and final decision"
            )
        )
        output_language = ask_output_language()

    # Step 4: Select analysts
    console.print(
        create_question_box(
            "Step 4: Analysts Team", "Select your LLM analyst agents for the analysis"
        )
    )
    selected_analysts = select_analysts(asset_type, selected_ticker)
    if os.environ.get("TRADINGAGENTS_PROTECTION_CONTEXT"):
        from tradingagents.runtime_protection_handoff import confirm_protected_step4

        confirm_protected_step4(
            symbol=selected_ticker,
            analysis_session=analysis_date,
            selected_analysts=[analyst.value for analyst in selected_analysts],
            output_language=output_language,
            configuration=DEFAULT_CONFIG,
        )
    console.print(
        f"[green]Selected analysts:[/green] {', '.join(analyst.value for analyst in selected_analysts)}"
    )

    # Step 5: Research depth (skipped when both round counts are set via env).
    # Research depth maps to the debate + risk round counts; when both are
    # supplied through TRADINGAGENTS_MAX_DEBATE_ROUNDS / _MAX_RISK_ROUNDS we keep
    # the run non-interactive and honor the env values (#977).
    depth_from_env = bool(os.environ.get("TRADINGAGENTS_MAX_DEBATE_ROUNDS")) and bool(
        os.environ.get("TRADINGAGENTS_MAX_RISK_ROUNDS")
    )
    if depth_from_env:
        selected_research_depth = DEFAULT_CONFIG["max_debate_rounds"]
        console.print(
            f"[green]✓ Research depth from environment:[/green] "
            f"{DEFAULT_CONFIG['max_debate_rounds']} debate / "
            f"{DEFAULT_CONFIG['max_risk_discuss_rounds']} risk rounds"
        )
    else:
        console.print(
            create_question_box(
                "Step 5: Research Depth", "Select your research depth level"
            )
        )
        selected_research_depth = select_research_depth()

    # Step 6: LLM Provider (skipped when set via TRADINGAGENTS_LLM_PROVIDER).
    # The backend URL comes from TRADINGAGENTS_LLM_BACKEND_URL when set,
    # otherwise the provider's default endpoint — the same value the menu
    # would have picked.
    provider_from_env = bool(os.environ.get("TRADINGAGENTS_LLM_PROVIDER"))
    if provider_from_env:
        selected_llm_provider = DEFAULT_CONFIG["llm_provider"].lower()
        backend_url = resolve_backend_url(
            selected_llm_provider, env_url=DEFAULT_CONFIG["backend_url"]
        )
        console.print(f"[green]✓ LLM provider from environment:[/green] {selected_llm_provider}")
        console.print(f"[green]✓ Backend URL:[/green] {backend_url}")
        # Still confirm/persist the API key so the run doesn't fail later.
        ensure_api_key(selected_llm_provider)
    else:
        console.print(
            create_question_box(
                "Step 6: LLM Provider", "Select your LLM provider"
            )
        )
        selected_llm_provider, backend_url = select_llm_provider()

        # Providers with regional endpoints prompt for the region as a secondary
        # step so the main dropdown stays clean (mainland China and international
        # accounts cannot share API keys).
        if selected_llm_provider == "qwen":
            selected_llm_provider, backend_url = ask_qwen_region()
        elif selected_llm_provider == "minimax":
            selected_llm_provider, backend_url = ask_minimax_region()
        elif selected_llm_provider == "glm":
            selected_llm_provider, backend_url = ask_glm_region()

        # Honor an explicit env backend URL even when the provider was chosen
        # interactively, so it isn't overwritten by the menu default (#978).
        backend_url = resolve_backend_url(
            selected_llm_provider, backend_url, env_url=DEFAULT_CONFIG["backend_url"]
        )

        # The generic OpenAI-compatible endpoint has no default; ask for it if
        # neither the menu nor the environment supplied one.
        if selected_llm_provider == "openai_compatible" and not backend_url:
            backend_url = prompt_openai_compatible_url()

        # For Ollama, surface the resolved endpoint (OLLAMA_BASE_URL vs default)
        # before model selection so it's obvious where we're connecting.
        if selected_llm_provider == "ollama":
            confirm_ollama_endpoint(backend_url)

        # Confirm the provider's API key is present; prompt the user to paste
        # one and persist it to .env if it's missing, so the analysis run
        # doesn't fail later at the first API call.
        ensure_api_key(selected_llm_provider)

    # Step 7: Thinking agents (skipped when either model is set via environment)
    if os.environ.get("TRADINGAGENTS_QUICK_THINK_LLM") or os.environ.get("TRADINGAGENTS_DEEP_THINK_LLM"):
        selected_shallow_thinker = DEFAULT_CONFIG["quick_think_llm"]
        selected_deep_thinker = DEFAULT_CONFIG["deep_think_llm"]
        console.print(
            f"[green]✓ Thinking agents from environment:[/green] "
            f"quick={selected_shallow_thinker}, deep={selected_deep_thinker}"
        )
    else:
        console.print(
            create_question_box(
                "Step 7: Thinking Agents", "Select your thinking agents for analysis"
            )
        )
        selected_shallow_thinker = select_shallow_thinking_agent(selected_llm_provider)
        selected_deep_thinker = select_deep_thinking_agent(selected_llm_provider)

    # Step 8: Provider-specific reasoning/thinking configuration. Each knob is
    # settable via its TRADINGAGENTS_* env var; when that var is set (or the
    # provider itself came from env) the prompt is skipped and the configured
    # value is used — same env-precedence rule as the steps above. None = each
    # provider's own default.
    thinking_level = None
    reasoning_effort = None
    anthropic_effort = None

    provider_lower = selected_llm_provider.lower()
    deepseek_effort = (
        DEFAULT_CONFIG.get("deepseek_reasoning_effort")
        if provider_lower == "deepseek" else None
    )
    if provider_from_env:
        thinking_level = DEFAULT_CONFIG["google_thinking_level"]
        reasoning_effort = DEFAULT_CONFIG["openai_reasoning_effort"]
        anthropic_effort = DEFAULT_CONFIG["anthropic_effort"]
    elif provider_lower == "google":
        thinking_level = thinking_value_or_prompt(
            "TRADINGAGENTS_GOOGLE_THINKING_LEVEL", "google_thinking_level",
            "Gemini thinking mode", "Step 8: Thinking Mode",
            "Configure Gemini thinking mode", ask_gemini_thinking_config,
        )
    elif provider_lower == "openai":
        from tradingagents.llm_clients.astra import MODEL, native_endpoint

        split_effort = MODEL in (selected_shallow_thinker, selected_deep_thinker) and native_endpoint(backend_url)
        reasoning_effort = thinking_value_or_prompt(
            "TRADINGAGENTS_OPENAI_REASONING_EFFORT", "openai_reasoning_effort",
            "Reasoning effort", "Step 8: Reasoning Effort",
            "Configure OpenAI reasoning effort level",
            (lambda: ask_openai_reasoning_effort(split_effort=True)) if split_effort else ask_openai_reasoning_effort,
        )
    elif provider_lower == "anthropic":
        anthropic_effort = thinking_value_or_prompt(
            "TRADINGAGENTS_ANTHROPIC_EFFORT", "anthropic_effort",
            "Claude effort", "Step 8: Effort Level",
            "Configure Claude effort level", ask_anthropic_effort,
        )

    return {
        "ticker": selected_ticker,
        "asset_type": asset_type.value,
        "analysis_date": analysis_date,
        "analysts": selected_analysts,
        "research_depth": selected_research_depth,
        "llm_provider": selected_llm_provider.lower(),
        "backend_url": backend_url,
        "shallow_thinker": selected_shallow_thinker,
        "deep_thinker": selected_deep_thinker,
        "google_thinking_level": thinking_level,
        "openai_reasoning_effort": reasoning_effort,
        "deepseek_reasoning_effort": deepseek_effort,
        "anthropic_effort": anthropic_effort,
        "output_language": output_language,
        "china_a_enhancement_preset": china_a_enhancement_preset,
    }


def _analysis_date_limit(ticker: str | None = None) -> tuple[datetime.date, str]:
    if ticker and is_mainland_ticker(ticker):
        return datetime.datetime.now(ZoneInfo("Asia/Shanghai")).date(), "Beijing"
    return datetime.datetime.now().date(), "local"


def get_analysis_date(ticker: str | None = None):
    """Get the analysis date from user input."""
    while True:
        limit_date, limit_label = _analysis_date_limit(ticker)
        date_str = typer.prompt("", default=limit_date.strftime("%Y-%m-%d"))
        try:
            analysis_date = datetime.datetime.strptime(date_str, "%Y-%m-%d")
            if analysis_date.date() > limit_date:
                console.print(
                    f"[red]Error: Analysis date cannot be in the future "
                    f"(max {limit_label} date: {limit_date:%Y-%m-%d})[/red]"
                )
                continue
            if ticker and is_mainland_ticker(ticker) and analysis_date.date() == limit_date:
                console.print(
                        "[yellow]Mainland-market same-day data may be incomplete until "
                    "mainland markets close and vendors finish publishing.[/yellow]"
                )
            return date_str
        except ValueError:
            console.print(
                "[red]Error: Invalid date format. Please use YYYY-MM-DD[/red]"
            )


def save_report_to_disk(final_state, ticker: str, save_path: Path, *, output_language="English",
                        supplemental_statement=None, company_announcement=None, announcement_timeout_seconds=25,
                        announcement_remaining=None, news_source_selection=None):
    """Save the complete analysis report to disk (shared CLI/API writer)."""
    return write_report_tree(final_state, ticker, save_path, output_language=output_language,
                             supplemental_statement=supplemental_statement, company_announcement=company_announcement,
                             announcement_timeout_seconds=announcement_timeout_seconds,
                             announcement_remaining=announcement_remaining, news_source_selection=news_source_selection)


def display_complete_report(final_state):
    """Display the complete analysis report sequentially (avoids truncation)."""
    console.print()
    console.print(Rule("Complete Analysis Report", style="bold green"))

    # I. Analyst Team Reports
    analysts = []
    if final_state.get("market_report"):
        analysts.append(("Market Analyst", final_state["market_report"]))
    if final_state.get("sentiment_report"):
        analysts.append(("Sentiment Analyst", final_state["sentiment_report"]))
    if final_state.get("news_report"):
        analysts.append(("News Analyst", final_state["news_report"]))
    if final_state.get("fundamentals_report"):
        analysts.append(("Fundamentals Analyst", final_state["fundamentals_report"]))
    if analysts:
        console.print(Panel("[bold]I. Analyst Team Reports[/bold]", border_style="cyan"))
        for title, content in analysts:
            console.print(Panel(Markdown(content), title=title, border_style="blue", padding=(1, 2)))

    # II. Research Team Reports
    if final_state.get("investment_debate_state"):
        debate = final_state["investment_debate_state"]
        research = []
        if debate.get("bull_history"):
            research.append(("Bull Researcher", debate["bull_history"]))
        if debate.get("bear_history"):
            research.append(("Bear Researcher", debate["bear_history"]))
        if debate.get("judge_decision"):
            research.append(("Research Manager", debate["judge_decision"]))
        if research:
            console.print(Panel("[bold]II. Research Team Decision[/bold]", border_style="magenta"))
            for title, content in research:
                console.print(Panel(Markdown(content), title=title, border_style="blue", padding=(1, 2)))

    # III. Trading Team
    if final_state.get("trader_investment_plan"):
        console.print(Panel("[bold]III. Trading Team Plan[/bold]", border_style="yellow"))
        console.print(Panel(Markdown(final_state["trader_investment_plan"]), title="Trader", border_style="blue", padding=(1, 2)))

    # IV. Risk Management Team
    if final_state.get("risk_debate_state"):
        risk = final_state["risk_debate_state"]
        risk_reports = []
        if risk.get("aggressive_history"):
            risk_reports.append(("Aggressive Analyst", risk["aggressive_history"]))
        if risk.get("conservative_history"):
            risk_reports.append(("Conservative Analyst", risk["conservative_history"]))
        if risk.get("neutral_history"):
            risk_reports.append(("Neutral Analyst", risk["neutral_history"]))
        if risk_reports:
            console.print(Panel("[bold]IV. Risk Management Team Decision[/bold]", border_style="red"))
            for title, content in risk_reports:
                console.print(Panel(Markdown(content), title=title, border_style="blue", padding=(1, 2)))

        # V. Portfolio Manager Decision
        if risk.get("judge_decision"):
            console.print(Panel("[bold]V. Portfolio Manager Decision[/bold]", border_style="green"))
            console.print(Panel(Markdown(risk["judge_decision"]), title="Portfolio Manager", border_style="blue", padding=(1, 2)))


def update_research_team_status(status):
    """Update status for research team members (not Trader)."""
    research_team = ["Bull Researcher", "Bear Researcher", "Research Manager"]
    for agent in research_team:
        message_buffer.update_agent_status(agent, status)


# Ordered list of analysts for status transitions
ANALYST_ORDER = ["market", "social", "news", "fundamentals"]
ANALYST_AGENT_NAMES = {
    "market": "Market Analyst",
    "social": "Sentiment Analyst",
    "news": "News Analyst",
    "fundamentals": "Fundamentals Analyst",
}
ANALYST_REPORT_MAP = {
    "market": "market_report",
    "social": "sentiment_report",
    "news": "news_report",
    "fundamentals": "fundamentals_report",
}

_ANALYST_SUBMISSION_PREFIX = "analyst."
_ANALYST_SUBMISSION_NAMES = {"social": "sentiment"}
_SAFE_SUBMISSION_REASON_CLASSES = frozenset(
    {"unsupported", "none_parsed", "validation_error", "transport_error", "output_limit"}
)
_SAFE_SUBMISSION_MODES = frozenset(
    {"direct_tool", "direct_structured", "finalized_structured"}
)
_STRUCTURED_OUTPUT_POLICY_VERSION = "analyst_submission_evidence_v1"


def _value_from_mapping_or_object(value, key, default=None):
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


def _analyst_submission_source(evidence_state, analyst_key: str):
    """Return the required submission source for an analyst, when recorded.

    Evidence sources are the authoritative success signal for structured analyst
    submissions. Missing sources deliberately retain the legacy report-content
    behavior for old checkpoints and graph states.
    """
    if evidence_state is None:
        return None
    sources = _value_from_mapping_or_object(evidence_state, "sources", ()) or ()
    submission_name = _ANALYST_SUBMISSION_NAMES.get(analyst_key, analyst_key)
    expected_id = f"{_ANALYST_SUBMISSION_PREFIX}{submission_name}.submission"
    for source in sources:
        if _value_from_mapping_or_object(source, "source_id") != expected_id:
            continue
        if not _value_from_mapping_or_object(source, "required", False):
            continue
        status = _value_from_mapping_or_object(source, "status", "unavailable")
        status = getattr(status, "value", status)
        return {
            "status": str(status).lower(),
            "reason_class": _safe_submission_reason_class(
                _value_from_mapping_or_object(source, "detail", "")
            ),
            "mode": _safe_submission_mode(
                _value_from_mapping_or_object(source, "detail", "")
            ),
        }
    return None


def _safe_submission_reason_class(detail) -> str | None:
    """Keep only a classified fallback reason, never provider error text."""
    candidate = str(detail or "").strip().lower().split(":", maxsplit=1)[0]
    return candidate if candidate in _SAFE_SUBMISSION_REASON_CLASSES else None


def _safe_submission_mode(detail) -> str | None:
    candidate = str(detail or "").strip().lower()
    return candidate if candidate in _SAFE_SUBMISSION_MODES else None


def _submission_agent_status(submission: dict | None) -> str | None:
    if submission is None:
        return None
    if submission["status"] == "available":
        return "completed"
    reason_class = submission.get("reason_class")
    if reason_class == "transport_error":
        return "degraded"
    if reason_class in {"validation_error", "output_limit"}:
        return "failed"
    return "unavailable"


def _sync_analyst_wall_time_from_chunk(
    tracker: AnalystWallTimeTracker,
    chunk: dict,
    known_submissions: dict[str, dict] | None = None,
) -> None:
    """Record analyst wall time only after a validated submission is available."""
    current_time = time.monotonic()
    active_found = False
    evidence_state = chunk.get("evidence_state")
    for spec in tracker.plan.specs:
        submission = (known_submissions or {}).get(spec.key)
        if submission is None:
            submission = _analyst_submission_source(evidence_state, spec.key)
        if submission is not None:
            if submission["status"] != "available":
                # A terminal unavailable submission must not accrue completed
                # wall time or prevent the next analyst from becoming active.
                continue
            tracker.mark_started(spec.key, started_at=current_time)
            tracker.mark_completed(spec.key, completed_at=current_time)
        elif chunk.get(spec.report_key):
            # Backward compatibility for checkpoints created before submission
            # evidence was persisted.
            tracker.mark_started(spec.key, started_at=current_time)
            tracker.mark_completed(spec.key, completed_at=current_time)
        elif not active_found:
            tracker.mark_started(spec.key, started_at=current_time)
            active_found = True


def _complete_non_analyst_agents(
    buffer: MessageBuffer,
    *,
    admission_blocked: bool = False,
) -> None:
    """Finish or skip downstream statuses without hiding analyst failures."""
    analyst_names = set(ANALYST_AGENT_NAMES.values())
    for agent in buffer.agent_status:
        if agent not in analyst_names:
            buffer.update_agent_status(
                agent,
                "skipped" if admission_blocked else "completed",
            )


def _admission_was_blocked(final_state: dict) -> bool:
    admission = final_state.get("admission_gate") or {}
    return _value_from_mapping_or_object(admission, "admitted") is False


def update_analyst_statuses(message_buffer, chunk, wall_time_tracker=None):
    """Update analyst statuses based on accumulated report state.

    Logic:
    - Store new report content from the current chunk if present
    - Check accumulated report_sections (not just current chunk) for status
    - Analysts with reports = completed
    - First analyst without report = in_progress
    - Remaining analysts without reports = pending
    - When all analysts done, set Bull Researcher to in_progress
    """
    selected = message_buffer.selected_analysts
    found_active = False

    evidence_state = chunk.get("evidence_state")
    for analyst_key in selected:
        submission = _analyst_submission_source(evidence_state, analyst_key)
        if submission is not None:
            message_buffer.analyst_submissions[analyst_key] = submission
    if wall_time_tracker is not None:
        _sync_analyst_wall_time_from_chunk(
            wall_time_tracker,
            chunk,
            message_buffer.analyst_submissions,
        )

    for analyst_key in ANALYST_ORDER:
        if analyst_key not in selected:
            continue

        agent_name = ANALYST_AGENT_NAMES[analyst_key]
        report_key = ANALYST_REPORT_MAP[analyst_key]

        # Capture new report content from current chunk
        if chunk.get(report_key):
            message_buffer.update_report_section(report_key, chunk[report_key])

        # Required submission evidence supersedes report text. In particular, a
        # non-directional ANALYSIS_UNAVAILABLE report is useful for the user but
        # must not look like a completed analyst result.
        has_report = bool(message_buffer.report_sections.get(report_key))
        submission = message_buffer.analyst_submissions.get(analyst_key)
        status_from_submission = _submission_agent_status(submission)

        if status_from_submission is not None:
            message_buffer.update_agent_status(agent_name, status_from_submission)
        elif has_report:
            # Legacy checkpoints and graph states did not expose submission
            # sources, so preserve their original report-content behavior.
            message_buffer.update_agent_status(agent_name, "completed")
        elif not found_active:
            message_buffer.update_agent_status(agent_name, "in_progress")
            found_active = True
        else:
            message_buffer.update_agent_status(agent_name, "pending")

    # When all analysts complete, transition research team to in_progress
    if (
        not found_active
        and selected
        and message_buffer.agent_status.get("Bull Researcher") == "pending"
    ):
        message_buffer.update_agent_status("Bull Researcher", "in_progress")

def extract_content_string(content):
    """Extract string content from various message formats.
    Returns None if no meaningful text content is found.
    """
    import ast

    def is_empty(val):
        """Check if value is empty using Python's truthiness."""
        if val is None or val == '':
            return True
        if isinstance(val, str):
            s = val.strip()
            if not s:
                return True
            try:
                return not bool(ast.literal_eval(s))
            except (ValueError, SyntaxError):
                return False  # Can't parse = real text
        return not bool(val)

    if is_empty(content):
        return None

    if isinstance(content, str):
        return content.strip()

    if isinstance(content, dict):
        text = content.get('text', '')
        return text.strip() if not is_empty(text) else None

    if isinstance(content, list):
        text_parts = [
            item.get('text', '').strip() if isinstance(item, dict) and item.get('type') == 'text'
            else (item.strip() if isinstance(item, str) else '')
            for item in content
        ]
        result = ' '.join(t for t in text_parts if t and not is_empty(t))
        return result if result else None

    return str(content).strip() if not is_empty(content) else None


_ADVISORY_COMMENTARY_PHASES = frozenset(
    {
        "research_debate",
        "trading",
        "risk_debate",
        "portfolio_synthesis",
    }
)


def classify_message_type(
    message,
    *,
    runtime_graph_phase: str | None = None,
) -> tuple[str, str | None]:
    """Classify LangChain message into display type and extract content.

    Returns:
        (type, content) - type is one of: User, Agent, Advisory Commentary,
                          Data, Control
                        - content is extracted string or None
    """
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    content = extract_content_string(getattr(message, 'content', None))

    if isinstance(message, HumanMessage):
        if content and content.strip() == "Continue":
            return ("Control", content)
        return ("User", content)

    if isinstance(message, ToolMessage):
        return ("Data", content)

    if isinstance(message, AIMessage):
        if runtime_graph_phase in _ADVISORY_COMMENTARY_PHASES:
            return ("Advisory Commentary", content)
        return ("Agent", content)

    # Fallback for unknown types
    return ("System", content)


_RUNTIME_GRAPH_PHASES = (
    "analysis",
    "research_debate",
    "trading",
    "risk_debate",
    "portfolio_synthesis",
)


def _runtime_graph_phase_for_chunk(chunk: dict) -> str:
    if chunk.get("final_trade_decision") or chunk.get("analysis_outcome"):
        return "portfolio_synthesis"

    risk_state = chunk.get("risk_debate_state")
    if isinstance(risk_state, dict) and any(
        risk_state.get(key)
        for key in (
            "current_aggressive_response",
            "current_conservative_response",
            "current_neutral_response",
            "aggressive_history",
            "conservative_history",
            "neutral_history",
            "judge_decision",
        )
    ):
        return "risk_debate"

    if chunk.get("trader_investment_plan"):
        return "trading"

    debate_state = chunk.get("investment_debate_state")
    if chunk.get("investment_plan") or (
        isinstance(debate_state, dict)
        and any(
            debate_state.get(key)
            for key in (
                "current_response",
                "bull_history",
                "bear_history",
                "judge_decision",
            )
        )
    ):
        return "research_debate"

    return "analysis"


def _build_run_config(
    selections: dict, checkpoint: bool | None, *, mainland_budget_sources: bool = False,
    mainland_core_sources: bool = False,
) -> dict:
    """Assemble the run config from interactive selections, honoring env precedence.

    Round counts and checkpoint follow "explicit env/flag wins": an env-applied
    value on DEFAULT_CONFIG is preserved unless the user overrode it on the CLI.
    """
    config = DEFAULT_CONFIG.copy()
    # This stricter failure policy is opt-in per CLI invocation, not inherited
    # from the previous run's process configuration.
    config["budget_require_macro_sources"] = False
    config["analysis_allowed_data_vendors"] = None
    # Research depth sets both round counts, but an explicit env override
    # (TRADINGAGENTS_MAX_DEBATE_ROUNDS / _MAX_RISK_ROUNDS) wins over the
    # interactive selection — leave the env-applied value in place (#977).
    if not os.environ.get("TRADINGAGENTS_MAX_DEBATE_ROUNDS"):
        config["max_debate_rounds"] = selections["research_depth"]
    if not os.environ.get("TRADINGAGENTS_MAX_RISK_ROUNDS"):
        config["max_risk_discuss_rounds"] = selections["research_depth"]
    config["quick_think_llm"] = selections["shallow_thinker"]
    config["deep_think_llm"] = selections["deep_thinker"]
    config["backend_url"] = selections["backend_url"]
    config["llm_provider"] = selections["llm_provider"].lower()
    # Provider-specific thinking configuration
    config["google_thinking_level"] = selections.get("google_thinking_level")
    config["openai_reasoning_effort"] = selections.get("openai_reasoning_effort")
    config["deepseek_reasoning_effort"] = selections.get(
        "deepseek_reasoning_effort", config.get("deepseek_reasoning_effort")
    )
    config["anthropic_effort"] = selections.get("anthropic_effort")
    config["output_language"] = selections.get("output_language", "English")
    config["china_a_enhancement_preset"] = selections.get(
        "china_a_enhancement_preset",
        DEFAULT_CONFIG.get("china_a_enhancement_preset", "basic"),
    )
    # --checkpoint/--no-checkpoint overrides only when explicitly given; omitting
    # the flag preserves TRADINGAGENTS_CHECKPOINT_ENABLED / the default (#976).
    if checkpoint is not None:
        config["checkpoint_enabled"] = checkpoint
    from tradingagents.analysis_budget import validate_budget_config

    if mainland_budget_sources and mainland_core_sources:
        raise ValueError("choose exactly one mainland source policy")
    if mainland_budget_sources or mainland_core_sources:
        from tradingagents.budget_preflight import apply_mainland_budget_sources

        config = apply_mainland_budget_sources(config, ticker=selections["ticker"],
                                              include_macro_sources=not mainland_core_sources)
    if config.get("analysis_budget_enabled", False) is not False:
        from tradingagents.budget_preflight import validate_budget_preflight
        from tradingagents.dataflows.config import preview_config

        config = preview_config(config)
        validate_budget_preflight(config, selected_analysts=_analyst_values(selections.get("analysts")),
                                  ticker=selections.get("ticker"), as_of_date=selections.get("analysis_date"))
    else:
        validate_budget_config(config)
    return config


def _now_iso() -> str:
    return (
        datetime.datetime.now(datetime.timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _analyst_values(analysts=None) -> list[str]:
    if analysts is None:
        return []
    return [analyst.value if hasattr(analyst, "value") else str(analyst) for analyst in analysts]


def _safe_provider_name(provider) -> str | None:
    """Return a compact provider identifier suitable for a durable artifact."""
    if provider is None:
        return None
    normalized = re.sub(r"[^a-z0-9_.-]+", "_", str(provider).strip().lower())
    return normalized[:80] or None


def _safe_backend_host(backend_url) -> str | None:
    """Persist only a backend host, never credentials, paths, or query data."""
    if not backend_url:
        return None
    parsed = urlsplit(str(backend_url))
    if not parsed.hostname and "://" not in str(backend_url):
        parsed = urlsplit(f"//{backend_url}")
    return parsed.hostname.lower() if parsed.hostname else None


def _safe_submission_diagnostic_values(item):
    """Apply the same whitelist to new and previously persisted observations."""
    from tradingagents.agents.utils.structured import safe_output_diagnostics

    if not isinstance(item, dict):
        return None
    stage, attempts = item.get("stage"), item.get("attempts")
    if (stage not in ("initial_response", "finalizer") or type(attempts) is not int
            or attempts not in (0, 1, 2) or stage == "initial_response" and attempts != 1):
        return None
    return {"stage": stage, "attempts": attempts, **safe_output_diagnostics(item)}


def _safe_submission_diagnostic(messages, analyst_key, reason_class):
    """Keep only fixed application fields and numeric counters from a failed submission."""
    expected = _ANALYST_SUBMISSION_NAMES.get(analyst_key, analyst_key)
    for message in reversed(messages or ()):
        metadata = _value_from_mapping_or_object(message, "response_metadata", {})
        if not isinstance(metadata, dict):
            continue
        item = metadata.get("analyst_submission_diagnostic")
        if (not isinstance(item, dict) or type(item.get("version")) is not int
                or item["version"] != 1 or item.get("analyst") != expected
                or item.get("reason_class") != reason_class):
            continue
        diagnostic = _safe_submission_diagnostic_values(item)
        if diagnostic is not None:
            return diagnostic
    return None


def _run_diagnostic_scope(artifacts):
    """Private run artifacts, synchronous references, no public audit/prose mutation."""
    from tradingagents.run_diagnostics import diagnostic_scope

    def persist(event):
        payload = event["payload"]
        critical = (event["kind"] in {"stock_news_attempt","news_exception", "news_business_status",
                                     "news_response_shape", "news_selection"}
                    or event["kind"] == "claim_validation" and payload["validation"]["status"] != "supported"
                    or event["kind"] == "evidence_note_binding" and payload["binding_status"] != "source_bound_quote"
                    or event["kind"] == "admission_gate" and not payload["admitted"]
                    or event["kind"] == "analyst_output" and payload["outcome"] not in {"response", "success"})
        artifacts["runtime_writer"].record_diagnostic(_now_iso(), event, critical=critical)
    return diagnostic_scope(persist)


def _record_analyst_submission_observability(artifacts: dict, evidence_state, messages=()) -> None:
    """Append safe structured-output outcome classes to the run status artifact."""
    if evidence_state is None:
        return
    status_file = artifacts["status_file"]
    payload = _read_run_status(status_file)
    submissions = dict(payload.get("analyst_submissions") or {})
    structured_output = dict(payload.get("structured_output") or {})
    fallback_reason_classes = dict(
        structured_output.get("fallback_reason_classes") or {}
    )

    for analyst_key in ANALYST_ORDER:
        submission = _analyst_submission_source(evidence_state, analyst_key)
        if submission is None:
            continue
        entry = {"status": submission["status"]}
        reason_class = submission.get("reason_class")
        mode = submission.get("mode")
        if submission["status"] == "available" and mode is not None:
            entry["mode"] = mode
        if submission["status"] != "available" and reason_class is not None:
            entry["reason_class"] = reason_class
            fallback_reason_classes[analyst_key] = reason_class
            diagnostic = _safe_submission_diagnostic(messages, analyst_key, reason_class)
            if diagnostic is None:
                previous = submissions.get(analyst_key, {})
                if (previous.get("status") == submission["status"]
                        and previous.get("reason_class") == reason_class):
                    diagnostic = _safe_submission_diagnostic_values(previous.get("diagnostic"))
            if diagnostic is not None:
                entry["diagnostic"] = diagnostic
        submissions[analyst_key] = entry

    payload["analyst_submissions"] = submissions
    structured_output["fallback_reason_classes"] = fallback_reason_classes
    payload["structured_output"] = structured_output
    payload["updated_at"] = _now_iso()
    _write_run_status(status_file, payload)


def _write_run_status(status_file: Path, payload: dict) -> None:
    status_file.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def _read_run_status(status_file: Path) -> dict:
    return json.loads(status_file.read_text(encoding="utf-8"))


def _prepare_run_artifacts(
    config: dict,
    selections: dict,
    *,
    cli_announcements_enabled: bool | None = None,
    qualified_validation_calendar_receipt: (
        ProductionQualifiedCalendarPreflightReceipt | None
    ) = None,
) -> dict[str, Path | str]:
    run_id = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    config_digest = configuration_digest(config)
    results_dir = Path(config["results_dir"]) / selections["ticker"] / selections["analysis_date"]
    run_dir = results_dir / "runs" / run_id
    report_dir = run_dir / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)

    log_file = run_dir / "message_tool.log"
    latest_log_file = results_dir / "latest_message_tool.log"
    metadata = (
        f"run_id={run_id} "
        f"ticker={selections['ticker']} "
        f"analysis_date={selections['analysis_date']} "
        f"asset_type={selections['asset_type']} "
        f"china_a_enhancement_preset={selections.get('china_a_enhancement_preset', 'basic')}\n"
    )
    log_file.write_text(metadata, encoding="utf-8")
    latest_log_file.write_text(metadata, encoding="utf-8")

    status_file = run_dir / "run_status.json"
    now = _now_iso()
    status_payload = {
            "run_id": run_id,
            "artifact_run_id": run_id,
            "canonical_run_id": None,
            "configuration_digest": config_digest,
            "ticker": selections["ticker"],
            "llm_provider": _safe_provider_name(
                config.get("llm_provider", selections.get("llm_provider"))
            ),
            "quick_think_model": config.get("quick_think_llm"),
            "deep_think_model": config.get("deep_think_llm"),
            "backend_url_host": _safe_backend_host(config.get("backend_url")),
            "structured_output_policy_version": _STRUCTURED_OUTPUT_POLICY_VERSION,
            "analyst_submissions": {},
            "structured_output": {"fallback_reason_classes": {}},
            "analysis_date": selections["analysis_date"],
            "asset_type": selections["asset_type"],
            "selected_analysts": _analyst_values(selections.get("analysts")),
            "china_a_enhancement_preset": selections.get(
                "china_a_enhancement_preset", "basic"
            ),
            "started_at": now,
            "updated_at": now,
            "completed_at": None,
            "failed_at": None,
            "terminal_at": None,
            "status": "running",
            "lifecycle_status": "running",
            "terminal_outcome_kind": None,
            "evidence_integrity_status": None,
            "current_phase": "artifacts_prepared",
            "active_phase": "artifacts_prepared",
            "failed_phase": None,
            "operational_error_category": None,
            "audit_digest": None,
            "error_summary": None,
            "error_diagnostics": None,
            "reports_written": [],
        }
    if cli_announcements_enabled is not None:
        if cli_announcements_enabled is not False:
            raise ValueError("qualified validation announcements must be disabled")
        qualified_validation_preflight: dict[str, object] = {
            "contract_version": "qualified-routing-validation-preflight-v1",
            "cli_announcements_enabled": False,
        }
        if qualified_validation_calendar_receipt is not None:
            qualified_validation_preflight["calendar_reader"] = (
                qualified_validation_calendar_receipt.model_dump(mode="json")
            )
        status_payload["qualified_validation_preflight"] = (
            qualified_validation_preflight
        )
    elif qualified_validation_calendar_receipt is not None:
        raise ValueError("calendar preflight receipt requires qualified validation")
    _write_run_status(status_file, status_payload)
    return {
        "run_id": run_id,
        "results_dir": results_dir,
        "run_dir": run_dir,
        "report_dir": report_dir,
        "log_file": log_file,
        "latest_log_file": latest_log_file,
        "status_file": status_file,
        "artifact_root": Path(config["results_dir"]) / "runtime_artifacts",
        "metrics_file": run_dir / "runtime_metrics.json",
        "configuration_digest": config_digest,
        "output_language": config.get("output_language", "English"),
    }


def _update_run_status(artifacts: dict, **updates) -> None:
    runtime_writer = artifacts.get("runtime_writer")
    current_phase = updates.get("current_phase")
    terminal = updates.get("status") in {"completed", "failed"}
    if runtime_writer is not None and current_phase and not terminal:
        runtime_writer.transition_phase(current_phase)
    status_file = artifacts["status_file"]
    payload = _read_run_status(status_file)
    if terminal:
        updates["current_phase"] = None
        updates["active_phase"] = None
    elif current_phase:
        updates["active_phase"] = current_phase
    if updates.get("status") is not None:
        updates.setdefault("lifecycle_status", updates["status"])
    payload.update(updates)
    budget = artifacts.get("analysis_budget")
    if budget is not None:
        payload["analysis_budget"] = budget.receipt()
    payload["updated_at"] = _now_iso()
    if updates.get("status") == "completed":
        payload["completed_at"] = payload["updated_at"]
    if updates.get("status") == "failed":
        payload["failed_at"] = payload["updated_at"]
    if terminal:
        payload["terminal_at"] = payload["updated_at"]
    _write_run_status(status_file, payload)
    if runtime_writer is not None and terminal:
        stats_handler = artifacts.get("stats_handler")
        stats = stats_handler.get_stats() if stats_handler is not None else {}
        runtime_writer.record_terminal_summary(
            terminal_route=str(
                updates.get("terminal_outcome_kind") or "operational_failure"
            ),
            stats=stats,
            acquisition_outcomes=artifacts.get(
                "terminal_acquisition_outcomes",
                (),
            ),
            run_telemetry=artifacts.get("terminal_run_telemetry"),
        )
        runtime_writer.finish_phases()


def _redact_error_url(match: re.Match) -> str:
    value = match.group(0)
    trailing = ""
    while value and value[-1] in ".,;)]}":
        trailing = value[-1] + trailing
        value = value[:-1]
    try:
        hostname = urlsplit(value).hostname
    except ValueError:
        hostname = None
    return f"{hostname or '<url>'}{trailing}"


def _known_secret_environment_values() -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                value
                for name, value in os.environ.items()
                if value and _ERROR_SECRET_ENV_RE.search(name)
            },
            key=len,
            reverse=True,
        )
    )


def _secret_value_end(message: str, start: int) -> int:
    if start >= len(message):
        return start

    opener = message[start]
    if opener in {'"', "'"}:
        escaped = False
        for index in range(start + 1, len(message)):
            character = message[index]
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == opener:
                return index + 1
        return len(message)

    if opener in "[{(":
        stack = [opener]
        pairs = {"]": "[", "}": "{", ")": "("}
        quote = None
        escaped = False
        for index in range(start + 1, len(message)):
            character = message[index]
            if quote is not None:
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif character == quote:
                    quote = None
                continue
            if character in {'"', "'"}:
                quote = character
            elif character in "[{(":
                stack.append(character)
            elif character in "]})":
                if pairs[character] != stack[-1]:
                    return len(message)
                stack.pop()
                if not stack:
                    return index + 1
        return len(message)

    index = start
    while index < len(message) and message[index] not in ",;})]":
        index += 1
    return index


def _redact_structured_secret_values(message: str) -> str:
    parts: list[str] = []
    cursor = 0
    search_from = 0
    while match := _ERROR_SECRET_FIELD_RE.search(message, search_from):
        parts.append(message[cursor : match.end()])
        value_start = match.end()
        value_end = _secret_value_end(message, value_start)
        value = message[value_start:value_end]
        if len(value) >= 2 and value[0] in {'"', "'"} and value[-1] == value[0]:
            parts.append(f"{value[0]}<redacted>{value[0]}")
        else:
            parts.append("<redacted>")
        cursor = value_end
        search_from = value_end
    parts.append(message[cursor:])
    return "".join(parts)


def _sanitize_exception_message(message: str) -> tuple[str, bool]:
    sanitized = _ERROR_URL_RE.sub(_redact_error_url, message)
    sanitized = _ERROR_BEARER_TOKEN_RE.sub(
        lambda match: f"{match.group(1)} <redacted>",
        sanitized,
    )
    sanitized = _ERROR_SECRET_HEADER_RE.sub(
        lambda match: f"{match.group(1)}{match.group(2)} <redacted>",
        sanitized,
    )
    sanitized = _redact_structured_secret_values(sanitized)
    for secret in _known_secret_environment_values():
        sanitized = sanitized.replace(secret, "<redacted>")

    home_variants = {
        str(Path.home()),
        str(Path.home()).replace("\\", "/"),
    }
    for home in sorted(home_variants, key=len, reverse=True):
        if home:
            sanitized = re.sub(re.escape(home), "<home>", sanitized, flags=re.IGNORECASE)

    sanitized = " ".join(sanitized.split())
    truncated = len(sanitized) > _MAX_ERROR_MESSAGE_CHARS
    if truncated:
        sanitized = sanitized[: _MAX_ERROR_MESSAGE_CHARS - 1] + "…"
    return sanitized, truncated


def _exception_chain_diagnostics(exc: BaseException) -> dict:
    entries: list[dict] = []
    seen: set[int] = set()
    relationship = "outermost"
    current: BaseException | None = exc
    cycle_detected = False

    while current is not None:
        identity = id(current)
        if identity in seen:
            cycle_detected = True
            break
        seen.add(identity)
        message, message_truncated = _sanitize_exception_message(str(current))
        entries.append(
            {
                "exception_type": type(current).__name__,
                "message": message,
                "message_truncated": message_truncated,
                "relationship": relationship,
            }
        )

        if current.__cause__ is not None:
            current = current.__cause__
            relationship = "cause"
        elif current.__context__ is not None and not current.__suppress_context__:
            current = current.__context__
            relationship = "context"
        else:
            current = None

    chain_truncated = len(entries) > _MAX_ERROR_CHAIN_ENTRIES
    if chain_truncated:
        entries = [
            *entries[: _MAX_ERROR_CHAIN_ENTRIES - 1],
            entries[-1],
        ]
    root_cause = dict(entries[-1])
    return {
        "contract_version": _ERROR_DIAGNOSTICS_CONTRACT_VERSION,
        "chain": entries,
        "root_cause": root_cause,
        "chain_truncated": chain_truncated,
        "cycle_detected": cycle_detected,
    }


def _exception_summary(exc: BaseException) -> str:
    message, _ = _sanitize_exception_message(str(exc))
    if message:
        return f"{type(exc).__name__}: {message}"
    return type(exc).__name__


def _exception_log_summary(summary: str, diagnostics: dict) -> str:
    chain = diagnostics["chain"]
    if len(chain) <= 1:
        return summary
    root_cause = diagnostics["root_cause"]
    root_summary = root_cause["exception_type"]
    if root_cause["message"]:
        root_summary = f"{root_summary}: {root_cause['message']}"
    return f"{summary}; root cause: {root_summary}"


def _mark_run_failed(artifacts: dict | None, exc: BaseException, current_phase: str, *, verified_deadline: dict | None = None) -> None:
    if artifacts is None:
        return
    error_category = (
        "report_publication"
        if current_phase in {"report_writing", "checkpoint_cleanup"}
        else (
            "configuration"
            if current_phase in {"setup", "graph_initializing"}
            else "graph_execution"
        )
    )
    if verified_deadline is not None:
        error_category = "deadline_exceeded"
    detail_digest: str | None = None
    with suppress(BaseException):
        detail_digest = persist_runtime_artifact(
            artifacts["artifact_root"],
            {
                "contract_version": "operational-failure-detail-v1",
                "operational_error_category": error_category,
                "failed_phase": current_phase,
                "exception_diagnostics": _exception_chain_diagnostics(exc),
            },
        )
    detail_artifact = (
        f"artifact=sha256:{detail_digest}"
        if detail_digest is not None
        else None
    )
    summary = f"operational_failure:{error_category}"
    diagnostics = {
        "contract_version": "operational-failure-public-v1",
        "outcome": "operational_failure",
        "category": error_category,
        "phase": current_phase,
        "detail_artifact": detail_artifact,
    }
    with suppress(BaseException):
        telemetry_ledger = artifacts.get("run_telemetry_ledger")
        if telemetry_ledger is not None:
            artifacts["terminal_run_telemetry"] = telemetry_ledger.finalize(
                terminal_route="operational_failure",
            ).model_dump(mode="json")
    with suppress(BaseException):
        _update_run_status(
            artifacts,
            status="failed",
            current_phase=None,
            failed_phase=current_phase,
            terminal_outcome_kind="operational_failure",
            operational_error_category=error_category,
            error_summary=summary,
            error_diagnostics=diagnostics,
            **(verified_deadline or {}),
        )
    with suppress(BaseException):
        runtime_writer = artifacts.get("runtime_writer")
        if runtime_writer is not None:
            runtime_writer.record_critical(
                datetime.datetime.now().strftime("%H:%M:%S"),
                "System",
                (
                    f"Run failed during {current_phase}: operational_failure "
                    f"category={error_category} detail_artifact={detail_artifact or 'unavailable'}"
                ),
            )
        else:
            _append_line_to_run_logs(
                [artifacts["log_file"], artifacts["latest_log_file"]],
                f"{datetime.datetime.now().strftime('%H:%M:%S')} "
                f"[System] Run failed during {current_phase}: operational_failure "
                f"category={error_category} "
                f"detail_artifact={detail_artifact or 'unavailable'}\n",
            )


def _write_run_reports(final_state: dict, ticker: str, artifacts: dict) -> Path:
    started_at = time.monotonic()
    final_state["configuration_digest"] = artifacts["configuration_digest"]
    telemetry_ledger = artifacts.get("run_telemetry_ledger")
    if telemetry_ledger is not None:
        from tradingagents.research_stream import verified_research
        research=verified_research(final_state)
        terminal_route = "portfolio_research" if research is not None else final_state.get("terminal_outcome_kind")
        if terminal_route is None:
            terminal_route = (
                "trading_decision"
                if final_state.get("trading_decision") is not None
                else "analysis_outcome"
            )
        telemetry = telemetry_ledger.finalize(
            terminal_route=str(terminal_route),
        ).model_dump(mode="json")
        final_state["run_telemetry"] = telemetry
        artifacts["terminal_run_telemetry"] = telemetry
    report_file = save_report_to_disk(
        final_state, ticker, artifacts["report_dir"],
        output_language=artifacts.get("output_language", "English"),
    )
    from tradingagents.research_stream import verified_research,verify_export
    if verified_research(final_state) is not None:
        verify_export(final_state,report_file)
    runtime_writer = artifacts.get("runtime_writer")
    if runtime_writer is not None:
        runtime_writer.record_duration(
            "report",
            "complete_report",
            time.monotonic() - started_at,
        )
    _update_run_status(
        artifacts,
        reports_written=[report_file.relative_to(artifacts["report_dir"].parent).as_posix()],
    )
    return report_file


def _publish_stream_result(final_state,selections,artifacts,full_owner,budget):
    from tradingagents.full_publication import publish_full
    full_result=None
    from tradingagents.research_stream import verified_research,full_graph_valid
    if verified_research(final_state,stream_finished=True) is not None:
        if budget is None or full_owner is None:
            raise ValueError("research_full_budget_or_sources_missing")
        budget.check()
    if full_owner is None:
        _write_run_reports(final_state, selections["ticker"], artifacts)
    else:
        from tradingagents.terminal_contract import build_terminal_contract
        from tradingagents.full_matrix import LocalSource, FLOW, margin_source
        for name in (FLOW, margin_source(selections["ticker"])):
            owner = full_owner.get(name)
            from tradingagents.full_pair_producer import ProducedSource
            if type(owner) in (LocalSource,ProducedSource):
                owner.bind_snapshot(final_state, selections["ticker"], selections["analysis_date"])
        full_result = publish_full(
            full_owner, budget, selections["ticker"], selections["analysis_date"], artifacts["report_dir"],
            lambda: _write_run_reports(final_state, selections["ticker"], artifacts),
            graph_valid=full_graph_valid(final_state),
        )
        if verified_research(final_state) is not None:
            from tradingagents.research_stream import bind_full_publication
            bind_full_publication(final_state,artifacts["report_dir"],full_result,budget)
        _update_run_status(artifacts, basic_status="completed", full_acceptance=full_result["status"],
                           enhancement_sources=full_result["sources"])
    return full_result


def _mark_run_completed(final_state: dict, artifacts: dict) -> None:
    from tradingagents.research_stream import verified_research
    research=verified_research(final_state)
    if research is not None:
        from tradingagents.research_stream import verified_full_binding
        binding=verified_full_binding(final_state,artifacts["report_dir"])
        item,digest=research
        _update_run_status(artifacts,status="completed",current_phase=None,lifecycle_status="completed",
                           terminal_outcome_kind="portfolio_research",research_status=item["status"],research_publication_sha256=binding,
                           canonical_run_id=item["graph"],research_owner_id=item["run"],
                           configuration_digest=final_state["configuration_digest"],audit_digest=digest)
        return
    _update_run_status(
        artifacts,
        status="completed",
        current_phase=None,
        lifecycle_status=final_state["lifecycle_status"],
        terminal_outcome_kind=final_state["terminal_outcome_kind"],
        evidence_integrity_status=final_state["evidence_integrity_status"],
        canonical_run_id=final_state["run_id"],
        configuration_digest=final_state["configuration_digest"],
        audit_digest=final_state["decision_audit_sha256"],
    )


def _append_line_to_run_logs(paths: list[Path], line: str) -> None:
    for path in paths:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)


def _finish_configuration_failure(final_state, selections, artifacts):
    from tradingagents.full_publication import full_sources
    full_requested = full_sources.get() is not None and selections.get("china_a_enhancement_preset") == "all"
    if full_requested:
        from tradingagents.full_publication import publish_full
        result = publish_full({}, None, selections["ticker"], selections["analysis_date"], artifacts["report_dir"],
                              lambda: _write_run_reports(final_state, selections["ticker"], artifacts),
                              graph_valid=False)
        _update_run_status(artifacts, full_acceptance=result["status"], enhancement_sources=result["sources"])
    else:
        _write_run_reports(final_state, selections["ticker"], artifacts)
    _mark_run_completed(final_state, artifacts)
    if full_requested:
        raise typer.Exit(code=2)
    return final_state


def _complete_asset_configuration_failure(
    *,
    selections: dict,
    config: dict,
    artifacts: dict,
    error: RunAssetConfigurationError,
) -> dict:
    """Publish a typed non-directional result without constructing a graph."""

    evidence = asset_configuration_failure_evidence(error)
    final_state = Propagator().create_initial_state(
        selections["ticker"],
        selections["analysis_date"],
        asset_type=selections["asset_type"],
        evidence_state=evidence,
    )
    final_state.update(
        create_preflight_gate_node(
            create_production_decision_policy(),
            None,
        )(final_state)
    )
    final_state["graph_signature"] = "asset_configuration=unavailable:v1"
    final_state["evidence_gate_mode"] = config.get("evidence_gate_mode", "enforce")
    final_state["asset_configuration_failure"] = {
        "contract_version": "1.0",
        "reason": error.reason.value,
        "diagnostic_code": error.diagnostic_code,
    }
    return _finish_configuration_failure(final_state, selections, artifacts)


def _complete_capability_routing_failure(
    *,
    selections: dict,
    config: dict,
    artifacts: dict,
    asset_configuration,
    failure: MainlandCapabilityRoutingFailure,
) -> dict:
    """Publish a safe preflight Analysis Outcome without constructing a graph."""

    identity_source_ref = stable_acquisition_source_ref(
        "identity-registry",
        asset_configuration.registry_source_ref,
        asset_configuration.registry_digest,
    )
    identity_artifact = SourceArtifact(
        artifact_sha256=asset_configuration.registry_digest,
        source_ref=identity_source_ref,
        tool_call_id="identity-registry",
        tool_name="instrument_identity_registry",
        raw_text=asset_configuration.registry_artifact,
    )
    evidence = EvidenceState(
        instrument_identity=asset_configuration.instrument_identity,
        source_artifacts=(identity_artifact,),
        acquisition_outcomes=(
            SourceAcquisitionAvailable(
                provider="instrument-identity-registry",
                capability="instrument_identity",
                source_ref=identity_source_ref,
                attempt=1,
                retrieved_at=(
                    asset_configuration.instrument_identity.provenance.retrieved_at
                ),
                artifact=identity_artifact,
            ),
        ),
    )
    final_state = Propagator().create_initial_state(
        selections["ticker"],
        selections["analysis_date"],
        asset_type=selections["asset_type"],
        evidence_state=evidence,
        asset_configuration=asset_configuration,
    )
    final_state["evidence_preflight"] = EvidencePreflightResult(
        passed=False,
        readiness=failure.analysis_outcome.readiness,
        blockers=(failure.reason.value,),
        diagnostic_codes=failure.analysis_outcome.diagnostic_codes,
    ).model_dump(mode="json")
    final_state.update(analysis_outcome_publication(failure.analysis_outcome))
    final_state["graph_signature"] = "|".join(
        (
            "asset_configuration="
            + asset_configuration.asset_configuration_signature,
            "capability_routing=unavailable:v1",
        )
    )
    final_state["evidence_gate_mode"] = config.get("evidence_gate_mode", "enforce")
    final_state["capability_routing_failure"] = failure.model_dump(
        mode="json",
        exclude={"analysis_outcome"},
    )
    return _finish_configuration_failure(final_state, selections, artifacts)


def build_qualified_financial_routing_composition(
    *,
    plan: MainlandCapabilityRoutingPlan,
    asset_configuration: Any,
    config: dict[str, Any],
    validation_workload: bool,
    qualified_financial_routing: Any | None = None,
) -> (
    QualifiedFinancialRoutingComposition
    | RegisteredProductionQualifiedRoutingComposition
    | None
):
    """Host integration seam for a plan-bound deterministic routing composition.

    Ticket 12 owns activation and authority boundaries. Provider transports remain
    explicit inputs at this seam so ordinary CLI analysis cannot silently add
    shadow traffic and tests never need live providers.
    """

    production_cninfo = plan.plan_version == "1.5"
    if production_cninfo and (
        validation_workload is not True
        or config.get(_QUALIFIED_ROUTING_FACTORY_CONFIG_KEY) is not None
    ):
        _qualified_routing_factory_failure(
            MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_FACTORY_CONTRACT_INVALID
        )
    if qualified_financial_routing is not None and not production_cninfo:
        return _validate_qualified_routing_composition_output(
            qualified_financial_routing,
            plan=plan,
        )

    factory_ref = config.get(_QUALIFIED_ROUTING_FACTORY_CONFIG_KEY)
    if factory_ref is None:
        if plan.mode.value == "qualified_v1":
            _qualified_routing_factory_failure(
                MainlandCapabilityRoutingFailureReason.QUALIFIED_V1_AUTHORITY_DISABLED
            )
        if (
            plan.mode.value != "qualified_v1_shadow"
            or validation_workload is not True
            or not plan.enabled_tushare_capabilities
        ):
            return None
        blueprint = build_production_qualified_routing_composition_blueprint(
            plan=plan,
            asset_configuration=asset_configuration,
            financial_eligibility_binding=plan.financial_eligibility_binding,
            config=config,
            validation_workload=validation_workload,
            disposition=(
                MainlandCapabilityRoutingDisposition.SHADOW_NON_AUTHORITATIVE
            ),
            environment=os.environ,
            dependency_availability=(
                production_qualified_routing_dependency_availability()
            ),
            provider_source_coverage=(
                production_qualified_routing_provider_source_coverage(plan)
            ),
            factory_contract_version=(
                BUILTIN_QUALIFIED_ROUTING_COMPOSITION_FACTORY.identity
            ),
        )
        if qualified_financial_routing is not None:
            if (
                not isinstance(
                    qualified_financial_routing,
                    RegisteredProductionQualifiedRoutingComposition,
                )
                or qualified_financial_routing.blueprint != blueprint
            ):
                _qualified_routing_factory_failure(
                    MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_FACTORY_OUTPUT_INVALID
                )
            return _validate_qualified_routing_composition_output(
                qualified_financial_routing,
                plan=plan,
                expected_blueprint=qualified_financial_routing.blueprint,
            )
        try:
            composition = BUILTIN_QUALIFIED_ROUTING_COMPOSITION_FACTORY.factory(
                blueprint=blueprint,
            )
        except MainlandCapabilityRoutingPreflightError:
            raise
        except Exception:
            _qualified_routing_factory_failure(
                MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_FACTORY_OUTPUT_INVALID
            )
        return _validate_qualified_routing_composition_output(
            composition,
            plan=plan,
            expected_blueprint=blueprint,
        )
    if (
        not isinstance(factory_ref, str)
        or _QUALIFIED_ROUTING_FACTORY_RE.fullmatch(factory_ref) is None
    ):
        raise ValueError("qualified routing composition factory is invalid")
    module_name, attribute_name = factory_ref.split(":", 1)
    try:
        factory = getattr(importlib.import_module(module_name), attribute_name, None)
    except Exception:
        raise ValueError(
            "qualified routing composition factory is unavailable"
        ) from None
    if not callable(factory):
        raise ValueError("qualified routing composition factory is unavailable")
    safe_config = _safe_qualified_routing_operator_config(config)
    try:
        composition = factory(
            plan=plan,
            asset_configuration=asset_configuration,
            config=safe_config,
            validation_workload=validation_workload,
        )
    except MainlandCapabilityRoutingPreflightError:
        raise
    except Exception:
        _qualified_routing_factory_failure(
            MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_FACTORY_OUTPUT_INVALID
        )
    return _validate_qualified_routing_composition_output(
        composition,
        plan=plan,
    )


def _interrupt_qualified_routing_owner(composition: object | None) -> None:
    interrupt = getattr(composition, "interrupt", None)
    if callable(interrupt):
        with suppress(BaseException):
            interrupt()


def _close_qualified_routing_owner(composition: object | None) -> None:
    close = getattr(composition, "close", None)
    if callable(close):
        with suppress(BaseException):
            close()


def _interrupt_qualified_routing_host(graph: object, composition: object | None) -> None:
    graph_interrupter = getattr(
        graph,
        "interrupt_qualified_routing_runtime",
        None,
    )
    if callable(graph_interrupter):
        with suppress(BaseException):
            graph_interrupter()
    else:
        _interrupt_qualified_routing_owner(composition)


def _close_qualified_routing_host(graph: object, composition: object | None) -> None:
    graph_closer = getattr(
        graph,
        "close_qualified_routing_runtime",
        None,
    )
    if callable(graph_closer):
        with suppress(BaseException):
            graph_closer()
    else:
        _close_qualified_routing_owner(composition)


def run_analysis(
    checkpoint: bool | None = None,
    *,
    qualified_financial_routing: Any | None = None,
    mainland_budget_sources: bool = False,
    mainland_core_sources: bool = False,
    qualified_routing_validation: bool = False,
    qualified_routing_composition_factory: str | None = None,
    qualified_routing_calendar_revision_id: str | None = None,
):
    from tradingagents.analysis_budget import analysis_preparation_scope

    with analysis_preparation_scope(DEFAULT_CONFIG):
        return _run_analysis(
            checkpoint,
            qualified_financial_routing=qualified_financial_routing,
            mainland_budget_sources=mainland_budget_sources,
            mainland_core_sources=mainland_core_sources,
            qualified_routing_validation=qualified_routing_validation,
            qualified_routing_composition_factory=qualified_routing_composition_factory,
            qualified_routing_calendar_revision_id=qualified_routing_calendar_revision_id,
        )


def _run_analysis(
    checkpoint: bool | None = None,
    *,
    qualified_financial_routing: Any | None = None,
    mainland_budget_sources: bool = False,
    mainland_core_sources: bool = False,
    qualified_routing_validation: bool = False,
    qualified_routing_composition_factory: str | None = None,
    qualified_routing_calendar_revision_id: str | None = None,
):
    require_runtime_profile_loading()
    cli_announcements_enabled = None
    if qualified_routing_validation:
        cli_announcements_enabled = announcements_enabled()
        if cli_announcements_enabled:
            raise RuntimeError(
                "qualified_routing_validation_requires_announcements_disabled"
            )
    # First get all user selections
    selections = get_user_selections()

    from tradingagents.full_publication import full_sources, publish_full
    full_owner = full_sources.get() if selections.get("china_a_enhancement_preset") == "all" else None
    if full_owner is not None:
        # Preserve the requested preset in run metadata; the graph itself produces Basic.
        graph_selections = dict(selections, china_a_enhancement_preset="basic")
    else:
        graph_selections = selections
    config = _build_run_config(
        graph_selections, checkpoint, mainland_budget_sources=mainland_budget_sources,
        mainland_core_sources=mainland_core_sources,
    )
    if os.environ.get("TRADINGAGENTS_PROTECTION_CONTEXT"):
        from tradingagents.runtime_protection_handoff import validate_protected_configuration

        validate_protected_configuration(config, phase="step4")
    asset_configuration = None
    asset_configuration_error = None
    capability_routing_plan: MainlandCapabilityRoutingPlan | None = None
    capability_routing_failure: MainlandCapabilityRoutingFailure | None = None
    qualified_validation_calendar_receipt = None
    routing_configuration_requires_identity = capability_routing_configuration_is_explicit(config)
    mainland_symbol_requested = (
        resolve_mainland_instrument(selections["ticker"]) is not None
    )
    fundamentals_requested = any(
        analyst.value == "fundamentals" for analyst in selections["analysts"]
    )
    asset_configuration_required = (
        selections["asset_type"] == "crypto"
        or routing_configuration_requires_identity
        or fundamentals_requested
    )
    should_resolve_asset = asset_configuration_required or mainland_symbol_requested
    if should_resolve_asset:
        try:
            asset_configuration = resolve_run_asset_configuration(
                selections["ticker"],
                config=config,
            )
        except RunAssetConfigurationError as exc:
            # Default market-only mainland routing is additive: bind a legacy plan
            # when an authoritative registry identity exists, but preserve the
            # historical market path when that optional identity is unavailable.
            if asset_configuration_required:
                asset_configuration_error = exc
        else:
            config = dict(config)
            config["asset_configuration_signature"] = (
                asset_configuration.asset_configuration_signature
            )
            if (
                is_mainland_equity_configuration(asset_configuration)
                or routing_configuration_requires_identity
            ):
                routing_preflight = preflight_mainland_capability_routing(
                    asset_configuration,
                    config=config,
                )
                if routing_preflight.passed:
                    capability_routing_plan = routing_preflight.plan
                    if (
                        capability_routing_plan is not None
                        and capability_routing_plan.mode.value
                        == "qualified_v1_shadow"
                    ):
                        direct_plan = (
                            qualified_financial_routing.blueprint.routing_plan
                            if isinstance(
                                qualified_financial_routing,
                                RegisteredProductionQualifiedRoutingComposition,
                            )
                            else qualified_financial_routing.router.routing_plan
                            if isinstance(
                                qualified_financial_routing,
                                QualifiedFinancialRoutingComposition,
                            )
                            else None
                        )
                        if capability_routing_plan.plan_version == "1.2" and (
                            qualified_financial_routing is None
                            or (
                                direct_plan is not None
                                and direct_plan.plan_version in {"1.3", "1.4"}
                            )
                        ):
                            capability_routing_plan = (
                                prepare_mainland_temporal_capability_routing_plan(
                                    capability_routing_plan
                                )
                            )
                    if (
                        capability_routing_plan is not None
                        and capability_routing_plan.mode.value
                        in {"qualified_v1", "qualified_v1_shadow"}
                    ):
                        config["mainland_capability_routing_plan_signature"] = (
                            capability_routing_plan.plan_signature
                        )
                    else:
                        config.pop(
                            "mainland_capability_routing_plan_signature",
                            None,
                        )
                else:
                    capability_routing_failure = routing_preflight.failure
    if capability_routing_plan is not None:
        mode = capability_routing_plan.mode.value
        needs_composition = bool(
            capability_routing_plan.enabled_tushare_capabilities
        ) and (
            mode == "qualified_v1"
            or (mode == "qualified_v1_shadow" and qualified_routing_validation)
        )
        if needs_composition:
            composition_config = dict(config)
            if qualified_routing_composition_factory is not None:
                composition_config[_QUALIFIED_ROUTING_FACTORY_CONFIG_KEY] = (
                    qualified_routing_composition_factory
                )
            try:
                builder_inputs: dict[str, Any] = {
                    "plan": capability_routing_plan,
                    "asset_configuration": asset_configuration,
                    "config": composition_config,
                    "validation_workload": qualified_routing_validation,
                }
                if qualified_financial_routing is not None:
                    builder_inputs["qualified_financial_routing"] = (
                        qualified_financial_routing
                    )
                qualified_financial_routing = (
                    build_qualified_financial_routing_composition(**builder_inputs)
                )
            except MainlandCapabilityRoutingPreflightError as exc:
                capability_routing_failure = exc.failure
                qualified_financial_routing = None
            except Exception:  # noqa: BLE001 - typed, secret-free preflight boundary
                qualified_financial_routing = None
            if (
                qualified_financial_routing is None
                and capability_routing_failure is None
            ):
                capability_routing_failure = mainland_capability_routing_failure(
                    MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_COMPOSITION_MISSING
                )
    if capability_routing_plan is not None and qualified_financial_routing is not None:
        enabled_values = {
            item.value
            for item in capability_routing_plan.enabled_tushare_capabilities
        }
        if isinstance(
            qualified_financial_routing,
            RegisteredProductionQualifiedRoutingComposition,
        ):
            composition_incomplete = (
                qualified_financial_routing.blueprint.routing_plan.plan_signature
                != capability_routing_plan.plan_signature
                or qualified_financial_routing.blueprint.enabled_capabilities
                != capability_routing_plan.enabled_tushare_capabilities
            )
        else:
            try:
                composition_incomplete = (
                    qualified_financial_routing.router.routing_plan.plan_signature
                    != capability_routing_plan.plan_signature
                ) or (
                    "statements" in enabled_values
                    and qualified_financial_routing.statement_request_factory is None
                ) or (
                    "financial_indicators" in enabled_values
                    and qualified_financial_routing.indicator_request_factory is None
                )
            except (AttributeError, TypeError, ValueError):
                composition_incomplete = True
        if composition_incomplete:
            capability_routing_failure = mainland_capability_routing_failure(
                MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_COMPOSITION_MISSING
            )

    if qualified_routing_validation:
        if asset_configuration_error is not None:
            raise asset_configuration_error
        if capability_routing_failure is not None:
            raise MainlandCapabilityRoutingPreflightError(
                capability_routing_failure
            )
        if (
            isinstance(
                qualified_financial_routing,
                RegisteredProductionQualifiedRoutingComposition,
            )
            and capability_routing_plan is not None
            and capability_routing_plan.plan_version in {"1.3", "1.4", "1.5"}
        ):
            try:
                qualified_validation_calendar_receipt = (
                    preflight_production_qualified_calendar_reader(
                        qualified_financial_routing,
                        authorized_calendar_revision_id=(
                            qualified_routing_calendar_revision_id
                        ),
                        requested_session=datetime.date.fromisoformat(
                            selections["analysis_date"]
                        ),
                        evaluated_at=datetime.datetime.now(datetime.timezone.utc),
                    )
                )
            except BaseException:
                _close_qualified_routing_owner(qualified_financial_routing)
                raise

    artifacts = None
    current_phase = "setup"

    try:
        # Normalize analyst selection to predefined order (selection is a 'set', order is fixed)
        selected_set = {analyst.value for analyst in selections["analysts"]}
        selected_analyst_keys = [a for a in ANALYST_ORDER if a in selected_set]
        analyst_execution_plan = build_analyst_execution_plan(selected_analyst_keys)
        analyst_wall_time_tracker = AnalystWallTimeTracker(analyst_execution_plan)

        artifacts = _prepare_run_artifacts(
            config,
            selections,
            cli_announcements_enabled=cli_announcements_enabled,
            qualified_validation_calendar_receipt=(
                qualified_validation_calendar_receipt
            ),
        )
        runtime_writer = RuntimeArtifactWriter(
            artifact_root=artifacts["artifact_root"],
            log_paths=[artifacts["log_file"], artifacts["latest_log_file"]],
            metrics_path=artifacts["metrics_file"],
        )
        artifacts["runtime_writer"] = runtime_writer
        stats_handler = StatsCallbackHandler(metrics_recorder=runtime_writer)
        artifacts["stats_handler"] = stats_handler
    except BaseException:
        _close_qualified_routing_owner(qualified_financial_routing)
        raise
    if asset_configuration_error is not None:
        try:
            return _complete_asset_configuration_failure(
                selections=selections,
                config=config,
                artifacts=artifacts,
                error=asset_configuration_error,
            )
        finally:
            with suppress(Exception):
                runtime_writer.close()
    if capability_routing_failure is not None:
        try:
            return _complete_capability_routing_failure(
                selections=selections,
                config=config,
                artifacts=artifacts,
                asset_configuration=asset_configuration,
                failure=capability_routing_failure,
            )
        finally:
            with suppress(Exception):
                runtime_writer.close()
    current_phase = "graph_initializing"
    _update_run_status(artifacts, current_phase="graph_initializing")
    report_dir = artifacts["report_dir"]

    try:
        # Initialize the graph with callbacks bound to LLMs
        graph = TradingAgentsGraph(
            selected_analyst_keys,
            config=config,
            debug=True,
            callbacks=[stats_handler],
            asset_type=selections["asset_type"],
            asset_configuration=asset_configuration,
            capability_routing_plan=capability_routing_plan,
            qualified_financial_routing=qualified_financial_routing,
        )

        # Initialize message buffer with selected analysts
        message_buffer.init_for_analysis(selected_analyst_keys)
    except BaseException as exc:
        _interrupt_qualified_routing_owner(qualified_financial_routing)
        _close_qualified_routing_owner(qualified_financial_routing)
        with suppress(BaseException):
            _mark_run_failed(artifacts, exc, current_phase=current_phase)
        with suppress(BaseException):
            runtime_writer.close()
        raise

    # Track start time for elapsed display
    start_time = time.time()

    def save_message_decorator(obj, func_name):
        func = getattr(obj, func_name)

        @wraps(func)
        def wrapper(*args, **kwargs):
            func(*args, **kwargs)
            timestamp, message_type, content = obj.messages[-1]
            if message_type == "Data":
                runtime_writer.record_tool_result(timestamp, content)
            else:
                runtime_writer.record_message(timestamp, message_type, content)

        return wrapper

    def save_tool_call_decorator(obj, func_name):
        func = getattr(obj, func_name)

        @wraps(func)
        def wrapper(*args, **kwargs):
            func(*args, **kwargs)
            timestamp, tool_name, args = obj.tool_calls[-1]
            runtime_writer.record_tool_call(timestamp, tool_name, args)

        return wrapper

    def save_report_section_decorator(obj, func_name):
        func = getattr(obj, func_name)

        @wraps(func)
        def wrapper(section_name, content):
            changed = func(section_name, content)
            if not changed:
                return False

            stored = obj.report_sections[section_name]
            if stored:
                started_at = time.monotonic()
                file_name = f"{section_name}.md"
                text = (
                    "\n".join(str(item) for item in stored) if isinstance(stored, list) else stored
                )
                from tradingagents.report_exports import write_advisory_draft
                from tradingagents.report_presentation import advisory_markdown

                path = write_advisory_draft(
                    report_dir, file_name,
                    advisory_markdown(
                        section_name, text, selections.get("output_language", "English")
                    ),
                )
                display.report_ready(section_name, text, path)
                runtime_writer.record_duration(
                    "report",
                    section_name,
                    time.monotonic() - started_at,
                )
            return True

        return wrapper

    try:
        display = create_run_display(
            console,
            message_buffer,
            stats_handler,
            start_time,
        )
    except BaseException as exc:
        _interrupt_qualified_routing_owner(qualified_financial_routing)
        _close_qualified_routing_owner(qualified_financial_routing)
        with suppress(BaseException):
            _mark_run_failed(artifacts, exc, current_phase=current_phase)
        with suppress(BaseException):
            runtime_writer.close()
        raise

    base_add_message = MessageBuffer.add_message.__get__(message_buffer, MessageBuffer)
    base_add_tool_call = MessageBuffer.add_tool_call.__get__(
        message_buffer,
        MessageBuffer,
    )
    base_update_report_section = MessageBuffer.update_report_section.__get__(
        message_buffer,
        MessageBuffer,
    )
    message_buffer.add_message = base_add_message
    message_buffer.add_tool_call = base_add_tool_call
    message_buffer.update_report_section = base_update_report_section
    message_buffer.add_message = save_message_decorator(message_buffer, "add_message")
    message_buffer.add_tool_call = save_tool_call_decorator(message_buffer, "add_tool_call")
    message_buffer.update_report_section = save_report_section_decorator(
        message_buffer,
        "update_report_section",
    )

    spinner_text = f"Analyzing {selections['ticker']} on {selections['analysis_date']}..."
    snapshot_scope = ExitStack()
    primary_failure: BaseException | None = None
    try:
        snapshot_scope.enter_context(_run_diagnostic_scope(artifacts))
        from tradingagents.analysis_budget import analysis_budget_scope

        budget = snapshot_scope.enter_context(analysis_budget_scope(config))
        if budget is not None:
            artifacts["analysis_budget"] = budget
        run_asset = getattr(graph, "asset_configuration", None)
        snapshot_context = (
            authoritative_snapshot_run()
            if run_asset is None
            else authoritative_snapshot_run(asset_configuration=run_asset)
        )
        snapshot_run = snapshot_scope.enter_context(snapshot_context)
        artifacts["run_telemetry_ledger"] = snapshot_run.telemetry_ledger
        stats_handler.set_telemetry_recorder(snapshot_run.telemetry_ledger)
        checkpoint_scope_factory = getattr(graph, "checkpoint_scope", None)
        if callable(checkpoint_scope_factory):
            checkpoint_context = checkpoint_scope_factory(
                selections["ticker"],
                selections["analysis_date"],
                selections["asset_type"],
            )
        elif config.get("checkpoint_enabled"):
            raise RuntimeError(
                "checkpointing is enabled but the graph has no checkpoint scope"
            )
        else:
            checkpoint_context = nullcontext(CheckpointSession({}, False))
        checkpoint_session = snapshot_scope.enter_context(checkpoint_context)
        checkpoint_graph_config = checkpoint_session.graph_config

        display.start()
        # Add initial messages
        message_buffer.add_message("System", f"Selected ticker: {selections['ticker']}")
        if selections["asset_type"] != "stock":
            message_buffer.add_message(
                "System",
                f"Detected asset type: {selections['asset_type']}",
            )
        message_buffer.add_message("System", f"Analysis date: {selections['analysis_date']}")
        message_buffer.add_message(
            "System",
            "Selected analysts: " + ", ".join(analyst.value for analyst in selections["analysts"]),
        )

        # Update agent status to in_progress for the first analyst
        first_analyst = get_initial_analyst_node(analyst_execution_plan)
        message_buffer.update_agent_status(first_analyst, "in_progress")
        analyst_wall_time_tracker.mark_started(selected_analyst_keys[0])
        display.refresh(spinner_text)

        # Initialize state and get graph args with callbacks. A validated resume
        # must reuse its checkpoint evidence instead of reacquiring providers
        # before LangGraph restores the saved node state.
        checkpoint_thread_id = checkpoint_graph_config.get(
            "configurable",
            {},
        ).get("thread_id")
        checkpoint_state = checkpoint_session.checkpoint_state
        if checkpoint_session.resume_from_checkpoint:
            if not isinstance(checkpoint_state, Mapping):
                raise RuntimeError("resumable checkpoint state is unavailable")
            init_agent_state = dict(checkpoint_state)
        else:
            evidence_state = graph.resolve_evidence_state(
                selections["ticker"], selections["analysis_date"]
            )
            initial_state_kwargs: dict[str, Any] = {
                "asset_type": selections["asset_type"],
                "evidence_state": evidence_state,
            }
            if checkpoint_thread_id is not None:
                initial_state_kwargs["checkpoint_thread_id"] = str(
                    checkpoint_thread_id
                )
            init_agent_state = graph.create_initial_state(
                selections["ticker"],
                selections["analysis_date"],
                **initial_state_kwargs,
            )
        if checkpoint_session.routing_compatibility is not None:
            init_agent_state[
                "capability_routing_checkpoint_compatibility"
            ] = checkpoint_session.routing_compatibility.model_dump(mode="json")
        runtime_binder = getattr(graph, "bind_qualified_routing_runtime", None)
        if callable(runtime_binder):
            resume_qualified_routing = bool(
                checkpoint_session.resume_from_checkpoint
                and init_agent_state.get("financial_dispatch_shadow_ledger")
                is not None
            )
            runtime_binder(
                run_id=init_agent_state["run_id"],
                checkpoint_compatibility_known=True,
                resume_from_checkpoint=resume_qualified_routing,
                checkpoint_thread_id=(
                    str(checkpoint_thread_id)
                    if checkpoint_thread_id is not None
                    else None
                ),
                checkpoint_state=(
                    checkpoint_state if resume_qualified_routing else None
                ),
                analysis_as_of_date=str(init_agent_state["trade_date"]),
            )
        # Pass callbacks to graph config for tool execution tracking
        # (LLM tracking is handled separately via LLM constructor)
        args = graph.propagator.get_graph_args(
            callbacks=[stats_handler],
            run_id=init_agent_state.get("run_id"),
        )
        if checkpoint_graph_config:
            args.setdefault("config", {}).setdefault("configurable", {}).update(
                checkpoint_graph_config.get("configurable", {})
            )

        # Stream the analysis
        current_phase = "graph_stream"
        _update_run_status(artifacts, current_phase=current_phase)
        runtime_graph_phase = "analysis"
        runtime_writer.transition_phase(runtime_graph_phase)
        snapshot_run.telemetry_ledger.transition_stage(runtime_graph_phase)
        tracker = StateProgressTracker()
        latest_state = dict(init_agent_state)
        graph_input = (
            None if checkpoint_session.resume_from_checkpoint else init_agent_state
        )
        for chunk in graph.graph.stream(graph_input, **args):
            if budget is not None:
                budget.check()
            observed_phase = _runtime_graph_phase_for_chunk(chunk)
            if _RUNTIME_GRAPH_PHASES.index(observed_phase) > _RUNTIME_GRAPH_PHASES.index(
                runtime_graph_phase
            ):
                runtime_graph_phase = observed_phase
                runtime_writer.transition_phase(runtime_graph_phase)
                snapshot_run.telemetry_ledger.transition_stage(runtime_graph_phase)
            for message in chunk.get("messages", []):
                key = message_key(message)
                if key in message_buffer._processed_message_ids:
                    continue
                message_buffer._processed_message_ids.add(key)

                msg_type, content = classify_message_type(
                    message,
                    runtime_graph_phase=runtime_graph_phase,
                )
                if content and content.strip():
                    message_buffer.add_message(msg_type, content)

                if hasattr(message, "tool_calls") and message.tool_calls:
                    for tool_call in message.tool_calls:
                        if isinstance(tool_call, dict):
                            message_buffer.add_tool_call(
                                tool_call["name"],
                                tool_call["args"],
                            )
                        else:
                            message_buffer.add_tool_call(
                                tool_call.name,
                                tool_call.args,
                            )

            display.refresh(spinner_text)

            for event in tracker.events_for(chunk):
                message_buffer.add_message(event.message_type, event.content)
                display.publish_event(event)

            # Update analyst statuses based on report state (runs on every chunk)
            update_analyst_statuses(
                message_buffer,
                chunk,
                wall_time_tracker=analyst_wall_time_tracker,
            )
            _record_analyst_submission_observability(
                artifacts,
                chunk.get("evidence_state"),
                chunk.get("messages", ()),
            )

            # Research Team - Handle Investment Debate State
            if chunk.get("investment_debate_state"):
                debate_state = chunk["investment_debate_state"]
                bull_hist = debate_state.get("bull_history", "").strip()
                bear_hist = debate_state.get("bear_history", "").strip()
                judge = debate_state.get("judge_decision", "").strip()

                # Only update status when there's actual content
                if bull_hist or bear_hist:
                    update_research_team_status("in_progress")
                if judge:
                    update_research_team_status("completed")
                    message_buffer.update_agent_status("Trader", "in_progress")

            if chunk.get("investment_plan"):
                message_buffer.update_report_section(
                    "investment_plan", chunk["investment_plan"]
                )

            # Trading Team
            if chunk.get("trader_investment_plan"):
                message_buffer.update_report_section(
                    "trader_investment_plan", chunk["trader_investment_plan"]
                )
                if message_buffer.agent_status.get("Trader") != "completed":
                    message_buffer.update_agent_status("Trader", "completed")
                    message_buffer.update_agent_status("Aggressive Analyst", "in_progress")

            # Risk Management Team - Handle Risk Debate State
            if chunk.get("risk_debate_state"):
                risk_state = chunk["risk_debate_state"]
                agg_hist = risk_state.get("aggressive_history", "").strip()
                con_hist = risk_state.get("conservative_history", "").strip()
                neu_hist = risk_state.get("neutral_history", "").strip()
                judge = risk_state.get("judge_decision", "").strip()

                if (
                    agg_hist
                    and message_buffer.agent_status.get("Aggressive Analyst")
                    != "completed"
                ):
                    message_buffer.update_agent_status("Aggressive Analyst", "in_progress")
                if (
                    con_hist
                    and message_buffer.agent_status.get("Conservative Analyst")
                    != "completed"
                ):
                    message_buffer.update_agent_status("Conservative Analyst", "in_progress")
                if (
                    neu_hist
                    and message_buffer.agent_status.get("Neutral Analyst") != "completed"
                ):
                    message_buffer.update_agent_status("Neutral Analyst", "in_progress")
                if judge and message_buffer.agent_status.get("Portfolio Manager") != "completed":
                    message_buffer.update_agent_status("Portfolio Manager", "in_progress")
                    message_buffer.update_agent_status("Aggressive Analyst", "completed")
                    message_buffer.update_agent_status("Conservative Analyst", "completed")
                    message_buffer.update_agent_status("Neutral Analyst", "completed")
                    message_buffer.update_agent_status("Portfolio Manager", "completed")

            if chunk.get("final_trade_decision"):
                message_buffer.update_report_section(
                    "final_trade_decision", chunk["final_trade_decision"]
                )
            if chunk.get("analysis_outcome"):
                message_buffer.update_report_section(
                    "analysis_outcome", chunk["analysis_outcome"]
                )

            latest_state.update(chunk)
            display.refresh(spinner_text)

        final_state = latest_state
        final_state["evidence_gate_mode"] = config.get(
            "evidence_gate_mode",
            "enforce",
        )
        signature_builder = getattr(graph, "_run_signature", None)
        if callable(signature_builder):
            final_state["graph_signature"] = signature_builder(
                selections["asset_type"]
            )

        # Keep analyst statuses evidence-derived. A non-directional fallback
        # report must remain visibly unavailable/degraded/failed at completion.
        _complete_non_analyst_agents(
            message_buffer,
            admission_blocked=_admission_was_blocked(final_state),
        )

        message_buffer.add_message(
            "System", f"Completed analysis for {selections['analysis_date']}"
        )
        message_buffer.add_message("System", analyst_wall_time_tracker.format_summary())

        # Update final report sections
        for section in message_buffer.report_sections:
            if section in final_state:
                message_buffer.update_report_section(section, final_state[section])

        display.refresh()
        current_phase = "report_writing"
        if budget is not None:
            budget.check()
            final_state["analysis_budget"] = budget.receipt()
        _update_run_status(artifacts, current_phase=current_phase)
        from tradingagents.research_stream import verified_research
        full_result=_publish_stream_result(final_state,selections,artifacts,full_owner,budget)
        if verified_research(final_state) is not None and budget is not None:
            budget.check()
        checkpoint_clearer = getattr(graph, "clear_run_checkpoint", None)
        if config.get("checkpoint_enabled"):
            current_phase = "checkpoint_cleanup"
            _update_run_status(artifacts, current_phase=current_phase)
        if callable(checkpoint_clearer):
            checkpoint_clear_kwargs: dict[str, Any] = {}
            if checkpoint_session.run_signature is not None:
                checkpoint_clear_kwargs["run_signature"] = (
                    checkpoint_session.run_signature
                )
            checkpoint_clearer(
                selections["ticker"],
                selections["analysis_date"],
                selections["asset_type"],
                **checkpoint_clear_kwargs,
            )
        elif config.get("checkpoint_enabled"):
            raise RuntimeError(
                "checkpointing is enabled but the graph cannot clear completed runs"
            )
        _mark_run_completed(final_state, artifacts)

    except BaseException as exc:
        primary_failure = exc
        _interrupt_qualified_routing_host(graph, qualified_financial_routing)
        with suppress(BaseException):
            _mark_run_failed(artifacts, exc, current_phase=current_phase)
        raise
    finally:
        terminal_cleanup_failure: BaseException | None = None
        try:
            # close() discards the active exception and would mark an
            # interrupted persistent budget as successfully completed.
            snapshot_scope.__exit__(
                type(primary_failure) if primary_failure is not None else None,
                primary_failure,
                primary_failure.__traceback__ if primary_failure is not None else None,
            )
        except BaseException as exc:
            terminal_cleanup_failure = exc
        try:
            display.close()
        except BaseException as exc:
            if terminal_cleanup_failure is None:
                terminal_cleanup_failure = exc
        message_buffer.add_message = base_add_message
        message_buffer.add_tool_call = base_add_tool_call
        message_buffer.update_report_section = base_update_report_section
        try:
            runtime_writer.close()
        except Exception:
            pass
        except BaseException as exc:
            if terminal_cleanup_failure is None:
                terminal_cleanup_failure = exc
        if terminal_cleanup_failure is not None:
            _interrupt_qualified_routing_host(graph, qualified_financial_routing)
            if primary_failure is None:
                with suppress(BaseException):
                    _mark_run_failed(
                        artifacts,
                        terminal_cleanup_failure,
                        current_phase=current_phase,
                    )
        try:
            _close_qualified_routing_host(graph, qualified_financial_routing)
        finally:
            if terminal_cleanup_failure is not None and primary_failure is None:
                raise terminal_cleanup_failure

    if full_owner is not None and full_result["status"] not in ("completed","custom_complete"):
        raise typer.Exit(code=2)

    # Post-analysis prompts (outside Live context for clean interaction)
    console.print("\n[bold cyan]Analysis Complete![/bold cyan]\n")
    console.print(f"[dim]{analyst_wall_time_tracker.format_summary()}[/dim]")

    # The bounded launcher already published the report before checkpoint cleanup.
    if config.get("bounded_noninteractive") is True:
        return

    # Prompt to save report
    save_choice = typer.prompt("Save report?", default="Y").strip().upper()
    if save_choice in ("Y", "YES", ""):
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        default_path = Path.cwd() / "reports" / f"{selections['ticker']}_{timestamp}"
        save_path_str = typer.prompt(
            "Save path (press Enter for default)",
            default=str(default_path)
        ).strip()
        save_path = Path(save_path_str)
        try:
            report_file = save_report_to_disk(
                final_state, selections["ticker"], save_path,
                output_language=selections.get("output_language", "English"),
            )
            console.print(f"\n[green]✓ Report saved to:[/green] {save_path.resolve()}")
            console.print(f"  [dim]Complete report:[/dim] {report_file}")
        except Exception as e:
            console.print(f"[red]Error saving report: {e}[/red]")

    # Prompt to display full report
    display_choice = typer.prompt("\nDisplay full report on screen?", default="Y").strip().upper()
    if display_choice in ("Y", "YES", ""):
        display_complete_report(final_state)


@app.callback()
def default_analysis_command(
    ctx: typer.Context,
    mainland_core_sources: bool = typer.Option(
        False, "--mainland-core-sources",
        help="Budget/cache-only mainland equity: Tushare market/statements and AKShare local news/summary. "
             "Disable Alpha Vantage, FRED and Polymarket at dispatch; report optional gaps.",
    ),
    mainland_budget_sources: bool = typer.Option(
        False, "--mainland-budget-sources",
        help="Explicit budget/cache-only mainland equity sources: Tushare market/statements, "
             "AKShare company news/summary, Alpha Vantage global macro, FRED and Polymarket. "
             "No source fallback; macro permissions remain required.",
    ),
    checkpoint: bool | None = typer.Option(
        None,
        "--checkpoint/--no-checkpoint",
        help="Enable/disable checkpoint-resume. Omit to honor configuration.",
    ),
    clear_checkpoints: bool = typer.Option(
        False,
        "--clear-checkpoints",
        help="Delete all saved checkpoints before running.",
    ),
    qualified_routing_validation: bool = typer.Option(
        False,
        "--qualified-routing-validation",
        help=(
            "Explicitly execute a configured qualified_v1_shadow composition; "
            "ordinary analysis never runs shadow provider requests."
        ),
    ),
    qualified_routing_composition_factory: str | None = typer.Option(
        None,
        "--qualified-routing-composition-factory",
        help=(
            "Explicit MODULE:CALLABLE factory that supplies plan-bound provider "
            "transports for qualified routing."
        ),
    ),
    qualified_routing_calendar_revision_id: str | None = typer.Option(
        None,
        "--qualified-routing-calendar-revision-id",
        help=(
            "Exact readiness-authorized mainland calendar revision required for "
            "qualified routing validation."
        ),
    ),
) -> None:
    """Run the legacy default analysis when no subcommand is supplied."""
    if ctx.invoked_subcommand is not None:
        return
    if clear_checkpoints:
        from tradingagents.graph.checkpointer import clear_all_checkpoints

        count = clear_all_checkpoints(checkpoint_storage_directory(DEFAULT_CONFIG))
        console.print(f"[yellow]Cleared {count} checkpoint(s).[/yellow]")
    analysis_kwargs: dict[str, Any] = {"checkpoint": checkpoint}
    if mainland_budget_sources:
        analysis_kwargs["mainland_budget_sources"] = True
    if mainland_core_sources:
        analysis_kwargs["mainland_core_sources"] = True
    if qualified_routing_validation:
        analysis_kwargs["qualified_routing_validation"] = True
    if (
        isinstance(qualified_routing_composition_factory, str)
        and qualified_routing_composition_factory
    ):
        analysis_kwargs["qualified_routing_composition_factory"] = (
            qualified_routing_composition_factory
        )
    if (
        isinstance(qualified_routing_calendar_revision_id, str)
        and qualified_routing_calendar_revision_id
    ):
        analysis_kwargs["qualified_routing_calendar_revision_id"] = (
            qualified_routing_calendar_revision_id
        )
    run_analysis(**analysis_kwargs)


@app.command("runtime-artifacts-gc")
def runtime_artifacts_gc(
    results_root: Annotated[
        Path,
        typer.Argument(help="Results root containing runtime_artifacts and run logs."),
    ],
    delete: bool = typer.Option(
        False,
        "--delete",
        help="Delete unreferenced artifacts; the default is a dry run.",
    ),
) -> None:
    """Collect unreferenced runtime payloads outside active analyses."""
    try:
        report = collect_runtime_artifacts(results_root, dry_run=not delete)
    except ActiveRuntimeArtifactRunError as exc:
        raise typer.BadParameter(str(exc)) from exc

    mode = "DELETE" if delete else "DRY RUN"
    typer.echo(
        f"{mode} scanned={report.scanned_artifacts} "
        f"referenced={report.referenced_artifacts} "
        f"removable={report.removable_artifacts} "
        f"removed={report.removed_artifacts} "
        f"bytes={report.removable_bytes}"
    )
    for candidate in report.candidates:
        typer.echo(str(candidate))


@app.command("market-session-calendar-bootstrap")
def market_session_calendar_bootstrap(
    reference_market: Annotated[
        str,
        typer.Option("--reference-market", help="Pinned Reference Market authority."),
    ],
    provider: Annotated[
        str,
        typer.Option("--provider", help="Pinned calendar provider authority."),
    ],
    start_date: Annotated[
        str,
        typer.Option("--start-date", help="Inclusive civil-date lower bound."),
    ],
    end_date: Annotated[
        str,
        typer.Option("--end-date", help="Inclusive civil-date upper bound."),
    ],
    evaluated_at: Annotated[
        str,
        typer.Option(
            "--evaluated-at",
            help="Timezone-aware RFC3339 readiness evaluation instant.",
        ),
    ],
    authorize_provider_io: Annotated[
        bool,
        typer.Option(
            "--authorize-provider-io",
            help="Explicitly authorize the required BaoStock provider workflow.",
        ),
    ] = False,
    force_refresh: Annotated[
        bool,
        typer.Option(
            "--force-refresh",
            help="Acquire and publish even when a ready revision already exists.",
        ),
    ] = False,
) -> None:
    """Explicitly reuse or bootstrap the mainland Market Session Calendar."""

    from pydantic import ValidationError

    from tradingagents.dataflows.baostock_calendar import (
        BaoStockSessionCalendarAcquisitionError,
        BaoStockSessionCalendarFailureReason,
    )
    from tradingagents.market_history import (
        MainlandSessionCalendarReadinessError,
        MarketHistoryConfig,
        MarketSessionCalendarIntegrityError,
        bootstrap as bootstrap_module,
    )
    from tradingagents.market_history.bootstrap import (
        MarketSessionCalendarBootstrapError,
        MarketSessionCalendarBootstrapRequest,
        SystemClock,
    )

    def emit(payload: Mapping[str, object]) -> None:
        typer.echo(
            json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
        )

    try:
        parsed_start_date = datetime.date.fromisoformat(start_date)
        parsed_end_date = datetime.date.fromisoformat(end_date)
        if re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})",
            evaluated_at,
        ) is None:
            raise ValueError
        parsed_evaluated_at = datetime.datetime.fromisoformat(
            evaluated_at.replace("Z", "+00:00")
        )
        history_config = MarketHistoryConfig.from_mapping(DEFAULT_CONFIG)
        request = MarketSessionCalendarBootstrapRequest(
            provider=provider,
            reference_market=reference_market,
            start_date=parsed_start_date,
            end_date=parsed_end_date,
            evaluated_at=parsed_evaluated_at,
            data_usage_mode=history_config.data_usage_mode,
            authorize_provider_io=authorize_provider_io,
            force_refresh=force_refresh,
        )
    except (KeyError, TypeError, ValueError, ValidationError):
        emit(
            {
                "contract_version": "market-session-calendar-bootstrap-error-v1",
                "diagnostic_code": "calendar_bootstrap_request_invalid",
                "failure_category": "request",
            }
        )
        raise typer.Exit(code=2) from None

    try:
        receipt = bootstrap_module.bootstrap_mainland_session_calendar(
            request,
            history_config=history_config,
            clock=SystemClock(),
        )
    except BaoStockSessionCalendarAcquisitionError as exc:
        request_failures = {
            BaoStockSessionCalendarFailureReason.OPERATOR_AUTHORIZATION_REQUIRED,
            BaoStockSessionCalendarFailureReason.UNBOUNDED_RANGE,
            BaoStockSessionCalendarFailureReason.REVERSED_RANGE,
            BaoStockSessionCalendarFailureReason.RANGE_OUT_OF_POLICY,
            BaoStockSessionCalendarFailureReason.UNSUPPORTED_PROVIDER,
            BaoStockSessionCalendarFailureReason.UNSUPPORTED_REFERENCE_MARKET,
            BaoStockSessionCalendarFailureReason.UNSUPPORTED_TIMEZONE,
            BaoStockSessionCalendarFailureReason.UNSUPPORTED_DATA_USAGE_MODE,
            BaoStockSessionCalendarFailureReason.UNSAFE_ACCOUNT_SCOPE,
            BaoStockSessionCalendarFailureReason.UNSUPPORTED_CAPACITY_SCOPE,
            BaoStockSessionCalendarFailureReason.UNSUPPORTED_DATASET,
            BaoStockSessionCalendarFailureReason.UNSUPPORTED_NORMALIZER,
            BaoStockSessionCalendarFailureReason.UNSUPPORTED_PAYLOAD_CONTRACT,
            BaoStockSessionCalendarFailureReason.UNSUPPORTED_SESSION_TIME_CONTRACT,
        }
        category = "request" if exc.reason in request_failures else "provider"
        emit(
            {
                "contract_version": "market-session-calendar-bootstrap-error-v1",
                "diagnostic_code": exc.diagnostic_code,
                "failure_category": category,
                "physical_attempt_count": exc.physical_attempt_count,
                "retryable": exc.retryable,
            }
        )
        raise typer.Exit(code=2 if category == "request" else 3) from None
    except MarketSessionCalendarBootstrapError as exc:
        emit(
            {
                "contract_version": "market-session-calendar-bootstrap-error-v1",
                "diagnostic_code": exc.diagnostic_code,
                "failure_category": "request",
            }
        )
        raise typer.Exit(code=2) from None
    except (
        MainlandSessionCalendarReadinessError,
        MarketSessionCalendarIntegrityError,
    ) as exc:
        emit(
            {
                "contract_version": "market-session-calendar-bootstrap-error-v1",
                "diagnostic_code": exc.diagnostic_code,
                "failure_category": "calendar",
            }
        )
        raise typer.Exit(code=4) from None
    except Exception:
        emit(
            {
                "contract_version": "market-session-calendar-bootstrap-error-v1",
                "diagnostic_code": "calendar_bootstrap_failed",
                "failure_category": "internal",
            }
        )
        raise typer.Exit(code=5) from None

    emit(receipt.model_dump(mode="json"))


@app.command("crypto-identity-registry-refresh")
def crypto_identity_registry_refresh(
    candidate: Annotated[
        Path,
        typer.Argument(
            help="Offline crypto registry candidate JSON to validate and publish."
        ),
    ],
    registry_path: Annotated[
        Path | None,
        typer.Option(help="Registry JSON path; defaults to the production registry."),
    ] = None,
    checksum_path: Annotated[
        Path | None,
        typer.Option(help="SHA-256 manifest path; defaults beside the registry."),
    ] = None,
    env_file: Annotated[
        Path | None,
        typer.Option(help="Environment file updated with the crypto registry pin."),
    ] = None,
    full_tests: Annotated[
        bool,
        typer.Option("--full-tests", help="Run the complete test suite after refresh."),
    ] = False,
) -> None:
    """Validate an offline crypto candidate, publish all pins, and verify."""
    from tradingagents.dataflows.identity_registry_refresh import (
        DEFAULT_CRYPTO_REGISTRY_PATH,
        DEFAULT_ENV_PATH,
        RegistryRefreshError,
        refresh_crypto_identity_registry,
    )

    resolved_registry_path = registry_path or DEFAULT_CRYPTO_REGISTRY_PATH
    try:
        result = refresh_crypto_identity_registry(
            candidate_path=candidate,
            registry_path=resolved_registry_path,
            checksum_path=checksum_path
            or resolved_registry_path.with_suffix(".sha256"),
            env_path=env_file or DEFAULT_ENV_PATH,
            full_tests=full_tests,
        )
    except RegistryRefreshError as exc:
        typer.echo(f"Crypto registry refresh failed: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"Crypto registry refreshed rows={len(result.added)}")
    typer.echo(f"Registry: {result.registry_path}")
    typer.echo(f"SHA-256: {result.digest}")
    typer.echo(f"Environment: {result.env_path}")
    typer.echo("Tests passed")


@app.command("identity-registry-refresh")
def identity_registry_refresh(
    symbols: Annotated[
        list[str],
        typer.Argument(
            help=(
                "Explicit Mainland Instrument symbols such as "
                "600895.SS, 510500.SS, or 000001.SZ."
            )
        ),
    ],
    registry_path: Annotated[
        Path | None,
        typer.Option(help="Registry JSON path; defaults to the production registry."),
    ] = None,
    checksum_path: Annotated[
        Path | None,
        typer.Option(help="SHA-256 manifest path; defaults beside the registry."),
    ] = None,
    env_file: Annotated[
        Path | None,
        typer.Option(help="Environment file updated with the registry path and digest."),
    ] = None,
    timeout_seconds: Annotated[
        float,
        typer.Option(min=1.0, help="Per-exchange request timeout."),
    ] = 20.0,
    full_tests: Annotated[
        bool,
        typer.Option("--full-tests", help="Run the complete test suite after refresh."),
    ] = False,
) -> None:
    """From a source checkout, fetch identities, rebuild, pin, and test."""
    from tradingagents.dataflows.identity_registry_refresh import (
        DEFAULT_ENV_PATH,
        DEFAULT_REGISTRY_PATH,
        REGISTRY_PATH_ENV,
        REGISTRY_SHA256_ENV,
        RegistryRefreshError,
        refresh_identity_registry,
    )

    resolved_registry_path = registry_path or DEFAULT_REGISTRY_PATH
    try:
        result = refresh_identity_registry(
            symbols,
            registry_path=resolved_registry_path,
            checksum_path=checksum_path or resolved_registry_path.with_suffix(".sha256"),
            env_path=env_file or DEFAULT_ENV_PATH,
            timeout_seconds=timeout_seconds,
            full_tests=full_tests,
        )
    except RegistryRefreshError as exc:
        typer.echo(f"Registry refresh failed: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(
        "Registry refreshed "
        f"added={len(result.added)} updated={len(result.updated)} "
        f"unchanged={len(result.unchanged)}"
    )
    typer.echo(f"Registry: {result.registry_path}")
    typer.echo(f"SHA-256: {result.digest}")
    typer.echo(f"Environment: {result.env_path}")
    typer.echo("Tests passed")

    stale_overrides: list[str] = []
    configured_path = os.environ.get(REGISTRY_PATH_ENV)
    if configured_path:
        try:
            path_is_current = Path(configured_path).resolve() == result.registry_path
        except (OSError, ValueError):
            path_is_current = False
        if not path_is_current:
            stale_overrides.append(REGISTRY_PATH_ENV)
    configured_digest = os.environ.get(REGISTRY_SHA256_ENV)
    if configured_digest and configured_digest.strip().lower() != result.digest:
        stale_overrides.append(REGISTRY_SHA256_ENV)
    if stale_overrides:
        typer.echo(
            "Warning: stale process environment overrides detected: "
            f"{', '.join(stale_overrides)}. If these variables are exported by "
            "your shell or service, unset them before the next analysis so "
            f"{result.env_path.name} can take effect.",
            err=True,
        )


@app.command()
def analyze(
    mainland_core_sources: bool = typer.Option(
        False, "--mainland-core-sources",
        help="Budget/cache-only mainland equity: Tushare market/statements and AKShare local news/summary. "
             "Disable Alpha Vantage, FRED and Polymarket at dispatch; report optional gaps.",
    ),
    mainland_budget_sources: bool = typer.Option(
        False, "--mainland-budget-sources",
        help="Explicit budget/cache-only mainland equity sources: Tushare market/statements, "
             "AKShare company news/summary, Alpha Vantage global macro, FRED and Polymarket. "
             "No source fallback; macro permissions remain required.",
    ),
    checkpoint: bool | None = typer.Option(
        None,
        "--checkpoint/--no-checkpoint",
        help="Enable/disable checkpoint-resume (save state after each node so a "
        "crashed run can resume). Omit to honor TRADINGAGENTS_CHECKPOINT_ENABLED.",
    ),
    clear_checkpoints: bool = typer.Option(
        False,
        "--clear-checkpoints",
        help="Delete all saved checkpoints before running (force fresh start).",
    ),
    qualified_routing_validation: bool = typer.Option(
        False,
        "--qualified-routing-validation",
        help=(
            "Explicitly execute a configured qualified_v1_shadow composition; "
            "ordinary analysis never runs shadow provider requests."
        ),
    ),
    qualified_routing_composition_factory: str | None = typer.Option(
        None,
        "--qualified-routing-composition-factory",
        help=(
            "Explicit MODULE:CALLABLE factory that supplies plan-bound provider "
            "transports for qualified routing."
        ),
    ),
    qualified_routing_calendar_revision_id: str | None = typer.Option(
        None,
        "--qualified-routing-calendar-revision-id",
        help=(
            "Exact readiness-authorized mainland calendar revision required for "
            "qualified routing validation."
        ),
    ),
):
    require_runtime_profile_loading()
    if clear_checkpoints:
        from tradingagents.graph.checkpointer import clear_all_checkpoints
        n = clear_all_checkpoints(checkpoint_storage_directory(DEFAULT_CONFIG))
        console.print(f"[yellow]Cleared {n} checkpoint(s).[/yellow]")
    analysis_kwargs: dict[str, Any] = {"checkpoint": checkpoint}
    if mainland_budget_sources:
        analysis_kwargs["mainland_budget_sources"] = True
    if mainland_core_sources:
        analysis_kwargs["mainland_core_sources"] = True
    if qualified_routing_validation:
        analysis_kwargs["qualified_routing_validation"] = True
    if (
        isinstance(qualified_routing_composition_factory, str)
        and qualified_routing_composition_factory
    ):
        analysis_kwargs["qualified_routing_composition_factory"] = (
            qualified_routing_composition_factory
        )
    if (
        isinstance(qualified_routing_calendar_revision_id, str)
        and qualified_routing_calendar_revision_id
    ):
        analysis_kwargs["qualified_routing_calendar_revision_id"] = (
            qualified_routing_calendar_revision_id
        )
    run_analysis(**analysis_kwargs)


@app.command("replay-recorded")
def replay_recorded(
    fixture: Annotated[
        str,
        typer.Argument(help="Recorded fixture ticker or SHA-256 content address."),
    ],
    output_directory: Annotated[
        Path,
        typer.Option(
            "--output-directory",
            help="Directory for the deterministic audit and report.",
        ),
    ],
    manifest: Annotated[
        Path,
        typer.Option(
            "--manifest",
            help="Typed recorded-fixture expectation manifest.",
        ),
    ] = DEFAULT_RECORDED_FIXTURE_MANIFEST,
) -> None:
    """Replay a recorded run offline without providers or models."""

    fixture_key = fixture.strip()
    matches = tuple(
        candidate
        for candidate in load_recorded_run_fixtures(manifest)
        if candidate.content_sha256 == fixture_key
        or candidate.recorded.run.ticker.casefold() == fixture_key.casefold()
    )
    if len(matches) != 1:
        raise typer.BadParameter(
            "fixture must identify exactly one recorded ticker or content address"
        )
    result = replay_recorded_run(matches[0], output_directory)
    typer.echo(
        json.dumps(
            {
                "terminal_contract": result.terminal.model_dump(mode="json"),
                "blocked_stage": result.blocked_stage,
                "counters": result.counters.model_dump(mode="json"),
                "report_path": str(result.report_path),
                "audit_path": str(result.audit_path),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    app()

