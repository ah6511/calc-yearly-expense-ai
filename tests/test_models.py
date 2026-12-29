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
    resolve_reporting_month,
    resolve_reporting_year,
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


def test_resolve_reporting_year_and_month_prefer_statement_period() -> None:
    # Rollover Dec transaction inside Jan 2024 statement groups under 2024-01
    assert resolve_reporting_year("20240124-8506", "2023-12-30") == "2024"
    assert resolve_reporting_month("20240124-8506", "2023-12-30") == "01"
    # Fallback to iso_date when statement_id is missing or non-numeric
    assert resolve_reporting_year(None, "2025-03-14") == "2025"
    assert resolve_reporting_month(None, "2025-03-14") == "03"
    assert resolve_reporting_year("legacy-stmt", "2024-07-01") == "2024"
    assert resolve_reporting_month("legacy-stmt", "2024-07-01") == "07"
    assert resolve_reporting_year(None, None) is None
    assert resolve_reporting_month(None, None) is None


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


def _clear_runtime_env(monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_settings_resolves_storage_from_runtime_and_cloud_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_runtime_env(monkeypatch)

    # Default is local -> always uses local storage
    s_default = Settings(_env_file=None, base_dir=tmp_path)
    assert s_default.run_env == "local"
    assert s_default.is_local is True
    assert s_default.is_cloud is False
    assert s_default.storage_backend == "local"

    # Running locally ALWAYS uses local storage even if cloud provider & buckets are set
    s_local_with_cloud_fields = Settings(
        _env_file=None,
        run_env="local",
        cloud_provider="aws",
        s3_bucket_name="my-s3-bucket",
        gcs_bucket_name="my-gcs-bucket",
        base_dir=tmp_path,
    )
    assert s_local_with_cloud_fields.storage_backend == "local"

    # Running on cloud with AWS -> uses S3 storage
    s_aws = Settings(
        _env_file=None,
        run_env="cloud",
        cloud_provider="aws",
        s3_bucket_name="s3://my-aws-bucket/",
        base_dir=tmp_path,
    )
    assert s_aws.is_cloud is True
    assert s_aws.storage_backend == "s3"
    assert s_aws.resolved_s3_bucket_name == "my-aws-bucket"

    # Running on cloud with GCP -> uses GCS storage
    s_gcp = Settings(
        _env_file=None,
        run_env="cloud",
        cloud_provider="gcp",
        gcs_bucket_name="gs://my-gcs-bucket/",
        base_dir=tmp_path,
    )
    assert s_gcp.is_cloud is True
    assert s_gcp.storage_backend == "gcs"
    assert s_gcp.resolved_gcs_bucket_name == "my-gcs-bucket"

    # Running on cloud without CLOUD_PROVIDER is rejected
    with pytest.raises(ValidationError, match="CLOUD_PROVIDER"):
        Settings(_env_file=None, run_env="cloud", base_dir=tmp_path)

    # Unsupported cloud provider is rejected
    with pytest.raises(ValidationError):
        Settings(_env_file=None, run_env="cloud", cloud_provider="azure", base_dir=tmp_path)  # type: ignore[arg-type]


def test_settings_env_aliases_and_normalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_runtime_env(monkeypatch)

    monkeypatch.setenv("RUN_ENV", " CLOUD ")
    monkeypatch.setenv("CLOUD_PROVIDER", " GCP ")
    monkeypatch.setenv("GCS_BUCKET_NAME", " gs://my-bucket/ ")
    monkeypatch.setenv("S3_BUCKET_NAME", " s3://my-s3-bucket/ ")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "proj-from-google-env")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "   ")
    s_gcp = Settings(_env_file=None, base_dir=tmp_path)
    assert s_gcp.run_env == "cloud"
    assert s_gcp.cloud_provider == "gcp"
    assert s_gcp.storage_backend == "gcs"
    assert s_gcp.resolved_gcs_bucket_name == "my-bucket"
    assert s_gcp.resolved_s3_bucket_name == "my-s3-bucket"
    assert s_gcp.gcp_project == "proj-from-google-env"
    assert s_gcp.google_application_credentials is None

    monkeypatch.setenv("GCP_PROJECT", "proj-from-gcp-env")
    assert Settings(_env_file=None, base_dir=tmp_path).gcp_project == "proj-from-gcp-env"

    monkeypatch.setenv("GCS_PROJECT", "proj-from-gcs-env")
    assert Settings(_env_file=None, base_dir=tmp_path).gcp_project == "proj-from-gcs-env"

    # Blank RUN_ENV defaults cleanly to local
    monkeypatch.setenv("RUN_ENV", "   ")
    monkeypatch.setenv("CLOUD_PROVIDER", "   ")
    s_blank = Settings(_env_file=None, base_dir=tmp_path)
    assert s_blank.run_env == "local"
    assert s_blank.cloud_provider is None
    assert s_blank.storage_backend == "local"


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
