"""Command-line entrypoint for running the Expense AI pipeline."""

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from expense_ai.analytics.store import run_readonly_sql
from expense_ai.config import get_settings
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
        "--storage",
        choices=["local", "s3"],
        help="Override storage backend (defaults to STORAGE_BACKEND in .env).",
    )
    parser.add_argument(
        "--log-level",
        default=None,
        help="Logging level (DEBUG, INFO, WARNING, ERROR).",
    )
    parser.add_argument(
        "--rebuild-summaries",
        action="store_true",
        help="Rebuild statement totals and per-year CSVs from existing local JSON files (no API calls).",
    )
    parser.add_argument(
        "--analyze",
        action="store_true",
        help="Compute YoY, recurring/price-creep, review queue, forecast, and SQLite analytics DB (no API calls).",
    )
    parser.add_argument(
        "--query",
        default=None,
        help="Run a read-only SELECT/WITH SQL query against analytics/expenses.db and print JSON.",
    )
    parser.add_argument(
        "--visualize",
        action="store_true",
        help="Generate pure-Python SVG charts, Wrapped/Persona cards, broadsheet, and offline HTML dashboard.",
    )
    parser.add_argument(
        "--ai-visuals",
        action="store_true",
        help="Enable PII-free google-genai editorial backdrops for Wrapped/Persona cards (implies --visualize).",
    )
    parser.add_argument(
        "--year",
        default=None,
        help="Optional focus year (YYYY) for visual reports.",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    base_settings = get_settings()

    overrides: dict[str, object] = {}
    if args.provider:
        overrides["llm_provider"] = args.provider
    if args.storage:
        overrides["storage_backend"] = args.storage
    settings = base_settings.model_copy(update=overrides) if overrides else base_settings

    configure_logging(args.log_level or settings.log_level)
    pipeline = ExpensePipeline(settings=settings)

    ran_offline_mode = False

    if args.rebuild_summaries:
        ran_offline_mode = True
        summary = pipeline.rebuild_summaries()
        logger.info(
            "Rebuilt %d statement totals (%d transactions, grand total %.2f).",
            summary["statements_processed"],
            summary["total_transactions"],
            summary["grand_total"],
        )
        for year, info in summary["years"].items():
            logger.info("Year %s: %d transactions, total %.2f", year, info["count"], info["total"])

    if args.analyze:
        ran_offline_mode = True
        report = pipeline.run_analytics()
        logger.info(
            "Analytics complete: %d statements, %d transactions, %d unique merchants.",
            report["statements_loaded"],
            report["total_transactions"],
            report["unique_merchants"],
        )
        for year, info in report["years"].items():
            logger.info(
                "Year %s: %d transactions, total %.2f",
                year,
                info["tx_count"],
                info["total"],
            )
        for pair, delta in report["comparisons"].items():
            logger.info(
                "Comparison %s: %.2f -> %.2f (delta %.2f, %.2f%%)",
                pair,
                delta["prev_total"],
                delta["curr_total"],
                delta["delta_amount"],
                delta["delta_pct"],
            )
        logger.info(
            "Recurring series: %d (%d step-change alerts) | Flagged for review: %d | Top-5 share: %.2f%%",
            report["recurring_series_count"],
            report["step_change_alerts"],
            report["flagged_for_review"],
            report["pareto_top5_share_pct"],
        )
        logger.info("Projected 12-month total: %.2f", report["projected_12m_total"])
        drift = report["criteria_drift"]
        if any(drift.values()):
            logger.warning("Criteria enum drift detected: %s", drift)
        logger.info("SQLite database: %s", report["artifacts"]["database"])

    if args.visualize or args.ai_visuals:
        ran_offline_mode = True
        vis_report = pipeline.run_visuals(
            year=args.year,
            enable_ai_images=bool(args.ai_visuals),
        )
        logger.info(
            "Visual reports complete for %s (%s) | AI backdrops used: %d",
            vis_report["focus_year"],
            vis_report["persona_title"],
            vis_report["ai_backdrops_used"],
        )
        logger.info("Interactive dashboard: %s", vis_report["artifacts"]["dashboard"])
        logger.info("Annual broadsheet: %s", vis_report["artifacts"]["annual_broadsheet"])

    if args.query is not None:
        ran_offline_mode = True
        db_path = Path(settings.base_dir) / settings.analytics_dir / "expenses.db"
        if not db_path.is_file():
            logger.error(
                "Analytics database not found at %s. Run `expense-ai --analyze` first.",
                db_path,
            )
            sys.exit(1)
        rows = run_readonly_sql(db_path, args.query)
        print(json.dumps(rows, indent=2))

    if ran_offline_mode:
        return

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
