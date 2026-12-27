"""Unit tests for domain models, date resolution, and settings."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from expense_ai.config import Settings
from expense_ai.models import (
    CategorizedTransaction,
    ClassificationResult,
    ClassifiedRecord,
    StatementResult,
    Transaction,
    TransactionDirection,
    Transactions,
    resolve_iso_date,
)


def test_transaction_amount_always_positive_and_signed_amount() -> None:
    debit = Transaction(date="10/24", description="City of Napervil UT Bill", amount=-289.78)
    assert debit.amount == 289.78
    assert debit.direction == TransactionDirection.DEBIT
    assert debit.signed_amount == -289.78
    assert debit.statement_section is None

    credit = Transaction(
        date="10/25",
        description="Payroll Deposit",
        amount=1500.00,
        direction=TransactionDirection.CREDIT,
        statement_section="DEPOSITS AND ADDITIONS",
    )
    assert credit.amount == 1500.00
    assert credit.signed_amount == 1500.00
    assert credit.statement_section == "DEPOSITS AND ADDITIONS"

    cat_tx = CategorizedTransaction(
        date="10/29",
        description="Chase Credit Crd Autopay",
        amount=-39.58,
        category="credit_card_payment",
        iso_date="2025-10-29",
        statement_id="20251125-8506",
    )
    assert cat_tx.amount == 39.58
    assert cat_tx.iso_date == "2025-10-29"
    assert cat_tx.statement_id == "20251125-8506"


def test_resolve_iso_date_handles_formats_and_year_rollover() -> None:
    assert resolve_iso_date("2025-03-14") == "2025-03-14"
    assert resolve_iso_date("03/14/2025") == "2025-03-14"
    assert resolve_iso_date("3/4/25") == "2025-03-04"
    assert resolve_iso_date("01/02", "20250124-8506") == "2025-01-02"
    assert resolve_iso_date("12/30", "20250124-8506") == "2024-12-30"
    assert resolve_iso_date("12/30", "20240124") == "2023-12-30"
    assert resolve_iso_date("01/05", "20241223-8506") == "2025-01-05"
    assert resolve_iso_date("02/30", "20250301") is None
    assert resolve_iso_date("not-a-date", "20250124") is None
    assert resolve_iso_date("01/02", None) is None


def test_classification_result_and_statement_result_audit_fields() -> None:
    keep = ClassificationResult(exclusion_choice="other", category_choice="utility_payment")
    assert keep.should_exclude is False

    exclude = ClassificationResult(exclusion_choice="investment", category_choice="other")
    assert exclude.should_exclude is True

    record = ClassifiedRecord(
        date="10/25",
        description="Fid Bkg Svc LLC Moneyline",
        amount=1000.0,
        iso_date="2025-10-25",
        statement_id="20251125-8506",
        excluded=True,
        exclusion_choice="investment",
        exclusion_confidence=0.98,
        exclusion_probabilities={"investment": 0.98, "other": 0.02},
        category_choice="other",
        category_confidence=0.91,
        category_probabilities={"other": 0.91},
    )
    stmt = StatementResult(
        statement_id="20251125-8506",
        transactions=[],
        transactions_sum=0.0,
        excluded_transactions=[record],
        audit_records=[record],
    )
    assert len(stmt.excluded_transactions) == 1
    assert stmt.audit_records[0].exclusion_confidence == 0.98


def test_settings_resolves_storage_backend(tmp_path: Path) -> None:
    s1 = Settings(_env_file=None, local_mode=True, base_dir=tmp_path)
    assert s1.storage_backend == "local"

    s2 = Settings(
        _env_file=None,
        local_mode=False,
        use_local=False,
        bucket_name="my-bucket",
        base_dir=tmp_path,
    )
    assert s2.storage_backend == "s3"

    s3 = Settings(_env_file=None, storage_backend="s3", bucket_name="b", base_dir=tmp_path)
    assert s3.storage_backend == "s3"


def test_transactions_validate_strict_with_string_direction() -> None:
    parsed = Transactions.model_validate(
        {
            "transactions": [
                {
                    "date": "01/02",
                    "description": "Bill",
                    "amount": 10.0,
                    "direction": "debit",
                },
                {
                    "date": "01/03",
                    "description": "Refund",
                    "amount": 5.0,
                    "direction": "CREDIT",
                },
            ]
        },
        strict=True,
    )
    assert parsed.transactions[0].direction == TransactionDirection.DEBIT
    assert parsed.transactions[1].direction == TransactionDirection.CREDIT

    parsed_json = Transactions.model_validate_json(
        '{"transactions": [{"date": "01/02", "description": "Bill", "amount": 10.0, "direction": "debit"}]}',
        strict=True,
    )
    assert parsed_json.transactions[0].direction == TransactionDirection.DEBIT

    with pytest.raises(ValidationError):
        Transactions.model_validate(
            {
                "transactions": [
                    {
                        "date": "01/02",
                        "description": "Bill",
                        "amount": 10.0,
                        "direction": "unknown",
                    }
                ]
            },
            strict=True,
        )
