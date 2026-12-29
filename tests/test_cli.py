"""Unit tests for the expense-ai CLI entrypoint."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from expense_ai import cli
from expense_ai.config import Settings, get_settings


def test_cli_overrides_do_not_mutate_cached_settings(tmp_path: Path) -> None:
    cached = Settings(_env_file=None, llm_provider="claude", run_env="local", base_dir=tmp_path)
    with (
        patch("expense_ai.cli.get_settings", return_value=cached),
        patch("expense_ai.cli.ExpensePipeline") as mock_pipeline_cls,
    ):
        mock_pipeline_cls.return_value.process_all_statements = AsyncMock(return_value=(0.0, []))
        cli.main(["--provider", "gemini", "--run-env", "cloud", "--cloud-provider", "aws"])

    passed_settings = mock_pipeline_cls.call_args.kwargs["settings"]
    assert passed_settings.llm_provider == "gemini"
    assert passed_settings.run_env == "cloud"
    assert passed_settings.cloud_provider == "aws"
    assert passed_settings.storage_backend == "s3"
    assert cached.llm_provider == "claude"
    assert cached.run_env == "local"
    assert cached.storage_backend == "local"
    assert get_settings() is not None


def test_cli_rebuild_summaries_runs_offline(tmp_path: Path) -> None:
    tx_dir = tmp_path / "transactions"
    tx_dir.mkdir()
    (tx_dir / "20250225.json").write_text(
        json.dumps(
            [{"date": "02/10", "description": "Bill", "amount": 55.25, "category": "other"}]
        ),
        encoding="utf-8",
    )
    settings = Settings(_env_file=None, storage_backend="local", base_dir=tmp_path)
    with patch("expense_ai.cli.get_settings", return_value=settings):
        cli.main(["--rebuild-summaries"])

    total_file = tmp_path / "year_total" / "20250225.json"
    assert total_file.exists()
    assert json.loads(total_file.read_text(encoding="utf-8")) == {
        "statement_id": "20250225",
        "statement_total": 55.25,
        "year_total": 55.25,
    }
    assert (tx_dir / "total_withdrawals_2025.csv").exists()


def test_cli_analyze_and_query_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tx_dir = tmp_path / "transactions"
    criterias_dir = tmp_path / "criterias"
    tx_dir.mkdir()
    criterias_dir.mkdir()
    (criterias_dir / "exclusions.json").write_text(
        json.dumps({"other": "keep"}), encoding="utf-8"
    )
    (criterias_dir / "categories.json").write_text(
        json.dumps({"utility expense": "u", "other": "o"}), encoding="utf-8"
    )
    (tx_dir / "20240124-8506.json").write_text(
        json.dumps(
            [{"date": "01/10", "description": "City Utility PPD ID: 123456", "amount": 100.0, "category": "utility expense"}]
        ),
        encoding="utf-8",
    )
    (tx_dir / "20250124-8506.json").write_text(
        json.dumps(
            [{"date": "01/10", "description": "City Utility PPD ID: 654321", "amount": 120.0, "category": "utility expense"}]
        ),
        encoding="utf-8",
    )

    settings = Settings(_env_file=None, storage_backend="local", base_dir=tmp_path)
    with patch("expense_ai.cli.get_settings", return_value=settings):
        cli.main(["--analyze"])

    analytics_dir = tmp_path / "analytics"
    for name in (
        "merchants.json",
        "yearly_summary.json",
        "recurring_series.json",
        "needs_review.json",
        "forecast.json",
        "expenses.db",
    ):
        assert (analytics_dir / name).exists()

    with patch("expense_ai.cli.get_settings", return_value=settings):
        cli.main(
            [
                "--query",
                "SELECT calendar_year, ROUND(SUM(amount), 2) AS total FROM transactions GROUP BY calendar_year ORDER BY calendar_year",
            ]
        )

    out = json.loads(capsys.readouterr().out)
    assert out == [
        {"calendar_year": "2024", "total": 100.0},
        {"calendar_year": "2025", "total": 120.0},
    ]


def test_cli_visualize_generates_svgs_broadsheet_and_dashboard(tmp_path: Path) -> None:
    tx_dir = tmp_path / "transactions"
    tx_dir.mkdir()
    (tx_dir / "20250124-8506.json").write_text(
        json.dumps(
            [
                {
                    "date": "01/10",
                    "description": "City Utility PPD ID: 123456",
                    "amount": 150.0,
                    "category": "utility expense",
                }
            ]
        ),
        encoding="utf-8",
    )

    settings = Settings(_env_file=None, run_env="local", base_dir=tmp_path)
    with patch("expense_ai.cli.get_settings", return_value=settings):
        cli.main(["--visualize", "--year", "2025"])

    reports_dir = tmp_path / "reports"
    for name in (
        "cashflow_sankey.svg",
        "calendar_heatmap.svg",
        "category_monthly.svg",
        "category_treemap.svg",
        "monthly_forecast.svg",
        "expense_wrapped_2025.svg",
        "persona_badge_2025.svg",
        "annual_broadsheet_2025.html",
        "dashboard.html",
    ):
        assert (reports_dir / name).is_file(), f"Missing {name}"
