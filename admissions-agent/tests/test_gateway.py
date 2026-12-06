"""Gateway, webhook dedup/debounce, STOP opt-out, human-silence, healthz, and web widget tests."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.orchestrator import AgentReply
from app.config import get_settings
from app.db.models import Booking, Contact, Conversation, DemoSlot, Message
from app.gateway.debounce import get_debouncer
from app.jobs.reminders import send_demo_reminders_24h


WEBHOOK_HEADERS = {"X-Webhook-Secret": "test-webhook-secret"}


def settings_admin_user() -> str:
    return get_settings().ADMIN_USERNAME


def settings_admin_password() -> str:
    return get_settings().ADMIN_PASSWORD


def _waha_payload(
    *,
    msg_id: str,
    chat_id: str = "923001234567@c.us",
    body: str = "Salam, Python course ki fee kitni hai?",
    from_me: bool = False,
    has_media: bool = False,
    msg_type: str = "chat",
) -> dict[str, Any]:
    return {
        "event": "message",
        "session": "default",
        "payload": {
            "id": msg_id,
            "from": chat_id,
            "fromMe": from_me,
            "body": body,
            "hasMedia": has_media,
            "type": msg_type,
            "notifyName": "Ahmed Student",
        },
    }


@pytest.mark.asyncio
async def test_healthz_and_analytics_summary(async_client: httpx.AsyncClient):
    resp = await async_client.get("/healthz")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["database"] == "ok"
    assert data["monthly_cost_usd"] == 0.0

    # Zero-cost analytics endpoint
    # Analytics needs a staff login
    anon = await async_client.get("/api/analytics/summary")
    assert anon.status_code == 401
    analytics = await async_client.get(
        "/api/analytics/summary", auth=(settings_admin_user(), settings_admin_password())
    )
    assert analytics.status_code == 200
    a_data = analytics.json()
    assert "funnel" in a_data
    assert a_data["cost_tracking"]["total_cost_usd"] == 0.0
    assert a_data["cost_tracking"]["whatsapp_cost_usd"] == 0.0
    assert a_data["cost_tracking"]["ai_cost_usd"] == 0.0


@pytest.mark.asyncio
async def test_waha_webhook_auth_loop_prevention_and_media_fallback(
    async_client: httpx.AsyncClient, monkeypatch
):
    sent_wa: list[tuple[str, str]] = []

    class FakeWaha:
        async def send_text(self, chat_id: str, text: str, **kwargs: Any) -> dict[str, Any]:
            sent_wa.append((chat_id, text))
            return {"ok": True}

    monkeypatch.setattr("app.gateway.webhooks.get_waha_client", lambda: FakeWaha())

    # 1. Missing/invalid secret -> 401
    bad = await async_client.post("/webhooks/waha", json=_waha_payload(msg_id="m-unauth"))
    assert bad.status_code == 401

    # 2. Outgoing fromMe=True -> ignored (prevents infinite bot loops)
    from_me = await async_client.post(
        "/webhooks/waha",
        headers=WEBHOOK_HEADERS,
        json=_waha_payload(msg_id="m-self", from_me=True),
    )
    assert from_me.status_code == 200
    assert from_me.json()["status"] == "ignored"
    assert from_me.json()["reason"] == "from_me"

    # 3. Group message (@g.us) -> ignored
    grp = await async_client.post(
        "/webhooks/waha",
        headers=WEBHOOK_HEADERS,
        json=_waha_payload(msg_id="m-grp", chat_id="120363000000@g.us"),
    )
    assert grp.status_code == 200
    assert grp.json()["status"] == "ignored"

    # 4. Voice note / media-only attachment -> graceful fallback asking student to type
    voice = await async_client.post(
        "/webhooks/waha",
        headers=WEBHOOK_HEADERS,
        json=_waha_payload(msg_id="m-voice", body="", has_media=True, msg_type="ptt"),
    )
    assert voice.status_code == 200
    assert voice.json()["status"] == "media_fallback"
    assert len(sent_wa) == 1
    assert "type" in sent_wa[0][1].lower()


@pytest.mark.asyncio
async def test_duplicate_webhook_produces_only_one_reply(
    async_client: httpx.AsyncClient, monkeypatch
):
    """M2 Done criteria: a repeated webhook with same external_id produces ONE reply."""
    sent_wa: list[tuple[str, str]] = []
    agent_calls: list[str] = []

    class FakeWaha:
        async def send_text(self, chat_id: str, text: str, **kwargs: Any) -> dict[str, Any]:
            sent_wa.append((chat_id, text))
            return {"ok": True}

    async def fake_handle_student_message(**kwargs: Any) -> AgentReply:
        agent_calls.append(kwargs["message_text"])
        return AgentReply(text="Python & AI fee is PKR 25,000.", model="mock", provider="mock")

    monkeypatch.setattr("app.gateway.webhooks.get_waha_client", lambda: FakeWaha())
    monkeypatch.setattr("app.agent.orchestrator.handle_student_message", fake_handle_student_message)

    payload = _waha_payload(msg_id="waha-dup-001", body="Python fee?")
    r1 = await async_client.post("/webhooks/waha", headers=WEBHOOK_HEADERS, json=payload)
    r2 = await async_client.post("/webhooks/waha", headers=WEBHOOK_HEADERS, json=payload)

    assert r1.status_code == 200
    assert r1.json()["status"] == "accepted"
    assert r2.status_code == 200
    assert r2.json()["status"] == "duplicate"

    assert len(agent_calls) == 1
    assert len(sent_wa) == 1


@pytest.mark.asyncio
async def test_three_rapid_burst_messages_merge_into_one_reply(
    async_client: httpx.AsyncClient, monkeypatch
):
    """M2 Done criteria: 3 rapid follow-on messages from same conversation merge into ONE reply."""
    monkeypatch.setenv("DEBOUNCE_SECONDS", "0.15")
    get_settings.cache_clear()
    get_debouncer().clear()

    sent_wa: list[tuple[str, str]] = []
    received_combined_texts: list[str] = []

    class FakeWaha:
        async def send_text(self, chat_id: str, text: str, **kwargs: Any) -> dict[str, Any]:
            sent_wa.append((chat_id, text))
            return {"ok": True}

    async def fake_handle_student_message(**kwargs: Any) -> AgentReply:
        received_combined_texts.append(kwargs["message_text"])
        return AgentReply(
            text="Wa Alaikum Assalam! Python & AI fee is PKR 25,000 and weekend classes are available.",
            model="mock",
            provider="mock",
        )

    monkeypatch.setattr("app.gateway.webhooks.get_waha_client", lambda: FakeWaha())
    monkeypatch.setattr("app.agent.orchestrator.handle_student_message", fake_handle_student_message)

    chat_id = "923007778899@c.us"
    for idx, text in enumerate(["Salam", "Python course ki fee kitni hai?", "Weekend classes hain?"], start=1):
        resp = await async_client.post(
            "/webhooks/waha",
            headers=WEBHOOK_HEADERS,
            json=_waha_payload(msg_id=f"burst-{idx}", chat_id=chat_id, body=text),
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "accepted"

    # Wait for debounce window to flush
    await get_debouncer().wait_for_idle(timeout=5.0)
    await asyncio.sleep(0.05)

    assert len(received_combined_texts) == 1
    assert "Salam" in received_combined_texts[0]
    assert "Python course ki fee" in received_combined_texts[0]
    assert "Weekend classes" in received_combined_texts[0]
    assert len(sent_wa) == 1


@pytest.mark.asyncio
async def test_stop_opts_out_in_code_and_blocks_reminders(
    async_client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_data: dict,
    monkeypatch,
):
    """M9: 'STOP' opts out in code BEFORE LLM and blocks all future reminders."""
    sent_wa: list[tuple[str, str]] = []
    llm_called = False

    class FakeWaha:
        async def send_text(self, chat_id: str, text: str, **kwargs: Any) -> dict[str, Any]:
            sent_wa.append((chat_id, text))
            return {"ok": True}

    async def fail_if_llm_called(**kwargs: Any) -> AgentReply:
        nonlocal llm_called
        llm_called = True
        return AgentReply(text="Should never run")

    monkeypatch.setattr("app.gateway.webhooks.get_waha_client", lambda: FakeWaha())
    monkeypatch.setattr("app.agent.orchestrator.handle_student_message", fail_if_llm_called)

    chat_id = "923005556677@c.us"
    resp = await async_client.post(
        "/webhooks/waha",
        headers=WEBHOOK_HEADERS,
        json=_waha_payload(msg_id="optout-1", chat_id=chat_id, body="STOP"),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "opted_out"
    assert llm_called is False
    assert len(sent_wa) == 1
    assert "unsubscribed" in sent_wa[0][1].lower()

    # Verify DB opted_out_at set AND reminder job sends ZERO reminders to this contact
    async with session_factory() as db:
        contact = (
            await db.execute(select(Contact).where(Contact.wa_bsuid == chat_id))
        ).scalar_one()
        assert contact.opted_out_at is not None

        now_pkt_day = datetime(2026, 6, 15, 9, 0, tzinfo=timezone.utc)  # 14:00 PKT
        slot = DemoSlot(
            course_id=seeded_data["python_course"].id,
            starts_at=now_pkt_day + timedelta(hours=23),
            capacity=5,
            booked=1,
        )
        db.add(slot)
        await db.flush()
        db.add(
            Booking(
                slot_id=slot.id,
                contact_id=contact.id,
                attendee_name="Opted Out User",
                status="confirmed",
            )
        )
        await db.commit()

        rem_sent: list[str] = []

        async def record_reminder(c: Contact, txt: str) -> bool:
            rem_sent.append(str(c.id))
            return True

        res = await send_demo_reminders_24h(db, send_fn=record_reminder, now_utc=now_pkt_day)
        assert res["sent"] == 0
        assert res["skipped"].get("opted_out") == 1
        assert rem_sent == []


@pytest.mark.asyncio
async def test_ai_stays_completely_silent_when_conversation_status_is_human(
    async_client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_data: dict,
    monkeypatch,
):
    """M8 Done criteria: AI NEVER talks over a staff member while conversation.status == 'human'."""
    sent_wa: list[tuple[str, str]] = []
    llm_called = False

    class FakeWaha:
        async def send_text(self, chat_id: str, text: str, **kwargs: Any) -> dict[str, Any]:
            sent_wa.append((chat_id, text))
            return {"ok": True}

    async def fail_if_llm_called(**kwargs: Any) -> AgentReply:
        nonlocal llm_called
        llm_called = True
        return AgentReply(text="Should NOT reply!")

    monkeypatch.setattr("app.gateway.webhooks.get_waha_client", lambda: FakeWaha())
    monkeypatch.setattr("app.agent.orchestrator.handle_student_message", fail_if_llm_called)

    # Mark WhatsApp conversation as human-owned
    wa_conv: Conversation = seeded_data["wa_conversation"]
    wa_contact: Contact = seeded_data["verified_contact"]
    async with session_factory() as db:
        conv = await db.get(Conversation, wa_conv.id)
        assert conv is not None
        conv.status = "human"
        await db.commit()

    resp = await async_client.post(
        "/webhooks/waha",
        headers=WEBHOOK_HEADERS,
        json=_waha_payload(
            msg_id="human-silent-1",
            chat_id=wa_contact.wa_bsuid,
            body="Are you there?",
        ),
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "human_owned_silent"
    assert llm_called is False
    assert sent_wa == []

    # Same silence guarantee on Website Chat widget endpoint
    web_conv: Conversation = seeded_data["web_conversation"]
    async with session_factory() as db:
        conv = await db.get(Conversation, web_conv.id)
        assert conv is not None
        conv.status = "human"
        await db.commit()

    web_resp = await async_client.post(
        "/api/chat/message",
        json={"conversation_id": str(web_conv.id), "message": "Hello staff!"},
    )
    assert web_resp.status_code == 200
    w_data = web_resp.json()
    assert w_data["silent"] is True
    assert w_data["reply"] is None
    assert llm_called is False


@pytest.mark.asyncio
async def test_web_chat_widget_session_message_and_history(
    async_client: httpx.AsyncClient, monkeypatch
):
    """M1: Built-in Web Chat session discloses AI + human option, accepts messages, returns history."""
    async def fake_handle_student_message(**kwargs: Any) -> AgentReply:
        db: AsyncSession = kwargs["db"]
        conv_id = kwargs["conversation_id"]
        db.add(Message(conversation_id=conv_id, sender="student", body=kwargs["message_text"]))
        db.add(Message(conversation_id=conv_id, sender="ai", body="Python & AI fee is PKR 25,000."))
        await db.flush()
        return AgentReply(text="Python & AI fee is PKR 25,000.", model="mock", provider="mock")

    monkeypatch.setattr("app.agent.orchestrator.handle_student_message", fake_handle_student_message)

    # 1. Create session
    sess_resp = await async_client.post(
        "/api/chat/session",
        json={"full_name": "Sara Ali", "preferred_language": "en"},
    )
    assert sess_resp.status_code == 200
    sess = sess_resp.json()
    assert sess["is_ai"] is True
    assert "ai" in sess["welcome_message"].lower()
    assert "human" in sess["welcome_message"].lower()
    assert len(sess["quick_replies"]) >= 3
    conv_id = sess["conversation_id"]

    # 2. Send chat message
    msg_resp = await async_client.post(
        "/api/chat/message",
        json={"conversation_id": conv_id, "message": "What is the fee for Python?"},
    )
    assert msg_resp.status_code == 200
    msg_data = msg_resp.json()
    assert msg_data["silent"] is False
    assert "25,000" in (msg_data["reply"] or "")

    # 3. Fetch history
    hist_resp = await async_client.get(f"/api/chat/history/{conv_id}")
    assert hist_resp.status_code == 200
    hist = hist_resp.json()
    assert hist["conversation_id"] == conv_id
    assert len(hist["messages"]) >= 2
