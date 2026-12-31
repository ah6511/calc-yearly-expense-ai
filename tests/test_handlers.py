"""Unit and Functions Framework integration tests for AWS Lambda and GCP Cloud Run handlers."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import functions_framework
import pytest
from handlers.cloud_run_handler import cloud_run_gcs_event_handler, cloud_run_handler
from handlers.cloud_run_handler import main as cloud_run_main
from handlers.lambda_handler import lambda_handler
from handlers.lambda_handler import main as lambda_main
from tests.conftest import FakeClassifier, FakeLLMClient

from expense_ai.config import Settings
from expense_ai.models import ClassificationResult, Transaction
from expense_ai.pipeline import ExpensePipeline, run_expense_pipeline
from expense_ai.storage.local import LocalStorage

REPO_ROOT = Path(__file__).resolve().parents[1]


def _build_local_pipeline(
    tmp_path: Path, *, single_file_mode: bool = False
) -> tuple[Settings, ExpensePipeline]:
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


def test_run_expense_pipeline_modes(tmp_path: Path) -> None:
    settings, pipeline = _build_local_pipeline(tmp_path, single_file_mode=False)

    batch_summary = run_expense_pipeline(settings=settings, pipeline=pipeline)
    assert batch_summary == {
        "total_expense": 200.0,
        "transactions_count": 2,
    }

    single_summary = run_expense_pipeline(
        settings=settings,
        mode="calculate",
        pdf_name="20251125-statements-8506-.pdf",
        pipeline=pipeline,
    )
    assert single_summary == {
        "statement_id": "20251125-8506",
        "total_expense": 100.0,
        "transactions_count": 1,
    }

    analytics_summary = run_expense_pipeline(
        settings=settings,
        mode="analyze",
        confidence_threshold=0.85,
        pipeline=pipeline,
    )
    assert analytics_summary["mode"] == "analyze"
    assert analytics_summary["storage_backend"] == "local"
    assert analytics_summary["statements_loaded"] == 2
    assert analytics_summary["total_transactions"] == 2
    assert Path(analytics_summary["artifacts"]["database"]).is_file()
    assert json.loads(
        Path(analytics_summary["artifacts"]["yearly_summary"]).read_text(encoding="utf-8")
    )["years"]["2025"]["total"] == 200.0

    visual_summary = run_expense_pipeline(
        settings=settings,
        mode="visualize",
        year="2025",
        enable_ai_images=False,
        pipeline=pipeline,
    )
    assert visual_summary["mode"] == "visualize"
    assert visual_summary["storage_backend"] == "local"
    assert visual_summary["focus_year"] == "2025"
    assert visual_summary["ai_backdrops_used"] == 0
    assert "html" not in visual_summary
    assert Path(visual_summary["artifacts"]["dashboard"]).is_file()
    assert Path(visual_summary["artifacts"]["expense_wrapped"]).is_file()

    visual_html_summary = run_expense_pipeline(
        settings=settings,
        mode="visualize",
        year="2025",
        enable_ai_images=False,
        include_html=True,
        pipeline=pipeline,
    )
    assert "<!DOCTYPE html>" in visual_html_summary["html"]["broadsheet"]
    assert "<!DOCTYPE html>" in visual_html_summary["html"]["dashboard"]

    with pytest.raises(ValueError, match="Invalid mode"):
        run_expense_pipeline(settings=settings, mode="unknown", pipeline=pipeline)

    with pytest.raises(ValueError, match="Invalid mode"):
        run_expense_pipeline(settings=settings, mode="pipeline", pipeline=pipeline)

    with pytest.raises(ValueError, match="Invalid mode"):
        run_expense_pipeline(settings=settings, mode="analytics", pipeline=pipeline)

    with pytest.raises(ValueError, match="Invalid mode"):
        run_expense_pipeline(settings=settings, mode="visual", pipeline=pipeline)

    with pytest.raises(ValueError, match="cannot be used when mode is 'analyze'"):
        run_expense_pipeline(
            settings=settings,
            mode="analyze",
            pdf_name="20251125-statements-8506-.pdf",
            pipeline=pipeline,
        )

    with pytest.raises(ValueError, match="cannot be used when mode is 'visualize'"):
        run_expense_pipeline(
            settings=settings,
            mode="visualize",
            pdf_name="20251125-statements-8506-.pdf",
            pipeline=pipeline,
        )

    with pytest.raises(ValueError, match="'year' must be a 4-digit year string"):
        run_expense_pipeline(settings=settings, mode="visualize", year="25", pipeline=pipeline)

    with pytest.raises(ValueError, match="confidence_threshold"):
        run_expense_pipeline(
            settings=settings,
            mode="analyze",
            confidence_threshold=True,
            pipeline=pipeline,
        )

    with pytest.raises(ValueError, match="'enable_ai_images' must be a boolean"):
        run_expense_pipeline(
            settings=settings,
            mode="visualize",
            enable_ai_images="yes",  # type: ignore[arg-type]
            pipeline=pipeline,
        )


def test_lambda_handler_pipeline_analytics_and_visual_modes() -> None:
    expected_batch = {"total_expense": 200.0, "transactions_count": 2}
    with patch("handlers.lambda_handler.run_expense_pipeline", return_value=expected_batch) as mock_run:
        assert lambda_handler({}) == expected_batch
    mock_run.assert_called_once_with(
        mode="calculate",
        pdf_name=None,
        confidence_threshold=0.80,
        year=None,
        enable_ai_images=False,
    )

    expected_single = {
        "statement_id": "20251125-8506",
        "total_expense": 100.0,
        "transactions_count": 1,
    }
    with patch("handlers.lambda_handler.run_expense_pipeline", return_value=expected_single) as mock_run:
        assert (
            lambda_handler({"mode": "calculate", "pdf": "20251125-statements-8506-.pdf"})
            == expected_single
        )
    mock_run.assert_called_once_with(
        mode="calculate",
        pdf_name="20251125-statements-8506-.pdf",
        confidence_threshold=0.80,
        year=None,
        enable_ai_images=False,
    )

    expected_analytics = {"mode": "analyze", "total_transactions": 2}
    with patch(
        "handlers.lambda_handler.run_expense_pipeline", return_value=expected_analytics
    ) as mock_run:
        assert (
            lambda_handler({"mode": "ANALYZE", "confidence_threshold": 0.9})
            == expected_analytics
        )
    mock_run.assert_called_once_with(
        mode="analyze",
        pdf_name=None,
        confidence_threshold=0.9,
        year=None,
        enable_ai_images=False,
    )

    expected_visual = {"mode": "visualize", "focus_year": "2025"}
    with patch(
        "handlers.lambda_handler.run_expense_pipeline", return_value=expected_visual
    ) as mock_run:
        assert (
            lambda_handler({"mode": "visualize", "year": 2025, "ai_visuals": True})
            == expected_visual
        )
    mock_run.assert_called_once_with(
        mode="visualize",
        pdf_name=None,
        confidence_threshold=0.80,
        year="2025",
        enable_ai_images=True,
    )

    with pytest.raises(ValueError, match="Invalid 'mode'"):
        lambda_handler({"mode": "report"})

    with pytest.raises(ValueError, match="Invalid 'mode'"):
        lambda_handler({"mode": "pipeline"})

    with pytest.raises(ValueError, match="Invalid 'mode'"):
        lambda_handler({"mode": "analytics"})

    with pytest.raises(ValueError, match="Invalid 'mode'"):
        lambda_handler({"mode": "visual"})

    with pytest.raises(ValueError, match="cannot be used when mode is 'analyze'"):
        lambda_handler({"mode": "analyze", "pdf": "20251125-statements-8506-.pdf"})

    with pytest.raises(ValueError, match="cannot be used when mode is 'visualize'"):
        lambda_handler({"mode": "visualize", "pdf": "20251125-statements-8506-.pdf"})

    with pytest.raises(ValueError, match="'year' must be a 4-digit year string"):
        lambda_handler({"mode": "visualize", "year": True})

    with pytest.raises(ValueError, match="'enable_ai_images' must be a boolean"):
        lambda_handler({"mode": "visualize", "enable_ai_images": "true"})

    with pytest.raises(ValueError, match="confidence_threshold"):
        lambda_handler({"mode": "analyze", "confidence_threshold": 1.5})

    with pytest.raises(ValueError, match="confidence_threshold"):
        lambda_handler({"mode": "analyze", "confidence_threshold": True})

    with pytest.raises(ValueError, match="'pdf' must be a non-empty string"):
        lambda_handler({"pdf": "   "})


def test_lambda_handler_main_cli_event_parsing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sample_result = {"ok": True}

    with patch("handlers.lambda_handler.lambda_handler", return_value=sample_result) as mock_lh:
        assert lambda_main([]) == sample_result
    mock_lh.assert_called_once_with({})
    assert json.loads(capsys.readouterr().out) == sample_result

    with patch("handlers.lambda_handler.lambda_handler", return_value=sample_result) as mock_lh:
        lambda_main(["--event", '{"mode": "analyze", "confidence_threshold": 0.9}'])
    mock_lh.assert_called_once_with({"mode": "analyze", "confidence_threshold": 0.9})
    capsys.readouterr()

    with patch("handlers.lambda_handler.lambda_handler", return_value=sample_result) as mock_lh:
        lambda_main(['{"mode": "calculate", "pdf": "20251125-statements-8506-.pdf"}'])
    mock_lh.assert_called_once_with(
        {"mode": "calculate", "pdf": "20251125-statements-8506-.pdf"}
    )
    capsys.readouterr()

    with patch("handlers.lambda_handler.lambda_handler", return_value=sample_result) as mock_lh:
        lambda_main(["--mode", "visualize", "--year", "2025", "--ai-visuals"])
    mock_lh.assert_called_once_with(
        {"mode": "visualize", "year": "2025", "enable_ai_images": True}
    )
    capsys.readouterr()

    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps({"mode": "calculate"}), encoding="utf-8")
    with patch("handlers.lambda_handler.lambda_handler", return_value=sample_result) as mock_lh:
        lambda_main(
            [
                "--event-file",
                str(event_file),
                "--mode",
                "analyze",
                "--confidence-threshold",
                "0.85",
            ]
        )
    mock_lh.assert_called_once_with({"mode": "analyze", "confidence_threshold": 0.85})
    capsys.readouterr()

    with pytest.raises(SystemExit):
        lambda_main(["--event", "{not json"])

    with pytest.raises(SystemExit):
        lambda_main(["--event", "[]"])

    with pytest.raises(SystemExit):
        lambda_main(["--event", "{}", "--event-file", str(event_file)])


def test_cloud_run_handler_direct_invocation() -> None:
    expected = {"total_expense": 329.36, "transactions_count": 2}
    with patch("expense_ai.pipeline.run_expense_pipeline", return_value=expected) as mock_run:
        body, status = cloud_run_handler()
    assert status == 200
    assert body == expected
    mock_run.assert_called_once_with(
        mode="calculate",
        pdf_name=None,
        confidence_threshold=0.80,
        year=None,
        enable_ai_images=False,
    )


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

        resp_empty = client.post("/")
        assert resp_empty.status_code == 200
        assert resp_empty.get_json() == batch_result
    assert mock_batch.call_count == 2
    mock_batch.assert_called_with(
        mode="calculate",
        pdf_name=None,
        confidence_threshold=0.80,
        year=None,
        enable_ai_images=False,
    )

    single_result = {
        "statement_id": "20251125-8506",
        "total_expense": 100.0,
        "transactions_count": 1,
    }
    with patch("expense_ai.pipeline.run_expense_pipeline", return_value=single_result) as mock_run:
        resp_body = client.post(
            "/", json={"mode": "calculate", "pdf": "20251125-statements-8506-.pdf"}
        )
        assert resp_body.status_code == 200
        assert resp_body.get_json() == single_result

        resp_query = client.get("/?pdf=20251125-statements-8506-.pdf")
        assert resp_query.status_code == 200
        assert resp_query.get_json() == single_result

    assert mock_run.call_count == 2
    mock_run.assert_called_with(
        mode="calculate",
        pdf_name="20251125-statements-8506-.pdf",
        confidence_threshold=0.80,
        year=None,
        enable_ai_images=False,
    )

    analytics_result = {"mode": "analyze", "total_transactions": 2}
    with patch(
        "expense_ai.pipeline.run_expense_pipeline", return_value=analytics_result
    ) as mock_analytics:
        resp_q = client.get("/?mode=analyze&confidence_threshold=0.85")
        assert resp_q.status_code == 200
        assert resp_q.get_json() == analytics_result

        resp_b = client.post(
            "/?mode=calculate",
            json={"mode": "analyze", "confidence_threshold": 0.9},
        )
        assert resp_b.status_code == 200
        assert resp_b.get_json() == analytics_result

    assert mock_analytics.call_args_list[0].kwargs == {
        "mode": "analyze",
        "pdf_name": None,
        "confidence_threshold": 0.85,
        "year": None,
        "enable_ai_images": False,
    }
    assert mock_analytics.call_args_list[1].kwargs == {
        "mode": "analyze",
        "pdf_name": None,
        "confidence_threshold": 0.9,
        "year": None,
        "enable_ai_images": False,
    }

    visual_result = {
        "mode": "visualize",
        "focus_year": "2025",
        "html": {
            "broadsheet": "<!DOCTYPE html><html><body>Broadsheet</body></html>",
            "dashboard": "<!DOCTYPE html><html><body>Dashboard</body></html>",
        },
    }
    with patch(
        "expense_ai.pipeline.run_expense_pipeline", return_value=visual_result
    ) as mock_visual:
        resp_vq = client.get("/?mode=visualize&year=2025&enable_ai_images=true")
        assert resp_vq.status_code == 200
        assert "text/html" in resp_vq.content_type
        assert "Broadsheet" in resp_vq.get_data(as_text=True)

        resp_vb = client.post(
            "/?mode=calculate&enable_ai_images=false",
            json={"mode": "visualize", "year": 2024, "ai_visuals": True, "report": "dashboard"},
        )
        assert resp_vb.status_code == 200
        assert "text/html" in resp_vb.content_type
        assert "Dashboard" in resp_vb.get_data(as_text=True)

        resp_vj = client.post("/", json={"mode": "visualize", "format": "json"})
        assert resp_vj.status_code == 200
        assert resp_vj.get_json() == visual_result

    assert mock_visual.call_args_list[0].kwargs == {
        "mode": "visualize",
        "pdf_name": None,
        "confidence_threshold": 0.80,
        "year": "2025",
        "enable_ai_images": True,
        "include_html": True,
    }
    assert mock_visual.call_args_list[1].kwargs == {
        "mode": "visualize",
        "pdf_name": None,
        "confidence_threshold": 0.80,
        "year": "2024",
        "enable_ai_images": True,
        "include_html": True,
    }
    assert mock_visual.call_args_list[2].kwargs == {
        "mode": "visualize",
        "pdf_name": None,
        "confidence_threshold": 0.80,
        "year": None,
        "enable_ai_images": False,
    }

    # Validation errors
    assert client.post("/", data="{not-json", content_type="application/json").status_code == 400
    assert client.post("/", json=["not-an-object"]).status_code == 400
    assert client.post("/", json={"pdf": "   "}).status_code == 400
    assert client.get("/?pdf=").status_code == 400
    assert client.get("/?mode=invalid").status_code == 400
    assert client.post("/", json={"mode": "invalid"}).status_code == 400
    assert client.post("/", json={"mode": "pipeline"}).status_code == 400
    assert client.post("/", json={"mode": "analytics"}).status_code == 400
    assert client.post("/", json={"mode": "visual"}).status_code == 400
    assert client.post("/", json={"mode": "analyze", "pdf": "stmt.pdf"}).status_code == 400
    assert client.get("/?mode=analyze&pdf=stmt.pdf").status_code == 400
    assert client.post("/", json={"mode": "visualize", "pdf": "stmt.pdf"}).status_code == 400
    assert client.get("/?mode=visualize&year=25").status_code == 400
    assert client.post("/", json={"mode": "visualize", "year": True}).status_code == 400
    assert client.post("/", json={"mode": "visualize", "enable_ai_images": "yes"}).status_code == 400
    assert client.get("/?mode=visualize&enable_ai_images=maybe").status_code == 400
    assert client.post("/", json={"mode": "visualize", "format": "xml"}).status_code == 400
    assert client.get("/?mode=visualize&report=unknown").status_code == 400
    assert client.post("/", json={"mode": "calculate", "format": "html"}).status_code == 400
    assert client.post("/", json={"mode": "analyze", "report": "dashboard"}).status_code == 400
    assert client.post("/", json={"mode": "analyze", "confidence_threshold": 1.2}).status_code == 400
    assert client.post("/", json={"mode": "analyze", "confidence_threshold": True}).status_code == 400
    assert client.get("/?mode=analyze&confidence_threshold=abc").status_code == 400
    assert client.delete("/").status_code == 405


def test_cloud_run_gcs_event_handler_filters_and_processes(tmp_path: Path) -> None:
    gcp_settings = Settings(
        _env_file=None,
        run_env="cloud",
        cloud_provider="gcp",
        gcs_bucket_name="my-expense-gcs-bucket",
        base_dir=tmp_path,
    )
    single_result = {
        "statement_id": "20251125-8506",
        "total_expense": 289.78,
        "transactions_count": 1,
    }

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
                "statement_id": "20251125-8506",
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


def test_cloud_run_handler_main_cli_event_parsing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sample_result = {"ok": True}

    with patch("expense_ai.pipeline.run_expense_pipeline", return_value=sample_result) as mock_run:
        body, status = cloud_run_main([])
    assert status == 200
    assert body == sample_result
    assert json.loads(capsys.readouterr().out) == sample_result
    mock_run.assert_called_once_with(
        mode="calculate",
        pdf_name=None,
        confidence_threshold=0.80,
        year=None,
        enable_ai_images=False,
    )

    with patch("expense_ai.pipeline.run_expense_pipeline", return_value=sample_result) as mock_run:
        _, status = cloud_run_main(
            ["--event", '{"mode": "analyze", "confidence_threshold": 0.9}']
        )
    assert status == 200
    mock_run.assert_called_once_with(
        mode="analyze",
        pdf_name=None,
        confidence_threshold=0.9,
        year=None,
        enable_ai_images=False,
    )
    capsys.readouterr()

    with patch("expense_ai.pipeline.run_expense_pipeline", return_value=sample_result) as mock_run:
        _, status = cloud_run_main(
            ['{"mode": "calculate", "pdf": "20251125-statements-8506-.pdf"}']
        )
    assert status == 200
    mock_run.assert_called_once_with(
        mode="calculate",
        pdf_name="20251125-statements-8506-.pdf",
        confidence_threshold=0.80,
        year=None,
        enable_ai_images=False,
    )
    capsys.readouterr()

    visual_html_result = {
        "mode": "visualize",
        "html": {
            "broadsheet": "<!DOCTYPE html><html>broadsheet</html>",
            "dashboard": "<!DOCTYPE html><html>dashboard</html>",
        },
    }
    with patch(
        "expense_ai.pipeline.run_expense_pipeline", return_value=visual_html_result
    ) as mock_run:
        body, status = cloud_run_main(
            ["--mode", "visualize", "--year", "2025", "--ai-visuals", "--report", "dashboard"]
        )
    assert status == 200
    assert body == "<!DOCTYPE html><html>dashboard</html>"
    assert capsys.readouterr().out.strip() == "<!DOCTYPE html><html>dashboard</html>"
    mock_run.assert_called_once_with(
        mode="visualize",
        pdf_name=None,
        confidence_threshold=0.80,
        year="2025",
        enable_ai_images=True,
        include_html=True,
    )

    with patch("expense_ai.pipeline.run_expense_pipeline", return_value=sample_result) as mock_run:
        body, status = cloud_run_main(
            ["--mode", "visualize", "--year", "2025", "--format", "json"]
        )
    assert status == 200
    assert body == sample_result
    mock_run.assert_called_once_with(
        mode="visualize",
        pdf_name=None,
        confidence_threshold=0.80,
        year="2025",
        enable_ai_images=False,
    )
    capsys.readouterr()

    event_file = tmp_path / "cloud_run_event.json"
    event_file.write_text(json.dumps({"mode": "calculate"}), encoding="utf-8")
    with patch("expense_ai.pipeline.run_expense_pipeline", return_value=sample_result) as mock_run:
        _, status = cloud_run_main(
            [
                "--event-file",
                str(event_file),
                "--mode",
                "analyze",
                "--confidence-threshold",
                "0.85",
            ]
        )
    assert status == 200
    mock_run.assert_called_once_with(
        mode="analyze",
        pdf_name=None,
        confidence_threshold=0.85,
        year=None,
        enable_ai_images=False,
    )
    capsys.readouterr()

    with patch("expense_ai.pipeline.run_expense_pipeline", return_value=sample_result) as mock_run:
        _, status = cloud_run_main(
            ["--method", "GET", "--mode", "analyze", "--confidence-threshold", "0.85"]
        )
    assert status == 200
    mock_run.assert_called_once_with(
        mode="analyze",
        pdf_name=None,
        confidence_threshold=0.85,
        year=None,
        enable_ai_images=False,
    )
    capsys.readouterr()

    err_body, err_status = cloud_run_main(["--event", '{"mode": "analyze", "pdf": "a.pdf"}'])
    assert err_status == 400
    assert "error" in err_body
    capsys.readouterr()

    with pytest.raises(SystemExit):
        cloud_run_main(["--event", "{not json"])

    with pytest.raises(SystemExit):
        cloud_run_main(["--event", "[]"])

    with pytest.raises(SystemExit):
        cloud_run_main(["--event", "{}", "--event-file", str(event_file)])
