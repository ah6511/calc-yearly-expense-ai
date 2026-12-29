"""Unit tests for merchant normalization, payment-rail parsing, and PII redaction."""

from expense_ai.analytics.merchants import (
    REDACTED_ID,
    PaymentRail,
    build_merchant_registry,
    detect_payment_rail,
    normalize_merchant,
    redact_description_for_analytics,
)
from expense_ai.models import CategorizedTransaction


def test_detect_payment_rail_priority() -> None:
    assert detect_payment_rail("Zelle payment to Alex 123456789") == PaymentRail.ZELLE
    assert detect_payment_rail("Non-Chase ATM Withdraw 123 Main St") == PaymentRail.ATM
    assert detect_payment_rail("Check 1042") == PaymentRail.CHECK
    assert detect_payment_rail("Item", statement_section="CHECKS PAID") == PaymentRail.CHECK
    assert detect_payment_rail("City Utility ACH PPD ID: 1234567890") == PaymentRail.ACH
    assert detect_payment_rail("Chase Credit Crd Autopay") == PaymentRail.ACH
    assert detect_payment_rail("Debit Card Purchase Coffee") == PaymentRail.CARD
    assert detect_payment_rail("Misc Fee") == PaymentRail.OTHER


def test_detect_payment_rail_uses_word_boundaries() -> None:
    assert detect_payment_rail("ATMOS ENERGY UTILITY BILL 123456") == PaymentRail.OTHER
    atmos = normalize_merchant("ATMOS ENERGY UTILITY BILL 123456")
    assert atmos.payment_rail != PaymentRail.ATM
    assert atmos.merchant_key != "atm_withdrawal"

    assert detect_payment_rail("WASTE DISPOSAL SERVICE") == PaymentRail.OTHER
    assert detect_payment_rail("COACH OUTLET PURCHASE") == PaymentRail.OTHER
    assert detect_payment_rail("BEACH CLUB MEMBERSHIP") == PaymentRail.OTHER


def test_redact_description_for_analytics_masks_sensitive_tokens() -> None:
    raw = (
        "Account Number: 000000123456789 Utility Co PPD ID: 9876543210 "
        "Conf# 5544332211 Card 4321 ****8506 Ref 12345678"
    )
    redacted = redact_description_for_analytics(raw)

    assert "000000123456789" not in redacted
    assert "9876543210" not in redacted
    assert "5544332211" not in redacted
    assert "Card 4321" not in redacted
    assert "****8506" not in redacted
    assert "12345678" not in redacted
    assert REDACTED_ID in redacted


def test_normalize_merchant_collapses_ach_noise_and_respects_aliases() -> None:
    n1 = normalize_merchant("CITY OF NAPERVIL UT BILL PPD ID: 1111111111")
    n2 = normalize_merchant("CITY OF NAPERVIL UT BILL PPD ID: 2222222222")
    assert n1.merchant_key == n2.merchant_key
    assert n1.payment_rail == PaymentRail.ACH

    aliased = normalize_merchant(
        "CITY OF NAPERVIL UT BILL PPD ID: 3333333333",
        aliases={n1.merchant_key: "Naperville Utilities"},
    )
    assert aliased.merchant_display == "Naperville Utilities"

    atm = normalize_merchant("Non-Chase ATM Withdraw 04/12 Terminal 999111")
    assert atm.merchant_key == "atm_withdrawal"
    assert atm.payment_rail == PaymentRail.ATM

    chk = normalize_merchant("Check #1045")
    assert chk.merchant_key == "check_payment"
    assert chk.payment_rail == PaymentRail.CHECK


def test_build_merchant_registry_aggregates_stats() -> None:
    txs = [
        CategorizedTransaction(
            date="01/15",
            iso_date="2025-01-15",
            statement_id="20250124-8506",
            description="Mortgage Corp ACH PPD ID: 1000000001",
            amount=950.0,
            category="mortgage expense",
        ),
        CategorizedTransaction(
            date="02/15",
            iso_date="2025-02-15",
            statement_id="20250225-8506",
            description="Mortgage Corp ACH PPD ID: 1000000002",
            amount=950.0,
            category="mortgage expense",
        ),
        CategorizedTransaction(
            date="02/20",
            iso_date="2025-02-20",
            statement_id="20250225-8506",
            description="City Water PPD ID: 2000000001",
            amount=100.0,
            category="utility expense",
        ),
    ]
    registry = build_merchant_registry(txs)
    assert len(registry) == 2
    assert registry[0]["merchant_key"] == "mortgage_corp_ach"
    assert registry[0]["total_amount"] == 1900.0
    assert registry[0]["tx_count"] == 2
    assert registry[0]["first_seen"] == "2025-01-15"
    assert registry[0]["last_seen"] == "2025-02-15"
