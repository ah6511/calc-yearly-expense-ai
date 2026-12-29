"""Unit tests for canonical file selection, yearly summary, recurring bills, review queue, and forecast."""

from pathlib import Path

from expense_ai.analytics.insights import (
    build_review_queue,
    build_rolling_forecast,
    compute_yearly_summary,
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


def test_compute_yearly_summary_and_audit_cash_flow() -> None:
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

    summary = compute_yearly_summary(txs, audit_records=audit)
    assert "comparisons" not in summary
    assert summary["years"]["2024"]["tx_count"] == 1
    assert summary["years"]["2024"]["total"] == 10.0
    assert summary["years"]["2025"]["tx_count"] == 1
    assert summary["years"]["2025"]["total"] == 40.0
    assert summary["years"]["2025"]["categories"]["communication expense"]["total"] == 40.0
    assert summary["category_monthly"]["2025"]["communication expense"]["01"] == 40.0
    assert summary["audit_summary"]["inflow_total"] == 1000.0
    assert summary["audit_summary"]["net_cash_flow"] == 960.0
    assert summary["audit_summary"]["implied_savings_rate_pct"] == 96.0


def test_detect_recurring_series_identifies_cadences_and_cycle_anomalies() -> None:
    txs: list[CategorizedTransaction] = []
    # Monthly mortgage (12 txs across 12 months)
    for month in range(1, 13):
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
    # Quarterly HOA split across two different bank descriptors (Jan + Apr/Jul/Oct)
    for iso, desc in (
        ("2025-01-06", "Stillwater Hoa Dues"),
        ("2025-04-07", "Stillwater Homeo Funding"),
        ("2025-07-01", "Stillwater Homeo Funding"),
        ("2025-10-01", "Stillwater Homeo Funding"),
    ):
        txs.append(
            CategorizedTransaction(
                date=f"{iso[5:7]}/{iso[8:10]}",
                iso_date=iso,
                statement_id=f"{iso[:4]}{iso[5:7]}24-8506",
                description=desc,
                amount=325.00,
                category="hoa expense",
            )
        )
    # Communication bill: 12 txs across 11 calendar months (skip Jul, 2 in Jan), $10 -> $44.54
    for iso, amt in (
        ("2025-01-05", 10.0),
        ("2025-01-25", 10.0),
        ("2025-02-15", 10.0),
        ("2025-03-15", 10.0),
        ("2025-04-15", 10.0),
        ("2025-05-15", 10.0),
        ("2025-06-15", 10.0),
        ("2025-08-15", 10.0),
        ("2025-09-15", 10.0),
        ("2025-10-15", 44.54),
        ("2025-11-15", 44.54),
        ("2025-12-15", 44.54),
    ):
        txs.append(
            CategorizedTransaction(
                date=f"{iso[5:7]}/{iso[8:10]}",
                iso_date=iso,
                statement_id=f"{iso[:4]}{iso[5:7]}24-8506",
                description="Telecom ISP Web ID: 30000001",
                amount=amt,
                category="communication expense",
            )
        )
    # Same-merchant duplicate cycle (2025-01) and missed cycle (2025-04) in utility expense (12 txs / 11 mos)
    for iso in (
        "2025-01-12",
        "2025-01-20",
        "2025-02-12",
        "2025-03-12",
        "2025-05-12",
        "2025-06-12",
        "2025-07-12",
        "2025-08-12",
        "2025-09-12",
        "2025-10-12",
        "2025-11-12",
        "2025-12-12",
    ):
        txs.append(
            CategorizedTransaction(
                date=f"{iso[5:7]}/{iso[8:10]}",
                iso_date=iso,
                statement_id=f"{iso[:4]}{iso[5:7]}24-8506",
                description="City Utility PPD ID: 40000001",
                amount=150.0,
                category="utility expense",
            )
        )
    # Multi-card credit card payments every month -> NOT flagged as duplicate cycles
    for month in range(1, 13):
        txs.append(
            CategorizedTransaction(
                date=f"{month:02d}/10",
                iso_date=f"2025-{month:02d}-10",
                statement_id=f"2025{month:02d}24-8506",
                description="Card A Autopay",
                amount=1000.0,
                category="credit card payment",
            )
        )
        txs.append(
            CategorizedTransaction(
                date=f"{month:02d}/20",
                iso_date=f"2025-{month:02d}-20",
                statement_id=f"2025{month:02d}24-8506",
                description="Card B Autopay",
                amount=500.0,
                category="credit card payment",
            )
        )
    # 3 payments in a year -> irregular (doesn't match 1, 2, >=4, or >=12)
    for iso in ("2025-02-11", "2025-05-13", "2025-08-14"):
        txs.append(
            CategorizedTransaction(
                date=f"{iso[5:7]}/{iso[8:10]}",
                iso_date=iso,
                statement_id=f"{iso[:4]}{iso[5:7]}24-8506",
                description="Vehicle Renewal Service",
                amount=150.0,
                category="vehicle fee",
            )
        )
    # 2 uneven summer property tax payments (44 days apart) -> biannual (2 / year across 2 months)
    for iso in ("2025-05-27", "2025-07-10"):
        txs.append(
            CategorizedTransaction(
                date=f"{iso[5:7]}/{iso[8:10]}",
                iso_date=iso,
                statement_id=f"{iso[:4]}{iso[5:7]}24-8506",
                description="County Tax Collector",
                amount=4000.0,
                category="property tax expense",
            )
        )
    # 2 annual occurrences across 2 years -> annual (1 / year)
    for iso in ("2024-03-10", "2025-03-10"):
        txs.append(
            CategorizedTransaction(
                date=f"{iso[5:7]}/{iso[8:10]}",
                iso_date=iso,
                statement_id=f"{iso[:4]}{iso[5:7]}24-8506",
                description="Annual Domain Fee",
                amount=120.0,
                category="annual membership",
            )
        )
    # 1 single-year occurrence -> annual (1 / year)
    txs.append(
        CategorizedTransaction(
            date="09/15",
            iso_date="2025-09-15",
            statement_id="20250924-8506",
            description="Yearly Subscription",
            amount=99.0,
            category="single annual fee",
        )
    )

    series = {s.category: s for s in detect_recurring_series(txs)}

    assert series["mortgage expense"].cadence == "monthly"
    dumped = series["mortgage expense"].model_dump()
    assert "pattern_type" not in dumped
    assert "merchant_key" not in dumped

    assert series["hoa expense"].cadence == "quarterly"
    assert series["hoa expense"].occurrences == 4
    assert series["hoa expense"].observed_months == [1, 4, 7, 10]

    assert series["communication expense"].cadence == "monthly"
    assert series["communication expense"].baseline_amount == 10.0
    assert series["communication expense"].latest_amount == 44.54
    assert series["communication expense"].pct_change == 345.4

    assert series["utility expense"].cadence == "monthly"
    assert series["utility expense"].duplicate_cycles == ["2025-01"]
    assert series["utility expense"].missed_cycles == 1

    assert series["credit card payment"].cadence == "monthly"
    assert series["credit card payment"].duplicate_cycles == []
    assert series["credit card payment"].latest_amount == 1500.0

    assert series["vehicle fee"].cadence == "irregular"
    assert series["property tax expense"].cadence == "biannual"
    assert series["property tax expense"].observed_months == [5, 7]
    assert series["annual membership"].cadence == "annual"
    assert series["single annual fee"].cadence == "annual"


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
    for month in range(1, 13):
        amt = 10.0 if month <= 9 else 45.0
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


def test_compute_yearly_summary_groups_rollover_tx_into_statement_year() -> None:
    txs = [
        CategorizedTransaction(
            date="12/30",
            iso_date="2023-12-30",
            statement_id="20240124-8506",
            description="Dec Rollover Bill",
            amount=100.0,
            category="utility expense",
        ),
        CategorizedTransaction(
            date="01/10",
            iso_date="2024-01-10",
            statement_id="20240124-8506",
            description="Jan Bill",
            amount=50.0,
            category="utility expense",
        ),
    ]
    summary = compute_yearly_summary(txs)
    assert list(summary["years"].keys()) == ["2024"]
    assert summary["years"]["2024"]["tx_count"] == 2
    assert summary["years"]["2024"]["total"] == 150.0
    assert summary["years"]["2024"]["monthly"]["01"] == 150.0


def test_detect_recurring_series_forces_withdrawal_zelle_and_other_irregular() -> None:
    txs: list[CategorizedTransaction] = []
    for month in range(1, 13):
        txs.append(
            CategorizedTransaction(
                date=f"{month:02d}/10",
                iso_date=f"2025-{month:02d}-10",
                statement_id=f"2025{month:02d}24-8506",
                description="Withdrawal",
                amount=300.0,
                category="withdrawal",
            )
        )
        txs.append(
            CategorizedTransaction(
                date=f"{month:02d}/15",
                iso_date=f"2025-{month:02d}-15",
                statement_id=f"2025{month:02d}24-8506",
                description=f"Zelle Payment To Alex {100000 + month}",
                amount=100.0 if month <= 4 else 250.0,
                category="zelle payment",
            )
        )
        txs.append(
            CategorizedTransaction(
                date=f"{month:02d}/20",
                iso_date=f"2025-{month:02d}-20",
                statement_id=f"2025{month:02d}24-8506",
                description="Misc Store",
                amount=50.0,
                category="other",
            )
        )

    series = {s.category: s for s in detect_recurring_series(txs)}
    for cat in ("withdrawal", "zelle payment", "other"):
        assert cat in series
        assert series[cat].cadence == "irregular"
        assert series[cat].duplicate_cycles == []
        assert series[cat].missed_cycles == 0
