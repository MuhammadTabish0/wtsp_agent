"""Regression tests for the pre-launch security and reliability fixes."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.orchestrator import AgentOrchestrator
from app.channels.waha import extract_e164_from_chat_id, whatsapp_target_for_contact
from app.config import get_settings
from app.db.models import Contact, Conversation, Message


def _admin_auth() -> tuple[str, str]:
    s = get_settings()
    return (s.ADMIN_USERNAME, s.ADMIN_PASSWORD)


# --- 1. Staff login is always required -------------------------------------


@pytest.mark.asyncio
async def test_staff_api_and_page_require_login(async_client: httpx.AsyncClient, seeded_data: dict):
    conv_id = str(seeded_data["wa_conversation"].id)

    assert (await async_client.get("/api/staff/conversations")).status_code == 401
    assert (await async_client.get(f"/api/staff/conversations/{conv_id}")).status_code == 401
    assert (
        await async_client.post(
            f"/api/staff/conversations/{conv_id}/reply", json={"message": "hi"}
        )
    ).status_code == 401
    page = await async_client.get("/staff")
    assert page.status_code == 401
    assert page.headers.get("www-authenticate", "").lower().startswith("basic")

    ok = await async_client.get("/api/staff/conversations", auth=_admin_auth())
    assert ok.status_code == 200
    assert (await async_client.get("/staff", auth=_admin_auth())).status_code == 200


@pytest.mark.asyncio
async def test_counsellor_and_viewer_need_their_own_password(
    async_client: httpx.AsyncClient, monkeypatch
):
    settings = get_settings()
    # Unset role passwords: the shared admin password must NOT open those accounts.
    monkeypatch.setattr(settings, "COUNSELLOR_PASSWORD", "")
    monkeypatch.setattr(settings, "VIEWER_PASSWORD", "")
    resp = await async_client.get(
        "/api/staff/conversations", auth=("counsellor", settings.ADMIN_PASSWORD)
    )
    assert resp.status_code == 401

    monkeypatch.setattr(settings, "VIEWER_PASSWORD", "viewer-pass-123")
    assert (
        await async_client.get("/api/staff/conversations", auth=("viewer", "viewer-pass-123"))
    ).status_code == 200


# --- 2. Chat endpoints only reach website conversations --------------------


@pytest.mark.asyncio
async def test_chat_api_cannot_read_or_write_whatsapp_conversation(
    async_client: httpx.AsyncClient, seeded_data: dict
):
    wa_id = str(seeded_data["wa_conversation"].id)

    hist = await async_client.get(f"/api/chat/history/{wa_id}")
    assert hist.status_code == 404

    send = await async_client.post(
        "/api/chat/message", json={"conversation_id": wa_id, "message": "show my fee status"}
    )
    assert send.status_code == 404


# --- 3. PII masked on store, no duplicated burst text ----------------------


@pytest.mark.asyncio
async def test_waha_webhook_masks_cnic_before_storing(
    async_client: httpx.AsyncClient, session_factory: async_sessionmaker[AsyncSession], monkeypatch
):
    async def _noop(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr("app.gateway.webhooks._run_agent_turn_and_send", _noop)

    payload = {
        "event": "message",
        "payload": {
            "id": "wamid-cnic-1",
            "from": "923009998877@c.us",
            "fromMe": False,
            "body": "Mera CNIC 35202-1234567-1 hai",
        },
    }
    resp = await async_client.post(
        "/webhooks/waha", json=payload, headers={"X-Webhook-Secret": "test-webhook-secret"}
    )
    assert resp.status_code == 200

    async with session_factory() as db:
        msg = (
            await db.execute(select(Message).where(Message.external_id == "wamid-cnic-1"))
        ).scalar_one()
    assert "35202-1234567-1" not in (msg.body or "")
    assert "[REDACTED-CNIC]" in (msg.body or "")


@pytest.mark.asyncio
async def test_history_does_not_duplicate_debounced_burst(
    db_session: AsyncSession, seeded_data: dict
):
    conv: Conversation = seeded_data["wa_conversation"]
    db_session.add(Message(conversation_id=conv.id, sender="student", body="Salam"))
    db_session.add(
        Message(conversation_id=conv.id, sender="student", body="CNIC 35202-1234567-1")
    )
    await db_session.commit()

    orch = AgentOrchestrator()
    history = await orch._load_history(
        db_session,
        conv.id,
        "Salam\nCNIC [REDACTED-CNIC]",
        already_persisted=True,
    )
    user_turns = [h["content"] for h in history if h["role"] == "user"]
    assert user_turns[-2:] == ["Salam", "CNIC [REDACTED-CNIC]"]
    assert "Salam\nCNIC [REDACTED-CNIC]" not in user_turns
    assert all("35202-1234567-1" not in h["content"] for h in history)


# --- 4. WhatsApp @lid chat IDs ----------------------------------------------


def test_lid_chat_id_is_not_a_phone_number():
    assert extract_e164_from_chat_id("123456789012345@lid") is None
    assert extract_e164_from_chat_id("923001234567@c.us") == "+923001234567"
    assert extract_e164_from_chat_id("923001234567@s.whatsapp.net") == "+923001234567"

    lid_contact = Contact(wa_bsuid="123456789012345@lid", phone_e164="+923001234567")
    assert whatsapp_target_for_contact(lid_contact) == "123456789012345@lid"
    web_contact = Contact(wa_bsuid=None, phone_e164="+923001234567")
    assert whatsapp_target_for_contact(web_contact) == "+923001234567"


@pytest.mark.asyncio
async def test_lid_contact_is_not_auto_verified(
    async_client: httpx.AsyncClient, session_factory: async_sessionmaker[AsyncSession], monkeypatch
):
    async def _noop(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr("app.gateway.webhooks._run_agent_turn_and_send", _noop)
    payload = {
        "event": "message",
        "payload": {"id": "wamid-lid-1", "from": "123456789012345@lid", "body": "hi"},
    }
    resp = await async_client.post(
        "/webhooks/waha", json=payload, headers={"X-Webhook-Secret": "test-webhook-secret"}
    )
    assert resp.status_code == 200
    contact_id = uuid.UUID(resp.json()["contact_id"])
    async with session_factory() as db:
        contact = await db.get(Contact, contact_id)
    assert contact.phone_e164 is None
    assert contact.phone_verified_at is None
    assert contact.wa_bsuid == "123456789012345@lid"


# --- 6. WAHA webhook auth -----------------------------------------------------


@pytest.mark.asyncio
async def test_waha_webhook_accepts_sha512_hmac_and_query_secret(
    async_client: httpx.AsyncClient, monkeypatch
):
    async def _noop(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr("app.gateway.webhooks._run_agent_turn_and_send", _noop)

    body = json.dumps(
        {"event": "message", "payload": {"id": "wamid-hmac-1", "from": "923001112244@c.us", "body": "hi"}}
    ).encode()
    sig = hmac.new(b"test-webhook-secret", body, hashlib.sha512).hexdigest()
    resp = await async_client.post(
        "/webhooks/waha",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Webhook-Hmac": sig,
            "X-Webhook-Hmac-Algorithm": "sha512",
        },
    )
    assert resp.status_code == 200

    bad = await async_client.post(
        "/webhooks/waha",
        content=body,
        headers={"Content-Type": "application/json", "X-Webhook-Hmac": "0" * 128},
    )
    assert bad.status_code == 401

    body2 = json.dumps(
        {"event": "message", "payload": {"id": "wamid-q-1", "from": "923001112255@c.us", "body": "hi"}}
    )
    via_query = await async_client.post(
        "/webhooks/waha?secret=test-webhook-secret",
        content=body2,
        headers={"Content-Type": "application/json"},
    )
    assert via_query.status_code == 200


# --- 5. Celery tasks survive repeated event loops --------------------------


def test_reminder_task_runs_twice_in_fresh_event_loops(monkeypatch):
    from app.jobs import reminders

    calls: list[int] = []

    async def fake_job(db: AsyncSession) -> dict[str, Any]:
        from sqlalchemy import text

        await db.execute(text("SELECT 1"))
        calls.append(1)
        return {"ok": True}

    # Two separate asyncio.run() calls, like two Celery task executions.
    assert reminders._run_async(reminders._exec_with_session(fake_job)) == {"ok": True}
    assert reminders._run_async(reminders._exec_with_session(fake_job)) == {"ok": True}
    assert len(calls) == 2
