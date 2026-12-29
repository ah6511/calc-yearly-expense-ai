"""Analytics package for merchant normalization, insights, forecasting, and SQLite querying."""

from expense_ai.analytics.insights import (
    RecurringSeries,
    ReviewItem,
    build_review_queue,
    build_rolling_forecast,
    compute_yearly_summary,
    detect_recurring_series,
)
from expense_ai.analytics.loader import (
    load_local_audit_records,
    load_local_transactions,
    load_storage_audit_records,
    load_storage_transactions,
    select_canonical_statement_files,
    select_canonical_statement_keys,
)
from expense_ai.analytics.merchants import (
    NormalizedMerchant,
    PaymentRail,
    build_merchant_registry,
    detect_payment_rail,
    normalize_merchant,
    redact_description_for_analytics,
)
from expense_ai.analytics.runner import run_local_analytics, run_storage_analytics
from expense_ai.analytics.store import (
    build_analytics_db,
    open_readonly_connection,
    query_search_transactions,
    query_top_merchants,
    query_yearly_summary,
    run_readonly_sql,
)

__all__ = [
    "NormalizedMerchant",
    "PaymentRail",
    "RecurringSeries",
    "ReviewItem",
    "build_analytics_db",
    "build_merchant_registry",
    "build_review_queue",
    "build_rolling_forecast",
    "compute_yearly_summary",
    "detect_payment_rail",
    "detect_recurring_series",
    "load_local_audit_records",
    "load_local_transactions",
    "load_storage_audit_records",
    "load_storage_transactions",
    "normalize_merchant",
    "open_readonly_connection",
    "query_search_transactions",
    "query_top_merchants",
    "query_yearly_summary",
    "redact_description_for_analytics",
    "run_local_analytics",
    "run_readonly_sql",
    "run_storage_analytics",
    "select_canonical_statement_files",
    "select_canonical_statement_keys",
]
