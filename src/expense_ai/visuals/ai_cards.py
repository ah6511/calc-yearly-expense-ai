"""Hybrid AI editorial backdrop generation, Spending Persona cards, and printable broadsheet."""

import base64
import hashlib
import html
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from expense_ai.analytics.insights import RecurringSeries
from expense_ai.config import Settings
from expense_ai.models import ExpenseCategory
from expense_ai.visuals.charts import category_color

logger = logging.getLogger(__name__)

_FONT_STACK = "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif"
_FIXED_CATEGORIES = {
    ExpenseCategory.MORTGAGE_PAYMENT.value,
    ExpenseCategory.HOA_PAYMENT.value,
    ExpenseCategory.PROPERTY_TAX_PAYMENT.value,
    ExpenseCategory.UTILITY_PAYMENT.value,
    ExpenseCategory.COMMUNICATION_PAYMENT.value,
}

ImageGeneratorFn = Callable[[str, str, str], bytes | None]


def _esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def _fmt_currency(value: float, *, compact: bool = False) -> str:
    sign = "-" if value < 0 else ""
    abs_val = abs(value)
    if compact:
        if abs_val >= 1_000_000:
            return f"{sign}${abs_val / 1_000_000:.1f}M"
        if abs_val >= 1_000:
            return f"{sign}${abs_val / 1_000:.1f}k"
        return f"{sign}${abs_val:,.0f}"
    return f"{sign}${abs_val:,.2f}"


class SpendingPersona(BaseModel):
    """Privacy-safe annual spending archetype derived from category aggregates."""

    year: str
    title: str
    tagline: str
    archetype_key: str
    total_spend: float
    tx_count: int
    yoy_delta_pct: float | None = None
    fixed_share_pct: float
    variable_share_pct: float
    top_categories: list[dict[str, Any]] = Field(default_factory=list)
    highlight_alert: str | None = None
    visual_prompt: str


def derive_spending_persona(
    yoy_summary: dict[str, Any],
    recurring_series: list[RecurringSeries],
    *,
    year: str | None = None,
) -> SpendingPersona:
    """Derive a spending persona and strictly PII-free visual prompt from aggregates."""
    years_map: dict[str, dict[str, Any]] = yoy_summary.get("years", {})
    if not years_map:
        return SpendingPersona(
            year=year or "N/A",
            title="The Blank Ledger",
            tagline="Ready to map your first full year of spending patterns.",
            archetype_key="blank_ledger",
            total_spend=0.0,
            tx_count=0,
            yoy_delta_pct=None,
            fixed_share_pct=0.0,
            variable_share_pct=0.0,
            top_categories=[],
            highlight_alert=None,
            visual_prompt=(
                "Minimalist abstract editorial illustration, warm parchment and deep slate blue "
                "geometric composition, clean sunlit paper texture, calm architectural lines, "
                "no text, no numbers, no letters, no logos."
            ),
        )

    active_years = [y for y in sorted(years_map) if int(years_map[y].get("tx_count", 0)) >= 10]
    if year and year in years_map:
        focus_year = year
    elif active_years:
        focus_year = active_years[-1]
    else:
        focus_year = sorted(years_map)[-1]

    info = years_map[focus_year]
    total_spend = float(info.get("total", 0.0))
    tx_count = int(info.get("tx_count", 0))
    categories_map: dict[str, dict[str, Any]] = info.get("categories", {})

    fixed_total = sum(
        float(val.get("total", 0.0))
        for cat, val in categories_map.items()
        if cat in _FIXED_CATEGORIES
    )
    fixed_pct = round((fixed_total / total_spend * 100.0), 1) if total_spend > 0 else 0.0
    variable_pct = round(max(0.0, 100.0 - fixed_pct), 1)

    top_categories = [
        {
            "category": cat,
            "total": round(float(val.get("total", 0.0)), 2),
            "share_pct": round((float(val.get("total", 0.0)) / total_spend * 100.0), 1)
            if total_spend > 0
            else 0.0,
            "color": category_color(cat),
        }
        for cat, val in sorted(
            categories_map.items(),
            key=lambda kv: (-float(kv[1].get("total", 0.0)), kv[0]),
        )[:4]
    ]

    # YoY delta against prior active year if available.
    yoy_delta_pct: float | None = None
    prior_candidates = [y for y in active_years if y < focus_year]
    if prior_candidates:
        prev_year = prior_candidates[-1]
        prev_total = float(years_map[prev_year].get("total", 0.0))
        if prev_total > 0:
            yoy_delta_pct = round(((total_spend - prev_total) / prev_total) * 100.0, 1)

    # Privacy-safe alert: uses category label + percentage only (never merchant name or raw text).
    step_changes = [s for s in recurring_series if s.pattern_type == "step_change"]
    highlight_alert: str | None = None
    if step_changes:
        top_sc = max(step_changes, key=lambda s: abs(s.pct_change))
        direction = "up" if top_sc.pct_change >= 0 else "down"
        highlight_alert = (
            f"Recurring {top_sc.category} shifted {direction} {abs(top_sc.pct_change):.0f}% vs baseline"
        )

    top_cat_key = top_categories[0]["category"] if top_categories else "other"
    if yoy_delta_pct is not None and yoy_delta_pct <= -2.0:
        archetype_key = "disciplined_optimizer"
        title = "The Disciplined Optimizer"
        tagline = "Steady household rhythm with tighter year-over-year spending."
        mood = "cool emerald, deep navy, and soft brass geometric ribbons curving downward smoothly"
    elif fixed_pct >= 45.0:
        archetype_key = "home_steward"
        title = "The Home Steward"
        tagline = "Anchored by predictable property, housing, and utility commitments."
        mood = "warm terracotta, sage green, and sandstone architectural arches and balanced blocks"
    elif top_cat_key == ExpenseCategory.CREDIT_CARD_PAYMENT.value:
        archetype_key = "card_consolidator"
        title = "The Card Consolidator"
        tagline = "Most discretionary life flows through streamlined card billing cycles."
        mood = "cobalt blue, warm amber, and slate layered translucent wave forms"
    else:
        archetype_key = "seasonal_strategist"
        title = "The Seasonal Strategist"
        tagline = "Spending pulses clearly across quarterly and semi-annual milestones."
        mood = "ochre gold, teal, and midnight blue concentric orbital curves"

    # Strictly PII-free prompt: no merchant names, no dollar figures, no account details.
    visual_prompt = (
        f"Editorial mid-century modern abstract art poster background evoking {mood}, "
        "matte paper grain texture, refined museum print quality, balanced negative space, "
        "subtle lighting depth, harmonious composition. "
        "Strictly no text, no numbers, no letters, no words, no currency symbols, no logos."
    )

    return SpendingPersona(
        year=focus_year,
        title=title,
        tagline=tagline,
        archetype_key=archetype_key,
        total_spend=round(total_spend, 2),
        tx_count=tx_count,
        yoy_delta_pct=yoy_delta_pct,
        fixed_share_pct=fixed_pct,
        variable_share_pct=variable_pct,
        top_categories=top_categories,
        highlight_alert=highlight_alert,
        visual_prompt=visual_prompt,
    )


def _call_google_genai_image(
    prompt: str,
    model_id: str,
    aspect_ratio: str,
    api_key: str,
) -> bytes | None:
    from google import genai
    from google.genai import types as genai_types

    client = genai.Client(api_key=api_key)
    if model_id.lower().startswith("imagen"):
        response = client.models.generate_images(
            model=model_id,
            prompt=prompt,
            config=genai_types.GenerateImagesConfig(
                number_of_images=1,
                aspect_ratio=aspect_ratio,
                output_mime_type="image/png",
            ),
        )
        generated = getattr(response, "generated_images", None) or []
        if generated and getattr(generated[0], "image", None) is not None:
            raw_bytes = getattr(generated[0].image, "image_bytes", None)
            if isinstance(raw_bytes, bytes):
                return raw_bytes
        return None

    content_resp = client.models.generate_content(
        model=model_id,
        contents=prompt,
        config=genai_types.GenerateContentConfig(
            response_modalities=["IMAGE"],
            image_config=genai_types.ImageConfig(aspect_ratio=aspect_ratio),
        ),
    )
    candidates = getattr(content_resp, "candidates", None) or []
    for cand in candidates:
        content = getattr(cand, "content", None)
        for part in getattr(content, "parts", None) or []:
            inline = getattr(part, "inline_data", None)
            data = getattr(inline, "data", None)
            if isinstance(data, bytes):
                return data
    return None


def generate_editorial_backdrop(
    prompt: str,
    *,
    settings: Settings,
    cache_dir: Path,
    aspect_ratio: str = "16:9",
    image_generator: ImageGeneratorFn | None = None,
) -> bytes | None:
    """Generate (or load from disk cache) an AI editorial backdrop PNG."""
    model_id = settings.gemini_image_model_id
    digest = hashlib.sha256(
        f"{model_id}|{aspect_ratio}|{prompt}".encode()
    ).hexdigest()[:16]
    cache_path = cache_dir / f"backdrop_{digest}.png"

    if cache_path.is_file():
        return cache_path.read_bytes()

    try:
        if image_generator is not None:
            png_bytes = image_generator(prompt, model_id, aspect_ratio)
        else:
            api_key = (
                settings.gemini_api_key.get_secret_value()
                if settings.gemini_api_key
                else None
            )
            if not api_key:
                logger.info("GEMINI_API_KEY not configured; using procedural SVG backdrop.")
                return None
            png_bytes = _call_google_genai_image(prompt, model_id, aspect_ratio, api_key)
    except Exception as exc:
        logger.warning("AI backdrop generation failed (%s); falling back to procedural SVG.", exc)
        return None

    if not png_bytes:
        return None

    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(png_bytes)
    return png_bytes


def render_wrapped_card_svg(
    persona: SpendingPersona,
    *,
    backdrop_png: bytes | None = None,
) -> str:
    """Render a 1200×630 shareable Expense Wrapped card with exact vector metrics."""
    width, height = 1200, 630

    if backdrop_png is not None:
        b64 = base64.b64encode(backdrop_png).decode("ascii")
        bg_layer = (
            f'<clipPath id="wrapped-clip"><rect width="{width}" height="{height}" rx="24"/></clipPath>'
            f'<g clip-path="url(#wrapped-clip)">'
            f'<image href="data:image/png;base64,{b64}" width="{width}" height="{height}" '
            f'preserveAspectRatio="xMidYMid slice"/>'
            f'<rect width="{width}" height="{height}" fill="#0F172A" fill-opacity="0.62"/>'
            f'<rect width="{width}" height="{height}" fill="url(#wrapped-scrim)"/>'
            f"</g>"
        )
    else:
        bg_layer = (
            f'<rect width="{width}" height="{height}" rx="24" fill="url(#wrapped-grad)"/>'
            f'<circle cx="1030" cy="120" r="240" fill="#2A9D8F" fill-opacity="0.22"/>'
            f'<circle cx="960" cy="540" r="280" fill="#D17A22" fill-opacity="0.20"/>'
            f'<circle cx="180" cy="580" r="200" fill="#2B5B84" fill-opacity="0.28"/>'
        )

    yoy_pill = ""
    if persona.yoy_delta_pct is not None:
        sign = "+" if persona.yoy_delta_pct > 0 else ""
        pill_bg = "#DC2626" if persona.yoy_delta_pct > 2 else "#16A34A" if persona.yoy_delta_pct < -2 else "#475569"
        yoy_pill = (
            f'<rect x="64" y="252" width="142" height="32" rx="16" fill="{pill_bg}" fill-opacity="0.92"/>'
            f'<text x="135" y="273" text-anchor="middle" font-size="14" font-weight="700" fill="#FFFFFF">'
            f"{sign}{persona.yoy_delta_pct:.1f}% YoY</text>"
        )

    # Top category bars on right card
    cat_rows: list[str] = []
    max_share = max((float(c["share_pct"]) for c in persona.top_categories), default=1.0) or 1.0
    for idx, cat_info in enumerate(persona.top_categories[:4]):
        ry = 200 + idx * 72
        bar_w = max(8.0, (float(cat_info["share_pct"]) / max_share) * 410.0)
        cat_rows.append(
            f'<text x="690" y="{ry}" font-size="14" font-weight="600" fill="#F8FAFC">'
            f'{_esc(str(cat_info["category"]).title())}</text>'
            f'<text x="1100" y="{ry}" text-anchor="end" font-size="14" font-weight="700" fill="#F8FAFC">'
            f'{_esc(_fmt_currency(float(cat_info["total"])))} · {cat_info["share_pct"]:.1f}%</text>'
            f'<rect x="690" y="{ry + 12}" width="410" height="14" rx="7" fill="#FFFFFF" fill-opacity="0.16"/>'
            f'<rect x="690" y="{ry + 12}" width="{bar_w:.1f}" height="14" rx="7" fill="{cat_info["color"]}"/>'
        )

    alert_block = ""
    if persona.highlight_alert:
        alert_block = (
            f'<rect x="64" y="492" width="540" height="46" rx="12" fill="#FFFFFF" fill-opacity="0.12" stroke="#FFFFFF" stroke-opacity="0.22"/>'
            f'<text x="86" y="520" font-size="13" font-weight="600" fill="#FDE68A">'
            f"Watch: {_esc(persona.highlight_alert)}</text>"
        )

    fixed_w = max(4.0, (persona.fixed_share_pct / 100.0) * 540.0)

    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            f'width="{width}" height="{height}" font-family="{_FONT_STACK}">',
            "<defs>",
            '<linearGradient id="wrapped-grad" x1="0%" y1="0%" x2="100%" y2="100%">',
            '<stop offset="0%" stop-color="#0F172A"/>',
            '<stop offset="55%" stop-color="#1E3A5F"/>',
            '<stop offset="100%" stop-color="#334155"/>',
            "</linearGradient>",
            '<linearGradient id="wrapped-scrim" x1="0%" y1="0%" x2="100%" y2="0%">',
            '<stop offset="0%" stop-color="#0F172A" stop-opacity="0.60"/>',
            '<stop offset="100%" stop-color="#0F172A" stop-opacity="0.28"/>',
            "</linearGradient>",
            "</defs>",
            bg_layer,
            # Left editorial headline
            '<text x="64" y="76" font-size="13" font-weight="700" letter-spacing="2.4" fill="#93C5FD">'
            f'EXPENSE WRAPPED · {_esc(persona.year)}</text>',
            f'<text x="64" y="138" font-size="40" font-weight="800" fill="#FFFFFF">{_esc(persona.title)}</text>',
            f'<text x="64" y="170" font-size="16" fill="#E2E8F0">{_esc(persona.tagline)}</text>',
            f'<text x="64" y="236" font-size="52" font-weight="800" fill="#FFFFFF">'
            f'{_esc(_fmt_currency(persona.total_spend))}</text>',
            yoy_pill,
            f'<text x="{224 if yoy_pill else 64}" y="273" font-size="15" fill="#CBD5E1">'
            f'{persona.tx_count} tracked withdrawals</text>',
            # Fixed vs variable split bar
            '<text x="64" y="366" font-size="12" font-weight="700" letter-spacing="1.4" fill="#CBD5E1">'
            'FIXED VS. VARIABLE MIX</text>',
            '<rect x="64" y="382" width="540" height="22" rx="11" fill="#F59E0B" fill-opacity="0.88"/>',
            f'<rect x="64" y="382" width="{fixed_w:.1f}" height="22" rx="11" fill="#2A9D8F"/>',
            f'<text x="64" y="428" font-size="14" font-weight="600" fill="#99F6E4">'
            f'Fixed Commitments: {persona.fixed_share_pct:.1f}%</text>',
            f'<text x="604" y="428" text-anchor="end" font-size="14" font-weight="600" fill="#FDE68A">'
            f'Variable / Card: {persona.variable_share_pct:.1f}%</text>',
            alert_block,
            # Right category panel
            '<rect x="654" y="110" width="482" height="428" rx="20" fill="#0F172A" fill-opacity="0.45" stroke="#FFFFFF" stroke-opacity="0.18"/>',
            '<text x="690" y="156" font-size="13" font-weight="700" letter-spacing="1.6" fill="#CBD5E1">TOP CATEGORIES</text>',
            *cat_rows,
            '<text x="64" y="586" font-size="12" fill="#CBD5E1" fill-opacity="0.8">'
            'Generated locally with calc-yearly-expense-ai · PII-free summary</text>',
            "</svg>",
        ]
    )


def render_persona_badge_svg(
    persona: SpendingPersona,
    *,
    backdrop_png: bytes | None = None,
) -> str:
    """Render an 800×800 square editorial archetype crest/badge SVG."""
    size = 800
    cx, cy, r = 400.0, 290.0, 148.0
    circ = 2.0 * 3.1415926535 * 168.0
    fixed_dash = (persona.fixed_share_pct / 100.0) * circ

    if backdrop_png is not None:
        b64 = base64.b64encode(backdrop_png).decode("ascii")
        crest_fill = (
            f'<clipPath id="badge-crest"><circle cx="{cx}" cy="{cy}" r="{r}"/></clipPath>'
            f'<image href="data:image/png;base64,{b64}" x="{cx - r}" y="{cy - r}" '
            f'width="{r * 2}" height="{r * 2}" clip-path="url(#badge-crest)" preserveAspectRatio="xMidYMid slice"/>'
        )
    else:
        crest_fill = (
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="url(#badge-crest-grad)"/>'
            f'<polygon points="400,192 486,338 314,338" fill="#FDE68A" fill-opacity="0.28"/>'
            f'<circle cx="400" cy="288" r="64" fill="none" stroke="#FFFFFF" stroke-opacity="0.55" stroke-width="2.5"/>'
            f'<circle cx="400" cy="288" r="24" fill="#2A9D8F" fill-opacity="0.85"/>'
        )

    yoy_label = (
        f"{'+' if persona.yoy_delta_pct > 0 else ''}{persona.yoy_delta_pct:.1f}% YoY"
        if persona.yoy_delta_pct is not None
        else "Baseline Year"
    )

    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
            f'width="{size}" height="{size}" font-family="{_FONT_STACK}">',
            "<defs>",
            '<linearGradient id="badge-bg" x1="0%" y1="0%" x2="100%" y2="100%">',
            '<stop offset="0%" stop-color="#FAF7F2"/>',
            '<stop offset="100%" stop-color="#EAE4D8"/>',
            "</linearGradient>",
            '<linearGradient id="badge-crest-grad" x1="0%" y1="0%" x2="100%" y2="100%">',
            '<stop offset="0%" stop-color="#1E3A5F"/>',
            '<stop offset="100%" stop-color="#2A9D8F"/>',
            "</linearGradient>",
            "</defs>",
            f'<rect width="{size}" height="{size}" rx="36" fill="url(#badge-bg)" stroke="#CBD5E1" stroke-width="2"/>',
            '<text x="400" y="72" text-anchor="middle" font-size="13" font-weight="700" letter-spacing="3" fill="#64748B">'
            f'SPENDING ARCHETYPE · {_esc(persona.year)}</text>',
            # Donut ring around crest
            f'<circle cx="{cx}" cy="{cy}" r="168" fill="none" stroke="#F59E0B" stroke-width="14" stroke-opacity="0.35"/>',
            f'<circle cx="{cx}" cy="{cy}" r="168" fill="none" stroke="#2A9D8F" stroke-width="14" '
            f'stroke-dasharray="{fixed_dash:.1f} {circ:.1f}" transform="rotate(-90 {cx} {cy})"/>',
            crest_fill,
            f'<text x="400" y="538" text-anchor="middle" font-size="38" font-weight="800" fill="#0F172A">'
            f'{_esc(persona.title)}</text>',
            f'<text x="400" y="576" text-anchor="middle" font-size="16" fill="#475569">'
            f'{_esc(persona.tagline)}</text>',
            # Three stat pills
            '<rect x="92" y="622" width="188" height="78" rx="16" fill="#FFFFFF" stroke="#E2E8F0"/>',
            f'<text x="186" y="655" text-anchor="middle" font-size="22" font-weight="800" fill="#0F172A">'
            f'{_esc(_fmt_currency(persona.total_spend, compact=True))}</text>',
            '<text x="186" y="680" text-anchor="middle" font-size="11" font-weight="600" fill="#64748B">TOTAL SPEND</text>',
            '<rect x="306" y="622" width="188" height="78" rx="16" fill="#FFFFFF" stroke="#E2E8F0"/>',
            f'<text x="400" y="655" text-anchor="middle" font-size="22" font-weight="800" fill="#0F172A">'
            f'{persona.fixed_share_pct:.0f}% / {persona.variable_share_pct:.0f}%</text>',
            '<text x="400" y="680" text-anchor="middle" font-size="11" font-weight="600" fill="#64748B">FIXED / VARIABLE</text>',
            '<rect x="520" y="622" width="188" height="78" rx="16" fill="#FFFFFF" stroke="#E2E8F0"/>',
            f'<text x="614" y="655" text-anchor="middle" font-size="22" font-weight="800" fill="#0F172A">'
            f'{_esc(yoy_label)}</text>',
            '<text x="614" y="680" text-anchor="middle" font-size="11" font-weight="600" fill="#64748B">TREND</text>',
            '<text x="400" y="756" text-anchor="middle" font-size="12" fill="#94A3B8">'
            'calc-yearly-expense-ai · Archetype Emblem</text>',
            "</svg>",
        ]
    )


def render_annual_broadsheet_html(
    persona: SpendingPersona,
    *,
    yoy_summary: dict[str, Any],
    recurring_series: list[RecurringSeries],
    forecast: dict[str, Any],
    wrapped_svg: str,
    sankey_svg: str,
    heatmap_svg: str,
    yoy_svg: str,
    treemap_svg: str,
) -> str:
    """Render an editorial, print-ready HTML broadsheet (`@media print` Save-as-PDF friendly)."""
    recurring_rows = []
    for s in recurring_series[:14]:
        badge_cls = "pill-alert" if s.pattern_type == "step_change" else "pill-neutral"
        sign = "+" if s.pct_change > 0 else ""
        recurring_rows.append(
            f"<tr>"
            f"<td>{_esc(s.merchant_display)}</td>"
            f"<td>{_esc(s.category.title())}</td>"
            f"<td>{_esc(s.cadence.title())}</td>"
            f'<td><span class="pill {badge_cls}">{_esc(s.pattern_type.replace("_", " ").title())}</span></td>'
            f'<td class="num">{_esc(_fmt_currency(s.baseline_amount))}</td>'
            f'<td class="num">{_esc(_fmt_currency(s.latest_amount))}</td>'
            f'<td class="num">{sign}{s.pct_change:.1f}%</td>'
            f"</tr>"
        )

    years_rows = []
    for yr, info in sorted(yoy_summary.get("years", {}).items()):
        years_rows.append(
            f"<tr><td>{_esc(yr)}</td><td class=\"num\">{int(info.get('tx_count', 0))}</td>"
            f"<td class=\"num\">{_esc(_fmt_currency(float(info.get('total', 0.0))))}</td></tr>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Expense AI Annual Broadsheet · {_esc(persona.year)}</title>
<style>
  :root {{
    --ink: #0f172a;
    --muted: #64748b;
    --paper: #faf7f2;
    --card: #ffffff;
    --line: #d6d3cd;
    --accent: #1e3a5f;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: var(--paper);
    color: var(--ink);
    font-family: {_FONT_STACK};
    line-height: 1.5;
  }}
  .page {{ max-width: 1160px; margin: 0 auto; padding: 28px 24px 56px; }}
  .masthead {{
    border-top: 4px solid var(--ink);
    border-bottom: 1px solid var(--ink);
    padding: 16px 0;
    margin-bottom: 24px;
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 16px;
  }}
  .masthead h1 {{ margin: 0; font-size: 32px; letter-spacing: -0.02em; }}
  .masthead .meta {{ color: var(--muted); font-size: 13px; text-transform: uppercase; letter-spacing: 0.1em; }}
  .kpi-row {{
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 14px;
    margin-bottom: 24px;
  }}
  .kpi {{
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 12px;
    padding: 16px;
  }}
  .kpi .lbl {{ font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.08em; }}
  .kpi .val {{ font-size: 24px; font-weight: 800; margin-top: 4px; }}
  .section {{ margin-bottom: 28px; break-inside: avoid; }}
  .section h2 {{ font-size: 18px; margin: 0 0 10px; border-bottom: 1px solid var(--line); padding-bottom: 6px; }}
  .svg-frame svg {{ width: 100%; height: auto; display: block; }}
  .grid-2 {{ display: grid; grid-template-columns: 1fr 2fr; gap: 18px; }}
  table {{ width: 100%; border-collapse: collapse; background: var(--card); border: 1px solid var(--line); border-radius: 10px; overflow: hidden; font-size: 13px; }}
  th, td {{ padding: 9px 12px; border-bottom: 1px solid #e7e5e4; text-align: left; }}
  th {{ background: #f1efe9; font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .pill {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; }}
  .pill-alert {{ background: #fee2e2; color: #991b1b; }}
  .pill-neutral {{ background: #f1f5f9; color: #334155; }}
  .print-btn {{
    background: var(--accent); color: #fff; border: none; border-radius: 8px;
    padding: 8px 14px; font-weight: 600; cursor: pointer;
  }}
  @media print {{
    body {{ background: #fff; }}
    .print-btn {{ display: none; }}
    .page {{ padding: 0; max-width: 100%; }}
  }}
  @media (max-width: 820px) {{
    .kpi-row, .grid-2 {{ grid-template-columns: 1fr; }}
  }}
</style>
</head>
<body>
<div class="page">
  <header class="masthead">
    <div>
      <div class="meta">calc-yearly-expense-ai · Annual Broadsheet</div>
      <h1>{_esc(persona.year)} Spending Report — {_esc(persona.title)}</h1>
    </div>
    <button class="print-btn" onclick="window.print()">Print / Save PDF</button>
  </header>

  <section class="kpi-row">
    <div class="kpi"><div class="lbl">{_esc(persona.year)} Total</div><div class="val">{_esc(_fmt_currency(persona.total_spend))}</div></div>
    <div class="kpi"><div class="lbl">Transactions</div><div class="val">{persona.tx_count}</div></div>
    <div class="kpi"><div class="lbl">Fixed / Variable</div><div class="val">{persona.fixed_share_pct:.0f}% / {persona.variable_share_pct:.0f}%</div></div>
    <div class="kpi"><div class="lbl">12M Forecast</div><div class="val">{_esc(_fmt_currency(float(forecast.get("projected_total", 0.0))))}</div></div>
  </section>

  <section class="section svg-frame">{wrapped_svg}</section>
  <section class="section svg-frame"><h2>Cash-Flow Sankey</h2>{sankey_svg}</section>
  <section class="section svg-frame"><h2>Year-over-Year Category Trends</h2>{yoy_svg}</section>
  <section class="section svg-frame"><h2>Daily Spending Heatmap</h2>{heatmap_svg}</section>
  <section class="section svg-frame"><h2>Merchant Spend Treemap</h2>{treemap_svg}</section>

  <section class="section grid-2">
    <div>
      <h2>Yearly Totals</h2>
      <table>
        <thead><tr><th>Year</th><th class="num">Txs</th><th class="num">Total</th></tr></thead>
        <tbody>{"".join(years_rows)}</tbody>
      </table>
    </div>
    <div>
      <h2>Recurring Series Watch</h2>
      <table>
        <thead><tr><th>Merchant</th><th>Category</th><th>Cadence</th><th>Pattern</th><th class="num">Baseline</th><th class="num">Latest</th><th class="num">Δ%</th></tr></thead>
        <tbody>{"".join(recurring_rows)}</tbody>
      </table>
    </div>
  </section>
</div>
</body>
</html>
"""
