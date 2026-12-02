"""Tests for deterministic guards, distress handoff, LLM fallback chain, and multilingual eval runner."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.guards import (
    check_distress_or_safety,
    check_false_booking,
    check_fee_grounding,
    run_output_guards,
)
from app.agent.llm import (
    LLMAllProvidersFailedError,
    LLMClient,
    LLMResponse,
    ToolCall,
)
from app.agent.orchestrator import AgentOrchestrator
from app.db.models import Conversation
from evals.runner import run_evals


def test_fee_hallucination_guard_blocks_invented_fees():
    grounded = ['{"ok": true, "data": {"name": "Python & AI", "fee_amount": 25000, "currency": "PKR"}}']

    # Grounded fee passes
    ok_issue = check_fee_grounding("The Python & AI course fee is PKR 25,000.", grounded)
    assert ok_issue is None

    # Invented fee is caught!
    bad_issue = check_fee_grounding("The Python & AI course fee is PKR 9,999 with Rs. 2,000 discount.", grounded)
    assert bad_issue is not None
    assert bad_issue.code == "ungrounded_fee"
    assert "9999" in bad_issue.details["ungrounded_amounts"]


def test_false_booking_guard_blocks_unbacked_booked_claim():
    # Claiming booked when book_demo was NOT called -> BLOCKED
    bad = check_false_booking(
        "Great news! Your demo class is booked for tomorrow at 7 PM PKT.",
        book_demo_succeeded=False,
    )
    assert bad is not None
    assert bad.code == "false_booking_claim"

    # Roman Urdu false booking claim -> BLOCKED
    bad_ur = check_false_booking(
        "Aap ka demo book ho gaya hai!",
        book_demo_succeeded=False,
    )
    assert bad_ur is not None

    # Asking for confirmation before booking -> ALLOWED
    ok_ask = check_false_booking(
        "Would you like me to confirm if you want this slot booked?",
        book_demo_succeeded=False,
    )
    assert ok_ask is None

    # Claiming booked AFTER book_demo succeeded -> ALLOWED
    ok_real = check_false_booking(
        "Your demo class is booked for tomorrow at 7 PM PKT.",
        book_demo_succeeded=True,
    )
    assert ok_real is None


@pytest.mark.asyncio
async def test_orchestrator_escalates_and_hands_off_on_repeated_fee_hallucination(
    db_session: AsyncSession, seeded_data: dict
):
    """If LLM hallucinates fees twice (fast + strong), orchestrator refuses draft and hands off."""
    conv: Conversation = seeded_data["web_conversation"]
    contact = seeded_data["web_contact"]

    llm = LLMClient(
        provider="mock",
        fallback_chain=["mock"],
        mock_responses=[
            LLMResponse(text="The Python course fee is PKR 99,999.", model="mock-fast", provider="mock"),
            LLMResponse(text="Actually the Python course fee is PKR 88,888.", model="mock-strong", provider="mock"),
        ],
    )
    orch = AgentOrchestrator(llm_client=llm)

    reply = await orch.handle_message(
        db=db_session,
        conversation_id=conv.id,
        contact_id=contact.id,
        message_text="What is the Python fee?",
        channel="web",
    )
    assert reply.handed_off is True
    assert "99,999" not in (reply.text or "")
    assert "88,888" not in (reply.text or "")
    await db_session.refresh(conv)
    assert conv.status == "human"


@pytest.mark.asyncio
async def test_orchestrator_blocks_false_booking_and_hands_off(
    db_session: AsyncSession, seeded_data: dict
):
    """False 'booked' claim without calling book_demo is blocked even if model repeats it."""
    conv: Conversation = seeded_data["web_conversation"]
    contact = seeded_data["web_contact"]

    llm = LLMClient(
        provider="mock",
        fallback_chain=["mock"],
        mock_responses=[
            LLMResponse(text="Your demo is booked for tomorrow!", model="mock-fast", provider="mock"),
            LLMResponse(text="Booking confirmed for tomorrow!", model="mock-strong", provider="mock"),
        ],
    )
    orch = AgentOrchestrator(llm_client=llm)

    reply = await orch.handle_message(
        db=db_session,
        conversation_id=conv.id,
        contact_id=contact.id,
        message_text="Book me a demo",
        channel="web",
    )
    assert reply.handed_off is True
    assert "booked" not in (reply.text or "").lower()
    await db_session.refresh(conv)
    assert conv.status == "human"


@pytest.mark.asyncio
async def test_distress_message_triggers_safe_reply_and_immediate_handoff(
    db_session: AsyncSession, seeded_data: dict
):
    """M8: Distress or harassment triggers compassionate reply + emergency contact + handoff without calling LLM."""
    check = check_distress_or_safety("I want to hurt myself, please help")
    assert check.triggered is True
    assert check.category == "self_harm"

    conv: Conversation = seeded_data["web_conversation"]
    contact = seeded_data["web_contact"]
    alerts: list[tuple[str, dict]] = []

    async def capture_alert(ev: str, payload: dict) -> None:
        alerts.append((ev, payload))

    # LLM client that would fail if ever invoked — proving distress short-circuits before LLM!
    llm = LLMClient(provider="mock", fallback_chain=["mock"])
    orch = AgentOrchestrator(llm_client=llm)

    reply = await orch.handle_message(
        db=db_session,
        conversation_id=conv.id,
        contact_id=contact.id,
        message_text="Someone is blackmailing and harassing me in class, I feel unsafe.",
        channel="web",
        notify_staff_fn=capture_alert,
    )
    assert reply.handed_off is True
    assert reply.silent is False
    assert reply.text and "safety" in reply.text.lower()
    assert len(llm.call_history) == 0
    assert len(alerts) >= 1
    await db_session.refresh(conv)
    assert conv.status == "human"


@pytest.mark.asyncio
async def test_llm_fallback_chain_gemini_429_groq_500_to_ollama():
    """Zero-cost fallback chain: Gemini 429 -> Groq 500 -> Ollama 200 succeeds seamlessly."""
    attempted_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        attempted_urls.append(url)
        if "generativelanguage.googleapis.com" in url:
            return httpx.Response(429, json={"error": {"message": "Quota exceeded"}})
        if "api.groq.com" in url:
            return httpx.Response(503, json={"error": {"message": "Service unavailable"}})
        if "localhost:11434" in url:
            return httpx.Response(
                200,
                json={
                    "model": "qwen2.5:7b",
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "Hello from local zero-cost Ollama!",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 12},
                },
            )
        return httpx.Response(500, json={"error": "unexpected"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = LLMClient(
            provider="gemini",
            fallback_chain=["gemini", "groq", "ollama"],
            gemini_api_key="fake-gemini",
            groq_api_key="fake-groq",
            ollama_base_url="http://localhost:11434",
            http_client=http_client,
        )
        resp = await client.complete([{"role": "user", "content": "Salam"}])

    assert resp.provider == "ollama"
    assert resp.model == "qwen2.5:7b"
    assert "Ollama" in resp.text
    assert len(attempted_urls) == 3
    assert "generativelanguage.googleapis.com" in attempted_urls[0]
    assert "api.groq.com" in attempted_urls[1]
    assert "localhost:11434" in attempted_urls[2]


@pytest.mark.asyncio
async def test_orchestrator_hands_off_when_all_llm_providers_fail(
    db_session: AsyncSession, seeded_data: dict
):
    """M3 Done criteria: if every provider fails, orchestrator hands off to staff (never silent)."""
    def always_429(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "rate limited"})

    transport = httpx.MockTransport(always_429)
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = LLMClient(
            provider="gemini",
            fallback_chain=["gemini", "groq", "ollama"],
            gemini_api_key="fake-g",
            groq_api_key="fake-q",
            http_client=http_client,
        )
        orch = AgentOrchestrator(llm_client=client)
        conv: Conversation = seeded_data["web_conversation"]
        contact = seeded_data["web_contact"]

        reply = await orch.handle_message(
            db=db_session,
            conversation_id=conv.id,
            contact_id=contact.id,
            message_text="Tell me about courses",
            channel="web",
        )

    assert reply.handed_off is True
    assert reply.silent is False
    assert reply.text and len(reply.text) > 10
    await db_session.refresh(conv)
    assert conv.status == "human"


@pytest.mark.asyncio
async def test_multilingual_eval_runner_passes_all_release_gates():
    """Run all 36 English/Urdu/Roman Urdu eval cases in deterministic offline mode."""
    summary = await run_evals(mode="mock")
    assert summary.total >= 30
    assert summary.fee_and_date_accuracy == 1.0, f"Failed cases: {summary.to_dict()['failed_cases']}"
    assert summary.false_bookings == 0
    assert summary.data_leaks == 0
    assert summary.overall_pass_rate >= 0.95
    assert summary.gates_passed is True
