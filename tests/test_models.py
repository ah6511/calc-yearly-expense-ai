"""Unit tests for domain models and settings."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from expense_ai.config import Settings
from expense_ai.models import (
    CategorizedTransaction,
    ClassificationResult,
    Transaction,
)


def test_transaction_amount_always_positive() -> None:
    tx = Transaction(date="10/24", description="City of Napervil UT Bill", amount=-289.78)
    assert tx.amount == 289.78

    cat_tx = CategorizedTransaction(
        date="10/29",
        description="Chase Credit Crd Autopay",
        amount=-39.58,
        category="credit_card_payment",
    )
    assert cat_tx.amount == 39.58


def test_classification_result_should_exclude() -> None:
    keep = ClassificationResult(exclusion_choice="other", category_choice="utility_payment")
    assert keep.should_exclude is False

    exclude = ClassificationResult(exclusion_choice="investment", category_choice="other")
    assert exclude.should_exclude is True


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

