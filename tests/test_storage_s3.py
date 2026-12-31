"""Unit tests for S3Storage pagination, temp cleanup, artifact persistence, and cloud analytics."""

import io
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from expense_ai.analytics.runner import run_storage_analytics
from expense_ai.config import Settings
from expense_ai.models import CategorizedTransaction, ClassifiedRecord
from expense_ai.storage.s3 import S3Storage
from expense_ai.visuals.runner import run_storage_visuals


def _make_s3_storage(tmp_path: Path) -> tuple[S3Storage, MagicMock]:
    settings = Settings(
        _env_file=None,
        run_env="cloud",
        cloud_provider="aws",
        s3_bucket_name="my-expense-bucket",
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
    assert fake_client.list_objects_v2.call_args_list[0].kwargs["Prefix"] == "pdfs/"
    assert fake_client.list_objects_v2.call_args_list[1].kwargs["ContinuationToken"] == "tok-2"


def test_list_pdfs_excludes_sibling_prefix_and_respects_empty_prefix(tmp_path: Path) -> None:
    storage, fake_client = _make_s3_storage(tmp_path)
    objects = [
        "pdfs/20250124-8506.pdf",
        "pdfs_archive/20230124-8506.pdf",
        "pdfs/notes.txt",
    ]
    fake_client.list_objects_v2.side_effect = lambda **kw: {
        "Contents": [{"Key": k} for k in objects if k.startswith(kw.get("Prefix", ""))],
        "IsTruncated": False,
    }

    assert storage.list_pdfs() == ["pdfs/20250124-8506.pdf"]
    assert storage.list_pdfs(prefix="") == [
        "pdfs/20250124-8506.pdf",
        "pdfs_archive/20230124-8506.pdf",
    ]


def test_s3_respects_custom_prefixes(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        run_env="cloud",
        cloud_provider="aws",
        s3_bucket_name="my-expense-bucket",
        pdf_dir="statements/2025",
        transactions_dir="out/tx",
        audit_dir="out/audit",
        year_total_dir="out/totals",
        base_dir=tmp_path,
    )
    fake_client = MagicMock()
    storage = S3Storage(settings=settings, s3_client=fake_client, tmp_dir=tmp_path / "s3_tmp")
    fake_client.list_objects_v2.return_value = {
        "Contents": [{"Key": "statements/2025/20251125-stmt.pdf"}],
        "IsTruncated": False,
    }
    assert storage.list_pdfs() == ["statements/2025/20251125-stmt.pdf"]
    assert fake_client.list_objects_v2.call_args.kwargs["Prefix"] == "statements/2025/"

    txs = [
        CategorizedTransaction(
            date="10/24", description="Gas", amount=42.5, category="other"
        )
    ]
    audit = [
        ClassifiedRecord(
            date="10/24",
            description="Gas",
            amount=42.5,
            excluded=False,
            exclusion_choice="other",
            category_choice="other",
        )
    ]
    assert storage.save_transactions("20251125", txs) == "s3://my-expense-bucket/out/tx/20251125.json"
    assert storage.save_audit_records("20251125", audit) == "s3://my-expense-bucket/out/audit/20251125.json"
    assert storage.save_statement_total("20251125", 42.5) == "s3://my-expense-bucket/out/totals/20251125.json"
    assert (
        storage.save_total_withdrawals_csv(txs)
        == "s3://my-expense-bucket/out/tx/total_withdrawals.csv"
    )


def test_resolve_local_pdf_bare_uri_fallback_and_errors(tmp_path: Path) -> None:
    import pytest
    from botocore.exceptions import ClientError

    storage, fake_client = _make_s3_storage(tmp_path)
    store: dict[str, bytes] = {
        "pdfs/20251125-statements-8506-.pdf": b"%PDF-1.4 nested",
        "root-only.pdf": b"%PDF-1.4 root",
    }

    def _download(bucket: str, key: str, dest: str) -> None:
        if key not in store:
            raise ClientError(
                {"Error": {"Code": "404", "Message": "Not Found"}}, "GetObject"
            )
        Path(dest).write_bytes(store[key])

    fake_client.download_file.side_effect = _download

    # Bare filename resolves under pdfs/
    p_bare = storage.resolve_local_pdf("20251125-statements-8506-.pdf")
    assert p_bare.read_bytes() == b"%PDF-1.4 nested"

    # Explicit s3:// URI resolves directly
    p_uri = storage.resolve_local_pdf("s3://my-expense-bucket/pdfs/20251125-statements-8506-.pdf")
    assert p_uri.read_bytes() == b"%PDF-1.4 nested"

    # Bare filename falls back to bucket root when absent under pdfs/
    p_root = storage.resolve_local_pdf("root-only.pdf")
    assert p_root.read_bytes() == b"%PDF-1.4 root"

    # Mismatched bucket URI raises ValueError
    with pytest.raises(ValueError, match="does not match configured bucket"):
        storage.resolve_local_pdf("s3://other-bucket/pdfs/20251125-statements-8506-.pdf")

    # Empty reference raises ValueError
    with pytest.raises(ValueError, match="Invalid S3 PDF reference"):
        storage.resolve_local_pdf("   ")

    # Non-404 ClientError propagates immediately without fallback
    fake_client.download_file.reset_mock()
    fake_client.download_file.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "Forbidden"}}, "GetObject"
    )
    with pytest.raises(ClientError):
        storage.resolve_local_pdf("forbidden.pdf")
    assert fake_client.download_file.call_count == 1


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


def test_s3_run_storage_analytics_end_to_end(tmp_path: Path) -> None:
    storage, fake_client = _make_s3_storage(tmp_path)
    objects: dict[str, bytes] = {
        "transactions/20250124-8506.json": json.dumps(
            [
                {
                    "date": "01/10",
                    "iso_date": "2025-01-10",
                    "statement_id": "20250124-8506",
                    "description": "City Utility PPD ID: 123456",
                    "amount": 150.0,
                    "category": "utility expense",
                }
            ]
        ).encode("utf-8"),
        "transactions/nested/skip.json": b"[]",
    }

    def _list_objects_v2(**kwargs: Any) -> dict[str, Any]:
        prefix = kwargs.get("Prefix", "")
        return {
            "Contents": [{"Key": k} for k in sorted(objects) if k.startswith(prefix)],
            "IsTruncated": False,
        }

    def _get_object(**kwargs: Any) -> dict[str, Any]:
        return {"Body": io.BytesIO(objects[kwargs["Key"]])}

    uploaded: dict[str, tuple[bytes, str]] = {}

    def _put_object(**kwargs: Any) -> dict[str, Any]:
        uploaded[kwargs["Key"]] = (kwargs["Body"], kwargs.get("ContentType", ""))
        return {}

    fake_client.list_objects_v2.side_effect = _list_objects_v2
    fake_client.get_object.side_effect = _get_object
    fake_client.put_object.side_effect = _put_object

    assert storage.list_json_keys("transactions") == ["transactions/20250124-8506.json"]

    with (
        patch(
            "expense_ai.analytics.runner.load_exclusion_criteria",
            return_value={"other": "keep"},
        ),
        patch(
            "expense_ai.analytics.runner.load_category_criteria",
            return_value={"utility expense": "u", "other": "o"},
        ),
    ):
        report = run_storage_analytics(storage, storage.settings)
    assert report["mode"] == "analyze"
    assert report["storage_backend"] == "s3"
    assert report["total_transactions"] == 1
    for key in (
        "analytics/merchants.json",
        "analytics/yearly_summary.json",
        "analytics/recurring_series.json",
        "analytics/needs_review.json",
        "analytics/forecast.json",
        "analytics/expenses.db",
    ):
        assert key in uploaded, f"Missing {key} in S3 bucket"
    assert uploaded["analytics/expenses.db"][1] == "application/x-sqlite3"
    assert uploaded["analytics/expenses.db"][0].startswith(b"SQLite format 3")


def test_s3_run_storage_visuals_end_to_end(tmp_path: Path) -> None:
    storage, fake_client = _make_s3_storage(tmp_path)
    objects: dict[str, bytes] = {
        "transactions/20250124-8506.json": json.dumps(
            [
                {
                    "date": "01/10",
                    "iso_date": "2025-01-10",
                    "statement_id": "20250124-8506",
                    "description": "City Utility PPD ID: 123456",
                    "amount": 150.0,
                    "category": "utility expense",
                }
            ]
        ).encode("utf-8"),
    }

    fake_client.list_objects_v2.side_effect = lambda **kw: {
        "Contents": [{"Key": k} for k in sorted(objects) if k.startswith(kw.get("Prefix", ""))],
        "IsTruncated": False,
    }
    fake_client.get_object.side_effect = lambda **kw: {"Body": io.BytesIO(objects[kw["Key"]])}
    uploaded: dict[str, tuple[bytes, str]] = {}
    fake_client.put_object.side_effect = lambda **kw: (
        uploaded.__setitem__(kw["Key"], (kw["Body"], kw.get("ContentType", ""))) or {}
    )

    report = run_storage_visuals(storage, storage.settings, year="2025")
    assert report["mode"] == "visualize"
    assert report["storage_backend"] == "s3"
    assert report["focus_year"] == "2025"
    for key, expected_ct in (
        ("reports/cashflow_sankey.svg", "image/svg+xml"),
        ("reports/calendar_heatmap.svg", "image/svg+xml"),
        ("reports/category_monthly.svg", "image/svg+xml"),
        ("reports/category_treemap.svg", "image/svg+xml"),
        ("reports/monthly_forecast.svg", "image/svg+xml"),
        ("reports/expense_wrapped_2025.svg", "image/svg+xml"),
        ("reports/persona_badge_2025.svg", "image/svg+xml"),
        ("reports/annual_broadsheet_2025.html", "text/html"),
        ("reports/dashboard.html", "text/html"),
    ):
        assert key in uploaded, f"Missing {key} in S3 bucket"
        assert uploaded[key][1] == expected_ct
