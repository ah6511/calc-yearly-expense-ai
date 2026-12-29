"""Unit tests for dynamic JSON criteria loading and TypeSafeClassifier integration."""

import io
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError
from google.api_core.exceptions import Forbidden, NotFound

from expense_ai.classification import (
    CATEGORY_CRITERIA,
    EXCLUSION_CRITERIA,
    TypeSafeClassifier,
    load_category_criteria,
    load_exclusion_criteria,
)
from expense_ai.config import Settings


def test_default_criteria_files_loaded() -> None:
    exclusions = load_exclusion_criteria()
    categories = load_category_criteria()

    assert exclusions == EXCLUSION_CRITERIA
    assert categories == CATEGORY_CRITERIA
    assert "other" in exclusions
    assert "tuition payment" in exclusions
    assert "utility expense" in categories


def test_load_criteria_from_custom_base_dir(tmp_path: Path) -> None:
    criterias_dir = tmp_path / "criterias"
    criterias_dir.mkdir()
    (criterias_dir / "exclusions.json").write_text(
        json.dumps({"refund": "Refund transaction", "other": "Regular expense"}),
        encoding="utf-8",
    )
    (criterias_dir / "categories.json").write_text(
        json.dumps({"groceries": "Grocery store", "other": "Other"}),
        encoding="utf-8",
    )

    settings = Settings(_env_file=None, run_env="local", base_dir=tmp_path)
    classifier = TypeSafeClassifier(settings=settings)
    questions = classifier._build_questions()

    assert questions["exclude"].criteria == {
        "refund": "Refund transaction",
        "other": "Regular expense",
    }
    assert questions["category"].criteria == {
        "groceries": "Grocery store",
        "other": "Other",
    }


def test_load_criteria_rejects_invalid_json(tmp_path: Path) -> None:
    criterias_dir = tmp_path / "criterias"
    criterias_dir.mkdir()
    (criterias_dir / "exclusions.json").write_text("{}", encoding="utf-8")

    settings = Settings(_env_file=None, run_env="local", base_dir=tmp_path)
    with pytest.raises(ValueError, match="non-empty JSON object"):
        load_exclusion_criteria(settings)

    (criterias_dir / "exclusions.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid criteria JSON"):
        load_exclusion_criteria(settings)


def test_load_criteria_from_s3_and_fallback_on_missing(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        run_env="cloud",
        cloud_provider="aws",
        s3_bucket_name="my-expense-bucket",
        base_dir=tmp_path,
    )

    fake_s3 = MagicMock()
    fake_s3.get_object.return_value = {
        "Body": io.BytesIO(json.dumps({"custom_excl": "Custom", "other": "Keep"}).encode("utf-8"))
    }
    with patch("boto3.client", return_value=fake_s3):
        loaded = load_exclusion_criteria(settings)

    fake_s3.get_object.assert_called_once_with(
        Bucket="my-expense-bucket", Key="criterias/exclusions.json"
    )
    assert loaded == {"custom_excl": "Custom", "other": "Keep"}

    # Missing S3 key falls back cleanly to bundled local criterias/categories.json
    missing_s3 = MagicMock()
    missing_s3.get_object.side_effect = ClientError(
        {"Error": {"Code": "NoSuchKey", "Message": "Not found"}}, "GetObject"
    )
    with patch("boto3.client", return_value=missing_s3):
        fallback = load_category_criteria(settings)

    assert fallback == CATEGORY_CRITERIA


def test_load_criteria_from_gcs_and_fallback_on_missing(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        run_env="cloud",
        cloud_provider="gcp",
        gcs_bucket_name="my-gcs-expense-bucket",
        base_dir=tmp_path,
    )

    fake_blob = MagicMock()
    fake_blob.download_as_text.return_value = json.dumps(
        {"custom_gcs_excl": "Custom GCS", "other": "Keep"}
    )
    fake_bucket = MagicMock()
    fake_bucket.blob.return_value = fake_blob
    fake_gcs = MagicMock()
    fake_gcs.bucket.return_value = fake_bucket

    with patch("expense_ai.storage.gcs.create_gcs_client", return_value=fake_gcs):
        loaded = load_exclusion_criteria(settings)

    fake_gcs.bucket.assert_called_once_with("my-gcs-expense-bucket")
    fake_bucket.blob.assert_called_once_with("criterias/exclusions.json")
    fake_blob.download_as_text.assert_called_once_with(encoding="utf-8")
    assert loaded == {"custom_gcs_excl": "Custom GCS", "other": "Keep"}

    # Missing GCS blob falls back cleanly to bundled local criterias/categories.json
    missing_blob = MagicMock()
    missing_blob.download_as_text.side_effect = NotFound("Not found")
    missing_bucket = MagicMock()
    missing_bucket.blob.return_value = missing_blob
    missing_gcs = MagicMock()
    missing_gcs.bucket.return_value = missing_bucket

    with patch("expense_ai.storage.gcs.create_gcs_client", return_value=missing_gcs):
        fallback = load_category_criteria(settings)

    assert fallback == CATEGORY_CRITERIA

    # Non-NotFound GCS errors (e.g. Forbidden) propagate explicitly
    forbidden_blob = MagicMock()
    forbidden_blob.download_as_text.side_effect = Forbidden("Access denied")
    forbidden_bucket = MagicMock()
    forbidden_bucket.blob.return_value = forbidden_blob
    forbidden_gcs = MagicMock()
    forbidden_gcs.bucket.return_value = forbidden_bucket

    with (
        patch("expense_ai.storage.gcs.create_gcs_client", return_value=forbidden_gcs),
        pytest.raises(Forbidden),
    ):
        load_exclusion_criteria(settings)


def test_load_criteria_uses_local_when_run_env_is_local(tmp_path: Path) -> None:
    criterias_dir = tmp_path / "criterias"
    criterias_dir.mkdir()
    (criterias_dir / "exclusions.json").write_text(
        json.dumps({"local_only": "Local rule", "other": "Keep"}),
        encoding="utf-8",
    )

    # Even with cloud_provider and bucket names configured, run_env="local" never queries cloud
    settings = Settings(
        _env_file=None,
        run_env="local",
        cloud_provider="gcp",
        s3_bucket_name="my-s3-bucket",
        gcs_bucket_name="my-gcs-bucket",
        base_dir=tmp_path,
    )
    with (
        patch("boto3.client") as mock_boto,
        patch("expense_ai.storage.gcs.create_gcs_client") as mock_gcs,
    ):
        loaded = load_exclusion_criteria(settings)

    assert loaded == {"local_only": "Local rule", "other": "Keep"}
    mock_boto.assert_not_called()
    mock_gcs.assert_not_called()


def test_criteria_module_import_is_lazy_and_validates_attr_names(tmp_path: Path) -> None:
    import importlib
    import subprocess
    import sys

    import expense_ai.classification as classification_pkg
    import expense_ai.classification.criteria as criteria_mod

    # Reloading criteria in a temp directory without criterias/ must not fail at import time
    src_root = Path(__file__).resolve().parents[1] / "src"
    code = (
        "import sys, os; "
        f"os.chdir({str(tmp_path)!r}); "
        f"sys.path.insert(0, {str(src_root)!r}); "
        "import pathlib; "
        "orig = pathlib.Path.is_file; "
        "pathlib.Path.is_file = lambda self: False if 'criterias' in str(self) else orig(self); "
        "import expense_ai.classification; "
        "import expense_ai.classification.criteria; "
        "print('IMPORT_OK')"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert "IMPORT_OK" in proc.stdout

    # Lazy attributes resolve via __getattr__ on both modules
    importlib.reload(criteria_mod)
    assert criteria_mod.EXCLUSION_CRITERIA == load_exclusion_criteria()
    assert criteria_mod.CATEGORY_CRITERIA == load_category_criteria()
    assert classification_pkg.EXCLUSION_CRITERIA == load_exclusion_criteria()
    assert classification_pkg.CATEGORY_CRITERIA == load_category_criteria()

    with pytest.raises(AttributeError):
        _ = criteria_mod.DOES_NOT_EXIST
    with pytest.raises(AttributeError):
        _ = classification_pkg.DOES_NOT_EXIST
