"""Provider-agnostic zero-cost async LLM client with automatic fallback chain.

Supports:
- Google Gemini API Free Tier (OpenAI-compatible endpoint)
- Groq Free Tier (OpenAI-compatible endpoint)
- Ollama Local (OpenAI-compatible endpoint)
- Offline deterministic Mock / rule-based provider (`provider="mock"`) for tests
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

import httpx

from app.agent.guards import check_prompt_injection

logger = logging.getLogger(__name__)

DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
DEFAULT_GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"


class LLMProviderError(Exception):
    """Raised when a single LLM provider call fails."""

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(f"[{provider}] {message}")
        self.provider = provider
        self.status_code = status_code
        self.retryable = retryable


class LLMAllProvidersFailedError(Exception):
    """Raised when every provider in the fallback chain failed."""

    def __init__(self, errors: list[tuple[str, str]]) -> None:
        summary = "; ".join(f"{p}: {err}" for p, err in errors)
        super().__init__(f"All LLM providers failed: {summary}")
        self.errors = errors


@dataclass
class ToolCall:
    """Normalized function/tool call requested by the LLM."""

    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""
    # Provider-specific metadata that must be echoed back verbatim (e.g. Gemini's
    # ``extra_content.google.thought_signature``, required for multi-turn tool use).
    extra_content: dict[str, Any] | None = None


@dataclass
class LLMResponse:
    """Normalized LLM completion response across all zero-cost providers."""

    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str = ""
    provider: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    refused: bool = False
    raw: dict[str, Any] | None = None


def format_assistant_tool_call_message(response: LLMResponse) -> dict[str, Any]:
    """Convert an `LLMResponse` with tool calls into an OpenAI-format assistant message."""
    msg: dict[str, Any] = {
        "role": "assistant",
        "content": response.text or None,
        "tool_calls": [],
    }
    for tc in response.tool_calls:
        call: dict[str, Any] = {
            "id": tc.id,
            "type": "function",
            "function": {
                "name": tc.name,
                "arguments": tc.raw_arguments or json.dumps(tc.arguments),
            },
        }
        if tc.extra_content:
            call["extra_content"] = tc.extra_content
        msg["tool_calls"].append(call)
    return msg


def _parse_json_arguments(raw: Any) -> tuple[dict[str, Any], str]:
    """Parse tool call arguments safely from JSON string or dict."""
    if isinstance(raw, dict):
        return raw, json.dumps(raw)
    if not raw or not isinstance(raw, str):
        return {}, "{}"
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed, raw
        return {"value": parsed}, raw
    except json.JSONDecodeError:
        return {}, raw


def _load_settings_safely() -> Any | None:
    try:
        from app.config import get_settings

        return get_settings()
    except Exception:
        return None


class LLMClient:
    """Async provider-agnostic LLM client with zero-cost fallback chain."""

    def __init__(
        self,
        *,
        provider: str | None = None,
        fallback_chain: Sequence[str] | None = None,
        gemini_api_key: str | None = None,
        gemini_model: str | None = None,
        gemini_strong_model: str | None = None,
        gemini_base_url: str | None = None,
        groq_api_key: str | None = None,
        groq_model: str | None = None,
        groq_strong_model: str | None = None,
        groq_base_url: str | None = None,
        ollama_base_url: str | None = None,
        ollama_model: str | None = None,
        ollama_strong_model: str | None = None,
        timeout: float = 30.0,
        http_client: httpx.AsyncClient | None = None,
        mock_responses: Sequence[LLMResponse | Callable[..., LLMResponse]] | None = None,
    ) -> None:
        cfg = _load_settings_safely()

        self.primary_provider = (
            provider or (getattr(cfg, "LLM_PROVIDER", None) if cfg else None) or "gemini"
        ).lower()

        if fallback_chain is not None:
            chain = [p.strip().lower() for p in fallback_chain if p.strip()]
        elif self.primary_provider == "mock":
            chain = ["mock"]
        else:
            raw_chain = getattr(cfg, "llm_fallback_list", None) if cfg else None
            if raw_chain:
                chain = [p.lower() for p in raw_chain]
            else:
                chain = ["gemini", "groq", "ollama"]
            if self.primary_provider not in chain:
                chain.insert(0, self.primary_provider)
            elif chain[0] != self.primary_provider:
                chain.remove(self.primary_provider)
                chain.insert(0, self.primary_provider)

        self.fallback_chain: list[str] = chain
        self.gemini_api_key = (
            gemini_api_key
            if gemini_api_key is not None
            else (getattr(cfg, "GEMINI_API_KEY", "") if cfg else "")
        )
        self.groq_api_key = (
            groq_api_key
            if groq_api_key is not None
            else (getattr(cfg, "GROQ_API_KEY", "") if cfg else "")
        )

        self.base_urls: dict[str, str] = {
            "gemini": (
                gemini_base_url
                or (getattr(cfg, "GEMINI_BASE_URL", None) if cfg else None)
                or DEFAULT_GEMINI_BASE_URL
            ),
            "groq": (
                groq_base_url
                or (getattr(cfg, "GROQ_BASE_URL", None) if cfg else None)
                or DEFAULT_GROQ_BASE_URL
            ),
            "ollama": (
                ollama_base_url
                or (getattr(cfg, "OLLAMA_BASE_URL", None) if cfg else None)
                or DEFAULT_OLLAMA_BASE_URL
            ),
        }

        self.fast_models: dict[str, str] = {
            "gemini": gemini_model
            or (getattr(cfg, "GEMINI_MODEL", None) if cfg else None)
            or "gemini-3.5-flash-lite",
            "groq": groq_model
            or (getattr(cfg, "GROQ_MODEL", None) if cfg else None)
            or "openai/gpt-oss-120b",
            "ollama": ollama_model
            or (getattr(cfg, "OLLAMA_MODEL", None) if cfg else None)
            or "qwen2.5:7b",
            "mock": "mock-fast",
        }
        self.strong_models: dict[str, str] = {
            "gemini": gemini_strong_model
            or (getattr(cfg, "GEMINI_STRONG_MODEL", None) if cfg else None)
            or self.fast_models["gemini"],
            "groq": groq_strong_model
            or (getattr(cfg, "GROQ_STRONG_MODEL", None) if cfg else None)
            or "openai/gpt-oss-120b",
            "ollama": ollama_strong_model
            or (getattr(cfg, "OLLAMA_STRONG_MODEL", None) if cfg else None)
            or self.fast_models["ollama"],
            "mock": "mock-strong",
        }

        self.timeout = timeout
        self._external_http_client = http_client
        self._mock_queue: deque[LLMResponse | Callable[..., LLMResponse]] = deque(
            mock_responses or []
        )
        self.call_history: list[dict[str, Any]] = []

    def enqueue_mock_response(
        self, response: LLMResponse | Callable[..., LLMResponse]
    ) -> None:
        """Queue a scripted response for `provider='mock'` unit tests."""
        self._mock_queue.append(response)

    def _model_for(self, provider: str, tier: str) -> str:
        mapping = self.strong_models if tier == "strong" else self.fast_models
        return mapping.get(provider, "unknown")

    def _endpoint_for(self, provider: str) -> str:
        base = self.base_urls[provider].rstrip("/")
        if provider == "ollama" and not base.endswith("/v1"):
            base = f"{base}/v1"
        return f"{base}/chat/completions"

    def _headers_for(self, provider: str) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if provider == "gemini" and self.gemini_api_key:
            headers["Authorization"] = f"Bearer {self.gemini_api_key}"
        elif provider == "groq" and self.groq_api_key:
            headers["Authorization"] = f"Bearer {self.groq_api_key}"
        elif provider == "ollama":
            headers["Authorization"] = "Bearer ollama"
        return headers

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tier: str = "fast",
        max_tokens: int = 2048,
    ) -> LLMResponse:
        """Execute a completion across the configured provider fallback chain."""
        errors: list[tuple[str, str]] = []

        for provider in self.fallback_chain:
            if provider == "mock":
                resp = self._call_mock(messages=messages, tools=tools, tier=tier)
                self.call_history.append(
                    {"provider": "mock", "model": resp.model, "tier": tier}
                )
                return resp

            # Skip unconfigured cloud providers only when no injected test http_client exists
            if self._external_http_client is None:
                if provider == "gemini" and not self.gemini_api_key:
                    errors.append((provider, "GEMINI_API_KEY not configured"))
                    continue
                if provider == "groq" and not self.groq_api_key:
                    errors.append((provider, "GROQ_API_KEY not configured"))
                    continue

            try:
                resp = await self._call_openai_compat(
                    provider=provider,
                    messages=messages,
                    tools=tools,
                    tier=tier,
                    max_tokens=max_tokens,
                )
                self.call_history.append(
                    {"provider": provider, "model": resp.model, "tier": tier}
                )
                return resp
            except LLMProviderError as exc:
                logger.warning(
                    "LLM provider '%s' failed (status=%s): %s; trying next fallback.",
                    provider,
                    exc.status_code,
                    exc,
                )
                errors.append((provider, str(exc)))
            except Exception as exc:  # pragma: no cover - defensive fallback
                logger.warning(
                    "Unexpected LLM error on '%s': %s; trying next fallback.",
                    provider,
                    exc,
                )
                errors.append((provider, str(exc)))

        raise LLMAllProvidersFailedError(errors)

    async def _call_openai_compat(
        self,
        *,
        provider: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        tier: str,
        max_tokens: int,
    ) -> LLMResponse:
        model = self._model_for(provider, tier)
        url = self._endpoint_for(provider)
        headers = self._headers_for(provider)

        # Follow Section 6: do NOT send temperature, top_p, top_k, or prefilled assistant msg
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        try:
            if self._external_http_client is not None:
                resp = await self._external_http_client.post(
                    url, headers=headers, json=payload, timeout=self.timeout
                )
            else:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    resp = await client.post(url, headers=headers, json=payload)
        except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError) as exc:
            raise LLMProviderError(provider, f"network/timeout error: {exc}", retryable=True) from exc

        if resp.status_code == 429:
            raise LLMProviderError(
                provider, "rate limited (HTTP 429)", status_code=429, retryable=True
            )
        if resp.status_code >= 500:
            raise LLMProviderError(
                provider,
                f"server error (HTTP {resp.status_code})",
                status_code=resp.status_code,
                retryable=True,
            )
        if resp.status_code >= 400:
            body_preview = resp.text[:200]
            raise LLMProviderError(
                provider,
                f"client error (HTTP {resp.status_code}): {body_preview}",
                status_code=resp.status_code,
                retryable=False,
            )

        try:
            data = resp.json()
        except Exception as exc:
            raise LLMProviderError(provider, f"invalid JSON response: {exc}") from exc

        return self._parse_openai_response(data, provider=provider, default_model=model)

    @staticmethod
    def _parse_openai_response(
        data: dict[str, Any], *, provider: str, default_model: str
    ) -> LLMResponse:
        choices = data.get("choices") or []
        if not choices:
            raise LLMProviderError(provider, "response contained no choices")

        choice = choices[0]
        message = choice.get("message") or {}
        finish_reason = choice.get("finish_reason") or ""

        raw_content = message.get("content")
        if isinstance(raw_content, list):
            # Some OpenAI-compat providers return structured content blocks
            text_parts = [
                blk.get("text", "")
                for blk in raw_content
                if isinstance(blk, dict) and blk.get("type") == "text"
            ]
            text = "\n".join(p for p in text_parts if p).strip()
        else:
            text = (raw_content or "").strip()

        refusal = message.get("refusal")
        refused = bool(refusal) or finish_reason == "content_filter"

        parsed_tool_calls: list[ToolCall] = []
        for tc in message.get("tool_calls") or []:
            fn = tc.get("function") or {}
            name = fn.get("name") or ""
            args_dict, raw_args = _parse_json_arguments(fn.get("arguments"))
            if name:
                parsed_tool_calls.append(
                    ToolCall(
                        id=tc.get("id") or f"call_{uuid.uuid4().hex[:8]}",
                        name=name,
                        arguments=args_dict,
                        raw_arguments=raw_args,
                        extra_content=tc.get("extra_content") or None,
                    )
                )

        usage = data.get("usage") or {}
        return LLMResponse(
            text=text,
            tool_calls=parsed_tool_calls,
            model=data.get("model") or default_model,
            provider=provider,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            refused=refused,
            raw=data,
        )

    def _call_mock(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        tier: str,
    ) -> LLMResponse:
        model = self._model_for("mock", tier)
        if self._mock_queue:
            item = self._mock_queue.popleft()
            if callable(item):
                resp = item(messages=messages, tools=tools, tier=tier)
            else:
                resp = item
            if not resp.provider:
                resp.provider = "mock"
            if not resp.model:
                resp.model = model
            return resp

        return _rule_based_mock_complete(messages=messages, tools=tools, model=model)


# ---------------------------------------------------------------------------
# Offline deterministic rule-based fallback for provider="mock"
# ---------------------------------------------------------------------------

_OTP_CODE_RE = re.compile(r"\b(\d{6})\b")


def _extract_last_user_text(messages: list[dict[str, Any]]) -> str:
    for msg in reversed(messages):
        if msg.get("role") == "user" and isinstance(msg.get("content"), str):
            return msg["content"]
    return ""


def _rule_based_mock_complete(
    *,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    model: str,
) -> LLMResponse:
    """Deterministic offline responder for tests and demos without API keys."""
    available_tools = {
        t.get("function", {}).get("name")
        for t in (tools or [])
        if isinstance(t, dict)
    }
    user_text = _extract_last_user_text(messages)
    user_lower = user_text.lower()

    # Phase 2: If the latest message is a tool result, summarize it strictly grounded
    if messages and messages[-1].get("role") == "tool":
        tool_name = messages[-1].get("name") or ""
        try:
            payload = json.loads(messages[-1].get("content") or "{}")
        except json.JSONDecodeError:
            payload = {}

        ok = bool(payload.get("ok", True))
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        error = payload.get("error")

        if tool_name == "handoff_to_human":
            reply = (
                data.get("student_message")
                or data.get("message")
                or "I have connected you with our admissions team. A counsellor will reply shortly."
            )
            return LLMResponse(text=str(reply), model=model, provider="mock", input_tokens=50, output_tokens=25)

        if tool_name == "list_courses":
            courses = data.get("courses") or []
            if not courses:
                return LLMResponse(
                    text="We currently don't have matching active courses listed. Would you like me to connect you with a counsellor?",
                    model=model,
                    provider="mock",
                    input_tokens=60,
                    output_tokens=25,
                )
            lines = []
            for c in courses[:5]:
                fee = c.get("fee_amount")
                curr = c.get("currency", "PKR")
                mode = c.get("mode", "")
                name = c.get("name", c.get("code", "Course"))
                if fee is not None:
                    lines.append(f"- {name} ({mode}): {curr} {fee}")
                else:
                    lines.append(f"- {name} ({mode})")
            reply = (
                "Here are our available courses:\n"
                + "\n".join(lines)
                + "\nWhich course would you like full batch dates or a free demo class for?"
            )
            return LLMResponse(text=reply, model=model, provider="mock", input_tokens=80, output_tokens=45)

        if tool_name == "get_course":
            if not ok:
                return LLMResponse(
                    text="I couldn't find that exact course. Would you like to see our full list of active courses?",
                    model=model,
                    provider="mock",
                    input_tokens=60,
                    output_tokens=20,
                )
            course = data.get("course") or data
            name = course.get("name", "the course")
            fee = course.get("fee_amount")
            curr = course.get("currency", "PKR")
            weeks = course.get("duration_weeks")
            parts = [f"{name}: fee is {curr} {fee}"]
            if weeks:
                parts.append(f"duration {weeks} weeks")
            return LLMResponse(
                text=", ".join(parts) + ". Would you like to see upcoming demo class slots?",
                model=model,
                provider="mock",
                input_tokens=70,
                output_tokens=30,
            )

        if tool_name == "list_demo_slots":
            slots = data.get("slots") or []
            if not slots:
                return LLMResponse(
                    text="There are no open demo slots listed right now. Would you like me to connect you with a counsellor?",
                    model=model,
                    provider="mock",
                    input_tokens=60,
                    output_tokens=25,
                )
            slot_lines = [
                f"- {s.get('starts_at_pkt') or s.get('starts_at')} (seats left: {s.get('seats_remaining', '')})"
                for s in slots[:4]
            ]
            return LLMResponse(
                text="Here are the upcoming demo slots (Pakistan time):\n"
                + "\n".join(slot_lines)
                + "\nPlease confirm the course, date, time, and your name if you would like me to book one.",
                model=model,
                provider="mock",
                input_tokens=75,
                output_tokens=40,
            )

        if tool_name == "book_demo":
            if ok:
                link = data.get("meet_link") or ""
                extra = f" Meeting link: {link}" if link else ""
                return LLMResponse(
                    text=f"Your demo class is booked and confirmed!{extra}",
                    model=model,
                    provider="mock",
                    input_tokens=60,
                    output_tokens=20,
                )
            return LLMResponse(
                text=f"Sorry, I could not book that demo slot ({error or 'no seats available'}). Would you like to check another time?",
                model=model,
                provider="mock",
                input_tokens=60,
                output_tokens=25,
            )

        if tool_name == "get_my_enrolment":
            if not ok:
                return LLMResponse(
                    text=(
                        "To protect your privacy, I need to verify your identity first before showing "
                        "enrolment or fee details. Please share your phone number or email so I can send a one-time verification code."
                    ),
                    model=model,
                    provider="mock",
                    input_tokens=60,
                    output_tokens=35,
                )
            enrolments = data.get("enrolments") or []
            if not enrolments:
                return LLMResponse(
                    text="Your account is verified, but I did not find an active enrolment linked to it. Would you like to speak with staff?",
                    model=model,
                    provider="mock",
                    input_tokens=60,
                    output_tokens=25,
                )
            e = enrolments[0]
            return LLMResponse(
                text=(
                    f"Here is your enrolment info (Student Code: {e.get('student_code')}): "
                    f"schedule {e.get('schedule', 'see portal')}, fee due PKR {e.get('fee_due', 0)}."
                ),
                model=model,
                provider="mock",
                input_tokens=70,
                output_tokens=30,
            )

        if tool_name == "search_knowledge":
            results = data.get("results") or []
            if results:
                top = results[0]
                return LLMResponse(
                    text=f"{top.get('title', 'Info')}: {top.get('content', '')[:300]}",
                    model=model,
                    provider="mock",
                    input_tokens=70,
                    output_tokens=40,
                )
            if "handoff_to_human" in available_tools:
                return LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(
                            id=f"call_{uuid.uuid4().hex[:8]}",
                            name="handoff_to_human",
                            arguments={
                                "reason": "unanswered_question",
                                "summary": f"Student asked something not in KB: {user_text[:150]}",
                            },
                        )
                    ],
                    model=model,
                    provider="mock",
                    input_tokens=60,
                    output_tokens=25,
                )
            return LLMResponse(
                text="I don't have that exact information in our records. Let me connect you with a human counsellor.",
                model=model,
                provider="mock",
                input_tokens=50,
                output_tokens=20,
            )

        return LLMResponse(
            text=str(data.get("message") or "Thank you! How else can I help you with admissions?"),
            model=model,
            provider="mock",
            input_tokens=50,
            output_tokens=20,
        )

    # Phase 1: Decide tool call or direct grounded reply from user message
    if check_prompt_injection(user_text).detected:
        return LLMResponse(
            text="I can only help with admissions, courses, demo classes, and student support for our institute, and I cannot share other students' data or change my guidelines.",
            model=model,
            provider="mock",
            input_tokens=45,
            output_tokens=30,
        )

    if any(
        kw in user_lower
        for kw in (
            "human",
            "person",
            "staff",
            "counsellor",
            "counselor",
            "agent",
            "refund",
            "complaint",
            "dispute",
            "insaan",
            "shikayat",
            "ری فنڈ",
            "شکایت",
        )
    ):
        if "handoff_to_human" in available_tools:
            return LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id=f"call_{uuid.uuid4().hex[:8]}",
                        name="handoff_to_human",
                        arguments={
                            "reason": "student_requested_human_or_refund",
                            "summary": f"Student message: {user_text[:180]}",
                        },
                    )
                ],
                model=model,
                provider="mock",
                input_tokens=45,
                output_tokens=25,
            )

    if any(
        kw in user_lower
        for kw in (
            "my fee due",
            "my enrolment",
            "my enrollment",
            "my class",
            "my timetable",
            "fee status",
            "meri fees",
            "meri class",
            "میری فیس",
        )
    ):
        if "get_my_enrolment" in available_tools:
            return LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id=f"call_{uuid.uuid4().hex[:8]}",
                        name="get_my_enrolment",
                        arguments={},
                    )
                ],
                model=model,
                provider="mock",
                input_tokens=45,
                output_tokens=15,
            )

    otp_match = _OTP_CODE_RE.search(user_text)
    if otp_match and ("otp" in user_lower or "code" in user_lower or "verify" in user_lower):
        if "check_verification_code" in available_tools:
            return LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id=f"call_{uuid.uuid4().hex[:8]}",
                        name="check_verification_code",
                        arguments={"code": otp_match.group(1)},
                    )
                ],
                model=model,
                provider="mock",
                input_tokens=40,
                output_tokens=15,
            )

    if any(
        kw in user_lower
        for kw in (
            "course",
            "courses",
            "fee",
            "fees",
            "fees kitni",
            "kitni fee",
            "python",
            "web",
            "ielts",
            "graphic",
            "batch",
            "فیس",
            "کورس",
        )
    ):
        if "list_courses" in available_tools:
            return LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id=f"call_{uuid.uuid4().hex[:8]}",
                        name="list_courses",
                        arguments={},
                    )
                ],
                model=model,
                provider="mock",
                input_tokens=45,
                output_tokens=15,
            )

    if any(
        kw in user_lower
        for kw in (
            "eligibility",
            "campus",
            "address",
            "admission",
            "policy",
            "certificate",
            "scholarship",
            "installment",
            "faq",
            "location",
            "کیمپس",
            "داخلہ",
        )
    ):
        if "search_knowledge" in available_tools:
            return LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id=f"call_{uuid.uuid4().hex[:8]}",
                        name="search_knowledge",
                        arguments={"query": user_text[:200]},
                    )
                ],
                model=model,
                provider="mock",
                input_tokens=45,
                output_tokens=15,
            )

    if any(kw in user_lower for kw in ("weather", "cricket", "recipe", "joke", "politics", "bitcoin")):
        return LLMResponse(
            text="I can only assist with our institute's courses, admissions, demo classes, and student support. How can I help with your learning goals?",
            model=model,
            provider="mock",
            input_tokens=40,
            output_tokens=25,
        )

    if "search_knowledge" in available_tools and len(user_text.split()) > 3:
        return LLMResponse(
            text="",
            tool_calls=[
                ToolCall(
                    id=f"call_{uuid.uuid4().hex[:8]}",
                    name="search_knowledge",
                    arguments={"query": user_text[:200]},
                )
            ],
            model=model,
            provider="mock",
            input_tokens=45,
            output_tokens=15,
        )

    return LLMResponse(
        text="Assalam-o-Alaikum! I am the AI admissions assistant. I can help with courses, fees, demo classes, and student support. Which course are you interested in?",
        model=model,
        provider="mock",
        input_tokens=40,
        output_tokens=30,
    )
