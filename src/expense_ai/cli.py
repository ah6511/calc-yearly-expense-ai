"""Command-line entrypoint for running the Expense AI pipeline."""

import argparse
import asyncio
import logging
from typing import Any

from expense_ai.config import Settings, get_settings
from expense_ai.logging_config import configure_logging
from expense_ai.pipeline import ExpensePipeline

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="expense-ai",
        description="Extract, classify, and sum bank statement expenses.",
    )
    parser.add_argument(
        "--pdf",
        help="Process a single PDF filename or path instead of all PDFs in storage.",
    )
    parser.add_argument(
        "--provider",
        choices=["openai", "claude", "bedrock", "gemini"],
        help="Override LLM provider (defaults to LLM_PROVIDER in .env).",
    )
    parser.add_argument(
        "--run-env",
        choices=["local", "cloud"],
        help="Override runtime environment ('local' or 'cloud'; defaults to RUN_ENV in .env).",
    )
    parser.add_argument(
        "--cloud-provider",
        choices=["aws", "gcp"],
        help=(
            "Override cloud provider when running in cloud mode "
            "('aws' or 'gcp'; defaults to CLOUD_PROVIDER in .env)."
        ),
    )
    parser.add_argument(
        "--log-level",
        default=None,
        help="Logging level (DEBUG, INFO, WARNING, ERROR).",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    overrides: dict[str, Any] = {}

    if args.provider:
        overrides["llm_provider"] = args.provider
    if args.run_env:
        overrides["run_env"] = args.run_env
    if args.cloud_provider:
        overrides["cloud_provider"] = args.cloud_provider

    settings = Settings(**overrides) if overrides else get_settings()

    configure_logging(args.log_level or settings.log_level)
    if args.cloud_provider and settings.run_env == "local":
        logger.warning(
            "--cloud-provider=%s is ignored when run_env='local'; "
            "pass --run-env cloud to use cloud storage.",
            args.cloud_provider,
        )

    pipeline = ExpensePipeline(settings=settings)

    single_pdf = args.pdf or (
        settings.single_file_mode_pdf_name if settings.single_file_mode else None
    )
    if single_pdf:
        result = asyncio.run(pipeline.process_statement_async(single_pdf))
        month = (
            result.statement_id[4:6]
            if len(result.statement_id) >= 6
            else result.statement_id
        )
        logger.info("Total withdrawals sum for month %s: %.2f", month, result.transactions_sum)
    else:
        asyncio.run(pipeline.process_all_statements())


if __name__ == "__main__":
    main()
