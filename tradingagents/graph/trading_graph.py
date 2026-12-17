# TradingAgents/graph/trading_graph.py

import json
import logging
import os
from collections.abc import Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

import yfinance as yf
from langgraph.prebuilt import ToolNode

# Import the abstract tool methods from agent_utils
from tradingagents.agents.utils.agent_utils import (
    build_instrument_context,
    get_global_news,
    get_insider_transactions,
    get_macro_indicators,
    get_news,
    get_prediction_markets,
    resolve_instrument_identity,
)
from tradingagents.agents.utils.core_stock_tools import (
    get_stock_data_with_evidence as get_stock_data,
)
from tradingagents.agents.utils.market_data_validation_tools import (
    get_verified_market_snapshot_with_evidence as get_verified_market_snapshot,
)
from tradingagents.agents.utils.memory import TradingMemoryLog
from tradingagents.agents.utils.technical_indicators_tools import (
    get_indicators_with_evidence as get_indicators,
)
from tradingagents.analysis_budget import checkpoint_storage_directory
from tradingagents.asset_configuration import (
    RunAssetConfiguration,
    RunAssetConfigurationError,
    resolve_run_asset_configuration,
)
from tradingagents.capability_routing import (
    MainlandCapabilityRoutingCheckpointAction,
    MainlandCapabilityRoutingCheckpointCompatibility,
    MainlandCapabilityRoutingCheckpointError,
    MainlandCapabilityRoutingCheckpointFailureReason,
    MainlandCapabilityRoutingFailureReason,
    MainlandCapabilityRoutingPlan,
    MainlandCapabilityRoutingPreflightError,
    TushareCapability,
    capability_routing_configuration_is_explicit,
    is_mainland_equity_configuration,
    mainland_capability_routing_failure,
    preflight_mainland_capability_routing,
    prepare_mainland_temporal_capability_routing_plan,
    start_new_mainland_capability_routing_run,
    validate_mainland_capability_routing_checkpoint,
)
from tradingagents.cninfo_production_binding import CninfoProductionBinding
from tradingagents.dataflows.cninfo_listing_publication import CninfoListingBoard
from tradingagents.dataflows.config import set_config
from tradingagents.dataflows.errors import VendorError
from tradingagents.dataflows.financial_capability_routing import (
    FinancialCapabilityRoutingRequest,
    FinancialCapabilityRoutingResult,
)
from tradingagents.dataflows.financial_contracts import (
    FinancialAvailabilityScope,
    FinancialConsolidationScope,
)
from tradingagents.dataflows.instrument_identity import RegistryFailureReason
from tradingagents.dataflows.market_snapshot import (
    authoritative_snapshot_run,
    get_active_run_telemetry,
)
from tradingagents.dataflows.stockstats_utils import yf_retry
from tradingagents.dataflows.utils import safe_ticker_component
from tradingagents.decision_audit import write_immutable_decision_audit
from tradingagents.decision_policy import (
    DecisionHorizon,
    DecisionPolicyEngine,
    is_canonical_run_id,
    stable_evidence_semantic_digest,
)
from tradingagents.default_config import DEFAULT_CONFIG, require_runtime_profile_loading
from tradingagents.evidence import (
    EvidenceState,
    InstrumentKind,
    acquire_run_evidence,
    capability_profile_for,
)
from tradingagents.evidence_artifacts import AuditEvidenceProjection
from tradingagents.llm_clients import create_llm_client
from tradingagents.qualified_routing_composition import (
    ProductionFinancialEligibilityRuntimeInputs,
    ProductionQualifiedRoutingRunBinding,
    ProductionQualifiedRoutingRuntime,
    RegisteredProductionQualifiedRoutingComposition,
)
from tradingagents.qualified_routing_eligibility_lifecycle import (
    FinancialEligibilityAcquisitionContextOwner,
    QualifiedFinancialRoutingComposition,
)
from tradingagents.qualified_routing_lifecycle import (
    ProductionQualifiedRoutingLifecycleError,
    ProductionQualifiedRoutingLifecycleFailureReason,
)
from tradingagents.reporting import write_report_tree
from tradingagents.run_telemetry import RunTelemetryCallbackHandler
from tradingagents.strategy_registry import (
    CRYPTO_DECISION_HORIZON,
    DEFAULT_DECISION_HORIZON,
    create_production_decision_policy,
)
from tradingagents.terminal_contract import (
    RunLifecycleStatus,
    TerminalContract,
    TerminalOutcomeKind,
    authorized_trading_decision_from_state,
)

from .checkpointer import clear_checkpoint, get_checkpointer, thread_id
from .conditional_logic import ConditionalLogic
from .financial_tools import (
    FinancialDispatchToolNode,
)
from .propagation import Propagator
from .reflection import Reflector
from .setup import GraphSetup
from .signal_processing import SignalProcessor

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CheckpointSession:
    """Graph invocation metadata for one checkpoint-compatible run."""

    graph_config: dict[str, Any]
    resume_from_checkpoint: bool
    routing_compatibility: MainlandCapabilityRoutingCheckpointCompatibility | None = None
    run_signature: str | None = None
    checkpoint_state: Mapping[str, Any] | None = None


def _coerce_max_retries(value):
    """Validate an ``llm_max_retries`` value to a non-negative int.

    Accepts an int or a numeric string (env vars arrive as strings). Rejects
    booleans and negatives loudly so a misconfiguration fails at startup rather
    than silently disabling retries.
    """
    if isinstance(value, bool):
        raise ValueError(f"llm_max_retries must be an integer, not a boolean: {value!r}")
    try:
        n = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"llm_max_retries must be an integer, got {value!r}") from exc
    if n < 0:
        raise ValueError(f"llm_max_retries must be >= 0, got {n}")
    return n


def _checkpoint_run_id(checkpoint_thread_id: str) -> str:
    """Derive the canonical run identity bound to one checkpoint thread."""

    return "run:" + sha256(
        f"checkpoint:{checkpoint_thread_id}".encode()
    ).hexdigest()


def _render_recoverable_vendor_error(exc: VendorError) -> str:
    """Render only typed vendor exhaustion as bounded, non-evidentiary data."""
    return (
        "DATA_UNAVAILABLE: the requested data source did not return usable data "
        f"({type(exc).__name__})."
    )


class TradingAgentsGraph:
    """Main class that orchestrates the trading agents framework."""

    def __init__(
        self,
        selected_analysts=("market", "social", "news", "fundamentals"),
        debug=False,
        config: dict[str, Any] = None,
        callbacks: list | None = None,
        decision_policy: DecisionPolicyEngine | None = None,
        decision_horizon: DecisionHorizon | None = None,
        asset_type: str | None = None,
        asset_configuration: RunAssetConfiguration | None = None,
        capability_routing_plan: MainlandCapabilityRoutingPlan | None = None,
        qualified_financial_routing: (
            QualifiedFinancialRoutingComposition
            | RegisteredProductionQualifiedRoutingComposition
            | None
        ) = None,
        instrument_symbol: str | None = None,
    ):
        """Initialize the trading agents graph and components.

        Args:
            selected_analysts: List of analyst types to include
            debug: Whether to run in debug mode
            config: Configuration dictionary. If None, uses default config
            callbacks: Optional list of callback handlers (e.g., for tracking LLM/tool stats)
            decision_policy: Optional deterministic registry for final decisions.
            decision_horizon: Required horizon for rule-backed decisions.
            asset_type: Legacy graph mode when no run asset configuration exists.
            asset_configuration: Authoritative immutable run asset resolved before
                graph construction.
            qualified_financial_routing: Optional immutable Ticket 10 composition
                for qualified mainland statement and indicator routing.
            instrument_symbol: Programmatic resolution boundary used to resolve the
                run asset before clients, workflow, or checkpoint state are built.
        """
        require_runtime_profile_loading()
        resolved_config = config or DEFAULT_CONFIG
        from tradingagents.analysis_budget import validate_budget_config

        if resolved_config.get("analysis_budget_enabled", False) is not False:
            from tradingagents.budget_preflight import validate_budget_routes
            from tradingagents.dataflows.config import preview_config

            resolved_config = preview_config(resolved_config)
            selected_analysts = tuple(selected_analysts)
            route_symbol = (asset_configuration.instrument_identity.symbol
                            if asset_configuration is not None else instrument_symbol)
            validate_budget_routes(resolved_config, selected_analysts=selected_analysts,
                                   symbol=route_symbol)
        else:
            validate_budget_config(resolved_config)
        if asset_configuration is None and instrument_symbol is not None:
            asset_configuration = resolve_run_asset_configuration(
                instrument_symbol,
                config=resolved_config,
            )
        if asset_configuration is not None:
            if (
                instrument_symbol is not None
                and not asset_configuration.matches_symbol(instrument_symbol)
            ):
                raise RunAssetConfigurationError(
                    reason=RegistryFailureReason.MALFORMED,
                    diagnostic_code="asset_identity_configuration_mismatch",
                    source_ref=asset_configuration.registry_source_ref,
                )
            instrument_kind = asset_configuration.instrument_kind
            configured_asset_type = asset_configuration.asset_type
            if (
                asset_type is not None
                and self._normalize_asset_type(asset_type) != configured_asset_type
            ):
                raise RunAssetConfigurationError(
                    reason=RegistryFailureReason.MALFORMED,
                    diagnostic_code="asset_type_configuration_mismatch",
                    source_ref=asset_configuration.registry_source_ref,
                )
        else:
            configured_asset_type = asset_type or "stock"
            instrument_kind = self._instrument_kind_for_asset_type(
                configured_asset_type
            )
            if instrument_kind is InstrumentKind.CRYPTO:
                raise RunAssetConfigurationError(
                    reason=RegistryFailureReason.NOT_CONFIGURED,
                    diagnostic_code="crypto_asset_configuration_required",
                    source_ref="crypto-identity-registry:unresolved",
                )
        normalized_asset_type = self._asset_type_for_instrument_kind(instrument_kind)
        if (
            asset_configuration is not None
            and is_mainland_equity_configuration(asset_configuration)
        ):
            if capability_routing_plan is None:
                routing_preflight = preflight_mainland_capability_routing(
                    asset_configuration,
                    config=resolved_config,
                )
                if not routing_preflight.passed:
                    if routing_preflight.failure is None:  # pragma: no cover
                        raise RuntimeError("routing preflight failure is unavailable")
                    raise MainlandCapabilityRoutingPreflightError(
                        routing_preflight.failure
                    )
                capability_routing_plan = routing_preflight.plan
                if (
                    capability_routing_plan is not None
                    and capability_routing_plan.mode.value
                    == "qualified_v1_shadow"
                    and capability_routing_plan.plan_version == "1.2"
                ):
                    capability_routing_plan = (
                        prepare_mainland_temporal_capability_routing_plan(
                            capability_routing_plan
                        )
                    )
        elif capability_routing_plan is not None:
            raise ValueError(
                "mainland Capability Routing Plan requires a mainland Equity identity"
            )
        elif capability_routing_configuration_is_explicit(resolved_config):
            routing_preflight = preflight_mainland_capability_routing(
                None,
                config=resolved_config,
            )
            if routing_preflight.failure is None:  # pragma: no cover - model invariant
                raise RuntimeError("routing preflight failure is unavailable")
            raise MainlandCapabilityRoutingPreflightError(
                routing_preflight.failure
            )
        if (
            capability_routing_plan is not None
            and capability_routing_plan.mode.value == "qualified_v1"
        ):
            raise MainlandCapabilityRoutingPreflightError(
                mainland_capability_routing_failure(
                    MainlandCapabilityRoutingFailureReason.QUALIFIED_V1_AUTHORITY_DISABLED
                )
            )
        requested_analysts = tuple(selected_analysts)
        effective_analysts = self._analysts_for_instrument_kind(
            requested_analysts,
            instrument_kind,
        )
        if qualified_financial_routing is not None:
            if (
                capability_routing_plan is None
                or capability_routing_plan.mode.value
                not in {"qualified_v1", "qualified_v1_shadow"}
            ):
                raise ValueError(
                    "qualified financial routing requires a qualified mainland "
                    "Capability Routing Plan"
                )
            if isinstance(
                qualified_financial_routing,
                RegisteredProductionQualifiedRoutingComposition,
            ):
                composition_plan_signature = (
                    qualified_financial_routing.blueprint.plan_signature
                )
            else:
                composition_plan_signature = (
                    qualified_financial_routing.router.routing_plan.plan_signature
                )
            if composition_plan_signature != capability_routing_plan.plan_signature:
                raise MainlandCapabilityRoutingPreflightError(
                    mainland_capability_routing_failure(
                        MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_COMPOSITION_MISSING
                    ),
                    message=(
                        "qualified financial routing Capability Routing Plan "
                        "is immutable"
                    ),
                )
        if (
            capability_routing_plan is not None
            and capability_routing_plan.mode.value == "qualified_v1"
            and capability_routing_plan.enabled_tushare_capabilities
            and qualified_financial_routing is None
        ):
            raise MainlandCapabilityRoutingPreflightError(
                mainland_capability_routing_failure(
                    MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_COMPOSITION_MISSING
                )
            )
        if (
            isinstance(
                qualified_financial_routing,
                QualifiedFinancialRoutingComposition,
            )
            and capability_routing_plan is not None
        ):
            enabled_capabilities = set(
                capability_routing_plan.enabled_tushare_capabilities
            )
            composition_incomplete = (
                TushareCapability.STATEMENTS in enabled_capabilities
                and qualified_financial_routing.statement_request_factory is None
            ) or (
                TushareCapability.FINANCIAL_INDICATORS in enabled_capabilities
                and qualified_financial_routing.indicator_request_factory is None
            )
            if composition_incomplete:
                raise MainlandCapabilityRoutingPreflightError(
                    mainland_capability_routing_failure(
                        MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_COMPOSITION_MISSING
                    )
                )
        self.debug = debug
        self.config = dict(resolved_config)
        if asset_configuration is not None:
            configured_signature = self.config.get("asset_configuration_signature")
            if (
                configured_signature is not None
                and configured_signature
                != asset_configuration.asset_configuration_signature
            ):
                raise RunAssetConfigurationError(
                    reason=RegistryFailureReason.INTEGRITY_FAILURE,
                    diagnostic_code="asset_configuration_signature_mismatch",
                    source_ref=asset_configuration.registry_source_ref,
                )
            self.config["asset_configuration_signature"] = (
                asset_configuration.asset_configuration_signature
            )
        if (
            capability_routing_plan is not None
            and capability_routing_plan.mode.value
            in {"qualified_v1", "qualified_v1_shadow"}
        ):
            configured_routing_signature = self.config.get(
                "mainland_capability_routing_plan_signature"
            )
            if (
                configured_routing_signature is not None
                and configured_routing_signature
                != capability_routing_plan.plan_signature
            ):
                raise ValueError("Capability Routing Plan signature mismatch")
            self.config["mainland_capability_routing_plan_signature"] = (
                capability_routing_plan.plan_signature
            )
        else:
            self.config.pop("mainland_capability_routing_plan_signature", None)
        self.callbacks = callbacks or []
        self.asset_configuration = asset_configuration
        self.capability_routing_plan = capability_routing_plan
        self.qualified_financial_routing = qualified_financial_routing
        self._managed_qualified_routing_composition = (
            qualified_financial_routing
            if isinstance(
                qualified_financial_routing,
                RegisteredProductionQualifiedRoutingComposition,
            )
            else None
        )
        self._validated_cninfo_production_binding()
        self._financial_eligibility_context_owner: (
            FinancialEligibilityAcquisitionContextOwner | None
        ) = None
        self.decision_policy = (
            decision_policy
            if decision_policy is not None
            else create_production_decision_policy()
        )
        self._decision_horizon_is_explicit = (
            decision_horizon is not None or decision_policy is not None
        )
        self.decision_horizon = (
            decision_horizon
            if self._decision_horizon_is_explicit
            else (
                asset_configuration.horizon
                if asset_configuration is not None
                else (
                    CRYPTO_DECISION_HORIZON
                    if instrument_kind is InstrumentKind.CRYPTO
                    else DEFAULT_DECISION_HORIZON
                )
            )
        )
        if (
            asset_configuration is not None
            and self.decision_horizon != asset_configuration.horizon
        ):
            raise RunAssetConfigurationError(
                reason=RegistryFailureReason.MALFORMED,
                diagnostic_code="asset_horizon_configuration_mismatch",
                source_ref=asset_configuration.registry_source_ref,
            )

        # Update the interface's config
        set_config(self.config)

        # Create necessary directories
        os.makedirs(self.config["data_cache_dir"], exist_ok=True)
        os.makedirs(self.config["results_dir"], exist_ok=True)

        # Initialize LLMs with provider-specific thinking configuration
        llm_kwargs = self._get_provider_kwargs()

        # Add callbacks to kwargs if provided (passed to LLM constructor)
        if self.callbacks:
            llm_kwargs["callbacks"] = self.callbacks

        deep_kwargs = llm_kwargs.copy()
        quick_kwargs = llm_kwargs.copy()

        if self.config["llm_provider"].lower() == "openai":
            from tradingagents.llm_clients import astra

            if astra.native_endpoint(self.config.get("backend_url")):
                if self.config["quick_think_llm"] == astra.MODEL:
                    quick_kwargs.setdefault("reasoning_effort", astra.QUICK_EFFORT)
                if self.config["deep_think_llm"] == astra.MODEL:
                    deep_kwargs.setdefault("reasoning_effort", astra.DEEP_EFFORT)

        deep_client = create_llm_client(
            provider=self.config["llm_provider"],
            model=self.config["deep_think_llm"],
            base_url=self.config.get("backend_url"),
            **deep_kwargs,
        )
        quick_client = create_llm_client(
            provider=self.config["llm_provider"],
            model=self.config["quick_think_llm"],
            base_url=self.config.get("backend_url"),
            **quick_kwargs,
        )

        self.deep_thinking_llm = deep_client.get_llm()
        self.quick_thinking_llm = quick_client.get_llm()

        self.memory_log = TradingMemoryLog(self.config)

        # Create tool nodes
        self.tool_nodes = self._create_tool_nodes()

        # Initialize components
        self.conditional_logic = ConditionalLogic(
            max_debate_rounds=self.config["max_debate_rounds"],
            max_risk_discuss_rounds=self.config["max_risk_discuss_rounds"],
        )
        self.graph_setup = GraphSetup(
            self.quick_thinking_llm,
            self.deep_thinking_llm,
            self.tool_nodes,
            self.conditional_logic,
            evidence_gate_mode=self.config.get("evidence_gate_mode", "enforce"),
            decision_policy=self.decision_policy,
            decision_horizon=self.decision_horizon,
        )

        self.propagator = Propagator(
            max_recur_limit=self.config.get("max_recur_limit", 100),
        )
        self.reflector = Reflector(self.quick_thinking_llm)
        self.signal_processor = SignalProcessor(self.quick_thinking_llm)

        # State tracking
        self.curr_state = None
        self.ticker = None
        self.log_states_dict = {}  # date to full state dict

        # Graph-shape-affecting run choices, kept for the checkpoint signature.
        self.instrument_kind = instrument_kind
        self.capability_profile = capability_profile_for(instrument_kind)
        self.asset_type = normalized_asset_type
        self._requested_analysts = requested_analysts
        self.selected_analysts = effective_analysts

        # Set up the graph: keep the workflow for recompilation with a checkpointer.
        self.workflow = self.graph_setup.setup_graph(self.selected_analysts)
        self.graph = self.workflow.compile()
        self._checkpointer_ctx = None
        self._active_checkpointer = None

    @staticmethod
    def _instrument_kind_for_asset_type(
        asset_type: str | InstrumentKind,
    ) -> InstrumentKind:
        if isinstance(asset_type, InstrumentKind):
            if asset_type in {InstrumentKind.EQUITY, InstrumentKind.CRYPTO}:
                return asset_type
            raise ValueError("instrument kind must be equity or crypto")
        normalized = str(asset_type).strip().casefold()
        if normalized not in {"stock", "crypto"}:
            raise ValueError("asset_type must be one of: stock, crypto")
        return (
            InstrumentKind.CRYPTO
            if normalized == "crypto"
            else InstrumentKind.EQUITY
        )

    @staticmethod
    def _asset_type_for_instrument_kind(instrument_kind: InstrumentKind) -> str:
        return "crypto" if instrument_kind is InstrumentKind.CRYPTO else "stock"

    @classmethod
    def _normalize_asset_type(cls, asset_type: str | InstrumentKind) -> str:
        """Backward-compatible wire representation for saved state and callers."""
        return cls._asset_type_for_instrument_kind(
            cls._instrument_kind_for_asset_type(asset_type)
        )

    @staticmethod
    def _analysts_for_instrument_kind(
        selected_analysts: tuple[str, ...],
        instrument_kind: InstrumentKind,
    ) -> tuple[str, ...]:
        applicable = frozenset(
            capability_profile_for(instrument_kind).applicable_analysts
        )
        return tuple(
            analyst for analyst in selected_analysts if analyst in applicable
        )

    @staticmethod
    def _analysts_for_asset_type(
        selected_analysts: tuple[str, ...],
        asset_type: str,
    ) -> tuple[str, ...]:
        kind = TradingAgentsGraph._instrument_kind_for_asset_type(asset_type)
        return TradingAgentsGraph._analysts_for_instrument_kind(
            selected_analysts,
            kind,
        )

    def _configure_asset_type(self, asset_type: str) -> None:
        instrument_kind = self._instrument_kind_for_asset_type(asset_type)
        normalized = self._asset_type_for_instrument_kind(instrument_kind)
        asset_configuration = getattr(self, "asset_configuration", None)
        if asset_configuration is not None:
            if normalized != asset_configuration.asset_type:
                raise RunAssetConfigurationError(
                    reason=RegistryFailureReason.MALFORMED,
                    diagnostic_code="asset_type_configuration_mismatch",
                    source_ref=asset_configuration.registry_source_ref,
                )
            return
        if instrument_kind is InstrumentKind.CRYPTO:
            raise RunAssetConfigurationError(
                reason=RegistryFailureReason.NOT_CONFIGURED,
                diagnostic_code="crypto_asset_configuration_required",
                source_ref="crypto-identity-registry:unresolved",
            )
        if not hasattr(self, "_requested_analysts") or not hasattr(
            self,
            "graph_setup",
        ):
            self.instrument_kind = instrument_kind
            self.capability_profile = capability_profile_for(instrument_kind)
            self.asset_type = normalized
            return
        selected_analysts = self._analysts_for_instrument_kind(
            self._requested_analysts,
            instrument_kind,
        )
        decision_horizon = self.decision_horizon
        if not self._decision_horizon_is_explicit:
            decision_horizon = (
                CRYPTO_DECISION_HORIZON
                if instrument_kind is InstrumentKind.CRYPTO
                else DEFAULT_DECISION_HORIZON
            )
        if (
            normalized == self.asset_type
            and selected_analysts == self.selected_analysts
            and decision_horizon == self.decision_horizon
        ):
            return
        self.asset_type = normalized
        self.instrument_kind = instrument_kind
        self.capability_profile = capability_profile_for(instrument_kind)
        self.selected_analysts = selected_analysts
        self.decision_horizon = decision_horizon
        self.graph_setup.decision_horizon = decision_horizon
        self.workflow = self.graph_setup.setup_graph(selected_analysts)
        self.graph = self.workflow.compile()

    def _get_provider_kwargs(self) -> dict[str, Any]:
        """Get provider-specific kwargs for LLM client creation."""
        kwargs = {}
        provider = self.config.get("llm_provider", "").lower()

        if provider == "google":
            thinking_level = self.config.get("google_thinking_level")
            if thinking_level:
                kwargs["thinking_level"] = thinking_level

        elif provider == "openai":
            reasoning_effort = self.config.get("openai_reasoning_effort")
            if reasoning_effort:
                kwargs["reasoning_effort"] = reasoning_effort

        elif provider == "deepseek":
            from tradingagents.analysis_budget import coerce_deepseek_reasoning_effort

            effort = coerce_deepseek_reasoning_effort(self.config.get("deepseek_reasoning_effort"))
            if effort is not None:
                kwargs["reasoning_effort"] = effort

        elif provider == "anthropic":
            effort = self.config.get("anthropic_effort")
            if effort:
                kwargs["effort"] = effort

        # Sampling temperature is cross-provider: forward it whenever set.
        # float() here so a value coming from a TRADINGAGENTS_TEMPERATURE env
        # string ("0.2") works the same as a programmatic float.
        temperature = self.config.get("temperature")
        if temperature is not None and temperature != "":
            kwargs["temperature"] = float(temperature)

        # SDK retry budget is cross-provider. Forward it only when explicitly set
        # so each provider keeps its own default (usually 2) otherwise (#1091).
        max_retries = self.config.get("llm_max_retries")
        if max_retries is not None and max_retries != "":
            kwargs["max_retries"] = _coerce_max_retries(max_retries)

        output_limit = self.config.get("llm_max_output_tokens")
        if output_limit is not None:
            from tradingagents.analysis_budget import coerce_output_token_limit

            if provider != "deepseek":
                from tradingagents.llm_clients.astra import supports_output_limit

                if not supports_output_limit(self.config):
                    raise ValueError("llm_max_output_tokens requires DeepSeek or a supported OpenAI profile")
            kwargs["max_tokens"] = coerce_output_token_limit(output_limit)

        return kwargs

    def _create_tool_nodes(self) -> dict[str, Any]:
        """Create tool nodes for different data sources using abstract methods."""
        qualified_financial_routing = getattr(
            self,
            "qualified_financial_routing",
            None,
        )
        qualified_financial_tool_routing = (
            qualified_financial_routing
            if isinstance(
                qualified_financial_routing,
                QualifiedFinancialRoutingComposition,
            )
            and (
                qualified_financial_routing.statement_request_factory is not None
                or qualified_financial_routing.indicator_request_factory is not None
            )
            else None
        )
        qualified_context_owner = getattr(
            self,
            "_financial_eligibility_context_owner",
            None,
        )
        context_owner_routing = None
        if qualified_context_owner is not None:
            try:
                context_owner_routing = qualified_context_owner.financial_routing
            except ProductionQualifiedRoutingLifecycleError as exc:
                if exc.reason is not (
                    ProductionQualifiedRoutingLifecycleFailureReason.ELIGIBILITY_CONTEXT_UNBOUND
                ):
                    raise
        effective_financial_tool_routing = (
            qualified_financial_tool_routing or context_owner_routing
        )
        return {
            "market": ToolNode(
                [
                    # Core stock data tools
                    get_stock_data,
                    # Technical indicators
                    get_indicators,
                    # Deterministic verification snapshot (bound to the analyst
                    # LLM and required by its prompt; must be executable here or
                    # the call fails and the model reports it "unavailable").
                    get_verified_market_snapshot,
                ],
                handle_tool_errors=_render_recoverable_vendor_error,
            ),
            "social": ToolNode(
                [
                    # News tools for social media analysis
                    get_news,
                ]
            ),
            "news": ToolNode(
                [
                    # News and insider information
                    get_news,
                    get_global_news,
                    *(
                        [] if (
                            getattr(self, "asset_configuration", None) is not None
                            and self.asset_configuration.instrument_identity.venue in {"XSHG", "XSHE"}
                        ) else [get_insider_transactions]
                    ),
                    get_macro_indicators,
                    get_prediction_markets,
                ]
            ),
            "fundamentals": FinancialDispatchToolNode(
                config=getattr(self, "config", None),
                qualified_statement_router=(
                    effective_financial_tool_routing.router
                    if effective_financial_tool_routing is not None
                    else None
                ),
                qualified_statement_request_factory=(
                    qualified_financial_tool_routing.statement_request_factory
                    if qualified_financial_tool_routing is not None
                    else None
                ),
                qualified_indicator_request_factory=(
                    qualified_financial_tool_routing.indicator_request_factory
                    if qualified_financial_tool_routing is not None
                    else None
                ),
                qualified_provider_subrequest_cache=(
                    effective_financial_tool_routing.provider_subrequest_cache
                    if effective_financial_tool_routing is not None
                    else None
                ),
                restored_shadow_dispatcher=(
                    effective_financial_tool_routing.restored_shadow_dispatcher
                    if effective_financial_tool_routing is not None
                    else None
                ),
                qualified_context_owner=qualified_context_owner,
            ),
        }

    def _validated_cninfo_production_binding(self) -> CninfoProductionBinding | None:
        plan = self.capability_routing_plan
        if plan is None or plan.plan_version != "1.5":
            return None
        composition = self._managed_qualified_routing_composition
        if composition is None or self.asset_configuration is None:
            raise MainlandCapabilityRoutingPreflightError(
                mainland_capability_routing_failure(
                    MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_COMPOSITION_MISSING
                )
            )
        try:
            expected = CninfoProductionBinding.create(
                plan=plan,
                asset_configuration=self.asset_configuration,
                config=self.config,
            )
        except (TypeError, ValueError):
            raise MainlandCapabilityRoutingPreflightError(
                mainland_capability_routing_failure(
                    MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_FACTORY_CONTRACT_INVALID
                )
            ) from None
        if expected != composition.blueprint.factory_contract.cninfo_binding:
            raise MainlandCapabilityRoutingPreflightError(
                mainland_capability_routing_failure(
                    MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_FACTORY_CONTRACT_INVALID
                )
            )
        return expected

    def bind_qualified_routing_runtime(
        self,
        *,
        run_id: str,
        checkpoint_compatibility_known: bool,
        resume_from_checkpoint: bool = False,
        checkpoint_thread_id: str | None = None,
        checkpoint_state: Mapping[str, Any] | None = None,
        analysis_as_of_date: date | str | None = None,
        authoritative_listing_board: CninfoListingBoard | None = None,
    ) -> ProductionQualifiedRoutingRuntime | None:
        """Bind and install the one managed run after checkpoint compatibility."""

        composition = getattr(
            self,
            "_managed_qualified_routing_composition",
            None,
        )
        if composition is None:
            return None
        if checkpoint_compatibility_known is not True:
            raise ValueError("qualified runtime requires known checkpoint compatibility")
        asset_configuration = self.asset_configuration
        routing_plan = self.capability_routing_plan
        if asset_configuration is None or routing_plan is None:
            raise ValueError("qualified runtime requires authoritative run bindings")
        cninfo_binding = (
            self._validated_cninfo_production_binding()
            if routing_plan.plan_version == "1.5"
            else None
        )
        if cninfo_binding is not None:
            if (
                authoritative_listing_board is not None
                and authoritative_listing_board is not cninfo_binding.authoritative_listing_board
            ):
                raise ValueError("runtime listing board contradicts Instrument Identity")
            authoritative_listing_board = cninfo_binding.authoritative_listing_board
        financial_tool_node = getattr(self, "tool_nodes", {}).get("fundamentals")
        restore_financial_dispatcher = (
            financial_tool_node.restore_shadow_dispatcher
            if resume_from_checkpoint
            and isinstance(financial_tool_node, FinancialDispatchToolNode)
            else None
        )
        expected_as_of = (
            date.fromisoformat(analysis_as_of_date)
            if isinstance(analysis_as_of_date, str)
            else analysis_as_of_date
        )
        context_owner = getattr(
            self,
            "_financial_eligibility_context_owner",
            None,
        )
        if context_owner is not None:
            if resume_from_checkpoint:
                raise ProductionQualifiedRoutingLifecycleError(
                    ProductionQualifiedRoutingLifecycleFailureReason.ELIGIBILITY_CONTEXT_BINDING_INVALID
                )
            context_owner.validate_host_binding(
                run_id=run_id,
                asset_configuration=asset_configuration,
                routing_plan=routing_plan,
                expected_as_of_date=expected_as_of,
                availability_scope=FinancialAvailabilityScope.CURRENT_ONLY,
                consolidation_scope=FinancialConsolidationScope.CONSOLIDATED,
            )
        install_runtime_wiring = False
        context_owner_assigned = False

        def install_financial_eligibility_runtime(
            inputs: object,
        ) -> FinancialEligibilityAcquisitionContextOwner:
            nonlocal context_owner, context_owner_assigned, install_runtime_wiring
            if (
                context_owner is not None
                or not isinstance(
                    inputs,
                    ProductionFinancialEligibilityRuntimeInputs,
                )
                or not isinstance(
                    inputs.financial_routing,
                    QualifiedFinancialRoutingComposition,
                )
            ):
                raise ProductionQualifiedRoutingLifecycleError(
                    ProductionQualifiedRoutingLifecycleFailureReason.ELIGIBILITY_CONTEXT_BINDING_INVALID
                )
            context_owner = FinancialEligibilityAcquisitionContextOwner(
                run_id=run_id,
                asset_configuration=asset_configuration,
                routing_plan=routing_plan,
                metadata_acquirer=inputs.metadata_acquirer,
                unbound_financial_routing=inputs.financial_routing,
                expected_as_of_date=expected_as_of,
                availability_scope=FinancialAvailabilityScope.CURRENT_ONLY,
                consolidation_scope=FinancialConsolidationScope.CONSOLIDATED,
                retained_company_type_evidence=(
                    inputs.retained_company_type_evidence
                ),
                retained_listing_metadata=inputs.retained_listing_metadata,
                checkpoint_thread_id=checkpoint_thread_id,
                eligibility_clock=inputs.eligibility_clock,
                calendar_provider=inputs.eligibility_calendar_provider,
                authoritative_listing_board=authoritative_listing_board,
                interrupt_runtime=composition.interrupt,
                close_runtime=composition.close,
            )
            self._financial_eligibility_context_owner = context_owner
            context_owner_assigned = True
            install_runtime_wiring = True
            return context_owner

        def restore_financial_eligibility_context(
            context: object,
        ) -> FinancialEligibilityAcquisitionContextOwner:
            nonlocal context_owner, context_owner_assigned, install_runtime_wiring
            if (
                context_owner is not None
                or checkpoint_thread_id is None
            ):
                raise ProductionQualifiedRoutingLifecycleError(
                    ProductionQualifiedRoutingLifecycleFailureReason.ELIGIBILITY_CONTEXT_BINDING_INVALID
                )
            context_owner = (
                FinancialEligibilityAcquisitionContextOwner.from_restored_context(
                    run_id=run_id,
                    checkpoint_thread_id=checkpoint_thread_id,
                    asset_configuration=asset_configuration,
                    routing_plan=routing_plan,
                    context=context,
                    expected_as_of_date=expected_as_of,
                    availability_scope=FinancialAvailabilityScope.CURRENT_ONLY,
                    consolidation_scope=(
                        FinancialConsolidationScope.CONSOLIDATED
                    ),
                    interrupt_runtime=composition.interrupt,
                    close_runtime=composition.close,
                )
            )
            self._financial_eligibility_context_owner = context_owner
            context_owner_assigned = True
            install_runtime_wiring = True
            return context_owner

        try:
            runtime = composition.bind_run(
                ProductionQualifiedRoutingRunBinding(
                    run_id=run_id,
                    asset_configuration=asset_configuration,
                    routing_plan=routing_plan,
                    checkpoint_compatibility_known=True,
                    resume_from_checkpoint=resume_from_checkpoint,
                    checkpoint_thread_id=checkpoint_thread_id,
                    checkpoint_state=checkpoint_state,
                    restore_financial_dispatcher=restore_financial_dispatcher,
                    restore_financial_eligibility_context=(
                        restore_financial_eligibility_context
                        if resume_from_checkpoint
                        else None
                    ),
                    install_financial_eligibility_runtime=(
                        install_financial_eligibility_runtime
                        if not resume_from_checkpoint and context_owner is None
                        else None
                    ),
                )
            )
            if not isinstance(runtime, ProductionQualifiedRoutingRuntime):
                raise ValueError("qualified runtime binding returned an invalid handle")
            if context_owner is not None and (
                runtime.financial_routing is not None
                or runtime.source_composition is not None
                or runtime.dependencies is not None
            ):
                raise ProductionQualifiedRoutingLifecycleError(
                    ProductionQualifiedRoutingLifecycleFailureReason.ELIGIBILITY_CONTEXT_BINDING_INVALID
                )
            if context_owner is None and runtime.financial_routing is None:
                raise ProductionQualifiedRoutingLifecycleError(
                    ProductionQualifiedRoutingLifecycleFailureReason.ELIGIBILITY_CONTEXT_BINDING_INVALID
                )
            if (
                runtime.financial_routing is not None
                and self.qualified_financial_routing is not runtime.financial_routing
            ):
                self.qualified_financial_routing = runtime.financial_routing
                install_runtime_wiring = True
            if install_runtime_wiring:
                self.tool_nodes = self._create_tool_nodes()
                self.graph_setup.tool_nodes = self.tool_nodes
                self.workflow = self.graph_setup.setup_graph(self.selected_analysts)
                self.graph = self.workflow.compile(
                    checkpointer=getattr(self, "_active_checkpointer", None)
                )
            return runtime
        except BaseException:
            if context_owner is not None:
                context_owner.interrupt()
                context_owner.close()
            else:
                composition.interrupt()
                composition.close()
            if resume_from_checkpoint and context_owner_assigned and getattr(
                self,
                "_financial_eligibility_context_owner",
                None,
            ) is context_owner:
                self._financial_eligibility_context_owner = None
            raise

    def interrupt_qualified_routing_runtime(self) -> None:
        context_owner = getattr(
            self,
            "_financial_eligibility_context_owner",
            None,
        )
        if context_owner is not None:
            context_owner.interrupt()
            return
        composition = getattr(
            self,
            "_managed_qualified_routing_composition",
            None,
        )
        if composition is not None:
            composition.interrupt()

    def close_qualified_routing_runtime(self) -> None:
        context_owner = getattr(
            self,
            "_financial_eligibility_context_owner",
            None,
        )
        if context_owner is not None:
            context_owner.close()
            return
        composition = getattr(
            self,
            "_managed_qualified_routing_composition",
            None,
        )
        if composition is not None:
            composition.close()

    @property
    def financial_eligibility_acquisition_context(self):
        """Return the exact run-owned context after its atomic first-use bind."""

        owner = getattr(
            self,
            "_financial_eligibility_context_owner",
            None,
        )
        return owner.context if owner is not None else None

    @property
    def financial_eligibility_context_owner(
        self,
    ) -> FinancialEligibilityAcquisitionContextOwner | None:
        """Expose the run-host slot without exposing unbound routing callables."""

        return getattr(
            self,
            "_financial_eligibility_context_owner",
            None,
        )

    def route_mainland_financial_capability(
        self,
        request: FinancialCapabilityRoutingRequest,
    ) -> FinancialCapabilityRoutingResult:
        """Execute one qualified factor/status/name/lifecycle route at its owner seam."""

        composition = self.qualified_financial_routing
        if composition is None:
            raise ValueError("qualified mainland financial routing is not configured")
        if isinstance(
            composition,
            RegisteredProductionQualifiedRoutingComposition,
        ):
            raise MainlandCapabilityRoutingPreflightError(
                mainland_capability_routing_failure(
                    MainlandCapabilityRoutingFailureReason.QUALIFIED_ROUTING_COMPOSITION_MISSING
                )
            )
        asset_configuration = self.asset_configuration
        if (
            asset_configuration is None
            or request.instrument_identity
            != asset_configuration.instrument_identity
        ):
            raise ValueError(
                "qualified capability request contradicts the run Instrument Identity"
            )
        return composition.router.route_capability(request)

    def _resolve_benchmark(self, ticker: str) -> str:
        """Pick the benchmark ticker for alpha calculation against ``ticker``.

        ``config["benchmark_ticker"]`` overrides everything when set; otherwise
        the suffix map matches the ticker's exchange suffix (e.g. ``.T`` for
        Tokyo). US-listed tickers without a dotted suffix fall through to the
        empty-suffix entry (SPY by default). Unrecognised suffixes (including
        US tickers with dots like ``BRK.B``) also fall back to the empty-suffix
        entry, which is the right default because the alpha calculation works
        in USD.
        """
        explicit = self.config.get("benchmark_ticker")
        if explicit:
            return explicit
        benchmark_map = self.config.get("benchmark_map", {})
        ticker_upper = ticker.upper()
        for suffix, benchmark in benchmark_map.items():
            if suffix and ticker_upper.endswith(suffix.upper()):
                return benchmark
        return benchmark_map.get("", "SPY")

    def _fetch_returns(
        self, ticker: str, trade_date: str, holding_days: int = 5,
        benchmark: str = "SPY",
    ) -> tuple[float | None, float | None, int | None]:
        """Fetch raw and alpha return for ticker over holding_days from trade_date.

        ``benchmark`` is the index used as the alpha baseline (resolved by the
        caller via ``_resolve_benchmark``). Returns ``(raw_return, alpha_return,
        actual_holding_days)`` or ``(None, None, None)`` if price data is
        unavailable (too recent, delisted, or network error).
        """
        from tradingagents.dataflows.symbol_utils import normalize_symbol

        try:
            start = datetime.strptime(trade_date, "%Y-%m-%d")
            end = start + timedelta(days=holding_days + 7)  # buffer for weekends/holidays
            end_str = end.strftime("%Y-%m-%d")

            # Normalize so the realized-return lookup hits the same instrument
            # the analysis priced (e.g. XAUUSD -> GC=F) (#984). The benchmark is
            # already a canonical Yahoo symbol from ``_resolve_benchmark``.
            canonical = normalize_symbol(ticker)
            stock = yf_retry(
                lambda: yf.Ticker(canonical).history(
                    start=trade_date,
                    end=end_str,
                ),
                request_key=f"realized-return:{canonical}:{trade_date}:{end_str}",
                operation="realized-return",
            )
            bench = yf_retry(
                lambda: yf.Ticker(benchmark).history(
                    start=trade_date,
                    end=end_str,
                ),
                request_key=f"benchmark-return:{benchmark}:{trade_date}:{end_str}",
                operation="realized-return",
            )

            if len(stock) < 2 or len(bench) < 2:
                return None, None, None

            actual_days = min(holding_days, len(stock) - 1, len(bench) - 1)
            raw = float(
                (stock["Close"].iloc[actual_days] - stock["Close"].iloc[0])
                / stock["Close"].iloc[0]
            )
            bench_ret = float(
                (bench["Close"].iloc[actual_days] - bench["Close"].iloc[0])
                / bench["Close"].iloc[0]
            )
            alpha = raw - bench_ret
            return raw, alpha, actual_days
        except Exception as e:
            logger.warning(
                "Could not resolve outcome for %s on %s vs %s (will retry next run): %s",
                ticker, trade_date, benchmark, e,
            )
            return None, None, None

    def _resolve_pending_entries(self, ticker: str) -> None:
        """Resolve pending log entries for ticker at the start of a new run.

        Fetches returns for each same-ticker pending entry, generates reflections,
        then writes all updates in a single atomic batch write to avoid redundant I/O.
        Skips entries whose price data is not yet available (too recent or delisted).

        Trade-off: only same-ticker entries are resolved per run.  Entries for
        other tickers accumulate until that ticker is run again.
        """
        pending = [e for e in self.memory_log.get_pending_entries() if e["ticker"] == ticker]
        if not pending:
            return

        benchmark = self._resolve_benchmark(ticker)
        updates = []
        for entry in pending:
            raw, alpha, days = self._fetch_returns(
                ticker, entry["date"], benchmark=benchmark,
            )
            if raw is None:
                continue  # price not available yet — try again next run
            reflection = self.reflector.reflect_on_final_decision(
                final_decision=entry.get("decision", ""),
                raw_return=raw,
                alpha_return=alpha,
                benchmark_name=benchmark,
            )
            updates.append({
                "ticker": ticker,
                "trade_date": entry["date"],
                "raw_return": raw,
                "alpha_return": alpha,
                "holding_days": days,
                "reflection": reflection,
            })

        if updates:
            self.memory_log.batch_update_with_outcomes(updates)

    def resolve_instrument_context(
        self,
        ticker: str,
        asset_type: str = "stock",
        *,
        evidence_state: EvidenceState | None = None,
    ) -> str:
        """Render instrument context from trusted run evidence when available.

        The production CLI and programmatic paths pass the already-acquired
        ``EvidenceState`` so a deterministic preflight blocker never triggers
        optional Yahoo/AKShare enrichment first.  The legacy lookup remains only
        for direct compatibility callers that do not have run evidence.
        """
        if evidence_state is None:
            identity = resolve_instrument_identity(ticker)
            return build_instrument_context(ticker, asset_type, identity)

        resolved = evidence_state.instrument_identity
        identity = None
        if resolved is not None:
            identity = {
                "canonical_symbol": resolved.symbol,
                "company_name": resolved.display_name,
                "exchange": resolved.venue,
                "instrument_kind": resolved.instrument_kind.value,
                "currency": resolved.currency,
            }
        return build_instrument_context(ticker, asset_type, identity)

    def resolve_evidence_state(self, ticker: str, trade_date: str) -> EvidenceState:
        """Acquire the typed identity and market evidence for one analysis run."""
        if self.config.get("analysis_budget_enabled", False):
            from tradingagents.budget_preflight import validate_budget_preflight
            from tradingagents.dataflows.config import get_config

            # Market/news tools read the active process config; financial tools
            # retain the graph's configuration. Validate what each will execute.
            routes = get_config()
            routes["analysis_budget_enabled"] = True
            self.last_budget_preflight = validate_budget_preflight(
                routes, selected_analysts=self.selected_analysts, ticker=ticker,
                as_of_date=trade_date, financial_config=self.config, budget_config=self.config,
                instrument_identity=getattr(getattr(self, "asset_configuration", None), "instrument_identity", None),
            )
        evidence = acquire_run_evidence(
            ticker,
            trade_date,
            decision_policy=self.decision_policy,
            decision_horizon=getattr(self, "decision_horizon", None),
            asset_configuration=getattr(self, "asset_configuration", None),
        )

        from tradingagents.portfolio_research_run import active_selection
        if active_selection() is not None:
            from tradingagents.portfolio_research_inputs.storage import seal
            seal("market", evidence.model_dump(mode="json"), symbol=ticker, day=trade_date)
        return evidence

    def create_initial_state(
        self,
        company_name: str,
        trade_date: str,
        asset_type: str = "stock",
        *,
        evidence_state: EvidenceState,
        past_context: str = "",
        run_id: str | None = None,
        checkpoint_thread_id: str | None = None,
    ) -> dict[str, Any]:
        """Build the shared CLI/programmatic state for one resumable run."""

        instrument_context = self.resolve_instrument_context(
            company_name,
            asset_type,
            evidence_state=evidence_state,
        )
        if run_id is None:
            if self.config.get("checkpoint_enabled"):
                checkpoint_identity = (
                    checkpoint_thread_id
                    or thread_id(
                        company_name,
                        str(trade_date),
                        self._run_signature(asset_type),
                    )
                )
                run_id = _checkpoint_run_id(checkpoint_identity)
            else:
                run_seed = "|".join(
                    (
                        "execution",
                        company_name.upper(),
                        str(trade_date),
                        self._run_signature(asset_type),
                        stable_evidence_semantic_digest(evidence_state),
                    )
                )
                run_id = f"run:{sha256(run_seed.encode('utf-8')).hexdigest()}"
        if not is_canonical_run_id(run_id):
            raise ValueError("run_id must be a canonical run ID")
        from tradingagents.portfolio_research_run import active_selection
        if active_selection() is not None:
            from tradingagents.portfolio_research_terminal import bind_graph
            bind_graph(run_id,company_name,trade_date)
        checkpoint_graph_identity = self._run_signature(asset_type)
        capability_routing_plan = getattr(self, "capability_routing_plan", None)
        if (
            capability_routing_plan is not None
            and capability_routing_plan.mode.value
            in {"qualified_v1", "qualified_v1_shadow"}
        ):
            checkpoint_graph_identity = self._run_signature(
                asset_type,
                include_capability_routing=False,
            )
        return self.propagator.create_initial_state(
            company_name,
            trade_date,
            asset_type=asset_type,
            past_context=past_context,
            instrument_context=instrument_context,
            evidence_state=evidence_state,
            asset_configuration=getattr(self, "asset_configuration", None),
            capability_routing_plan=capability_routing_plan,
            checkpoint_graph_identity=checkpoint_graph_identity,
            run_id=run_id,
        )

    def _run_signature(
        self,
        asset_type: str,
        *,
        include_capability_routing: bool = True,
    ) -> str:
        """Graph-shape inputs that must invalidate a checkpoint if changed.

        Keyed into the checkpoint thread ID so a resume under a different analyst
        selection, debate/risk depth, or asset mode starts fresh instead of
        silently continuing the previous graph (#1089).
        """
        config = getattr(self, "config", {}) or {}
        policy = getattr(self, "decision_policy", None)
        horizon = getattr(self, "decision_horizon", None)
        registry_digest = getattr(policy, "registry_digest", "none")
        if horizon is None:
            horizon_signature = "none"
        else:
            unit = getattr(horizon.unit, "value", horizon.unit)
            horizon_signature = f"{horizon.count}:{unit}"
        signature_fields = [
            "analysts=" + ",".join(getattr(self, "selected_analysts", ())),
            f"debate={config.get('max_debate_rounds', 0)}",
            f"risk={config.get('max_risk_discuss_rounds', 0)}",
            f"asset={asset_type}",
            f"evidence_gate={config.get('evidence_gate_mode', 'enforce')}",
            "evidence_schema=4",
            "decision_schema=1",
            "admission_binding=1",
            f"registry={registry_digest}",
            f"horizon={horizon_signature}",
        ]
        asset_configuration = getattr(self, "asset_configuration", None)
        if asset_configuration is not None:
            signature_fields.extend(
                (
                    "asset_configuration_version="
                    + asset_configuration.asset_configuration_version,
                    "asset_configuration="
                    + asset_configuration.asset_configuration_signature,
                )
            )
        capability_routing_plan = getattr(self, "capability_routing_plan", None)
        if (
            include_capability_routing
            and
            capability_routing_plan is not None
            and capability_routing_plan.mode.value
            in {"qualified_v1", "qualified_v1_shadow"}
        ):
            signature_fields.extend(
                (
                    "capability_routing_version="
                    + capability_routing_plan.plan_version,
                    "capability_routing="
                    + capability_routing_plan.plan_signature,
                )
            )
        if capability_routing_plan is not None and capability_routing_plan.plan_version == "1.5":
            binding = self._validated_cninfo_production_binding()
            assert binding is not None
            # Keep policy identity in the routing-neutral identity too: a
            # different policy must not match an existing checkpoint/run.
            signature_fields.append("cninfo_profile=" + binding.profile.profile_identity)
        # Storage is bound by checkpoint_budget_binding, not the thread ID:
        # moving a database must expose a policy mismatch, not a fresh budget.
        return "|".join(signature_fields)

    @contextmanager
    def checkpoint_scope(
        self,
        company_name: str,
        trade_date: str,
        asset_type: str = "stock",
    ):
        """Compile this run with its compatible checkpoint and yield graph config."""
        self.ticker = company_name
        from tradingagents.portfolio_research_run import active_selection
        if active_selection() is not None:
            from tradingagents.portfolio_research_checkpoint import research_checkpoint
            with research_checkpoint(self, company_name, trade_date, asset_type) as (config, signature):
                yield CheckpointSession(config, False, run_signature=signature)
            return
        if not self.config.get("checkpoint_enabled"):
            yield CheckpointSession({}, False)
            return

        signature = self._run_signature(asset_type)
        with get_checkpointer(checkpoint_storage_directory(self.config), company_name) as saver:
            self._active_checkpointer = saver
            self.graph = self.workflow.compile(checkpointer=saver)
            try:
                def graph_config_for(run_signature: str) -> dict[str, Any]:
                    return {
                        "configurable": {
                            "thread_id": thread_id(
                                company_name,
                                str(trade_date),
                                run_signature,
                            )
                        }
                    }

                def checkpoint_values(checkpoint) -> dict[str, Any]:
                    channel_values = checkpoint.checkpoint.get("channel_values")
                    if not isinstance(channel_values, dict):
                        raise ValueError("checkpoint channel values must be a mapping")
                    return channel_values

                financial_tool_node = getattr(self, "tool_nodes", {}).get(
                    "fundamentals"
                )
                active_plan = getattr(self, "capability_routing_plan", None)
                selected_signature = signature
                graph_config = graph_config_for(signature)
                checkpoint = saver.get_tuple(graph_config)
                step = (
                    checkpoint.metadata.get("step")
                    if checkpoint is not None
                    else None
                )
                checkpoint_state = None
                routing_compatibility = None
                if step is not None:
                    logger.info(
                        "Resuming from step %d for %s on %s",
                        step,
                        company_name,
                        trade_date,
                    )
                    if checkpoint is None:  # pragma: no cover - saver invariant
                        raise RuntimeError("checkpoint disappeared during validation")
                    channel_values = checkpoint_values(checkpoint)
                    checkpoint_state = channel_values
                    if isinstance(financial_tool_node, FinancialDispatchToolNode):
                        routing_compatibility = (
                            financial_tool_node.validate_checkpoint_state(
                                channel_values,
                                expected_asset_configuration=getattr(
                                    self,
                                    "asset_configuration",
                                    None,
                                ),
                                expected_capability_routing_plan=active_plan,
                            )
                        )
                    if (
                        routing_compatibility is not None
                        and routing_compatibility.action
                        is MainlandCapabilityRoutingCheckpointAction.START_NEW
                        and active_plan is not None
                    ):
                        migration_signature = "|".join(
                            (
                                signature,
                                "routing_checkpoint=" + active_plan.plan_signature,
                            )
                        )
                        selected_signature = migration_signature
                        graph_config = graph_config_for(migration_signature)
                        migrated_checkpoint = saver.get_tuple(graph_config)
                        if migrated_checkpoint is None:
                            step = None
                            checkpoint_state = None
                        else:
                            migrated_values = checkpoint_values(migrated_checkpoint)
                            if isinstance(
                                financial_tool_node,
                                FinancialDispatchToolNode,
                            ):
                                resumed_compatibility = (
                                    financial_tool_node.validate_checkpoint_state(
                                        migrated_values,
                                        expected_asset_configuration=getattr(
                                            self,
                                            "asset_configuration",
                                            None,
                                        ),
                                        expected_capability_routing_plan=active_plan,
                                    )
                                )
                                if (
                                    resumed_compatibility is None
                                    or resumed_compatibility.action
                                    is not MainlandCapabilityRoutingCheckpointAction.RESUME
                                ):
                                    raise ValueError(
                                        "migrated routing checkpoint is incompatible"
                                    )
                            step = migrated_checkpoint.metadata.get("step")
                            checkpoint_state = migrated_values
                else:
                    if (
                        active_plan is not None
                        and active_plan.mode.value != "legacy"
                    ):
                        pending_legacy_compatibility = None
                        pending_policy_compatibility = None
                        active_graph_identity = self._run_signature(
                            asset_type,
                            include_capability_routing=False,
                        )
                        seen_threads: set[str] = set()
                        for candidate in saver.list(None):
                            candidate_thread = str(
                                candidate.config.get("configurable", {}).get(
                                    "thread_id",
                                    "",
                                )
                            )
                            if not candidate_thread or candidate_thread in seen_threads:
                                continue
                            seen_threads.add(candidate_thread)
                            values = checkpoint_values(candidate)
                            if (
                                str(values.get("company_of_interest", "")).upper()
                                != str(company_name).upper()
                                or str(values.get("trade_date", ""))
                                != str(trade_date)
                                or str(values.get("asset_type", "stock"))
                                != str(asset_type)
                            ):
                                continue
                            candidate_graph_identity = values.get(
                                "checkpoint_graph_identity"
                            )
                            if (
                                candidate_graph_identity is not None
                                and str(candidate_graph_identity)
                                != active_graph_identity
                            ):
                                continue
                            raw_candidate_plan = values.get(
                                "capability_routing_plan"
                            )
                            candidate_plan = None
                            if raw_candidate_plan is not None:
                                try:
                                    candidate_plan = (
                                        MainlandCapabilityRoutingPlan.model_validate(
                                            raw_candidate_plan
                                        )
                                    )
                                except (TypeError, ValueError):
                                    candidate_plan = None
                                if candidate_plan == active_plan:
                                    continue
                                if (
                                    candidate_graph_identity is None
                                    and candidate_plan is not None
                                    and candidate_plan.mode.value != "legacy"
                                ):
                                    continue
                            try:
                                routing_compatibility = (
                                    validate_mainland_capability_routing_checkpoint(
                                        active_plan=active_plan,
                                        checkpoint_plan=raw_candidate_plan,
                                    )
                                )
                            except MainlandCapabilityRoutingCheckpointError as exc:
                                if exc.reason not in {
                                    MainlandCapabilityRoutingCheckpointFailureReason.FINANCIAL_ELIGIBILITY_POLICY_MISMATCH,
                                    MainlandCapabilityRoutingCheckpointFailureReason.INDICATOR_METADATA_COMPATIBILITY_MISMATCH,
                                    MainlandCapabilityRoutingCheckpointFailureReason.TEMPORAL_COMPATIBILITY_MISMATCH,
                                }:
                                    raise
                                previous_run_id = values.get("run_id")
                                if not isinstance(
                                    previous_run_id, str
                                ) or not is_canonical_run_id(previous_run_id):
                                    raise MainlandCapabilityRoutingCheckpointError(
                                        MainlandCapabilityRoutingCheckpointFailureReason.TAMPERED_PROJECTION
                                    ) from exc
                                new_thread_id = str(
                                    graph_config["configurable"]["thread_id"]
                                )
                                pending_policy_compatibility = (
                                    start_new_mainland_capability_routing_run(
                                        active_plan=active_plan,
                                        checkpoint_plan=raw_candidate_plan,
                                        previous_run_id=previous_run_id,
                                        new_run_id=_checkpoint_run_id(new_thread_id),
                                    )
                                )
                                routing_compatibility = None
                                continue
                            if (
                                routing_compatibility.action
                                is MainlandCapabilityRoutingCheckpointAction.START_NEW
                            ):
                                pending_legacy_compatibility = routing_compatibility
                                routing_compatibility = None
                        if pending_policy_compatibility is not None:
                            routing_compatibility = pending_policy_compatibility
                        elif routing_compatibility is None:
                            routing_compatibility = pending_legacy_compatibility
                    logger.info(
                        "Starting fresh for %s on %s",
                        company_name,
                        trade_date,
                    )
                from tradingagents.analysis_budget import AnalysisBudgetStopped, active_budget, checkpoint_budget_binding

                budget = active_budget()
                if self.config.get("analysis_budget_enabled") and budget is None:
                    raise RuntimeError("checkpoint requires its active analysis budget")
                selected_checkpoint = saver.get_tuple(graph_config) if budget is not None else None
                if selected_checkpoint is not None and type(selected_checkpoint.metadata.get("step")) is not int:
                    raise AnalysisBudgetStopped("checkpoint_state_invalid")
                budget_session = (
                    budget.checkpoint_session(
                        saver.conn, saver.lock, graph_config["configurable"]["thread_id"],
                        checkpoint_budget_binding(self.config, selected_signature),
                        has_checkpoint=selected_checkpoint is not None,
                    ) if budget is not None else nullcontext()
                )
                with budget_session:
                    yield CheckpointSession(
                        graph_config=graph_config,
                        resume_from_checkpoint=step is not None,
                        routing_compatibility=routing_compatibility,
                        run_signature=selected_signature,
                        checkpoint_state=checkpoint_state,
                    )
            finally:
                self._active_checkpointer = None
                self.graph = self.workflow.compile()

    def clear_run_checkpoint(
        self,
        company_name: str,
        trade_date: str,
        asset_type: str = "stock",
        *,
        run_signature: str | None = None,
    ) -> None:
        """Clear the compatible checkpoint after a completed terminal run."""
        from tradingagents.portfolio_research_run import active_selection
        if active_selection() is not None:
            from tradingagents.portfolio_research_checkpoint import validate_cleanup
            run_signature = validate_cleanup(self, company_name, trade_date, asset_type, run_signature)
        if not self.config.get("checkpoint_enabled"):
            return
        def cleanup():
            clear_checkpoint(
                checkpoint_storage_directory(self.config),
                company_name,
                str(trade_date),
                run_signature or self._run_signature(asset_type),
            )

        from tradingagents.analysis_budget import active_budget

        budget = active_budget()
        if budget is not None:
            budget.complete_before_cleanup(cleanup)
        else:
            cleanup()

    def propagate(
        self,
        company_name,
        trade_date,
        asset_type: str | None = None,
    ):
        """Run the trading agents graph for a company on a specific date.

        ``asset_type`` selects between the stock pipeline (default) and the
        crypto pipeline (``"crypto"``) shipped in #567. The CLI resolves crypto
        from the ticker; programmatic callers provide ``instrument_symbol`` to
        the constructor or pass a pre-resolved run asset configuration. When
        ``checkpoint_enabled`` is set in config, the graph is recompiled with
        a per-ticker SqliteSaver so a crashed run can resume from the last
        successful node on a subsequent invocation with the same ticker+date.
        """
        effective_asset_type = self._normalize_asset_type(
            getattr(self, "asset_type", "stock") if asset_type is None else asset_type
        )
        self._configure_asset_type(effective_asset_type)
        asset_configuration = getattr(self, "asset_configuration", None)
        if (
            asset_configuration is not None
            and not asset_configuration.matches_symbol(company_name)
        ):
            raise RunAssetConfigurationError(
                reason=RegistryFailureReason.MALFORMED,
                diagnostic_code="asset_identity_configuration_mismatch",
                source_ref=asset_configuration.registry_source_ref,
            )
        self.ticker = company_name
        from tradingagents.analysis_budget import analysis_budget_scope

        budget = None
        try:
            with (
                analysis_budget_scope(self.config) as budget,
                TradingAgentsGraph.checkpoint_scope(
                    self,
                    company_name,
                    str(trade_date),
                    effective_asset_type,
                ) as checkpoint_session,
                authoritative_snapshot_run(asset_configuration=asset_configuration),
            ):
                return self._run_graph(
                    company_name,
                    trade_date,
                    asset_type=effective_asset_type,
                    resume_from_checkpoint=checkpoint_session.resume_from_checkpoint,
                    checkpoint_graph_config=checkpoint_session.graph_config,
                    routing_checkpoint_compatibility=(
                        checkpoint_session.routing_compatibility
                    ),
                    checkpoint_run_signature=checkpoint_session.run_signature,
                )
        except BaseException:
            self.interrupt_qualified_routing_runtime()
            raise
        finally:
            self.last_analysis_budget = budget.receipt() if budget is not None else None
            self.close_qualified_routing_runtime()

    def save_reports(self, final_state, ticker, save_path=None, *, supplemental_statement=None) -> Path:
        """Write the markdown report tree for a completed run, like the CLI does.

        Programmatic callers get the same on-disk reports the CLI produces. Pass
        an explicit ``save_path`` or let it default under ``results_dir``.
        """
        if save_path is None:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            save_path = (
                Path(self.config["results_dir"])
                / "reports"
                / f"{safe_ticker_component(ticker)}_{stamp}"
            )
        return write_report_tree(
            final_state, ticker, save_path,
            output_language=getattr(self, "config", {}).get("output_language", "English"),
            supplemental_statement=supplemental_statement,
        )

    def _run_graph(
        self,
        company_name,
        trade_date,
        asset_type: str = "stock",
        *,
        resume_from_checkpoint: bool = False,
        checkpoint_graph_config: Mapping[str, Any] | None = None,
        routing_checkpoint_compatibility: (
            MainlandCapabilityRoutingCheckpointCompatibility | None
        ) = None,
        checkpoint_run_signature: str | None = None,
    ):
        """Execute the graph and write the resulting state to disk and memory log."""
        from tradingagents.portfolio_research_run import active_selection
        if active_selection() is not None:
            from tradingagents.portfolio_research_checkpoint import validate_cleanup
            signature = validate_cleanup(self, company_name, trade_date, asset_type, checkpoint_run_signature)
            from .checkpointer import thread_id as checkpoint_thread
            if (resume_from_checkpoint or routing_checkpoint_compatibility is not None or
                    checkpoint_graph_config != {"configurable":{"thread_id":checkpoint_thread(company_name, str(trade_date), signature)}}):
                raise ValueError("research_checkpoint_replay_forbidden")
        # Acquire trusted baseline evidence before any optional provider enrichment
        # or model-mediated work.  A missing registry identity must reach Evidence
        # Preflight without first spending Yahoo/AKShare or reflection calls.
        checkpoint_thread_id = None
        if checkpoint_graph_config is not None:
            checkpoint_thread_id = checkpoint_graph_config.get(
                "configurable",
                {},
            ).get("thread_id")
            if checkpoint_thread_id is not None:
                checkpoint_thread_id = str(checkpoint_thread_id)
        if resume_from_checkpoint:
            if checkpoint_graph_config is None:
                raise ValueError("checkpoint graph config is required to resume")
            initial_merge_state = dict(
                self.graph.get_state(checkpoint_graph_config).values
            )
            run_id = initial_merge_state.get("run_id")
            if not isinstance(run_id, str):
                raise ValueError("checkpoint state is missing its run identity")
            init_agent_state = None
        else:
            past_context = self.memory_log.get_past_context(company_name)
            evidence_state = self.resolve_evidence_state(company_name, str(trade_date))
            init_agent_state = self.create_initial_state(
                company_name,
                trade_date,
                asset_type=asset_type,
                evidence_state=evidence_state,
                past_context=past_context,
                checkpoint_thread_id=checkpoint_thread_id,
            )
            if routing_checkpoint_compatibility is not None:
                init_agent_state["capability_routing_checkpoint_compatibility"] = (
                    routing_checkpoint_compatibility.model_dump(mode="json")
                )
            initial_merge_state = init_agent_state
            run_id = init_agent_state["run_id"]
        self.bind_qualified_routing_runtime(
            run_id=run_id,
            checkpoint_compatibility_known=True,
            resume_from_checkpoint=resume_from_checkpoint,
            checkpoint_thread_id=checkpoint_thread_id,
            checkpoint_state=(
                initial_merge_state if resume_from_checkpoint else None
            ),
            analysis_as_of_date=str(
                initial_merge_state.get("trade_date") or trade_date
            ),
        )
        telemetry_ledger = get_active_run_telemetry()
        telemetry_callbacks = (
            [RunTelemetryCallbackHandler(telemetry_ledger)]
            if telemetry_ledger is not None
            else None
        )
        args = self.propagator.get_graph_args(
            callbacks=telemetry_callbacks,
            run_id=run_id,
        )

        # Inject thread_id so same ticker+date+graph-shape resumes; a different
        # date or graph shape starts fresh (#1089).
        if self.config.get("checkpoint_enabled"):
            tid = checkpoint_thread_id or thread_id(
                company_name,
                str(trade_date),
                self._run_signature(asset_type),
            )
            args.setdefault("config", {}).setdefault("configurable", {})["thread_id"] = tid

        graph_input = None if resume_from_checkpoint else init_agent_state
        if self.debug:
            trace = []
            last_printed = None
            for chunk in self.graph.stream(graph_input, **args):
                if chunk["messages"]:
                    msg = chunk["messages"][-1]
                    # Nodes after the trader don't append to messages, so the
                    # same trailing message repeats across chunks. Print it only
                    # when it changes (#1027); the trace/state merge is unchanged.
                    signature = (type(msg).__name__, getattr(msg, "content", None))
                    if signature != last_printed:
                        msg.pretty_print()
                        last_printed = signature
                    trace.append(chunk)
            # Streamed chunks are per-node deltas. Merge them so the returned
            # state matches what graph.invoke() yields in the non-debug path.
            final_state = dict(initial_merge_state)
            for chunk in trace:
                final_state.update(chunk)
        else:
            final_state = self.graph.invoke(graph_input, **args)
        from tradingagents.analysis_budget import active_budget

        budget = active_budget()
        if budget is not None:
            budget.check()
            final_state["analysis_budget"] = budget.receipt()
        if routing_checkpoint_compatibility is not None:
            final_state["capability_routing_checkpoint_compatibility"] = (
                routing_checkpoint_compatibility.model_dump(mode="json")
            )

        # The audit is a critical terminal artifact: publish it before exposing
        # a directional decision to memory, signal processing, or the caller.
        final_state["graph_signature"] = self._run_signature(asset_type)
        final_state["evidence_gate_mode"] = self.config.get(
            "evidence_gate_mode",
            "enforce",
        )
        from tradingagents.portfolio_research_run import active_selection
        if active_selection() is not None:
            from tradingagents.portfolio_research_terminal import finish
            finish(final_state)
            if telemetry_ledger is not None:
                final_state["run_telemetry"]=telemetry_ledger.finalize(terminal_route=None).model_dump(mode="json")
            self.curr_state=final_state
            return final_state,None
        if telemetry_ledger is not None:
            terminal_route = (
                "trading_decision"
                if final_state.get("trading_decision") is not None
                else "analysis_outcome"
            )
            final_state["run_telemetry"] = telemetry_ledger.finalize(
                terminal_route=terminal_route,
            ).model_dump(mode="json")
        audit_directory = (
            Path(self.config["results_dir"])
            / safe_ticker_component(company_name)
            / "TradingAgentsStrategy_logs"
            / "decision_audits"
        )
        audit_path = write_immutable_decision_audit(
            final_state,
            audit_directory,
            filename=None,
            config=self.config,
        )
        final_state["decision_audit_path"] = str(audit_path)
        terminal = TerminalContract.model_validate(final_state["terminal_contract"])
        decision = (
            authorized_trading_decision_from_state(final_state)
            if terminal.terminal_outcome_kind is TerminalOutcomeKind.TRADING_DECISION
            else None
        )

        # Store current state for reflection.
        self.curr_state = final_state

        # Log state to disk.
        self._log_state(trade_date, final_state)

        processed_signal = None
        if terminal.terminal_outcome_kind is TerminalOutcomeKind.TRADING_DECISION:
            if decision is None:  # Defensive: terminal validation requires one.
                raise ValueError("Trading Decision terminal is missing its contract")
            processed_signal = self.process_signal(final_state)
            # Reflection is model-mediated and must not run ahead of deterministic
            # graph gates. Resolve older pending outcomes only after this run has
            # produced a permitted Trading Decision, and before storing this run so
            # the new entry cannot be selected for immediate reflection.
            try:
                self._resolve_pending_entries(company_name)
            except Exception as exc:  # noqa: BLE001 - reflection is non-critical
                logger.warning(
                    "Could not resolve older pending reflections for %s: %s",
                    company_name,
                    exc,
                )
            # Store decision for deferred reflection on the next same-ticker run.
            self.memory_log.store_trading_decision(
                ticker=company_name,
                trade_date=trade_date,
                final_state=final_state,
            )

        # Clear checkpoint on successful completion to avoid stale state.
        if (
            self.config.get("checkpoint_enabled")
            and terminal.lifecycle_status is RunLifecycleStatus.COMPLETED
        ):
            self.clear_run_checkpoint(
                company_name,
                str(trade_date),
                asset_type,
                run_signature=checkpoint_run_signature,
            )

        if budget is not None:
            # Include deferred reflections in the returned whole-run receipt.
            if not budget.completion_committed:
                budget.check()
            final_state["analysis_budget"] = budget.receipt()
        return final_state, processed_signal

    def _log_state(self, trade_date, final_state):
        """Log terminal identity and the prose-free audit evidence projection."""
        TerminalContract.model_validate(final_state["terminal_contract"])
        evidence_projection = AuditEvidenceProjection.model_validate_json(
            json.dumps(final_state.get("evidence_audit_projection"))
        )
        logged_state = {
            "company_of_interest": final_state["company_of_interest"],
            "trade_date": final_state["trade_date"],
            "asset_type": final_state.get("asset_type"),
            "graph_signature": final_state.get("graph_signature"),
            "evidence_audit_projection": evidence_projection.model_dump(mode="json"),
            "evidence_gate_mode": final_state.get("evidence_gate_mode", "enforce"),
            "terminal_contract": final_state["terminal_contract"],
            "lifecycle_status": final_state["lifecycle_status"],
            "terminal_outcome_kind": final_state["terminal_outcome_kind"],
            "evidence_integrity_status": final_state[
                "evidence_integrity_status"
            ],
            "active_phase": final_state.get("active_phase"),
            "run_identity": final_state["run_identity"],
            "run_id": final_state["run_id"],
            "configuration_digest": final_state["configuration_digest"],
            "decision_audit_created_at": final_state.get(
                "decision_audit_created_at"
            ),
            "decision_audit_sha256": final_state.get("decision_audit_sha256"),
            "decision_audit_path": final_state.get("decision_audit_path"),
        }
        self.log_states_dict[str(trade_date)] = logged_state

        # Save to file. Reject ticker values that would escape the
        # results directory when joined as a path component.
        safe_ticker = safe_ticker_component(self.ticker)
        directory = Path(self.config["results_dir"]) / safe_ticker / "TradingAgentsStrategy_logs"
        directory.mkdir(parents=True, exist_ok=True)

        log_path = directory / f"full_states_log_{trade_date}.json"
        with open(log_path, "w", encoding="utf-8") as f:
            json.dump(self.log_states_dict[str(trade_date)], f, indent=4)

    def process_signal(
        self,
        final_state: dict[str, Any],
    ) -> str:
        """Extract a signal only from an audited terminal publication."""
        return self.signal_processor.process_signal(final_state)
