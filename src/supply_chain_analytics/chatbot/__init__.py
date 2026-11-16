"""Read-only analytics engine and contracts for supply chain conversational analytics.

CHATBOT-M1: Lightweight, deterministic, read-only analytics foundation.
"""
from __future__ import annotations

from supply_chain_analytics.chatbot.contracts import (
    AnalyticsContractError,
    AnalyticsEvidenceItem,
    AnalyticsOperationType,
    AnalyticsQueryRequest,
    AnalyticsQueryResult,
    CarrierRankItem,
    CorrectiveActionItem,
    CustomerDelayItem,
    CustomerFreightItem,
    DataLimitation,
    DecompositionResult,
    DiagnosticFinding,
    EvidenceConfidence,
    EvidenceKind,
    FindingLabel,
    RouteAnalysisItem,
    SegmentDecomposition,
    SupplyChainSummary,
    SupportingEvidence,
)
from supply_chain_analytics.chatbot.periods import (
    PeriodKind,
    PeriodMode,
    PeriodSpecification,
    get_business_today,
    resolve_period_specification,
    shift_months,
)
from supply_chain_analytics.chatbot.registry import AnalyticsOperationRegistry
from supply_chain_analytics.chatbot.conversation import ConversationService
from supply_chain_analytics.chatbot.intent import ConversationResponse, InterpretedIntent, IntentKind, SessionContext
from supply_chain_analytics.chatbot.interpreter import (
    FlexibleLocalInterpreter,
    InterpretationError,
    LocalIntentInterpreter,
    interpret_natural_language,
)
from supply_chain_analytics.chatbot.gateway import (
    FakeLLMGateway,
    GatewayError,
    GatewaySchemaError,
    GatewayTransportError,
    GroqLLMGateway,
    LiveGroqDisabledError,
    LLMGateway,
    LLMRequest,
    LLMResponse,
    ToolBudgetExceededError,
    TurnBudgetExceededError,
    TurnContext,
)
from supply_chain_analytics.chatbot.executor import (
    PlanExecutionInput,
    PlanExecutionResult,
    PlanExecutor,
    TOOL_ALLOWLIST,
    TOOL_REGISTRY,
    ToolDefinition,
    ToolExecutionFault,
    ToolExecutionResult,
)
from supply_chain_analytics.chatbot.audit import (
    AUDIT_STATUSES,
    AuditPrivacyViolationError,
    AuditRecorder,
    AuditSinkError,
    AuditWriteError,
    InMemoryAuditSink,
    JsonlAuditSink,
    TurnAuditRecord,
    assert_privacy_safe,
    validate_audit_record,
)
from supply_chain_analytics.chatbot.tokenization import (
    EntityLeakError,
    TokenCatalog,
    assert_no_entity_leak,
    detokenize_text,
    find_unknown_tokens,
    sanitize_model_feedback,
    scan_forbidden_content,
    tokenize_entities,
)
from supply_chain_analytics.chatbot.planner import (
    PLAN_JSON_SCHEMA,
    PlanStep,
    PlanValidationError,
    PlanValidationResult,
    PlanValidator,
    Planner,
    PlannerInterpretation,
    PlannerIntentInterpreter,
    PlannerPlan,
)
from supply_chain_analytics.chatbot.evidence import (
    CandidateClaim,
    EvidenceBuilder,
    EvidenceStore,
    EvidenceValidationInput,
    EvidenceValidationResult,
    EvidenceValidator,
    TurnEvidenceRecord,
)
from supply_chain_analytics.chatbot.carrier_comparison import CarrierMeasure
from supply_chain_analytics.chatbot.carrier_recommendation import CarrierRankEntry, Recommendation
from supply_chain_analytics.chatbot.diagnostic_recipes import (
    DIAGNOSTIC_RECIPES,
    DiagnosticMetricType,
    DiagnosticRecipe,
    MeasurementGrain,
    get_recipe,
)
from supply_chain_analytics.chatbot.diagnostic_engine import (
    decompose_rate_change,
    inspect_otif_components,
    inspect_order_line_cross_domain_overlap,
    inspect_shipment_delay_reasons,
)

from supply_chain_analytics.chatbot.answer import (
    ANSWER_JSON_SCHEMA,
    AnswerGenerationRequest,
    AnswerGenerationResult,
    AnswerGenerator,
    AnswerStatement,
)
from supply_chain_analytics.chatbot.answer_templates import (
    STATEMENT_CATALOG,
    StatementCode,
    StatementDefinition,
    detokenize_rendered_text,
    render_answer,
    render_statement,
)
from supply_chain_analytics.chatbot.verifier import (
    CANNOT_CONFIRM_FALLBACK,
    FinalVerificationRequest,
    FinalVerificationResult,
    FinalVerifier,
)
from supply_chain_analytics.chatbot.harness import (
    ChatbotHarness,
    HarnessRequest,
    HarnessResponse,
)
from supply_chain_analytics.chatbot.harness_conversation import HarnessConversationService

__all__ = [
    "ConversationService", "ConversationResponse", "InterpretedIntent", "IntentKind", "SessionContext",
    "InterpretationError", "LocalIntentInterpreter", "FlexibleLocalInterpreter",
    "interpret_natural_language",
    "AnalyticsContractError",
    "AnalyticsEvidenceItem",
    "AnalyticsOperationRegistry",
    "AnalyticsOperationType",
    "AnalyticsQueryRequest",
    "AnalyticsQueryResult",
    "CarrierRankItem",
    "RouteAnalysisItem",
    "CustomerDelayItem",
    "CustomerFreightItem",
    "SupplyChainSummary",
    "CorrectiveActionItem",
    "DataLimitation",
    "DecompositionResult",
    "DiagnosticFinding",
    "DiagnosticMetricType",
    "DiagnosticRecipe",
    "EvidenceConfidence",
    "EvidenceKind",
    "FindingLabel",
    "MeasurementGrain",
    "SegmentDecomposition",
    "SupportingEvidence",
    "PeriodKind",
    "PeriodMode",
    "PeriodSpecification",
    "get_business_today",
    "resolve_period_specification",
    "shift_months",
    "ReadOnlyAnalyticsEngine",
    "CarrierMeasure",
    "CarrierRankEntry",
    "Recommendation",
    "DIAGNOSTIC_RECIPES", "get_recipe",
    "decompose_rate_change", "inspect_otif_components",
    "inspect_order_line_cross_domain_overlap", "inspect_shipment_delay_reasons",
    "LLMGateway", "FakeLLMGateway", "GroqLLMGateway", "LLMRequest", "LLMResponse",
    "TurnContext", "GatewayError", "TurnBudgetExceededError", "LiveGroqDisabledError",
    "GatewayTransportError", "GatewaySchemaError",
    "TurnAuditRecord", "AuditRecorder", "InMemoryAuditSink", "JsonlAuditSink",
    "AuditPrivacyViolationError", "assert_privacy_safe", "AuditSinkError", "AuditWriteError", "AUDIT_STATUSES", "validate_audit_record",
    "TokenCatalog", "tokenize_entities", "assert_no_entity_leak", "detokenize_text", "EntityLeakError",
    "find_unknown_tokens", "sanitize_model_feedback", "scan_forbidden_content",
    "Planner", "PlanValidator", "PlanValidationResult", "PlanValidationError", "PlanStep",
    "PlannerPlan", "PlannerInterpretation", "PlannerIntentInterpreter", "PLAN_JSON_SCHEMA",
    "PlanExecutor", "PlanExecutionInput", "PlanExecutionResult", "ToolExecutionResult",
    "ToolDefinition", "TOOL_ALLOWLIST", "TOOL_REGISTRY", "ToolBudgetExceededError", "ToolExecutionFault",
    "TurnEvidenceRecord", "EvidenceStore", "EvidenceBuilder", "CandidateClaim",
    "EvidenceValidationInput", "EvidenceValidationResult", "EvidenceValidator",
    "ANSWER_JSON_SCHEMA", "AnswerGenerator", "AnswerGenerationRequest", "AnswerGenerationResult", "AnswerStatement",
    "STATEMENT_CATALOG", "StatementCode", "StatementDefinition", "detokenize_rendered_text", "render_answer", "render_statement",
    "FinalVerifier", "FinalVerificationRequest", "FinalVerificationResult", "CANNOT_CONFIRM_FALLBACK",
    "ChatbotHarness", "HarnessRequest", "HarnessResponse", "HarnessConversationService",
]
