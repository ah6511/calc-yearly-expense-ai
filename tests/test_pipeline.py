"""End-to-end tests for ExpensePipeline using in-memory fakes (no network calls)."""

import csv
import json
from pathlib import Path

from tests.conftest import FakeClassifier, FakeLLMClient

from expense_ai.config import Settings
from expense_ai.models import ClassificationResult, Transaction, TransactionDirection
from expense_ai.pdf import REDACTED_ACCOUNT_ID
from expense_ai.pipeline import ExpensePipeline, parse_statement_id, rebuild_local_summaries
from expense_ai.storage.local import LocalStorage


def test_parse_statement_id() -> None:
    assert parse_statement_id("/path/to/20251125-statements-8506-.pdf") == "20251125-8506"
    assert parse_statement_id("20240223-statements-1234-.pdf") == "20240223-1234"
    assert parse_statement_id("20251125-statements-8506-.pdf") != parse_statement_id(
        "20251125-statements-9999-.pdf"
    )
    assert parse_statement_id("20251125.pdf") == "20251125"


async def test_pipeline_filters_excluded_and_saves_outputs_and_audit(
    test_settings: Settings,
    local_storage: LocalStorage,
    tmp_path: Path,
) -> None:
    pdf_path = tmp_path / "pdfs" / "20251125-statements-8506-.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 fake")

    raw_transactions = [
        Transaction(
            date="10/29",
            description="Chase Credit Crd Autopay",
            amount=39.58,
            statement_section="ELECTRONIC WITHDRAWALS",
        ),
        Transaction(
            date="10/24",
            description="City of Napervil UT Bill",
            amount=-289.78,
            statement_section="ELECTRONIC WITHDRAWALS",
        ),
        Transaction(
            date="10/25",
            description="Fid Bkg Svc LLC Moneyline",
            amount=1000.00,
            statement_section="ELECTRONIC WITHDRAWALS",
        ),
        Transaction(
            date="10/26",
            description="Direct Deposit Payroll",
            amount=2500.00,
            direction=TransactionDirection.CREDIT,
            statement_section="DEPOSITS AND ADDITIONS",
        ),
    ]
    fake_llm = FakeLLMClient(transactions=raw_transactions)
    fake_classifier = FakeClassifier(
        mapping={
            "City of Napervil UT Bill": ClassificationResult(
                exclusion_choice="other",
                exclusion_confidence=0.99,
                exclusion_probabilities={"other": 0.99, "investment": 0.01},
                category_choice="utility_payment",
                category_confidence=0.95,
                category_probabilities={"utility_payment": 0.95, "other": 0.05},
            ),
            "Chase Credit Crd Autopay": ClassificationResult(
                exclusion_choice="other",
                category_choice="credit_card_payment",
                category_confidence=0.97,
            ),
            "Fid Bkg Svc LLC Moneyline": ClassificationResult(
                exclusion_choice="investment",
                exclusion_confidence=0.98,
                category_choice="other",
                category_confidence=0.88,
            ),
            "Direct Deposit Payroll": ClassificationResult(
                exclusion_choice="other",
                category_choice="other",
            ),
        }
    )

    pipeline = ExpensePipeline(
        settings=test_settings,
        llm_client=fake_llm,
        classifier=fake_classifier,
        storage=local_storage,
        pdf_extractor=lambda _: "dummy statement text",
    )

    total_sum, withdrawals = await pipeline.process_all_statements()

    assert len(withdrawals) == 2
    assert [w.date for w in withdrawals] == ["10/24", "10/29"]
    assert [w.iso_date for w in withdrawals] == ["2025-10-24", "2025-10-29"]
    assert all(w.statement_id == "20251125-8506" for w in withdrawals)
    assert withdrawals[0].category == "utility_payment"
    assert withdrawals[1].category == "credit_card_payment"
    assert total_sum == 329.36

    tx_json = json.loads(
        (tmp_path / "transactions" / "20251125-8506.json").read_text(encoding="utf-8")
    )
    assert len(tx_json) == 2
    assert tx_json[0]["iso_date"] == "2025-10-24"
    assert tx_json[0]["statement_id"] == "20251125-8506"

    audit_json = json.loads(
        (tmp_path / "transactions_audit" / "20251125-8506.json").read_text(encoding="utf-8")
    )
    assert len(audit_json) == 4
    by_desc = {row["description"]: row for row in audit_json}
    assert by_desc["Fid Bkg Svc LLC Moneyline"]["excluded"] is True
    assert by_desc["Fid Bkg Svc LLC Moneyline"]["exclusion_choice"] == "investment"
    assert by_desc["Fid Bkg Svc LLC Moneyline"]["exclusion_confidence"] == 0.98
    assert by_desc["Direct Deposit Payroll"]["excluded"] is True
    assert by_desc["Direct Deposit Payroll"]["exclusion_choice"] == "deposit"
    assert by_desc["City of Napervil UT Bill"]["excluded"] is False
    assert by_desc["City of Napervil UT Bill"]["category_confidence"] == 0.95

    year_total_json = json.loads(
        (tmp_path / "year_total" / "20251125-8506.json").read_text(encoding="utf-8")
    )
    assert year_total_json == {
        "statement_id": "20251125-8506",
        "statement_total": 329.36,
        "year_total": 329.36,
    }

    assert (tmp_path / "transactions" / "total_withdrawals.csv").exists()
    assert (tmp_path / "transactions" / "total_withdrawals_2025.csv").exists()


async def test_pipeline_sorts_rollover_and_partitions_by_year(
    test_settings: Settings,
    local_storage: LocalStorage,
    tmp_path: Path,
) -> None:
    jan_pdf = tmp_path / "pdfs" / "20250124-statements-8506-.pdf"
    jan_pdf.write_bytes(b"%PDF-1.4 jan")

    raw_transactions = [
        Transaction(date="01/02", description="Jan Utility", amount=100.00),
        Transaction(date="12/30", description="Dec Carryover", amount=50.00),
        Transaction(date="12/23", description="Dec Earlier", amount=25.00),
    ]
    pipeline = ExpensePipeline(
        settings=test_settings,
        llm_client=FakeLLMClient(transactions=raw_transactions),
        classifier=FakeClassifier(mapping={}),
        storage=local_storage,
        pdf_extractor=lambda _: "dummy",
    )

    total_sum, withdrawals = await pipeline.process_all_statements()
    assert total_sum == 175.0
    assert [tx.iso_date for tx in withdrawals] == [
        "2024-12-23",
        "2024-12-30",
        "2025-01-02",
    ]

    csv_2024 = list(
        csv.DictReader(
            (tmp_path / "transactions" / "total_withdrawals_2024.csv")
            .read_text(encoding="utf-8")
            .splitlines()
        )
    )
    csv_2025 = list(
        csv.DictReader(
            (tmp_path / "transactions" / "total_withdrawals_2025.csv")
            .read_text(encoding="utf-8")
            .splitlines()
        )
    )
    assert [r["iso_date"] for r in csv_2024] == ["2024-12-23", "2024-12-30"]
    assert [r["iso_date"] for r in csv_2025] == ["2025-01-02"]


def test_pipeline_redacts_account_id_before_sending_to_llm(
    test_settings: Settings,
    local_storage: LocalStorage,
    tmp_path: Path,
) -> None:
    pdf_path = tmp_path / "pdfs" / "20251125-statements-8506-.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 fake")

    fake_llm = FakeLLMClient(
        transactions=[
            Transaction(date="10/24", description="City of Napervil UT Bill", amount=289.78)
        ]
    )
    raw_statement = (
        "JPMorgan Chase Bank, N.A.\n"
        "Account Number: 000000123456789\n"
        "10/24 City of Napervil UT Bill 289.78\n"
    )
    pipeline = ExpensePipeline(
        settings=test_settings,
        llm_client=fake_llm,
        classifier=FakeClassifier(mapping={}),
        storage=local_storage,
        pdf_extractor=lambda _: raw_statement,
    )

    pipeline.extract_transactions(pdf_path)

    assert len(fake_llm.calls) == 1
    user_message = fake_llm.calls[0]["messages"][1]["content"]
    assert "000000123456789" not in user_message
    assert "123456789" not in user_message
    assert f"Account Number: {REDACTED_ACCOUNT_ID}" in user_message
    assert "10/24 City of Napervil UT Bill 289.78" in user_message


def test_rebuild_local_summaries_backfills_without_mutating_sources(
    local_storage: LocalStorage,
    tmp_path: Path,
) -> None:
    tx_dir = tmp_path / "transactions"
    tx_dir.mkdir(parents=True, exist_ok=True)
    src_2024 = tx_dir / "20241223.json"
    src_2025 = tx_dir / "20250124.json"
    raw_2024 = json.dumps(
        [{"date": "12/10", "description": "Bill A", "amount": 40.0, "category": "utility expense"}]
    )
    raw_2025 = json.dumps(
        [
            {"date": "01/05", "description": "Bill C", "amount": 60.0, "category": "utility expense"},
            {"date": "12/30", "description": "Bill B", "amount": 20.0, "category": "other"},
        ]
    )
    src_2024.write_text(raw_2024, encoding="utf-8")
    src_2025.write_text(raw_2025, encoding="utf-8")

    summary = rebuild_local_summaries(local_storage)

    assert summary["statements_processed"] == 2
    assert summary["total_transactions"] == 3
    assert summary["grand_total"] == 120.0
    assert summary["years"] == {
        "2024": {"count": 2, "total": 60.0},
        "2025": {"count": 1, "total": 60.0},
    }
    assert src_2024.read_text(encoding="utf-8") == raw_2024
    assert src_2025.read_text(encoding="utf-8") == raw_2025

    assert json.loads(
        (tmp_path / "year_total" / "20250124.json").read_text(encoding="utf-8")
    ) == {
        "statement_id": "20250124",
        "statement_total": 80.0,
        "year_total": 80.0,
    }
    combined = list(
        csv.DictReader(
            (tx_dir / "total_withdrawals.csv").read_text(encoding="utf-8").splitlines()
        )
    )
    assert [r["iso_date"] for r in combined] == ["2024-12-10", "2024-12-30", "2025-01-05"]
    assert (tx_dir / "total_withdrawals_2024.csv").exists()
    assert (tx_dir / "total_withdrawals_2025.csv").exists()
