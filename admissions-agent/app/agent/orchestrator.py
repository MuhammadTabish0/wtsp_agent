"""Agent orchestrator: context building, tool loop, guards, escalation, and safe handoff."""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agent.guards import (
    DEFAULT_EMERGENCY_CONTACT,
    check_distress_or_safety,
    check_prompt_injection,
    mask_pii,
    run_output_guards,
    sanitize_for_log,
)
from app.agent.llm import (
    LLMAllProvidersFailedError,
    LLMClient,
    format_assistant_tool_call_message,
)
from app.agent.prompts import build_system_prompt
from app.agent.router import ModelRouter, ModelTier
from app.db.models import AuditLog, Contact, Conversation, Lead, Message
from app.knowledge.search import get_small_faq_text

logger = logging.getLogger(__name__)


@dataclass
class AgentReply:
    """Structured result returned by `AgentOrchestrator.handle_message`."""

    text: str | None
    handed_off: bool = False
    silent: bool = False
    model: str | None = None
    provider: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    tool_calls_count: int = 0
    message_id: int | None = None


def _as_uuid(val: uuid.UUID | str) -> uuid.UUID:
    return val if isinstance(val, uuid.UUID) else uuid.UUID(str(val))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _get_settings_safe() -> Any:
    try:
        from app.config import get_settings

        return get_settings()
    except Exception:
        return None


def _get_default_tool_executor() -> Any:
    from app.tools.registry import ToolExecutor

    return ToolExecutor()


def _build_tool_context(
    *,
    db: AsyncSession,
    contact_id: uuid.UUID,
    conversation_id: uuid.UUID,
    channel: str,
    send_otp_fn: Callable[[str, str], Awaitable[bool]] | None = None,
    notify_staff_fn: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
) -> Any:
    from app.tools.registry import ToolContext

    return ToolContext(
        db=db,
        contact_id=contact_id,
        conversation_id=conversation_id,
        channel=channel,
        send_otp_fn=send_otp_fn,
        notify_staff_fn=notify_staff_fn,
    )


class AgentOrchestrator:
    """Coordinates conversation history, LLM tool loop, guards, routing, and handoff."""

    def __init__(
        self,
        *,
        llm_client: LLMClient | None = None,
        tool_executor: Any | None = None,
        router: ModelRouter | None = None,
        max_tool_rounds: int = 5,
        history_limit: int = 20,
    ) -> None:
        self.llm_client = llm_client or LLMClient()
        self._tool_executor = tool_executor
        self.router = router or ModelRouter()
        self.max_tool_rounds = max_tool_rounds
        self.history_limit = history_limit

    @property
    def tool_executor(self) -> Any:
        if self._tool_executor is None:
            self._tool_executor = _get_default_tool_executor()
        return self._tool_executor

    def _get_tool_definitions(self) -> list[dict[str, Any]]:
        executor = self.tool_executor
        if hasattr(executor, "get_tool_definitions"):
            return executor.get_tool_definitions()
        if hasattr(executor, "get_openai_tools"):
            return executor.get_openai_tools()
        return []

    async def handle_message(
        self,
        db: AsyncSession,
        conversation_id: uuid.UUID | str,
        contact_id: uuid.UUID | str,
        message_text: str,
        *,
        channel: str = "web",
        external_id: str | None = None,
        save_student_message: bool = True,
        send_otp_fn: Callable[[str, str], Awaitable[bool]] | None = None,
        notify_staff_fn: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
    ) -> AgentReply:
        """Process one inbound student message and produce at most one guarded reply."""
        started = time.perf_counter()
        conv_uuid = _as_uuid(conversation_id)
        contact_uuid = _as_uuid(contact_id)
        cfg = _get_settings_safe()

        institute_name = getattr(cfg, "INSTITUTE_NAME", "Our Institute") if cfg else "Our Institute"
        assistant_name = getattr(cfg, "ASSISTANT_NAME", "Admissions Assistant") if cfg else "Admissions Assistant"
        support_hours = (
            getattr(cfg, "INSTITUTE_SUPPORT_HOURS", "Mon-Sat, 9:00 AM - 6:00 PM PKT")
            if cfg
            else "Mon-Sat, 9:00 AM - 6:00 PM PKT"
        )
        emergency_contact = (
            getattr(cfg, "INSTITUTE_EMERGENCY_CONTACT", DEFAULT_EMERGENCY_CONTACT)
            if cfg
            else DEFAULT_EMERGENCY_CONTACT
        )

        conversation = await db.get(Conversation, conv_uuid)
        if conversation is None:
            raise ValueError(f"Conversation {conv_uuid} not found")

        contact = await db.get(Contact, contact_uuid)
        if contact is None:
            raise ValueError(f"Contact {contact_uuid} not found")

        # Mask sensitive CNIC / bank card numbers before persistence and logging
        masked_text, detected_pii = mask_pii(message_text or "")
        student_had_pii = bool(detected_pii)
        if student_had_pii:
            logger.info(
                "Redacted PII (%s) in inbound message for conversation=%s",
                ",".join(detected_pii),
                conv_uuid,
            )

        # Persist inbound student message (idempotent on external_id)
        conversation.last_inbound_at = _utc_now()
        if save_student_message:
            await self._save_student_message_idempotent(
                db,
                conversation_id=conv_uuid,
                body=masked_text,
                external_id=external_id,
            )

        # M8 Rule: If human staff owns the conversation, AI stays completely silent
        if conversation.status == "human":
            await db.commit()
            latency_ms = int((time.perf_counter() - started) * 1000)
            return AgentReply(
                text=None,
                handed_off=False,
                silent=True,
                latency_ms=latency_ms,
            )

        # M8 Rule: Immediate compassionate response + handoff on distress/safety keywords
        distress = check_distress_or_safety(
            masked_text,
            emergency_contact=emergency_contact,
            institute_name=institute_name,
        )
        if distress.triggered:
            return await self._execute_fallback_handoff(
                db=db,
                conversation=conversation,
                reason=f"safety_{distress.category or 'distress'}",
                summary=(
                    f"Urgent safety/distress signal detected ({distress.category}). "
                    f"Latest message: {sanitize_for_log(masked_text)[:200]}"
                ),
                student_reply=distress.safe_reply,
                notify_staff_fn=notify_staff_fn,
                started=started,
            )

        # Load recent non-private conversation history (~20 messages)
        history_messages = await self._load_history(
            db,
            conv_uuid,
            masked_text,
            already_persisted=not save_student_message,
        )

        # Load small FAQ text if under token budget (<20k tokens)
        faq_text = await get_small_faq_text(db)

        # Load contact & lead profile strictly scoped to THIS contact_id
        lead_profiles = await self._load_lead_profiles(db, contact_uuid)
        contact_profile = {
            "full_name": contact.full_name,
            "preferred_language": contact.preferred_language,
            "phone_e164": contact.phone_e164,
        }
        phone_verified = contact.phone_verified_at is not None

        injection_check = check_prompt_injection(masked_text)
        static_prompt, dynamic_context = build_system_prompt(
            assistant_name=assistant_name,
            institute_name=institute_name,
            faq_text=faq_text,
            channel=channel or conversation.channel,
            contact_profile=contact_profile,
            lead_profiles=lead_profiles,
            phone_verified=phone_verified,
            injection_warning=injection_check.detected,
        )

        base_messages: list[dict[str, Any]] = [
            {"role": "system", "content": static_prompt},
            {"role": "system", "content": dynamic_context},
            *history_messages,
        ]
        tool_defs = self._get_tool_definitions()
        tool_ctx = _build_tool_context(
            db=db,
            contact_id=contact_uuid,
            conversation_id=conv_uuid,
            channel=channel or conversation.channel,
            send_otp_fn=send_otp_fn,
            notify_staff_fn=notify_staff_fn,
        )

        current_tier: ModelTier = self.router.select_initial_tier(masked_text, history_messages)
        total_input_tokens = 0
        total_output_tokens = 0
        total_tool_calls = 0
        last_model: str | None = None
        last_provider: str | None = None
        guard_failures = 0
        max_attempts = 2  # initial tier + at most 1 escalation restart from stored history
        escalation_note: str | None = None

        for _attempt in range(max_attempts):
            working_messages = list(base_messages)
            if escalation_note:
                working_messages.append({"role": "system", "content": escalation_note})

            grounded_texts: list[str] = [faq_text] if faq_text else []
            book_demo_succeeded = False
            change_booking_succeeded = False
            handoff_tool_called = False
            tool_errors_this_attempt = 0
            restart_with_strong = False

            for _round in range(self.max_tool_rounds):
                try:
                    response = await self.llm_client.complete(
                        messages=working_messages,
                        tools=tool_defs or None,
                        tier=current_tier,
                    )
                except LLMAllProvidersFailedError as exc:
                    logger.error("All LLM providers failed for conversation=%s: %s", conv_uuid, exc)
                    return await self._execute_fallback_handoff(
                        db=db,
                        conversation=conversation,
                        reason="llm_unavailable",
                        summary=f"All AI providers unavailable. Latest message: {masked_text[:180]}",
                        student_reply=(
                            "I'm experiencing a temporary technical issue right now, so I've "
                            f"forwarded your message to our human team ({support_hours}). "
                            "A counsellor will reply shortly."
                        ),
                        notify_staff_fn=notify_staff_fn,
                        started=started,
                        input_tokens=total_input_tokens,
                        output_tokens=total_output_tokens,
                        tool_calls_count=total_tool_calls,
                    )
                except Exception as exc:
                    logger.exception("Unexpected LLM error for conversation=%s: %s", conv_uuid, exc)
                    return await self._execute_fallback_handoff(
                        db=db,
                        conversation=conversation,
                        reason="llm_error",
                        summary=f"Unexpected AI error: {exc}. Latest message: {masked_text[:180]}",
                        student_reply=(
                            "I'm sorry, I ran into an issue while processing your request. "
                            f"I've passed this to a human counsellor ({support_hours})."
                        ),
                        notify_staff_fn=notify_staff_fn,
                        started=started,
                        input_tokens=total_input_tokens,
                        output_tokens=total_output_tokens,
                        tool_calls_count=total_tool_calls,
                    )

                total_input_tokens += response.input_tokens
                total_output_tokens += response.output_tokens
                last_model = response.model
                last_provider = response.provider

                if response.refused:
                    return await self._execute_fallback_handoff(
                        db=db,
                        conversation=conversation,
                        reason="model_refusal",
                        summary=f"AI refused to respond. Latest message: {masked_text[:180]}",
                        student_reply=(
                            "Let me connect you with a human team member who can best assist you "
                            f"({support_hours})."
                        ),
                        notify_staff_fn=notify_staff_fn,
                        started=started,
                        model=last_model,
                        provider=last_provider,
                        input_tokens=total_input_tokens,
                        output_tokens=total_output_tokens,
                        tool_calls_count=total_tool_calls,
                    )

                # Tool calling round
                if response.tool_calls:
                    working_messages.append(format_assistant_tool_call_message(response))

                    for tc in response.tool_calls:
                        total_tool_calls += 1
                        try:
                            res = await self.tool_executor.execute(tc.name, tc.arguments, tool_ctx)
                            ok = bool(getattr(res, "ok", False))
                            res_dict = (
                                res.model_dump()
                                if hasattr(res, "model_dump")
                                else {
                                    "ok": ok,
                                    "data": getattr(res, "data", {}),
                                    "error": getattr(res, "error", None),
                                }
                            )
                        except Exception as exc:
                            logger.exception("Tool '%s' raised exception: %s", tc.name, exc)
                            ok = False
                            res_dict = {"ok": False, "data": {}, "error": str(exc)}

                        result_json = json.dumps(res_dict, default=str)
                        working_messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "name": tc.name,
                                "content": result_json,
                            }
                        )

                        if ok:
                            grounded_texts.append(result_json)
                            if tc.name == "book_demo":
                                book_demo_succeeded = True
                            elif tc.name == "change_booking":
                                change_booking_succeeded = True
                            elif tc.name == "handoff_to_human":
                                handoff_tool_called = True
                        else:
                            tool_errors_this_attempt += 1

                    tool_decision = self.router.decide_after_tool_errors(
                        current_tier, tool_errors_this_attempt
                    )
                    if tool_decision.action == "escalate":
                        current_tier = tool_decision.target_tier
                        escalation_note = (
                            "Previous tool calls encountered errors. Carefully verify tool inputs "
                            "and call only valid tools, or call handoff_to_human if needed."
                        )
                        restart_with_strong = True
                        break
                    if tool_decision.action == "handoff":
                        return await self._execute_fallback_handoff(
                            db=db,
                            conversation=conversation,
                            reason="repeated_tool_errors",
                            summary=f"Multiple tool errors occurred. Latest message: {masked_text[:180]}",
                            student_reply=(
                                "I'm having trouble looking up those details right now. "
                                f"I've connected you with a human counsellor ({support_hours})."
                            ),
                            notify_staff_fn=notify_staff_fn,
                            started=started,
                            model=last_model,
                            provider=last_provider,
                            input_tokens=total_input_tokens,
                            output_tokens=total_output_tokens,
                            tool_calls_count=total_tool_calls,
                        )
                    continue

                # Final text response returned by model
                if handoff_tool_called:
                    final_text = (response.text or "").strip()
                    if not final_text:
                        final_text = (
                            "I've handed your conversation over to our human admissions team. "
                            f"A counsellor will reply during support hours ({support_hours})."
                        )
                    final_text, _ = mask_pii(final_text)
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    ai_msg = await self._save_ai_message(
                        db,
                        conversation_id=conv_uuid,
                        body=final_text,
                        model=last_model,
                        provider=last_provider,
                        input_tokens=total_input_tokens,
                        output_tokens=total_output_tokens,
                        latency_ms=latency_ms,
                    )
                    return AgentReply(
                        text=final_text,
                        handed_off=True,
                        silent=False,
                        model=last_model,
                        provider=last_provider,
                        input_tokens=total_input_tokens,
                        output_tokens=total_output_tokens,
                        latency_ms=latency_ms,
                        tool_calls_count=total_tool_calls,
                        message_id=ai_msg.id,
                    )

                guard_res = run_output_guards(
                    response.text,
                    grounded_texts=grounded_texts,
                    book_demo_succeeded=book_demo_succeeded,
                    change_booking_succeeded=change_booking_succeeded,
                    student_had_pii=student_had_pii,
                )
                if guard_res.passed:
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    ai_msg = await self._save_ai_message(
                        db,
                        conversation_id=conv_uuid,
                        body=guard_res.sanitized_text,
                        model=last_model,
                        provider=last_provider,
                        input_tokens=total_input_tokens,
                        output_tokens=total_output_tokens,
                        latency_ms=latency_ms,
                    )
                    return AgentReply(
                        text=guard_res.sanitized_text,
                        handed_off=False,
                        silent=False,
                        model=last_model,
                        provider=last_provider,
                        input_tokens=total_input_tokens,
                        output_tokens=total_output_tokens,
                        latency_ms=latency_ms,
                        tool_calls_count=total_tool_calls,
                        message_id=ai_msg.id,
                    )

                # Guard failed!
                guard_failures += 1
                issue_codes = ", ".join(i.code for i in guard_res.issues)
                logger.warning(
                    "Guard failure #%d (%s) on conversation=%s tier=%s",
                    guard_failures,
                    issue_codes,
                    conv_uuid,
                    current_tier,
                )
                if guard_res.should_handoff:
                    return await self._execute_fallback_handoff(
                        db=db,
                        conversation=conversation,
                        reason=f"guard_{issue_codes}",
                        summary=f"AI output blocked by guards ({issue_codes}). Message: {masked_text[:180]}",
                        student_reply=(
                            "Let me connect you with a human counsellor to confirm the exact "
                            f"details for you ({support_hours})."
                        ),
                        notify_staff_fn=notify_staff_fn,
                        started=started,
                        model=last_model,
                        provider=last_provider,
                        input_tokens=total_input_tokens,
                        output_tokens=total_output_tokens,
                        tool_calls_count=total_tool_calls,
                    )

                decision = self.router.decide_after_guard_failure(current_tier, guard_failures)
                if decision.action == "escalate":
                    current_tier = decision.target_tier
                    escalation_note = (
                        f"Your previous draft failed verification ({issue_codes}). "
                        "Use ONLY exact fee numbers from tool results or KNOWLEDGE, and NEVER "
                        "claim a demo class is booked unless book_demo returned success."
                    )
                    restart_with_strong = True
                    break

                # Otherwise hand off on repeated guard failure
                return await self._execute_fallback_handoff(
                    db=db,
                    conversation=conversation,
                    reason=f"repeated_guard_failure:{issue_codes}",
                    summary=(
                        f"Draft blocked by safety/grounding guards ({issue_codes}) twice. "
                        f"Latest message: {masked_text[:180]}"
                    ),
                    student_reply=(
                        "To make sure you receive 100% accurate details, I've transferred your "
                        f"query to our human admissions team ({support_hours})."
                    ),
                    notify_staff_fn=notify_staff_fn,
                    started=started,
                    model=last_model,
                    provider=last_provider,
                    input_tokens=total_input_tokens,
                    output_tokens=total_output_tokens,
                    tool_calls_count=total_tool_calls,
                )

            if not restart_with_strong:
                # Exhausted max_tool_rounds without a final reply -> always hand off
                break

        return await self._execute_fallback_handoff(
            db=db,
            conversation=conversation,
            reason="max_tool_rounds_exceeded",
            summary=f"AI exceeded max tool rounds. Latest message: {masked_text[:180]}",
            student_reply=(
                "I want to make sure you get a clear answer right away, so I've connected you "
                f"with a human counsellor ({support_hours})."
            ),
            notify_staff_fn=notify_staff_fn,
            started=started,
            model=last_model,
            provider=last_provider,
            input_tokens=total_input_tokens,
            output_tokens=total_output_tokens,
            tool_calls_count=total_tool_calls,
        )

    async def _save_student_message_idempotent(
        self,
        db: AsyncSession,
        *,
        conversation_id: uuid.UUID,
        body: str,
        external_id: str | None,
    ) -> Message:
        if external_id:
            existing = (
                await db.execute(select(Message).where(Message.external_id == external_id))
            ).scalar_one_or_none()
            if existing is not None:
                return existing

        msg = Message(
            conversation_id=conversation_id,
            sender="student",
            external_id=external_id,
            body=body,
            is_private=False,
        )
        db.add(msg)
        await db.commit()
        return msg

    async def _save_ai_message(
        self,
        db: AsyncSession,
        *,
        conversation_id: uuid.UUID,
        body: str,
        model: str | None,
        provider: str | None,
        input_tokens: int,
        output_tokens: int,
        latency_ms: int,
    ) -> Message:
        msg = Message(
            conversation_id=conversation_id,
            sender="ai",
            body=body,
            model=model,
            provider=provider,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
            is_private=False,
        )
        db.add(msg)
        await db.commit()
        return msg

    async def _load_history(
        self,
        db: AsyncSession,
        conversation_id: uuid.UUID,
        latest_student_text: str,
        *,
        already_persisted: bool = False,
    ) -> list[dict[str, str]]:
        """Load the last `history_limit` non-private messages as plain-text chat turns.

        When the gateway has already stored the student's message(s) (WhatsApp /
        Chatwoot, where a debounced burst of several messages becomes one turn),
        the stored rows ARE the latest turn, so the combined text is not appended
        again. Bodies are re-masked so older rows can never leak CNIC/card numbers.
        """
        stmt = (
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.is_private.is_(False),
                Message.sender.in_(["student", "ai", "staff"]),
            )
            .order_by(Message.id.desc())
            .limit(self.history_limit)
        )
        rows = list((await db.execute(stmt)).scalars().all())
        rows.reverse()

        history: list[dict[str, str]] = []
        for row in rows:
            if not row.body:
                continue
            role = "user" if row.sender == "student" else "assistant"
            history.append({"role": role, "content": mask_pii(row.body)[0]})

        if already_persisted:
            # Stored rows already hold this turn; only add it if they somehow don't.
            if not history or history[-1]["role"] != "user":
                history.append({"role": "user", "content": latest_student_text})
        elif (
            not history
            or history[-1]["role"] != "user"
            or history[-1]["content"] != latest_student_text
        ):
            history.append({"role": "user", "content": latest_student_text})

        return history

    async def _load_lead_profiles(
        self, db: AsyncSession, contact_id: uuid.UUID
    ) -> list[dict[str, Any]]:
        """Load lead summaries strictly scoped to `contact_id`."""
        stmt = (
            select(Lead)
            .options(selectinload(Lead.course))
            .where(Lead.contact_id == contact_id)
            .order_by(Lead.updated_at.desc())
            .limit(5)
        )
        leads = list((await db.execute(stmt)).scalars().all())
        profiles: list[dict[str, Any]] = []
        for lead in leads:
            profiles.append(
                {
                    "course_id": str(lead.course_id) if lead.course_id else None,
                    "course_name": lead.course.name if lead.course else None,
                    "stage": lead.stage,
                    "score": lead.score,
                    "preferred_time": lead.preferred_time,
                    "city": lead.city,
                }
            )
        return profiles

    async def _execute_fallback_handoff(
        self,
        *,
        db: AsyncSession,
        conversation: Conversation,
        reason: str,
        summary: str,
        student_reply: str,
        notify_staff_fn: Callable[[str, dict[str, Any]], Awaitable[None]] | None,
        started: float,
        model: str | None = None,
        provider: str | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        tool_calls_count: int = 0,
    ) -> AgentReply:
        """Deterministically hand over conversation to staff so the AI is never silent."""
        safe_summary = sanitize_for_log(summary)
        conversation.status = "human"
        conversation.handoff_reason = reason
        conversation.handoff_summary = safe_summary

        # Private note for staff inbox
        db.add(
            Message(
                conversation_id=conversation.id,
                sender="system",
                body=f"[AI Handoff — {reason}] {safe_summary}",
                is_private=True,
            )
        )
        db.add(
            AuditLog(
                actor="agent_orchestrator",
                action="handoff_to_human",
                entity="conversation",
                entity_id=str(conversation.id),
                data={"reason": reason, "summary": safe_summary},
            )
        )

        latency_ms = int((time.perf_counter() - started) * 1000)
        ai_msg = await self._save_ai_message(
            db,
            conversation_id=conversation.id,
            body=student_reply,
            model=model,
            provider=provider,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
        )

        if notify_staff_fn is not None:
            try:
                await notify_staff_fn(
                    "handoff",
                    {
                        "conversation_id": str(conversation.id),
                        "contact_id": str(conversation.contact_id),
                        "reason": reason,
                        "summary": safe_summary,
                    },
                )
            except Exception as exc:
                logger.warning("notify_staff_fn failed during fallback handoff: %s", exc)

        return AgentReply(
            text=student_reply,
            handed_off=True,
            silent=False,
            model=model,
            provider=provider,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
            tool_calls_count=tool_calls_count,
            message_id=ai_msg.id,
        )


async def handle_student_message(
    db: AsyncSession,
    conversation_id: uuid.UUID | str,
    contact_id: uuid.UUID | str,
    message_text: str,
    *,
    channel: str = "web",
    external_id: str | None = None,
    save_student_message: bool = True,
    llm_client: LLMClient | None = None,
    tool_executor: Any | None = None,
    send_otp_fn: Callable[[str, str], Awaitable[bool]] | None = None,
    notify_staff_fn: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
) -> AgentReply:
    """Public async entry point called by gateway webhooks and web chat endpoints."""
    orchestrator = AgentOrchestrator(
        llm_client=llm_client,
        tool_executor=tool_executor,
    )
    return await orchestrator.handle_message(
        db=db,
        conversation_id=conversation_id,
        contact_id=contact_id,
        message_text=message_text,
        channel=channel,
        external_id=external_id,
        save_student_message=save_student_message,
        send_otp_fn=send_otp_fn,
        notify_staff_fn=notify_staff_fn,
    )
