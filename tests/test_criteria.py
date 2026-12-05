"""Unit tests for dynamic JSON criteria loading and TypeSafeClassifier integration."""

import io
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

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

    settings = Settings(_env_file=None, storage_backend="local", base_dir=tmp_path)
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

    settings = Settings(_env_file=None, storage_backend="local", base_dir=tmp_path)
    with pytest.raises(ValueError, match="non-empty JSON object"):
        load_exclusion_criteria(settings)

    (criterias_dir / "exclusions.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid criteria JSON"):
        load_exclusion_criteria(settings)


def test_load_criteria_from_s3_and_fallback_on_missing(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        storage_backend="s3",
        bucket_name="my-expense-bucket",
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
