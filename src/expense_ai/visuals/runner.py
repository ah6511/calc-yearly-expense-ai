"""Runner orchestrating deterministic SVGs, hybrid AI cards, broadsheet, and dashboard."""

from typing import Any

from expense_ai.analytics.insights import (
    build_review_queue,
    build_rolling_forecast,
    compute_yoy_summary,
    detect_recurring_series,
)
from expense_ai.analytics.loader import load_local_audit_records, load_local_transactions
from expense_ai.analytics.merchants import build_merchant_registry
from expense_ai.classification.rules import extract_merchant_aliases, load_rules
from expense_ai.storage.local import LocalStorage
from expense_ai.visuals.ai_cards import (
    ImageGeneratorFn,
    derive_spending_persona,
    generate_editorial_backdrop,
    render_annual_broadsheet_html,
    render_persona_badge_svg,
    render_wrapped_card_svg,
)
from expense_ai.visuals.charts import (
    render_calendar_heatmap_svg,
    render_cashflow_sankey_svg,
    render_merchant_treemap_svg,
    render_monthly_forecast_svg,
    render_yoy_small_multiples_svg,
)
from expense_ai.visuals.dashboard import render_interactive_dashboard_html


def run_local_visuals(
    storage: LocalStorage,
    *,
    year: str | None = None,
    enable_ai_images: bool = False,
    confidence_threshold: float = 0.80,
    image_generator: ImageGeneratorFn | None = None,
) -> dict[str, Any]:
    """Generate all visual reports and interactive dashboard artifacts locally."""
    reports_prefix = storage.settings.reports_dir.strip("/")
    assets_dir = storage.base_dir / reports_prefix / "assets"

    rules = load_rules(storage.settings)
    aliases = extract_merchant_aliases(rules)
    transactions, _ = load_local_transactions(storage)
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
    persona = derive_spending_persona(yoy_summary, recurring_series, year=year)

    sankey_svg = render_cashflow_sankey_svg(
        transactions, audit_records=audit_records, year=year, aliases=aliases
    )
    heatmap_svg = render_calendar_heatmap_svg(transactions, year=year)
    yoy_svg = render_yoy_small_multiples_svg(yoy_summary)
    treemap_svg = render_merchant_treemap_svg(merchants)
    forecast_svg = render_monthly_forecast_svg(forecast)

    wrapped_backdrop: bytes | None = None
    persona_backdrop: bytes | None = None
    ai_backdrops_used = 0
    if enable_ai_images:
        wrapped_backdrop = generate_editorial_backdrop(
            persona.visual_prompt,
            settings=storage.settings,
            cache_dir=assets_dir,
            aspect_ratio="16:9",
            image_generator=image_generator,
        )
        persona_backdrop = generate_editorial_backdrop(
            persona.visual_prompt,
            settings=storage.settings,
            cache_dir=assets_dir,
            aspect_ratio="1:1",
            image_generator=image_generator,
        )
        ai_backdrops_used = int(wrapped_backdrop is not None) + int(persona_backdrop is not None)

    wrapped_svg = render_wrapped_card_svg(persona, backdrop_png=wrapped_backdrop)
    persona_svg = render_persona_badge_svg(persona, backdrop_png=persona_backdrop)
    broadsheet_html = render_annual_broadsheet_html(
        persona,
        yoy_summary=yoy_summary,
        recurring_series=recurring_series,
        forecast=forecast,
        wrapped_svg=wrapped_svg,
        sankey_svg=sankey_svg,
        heatmap_svg=heatmap_svg,
        yoy_svg=yoy_svg,
        treemap_svg=treemap_svg,
    )
    dashboard_html = render_interactive_dashboard_html(
        transactions=transactions,
        yoy_summary=yoy_summary,
        merchants=merchants,
        recurring_series=recurring_series,
        review_queue=review_queue,
        forecast=forecast,
        persona=persona,
        charts={
            "wrapped": wrapped_svg,
            "persona": persona_svg,
            "sankey": sankey_svg,
            "yoy": yoy_svg,
            "heatmap": heatmap_svg,
            "treemap": treemap_svg,
            "forecast": forecast_svg,
        },
        aliases=aliases,
    )

    artifacts = {
        "cashflow_sankey": storage.save_artifact(
            f"{reports_prefix}/cashflow_sankey.svg", sankey_svg, "image/svg+xml"
        ),
        "calendar_heatmap": storage.save_artifact(
            f"{reports_prefix}/calendar_heatmap.svg", heatmap_svg, "image/svg+xml"
        ),
        "yoy_small_multiples": storage.save_artifact(
            f"{reports_prefix}/yoy_small_multiples.svg", yoy_svg, "image/svg+xml"
        ),
        "merchant_treemap": storage.save_artifact(
            f"{reports_prefix}/merchant_treemap.svg", treemap_svg, "image/svg+xml"
        ),
        "monthly_forecast": storage.save_artifact(
            f"{reports_prefix}/monthly_forecast.svg", forecast_svg, "image/svg+xml"
        ),
        "expense_wrapped": storage.save_artifact(
            f"{reports_prefix}/expense_wrapped_{persona.year}.svg", wrapped_svg, "image/svg+xml"
        ),
        "persona_badge": storage.save_artifact(
            f"{reports_prefix}/persona_badge_{persona.year}.svg", persona_svg, "image/svg+xml"
        ),
        "annual_broadsheet": storage.save_artifact(
            f"{reports_prefix}/annual_broadsheet_{persona.year}.html", broadsheet_html, "text/html"
        ),
        "dashboard": storage.save_artifact(
            f"{reports_prefix}/dashboard.html", dashboard_html, "text/html"
        ),
    }

    return {
        "reports_dir": str((storage.base_dir / reports_prefix).resolve()),
        "focus_year": persona.year,
        "persona_title": persona.title,
        "ai_backdrops_used": ai_backdrops_used,
        "artifacts": artifacts,
    }
