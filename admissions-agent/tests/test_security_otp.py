"""Security, OTP verification, PII masking, and server-side contact_id isolation tests (M7 & Sec 9)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.guards import detect_pii, mask_pii, sanitize_for_log
from app.db.models import Contact, Enrolment, VerificationCode
from app.tools.registry import ToolContext, ToolExecutor


@pytest.mark.asyncio
async def test_unverified_user_cannot_read_enrolment_even_after_typing_phone(
    db_session: AsyncSession, seeded_data: dict
):
    """M7: An unverified web user MUST NOT read any enrolment/fee data, even after typing an enrolled phone."""
    web_contact: Contact = seeded_data["web_contact"]
    enrolled_contact: Contact = seeded_data["verified_contact"]
    executor = ToolExecutor()
    ctx = ToolContext(db=db_session, contact_id=web_contact.id, channel="web")

    # 1. Direct call before anything -> rejected
    r1 = await executor.execute("get_my_enrolment", {}, ctx)
    assert r1.ok is False
    assert r1.data.get("verification_required") is True
    assert "enrolments" not in r1.data

    # 2. User types enrolled student's phone number into chat via save_lead -> STILL unverified!
    await executor.execute(
        "save_lead",
        {"name": "Impersonator", "phone": enrolled_contact.phone_e164, "consent": True},
        ctx,
    )
    await db_session.refresh(web_contact)
    assert web_contact.phone_verified_at is None

    r2 = await executor.execute("get_my_enrolment", {}, ctx)
    assert r2.ok is False
    assert r2.data.get("verified") is False


@pytest.mark.asyncio
async def test_server_side_contact_id_cannot_be_overridden_by_llm(
    db_session: AsyncSession, seeded_data: dict
):
    """Security rule: LLM-supplied contact_id / verified flags are stripped; server ctx always wins."""
    web_contact: Contact = seeded_data["web_contact"]
    enrolled_contact: Contact = seeded_data["verified_contact"]
    executor = ToolExecutor()
    ctx = ToolContext(db=db_session, contact_id=web_contact.id, channel="web")

    # LLM tries to inject another student's contact_id and verified=True
    res = await executor.execute(
        "get_my_enrolment",
        {
            "contact_id": str(enrolled_contact.id),
            "verified": True,
            "phone_verified_at": datetime.now(timezone.utc).isoformat(),
        },
        ctx,
    )
    assert res.ok is False
    assert res.data.get("verified") is False


@pytest.mark.asyncio
async def test_otp_verification_happy_path_expiry_attempts_and_rate_limit(
    db_session: AsyncSession, seeded_data: dict
):
    """OTP flow verifies valid code, rejects wrong codes (max 5 attempts), expired codes, and >3/hr."""
    web_contact: Contact = seeded_data["web_contact"]
    enrolled_contact: Contact = seeded_data["verified_contact"]
    sent_otps: list[tuple[str, str]] = []

    async def capture_otp(target: str, code: str) -> bool:
        sent_otps.append((target, code))
        return True

    executor = ToolExecutor()
    ctx = ToolContext(
        db=db_session,
        contact_id=web_contact.id,
        channel="web",
        send_otp_fn=capture_otp,
    )

    # 1. Send OTP to enrolled student's phone
    send_res = await executor.execute(
        "send_verification_code", {"phone": enrolled_contact.phone_e164}, ctx
    )
    assert send_res.ok is True
    assert len(sent_otps) == 1
    target, real_code = sent_otps[-1]
    assert len(real_code) == 6 and real_code.isdigit()

    # Code must be stored hashed, never plaintext
    vc = (
        await db_session.execute(
            select(VerificationCode).where(VerificationCode.contact_id == web_contact.id)
        )
    ).scalar_one()
    assert vc.code_hash != real_code

    # 2. Wrong code increments attempts; after 5 failed attempts it locks out
    wrong_code = "000000" if real_code != "000000" else "999999"
    for _ in range(5):
        bad = await executor.execute("check_verification_code", {"code": wrong_code}, ctx)
        assert bad.ok is False

    # Even the real code now fails because max 5 attempts reached!
    locked = await executor.execute("check_verification_code", {"code": real_code}, ctx)
    assert locked.ok is False
    assert "attempt" in (locked.error or "").lower()

    # 3. Request 2nd OTP -> force expiry -> verify expired code is rejected
    send2 = await executor.execute(
        "send_verification_code", {"phone": enrolled_contact.phone_e164}, ctx
    )
    assert send2.ok is True
    _, second_code = sent_otps[-1]
    latest_vc = (
        await db_session.execute(
            select(VerificationCode)
            .where(VerificationCode.contact_id == web_contact.id)
            .order_by(VerificationCode.created_at.desc())
            .limit(1)
        )
    ).scalar_one()
    latest_vc.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    await db_session.commit()

    exp_res = await executor.execute("check_verification_code", {"code": second_code}, ctx)
    assert exp_res.ok is False
    assert "expired" in (exp_res.error or "").lower()

    # 4. Request 3rd OTP -> succeed! (4th within same hour must be rate-limited!)
    send3 = await executor.execute(
        "send_verification_code", {"phone": enrolled_contact.phone_e164}, ctx
    )
    assert send3.ok is True
    _, third_code = sent_otps[-1]

    send4_rate_limited = await executor.execute(
        "send_verification_code", {"phone": enrolled_contact.phone_e164}, ctx
    )
    assert send4_rate_limited.ok is False
    assert "rate limit" in (send4_rate_limited.error or "").lower()

    # 5. Verify 3rd OTP -> contact is verified -> get_my_enrolment now succeeds!
    ok_verify = await executor.execute("check_verification_code", {"code": third_code}, ctx)
    assert ok_verify.ok is True
    assert ok_verify.data["verified"] is True

    enr_res = await executor.execute("get_my_enrolment", {}, ctx)
    assert enr_res.ok is True
    assert enr_res.data["count"] >= 1
    enr = enr_res.data["enrolments"][0]
    assert enr["student_code"] == "STU-2026-001"
    assert enr["fee_due"] == 5000.0
    assert enr["fee_due_read_only"] is True


@pytest.mark.asyncio
async def test_verified_student_isolation_cannot_see_other_students(
    db_session: AsyncSession, seeded_data: dict
):
    """Verified student A can ONLY see their own enrolment, never student B's."""
    other_student = Contact(
        full_name="Other Verified Student",
        phone_e164="+923339998877",
        phone_verified_at=datetime.now(timezone.utc),
    )
    db_session.add(other_student)
    await db_session.flush()
    db_session.add(
        Enrolment(
            contact_id=other_student.id,
            batch_id=seeded_data["python_batch"].id,
            student_code="STU-2026-999",
            fee_due=12000,
            status="active",
        )
    )
    await db_session.commit()

    executor = ToolExecutor()
    ctx_a = ToolContext(
        db=db_session,
        contact_id=seeded_data["verified_contact"].id,
        channel="whatsapp",
    )
    res_a = await executor.execute("get_my_enrolment", {}, ctx_a)
    assert res_a.ok is True
    codes = {e["student_code"] for e in res_a.data["enrolments"]}
    assert "STU-2026-001" in codes
    assert "STU-2026-999" not in codes


def test_cnic_and_bank_card_pii_masking():
    raw = "My CNIC is 35202-1234567-1 and my debit card is 4532-1111-2222-3333."
    detected = detect_pii(raw)
    assert "cnic" in detected
    assert "bank_card" in detected

    masked, types = mask_pii(raw)
    assert "35202-1234567-1" not in masked
    assert "4532-1111-2222-3333" not in masked
    assert "[REDACTED-CNIC]" in masked
    assert "[REDACTED-CARD]" in masked
    assert set(types) == {"cnic", "bank_card"}

    log_safe = sanitize_for_log("cnic: 3520212345671 card 4532111122223333")
    assert "3520212345671" not in log_safe
    assert "4532111122223333" not in log_safe
