"""Unit tests for LocalStorage."""

import json
from pathlib import Path

from expense_ai.models import CategorizedTransaction, ClassifiedRecord
from expense_ai.storage.local import LocalStorage


def test_local_storage_roundtrip(local_storage: LocalStorage, tmp_path: Path) -> None:
    pdf_file = tmp_path / "pdfs" / "20251125-statements-8506-.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 dummy")

    discovered = local_storage.list_pdfs()
    assert len(discovered) == 1
    assert discovered[0].endswith("20251125-statements-8506-.pdf")
    assert local_storage.resolve_local_pdf("20251125-statements-8506-.pdf") == pdf_file
    local_storage.cleanup_local_pdf(pdf_file)
    assert pdf_file.exists()

    txs = [
        CategorizedTransaction(
            date="10/24",
            description="City of Napervil UT Bill",
            amount=289.78,
            category="utility_payment",
            iso_date="2025-10-24",
            statement_id="20251125-8506",
            statement_section="ELECTRONIC WITHDRAWALS",
        )
    ]
    tx_path = Path(local_storage.save_transactions("20251125-8506", txs))
    assert tx_path.exists()
    assert json.loads(tx_path.read_text(encoding="utf-8")) == [
        {
            "date": "10/24",
            "description": "City of Napervil UT Bill",
            "amount": 289.78,
            "direction": "debit",
            "statement_section": "ELECTRONIC WITHDRAWALS",
            "category": "utility_payment",
            "iso_date": "2025-10-24",
            "statement_id": "20251125-8506",
        }
    ]

    audit_path = Path(
        local_storage.save_audit_records(
            "20251125-8506",
            [
                ClassifiedRecord(
                    date="10/24",
                    description="City of Napervil UT Bill",
                    amount=289.78,
                    iso_date="2025-10-24",
                    statement_id="20251125-8506",
                    excluded=False,
                    exclusion_choice="other",
                    exclusion_confidence=0.99,
                    category_choice="utility_payment",
                    category_confidence=0.95,
                )
            ],
        )
    )
    assert audit_path.exists()
    assert json.loads(audit_path.read_text(encoding="utf-8"))[0]["category_confidence"] == 0.95

    total_path = Path(local_storage.save_statement_total("20251125-8506", 289.78))
    assert json.loads(total_path.read_text(encoding="utf-8")) == {
        "statement_id": "20251125-8506",
        "statement_total": 289.78,
        "year_total": 289.78,
    }

    csv_path = Path(local_storage.save_total_withdrawals_csv(txs))
    csv_lines = csv_path.read_text(encoding="utf-8").strip().splitlines()
    assert (
        csv_lines[0]
        == "date,description,amount,category,iso_date,statement_id,direction,statement_section"
    )
    assert (
        csv_lines[1]
        == "10/24,City of Napervil UT Bill,289.78,utility_payment,2025-10-24,20251125-8506,debit,ELECTRONIC WITHDRAWALS"
    )

    year_csv_path = Path(local_storage.save_total_withdrawals_csv(txs, year="2025"))
    assert year_csv_path.name == "total_withdrawals_2025.csv"
    assert year_csv_path.exists()

    svg_artifact = Path(
        local_storage.save_artifact("reports/chart.svg", "<svg/>", "image/svg+xml")
    )
    assert svg_artifact.read_text(encoding="utf-8") == "<svg/>"
    bin_artifact = Path(
        local_storage.save_artifact("reports/card.png", b"\x89PNG", "image/png")
    )
    assert bin_artifact.read_bytes() == b"\x89PNG"

    try:
        local_storage.save_artifact("../escape.txt", "nope")
        raise AssertionError("Expected ValueError for path traversal")
    except ValueError:
        pass
