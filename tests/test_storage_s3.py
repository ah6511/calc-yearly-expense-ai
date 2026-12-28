"""Unit tests for S3Storage pagination, temp cleanup, and artifact persistence."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from expense_ai.config import Settings
from expense_ai.models import CategorizedTransaction, ClassifiedRecord
from expense_ai.storage.s3 import S3Storage


def _make_s3_storage(tmp_path: Path) -> tuple[S3Storage, MagicMock]:
    settings = Settings(
        _env_file=None,
        storage_backend="s3",
        bucket_name="my-expense-bucket",
        base_dir=tmp_path,
    )
    fake_client = MagicMock()
    dl_dir = tmp_path / "s3_tmp"
    storage = S3Storage(settings=settings, s3_client=fake_client, tmp_dir=dl_dir)
    return storage, fake_client


def test_list_pdfs_paginates_across_pages(tmp_path: Path) -> None:
    storage, fake_client = _make_s3_storage(tmp_path)
    fake_client.list_objects_v2.side_effect = [
        {
            "Contents": [
                {"Key": "pdfs/20240223-statements-8506-.pdf"},
                {"Key": "pdfs/notes.txt"},
            ],
            "IsTruncated": True,
            "NextContinuationToken": "tok-2",
        },
        {
            "Contents": [
                {"Key": "pdfs/20240124-statements-8506-.pdf"},
            ],
            "IsTruncated": False,
        },
    ]

    keys = storage.list_pdfs()
    assert keys == [
        "pdfs/20240124-statements-8506-.pdf",
        "pdfs/20240223-statements-8506-.pdf",
    ]
    assert fake_client.list_objects_v2.call_count == 2
    assert fake_client.list_objects_v2.call_args_list[1].kwargs["ContinuationToken"] == "tok-2"


def test_resolve_and_cleanup_local_pdf_are_safe(tmp_path: Path) -> None:
    storage, fake_client = _make_s3_storage(tmp_path)

    def _fake_download(bucket: str, key: str, dest: str) -> None:
        Path(dest).write_bytes(b"%PDF-1.4 remote")

    fake_client.download_file.side_effect = _fake_download

    p1 = storage.resolve_local_pdf("pdfs/acct1/statement.pdf")
    p2 = storage.resolve_local_pdf("pdfs/acct2/statement.pdf")
    assert p1 != p2
    assert p1.exists() and p2.exists()

    storage.cleanup_local_pdf(p1)
    assert not p1.exists()
    assert p2.exists()

    outside = tmp_path / "keep_me.pdf"
    outside.write_bytes(b"%PDF-1.4 local")
    storage.cleanup_local_pdf(outside)
    assert outside.exists()


def test_s3_saves_audit_statement_total_and_yearly_csv(tmp_path: Path) -> None:
    storage, fake_client = _make_s3_storage(tmp_path)
    txs = [
        CategorizedTransaction(
            date="01/02",
            description="Utility",
            amount=100.0,
            category="utility expense",
            iso_date="2025-01-02",
            statement_id="20250124-8506",
        )
    ]
    audit = [
        ClassifiedRecord(
            date="01/02",
            description="Utility",
            amount=100.0,
            iso_date="2025-01-02",
            statement_id="20250124-8506",
            excluded=False,
            exclusion_choice="other",
            category_choice="utility expense",
        )
    ]

    assert (
        storage.save_audit_records("20250124-8506", audit)
        == "s3://my-expense-bucket/transactions_audit/20250124-8506.json"
    )
    assert (
        storage.save_statement_total("20250124-8506", 100.0)
        == "s3://my-expense-bucket/year_total/20250124-8506.json"
    )
    assert (
        storage.save_total_withdrawals_csv(txs, year="2025")
        == "s3://my-expense-bucket/transactions/total_withdrawals_2025.csv"
    )

    puts: dict[str, str] = {
        call.kwargs["Key"]: call.kwargs["Body"].decode("utf-8")
        for call in fake_client.put_object.call_args_list
    }
    total_payload: dict[str, Any] = json.loads(puts["year_total/20250124-8506.json"])
    assert total_payload == {
        "statement_id": "20250124-8506",
        "statement_total": 100.0,
        "year_total": 100.0,
    }
    assert json.loads(puts["transactions_audit/20250124-8506.json"])[0]["excluded"] is False
    assert puts["transactions/total_withdrawals_2025.csv"].splitlines()[0].startswith(
        "date,description,amount,category,iso_date,statement_id,direction,statement_section"
    )

    assert (
        storage.save_artifact("reports/dashboard.html", "<html>ok</html>", "text/html")
        == "s3://my-expense-bucket/reports/dashboard.html"
    )
    last_put = fake_client.put_object.call_args_list[-1].kwargs
    assert last_put["ContentType"] == "text/html"
    assert last_put["Body"] == b"<html>ok</html>"
