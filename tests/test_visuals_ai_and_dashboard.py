"""Unit tests for Spending Persona, hybrid AI backdrop caching, broadsheet, and dashboard."""

import xml.etree.ElementTree as ET
from pathlib import Path

from expense_ai.analytics.insights import (
    build_review_queue,
    build_rolling_forecast,
    compute_yearly_summary,
    detect_recurring_series,
)
from expense_ai.config import Settings
from expense_ai.models import CategorizedTransaction
from expense_ai.visuals.ai_cards import (
    derive_spending_persona,
    generate_editorial_backdrop,
    render_annual_broadsheet_html,
    render_persona_badge_svg,
    render_wrapped_card_svg,
)
from expense_ai.visuals.charts import (
    render_calendar_heatmap_svg,
    render_cashflow_sankey_svg,
    render_category_monthly_svg,
    render_category_treemap_svg,
    render_monthly_forecast_svg,
)
from expense_ai.visuals.dashboard import render_interactive_dashboard_html


def _sample_transactions() -> list[CategorizedTransaction]:
    txs: list[CategorizedTransaction] = []
    for yr in (2024, 2025):
        for month in range(1, 13):
            txs.append(
                CategorizedTransaction(
                    date=f"{month:02d}/08",
                    iso_date=f"{yr}-{month:02d}-08",
                    statement_id=f"{yr}{month:02d}24-8506",
                    description="Secret Mortgage Lender Account Number: 000000123456789 PPD ID: 9876543210",
                    amount=948.50,
                    category="mortgage expense",
                )
            )
    txs.append(
        CategorizedTransaction(
            date="05/01",
            iso_date="2025-05-01",
            statement_id="20250524-8506",
            description="</script><script>alert(1)</script> Store",
            amount=123.45,
            category="other",
        )
    )
    return txs


def test_derive_spending_persona_prompt_is_pii_free() -> None:
    txs = _sample_transactions()
    yearly_summary = compute_yearly_summary(txs)
    series = detect_recurring_series(txs)
    persona = derive_spending_persona(yearly_summary, series, year="2025")

    assert persona.year == "2025"
    assert persona.avg_monthly_spend > 0
    assert "no text" in persona.visual_prompt.lower()
    assert "Secret Mortgage Lender" not in persona.visual_prompt
    assert "000000123456789" not in persona.visual_prompt
    assert "948.50" not in persona.visual_prompt
    assert "$" not in persona.visual_prompt


def test_generate_editorial_backdrop_caches_and_handles_failure(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, base_dir=tmp_path)
    calls: list[tuple[str, str, str]] = []
    fake_png = b"\x89PNG\r\n\x1a\nfake"

    def _gen(prompt: str, model_id: str, aspect_ratio: str) -> bytes | None:
        calls.append((prompt, model_id, aspect_ratio))
        return fake_png

    cache_dir = tmp_path / "assets"
    first = generate_editorial_backdrop(
        "abstract art",
        settings=settings,
        cache_dir=cache_dir,
        aspect_ratio="16:9",
        image_generator=_gen,
    )
    second = generate_editorial_backdrop(
        "abstract art",
        settings=settings,
        cache_dir=cache_dir,
        aspect_ratio="16:9",
        image_generator=_gen,
    )
    assert first == fake_png
    assert second == fake_png
    assert len(calls) == 1

    def _fail(prompt: str, model_id: str, aspect_ratio: str) -> bytes | None:
        raise RuntimeError("boom")

    assert (
        generate_editorial_backdrop(
            "different prompt",
            settings=settings,
            cache_dir=cache_dir,
            aspect_ratio="1:1",
            image_generator=_fail,
        )
        is None
    )


def test_wrapped_badge_broadsheet_and_dashboard_render_cleanly() -> None:
    txs = _sample_transactions()
    yearly_summary = compute_yearly_summary(txs)
    series = detect_recurring_series(txs)
    review = build_review_queue(txs)
    forecast = build_rolling_forecast(txs, series)
    persona = derive_spending_persona(yearly_summary, series, year="2025")

    wrapped_plain = render_wrapped_card_svg(persona)
    badge_plain = render_persona_badge_svg(persona)
    wrapped_ai = render_wrapped_card_svg(persona, backdrop_png=b"\x89PNGfake")
    badge_ai = render_persona_badge_svg(persona, backdrop_png=b"\x89PNGfake")

    for svg in (wrapped_plain, badge_plain, wrapped_ai, badge_ai):
        root = ET.fromstring(svg)
        assert root.tag.endswith("svg")
    assert "data:image/png;base64," in wrapped_ai
    assert "data:image/png;base64," in badge_ai
    assert "data:image/png;base64," not in wrapped_plain
    assert "AVG / MONTH" in badge_plain
    assert "/ mo" in wrapped_plain

    sankey = render_cashflow_sankey_svg(txs)
    heatmap = render_calendar_heatmap_svg(txs)
    category_svg = render_category_monthly_svg(yearly_summary, year="2025")
    treemap = render_category_treemap_svg(yearly_summary, year="2025")
    fc_svg = render_monthly_forecast_svg(forecast)

    broadsheet = render_annual_broadsheet_html(
        persona,
        yearly_summary=yearly_summary,
        recurring_series=series,
        forecast=forecast,
        wrapped_svg=wrapped_plain,
        sankey_svg=sankey,
        heatmap_svg=heatmap,
        category_svg=category_svg,
        treemap_svg=treemap,
    )
    assert "@media print" in broadsheet
    assert persona.title in broadsheet
    assert "Monthly Category Trends" in broadsheet

    dashboard = render_interactive_dashboard_html(
        transactions=txs,
        yearly_summary=yearly_summary,
        recurring_series=series,
        review_queue=review,
        forecast=forecast,
        persona=persona,
        charts={
            "wrapped": wrapped_plain,
            "persona": badge_plain,
            "sankey": sankey,
            "categories": category_svg,
            "heatmap": heatmap,
            "treemap": treemap,
            "forecast": fc_svg,
        },
    )
    assert "000000123456789" not in dashboard
    assert "9876543210" not in dashboard
    assert "</script><script>alert(1)</script>" not in dashboard
    assert "<\\/script>" in dashboard
