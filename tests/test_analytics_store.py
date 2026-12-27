"""Unit tests for the PII-redacted SQLite analytics store and read-only SQL guardrails."""

from pathlib import Path

import pytest

from expense_ai.analytics.insights import detect_recurring_series
from expense_ai.analytics.store import (
    build_analytics_db,
    query_search_transactions,
    query_top_merchants,
    query_yearly_summary,
    run_readonly_sql,
)
from expense_ai.models import CategorizedTransaction, ClassifiedRecord


def _build_sample_db(tmp_path: Path) -> Path:
    txs = [
        CategorizedTransaction(
            date="01/15",
            iso_date="2024-01-15",
            statement_id="20240124-8506",
            description="City Utility Account Number: 000000123456789 PPD ID: 9876543210",
            amount=200.0,
            category="utility expense",
        ),
        CategorizedTransaction(
            date="02/15",
            iso_date="2025-02-15",
            statement_id="20250224-8506",
            description="City Utility Account Number: 000000123456789 PPD ID: 9876543211",
            amount=250.0,
            category="utility expense",
        ),
    ]
    audit = [
        ClassifiedRecord(
            date="02/15",
            iso_date="2025-02-15",
            statement_id="20250224-8506",
            description="Payroll Deposit Account Number: 000000123456789",
            amount=3000.0,
            excluded=True,
            exclusion_choice="payroll",
            exclusion_confidence=0.99,
            category_choice="other",
            category_confidence=0.90,
        )
    ]
    series = detect_recurring_series(txs)
    return build_analytics_db(
        tmp_path / "analytics" / "expenses.db",
        transactions=txs,
        audit_records=audit,
        recurring_series=series,
    )


def test_sqlite_store_redacts_pii_and_supports_views(tmp_path: Path) -> None:
    db_path = _build_sample_db(tmp_path)
    assert db_path.exists()

    yearly = query_yearly_summary(db_path)
    assert yearly == [
        {"calendar_year": "2024", "tx_count": 1, "total_amount": 200.0},
        {"calendar_year": "2025", "tx_count": 1, "total_amount": 250.0},
    ]

    top = query_top_merchants(db_path, year="2025", limit=5)
    assert len(top) == 1
    assert top[0]["total_amount"] == 250.0

    found = query_search_transactions(db_path, query="City Utility", min_amount=225.0)
    assert len(found) == 1
    assert "000000123456789" not in found[0]["redacted_description"]
    assert "9876543211" not in found[0]["redacted_description"]

    audit_rows = run_readonly_sql(
        db_path,
        "SELECT redacted_description FROM classification_audit WHERE excluded = 1",
    )
    assert "000000123456789" not in audit_rows[0]["redacted_description"]

    with_rows = run_readonly_sql(
        db_path,
        "WITH cte AS (SELECT amount FROM transactions) SELECT SUM(amount) AS total FROM cte;",
    )
    assert with_rows == [{"total": 450.0}]


def test_run_readonly_sql_rejects_mutating_and_multi_statement_queries(tmp_path: Path) -> None:
    db_path = _build_sample_db(tmp_path)

    for bad_sql in (
        "DROP TABLE transactions",
        "DELETE FROM transactions",
        "INSERT INTO transactions (statement_id) VALUES ('x')",
        "SELECT * FROM transactions; DROP TABLE transactions",
        "PRAGMA table_info(transactions)",
        "   ",
    ):
        with pytest.raises(ValueError):
            run_readonly_sql(db_path, bad_sql)
