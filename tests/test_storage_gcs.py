"""Unit and pipeline integration tests for Google Cloud Storage backend."""

import builtins
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from google.api_core.exceptions import NotFound
from tests.conftest import FakeClassifier, FakeLLMClient

from expense_ai.analytics.runner import run_storage_analytics
from expense_ai.cli import build_parser
from expense_ai.config import Settings
from expense_ai.models import CategorizedTransaction, ClassificationResult, Transaction
from expense_ai.pipeline import ExpensePipeline
from expense_ai.storage import GCSStorage, LocalStorage, S3Storage, create_storage
from expense_ai.storage.gcs import create_gcs_client
from expense_ai.visuals.runner import run_storage_visuals


class FakeGCSBlob:
    """In-memory fake matching the google.cloud.storage.Blob surface used by GCSStorage."""

    def __init__(self, store: dict[str, tuple[bytes, str]], name: str) -> None:
        self._store = store
        self.name = name

    def download_to_filename(self, filename: str) -> None:
        if self.name not in self._store:
            raise NotFound(f"Blob not found: {self.name}")
        Path(filename).write_bytes(self._store[self.name][0])

    def download_as_text(self, encoding: str = "utf-8") -> str:
        if self.name not in self._store:
            raise NotFound(f"Blob not found: {self.name}")
        return self._store[self.name][0].decode(encoding)

    def upload_from_string(
        self, data: bytes | str, content_type: str = "text/plain"
    ) -> None:
        raw = data.encode("utf-8") if isinstance(data, str) else data
        self._store[self.name] = (raw, content_type)


class FakeGCSBucket:
    """In-memory fake matching google.cloud.storage.Bucket."""

    def __init__(self, store: dict[str, tuple[bytes, str]]) -> None:
        self._store = store

    def blob(self, blob_name: str) -> FakeGCSBlob:
        return FakeGCSBlob(self._store, blob_name)


class FakeGCSClient:
    """In-memory fake matching google.cloud.storage.Client."""

    def __init__(self) -> None:
        self.buckets: dict[str, dict[str, tuple[bytes, str]]] = {}

    def _bucket_store(self, bucket_name: str) -> dict[str, tuple[bytes, str]]:
        return self.buckets.setdefault(bucket_name, {})

    def bucket(self, bucket_name: str) -> FakeGCSBucket:
        return FakeGCSBucket(self._bucket_store(bucket_name))

    def list_blobs(
        self, bucket_or_name: str, prefix: str | None = None
    ) -> list[FakeGCSBlob]:
        store = self._bucket_store(bucket_or_name)
        return [
            FakeGCSBlob(store, name)
            for name in store
            if prefix is None or name.startswith(prefix)
        ]


def _make_gcs_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    **overrides: Any,
) -> Settings:
    for env_var in (
        "RUN_ENV",
        "CLOUD_PROVIDER",
        "S3_BUCKET_NAME",
        "GCS_BUCKET_NAME",
        "GCP_PROJECT",
        "GCS_PROJECT",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_APPLICATION_CREDENTIALS",
    ):
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.chdir(tmp_path)
    defaults: dict[str, Any] = {
        "_env_file": None,
        "run_env": "cloud",
        "cloud_provider": "gcp",
        "gcs_bucket_name": "my-gcs-bucket",
        "base_dir": tmp_path,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_gcs_storage_requires_gcs_bucket_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # S3_BUCKET_NAME alone must NOT satisfy GCSStorage
    settings = _make_gcs_settings(
        tmp_path, monkeypatch, gcs_bucket_name=None, s3_bucket_name="aws-only-bucket"
    )
    with pytest.raises(ValueError, match="GCS_BUCKET_NAME"):
        GCSStorage(settings=settings, gcs_client=FakeGCSClient(), tmp_dir=tmp_path / "tmp")


def test_gcs_storage_bucket_normalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _make_gcs_settings(
        tmp_path,
        monkeypatch,
        s3_bucket_name="aws-s3-bucket",
        gcs_bucket_name="gs://dedicated-gcs-bucket/",
    )
    storage = GCSStorage(
        settings=settings, gcs_client=FakeGCSClient(), tmp_dir=tmp_path / "tmp"
    )
    assert storage.bucket == "dedicated-gcs-bucket"


def test_gcs_storage_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _make_gcs_settings(tmp_path, monkeypatch)
    fake_client = FakeGCSClient()
    bucket_store = fake_client._bucket_store("my-gcs-bucket")
    bucket_store["pdfs/20251222-statements-8506-.pdf"] = (b"%PDF-1.4 dec", "application/pdf")
    bucket_store["pdfs/20251125-statements-8506-.pdf"] = (b"%PDF-1.4 nov", "application/pdf")
    bucket_store["pdfs/readme.txt"] = (b"ignore me", "text/plain")
    bucket_store["pdfs_archive/20240101-statements-8506-.pdf"] = (
        b"%PDF-1.4 archive",
        "application/pdf",
    )

    storage = GCSStorage(
        settings=settings, gcs_client=fake_client, tmp_dir=tmp_path / "downloads"
    )

    assert storage.list_pdfs() == [
        "pdfs/20251125-statements-8506-.pdf",
        "pdfs/20251222-statements-8506-.pdf",
    ]
    assert storage.list_pdfs(prefix="") == [
        "pdfs/20251125-statements-8506-.pdf",
        "pdfs/20251222-statements-8506-.pdf",
        "pdfs_archive/20240101-statements-8506-.pdf",
    ]

    local_nov = storage.resolve_local_pdf("pdfs/20251125-statements-8506-.pdf")
    assert local_nov.exists()
    assert local_nov.read_bytes() == b"%PDF-1.4 nov"

    # Bare filename resolves under configured pdfs/ prefix
    local_bare = storage.resolve_local_pdf("20251222-statements-8506-.pdf")
    assert local_bare.exists()
    assert local_bare.read_bytes() == b"%PDF-1.4 dec"

    # Explicit gs:// URI resolves directly
    local_uri = storage.resolve_local_pdf(
        "gs://my-gcs-bucket/pdfs/20251125-statements-8506-.pdf"
    )
    assert local_uri.read_bytes() == b"%PDF-1.4 nov"

    txs = [
        CategorizedTransaction(
            date="10/24",
            description="City of Napervil UT Bill",
            amount=289.78,
            category="utility expense",
        )
    ]

    tx_uri = storage.save_transactions("20251125", txs)
    assert tx_uri == "gs://my-gcs-bucket/transactions/20251125.json"
    tx_bytes, tx_content_type = bucket_store["transactions/20251125.json"]
    assert tx_content_type == "application/json; charset=utf-8"
    assert json.loads(tx_bytes.decode("utf-8")) == [
        {
            "date": "10/24",
            "description": "City of Napervil UT Bill",
            "amount": 289.78,
            "direction": "debit",
            "statement_section": None,
            "category": "utility expense",
            "iso_date": None,
            "statement_id": None,
        }
    ]

    total_uri = storage.save_year_total("20251125", 289.78)
    assert total_uri == "gs://my-gcs-bucket/year_total/20251125.json"
    total_bytes, total_content_type = bucket_store["year_total/20251125.json"]
    assert total_content_type == "application/json; charset=utf-8"
    assert json.loads(total_bytes.decode("utf-8")) == {
        "statement_id": "20251125",
        "statement_total": 289.78,
        "year_total": 289.78,
    }

    csv_uri = storage.save_total_withdrawals_csv(txs)
    assert csv_uri == "gs://my-gcs-bucket/transactions/total_withdrawals.csv"
    csv_bytes, csv_content_type = bucket_store["transactions/total_withdrawals.csv"]
    assert csv_content_type == "text/csv; charset=utf-8"
    csv_lines = csv_bytes.decode("utf-8").strip().splitlines()
    assert csv_lines == [
        "date,description,amount,category,iso_date,statement_id,direction,statement_section",
        "10/24,City of Napervil UT Bill,289.78,utility expense,,,debit,",
    ]


def test_gcs_storage_resolve_pdf_fallbacks_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _make_gcs_settings(tmp_path, monkeypatch)
    fake_client = FakeGCSClient()
    bucket_store = fake_client._bucket_store("my-gcs-bucket")
    bucket_store["root-statement.pdf"] = (b"%PDF-1.4 root", "application/pdf")

    storage = GCSStorage(
        settings=settings, gcs_client=fake_client, tmp_dir=tmp_path / "downloads"
    )

    # Falls back from pdfs/root-statement.pdf to root-statement.pdf
    resolved_root = storage.resolve_local_pdf("root-statement.pdf")
    assert resolved_root.read_bytes() == b"%PDF-1.4 root"

    # Existing local file is returned directly without touching GCS
    local_file = tmp_path / "local.pdf"
    local_file.write_bytes(b"%PDF-1.4 local")
    assert storage.resolve_local_pdf(str(local_file)) == local_file

    # Missing blob propagates NotFound
    with pytest.raises(NotFound):
        storage.resolve_local_pdf("missing.pdf")

    # Mismatched bucket URI raises ValueError
    with pytest.raises(ValueError, match="does not match configured bucket"):
        storage.resolve_local_pdf("gs://other-bucket/pdfs/test.pdf")

    # Empty reference raises ValueError
    with pytest.raises(ValueError, match="Invalid GCS PDF reference"):
        storage.resolve_local_pdf("   ")


def test_gcs_storage_respects_custom_prefixes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _make_gcs_settings(
        tmp_path,
        monkeypatch,
        pdf_dir="statements/2025",
        transactions_dir="out/tx",
        year_total_dir="out/totals",
    )
    fake_client = FakeGCSClient()
    bucket_store = fake_client._bucket_store("my-gcs-bucket")
    bucket_store["statements/2025/20251125-stmt.pdf"] = (b"%PDF-1.4", "application/pdf")

    storage = GCSStorage(
        settings=settings, gcs_client=fake_client, tmp_dir=tmp_path / "downloads"
    )
    assert storage.list_pdfs() == ["statements/2025/20251125-stmt.pdf"]

    txs = [
        CategorizedTransaction(
            date="10/24", description="Gas", amount=42.5, category="other"
        )
    ]
    assert storage.save_transactions("20251125", txs) == "gs://my-gcs-bucket/out/tx/20251125.json"
    assert storage.save_year_total("20251125", 42.5) == "gs://my-gcs-bucket/out/totals/20251125.json"
    assert (
        storage.save_total_withdrawals_csv(txs)
        == "gs://my-gcs-bucket/out/tx/total_withdrawals.csv"
    )


def test_create_gcs_client_adc_and_credentials_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_client = MagicMock()

    # 1. Default ADC without project or credentials file
    settings_adc = _make_gcs_settings(tmp_path, monkeypatch)
    with patch("google.cloud.storage.Client", return_value=fake_client) as mock_client:
        client = create_gcs_client(settings_adc)
    assert client is fake_client
    mock_client.assert_called_once_with()

    # 2. ADC with explicit project
    settings_proj = _make_gcs_settings(tmp_path, monkeypatch, gcp_project="my-gcp-project")
    with patch("google.cloud.storage.Client", return_value=fake_client) as mock_client:
        create_gcs_client(settings_proj)
    mock_client.assert_called_once_with(project="my-gcp-project")

    # 3. Explicit credentials file with detected project
    creds_file = tmp_path / "creds.json"
    creds_file.write_text("{}", encoding="utf-8")
    fake_creds = MagicMock()
    settings_creds = _make_gcs_settings(
        tmp_path,
        monkeypatch,
        google_application_credentials=str(creds_file),
    )
    with (
        patch(
            "google.auth.load_credentials_from_file",
            return_value=(fake_creds, "detected-proj"),
        ) as mock_load_creds,
        patch("google.cloud.storage.Client", return_value=fake_client) as mock_client,
    ):
        create_gcs_client(settings_creds)
    mock_load_creds.assert_called_once_with(str(creds_file))
    mock_client.assert_called_once_with(credentials=fake_creds, project="detected-proj")

    # 4. Explicit credentials file without detected project passes project=None explicitly
    with (
        patch(
            "google.auth.load_credentials_from_file",
            return_value=(fake_creds, None),
        ),
        patch("google.cloud.storage.Client", return_value=fake_client) as mock_client,
    ):
        create_gcs_client(settings_creds)
    mock_client.assert_called_once_with(credentials=fake_creds, project=None)


def test_create_gcs_client_helpful_error_when_dependency_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _make_gcs_settings(tmp_path, monkeypatch)
    real_import = builtins.__import__

    def _fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "google.cloud" or name.startswith("google.cloud."):
            raise ModuleNotFoundError("No module named 'google.cloud.storage'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _fake_import)
    with pytest.raises(ImportError, match="uv sync --extra gcp"):
        create_gcs_client(settings)


def test_create_storage_factory_enforces_runtime_and_cloud_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Local run_env ALWAYS produces LocalStorage even if cloud_provider and buckets are set
    local_settings = _make_gcs_settings(
        tmp_path,
        monkeypatch,
        run_env="local",
        cloud_provider="gcp",
        s3_bucket_name="my-s3-bucket",
        gcs_bucket_name="my-gcs-bucket",
    )
    assert isinstance(create_storage(local_settings), LocalStorage)

    # Cloud + AWS ALWAYS produces S3Storage
    aws_settings = _make_gcs_settings(
        tmp_path,
        monkeypatch,
        run_env="cloud",
        cloud_provider="aws",
        s3_bucket_name="my-s3-bucket",
        gcs_bucket_name="my-gcs-bucket",
    )
    with patch("boto3.client", return_value=MagicMock()):
        aws_storage = create_storage(aws_settings)
    assert isinstance(aws_storage, S3Storage)
    assert aws_storage.bucket == "my-s3-bucket"

    # Cloud + GCP ALWAYS produces GCSStorage
    gcp_settings = _make_gcs_settings(
        tmp_path,
        monkeypatch,
        run_env="cloud",
        cloud_provider="gcp",
        s3_bucket_name="my-s3-bucket",
        gcs_bucket_name="my-gcs-bucket",
    )
    with patch("expense_ai.storage.gcs.create_gcs_client", return_value=FakeGCSClient()):
        gcp_storage = create_storage(gcp_settings)
    assert isinstance(gcp_storage, GCSStorage)
    assert gcp_storage.bucket == "my-gcs-bucket"


def test_cli_accepts_run_env_and_cloud_provider() -> None:
    args_local = build_parser().parse_args(["--run-env", "local"])
    assert args_local.run_env == "local"
    assert args_local.cloud_provider is None

    args_gcp = build_parser().parse_args(["--run-env", "cloud", "--cloud-provider", "gcp"])
    assert args_gcp.run_env == "cloud"
    assert args_gcp.cloud_provider == "gcp"

    args_aws = build_parser().parse_args(["--run-env", "cloud", "--cloud-provider", "aws"])
    assert args_aws.run_env == "cloud"
    assert args_aws.cloud_provider == "aws"

    with pytest.raises(SystemExit):
        build_parser().parse_args(["--storage", "gcs"])


async def test_pipeline_end_to_end_with_gcs_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _make_gcs_settings(
        tmp_path,
        monkeypatch,
        llm_provider="gemini",
        gemini_api_key="gem-test-key",
        typesafe_api_key="ts_test_key",
    )
    fake_client = FakeGCSClient()
    bucket_store = fake_client._bucket_store("my-gcs-bucket")
    bucket_store["pdfs/20251125-statements-8506-.pdf"] = (b"%PDF-1.4 fake", "application/pdf")

    gcs_storage = GCSStorage(
        settings=settings, gcs_client=fake_client, tmp_dir=tmp_path / "gcs_tmp"
    )
    fake_llm = FakeLLMClient(
        transactions=[
            Transaction(date="10/24", description="City of Napervil UT Bill", amount=289.78),
            Transaction(date="10/25", description="Fid Bkg Svc LLC Moneyline", amount=500.00),
        ]
    )
    fake_classifier = FakeClassifier(
        mapping={
            "City of Napervil UT Bill": ClassificationResult(
                exclusion_choice="other",
                category_choice="utility expense",
            ),
            "Fid Bkg Svc LLC Moneyline": ClassificationResult(
                exclusion_choice="investment",
                category_choice="other",
            ),
        }
    )

    pipeline = ExpensePipeline(
        settings=settings,
        llm_client=fake_llm,
        classifier=fake_classifier,
        storage=gcs_storage,
        pdf_extractor=lambda _: "10/24 City of Napervil UT Bill 289.78",
    )

    total_sum, withdrawals = await pipeline.process_all_statements()

    assert total_sum == 289.78
    assert len(withdrawals) == 1
    assert withdrawals[0].category == "utility expense"

    assert json.loads(bucket_store["transactions/20251125-8506.json"][0].decode("utf-8")) == [
        {
            "date": "10/24",
            "description": "City of Napervil UT Bill",
            "amount": 289.78,
            "direction": "debit",
            "statement_section": None,
            "category": "utility expense",
            "iso_date": "2025-10-24",
            "statement_id": "20251125-8506",
        }
    ]
    assert json.loads(bucket_store["year_total/20251125-8506.json"][0].decode("utf-8")) == {
        "statement_id": "20251125-8506",
        "statement_total": 289.78,
        "year_total": 289.78,
    }
    assert "transactions_audit/20251125-8506.json" in bucket_store
    csv_lines = bucket_store["transactions/total_withdrawals.csv"][0].decode("utf-8").splitlines()
    assert csv_lines == [
        "date,description,amount,category,iso_date,statement_id,direction,statement_section",
        "10/24,City of Napervil UT Bill,289.78,utility expense,2025-10-24,20251125-8506,debit,",
    ]


def test_gcs_run_storage_analytics_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _make_gcs_settings(tmp_path, monkeypatch)
    fake_client = FakeGCSClient()
    bucket_store = fake_client._bucket_store("my-gcs-bucket")
    bucket_store["transactions/20250124-8506.json"] = (
        json.dumps(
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
        "application/json",
    )
    bucket_store["transactions/nested/ignore.json"] = (b"[]", "application/json")
    bucket_store["transactions_audit/20250124-8506.json"] = (
        json.dumps(
            [
                {
                    "date": "01/10",
                    "iso_date": "2025-01-10",
                    "statement_id": "20250124-8506",
                    "description": "City Utility PPD ID: 123456",
                    "amount": 150.0,
                    "excluded": False,
                    "exclusion_choice": "other",
                    "category_choice": "utility expense",
                }
            ]
        ).encode("utf-8"),
        "application/json",
    )

    storage = GCSStorage(
        settings=settings, gcs_client=fake_client, tmp_dir=tmp_path / "gcs_tmp"
    )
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
        report = run_storage_analytics(storage, settings)
    assert report["mode"] == "analyze"
    assert report["storage_backend"] == "gcs"
    assert report["total_transactions"] == 1
    assert report["audit_records_loaded"] == 1
    for key in (
        "analytics/merchants.json",
        "analytics/yearly_summary.json",
        "analytics/recurring_series.json",
        "analytics/needs_review.json",
        "analytics/forecast.json",
        "analytics/expenses.db",
    ):
        assert key in bucket_store, f"Missing {key} in GCS bucket"
    assert bucket_store["analytics/expenses.db"][1] == "application/x-sqlite3"
    assert bucket_store["analytics/expenses.db"][0].startswith(b"SQLite format 3")


def test_gcs_run_storage_visuals_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _make_gcs_settings(tmp_path, monkeypatch)
    fake_client = FakeGCSClient()
    bucket_store = fake_client._bucket_store("my-gcs-bucket")
    bucket_store["transactions/20250124-8506.json"] = (
        json.dumps(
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
        "application/json",
    )

    storage = GCSStorage(
        settings=settings, gcs_client=fake_client, tmp_dir=tmp_path / "gcs_tmp"
    )
    report = run_storage_visuals(storage, settings, year="2025")
    assert report["mode"] == "visualize"
    assert report["storage_backend"] == "gcs"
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
        assert key in bucket_store, f"Missing {key} in GCS bucket"
        assert bucket_store[key][1] == expected_ct
