"""Integration tests for the upgraded Analytics & Staff Operations Dashboard APIs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.testclient import TestClient

from app.config import get_settings
from app.db.models import Booking, Conversation, KBChunk, KBDocument, Lead, Message, Ticket
from app.db.session import get_db
from app.main import create_app


def _admin_auth() -> tuple[str, str]:
    s = get_settings()
    return (s.ADMIN_USERNAME, s.ADMIN_PASSWORD)


@pytest.mark.asyncio
async def test_dashboard_route_and_staff_me_auth(async_client: httpx.AsyncClient, monkeypatch):
    # /dashboard mirrors /staff auth contract
    anon_dash = await async_client.get("/dashboard")
    assert anon_dash.status_code == 401
    assert anon_dash.headers.get("www-authenticate", "").lower().startswith("basic")

    ok_dash = await async_client.get("/dashboard", auth=_admin_auth())
    assert ok_dash.status_code == 200
    assert "dashboard.css" in ok_dash.text
    assert "dashboard.js" in ok_dash.text

    # /api/staff/me returns role + permissions
    assert (await async_client.get("/api/staff/me")).status_code == 401
    me_resp = await async_client.get("/api/staff/me", auth=_admin_auth())
    assert me_resp.status_code == 200
    me = me_resp.json()
    assert me["role"] == "admin"
    assert me["can_write"] is True
    assert me["institute_name"]

    # Viewer gets can_write=False
    settings = get_settings()
    monkeypatch.setattr(settings, "VIEWER_PASSWORD", "viewer-secret-99")
    v_resp = await async_client.get("/api/staff/me", auth=("viewer", "viewer-secret-99"))
    assert v_resp.status_code == 200
    assert v_resp.json()["role"] == "viewer"
    assert v_resp.json()["can_write"] is False


@pytest.mark.asyncio
async def test_analytics_summary_trends_percentiles_and_queue_snapshot(
    async_client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_data: dict,
):
    wa_conv: Conversation = seeded_data["wa_conversation"]
    web_conv: Conversation = seeded_data["web_conversation"]
    contact = seeded_data["verified_contact"]
    course = seeded_data["python_course"]
    slot = seeded_data["slot_1"]

    async with session_factory() as db:
        c_wa = await db.get(Conversation, wa_conv.id)
        assert c_wa is not None
        c_wa.status = "human"
        c_wa.handoff_reason = "unknown_kb_scholarship"
        c_wa.handoff_summary = "Student asked about 50% orphan scholarship policy."

        db.add_all(
            [
                Message(conversation_id=wa_conv.id, sender="student", body="Scholarship milegi?"),
                Message(
                    conversation_id=web_conv.id,
                    sender="ai",
                    body="Fee is PKR 25,000.",
                    provider="gemini",
                    model="gemini-3.5-flash-lite",
                    input_tokens=120,
                    output_tokens=45,
                    latency_ms=420,
                ),
                Message(
                    conversation_id=web_conv.id,
                    sender="ai",
                    body="Next batch starts soon.",
                    provider="groq",
                    model="openai/gpt-oss-120b",
                    input_tokens=150,
                    output_tokens=60,
                    latency_ms=980,
                ),
                Lead(
                    contact_id=contact.id,
                    course_id=course.id,
                    stage="demo_booked",
                    score="hot",
                    source="whatsapp",
                    city="Lahore",
                ),
                Booking(
                    slot_id=slot.id,
                    contact_id=contact.id,
                    attendee_name="Ali Raza",
                    status="confirmed",
                ),
                Ticket(
                    conversation_id=wa_conv.id,
                    category="handoff:unknown_kb_scholarship",
                    summary="Student asked about 50% orphan scholarship policy.",
                    status="open",
                ),
            ]
        )
        await db.commit()

    resp = await async_client.get("/api/analytics/summary?days=7", auth=_admin_auth())
    assert resp.status_code == 200
    data = resp.json()

    assert data["period_days"] == 7
    assert len(data["timeseries"]) == 7
    assert data["channels"]["whatsapp"] == 1
    assert data["channels"]["web"] == 1

    snap = data["queue_snapshot"]
    assert snap["human_total"] == 1
    assert snap["human_waiting"] == 1
    assert snap["bot_active"] == 1
    assert snap["open_tickets"] == 1
    assert snap["hot_leads"] == 1
    assert snap["upcoming_demos"] == 1

    lp = data["quality"]["latency_percentiles"]
    assert lp["sample_size"] == 2
    assert lp["avg_ms"] == 700.0
    assert lp["max_ms"] == 980.0

    assert data["quality"]["handoff_reasons"][0]["reason"] == "unknown_kb_scholarship"
    assert data["quality"]["recent_unanswered"][0]["contact_name"] == "Ali Raza"
    assert data["breakdowns"]["leads_by_score"]["hot"] == 1
    assert data["breakdowns"]["leads_by_course"]["Python & AI Bootcamp"] == 1
    assert data["cost_tracking"]["total_cost_usd"] == 0.0

    # Activity heatmap (6 PKT slots x 7 days) & recent handoffs feed
    hm = data["activity_heatmap"]
    assert len(hm["days"]) == 7
    assert len(hm["slots"]) == 6
    assert len(hm["matrix"]) == 6
    assert hm["max"] >= 1
    assert len(data["recent_handoffs"]) == 1
    assert data["recent_handoffs"][0]["contact_name"] == "Ali Raza"


@pytest.mark.asyncio
async def test_team_queue_filters_search_needs_reply_and_detail_context(
    async_client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_data: dict,
):
    wa_conv: Conversation = seeded_data["wa_conversation"]
    contact = seeded_data["verified_contact"]
    course = seeded_data["python_course"]
    slot = seeded_data["slot_1"]

    async with session_factory() as db:
        c = await db.get(Conversation, wa_conv.id)
        assert c is not None
        c.status = "human"
        c.handoff_reason = "discount_request"
        c.handoff_summary = "Requested sibling discount for Python course"
        db.add(Message(conversation_id=wa_conv.id, sender="student", body="Sibling discount mil sakta hai?"))
        db.add(
            Lead(
                contact_id=contact.id,
                course_id=course.id,
                stage="qualified",
                score="hot",
                source="whatsapp",
            )
        )
        db.add(
            Booking(
                slot_id=slot.id,
                contact_id=contact.id,
                attendee_name="Ali Raza",
                status="confirmed",
            )
        )
        db.add(
            Ticket(
                conversation_id=wa_conv.id,
                category="handoff:discount_request",
                summary="Requested sibling discount",
                status="open",
            )
        )
        await db.commit()

    # Queue counts + needs_reply filter + search
    q_resp = await async_client.get(
        "/api/staff/conversations?needs_reply=true&q=sibling", auth=_admin_auth()
    )
    assert q_resp.status_code == 200
    q_data = q_resp.json()
    assert q_data["counts"]["human"] == 1
    assert q_data["counts"]["needs_reply"] == 1
    assert len(q_data["conversations"]) == 1
    item = q_data["conversations"][0]
    assert item["needs_reply"] is True
    assert item["lead_score"] == "hot"
    assert item["open_tickets_count"] == 1

    # Enriched conversation detail includes bookings & enrolments
    detail_resp = await async_client.get(
        f"/api/staff/conversations/{wa_conv.id}", auth=_admin_auth()
    )
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert len(detail["leads"]) == 1
    assert detail["leads"][0]["course_name"] == "Python & AI Bootcamp"
    assert len(detail["bookings"]) == 1
    assert "PKT" in detail["bookings"][0]["starts_at_pkt"]
    assert len(detail["enrolments"]) == 1
    assert detail["enrolments"][0]["student_code"] == "STU-2026-001"

    # After staff replies, needs_reply flips to False
    reply_resp = await async_client.post(
        f"/api/staff/conversations/{wa_conv.id}/reply",
        json={"message": "Yes, 10% sibling discount is available!"},
        auth=_admin_auth(),
    )
    assert reply_resp.status_code == 200
    after_resp = await async_client.get(
        "/api/staff/conversations?needs_reply=true", auth=_admin_auth()
    )
    assert after_resp.json()["counts"]["needs_reply"] == 0
    assert after_resp.json()["conversations"] == []


@pytest.mark.asyncio
async def test_ticket_lead_booking_and_kb_mutations_with_rbac(
    async_client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_data: dict,
    monkeypatch,
):
    wa_conv: Conversation = seeded_data["wa_conversation"]
    contact = seeded_data["verified_contact"]
    course = seeded_data["python_course"]
    slot = seeded_data["slot_1"]

    async with session_factory() as db:
        s_row = await db.get(type(slot), slot.id)
        assert s_row is not None
        s_row.booked = 1

        lead = Lead(
            contact_id=contact.id,
            course_id=course.id,
            stage="demo_booked",
            score="warm",
            source="whatsapp",
        )
        ticket = Ticket(
            conversation_id=wa_conv.id,
            category="handoff:unknown_kb",
            summary="Asked about weekend lab access",
            status="open",
        )
        booking = Booking(
            slot_id=slot.id,
            contact_id=contact.id,
            attendee_name="Ali Raza",
            status="confirmed",
        )
        db.add_all([lead, ticket, booking])
        await db.commit()
        lead_id, ticket_id, booking_id = str(lead.id), str(ticket.id), str(booking.id)

    # Viewer role is blocked from all write mutations (403)
    settings = get_settings()
    monkeypatch.setattr(settings, "VIEWER_PASSWORD", "viewer-pw-123")
    viewer_auth = ("viewer", "viewer-pw-123")

    assert (
        await async_client.patch(
            f"/api/staff/tickets/{ticket_id}", json={"status": "resolved"}, auth=viewer_auth
        )
    ).status_code == 403
    assert (
        await async_client.patch(
            f"/api/staff/leads/{lead_id}", json={"stage": "enrolled"}, auth=viewer_auth
        )
    ).status_code == 403
    assert (
        await async_client.patch(
            f"/api/staff/bookings/{booking_id}", json={"status": "attended"}, auth=viewer_auth
        )
    ).status_code == 403
    assert (
        await async_client.post(
            "/api/staff/kb",
            json={"title": "Lab Hours", "body": "Labs are open Sat-Sun 10am to 6pm PKT."},
            auth=viewer_auth,
        )
    ).status_code == 403

    # Admin can update ticket, lead, booking (attended -> advances lead), and publish KB article
    t_res = await async_client.patch(
        f"/api/staff/tickets/{ticket_id}", json={"status": "resolved"}, auth=_admin_auth()
    )
    assert t_res.status_code == 200
    assert t_res.json()["ticket"]["status"] == "resolved"

    b_res = await async_client.patch(
        f"/api/staff/bookings/{booking_id}", json={"status": "attended"}, auth=_admin_auth()
    )
    assert b_res.status_code == 200
    assert b_res.json()["booking"]["status"] == "attended"

    leads_res = await async_client.get("/api/staff/leads?stage=attended", auth=_admin_auth())
    assert leads_res.status_code == 200
    assert len(leads_res.json()["leads"]) == 1
    assert leads_res.json()["leads"][0]["conversation_id"] == str(wa_conv.id)

    l_res = await async_client.patch(
        f"/api/staff/leads/{lead_id}",
        json={"stage": "enrolled", "score": "hot"},
        auth=_admin_auth(),
    )
    assert l_res.status_code == 200
    assert l_res.json()["lead"]["stage"] == "enrolled"
    assert l_res.json()["lead"]["score"] == "hot"

    # Publish KB article and verify chunks are indexed
    kb_res = await async_client.post(
        "/api/staff/kb",
        json={
            "title": "Weekend Computer Lab Access",
            "body": "Enrolled students can use the Gulberg III campus computer labs on Saturday and Sunday from 10 AM to 6 PM PKT.",
            "owner": "Student Affairs",
        },
        auth=_admin_auth(),
    )
    assert kb_res.status_code == 200
    doc_id = kb_res.json()["document"]["id"]

    async with session_factory() as db:
        docs = (await db.execute(select(KBDocument))).scalars().all()
        chunks = (await db.execute(select(KBChunk))).scalars().all()
        assert any(str(d.id) == doc_id for d in docs)
        assert len(chunks) >= 1

    kb_list = await async_client.get("/api/staff/kb", auth=_admin_auth())
    assert kb_list.status_code == 200
    assert any(d["id"] == doc_id for d in kb_list.json()["documents"])


def test_staff_websocket_rejects_unauthenticated_and_accepts_basic_auth():
    import base64

    app = create_app()
    client = TestClient(app)

    # Unauthenticated WS must be rejected
    with pytest.raises(Exception):
        with client.websocket_connect("/api/staff/ws"):
            pass

    # Authenticated WS receives connected frame and responds to ping
    user, pw = _admin_auth()
    token = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
    with client.websocket_connect(
        "/api/staff/ws", headers={"Authorization": f"Basic {token}"}
    ) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "connected"
        assert hello["role"] == "admin"
        ws.send_text("ping")
        assert ws.receive_json() == {"type": "pong"}


@pytest.mark.asyncio
async def test_public_demo_chat_config_embed_and_handoff_endpoint(
    async_client: httpx.AsyncClient, seeded_data: dict
):
    # 1. Public config endpoint requires no auth and returns theme + endpoints
    cfg_resp = await async_client.get("/api/chat/config")
    assert cfg_resp.status_code == 200
    cfg = cfg_resp.json()
    assert cfg["online"] is True
    assert cfg["theme"]["lime"] == "#b8e36a"
    assert cfg["endpoints"]["handoff"] == "/api/chat/handoff"

    # 2. Frameless embed page serves cleanly
    embed_resp = await async_client.get("/embed/chat")
    assert embed_resp.status_code == 200
    assert "/api/chat/handoff" in embed_resp.text

    # 3. Direct handoff works on a web session
    sess = (await async_client.post("/api/chat/session", json={"source": "icl-demo"})).json()
    conv_id = sess["conversation_id"]
    ho = await async_client.post(
        "/api/chat/handoff",
        json={"conversation_id": conv_id, "reason": "demo_button", "summary": "Visitor clicked Talk to Team"},
    )
    assert ho.status_code == 200
    ho_data = ho.json()
    assert ho_data["status"] == "human"
    assert ho_data["ticket_id"]

    # 4. Direct handoff must reject WhatsApp conversation IDs (404)
    wa_id = str(seeded_data["wa_conversation"].id)
    bad = await async_client.post("/api/chat/handoff", json={"conversation_id": wa_id})
    assert bad.status_code == 404
