"""Unit tests for pure-Python SVG chart generators."""

import xml.etree.ElementTree as ET

from expense_ai.analytics.insights import (
    build_rolling_forecast,
    compute_yearly_summary,
    detect_recurring_series,
)
from expense_ai.models import CategorizedTransaction, ClassifiedRecord
from expense_ai.visuals.charts import (
    render_calendar_heatmap_svg,
    render_cashflow_sankey_svg,
    render_category_monthly_svg,
    render_category_treemap_svg,
    render_monthly_forecast_svg,
)


def _sample_data() -> tuple[list[CategorizedTransaction], list[ClassifiedRecord]]:
    txs: list[CategorizedTransaction] = []
    for yr in (2024, 2025):
        for month in range(1, 13):
            txs.append(
                CategorizedTransaction(
                    date=f"{month:02d}/10",
                    iso_date=f"{yr}-{month:02d}-10",
                    statement_id=f"{yr}{month:02d}24-8506",
                    description="Smith & Sons <Utility> PPD ID: 11111111",
                    amount=200.0 + month * 5.0 + (20.0 if yr == 2025 else 0.0),
                    category="utility expense",
                )
            )
            txs.append(
                CategorizedTransaction(
                    date=f"{month:02d}/15",
                    iso_date=f"{yr}-{month:02d}-15",
                    statement_id=f"{yr}{month:02d}24-8506",
                    description="Home Mortgage PPD ID: 22222222",
                    amount=950.0,
                    category="mortgage expense",
                )
            )
    audit = [
        ClassifiedRecord(
            date="01/15",
            iso_date="2025-01-15",
            statement_id="20250124-8506",
            description="Employer Payroll PPD ID: 99999999",
            amount=5000.0,
            excluded=True,
            exclusion_choice="payroll",
            category_choice="other",
        )
    ]
    return txs, audit


def test_all_svg_charts_parse_valid_xml_and_escape_special_chars() -> None:
    txs, audit = _sample_data()
    yearly_summary = compute_yearly_summary(txs, audit_records=audit)
    series = detect_recurring_series(txs)
    forecast = build_rolling_forecast(txs, series)

    svgs = {
        "sankey": render_cashflow_sankey_svg(txs, audit_records=audit),
        "heatmap": render_calendar_heatmap_svg(txs),
        "categories": render_category_monthly_svg(yearly_summary),
        "treemap": render_category_treemap_svg(yearly_summary),
        "forecast": render_monthly_forecast_svg(forecast),
    }

    for name, markup in svgs.items():
        root = ET.fromstring(markup)
        assert root.tag.endswith("svg"), f"{name} root is not <svg>"

    assert "Excluded Flows" in svgs["sankey"]
    assert "Q1 (Jan–Mar)" in svgs["sankey"]
    assert "2025" in svgs["heatmap"] and "2024" in svgs["heatmap"]
    assert "Monthly Category Trends (2025)" in svgs["categories"]
    assert "Category Spend Treemap" in svgs["treemap"]
    assert "Utility Expense" in svgs["treemap"]
    assert "Rolling 12-Month Forecast" in svgs["forecast"]


def test_all_svg_charts_handle_empty_inputs_gracefully() -> None:
    empty_svgs = [
        render_cashflow_sankey_svg([]),
        render_calendar_heatmap_svg([]),
        render_category_monthly_svg({}),
        render_category_treemap_svg({}),
        render_monthly_forecast_svg({}),
    ]
    for markup in empty_svgs:
        root = ET.fromstring(markup)
        assert root.tag.endswith("svg")
