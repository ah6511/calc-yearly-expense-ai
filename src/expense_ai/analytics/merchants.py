"""Merchant normalization, payment-rail parsing, and PII redaction for analytics."""

import re
import statistics
from collections import Counter, defaultdict
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from expense_ai.models import CategorizedTransaction
from expense_ai.pdf import redact_account_ids

REDACTED_ID = "[REDACTED_ID]"

_CHECK_WORD_RE = re.compile(r"\bcheck\b", re.IGNORECASE)
_ZELLE_WORD_RE = re.compile(r"\bzelle\b", re.IGNORECASE)
_ACH_MARKER_RE = re.compile(
    r"\b(?:ppd\s+id|web\s+id|ccd\s+id|tel\s+id|ach|autopay|electronic)\b", re.IGNORECASE
)
_CARD_MARKER_RE = re.compile(r"\b(?:card|debit|pos)\b", re.IGNORECASE)
_ACH_LABEL_VALUE_RE = re.compile(
    r"(?i)\b((?:ppd|web|ccd|tel|trace|conf(?:irmation)?|ref(?:erence)?|indn|co|orig|trn|eed|sec)"
    r"(?:\s*(?:id|no\.?|#|name))?\s*[:#]\s*)([^\s,;]+)"
)
_ORIG_CO_NAME_RE = re.compile(
    r"(?i)\borig\s+co\s+name\s*:\s*([^:]+?)(?=\s+(?:co\s+entry|orig\s+id|sec|trace|ind|trn|eed)\b|$)"
)
_MASKED_TOKEN_RE = re.compile(r"(?i)(?:[x*•]{2,}[\dA-Z]{2,}|\bcard\s+\d{4}\b|\bacct\s*#?\s*\d{4,}\b)")
_SIX_PLUS_DIGITS_RE = re.compile(r"(?<!\d)\d{6,}(?!\d)")
_FOUR_PLUS_DIGITS_RE = re.compile(r"(?<!\d)\d{4,}(?!\d)")
_MMDD_DATE_RE = re.compile(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b")
_TRAILING_METADATA_RE = re.compile(
    r"(?i)\s+(?:ppd|web|ccd|tel|trace|conf(?:irmation)?|ref(?:erence)?|indn|co\s+id|orig\s+id|sec|eed|trn)\b.*$"
)
_CHECK_PAYMENT_RE = re.compile(r"(?i)\bcheck\b\s*(?:#|no\.?|num\.?)?\s*\d*")
_ATM_RE = re.compile(r"(?i)\b(?:non-chase\s+)?atm\b")
_ZELLE_RE = re.compile(r"(?i)\bzelle\s+payment\s+to\b")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_MULTI_SPACE_RE = re.compile(r"\s+")


class PaymentRail(StrEnum):
    """Normalized payment rail inferred from transaction description/section."""

    ACH = "ach"
    ZELLE = "zelle"
    CARD = "card"
    CHECK = "check"
    ATM = "atm"
    OTHER = "other"


class NormalizedMerchant(BaseModel):
    """Canonical merchant identity and redacted description for analytics."""

    merchant_key: str
    merchant_display: str
    payment_rail: PaymentRail
    redacted_description: str


def detect_payment_rail(
    description: str,
    statement_section: str | None = None,
) -> PaymentRail:
    """Detect the payment rail using description markers and optional statement section."""
    section_upper = (statement_section or "").upper()

    if _ZELLE_WORD_RE.search(description):
        return PaymentRail.ZELLE
    if _ATM_RE.search(description):
        return PaymentRail.ATM
    if _CHECK_WORD_RE.search(description) or "CHECKS PAID" in section_upper:
        return PaymentRail.CHECK
    if _ACH_MARKER_RE.search(description):
        return PaymentRail.ACH
    if _CARD_MARKER_RE.search(description):
        return PaymentRail.CARD
    return PaymentRail.OTHER


def redact_description_for_analytics(description: str) -> str:
    """Redact account IDs, ACH/trace/confirmation tokens, card refs, and 6+ digit IDs."""
    text = redact_account_ids(description)
    text = _ACH_LABEL_VALUE_RE.sub(lambda m: f"{m.group(1)}{REDACTED_ID}", text)
    text = _MASKED_TOKEN_RE.sub(REDACTED_ID, text)
    text = _SIX_PLUS_DIGITS_RE.sub(REDACTED_ID, text)
    text = _MULTI_SPACE_RE.sub(" ", text).strip()
    return text


def _slugify(text: str, max_len: int = 64) -> str:
    slug = _NON_ALNUM_RE.sub("_", text.lower()).strip("_")
    if not slug:
        return "unknown_merchant"
    return slug[:max_len].strip("_") or "unknown_merchant"


def _humanize_key(key: str) -> str:
    return key.replace("_", " ").title()


def normalize_merchant(
    description: str,
    *,
    statement_section: str | None = None,
    aliases: dict[str, str] | None = None,
) -> NormalizedMerchant:
    """Normalize a raw bank transaction description into a canonical merchant identity."""
    rail = detect_payment_rail(description, statement_section)
    redacted = redact_description_for_analytics(description)

    if rail == PaymentRail.ATM or _ATM_RE.search(description):
        key = "atm_withdrawal"
        display = (aliases or {}).get(key, "ATM Withdrawal")
        return NormalizedMerchant(
            merchant_key=key,
            merchant_display=display,
            payment_rail=PaymentRail.ATM,
            redacted_description=redacted,
        )

    if rail == PaymentRail.CHECK and _CHECK_PAYMENT_RE.search(description):
        key = "check_payment"
        display = (aliases or {}).get(key, "Check Payment")
        return NormalizedMerchant(
            merchant_key=key,
            merchant_display=display,
            payment_rail=PaymentRail.CHECK,
            redacted_description=redacted,
        )

    cleaned = description
    orig_match = _ORIG_CO_NAME_RE.search(cleaned)
    if orig_match:
        cleaned = orig_match.group(1)

    if _ZELLE_RE.search(cleaned):
        # Preserve recipient stem while stripping trailing confirmation/date tokens.
        cleaned = _TRAILING_METADATA_RE.sub("", cleaned)
        cleaned = _MMDD_DATE_RE.sub("", cleaned)
        cleaned = _FOUR_PLUS_DIGITS_RE.sub("", cleaned)
        cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()
        key = _slugify(cleaned)
    else:
        cleaned = _TRAILING_METADATA_RE.sub("", cleaned)
        cleaned = _MASKED_TOKEN_RE.sub("", cleaned)
        cleaned = _MMDD_DATE_RE.sub("", cleaned)
        cleaned = _FOUR_PLUS_DIGITS_RE.sub("", cleaned)
        cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip(" -:,")
        key = _slugify(cleaned)

    display = (aliases or {}).get(key, _humanize_key(key))
    return NormalizedMerchant(
        merchant_key=key,
        merchant_display=display,
        payment_rail=rail,
        redacted_description=redacted,
    )


def build_merchant_registry(
    transactions: list[CategorizedTransaction],
    *,
    aliases: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Aggregate normalized merchant metadata and spend statistics across transactions."""
    grouped: dict[str, list[tuple[CategorizedTransaction, NormalizedMerchant]]] = defaultdict(list)
    for tx in transactions:
        norm = normalize_merchant(
            tx.description,
            statement_section=tx.statement_section,
            aliases=aliases,
        )
        grouped[norm.merchant_key].append((tx, norm))

    registry: list[dict[str, Any]] = []
    for merchant_key, entries in grouped.items():
        amounts = [tx.amount for tx, _ in entries]
        cat_counts = Counter(tx.category for tx, _ in entries)
        rail_counts = Counter(norm.payment_rail.value for _, norm in entries)
        dates = sorted(
            d for d in (tx.iso_date or tx.date for tx, _ in entries) if d
        )
        total = round(sum(amounts), 2)
        registry.append(
            {
                "merchant_key": merchant_key,
                "merchant_display": entries[0][1].merchant_display,
                "payment_rail": rail_counts.most_common(1)[0][0],
                "primary_category": cat_counts.most_common(1)[0][0],
                "categories": dict(sorted(cat_counts.items())),
                "tx_count": len(entries),
                "total_amount": total,
                "avg_amount": round(total / len(entries), 2),
                "median_amount": round(float(statistics.median(amounts)), 2),
                "first_seen": dates[0] if dates else None,
                "last_seen": dates[-1] if dates else None,
            }
        )

    registry.sort(key=lambda item: (-float(item["total_amount"]), str(item["merchant_key"])))
    return registry
