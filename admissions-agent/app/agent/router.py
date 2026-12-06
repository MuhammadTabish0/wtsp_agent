"""Model tier selection and escalation router (Section 6)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

ModelTier = Literal["fast", "strong"]

_COMPLEX_KEYWORDS_RE = re.compile(
    r"(?i)\b("
    r"compare|comparison|versus|vs\.?|difference\s+between|better\s+between|"
    r"which\s+(?:one|course)\s+should\s+i\s+(?:choose|take|pick)|"
    r"eligib(?:le|ility)|prerequisite|prerequisites|roadmap|career\s+path|"
    r"farq|fark|behtar\s+konsa|konsa\s+behtar|muqabla"
    r")\b|موازنہ|فرق|اہلیت"
)


@dataclass
class EscalationDecision:
    """Decision returned by ModelRouter after a guard failure or tool error."""

    action: Literal["continue", "escalate", "handoff"]
    target_tier: ModelTier = "fast"
    reason: str = ""


class ModelRouter:
    """Selects fast vs strong free-tier model and decides when to escalate or hand off."""

    def __init__(
        self,
        fast_models: dict[str, str] | None = None,
        strong_models: dict[str, str] | None = None,
        complex_char_threshold: int = 260,
    ) -> None:
        cfg = None
        try:
            from app.config import get_settings

            cfg = get_settings()
        except Exception:
            cfg = None

        self.fast_models: dict[str, str] = fast_models or {
            "gemini": getattr(cfg, "GEMINI_MODEL", "gemini-3.5-flash-lite"),
            "groq": getattr(cfg, "GROQ_MODEL", "openai/gpt-oss-120b"),
            "ollama": getattr(cfg, "OLLAMA_MODEL", "qwen2.5:7b"),
            "mock": "mock-fast",
        }
        self.strong_models: dict[str, str] = strong_models or {
            "gemini": getattr(cfg, "GEMINI_STRONG_MODEL", "gemini-3.5-flash-lite"),
            "groq": getattr(cfg, "GROQ_STRONG_MODEL", "openai/gpt-oss-120b"),
            "ollama": getattr(cfg, "OLLAMA_STRONG_MODEL", "qwen2.5:14b"),
            "mock": "mock-strong",
        }
        self.complex_char_threshold = complex_char_threshold

    def select_initial_tier(
        self,
        message_text: str,
        history: list[dict[str, str]] | None = None,
    ) -> ModelTier:
        """Choose 'fast' by default, or 'strong' for multi-part comparisons/eligibility queries."""
        text = (message_text or "").strip()
        if not text:
            return "fast"

        question_marks = text.count("?")
        has_complex_kw = bool(_COMPLEX_KEYWORDS_RE.search(text))

        if has_complex_kw and (len(text) >= 80 or question_marks >= 2):
            return "strong"
        if len(text) >= self.complex_char_threshold and question_marks >= 2:
            return "strong"
        return "fast"

    def model_for_provider(self, provider: str, tier: ModelTier) -> str | None:
        """Return configured model name for a provider and tier."""
        mapping = self.strong_models if tier == "strong" else self.fast_models
        return mapping.get(provider.lower())

    def decide_after_guard_failure(
        self,
        current_tier: ModelTier,
        guard_failures: int,
    ) -> EscalationDecision:
        """Escalate to strong model on first guard failure; hand off on second."""
        if guard_failures >= 2:
            return EscalationDecision(
                action="handoff",
                target_tier=current_tier,
                reason="repeated_guard_failure",
            )
        if guard_failures == 1:
            if current_tier == "fast":
                return EscalationDecision(
                    action="escalate",
                    target_tier="strong",
                    reason="guard_failure_escalate",
                )
            return EscalationDecision(
                action="handoff",
                target_tier="strong",
                reason="guard_failure_on_strong_tier",
            )
        return EscalationDecision(action="continue", target_tier=current_tier)

    def decide_after_tool_errors(
        self,
        current_tier: ModelTier,
        tool_errors: int,
    ) -> EscalationDecision:
        """Escalate after 2 tool errors on fast tier; hand off if already on strong tier."""
        if tool_errors >= 2:
            if current_tier == "fast":
                return EscalationDecision(
                    action="escalate",
                    target_tier="strong",
                    reason="two_tool_errors_escalate",
                )
            return EscalationDecision(
                action="handoff",
                target_tier="strong",
                reason="repeated_tool_errors_on_strong_tier",
            )
        return EscalationDecision(action="continue", target_tier=current_tier)
