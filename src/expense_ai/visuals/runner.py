"""Runner orchestrating deterministic SVGs, hybrid AI cards, broadsheet, and dashboard."""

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
from expense_ai.classification.rules import extract_merchant_aliases, load_rules
from expense_ai.config import Settings
from expense_ai.storage.base import StorageBackend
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
    render_category_monthly_svg,
    render_category_treemap_svg,
    render_monthly_forecast_svg,
)
from expense_ai.visuals.dashboard import render_interactive_dashboard_html


def run_storage_visuals(
    storage: StorageBackend,
    settings: Settings,
    *,
    year: str | None = None,
    enable_ai_images: bool = False,
    confidence_threshold: float = 0.80,
    include_html: bool = False,
    image_generator: ImageGeneratorFn | None = None,
) -> dict[str, Any]:
    """Generate all visual reports and interactive dashboard artifacts on any StorageBackend."""
    reports_prefix = settings.reports_dir.strip("/")
    if isinstance(storage, LocalStorage):
        assets_dir = storage.base_dir / reports_prefix / "assets"
        reports_location = str((storage.base_dir / reports_prefix).resolve())
    else:
        assets_dir = Path(tempfile.gettempdir()) / "expense_ai_visual_assets"
        reports_location = reports_prefix

    rules = load_rules(settings)
    aliases = extract_merchant_aliases(rules)
    transactions, _ = load_storage_transactions(storage, settings)
    audit_records = load_storage_audit_records(storage, settings)

    yearly_summary = compute_yearly_summary(transactions, audit_records=audit_records, aliases=aliases)
    recurring_series = detect_recurring_series(transactions, aliases=aliases)
    review_queue = build_review_queue(
        transactions,
        audit_records=audit_records,
        aliases=aliases,
        confidence_threshold=confidence_threshold,
    )
    forecast = build_rolling_forecast(transactions, recurring_series, aliases=aliases)
    persona = derive_spending_persona(yearly_summary, recurring_series, year=year)

    sankey_svg = render_cashflow_sankey_svg(
        transactions, audit_records=audit_records, year=year
    )
    heatmap_svg = render_calendar_heatmap_svg(transactions, year=year)
    category_svg = render_category_monthly_svg(yearly_summary, year=year)
    treemap_svg = render_category_treemap_svg(yearly_summary, year=year)
    forecast_svg = render_monthly_forecast_svg(forecast)

    wrapped_backdrop: bytes | None = None
    persona_backdrop: bytes | None = None
    ai_backdrops_used = 0
    if enable_ai_images:
        wrapped_backdrop = generate_editorial_backdrop(
            persona.visual_prompt,
            settings=settings,
            cache_dir=assets_dir,
            aspect_ratio="16:9",
            image_generator=image_generator,
        )
        persona_backdrop = generate_editorial_backdrop(
            persona.visual_prompt,
            settings=settings,
            cache_dir=assets_dir,
            aspect_ratio="1:1",
            image_generator=image_generator,
        )
        ai_backdrops_used = int(wrapped_backdrop is not None) + int(persona_backdrop is not None)

    wrapped_svg = render_wrapped_card_svg(persona, backdrop_png=wrapped_backdrop)
    persona_svg = render_persona_badge_svg(persona, backdrop_png=persona_backdrop)
    broadsheet_html = render_annual_broadsheet_html(
        persona,
        yearly_summary=yearly_summary,
        recurring_series=recurring_series,
        forecast=forecast,
        wrapped_svg=wrapped_svg,
        sankey_svg=sankey_svg,
        heatmap_svg=heatmap_svg,
        category_svg=category_svg,
        treemap_svg=treemap_svg,
    )
    dashboard_html = render_interactive_dashboard_html(
        transactions=transactions,
        yearly_summary=yearly_summary,
        recurring_series=recurring_series,
        review_queue=review_queue,
        forecast=forecast,
        persona=persona,
        charts={
            "wrapped": wrapped_svg,
            "persona": persona_svg,
            "sankey": sankey_svg,
            "categories": category_svg,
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
        "category_monthly": storage.save_artifact(
            f"{reports_prefix}/category_monthly.svg", category_svg, "image/svg+xml"
        ),
        "category_treemap": storage.save_artifact(
            f"{reports_prefix}/category_treemap.svg", treemap_svg, "image/svg+xml"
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

    result: dict[str, Any] = {
        "mode": "visualize",
        "storage_backend": settings.storage_backend,
        "reports_dir": reports_location,
        "focus_year": persona.year,
        "persona_title": persona.title,
        "ai_backdrops_used": ai_backdrops_used,
        "artifacts": artifacts,
    }
    if include_html:
        result["html"] = {
            "broadsheet": broadsheet_html,
            "dashboard": dashboard_html,
        }
    return result


def run_local_visuals(
    storage: LocalStorage,
    *,
    year: str | None = None,
    enable_ai_images: bool = False,
    confidence_threshold: float = 0.80,
    include_html: bool = False,
    image_generator: ImageGeneratorFn | None = None,
) -> dict[str, Any]:
    """Generate all visual reports and interactive dashboard artifacts locally."""
    return run_storage_visuals(
        storage,
        storage.settings,
        year=year,
        enable_ai_images=enable_ai_images,
        confidence_threshold=confidence_threshold,
        include_html=include_html,
        image_generator=image_generator,
    )
