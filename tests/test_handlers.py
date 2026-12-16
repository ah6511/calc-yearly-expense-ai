"""Unit and Functions Framework integration tests for AWS Lambda and GCP Cloud Run handlers."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import functions_framework
import pytest
from handlers.cloud_run_handler import cloud_run_gcs_event_handler, cloud_run_handler
from handlers.lambda_handler import lambda_handler
from tests.conftest import FakeClassifier, FakeLLMClient

from expense_ai.config import Settings
from expense_ai.models import ClassificationResult, Transaction
from expense_ai.pipeline import ExpensePipeline, run_expense_pipeline
from expense_ai.storage.local import LocalStorage

REPO_ROOT = Path(__file__).resolve().parents[1]


def _build_local_pipeline(tmp_path: Path, *, single_file_mode: bool = False) -> tuple[Settings, ExpensePipeline]:
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    (pdf_dir / "20251125-statements-8506-.pdf").write_bytes(b"%PDF-1.4 nov")
    (pdf_dir / "20251222-statements-8506-.pdf").write_bytes(b"%PDF-1.4 dec")

    settings = Settings(
        _env_file=None,
        run_env="local",
        base_dir=tmp_path,
        single_file_mode=single_file_mode,
        single_file_mode_pdf_name="20251125-statements-8506-.pdf",
        llm_provider="gemini",
        gemini_api_key="gem-test-key",  # type: ignore[arg-type]
        typesafe_api_key="ts_test_key",  # type: ignore[arg-type]
    )
    storage = LocalStorage(settings=settings, base_dir=tmp_path)
    fake_llm = FakeLLMClient(
        transactions=[
            Transaction(date="10/24", description="City of Napervil UT Bill", amount=100.00),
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
        storage=storage,
        pdf_extractor=lambda _: "10/24 City of Napervil UT Bill 100.00",
    )
    return settings, pipeline


def test_run_expense_pipeline_batch_and_single_file(tmp_path: Path) -> None:
    settings, pipeline = _build_local_pipeline(tmp_path, single_file_mode=False)

    batch_summary = run_expense_pipeline(settings=settings, pipeline=pipeline)
    assert batch_summary == {
        "total_expense": 200.0,
        "transactions_count": 2,
    }

    single_summary = run_expense_pipeline(
        settings=settings,
        pdf_name="20251125-statements-8506-.pdf",
        pipeline=pipeline,
    )
    assert single_summary == {
        "statement_id": "20251125",
        "total_expense": 100.0,
        "transactions_count": 1,
    }


def test_lambda_handler_batch_and_event_pdf_override() -> None:
    expected_batch = {"total_expense": 200.0, "transactions_count": 2}
    with patch("handlers.lambda_handler.run_expense_pipeline", return_value=expected_batch) as mock_run:
        assert lambda_handler({}) == expected_batch
    mock_run.assert_called_once_with(pdf_name=None)

    expected_single = {
        "statement_id": "20251125",
        "total_expense": 100.0,
        "transactions_count": 1,
    }
    with patch("handlers.lambda_handler.run_expense_pipeline", return_value=expected_single) as mock_run:
        assert lambda_handler({"pdf": "20251125-statements-8506-.pdf"}) == expected_single
    mock_run.assert_called_once_with(pdf_name="20251125-statements-8506-.pdf")


def test_cloud_run_handler_direct_invocation() -> None:
    expected = {"total_expense": 329.36, "transactions_count": 2}
    with patch("expense_ai.pipeline.run_expense_pipeline", return_value=expected) as mock_run:
        body, status = cloud_run_handler()
    assert status == 200
    assert body == expected
    mock_run.assert_called_once_with(pdf_name=None)


@pytest.mark.parametrize(
    "source_path",
    [
        str(REPO_ROOT / "handlers" / "cloud_run_handler.py"),
        str(REPO_ROOT / "main.py"),
    ],
)
def test_cloud_run_http_function_via_functions_framework(source_path: str) -> None:
    app = functions_framework.create_app(target="cloud_run_handler", source=source_path)
    client = app.test_client()

    batch_result = {"total_expense": 200.0, "transactions_count": 2}
    with patch("expense_ai.pipeline.run_expense_pipeline", return_value=batch_result) as mock_batch:
        resp = client.post("/", json={})
        assert resp.status_code == 200
        assert resp.get_json() == batch_result

        # Empty body POST defaults to settings mode
        resp_empty = client.post("/")
        assert resp_empty.status_code == 200
        assert resp_empty.get_json() == batch_result
    assert mock_batch.call_count == 2
    mock_batch.assert_called_with(pdf_name=None)

    single_result = {
        "statement_id": "20251125",
        "total_expense": 100.0,
        "transactions_count": 1,
    }
    with patch("expense_ai.pipeline.run_expense_pipeline", return_value=single_result) as mock_run:
        resp_body = client.post("/", json={"pdf": "20251125-statements-8506-.pdf"})
        assert resp_body.status_code == 200
        assert resp_body.get_json() == single_result

        resp_query = client.get("/?pdf=20251125-statements-8506-.pdf")
        assert resp_query.status_code == 200
        assert resp_query.get_json() == single_result

    assert mock_run.call_count == 2
    mock_run.assert_called_with(pdf_name="20251125-statements-8506-.pdf")

    # Validation errors
    resp_invalid_json = client.post("/", data="{not-json", content_type="application/json")
    assert resp_invalid_json.status_code == 400

    resp_non_object = client.post("/", json=["not-an-object"])
    assert resp_non_object.status_code == 400

    resp_blank_pdf = client.post("/", json={"pdf": "   "})
    assert resp_blank_pdf.status_code == 400

    resp_blank_query = client.get("/?pdf=")
    assert resp_blank_query.status_code == 400

    resp_method = client.delete("/")
    assert resp_method.status_code == 405


def test_cloud_run_gcs_event_handler_filters_and_processes(tmp_path: Path) -> None:
    gcp_settings = Settings(
        _env_file=None,
        run_env="cloud",
        cloud_provider="gcp",
        gcs_bucket_name="my-expense-gcs-bucket",
        base_dir=tmp_path,
    )
    single_result = {
        "statement_id": "20251125",
        "total_expense": 289.78,
        "transactions_count": 1,
    }

    # Matching statement PDF under pdfs/ triggers pipeline
    pdf_event = SimpleNamespace(
        data={
            "bucket": "my-expense-gcs-bucket",
            "name": "pdfs/20251125-statements-8506-.pdf",
        }
    )
    with (
        patch("expense_ai.config.get_settings", return_value=gcp_settings),
        patch(
            "expense_ai.pipeline.run_expense_pipeline",
            return_value=single_result,
        ) as mock_run,
    ):
        result = cloud_run_gcs_event_handler(pdf_event)

    assert result == single_result
    mock_run.assert_called_once_with(
        settings=gcp_settings,
        pdf_name="pdfs/20251125-statements-8506-.pdf",
    )

    # Output artifacts & non-PDFs are ignored to prevent infinite trigger loops
    for ignored_name in (
        "transactions/20251125.json",
        "year_total/20251125.json",
        "transactions/total_withdrawals.csv",
        "pdfs/notes.txt",
        "other/20251125-statements-8506-.pdf",
    ):
        ignored_event = SimpleNamespace(
            data={"bucket": "my-expense-gcs-bucket", "name": ignored_name}
        )
        with (
            patch("expense_ai.config.get_settings", return_value=gcp_settings),
            patch("expense_ai.pipeline.run_expense_pipeline") as mock_run,
        ):
            res = cloud_run_gcs_event_handler(ignored_event)
        assert res["status"] == "ignored"
        assert res["reason"] == "not_statement_pdf"
        mock_run.assert_not_called()

    # Different bucket is ignored
    other_bucket_event = SimpleNamespace(
        data={
            "bucket": "unrelated-bucket",
            "name": "pdfs/20251125-statements-8506-.pdf",
        }
    )
    with (
        patch("expense_ai.config.get_settings", return_value=gcp_settings),
        patch("expense_ai.pipeline.run_expense_pipeline") as mock_run,
    ):
        res = cloud_run_gcs_event_handler(other_bucket_event)
    assert res["status"] == "ignored"
    assert res["reason"] == "bucket_mismatch"
    mock_run.assert_not_called()

    # Non-dict data raises ValueError
    with pytest.raises(ValueError, match="CloudEvent data must be a JSON object"):
        cloud_run_gcs_event_handler(SimpleNamespace(data="invalid"))


@pytest.mark.parametrize(
    "source_path",
    [
        str(REPO_ROOT / "handlers" / "cloud_run_handler.py"),
        str(REPO_ROOT / "main.py"),
    ],
)
def test_cloud_run_gcs_event_handler_via_functions_framework(
    tmp_path: Path, source_path: str
) -> None:
    gcp_settings = Settings(
        _env_file=None,
        run_env="cloud",
        cloud_provider="gcp",
        gcs_bucket_name="my-expense-gcs-bucket",
        base_dir=tmp_path,
    )
    app = functions_framework.create_app(
        target="cloud_run_gcs_event_handler",
        source=source_path,
    )
    client = app.test_client()

    with (
        patch("expense_ai.config.get_settings", return_value=gcp_settings),
        patch(
            "expense_ai.pipeline.run_expense_pipeline",
            return_value={
                "statement_id": "20251125",
                "total_expense": 289.78,
                "transactions_count": 1,
            },
        ) as mock_run,
    ):
        resp = client.post(
            "/",
            headers={
                "ce-specversion": "1.0",
                "ce-id": "evt-123",
                "ce-source": "//storage.googleapis.com/projects/_/buckets/my-expense-gcs-bucket",
                "ce-type": "google.cloud.storage.object.v1.finalized",
            },
            json={
                "bucket": "my-expense-gcs-bucket",
                "name": "pdfs/20251125-statements-8506-.pdf",
            },
        )

    assert resp.status_code == 200
    mock_run.assert_called_once_with(
        settings=gcp_settings,
        pdf_name="pdfs/20251125-statements-8506-.pdf",
    )
