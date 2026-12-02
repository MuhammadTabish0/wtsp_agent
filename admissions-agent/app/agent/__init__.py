"""Agent core package: LLM client, prompts, guards, routing, and orchestrator."""

from app.agent.guards import (
    DistressCheckResult,
    GuardIssue,
    GuardResult,
    InjectionCheckResult,
    check_distress_or_safety,
    check_false_booking,
    check_fee_grounding,
    check_prompt_injection,
    detect_pii,
    mask_pii,
    run_output_guards,
    sanitize_for_log,
)
from app.agent.llm import (
    LLMAllProvidersFailedError,
    LLMClient,
    LLMProviderError,
    LLMResponse,
    ToolCall,
)
from app.agent.orchestrator import AgentOrchestrator, AgentReply, handle_student_message
from app.agent.prompts import (
    build_dynamic_context,
    build_static_system_prompt,
    build_system_prompt,
    get_pkt_now,
)
from app.agent.router import EscalationDecision, ModelRouter, ModelTier

__all__ = [
    "AgentOrchestrator",
    "AgentReply",
    "DistressCheckResult",
    "EscalationDecision",
    "GuardIssue",
    "GuardResult",
    "InjectionCheckResult",
    "LLMAllProvidersFailedError",
    "LLMClient",
    "LLMProviderError",
    "LLMResponse",
    "ModelRouter",
    "ModelTier",
    "ToolCall",
    "build_dynamic_context",
    "build_static_system_prompt",
    "build_system_prompt",
    "check_distress_or_safety",
    "check_false_booking",
    "check_fee_grounding",
    "check_prompt_injection",
    "detect_pii",
    "get_pkt_now",
    "handle_student_message",
    "mask_pii",
    "run_output_guards",
    "sanitize_for_log",
]
