"""End-to-end analytics runner producing JSON artifacts and SQLite store on any StorageBackend."""

import json
import tempfile
from pathlib import Path
from typing import Any

from expense_ai.analytics.insights import (
    build_review_queue,
    build_rolling_forecast,
    compute_yearly_summary,
    detect_recurring_series,
)
from expense_ai.analytics.loader import load_storage_audit_records, load_storage_transactions
from expense_ai.analytics.merchants import build_merchant_registry
from expense_ai.analytics.store import build_analytics_db
from expense_ai.classification.criteria import (
    load_category_criteria,
    load_exclusion_criteria,
    validate_criteria_against_enums,
)
from expense_ai.config import Settings
from expense_ai.storage.base import StorageBackend
from expense_ai.storage.local import LocalStorage


def run_storage_analytics(
    storage: StorageBackend,
    settings: Settings,
    *,
    confidence_threshold: float = 0.80,
) -> dict[str, Any]:
    """Compute all analytics artifacts and materialize `expenses.db` via any StorageBackend."""
    from expense_ai.classification.rules import extract_merchant_aliases, load_rules

    analytics_prefix = settings.analytics_dir.strip("/")
    rules = load_rules(settings)
    aliases = extract_merchant_aliases(rules)

    transactions, by_statement = load_storage_transactions(storage, settings)
    audit_records = load_storage_audit_records(storage, settings)

    merchants = build_merchant_registry(transactions, aliases=aliases)
    yearly_summary = compute_yearly_summary(transactions, audit_records=audit_records, aliases=aliases)
    recurring_series = detect_recurring_series(transactions, aliases=aliases)
    review_queue = build_review_queue(
        transactions,
        audit_records=audit_records,
        aliases=aliases,
        confidence_threshold=confidence_threshold,
    )
    forecast = build_rolling_forecast(transactions, recurring_series, aliases=aliases)

    exclusion_criteria = load_exclusion_criteria(settings)
    category_criteria = load_category_criteria(settings)
    criteria_drift = validate_criteria_against_enums(exclusion_criteria, category_criteria)

    json_ct = "application/json; charset=utf-8"
    merchants_uri = storage.save_artifact(
        f"{analytics_prefix}/merchants.json", json.dumps(merchants, indent=2), json_ct
    )
    yearly_uri = storage.save_artifact(
        f"{analytics_prefix}/yearly_summary.json", json.dumps(yearly_summary, indent=2), json_ct
    )
    recurring_uri = storage.save_artifact(
        f"{analytics_prefix}/recurring_series.json",
        json.dumps([series.model_dump(mode="json") for series in recurring_series], indent=2),
        json_ct,
    )
    review_uri = storage.save_artifact(
        f"{analytics_prefix}/needs_review.json", json.dumps(review_queue, indent=2), json_ct
    )
    forecast_uri = storage.save_artifact(
        f"{analytics_prefix}/forecast.json", json.dumps(forecast, indent=2), json_ct
    )

    if isinstance(storage, LocalStorage):
        db_target = storage.base_dir / analytics_prefix / "expenses.db"
        db_path = build_analytics_db(
            db_target,
            transactions=transactions,
            audit_records=audit_records,
            recurring_series=recurring_series,
            aliases=aliases,
        )
        db_uri = str(db_path.resolve())
        analytics_location = str((storage.base_dir / analytics_prefix).resolve())
    else:
        with tempfile.TemporaryDirectory(prefix="expense_ai_analytics_") as tmp_dir:
            tmp_db = Path(tmp_dir) / "expenses.db"
            build_analytics_db(
                tmp_db,
                transactions=transactions,
                audit_records=audit_records,
                recurring_series=recurring_series,
                aliases=aliases,
            )
            db_uri = storage.save_artifact(
                f"{analytics_prefix}/expenses.db",
                tmp_db.read_bytes(),
                "application/x-sqlite3",
            )
        analytics_location = analytics_prefix

    return {
        "mode": "analytics",
        "storage_backend": settings.storage_backend,
        "analytics_dir": analytics_location,
        "statements_loaded": len(by_statement),
        "total_transactions": len(transactions),
        "audit_records_loaded": len(audit_records),
        "unique_merchants": len(merchants),
        "recurring_series_count": len(recurring_series),
        "flagged_for_review": review_queue["summary"]["total_flagged"],
        "pareto_top5_share_pct": review_queue["summary"]["pareto_top5_share_pct"],
        "projected_12m_total": forecast["projected_total"],
        "years": {
            year: {"tx_count": info["tx_count"], "total": info["total"]}
            for year, info in yearly_summary["years"].items()
        },
        "criteria_drift": criteria_drift,
        "artifacts": {
            "merchants": merchants_uri,
            "yearly_summary": yearly_uri,
            "recurring_series": recurring_uri,
            "needs_review": review_uri,
            "forecast": forecast_uri,
            "database": db_uri,
        },
    }


def run_local_analytics(
    storage: LocalStorage,
    *,
    confidence_threshold: float = 0.80,
) -> dict[str, Any]:
    """Compute all local analytics artifacts and materialize `analytics/expenses.db`."""
    return run_storage_analytics(
        storage, storage.settings, confidence_threshold=confidence_threshold
    )
