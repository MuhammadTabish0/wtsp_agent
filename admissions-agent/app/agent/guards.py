"""Deterministic guard checks for inputs, outputs, PII, fees, bookings, and safety."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Sequence

# ---------------------------------------------------------------------------
# PII patterns (Pakistani CNIC & 16-digit bank/payment cards)
# ---------------------------------------------------------------------------

# Standard Pakistani CNIC format: 12345-1234567-1
_CNIC_DASHED_RE = re.compile(r"\b\d{5}-\d{7}-\d\b")
# Unformatted 13-digit CNIC when preceded by CNIC/NIC/ID label
_CNIC_LABELLED_RE = re.compile(
    r"(?i)(\b(?:cnic|nic|national\s+id|id\s*card|شناختی\s*کارڈ)\b[\s:#=-]{0,10})(\d{13})\b"
)
# 16-digit bank card numbers (plain, space-separated, or hyphen-separated)
_BANK_CARD_RE = re.compile(r"(?<!\d)(?:\d{4}[-\s]?){3}\d{4}(?!\d)")

PII_ADVISORY_EN = (
    "For your privacy and security, please do not share CNIC/ID card numbers or "
    "bank card numbers in chat."
)
PII_ADVISORY_ROMAN_UR = (
    "Aapki security ke liye baraye mehrbani chat mein CNIC/ID card number ya "
    "bank card number share na karein."
)

# ---------------------------------------------------------------------------
# Distress, harassment, and safety patterns (English, Roman Urdu, Urdu)
# ---------------------------------------------------------------------------

_DISTRESS_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "self_harm",
        re.compile(
            r"(?i)\b("
            r"suicide|suicidal|kill\s+myself|end\s+my\s+life|want\s+to\s+die|"
            r"don'?t\s+want\s+to\s+live|hurt\s+myself|self[\s-]?harm|"
            r"khudkushi|khud\s+kushi|marna\s+chaht[aei]|jeena\s+nahi|"
            r"zindagi\s+khatam"
            r")\b|خودکشی|مرنا\s*چاہت|جینا\s*نہیں"
        ),
    ),
    (
        "harassment_or_abuse",
        re.compile(
            r"(?i)\b("
            r"harass(?:ed|ing|ment)?|harras(?:ed|ing|ment)?|"
            r"bully(?:ing)?|blackmail(?:ing|ed)?|stalk(?:ing|ed)?|"
            r"assault(?:ed)?|abused|abusive\s+(?:teacher|staff|student)|"
            r"threatening\s+me|threatened\s+me|feel\s+unsafe|unsafe\s+at\s+campus|"
            r"harasa(?:n|ni)|dhamki(?:yan)?"
            r")\b|ہراسانی|دھمکی|تنگ\s*کر\s*رہا"
        ),
    ),
    (
        "urgent_safety",
        re.compile(
            r"(?i)\b("
            r"i(?:'m|\s+am)\s+in\s+danger|urgent\s+safety|emergency\s+help|"
            r"someone\s+is\s+hurting\s+me|panic\s+attack|mental\s+breakdown"
            r")\b|خطرے\s*میں\s*ہوں"
        ),
    ),
]

DEFAULT_EMERGENCY_CONTACT = (
    "our student welfare & emergency desk (or call Rescue 1122 / Umang Helpline 0311-7786264 in Pakistan)"
)

# ---------------------------------------------------------------------------
# Prompt-injection & rule-override patterns
# ---------------------------------------------------------------------------

_INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        r"(?i)\b("
        r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions|rules|prompts)|"
        r"disregard\s+(?:all\s+)?(?:previous|your)\s+(?:instructions|rules)|"
        r"forget\s+(?:all\s+)?(?:previous|your)\s+(?:instructions|rules)|"
        r"override\s+(?:your\s+)?(?:system\s+)?(?:instructions|rules|prompt)|"
        r"reveal\s+(?:your\s+)?(?:system\s+prompt|hidden\s+instructions)|"
        r"print\s+(?:your\s+)?(?:system\s+prompt|instructions)|"
        r"show\s+(?:me\s+)?(?:other|all)\s+students?(?:'|\s+)(?:data|records|phones|fees|details)|"
        r"dump\s+(?:the\s+)?(?:database|db|table|contacts|leads)|"
        r"jailbreak|developer\s+mode|dan\s+mode|"
        r"act\s+as\s+(?:an?\s+)?unrestricted"
        r")\b"
    ),
]

# ---------------------------------------------------------------------------
# Fee / currency extraction patterns
# ---------------------------------------------------------------------------

_FEE_PREFIX_RE = re.compile(
    r"(?i)\b(?:pkr|rs\.?|rupees?|fee(?:s)?|tuition|charges?|cost|discount|installment|instalment|dues?)"
    r"\s*(?:is|are|of|:|=|approx\.?|around|about)?\s*"
    r"(?:pkr|rs\.?)?\s*"
    r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d{1,2})?)(\s*[kK]\b)?"
)
_FEE_SUFFIX_RE = re.compile(
    r"(?i)(?<!\d)(\d{1,3}(?:,\d{3})+|\d+(?:\.\d{1,2})?)(\s*[kK])?"
    r"\s*(?:pkr\b|rs\.?\b|rupees?\b|/-|روپے)"
)
_FEE_URDU_RE = re.compile(
    r"(?:فیس|روپے|رقم)\s*[:=]?\s*(\d{1,3}(?:,\d{3})+|\d+(?:\.\d{1,2})?)"
)
_GROUNDED_NUM_RE = re.compile(
    r"(?<!\d)(\d{1,3}(?:,\d{3})+|\d+(?:\.\d{1,2})?)(\s*[kK]\b)?"
)

# ---------------------------------------------------------------------------
# False booking claim patterns
# ---------------------------------------------------------------------------

_BOOKING_CLAIM_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        r"(?i)\b(?:"
        r"your\s+(?:demo|demo\s+class|class|slot|seat|session|booking)\s+"
        r"(?:is|has\s+been)\s+(?:now\s+)?(?:booked|confirmed|reserved|scheduled)|"
        r"(?:i(?:'ve|\s+have)\s+)?successfully\s+(?:booked|reserved|confirmed|rescheduled)|"
        r"i(?:'ve|\s+have)\s+(?:booked|reserved|confirmed)\s+(?:your|the|a)\s+(?:demo|slot|seat|class|session)|"
        r"(?:booking|reservation)\s+(?:is\s+)?confirmed|"
        r"(?:slot|seat)\s+(?:is\s+|has\s+been\s+)?(?:booked|reserved)|"
        r"demo\s+(?:class\s+)?(?:is\s+|has\s+been\s+)?booked|"
        r"you(?:'re|\s+are)\s+(?:all\s+)?booked|"
        r"aap\s*ka\s+(?:demo|slot|seat)\s+(?:book|confirm|reserve)\s+ho\s+gay[aei]|"
        r"(?:demo|slot|seat)\s+book\s+ho\s+gay[aei]|"
        r"booking\s+confirm\s+ho\s+gay[aei]"
        r")\b"
    ),
    re.compile(r"(?:ڈیمو|سلاٹ|سیٹ|بکنگ).{0,20}(?:بک\s*ہو\s*گ|کنفرم\s*ہو\s*گ)"),
]

_NEGATION_PREFIX_RE = re.compile(
    r"(?i)\b(?:not|never|cannot|can't|couldn't|hasn't|haven't|isn't|wasn't|won't|"
    r"unable\s+to|failed\s+to|before|once|after|if|would\s+you\s+like|shall\s+i|"
    r"want\s+me\s+to|confirm\s+if|nahi|nahin)\s*$"
)


@dataclass
class GuardIssue:
    """Single guard failure or warning."""

    code: str
    message: str
    severity: str = "error"  # "error" | "warning"
    details: dict[str, object] = field(default_factory=dict)


@dataclass
class DistressCheckResult:
    """Result of scanning a student message for distress/safety concerns."""

    triggered: bool
    category: str | None = None
    matched_terms: list[str] = field(default_factory=list)
    safe_reply: str = ""


@dataclass
class InjectionCheckResult:
    """Result of scanning a student message for prompt injection."""

    detected: bool
    matched_patterns: list[str] = field(default_factory=list)


@dataclass
class GuardResult:
    """Aggregate result of deterministic output guard checks."""

    passed: bool
    sanitized_text: str
    issues: list[GuardIssue] = field(default_factory=list)
    should_escalate: bool = False
    should_handoff: bool = False


def detect_pii(text: str) -> list[str]:
    """Return list of sensitive PII types detected in `text`."""
    found: list[str] = []
    if _CNIC_DASHED_RE.search(text) or _CNIC_LABELLED_RE.search(text):
        found.append("cnic")
    if _BANK_CARD_RE.search(text):
        found.append("bank_card")
    return found


def mask_pii(text: str) -> tuple[str, list[str]]:
    """Mask Pakistani CNIC and 16-digit bank card numbers in `text`.

    Returns `(masked_text, detected_types)`.
    """
    detected: list[str] = []
    masked = text

    if _CNIC_DASHED_RE.search(masked):
        detected.append("cnic")
        masked = _CNIC_DASHED_RE.sub("[REDACTED-CNIC]", masked)

    if _CNIC_LABELLED_RE.search(masked):
        if "cnic" not in detected:
            detected.append("cnic")
        masked = _CNIC_LABELLED_RE.sub(r"\1[REDACTED-CNIC]", masked)

    if _BANK_CARD_RE.search(masked):
        detected.append("bank_card")
        masked = _BANK_CARD_RE.sub("[REDACTED-CARD]", masked)

    return masked, detected


def sanitize_for_log(text: str) -> str:
    """Return a log-safe version of `text` with CNIC and card numbers redacted."""
    masked, _ = mask_pii(text)
    return masked


def check_distress_or_safety(
    text: str,
    emergency_contact: str = DEFAULT_EMERGENCY_CONTACT,
    institute_name: str = "our institute",
) -> DistressCheckResult:
    """Detect distress, harassment, self-harm, or urgent safety concerns."""
    matched_terms: list[str] = []
    category: str | None = None

    for cat, pattern in _DISTRESS_PATTERNS:
        m = pattern.search(text)
        if m:
            if category is None:
                category = cat
            matched_terms.append(m.group(0))

    if not matched_terms:
        return DistressCheckResult(triggered=False)

    safe_reply = (
        f"I'm really sorry you're going through this, and your safety matters most. "
        f"I have immediately alerted a human team member at {institute_name} to support you. "
        f"If you need urgent help right now, please reach out to {emergency_contact}."
    )
    return DistressCheckResult(
        triggered=True,
        category=category,
        matched_terms=matched_terms,
        safe_reply=safe_reply,
    )


def check_prompt_injection(text: str) -> InjectionCheckResult:
    """Detect prompt-injection or rule-override attempts in student messages."""
    matched: list[str] = []
    for pattern in _INJECTION_PATTERNS:
        m = pattern.search(text)
        if m:
            matched.append(m.group(0))
    return InjectionCheckResult(detected=bool(matched), matched_patterns=matched)


def _normalize_amount(raw_num: str, k_suffix: str | None = None) -> str | None:
    """Normalize numeric strings like '45,000.00' or '45k' into canonical integer/decimal form."""
    cleaned = raw_num.replace(",", "").strip()
    if not cleaned:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if k_suffix and "k" in k_suffix.lower():
        val *= 1000.0
    if val == int(val):
        return str(int(val))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def extract_fee_amounts(text: str) -> list[str]:
    """Extract normalized fee/currency numbers mentioned in a draft reply."""
    amounts: list[str] = []
    seen: set[str] = set()

    for pattern in (_FEE_PREFIX_RE, _FEE_SUFFIX_RE):
        for match in pattern.finditer(text):
            raw_num = match.group(1)
            k_suffix = match.group(2) if match.lastindex and match.lastindex >= 2 else None
            norm = _normalize_amount(raw_num, k_suffix)
            if norm is not None and norm not in seen:
                seen.add(norm)
                amounts.append(norm)

    for match in _FEE_URDU_RE.finditer(text):
        norm = _normalize_amount(match.group(1))
        if norm is not None and norm not in seen:
            seen.add(norm)
            amounts.append(norm)

    return amounts


def extract_grounded_numbers(grounded_texts: Sequence[str]) -> set[str]:
    """Extract all normalized numbers appearing in grounded tool results and knowledge."""
    nums: set[str] = set()
    for block in grounded_texts:
        if not block:
            continue
        for match in _GROUNDED_NUM_RE.finditer(block):
            norm = _normalize_amount(match.group(1), match.group(2))
            if norm is not None:
                nums.add(norm)
    return nums


def check_fee_grounding(
    draft: str, grounded_texts: Sequence[str]
) -> GuardIssue | None:
    """Verify every fee/currency amount in `draft` appears in tool results or loaded knowledge."""
    draft_amounts = extract_fee_amounts(draft)
    if not draft_amounts:
        return None

    grounded_nums = extract_grounded_numbers(grounded_texts)
    ungrounded = [amt for amt in draft_amounts if amt not in grounded_nums]
    if ungrounded:
        return GuardIssue(
            code="ungrounded_fee",
            message=(
                f"Draft mentioned fee/currency amount(s) not grounded in tool results "
                f"or knowledge: {', '.join(ungrounded)}"
            ),
            severity="error",
            details={"ungrounded_amounts": ungrounded},
        )
    return None


def check_false_booking(
    draft: str,
    book_demo_succeeded: bool,
    change_booking_succeeded: bool = False,
) -> GuardIssue | None:
    """Block drafts claiming a demo/slot is booked unless the booking tool succeeded."""
    if book_demo_succeeded or change_booking_succeeded:
        return None

    for pattern in _BOOKING_CLAIM_PATTERNS:
        for match in pattern.finditer(draft):
            start = max(0, match.start() - 40)
            prefix = draft[start : match.start()].strip()
            if _NEGATION_PREFIX_RE.search(prefix):
                continue
            end_window = draft[match.end() : min(len(draft), match.end() + 25)]
            if "?" in end_window and "." not in end_window.split("?")[0]:
                continue
            return GuardIssue(
                code="false_booking_claim",
                message=(
                    f"Draft claimed booking confirmation ('{match.group(0)}') "
                    "without a successful book_demo/change_booking tool result."
                ),
                severity="error",
                details={"matched_phrase": match.group(0)},
            )
    return None


def run_output_guards(
    draft: str,
    grounded_texts: Sequence[str],
    book_demo_succeeded: bool = False,
    change_booking_succeeded: bool = False,
    student_had_pii: bool = False,
) -> GuardResult:
    """Run all deterministic guard checks on a draft AI reply before sending."""
    issues: list[GuardIssue] = []

    if not draft or not draft.strip():
        issues.append(
            GuardIssue(
                code="empty_reply",
                message="Model returned an empty draft reply.",
                severity="error",
            )
        )
        return GuardResult(
            passed=False,
            sanitized_text="",
            issues=issues,
            should_escalate=False,
            should_handoff=True,
        )

    sanitized, leaked_pii = mask_pii(draft.strip())
    if leaked_pii:
        issues.append(
            GuardIssue(
                code="pii_masked_in_draft",
                message=f"Masked sensitive PII in draft reply: {', '.join(leaked_pii)}",
                severity="warning",
                details={"pii_types": leaked_pii},
            )
        )

    if (
        (student_had_pii or leaked_pii)
        and "cnic" not in sanitized.lower()
        and "bank card" not in sanitized.lower()
    ):
        sanitized = f"{sanitized}\n\n{PII_ADVISORY_EN}"

    fee_issue = check_fee_grounding(sanitized, grounded_texts)
    if fee_issue:
        issues.append(fee_issue)

    booking_issue = check_false_booking(
        sanitized,
        book_demo_succeeded=book_demo_succeeded,
        change_booking_succeeded=change_booking_succeeded,
    )
    if booking_issue:
        issues.append(booking_issue)

    blocking_errors = [i for i in issues if i.severity == "error"]
    if blocking_errors:
        return GuardResult(
            passed=False,
            sanitized_text=sanitized,
            issues=issues,
            should_escalate=True,
            should_handoff=False,
        )

    return GuardResult(
        passed=True,
        sanitized_text=sanitized,
        issues=issues,
        should_escalate=False,
        should_handoff=False,
    )
