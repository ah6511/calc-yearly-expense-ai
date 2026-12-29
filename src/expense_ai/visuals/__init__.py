"""Visual outputs: pure-Python SVGs, hybrid AI cards, broadsheet, and interactive dashboard."""

from expense_ai.visuals.ai_cards import (
    ImageGeneratorFn,
    SpendingPersona,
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
from expense_ai.visuals.runner import run_local_visuals, run_storage_visuals

__all__ = [
    "ImageGeneratorFn",
    "SpendingPersona",
    "derive_spending_persona",
    "generate_editorial_backdrop",
    "render_annual_broadsheet_html",
    "render_calendar_heatmap_svg",
    "render_cashflow_sankey_svg",
    "render_interactive_dashboard_html",
    "render_category_treemap_svg",
    "render_monthly_forecast_svg",
    "render_persona_badge_svg",
    "render_wrapped_card_svg",
    "render_category_monthly_svg",
    "run_local_visuals",
    "run_storage_visuals",
]
