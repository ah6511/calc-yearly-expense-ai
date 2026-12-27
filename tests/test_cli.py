"""Unit tests for the expense-ai CLI entrypoint."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

from expense_ai import cli
from expense_ai.config import Settings, get_settings


def test_cli_overrides_do_not_mutate_cached_settings(tmp_path: Path) -> None:
    cached = Settings(_env_file=None, llm_provider="claude", storage_backend="local", base_dir=tmp_path)
    with (
        patch("expense_ai.cli.get_settings", return_value=cached),
        patch("expense_ai.cli.ExpensePipeline") as mock_pipeline_cls,
    ):
        mock_pipeline_cls.return_value.process_all_statements = AsyncMock(return_value=(0.0, []))
        cli.main(["--provider", "gemini", "--storage", "s3"])

    passed_settings = mock_pipeline_cls.call_args.kwargs["settings"]
    assert passed_settings.llm_provider == "gemini"
    assert passed_settings.storage_backend == "s3"
    assert cached.llm_provider == "claude"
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
