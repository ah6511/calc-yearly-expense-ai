"""Unit tests for canonical file selection, YoY, recurring/price-creep, review queue, and forecast."""

from pathlib import Path

from expense_ai.analytics.insights import (
    build_review_queue,
    build_rolling_forecast,
    compute_yoy_summary,
    detect_recurring_series,
)
from expense_ai.analytics.loader import select_canonical_statement_files
from expense_ai.models import CategorizedTransaction, ClassifiedRecord


def test_select_canonical_statement_files_deduplicates_legacy_bare_dates(
    tmp_path: Path,
) -> None:
    for name in (
        "20240124.json",
        "20240124-8506.json",
        "20240124-1234.json",
        "20250124.json",
    ):
        (tmp_path / name).write_text("[]", encoding="utf-8")

    selected = [p.name for p in select_canonical_statement_files(tmp_path)]
    assert selected == [
        "20240124-1234.json",
        "20240124-8506.json",
        "20250124.json",
    ]


def test_compute_yoy_summary_and_audit_cash_flow() -> None:
    txs = [
        CategorizedTransaction(
            date="01/10",
            iso_date="2024-01-10",
            statement_id="20240124-8506",
            description="Telecom Co PPD ID: 100001",
            amount=10.0,
            category="communication expense",
        ),
        CategorizedTransaction(
            date="01/10",
            iso_date="2025-01-10",
            statement_id="20250124-8506",
            description="Telecom Co PPD ID: 100002",
            amount=40.0,
            category="communication expense",
        ),
    ]
    audit = [
        ClassifiedRecord(
            date="01/10",
            iso_date="2025-01-10",
            statement_id="20250124-8506",
            description="Telecom Co PPD ID: 100002",
            amount=40.0,
            excluded=False,
            exclusion_choice="other",
            category_choice="communication expense",
        ),
        ClassifiedRecord(
            date="01/15",
            iso_date="2025-01-15",
            statement_id="20250124-8506",
            description="Acme Payroll PPD ID: 900001",
            amount=1000.0,
            excluded=True,
            exclusion_choice="payroll",
            category_choice="other",
        ),
    ]

    summary = compute_yoy_summary(txs, audit_records=audit)
    comp = summary["comparisons"]["2024_vs_2025"]
    assert comp["prev_total"] == 10.0
    assert comp["curr_total"] == 40.0
    assert comp["delta_amount"] == 30.0
    assert comp["delta_pct"] == 300.0
    assert comp["by_category"]["communication expense"]["delta_pct"] == 300.0
    assert summary["audit_summary"]["inflow_total"] == 1000.0
    assert summary["audit_summary"]["net_cash_flow"] == 960.0
    assert summary["audit_summary"]["implied_savings_rate_pct"] == 96.0


def test_detect_recurring_series_identifies_fixed_quarterly_and_step_change() -> None:
    txs: list[CategorizedTransaction] = []
    # Fixed monthly mortgage
    for month in range(1, 7):
        txs.append(
            CategorizedTransaction(
                date=f"{month:02d}/08",
                iso_date=f"2025-{month:02d}-08",
                statement_id=f"2025{month:02d}24-8506",
                description="Home Mortgage PPD ID: 10000001",
                amount=948.50,
                category="mortgage expense",
            )
        )
    # Quarterly HOA
    for month in (1, 4, 7, 10):
        txs.append(
            CategorizedTransaction(
                date=f"{month:02d}/05",
                iso_date=f"2025-{month:02d}-05",
                statement_id=f"2025{month:02d}24-8506",
                description="HOA Payment PPD ID: 20000001",
                amount=325.00,
                category="hoa expense",
            )
        )
    # Telecom price creep step-change: $10 -> $44.54
    for month, amt in ((1, 10.0), (2, 10.0), (3, 10.0), (4, 10.0), (5, 44.54), (6, 44.54)):
        txs.append(
            CategorizedTransaction(
                date=f"{month:02d}/15",
                iso_date=f"2025-{month:02d}-15",
                statement_id=f"2025{month:02d}24-8506",
                description="Telecom ISP Web ID: 30000001",
                amount=amt,
                category="communication expense",
            )
        )
    # Duplicate cycle and missed cycle for a monthly bill
    for iso in ("2025-01-12", "2025-01-20", "2025-02-12", "2025-05-12", "2025-06-12"):
        txs.append(
            CategorizedTransaction(
                date=f"{iso[5:7]}/{iso[8:10]}",
                iso_date=iso,
                statement_id="20250624-8506",
                description="Stream Service PPD ID: 40000001",
                amount=15.0,
                category="other",
            )
        )

    series = {s.merchant_key: s for s in detect_recurring_series(txs)}

    assert series["home_mortgage"].cadence == "monthly"
    assert series["home_mortgage"].pattern_type == "fixed_recurring"

    assert series["hoa_payment"].cadence == "quarterly"
    assert series["hoa_payment"].pattern_type == "fixed_recurring"
    assert series["hoa_payment"].observed_months == [1, 4, 7, 10]

    assert series["telecom_isp"].cadence == "monthly"
    assert series["telecom_isp"].pattern_type == "step_change"
    assert series["telecom_isp"].baseline_amount == 10.0
    assert series["telecom_isp"].latest_amount == 44.54
    assert series["telecom_isp"].pct_change == 345.4

    assert series["stream_service"].duplicate_cycles == ["2025-01"]
    assert series["stream_service"].missed_cycles >= 1


def test_build_review_queue_flags_outliers_low_confidence_and_529_trap() -> None:
    txs = [
        CategorizedTransaction(
            date="01/02",
            iso_date="2025-01-02",
            statement_id="20250124-8506",
            description="Local Shop A",
            amount=30.0,
            category="other",
        ),
        CategorizedTransaction(
            date="02/02",
            iso_date="2025-02-02",
            statement_id="20250224-8506",
            description="Local Shop B",
            amount=32.0,
            category="other",
        ),
        CategorizedTransaction(
            date="03/02",
            iso_date="2025-03-02",
            statement_id="20250324-8506",
            description="Local Shop C",
            amount=29.0,
            category="other",
        ),
        CategorizedTransaction(
            date="04/02",
            iso_date="2025-04-02",
            statement_id="20250424-8506",
            description="Surprise Large Payment",
            amount=5000.0,
            category="other",
        ),
    ]
    audit = [
        ClassifiedRecord(
            date="04/05",
            iso_date="2025-04-05",
            statement_id="20250424-8506",
            description="Vendor Ref 12529888",
            amount=1200.0,
            excluded=True,
            exclusion_choice="college savings",
            exclusion_confidence=0.65,
            category_choice="other",
            category_confidence=0.70,
        ),
        ClassifiedRecord(
            date="04/02",
            iso_date="2025-04-02",
            statement_id="20250424-8506",
            description="Surprise Large Payment",
            amount=5000.0,
            excluded=False,
            exclusion_choice="other",
            exclusion_confidence=0.95,
            category_choice="other",
            category_confidence=0.55,
        ),
    ]

    queue = build_review_queue(txs, audit_records=audit, confidence_threshold=0.80)
    by_reason = queue["summary"]["by_reason"]
    assert by_reason["statistical_outlier"] == 1
    assert by_reason["other_category_high_value"] == 1
    assert by_reason["low_category_confidence"] == 1
    assert by_reason["low_exclusion_confidence"] == 1
    assert by_reason["excluded_high_value_check"] == 1
    assert by_reason["numeric_529_substring_trap"] == 1
    assert queue["summary"]["pareto_top5_share_pct"] == 100.0


def test_build_rolling_forecast_schedules_monthly_and_seasonal_bills() -> None:
    txs: list[CategorizedTransaction] = []
    for month, amt in ((10, 10.0), (11, 45.0), (12, 45.0)):
        txs.append(
            CategorizedTransaction(
                date=f"{month:02d}/15",
                iso_date=f"2025-{month:02d}-15",
                statement_id=f"2025{month:02d}24-8506",
                description="Telecom ISP Web ID: 111111",
                amount=amt,
                category="communication expense",
            )
        )
    # Bi-annual property tax in months 6 and 12
    for yr in (2024, 2025):
        for month in (6, 12):
            txs.append(
                CategorizedTransaction(
                    date=f"{month:02d}/01",
                    iso_date=f"{yr}-{month:02d}-01",
                    statement_id=f"{yr}{month:02d}24-8506",
                    description="County Tax Collector",
                    amount=7500.0,
                    category="property tax expense",
                )
            )
    # Variable spend
    txs.append(
        CategorizedTransaction(
            date="12/20",
            iso_date="2025-12-20",
            statement_id="20251224-8506",
            description="One Off Purchase",
            amount=100.0,
            category="other",
        )
    )

    series = detect_recurring_series(txs)
    forecast = build_rolling_forecast(txs, series, horizon_months=12)

    assert forecast["horizon_months"] == 12
    assert len(forecast["months"]) == 12
    assert forecast["months"][0]["month"] == "2026-01"
    by_month = {m["month"]: m for m in forecast["months"]}
    # Jan has monthly telecom at latest $45, no property tax.
    assert by_month["2026-01"]["fixed_committed"] == 45.0
    # Jun has monthly telecom $45 + biannual property tax $7500.
    assert by_month["2026-06"]["fixed_committed"] == 7545.0
    assert len(forecast["actual_vs_baseline"]) > 0
