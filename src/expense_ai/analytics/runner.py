"""End-to-end local analytics runner producing JSON artifacts and SQLite store."""

import json
from pathlib import Path
from typing import Any

from expense_ai.analytics.insights import (
    build_review_queue,
    build_rolling_forecast,
    compute_yoy_summary,
    detect_recurring_series,
)
from expense_ai.analytics.loader import load_local_audit_records, load_local_transactions
from expense_ai.analytics.merchants import build_merchant_registry
from expense_ai.analytics.store import build_analytics_db
from expense_ai.classification.criteria import (
    load_category_criteria,
    load_exclusion_criteria,
    validate_criteria_against_enums,
)
from expense_ai.storage.local import LocalStorage


def _write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def run_local_analytics(
    storage: LocalStorage,
    *,
    confidence_threshold: float = 0.80,
) -> dict[str, Any]:
    """Compute all local analytics artifacts and materialize `analytics/expenses.db`."""
    from expense_ai.classification.rules import extract_merchant_aliases, load_rules

    analytics_dir = storage.base_dir / storage.settings.analytics_dir
    analytics_dir.mkdir(parents=True, exist_ok=True)

    rules = load_rules(storage.settings)
    aliases = extract_merchant_aliases(rules)

    transactions, by_statement = load_local_transactions(storage)
    audit_records = load_local_audit_records(storage)

    merchants = build_merchant_registry(transactions, aliases=aliases)
    yoy_summary = compute_yoy_summary(transactions, audit_records=audit_records, aliases=aliases)
    recurring_series = detect_recurring_series(transactions, aliases=aliases)
    review_queue = build_review_queue(
        transactions,
        audit_records=audit_records,
        aliases=aliases,
        confidence_threshold=confidence_threshold,
    )
    forecast = build_rolling_forecast(transactions, recurring_series, aliases=aliases)

    exclusion_criteria = load_exclusion_criteria(storage.settings)
    category_criteria = load_category_criteria(storage.settings)
    criteria_drift = validate_criteria_against_enums(exclusion_criteria, category_criteria)

    merchants_path = _write_json(analytics_dir / "merchants.json", merchants)
    yoy_path = _write_json(analytics_dir / "yoy_summary.json", yoy_summary)
    recurring_path = _write_json(
        analytics_dir / "recurring_series.json",
        [series.model_dump(mode="json") for series in recurring_series],
    )
    review_path = _write_json(analytics_dir / "needs_review.json", review_queue)
    forecast_path = _write_json(analytics_dir / "forecast.json", forecast)
    db_path = build_analytics_db(
        analytics_dir / "expenses.db",
        transactions=transactions,
        audit_records=audit_records,
        recurring_series=recurring_series,
        aliases=aliases,
    )

    step_changes = [s for s in recurring_series if s.pattern_type == "step_change"]
    return {
        "analytics_dir": str(analytics_dir.resolve()),
        "statements_loaded": len(by_statement),
        "total_transactions": len(transactions),
        "audit_records_loaded": len(audit_records),
        "unique_merchants": len(merchants),
        "recurring_series_count": len(recurring_series),
        "step_change_alerts": len(step_changes),
        "flagged_for_review": review_queue["summary"]["total_flagged"],
        "pareto_top5_share_pct": review_queue["summary"]["pareto_top5_share_pct"],
        "projected_12m_total": forecast["projected_total"],
        "years": {
            year: {"tx_count": info["tx_count"], "total": info["total"]}
            for year, info in yoy_summary["years"].items()
        },
        "comparisons": {
            key: {
                "prev_total": info["prev_total"],
                "curr_total": info["curr_total"],
                "delta_amount": info["delta_amount"],
                "delta_pct": info["delta_pct"],
            }
            for key, info in yoy_summary["comparisons"].items()
        },
        "criteria_drift": criteria_drift,
        "artifacts": {
            "merchants": str(merchants_path.resolve()),
            "yoy_summary": str(yoy_path.resolve()),
            "recurring_series": str(recurring_path.resolve()),
            "needs_review": str(review_path.resolve()),
            "forecast": str(forecast_path.resolve()),
            "database": str(db_path.resolve()),
        },
    }
